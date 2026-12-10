#!/usr/bin/env python3
"""Offline tests for macd_ha_bot.py (no AngelOne login, no orders, no Telegram, no sheet).

    python3 macd_ha/test_macd_ha.py        (or: python3 -m unittest macd_ha/test_macd_ha.py)

Covers: the 2h grid, Heikin-Ashi + MACD + whipsaw confirmation, expiry and strike choice, paper entry /
hold / reverse / roll, event days, and the LIVE order path (every order CARRYFORWARD, hedge before short,
exits sized from the bot's own quantity, margin check) against a simulated SmartAPI.
"""
import datetime as dt
import math
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="mha_test_")
os.environ.update(MHA_STATE_DIR=os.path.join(TMP, "st"), MHA_S45_STATE=os.path.join(TMP, "s45_state.json"), MHA_SHARED_STATE_DIR=os.path.join(TMP, "shared"),
                  GSHEET_ID_V2="", MHA_GSHEET_ID="", MHA_LOTS="5", MHA_PAPER_MODE="1", AO_MIN_CALL_GAP="0",
                  AO_SHARED_SESSION="0")
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LIVE_LEDGER_SHEET_ID"):
    os.environ[k] = ""          # blank, not pop: config.env is loaded with setdefault and would bring real values back
os.environ["LIVE_LEDGER_OFF"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import macd_ha_bot as M  # noqa: E402
import angelone_broker as ab  # noqa: E402

IST = M.IST
SENT = []
M.tg = lambda text, loud=None: SENT.append(text)
ab.time.sleep = lambda s: None


def candles(path_fn, days, start=dt.date(2026, 7, 1)):
    """15-min candles for `days` trading days; price from path_fn(i) where i counts 15-min bars."""
    out, i, d = [], 0, start
    while days > 0:
        if d.weekday() < 5:
            t = dt.datetime.combine(d, dt.time(9, 15), tzinfo=IST)
            while t.time() < dt.time(15, 30):
                o, c = path_fn(i), path_fn(i + 1)
                out.append({"t": t, "o": o, "h": max(o, c) + 5, "l": min(o, c) - 5, "c": c, "v": 0})
                t += dt.timedelta(minutes=15)
                i += 1
            days -= 1
        d += dt.timedelta(days=1)
    return out


def up_then_down(n_up):
    # steady rise, then an accelerating fall (a straight line makes MACD and its signal meet)
    return lambda i: 25000 + (i * 6 if i < n_up else n_up * 6 - 0.01 * (i - n_up) ** 2)


# ------------------------------------------------------------------ simulated market + SmartAPI
EXPIRIES = [dt.date(2026, 12, 29), dt.date(2027, 1, 26), dt.date(2027, 2, 23)]
WEEKLIES = [dt.date(2026, 12, 8), dt.date(2026, 12, 15)]


def master(spot=26000):
    rows = []
    for e in EXPIRIES + WEEKLIES:
        for k in range(-80, 81):
            strike = round(spot / 50) * 50 + k * 50
            for opt in ("CE", "PE"):
                rows.append({"name": "NIFTY", "exch": "NFO", "symbol": f"NIFTY{e:%d%b%y}{strike}{opt}".upper(),
                             "token": f"{e:%m%d}{opt}{strike}", "strike": float(strike), "opt": opt,
                             "expiry": e.isoformat(), "lot": 65})
    return {"options": rows}


def premium(token, spot):
    opt, strike = token[4:6], float(token[6:])
    dist = (spot - strike) if opt == "PE" else (strike - spot)
    return round(max(0.5, 300 * math.exp(-dist / 450.0)), 2)     # ~185 about 220 pts OTM, ~85 about 570 pts OTM


class FakeSmart:
    def __init__(self, spot=26000.0, funds=5e6):
        self.spot, self.funds = spot, funds
        self.orders, self.net, self.n, self.params = {}, {}, 0, []

    def px(self, tok):
        return self.spot if tok == "99926000" else premium(tok, self.spot)

    def getMarketData(self, mode, req):
        out = []
        for exch, toks in req.items():
            for t in toks:
                p = self.px(str(t))
                q = {"symbolToken": str(t), "ltp": p}
                if mode == "FULL":
                    q["depth"] = {"buy": [{"price": round(p - 0.5, 2)}], "sell": [{"price": round(p + 0.5, 2)}]}
                out.append(q)
        return {"status": True, "data": {"fetched": out}}

    def getMarginApi(self, params):
        return {"status": True, "data": {"totalMarginRequired": 150000.0 * len(params["positions"])}}

    def rmsLimit(self):
        return {"status": True, "data": {"net": self.funds}}

    def placeOrder(self, p):
        self.params.append(dict(p))
        self.n += 1
        oid = str(self.n)
        tok, q = p["symboltoken"], int(p["quantity"])
        self.net[tok] = self.net.get(tok, 0) + (q if p["transactiontype"] == "BUY" else -q)
        self.orders[oid] = {"orderid": oid, "status": "complete", "orderstatus": "complete", "filledshares": q,
                            "averageprice": self.px(tok), "tradingsymbol": p["tradingsymbol"]}
        return oid

    def orderBook(self):
        return {"status": True, "data": list(self.orders.values())}

    def cancelOrder(self, oid, variety):
        return {"status": True}

    def position(self):
        return {"status": True, "data": [{"exchange": "NFO", "producttype": "CARRYFORWARD", "symboltoken": t,
                                           "netqty": str(q)} for t, q in self.net.items() if q]}


def fake_broker(smart):
    b = M.make_broker()
    b.smart = smart
    return b


def reset_state():
    for f in os.listdir(os.environ["MHA_STATE_DIR"]) if os.path.isdir(os.environ["MHA_STATE_DIR"]) else []:
        os.remove(os.path.join(os.environ["MHA_STATE_DIR"], f))
    SENT.clear()


def set_mode(paper):
    M.PAPER, M.MODE = paper, "PAPER" if paper else "LIVE"
    M.TAG = f"📈 MACD HA spread {M.MODE}"


def fixed_signal(bull=False, bear=False):
    """Replace compute_signal for flow tests: returns a ready signal with the given direction."""
    t = dt.datetime(2026, 12, 2, 12, 0, tzinfo=IST)
    last = {"t": t, "end": t + dt.timedelta(hours=2), "raw": {"o": 1, "h": 1, "l": 1, "c": 1},
            "ha": {"o": 1, "h": 1, "l": 1, "c": 26000.0}, "macd": 5.0 if bull else -5.0, "signal": 0.0,
            "cross": "", "bull_ref": 25900.0, "bear_ref": 26100.0, "bull": bull, "bear": bear}
    return {"bars": [last], "last": last, "bull": bull, "bear": bear, "ready": True}


class SignalTests(unittest.TestCase):
    def test_grid_is_midnight_anchored(self):
        d = dt.date(2026, 12, 2)
        rows = candles(lambda i: 26000 + i, 1, start=d)
        bars = M.two_hour_bars(rows, dt.datetime.combine(d, dt.time(15, 31), tzinfo=IST))
        self.assertEqual([(b["t"].strftime("%H:%M"), b["end"].strftime("%H:%M")) for b in bars],
                         [("09:15", "10:00"), ("10:00", "12:00"), ("12:00", "14:00"), ("14:00", "15:30")])
        part = M.two_hour_bars(rows, dt.datetime.combine(d, dt.time(13, 0), tzinfo=IST))
        self.assertEqual(len(part), 2)          # the 12-14 candle is still forming at 13:00

    def test_heikin_ashi(self):
        bars = [{"t": 0, "end": 0, "o": 100, "h": 110, "l": 90, "c": 105},
                {"t": 1, "end": 1, "o": 105, "h": 120, "l": 100, "c": 115}]
        ha = M.heikin_ashi(bars)
        self.assertAlmostEqual(ha[0]["c"], 101.25)
        self.assertAlmostEqual(ha[0]["o"], 102.5)
        self.assertAlmostEqual(ha[1]["o"], (102.5 + 101.25) / 2)
        self.assertAlmostEqual(ha[1]["c"], 110.0)
        self.assertEqual(ha[1]["h"], 120)

    def test_trend_confirms_and_whipsaw_filter(self):
        rows = candles(up_then_down(25 * 40), 80)
        end = rows[-1]["t"].date()
        now = dt.datetime.combine(end, dt.time(15, 35), tzinfo=IST)
        s = M.compute_signal(rows, now)
        self.assertTrue(s["ready"])
        self.assertTrue(s["bear"])               # long fall after the top: bearish, confirmed
        self.assertFalse(s["bull"])
        # confirmation rule checked bar by bar
        for b in s["bars"]:
            if b["bull"]:
                self.assertTrue(b["macd"] > b["signal"] and b["ha"]["c"] > b["bull_ref"])
            if b["bear"]:
                self.assertTrue(b["macd"] < b["signal"] and b["ha"]["c"] < b["bear_ref"])
        ups = [b for b in s["bars"] if b["cross"] == "UP"]
        self.assertTrue(ups and all(b["bull_ref"] == b["ha"]["h"] for b in ups))
        # earlier, during the rise, it was bullish
        mid = [b for b in s["bars"] if b["bull"]]
        self.assertTrue(mid)


class CandleHistoryTests(unittest.TestCase):
    """7 Dec 2026: the second history piece came back empty, the history ended 7 Oct and a wrong 'bull' opened a
    live spread. Now a gap is caught, nothing is cached and the run makes no new entry or reversal."""

    def bars(self, start, end):
        out, d = [], start
        while d <= end:
            if d.weekday() < 5:
                for i in range(25):
                    t = dt.datetime.combine(d, dt.time(9, 15), tzinfo=IST) + dt.timedelta(minutes=15 * i)
                    out.append({"t": t, "o": 1, "h": 1, "l": 1, "c": 1})
            d += dt.timedelta(days=1)
        return out

    def test_gap_found(self):
        today = dt.date(2026, 12, 7)
        whole = self.bars(dt.date(2026, 8, 10), dt.date(2026, 12, 4))
        self.assertIsNone(M.history_gap(whole, today))
        cut = self.bars(dt.date(2026, 8, 10), dt.date(2026, 10, 7))
        self.assertIn("2026-10-07", M.history_gap(cut, today))
        hole = [x for x in whole if not dt.date(2026, 9, 1) <= x["t"].date() <= dt.date(2026, 9, 30)]
        self.assertIn("nothing between", M.history_gap(hole, today))
        self.assertEqual(M.history_gap([], today), "no candles")

    def test_empty_second_piece_not_cached_and_no_trade(self):
        today = dt.date(2026, 12, 7)
        first = self.bars(dt.date(2026, 8, 9), dt.date(2026, 10, 7))
        calls = []

        class B:
            def candles(self_, exch, tok, iv, a, b):
                calls.append(a)
                return [x for x in first if a <= x["t"] <= b]
        real_sleep = M.time.sleep
        M.time.sleep = lambda s: None
        try:
            with self.assertRaises(RuntimeError):
                M.load_candles(B(), today, dt.datetime(2026, 12, 7, 9, 20, tzinfo=IST))
        finally:
            M.time.sleep = real_sleep
        self.assertEqual(len(calls), 4)                      # first piece once, the empty second piece 3 times
        self.assertFalse(os.path.exists(os.path.join(M.CACHE_DIR, "nifty_15m.json"))
                         and '"2026-12-07"' in open(os.path.join(M.CACHE_DIR, "nifty_15m.json")).read())
        reset_state()
        set_mode(True)

        def bad():
            raise RuntimeError("15-min candle history incomplete (nothing between 2026-10-07 and 2026-12-07)")
        smart = FakeSmart()
        bot = M.Bot(dt.datetime(2026, 12, 7, 10, 1, tzinfo=IST), fake_broker(smart), None,
                    master_loader=lambda d: master(), candles_loader=bad, events=lambda d: None)
        acts = bot.run()
        self.assertEqual(acts, [])
        self.assertIsNone(bot.st["position"])
        self.assertTrue(any("candle history incomplete" in m for m in SENT))


class ChoiceTests(unittest.TestCase):
    def test_monthly_expiry_and_roll_window(self):
        m = M.monthly_expiries(master()["options"])
        self.assertEqual(m[:3], EXPIRIES)
        self.assertEqual(M.choose_expiry(dt.date(2026, 12, 2), m), (dt.date(2026, 12, 29), 27))
        self.assertEqual(M.choose_expiry(dt.date(2026, 12, 21), m)[0], dt.date(2026, 12, 29))   # 8 days: current
        self.assertEqual(M.choose_expiry(dt.date(2026, 12, 22), m)[0], dt.date(2027, 1, 26))    # 7 days: next

    def test_strikes_by_premium_rounded_and_hedge_cap(self):
        spot = 26000.0
        ltps = {float(k): premium(f"1229PE{k}", spot) for k in range(23000, 26500, 50)}
        short, hedge = M.pick_strikes("BULL", spot, ltps)
        self.assertEqual(short % 100, 0)
        self.assertEqual(hedge % 100, 0)
        self.assertLess(hedge, short)
        self.assertLessEqual(short - hedge, M.round_strike(spot * 0.02))
        self.assertAlmostEqual(premium(f"1229PE{short}", spot), 185, delta=25)
        ce = {float(k): premium(f"1229CE{k}", spot) for k in range(25500, 29000, 50)}
        s2, h2 = M.pick_strikes("BEAR", spot, ce)
        self.assertGreater(h2, s2)
        self.assertLessEqual(h2 - s2, 500)
        # cap: a far hedge is pulled in to 2% of spot
        far = {25800.0: 185.0, 24000.0: 85.0}
        self.assertEqual(M.pick_strikes("BULL", spot, far), (25800, 25300))


class FlowTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        set_mode(True)

    def run_at(self, smart, when, sig, events=lambda d: None):
        M.compute_signal = lambda c, n, _s=sig: _s
        bot = M.Bot(when, fake_broker(smart), None, master_loader=lambda d: master(),
                    candles_loader=lambda: [], events=events)
        acts = bot.run()
        return bot, acts

    def tearDown(self):
        M.compute_signal = ORIG_COMPUTE

    def test_paper_enter_hold_reverse_roll(self):
        smart = FakeSmart()
        d = dt.date(2026, 12, 2)
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 2, 10, 1, tzinfo=IST), fixed_signal(bull=True))
        self.assertEqual(acts, ["BULL entry"])
        pos = bot.st["position"]
        self.assertEqual((pos["side"], pos["opt"], pos["expiry"], pos["qty"]), ("BULL", "PE", "2026-12-29", 325))
        self.assertTrue(any("Margin needed: Rs" in m for m in SENT))
        self.assertEqual(smart.params, [])                       # paper: no orders
        self.assertTrue(os.path.exists(os.path.join(os.environ["MHA_SHARED_STATE_DIR"], f"macd_v2_{d:%Y%m%d}.json")))
        # unconfirmed: held
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 2, 12, 1, tzinfo=IST), fixed_signal())
        self.assertEqual(acts, [])
        self.assertIsNotNone(bot.st["position"])
        # confirmed bear: reverse into a call spread
        smart.spot = 25800
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 2, 14, 1, tzinfo=IST), fixed_signal(bear=True))
        self.assertEqual(acts, ["reverse exit", "BEAR entry"])
        self.assertEqual(bot.st["position"]["opt"], "CE")
        self.assertEqual(len(bot.st["closed"]), 1)
        self.assertNotEqual(bot.st["days"]["2026-12-02"]["realised"], 0)
        # roll: 7 days before expiry, at 15:15, signal still bearish -> next month
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 22, 15, 10, tzinfo=IST), fixed_signal(bear=True))
        self.assertEqual(acts, [])
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 22, 15, 15, tzinfo=IST), fixed_signal(bear=True))
        self.assertEqual(acts, ["roll exit", "BEAR entry"])
        self.assertEqual(bot.st["position"]["expiry"], "2027-01-26")
        self.assertAlmostEqual(M.open_pnl(bot.st), bot.st["mark"]["pnl"], places=2)

    def test_no_entry_after_1525_and_event_day(self):
        smart = FakeSmart()
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 2, 15, 30, tzinfo=IST), fixed_signal(bull=True))
        self.assertEqual(acts, [])
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 4, 10, 1, tzinfo=IST), fixed_signal(bull=True),
                                events=lambda d: "RBI policy")
        self.assertEqual(acts, ["entry skipped (event day)"])
        self.assertIsNone(bot.st["position"])
        n = len(SENT)
        self.run_at(smart, dt.datetime(2026, 12, 4, 10, 6, tzinfo=IST), fixed_signal(bull=True), events=lambda d: "RBI policy")
        self.assertEqual(len(SENT), n)                               # one note a day

    def test_event_day_still_exits_on_reverse(self):
        smart = FakeSmart()
        self.run_at(smart, dt.datetime(2026, 12, 3, 10, 1, tzinfo=IST), fixed_signal(bull=True))
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 4, 12, 1, tzinfo=IST), fixed_signal(bear=True),
                                events=lambda d: "RBI policy")
        self.assertEqual(acts, ["reverse exit", "entry skipped (event day)"])
        self.assertIsNone(bot.st["position"])


