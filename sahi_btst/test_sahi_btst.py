#!/usr/bin/env python3
"""Offline tests for sahi_btst_bot.py (no AngelOne login, no orders, no Telegram, no Google Sheet).

    python3 sahi_btst/test_sahi_btst.py

Covers: expiry choice (expiry day -> next), the 0.36%-of-spot premium target with its +-20% band (and the old fixed
Rs 50-75 band when SB_PREMIUM_PCT=0), the tie rule, the next-day exit rules, a full paper
day (9:25 picks for NIFTY / BANKNIFTY / SENSEX, 1.3x trigger only from 11:00, same-day SL), the next morning
(trail 15% off the high, 10:30 time exit, gap below the SL), a VM restart in the morning (high rebuilt from candles,
an exit missed while down), the index choice from Bot settings (SB_INDEX_SET, re-read before the 9:25 picks),
a late start (9:25 prices from candles), and the LIVE order path (every order
CARRYFORWARD, resting SL cancelled before the exit, only the bot's own quantity sold, MACD's holding left alone).
"""
import datetime as dt
import json
import math
import os
import sys
import tempfile
import time
import unittest

TMP = tempfile.mkdtemp(prefix="sb_test_")
os.environ.update(SB_STATE_DIR=os.path.join(TMP, "st"), SB_SHARED_STATE_DIR=os.path.join(TMP, "shared"),
                  SB_LOTS="1", SB_MACD_STATE=os.path.join(TMP, "macd_ha_state.json"),
                  SB_S45_STATE=os.path.join(TMP, "s45_state.json"), SB_PAPER_MODE="1",
                  SB_CONFIG_ENV=os.path.join(TMP, "config.env"), AO_MIN_CALL_GAP="0", AO_SHARED_SESSION="0")
for k in ("GSHEET_ID_V2", "SB_GSHEET_ID", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LIVE_LEDGER_SHEET_ID"):
    os.environ[k] = ""          # blank, not pop: config.env is loaded with setdefault and would bring real values back
os.environ["LIVE_LEDGER_OFF"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sahi_btst_bot as B  # noqa: E402
import angelone_broker as ab  # noqa: E402

IST = B.IST
SENT = []
B.tg = lambda text, loud=None: SENT.append(text)
ab.time.sleep = lambda s: None
B.busy_tokens = lambda today: set(B.others_cf(today))       # no Adaptive run lock in tests
MACD_STATE = B.MACD_STATE

D1 = dt.date(2026, 12, 9)        # Wednesday
D2 = dt.date(2026, 12, 10)       # Thursday (next trading day)
SPOTS = {"NIFTY": 26000.0, "BANKNIFTY": 59000.0, "SENSEX": 85000.0}
STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
LOT = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}
EXP = {"NIFTY": ["2026-12-15", "2026-12-22"], "BANKNIFTY": ["2026-12-29", "2027-01-26"],
       "SENSEX": ["2026-12-10", "2026-12-17"]}
SPOT_TOK = {"99926000": "NIFTY", "99926009": "BANKNIFTY", "99919000": "SENSEX"}


def t(day, hhmm, sec=0):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m, sec), tzinfo=IST)


def master(today=None):
    rows = []
    for idx, exps in EXP.items():
        for e in exps:
            base = round(SPOTS[idx] / STEP[idx]) * STEP[idx]
            for k in range(-40, 41):
                strike = base + k * STEP[idx]
                for opt in ("CE", "PE"):
                    rows.append({"name": idx, "exch": B.FNO[idx], "symbol": f"{idx}{e}{strike}{opt}",
                                 "token": f"{idx}|{e}|{opt}|{strike}", "strike": float(strike), "opt": opt,
                                 "expiry": e, "lot": LOT[idx]})
    return {"options": rows}


def model_px(tok):
    idx, e, opt, strike = tok.split("|")
    spot = SPOTS[idx]
    dist = (spot - float(strike)) if opt == "PE" else (float(strike) - spot)
    scale = {"NIFTY": 300, "BANKNIFTY": 700, "SENSEX": 900}[idx]
    return round(max(0.5, 300 * math.exp(-dist / scale)), 2)


