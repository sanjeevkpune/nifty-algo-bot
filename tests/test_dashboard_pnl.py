#!/usr/bin/env python3
"""test_dashboard_pnl.py  --  offline: the dashboard keeps LIVE and PAPER P&L apart, and keeps both.

Built from the 3 Dec 2026 sheet rows, the day Lemonn v4, Sunshine & Sunset and MACD HA went live: the old header
dropped from about Rs 47.7k to Rs 23.6k because the paper profit of bots that went live vanished from it.
No network, no sheet: build() gets the rows directly; the intraday state-file reader is replaced by a stub.
Run:  python3 tests/test_dashboard_pnl.py        (exit code 0 = all passed)
"""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import datetime as dt
import os
import sys

os.environ["DASH_DEMO"] = "0"
for k in ("GSHEET_ID_V2", "EKD_GSHEET_ID"):
    os.environ[k] = ""                       # never a real sheet
sys.path.insert(0, os.path.join(_REPO, "dashboard"))
import server  # noqa: E402

DAY = dt.date(2026, 12, 3)
server.today_ist = lambda: DAY
results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def raw():
    v4h = ["Date", "Decision", "Day P&L (before charges)", "Lots", "Paper", "Margin needed"]
    v3h = ["Date", "Index", "Leg", "Leg_PnL", "Paper", "Source", "Margin ₹"]
    adh = ["Date", "Strategy_Version", "Session_Status", "Net_PnL", "Margin_Used"]
    snh = ["Date", "Day net ₹", "Mode", "Max margin ₹ (with hedges)"]
    mhh = ["Date", "Mode", "Open P&L ₹", "Realised today ₹", "Realised total ₹", "Total P&L ₹", "Position", "Margin ₹"]
    return {
        "etf_capital": [["Total capital added", "₹4,000,000"], ["Realised net profit", "₹2,030"], ["Unrealised P/L", "₹1,999"]],
        "etf_botlog": [["Date", "Mode", "Event", "Note"],
                       ["2026-12-01", "paper", "DAY DONE", "net worth 4004515"],
                       ["2026-12-02", "paper", "DAY DONE", "net worth 4001774"]],
        "v4_daily": [v4h, ["2026-12-01", "TRADE", "33215", "5", "TRUE", "250000"], ["2026-12-02", "SKIP: dte", "0", "5", "TRUE"],
                     ["2026-12-03", "SKIP: orb", "0", "2", "FALSE"]],
        "v3_legs": [v3h, ["2026-11-27", "NIFTY", "CE", "-3721.25", "TRUE"], ["2026-12-02", "SENSEX", "CE", "-75", "TRUE", "AngelOne", "300000"],
                    ["2026-12-02", "SENSEX", "PE", "1530", "TRUE", "AngelOne", "300000"]],
        "adaptive_log": [adh, ["2026-11-13", "V4.2 LIVE", "TRADED", "4480.03"], ["2026-11-17", "V4.2 LIVE", "TRADED", "-1013.27"],
                         ["2026-11-27", "V4.3 LIVE", "TRADED", "6738.29", "200000"], ["2026-12-03", "V4.4 LIVE", "SKIPPED", "0"]],
        "sns_daily": [snh, ["2026-12-02", "5434.09", "PAPER", "696489.6"], ["2026-12-03", "5572.7", "LIVE", "511007.76"]],
        "mha_daily": [mhh, ["2026-12-02", "PAPER", "0", "0", "0", "1200", "BULL PE", "120000"],
                      ["2026-12-03", "LIVE", "3593.87", "0", "0", "3593.87", "BEAR CE 26400/26900", "131894.62"]],
        "hmp_daily": [["Date", "Total P&L ₹"], ["2026-12-03", "4116"], ["2026-12-02", "830"]],
    }


# 0. Lemonn v3 / v4 sheet rows are before charges: their closed legs' charges come off (ETF DP charge too)
R = {"v3_legs": [{"date": "2026-12-02", "index": "NIFTY", "side": "SELL", "qty": 325, "entry": 100.0, "exit": 50.0,
                  "leg_pnl": 16250.0, "paper": "TRUE"}],
     "v4_legs": [{"date": "2026-12-01", "side": "SELL", "qty": 325, "entry": 100.0, "exit": 50.0, "leg_pnl": 16250.0,
                  "paper": "TRUE"}],
     "v4_daily": [{"date": "2026-12-01", "day_p_l_before_charges": 16250.0, "paper": "TRUE"}]}
server.deduct_lemonn_charges(R)
check("0 v3 leg and v4 day are net of the leg's charges",
      R["v3_legs"][0]["leg_pnl"] == R["v4_daily"][0]["day_p_l_before_charges"] == 16133.07,
      f'{R["v3_legs"][0]["leg_pnl"]} {R["v4_daily"][0]["day_p_l_before_charges"]}')
