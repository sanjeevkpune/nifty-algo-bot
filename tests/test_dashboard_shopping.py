#!/usr/bin/env python3
"""test_dashboard_shopping.py  --  offline: the RSI shopping list tab (dashboard/shopping.py).

No network, no Google, no AngelOne: the sheet, Yahoo, Google News and the V2 sheet are fakes. Checks the sheet
parsing, the reversal score, the news tags, the option idea (real strikes from a fake scrip file), the trade
record (validation, sheet rows, close / cancel, P&L) and that nothing runs while the tab is not being viewed.
Run:  python3 tests/test_dashboard_shopping.py        (exit code 0 = all passed)
"""
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import datetime as dt
import io
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(_REPO, "dashboard"))
import shopping as sp  # noqa: E402

# keep the module's state file out of the real state/ folder
_tmp = tempfile.mkdtemp()
sp.STATE_DIR = _tmp
sp.ANALYSIS_FILE = os.path.join(_tmp, "shop_analysis.json")
sp.SCRIP_FILE = os.path.join(_tmp, "shop_scrip.json")
sp.CANDLE_CACHE_FILE = os.path.join(_tmp, "shop_candles.json")

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")


# 1. the user's sheet, as the Sheets API returns it (10 Dec 2026 layout)
SHOP_VALUES = [[], ["Top 15 Stocks (Above 20 DMA)", "Column 1", "", "", "", "", "Bottom 15 Stocks (Below 20 DMA)"],
               ["Name", "CMP", "20 DMA", "CMP vs 20D %", "1 day % change", "RSI", "Name", "CMP", "20 DMA", "CMP vs 20D %", "1 Day % change", "RSI"],
               ["HCL Technologies", "1604.6", "1,416.34", "13.29%", "3.19%", "74.04", "Adani Green Energy", "1186", "1,320.70", "-10.20%", "-2.02%", "26.61"],
               ["Bosch Ltd", "56900", "51,548.68", "10.38%", "0.75%", "85.43", "Adani Power", "185.7", "202.62", "-8.35%", "-0.66%", "27.94"],
               ["Coforge Ltd", "2278", "2,094.39", "8.77%", "0.42%", "59.25"]]
sh = sp.parse_shopping(SHOP_VALUES)
check("sheet: top and bottom lists", len(sh["top"]) == 3 and len(sh["bottom"]) == 2, sh)
check("sheet: numbers parsed (commas, %)", sh["bottom"][0]["dma20"] == 1320.70 and sh["bottom"][0]["vs20_pct"] == -10.2
      and sh["bottom"][0]["rsi"] == 26.61, sh["bottom"][0])
MASTER = [["Ticker", "Name", "CMP", "1-Day %", "3-Day %", "5-Day %", "2-Week %", "1-Month %", "DMA 20", "CMP vs 20D %", "DMA 50",
           "DMA 100", "DMA 200", "52 Wk High", "52 Wk Low", "Technical Suggestion", "General Option Strategy", "RSI(14)"],
          ["NSE:ADANIGREEN", "Adani Green Energy", "1186", "-2.02%", "-1.58%", "-3.14%", "-12.07%", "-15.39%", "1,320.70", "-10.20%",
           "1,314.00", "1,316.93", "1,296.35", "1631.5", "765", "Long-Term Bearish (Price < 200D)", "", "26.608391"]]
ms = sp.parse_master(MASTER)
check("master: ticker -> NSE symbol", ms["Adani Green Energy"]["symbol"] == "ADANIGREEN" and ms["Adani Green Energy"]["dma200"] == 1296.35,
      ms)


# 2. sheet read: service account, then a clear message when it has no access
class FakeSheet:
    def values_batch_get(self, ranges):
        return {"valueRanges": [{"values": SHOP_VALUES}, {"values": MASTER}]}


class FakeGC:
    def __init__(self, fail=False):
        self.fail = fail

    def open_by_key(self, k):
        if self.fail:
            raise PermissionError("403 The caller does not have permission")
        return FakeSheet()


s, m, src, err = sp.read_sheet(lambda: FakeGC(), "x")
check("read: 2 calls via the service account", s and m and src == "service account" and not err)
_real_urlopen = sp.urllib.request.urlopen
sp.urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(OSError("no network in tests"))
sa = os.path.join(_tmp, "sa.json")
json.dump({"client_email": "algo-logger@example.iam.gserviceaccount.com"}, open(sa, "w"))
s, m, src, err = sp.read_sheet(lambda: FakeGC(fail=True), "x", sa)
check("read: no access -> says which account to share with", s is None and "algo-logger@example" in (err or ""), err)


# 3. reversal check on made-up candles
def candles(closes, last=None):
    n = len(closes)
    d0 = dt.date(2026, 1, 1)
    c = {"t": [d0 + dt.timedelta(days=i) for i in range(n)], "o": [], "h": [], "l": [], "c": list(closes), "v": [1e6] * n}
    for i, x in enumerate(closes):
        o = closes[i - 1] if i else x
        c["o"].append(o)
        c["h"].append(max(o, x) * 1.005)
        c["l"].append(min(o, x) * 0.995)
    if last:
        for k, v in last.items():
            c[k][-1] = v
    return c


up = [100 + i * 0.5 for i in range(200)]
down = up[:150] + [up[149] - i * 1.2 for i in range(1, 51)]
a = sp.analyse(candles(down))
check("falling stock: low score, 'Still falling'", a["verdict"] == "Still falling" and a["score"] <= 2, (a["score"], a["signs"]))
check("RSI below 35 after a long fall", a["rsi"] is not None and a["rsi"] < 35, a["rsi"])
# same fall, then a big green engulfing day on 2.5x volume that closes above yesterday's high
c = candles(down + [down[-1] * 1.04])
prev_o, prev_c = c["o"][-2], c["c"][-2]
c["o"][-1], c["l"][-1] = prev_c * 0.99, prev_c * 0.985
c["h"][-1] = c["c"][-1] * 1.002
c["v"][-1] = 2.5e6
b = sp.analyse(c)
got = {g["key"] for g in b["signs"] if g["ok"]}
check("reversal day: RSI turn + bullish candle + volume + daily turn", {"rsi_turn", "candle", "volume", "daily"} <= got, got)
check("reversal day scores higher", b["score"] > a["score"] and b["verdict"] in ("Early signs", "Strong reversal signs"),
      (a["score"], b["score"]))
