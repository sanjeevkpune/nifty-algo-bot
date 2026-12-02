#!/usr/bin/env python3
"""
market_calendar_sync.py  --  copies every recorded NSE holiday (etf_dukan/nse_holidays.txt) and key market
event day (market_events.txt) to the "Market Calendar" tab of the V2 Google Sheet (GSHEET_ID_V2).

Runs from cron at 09:00 IST on weekdays (tag # MARKET-CALENDAR, set by setup_vm_extras.sh), so a date added
to either file shows in the sheet the next morning. The dashboard reads the two files directly.

Usage:  python3 market_calendar_sync.py           write the tab
        python3 market_calendar_sync.py --print   print the rows only
"""
import argparse
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import market_events  # noqa: E402

TAB = "Market Calendar"
HEADER = ["Date", "Day", "Type", "What", "Option bots", "Status", "Updated"]


def rows(today):
    out = [HEADER]
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    for r in market_events.calendar():
        status = "Past" if r["date"] < today.isoformat() else ("Today" if r["date"] == today.isoformat() else "Upcoming")
        out.append([r["date"], r["day"], r["type"], r["what"], r["bots"], status, stamp])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", dest="print_only", action="store_true")
    a = ap.parse_args()
    data = rows(dt.date.today())
    if a.print_only:
        for r in data:
            print(" | ".join(r))
        return 0
    sid = os.environ.get("GSHEET_ID_V2")
    if not sid:
        print("GSHEET_ID_V2 not set: nothing written")
        return 1
    import gspread
    import gsheet_client      # retries Google's "429 quota exceeded" (shared service account)
    sa = os.environ.get("SERVICE_ACCOUNT_FILE", os.path.join(HERE, "service_account.json"))
    sh = gsheet_client.service_account(sa).open_by_key(sid)
    try:
        ws = sh.worksheet(TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=TAB, rows=200, cols=len(HEADER))
    ws.clear()
    ws.update(values=data, range_name="A1")
    print(f"{TAB}: {len(data) - 1} rows written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
