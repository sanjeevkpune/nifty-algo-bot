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
                  HM_PAPER_CAPITAL="200000", HM_PAPER_SLOTS="3", HM_PAPER_START_WEEK="2026-11-27",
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
    """opens[sym] = {date: open}; ltp[sym] = price; bars[sym] = [(date, open, high)] daily candles."""

    def __init__(self, opens, ltp, bars=None):
        self.smart, self.opens, self.ltp, self.tokens, self.bars = "fake", opens, ltp, {}, bars or {}

    def login(self):
        pass

    def load_tokens(self, syms):
        self.tokens = {s: s for s in syms if s in self.opens}
        return [s for s in syms if s not in self.opens]

    def first_open_after(self, sym, week, today):
        days = sorted(d for d in self.opens.get(sym, {}) if week < d <= today.isoformat())
        return (days[0], self.opens[sym][days[0]]) if days else None

    def daily_bars(self, sym, frm, to):
        return [b for b in self.bars.get(sym, []) if frm.isoformat() <= b[0] <= to.isoformat()]

    def ltp_many(self, syms):
        return {s: self.ltp[s] for s in syms if s in self.ltp}


def sig(kind, week, sym, score=50.0):
    return {"alert_time": "x", "signal_week": week, "signal": kind, "sym": sym, "close": 1, "rsi": 55, "green": 1,
            "red": 1, "score": score, "roc52w_pct": 40.0, "note": ""}


def write_alert(signals):
    with open(os.environ["HM_ALERT_STATE_FILE"], "w") as f:
        json.dump({"last_week": signals[-1]["signal_week"] if signals else None, "signals": signals}, f)


def state():
    with open(os.environ["HM_PAPER_STATE"]) as f:
        return json.load(f)


def test_flow():
    signals = [sig("BUY", "2026-11-20", "OLD"),                       # before the start week: ignored
               sig("SELL", "2026-11-27", "SEEDONLY"),                 # never bought: ignored
               sig("BUY", "2026-11-27", "AAA", 80), sig("BUY", "2026-11-27", "BBB", 70),
               sig("BUY", "2026-11-27", "CCC", 95), sig("BUY", "2026-11-27", "DDD", 50),
               sig("BUY", "2026-11-27", "EEE", 90),
               sig("TARGET +50%", "2026-11-27", "ZZZ"), sig("BUY (NIFTY filter off, not taken)", "2026-11-27", "YYY")]
    write_alert(signals)
    opens = {"AAA": {"2026-11-30": 100.0, "2026-12-07": 130.0}, "BBB": {"2026-11-30": 250.0},
             "CCC": {"2026-11-30": 90000.0}, "DDD": {"2026-11-30": 10.0}, "EEE": {"2026-11-30": 1000.0},
             "FFF": {"2026-12-07": 500.0}}
    bars = {"EEE": [("2026-11-30", 1000.0, 1050.0), ("2026-12-01", 1100.0, 1300.0), ("2026-12-02", 1400.0, 1600.0)],
            "AAA": [("2026-11-30", 100.0, 120.0), ("2026-12-01", 110.0, 120.0)]}
    fake = Fake(opens, {"AAA": 110.0, "BBB": 240.0, "DDD": 10.0, "EEE": 1100.0, "FFF": 500.0}, bars)

    P.run(broker=fake, today=dt.date(2026, 11, 29))   # Sunday: not a trading day, returns at once
    check(not os.path.exists(os.environ["HM_PAPER_STATE"]), "weekend run does nothing")

    P.run(broker=fake, today=dt.date(2026, 11, 30))
    st = state()
    pos = st["positions"]
    check(set(pos) == {"EEE", "AAA", "BBB"}, f"3 slots go to the best scores that fit ({sorted(pos)})")
    check(pos["EEE"]["qty"] == 66 and 660 <= pos["AAA"]["qty"] <= 666 and 260 <= pos["BBB"]["qty"] <= 266,
          f"each buy ≈ net worth / 3 in whole shares ({pos['EEE']['qty']}, {pos['AAA']['qty']}, {pos['BBB']['qty']})")
    check(pos["EEE"]["target_px"] == 1500.0, "target = entry × 1.5")
    sk = {t["sym"]: t["note"] for t in st["trades"] if t["status"] == "SKIPPED"}
    check("CCC" in sk and "above" in sk["CCC"], "a price above the slot size is skipped")
    check("DDD" in sk and "slot" in sk["DDD"], "no free slot → skipped")
    check(not any(t["sym"] in ("OLD", "SEEDONLY", "ZZZ", "YYY") for t in st["trades"]),
          "old-week buy, seed sell, alert target and filtered buy ignored")
    check(abs(st["cash"] - (200000 - sum(p["cost"] for p in pos.values()))) < 0.01 and st["cash"] > 0, "cash = capital − costs")
    check(st["daily"][-1]["open"] == 3 and st["daily"][-1]["open_pnl"] != 0, "marked at LTP")
    check(len(SENT) == 1 and "Bought 3" in SENT[0] and "score 90" in SENT[0], "Telegram message for the fills")

    P.run(broker=fake, today=dt.date(2026, 11, 30))
    check(len(SENT) == 1 and len(state()["daily"]) == 1, "re-run is idempotent")

    # next week: EEE hit +50% on 2 Dec; sell AAA at 7 Dec open; FFF buys into the freed slot; run late on Tuesday
    signals += [sig("SELL", "2026-12-04", "AAA"), sig("BUY", "2026-12-04", "FFF", 60)]
    write_alert(signals)
    P.run(broker=fake, today=dt.date(2026, 12, 8))
    st = state()
    t = next(t for t in st["trades"] if t["sym"] == "AAA")
    check("AAA" not in st["positions"] and t["status"] == "CLOSED" and t["exit_date"] == "2026-12-07"
          and t["exit_reason"] == "green below red", "late run still sells at the signal's Monday open")
    q = t["qty"]
    exp = q * 130 - P.charge("SELL", q * 130) - (q * 100 + P.charge("BUY", q * 100))
    check(abs(t["pnl"] - exp) < 0.5, f"booked P&L after charges ({t['pnl']})")
    e = next(t for t in st["trades"] if t["sym"] == "EEE")
    check(e["status"] == "CLOSED" and e["exit_reason"] == "+50% target" and e["exit_px"] == 1500.0
          and e["exit_date"] == "2026-12-02", "target sold at 1,500 on the day the high reached it")
    check("FFF" in st["positions"], "a freed slot is used by the next buy")
    check(len(SENT) == 2 and "Sold 1" in SENT[1] and "target" in SENT[1], "Telegram for the sell and the target")
    tabs = P.sheet_tables(st)
    check(len(tabs["HM_Paper_Trades"][0]) == len(P.TRADE_KEYS) and len(tabs["HM_Paper_Daily"]) == 3, "sheet tables built")


