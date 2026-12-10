#!/usr/bin/env python3
"""
test_v3_hedges.py  --  offline tests for the hedges added on 8 Dec 2026 to Lemonn v3 dual-session on AngelOne
(same rule as Lemonn v4 / Adaptive Strangle, PR #36: in each session buy a cheap OTM CE + PE first, confirm both,
only then sell; exits close the shorts first, then the hedges).

No AngelOne, no orders, no Telegram, no sheet: the simulated AngelOne + clock of test_lemonn_angelone.py.

    python3 tests/test_v3_hedges.py        (exit code 0 = all passed)

Scenarios (NIFTY day; the SENSEX path is the same code with BFO strikes)
  W1. LIVE full day: in BOTH sessions the two hedges are bought and in the position book before the first sell;
      each hedge is the strike nearest beyond its short strike at <= Rs 5; at each session's exit the shorts are
      bought back before the hedges are sold, and the morning hedges are gone before the afternoon ones are
      bought; exchange stops only on the shorts; margin with / without hedges recorded per session; all flat.
  W2. LIVE, the PE hedge never fills: no short sold in either session, CE hedges sold back, flat, no open order.
  W3. LIVE, hedges filled but not shown in AngelOne's position book: hedges sold back, no short sold.
  W4. PAPER: 8 legs (2 hedges + 2 shorts per session), no orders.
  W5. AO_V3_HEDGE off: old naked legs only.
  W6. LIVE, both morning shorts stopped: each morning hedge is sold as soon as its own short is stopped.
  W7. Sheet: rows written under the real tab's own header by column name; new hedge columns added at the end.
  W8. LIVE, only the CE short stopped (8 Dec 2026): the CE hedge is sold at once for the bot's own quantity; the PE
      short and PE hedge stay on until the morning exit.
  W10. LIVE full day -> 'Live P&L' gets ONE row per session (9 Dec 2026; was one per leg): both shorts named,
      "+ hedges", P&L = all four legs, sent only once each.
  W9. Expiry day (9 Dec 2026, AO_V3_EXPIRY_DAY=next, the default): the master has today's and next week's expiry ->
      both sessions trade only next week's contracts (shorts and hedges), Telegram says so (live and paper).
      AO_V3_EXPIRY_DAY=skip: no order, both sessions skipped. A non-expiry day trades the nearest expiry as before.
"""
# The repo root (bots, helpers) goes on the path and is the working folder, as for the other tests in tests/.
import os as _os
_os.environ.setdefault("HAND_CLOSE_STATE_DIR", __import__("tempfile").mkdtemp(prefix="hc_"))   # never the real book cache
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
_os.environ["PM_GATE"] = "0"   # afternoon "day green" gate (pm_gate.py) has its own test: tests/test_pm_gate.py
import json
import os
import sys
import time

import test_lemonn_angelone as T          # noqa: E402  (safe env: blank sheet / Telegram ids, temp state dir)

ab, v3 = T.ab, T.v3
at, Clock, FakeSmart, make_prices = T.at, T.Clock, T.FakeSmart, T.make_prices
results = []
TG3 = v3.tg


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))


class BlockingSmart(FakeSmart):
    """BUY orders on the `block` tokens never fill (they rest until cancelled)."""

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


class HiddenLongs(FakeSmart):
    """The position book does not show long positions (a hedge that filled but AngelOne does not list)."""

    def position(self):
        out = super().position()
        out["data"] = [d for d in out["data"] if int(d["netqty"]) <= 0]
        return out


def run(fake, clock, paper=False, hedge=True):
    br = T.setup(v3, clock, fake, paper=paper)
    v3.HEDGE_ENABLED = hedge
    msgs = []
    v3.tg = lambda m: msgs.append(m)
    try:
        bot = v3.LemonnDualAngelBot(broker=br)
        bot.run()
        st = json.load(open(bot.state_path))
    finally:
        v3.tg, v3.HEDGE_ENABLED = TG3, True
    return bot, st, msgs


