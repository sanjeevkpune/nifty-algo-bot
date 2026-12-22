#!/usr/bin/env python3
"""
hourly_pnl.py  --  one Telegram message every hour (10:15 to 15:15 IST, Mon-Fri) with the P&L of every
option strategy that has a trade today, paper and live, in one place.

It only READS the files the bots already write, plus one AngelOne LTP call (shared session) for the
open legs, so it can never disturb a bot:
  Adaptive Strangle            run_lock_<date>_<live|paper>.json
  Lemonn v3 / v4 on AngelOne   state/lemonn_ao_v3_<yyyymmdd>.json, state/lemonn_ao_v4_<yyyymmdd>.json
  Sunshine & Sunset            sunshine_sunset/state/sns_<yyyymmdd>.json
  MACD Heikin-Ashi v2          state/macd_v2_<yyyymmdd>.json (positional; written by that bot)
  SAHI BTST option buying      state/sahi_btst_<yyyymmdd>.json (positional; written by that bot)
  45-21 DTE NIFTY strangle     state/s45_<yyyymmdd>.json (positional; written by that bot)
  ORB Retest credit spread     state/orb_retest_<yyyymmdd>.json (intraday; written by that bot)
  Option buyers CE3 / PE3 / CE5 state/ob_ce3_<yyyymmdd>.json ... (intraday; option_buy/option_buy_bot.py)
  62.5 BTST option buying      state/btst625_<yyyymmdd>.json (positional; btst625/btst625_bot.py)

Per strategy: realised today + open (mark-to-market at the last price) = total, before charges
(Lemonn v3 and v4: after estimated charges).
Nothing is sent when no strategy has a trade today (quiet hours stay quiet).

Usage:  python3 hourly_pnl.py            send now
        python3 hourly_pnl.py --print    print only
Settings (config.env, optional): HOURLY_PNL=0 switches it off.
"""
import argparse
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

import live_ledger

HERE = os.path.dirname(os.path.abspath(__file__))
IST = ZoneInfo("Asia/Kolkata")


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def inr(x):
    return f"{'+' if x >= 0 else '-'}₹{abs(x):,.0f}"


# ------------------------------------------------------------------ what each bot holds
# A book: {"name", "mode" (LIVE/PAPER), "realised", "legs": [{exch, token, symbol, side, qty, entry, last}],
#          "open_pnl" (only when the bot reports it itself)}
def adaptive_book(day):
    for mode in ("live", "paper"):
        st = read_json(os.path.join(HERE, f"run_lock_{day}_{mode}.json"))
        if not st or "legs" not in st:
            continue
        legs = [{"exch": "NFO", "token": str(l.get("token")), "symbol": l.get("symbol"), "side": l.get("side"),
                 "qty": int(l.get("qty") or 0), "entry": float(l.get("entry_px") or 0), "last": None}
                for l in st["legs"] if l.get("active")]
        return {"name": "🟠 Adaptive Strangle", "mode": "PAPER" if st.get("paper", mode == "paper") else "LIVE",
                "realised": float(st.get("realized") or 0), "legs": legs}
    return None


def lemonn_book(day, fname, name):
    st = read_json(os.path.join(os.environ.get("LEMONN_STATE_DIR", os.path.join(HERE, "state")), fname))
    if not st or not st.get("legs"):
        return None
    exch = st.get("exch", "NFO")
    legs = [{"exch": exch, "token": str(l.get("token")), "symbol": l.get("symbol"), "side": l.get("side"),
             "qty": int(l.get("qty") or 0), "entry": float(l.get("entry_px") or 0), "last": None}
            for l in st["legs"] if l.get("active")]
    return {"name": name, "mode": "PAPER" if st.get("paper", True) else "LIVE",
            "realised": float(st.get("realized_pnl") or 0), "legs": legs,
            "charges": live_ledger.legs_charges(st["legs"], exch)}   # reports deduct this; pm_gate.py does not


def sns_book(day):
    st = read_json(os.path.join(os.environ.get("SNS_STATE_DIR") or os.path.join(HERE, "sunshine_sunset", "state"),
                             f"sns_{day:%Y%m%d}.json"))
    if not st or not st.get("sessions"):
        return None
    realised, legs = 0.0, []
    for s in st["sessions"].values():
        for l in (s.get("legs") or {}).values():
            if l.get("entry") is None:
                continue
            sign = 1 if l.get("side") == "BUY" else -1
            if l.get("exit") is not None:
                realised += (l["exit"] - l["entry"]) * l["qty"] * sign
            else:
                legs.append({"exch": st.get("exch", "NFO"), "token": str(l.get("token")), "symbol": l.get("symbol"),
                             "side": l.get("side"), "qty": int(l.get("qty") or 0), "entry": float(l["entry"]),
                             "last": l.get("last")})
    if not legs and not realised:
        return None
    return {"name": "🌞 Sunshine & Sunset", "mode": str(st.get("mode", "PAPER")).upper(),
            "realised": realised, "legs": legs}


