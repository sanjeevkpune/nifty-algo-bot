#!/usr/bin/env python3
"""Offline tests for mstock_broker.py and the m.Stock paper test bot: no network, no login, no orders."""
import datetime as dt
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

for k in ("MSTOCK_API_KEY", "MSTOCK_CLIENT_CODE", "MSTOCK_PASSWORD", "MSTOCK_TOTP_SECRET"):
    os.environ[k] = {"MSTOCK_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}.get(k, "x")
os.environ["MS_ORDERS_ENABLED"] = "0"

import mstock_broker as mb  # noqa: E402
import mstock_paper_straddle as bot  # noqa: E402


class FakeBroker(mb.MStockBroker):
    """_raw answers from a script instead of HTTP."""

    def __init__(self, answers, **kw):
        super().__init__(log=lambda *a: None, **kw)
        self.answers, self.calls = answers, []

    def _raw(self, method, route, body=None, params=None, auth=True, timeout=15, raw=False):
        self.calls.append((method, route, body))
        a = self.answers.get((method, route)) or self.answers.get(route)
        if callable(a):
            return a(body)
        return a if a is not None else {"status": False, "message": "no fake", "http": 404}


LOGIN = {"connect/login": {"status": "true", "data": {"jwtToken": "", "refreshToken": "REF"}},
         "session/verifytotp": {"status": True, "data": {"jwtToken": "JWT1"}}}


class TestBroker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_login_caches_token(self):
        b = FakeBroker(dict(LOGIN), state_dir=self.tmp)
        b.login()
        self.assertEqual(b.jwt, "JWT1")
        self.assertEqual(oct(os.stat(b._session_file()).st_mode & 0o777), "0o600")
        b2 = FakeBroker({}, state_dir=self.tmp)
        b2.login()                                   # from the cache, no HTTP
        self.assertEqual((b2.jwt, b2.calls), ("JWT1", []))

    def test_failed_logins_stop_for_the_day(self):
        bad = {"connect/login": {"status": "false", "errorcode": "MA500", "message": "Invalid username or password"}}
        for _ in range(3):
            b = FakeBroker(bad, state_dir=self.tmp)
            with self.assertRaises(RuntimeError):
                b.login()
        b = FakeBroker(dict(LOGIN), state_dir=self.tmp)
        with self.assertRaises(RuntimeError) as cm:
            b.login()
        self.assertIn("not trying again", str(cm.exception))
        self.assertEqual(b.calls, [])

    def test_orders_refused_unless_enabled(self):
        b = FakeBroker(dict(LOGIN, **{"orders/regular": {"status": "true", "data": {"orderid": "1"}}}), state_dir=self.tmp)
        self.assertIsNone(b.place("NFO", "X", "1", "SELL", 75, 100.0))
        self.assertFalse(any(r == "orders/regular" for _, r, _ in b.calls))
        os.environ["MS_ORDERS_ENABLED"] = "1"
        try:
            self.assertEqual(b.place("NFO", "X", "1", "SELL", 75, 100.0), "1")
        finally:
            os.environ["MS_ORDERS_ENABLED"] = "0"

    def test_quotes_candles_positions(self):
        ans = dict(LOGIN)
        ans[("POST", "instruments/quote")] = {"status": "true", "data": {"fetched": [
            {"exchange": "NFO", "symbolToken": "111", "ltp": 101.5, "open": 1, "high": 2, "low": 0.5, "close": 99}],
            "unfetched": []}}
        ans[("POST", "instruments/historical")] = {"status": "true", "data": {"candles": [
            ["2026-12-07T09:16:00+05", 2, 3, 1, 2.5, 10], ["2026-12-07T09:15:00+05", 1, 2, 0.5, 1.5, 5]]}}
        ans["portfolio/positions"] = {"status": "true", "data": [
            {"exchange": "NFO", "symboltoken": "111", "producttype": "INTRADAY", "netqty": "-75"},
            {"exchange": "NSE", "symboltoken": "222", "producttype": "INTRADAY", "instrumenttype": "OPTIDX", "netqty": "75"},
            {"exchange": "NFO", "symboltoken": "333", "producttype": "CARRYFORWARD", "netqty": "50"}]}
        b = FakeBroker(ans, state_dir=self.tmp)
        self.assertEqual(b.ltp("NFO", ["111"]), {"111": 101.5})
        self.assertEqual(b.full("NFO", "111")["close"], 99.0)
        c = b.candles("NSE", "26000", "ONE_MINUTE", dt.datetime(2026, 12, 7, 9, 15), dt.datetime(2026, 12, 7, 9, 20))
        self.assertEqual([x["t"].strftime("%H:%M") for x in c], ["09:15", "09:16"])
        self.assertEqual(b.positions("NFO"), {"111": -75, "222": 75})

    def test_quote_falls_back_to_get(self):
        ans = dict(LOGIN)
        ans[("GET", "instruments/quote")] = {"status": "true", "data": {"fetched": [{"symbolToken": "9", "ltp": 5}]}}
        b = FakeBroker(ans, state_dir=self.tmp)
        self.assertEqual(b.ltp("NSE", ["9"]), {"9": 5.0})

    def test_token_rejected_relogins_once(self):
        n = {"i": 0}

        def funds(_):
            n["i"] += 1
            return ({"status": "false", "errorcode": "IA401", "message": "Invalid request", "http": 401} if n["i"] == 1
                    else {"status": True, "data": [{"AVAILABLE_BALANCE": "12345.5"}]})
        b = FakeBroker(dict(LOGIN, **{"user/fundsummary": funds}), state_dir=self.tmp)
        self.assertEqual(b.funds(), 12345.5)
        self.assertEqual(sum(1 for _, r, _ in b.calls if r == "connect/login"), 2)

    def test_margin_sum(self):
        ans = dict(LOGIN)
        ans["margins/orders"] = {"status": "true", "data": {"summary": {"total_charges": 9, "breakup": [
            {"name": "SPANMARGIN", "amount": 100000}, {"name": "EXPOMARGIN", "amount": 20000}]}}}
        b = FakeBroker(ans, state_dir=self.tmp)
        self.assertEqual(b.margin([("NFO", "1", 75, "SELL")]), 120000.0)


class TestMaster(unittest.TestCase):
    def test_parse_both_layouts(self):
        today = dt.date(2026, 12, 7)
        rows = [
            {"token": "877966", "symbol": "SENSEX", "name": "SENSEX26D1185000CE", "expiry": "11Dec2026",
             "strike": "85000", "lotsize": "20", "instrumenttype": "OPTIDX", "exch_seg": "BFO"},
            {"token": "5001", "symbol": "NIFTY09DEC2626000PE", "name": "NIFTY", "expiry": "09Dec2026",
             "strike": "2600000.000000", "lotsize": "75", "instrumenttype": "OPTIDX", "exch_seg": "NFO"},
            {"token": "5002", "symbol": "NIFTY", "name": "NIFTY02DEC2626000PE", "expiry": "02Dec2026",
             "strike": "26000", "lotsize": "75", "instrumenttype": "OPTIDX", "exch_seg": "NFO"},   # expired
            {"token": "9552", "symbol": "RVNL", "name": "RVNL-EQ", "expiry": "", "strike": "", "lotsize": "1",
             "instrumenttype": "EQ", "exch_seg": "NSE"}]
        m = mb.parse_master(rows, today)
        got = {(o["name"], o["strike"], o["opt"], o["lot"]) for o in m["options"]}
        self.assertEqual(got, {("SENSEX", 85000.0, "CE", 20), ("NIFTY", 26000.0, "PE", 75)})

    def test_csv_payload(self):
        txt = b"token,symbol,name,expiry,strike,lotsize,instrumenttype,exch_seg\n1,NIFTY,NIFTY26DEC26000CE,29Dec2026,26000,75,OPTIDX,NFO\n"
        rows = mb._parse_master_payload(txt, "text/csv")
        self.assertEqual(len(mb.parse_master(rows, dt.date(2026, 12, 7))["options"]), 1)


class TestBotRules(unittest.TestCase):
    def test_expiry_and_strike(self):
        d = dt.date(2026, 12, 8)
        self.assertEqual(bot.pick_expiry(d, ["2026-12-08", "2026-12-15"]), "2026-12-15")
        self.assertEqual(bot.atm_strike(26024.9), 26000)
        self.assertEqual(bot.atm_strike(26025.1), 26050)

    def test_sl_moves_other_leg_to_cost(self):
        legs = [{"opt": "CE", "token": "1", "entry": 100, "sl": 130, "qty": 75},
                {"opt": "PE", "token": "2", "entry": 90, "sl": 117, "qty": 75}]
        self.assertEqual(bot.step_legs(legs, {"1": 120, "2": 80}, 30, "10:00"), [])
        hit = bot.step_legs(legs, {"1": 131, "2": 70}, 30, "10:05")
        self.assertEqual([h["opt"] for h in hit], ["CE"])
        self.assertEqual(legs[1]["sl"], 90)
        self.assertEqual(bot.leg_pnl(legs[0]), round((100 - 131) * 75, 2))

    def test_charges_positive(self):
        c = bot.charges(100, 50, 75)
        self.assertTrue(20 < c < 60, c)

    def test_bot_has_no_order_calls(self):
        src = open(os.path.join(HERE, "mstock_paper_straddle.py")).read()
        for bad in (".place(", ".trade(", ".place_sl(", "orders/regular"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main(verbosity=1)
