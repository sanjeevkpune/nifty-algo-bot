#!/usr/bin/env python3
"""Offline tests for strangle_45_21_bot.py (no AngelOne login, no orders, no Telegram, no Google Sheet).

    python3 strangle_45_21/test_strangle_45_21.py

Covers: the calendar (monthly expiries, 45-DTE entry day, 38-DTE last chance, 21-DTE exit day), 3% strikes, a full
paper cycle (09:30 funds pre-check, 15:15 entry, daily 15:15 stop check held, 21-DTE exit, next cycle planned), the
1.5x-credit stop (not on the entry day, not before 15:15), a missed exit done the next morning, a late entry while
38+ DTE and none after, event days (entry moves a day, open position held), funds short (paper warns, live skips),
an entry cut short by a crash finished on the next run, the paper -> live switch, and the LIVE order path (every
order CARRYFORWARD, only the bot's own quantity bought back with MACD's live hedge on the same strike, a strike
another live bot holds avoided).
"""
import datetime as dt
import json
import math
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="s45_test_")
os.environ.update(S45_STATE_DIR=os.path.join(TMP, "st"), S45_SHARED_STATE_DIR=os.path.join(TMP, "shared"),
                  S45_MACD_STATE=os.path.join(TMP, "macd_ha_state.json"),
                  S45_SAHI_STATE=os.path.join(TMP, "sahi_btst_state.json"),
                  S45_LOTS="1", S45_PAPER_MODE="1", S45_WIDTH_PCT="3", S45_SL_X="1.5",
                  AO_MIN_CALL_GAP="0", AO_SHARED_SESSION="0")