check("candle name", sp.candle_pattern(c["o"], c["h"], c["l"], c["c"], len(c["c"]) - 1) == "Bullish engulfing")
hammer = sp.candle_pattern([10, 10, 9.6], [10.1, 10.1, 9.75], [9.5, 9.5, 8.6], [10, 9.6, 9.7], 2)
check("hammer found", hammer.startswith("Hammer"), hammer)
check("RSI matches Wilder on a flat-then-up series", round(sp.rsi_series([1] * 15 + [2])[-1]) == 100)
nifty = candles([200 + i * 0.1 for i in range(200)])
b2 = sp.analyse(c, nifty)
check("NIFTY comparison filled", "nifty5" in b2 and b2["chg5"] is not None)

# 4. news tags and the reasons list
check("tag: results", "Results / earnings" in sp.tag_headline("Adani Green Q2 results: net profit falls 20%"))
check("tag: regulator", "Regulator / legal" in sp.tag_headline("SEBI probe into group firms widens"))
check("tag: downgrade", "Broker downgrade / target cut" in sp.tag_headline("Jefferies cuts target, downgrades to hold"))
check("tag: stake sale", "Stake sale / supply" in sp.tag_headline("Promoter sells stake via block deal"))
check("tag: nothing for a plain headline", sp.tag_headline("Stock in focus today") == [])
RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Adani Green shares slump after SEBI probe report - Economic Times</title><link>https://news.example/a</link>
<pubDate>Wed, 09 Dec 2026 05:30:00 GMT</pubDate><source url="https://economictimes.com">Economic Times</source></item>
<item><title>Adani Green bags 500 MW order - Mint</title><link>https://news.example/b</link>
<pubDate>Tue, 08 Dec 2026 05:30:00 GMT</pubDate><source url="https://livemint.com">Mint</source></item>
</channel></rss>"""


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


sp.urllib.request.urlopen = lambda req, timeout=0: Resp(RSS)
items, used = sp.news_for("Adani Green Energy", "ADANIGREEN")
check("Google News RSS parsed, source stripped from the title, newest first",
      used == "Google News RSS" and items[0]["title"] == "Adani Green shares slump after SEBI probe report"
      and items[0]["source"] == "Economic Times" and items[0]["at"].startswith("2026-12-09"), items)
sp.urllib.request.urlopen = _real_urlopen
rs = sp.reasons({"name": "Adani Green Energy"}, a, items, ["Adani Green Energy", "Adani Power", "Tata Steel"])
check("reasons: group-wide + regulator news + positive news",
      any("Group-wide" in r for r in rs) and any("regulator" in r for r in rs) and any("positive" in r for r in rs), rs)

# 5. option idea from a fake scrip file
today = dt.date(2026, 12, 10)
rows = []
for e in ("2026-12-29", "2027-01-26"):
    for k in range(-15, 16):
        stv = 1200 + k * 20
        for typ in ("CE", "PE"):
            rows.append([e, float(stv), typ, f"ADANIGREEN{e[2:4]}{stv}{typ}", f"{e[5:7]}{stv}{typ}", 1875])
SCRIP = {"date": today.isoformat(), "opt": {"ADANIGREEN": rows}, "lot": {"ADANIGREEN": 1875}, "eq": {"ADANIGREEN": "3563"}}
stock = {"name": "Adani Green Energy", "symbol": "ADANIGREEN"}
an = {"verdict": "Strong reversal signs", "close": 1186.0, "hv20": 0.35, "support": 1130.0, "dma20": 1320.7}
idea = sp.suggest(stock, an, SCRIP, today, 12)
pe = idea["legs"][0]
check("strong: sell a PE about 1 expected move below, on a listed strike", idea["kind"] == "sell_pe" and pe["type"] == "PE"
      and pe["side"] == "SELL" and pe["strike"] <= 1186 - idea["move"] + 1e-9 and pe["strike"] % 20 == 0, idea)
check("expiry: nearest monthly with >= 12 days", idea["expiry"] == "2026-12-29" and idea["dte"] == 19)
check("expiry: next month when this one is too close", sp.suggest(stock, an, SCRIP, dt.date(2026, 12, 22), 12)["expiry"] == "2027-01-26")
check("strong: safer put spread offered", len(idea["alt_legs"]) == 2 and idea["alt_legs"][1]["side"] == "BUY"
      and idea["alt_legs"][1]["strike"] < pe["strike"])
early = sp.suggest(stock, {**an, "verdict": "Early signs"}, SCRIP, today, 12)
check("early: put credit spread", early["kind"] == "put_spread" and [l["side"] for l in early["legs"]] == ["SELL", "BUY"], early)
wait = sp.suggest(stock, {**an, "verdict": "Still falling"}, SCRIP, today, 12)
check("still falling: wait, bear call spread above the 20 DMA as the alternative", wait["kind"] == "wait" and not wait["legs"]
      and wait["alt_legs"][0]["type"] == "CE" and wait["alt_legs"][0]["strike"] >= 1320.7, wait)
check("not F&O: says so", sp.suggest({"name": "X", "symbol": "XYZ"}, an, SCRIP, today)["fno"] is False)
ltp = {l["token"]: 12.0 for l in idea["legs"]}
ltp.update({idea["alt_legs"][1]["token"]: 5.0})
priced = sp.price_idea(json.loads(json.dumps(idea)), ltp, {})
p = priced["price"]
check("price: credit per lot, break-even, estimated margin, return on margin",
      p["credit_lot"] == 12 * 1875 and p["breakeven"] == pe["strike"] - 12 and p["margin_src"] == "estimate"
      and p["rom_pct"] == round(p["credit_lot"] / p["margin"] * 100, 2), p)
ap = priced["alt_price"]
check("price: spread max loss = (width - credit) x lot", ap["max_loss_lot"] == (pe["strike"] - idea["alt_legs"][1]["strike"] - 7) * 1875, ap)
m = sp.price_idea(json.loads(json.dumps(idea)), ltp, {sp._basket_key(idea["legs"]): 250000.0})["price"]
check("price: AngelOne margin used when read", m["margin"] == 250000 and m["margin_src"] == "AngelOne", m)

# 6. trade record: validation and the rows written
now = dt.datetime(2026, 12, 10, 10, 5, tzinfo=sp.IST)
req = {"stock": "adanigreen", "legs": [{"instrument": "PE", "side": "SELL", "expiry": "2026-12-29", "strike": "1080", "lots": "2", "price": "13.5"},
                                       {"instrument": "PE", "side": "BUY", "expiry": "2026-12-29", "strike": "1000", "lots": "2", "price": "6"}],
       "note": "=HYPERLINK(\"x\")", "idea": "Put credit spread"}
legs = sp.make_legs(req, SCRIP, now)
check("record: 2 legs, same group, symbol/token/lot from AngelOne, qty = lots x lot",
      len(legs) == 2 and legs[0][1] == legs[1][1] and legs[0][6] == "ADANIGREEN261080PE" and legs[0][12] == 1875 and legs[0][13] == 3750
      and legs[0][15] == "OPEN" and len(legs[0]) == len(sp.TRADE_HEADER), legs[0])
check("record: a typed note can never become a formula", legs[0][21].startswith("'="), legs[0][21])
check("record: empty note stays empty", sp.make_legs({**req, "note": ""}, SCRIP, now)[0][21] == "")
for bad, why in (({**req, "legs": [{**req["legs"][0], "strike": "1081"}]}, "unlisted strike"),
                 ({**req, "legs": [{**req["legs"][0], "lots": "0"}]}, "zero lots"),
                 ({**req, "legs": [{**req["legs"][0], "price": ""}]}, "no price"),
                 ({**req, "legs": [{**req["legs"][0], "side": "HOLD"}]}, "bad side"),
                 ({**req, "stock": "XYZ"}, "not F&O"), ({**req, "legs": []}, "no legs")):
    try:
        sp.make_legs(bad, SCRIP, now)
        check(f"record refused: {why}", False)
    except ValueError:
        check(f"record refused: {why}", True)
eq = sp.make_legs({"stock": "ADANIGREEN", "legs": [{"instrument": "EQ", "side": "BUY", "qty": "100", "price": "1186"}]}, SCRIP, now)
check("record: shares (EQ) with the NSE token", eq[0][4] == "EQ" and eq[0][13] == 100 and eq[0][7] == "3563", eq[0])


# 7. add / close / cancel against a fake V2 sheet
class FakeWS:
    def __init__(self):
        self.rows = [list(sp.TRADE_HEADER)]

    def append_rows(self, rows, **k):
        self.rows += [list(r) for r in rows]

    def acell(self, a):
        r = int(a[1:])
        return type("C", (), {"value": self.rows[r - 1][0] if r <= len(self.rows) else None})()

    def col_values(self, c):
        return [r[0] for r in self.rows]

    def batch_update(self, upd, **k):
        for u in upd:
            col, row = ord(u["range"][0]) - 65, int(u["range"][1:])
            self.rows[row - 1][col] = u["values"][0][0]

    def update(self, **k):
        pass


class FakeV2:
    def __init__(self):
        self.ws = None
        self.made = 0

    def open_by_key(self, k):
        return self

    def worksheet(self, t):
        if self.ws is None:
            raise KeyError(t)
        return self.ws

    def add_worksheet(self, title, rows, cols):
        self.made += 1
        self.ws = FakeWS()
        return self.ws


v2 = FakeV2()
desk = sp.ShopDesk({}, lambda: v2, "V2ID")
desk.scrip = SCRIP
r = desk.add_trade(req)
check("add: tab made once with its header, 2 rows appended", r["ok"] and v2.made == 1 and len(v2.ws.rows) == 3, r)
desk.add_trade({"stock": "ADANIGREEN", "legs": [{"instrument": "EQ", "side": "BUY", "qty": "100", "price": "1186"}]})
check("add: second trade reuses the tab", v2.made == 1 and len(v2.ws.rows) == 4)
check("add: trade ids unique even within one second", len({r[0] for r in v2.ws.rows[1:]}) == 3, [r[0] for r in v2.ws.rows])
tid = v2.ws.rows[1][0]
r = desk.close_trade({"id": tid, "price": "3", "charges": "100"}, v2.ws.rows)
row = v2.ws.rows[1]
check("close: status, exit, charges, P&L = (13.5-3) x 3750 - 100", r["ok"] and row[15] == "CLOSED" and row[17] == 3.0
      and row[19] == round((13.5 - 3) * 3750 - 100, 2), row)
r2 = desk.close_trade({"id": tid, "price": "1"}, v2.ws.rows)
check("close: a closed trade cannot be closed again", not r2["ok"], r2)
tid2 = v2.ws.rows[2][0]
r3 = desk.close_trade({"id": tid2, "price": "2"}, v2.ws.rows)
check("close: blank charges -> estimate > 0", r3["ok"] and v2.ws.rows[2][18] > 0, v2.ws.rows[2])
tid3 = v2.ws.rows[3][0]
r4 = desk.close_trade({"id": tid3, "action": "cancel"}, v2.ws.rows)
check("cancel: marked CANCELLED, no P&L", r4["ok"] and v2.ws.rows[3][15] == "CANCELLED" and v2.ws.rows[3][19] == "")
v2.ws.rows.insert(1, ["MOVED-ROW"] + [""] * 22)    # a row added by hand above: the trade moved down one row
moved = sp.trade_rows(v2.ws.rows[:1] + v2.ws.rows[2:])  # what the page last saw (older positions)
v2.ws.rows[2][15] = "OPEN"
r5 = desk.close_trade({"id": v2.ws.rows[2][0], "price": "1", "charges": "0"}, v2.ws.rows[:1] + v2.ws.rows[2:])
check("close: finds the row again when it moved", r5["ok"] and v2.ws.rows[2][15] == "CLOSED" and v2.ws.rows[1][0] == "MOVED-ROW", r5)
check("no V2 sheet configured -> refused, nothing written", not sp.ShopDesk({}, lambda: v2, "").add_trade(req)["ok"])

# 8. P&L marks
tr = sp.trade_rows([sp.TRADE_HEADER] + [r for r in sp.make_legs(req, SCRIP, now)])
tot = sp.mark_trades(tr, {legs[0][7]: 10.0, legs[1][7]: 4.0})
check("open P&L: short put 13.5 -> 10 and long put 6 -> 4 on 3750 each",
      tot["open_pnl"] == round((13.5 - 10) * 3750 + (4 - 6) * 3750, 2) and tot["open"] == 2, tot)
check("charges estimate is sensible for 1 lot of options", 40 < sp.est_charges("PE", "SELL", 13.5, 3, 1875) < 200,
      sp.est_charges("PE", "SELL", 13.5, 3, 1875))

# 9. lazy: nothing refreshes unless the tab was viewed recently
calls = []
sp.market_open = lambda t=None: False          # outside market hours: lazy
sp.in_window = lambda a, b, t=None: False
d2 = sp.ShopDesk({"SHOP_IDLE_MINS": "30"}, lambda: calls.append("sheet") or FakeGC(), "V2ID")
d2.refresh_scrip = lambda: calls.append("scrip")
d2.refresh_candles = lambda: calls.append("candles")
d2.refresh_news = lambda: calls.append("news")
d2.step()
check("idle tab: no sheet, Yahoo, news or AngelOne calls", calls == [], calls)
d2.viewed = sp.time.time()
d2.at["scrip"] = sp.time.time()
d2.scrip = SCRIP
d2.step()
check("viewed tab: sheet read (once), candles, news", calls.count("sheet") == 1 and "candles" in calls and "news" in calls, calls)
calls.clear()
d2.step()
check("second pass within 2 min: no new sheet read", "sheet" not in calls, calls)


class Meter:
    QUOTE_HOUR_LIMIT = 5000

    def __init__(self, hour):
        self.hour = hour

    def read_session(self):
        return {"jwt": "x"}

    def quote_meter(self, ep, add=0):
        return self.hour, 0

    def _attach(self, s, t):
        return object()


sys.modules["ao_session"] = Meter(4300)
smart, _, why = d2._ao()
check("AngelOne busy (86% of the hour used): no price calls from the dashboard", smart is None and "busy" in why, why)
sys.modules["ao_session"] = Meter(100)
smart, _, why = d2._ao()
check("AngelOne quiet: saved session used", smart is not None and not why, why)

# 9b. market hours: keeps refreshing even when nobody has the tab open
sp.market_open = lambda t=None: True
sp.in_window = lambda a, b, t=None: True
calls.clear()
d3 = sp.ShopDesk({}, lambda: calls.append("sheet") or FakeGC(), "V2ID")
d3.scrip = SCRIP
d3.at["scrip"] = sp.time.time()
for k in ("refresh_candles", "refresh_news", "refresh_prices", "refresh_oi", "refresh_margin"):
    setattr(d3, k, (lambda k: lambda: calls.append(k))(k))
d3.step()
check("08:12-16:24 + market hours, tab never opened: sheet, candles, OI and prices still refresh",
      {"sheet", "refresh_candles", "refresh_oi", "refresh_prices"} <= set(calls), calls)
d4 = sp.ShopDesk({"SHOP_MARKET_ALWAYS": "0"}, lambda: calls.append("x") or FakeGC(), "V2ID")
calls.clear()
d4.step()
check("SHOP_MARKET_ALWAYS=0: back to only-while-viewed", calls == [], calls)


# 9c. open interest
check("build-up: price down + OI up = short build-up", sp.buildup_of(-1.2, 5000) == "Short Built Up")
check("build-up: price up + OI down = short covering", sp.buildup_of(0.8, -3000) == "Short Covering")
check("build-up: price down + OI down = long unwinding", sp.buildup_of(-0.5, -10) == "Long Unwinding")
chain = [(1100.0, "PE", {"opnInterest": "900000"}), (1160.0, "PE", {"opnInterest": "1500000"}),
         (1200.0, "PE", {"opnInterest": "300000"}), (1200.0, "CE", {"opnInterest": "1200000"}),
         (1240.0, "CE", {"opnInterest": "2000000"}), (1160.0, "CE", {"opnInterest": "100000"})]
o = sp.oi_summary(1186.0, {"opnInterest": "4200000", "percentChange": "0.9", "ltp": "1188"}, chain, None, 0.95, 4000000.0)
check("OI: change vs the last reading of an earlier day; OI up + price up = long build-up",
      o["fut_oi_chg"] == 200000 and o["buildup"] == "Long Built Up" and o["fut_oi_chg_pct"] == 5.0, o)
check("OI: put wall = biggest put OI at or below the price, call wall above, chain PCR",
      o["pe_wall"] == 1160 and o["ce_wall"] == 1240 and o["pcr"] == round(2700000 / 3300000, 2), o)
o2 = sp.oi_summary(1186.0, {"opnInterest": "4200000", "percentChange": "-1.5"}, chain, ("Short Built Up", 350000.0))
check("OI: AngelOne's build-up list wins when the stock is on it", o2["buildup"] == "Short Built Up" and o2["fut_oi_chg"] == 350000, o2)
sg = {x["key"]: x for x in sp.oi_signs(o, 1186.0)}
check("OI signs: long build-up +1, put writers within 5% and PCR >= 0.8 +1", sg["oi_fut"]["ok"] and sg["oi_put"]["ok"], sg)
base = {"signs": [{"key": "rsi_turn", "ok": True, "pts": 2, "bad": False}, {"key": "candle", "ok": True, "pts": 2, "bad": False},
                  {"key": "support", "ok": True, "pts": 1, "bad": False}], "score": 5, "verdict": "Early signs", "close": 1186.0}
m1 = sp.merge_oi(base, o)
check("merge: 5 chart + 2 OI = 7/12 -> strong", m1["score"] == 7 and m1["max_score"] == 12 and m1["verdict"] == "Strong reversal signs"
      and m1["pe_wall"] == 1160, (m1["score"], m1["verdict"]))
m2 = sp.merge_oi(base, o2)
check("merge: short build-up is a warning (-1): 5 + 1 - 1 = 5/12 -> early", m2["score"] == 5 and m2["verdict"] == "Early signs",
      (m2["score"], [x for x in m2["signs"] if x["key"].startswith("oi")]))
check("merge: no OI reading -> score stays out of 10", sp.merge_oi(base, None)["max_score"] == 10 and sp.merge_oi(base, None)["score"] == 5)
idea_w = sp.suggest(stock, {**an, "pe_wall": 1060.0}, SCRIP, today, 12)
check("idea: put sold at or below the biggest put-OI strike when it is within 2 moves", idea_w["legs"][0]["strike"] <= 1060, idea_w["legs"])


class FakeSmart:
    def __init__(self):
        self.calls = []

    def getMarketData(self, mode, toks):
        self.calls.append(("q", mode, len(toks["NFO"])))
        out = []
        for t in toks["NFO"]:
            oi = 2000000 if t == "FUTTOK" else 100000 + (hash(t) % 7) * 50000
            out.append({"symbolToken": t, "opnInterest": oi, "percentChange": 1.1, "ltp": 1190})
        return {"status": True, "data": {"fetched": out}}

    def oIBuildup(self, p):
        self.calls.append(("b", p["datatype"]))
        if p["datatype"] == "Short Covering":
            return {"data": [{"tradingSymbol": "ADANIGREEN29DEC26FUT", "netChangeOpnInterest": "-120000"}]}
        return {"data": []}

    def putCallRatio(self):
        self.calls.append(("pcr",))
        return {"data": [{"tradingSymbol": "ADANIGREEN29DEC26FUT", "pcr": 0.91}]}


fs = FakeSmart()
d5 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
d5.scrip = {**SCRIP, "fut": {"ADANIGREEN": [["2026-12-29", "ADANIGREEN29DEC26FUT", "FUTTOK"]]}}
d5.st["list"] = {"top": [], "bottom": [{"name": "Adani Green Energy", "cmp": 1186}]}
d5.st["master"] = {"Adani Green Energy": {"symbol": "ADANIGREEN"}}
d5.st["analysis"]["ADANIGREEN"] = {**base, "close": 1186.0, "hv20": 0.35}
d5._ao = lambda: (fs, Meter(100), "")
d5.refresh_oi()
oi = d5.st["oi"].get("ADANIGREEN") or {}
qcalls = [c for c in fs.calls if c[0] == "q"]
check("refresh_oi: FULL quotes in batches of <= 50, 4 build-up calls, 1 PCR call",
      qcalls and all(c[1] == "FULL" and c[2] <= 50 for c in qcalls) and sum(1 for c in fs.calls if c[0] == "b") == 4
      and sum(1 for c in fs.calls if c[0] == "pcr") == 1, fs.calls)
check("refresh_oi: short covering from AngelOne's list, PCR, walls, saved for tomorrow's change",
      oi.get("buildup") == "Short Covering" and oi.get("pcr_api") == 0.91 and oi.get("pe_wall") and oi.get("ce_wall")
      and d5.st["fut_oi_days"]["ADANIGREEN"]["oi"] == 2000000, oi)
check("refresh_oi: only strikes within 10% of the price, at most 15 a side",
      sum(c[2] for c in qcalls) <= 31, sum(c[2] for c in qcalls))
snap5 = d5.snapshot([sp.TRADE_HEADER])
an5 = snap5["bottom"][0]["analysis"]
check("snapshot: OI merged into the score shown on the page", an5["max_score"] == 12 and any(x["key"] == "oi_fut" for x in an5["signs"]), an5)
del sys.modules["ao_session"]

# 9d. Telegram alerts
sent = []
d6 = sp.ShopDesk({"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}, lambda: FakeGC(), "V2ID")
d6.send = lambda text: sent.append(text) or True
d6.scrip = SCRIP
d6.st["list"] = {"top": [], "bottom": [{"name": "Adani Green Energy", "cmp": 1186, "vs20_pct": -10.2}]}
d6.st["master"] = {"Adani Green Energy": {"symbol": "ADANIGREEN"}}
t10 = dt.datetime(2026, 12, 10, 11, 0, tzinfo=sp.IST)
strong_an = {**base, "close": 1186.0, "hv20": 0.35, "rsi": 31.0, "day": "2026-12-10", "support": 1130.0, "dma20": 1320.7}
d6.st["analysis"]["ADANIGREEN"] = {**strong_an, "signs": base["signs"][:2], "score": 4, "verdict": "Early signs"}
_now10, sp.now_ist = sp.now_ist, lambda: t10     # the idea and the out-of-date check go by "today"
check("alert: early signs -> no Telegram at the default level (strong)", d6.check_alerts(t10) == [] and not sent)
d6.st["analysis"]["ADANIGREEN"] = strong_an
d6.st["oi"]["ADANIGREEN"] = o
got = d6.check_alerts(t10)
check("alert: strong signs (with OI 7/12) -> one Telegram", got == ["ADANIGREEN"] and len(sent) == 1, (got, sent))
txt = sent[0] if sent else ""
check("alert text has the signs found, the OI line and the option idea",
      "Score 7/12" in txt and "✓" in txt and "OI:" in txt and "Idea: Sell ADANIGREEN" in txt, txt)
check("alert: not again the same day", d6.check_alerts(t10 + dt.timedelta(minutes=15)) == [] and len(sent) == 1)
check("alert: again the next day", d6.check_alerts(t10 + dt.timedelta(days=1)) == [], "candle is still 10 Dec")
d6.st["analysis"]["ADANIGREEN"] = {**strong_an, "day": "2026-12-11"}
check("alert: next day's candle -> alerts again", d6.check_alerts(t10 + dt.timedelta(days=1)) == ["ADANIGREEN"] and len(sent) == 2)
d6.st["analysis"]["ADANIGREEN"] = {**strong_an, "day": "2026-12-14"}
check("alert: outside 09:45-15:30 -> nothing", d6.check_alerts(dt.datetime(2026, 12, 14, 9, 20, tzinfo=sp.IST)) == [])
d7 = sp.ShopDesk({"SHOP_ALERT_LEVEL": "early"}, lambda: FakeGC(), "V2ID")
s7 = []
d7.send = lambda text: s7.append(text) or True
d7.st.update(list=d6.st["list"], master=d6.st["master"])
d7.st["analysis"]["ADANIGREEN"] = {**strong_an, "signs": base["signs"][:2], "score": 4, "verdict": "Early signs"}
r1 = d7.check_alerts(t10)
d7.st["analysis"]["ADANIGREEN"] = {**strong_an, "verdict": "Strong reversal signs"}
r2 = d7.check_alerts(t10 + dt.timedelta(minutes=30))
r3 = d7.check_alerts(t10 + dt.timedelta(minutes=45))
check("SHOP_ALERT_LEVEL=early: early alerts, then once more when it turns strong, then quiet", r1 and r2 and not r3 and len(s7) == 2, (r1, r2, r3))
d8 = sp.ShopDesk({"SHOP_ALERTS": "0"}, lambda: FakeGC(), "V2ID")
d8.send = lambda text: (_ for _ in ()).throw(AssertionError("sent"))
d8.st.update(list=d6.st["list"], master=d6.st["master"])
d8.st["analysis"]["ADANIGREEN"] = strong_an
check("SHOP_ALERTS=0: never sends", d8.check_alerts(t10) == [])
d9 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
d9.send = lambda text: False
d9.st.update(list=d6.st["list"], master=d6.st["master"])
d9.st["analysis"]["ADANIGREEN"] = strong_an
d9.check_alerts(t10)
check("a failed send is retried next pass (not marked as alerted)", "ADANIGREEN" not in d9.st["alerted"])

sp.now_ist = _now10

# 10. demo snapshot (what the page gets)
dd = sp.ShopDesk({}, None, "", demo=True)
snap = dd.snapshot(dd.demo_trade_values())
check("demo: bottom list with analysis, reasons, idea and trades", snap["bottom"] and all("idea" in b and "reasons" in b for b in snap["bottom"])
      and snap["trades"] and "open_pnl" in snap["trade_summary"])
check("demo: sorted by score, best first", [b["analysis"]["score"] for b in snap["bottom"]] ==
      sorted([b["analysis"]["score"] for b in snap["bottom"]], reverse=True))


# 11. AngelOne daily candles (08:10 login) with Yahoo as backup
class CandleSmart:
    def __init__(self):
        self.asked = []

    def getCandleData(self, p):
        self.asked.append(p["symboltoken"])
        if p["symboltoken"] == "NOPE":
            return {"data": None}
        base = 26000 if p["symboltoken"] == sp.NIFTY_TOKEN else 1200
        d0 = dt.date(2026, 1, 1)
        rows = [[f"{d0 + dt.timedelta(days=i)}T00:00:00+05:30", base + i, base + i + 5, base + i - 5, base + i + 1, 1000 + i]
                for i in range(120)]
        return {"status": True, "data": rows}


cs = CandleSmart()
c1 = sp.ao_daily(cs, "3563", now=dt.datetime(2026, 12, 10, 8, 15, tzinfo=sp.IST))
check("ao_daily: AngelOne rows -> candles", c1 and len(c1["t"]) == 120 and c1["c"][-1] == 1200 + 119 + 1 and c1["t"][0] == dt.date(2026, 1, 1))
d10 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
d10.scrip = {**SCRIP, "eq": {"ADANIGREEN": "3563", "TATASTEEL": "NOPE"}}
d10.st["list"] = {"top": [], "bottom": [{"name": "Adani Green Energy"}, {"name": "Tata Steel"}]}
d10.st["master"] = {"Adani Green Energy": {"symbol": "ADANIGREEN"}, "Tata Steel": {"symbol": "TATASTEEL"}}
sys.modules["ao_session"] = Meter(100)
d10._ao = lambda login=False: (cs, Meter(100), "")
_yd = sp.yahoo_daily
sp.yahoo_daily = lambda sym, *a, **k: candles(down) if sym == "TATASTEEL.NS" else None
_sl = sp.time.sleep
sp.time.sleep = lambda x: None
d10.refresh_candles()
check("refresh_candles: AngelOne first (NIFTY + stock), Yahoo backup when AngelOne has nothing",
      "ADANIGREEN" in d10.st["analysis"] and "TATASTEEL" in d10.st["analysis"] and sp.NIFTY_TOKEN in cs.asked
      and d10.st["candles_src"] == "AngelOne + Yahoo" and d10.st["candles_note"] == "", d10.st["candles_src"])
sp.yahoo_daily = lambda *a, **k: None
d10.st["analysis"].clear()
d10.scrip["eq"]["ADANIGREEN"] = "NOPE"
os.remove(sp.CANDLE_CACHE_FILE)     # nothing saved yet either
d10.refresh_candles()
check("refresh_candles: nothing from either -> a note on the page, not a silent 'checking'",
      "no chart data for 2 of 2 stocks" in d10.st["candles_note"], d10.st["candles_note"])
check("refresh_candles: each stock gets its reason (AngelOne + Yahoo) and the last try time",
      set(d10.st["candle_fail"]) == {"ADANIGREEN", "TATASTEEL"} and "AngelOne sent no candles" in d10.st["candle_fail"]["ADANIGREEN"]
      and "Yahoo" in d10.st["candle_fail"]["ADANIGREEN"] and d10.st["candles_tried"], d10.st["candle_fail"])
snap = d10.snapshot([])
check("snapshot carries candle_fail + candles_tried for the cards", snap["candle_fail"] and snap["candles_tried"])
_iw = sp.in_window
sp.in_window = lambda a, b, t=None: True
d10.refresh_candles()
check("refresh_candles: failure in the active window -> due again after 3 minutes",
      abs((d10.at["candles"] + 900) - (time.time() + 180)) < 5)

# 11a. 17 Dec 2026: "Access denied because of exceeding access rate" / Yahoo 429 for 10 of 15 stocks.
class RateSmart(CandleSmart):
    """getCandleData refused for the request limit unless allowed; FULL quote gives today's candle."""
    def __init__(self, refuse=0):
        super().__init__()
        self.refuse, self.full = refuse, []

    def getCandleData(self, p):
        if self.refuse:
            self.refuse -= 1
            raise Exception("Couldn't parse the JSON response received from the server: b'Access denied because of exceeding access rate'")
        return super().getCandleData(p)

    def getMarketData(self, mode, toks):
        self.full.append((mode, list(toks["NSE"])))
        return {"status": True, "data": {"fetched": [
            {"symbolToken": t, "open": 1300, "high": 1330, "low": 1290, "ltp": 1325, "tradeVolume": 5000,
             "exchTradeTime": dt.datetime.now(sp.IST).strftime("%d-%b-%Y %H:%M:%S")} for t in toks["NSE"]]}}


