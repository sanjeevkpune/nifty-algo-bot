"""Offline tests for hm_alerts.py (no NSE, Yahoo, Telegram or Google access).

    python3 hilega_milega/test_hm_alerts.py
"""
import datetime as dt
import os
import sys
import types

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hm_alerts as H  # noqa: E402


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False


def test_index_csv():
    txt = ("Company Name,Industry,Symbol,Series,ISIN Code\n"
           "Reliance Industries Ltd.,Oil Gas & Consumable Fuels,RELIANCE,EQ,INE002A01018\n"
           "Mahindra & Mahindra Ltd.,Automobile and Auto Components,M&M,EQ,INE101A01026\n")
    check(H.parse_index_csv(txt) == ["RELIANCE", "M&M"], "NIFTY 500 csv: symbols read")
    check(H.parse_index_csv("<html>blocked</html>") == [], "a blocked page gives no symbols")


def test_week_end():
    days = list(pd.bdate_range("2026-11-16", "2026-11-27"))
    f = lambda y, m, d, hh, mm: H.last_finished_week_end(dt.datetime(y, m, d, hh, mm, tzinfo=H.IST), days)
    check(f(2026, 11, 27, 16, 45) == pd.Timestamp("2026-11-27"), "Friday 16:45 uses this week")
    check(f(2026, 11, 27, 14, 0) == pd.Timestamp("2026-11-20"), "Friday 14:00 uses last week")
    check(f(2026, 11, 28, 9, 0) == pd.Timestamp("2026-11-27"), "Saturday uses the week just ended")
    days2 = [d for d in days if d != pd.Timestamp("2026-11-27")]   # Friday holiday
    check(H.last_finished_week_end(dt.datetime(2026, 11, 28, 9, 0, tzinfo=H.IST), days2) == pd.Timestamp("2026-11-26"),
          "Friday holiday: week ends Thursday")


def synthetic():
    """Two stocks over 3 years: UP trends up from week 100, then falls hard; FLAT stays flat."""
    idx = pd.bdate_range("2023-01-02", periods=780)
    n = len(idx)
    rng = np.random.default_rng(1)
    up = 100 * np.cumprod(1 + rng.normal(0, 0.004, n))
    up[500:640] *= np.linspace(1, 1.6, 140)
    up[640:] *= np.linspace(1.6, 1.0, n - 640) * 1.0
    up[640:] = up[639] * np.linspace(1, 0.7, n - 640)
    flat = 100 * np.cumprod(1 + rng.normal(0, 0.004, n))
    fr = {s: pd.DataFrame({"open": c, "high": c * 1.01, "close": c, "volume": 1e7}, index=idx) for s, c in (("UP", up), ("FLAT", flat))}
    nifty = pd.Series(np.linspace(20000, 26000, n), index=idx)
    return H.pivots(fr, nifty)


def test_process():
    O, Hh, C, V, N = synthetic()
    W = H.Weekly(O, Hh, C, V, N, C.index[-1])
    st = H.new_state()
    bought = sold = None
    for w in W.weeks[60:]:
        ev = H.process_week(st, W, w, ["UP", "FLAT"], "t")
        if "UP" in [f["sym"] for f in ev["buys"]] and bought is None:
            bought = w
        if "UP" in [f["sym"] for f in ev["sells"]] and bought is not None and sold is None:
            sold = w
    check(bought is not None, f"UP gets a BUY signal ({bought})")
    check(sold is not None and sold > bought, f"UP gets a SELL signal later ({sold})")
    t = [t for t in st["trades"] if t["sym"] == "UP"]
    check(t and t[0]["status"] == "CLOSED" and t[0]["entry_px"] and t[0]["exit_px"], "trade closed with entry and exit prices")
    check(t[0]["exit_reason"] in ("green below red", "+50% target") and t[0]["score"] is not None, "exit reason and score recorded")
    wk = st["weekly"][-1]
    check(wk["open_signals"] == len(st["positions"]) and wk["closed"] == sum(t["status"] == "CLOSED" for t in st["trades"]),
          "weekly row counts open and closed signals")
    check(t[0]["vs_nifty_pct"] is not None and t[0]["nifty_ret_pct"] is not None, "closed signal has NIFTY comparison")
    rows = H.sheet_rows(st)
    check(rows["HM_Trades"][0][:3] == ["Trade id", "Symbol", "Status"] and len(rows["HM_Weekly"]) == len(st["weekly"]) + 1,
          "sheet tabs have headers and one weekly row per week")
    check(all(len(r) == len(rows["HM_Trades"][0]) for r in rows["HM_Trades"]), "trade rows match the header width")


def test_no_cap():
    """30 stocks all signalling in the same week: every one is alerted and tracked (no 15-stock cap)."""
    O, Hh, C, V, N = synthetic()
    syms = [f"S{i}" for i in range(30)]
    C2 = pd.concat([C["UP"].rename(s) * (1 + i / 100) for i, s in enumerate(syms)], axis=1)
    O2, V2 = C2.copy(), C2 * 0 + 1e7
    W = H.Weekly(O2, C2 * 1.01, C2, V2, N, C2.index[-1])
    st = H.new_state()
    most = 0
    for w in W.weeks[60:]:
        ev = H.process_week(st, W, w, syms, "t")
        most = max(most, len(ev["buys"]))
    check(most == 30, f"all 30 signals alerted in one week (got {most})")
    check(max(wk["open_signals"] for wk in st["weekly"]) == 30, "all 30 tracked at once")


