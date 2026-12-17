#!/usr/bin/env python3
"""
Offline tests for the Lemonn v3 / v4 AngelOne bots (no AngelOne login, no orders, no Telegram, no sheet).

A fake SmartConnect simulates the market (NIFTY spot, options, VIX, future), the order book (marketable
LIMIT fills, resting STOPLOSS_LIMIT orders that trigger, cancels, modifies) and the position book, on a
simulated clock, so a whole trading day runs in about a second.

    python3 tests/test_lemonn_angelone.py

Scenarios:
  1. v4 paper: filters pass, straddle sold at 10:20 (entry from 8 Dec 2026), combined 40% stop closes both legs.
  2. v4 live: real order path; backup stops placed; time exit 15:15 cancels them and buys back only the
     bot's own quantity while ANOTHER live bot (v3 on AngelOne) is short the same strike; the other
     bot's position is left untouched and the bot's share is verified flat.
  3. v3 live NIFTY: morning CE exchange stop fills, survivor stop modified to cost + 10%, afternoon
     straddle, time exits; everything flat at the end.
  4. broker.trade: partial fill on the first limit, re-priced order fills the rest.
  5. Margin: live entry skipped when free funds are below the margin needed (shared account).
  6. Adaptive Strangle clash: live entry refused if the Adaptive Strangle holds the same strike.
  7. Restart: a live v4 restart reconciles with AngelOne net minus the other bot's share.
  8. Session ended by another bot (logout / expiry): data and order calls log in again and carry on.
  12. Opening-range tolerance (17 Dec 2026): v4 and v3 still enter at 145 pts (limit 140 +5% = 147), skip at 150.
"""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
_os.environ["PM_GATE"] = "0"   # afternoon "day green" gate (pm_gate.py) has its own test: tests/test_pm_gate.py
import datetime as dt
import json
import os
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="ao_test_")
os.environ["LEMONN_STATE_DIR"] = TMP
os.environ["LEMONN_FORCE_INDEX"] = "NIFTY"
# Blank, not pop: the bots load /etc/trade-config/config.env with setdefault, so a popped key comes back with
# the REAL value on the VM (that is how a 2 Dec test run wrote fake trades to the real sheet and Live P&L tab).
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GSHEET_ID_V2", "LIVE_LEDGER_SHEET_ID"):
    os.environ[k] = ""
os.environ["SERVICE_ACCOUNT_FILE"] = os.path.join(TMP, "no_service_account.json")
os.environ["LIVE_LEDGER_OFF"] = "1"
os.environ["LIVE_LEDGER_STATE_DIR"] = TMP
os.environ["AO_MIN_CALL_GAP"] = "0"
sys.path.insert(0, _REPO)

import angelone_broker as ab                      # noqa: E402
import lemonn_nifty_sideways_v4_angelone as v4    # noqa: E402
import lemonn_dual_session_v3_angelone as v3      # noqa: E402

IST = ab.IST
DAY = dt.date(2026, 12, 1)     # Tuesday; NIFTY expiry the same day (0 DTE)


# ------------------------------------------------------------------ simulated clock
class Clock:
    def __init__(self, start):
        self.t = start

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += dt.timedelta(seconds=max(s, 0.01))

    def time(self):
        return self.t.timestamp()