class Meter2(Meter):
    def __init__(self):
        super().__init__(100)
        self.counts = {}

    def quote_meter(self, ep, add=0):
        self.counts[ep] = self.counts.get(ep, 0) + add
        return self.hour, 0


naps = []
sp.time.sleep = lambda x: naps.append(x)
if os.path.exists(sp.CANDLE_CACHE_FILE):
    os.remove(sp.CANDLE_CACHE_FILE)
rs, m2 = RateSmart(), Meter2()
d13 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
d13.scrip = {**SCRIP, "eq": {"ADANIGREEN": "3563", "TATASTEEL": "3499"}}
d13.st["list"] = d10.st["list"]
d13.st["master"] = d10.st["master"]
d13._ao = lambda login=False: (rs, m2, "")
sp.yahoo_daily = lambda *a, **k: None
d13.refresh_candles()
check("cache: first pass fetches history once per symbol (NIFTY + 2) and today's candle in ONE FULL quote",
      len(rs.asked) == 3 and len(rs.full) == 1 and rs.full[0][0] == "FULL" and len(rs.full[0][1]) == 3
      and m2.counts == {"getCandleData": 3, "getMarketData": 1}, (rs.asked, rs.full, m2.counts))
an = d13.st["analysis"].get("ADANIGREEN") or {}
check("today's candle from the quote is the last candle analysed",
      an.get("close") == 1325 and an.get("day") == dt.datetime.now(sp.IST).date().isoformat(), an)
