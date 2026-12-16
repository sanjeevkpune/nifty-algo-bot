#!/usr/bin/env python3
"""
test_hedges.py  --  offline tests for the hedges added on 3 Dec 2026 to the Adaptive Strangle and Lemonn v4
(buy a cheap OTM CE + PE first, confirm both, only then sell; exits close the shorts first, then the hedges).

No AngelOne, no orders, no Telegram, no sheet: the simulated AngelOne + clock of test_lemonn_angelone.py.

    python3 tests/test_hedges.py        (exit code 0 = all passed)

Scenarios
  A1. Adaptive LIVE full day: hedges bought and in the position book BEFORE the first sell; hedges are the
      strike nearest the short (and beyond the roll distance) at <= Rs 5; time exit buys back the shorts
      before selling the hedges; everything flat; the sheet row carries margin with / without hedges + hedges.
  A2. Adaptive LIVE, the PE hedge never fills: the CE hedge is sold back, NO short is sold, a SKIPPED row
      with the hedge cost is written, the run lock says skipped, everything flat.
  A3. Adaptive PAPER: same plan, no orders at all.
  A4. Adaptive with ADAPTIVE_HEDGE off: old behaviour (no hedge legs).
  A5. Adaptive LIVE, not enough free funds for the hedged strangle: no order at all.
  A6. Adaptive LIVE CE roll: the short moves 100 pts out, the hedge stays (bought once, sold once).
  V1. Lemonn v4 LIVE full day: same order rules; backup stops only on the short legs; daily sheet row is
      written under the tab's own header (it has an extra 'Source' column) with the new columns added.
  V2. Lemonn v4 LIVE, the PE hedge never fills: no straddle, CE hedge sold back, decision says why.
  V3. Lemonn v4 PAPER: four legs, margin without hedges recorded, no orders.
  H1. choose_hedge: nearest at <= Rs 5, else the cheapest, None when nothing is priced.
"""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
_os.environ.setdefault("HAND_CLOSE_STATE_DIR", __import__("tempfile").mkdtemp(prefix="hc_"))   # never the real book cache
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
import time
import types

HERE = _REPO
sys.path.insert(0, HERE)
for k in ("API_KEY", "CLIENT_CODE", "PIN", "TOTP_SECRET"):
    os.environ.setdefault(k, "x")
os.environ["PAPER_MODE"] = "0"
for name in ("SmartApi", "pyotp", "gspread"):
    if name not in sys.modules:
        try:
            __import__(name)
        except ImportError:
            m = types.ModuleType(name)
            m.SmartConnect = object
            sys.modules[name] = m

import test_lemonn_angelone as T          # noqa: E402  (sets the safe env: blank sheet / Telegram ids, temp state dir)
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GSHEET_ID_V2"):
    os.environ[k] = "x"                      # the adaptive bot exits without them; Telegram and sheet are stubbed
import adaptive_strangle_v2 as A            # noqa: E402
import pandas as pd                          # noqa: E402
from hedge_pick import choose_hedge          # noqa: E402

ab, v4 = T.ab, T.v4
DAY, at, Clock, FakeSmart, make_prices = T.DAY, T.at, T.Clock, T.FakeSmart, T.make_prices
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))


class BlockingSmart(FakeSmart):
    """FakeSmart where BUY orders on the `block` tokens never fill (they rest until cancelled)."""

    def __init__(self, *a, block=(), **k):
        super().__init__(*a, **k)
        self.block = set(block)

    def placeOrder(self, params):
        if params["transactiontype"] == "BUY" and params["symboltoken"] in self.block and params["variety"] == "NORMAL":
            self.n += 1
            o = dict(params, orderid=str(self.n), filledshares="0", averageprice=0, status="open",
                     orderstatus="open", quantity=int(params["quantity"]), text="")
            self.orders.append(o)
            return o["orderid"]
        return super().placeOrder(params)


# ------------------------------------------------------------------ Adaptive Strangle harness
NEXT_EXP = DAY + dt.timedelta(days=7)


