"""Offline tests for hm_hourly.py (no NSE, Yahoo or Telegram access).

    python3 hilega_milega/test_hm_hourly.py
"""
import datetime as dt
import json
import os
import sys
import tempfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["HMH_STATE"] = os.path.join(tempfile.mkdtemp(), "hm_hourly.json")
import hm_hourly as HH  # noqa: E402


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False


def hourly_index(days):
    out = []
    for d in days:
        out += [dt.datetime.combine(d.date(), dt.time(h, 15)) for h in range(9, 16)]
    return pd.DatetimeIndex(out)


def test_candles():
    now = dt.datetime(2026, 12, 9, 11, 16)
    check(HH.last_finished_candle(now) == dt.datetime(2026, 12, 9, 10, 15), "11:16 -> the 10:15 candle is the last finished one")
    check(HH.last_finished_candle(dt.datetime(2026, 12, 9, 10, 10)) is None, "10:10 -> nothing finished yet today")
    check(HH.last_finished_candle(dt.datetime(2026, 12, 9, 15, 31)) == dt.datetime(2026, 12, 9, 15, 15), "15:31 -> the short 15:15 candle")
    check(HH.last_finished_candle(dt.datetime(2026, 12, 9, 15, 20)) == dt.datetime(2026, 12, 9, 14, 15), "15:20 -> 15:15 candle still running")
    idx = pd.DatetimeIndex([dt.datetime(2026, 12, 9, 9, 15), dt.datetime(2026, 12, 9, 10, 15), dt.datetime(2026, 12, 9, 11, 15),
                            dt.datetime(2026, 12, 9, 11, 25)])
    df = pd.DataFrame({"open": 1.0, "close": 1.0, "volume": 1}, index=idx)
    got = HH.finished_hourly(df, dt.datetime(2026, 12, 9, 11, 26))
    check(list(got.index) == list(idx[:2]), "running candle and last-tick row are dropped")


def test_daily_state_matches_full_recompute():
    rng = np.random.default_rng(1)
    days = pd.bdate_range("2025-01-01", periods=200)
    c = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 200))), index=days)
    today, price = days[-1], 123.4
    r, e, w = HH.daily_state(c, today.date(), price)
    c2 = c.copy()
    c2.iloc[-1] = price
    R, E, W = HH.indic(c2)
    check(abs(r - R.iloc[-1]) < 1e-9 and abs(e - E.iloc[-1]) < 1e-9 and abs(w - W.iloc[-1]) < 1e-9,
          "daily RSI/green/red use today's running candle at the current price")


def noisy_up(last=150.0, n=120):
    rng = np.random.default_rng(7)
    x = np.exp(np.cumsum(0.004 + rng.normal(0, 0.012, n)))
    return x / x[-1] * last


def make(prices_h, daily_trend):
    days = pd.bdate_range("2026-06-01", periods=len(prices_h) // 7)
    hidx = hourly_index(days)[:len(prices_h)]
    H = pd.DataFrame({"open": prices_h, "close": prices_h, "volume": 1e6}, index=hidx)
    didx = pd.bdate_range(end=days[-1], periods=120)
    D = pd.DataFrame({"open": daily_trend, "close": daily_trend, "volume": 1e6}, index=didx)
    return H, D, days[-1].date()


def test_check():
    n = 7 * 30
    down = list(np.linspace(200, 150, n - 2))
    h = down + [151, 155]                   # fresh hourly breakout on the last candle
    up = noisy_up()                         # daily uptrend: daily RSI well above 50
    H, D, today = make(np.array(h), up)
    f = HH.check(H, D, today)
    check(f is not None and f["h_rsi"] > 50 and f["d_rsi"] > 50, "fresh 1h breakout + daily uptrend -> buy")
    H2, D2, _ = make(np.array(h), np.linspace(250, 170, 120))
    check(HH.check(H2, D2, today) is None, "daily downtrend -> no buy (daily does not confirm)")
    h3 = down + [151, 155, 158]
    H3, D3, t3 = make(np.array(h3[-n:]), up)
    check(HH.check(H3, D3, t3) is None, "second candle above the lines -> not fresh, no buy")
    H4, D4, _ = make(np.array(h), up)
    D4["volume"] = 10                       # turnover far below Rs 5 crore
    check(HH.check(H4, D4, today) is None, "illiquid stock -> no buy")


def test_message():
    c = dt.datetime(2026, 12, 9, 15, 15)
    new = [{"symbol": f"S{i}", "price": 100.0 + i, "h_rsi": 60, "d_rsi": 58, "roc63_pct": float(i)} for i in range(8)]
    m = HH.message(c, new, 205, 5)
    check("15:15-15:30" in m and "8 buy opportunities" in m, "message header names the candle and the count")
    check(m.splitlines()[2].startswith("1. S7") and "Also: S2, S1, S0" in m, "top 5 by 3-month gain, the rest on one line")
    check(len(m) < 800, "message stays short")


def test_main_realert(monkeypatch_now="2026-12-09 11:17"):
    """main() end to end with fake prices: alerts once, then the repeat is held back."""
    days = pd.bdate_range(end="2026-12-09", periods=30)
    hidx = hourly_index(days)
    hidx = hidx[hidx <= pd.Timestamp("2026-12-09 10:15")]
    h = list(np.linspace(200, 150, len(hidx) - 2)) + [151, 155]
    H = pd.DataFrame({"open": h, "close": h, "volume": 1e6}, index=hidx)
    didx = pd.bdate_range(end="2026-12-09", periods=120)
    up = noisy_up()
    D = pd.DataFrame({"open": up, "close": up, "volume": 1e6}, index=didx)
    sent = []
    HH.fetch_fno_list = lambda st: (["AAA", "BBB"], "NSE (2 stocks, read today)")
    HH.hourly_prices = lambda syms, now: {"AAA": H, "BBB": H.iloc[:-1]}
    HH.daily_prices = lambda syms, today: {"AAA": D, "BBB": D}
    import notify
    notify.send = lambda tag, msg, **k: sent.append(msg) or True
    os.environ["HMH_NOW"] = monkeypatch_now
    HH.main()
    st = json.load(open(HH.STATE))
    check([s["symbol"] for s in st["signals"]] == ["AAA"] and len(sent) == 1, "AAA alerted once; BBB had no fresh candle")
    check(st["candle"] == "2026-12-09 10:15" and st["scanned"] == 1, "state records the candle scanned")
    sent.clear()
    HH.main()
    check(not sent, "same candle is not scanned twice")
    st["candle"] = None
    json.dump(st, open(HH.STATE, "w"))
    HH.main()
    check(not sent, "same stock within 5 trading days is not alerted again")
    st = json.load(open(HH.STATE))
    st.update(candle=None, last_alert={})
    json.dump(st, open(HH.STATE, "w"))
    os.environ["HMH_TELEGRAM"] = "0"
    HH.main()
    st = json.load(open(HH.STATE))
    check(not sent and st["signals"] and st["signals"][0]["symbol"] == "AAA", "HMH_TELEGRAM=0: dashboard file updated, no Telegram")
    os.environ.pop("HMH_TELEGRAM")
    os.environ["HMH_ENABLED"] = "0"
    check(HH.main() == 0, "HMH_ENABLED=0 switches the scan off")
    os.environ.pop("HMH_ENABLED")
    os.environ.pop("HMH_NOW")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("FAILED" if check.failed else "all passed")
    sys.exit(1 if check.failed else 0)