check("AngelOne history calls are spaced (>= 1 s between them)", naps and min(naps) >= 1.0, naps)
for _ in range(3):
    d13.refresh_candles()
check("cache: later passes the same day make NO history calls, only one quote each",
      len(rs.asked) == 3 and len(rs.full) == 4 and m2.counts["getCandleData"] == 3, (rs.asked, len(rs.full)))
check("cache file written (survives a restart)", "ADANIGREEN" in json.load(open(sp.CANDLE_CACHE_FILE)))

# access-rate refusal: waits and retries, then the stock is fine
os.remove(sp.CANDLE_CACHE_FILE)
naps.clear()
rs2 = RateSmart(refuse=1)
d14 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
d14.scrip, d14.st["list"], d14.st["master"] = d13.scrip, d13.st["list"], d13.st["master"]
d14._ao = lambda login=False: (rs2, Meter2(), "")
d14.refresh_candles()
check("access-rate refusal: waits 3 s and retries the same call, nothing missing",
      3 in naps and not d14.st["candle_fail"] and {"ADANIGREEN", "TATASTEEL"} <= set(d14.st["analysis"]), (naps, d14.st["candle_fail"]))

# refused every time: AngelOne history rests (no hammering), Yahoo backup used, stocks still analysed
os.remove(sp.CANDLE_CACHE_FILE)
rs3 = RateSmart(refuse=99)
d15 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
d15.scrip, d15.st["list"], d15.st["master"] = d13.scrip, d13.st["list"], d13.st["master"]
d15._ao = lambda login=False: (rs3, Meter2(), "")
ycalls = []
sp.yahoo_daily = lambda sym, *a, **k: ycalls.append(sym) or candles(down)
d15.refresh_candles()
check("refused 3 times -> AngelOne history rests for the pass (3 tries, not 3 per stock), Yahoo fills all",
      rs3.refuse == 96 and len(ycalls) == 3 and not d15.st["candle_fail"] and d15.ao_hist_rest > time.time(),
      (rs3.refuse, ycalls, d15.st["candle_fail"]))