def test_migrate():
    os.remove(os.environ["HM_PAPER_STATE"])
    old = {"version": 1, "mode": "paper", "capital": 4000000, "per_buy": 50000, "start_week": "2026-11-27", "cash": 3900000,
           "realised": 0.0, "positions": {"X": {"id": "X-1", "qty": 10, "entry_px": 100, "cost": 1000, "last_px": 100,
                                                  "entry_date": "2026-11-30"}},
           "trades": [{"id": "X-1", "sym": "X", "status": "OPEN", "pnl": 0}], "done": [], "daily": []}
    with open(os.environ["HM_PAPER_STATE"], "w") as f:
        json.dump(old, f)
    write_alert([])
    SENT.clear()
    P.run(broker=Fake({}, {}), today=dt.date(2026, 12, 21))
    st = state()
    check(st["version"] == 2 and not st["positions"] and st["cash"] == 200000, "old F&O paper state replaced by a fresh account")
    check(os.path.exists(os.path.join(TMP, "paper_state_v1.json")), "old state archived to paper_state_v1.json")
    check(SENT and "NIFTY 500" in SENT[0] and "archived" in SENT[0], "Telegram says the account was switched")


def test_resize_before_first_trade():
    st = P.new_state()
    st.update(capital=4000000.0, cash=4000000.0, slots=15)
    check(P.resize_unused(st) and (st["capital"], st["cash"], st["slots"]) == (P.CAPITAL, P.CAPITAL, P.SLOTS),
          "unused account takes the new capital and slots")
    check(P.resize_unused(st) is None, "same size: nothing to do")
    st = dict(P.new_state(), capital=4000000.0, cash=3900000.0, trades=[{"id": "X-1"}])
    check(P.resize_unused(st) is None and st["cash"] == 3900000.0, "an account that has traded keeps its size")


if __name__ == "__main__":
    test_flow()
    test_migrate()
    test_resize_before_first_trade()
    print("FAILED" if check.failed else "all passed")
    sys.exit(1 if check.failed else 0)