def idx(orders, pred):
    return [i for i, o in enumerate(orders) if pred(o)]


def w1_live_full_day():
    clock = Clock(at(9, 12))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    bot, st, msgs = run(fake, clock)
    o = [x for x in fake.orders if x["variety"] == "NORMAL"]
    ok_order, ok_pick, ok_exit = True, True, True
    detail = {}
    for sess, t_entry in (("MORNING_OTM2", at(9, 50)), ("AFTERNOON_ATM", at(14, 16))):
        legs = [l for l in st["legs"] if l["session"] == sess]
        h = {l["opt_type"]: l for l in legs if l["is_hedge"]}
        s = {l["opt_type"]: l for l in legs if not l["is_hedge"]}
        if set(h) != {"CE", "PE"} or set(s) != {"CE", "PE"}:
            check(f"W1 {sess}: two hedges + two shorts", False, [(l["opt_type"], l["side"]) for l in legs])
            return
        ht, stok = {l["token"] for l in h.values()}, {l["token"] for l in s.values()}
        hb = idx(o, lambda x: x["symboltoken"] in ht and x["transactiontype"] == "BUY")
        ss = idx(o, lambda x: x["symboltoken"] in stok and x["transactiontype"] == "SELL")
        sb = idx(o, lambda x: x["symboltoken"] in stok and x["transactiontype"] == "BUY")
        hs = idx(o, lambda x: x["symboltoken"] in ht and x["transactiontype"] == "SELL")
        ok_order &= bool(hb and ss and max(hb) < min(ss))
        ok_exit &= bool(sb and hs and max(sb) < min(hs))
        p = fake.prices(t_entry)
        ce_k, pe_k, hce, hpe = s["CE"]["strike"], s["PE"]["strike"], h["CE"]["strike"], h["PE"]["strike"]
        ok_pick &= (hce > ce_k and hpe < pe_k and p[f"{hce}CE"] <= 5 and p[f"{hpe}PE"] <= 5
                    and (hce - 50 == ce_k or p[f"{hce - 50}CE"] > 5) and (hpe + 50 == pe_k or p[f"{hpe + 50}PE"] > 5))
        detail[sess] = (ce_k, pe_k, hce, hpe, hb, ss, sb, hs)
    check("W1 v3 live: each session's hedges bought before its legs are sold", ok_order, detail)
    check("W1 hedge = strike nearest beyond the short strike at <= Rs 5", ok_pick, detail)
    check("W1 each exit: shorts bought back before the hedges are sold", ok_exit, detail)
    m_hedge_sells = idx(o, lambda x: x["transactiontype"] == "SELL" and x["symboltoken"] in
                        {l["token"] for l in st["legs"] if l["session"] == "MORNING_OTM2" and l["is_hedge"]})
    a_hedge_buys = idx(o, lambda x: x["transactiontype"] == "BUY" and x["symboltoken"] in
                       {l["token"] for l in st["legs"] if l["session"] == "AFTERNOON_ATM" and l["is_hedge"]})
    check("W1 morning hedges sold at the morning exit, before the afternoon hedges are bought",
          m_hedge_sells and a_hedge_buys and max(m_hedge_sells) < min(a_hedge_buys), (m_hedge_sells, a_hedge_buys))
    sl = [x for x in fake.orders if x["variety"] == "STOPLOSS"]
    shorts = {l["token"] for l in st["legs"] if not l["is_hedge"]}
    check("W1 exchange stops only on the short legs", len(sl) == 4 and {x["symboltoken"] for x in sl} == shorts,
          [x["symboltoken"] for x in sl])
    I = st["info"]
    check("W1 margin with / without hedges + hedge symbols recorded per session",
          all(I.get(f"{s}_margin") and I.get(f"{s}_margin_no_hedge") and I.get(f"{s}_hedge_cost")
              and I.get(f"{s}_hedge_ce") and I.get(f"{s}_hedge_pe") for s in ("MORNING_OTM2", "AFTERNOON_ATM")), I)
    check("W1 all flat, all legs closed, phase done",
          all(v == 0 for v in fake.net.values()) and not any(l["active"] for l in st["legs"]) and st["phase"] == "done",
          fake.net)
    check("W1 hedge exits are TIME_EXIT", all(l["exit_reason"] == "TIME_EXIT" for l in st["legs"] if l["is_hedge"]),
          [l["exit_reason"] for l in st["legs"] if l["is_hedge"]])
    check("W1 Telegram: hedges confirmed message for both sessions",
          sum("hedges bought and confirmed" in m for m in msgs) == 2)