# both down on a later day: yesterday's saved history is used, with a note, instead of "no chart data"
cache = json.load(open(sp.CANDLE_CACHE_FILE))
for v in cache.values():
    v["fetched"] = "2026-01-01"
json.dump(cache, open(sp.CANDLE_CACHE_FILE, "w"))
sp.yahoo_daily = lambda *a, **k: None
d15.st["analysis"].clear()
d15.refresh_candles()
check("both sources down -> saved candles used, note says so, nothing missing",
      not d15.st["candle_fail"] and {"ADANIGREEN", "TATASTEEL"} <= set(d15.st["analysis"])
      and "saved candles" in d15.st["candles_note"], d15.st["candles_note"])

# Yahoo: a 429 is not retried and Yahoo then rests
sp.yahoo_daily = _yd
class R429:
    status_code = 429
_rq = sys.modules.get("requests")
class FakeReq:
    n = 0
    @staticmethod
    def get(*a, **k):
        FakeReq.n += 1
        return R429()
sys.modules["requests"] = FakeReq
sp._YAHOO["rest_until"] = 0
r1 = sp.yahoo_daily("X.NS")
r2 = sp.yahoo_daily("Y.NS")
check("Yahoo 429: one call, no retry, then resting (no call for the next stock)",
      r1 is None and r2 is None and FakeReq.n == 1 and "resting" in sp.YAHOO_ERR["last"], (FakeReq.n, sp.YAHOO_ERR))
