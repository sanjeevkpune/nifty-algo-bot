#!/usr/bin/env python3
"""test_shop_autorecord.py  --  offline: day-end auto-record of the user's AngelOne trades (dashboard/shop_autorecord.py).

No network, no Google, no AngelOne, no Telegram: the trade book, position book, scrip file and the "Shopping Trades"
tab are fakes in a temp folder. Checks: which fills count (no index options, no bot orders, only shopping-list
stocks), new legs, exits of yesterday's rows (whole and part), in-and-out the same day, no duplicates with rows the
user recorded with the button, a re-run writes nothing, expiry day, open positions with no row.
Run:  python3 tests/test_shop_autorecord.py        (exit code 0 = all passed)
"""
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import datetime as dt
import json
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["LIVE_LEDGER_OFF"] = "1"            # never the real sheet / Telegram
os.environ["GSHEET_ID_V2"] = ""
os.environ["FILL_LOG_DIR"] = os.path.join(_tmp, "fills")
os.environ["TELEGRAM_BOT_TOKEN"] = ""
sys.path.insert(0, os.path.join(_REPO, "dashboard"))
import shopping as sp  # noqa: E402
sp.STATE_DIR = _tmp
sp.ANALYSIS_FILE = os.path.join(_tmp, "shop_analysis.json")
sp.SCRIP_FILE = os.path.join(_tmp, "shop_scrip.json")
import shop_autorecord as ar  # noqa: E402

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")


IST = sp.IST
TODAY = dt.date(2026, 12, 17)
NOW = dt.datetime(2026, 12, 17, 15, 54, tzinfo=IST)
EXP = "2026-12-29"
SCRIP = {"date": TODAY.isoformat(), "v": 3, "lot": {"TATASTEEL": 5500, "ADANIPOWER": 2000},
         "opt": {"TATASTEEL": [[EXP, 150.0, "PE", "TATASTEEL29DEC26150PE", "50001", 5500],
                               [EXP, 145.0, "PE", "TATASTEEL29DEC26145PE", "50002", 5500],
                               ["2026-12-17", 160.0, "PE", "TATASTEEL17DEC26160PE", "50003", 5500]],
                 "ADANIPOWER": [[EXP, 170.0, "PE", "ADANIPOWER29DEC26170PE", "60001", 2000]],
                 "INFY": [[EXP, 1500.0, "PE", "INFY29DEC261500PE", "70001", 400]]},
         "eq": {"TATASTEEL": "3499", "ADANIPOWER": "17388", "INFY": "1594"}}
with open(sp.SCRIP_FILE, "w") as f:
    json.dump(SCRIP, f)
with open(sp.ANALYSIS_FILE, "w") as f:
    json.dump({"list": {"bottom": [{"name": "Tata Steel"}, {"name": "Adani Power"}], "top": []},
               "master": {"Tata Steel": {"symbol": "TATASTEEL"}, "Adani Power": {"symbol": "ADANIPOWER"}}}, f)
TOK = ar._scrip_tokens(SCRIP)


def fill(sym, tok, side, qty, px, t, oid, exch="NFO", tag=""):
    return {"exchange": exch, "tradingsymbol": sym, "symboltoken": tok, "transactiontype": side, "fillsize": str(qty),
            "fillprice": str(px), "filltime": t, "orderid": oid, "producttype": "CARRYFORWARD", "ordertag": tag}


def sheet_row(id_, entered, side, tok, sym, qty, entry, status="OPEN", exit_date="", exit_px="", stock="TATASTEEL",
              strike=150.0, expiry=EXP):
    return [id_, id_.rsplit("-", 1)[0], entered, stock, "PE", side, sym, tok, "NFO", expiry, strike, qty // 5500 or 1,
            5500, qty, entry, status, exit_date, exit_px, "", "", "", "", entered]


class FakeWS:
    def __init__(self, values):
        self.values = [list(r) for r in values]

    def get_all_values(self):
        return [list(r) for r in self.values]

    def batch_update(self, data, value_input_option=None):
        for d in data:
            col, row = d["range"][0], int(d["range"][1:])
            r = self.values[row - 1]
            r += [""] * (23 - len(r))
            r[ar.COLS.index(col)] = d["values"][0][0]

    def append_rows(self, rows, value_input_option=None, table_range=None):
        self.values += [list(r) for r in rows]


