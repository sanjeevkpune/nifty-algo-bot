#!/usr/bin/env python3
"""
pnl_tracker.py  --  end-of-day record of every bot's LIVE and PAPER P&L, kept apart, in the V2 sheet.

Tab "P&L by mode" (created on first run), one row per bot per day plus an "ALL BOTS" row:
  Date | Bot | Mode today | Today ₹ | Margin / capital today ₹ | Today % of margin | Live total ₹ | Paper total ₹ |
  Basis | Updated (IST)
The margin is the one the bot recorded with its trades that day (ETF and Hilega-Milega paper: their capital).

The numbers are exactly the dashboard's (dashboard/server.py build()): live and paper are summed from the bots'
own tabs by their paper/live marker, so a bot that goes live keeps its paper record and vice versa.
Re-running on the same day replaces that day's rows (never doubles them).

Cron (setup_vm_extras.sh, tag # PNL-BY-MODE): 15:50 IST Mon-Fri, after every bot has written its day.
Usage:  python3 pnl_tracker.py           write today's rows
        python3 pnl_tracker.py --print   print only, write nothing
Safe for tests: with GSHEET_ID_V2 set but empty nothing is written.
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "dashboard"))
import server  # noqa: E402  (reads /etc/trade-config like the dashboard)

TAB = os.environ.get("PNL_TRACKER_TAB", "P&L by mode")
HEADERS = ["Date", "Bot", "Mode today", "Today ₹", "Margin / capital today ₹", "Today % of margin", "Live total ₹",
           "Paper total ₹", "Basis", "Updated (IST)"]


def rows_for(data, day):
    stamp = time.strftime("%Y-%m-%d %H:%M")
    r2 = lambda v: round(v, 2) if isinstance(v, (int, float)) else ""  # noqa: E731
    def pct_row(s):
        days = ((data.get("pct") or {}).get(s["id"]) or {}).get("days") or []
        return next((r for r in days if r["date"] == day and r["mode"] == s["mode"]), {})
    rows = []
    for s in data["strategies"]:
        p = pct_row(s)
        rows.append([day, s["name"], s["mode"], r2(s.get("today")), r2(p.get("margin")), r2(p.get("pct")),
                     r2(s.get("live_pnl") or 0), r2(s.get("paper_pnl") or 0), s.get("basis", ""), stamp])
    rows.append([day, "ALL BOTS", f"{data['live_count']} live / {data['paper_count']} paper",
                 r2(data["live_today"] + data["paper_today"]), "", "", r2(data["live_total"]), r2(data["paper_total"]),
                 f"today: live {data['live_today']:,.0f} / paper {data['paper_today']:,.0f}", stamp])
    return rows


def write(rows, day):
    sid = server.V2_SHEET
    if not sid:
        print("GSHEET_ID_V2 is empty: nothing written")
        return False
    sh = server._sheets_client().open_by_key(sid)
    try:
        ws = sh.worksheet(TAB)
    except Exception:
        ws = sh.add_worksheet(title=TAB, rows=2000, cols=len(HEADERS))
        ws.append_row(HEADERS)
    col = ws.col_values(1)
    if not col:
        ws.append_row(HEADERS)
        col = HEADERS[:1]
    same = [i + 1 for i, v in enumerate(col) if v == day]
    if same:   # this day's rows from an earlier run sit together at the end: replace them
        ws.delete_rows(min(same), max(same))
    ws.append_rows(rows, value_input_option="USER_ENTERED")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print", dest="print_only", action="store_true")
    a = ap.parse_args()
    raw, errors = server.fetch_raw() if server.V2_SHEET else ({}, {"v2": "sheet id not configured"})
    if errors:
        print(f"could not read: {errors}")
    data = server.build(raw, errors)
    day = server.today_ist().isoformat()
    rows = rows_for(data, day)
    for r in rows:
        print(" | ".join(str(c) for c in r))
    if a.print_only:
        return
    if any(k in errors for k in ("v4_daily", "v3_legs", "adaptive_log", "sns_daily", "mha_daily", "sb_daily", "s45_daily", "orb_daily")):
        print("a bot tab could not be read: not writing an incomplete day")
        return
    if write(rows, day):
        print(f"{len(rows)} rows written to '{TAB}'")


if __name__ == "__main__":
    main()