if _rq is not None:
    sys.modules["requests"] = _rq
else:
    del sys.modules["requests"]
sp._YAHOO["rest_until"] = 0
sp.time.sleep = lambda x: None

# 11b. no shared session in the window: the tab logs in once (like the bots after 09:14), never outside it
class NoSess(Meter):
    def __init__(self):
        super().__init__(100)
        self.saved, self.logins = None, 0

    def read_session(self):
        return self.saved

    def _get_or_login(self, who, t, log):
        self.logins += 1
        self.saved = {"jwt": "new"}
        return object(), True


ns = NoSess()
sys.modules["ao_session"] = ns
d11 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
_now = sp.now_ist
sp.now_ist = lambda: dt.datetime(2026, 12, 10, 10, 0, tzinfo=sp.IST)
smart, _, why = d11._ao()
check("no session, plain call (prices): no login", smart is None and ns.logins == 0 and "no AngelOne session" in why, why)
smart, _, why = d11._ao(login=True)
check("no session in the window, chart check: logs in once and uses it", smart is not None and ns.logins == 1, why)
ns.saved = None
smart, _, why = d11._ao(login=True)
check("login not retried within 10 minutes", smart is None and ns.logins == 1, why)
sp.in_window = lambda a, b, t=None: a <= sp.now_ist().strftime("%H:%M") < b    # clock-driven for the next checks
d11.ao_login_tried = 0
sp.now_ist = lambda: dt.datetime(2026, 12, 10, 16, 26, tzinfo=sp.IST)
smart, _, why = d11._ao(login=True)
check("after 16:24 (logout time): never logs in", smart is None and ns.logins == 1, why)
d12 = sp.ShopDesk({"SHOP_AO_LOGIN": "0"}, lambda: FakeGC(), "V2ID")
sp.now_ist = lambda: dt.datetime(2026, 12, 10, 10, 0, tzinfo=sp.IST)
smart, _, why = d12._ao(login=True)
check("SHOP_AO_LOGIN=0: never logs in", smart is None and ns.logins == 1, why)
sp.now_ist, sp.in_window = _now, _iw
sys.modules["ao_session"] = Meter(100)
sp.yahoo_daily, sp.time.sleep = _yd, _sl
del sys.modules["ao_session"]

