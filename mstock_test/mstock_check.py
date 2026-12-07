#!/usr/bin/env python3
"""
mstock_check.py  --  READ-ONLY m.Stock connectivity check. Places no order, ever.

Steps (each prints OK / FAIL, the result goes to Telegram with --telegram):
  1. settings present in /etc/trade-config/mstock.env (MSTOCK_API_KEY, MSTOCK_CLIENT_CODE, MSTOCK_PASSWORD,
     MSTOCK_TOTP_SECRET)
  2. login: password + TOTP -> today's token (cached, so running this again does not log in again)
  3. funds (fund summary)
  4. scrip master: NIFTY / SENSEX / BANKNIFTY options found, nearest expiry, lot size
  5. LTP of NIFTY, SENSEX, India VIX and the NIFTY ATM CE/PE of the nearest expiry
  6. 1-minute candles of NIFTY for today (or the last trading day)
  7. margin for a 1-lot NIFTY ATM short straddle (raw answer printed, the field meaning is not yet confirmed)
  8. order book and positions readable

Usage:  python3 mstock_test/mstock_check.py [--telegram] [--raw]
"""
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

import mstock_broker as mb  # noqa: E402


def main(argv):
    tg = "--telegram" in argv
    raw = "--raw" in argv
    lines, ok_all = [], True

    def rep(ok, text):
        nonlocal ok_all
        ok_all &= bool(ok)
        line = ("✅ " if ok else "❌ ") + text
        lines.append(line)
        print(line, flush=True)

    mb.load_env_file()
    mb.load_env_file("/etc/trade-config/config.env")   # Telegram settings
    b = mb.MStockBroker(state_dir=os.path.join(REPO, "state"))
    miss = [k for k in ("MSTOCK_API_KEY", "MSTOCK_CLIENT_CODE", "MSTOCK_PASSWORD", "MSTOCK_TOTP_SECRET")
            if not os.environ.get(k)]
    rep(not miss, "settings present" if not miss else "missing settings: " + ", ".join(miss))
    if miss:
        return finish(lines, ok_all, tg)
    try:
        b.login()
        rep(True, "login (password + TOTP)")
    except Exception as e:
        rep(False, f"login: {e}")
        return finish(lines, ok_all, tg)

    f = b.funds()
    rep(f is not None, f"funds available: ₹{f:,.0f}" if f is not None else "funds unreadable")

    master = None
    try:
        master = b.load_index_master()
        for name in ("NIFTY", "SENSEX", "BANKNIFTY"):
            opts = [o for o in master["options"] if o["name"] == name]
            if opts:
                exp = min(o["expiry"] for o in opts)
                lot = next(o["lot"] for o in opts if o["expiry"] == exp)
                rep(True, f"scrip master {name}: {len(opts)} options, nearest expiry {exp}, lot {lot}")
            else:
                rep(False, f"scrip master {name}: no options found (rows read: {master.get('rows_total')})")
    except Exception as e:
        rep(False, f"scrip master: {e}")

    spot = b.ltp(*mb.SPOT["NIFTY"][:1], [mb.SPOT["NIFTY"][1]]).get(mb.SPOT["NIFTY"][1])
    sx = b.ltp("BSE", [mb.SPOT["SENSEX"][1]]).get(mb.SPOT["SENSEX"][1])
    vix = b.ltp(mb.VIX[0], [mb.VIX[1]]).get(mb.VIX[1])
    rep(bool(spot), f"NIFTY LTP {spot}")
    rep(bool(sx), f"SENSEX LTP {sx}")
    rep(bool(vix), f"India VIX {vix}")

    atm = None
    if master and spot:
        opts = [o for o in master["options"] if o["name"] == "NIFTY"]
        exp = min(o["expiry"] for o in opts) if opts else None
        k = round(spot / 50) * 50
        atm = {o["opt"]: o for o in opts if o["expiry"] == exp and abs(o["strike"] - k) < 0.01}
        if len(atm) == 2:
            px = b.ltp("NFO", [atm["CE"]["token"], atm["PE"]["token"]])
            rep(len(px) == 2, f"NIFTY {k:.0f} CE {px.get(atm['CE']['token'])} / PE {px.get(atm['PE']['token'])} ({exp})")
        else:
            rep(False, f"NIFTY ATM {k} options not found for {exp}")

    now = mb.now_ist()
    day = now.date()
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    if now.hour < 9 or (now.hour == 9 and now.minute < 20):
        day -= dt.timedelta(days=1)
        while day.weekday() >= 5:
            day -= dt.timedelta(days=1)
    c = b.candles("NSE", mb.SPOT["NIFTY"][1], "ONE_MINUTE",
                  dt.datetime.combine(day, dt.time(9, 15)), dt.datetime.combine(day, dt.time(15, 30)))
    rep(bool(c), f"NIFTY 1-min candles {day}: {len(c)} bars"
        + (f", first {c[0]['t']:%H:%M} close {c[0]['c']}, last {c[-1]['t']:%H:%M} close {c[-1]['c']}" if c else ""))

    if atm and len(atm) == 2:
        lot = atm["CE"]["lot"]
        m = b.margin([("NFO", atm["CE"]["token"], lot, "SELL"), ("NFO", atm["PE"]["token"], lot, "SELL")],
                     symbols={atm["CE"]["token"]: atm["CE"]["symbol"], atm["PE"]["token"]: atm["PE"]["symbol"]})
        rep(m is not None, f"margin 1-lot NIFTY ATM straddle: ₹{m:,.0f}" if m else "margin API gave no number")
        if raw or m is None:
            print("raw margin answer:", json.dumps(getattr(b, "last_margin_raw", None))[:1500])

    ob = b.order_book(fresh=True)
    rep(ob is not None, f"order book readable ({len(ob or [])} orders today)")
    pos = b.positions("NFO")
    rep(pos is not None, f"positions readable ({len(pos or {})} NFO intraday rows)")
    return finish(lines, ok_all, tg)


def finish(lines, ok_all, tg):
    head = ("✅ m.Stock check passed" if ok_all else "⚠️ m.Stock check: problems found") + " (read-only, no orders)"
    print(head)
    if tg:
        try:
            import notify
            notify.send("", head + "\n" + "\n".join(lines), loud=not ok_all)
        except Exception as e:
            print("telegram:", e)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