def adaptive_master():
    rows = []
    for k in T.STRIKES:
        for opt in ("CE", "PE"):
            rows.append({"name": "NIFTY", "instrumenttype": "OPTIDX", "strike": float(k), "symbol": f"{k}{opt}",
                         "token": f"{k}{opt}", "expirydate": NEXT_EXP, "lotsize": 65})
    return pd.DataFrame(rows)


def run_adaptive(fake, clock, paper=False, hedge=True, funds=None):
    """One adaptive day on the simulated market. Returns (bot, sheet rows, telegram messages, lock dict)."""
    A.PAPER_MODE, A.HEDGE_ENABLED = paper, hedge
    A.now_ist = clock.now
    time.sleep, time.time = clock.sleep, clock.time
    if funds is not None:
        fake.funds_free = funds
    rows, msgs = [], []
    A.tg = lambda m: msgs.append(m)
    cwd = os.getcwd()
    os.chdir(tempfile.mkdtemp(prefix="adaptive_hedge_"))
    try:
        b = A.Bot()

        def login():
            b.smart = fake

        def load_master():
            b.options_df, b.expiry = adaptive_master(), NEXT_EXP
        b.login, b.load_master = login, load_master
        b.check_filters = lambda: (True, 24000.0, 0.1, 60.0, "PASSED")
        b.log_sheet = lambda row: rows.append(_row(b, row))
        b.run()
        lock = json.load(open(b.lock_path)) if os.path.exists(b.lock_path) else {}
    finally:
        os.chdir(cwd)
        time.sleep, time.time = T.REAL_SLEEP, T.REAL_TIME
    return b, rows, msgs, lock


def _row(b, row):
    """What log_sheet would write (the 18 base columns + margin / hedge columns), without touching any sheet."""
    if len(row) == 18:
        row = list(row) + [b.margin_used or "", b.margin_naked or ""] + b.hedge_cols()
    return row


def idx(orders, pred):
    return [i for i, o in enumerate(orders) if pred(o)]


def a1_live_full_day():
    clock = Clock(at(9, 40))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    b, rows, msgs, lock = run_adaptive(fake, clock)
    legs = {l.role: l for l in b.legs}
    o = [x for x in fake.orders if x["variety"] == "NORMAL"]
    hedge_toks = {legs["HEDGE_CE"].token, legs["HEDGE_PE"].token} if "HEDGE_CE" in legs and "HEDGE_PE" in legs else set()
    short_toks = {legs["SHORT_CE"].token, legs["SHORT_PE"].token} if "SHORT_CE" in legs else set()
    hb = idx(o, lambda x: x["symboltoken"] in hedge_toks and x["transactiontype"] == "BUY" and x["status"] == "complete")
    ss = idx(o, lambda x: x["symboltoken"] in short_toks and x["transactiontype"] == "SELL")
    sb = idx(o, lambda x: x["symboltoken"] in short_toks and x["transactiontype"] == "BUY")
    hs = idx(o, lambda x: x["symboltoken"] in hedge_toks and x["transactiontype"] == "SELL")
    check("A1 adaptive live: both hedges bought before the first short is sold",
          len(hb) == 2 and ss and max(hb) < min(ss), (hb, ss))
    ce, pe, hce, hpe = legs.get("SHORT_CE"), legs.get("SHORT_PE"), legs.get("HEDGE_CE"), legs.get("HEDGE_PE")
    gap = A.HEDGE_MIN_GAP_PTS
    check("A1 hedges: beyond short +/- roll gap, premium <= Rs 5 (+ slippage), nearest such strike",
          hce and hpe and hce.strike >= ce.strike + gap and hpe.strike <= pe.strike - gap
          and hce.entry_px <= 5.5 and hpe.entry_px <= 5.5
          and fake.prices(at(9, 45))[f"{hce.strike - 50}CE"] > 5 and fake.prices(at(9, 45))[f"{hpe.strike + 50}PE"] > 5,
          (ce and ce.strike, hce and (hce.strike, hce.entry_px), pe and pe.strike, hpe and (hpe.strike, hpe.entry_px)))
    check("A1 time exit: shorts bought back before the hedges are sold", sb and hs and max(sb) < min(hs), (sb, hs))
    check("A1 everything flat, no order left open",
          all(v == 0 for v in fake.net.values()) and not any(x["status"] in ("open", "trigger pending") for x in fake.orders),
          fake.net)
    stops = [x for x in fake.orders if x["variety"] == "STOPLOSS"]
    check("A1 backup stops only on the short legs", stops and {x["symboltoken"] for x in stops} <= short_toks)
    traded = [r for r in rows if r[3] == "TRADED"]
    r = traded[0] if traded else []
    check("A1 sheet row: margin with hedges, margin without hedges, hedge symbols and premium",
          len(r) == 23 and r[18] and r[19] and r[20] == hce.symbol and r[21] == hpe.symbol
          and abs(r[22] - (hce.entry_px + hpe.entry_px)) < 0.01, r[-6:])
    check("A1 telegram: deploy message names the hedges", any("Hedges bought + confirmed first" in m for m in msgs))
    check("A1 run lock records the hedge legs (other bots avoid these strikes)",
          sum(1 for l in lock.get("legs", []) if l["role"].startswith("HEDGE_")) == 2)


