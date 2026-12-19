#!/usr/bin/env python3
"""test_dashboard_realised.py  --  offline: the 'Realised P&L' tab's day-by-day book (server.realised_book).

Every bot's booked P&L lands on its day with its own Live / Paper marker, the user's own RSI shopping list trades
land as "Own" on their exit date, open positions and skipped days are left out, and dates in other formats are read.
No network, no sheet. Run:  python3 tests/test_dashboard_realised.py        (exit code 0 = all passed)
"""
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import os
import sys

os.environ["DASH_DEMO"] = "0"
for k in ("GSHEET_ID_V2", "EKD_GSHEET_ID"):
    os.environ[k] = ""
sys.path.insert(0, os.path.join(_REPO, "dashboard"))
import server  # noqa: E402

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


raw = {
    "etf_botlog": [["Date", "Mode", "Event", "Symbol", "Net P&L"], ["2026-12-01", "paper", "NEW", "X", ""],
                   ["2026-12-01", "paper", "SELL", "X", "1500"], ["2026-12-02", "paper", "CORE_SELL (3x)", "Y", "900"],
                   ["2026-12-02", "paper", "DAY DONE", "", ""]],
    "v4_daily": [["Date", "Decision", "Day P&L (before charges)", "Paper"], ["2026-12-01", "TRADE", "3000", "TRUE"],
                 ["2026-12-02", "SKIP: dte", "0", "TRUE"], ["2026-12-03", "TRADE", "-1200", "FALSE"]],
    "v3_legs": [["Date", "Session", "Leg_PnL", "Paper"], ["2026-12-02", "AM", "-75", "TRUE"], ["2026-12-02", "AM", "1530", "TRUE"],
                ["2026-12-02", "PM", "100", "TRUE"]],
    "adaptive_log": [["Date", "Strategy_Version", "Session_Status", "Net_PnL"], ["2026-12-01", "V4 LIVE", "TRADED", "4480"],
                     ["2026-12-02", "V4 LIVE", "SKIPPED", "0"]],
    "sns_daily": [["Date", "Day net ₹", "Mode"], ["2026-12-03", "5572.7", "LIVE"]],
    "mha_daily": [["Date", "Mode", "Realised today ₹", "Total P&L ₹"], ["2026-12-03", "LIVE", "0", "3593"],
                  ["2026-12-04", "LIVE", "500", "3000"], ["2026-12-04", "LIVE", "800", "3300"]],   # repeated day: last row wins
    "mha_trades": [["Trade id", "Mode", "Status", "Closed"], ["A", "LIVE", "CLOSED", "2026-12-04 14:00"], ["B", "LIVE", "OPEN", ""]],
    "sb_daily": [["Date", "Mode", "Realised today ₹"], ["2026-12-02", "PAPER", "1426"]],
    "hmp_trades": [["Trade id", "Status", "Sell date", "P&L ₹ (after charges)"], ["H1", "CLOSED", "2026-12-03", "2290"],
                   ["H2", "OPEN", "", "500"]],
    "shop_trades": [["Trade id", "Group", "Entered (IST)", "Stock", "Instrument", "Side", "Symbol", "Token", "Exchange", "Expiry",
                     "Strike", "Lots", "Lot size", "Qty", "Entry price", "Status", "Exit date", "Exit price", "Charges ₹", "P&L ₹"],
                    ["S1", "", "", "CGPOWER", "PE", "SELL", "", "", "", "", "", "", "", "", "", "CLOSED", "03-Dec-2026", "", "40", "1960"],
                    ["S2", "", "", "CGPOWER", "PE", "SELL", "", "", "", "", "", "", "", "", "", "CLOSED", "2026-12-03", "", "40", "-460"],
                    ["S3", "", "", "TCS", "CE", "SELL", "", "", "", "", "", "", "", "", "", "OPEN", "", "", "", ""]],
}
R = {k: server.to_rows(v) for k, v in raw.items()}
book = server.realised_book(R)
got = {(r["date"], r["bot"], r["mode"]): (r["pnl"], r["n"]) for r in book["rows"]}

check("ETF: SELL and CORE_SELL rows only, paper", got.get(("2026-12-01", "etf", "Paper")) == (1500, 1)
      and got.get(("2026-12-02", "etf", "Paper")) == (900, 1), str(got))
check("v4: traded days kept, SKIP day left out, live row is Live",
      got.get(("2026-12-01", "v4", "Paper")) == (3000, 1) and ("2026-12-02", "v4", "Paper") not in got
      and got.get(("2026-12-03", "v4", "Live")) == (-1200, 1))
check("v3: legs summed per day, sessions counted", got.get(("2026-12-02", "v3", "Paper")) == (1555, 2), str(got.get(("2026-12-02", "v3", "Paper"))))
check("Adaptive: TRADED only", got.get(("2026-12-01", "adaptive", "Live")) == (4480, 1) and ("2026-12-02", "adaptive", "Live") not in got)
check("Sunshine & Sunset live day", got.get(("2026-12-03", "sns", "Live")) == (5572.7, 1))
check("MACD: zero-realised day out, repeated day = last row, closed trades counted",
      ("2026-12-03", "mha", "Live") not in got and got.get(("2026-12-04", "mha", "Live")) == (800, 1))
check("SAHI paper day", got.get(("2026-12-02", "sb", "Paper")) == (1426, 1))
check("Hilega-Milega paper: closed trades only", got.get(("2026-12-03", "hmp", "Paper")) == (2290, 1))
check("Own RSI shop trades: CLOSED by exit date (both date formats), open left out",
      got.get(("2026-12-03", "shop", "Own")) == (1500, 2), str(got.get(("2026-12-03", "shop", "Own"))))
check("bots list names every source", {b["id"] for b in book["bots"]} >= {"etf", "v4", "v3", "adaptive", "sns", "mha", "sb", "s45", "orb", "hmp", "shop"})
check("iso_date formats", [server.iso_date(x) for x in ("17-Dec-2026", "17/12/2026", "2026-12-17 15:20", "junk")]
      == ["2026-12-17", "2026-12-17", "2026-12-17", None])
check("build() carries the book", "realised" in server.build({k: v for k, v in raw.items()}, {}))

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