def macd_book(day):
    st = read_json(os.path.join(HERE, "state", f"macd_v2_{day:%Y%m%d}.json"))
    if not st:
        return None
    legs = [{"exch": "NFO", "token": str(l.get("token", "")), "symbol": l.get("symbol"), "side": l.get("side"),
             "qty": int(l.get("qty") or 0), "entry": float(l.get("entry_price") or 0), "last": l.get("ltp")}
            for l in st.get("legs") or [] if l.get("active", True)]
    if not legs and not st.get("realized_pnl"):
        return None
    b = {"name": "📈 MACD Heikin-Ashi v2", "mode": "PAPER" if st.get("paper", True) else "LIVE",
         "realised": float(st.get("realized_pnl") or 0), "legs": legs}
    if st.get("unrealized_pnl") is not None:
        b["open_pnl"] = float(st["unrealized_pnl"])
    return b


def sahi_book(day, fname=None, name="🚀 SAHI BTST"):
    """SAHI BTST option buys (state/sahi_btst_<yyyymmdd>.json, written by sahi_btst/sahi_btst_bot.py). Positional:
    a buy from yesterday is still open in the morning, so the file's open P&L (net of charges) is used."""
    st = read_json(os.path.join(HERE, "state", fname or f"sahi_btst_{day:%Y%m%d}.json"))
    if not st:
        return None
    legs = [{"exch": l.get("exch") or "NFO", "token": str(l.get("token", "")), "symbol": l.get("symbol"), "side": "BUY",
             "qty": int(l.get("qty") or 0), "entry": float(l.get("entry_price") or 0), "last": l.get("ltp")}
            for l in st.get("legs") or [] if l.get("active", True)]
    if not legs and not st.get("realized_pnl"):
        return None
    b = {"name": name, "mode": "PAPER" if st.get("paper", True) else "LIVE",
         "realised": float(st.get("realized_pnl") or 0), "legs": legs}
    if st.get("unrealized_pnl") is not None:
        b["open_pnl"] = float(st["unrealized_pnl"])
    return b


def s45_book(day):
    """45-21 DTE NIFTY strangle (state/s45_<yyyymmdd>.json, written by strangle_45_21/strangle_45_21_bot.py).
    Positional for weeks: the file's open P&L (whole position, net of charges) is used."""
    st = read_json(os.path.join(HERE, "state", f"s45_{day:%Y%m%d}.json"))
    if not st:
        return None
    legs = [{"exch": "NFO", "token": str(l.get("token", "")), "symbol": l.get("symbol"), "side": "SELL",
             "qty": int(l.get("qty") or 0), "entry": float(l.get("entry_price") or 0), "last": l.get("ltp")}
            for l in st.get("legs") or [] if l.get("active", True)]
    if not legs and not st.get("realized_pnl"):
        return None
    b = {"name": "📐 45-21 DTE Strangle", "mode": "PAPER" if st.get("paper", True) else "LIVE",
         "realised": float(st.get("realized_pnl") or 0), "legs": legs}
    if st.get("unrealized_pnl") is not None:
        b["open_pnl"] = float(st["unrealized_pnl"])
    return b


def orb_book(day):
    """ORB Retest credit spread (state/orb_retest_<yyyymmdd>.json, written by orb_retest/orb_retest_bot.py).
    Intraday: the short and the hedge leg of today's spread, open P&L from the file (net of charges)."""
    st = read_json(os.path.join(HERE, "state", f"orb_retest_{day:%Y%m%d}.json"))
    if not st:
        return None
    legs = [{"exch": "NFO", "token": str(l.get("token", "")), "symbol": l.get("symbol"), "side": l.get("side"),
             "qty": int(l.get("qty") or 0), "entry": float(l.get("entry_px") or 0), "last": l.get("ltp")}
            for l in st.get("legs") or [] if l.get("active", True)]
    if not legs and not st.get("realized_pnl"):
        return None
    b = {"name": "🎯 ORB Retest", "mode": "PAPER" if st.get("paper", True) else "LIVE",
         "realised": float(st.get("realized_pnl") or 0), "legs": legs}
    if legs and st.get("unrealized_pnl") is not None:
        b["open_pnl"] = float(st["unrealized_pnl"])
    return b


def ob_book(day, sid, name):
    """One option-buying strategy of option_buy/option_buy_bot.py (state/ob_<sid>_<yyyymmdd>.json). Intraday BUYs."""
    st = read_json(os.path.join(HERE, "state", f"ob_{sid}_{day:%Y%m%d}.json"))
    if not st:
        return None
    legs = [{"exch": "NFO", "token": str(l.get("token", "")), "symbol": l.get("symbol"), "side": "BUY",
             "qty": int(l.get("qty") or 0), "entry": float(l.get("entry_px") or 0), "last": l.get("ltp")}
            for l in st.get("legs") or [] if l.get("active", True)]
    if not legs and not st.get("realized_pnl"):
        return None
    b = {"name": name, "mode": "PAPER" if st.get("paper", True) else "LIVE",
         "realised": float(st.get("realized_pnl") or 0), "legs": legs}
    if legs and st.get("unrealized_pnl") is not None:
        b["open_pnl"] = float(st["unrealized_pnl"])
    return b