# ------------------------------------------------------------------ fake AngelOne
class FakeSmart:
    """prices: function(clock_dt) -> {token: ltp}. Fills at the LTP (better than the limit)."""

    def __init__(self, clock, prices, funds=5_000_000, partial_first=False):
        self.clock, self.prices = clock, prices
        self.orders, self.n = [], 0
        self.net = {}                  # token -> net qty (all bots on the account)
        self.funds_free = funds
        self.partial_first = partial_first
        self.calls = []

    def _px(self, tok):
        return self.prices(self.clock.now()).get(str(tok), 0.0)

    def _tick_orders(self):
        for o in self.orders:
            if o["status"] == "trigger pending":
                px = self._px(o["symboltoken"])
                if px >= float(o["triggerprice"]):
                    self._fill(o, o["quantity"], float(o["triggerprice"]))

    def _fill(self, o, q, px):
        o["filledshares"] = str(int(o["filledshares"]) + q)
        o["averageprice"] = px
        o["status"] = o["orderstatus"] = "complete" if int(o["filledshares"]) >= int(o["quantity"]) else "open"
        sgn = 1 if o["transactiontype"] == "BUY" else -1
        self.net[o["symboltoken"]] = self.net.get(o["symboltoken"], 0) + sgn * q

    # SmartConnect API used by angelone_broker
    def getMarketData(self, mode, req):
        self.calls.append(mode)
        self._tick_orders()
        out = []
        for exch, toks in req.items():
            for t in toks:
                p = self._px(t)
                if p <= 0:
                    continue
                q = {"symbolToken": str(t), "ltp": p}
                if mode == "FULL":
                    q.update(open=p, high=p + 20, low=p - 20, close=p * 0.999, avgPrice=p * 0.9995,
                             depth={"buy": [{"price": p - 0.05}], "sell": [{"price": p + 0.05}]},
                             upperCircuit=p * 5, lowerCircuit=0.05)
                    if t == ab.VIX_TOKEN_DEFAULT:
                        q.update(close=p)                     # VIX flat: sign 1 true
                out.append(q)
        return {"status": True, "data": {"fetched": out}}

    def getCandleData(self, p):
        start = dt.datetime.strptime(p["fromdate"], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        end = dt.datetime.strptime(p["todate"], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        step = dt.timedelta(minutes=1 if p["interval"] == "ONE_MINUTE" else 5 if p["interval"] == "FIVE_MINUTE" else 1440)
        data, t, i = [], start, 0
        while t <= end and len(data) < 3000:
            if t.weekday() < 5 and (step.days or dt.time(9, 15) <= t.time() <= dt.time(15, 29)):
                base = 24000 + (5 if i % 2 else -5)
                data.append([t.isoformat(), base, base + 10, base - 10, base + (3 if i % 2 else -3), 0])
                i += 1
            t += step
        return {"status": True, "data": data}

    def placeOrder(self, params):
        self.n += 1
        o = dict(params, orderid=str(self.n), filledshares="0", averageprice=0, status="open",
                 orderstatus="open", quantity=int(params["quantity"]), text="")
        self.orders.append(o)
        tok, px = params["symboltoken"], self._px(params["symboltoken"])
        if params["variety"] == "STOPLOSS":
            o["status"] = o["orderstatus"] = "trigger pending"
            self._tick_orders()
        else:
            lim = float(params["price"])
            ok = (px <= lim) if params["transactiontype"] == "BUY" else (px >= lim)
            if ok:
                q = o["quantity"]
                if self.partial_first:
                    q, self.partial_first = q // 2, False
                self._fill(o, q, px)
        return o["orderid"]

    def orderBook(self):
        self._tick_orders()
        return {"status": True, "data": [dict(o) for o in self.orders]}

    def cancelOrder(self, oid, variety):
        for o in self.orders:
            if o["orderid"] == oid and o["status"] not in ab.TERMINAL:
                o["status"] = o["orderstatus"] = "cancelled"
        return {"status": True}

    def modifyOrder(self, p):
        for o in self.orders:
            if o["orderid"] == p["orderid"] and o["status"] not in ab.TERMINAL:
                o["price"], o["triggerprice"] = p["price"], p["triggerprice"]
                return {"status": True}
        return {"status": False, "message": "not open"}

    def position(self):
        return {"status": True, "data": [{"exchange": "NFO", "symboltoken": t, "tradingsymbol": t,
                                          "netqty": str(q), "producttype": "INTRADAY"} for t, q in self.net.items()]}

    def rmsLimit(self):
        return {"status": True, "data": {"net": str(self.funds_free)}}

    def getMarginApi(self, p):
        tot = sum(int(x["qty"]) * (1500 if x["tradeType"] == "SELL" else 50) for x in p["positions"])
        return {"status": True, "data": {"totalMarginRequired": tot}}


# ------------------------------------------------------------------ market model
STRIKES = list(range(23000, 25050, 50))


def master():
    opts = []
    for k in STRIKES:
        for opt in ("CE", "PE"):
            opts.append({"name": "NIFTY", "symbol": f"NIFTY01DEC26{k}{opt}", "token": f"{k}{opt}", "exch": "NFO",
                         "strike": float(k), "opt": opt, "expiry": DAY.isoformat(), "lot": 65})
    return {"date": str(DAY), "options": opts, "vix_token": ab.VIX_TOKEN_DEFAULT,
            "futures": [{"name": "NIFTY", "symbol": "NIFTY29DEC26FUT", "token": "FUT", "exch": "NFO",
                         "expiry": "2026-12-29", "lot": 65}]}


def make_prices(spot_fn, ce_bump=lambda t: 0.0):
    def prices(t):
        s = spot_fn(t)
        mins_left = max(1.0, (dt.datetime.combine(DAY, dt.time(15, 30), IST) - t).total_seconds() / 60)
        tv = 0.9 * mins_left ** 0.5            # time value decays through the day
        out = {"99926000": s, ab.VIX_TOKEN_DEFAULT: 12.0, "FUT": s + 30}
        for k in STRIKES:
            out[f"{k}CE"] = round(max(0.05, s - k) + tv * max(0.2, 1 - abs(s - k) / 400) + ce_bump(t), 2)
            out[f"{k}PE"] = round(max(0.05, k - s) + tv * max(0.2, 1 - abs(s - k) / 400), 2)
        return out
    return prices


def at(h, m, s=0):
    return dt.datetime.combine(DAY, dt.time(h, m, s), IST)


def setup(mod, clock, fake, paper):
    mod.now_ist = clock.now
    ab.now_ist = clock.now
    time.sleep, time.time = clock.sleep, clock.time
    ab.load_index_master = lambda today, state_dir, log=print: master()
    mod.PAPER_MODE = paper
    mod.is_holiday = lambda d: False
    if hasattr(mod, "EXPIRY_DAY_MODE"):
        mod.EXPIRY_DAY_MODE = "same"    # DAY is a NIFTY expiry Tuesday; the v3 expiry-day rule has its own test (W9)
    br = ab.AngelBroker(log=lambda m: None, alert=lambda m: None)
    br.smart = fake
    br.login = lambda: None
    for f in os.listdir(TMP):
        os.remove(os.path.join(TMP, f))
    return br


REAL_SLEEP, REAL_TIME = time.sleep, time.time
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))


