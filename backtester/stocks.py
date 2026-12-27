"""Daily-bar swing backtest for stocks/ETFs: signals at the close, orders at the next open.

Prices: CSV with sym,date,open,high,low,close,volume. Universe (optional): JSON
{"YYYY-MM-DD": [symbols]} so only symbols on the list at that time can be bought.
"""
import json

import pandas as pd

from .core import delivery_charges


def load(prices, universe=None, renames=None):
    d = pd.read_csv(prices, parse_dates=["date"]).drop_duplicates(["sym", "date"])
    P = {k: d.pivot(index="date", columns="sym", values=k) for k in ["open", "high", "low", "close", "volume"]}
    P["index"] = P["close"]["NSEI"].ffill() if "NSEI" in P["close"] else None
    for k in ["open", "high", "low", "close", "volume"]:
        P[k] = P[k].drop(columns=["NSEI"], errors="ignore")
    close = P["close"]
    allowed = pd.DataFrame(True, index=close.index, columns=close.columns)
    if universe:
        U = json.load(open(universe))
        R = json.load(open(renames)) if renames else {}
        allowed[:] = False
        keys = sorted(U)
        for i, k in enumerate(keys):
            until = keys[i + 1] if i + 1 < len(keys) else "2100-01-01"
            cols = [c for c in {R.get(x, x) for x in U[k]} if c in close.columns]
            allowed.loc[(close.index >= k) & (close.index < until), cols] = True
    P["allowed"] = allowed
    return P


def run(s, P, slip=0.0, start="2016-01-01", end="2099-12-31"):
    """s: entry(P), exit(P), rank(P) frames; stop, target (fractions); max_positions; capital."""
    O, H, L, C = P["open"], P["high"], P["low"], P["close"]
    entry = s["entry"](P).fillna(False) & P["allowed"]
    leave = s["exit"](P).fillna(False) if s.get("exit") else entry & False
    rank = s["rank"](P) if s.get("rank") else C * P["volume"]
    stop, target, slots = s.get("stop"), s.get("target"), s["max_positions"]
    cash, held, trades, equity = float(s["capital"]), {}, [], {}
    dates = C.index[(C.index >= start) & (C.index <= end)]
    prev = None

    def sell(sym, price, date, why):
        nonlocal cash
        p = held.pop(sym)
        px = price * (1 - slip)
        ch = delivery_charges(p["price"], px, p["qty"], s.get("dp_charge", True))
        cash += px * p["qty"] - ch
        trades.append(dict(sym=sym, entry_date=p["date"].date(), exit_date=date.date(), qty=p["qty"],
                           entry=p["price"], exit=px, gross=(px - p["price"]) * p["qty"], charges=ch,
                           net=(px - p["price"]) * p["qty"] - ch, reason=why))

    for d in dates:
        o, h, low, c = O.loc[d], H.loc[d], L.loc[d], C.loc[d]
        if prev is not None:
            for sym in [x for x in held if pd.notna(o[x]) and leave.at[prev, x]]:
                sell(sym, o[sym], d, "exit signal")
            worth = cash + sum(p["qty"] * p["mark"] for p in held.values())
            picks = entry.loc[prev]
            for sym in rank.loc[prev][picks[picks].index].sort_values(ascending=False).index:
                if len(held) >= slots:
                    break
                if sym in held or pd.isna(o[sym]):
                    continue
                px = o[sym] * (1 + slip)
                qty = int(min(worth / slots, cash * 0.995) // px)
                if qty > 0:
                    cash -= px * qty
                    held[sym] = dict(date=d, price=px, qty=qty, mark=px)
        for sym in list(held):
            if pd.isna(c[sym]):
                continue
            p = held[sym]
            if stop and low[sym] <= p["price"] * (1 - stop):
                sell(sym, min(p["price"] * (1 - stop), o[sym]), d, "stop loss")
            elif target and h[sym] >= p["price"] * (1 + target) and p["date"] != d:
                sell(sym, max(p["price"] * (1 + target), o[sym]), d, "target")
            else:
                p["mark"] = c[sym]
        equity[d] = cash + sum(p["qty"] * p["mark"] for p in held.values())
        prev = d
    if len(dates):
        for sym in list(held):     # value open positions at the last close
            sell(sym, held[sym]["mark"], dates[-1], "open at end")
        equity[dates[-1]] = cash
    eq = pd.Series(equity)
    daily = eq.diff()
    daily.iloc[0] = eq.iloc[0] - s["capital"]
    daily.index = daily.index.date
    return daily, pd.DataFrame(trades)