class FakeSheet:
    def __init__(self, ws):
        self.ws = ws

    def worksheet(self, name):
        return self.ws


def run(values, trades, positions=None, now=NOW):
    ws, sent = FakeWS(values), []
    plan = ar.run(now=now, sh=FakeSheet(ws), say=sent.append, books=(trades, positions or []))
    return ws, plan, sent


H = [sp.TRADE_HEADER]

# 1. scope: only the user's own stock options in shopping-list stocks
os.makedirs(os.environ["FILL_LOG_DIR"], exist_ok=True)
with open(os.path.join(os.environ["FILL_LOG_DIR"], f"{TODAY}.jsonl"), "w") as f:
    f.write(json.dumps({"call": "placeOrder", "bot": "adaptive", "order_id": "BOT1"}) + "\n")
    f.write(json.dumps({"call": "placeOrder", "bot": "orb_retest", "order_id": "BOTX"}) + "\n")
trades = [fill("TATASTEEL29DEC26150PE", "50001", "SELL", 5500, 3.40, "10:05:01", "U1"),
          fill("TATASTEEL29DEC26150PE", "50001", "SELL", 5500, 3.60, "10:05:09", "U1"),
          fill("NIFTY23DEC2625800PE", "45001", "SELL", 75, 90, "09:45:00", "BOT1"),
          fill("NIFTY23DEC2625800CE", "45002", "SELL", 75, 90, "09:45:00", "U9"),          # index: never
          fill("INFY29DEC261500PE", "70001", "SELL", 400, 20, "11:00:00", "U2"),             # not in the list
          fill("TATASTEEL29DEC26145PE", "50002", "BUY", 5500, 1.0, "10:06:00", "BOTX"),
          fill("TATASTEEL-EQ", "3499", "BUY", 100, 160, "11:00:00", "E1", exch="NSE", tag="EKD-20261217-1")]
fills, skipped = ar.manual_fills(trades, TOK, {"TATASTEEL", "ADANIPOWER"}, {"BOT1", "BOTX"}, skip_tags="EKD", any_stock=False, eq=True)
check("scope: only TATASTEEL 150 PE fills kept", [f["order"] for f in fills] == ["U1", "U1"], fills)
check("scope: bot order ids and EKD tag left out", skipped == 2, skipped)
check("contract: symbol parsed without the scrip file",
      ar.contract({"exchange": "NFO", "tradingsymbol": "HDFCBANK29DEC261700CE", "symboltoken": "1"}, {})["expiry"] == EXP)
check("contract: index option is not a stock option",
      ar.contract({"exchange": "NFO", "tradingsymbol": "BANKNIFTY30DEC2655000PE", "symboltoken": "2"}, {}) is None)

# 2. a new leg: two fills -> one OPEN row at the average price, Telegram summary
ws, plan, sent = run(H, trades)
new = ws.values[1:]
check("new leg: one row", len(new) == 1, new)
check("new leg: qty 11000, 2 lots, avg 3.50, OPEN, SELL",
      new[0][13] == 11000 and new[0][11] == 2 and new[0][14] == 3.5 and new[0][15] == "OPEN" and new[0][5] == "SELL", new)
check("new leg: Telegram names it", sent and "TATASTEEL 29 Dec 150 PE SELL 2 lots" in sent[0], sent)

# 3. a re-run writes nothing and stays quiet
ws2, plan2, sent2 = run(ws.values, trades)
check("re-run: nothing new", ws2.values == ws.values and not plan2.updates, plan2.appends)
check("re-run: no Telegram", not sent2, sent2)

# 4. the user already recorded it with the button -> no duplicate
btn = H + [sheet_row("ST-20261217-101000-TATASTEEL-ab12-1", "2026-12-17 10:10", "SELL", "50001", "TATASTEEL29DEC26150PE", 11000, 3.5)]
ws, plan, sent = run(btn, trades)
check("button row: no duplicate", len(ws.values) == 2 and not plan.appends, plan.appends)
check("button row: summary quiet (only 'already recorded')", not sent, sent)

# 4b. button recorded 1 lot, AngelOne shows 2 -> the missing lot is added
btn1 = H + [sheet_row("ST-20261217-101000-TATASTEEL-ab12-1", "2026-12-17 10:10", "SELL", "50001", "TATASTEEL29DEC26150PE", 5500, 3.5)]
ws, plan, sent = run(btn1, trades)
check("button 1 lot of 2: one lot added", len(plan.appends) == 1 and plan.appends[0][13] == 5500, plan.appends)