def b62_book(day):
    """62.5 BTST (state/btst625_<yyyymmdd>.json, SAHI engine, same file format as sahi_book)."""
    b = sahi_book(day, f"btst625_{day:%Y%m%d}.json", "🌙 62.5 BTST")
    return b


OB_BOOKS = (("ce3", "📈 CE buy 3-min"), ("pe3", "📉 PE buy 3-min"), ("ce5", "⚡ CE buy 5-min"))


def books(day):
    out = [adaptive_book(day),
           lemonn_book(day, f"lemonn_ao_v3_{day:%Y%m%d}.json", "🔷 Lemonn v3 Dual-Session"),
           lemonn_book(day, f"lemonn_ao_v4_{day:%Y%m%d}.json", "🟣 Lemonn v4 Sideways"),
           sns_book(day), macd_book(day), sahi_book(day), s45_book(day), orb_book(day), b62_book(day)] + \
        [ob_book(day, sid, name) for sid, name in OB_BOOKS]
    return [b for b in out if b and (b["legs"] or b["realised"])]


# ------------------------------------------------------------------ prices
def angel_ltp(legs):
    """{token: ltp} for the open legs from AngelOne (shared session). {} if it cannot be read."""
    want = {}
    for l in legs:
        if l["token"]:
            want.setdefault(l["exch"], set()).add(l["token"])
    if not want:
        return {}
    try:
        sys.path.insert(0, HERE)
        import ao_session
        smart = ao_session.connect("hourly P&L", log=lambda m: None, wait=False)
        out = {}
        for exch, toks in want.items():
            toks = sorted(toks)
            for i in range(0, len(toks), 50):
                res = smart.getMarketData("LTP", {exch: toks[i:i + 50]}) or {}
                for q in (res.get("data") or {}).get("fetched") or []:
                    if q.get("ltp"):
                        out[str(q.get("symbolToken"))] = float(q["ltp"])
        return out
    except Exception as e:
        print(f"LTP read failed: {e}")
        return {}


# ------------------------------------------------------------------ message
def build_message(now, bks, prices):
    lines = [f"⏱️ HOURLY P&L · {now:%a %d-%b %H:%M} (v3 and v4 after charges, others before)", ""]
    totals = {"LIVE": 0.0, "PAPER": 0.0}
    for b in bks:
        if "open_pnl" in b:
            open_pnl, unpriced = b["open_pnl"], 0
        else:
            open_pnl, unpriced = 0.0, 0
            for l in b["legs"]:
                px = prices.get(l["token"]) or l.get("last")
                if not px:
                    unpriced += 1
                    continue
                open_pnl += (px - l["entry"]) * l["qty"] * (1 if l["side"] == "BUY" else -1)
        realised = b["realised"] - b.get("charges", 0.0)          # v3 / v4 carry their charges
        total = realised + open_pnl
        totals[b["mode"] if b["mode"] in totals else "PAPER"] += total
        state = f"{len(b['legs'])} open leg{'s' if len(b['legs']) != 1 else ''}" if b["legs"] else "flat"
        lines.append(f"{b['name']} [{b['mode']}]: {inr(total)}  ({state}; booked {inr(realised)}"
                     + (f", open {inr(open_pnl)}" if b["legs"] else "") + ")"
                     + (f"\n   ⚠️ no price for {unpriced} leg(s): open P&L incomplete" if unpriced else ""))
    lines += ["", f"Total now: LIVE {inr(totals['LIVE'])} | PAPER {inr(totals['PAPER'])}"]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print", dest="print_only", action="store_true", help="print only, do not send")
    ap.add_argument("--date", help="YYYY-MM-DD (testing; default today IST)")
    a = ap.parse_args()
    if os.environ.get("HOURLY_PNL", "1").strip() == "0":
        return print("HOURLY_PNL=0: switched off")
    now = dt.datetime.now(IST)
    day = dt.date.fromisoformat(a.date) if a.date else now.date()
    bks = books(day)
    if not bks:
        return print(f"{now:%H:%M}: no strategy has a trade today; nothing sent")
    prices = angel_ltp([l for b in bks if "open_pnl" not in b for l in b["legs"]])
    msg = build_message(now, bks, prices)
    print(msg)
    if a.print_only:
        return
    try:
        import notify
        notify.send("", msg, loud=False)
    except Exception as e:
        print(f"Telegram error: {e}")


if __name__ == "__main__":
    main()
