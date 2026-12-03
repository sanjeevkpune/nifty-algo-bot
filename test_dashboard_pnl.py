#!/usr/bin/env python3
"""test_dashboard_pnl.py  --  offline: the dashboard keeps LIVE and PAPER P&L apart, and keeps both.

Built from the 3 Dec 2026 sheet rows, the day Lemonn v4, Sunshine & Sunset and MACD HA went live: the old header
dropped from about Rs 47.7k to Rs 23.6k because the paper profit of bots that went live vanished from it.
No network, no sheet: build() gets the rows directly; the intraday state-file reader is replaced by a stub.
Run:  python3 test_dashboard_pnl.py        (exit code 0 = all passed)
"""
import datetime as dt
import os
import sys

os.environ["DASH_DEMO"] = "0"
for k in ("GSHEET_ID_V2", "EKD_GSHEET_ID"):
    os.environ[k] = ""                       # never a real sheet
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard"))
import server  # noqa: E402

DAY = dt.date(2026, 12, 3)
server.today_ist = lambda: DAY
results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def raw():
    v4h = ["Date", "Decision", "Day P&L (before charges)", "Lots", "Paper"]
    v3h = ["Date", "Index", "Leg", "Leg_PnL", "Paper"]
    adh = ["Date", "Strategy_Version", "Session_Status", "Net_PnL"]
    snh = ["Date", "Day net ₹", "Mode"]
    mhh = ["Date", "Mode", "Open P&L ₹", "Realised today ₹", "Realised total ₹", "Total P&L ₹"]
    return {
        "etf_capital": [["Total capital added", "₹4,000,000"], ["Realised net profit", "₹2,030"], ["Unrealised P/L", "₹1,999"]],
        "etf_botlog": [["Date", "Mode", "Event", "Note"],
                       ["2026-12-01", "paper", "DAY DONE", "net worth 4004515"],
                       ["2026-12-02", "paper", "DAY DONE", "net worth 4001774"]],
        "v4_daily": [v4h, ["2026-12-01", "TRADE", "33215", "5", "TRUE"], ["2026-12-02", "SKIP: dte", "0", "5", "TRUE"],
                     ["2026-12-03", "SKIP: orb", "0", "2", "FALSE"]],
        "v3_legs": [v3h, ["2026-11-27", "NIFTY", "CE", "-3721.25", "TRUE"], ["2026-12-02", "SENSEX", "CE", "-75", "TRUE"]],
        "adaptive_log": [adh, ["2026-11-13", "V4.2 LIVE", "TRADED", "4480.03"], ["2026-11-17", "V4.2 LIVE", "TRADED", "-1013.27"],
                         ["2026-11-27", "V4.3 LIVE", "TRADED", "6738.29"], ["2026-12-03", "V4.4 LIVE", "SKIPPED", "0"]],
        "sns_daily": [snh, ["2026-12-02", "5434.09", "PAPER"], ["2026-12-03", "5572.7", "LIVE"]],
        "mha_daily": [mhh, ["2026-12-02", "PAPER", "0", "0", "0", "1200"], ["2026-12-03", "LIVE", "3593.87", "0", "0", "3593.87"]],
        "hmp_daily": [["Date", "Total P&L ₹"], ["2026-12-03", "4116"], ["2026-12-02", "830"]],
    }


# 1. sheet only (no state files)
server.intraday_books = lambda day: {}
d = server.build(raw(), {})
S = {s["id"]: s for s in d["strategies"]}
check("1a modes: Adaptive, v4, SnS, MACD live; ETF, v3, HM paper",
      sorted(k for k, s in S.items() if s["mode"] == "Live") == ["adaptive", "mha", "sns", "v4"], f"{d['live_count']} live")
check("1b v4 keeps its Rs 33,215 paper profit after going live", S["v4"]["paper_pnl"] == 33215 and S["v4"]["live_pnl"] == 0,
      f"paper={S['v4']['paper_pnl']} live={S['v4']['live_pnl']}")
check("1c SnS: paper 5,434.09 and live 5,572.70 kept apart",
      S["sns"]["paper_pnl"] == 5434.09 and S["sns"]["live_pnl"] == 5572.7)
check("1d MACD: each mode its own book (paper 1,200, live 3,593.87)",
      S["mha"]["paper_pnl"] == 1200 and S["mha"]["live_pnl"] == 3593.87)
live = 10205.05 + 5572.7 + 3593.87
check("1e header live total = live trades only", abs(d["live_total"] - live) < 0.01, f"{d['live_total']} vs {live:.2f}")
paper = 4029 + 33215 + (-3796.25) + 4116 + 5434.09 + 1200
check("1f header paper total keeps the paper history of bots now live", abs(d["paper_total"] - paper) < 0.01,
      f"{d['paper_total']} vs {paper:.2f}")
check("1g live today = SnS 5,572.70 + MACD change since yesterday's LIVE close (none: 3,593.87)",
      abs(d["live_today"] - (5572.7 + 3593.87)) < 0.01, f"{d['live_today']}")
check("1h total_pnl (old field) now = live money", d["total_pnl"] == d["live_total"])
check("1i HM paper today = 4116 - 830", S["hmp"]["today"] == 3286)

# 2. a live bot mid-trade: its state file gives booked + open today, which replaces the sheet's today row
server.intraday_books = lambda day: {"adaptive": {"mode": "Live", "realised": 0, "open": 2500.0, "today": 2500.0,
                                                  "open_legs": 2, "unpriced": 0},
                                     "sns": {"mode": "Live", "realised": 5830.2, "open": 900.0, "today": 6730.2,
                                             "open_legs": 4, "unpriced": 0},
                                     "mha": {"mode": "Live", "realised": 0, "open": 4000.0, "today": 4000.0,
                                             "open_legs": 2, "unpriced": 0},
                                     "v3": {"mode": "Live", "realised": 999, "open": 0, "today": 999,
                                            "open_legs": 0, "unpriced": 0}}
d = server.build(raw(), {})
S = {s["id"]: s for s in d["strategies"]}
check("2a Adaptive open trade: live P&L = history + open now", S["adaptive"]["live_pnl"] == round(10205.05 + 2500, 2)
      and S["adaptive"]["today"] == 2500 and S["adaptive"]["today_src"] == "intraday")
check("2b SnS today from the state file replaces the sheet's running row", S["sns"]["live_pnl"] == 6730.2)
check("2c MACD: today = open now - yesterday's LIVE close; live total = open now", S["mha"]["live_pnl"] == 4000
      and S["mha"]["paper_pnl"] == 1200)
check("2d a state file of the other mode is ignored (v3 is paper)", S["v3"]["today_src"] != "intraday"
      and S["v3"]["paper_pnl"] == -3796.25)
# 3. flat bot that already wrote today's row: the sheet's figure (net of charges) wins over the state file
server.intraday_books = lambda day: {"sns": {"mode": "Live", "realised": 5830.2, "open": 0.0, "today": 5830.2,
                                             "open_legs": 0, "unpriced": 0}}
d3 = server.build(raw(), {})
S3 = {s["id"]: s for s in d3["strategies"]}
check("3a flat SnS with a row for today -> sheet's net 5,572.70, not the state file's gross 5,830.20",
      S3["sns"]["today"] == 5572.7 and S3["sns"]["today_src"] == "sheet" and S3["sns"]["live_pnl"] == 5572.7)
check("2e header live today = 2,500 + 6,730.20 + 4,000", abs(d["live_today"] - 13230.2) < 0.01, f"{d['live_today']}")

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