# 12. morning view (09:00)
dm = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
mv = []
dm.send = lambda text: mv.append(text) or True
dm.scrip = SCRIP
dm.st.update(list=d6.st["list"], master=d6.st["master"])
dm.st["analysis"]["ADANIGREEN"] = {**strong_an, "day": "2026-12-09"}
dm.st["candles_at"] = "2026-12-10 08:12"
check("morning view: not before 09:00", not dm.morning_digest(dt.datetime(2026, 12, 10, 8, 40, tzinfo=sp.IST)) and not mv)
_now9 = sp.now_ist
sp.now_ist = lambda: dt.datetime(2026, 12, 10, 9, 0, tzinfo=sp.IST)     # the idea's expiry depends on "today"
_mv_ok = dm.morning_digest(dt.datetime(2026, 12, 10, 9, 0, tzinfo=sp.IST))
sp.now_ist = _now9
check("morning view: once at 09:00 with each stock's verdict and idea",
      _mv_ok and len(mv) == 1 and "Adani Green Energy" in mv[0]
      and "ADANIGREEN 1080" in mv[0] and "5/10" in mv[0], mv)
check("morning view: not twice a day", not dm.morning_digest(dt.datetime(2026, 12, 10, 11, 0, tzinfo=sp.IST)) and len(mv) == 1)
check("morning view: not on Saturday", not dm.morning_digest(dt.datetime(2026, 12, 12, 9, 5, tzinfo=sp.IST)))
dm2 = sp.ShopDesk({"SHOP_DIGEST_AT": ""}, lambda: FakeGC(), "V2ID")
dm2.send = lambda t: (_ for _ in ()).throw(AssertionError("sent"))
check("SHOP_DIGEST_AT empty: off", not dm2.morning_digest(dt.datetime(2026, 12, 10, 9, 5, tzinfo=sp.IST)))