# ------------------------------------------------------------------ scenarios
def t1_v4_paper_combined_stop():
    clock = Clock(at(9, 8))
    # flat until 11:00, then NIFTY rallies 300 pts -> CE explodes -> combined stop
    spot = lambda t: 24000 if t < at(11, 0) else 24000 + min(300, (t - at(11, 0)).total_seconds() / 6)
    fake = FakeSmart(clock, make_prices(spot))
    bot = v4.LemonnV4AngelBot(broker=setup(v4, clock, fake, paper=True))
    bot.run()
    st = json.load(open(bot.state_path))
    check("v4 paper: traded at 10:20", st["info"].get("entry_time") == "10:20", st["info"])
    check("v4 paper: range measured 09:15-09:59 and straddle read at 10:20",
          st["info"].get("orb_pts") is not None and st["info"].get("straddle_1000"), st["info"])
    check("v4 paper: combined stop closed both legs",
          all(l["exit_reason"] == "COMBINED_STOP_40" and not l["active"] for l in st["legs"]) and len(st["legs"]) == 4
          and sum(l["is_hedge"] for l in st["legs"]) == 2,
          [l["exit_reason"] for l in st["legs"]])
    check("v4 paper: no orders sent", fake.orders == [])
    check("v4 paper: phase done", st["phase"] == "done")
    check("v4 paper: margin recorded", st["info"].get("margin_needed") and st["info"].get("funds_free"))


def t2_v4_live_time_exit_with_other_bot():
    clock = Clock(at(9, 8))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = setup(v4, clock, fake, paper=False)
    # another live AngelOne bot (v3) is short 325 of the same 24000 CE all day
    fake.net["24000CE"] = -325
    with open(os.path.join(TMP, f"lemonn_ao_v3_{DAY:%Y%m%d}.json"), "w") as f:
        json.dump({"paper": False, "exch": "NFO", "legs": [{"token": "24000CE", "side": "SELL", "qty": 325,
                                                             "active": True}]}, f)
    msgs = []
    v4.tg = lambda m: msgs.append(m)
    bot = v4.LemonnV4AngelBot(broker=br)
    bot.run()
    st = json.load(open(bot.state_path))
    sl = [o for o in fake.orders if o["variety"] == "STOPLOSS"]
    shorts = [l for l in st["legs"] if not l["is_hedge"]]
    check("v4 live: two backup stops placed at 2.5x (short legs only)", len(sl) == 2 and
          all(abs(float(o["triggerprice"]) - l["entry_px"] * 2.5) < 0.2 for o, l in zip(sl, shorts)))
    check("v4 live: backup stops cancelled at exit", all(o["status"] == "cancelled" for o in sl))
    check("v4 live: time exit 15:15", all(l["exit_reason"] == "TIME_EXIT" for l in st["legs"]))
    check("v4 live: other bot's 24000 CE short untouched", fake.net.get("24000CE") == -325, fake.net)
    check("v4 live: own PE flat", fake.net.get("24000PE") == 0, fake.net)
    check("v4 live: no 'not flat' alarm", not any("not flat" in m for m in msgs), [m for m in msgs if "flat" in m])
    v4.tg = TG4