def w2_live_hedge_not_filled():
    clock = Clock(at(9, 12))
    fake = BlockingSmart(clock, make_prices(lambda t: 24000), block={f"{k}PE" for k in T.STRIKES if k < 24000})
    bot, st, msgs = run(fake, clock)
    sold = [x for x in fake.orders if x["transactiontype"] == "SELL" and x["variety"] == "NORMAL"
            and x["symboltoken"] not in {l["token"] for l in st["legs"] if l["is_hedge"]}]
    check("W2 v3 live: PE hedge not filled -> no short sold in either session", not sold, sold)
    check("W2 CE hedges sold back, flat, nothing left open",
          all(v == 0 for v in fake.net.values()) and not any(l["active"] for l in st["legs"])
          and not any(x["status"] == "open" for x in fake.orders), fake.net)
    check("W2 both sessions say why",
          st["info"].get("MORNING_OTM2_skip") == "hedge not confirmed"
          and st["info"].get("AFTERNOON_ATM_skip") == "hedge not confirmed"
          and sum("Legs NOT sold" in m for m in msgs) == 2 and st["phase"] == "done", st["info"])


def w3_not_in_position_book():
    clock = Clock(at(9, 12))
    fake = HiddenLongs(clock, make_prices(lambda t: 24000))
    bot, st, msgs = run(fake, clock)
    sold = [l for l in st["legs"] if not l["is_hedge"]]
    check("W3 v3 live: hedges not in AngelOne's position book -> no short sold", not sold, sold)
    check("W3 hedges sold back, flat",
          all(v == 0 for v in fake.net.values()) and not any(l["active"] for l in st["legs"])
          and all(l["exit_reason"] == "HEDGE_UNWIND" for l in st["legs"]) and len(st["legs"]) == 4,
          [(l["symbol"], l["exit_reason"]) for l in st["legs"]])
    check("W3 Telegram says the hedge was not shown in positions",
          any("not shown in AngelOne positions" in m for m in msgs))


def w4_paper():
    clock = Clock(at(9, 12))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    bot, st, msgs = run(fake, clock, paper=True)
    check("W4 v3 paper: 2 hedges + 2 shorts per session, no orders, all closed",
          len(st["legs"]) == 8 and sum(l["is_hedge"] for l in st["legs"]) == 4 and fake.orders == []
          and not any(l["active"] for l in st["legs"]), [(l["session"], l["opt_type"], l["side"]) for l in st["legs"]])
    check("W4 paper: margin without hedges recorded",
          st["info"].get("MORNING_OTM2_margin_no_hedge") and st["info"].get("AFTERNOON_ATM_margin_no_hedge"))


def w5_hedge_off():
    clock = Clock(at(9, 12))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    bot, st, msgs = run(fake, clock, hedge=False)
    check("W5 AO_V3_HEDGE off: old naked legs only",
          len(st["legs"]) == 4 and not any(l["is_hedge"] for l in st["legs"])
          and all(v == 0 for v in fake.net.values()), [(l["session"], l["opt_type"]) for l in st["legs"]])


