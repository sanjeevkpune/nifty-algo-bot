#!/usr/bin/env python3
"""
Hilega-Milega DAILY buy scan across the NSE F&O stocks  --  ALERTS ONLY, no orders are ever placed.
(Replaces the hourly scan from 10 Dec 2026: the user found hourly alerts misleading and too many.)

Indicator (same as the weekly alerts, hm_alerts.py):  RSI(9) of daily closes,
    green = EMA(3) of that RSI,  red = WMA(21) of that RSI.

BUY signal (checked once a day after the close, on today's finished daily candle):
  1. today is the FIRST day RSI closes above 50 AND above both green and red (it was not yesterday)
     -- the weekly "B2" rule, on daily candles;
  2. the stock is in today's NSE F&O list with 20-day average turnover above Rs 5 crore;
  3. the same stock was not alerted in the last HMD_REALERT_DAYS trading days (default 5).
  No exit is signalled here (a scan, not a strategy). Telegram lists the top HMD_TOP (5) by 3-month gain
  and only counts the rest; the full list is on the dashboard.
  Backtest Jun 2022 - Dec 2026 (point-in-time F&O list, next-day open, 0.18% a side, held to daily RSI < 50):
  ~210 signals a month, win 27%, average 0.0% net, 0.3% behind NIFTY; the daily top 5 by 3-month gain
  were about the same (-0.3% vs NIFTY). Watch-list, not buy orders. See README.

Data: Yahoo Finance daily candles (never AngelOne, so the live bots' session and limits are untouched).
Writes hilega_milega/state/hm_daily.json (dashboard tab "Hilega-Milega daily" and the Live desk card).

Environment (config.env, all optional):
  HMD_ENABLED=1          0 = do nothing
  HMD_TELEGRAM=1         0 = dashboard only, no Telegram message
  HMD_REALERT_DAYS=5     don't alert the same stock again within this many trading days
  HMD_TOP=5              names listed in the Telegram message
  HMD_STATE              state file (default hilega_milega/state/hm_daily.json)
  HMD_DRY_RUN=1          print only: no Telegram, state not saved
  HMD_NOW="YYYY-MM-DD HH:MM"   pretend it is this IST time (testing)
"""
import datetime as dt
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))          # repo root, for notify.py
from hm_alerts import UA, indic, log  # noqa: E402

MIN_TURNOVER = 5e7                     # Rs 5 crore, 20-day average (F&O scan; the weekly alerts moved to NIFTY 500)


# F&O list (the weekly alerts used it until 19 Dec 2026; this daily scan still scans F&O stocks)
def parse_mktlots(text):
    """fo_mktlots.csv: index rows first, then a 'Symbol' header row, then the stocks."""
    rows = [[x.strip() for x in line.split(",")] for line in text.splitlines()]
    start = next((i for i, r in enumerate(rows) if len(r) > 1 and r[1] == "Symbol"), None)
    if start is None:
        return []
    out = []
    for r in rows[start + 1:]:
        if len(r) > 1 and r[1] and r[1] not in out:
            out.append(r[1])
    return out


def fetch_fno_list(state):
    import requests
    try:
        s = requests.Session()
        s.headers.update(UA)
        r = s.get("https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv", timeout=20)
        syms = parse_mktlots(r.text) if r.status_code == 200 else []
        if len(syms) >= 100:
            return syms, f"NSE ({len(syms)} stocks, read today)"
        log(f"NSE list: status {r.status_code}, {len(syms)} symbols")
    except Exception as e:
        log(f"NSE list failed: {e}")
    if state.get("fno_list"):
        return state["fno_list"], f"⚠️ NSE not reachable, using the list saved on {state.get('fno_list_date')}"
    with open(os.path.join(HERE, "fno_list.txt")) as f:
        syms = [x.strip() for x in f if x.strip() and not x.startswith("#")]
    return syms, "⚠️ NSE not reachable, using the list in the repo (fno_list.txt, Nov 2026)"

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
STATE = os.environ.get("HMD_STATE", os.path.join(HERE, "state", "hm_daily.json"))
DAY_DONE_AT = dt.time(15, 35)          # today's daily candle counts as finished after this (IST)
HISTORY_KEEP = 400


def _env(name, default):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _load_env(path="/etc/trade-config/config.env"):
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())
    except OSError:
        pass


# ------------------------------------------------------------------ Yahoo
def yahoo_daily(ysym, rng="1y"):
    """Daily candles (index = date) with open/close/volume, or None."""
    import requests
    last = None
    for attempt in range(4):
        host = "query1" if attempt % 2 == 0 else "query2"
        try:
            r = requests.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{quote(ysym)}",
                             params={"range": rng, "interval": "1d"}, headers=UA, timeout=20)
            if r.status_code == 429:
                time.sleep(3 + 3 * attempt)
                continue
            res = ((r.json().get("chart") or {}).get("result") or [None])[0]
            if not res or not res.get("timestamp"):
                return None
            q = res["indicators"]["quote"][0]
            idx = pd.DatetimeIndex([pd.Timestamp(dt.datetime.fromtimestamp(t, IST).date()) for t in res["timestamp"]])
            df = pd.DataFrame({k: q.get(k) for k in ("open", "close", "volume")}, index=idx)
            df = df.dropna(subset=["close"])
            return df[~df.index.duplicated(keep="last")]
        except Exception as e:
            last = e
            time.sleep(1 + attempt)
    log(f"Yahoo {ysym}: {last}")
    return None


def daily_prices(symbols):
    data = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for s, df in zip(symbols, ex.map(lambda s: yahoo_daily(s + ".NS"), symbols)):
            if df is not None and len(df) > 60:
                data[s] = df
    return data