def t3_v3_live_stop_and_survivor():
    clock = Clock(at(9, 12))
    # 10:30-11:30 NIFTY rises 250 pts -> morning CE (OTM) 50% stop at the exchange
    def spot(t):
        if t < at(10, 30):
            return 24000
        if t < at(14, 0):
            return 24000 + min(250, (t - at(10, 30)).total_seconds() / 10)
        return 24250
    fake = FakeSmart(clock, make_prices(spot))
    br = setup(v3, clock, fake, paper=False)
    v3.tg = lambda m: None
    bot = v3.LemonnDualAngelBot(broker=br)
    bot.run()
    st = json.load(open(bot.state_path))
    # short legs only (each session also has its two hedges since 8 Dec 2026; test_v3_hedges.py covers them)
    m = [l for l in st["legs"] if l["session"] == "MORNING_OTM2" and not l["is_hedge"]]
    a = [l for l in st["legs"] if l["session"] == "AFTERNOON_ATM" and not l["is_hedge"]]
    ce = [l for l in m if l["opt_type"] == "CE"][0]
    pe = [l for l in m if l["opt_type"] == "PE"][0]
    check("v3 live: morning CE stopped at the exchange", ce["exit_reason"] == "50%_SL_HIT", ce)
    check("v3 live: survivor PE stop moved to cost+10%", pe["sl_moved_to_cost"] and abs(pe["sl_px"] - round(pe["entry_px"] * 1.1, 1)) < 0.01, pe)
    mod = [o for o in fake.orders if o["variety"] == "STOPLOSS" and o["symboltoken"] == pe["token"]]
    check("v3 live: survivor exchange stop modified", mod and abs(float(mod[0]["triggerprice"]) - ab.tick(pe["sl_px"])) < 0.01)
    check("v3 live: afternoon traded", len(a) == 2, a)
    check("v3 live: all flat at the end", all(v == 0 for v in fake.net.values()), fake.net)
    row = bot._row(bot.legs[0])
    H = v3.LEG_HEADER
    check("v3 sheet row: Source + the session's margin (Margin ₹)",
          len(row) == len(H) and row[H.index("Source")] == "AngelOne"
          and isinstance(row[H.index("Margin ₹")], (int, float)) and row[H.index("Margin ₹")] > 0
          and row[H.index("Margin ₹")] == bot.info.get(f"{bot.legs[0].session}_margin"), row[-6:])
    check("v3 live: phase done", st["phase"] == "done")
    v3.tg = TG3


def t4_trade_partial():
    clock = Clock(at(10, 0))
    fake = FakeSmart(clock, make_prices(lambda t: 24000), partial_first=True)
    br = setup(v4, clock, fake, paper=False)
    avg, filled, problem = br.trade("NFO", "X", "24000CE", "SELL", 325)
    check("trade: partial fill then re-priced order fills the rest", filled == 325 and len(fake.orders) == 2,
          (avg, filled, problem, len(fake.orders)))


def t5_margin_skip():
    clock = Clock(at(9, 8))
    fake = FakeSmart(clock, make_prices(lambda t: 24000), funds=500_000)
    br = setup(v4, clock, fake, paper=False)
    msgs = []
    v4.tg = lambda m: msgs.append(m)
    bot = v4.LemonnV4AngelBot(broker=br)
    bot.run()
    check("margin: live entry skipped when funds are short", not fake.orders and any("Not enough margin" in m for m in msgs))
    v4.tg = TG4