# 5. yesterday's open row closed today (whole)
y = H + [sheet_row("ST-20261216-101000-TATASTEEL-cd34-1", "2026-12-16 10:10", "SELL", "50001", "TATASTEEL29DEC26150PE", 11000, 4.0)]
ex = [fill("TATASTEEL29DEC26150PE", "50001", "BUY", 11000, 2.0, "14:00:00", "U5")]
ws, plan, sent = run(y, ex)
r = ws.values[1]
pnl_gross = (4.0 - 2.0) * 11000
check("exit: row CLOSED at 2.00, today", r[15] == "CLOSED" and r[17] == 2.0 and r[16] == TODAY.isoformat(), r)
check("exit: P&L = gross - charges", abs(r[19] - (pnl_gross - r[18])) < 0.01 and r[18] > 0, r)
check("exit: no new row", len(ws.values) == 2)
check("exit: Telegram has the close", sent and "Closed" in sent[0], sent)
ws2, plan2, sent2 = run(ws.values, ex)
check("exit re-run: nothing changes", not plan2.updates and not plan2.appends and not sent2, (plan2.updates, plan2.appends))

# 6. part exit: 1 of 2 lots -> closed part + new OPEN row for the rest
ex1 = [fill("TATASTEEL29DEC26150PE", "50001", "BUY", 5500, 2.0, "14:00:00", "U6")]
ws, plan, sent = run(y, ex1)
check("part exit: row cut to 5500 and CLOSED", ws.values[1][13] == 5500 and ws.values[1][15] == "CLOSED", ws.values[1])
check("part exit: rest 5500 OPEN at the old entry", len(ws.values) == 3 and ws.values[2][13] == 5500
      and ws.values[2][15] == "OPEN" and float(ws.values[2][14]) == 4.0, ws.values[2:])
ws2, plan2, _ = run(ws.values, ex1)
check("part exit re-run: nothing changes", not plan2.updates and not plan2.appends, (plan2.updates, plan2.appends))

# 7. in and out the same day -> one CLOSED row
io = [fill("ADANIPOWER29DEC26170PE", "60001", "SELL", 2000, 5.0, "10:00:00", "A1"),
      fill("ADANIPOWER29DEC26170PE", "60001", "BUY", 2000, 3.0, "13:00:00", "A2")]
ws, plan, sent = run(H, io)
check("in and out: one CLOSED row, entry 5 exit 3", len(ws.values) == 2 and ws.values[1][15] == "CLOSED"
      and ws.values[1][14] == 5.0 and ws.values[1][17] == 3.0, ws.values[1:])
ws2, plan2, _ = run(ws.values, io)
check("in and out re-run: nothing new", not plan2.appends and not plan2.updates)

# 8. button OPEN row today + exit today -> that row is closed, nothing added
b = H + [sheet_row("ST-20261217-100100-ADANIPOWER-ee11-1", "2026-12-17 10:01", "SELL", "60001", "ADANIPOWER29DEC26170PE",
                   2000, 5.0, stock="ADANIPOWER", strike=170.0)]
ws, plan, sent = run(b, io)
check("button + exit today: the button row is CLOSED", ws.values[1][15] == "CLOSED" and ws.values[1][17] == 3.0, ws.values[1])
check("button + exit today: nothing added", len(ws.values) == 2, ws.values)

# 9. expiry day: an open option is closed at its value at the stock's close
e = H + [sheet_row("ST-20261210-100000-TATASTEEL-ff00-1", "2026-12-10 10:00", "SELL", "50003", "TATASTEEL17DEC26160PE",
                   5500, 2.5, strike=160.0, expiry="2026-12-17")]