# 13. a missing session is never shown as a current signal (22 Dec 2026: Monday's candle missing on Tuesday)
_now13 = sp.now_ist
sp.now_ist = lambda: dt.datetime(2026, 12, 22, 7, 33, tzinfo=sp.IST)
check("previous_session skips the weekend and holidays",
      sp.previous_session(dt.date(2026, 12, 28), {"2026-12-25"}) == dt.date(2026, 12, 24))
dm3 = sp.ShopDesk({}, lambda: FakeGC(), "V2ID")
dm3.scrip = SCRIP
dm3.st.update(list=d6.st["list"], master=d6.st["master"], oi={})
dm3.st["analysis"]["ADANIGREEN"] = {**strong_an, "day": "2026-12-18"}
idea = next(iter(dm3.ideas().values()))
check("chart behind the last session: flagged, no strikes",
      dm3.merged("ADANIGREEN").get("behind") and not idea["legs"] and "out of date" in idea["action"], idea)
dm3.st["analysis"]["ADANIGREEN"] = {**strong_an, "day": "2026-12-21"}
check("chart up to the last session: not flagged", not dm3.merged("ADANIGREEN").get("behind"))
st = sp.mark_trades([{"status": "OPEN", "token": "1", "entry": 10.0, "qty": 5, "side": "SELL"}], {})
check("open trade without a price is counted as unpriced", st["unpriced"] == 1, st)
sp.now_ist = _now13

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