def w6_both_shorts_stopped():
    def spot(t):
        if t < at(10, 30):
            return 24000
        if t < at(11, 30):
            return 24000 + min(250, (t - at(10, 30)).total_seconds() / 10)
        if t < at(12, 0):
            return 24250
        return max(23750, 24250 - (t - at(12, 0)).total_seconds() / 5)
    clock = Clock(at(9, 12))
    fake = FakeSmart(clock, make_prices(spot))
    bot, st, msgs = run(fake, clock)
    m = [l for l in st["legs"] if l["session"] == "MORNING_OTM2"]
    stops = [l for l in m if not l["is_hedge"] and "SL" in l["exit_reason"]]
    hedges = [l for l in m if l["is_hedge"]]
    check("W6 both morning shorts stopped", len(stops) == 2, [(l["opt_type"], l["exit_reason"]) for l in m])
    check("W6 each morning hedge sold as soon as its own short was stopped (not held to TIME_EXIT)",
          len(hedges) == 2 and all(l["exit_reason"] == f"{l['opt_type']}_SHORT_STOPPED" for l in hedges),
          [(l["symbol"], l["exit_reason"]) for l in hedges])
    check("W6 afternoon skipped by the chop breaker, flat",
          not any(l["session"] == "AFTERNOON_ATM" for l in st["legs"]) and all(v == 0 for v in fake.net.values()),
          fake.net)


def w8_one_short_stopped():
    """8 Dec 2026 (user): only the CE short is stopped -> the CE hedge is sold at once (bot's own qty), the PE
    short and the PE hedge stay on until the 14:15 morning exit."""
    def spot(t):
        if t < at(10, 30):
            return 24000
        return 24000 + min(250, (t - at(10, 30)).total_seconds() / 10)
    clock = Clock(at(9, 12))
    fake = FakeSmart(clock, make_prices(spot))
    bot, st, msgs = run(fake, clock)
    m = {(l["opt_type"], l["is_hedge"]): l for l in st["legs"] if l["session"] == "MORNING_OTM2"}
    sce, spe, hce, hpe = m[("CE", False)], m[("PE", False)], m[("CE", True)], m[("PE", True)]
    o = fake.orders                       # the CE stop is the resting exchange SL (variety STOPLOSS) in live
    ce_stop = idx(o, lambda x: x["symboltoken"] == sce["token"] and x["transactiontype"] == "BUY"
                  and str(x.get("status")) == "complete")
    hce_sell = idx(o, lambda x: x["symboltoken"] == hce["token"] and x["transactiontype"] == "SELL")
    spe_buy = idx(o, lambda x: x["symboltoken"] == spe["token"] and x["transactiontype"] == "BUY"
                  and x["variety"] == "NORMAL")   # its exit (not the re-placed cost stop)
    check("W8 CE short stopped, PE short held to the morning exit",
          "SL" in sce["exit_reason"] and spe["exit_reason"] == "TIME_EXIT", (sce["exit_reason"], spe["exit_reason"]))
    check("W8 CE hedge sold right after the CE stop (before the PE short's exit)",
          hce["exit_reason"] == "CE_SHORT_STOPPED" and hce_sell and ce_stop and spe_buy
          and max(ce_stop) < min(hce_sell) < min(spe_buy), (hce["exit_reason"], ce_stop, hce_sell, spe_buy))
    check("W8 CE hedge sale = this bot's own quantity",
          sum(int(o[i]["filledshares"]) for i in hce_sell) == hce["qty"], [o[i]["quantity"] for i in hce_sell])
    check("W8 PE hedge stays with the PE short until the time exit",
          hpe["exit_reason"] == "TIME_EXIT", hpe["exit_reason"])
    check("W8 Telegram says the CE hedge was sold; flat at the end",
          any("hedge" in x and "sold" in x and hce["symbol"] in x for x in msgs) and all(v == 0 for v in fake.net.values()),
          fake.net)


