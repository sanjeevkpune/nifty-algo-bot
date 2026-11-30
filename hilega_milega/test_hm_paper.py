"""Offline tests for hm_paper.py (no AngelOne, GitHub, Telegram or Google access).

    python3 hilega_milega/test_hm_paper.py
"""
import datetime as dt
import json
import os
import sys
import tempfile
import types

TMP = tempfile.mkdtemp()
os.environ.update(HM_PAPER_STATE=os.path.join(TMP, "paper.json"), HM_ALERT_STATE_FILE=os.path.join(TMP, "alert.json"),
                  HM_PAPER_CAPITAL="200000", HM_PAPER_PER_BUY="50000", HM_PAPER_START_WEEK="2026-11-27",
                  GSHEET_ID_V2="", HM_GSHEET_ID="")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hm_paper as P  # noqa: E402

SENT = []
sys.modules["notify"] = types.SimpleNamespace(send=lambda tag, msg, **k: SENT.append(msg) or True)


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False


class Fake(P.FakeBrokerBase):
    """opens[sym] = {date: open}; ltp[sym] = price."""

    def __init__(self, opens, ltp):
        self.smart, self.opens, self.ltp, self.tokens = "fake", opens, ltp, {}

    def login(self):
        pass

    def load_tokens(self, syms):
        self.tokens = {s: s for s in syms if s in self.opens}
        return [s for s in syms if s not in self.opens]

    def first_open_after(self, sym, week, today):
        days = sorted(d for d in self.opens.get(sym, {}) if week < d <= today.isoformat())
        return (days[0], self.opens[sym][days[0]]) if days else None

    def ltp_many(self, syms):
        return {s: self.ltp[s] for s in syms if s in self.ltp}


def sig(kind, week, sym, roc=5.0):
    return {"alert_time": "x", "signal_week": week, "signal": kind, "sym": sym, "close": 1, "rsi": 55, "green": 1,
            "red": 1, "roc63_pct": roc, "note": ""}


def write_alert(signals):
    with open(os.environ["HM_ALERT_STATE_FILE"], "w") as f:
        json.dump({"last_week": signals[-1]["signal_week"] if signals else None, "signals": signals}, f)


def state():
    with open(os.environ["HM_PAPER_STATE"]) as f:
        return json.load(f)


def test_flow():
    signals = [sig("BUY", "2026-11-20", "OLD"),                       # before the start week: ignored
               sig("SELL", "2026-11-27", "SEEDONLY"),                 # never bought: ignored
               sig("BUY", "2026-11-27", "AAA", 20), sig("BUY", "2026-11-27", "BBB", 10),
               sig("BUY", "2026-11-27", "CCC", 5), sig("BUY", "2026-11-27", "DDD", 1),
               sig("BUY", "2026-11-27", "EEE", 30)]
    write_alert(signals)
    opens = {"AAA": {"2026-11-30": 100.0, "2026-12-07": 130.0}, "BBB": {"2026-11-30": 250.0},
             "CCC": {"2026-11-30": 60000.0}, "DDD": {"2026-11-30": 10.0}, "EEE": {"2026-11-30": 1000.0}}
    fake = Fake(opens, {"AAA": 110.0, "BBB": 240.0, "DDD": 10.0, "EEE": 1100.0})

    # Friday after the alert: Monday's open has not happened yet -> nothing filled
    P.run(broker=fake, today=dt.date(2026, 11, 29))   # Sunday: not a trading day, returns at once
    check(not os.path.exists(os.environ["HM_PAPER_STATE"]), "weekend run does nothing")

    P.run(broker=fake, today=dt.date(2026, 11, 30))
    st = state()
    pos = st["positions"]
    check(set(pos) == {"EEE", "AAA", "BBB"}, f"cash ₹2L buys the 3 biggest 3M gains, then runs out ({sorted(pos)})")
    check(pos["AAA"]["qty"] == 500 and pos["EEE"]["qty"] == 50 and pos["BBB"]["qty"] == 200, "₹50k → whole shares")
    sk = {t["sym"]: t["note"] for t in st["trades"] if t["status"] == "SKIPPED"}
    check("CCC" in sk and "above" in sk["CCC"], "a price above ₹50k is skipped")
    check("DDD" in sk and "cash" in sk["DDD"], "no cash left → skipped")
    check(not any(t["sym"] in ("OLD", "SEEDONLY") for t in st["trades"]), "old-week buy and seed sell ignored")
    check(abs(st["cash"] - (200000 - sum(p["cost"] for p in pos.values()))) < 0.01, "cash = capital − costs")
    check(st["daily"][-1]["open"] == 3 and st["daily"][-1]["open_pnl"] != 0, "marked at LTP")
    check(len(SENT) == 1 and "Bought 3" in SENT[0], "Telegram message for the fills")

    # second run the same day: nothing new, no message, one daily row
    P.run(broker=fake, today=dt.date(2026, 11, 30))
    check(len(SENT) == 1 and len(state()["daily"]) == 1, "re-run is idempotent")

    # next week: sell AAA, filled at 7 Dec open; run late on Tuesday
    signals.append(sig("SELL", "2026-12-04", "AAA"))
    write_alert(signals)
    P.run(broker=fake, today=dt.date(2026, 12, 8))
    st = state()
    t = next(t for t in st["trades"] if t["sym"] == "AAA")
    check("AAA" not in st["positions"] and t["status"] == "CLOSED" and t["exit_date"] == "2026-12-07",
          "late run still sells at the signal's Monday open")
    exp = 500 * 130 - P.charge("SELL", 65000) - (50000 + P.charge("BUY", 50000))
    check(abs(t["pnl"] - exp) < 0.5 and abs(st["realised"] - exp) < 0.5, f"booked P&L after charges ({t['pnl']})")
    check(len(SENT) == 2 and "Sold 1" in SENT[1], "Telegram for the sell")
    tabs = P.sheet_tables(st)
    check(tabs["HM_Paper_Trades"][1][1] in ("EEE", "BBB") and len(tabs["HM_Paper_Daily"]) == 3, "sheet tables built")


if __name__ == "__main__":
    test_flow()
    print("FAILED" if check.failed else "all passed")
    sys.exit(1 if check.failed else 0)