def a2_live_hedge_not_filled():
    clock = Clock(at(9, 40))
    fake = BlockingSmart(clock, make_prices(lambda t: 24000), block={f"{k}PE" for k in T.STRIKES})
    b, rows, msgs, lock = run_adaptive(fake, clock)
    sells_on_shorts = [x for x in fake.orders if x["transactiontype"] == "SELL" and not any(
        l.token == x["symboltoken"] and l.role.startswith("HEDGE_") for l in b.legs)]
    check("A2 adaptive: PE hedge not filled -> no short sold", not sells_on_shorts and not b.active("SHORT_CE"),
          [(x["symboltoken"], x["transactiontype"]) for x in fake.orders])
    check("A2 CE hedge sold back, everything flat", all(v == 0 for v in fake.net.values()) and not b.active(), fake.net)
    sk = [r for r in rows if r[3] == "SKIPPED"]
    check("A2 SKIPPED row says the strangle was NOT sold and carries the hedge cost",
          sk and "NOT sold" in sk[0][14] and sk[0][16] > 0, sk)
    check("A2 run lock is 'skipped' (no re-entry today, watchdog quiet)", lock.get("status") == "skipped", lock)
    check("A2 no pending order left", not any(x["status"] == "open" for x in fake.orders))


def a3_paper():
    clock = Clock(at(9, 40))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    b, rows, msgs, lock = run_adaptive(fake, clock, paper=True)
    roles = sorted(l.role for l in b.legs)
    check("A3 adaptive paper: hedges + shorts, no orders", roles == ["HEDGE_CE", "HEDGE_PE", "SHORT_CE", "SHORT_PE"]
          and fake.orders == [], (roles, len(fake.orders)))
    check("A3 paper: everything closed at the time exit", not b.active())


def a4_hedge_off():
    clock = Clock(at(9, 40))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    b, rows, msgs, lock = run_adaptive(fake, clock, paper=True, hedge=False)
    check("A4 ADAPTIVE_HEDGE off: old unhedged strangle", sorted(l.role for l in b.legs) == ["SHORT_CE", "SHORT_PE"])
    A.HEDGE_ENABLED = True


def a5_no_margin():
    clock = Clock(at(9, 40))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    b, rows, msgs, lock = run_adaptive(fake, clock, funds=100_000)
    check("A5 adaptive live: not enough margin for the hedged strangle -> no order",
          fake.orders == [] and rows and "Insufficient margin" in rows[0][14], rows)


