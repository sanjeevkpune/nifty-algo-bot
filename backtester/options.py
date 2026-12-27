"""Index option backtest on 1-minute bars: intraday or overnight, any number of legs.

Data: <root>/underlying=<INDEX>/year=YYYY/month=MM/*.parquet with columns
date, ts, expiry, strike, right, open, high, low, close, spot. Bars are stamped at their start.
"""
import datetime as dt
import glob
import os

import pandas as pd

from .core import option_charges

LOT = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}   # today's lot sizes, used for every year
STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
COLS = ["date", "ts", "expiry", "strike", "right", "open", "high", "low", "close", "spot"]


def days(root, index, start, end):
    """Yield (date, frame of that day's bars), one month file at a time."""
    files = sorted(glob.glob(os.path.join(root, f"underlying={index}", "year=*", "month=*", "*.parquet")))
    if not files:
        raise SystemExit(f"No parquet files for {index} under {root}")
    months = {}
    for f in files:
        y, m = int(f.split("year=")[1][:4]), int(f.split("month=")[1][:2])
        months.setdefault((y, m), []).append(f)
    for (y, m), fs in sorted(months.items()):
        if (y, m) < (start.year, start.month) or (y, m) > (end.year, end.month):
            continue
        df = pd.concat([pd.read_parquet(f, columns=COLS) for f in fs])
        for col in ("date", "expiry"):
            df[col] = pd.to_datetime(df[col]).dt.date
        df["t"] = pd.to_datetime(df["ts"]).dt.strftime("%H:%M")
        for d, g in df.groupby("date"):
            if start <= d <= end:
                yield d, g


def _pick(chain, leg, index):
    """Strike for a leg from the entry-minute chain (one row per strike/right), or None."""
    side = chain[chain["right"] == leg["right"]]
    if side.empty:
        return None
    kind, val = leg["strike"]
    if kind == "atm":          # val = strikes out of the money (negative = in the money)
        atm = round(side["spot"].iloc[0] / STEP[index]) * STEP[index]
        want = atm + val * STEP[index] * (1 if leg["right"] == "CE" else -1)
        hit = side[side["strike"] == want]
        return None if hit.empty else hit.iloc[0]
    target = val * side["spot"].iloc[0] / 100 if kind == "premium_pct" else val
    gap = (side["open"] - target).abs()
    best = side.loc[gap.idxmin()]
    return best if gap.min() <= target * leg.get("band", 0.2) else None


def _walk(pos, bars, day_index, is_entry_day, s):
    """Advance every open or waiting leg through one day's bars."""
    last_day = day_index == (1 if s.get("exit_next_day") else 0)
    times = sorted({t for p in pos for t in bars.get(p["key"], {})})
    for t in times:
        if is_entry_day and t < s["entry"]:
            continue
        if last_day and t >= s["exit"]:
            break
        for p in pos:
            bar = bars.get(p["key"], {}).get(t)
            if p["done"] or bar is None:
                continue
            o, h, low, c = bar
            p["last"] = c
            leg, long = p["leg"], p["leg"]["side"] == "buy"
            if p["entry"] is None:
                if not is_entry_day or t > s.get("last_entry", s["exit"] if not s.get("exit_next_day") else "15:24"):
                    continue
                trig = leg.get("trigger")
                if trig is None:
                    p["entry"] = o
                elif trig >= 1 and h >= p["ref"] * trig:
                    p["entry"] = max(p["ref"] * trig, o)
                elif trig < 1 and low <= p["ref"] * trig:
                    p["entry"] = min(p["ref"] * trig, o)
                else:
                    continue
                p["entry_time"], p["best"] = t, p["entry"]
                if trig is not None:
                    continue          # the order of prices inside the entry bar is unknown
            up = 1 if long else -1
            levels = []
            if leg.get("sl") is not None:
                levels.append((p["entry"] * (1 - up * leg["sl"]), "stop loss"))
            if leg.get("trail") is not None:
                levels.append((p["best"] * (1 - up * leg["trail"]), "trailing stop"))
            hit = None
            for level, why in sorted(levels, reverse=long):
                if (low <= level) if long else (h >= level):
                    hit = (min(level, o) if long else max(level, o), why)   # a gap fills worse
                    break
            if hit is None and leg.get("target") is not None:
                level = p["entry"] * (1 + up * leg["target"])
                if (h >= level) if long else (low <= level):
                    hit = (level, "target")
            if hit:
                p.update(exit=hit[0], reason=hit[1], exit_time=t, done=True)
            p["best"] = max(p["best"], h) if long else min(p["best"], low)
        live = [p for p in pos if p["entry"] is not None]
        if live and (s.get("day_sl") or s.get("day_target")):
            mtm = sum((p["exit" if p["done"] else "last"] - p["entry"]) * p["qty"]
                      * (1 if p["leg"]["side"] == "buy" else -1) for p in live)
            why = ("day stop loss" if s.get("day_sl") and mtm <= -s["day_sl"] else
                   "day target" if s.get("day_target") and mtm >= s["day_target"] else None)
            if why:
                for p in pos:
                    if not p["done"] and p["entry"] is not None:
                        p.update(exit=p["last"], reason=why, exit_time=t)
                    p["done"] = True
                return
    if last_day:
        for p in pos:
            if not p["done"] and p["entry"] is not None:
                bar = bars.get(p["key"], {})
                later = [k for k in bar if k >= s["exit"]]
                price = bar[min(later)][0] if later else p["last"]
                p.update(exit=price, reason="exit time", exit_time=s["exit"])
            p["done"] = True