def test_split():
    """A 2:1 split while a signal is open: Yahoo back-adjusts history, the entry price follows."""
    O, Hh, C, V, N = synthetic()
    W = H.Weekly(O, Hh, C, V, N, C.index[-1])
    st = H.new_state()
    for w in W.weeks[60:]:
        H.process_week(st, W, w, ["UP"], "t")
        if st["positions"]:
            break
    p = st["positions"]["UP"]
    e0 = p["entry_px"]
    # a 2:1 split right after that week: real prices halve from then on, and Yahoo halves all earlier
    # prices too, so the whole adjusted history is the old series / 2
    C2, O2 = C / 2, O / 2
    W2 = H.Weekly(O2, Hh / 2, C2, V, N, C.index[-1])
    nxt = W2.weeks[W2.weeks.index(w) + 1]
    H.process_week(st, W2, nxt, ["UP"], "t")
    t = next(t for t in st["trades"] if t["sym"] == "UP")
    check(abs(st["positions"]["UP"]["entry_px"] - e0 / 2) < 1e-6 if "UP" in st["positions"] else abs(t["entry_px"] - e0 / 2) < 0.01,
          "entry price halves after a 2:1 split")
    check(abs(t["ret_pct"]) < 20, f"return stays sane after the split ({t['ret_pct']}%)")


def test_main_dry(tmp="/tmp/hm_test_state.json"):
    O, Hh, C, V, N = synthetic()
    H.fetch_universe = lambda st: (["UP", "FLAT"], "NSE (test)")
    H.load_prices = lambda syms: (O, Hh, C, V, N)
    if os.path.exists(tmp):
        os.remove(tmp)
    sent = []
    sys.modules["notify"] = types.SimpleNamespace(send=lambda tag, msg, **k: sent.append(msg) or True)
    os.environ.update(HM_STATE=tmp, HM_DRY_RUN="0", HM_FORCE="0", GSHEET_ID="", GCP_SA_FILE="")
    check(H.main() == 0 and len(sent) == 1 and "Hilega-Milega weekly" in sent[0], "first run sends one alert")
    check(H.main() == 0 and len(sent) == 1, "second run for the same week sends nothing")
    os.environ["HM_FORCE"] = "1"
    check(H.main() == 0 and len(sent) == 2, "resend sends the week again")
    os.environ["HM_FORCE"] = "0"
    os.remove(tmp)


def test_target_and_filter():
    """+50% target closes a signal on the day it trades there; NIFTY below its 10-week EMA blocks new buys."""
    O, Hh, C, V, N = synthetic()
    W = H.Weekly(O, Hh, C, V, N, C.index[-1])
    st = H.new_state()
    for w in W.weeks[60:]:
        H.process_week(st, W, w, ["UP"], "t")
        if st["positions"]:
            break
    p = st["positions"]["UP"]
    Hh2 = Hh.copy()
    k = W.C.index.searchsorted(pd.Timestamp(p["checked_to"])) + 2
    Hh2.iloc[k, Hh2.columns.get_loc("UP")] = p["entry_px"] * 1.6          # a spike above +50% in the next week
    W2 = H.Weekly(O, Hh2, C, V, N, C.index[-1])
    nxt = W2.weeks[W2.weeks.index(w) + 1]
    ev = H.process_week(st, W2, nxt, ["UP"], "t")
    t = next(t for t in st["trades"] if t["sym"] == "UP")
    check("UP" not in st["positions"] and t["exit_reason"] == "+50% target" and abs(t["exit_px"] - p["entry_px"] * 1.5) < 0.02,
          "target fills at entry x 1.5")
    check(ev["targets"] and ev["targets"][0]["sym"] == "UP", "target reported in the week's events")
    # falling NIFTY: below its 10-week EMA -> signals logged, nothing tracked
    Nd = pd.Series(np.linspace(26000, 18000, len(N)), index=N.index)
    W3 = H.Weekly(O, Hh, C, V, Nd, C.index[-1])
    st3, blocked = H.new_state(), 0
    for w in W3.weeks[60:]:
        ev = H.process_week(st3, W3, w, ["UP", "FLAT"], "t")
        blocked += len(ev["blocked"])
    check(not st3["trades"] and blocked > 0, f"NIFTY below 10w EMA: no buys tracked ({blocked} signals logged)")


def test_migrate():
    old = {"version": 2, "last_week": "2026-12-18", "positions": {"X": {}}, "trades": [{"id": "X-1"}], "weekly": [{}],
           "signals": [], "pending_buys": [], "pending_sells": []}
    st, note = H.migrate(old)
    check(st["rules"] == H.RULES and not st["positions"] and st["last_week"] is None and note, "old F&O state restarts")
    check(st["archive"][0]["rules"] == "fno-b2-v2" and len(st["archive"][0]["trades"]) == 1, "old trades kept in the archive")
    st2, note2 = H.migrate(st)
    check(st2 is st and note2 is None, "current-rules state is kept")


if __name__ == "__main__":
    test_index_csv()
    test_target_and_filter()
    test_migrate()
    test_week_end()
    test_process()
    test_no_cap()
    test_split()
    test_main_dry()
    print("FAILED" if check.failed else "all passed")
    sys.exit(1 if check.failed else 0)
