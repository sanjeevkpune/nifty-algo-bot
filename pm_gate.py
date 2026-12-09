"""
pm_gate.py  --  "skip the afternoon straddle when the day is already green" (9 Dec 2026, user).

Used by Lemonn v3 dual-session (AngelOne) and Sunshine & Sunset just before their AFTERNOON session
(v3: before the 14:16 NIFTY / 13:35 SENSEX hedges; Sunshine & Sunset: before the 14:26 NIFTY / 13:34 SENSEX
hedges). It adds up today's P&L of the four intraday option bots, in the same mode (LIVE or PAPER) as the bot
that asks:
    Adaptive Strangle + Lemonn v3 + Lemonn v4 + Sunshine & Sunset
    = booked today + open legs marked at AngelOne's last price, before charges.
If that total is >= PM_GATE_MIN_PNL (default Rs 0), the afternoon session is NOT traded (Telegram says so).
Positional bots (MACD, SAHI, 45-21 strangle) are not counted.

Why (backtest, minute replay on own 1-min data Jan 2022 - Oct 2026, 3 lots each, before charges):
    do nothing Rs 16.56L, max DD -90k
    skip v3 PM + Sunshine PM when the day is >= 0 at their entry: +Rs 1.38L (+1.31L since Sep 2025), DD -74k
    (lost in 2023 -5k and 2024 -36k; won 2022, 2025, 2026). Every "lock the day's profit after 2 pm" rule lost
    money (-0.17L to -2.8L). The afternoon straddles earn well after a red morning, about nothing after a green one.
    Files: D:\\AI trading algo bot\\YouTube strategies\\Afternoon Lock\\.

If an open leg of a counted bot cannot be priced, the gate cannot decide and the session is traded as before
(fail-open = the old rules), with a note.

Settings (config.env, optional):
    PM_GATE=0              switch the gate off (both bots trade every afternoon as before)
    PM_GATE_MIN_PNL=0      skip the afternoon when today's combined P&L is at or above this (Rs)
"""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

CONFIG_ENV_PATH = "/etc/trade-config/config.env"
if os.path.exists(CONFIG_ENV_PATH):
    try:
        with open(CONFIG_ENV_PATH) as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip())
    except Exception:
        pass

import hourly_pnl as hp


def enabled() -> bool:
    return os.environ.get("PM_GATE", "1").strip().lower() not in ("0", "false", "no", "off")


def min_pnl() -> float:
    try:
        return float(os.environ.get("PM_GATE_MIN_PNL", "0").strip() or 0)
    except ValueError:
        return 0.0


def intraday_books(day: dt.date, mode: str):
    """Today's books of the 4 intraday bots in this mode (LIVE / PAPER)."""
    out = [hp.adaptive_book(day),
           hp.lemonn_book(day, f"lemonn_ao_v3_{day:%Y%m%d}.json", "Lemonn v3"),
           hp.lemonn_book(day, f"lemonn_ao_v4_{day:%Y%m%d}.json", "Lemonn v4"),
           hp.sns_book(day)]
    return [b for b in out if b and b["mode"] == mode and (b["legs"] or b["realised"])]


def day_pnl(day: dt.date, mode: str, ltp_fn):
    """(total Rs or None if an open leg has no price, text with one line per bot).
    ltp_fn(exch, [tokens]) -> {token: ltp}."""
    bks = intraday_books(day, mode)
    want = {}
    for b in bks:
        for l in b["legs"]:
            if l["token"]:
                want.setdefault(l["exch"], set()).add(str(l["token"]))
    prices = {}
    for exch, toks in want.items():
        toks = sorted(toks)
        for i in range(0, len(toks), 50):
            try:
                prices.update({str(k): float(v) for k, v in (ltp_fn(exch, toks[i:i + 50]) or {}).items() if v})
            except Exception as e:
                print(f"pm_gate: LTP read failed: {e}")
    total, parts, missing = 0.0, [], 0
    for b in bks:
        open_pnl = 0.0
        for l in b["legs"]:
            px = prices.get(str(l["token"])) or l.get("last")
            if not px:
                missing += 1
                continue
            open_pnl += (float(px) - l["entry"]) * l["qty"] * (1 if l["side"] == "BUY" else -1)
        t = b["realised"] + open_pnl
        total += t
        parts.append(f"{b['name']} {hp.inr(t)}")
    text = " · ".join(parts) if parts else "no intraday trades yet"
    return (None if missing else total), text


def skip_afternoon(day: dt.date, mode: str, ltp_fn, who: str = ""):
    """(skip, reason). skip=True -> do not trade the afternoon session."""
    if not enabled():
        return False, "PM_GATE=0: gate off"
    total, text = day_pnl(day, mode, ltp_fn)
    floor = min_pnl()
    if total is None:
        return False, f"day P&L unknown (an open leg has no price), afternoon traded as usual [{text}]"
    if total >= floor:
        return True, (f"day already green: intraday bots {hp.inr(total)} >= {hp.inr(floor)} "
                      f"(rule 9 Dec 2026) [{text}]")
    return False, f"day {hp.inr(total)} < {hp.inr(floor)}: afternoon traded [{text}]"