sys.path.insert(0, os.path.join(server.REPO, "etf_dukan"))
import strategy as etf_strategy  # noqa: E402
check("0b a delivery sell carries the DP charge (Rs 20 + GST), a buy does not",
      round(etf_strategy.charges("SELL", "STOCK", 40000) - etf_strategy.charges("SELL", "STOCK", 40000,
            etf_strategy.ChargeRates(dp_sell=0)), 2) == 23.6
      and etf_strategy.charges("BUY", "STOCK", 40000) == etf_strategy.charges("BUY", "STOCK", 40000,
            etf_strategy.ChargeRates(dp_sell=0)))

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
paper = 4029 + 33215 + (-2266.25) + 4116 + 5434.09 + 1200
check("1f header paper total keeps the paper history of bots now live", abs(d["paper_total"] - paper) < 0.01,
      f"{d['paper_total']} vs {paper:.2f}")
check("1g live today = SnS 5,572.70 + MACD change since yesterday's LIVE close (none: 3,593.87)",
      abs(d["live_today"] - (5572.7 + 3593.87)) < 0.01, f"{d['live_today']}")
check("1h total_pnl (old field) now = live money", d["total_pnl"] == d["live_total"])
check("1i HM paper today = 4116 - 830", S["hmp"]["today"] == 3286)
P = d["pct"]
pc = lambda k, day, mode: next((r for r in P[k]["days"] if r["date"] == day and r["mode"] == mode), {})  # noqa: E731
check("4a v4 1 Dec paper: 33,215 on 2.5L margin = 13.29%", pc("v4", "2026-12-01", "Paper").get("pct") == 13.29)
check("4b v3 2 Dec: legs summed (1,455), margin 3L -> 0.49%", pc("v3", "2026-12-02", "Paper").get("pnl") == 1455
      and pc("v3", "2026-12-02", "Paper").get("pct") == round(1455 / 300000 * 100, 2))
check("4c v3 days before margin was recorded keep pct None", pc("v3", "2026-11-27", "Paper").get("pct") is None)
check("4d Adaptive 27 Nov live: 6,738.29 / 2L = 3.37%", pc("adaptive", "2026-11-27", "Live").get("pct") == 3.37)
check("4e SnS live 3 Dec: 5,572.70 / 5,11,008 = 1.09%; paper 2 Dec 0.78%",
      pc("sns", "2026-12-03", "Live").get("pct") == 1.09 and pc("sns", "2026-12-02", "Paper").get("pct") == 0.78)
check("4f MACD live 3 Dec: 3,593.87 / 1,31,895 = 2.72% (its own LIVE book)", pc("mha", "2026-12-03", "Live").get("pct") == 2.72)
check("4g HM paper % of Rs 40L capital", pc("hmp", "2026-12-03", "Paper").get("pct") == round(3286 / 4000000 * 100, 2))
sys.path.insert(0, _REPO)
import pnl_tracker  # noqa: E402
tr = {r[1]: r for r in pnl_tracker.rows_for(d, "2026-12-03")}
check("5a 'P&L by mode' row: SnS live today 5,572.70 on 5,11,007.76 margin = 1.09%, live/paper totals apart",
      tr["Sunshine & Sunset"][2:8] == ["Live", 5572.7, 511007.76, 1.09, 5572.7, 5434.09], tr["Sunshine & Sunset"])
check("5b ALL BOTS row has the live and paper totals", tr["ALL BOTS"][6] == d["live_total"] and tr["ALL BOTS"][7] == d["paper_total"]
      and len(tr["ALL BOTS"]) == len(pnl_tracker.HEADERS))
check("5c with GSHEET_ID_V2 empty nothing is written", pnl_tracker.write([], "2026-12-03") is False)
check("4h summaries kept per mode", set(P["sns"]["summary"]) == {"live", "paper"} and P["etf"]["basis"] == "capital")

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
      and S["v3"]["paper_pnl"] == -2266.25)
# 3. flat bot that already wrote today's row: the sheet's figure (net of charges) wins over the state file
server.intraday_books = lambda day: {"sns": {"mode": "Live", "realised": 5830.2, "open": 0.0, "today": 5830.2,
                                             "open_legs": 0, "unpriced": 0}}
d3 = server.build(raw(), {})
S3 = {s["id"]: s for s in d3["strategies"]}
check("3a flat SnS with a row for today -> sheet's net 5,572.70, not the state file's gross 5,830.20",
      S3["sns"]["today"] == 5572.7 and S3["sns"]["today_src"] == "sheet" and S3["sns"]["live_pnl"] == 5572.7)
check("2e header live today = 2,500 + 6,730.20 + 4,000", abs(d["live_today"] - 13230.2) < 0.01, f"{d['live_today']}")

# 4. DASH_ALLOW_IPS (8 Dec 2026 review): empty = everyone may try the password; set = only those addresses
nets = server.parse_allow("203.0.113.7, 49.36.0.0/16, not-an-ip")
check("4a allow-list parses IPs and ranges, skips junk", len(nets) == 2)
check("4b listed IP and range allowed, others refused", server.ip_allowed("203.0.113.7", nets)
      and server.ip_allowed("49.36.12.9", nets) and not server.ip_allowed("8.8.8.8", nets))
check("4c empty list = old behaviour (all allowed); localhost always allowed", server.ip_allowed("8.8.8.8", [])
      and server.ip_allowed("127.0.0.1", nets))

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