def a6_roll_keeps_hedge():
    clock = Clock(at(9, 40))
    fake = FakeSmart(clock, make_prices(lambda t: 24000 if t < at(11, 0) else 24030))
    b, rows, msgs, lock = run_adaptive(fake, clock)
    ce_legs = [l for l in b.legs if l.role == "SHORT_CE"]
    hce = [l for l in b.legs if l.role == "HEDGE_CE"]
    check("A6 CE roll: short moved out, the same CE hedge kept and still beyond the new short",
          len(ce_legs) == 2 and len(hce) == 1 and hce[0].strike > ce_legs[1].strike
          and len([x for x in fake.orders if x["symboltoken"] == hce[0].token]) == 2,
          ([l.strike for l in ce_legs], [l.strike for l in hce]))
    check("A6 flat at the end", all(v == 0 for v in fake.net.values()), fake.net)


# ------------------------------------------------------------------ Lemonn v4
class FakeWS:
    def __init__(self, header):
        self.rows = [list(header)]
        self.col_count = len(header)          # like a real tab: ab.add_header_cells grows it first

    def add_cols(self, n):
        self.col_count += n

    def row_values(self, i):
        return list(self.rows[i - 1]) if len(self.rows) >= i else []

    def update_cell(self, r, c, v):
        while len(self.rows[r - 1]) < c:
            self.rows[r - 1].append("")
        self.rows[r - 1][c - 1] = v

    def append_row(self, row, value_input_option=None):
        self.rows.append(list(row))

    def append_rows(self, rows, value_input_option=None):
        self.rows.extend(list(r) for r in rows)


def v1_live_full_day():
    clock = Clock(at(9, 8))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = T.setup(v4, clock, fake, paper=False)
    msgs = []
    v4.tg = lambda m: msgs.append(m)
    bot = v4.LemonnV4AngelBot(broker=br)
    bot.log_sheet = lambda: None
    bot.run()
    st = json.load(open(bot.state_path))
    hedges = [l for l in st["legs"] if l["is_hedge"]]
    shorts = [l for l in st["legs"] if not l["is_hedge"]]
    ht, stok = {l["token"] for l in hedges}, {l["token"] for l in shorts}
    o = [x for x in fake.orders if x["variety"] == "NORMAL"]
    hb = idx(o, lambda x: x["symboltoken"] in ht and x["transactiontype"] == "BUY")
    ss = idx(o, lambda x: x["symboltoken"] in stok and x["transactiontype"] == "SELL")
    sb = idx(o, lambda x: x["symboltoken"] in stok and x["transactiontype"] == "BUY")
    hs = idx(o, lambda x: x["symboltoken"] in ht and x["transactiontype"] == "SELL")
    check("V1 v4 live: two hedges (CE + PE) bought before the straddle is sold",
          len(hedges) == 2 and {l["opt_type"] for l in hedges} == {"CE", "PE"} and hb and ss and max(hb) < min(ss),
          (hb, ss))
    k = st["info"].get("strike")
    p = fake.prices(at(10, 20))   # v4 entry 10:20 from 8 Dec 2026
    hce = [l for l in hedges if l["opt_type"] == "CE"][0]
    hpe = [l for l in hedges if l["opt_type"] == "PE"][0]
    check("V1 hedge = OTM strike nearest ATM at <= Rs 5",
          hce["strike"] > k and hpe["strike"] < k and p[f"{hce['strike']}CE"] <= 5 and p[f"{hce['strike'] - 50}CE"] > 5
          and p[f"{hpe['strike']}PE"] <= 5 and p[f"{hpe['strike'] + 50}PE"] > 5, (k, hce["strike"], hpe["strike"]))
    check("V1 time exit: shorts bought back before the hedges are sold", sb and hs and max(sb) < min(hs), (sb, hs))
    check("V1 all flat", all(v == 0 for v in fake.net.values()), fake.net)
    sl = [x for x in fake.orders if x["variety"] == "STOPLOSS"]
    check("V1 backup stops only on the short legs", len(sl) == 2 and {x["symboltoken"] for x in sl} == stok)
    check("V1 margin with and without hedges recorded",
          st["info"].get("margin_needed") and st["info"].get("margin_no_hedge") and st["info"].get("hedge_cost"),
          st["info"])
    # daily row under the real tab's header (it has an extra 'Source' column after 'Funds free')
    ws = FakeWS(list(v4.LemonnV4AngelBot.HEADER[:23]) + ["Source"])
    I = bot.info
    row = [str(DAY)] + [""] * 20 + [I.get("margin_needed"), I.get("funds_free"), I.get("margin_no_hedge"),
                                    I.get("hedge_ce"), I.get("hedge_pe"), I.get("hedge_cost")]
    bot._append_by_header(ws, bot.HEADER, row)
    hdr, last = ws.rows[0], ws.rows[-1]
    check("V1 sheet: new columns added after 'Source', values under the right names",
          hdr[23] == "Source" and hdr[24:] == ["Margin without hedges", "Hedge CE", "Hedge PE", "Hedge cost"]
          and last[hdr.index("Hedge cost")] == I.get("hedge_cost") and last[23] == ""
          and last[hdr.index("Margin needed")] == I.get("margin_needed"), (hdr[-6:], last[-6:]))
    v4.tg = T.TG4


