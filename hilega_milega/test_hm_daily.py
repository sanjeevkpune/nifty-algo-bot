"""Offline tests for hm_daily.py (no NSE, Yahoo or Telegram access).

    python3 hilega_milega/test_hm_daily.py
"""
import json
import os
import sys
import tempfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["HMD_STATE"] = os.path.join(tempfile.mkdtemp(), "hm_daily.json")
import hm_daily as HD  # noqa: E402


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False
TODAY = pd.Timestamp("2026-12-10")


def frame(closes, vol=1e6, end=TODAY):
    idx = pd.bdate_range(end=end, periods=len(closes))
    return pd.DataFrame({"open": closes, "close": closes, "volume": vol}, index=idx)


def breakout(n=120):
    down = list(np.linspace(200, 150, n - 2))
    return down + [151, 155]          # fresh daily breakout today


def test_check():
    f = HD.check(frame(breakout()), TODAY.date())
    check(f is not None and f["d_rsi"] > 50, "fresh daily breakout -> buy")
    check(HD.check(frame(breakout()[1:] + [158]), TODAY.date()) is None, "second day above the lines -> not fresh")
    check(HD.check(frame(list(np.linspace(200, 150, 120))), TODAY.date()) is None, "downtrend -> no buy")
    check(HD.check(frame(breakout(), vol=10), TODAY.date()) is None, "illiquid -> no buy")
    check(HD.check(frame(breakout(), end=TODAY - pd.Timedelta(days=1)), TODAY.date()) is None, "no candle today -> nothing")


def test_message():
    new = [{"symbol": f"S{i}", "price": 100.0 + i, "d_rsi": 58, "roc63_pct": float(i)} for i in range(9)]
    m = HD.message(TODAY, new, 205, 5)
    check("Thu 10 Dec close" in m and "9 fresh daily buy signals" in m, "header names the day and the count")
    check(m.splitlines()[2].startswith("1. S8") and "+4 more on the dashboard" in m and "S0" not in m,
          "only the top 5 by 3-month gain are named, the rest are counted")
    check(len(m) < 600, "message stays short")


def test_main():
    sent = []
    HD.fetch_fno_list = lambda st: (["AAA", "BBB"], "NSE (2 stocks, read today)")
    HD.daily_prices = lambda syms: {"AAA": frame(breakout()), "BBB": frame(list(np.linspace(200, 150, 120)))}
    import notify
    notify.send = lambda tag, msg, **k: sent.append(msg) or True
    os.environ["HMD_NOW"] = "2026-12-10 15:20"
    HD.main()
    check(not sent and not os.path.exists(HD.STATE), "before 15:35 nothing runs")
    os.environ["HMD_NOW"] = "2026-12-10 15:40"
    HD.main()
    st = json.load(open(HD.STATE))
    check([s["symbol"] for s in st["signals"]] == ["AAA"] and len(sent) == 1, "AAA alerted once, BBB not")
    check(st["day"] == "2026-12-10" and st["scanned"] == 2, "state records the day scanned")
    sent.clear()
    HD.main()
    check(not sent, "the back-up run the same day does nothing")
    st["day"] = None
    json.dump(st, open(HD.STATE, "w"))
    HD.main()
    check(not sent, "same stock within 5 trading days is not alerted again")
    st = json.load(open(HD.STATE))
    st.update(day=None, last_alert={})
    json.dump(st, open(HD.STATE, "w"))
    os.environ["HMD_TELEGRAM"] = "0"
    HD.main()
    st = json.load(open(HD.STATE))
    check(not sent and st["signals"][0]["symbol"] == "AAA", "HMD_TELEGRAM=0: dashboard file updated, no Telegram")
    os.environ.pop("HMD_TELEGRAM")
    os.environ["HMD_ENABLED"] = "0"
    check(HD.main() == 0, "HMD_ENABLED=0 switches the scan off")
    os.environ.pop("HMD_ENABLED")
    os.environ.pop("HMD_NOW")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("FAILED" if check.failed else "all passed")
    sys.exit(1 if check.failed else 0)