for k in ("GSHEET_ID_V2", "S45_GSHEET_ID", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LIVE_LEDGER_SHEET_ID"):
    os.environ[k] = ""          # blank, not pop: config.env is loaded with setdefault and would bring real values back
os.environ["LIVE_LEDGER_OFF"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import strangle_45_21_bot as B  # noqa: E402
import angelone_broker as ab  # noqa: E402

IST = B.IST
SENT = []
B.tg = lambda text, loud=None: SENT.append(text)
ab.time.sleep = lambda s: None
B._holidays = lambda: {"2026-12-25"}                     # fixed calendar for the tests
B.busy_tokens_orig = B.busy_tokens
B.busy_tokens = lambda today: {t for t, q in B.others_cf().items() if q}   # no Adaptive run lock in tests

EXPIRIES = [dt.date(2026, 12, 29), dt.date(2027, 1, 26), dt.date(2027, 2, 23)]
WEEKLIES = [dt.date(2026, 12, 8), dt.date(2026, 12, 15), dt.date(2027, 1, 19)]


def t(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def master(today=None):
    rows = []
    for e in EXPIRIES + WEEKLIES:
        for k in range(23000, 29001, 50):
            for opt in ("CE", "PE"):
                rows.append({"name": "NIFTY", "exch": "NFO", "symbol": f"NIFTY{e:%d%b%y}{k}{opt}".upper(),
                             "token": f"{e:%y%m%d}{opt}{k}", "strike": float(k), "opt": opt,
                             "expiry": e.isoformat(), "lot": 65})
    return {"options": rows}


def premium(token, spot):
    opt, strike = token[6:8], float(token[8:])
    dist = (spot - strike) if opt == "PE" else (strike - spot)
    return round(max(0.5, 100 * math.exp(-dist / 1100.0)), 2)   # 3% OTM (~800 pts) ~ Rs 48 each


class FakeSmart:
    def __init__(self, spot=26000.0, funds=5e6, margin=230000.0):
        self.spot, self.funds, self.margin_amt = spot, funds, margin
        self.orders, self.net, self.n, self.params = {}, {}, 0, []

    def px(self, tok):
        return self.spot if tok == "99926000" else premium(tok, self.spot)

    def getMarketData(self, mode, req):
        out = []
        for exch, toks in req.items():
            for tk in toks:
                p = self.px(str(tk))
                q = {"symbolToken": str(tk), "ltp": p}
                if mode == "FULL":
                    q["depth"] = {"buy": [{"price": round(p - 0.5, 2)}], "sell": [{"price": round(p + 0.5, 2)}]}
                out.append(q)
        return {"status": True, "data": {"fetched": out}}

    def getMarginApi(self, params):
        assert all(p["productType"] == "CARRYFORWARD" for p in params["positions"])
        return {"status": True, "data": {"totalMarginRequired": self.margin_amt}}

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
        return {"status": True, "data": [{"exchange": "NFO", "producttype": "CARRYFORWARD", "symboltoken": tk,
                                           "netqty": str(q)} for tk, q in self.net.items() if q]}


def broker(smart):
    b = B.make_broker()
    b.smart = smart
    return b


def set_mode(paper):
    B.PAPER, B.MODE = paper, "PAPER" if paper else "LIVE"
    B.TAG = f"📐 45-21 Strangle {B.MODE}"


def reset():
    d = os.environ["S45_STATE_DIR"]
    for f in os.listdir(d) if os.path.isdir(d) else []:
        os.remove(os.path.join(d, f))
    for f in (B.MACD_STATE, B.SAHI_STATE):
        if os.path.exists(f):
            os.remove(f)
    SENT.clear()
    set_mode(True)


def step(smart, when, events=None):
    bot = B.Bot(when, broker(smart), None, master_loader=master, events=events or (lambda d: None))
    acts = bot.run()
    return bot, acts


def state():
    with open(B.STATE_FILE) as f:
        return json.load(f)


def put_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f)


class Calendar(unittest.TestCase):
    def test_dates(self):
        m = B.monthly_expiries(master()["options"])
        self.assertEqual(m, EXPIRIES)
        # 26 Jan 2027 - 45 days = Sat 12 Dec -> Mon 14 Dec; exit: 26 Jan - 21 = Tue 5 Jan
        self.assertIsNone(B.entry_expiry(dt.date(2026, 12, 11), m, set()))          # 46 DTE
        self.assertEqual(B.entry_expiry(dt.date(2026, 12, 14), m, set()), EXPIRIES[1])
        self.assertEqual(B.entry_expiry(dt.date(2026, 12, 19), m, set()), EXPIRIES[1])   # 38 DTE: last chance
        self.assertIsNone(B.entry_expiry(dt.date(2026, 12, 21), m, set()))          # 36 DTE: skipped
        self.assertIsNone(B.entry_expiry(dt.date(2026, 12, 14), m, {"2027-01-26"}))
        self.assertEqual(B.exit_day(EXPIRIES[1], dt.date(2026, 12, 14)), dt.date(2027, 1, 5))
        self.assertEqual(B.first_day_at_or_below(EXPIRIES[1], 45, dt.date(2026, 12, 1)), dt.date(2026, 12, 14))
        ne, nd = B.next_entry(dt.date(2027, 1, 5), m, {"2027-01-26"})
        self.assertEqual((ne, nd), (EXPIRIES[2], dt.date(2027, 1, 11)))   # 23 Feb - 45 = Sat 9 Jan -> Mon 11 Jan

    def test_strikes_and_stop(self):
        self.assertEqual(B.target_strikes(26000), (26800, 25200))     # 26780 -> 26800, 25220 -> 25200
        self.assertEqual(B.target_strikes(24012), (24750, 23300))
        pos = {"ce": {"entry": 50.0, "last": 150.0}, "pe": {"entry": 50.0, "last": 99.0}}
        self.assertFalse(B.stop_hit(pos))                              # 249 - 100 = 149 < 150
        pos["pe"]["last"] = 100.0
        self.assertTrue(B.stop_hit(pos))                               # 250 - 100 = 150 = 1.5 x 100


class PaperCycle(unittest.TestCase):
    def setUp(self):
        reset()

    def test_full_cycle(self):
        s = FakeSmart()
        D0, D1, D2, DX = dt.date(2026, 12, 11), dt.date(2026, 12, 14), dt.date(2026, 12, 15), dt.date(2027, 1, 5)
        step(s, t(D0, "15:15"))
        self.assertIsNone(state()["position"])                         # 46 DTE: nothing
        step(s, t(D1, "09:35"))
        self.assertIn("2026-12-14", state()["precheck"])
        self.assertTrue(any("entry today at 15:15" in m for m in SENT))
        self.assertIsNone(state()["position"])
        _, acts = step(s, t(D1, "15:15"))
        self.assertEqual(acts, ["entry"])
        p = state()["position"]
        self.assertEqual((p["ce"]["strike"], p["pe"]["strike"], p["qty"], p["expiry"]), (26800, 25200, 65, "2027-01-26"))
        self.assertEqual(p["exit_on"], "2027-01-05")
        self.assertAlmostEqual(p["ce"]["entry"], premium("270126CE26800", 26000) - 0.5, places=2)   # sold at the bid
        _, acts = step(s, t(D1, "15:20"))
        self.assertEqual(acts, [])                                     # one position at a time
        s.spot = 26300
        _, acts = step(s, t(D2, "15:15"))
        self.assertEqual(acts, [])
        self.assertTrue(state()["notes"].get(f"stop check {D2}"))      # checked, held
        _, acts = step(s, t(DX, "10:00"))
        self.assertEqual(acts, [])
        _, acts = step(s, t(DX, "15:15"))
        self.assertEqual(acts, ["exit"])
        st = state()
        self.assertIsNone(st["position"])
        self.assertTrue(st["closed"][0]["reason"].startswith("EXIT 21 DTE"))
        self.assertIn("2027-01-26", st["traded"])
        self.assertNotEqual(st["days"][DX.isoformat()]["realised"], 0)
        bot, acts = step(s, t(DX, "15:20"))
        self.assertEqual(acts, [])                                     # Feb cycle starts 11 Jan
        self.assertIn("2027-01-11", bot.next_step)
        with open(os.path.join(os.environ["S45_SHARED_STATE_DIR"], f"s45_{DX:%Y%m%d}.json")) as f:
            ex = json.load(f)
        self.assertEqual(ex["legs"], [])
        self.assertTrue(ex["paper"])

    def test_stop_at_1_5x_credit(self):
        s = FakeSmart()
        D1, D2 = dt.date(2026, 12, 14), dt.date(2026, 12, 15)
        step(s, t(D1, "15:15"))
        s.spot = 27800                                                 # CE deep in the money
        _, acts = step(s, t(D1, "15:25"))
        self.assertEqual(acts, [])                                     # never on the entry day
        _, acts = step(s, t(D2, "14:00"))
        self.assertEqual(acts, [])                                     # only at 15:15
        _, acts = step(s, t(D2, "15:15"))
        self.assertEqual(acts, ["stop exit"])
        st = state()
        self.assertTrue(st["closed"][0]["reason"].startswith("STOP"))
        self.assertLess(st["days"][D2.isoformat()]["realised"], 0)
        _, acts = step(s, t(dt.date(2026, 12, 16), "15:15"))
        self.assertEqual(acts, [])                                     # waits for the next cycle

    def test_missed_exit_done_next_morning(self):
        s = FakeSmart()
        step(s, t(dt.date(2026, 12, 14), "15:15"))
        _, acts = step(s, t(dt.date(2027, 1, 6), "09:16"))
        self.assertEqual(acts, [])                                     # before 09:20
        _, acts = step(s, t(dt.date(2027, 1, 6), "09:20"))
        self.assertEqual(acts, ["late exit"])
        self.assertIn("missed", state()["closed"][0]["reason"])

    def test_late_entry_window(self):
        s = FakeSmart()
        _, acts = step(s, t(dt.date(2026, 12, 18), "15:15"))           # 39 DTE: still taken
        self.assertEqual(acts, ["entry"])
        reset()
        _, acts = step(s, t(dt.date(2026, 12, 21), "15:15"))           # 36 DTE: too late
        self.assertEqual(acts, [])
        self.assertIsNone(state()["position"])

    def test_event_day(self):
        s = FakeSmart()
        ev = lambda d: "RBI policy" if d == dt.date(2026, 12, 14) else None   # noqa: E731
        _, acts = step(s, t(dt.date(2026, 12, 14), "15:15"), ev)
        self.assertEqual(acts, ["entry skipped (event day)"])
        _, acts = step(s, t(dt.date(2026, 12, 15), "15:15"), ev)
        self.assertEqual(acts, ["entry"])
        ev2 = lambda d: "Fed" if d == dt.date(2026, 12, 16) else None   # noqa: E731
        _, acts = step(s, t(dt.date(2026, 12, 16), "15:15"), ev2)
        self.assertIsNotNone(state()["position"])                      # held

    def test_paper_funds_short_warns(self):
        s = FakeSmart(funds=100000)
        step(s, t(dt.date(2026, 12, 14), "09:40"))
        self.assertTrue(any("FUNDS SHORT" in m for m in SENT))
        _, acts = step(s, t(dt.date(2026, 12, 14), "15:15"))
        self.assertEqual(acts, ["entry"])                              # paper still trades, with a note
        self.assertIn("funds", state()["position"]["note"])

    def test_crash_mid_entry_finished(self):
        s = FakeSmart()
        st = B.new_state()
        st["position"] = {"id": "S45-2027-01-26", "mode": "PAPER", "status": "OPENING", "expiry": "2027-01-26",
                          "lots": 1, "qty": 65, "opened_at": "2026-12-14T15:15:02+05:30", "dte_entry": 43,
                          "spot": 26000, "strike": "26800 CE / 25200 PE", "margin": 230000, "margin_src": "x",
                          "funds": 5e6, "note": "",
                          "ce": {"symbol": "C", "token": "270126CE26800", "strike": 26800, "entry": 49.0, "qty": 65},
                          "pe": {"symbol": "P", "token": "270126PE25200", "strike": 25200, "entry": None, "qty": 0}}
        B.save_json(B.STATE_FILE, st)
        _, acts = step(s, t(dt.date(2026, 12, 14), "15:20"))
        self.assertIn("entry completed", acts)
        p = state()["position"]
        self.assertEqual((p["status"], p["pe"]["qty"]), ("OPEN", 65))


class Live(unittest.TestCase):
    def setUp(self):
        reset()
        set_mode(False)

    def tearDown(self):
        set_mode(True)

    def test_orders_carryforward_own_qty(self):
        s = FakeSmart()
        # MACD HA holds a LIVE hedge (long 325) on the same CE token the strangle will sell
        put_json(B.MACD_STATE, {"mode": "LIVE", "position": {"qty": 325, "short": {"token": "270126CE27200"},
                                                              "hedge": {"token": "270126CE26800"}}})
        s.net = {"270126CE26800": 325, "270126CE27200": -325}
        _, acts = step(s, t(dt.date(2026, 12, 14), "15:15"))
        self.assertEqual(acts, ["entry"])
        p = state()["position"]
        # 26800 CE is held by MACD: the nearest free CE strike is used instead
        self.assertIn(p["ce"]["strike"], (26750, 26850))
        self.assertIn("held by another live bot", p["note"])
        self.assertTrue(all(o["producttype"] == "CARRYFORWARD" for o in s.params))
        self.assertEqual([o["transactiontype"] for o in s.params], ["SELL", "SELL"])
        # now a MACD hedge on the strangle's CE token after the entry: the exit buys back only 65
        put_json(B.MACD_STATE, {"mode": "LIVE", "position": {"qty": 325, "short": {"token": "270126CE27200"},
                                                              "hedge": {"token": p["ce"]["token"]}}})
        s.net[p["ce"]["token"]] = s.net.get(p["ce"]["token"], 0) + 325
        s.params.clear()
        _, acts = step(s, t(dt.date(2027, 1, 5), "15:15"))
        self.assertEqual(acts, ["exit"])
        self.assertEqual([(o["transactiontype"], o["quantity"], o["producttype"]) for o in s.params],
                         [("BUY", "65", "CARRYFORWARD"), ("BUY", "65", "CARRYFORWARD")])
        self.assertEqual(s.net[p["ce"]["token"]], 325)                 # MACD's hedge untouched
        self.assertEqual(s.net.get(p["pe"]["token"], 0), 0)

    def test_live_funds_short_skips(self):
        s = FakeSmart(funds=100000)
        _, acts = step(s, t(dt.date(2026, 12, 14), "15:15"))
        self.assertEqual(acts, [])
        self.assertEqual(s.params, [])
        self.assertTrue(any("NOT sold" in m for m in SENT))
        s.funds = 5e6
        _, acts = step(s, t(dt.date(2026, 12, 15), "15:15"))           # next day in the window
        self.assertEqual(acts, ["entry"])

    def test_mismatch_alert_and_mode_switch(self):
        s = FakeSmart()
        step(s, t(dt.date(2026, 12, 14), "15:15"))
        p = state()["position"]
        s.net[p["pe"]["token"]] = 0                                    # someone closed the PE by hand
        SENT.clear()
        step(s, t(dt.date(2026, 12, 15), "09:25"))
        self.assertTrue(any("do not match" in m for m in SENT))
        set_mode(True)
        SENT.clear()
        step(s, t(dt.date(2026, 12, 15), "09:30"))
        self.assertTrue(any("now PAPER but the LIVE strangle" in m for m in SENT))
        self.assertTrue(os.path.exists(os.path.join(os.environ["S45_STATE_DIR"], "s45_state_live.json")))
        self.assertIsNone(state()["position"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