class FakeSmart:
    def __init__(self, funds=5e5):
        self.over, self.funds = {}, funds
        self.orders, self.net, self.n, self.params, self.bars = {}, {}, 0, [], {}

    def px(self, tok):
        if tok in SPOT_TOK:
            return SPOTS[SPOT_TOK[tok]]
        return self.over.get(tok, model_px(tok))

    def getMarketData(self, mode, req):
        out = []
        for exch, toks in req.items():
            for tk in toks:
                p = self.px(str(tk))
                q = {"symbolToken": str(tk), "ltp": p}
                if mode == "FULL":
                    q["depth"] = {"buy": [{"price": round(p - 0.1, 2)}], "sell": [{"price": round(p + 0.1, 2)}]}
                out.append(q)
        return {"status": True, "data": {"fetched": out}}

    def getCandleData(self, p):
        rows = self.bars.get(p["symboltoken"], [])
        a = dt.datetime.strptime(p["fromdate"], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        b = dt.datetime.strptime(p["todate"], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        data = [[r[0].isoformat(), r[1], r[2], r[3], r[4], 0] for r in rows if a <= r[0] <= b]
        return {"status": True, "data": data}

    def rmsLimit(self):
        return {"status": True, "data": {"net": self.funds}}

    def placeOrder(self, p):
        self.params.append(dict(p))
        self.n += 1
        oid = str(self.n)
        tok, q = p["symboltoken"], int(p["quantity"])
        if p["variety"] == "STOPLOSS":
            self.orders[oid] = {"orderid": oid, "status": "trigger pending", "orderstatus": "trigger pending",
                                "filledshares": 0, "averageprice": 0, "tradingsymbol": p["tradingsymbol"]}
            return oid
        self.net[tok] = self.net.get(tok, 0) + (q if p["transactiontype"] == "BUY" else -q)
        self.orders[oid] = {"orderid": oid, "status": "complete", "orderstatus": "complete", "filledshares": q,
                            "averageprice": self.px(tok), "tradingsymbol": p["tradingsymbol"]}
        return oid

    def orderBook(self):
        return {"status": True, "data": list(self.orders.values())}

    def cancelOrder(self, oid, variety):
        o = self.orders.get(str(oid))
        if o and o["status"] != "complete":
            o["status"] = o["orderstatus"] = "cancelled"
        return {"status": True}

    def position(self):
        return {"status": True, "data": [{"exchange": t.split("|")[0] == "SENSEX" and "BFO" or "NFO",
                                           "producttype": "CARRYFORWARD", "symboltoken": t, "netqty": str(q)}
                                          for t, q in self.net.items() if q]}


def new_bot(smart):
    b = B.make_broker()
    b.smart = smart
    return B.Bot(b, None, master_loader=master)


def reset():
    d = os.environ["SB_STATE_DIR"]
    for f in os.listdir(d) if os.path.isdir(d) else []:
        os.remove(os.path.join(d, f))
    SENT.clear()


def set_mode(paper):
    B.PAPER, B.MODE = paper, "PAPER" if paper else "LIVE"
    B.TAG = f"🚀 SAHI BTST {B.MODE}"


class RuleTests(unittest.TestCase):
    def test_expiry(self):
        e = ["2026-12-10", "2026-12-17", "2026-12-24"]
        self.assertEqual(B.choose_expiry(dt.date(2026, 12, 9), e), dt.date(2026, 12, 10))
        self.assertEqual(B.choose_expiry(dt.date(2026, 12, 10), e), dt.date(2026, 12, 17))   # expiry day -> next
        self.assertIsNone(B.choose_expiry(dt.date(2026, 12, 24), e))

    def test_pct_of_spot_target(self):
        self.assertEqual(B.premium_target(26000), (93.6, 74.88, 112.32))
        self.assertEqual(B.premium_target(85000), (306.0, 244.8, 367.2))
        # BANKNIFTY 58,000 -> target 208.8, band 167.04-250.56
        self.assertEqual(B.pick_side({58000: 300.0, 58800: 215.0, 59000: 190.0, 59500: 120.0}, 58000), (58800, 215.0))
        self.assertIsNone(B.pick_side({58000: 400.0, 59500: 120.0}, 58000))
        self.assertEqual(B.pick_side({100: 98.6, 150: 88.6}, 26000), (150, 88.6))   # tie 5 away -> cheaper
        # the old fixed band is back with SB_PREMIUM_PCT=0
        old = B.PREMIUM_PCT
        try:
            B.PREMIUM_PCT = 0
            self.assertEqual(B.premium_target(26000), (62.5, 50.0, 75.0))
            self.assertEqual(B.pick_side({100: 70.0, 150: 58.0}, 26000), (150, 58.0))
        finally:
            B.PREMIUM_PCT = old

    def test_band_and_tie(self):
        # no spot -> the fixed Rs 62.5 / 50-75 settings
        self.assertEqual(B.pick_side({100: 49.9, 150: 80.0}), None)
        self.assertEqual(B.pick_side({100: 70.0, 150: 58.0, 200: 40}), (150, 58.0))
        self.assertEqual(B.pick_side({100: 65.0, 150: 60.0}), (150, 60.0))      # tie at 2.5 away -> cheaper
        self.assertEqual(B.pick_side({100: 75.0}), (100, 75.0))

    def test_exit_rules(self):
        p = {"sl": 40.0, "high": 0}
        self.assertIsNone(B.exit_signal(p, 100.0, t(D2, "09:16")))
        self.assertIsNone(B.exit_signal(p, 130.0, t(D2, "09:20")))
        self.assertTrue(B.exit_signal(p, 110.0, t(D2, "09:21")).startswith("TRAIL"))   # 15.4% off 130
        q = {"sl": 40.0, "high": 0}
        self.assertEqual(B.exit_signal(q, 39.0, t(D2, "09:16")), "SL")
        self.assertEqual(B.exit_signal({"sl": 40.0, "high": 90}, 90.0, t(D2, "10:30")), "TIME 10:30")

    def test_charges(self):
        self.assertGreater(B.charges("NFO", 65, 80.0, 100.0), 40)
        self.assertLess(B.charges("NFO", 65, 80.0, 100.0), 80)

    def test_next_trading_day_skips_weekend_and_holiday(self):
        self.assertEqual(B.next_trading_day(dt.date(2026, 12, 11)), dt.date(2026, 12, 14))
        self.assertEqual(B.next_trading_day(dt.date(2026, 12, 24)), dt.date(2026, 12, 28))   # 25 Dec holiday


class PaperDayTests(unittest.TestCase):
    def setUp(self):
        reset()
        set_mode(True)

    def test_full_paper_cycle(self):
        sm = FakeSmart()
        bot = new_bot(sm)
        bot.step(t(D1, "09:20"))
        self.assertFalse(bot.day(D1).get("picked"))
        bot.step(t(D1, "09:25"))
        picks = bot.day(D1)["picks"]
        self.assertEqual(set(picks), {"NIFTY", "BANKNIFTY", "SENSEX"})
        for idx, ps in picks.items():
            for opt in ("CE", "PE"):
                s = ps[opt]
                self.assertEqual(s["status"], "WATCH", (idx, opt, s))
                tgt = SPOTS[idx] * 0.0036
                self.assertTrue(0.8 * tgt <= s["ref"] <= 1.2 * tgt, (idx, opt, s["ref"], tgt))
                self.assertAlmostEqual(s["trigger"], B.tick(s["ref"] * 1.3))
        self.assertEqual(picks["SENSEX"]["CE"]["expiry"], "2026-12-10")
        self.assertEqual(picks["BANKNIFTY"]["PE"]["expiry"], "2026-12-29")
        n_ce = picks["NIFTY"]["CE"]
        # trigger reached at 10:30: too early, nothing bought
        sm.over[n_ce["token"]] = n_ce["trigger"] + 1
        bot.step(t(D1, "10:30"))
        self.assertEqual(bot.st["positions"], [])
        bot.step(t(D1, "11:00"))
        self.assertEqual([p["symbol"] for p in bot.st["positions"]], [n_ce["symbol"]])
        p = bot.st["positions"][0]
        self.assertEqual(p["qty"], 65)
        self.assertAlmostEqual(p["sl"], B.tick(p["entry"] * 0.5))
        self.assertEqual(p["exit_on"], D2.isoformat())
        self.assertEqual(picks["NIFTY"]["CE"]["status"], "BOUGHT")
        # no re-entry after a buy
        bot.step(t(D1, "11:05"))
        self.assertEqual(len(bot.st["positions"]), 1)
        # BANKNIFTY PE triggers, then hits its SL the same day
        b_pe = picks["BANKNIFTY"]["PE"]
        sm.over[b_pe["token"]] = b_pe["trigger"]
        bot.step(t(D1, "13:00"))
        self.assertEqual(len(bot.st["positions"]), 2)
        sm.over[b_pe["token"]] = b_pe["trigger"] * 0.45
        bot.step(t(D1, "14:00"))
        self.assertEqual(len(bot.st["positions"]), 1)
        self.assertEqual(bot.st["closed"][-1]["exit_reason"], "SL")
        bot.step(t(D1, "15:26"))
        self.assertEqual(picks["SENSEX"]["CE"]["status"], "NO TRIGGER")
        # next morning: a new process (VM was stopped overnight) resumes the open NIFTY CE
        bot2 = new_bot(sm)
        self.assertEqual(len(bot2.st["positions"]), 1)
        tok = bot2.st["positions"][0]["token"]
        entry = bot2.st["positions"][0]["entry"]
        sm.over[tok] = entry * 1.2
        bot2.step(t(D2, "09:15", 5))                     # before 9:15:15: still yesterday's close, ignored
        self.assertNotIn("high", bot2.st["positions"][0])
        bot2.step(t(D2, "09:15", 20))
        sm.over[tok] = entry * 1.5
        bot2.step(t(D2, "09:40"))
        self.assertAlmostEqual(bot2.st["positions"][0]["high"], round(entry * 1.5, 2), places=1)
        sm.over[tok] = entry * 1.5 * 0.86
        bot2.step(t(D2, "09:41"))
        self.assertEqual(len(bot2.st["positions"]), 1)
        sm.over[tok] = entry * 1.5 * 0.84
        bot2.step(t(D2, "09:42"))
        self.assertEqual(bot2.st["positions"], [])
        last = bot2.st["closed"][-1]
        self.assertTrue(last["exit_reason"].startswith("TRAIL"))
        self.assertGreater(B.money(last)[2], 0)
        self.assertGreater(bot2.st["days"][D2.isoformat()]["realised"], 0)
        exp = json.load(open(os.path.join(os.environ["SB_SHARED_STATE_DIR"], f"sahi_btst_{D2:%Y%m%d}.json")))
        self.assertEqual(exp["legs"], [])
        self.assertTrue(exp["paper"])
        row = bot2.daily_row(t(D2, "09:42"))
        self.assertEqual(row[0], D2.isoformat())
        self.assertEqual(len(row), len(B.DAILY_HEAD))
        self.assertEqual(len(B.trade_row(last)), len(B.TRADE_HEAD))

    def _one_position(self, sm):
        bot = new_bot(sm)
        bot.step(t(D1, "09:25"))
        s = bot.day(D1)["picks"]["NIFTY"]["PE"]
        sm.over[s["token"]] = s["trigger"]
        bot.step(t(D1, "11:30"))
        self.assertEqual(len(bot.st["positions"]), 1)
        return bot, bot.st["positions"][0]

    def test_time_exit_and_gap_below_sl(self):
        sm = FakeSmart()
        bot, p = self._one_position(sm)
        bot.step(t(D2, "09:16"))
        bot.step(t(D2, "10:29"))
        self.assertEqual(len(bot.st["positions"]), 1)
        bot.step(t(D2, "10:30"))
        self.assertEqual(bot.st["closed"][-1]["exit_reason"], "TIME 10:30")
        reset()
        sm = FakeSmart()
        bot, p = self._one_position(sm)
        sm.over[p["token"]] = p["sl"] - 5                  # opens below the SL
        bot.step(t(D2, "09:15", 20))
        self.assertEqual(bot.st["closed"][-1]["exit_reason"], "SL")

    def test_restart_in_the_morning_rebuilds_high_and_catches_missed_exit(self):
        sm = FakeSmart()
        bot, p = self._one_position(sm)
        e = p["entry"]
        # bot down 9:10-9:50; candles show a run to 1.6x then a fall to 1.3x (> 15% off the high)
        sm.bars[p["token"]] = [(t(D2, "09:15"), e, e * 1.6, e, e * 1.55), (t(D2, "09:30"), e * 1.5, e * 1.5, e * 1.3, e * 1.32)]
        sm.over[p["token"]] = e * 1.32
        bot2 = new_bot(sm)
        bot2.step(t(D2, "09:50"))
        c = bot2.st["closed"][-1]
        self.assertIn("while the bot was down", c["exit_reason"])
        self.assertAlmostEqual(c["high"], e * 1.6, places=1)

    def test_index_choice_read_at_pick_time(self):
        self.assertEqual(B.indices_from_mask(7), ["NIFTY", "BANKNIFTY", "SENSEX"])
        self.assertEqual(B.indices_from_mask("5"), ["NIFTY", "SENSEX"])
        self.assertEqual(B.indices_from_mask(0), [])
        self.assertIsNone(B.indices_from_mask("9"))
        cfg = os.environ["SB_CONFIG_ENV"]
        try:
            self.assertEqual(B.todays_indices(), ["NIFTY", "BANKNIFTY", "SENSEX"])     # no file -> SB_INDICES
            with open(cfg, "w") as f:
                f.write("SB_LOTS=1\nSB_INDEX_SET=2\n")
            self.assertEqual(B.todays_indices(), ["BANKNIFTY"])
            # an open position on a dropped index is still exited the next morning
            sm = FakeSmart()
            with open(cfg, "w") as f:
                f.write("SB_INDEX_SET=7\n")
            self._one_position(sm)
            with open(cfg, "w") as f:
                f.write("SB_INDEX_SET=4\n")               # the user switched to SENSEX only overnight
            bot = new_bot(sm)
            bot.step(t(D2, "09:25"))
            self.assertEqual(set(bot.day(D2)["picks"]), {"SENSEX"})
            self.assertEqual(bot.day(D2)["indices"], ["SENSEX"])
            p = bot.st["positions"][0]
            sm.over[p["token"]] = p["sl"] - 1
            bot.step(t(D2, "09:26"))
            self.assertEqual(bot.st["positions"], [])
            with open(cfg, "w") as f:
                f.write("SB_INDEX_SET=0\n")
            reset()
            bot = new_bot(FakeSmart())
            bot.step(t(D1, "09:25"))
            self.assertEqual(bot.day(D1)["picks"], {})
            self.assertTrue(any("not traded today" in m for m in SENT))
        finally:
            if os.path.exists(cfg):
                os.remove(cfg)

    def test_late_start_uses_925_candle_and_band_skip(self):
        sm = FakeSmart()
        bot = new_bot(sm)
        # every candle at 9:24 printed ~0.35% of spot for the strikes the bot asks about
        c = {idx: round(SPOTS[idx] * 0.0035, 1) for idx in SPOTS}
        for r in master()["options"]:
            v = c[r["name"]]
            sm.bars[r["token"]] = [(t(D1, "09:24"), v, v, v, v)]
        bot.step(t(D1, "09:40"))
        for idx, ps in bot.day(D1)["picks"].items():
            for s in ps.values():
                self.assertEqual(s["status"], "WATCH")
                self.assertEqual(s["ref"], c[idx])
        reset()
        sm = FakeSmart()
        SPOTS["NIFTY"] = 26000.0
        sm.over.update({r["token"]: 200.0 if r["strike"] < 26000 else 20.0 for r in master()["options"]
                        if r["name"] == "NIFTY" and r["opt"] == "PE"})
        bot = new_bot(sm)
        bot.step(t(D1, "09:25"))
        s = bot.day(D1)["picks"]["NIFTY"]["PE"]
        self.assertEqual(s["status"], "SKIP")
        self.assertIn("no premium in 75-112 (target 94)", s["detail"])

    def test_mode_switch_parks_state(self):
        sm = FakeSmart()
        self._one_position(sm)
        set_mode(False)
        bot = new_bot(sm)
        self.assertEqual(bot.st["positions"], [])
        self.assertTrue(os.path.exists(os.path.join(os.environ["SB_STATE_DIR"], "sahi_btst_state_paper.json")))
        set_mode(True)
        bot = new_bot(sm)
        self.assertEqual(len(bot.st["positions"]), 1)


class LiveTests(unittest.TestCase):
    def setUp(self):
        reset()
        set_mode(False)

    def tearDown(self):
        set_mode(True)
        if os.path.exists(MACD_STATE):
            os.remove(MACD_STATE)

    def test_live_orders_carryforward_sl_and_own_qty(self):
        sm = FakeSmart()
        bot = new_bot(sm)
        bot.step(t(D1, "09:25"))
        s = bot.day(D1)["picks"]["NIFTY"]["CE"]
        sm.over[s["token"]] = s["trigger"]
        bot.step(t(D1, "11:00"))
        p = bot.st["positions"][0]
        self.assertTrue(all(x["producttype"] == "CARRYFORWARD" for x in sm.params))
        sl = [x for x in sm.params if x["variety"] == "STOPLOSS"]
        self.assertEqual(len(sl), 1)
        self.assertEqual(sl[0]["transactiontype"], "SELL")
        self.assertEqual(float(sl[0]["triggerprice"]), p["sl"])
        # NSE: limit at most 20% below the trigger (8 Dec 2026 a limit exactly 20% below was refused)
        gap = (p["sl"] - float(sl[0]["price"])) / p["sl"]
        self.assertTrue(0 < gap <= 0.10 + 1e-9, gap)
        self.assertEqual(sm.net[p["token"]], 65)
        # MACD (live) also holds 130 of the same token: the bot must sell only its own 65
        os.makedirs(os.path.dirname(MACD_STATE), exist_ok=True)
        json.dump({"mode": "LIVE", "position": {"qty": 130, "short": {"token": "X"}, "hedge": {"token": p["token"]}}},
                  open(MACD_STATE, "w"))
        sm.net[p["token"]] += 130
        bot2 = new_bot(sm)
        bot2.step(t(D2, "09:16"))
        bot2.step(t(D2, "10:30"))
        self.assertEqual(bot2.st["positions"], [])
        self.assertEqual(sm.net[p["token"]], 130)
        self.assertEqual(sm.orders[p["sl_oid"]]["status"], "cancelled")
        self.assertTrue(all(x["producttype"] == "CARRYFORWARD" for x in sm.params))

    def test_sl_from_an_earlier_day_does_not_block_the_exit(self):
        sm = FakeSmart()
        bot, p = PaperDayTests._one_position(self, sm)
        del sm.orders[p["sl_oid"]]                          # next day: AngelOne's order book has only today's orders
        bot.step(t(D2, "09:16"))
        bot.step(t(D2, "10:30"))
        self.assertEqual(bot.st["closed"][-1]["exit_reason"], "TIME 10:30")
        self.assertEqual(sm.net[p["token"]], 0)

    def test_sold_elsewhere_is_booked_from_the_hand_exits_tab(self):
        sm = FakeSmart()
        bot, p = PaperDayTests._one_position(self, sm)
        del sm.orders[p["sl_oid"]]
        sm.net[p["token"]] = 0
        import hand_close as hc
        hc._tab_cache.update(at=time.time(), rows=[[D2.isoformat(), "SAHI BTST", p["symbol"], "65", "335.25"]])
        try:
            bot.step(t(D2 + dt.timedelta(days=1), "09:16"))
        finally:
            hc._tab_cache.update(at=0.0, rows=None)
        c = bot.st["closed"][-1]
        self.assertEqual((c["exit"], c["exit_time"][:10]), (335.25, D2.isoformat()))
        self.assertFalse([x for x in sm.params if x["transactiontype"] == "SELL" and x["variety"] != "STOPLOSS"])

    def test_live_refuses_low_funds(self):
        sm = FakeSmart(funds=1000)
        bot = new_bot(sm)
        bot.step(t(D1, "09:25"))
        s = bot.day(D1)["picks"]["NIFTY"]["CE"]
        sm.over[s["token"]] = s["trigger"]
        bot.step(t(D1, "11:00"))
        self.assertEqual(bot.st["positions"], [])
        self.assertEqual(s["status"], "SKIP")
        self.assertFalse([x for x in sm.params if x["symboltoken"] == s["token"]])

    def test_buy_far_above_trigger_waits_and_gap_buy_gets_tighter_sl(self):
        """16 Dec 2026 guards: no buy above trigger +30%; a buy >10% above the trigger gets a 35% SL."""
        sm = FakeSmart()
        bot = new_bot(sm)
        bot.step(t(D1, "09:25"))
        s = bot.day(D1)["picks"]["NIFTY"]["CE"]
        sm.over[s["token"]] = round(s["trigger"] * 1.45, 2)          # 11:00 already 45% above the trigger
        bot.step(t(D1, "11:00"))
        self.assertEqual(bot.st["positions"], [])
        self.assertEqual(s["status"], "WATCH")
        self.assertTrue(s.get("capped"))
        self.assertFalse([x for x in sm.params if x["symboltoken"] == s["token"]])
        sm.over[s["token"]] = round(s["trigger"] * 1.2, 2)           # comes back inside the cap
        bot.step(t(D1, "11:10"))
        p = bot.st["positions"][0]
        self.assertEqual(p["sl_pct"], 35.0)
        self.assertAlmostEqual(p["sl"], B.tick(p["entry"] * 0.65), places=2)
        buy = [x for x in sm.params if x["symboltoken"] == s["token"] and x["transactiontype"] == "BUY"][0]
        self.assertLessEqual(float(buy["price"]), B.buy_cap(s["trigger"]))

    def test_buy_at_trigger_keeps_50pct_sl(self):
        sm = FakeSmart()
        bot = new_bot(sm)
        bot.step(t(D1, "09:25"))
        s = bot.day(D1)["picks"]["NIFTY"]["PE"]
        sm.over[s["token"]] = s["trigger"]
        bot.step(t(D1, "11:00"))
        p = bot.st["positions"][0]
        self.assertEqual(p["sl_pct"], 50.0)

    def test_cap_helpers(self):
        self.assertAlmostEqual(B.buy_cap(100.0), 130.0)
        self.assertEqual(B.entry_sl_pct(105.0, 100.0), 50.0)
        self.assertEqual(B.entry_sl_pct(115.0, 100.0), 35.0)
        old = B.MAX_ABOVE_TRIGGER_PCT, B.GAP_SL_PCT
        B.MAX_ABOVE_TRIGGER_PCT, B.GAP_SL_PCT = 0.0, 0.0
        try:
            self.assertIsNone(B.buy_cap(100.0))
            self.assertEqual(B.entry_sl_pct(150.0, 100.0), 50.0)
        finally:
            B.MAX_ABOVE_TRIGGER_PCT, B.GAP_SL_PCT = old

    def test_exchange_sl_fill_closes_position(self):
        sm = FakeSmart()
        bot = new_bot(sm)
        bot.step(t(D1, "09:25"))
        s = bot.day(D1)["picks"]["SENSEX"]["PE"]
        sm.over[s["token"]] = s["trigger"]
        bot.step(t(D1, "11:00"))
        p = bot.st["positions"][0]
        self.assertEqual(p["exch"], "BFO")
        o = sm.orders[p["sl_oid"]]
        o.update(status="complete", orderstatus="complete", filledshares=20, averageprice=p["sl"] - 1)
        sm.net[p["token"]] -= 20
        bot._sl_checked = 0
        bot.step(t(D1, "12:00"))
        self.assertEqual(bot.st["positions"], [])
        self.assertEqual(bot.st["closed"][-1]["exit_reason"], "SL (exchange order)")
        self.assertEqual(sm.net[p["token"]], 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
