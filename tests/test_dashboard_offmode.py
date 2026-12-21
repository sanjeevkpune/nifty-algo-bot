#!/usr/bin/env python3
"""test_dashboard_offmode.py -- offline: a LIVE trade closed while the bot was on paper stays in the live total.

22 Dec 2026: SAHI BTST's two 8 Dec LIVE buys were booked closed on 18 Dec (bot on paper). Once it was live again the
intraday figure was built from the 8 Dec LIVE row, so the Rs 22,996.72 loss dropped out of the Live total in the day.
Run:  python3 tests/test_dashboard_offmode.py        (exit code 0 = all passed)
"""
import datetime as dt
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO)
os.environ["DASH_DEMO"] = "0"
for k in ("GSHEET_ID_V2", "EKD_GSHEET_ID"):
    os.environ[k] = ""                       # never a real sheet
sys.path[:0] = [REPO, os.path.join(REPO, "dashboard")]
import server  # noqa: E402

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


HEAD = ["Date", "Mode", "Realised today ₹", "Open P&L ₹", "Realised total ₹", "Total P&L ₹", "Open now", "Lots"]
ROW8 = ["2026-12-08", "LIVE", "0", "-9823.54", "0", "-9823.54", "2", "1"]
ROW18 = ["2026-12-18", "PAPER", "0", "650.35", "19512.4", "20162.75", "3", "1"]
ROW21 = ["2026-12-21", "LIVE", "0", "-496.63", "-22996.72", "-23493.35", "2", "1"]
TRADES = [["Trade id", "Mode", "Status", "Exit (IST)", "Net P&L ₹"],
          ["a", "LIVE", "CLOSED", "2026-12-18 09:30", "-10575.39"],
          ["b", "LIVE", "CLOSED", "2026-12-18 09:30", "-12421.33"]]


def build(day, rows, book=None):
    server.today_ist = lambda: day
    server.intraday_books = lambda d: {"sb": book} if book else {}
    data = server.build({"sb_daily": [HEAD] + rows, "sb_trades": TRADES}, {})
    return data, next(s for s in data["strategies"] if s["id"] == "sb")


book = {"mode": "Live", "today": -496.63, "realised": 0.0, "open": -496.63, "open_legs": 2, "unpriced": 0}
# before the 21 Dec row is written (the case that lost the loss), and after it
for label, rows in (("before today's row", [ROW8]), ("with today's row", [ROW8, ROW18, ROW21])):
    d, s = build(dt.date(2026, 12, 21), rows, book)
    check(f"{label}: live total keeps the hand-closed loss", abs(s["live_pnl"] + 23493.35) < 0.01, s["live_pnl"])
    check(f"{label}: today is only today's move", abs(s["today"] + 496.63) < 0.01, s["today"])
d, s = build(dt.date(2026, 12, 21), [ROW8, ROW18, ROW21])
check("sheet only: today is only today's move", abs(s["today"] + 496.63) < 0.01, s["today"])
pct = {(r["date"], r["mode"]): r["pnl"] for r in d["pct"]["sb"]["days"]}
check("% chart: the close shows on 18 Dec, not on 21 Dec",
      abs(pct[("2026-12-21", "Live")] + 496.63) < 0.01 and abs(pct[("2026-12-18", "Live")] + 13173.18) < 0.01)
check("% chart: live days still add up to the total",
      abs(sum(v for (_, m), v in pct.items() if m == "Live") + 23493.35) < 0.01)
real = {(r["date"], r["mode"]): r["pnl"] for r in d["realised"]["rows"] if r["bot"] == "sb"}
check("Realised tab shows the loss on the day it was closed", abs(real.get(("2026-12-18", "Live"), 0) + 22996.72) < 0.01,
      real)

check("accounting negative from the ETF Capital tab", server.cell("(₹15,493)") == -15493.0 and server.cell("(2.5%)") == -2.5
      and server.cell("(hedge)") == "(hedge)" and server.cell("-₹5") == -5.0)
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