def t6_adaptive_clash():
    clock = Clock(at(9, 8))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = setup(v4, clock, fake, paper=False)
    lock = os.path.join(ab.HERE, f"run_lock_{DAY}_live.json")
    with open(lock, "w") as f:
        json.dump({"paper": False, "legs": [{"token": "24000PE", "side": "SELL", "qty": 260, "active": True}]}, f)
    try:
        msgs = []
        v4.tg = lambda m: msgs.append(m)
        bot = v4.LemonnV4AngelBot(broker=br)
        bot.run()
        check("clash: no trade on a strike the Adaptive Strangle holds", not fake.orders and
              any("Adaptive Strangle" in m for m in msgs))
    finally:
        os.remove(lock)
        v4.tg = TG4


def t7_restart_reconcile():
    clock = Clock(at(11, 0))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = setup(v4, clock, fake, paper=False)
    # this bot is short 325 CE + 325 PE (open), the other AngelOne bot is short 325 CE too
    fake.net.update({"24000CE": -650, "24000PE": -325})
    legs = [dict(session="STRADDLE", opt_type=o, strike=24000, symbol=f"NIFTY{o}", token=f"24000{o}", side="SELL",
                 qty=325, entry_px=100.0, sl_px=250.0) for o in ("CE", "PE")]
    with open(os.path.join(TMP, f"lemonn_ao_v4_{DAY:%Y%m%d}.json"), "w") as f:
        json.dump({"phase": "open", "legs": legs, "info": {}, "realized_pnl": 0}, f)
    with open(os.path.join(TMP, f"lemonn_ao_v3_{DAY:%Y%m%d}.json"), "w") as f:
        json.dump({"paper": False, "exch": "NFO", "legs": [{"token": "24000CE", "side": "SELL", "qty": 325,
                                                             "active": True}]}, f)
    msgs = []
    v4.tg = lambda m: msgs.append(m)
    bot = v4.LemonnV4AngelBot(broker=br)
    bot.load_state()
    bot.reconcile_positions()
    check("restart: no false mismatch with another bot on the same strike",
          not any("Please check" in m or "flat at AngelOne" in m for m in msgs), msgs)
    fake.net["24000PE"] = 0          # PE closed while the bot was down
    bot.reconcile_positions()
    check("restart: a leg flat at AngelOne is booked closed", not bot.legs[1].active and bot.legs[0].active)
    v4.tg = TG4


def t8_relogin():
    clock = Clock(at(10, 0))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = setup(v4, clock, fake, paper=False)
    logins = []
    br.login = lambda: logins.append(1)
    real_md, real_po = fake.getMarketData, fake.placeOrder
    state = {"md": 1, "po": 1}

    def md(mode, req):
        if state["md"]:
            state["md"] -= 1
            return {"status": False, "message": "Invalid Token", "errorcode": "AG8001"}
        return real_md(mode, req)

    def po(params):
        if state["po"]:
            state["po"] -= 1
            return {"status": False, "message": "Invalid Token", "errorcode": "AG8001"}
        return real_po(params)
    fake.getMarketData, fake.placeOrder = md, po
    got = br.ltp("NFO", ["24000CE"])
    avg, filled, _ = br.trade("NFO", "X", "24000CE", "SELL", 65)
    check("relogin: data call recovers after a rejected token", got.get("24000CE"), got)
    check("relogin: order call recovers after a rejected token", filled == 65 and len(logins) == 2, (filled, logins))


TG4, TG3 = v4.tg, v3.tg


def t9_squared_off_by_angelone():
    """AngelOne's intraday square-off (15:25) already closed the leg: from 15:24 the bot books it instead of buying again."""
    clock = Clock(at(15, 24, 30))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = setup(v4, clock, fake, paper=False)
    v4.tg = lambda m: None
    bot = v4.LemonnV4AngelBot(broker=br)
    leg = v4.Leg("STRADDLE", "CE", 24000, "NIFTY01DEC2624000CE", "24000CE", "SELL", 325, 100.0)
    bot.legs = [leg]
    fake.net["24000CE"] = 0                                    # AngelOne squared it off
    ok = bot.close_leg(leg, 90.0, "TIME_EXIT")
    check("square-off: leg booked, no buy order sent", ok and not leg.active and fake.orders == []
          and leg.exit_reason == "SQUARED_OFF_BY_ANGELONE", (ok, fake.orders, leg.exit_reason))
    # before 15:24 a flat-looking position is never assumed (another bot's file may lag): the bot buys back
    clock.t = at(15, 20)
    leg2 = v4.Leg("STRADDLE", "PE", 24000, "NIFTY01DEC2624000PE", "24000PE", "SELL", 325, 100.0)
    bot.legs = [leg2]
    fake.net["24000PE"] = -325
    bot.close_leg(leg2, 90.0, "TIME_EXIT")
    check("before 15:24 the normal buy-back is sent", any(o["transactiontype"] == "BUY" for o in fake.orders)
          and fake.net.get("24000PE") == 0, fake.net)
    v4.tg = TG4