plan = ar.build([], e, TODAY, NOW, positions=[], tokmap=TOK, stocks={"TATASTEEL"}, expiry_px={"TATASTEEL": 165.0})
upd = plan.updates[0][1] if plan.updates else {}
check("expiry: OTM put closed at 0", upd.get(ar.C["status"]) == "CLOSED" and upd.get(ar.C["exit"]) == 0.0, upd)
plan = ar.build([], e, TODAY, NOW, positions=[], tokmap=TOK, stocks={"TATASTEEL"}, expiry_px={"TATASTEEL": 158.0})
upd = plan.updates[0][1] if plan.updates else {}
check("expiry: ITM put closed at 2 with a delivery note", upd.get(ar.C["exit"]) == 2.0 and "delivery" in upd.get(ar.C["note"], ""), upd)
plan = ar.build([], e, TODAY, NOW, positions=[], tokmap=TOK, stocks={"TATASTEEL"}, expiry_px={})
check("expiry: no closing price -> asks, does not guess", not plan.updates and any(k == "warn" for k, _ in plan.log), plan.log)

# 10. AngelOne shows an open position with no row -> asks, never guesses the entry from the position book
pos = [{"exchange": "NFO", "tradingsymbol": "ADANIPOWER29DEC26170PE", "symboltoken": "60001", "netqty": "-4000",
        "netprice": "6.25", "cfsellqty": "4000", "producttype": "CARRYFORWARD"},
       {"exchange": "NFO", "tradingsymbol": "NIFTY23DEC2625800PE", "symboltoken": "45001", "netqty": "-75", "netprice": "90"}]
ws, plan, sent = run(H, [], positions=pos)
check("position book, no row: nothing written, asks", len(ws.values) == 1 and sent and "record it" in sent[0], (ws.values, sent))

# 10c. 17 Dec 2026 CGPOWER: sold 850 at 8.16 days ago, recorded with the button TODAY, bought back today at 5.
cg_tok, cg_sym = "80001", "CGPOWER29DEC26780PE"
SCRIP["opt"]["CGPOWER"] = [[EXP, 780.0, "PE", cg_sym, cg_tok, 850]]
SCRIP["eq"]["CGPOWER"] = "760"
SCRIP["eq"]["SOMEETF"] = cg_tok                   # an NSE share with the same token number as the option
with open(sp.SCRIP_FILE, "w") as f:
    json.dump(SCRIP, f)
TOK = ar._scrip_tokens(SCRIP)
with open(sp.ANALYSIS_FILE, "w") as f:
    json.dump({"list": {"bottom": [{"name": "CG Power"}], "top": []}, "master": {"CG Power": {"symbol": "CGPOWER"}}}, f)
cg_fill = [fill(cg_sym, cg_tok, "BUY", 850, 5.0, "09:25:10", "C1"),
           fill("SOMEETF-EQ", cg_tok, "SELL", 825, 25.5, "10:00:00", "X1", exch="NSE")]
cg_pos = [{"exchange": "NFO", "tradingsymbol": cg_sym, "symboltoken": cg_tok, "netqty": "0", "cfsellqty": "850",
           "cfsellavgprice": "6.9", "buyqty": "850", "sellqty": "0", "buyavgprice": "5"}]
cg_open = H + [sheet_row("ST-20261217-103300-CGPOWER-aa01-1", "2026-12-17 10:33", "SELL", cg_tok, cg_sym, 850, 8.16,
                         stock="CGPOWER", strike=780.0)]
ws, plan, sent = run(cg_open, cg_fill, positions=cg_pos)
r = ws.values[1]
check("CGPOWER: button row recorded today is closed at 5 with ITS entry 8.16", r[15] == "CLOSED" and r[17] == 5.0
      and float(r[14]) == 8.16 and abs(r[19] - ((8.16 - 5.0) * 850 - r[18])) < 0.01, r)
check("CGPOWER: no new row (no BUY 'trade', no share sale mixed in)", len(ws.values) == 2, ws.values[2:])
ws2, plan2, sent2 = run(ws.values, cg_fill, positions=cg_pos)
check("CGPOWER re-run: nothing changes", not plan2.updates and not plan2.appends and not sent2, (plan2.updates, plan2.appends))
cg_closed = H + [sheet_row("ST-20261217-103300-CGPOWER-aa01-1", "2026-12-17 10:33", "SELL", cg_tok, cg_sym, 850, 8.16,
                           status="CLOSED", exit_date="2026-12-17", exit_px=5, stock="CGPOWER", strike=780.0)]
ws, plan, sent = run(cg_closed, cg_fill, positions=cg_pos)
check("CGPOWER closed with the button: nothing written", len(ws.values) == 2 and not plan.updates and not sent, plan.log)
bad_pos = [dict(cg_pos[0], buyqty="1700")]
ws, plan, sent = run(cg_open, cg_fill, positions=bad_pos)
check("trade book vs position book differ: nothing booked, asks", not plan.updates and not plan.appends
      and sent and "does not match" in sent[0], (plan.log, sent))