def w9_expiry_day_skipped():
    """Expiry day: 9 Dec 2026 (user) trade the NEXT expiry; the 8 Dec skip stays as AO_V3_EXPIRY_DAY=skip."""
    real_master = T.ab.load_index_master
    nxt = (T.DAY + T.dt.timedelta(days=7)).isoformat()

    def two_expiries(today, state_dir, log=print):
        # next week's contracts keep the priced tokens; today's expiring ones get unpriced "X" tokens
        m = T.master()
        today_rows = [dict(r, token="X" + r["token"], symbol=r["symbol"] + "X") for r in m["options"]]
        for r in m["options"]:
            r["expiry"] = nxt
        m["options"] += today_rows
        return m

    for paper in (False, True):
        clock = Clock(at(9, 12))
        fake = FakeSmart(clock, make_prices(lambda t: 24000))
        br = T.setup(v3, clock, fake, paper=paper)
        T.ab.load_index_master = two_expiries
        v3.EXPIRY_DAY_MODE = "next"
        msgs = []
        v3.tg = lambda m: msgs.append(m)
        try:
            bot = v3.LemonnDualAngelBot(broker=br)
            bot.run()
            st = json.load(open(bot.state_path))
        finally:
            v3.tg, v3.EXPIRY_DAY_MODE, T.ab.load_index_master = TG3, "same", real_master
        mode = "paper" if paper else "live"
        legs = st.get("legs") or []
        check(f"W9 {mode}: expiry day, next mode -> both sessions trade next week's expiry only (shorts and hedges)",
              {l["session"] for l in legs} == {"MORNING_OTM2", "AFTERNOON_ATM"}
              and all(not l["token"].startswith("X") for l in legs)
              and any(l["is_hedge"] for l in legs) and st["info"].get("expiry") == nxt
              and st["info"].get("expiry_day") == "next",
              ([(l["session"], l["token"]) for l in legs], st.get("info")))
        check(f"W9 {mode}: Telegram says the expiry day trades the next expiry",
              any("expiry day" in m and "NEXT" in m for m in msgs), msgs[:3])

    for paper in (False, True):
        clock = Clock(at(9, 12))
        fake = FakeSmart(clock, make_prices(lambda t: 24000))
        br = T.setup(v3, clock, fake, paper=paper)
        v3.EXPIRY_DAY_MODE = "skip"
        msgs = []
        v3.tg = lambda m: msgs.append(m)
        try:
            bot = v3.LemonnDualAngelBot(broker=br)
            bot.run()
            st = json.load(open(bot.state_path))
        finally:
            v3.tg, v3.EXPIRY_DAY_MODE = TG3, "same"
        mode = "paper" if paper else "live"
        check(f"W9 {mode}: skip mode, expiry day -> no order, no leg, phase done",
              fake.orders == [] and not st.get("legs") and st.get("phase") == "done"
              and st.get("info", {}).get("decision") == "SKIP: expiry day", (len(fake.orders), st.get("info")))
        check(f"W9 {mode}: skip mode, Telegram says both sessions are skipped for the expiry day",
              any("expiry day" in m and "skipped" in m for m in msgs), msgs[-2:])

    # not an expiry day (master's nearest expiry is a later date): trades the nearest expiry as before
    clock = Clock(at(9, 12))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = T.setup(v3, clock, fake, paper=False)
    v3.EXPIRY_DAY_MODE = "next"

    def later_expiry(today, state_dir, log=print):
        m = T.master()
        for r in m["options"]:
            r["expiry"] = nxt
        return m
    T.ab.load_index_master = later_expiry
    msgs = []
    v3.tg = lambda m: msgs.append(m)
    try:
        bot = v3.LemonnDualAngelBot(broker=br)
        bot.run()
        st = json.load(open(bot.state_path))
    finally:
        v3.tg, v3.EXPIRY_DAY_MODE, T.ab.load_index_master = TG3, "same", real_master
    check("W9 not an expiry day (nearest expiry next week): both sessions trade as before",
          {l["session"] for l in st["legs"]} == {"MORNING_OTM2", "AFTERNOON_ATM"} and not any("expiry day" in m for m in msgs)
          and "expiry_day" not in st["info"],
          [l["session"] for l in st["legs"]])