class LiveTests(FlowTests):
    def setUp(self):
        reset_state()
        set_mode(False)

    def tearDown(self):
        set_mode(True)
        M.compute_signal = ORIG_COMPUTE

    def test_live_orders_are_carryforward_hedge_first_own_qty(self):
        smart = FakeSmart()
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 2, 10, 1, tzinfo=IST), fixed_signal(bull=True))
        self.assertEqual(acts, ["BULL entry"])
        self.assertEqual([p["transactiontype"] for p in smart.params], ["BUY", "SELL"])      # hedge, then short
        pos = bot.st["position"]
        self.assertEqual(smart.params[0]["symboltoken"], pos["hedge"]["token"])
        # someone else (by hand) also sold 65 of our short strike as CARRYFORWARD: the bot buys back only its 325
        smart.net[pos["short"]["token"]] -= 65
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 2, 14, 1, tzinfo=IST), fixed_signal(bear=True))
        self.assertEqual(acts[:2], ["reverse exit", "BEAR entry"])
        buyback = smart.params[2]
        self.assertEqual((buyback["transactiontype"], buyback["symboltoken"], buyback["quantity"]),
                         ("BUY", pos["short"]["token"], "325"))
        self.assertEqual(smart.params[3]["transactiontype"], "SELL")                          # then the hedge
        self.assertEqual(smart.net[pos["short"]["token"]], -65)
        # the user's rule: positional orders only, for every entry, exit and roll
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 22, 15, 15, tzinfo=IST), fixed_signal(bear=True))
        self.assertEqual(acts, ["roll exit", "BEAR entry"])
        self.assertEqual({p["producttype"] for p in smart.params}, {"CARRYFORWARD"})
        self.assertEqual({p["variety"] for p in smart.params}, {"NORMAL"})
        self.assertEqual({p["ordertype"] for p in smart.params}, {"LIMIT"})

    def test_margin_check_blocks_entry(self):
        smart = FakeSmart(funds=100000)
        bot, acts = self.run_at(smart, dt.datetime(2026, 12, 2, 10, 1, tzinfo=IST), fixed_signal(bull=True))
        self.assertEqual(acts, [])
        self.assertEqual(smart.params, [])
        self.assertTrue(any("NOT opened" in m for m in SENT))

    def test_paper_live_switch_parks_state(self):
        smart = FakeSmart()
        self.run_at(smart, dt.datetime(2026, 12, 2, 10, 1, tzinfo=IST), fixed_signal(bull=True))
        set_mode(True)
        st = M.load_state()
        self.assertIsNone(st["position"])
        self.assertTrue(any("still open at AngelOne" in m for m in SENT))
        self.assertTrue(os.path.exists(os.path.join(os.environ["MHA_STATE_DIR"], "macd_ha_state_live.json")))

    # the paper scenarios are not repeated in live mode
    test_paper_enter_hold_reverse_roll = None
    test_no_entry_after_1525_and_event_day = None
    test_event_day_still_exits_on_reverse = None


ORIG_COMPUTE = M.compute_signal

if __name__ == "__main__":
    unittest.main(verbosity=2)
