#!/usr/bin/env python3
"""
Hilega-Milega HOURLY buy scan across the NSE F&O stocks  --  ALERTS ONLY, no orders are ever placed.

Indicator (same as the weekly alerts, hm_alerts.py):  RSI(9) of closes,
    green = EMA(3) of that RSI,  red = WMA(21) of that RSI.

BUY opportunity (checked at the end of every hourly candle, 10:15 ... 15:30 IST):
  1. HOURLY  the candle that just closed is the FIRST hourly candle with RSI above 50 AND above both green
             and red (it was not the candle before)  -- the weekly "B2" rule, on 1-hour candles;
  2. DAILY   confirmation: on the daily chart, RSI(9) is above 50 and above both lines, counting today's
             candle at the current price (what the daily chart shows at that moment);
  3. the stock is in today's NSE F&O list with 20-day average turnover above Rs 5 crore;
  4. the same stock was not alerted in the last HMH_REALERT_DAYS trading days (default 5): keeps it quiet.
  No exit is signalled here (this is a scan, not a strategy).
  Backtest (Mar 2024 - Dec 2026, point-in-time F&O list, buy at the next hourly open, 0.18% a side): ~250 signals a
  month, held to daily RSI < 50 they averaged -1.0% net (-1.0% vs NIFTY), and were behind NIFTY 10 and 20 days
  later in each of 2024, 2025 and 2026. So the alerts are a watch-list, not buy orders. See README.

Data: Yahoo Finance (1-hour and daily candles), so the scan never touches AngelOne and can't use up the
live bots' API limits or session. Daily candles are read once a day and cached.

Writes hilega_milega/state/hm_hourly.json (the dashboard's "Hilega-Milega hourly" tab and Live desk card read
it) and posts ONE short Telegram message per candle, only when there is at least one new buy.

Environment (config.env, all optional):
  HMH_ENABLED=1          0 = do nothing
  HMH_TELEGRAM=1         0 = dashboard only, no Telegram message
  HMH_REALERT_DAYS=5     don't alert the same stock again within this many trading days
  HMH_TOP=5              names listed in full in the Telegram message (the rest go on one line)
  HMH_STATE              state file (default hilega_milega/state/hm_hourly.json)
  HMH_DRY_RUN=1          print only: no Telegram, state not saved
  HMH_NOW="YYYY-MM-DD HH:MM"   pretend it is this IST time (testing)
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
from hm_alerts import UA, MIN_TURNOVER, fetch_fno_list, indic, log  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
STATE = os.environ.get("HMH_STATE", os.path.join(HERE, "state", "hm_hourly.json"))
SESSION_END = dt.time(15, 30)
HISTORY_KEEP = 300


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
def yahoo(ysym, rng, interval):
    """DataFrame (index = candle start time, IST, naive) with open/close/volume, or None."""
    import requests
    last = None
    for attempt in range(4):
        host = "query1" if attempt % 2 == 0 else "query2"
        try:
            r = requests.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{quote(ysym)}",
                             params={"range": rng, "interval": interval}, headers=UA, timeout=20)
            if r.status_code == 429:
                time.sleep(3 + 3 * attempt)
                continue
            res = ((r.json().get("chart") or {}).get("result") or [None])[0]
            if not res or not res.get("timestamp"):
                return None
            q = res["indicators"]["quote"][0]
            idx = [dt.datetime.fromtimestamp(t, IST).replace(tzinfo=None) for t in res["timestamp"]]
            df = pd.DataFrame({k: q.get(k) for k in ("open", "close", "volume")}, index=pd.DatetimeIndex(idx))
            df = df.dropna(subset=["close"])
            return df[~df.index.duplicated(keep="last")]
        except Exception as e:
            last = e
            time.sleep(1 + attempt)
    log(f"Yahoo {ysym} {interval}: {last}")
    return None


def finished_hourly(df, now):
    """Only finished 1-hour candles: NSE candles start at :15 (09:15 ... 15:15; the 15:15 one ends 15:30).
    Yahoo also returns the running candle and a last-tick row, both dropped here."""
    if df is None or df.empty:
        return df
    df = df[(df.index.minute == 15)]
    ends = [min(t + dt.timedelta(hours=1), dt.datetime.combine(t.date(), SESSION_END)) for t in df.index]
    return df[[e <= now for e in ends]]


def last_finished_candle(now):
    """Start time of the newest hourly candle that has finished by `now` (IST, naive), today only."""
    d = now.date()
    best = None
    for h in range(9, 16):
        start = dt.datetime.combine(d, dt.time(h, 15))
        end = min(start + dt.timedelta(hours=1), dt.datetime.combine(d, SESSION_END))
        if end <= now:
            best = start
    return best


# ------------------------------------------------------------------ the rule
def daily_state(daily_close, today, price):
    """Daily RSI/green/red with today's candle at `price` (the chart's running candle).
    daily_close: completed daily closes before today."""
    c = daily_close[daily_close.index.normalize() < pd.Timestamp(today)].dropna()
    c = pd.concat([c, pd.Series([price], index=[pd.Timestamp(today)])])
    r, e, w = indic(c)
    return float(r.iloc[-1]), float(e.iloc[-1]), float(w.iloc[-1])


def check(hourly, daily, today):
    """Facts for one stock if its last finished hourly candle is a fresh buy AND the daily chart agrees, else None.
    hourly: finished 1-hour candles (open/close); daily: daily candles (open/close/volume)."""
    c = hourly["close"].astype(float)
    if len(c) < 40:
        return None
    r, e, w = indic(c)
    above = (r > 50) & (r > e) & (r > w)
    if not (bool(above.iloc[-1]) and not bool(above.iloc[-2])):
        return None
    price = float(c.iloc[-1])
    dclose = daily["close"].astype(float)
    if dclose.dropna().size < 40:
        return None
    dr, de, dw = daily_state(dclose, today, price)
    if not (dr > 50 and dr > de and dr > dw):
        return None
    done = daily[daily.index.normalize() < pd.Timestamp(today)]
    turn = (done["close"] * done["volume"]).tail(20).mean()
    if not (turn > MIN_TURNOVER):
        return None
    base = dclose[dclose.index.normalize() < pd.Timestamp(today)].dropna()
    roc = price / float(base.iloc[-63]) - 1 if len(base) >= 63 else None
    return {"price": round(price, 2), "h_rsi": round(float(r.iloc[-1]), 1), "h_green": round(float(e.iloc[-1]), 1),
            "h_red": round(float(w.iloc[-1]), 1), "d_rsi": round(dr, 1), "d_green": round(de, 1), "d_red": round(dw, 1),
            "roc63_pct": None if roc is None else round(100 * roc, 1), "turnover_cr": round(float(turn) / 1e7, 1)}


def trading_days_between(d0, d1):
    return int(np.busday_count(pd.Timestamp(d0).date(), pd.Timestamp(d1).date()))


# ------------------------------------------------------------------ state
def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {"version": 1, "updated": None, "candle": None, "signals": [], "history": [], "last_alert": {},
                "fno_list": [], "fno_list_date": None, "scanned": 0, "note": ""}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1, default=str)
    os.replace(tmp, STATE)


DAILY_CACHE = os.path.join(os.path.dirname(STATE), "hm_hourly_daily_cache.pkl")


def daily_prices(symbols, today):
    """Daily candles, read from Yahoo once a day (cached until the date changes; only new names are read later)."""
    cache = {"date": None, "data": {}, "tried": []}
    try:
        c = pd.read_pickle(DAILY_CACHE)
        if c.get("date") == str(today):
            cache = c
    except Exception:
        pass
    todo = [s for s in symbols if s not in cache["data"] and s not in cache["tried"]]
    if todo:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for s, df in zip(todo, ex.map(lambda s: yahoo(s + ".NS", "1y", "1d"), todo)):
                if df is not None and len(df) > 60:
                    df.index = df.index.normalize()
                    cache["data"][s] = df
        cache.update(date=str(today), tried=sorted(set(cache["tried"]) | set(todo)))
        try:
            os.makedirs(os.path.dirname(DAILY_CACHE), exist_ok=True)
            pd.to_pickle(cache, DAILY_CACHE)
        except Exception as e:
            log(f"daily cache not saved: {e}")
    return cache["data"]


def hourly_prices(symbols, now):
    data = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for s, df in zip(symbols, ex.map(lambda s: yahoo(s + ".NS", "60d", "60m"), symbols)):
            df = finished_hourly(df, now)
            if df is not None and len(df) > 40:
                data[s] = df
    return data


# ------------------------------------------------------------------ message
def message(candle, new, scanned, top_n):
    t0 = candle.strftime("%H:%M")
    t1 = min(candle + dt.timedelta(hours=1), dt.datetime.combine(candle.date(), SESSION_END)).strftime("%H:%M")
    L = [f"🟢 Hilega-Milega hourly · {candle.strftime('%a %d %b')} {t0}-{t1} candle",
         f"{len(new)} buy {'opportunity' if len(new) == 1 else 'opportunities'} (1h fresh cross, daily chart agrees)"]
    ranked = sorted(new, key=lambda f: -(f["roc63_pct"] if f["roc63_pct"] is not None else -1e9))
    for i, f in enumerate(ranked[:top_n], 1):
        roc = f"3M {f['roc63_pct']:+.0f}%" if f["roc63_pct"] is not None else "3M n/a"
        L.append(f"{i}. {f['symbol']} {f['price']:,} · 1h RSI {f['h_rsi']:.0f} · 1D RSI {f['d_rsi']:.0f} · {roc}")
    rest = ranked[top_n:]
    if rest:
        L.append("Also: " + ", ".join(f["symbol"] for f in rest))
    L.append(f"Scanned {scanned} F&O stocks. Watch-list only, no order placed: in the 2024-26 backtest these "
             "signals lagged NIFTY on average.")
    return "\n".join(L)


# ------------------------------------------------------------------ main
def main():
    _load_env()
    if _env("HMH_ENABLED", "1") == "0":
        log("HMH_ENABLED=0: hourly scan is off")
        return 0
    dry = _env("HMH_DRY_RUN", "0") == "1"
    realert = int(_env("HMH_REALERT_DAYS", "5"))
    top_n = int(_env("HMH_TOP", "5"))
    now = (dt.datetime.strptime(os.environ["HMH_NOW"], "%Y-%m-%d %H:%M") if os.environ.get("HMH_NOW")
           else dt.datetime.now(IST).replace(tzinfo=None))
    candle = last_finished_candle(now)
    if candle is None:
        log(f"{now:%H:%M}: no hourly candle has finished yet today")
        return 0
    st = load_state()
    ckey = candle.strftime("%Y-%m-%d %H:%M")
    if st.get("candle") == ckey and not dry:
        log(f"candle {ckey} already scanned")
        return 0
    fno, src = fetch_fno_list(st)
    if src.startswith("NSE"):
        st["fno_list"], st["fno_list_date"] = fno, now.strftime("%Y-%m-%d")
    t0 = time.time()
    today = now.date()
    H = hourly_prices(fno, now)
    # holiday / no data today: nothing finished today in Yahoo's candles
    fresh = {s: df for s, df in H.items() if df.index[-1] == candle}
    if not fresh:
        log(f"no stock has a finished {ckey} candle in Yahoo's data (holiday, or data late): nothing to do")
        return 0
    D = daily_prices(sorted(fresh), today)
    new, skipped = [], []
    for s in sorted(fresh):
        if s not in D:
            continue
        f = check(fresh[s], D[s], today)
        if not f:
            continue
        last = st["last_alert"].get(s)
        f.update(symbol=s, candle=ckey, time=now.strftime("%Y-%m-%d %H:%M"))
        if last and trading_days_between(last, today) < realert:
            skipped.append(s)
            continue
        f["note"] = (f"1h RSI {f['h_rsi']} > green {f['h_green']} & red {f['h_red']}; "
                     f"1D RSI {f['d_rsi']} > {f['d_green']} & {f['d_red']}")
        new.append(f)
    log(f"{ckey}: {len(fresh)} stocks with this candle, {len(new)} new buys, "
        f"{len(skipped)} repeats skipped ({', '.join(skipped) or '-'}), {time.time() - t0:.0f}s")
    st.update(updated=now.strftime("%Y-%m-%d %H:%M"), candle=ckey, scanned=len(fresh),
              note="" if src.startswith("NSE") else src)
    # dashboard "signals" = today's buys so far (newest first); history keeps the last HISTORY_KEEP
    st["history"] = (sorted(new, key=lambda f: f["symbol"]) + st.get("history", []))[:HISTORY_KEEP]
    st["signals"] = [h for h in st["history"] if h["time"][:10] == now.strftime("%Y-%m-%d")]
    for f in new:
        st["last_alert"][f["symbol"]] = str(today)
    if new:
        msg = message(candle, new, len(fresh), top_n)
        log("\n" + msg + "\n")
    if dry:
        log("HMH_DRY_RUN: no Telegram, state not saved")
        return 0
    save_state(st)
    if new and _env("HMH_TELEGRAM", "1") != "0":
        import notify
        notify.send("", msg, loud=False, retry=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