class FakeWS:
    def __init__(self, header):
        self.rows = [list(header)]
        self.col_count = len(header)          # like a real tab: no room past its grid

    def add_cols(self, n):
        self.col_count += n

    def row_values(self, i):
        return list(self.rows[i - 1]) if len(self.rows) >= i else []

    def update_cell(self, r, c, v):
        assert c <= self.col_count, "exceeds grid limits"
        while len(self.rows[r - 1]) < c:
            self.rows[r - 1].append("")
        self.rows[r - 1][c - 1] = v

    def append_row(self, row, value_input_option=None):
        self.rows.append(list(row))

    def append_rows(self, rows, value_input_option=None):
        self.rows.extend(list(r) for r in rows)


def w7_sheet_by_header():
    clock = Clock(at(9, 12))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    bot, st, msgs = run(fake, clock, paper=True)
    # the real AO_Dual_v3 tab on 8 Dec 2026: 13 columns (no 'Margin ₹' yet), plus a column the user added
    real = ["Date", "Index", "Session", "Leg", "Side", "Symbol", "Qty", "Entry", "Exit", "Reason", "Leg_PnL", "Paper",
            "Source", "Notes"]
    ws = FakeWS(real)
    bot._cols = bot._ensure_header(ws)
    hedge = [l for l in bot.legs if l.is_hedge][0]
    short = [l for l in bot.legs if not l.is_hedge][0]
    ws.append_rows([bot._by_header(bot._row(l)) for l in (hedge, short)])
    hdr, rh, rs = ws.rows[0], ws.rows[1], ws.rows[2]
    I = bot.info
    check("W7 sheet: missing columns added after the tab's own ones",
          hdr[:14] == real and hdr[14:] == ["Margin ₹", "Margin without hedges ₹", "Hedge CE", "Hedge PE", "Hedge cost"],
          hdr)
    check("W7 sheet: values under the right names (the user's 'Notes' column left blank)",
          rh[hdr.index("Leg")] == f"{hedge.opt_type} hedge" and rh[hdr.index("Notes")] == ""
          and rh[hdr.index("Hedge CE")] == I.get(f"{hedge.session}_hedge_ce")
          and rs[hdr.index("Hedge cost")] == I.get(f"{short.session}_hedge_cost")
          and rs[hdr.index("Margin without hedges ₹")] == I.get(f"{short.session}_margin_no_hedge")
          and rs[hdr.index("Source")] == "AngelOne", (hdr, rs))


def w10_ledger_one_row_per_session():
    calls = []
    real = v3.live_ledger.record
    v3.live_ledger.record = lambda *a, **k: calls.append((a, k))
    try:
        clock = Clock(at(9, 12))
        fake = FakeSmart(clock, make_prices(lambda t: 24000))
        bot, st, msgs = run(fake, clock)
        bot.ledger_live_legs()                       # a second call (e.g. the day-end write) adds nothing
    finally:
        v3.live_ledger.record = real
    refs = [k.get("ref") for a, k in calls]
    check("W10 Live P&L: one row per session, sent once", refs == [f"ao_v3-{bot.today}-MORNING_OTM2",
                                                                    f"ao_v3-{bot.today}-AFTERNOON_ATM"], refs)
    ok = True
    for (a, k) in calls:
        sess = k["ref"].rsplit("-", 1)[-1]
        legs = [l for l in st["legs"] if l["session"] == sess]
        shorts = [l["symbol"] for l in legs if not l["is_hedge"]]
        gross = sum((l["entry_px"] - l["exit_px"]) * l["qty"] if l["side"] == "SELL" else
                    (l["exit_px"] - l["entry_px"]) * l["qty"] for l in legs)
        ok &= all(sym in a[1] for sym in shorts) and a[1].endswith("+ hedges") and abs(a[3] - gross) < 0.01
    check("W10 Live P&L row: both shorts named, '+ hedges', P&L of all four legs", ok, calls)


if __name__ == "__main__":
    for t in (w10_ledger_one_row_per_session, w1_live_full_day, w2_live_hedge_not_filled, w3_not_in_position_book, w4_paper, w5_hedge_off,
              w6_both_shorts_stopped, w7_sheet_by_header, w8_one_short_stopped,
              w9_expiry_day_skipped):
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