check("token numbers kept apart by exchange", ar.contract({"exchange": "NSE", "tradingsymbol": "SOMEETF-EQ",
                                                          "symboltoken": cg_tok}, TOK)["instrument"] == "EQ")

# 10b. a closing trade of a position with no row: AngelOne flat -> warn, nothing booked
cl = [fill("ADANIPOWER29DEC26170PE", "60001", "BUY", 2000, 3.0, "13:00:00", "A9")]
flat = [{"exchange": "NFO", "tradingsymbol": "ADANIPOWER29DEC26170PE", "symboltoken": "60001", "netqty": "0"}]
ws, plan, sent = run(H, cl, positions=flat)
check("close of an unrecorded position: nothing booked, asks", len(ws.values) == 1 and sent and "button" in sent[0], (ws.values, sent))

# 10d. the real 17 Dec trade book: no symboltoken in the rows, several stocks traded -> each contract on its own
SCRIP["opt"]["SHRIRAMFIN"] = [["2027-01-25", 840.0, "PE", "SHRIRAMFIN25JAN27840PE", "139103", 825]]
with open(sp.SCRIP_FILE, "w") as f:
    json.dump(SCRIP, f)
TOK = ar._scrip_tokens(SCRIP)
nt = [fill(cg_sym, "", "BUY", 850, 5.0, "09:25:10", "C1"),
      fill("SHRIRAMFIN25JAN27840PE", "", "SELL", 1650, 25.5, "10:30:00", "S1")]
pos2 = [dict(cg_pos[0]), {"exchange": "NFO", "tradingsymbol": "SHRIRAMFIN25JAN27840PE", "symboltoken": "139103",
                          "netqty": "-1650", "sellqty": "1650", "buyqty": "0"}]
real = cg_closed + [["ST-20261217-103030-SHRIRAMFIN-0e9a-1", "ST-20261217-103030-SHRIRAMFIN-0e9a", "2026-12-17 10:30",
                     "SHRIRAMFIN", "PE", "SELL", "SHRIRAMFIN25JAN27840PE", "139103", "NFO", "2027-01-25", "840", "2",
                     "825", "1650", "21.25", "OPEN", "", "", "", "", "", "", "2026-12-17 10:30"]]
ws, plan, sent = run(real, nt, positions=pos2)
check("17 Dec real case: nothing new, nothing changed (both legs already recorded)",
      not plan.appends and not plan.updates and not sent, (plan.appends, plan.log))
check("contract found by symbol when the token is missing", ar.contract(nt[1], TOK)["token"] == "139103")

# 10e. one button row holds the older lot AND today's lot at their average (SHRIRAMFIN 17 Dec) -> nothing added
sf = [fill("SHRIRAMFIN25JAN27840PE", "", "SELL", 825, 25.5, "10:00:00", "S2")]
sf_pos = [{"exchange": "NFO", "tradingsymbol": "SHRIRAMFIN25JAN27840PE", "symboltoken": "139103", "netqty": "-1650",
           "cfsellqty": "825", "sellqty": "825", "buyqty": "0"}]
sf_row = H + [real[2]]
ws, plan, sent = run(sf_row, sf, positions=sf_pos)
check("averaged old + today row: no duplicate row", not plan.appends and not plan.updates and not sent, (plan.appends, plan.log))

# 11. the seen list keeps stocks that left the list
seen = ar.list_symbols(TODAY)
with open(sp.ANALYSIS_FILE, "w") as f:
    json.dump({"list": {"bottom": [], "top": []}, "master": {}}, f)
check("seen list: stocks stay for 30 days", {"TATASTEEL", "ADANIPOWER"} <= ar.list_symbols(TODAY + dt.timedelta(days=5)))
check("seen list: dropped after 30 days", "TATASTEEL" not in ar.list_symbols(TODAY + dt.timedelta(days=40)))

# 12. switch off
os.environ["SHOP_AUTOREC"] = "0"
check("SHOP_AUTOREC=0: does nothing", ar.run(now=NOW, books=([], [])) is None)
os.environ.pop("SHOP_AUTOREC")

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