for v in (v4, v3):
    v.tg = lambda m, _v=v: None
TG4, TG3 = v4.tg, v3.tg


def t9_squared_off_by_angelone():
    """AngelOne's intraday square-off (15:25) already closed the leg: from 15:24 the bot books it instead of buying again."""
    clock = Clock(at(15, 24, 30))
    fake = FakeSmart(clock, make_prices(lambda t: 24000))
    br = setup(v4, clock, fake, paper=False)
    v4.tg = lambda m: None
    bot = v4.LemonnV4AngelBot(broker=br)
    leg = v4.Leg("STRADDLE", "CE", 24000, "NIFTY01DEC2624000CE", "24000CE", "SELL", 325, 100.0)
    bot.legs = [leg]
    fake.net["24000CE"] = 0                                    # AngelOne squared it off
    ok = bot.close_leg(leg, 90.0, "TIME_EXIT")
    check("square-off: leg booked, no buy order sent", ok and not leg.active and fake.orders == []
          and leg.exit_reason == "SQUARED_OFF_BY_ANGELONE", (ok, fake.orders, leg.exit_reason))
    # before 15:24 a flat-looking position is never assumed (another bot's file may lag): the bot buys back
    clock.t = at(15, 20)
    leg2 = v4.Leg("STRADDLE", "PE", 24000, "NIFTY01DEC2624000PE", "24000PE", "SELL", 325, 100.0)
    bot.legs = [leg2]
    fake.net["24000PE"] = -325
    bot.close_leg(leg2, 90.0, "TIME_EXIT")
    check("before 15:24 the normal buy-back is sent", any(o["transactiontype"] == "BUY" for o in fake.orders)
          and fake.net.get("24000PE") == 0, fake.net)
    v4.tg = TG4

def t10_event_day_skip():
    """Key market event day (market_events.txt): no login, no order, one Telegram note, day marked done."""
    for mod, cls in ((v4, "LemonnV4AngelBot"), (v3, "LemonnDualAngelBot")):
        clock = Clock(dt.datetime.combine(dt.date(2026, 12, 4), dt.time(9, 8), IST))   # RBI day
        fake = FakeSmart(clock, make_prices(lambda t: 24000))
        br = setup(mod, clock, fake, paper=True)
        logins = []
        br.login = lambda: logins.append(1)
        sent, old_tg = [], mod.tg
        mod.tg = lambda m: sent.append(m)
        try:
            bot = getattr(mod, cls)(broker=br)
            bot.run()
            bot.run()                       # watchdog re-run: quiet
        finally:
            mod.tg = old_tg
        st = json.load(open(bot.state_path))
        check(f"{mod.__name__}: event day skipped with one note",
              not logins and not fake.orders and len(sent) == 1 and "RBI" in sent[0]
              and st["info"].get("decision", "").startswith("SKIP: event day"), (sent, st["info"]))