def run(s, root, start="2019-01-01", end="2099-12-31"):
    """Return (raw trades before slippage, all trading dates)."""
    index = s["index"]
    start, end = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    trades, dates, carried = [], [], []
    for d, g in days(root, index, start, end):
        dates.append(d)
        bars_cache = {}

        def bars_for(keys):
            for k in keys:
                if k not in bars_cache:
                    x = g[(g["expiry"] == k[0]) & (g["strike"] == k[1]) & (g["right"] == k[2])]
                    bars_cache[k] = dict(zip(x["t"], zip(x["open"], x["high"], x["low"], x["close"])))
            return bars_cache

        if carried:
            _walk(carried, bars_for([p["key"] for p in carried]), 1, False, s)
            for p in carried:
                _close(p, d, trades)
            carried = []
        if s.get("weekdays") is not None and d.weekday() not in s["weekdays"]:
            continue
        first = s.get("min_dte", 0)
        expiries = sorted(e for e in g["expiry"].unique() if (e - d).days >= first)
        if not expiries or (s.get("max_dte") is not None and (expiries[0] - d).days > s["max_dte"]):
            continue
        ref_t = s.get("ref_time", s["entry"])
        chain = g[(g["expiry"] == expiries[0]) & (g["t"] == ref_t)]
        pos = []
        for leg in s["legs"]:
            row = _pick(chain, leg, index)
            if row is None:
                continue
            pos.append(dict(leg=leg, key=(expiries[0], row["strike"], leg["right"]), ref=row["open"],
                            qty=leg.get("lots", 1) * LOT[index], entry=None, done=False,
                            entry_date=d, index=index))
        if not pos or (s.get("all_legs") and len(pos) < len(s["legs"])):
            continue
        _walk(pos, bars_for([p["key"] for p in pos]), 0, True, s)
        if s.get("exit_next_day"):
            carried = [p for p in pos if p["entry"] is not None]
            for p in [p for p in carried if p["done"]]:
                _close(p, d, trades)
            carried = [p for p in carried if not p["done"]]
        else:
            for p in pos:
                _close(p, d, trades)
    return pd.DataFrame(trades), dates


def _close(p, d, trades):
    if p["entry"] is None:
        return
    trades.append(dict(entry_date=p["entry_date"], entry_time=p["entry_time"], exit_date=d,
                       exit_time=p["exit_time"], index=p["index"], side=p["leg"]["side"], right=p["key"][2],
                       strike=p["key"][1], expiry=p["key"][0], qty=p["qty"], entry=p["entry"],
                       exit=p["exit"], reason=p["reason"]))


def price(raw, dates, slip):
    """Apply slippage (fraction per side) and charges."""
    t = raw.copy()
    long = t["side"] == "buy"
    buy = t["entry"].where(long, t["exit"]) * (1 + slip)
    sell = t["exit"].where(long, t["entry"]) * (1 - slip)
    t["gross"] = (sell - buy) * t["qty"]
    t["charges"] = [option_charges(b, s, q, d, i) for b, s, q, d, i in
                    zip(buy, sell, t["qty"], t["exit_date"], t["index"])]
    t["net"] = t["gross"] - t["charges"]
    daily = t.groupby("exit_date")["net"].sum().reindex(dates, fill_value=0.0)
    return daily, t