def v2_live_hedge_not_filled():
    clock = Clock(at(9, 8))
    fake = BlockingSmart(clock, make_prices(lambda t: 24000), block={f"{k}PE" for k in T.STRIKES if k < 24000})
    br = T.setup(v4, clock, fake, paper=False)
    msgs = []
    v4.tg = lambda m: msgs.append(m)
    bot = v4.LemonnV4AngelBot(broker=br)
    bot.log_sheet = lambda: None
    bot.run()
    st = json.load(open(bot.state_path))
    shorts_sold = [x for x in fake.orders if x["transactiontype"] == "SELL" and x["symboltoken"] in ("24000CE", "24000PE")]
    check("V2 v4: PE hedge not filled -> straddle NOT sold", not shorts_sold, shorts_sold)
    check("V2 CE hedge sold back, flat, nothing left open",
          all(v == 0 for v in fake.net.values()) and not any(l["active"] for l in st["legs"])
          and not any(x["status"] == "open" for x in fake.orders), fake.net)
    check("V2 decision says why", st["info"].get("decision") == "SKIP: hedge not confirmed" and st["phase"] == "done"
          and any("Straddle NOT sold" in m for m in msgs), st["info"].get("decision"))
    v4.tg = T.TG4


def v3_paper():
    clock = Clock(at(9, 8))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = T.setup(v4, clock, fake, paper=True)
    v4.tg = lambda m: None
    bot = v4.LemonnV4AngelBot(broker=br)
    bot.log_sheet = lambda: None
    bot.run()
    st = json.load(open(bot.state_path))
    check("V3 v4 paper: 2 hedges + 2 shorts, no orders, all closed",
          len(st["legs"]) == 4 and sum(l["is_hedge"] for l in st["legs"]) == 2 and fake.orders == []
          and not any(l["active"] for l in st["legs"]), [(l["session"], l["opt_type"]) for l in st["legs"]])
    check("V3 paper: margin without hedges recorded", st["info"].get("margin_no_hedge"))
    v4.tg = T.TG4


def h1_choose():
    cands = [{"token": str(i), "strike": 100 + i} for i in range(1, 6)]
    c, px, _ = choose_hedge(cands, {"1": 9, "2": 6, "3": 4.9, "4": 3, "5": 1}, 5)
    check("H1 nearest at <= Rs 5", c["token"] == "3" and px == 4.9)
    c, px, note = choose_hedge(cands, {"1": 9, "2": 8, "3": 7}, 5)
    check("H1 nothing <= Rs 5 -> cheapest", c["token"] == "3" and "cheapest" in note)
    c, px, note = choose_hedge(cands, {}, 5)
    check("H1 no prices -> None", c is None)


if __name__ == "__main__":
    for t in (h1_choose, a1_live_full_day, a2_live_hedge_not_filled, a3_paper, a4_hedge_off, a5_no_margin, a6_roll_keeps_hedge,
              v1_live_full_day, v2_live_hedge_not_filled, v3_paper):
        try:
            t()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(t.__name__ + " raised", False, e)
    time.sleep, time.time = T.REAL_SLEEP, T.REAL_TIME
    bad = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    sys.exit(1 if bad else 0)