def t12_orb_tolerance():
    """17 Dec 2026 (user): a 09:15 range up to ORB_TOL_PCT (5%) over the limit still enters; above it skips."""
    check("ORB tolerance: limits are 140 / 147 pts (NIFTY)",
          v4.MAX_ORB_PTS == 140 and v4.MAX_ORB_ALLOWED == 147 and v3.MAX_ORB_ALLOWED == 147,
          (v4.MAX_ORB_ALLOWED, v3.MAX_ORB_ALLOWED))
    for width, want in ((145, "TRADE"), (150, "SKIP: orb")):
        clock = Clock(at(9, 8))
        spot = lambda t: 24000
        fake = FakeSmart(clock, make_prices(spot))
        candles = fake.getCandleData

        def wide_candles(p, w=width, candles=candles):     # one 09:30 bar reaches w points above the others' low
            out = candles(p)
            low = min((row[3] for row in out["data"]), default=0)
            for row in out["data"]:
                if p["interval"] == "ONE_MINUTE" and row[0][11:16] == "09:30":
                    row[2] = low + w
            return out
        fake.getCandleData = wide_candles
        bot = v4.LemonnV4AngelBot(broker=setup(v4, clock, fake, paper=True))
        bot.run()
        st = json.load(open(bot.state_path))
        check(f"v4: range {width} pts -> {want}", str(st["info"].get("decision", "")).startswith(want),
              (st["info"].get("orb_pts"), st["info"].get("decision")))
    for width, wide in ((145, False), (150, True)):
        clock = Clock(at(9, 15))
        # the fake quote's day high/low is spot +-20, so a spike of width-20 makes a range of exactly `width`
        spot = lambda t, w=width: 24000 + (w - 20 if at(9, 30) <= t < at(9, 31) else 0)
        fake = FakeSmart(clock, make_prices(spot))
        br = setup(v3, clock, fake, paper=True)
        v3.tg = lambda m: None
        bot = v3.LemonnDualAngelBot(broker=br)
        bot.today = DAY
        got = bot.orb_too_wide()
        check(f"v3: morning range {width} pts -> {'skip' if wide else 'trade'}", got == wide, bot.info.get("orb_pts"))
        v3.tg = TG3

def t11_sheet_header_grows_grid():
    """7 Dec 2026: AO_v4_Daily was 24 columns wide, the bot's header had grown to 27 names, writing the new header
    cells failed with 'exceeds grid limits' and the day row (the one the dashboard reads) was never written."""
    class WS:
        def __init__(self, header, cols):
            self.grid = [list(header) + [""] * (cols - len(header))]
            self.col_count = cols
        def row_values(self, r):
            return [v for v in self.grid[r - 1] if v != ""]
        def add_cols(self, n):
            self.col_count += n
            for row in self.grid:
                row.extend([""] * n)
        def update_cell(self, r, c, v):
            if c > self.col_count:
                raise RuntimeError("exceeds grid limits")
            self.grid[r - 1][c - 1] = v
        def append_row(self, row, value_input_option=None):
            if len(row) > self.col_count:
                raise RuntimeError("exceeds grid limits")
            self.grid.append(list(row) + [""] * (self.col_count - len(row)))
    old = v4.LemonnV4AngelBot.HEADER[:23] + ["Source"]
    ws = WS(old, 24)
    row = [str(i) for i in range(len(v4.LemonnV4AngelBot.HEADER))]
    v4.LemonnV4AngelBot._append_by_header(ws, v4.LemonnV4AngelBot.HEADER, row)
    hdr = ws.row_values(1)
    check("v4 day row written past the old grid", len(ws.grid) == 2 and ws.col_count >= len(v4.LemonnV4AngelBot.HEADER) + 1,
          f"cols {ws.col_count}, rows {len(ws.grid)}")
    check("v4 new header cells after Source", hdr[24:] == v4.LemonnV4AngelBot.HEADER[23:], hdr[23:])
    check("v4 value lands under its own header", ws.grid[1][hdr.index("Hedge cost")] == row[v4.LemonnV4AngelBot.HEADER.index("Hedge cost")])
    ws = WS(v3.LEG_HEADER[:13], 13)
    ab.add_header_cells(ws, 14, v3.LEG_HEADER[13:])
    check("v3 Margin header added to a 13-column tab", ws.row_values(1) == v3.LEG_HEADER, ws.row_values(1))


if __name__ == "__main__":
    for t in (t1_v4_paper_combined_stop, t2_v4_live_time_exit_with_other_bot, t3_v3_live_stop_and_survivor,
              t4_trade_partial, t5_margin_skip, t6_adaptive_clash, t7_restart_reconcile, t8_relogin, t9_squared_off_by_angelone,
              t10_event_day_skip, t11_sheet_header_grows_grid, t12_orb_tolerance):
        try:
            t()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(t.__name__ + " raised", False, e)
    time.sleep, time.time = REAL_SLEEP, REAL_TIME
    bad = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    sys.exit(1 if bad else 0)