# ------------------------------------------------------------------ the rule
def check(daily, today):
    """Facts for one stock if today's finished daily candle is a fresh buy, else None."""
    if daily.index[-1] != pd.Timestamp(today):
        return None                                  # no candle today for this stock
    c = daily["close"].astype(float)
    if c.dropna().size < 40:
        return None
    r, e, w = indic(c)
    above = (r > 50) & (r > e) & (r > w)
    if not (bool(above.iloc[-1]) and not bool(above.iloc[-2])):
        return None
    turn = (daily["close"] * daily["volume"]).tail(20).mean()
    if not (turn > MIN_TURNOVER):
        return None
    price = float(c.iloc[-1])
    roc = price / float(c.iloc[-64]) - 1 if len(c) >= 64 else None
    return {"price": round(price, 2), "d_rsi": round(float(r.iloc[-1]), 1), "d_green": round(float(e.iloc[-1]), 1),
            "d_red": round(float(w.iloc[-1]), 1), "roc63_pct": None if roc is None else round(100 * roc, 1),
            "turnover_cr": round(float(turn) / 1e7, 1)}


def trading_days_between(d0, d1):
    return int(np.busday_count(pd.Timestamp(d0).date(), pd.Timestamp(d1).date()))


# ------------------------------------------------------------------ state
def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {"version": 1, "updated": None, "day": None, "signals": [], "history": [], "last_alert": {},
                "fno_list": [], "fno_list_date": None, "scanned": 0, "note": ""}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1, default=str)
    os.replace(tmp, STATE)


# ------------------------------------------------------------------ message
def message(day, new, scanned, top_n):
    ranked = sorted(new, key=lambda f: -(f["roc63_pct"] if f["roc63_pct"] is not None else -1e9))
    L = [f"🟢 Hilega-Milega daily · {pd.Timestamp(day).strftime('%a %d %b')} close",
         f"{len(new)} fresh daily buy signal{'' if len(new) == 1 else 's'}"
         + (f"; top {top_n} by 3-month gain:" if len(new) > top_n else ":")]
    for i, f in enumerate(ranked[:top_n], 1):
        roc = f"3M {f['roc63_pct']:+.0f}%" if f["roc63_pct"] is not None else "3M n/a"
        L.append(f"{i}. {f['symbol']} {f['price']:,} · RSI {f['d_rsi']:.0f} · {roc}")
    if len(ranked) > top_n:
        L.append(f"+{len(ranked) - top_n} more on the dashboard (Hilega-Milega daily tab).")
    L.append(f"Scanned {scanned} F&O stocks. Watch-list only, no order placed.")
    return "\n".join(L)


# ------------------------------------------------------------------ main
def main():
    _load_env()
    if _env("HMD_ENABLED", "1") == "0":
        log("HMD_ENABLED=0: daily scan is off")
        return 0
    dry = _env("HMD_DRY_RUN", "0") == "1"
    realert = int(_env("HMD_REALERT_DAYS", "5"))
    top_n = int(_env("HMD_TOP", "5"))
    now = (dt.datetime.strptime(os.environ["HMD_NOW"], "%Y-%m-%d %H:%M") if os.environ.get("HMD_NOW")
           else dt.datetime.now(IST).replace(tzinfo=None))
    if now.time() < DAY_DONE_AT:
        log(f"{now:%H:%M}: today's daily candle is not finished yet (after {DAY_DONE_AT:%H:%M})")
        return 0
    today = now.date()
    st = load_state()
    if st.get("day") == str(today) and not dry:
        log(f"{today} already scanned")
        return 0
    fno, src = fetch_fno_list(st)
    if src.startswith("NSE"):
        st["fno_list"], st["fno_list_date"] = fno, str(today)
    t0 = time.time()
    D = daily_prices(fno)
    have = {s: df for s, df in D.items() if df.index[-1] == pd.Timestamp(today)}
    if not have:
        log(f"no stock has a {today} daily candle in Yahoo's data (holiday, or data late): nothing to do")
        return 0
    new, skipped = [], []
    for s in sorted(have):
        f = check(have[s], today)
        if not f:
            continue
        last = st["last_alert"].get(s)
        if last and trading_days_between(last, today) < realert:
            skipped.append(s)
            continue
        f.update(symbol=s, day=str(today), time=now.strftime("%Y-%m-%d %H:%M"),
                 note=f"RSI {f['d_rsi']} > green {f['d_green']} & red {f['d_red']}, first day above 50 and both lines")
        new.append(f)
    log(f"{today}: {len(have)} stocks with today's candle, {len(new)} new buys, "
        f"{len(skipped)} repeats skipped ({', '.join(skipped) or '-'}), {time.time() - t0:.0f}s")
    new.sort(key=lambda f: -(f["roc63_pct"] if f["roc63_pct"] is not None else -1e9))
    st.update(updated=now.strftime("%Y-%m-%d %H:%M"), day=str(today), scanned=len(have),
              note="" if src.startswith("NSE") else src)
    st["signals"] = new
    st["history"] = (new + [h for h in st.get("history", []) if h.get("day") != str(today)])[:HISTORY_KEEP]
    for f in new:
        st["last_alert"][f["symbol"]] = str(today)
    msg = message(today, new, len(have), top_n) if new else None
    if msg:
        log("\n" + msg + "\n")
    if dry:
        log("HMD_DRY_RUN: no Telegram, state not saved")
        return 0
    save_state(st)
    if msg and _env("HMD_TELEGRAM", "1") != "0":
        import notify
        notify.send("", msg, loud=False, retry=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
