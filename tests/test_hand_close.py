#!/usr/bin/env python3
"""Offline tests for hand_close.py (10 Dec 2026): a position the user closed by hand in the AngelOne app.

    python3 tests/test_hand_close.py        (exit code 0 = all passed)

No AngelOne login, no orders, no Telegram, no sheet. Covers the shared check (confirmation, feed gaps, other bots'
holdings, partial closes, intraday vs carry-forward, fill price from the trade book / 'Hand exits' tab) and the
MACD HA, 45-21 DTE, SAHI BTST and Lemonn v4 bots booking a hand close without placing a single order.
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="hand_close_test_")
os.environ.update(HAND_CLOSE_STATE_DIR=os.path.join(TMP, "hc"), LIVE_LEDGER_OFF="1",
                  MHA_STATE_DIR=os.path.join(TMP, "mha"), MHA_SHARED_STATE_DIR=os.path.join(TMP, "shared"),
                  MHA_S45_STATE=os.path.join(TMP, "s45_state.json"), MHA_GSHEET_ID="", GSHEET_ID_V2="",
                  MHA_PAPER_MODE="0", AO_MIN_CALL_GAP="0", AO_SHARED_SESSION="0")
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LIVE_LEDGER_SHEET_ID"):
    os.environ[k] = ""
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "macd_ha"))
import hand_close as hc  # noqa: E402

IST = hc.IST
hc.BOOK_MAX_AGE = 0          # every check reads a fresh book
hc.CONFIRM_SECS = 0
hc.ABSENT_SECS = 0
hc.GRACE_SECS = 0
ROOT = os.path.join(TMP, "root")          # other bots' state files live here (empty = no other live bot)
os.makedirs(ROOT, exist_ok=True)
NOON = dt.datetime(2026, 12, 10, 12, 0, tzinfo=IST)


class Book:
    """A fake AngelOne: position book rows + trade book rows; counts calls; can fail."""

    def __init__(self, rows=None, trades=None):
        self.rows, self.trades, self.fail, self.calls = rows or [], trades or [], False, []

    def __call__(self, name):
        self.calls.append(name)
        if self.fail:
            return {"status": False, "message": "timeout"}
        if name == "position":
            return {"status": True, "data": self.rows or None}
        if name == "tradeBook":
            return {"status": True, "data": self.trades}
        return {"status": False}


def row(tok, net, buy=0, sell=0, product="INTRADAY", buyavg=0):
    return {"exchange": "NFO", "symboltoken": tok, "producttype": product, "netqty": str(net), "buyqty": str(buy),
            "sellqty": str(sell), "buyavgprice": str(buyavg)}


def leg(key="S", tok="111", side="SELL", qty=195, product="INTRADAY", own=()):
    return {"key": key, "token": tok, "symbol": f"SYM{tok}", "exch": "NFO", "side": side, "qty": qty,
            "product": product, "opened_at": NOON - dt.timedelta(hours=1), "own_oids": list(own)}


def check(bot, legs, book, now=NOON, said=None, reader=lambda: []):
    return hc.check(bot, legs, book, now=now, say=(said.append if said is not None else (lambda t: None)),
                    root=ROOT, sheet_reader=reader)


def clean():
    import shutil
    shutil.rmtree(os.environ["HAND_CLOSE_STATE_DIR"], ignore_errors=True)
    shutil.rmtree(ROOT, ignore_errors=True)
    os.makedirs(ROOT, exist_ok=True)


class CheckTests(unittest.TestCase):
    def setUp(self):
        clean()

    def test_intraday_hand_close_confirmed_on_second_read_with_trade_book_price(self):
        b = Book([row("111", 0, buy=195, sell=195)],
                 [{"symboltoken": "111", "exchange": "NFO", "producttype": "INTRADAY", "transactiontype": "BUY",
                   "orderid": "9", "fillsize": "130", "fillprice": "40.0", "filltime": "11:00:01"},
                  {"symboltoken": "111", "exchange": "NFO", "producttype": "INTRADAY", "transactiontype": "BUY",
                   "orderid": "9", "fillsize": "65", "fillprice": "43.0", "filltime": "11:00:02"},
                  {"symboltoken": "111", "exchange": "NFO", "producttype": "INTRADAY", "transactiontype": "BUY",
                   "orderid": "OWN-SL", "fillsize": "195", "fillprice": "99.0", "filltime": "10:00:00"}])
        self.assertEqual(check("lemonn_ao_v4", [leg(own=["OWN-SL"])], b), [])          # first read: not yet
        self.assertNotIn("tradeBook", b.calls)
        out = check("lemonn_ao_v4", [leg(own=["OWN-SL"])], b)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["action"], "closed")
        self.assertEqual(out[0]["px"], 41.0)                  # (130x40 + 65x43) / 195, the bot's own SL fill left out
        self.assertIn("trade book", out[0]["src"])

    def test_unreadable_book_or_outside_hours_never_closes(self):
        b = Book([row("111", 0, buy=195, sell=195)])
        b.fail = True
        for _ in range(4):
            self.assertEqual(check("adaptive", [leg()], b), [])
        b.fail = False
        self.assertEqual(check("adaptive", [leg()], b, now=NOON.replace(hour=15, minute=40)), [])
        self.assertEqual(b.calls.count("position"), 4)        # nothing read after hours

    def test_intraday_leg_missing_from_book_is_never_assumed_closed(self):
        b = Book([])                                          # e.g. an empty answer in a feed gap
        for _ in range(5):
            self.assertEqual(check("adaptive", [leg()], b), [])

    def test_still_held_and_new_leg_grace(self):
        b = Book([row("111", -195, sell=195)])
        for _ in range(3):
            self.assertEqual(check("adaptive", [leg()], b), [])
        hc.GRACE_SECS = 180
        try:
            b2 = Book([row("111", 0, buy=195, sell=195)])
            fresh = leg()
            fresh["opened_at"] = NOON - dt.timedelta(seconds=30)
            for _ in range(3):
                self.assertEqual(check("adaptive", [fresh], b2), [])
            self.assertEqual(b2.calls, ["position"] * 3)
        finally:
            hc.GRACE_SECS = 0

    def test_other_bot_on_same_strike_is_taken_off(self):
        # Lemonn v3 (live) holds -65 of the same strike: AngelOne -65 means v4's own -195 is gone...
        os.makedirs(os.path.join(ROOT, "state"), exist_ok=True)
        with open(os.path.join(ROOT, "state", "lemonn_ao_v3_20261210.json"), "w") as f:
            json.dump({"paper": False, "exch": "NFO", "legs": [{"token": "111", "side": "SELL", "qty": 65, "active": True}]}, f)
        b = Book([row("111", -65, buy=195, sell=260)])
        check("lemonn_ao_v4", [leg()], b)
        self.assertEqual(len(check("lemonn_ao_v4", [leg()], b)), 1)
        # ...but -260 means v4 still holds its 195
        clean()
        os.makedirs(os.path.join(ROOT, "state"), exist_ok=True)
        with open(os.path.join(ROOT, "state", "lemonn_ao_v3_20261210.json"), "w") as f:
            json.dump({"paper": False, "exch": "NFO", "legs": [{"token": "111", "side": "SELL", "qty": 65, "active": True}]}, f)
        b = Book([row("111", -260, sell=260)])
        for _ in range(3):
            self.assertEqual(check("lemonn_ao_v4", [leg()], b), [])

    def test_partial_close_is_only_reported(self):
        said = []
        b = Book([row("111", -65, buy=130, sell=195)])
        for _ in range(3):
            self.assertEqual(check("sns", [leg()], b, said=said), [])
        self.assertEqual(len(said), 1)                       # one note, not one per read
        self.assertIn("Nothing is changed", said[0])

    def test_carryforward_closed_on_earlier_day_waits_for_price_then_uses_sheet(self):
        said = []
        legs = [leg("short", "222", "SELL", 195, "CARRYFORWARD"), leg("hedge", "333", "BUY", 195, "CARRYFORWARD")]
        b = Book([])                                          # gone from the position book altogether
        self.assertEqual(check("macd_ha", legs, b, said=said), [])
        self.assertEqual(check("macd_ha", legs, b, said=said), [])
        out = check("macd_ha", legs, b, said=said)            # third read: confirmed, but no price known
        self.assertEqual([f["action"] for f in out], ["hold", "hold"])
        self.assertEqual(len(said), 2)                        # asked once per leg
        self.assertIn("Hand exits", said[0])
        sheet = [["2026-12-08", "MACD HA", "SYM222", "195", "61.5", ""], ["2026-12-08", "", "sym333", "195", "20.25", ""]]
        out = check("macd_ha", legs, b, said=said, reader=lambda: sheet)
        self.assertEqual([(f["action"], f["px"]) for f in out], [("closed", 61.5), ("closed", 20.25)])
        self.assertEqual(len(said), 2)

    def test_carryforward_no_price_after_wait_is_booked_at_last_price(self):
        legs = [leg("short", "222", "SELL", 195, "CARRYFORWARD")]
        b = Book([])
        late = NOON.replace(hour=15, minute=5)
        for _ in range(2):
            check("macd_ha", legs, b, now=late)
        out = check("macd_ha", legs, b, now=late)
        self.assertEqual((out[0]["action"], out[0]["px"]), ("closed", None))
        self.assertIn("last price", out[0]["src"])

    def test_book_is_shared_and_cached(self):
        hc.BOOK_MAX_AGE = 60
        try:
            b = Book([row("111", -195, sell=195)])
            for _ in range(5):
                rows, _ = hc.book(b, "position")
            self.assertEqual(b.calls, ["position"])
        finally:
            hc.BOOK_MAX_AGE = 0

    def test_events_for_dashboard(self):
        hc.note_event("macd_ha", "SYM222", 195, 61.5, "test", now=NOON)
        ev = hc.events(NOON.date())
        self.assertEqual((ev[0]["id"], ev[0]["symbol"], ev[0]["time"]), ("mha", "SYM222", "12:00"))


# ------------------------------------------------------------------ MACD HA (the 8 Dec case)
import macd_ha_bot as M  # noqa: E402
import angelone_broker as ab  # noqa: E402

SENT = []
M.tg = lambda text, loud=None: SENT.append(text)
ab.time.sleep = lambda s: None


class FakeSmart:
    """No position at AngelOne any more (the user closed the spread on 8 Dec); counts orders."""

    def __init__(self):
        self.orders = []

    def getMarketData(self, mode, req):
        return {"status": True, "data": {"fetched": [{"symbolToken": t, "ltp": 50.0} for v in req.values() for t in v]}}

    def placeOrder(self, p):
        self.orders.append(p)
        return "1"

    def position(self):
        return {"status": True, "data": None}

    def tradeBook(self):
        return {"status": True, "data": []}

    def orderBook(self):
        return {"status": True, "data": []}

    def rmsLimit(self):
        return {"status": True, "data": {"net": 5e6}}


def bull_signal():
    t = dt.datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    last = {"t": t, "end": t + dt.timedelta(hours=2), "raw": {"o": 1, "h": 1, "l": 1, "c": 1},
            "ha": {"o": 1, "h": 1, "l": 1, "c": 26000.0}, "macd": 5.0, "signal": 0.0, "cross": "",
            "bull_ref": 25900.0, "bear_ref": 26100.0, "bull": True, "bear": False}
    return {"bars": [last], "last": last, "bull": True, "bear": False, "ready": True}


class MacdTests(unittest.TestCase):
    def setUp(self):
        clean()
        os.makedirs(os.environ["MHA_STATE_DIR"], exist_ok=True)
        SENT.clear()
        M.PAPER, M.MODE = False, "LIVE"
        st = M.new_state()
        st["mode"] = "LIVE"
        st["position"] = {"id": "MHA-20261207-0915-BULL", "mode": "LIVE", "side": "BULL", "opt": "PE",
                          "expiry": "2026-12-29", "lots": 3, "qty": 195, "opened_at": "2026-12-07T09:15:00+05:30",
                          "spot": 25735.5, "short": {"symbol": "NIFTY29DEC2625400PE", "token": "222", "strike": 25400,
                                                     "entry": 190.98, "last": 111.2},
                          "hedge": {"symbol": "NIFTY29DEC2624900PE", "token": "333", "strike": 24900, "entry": 88.18,
                                    "last": 46.35}, "margin": 208276.14, "margin_src": "AngelOne API", "why": "x"}
        M.save_json(M.STATE_FILE, st)
        M.compute_signal = lambda c, n: bull_signal()

    def run_at(self, smart, minute, sheet_rows=()):
        hc._tab_cache.update(at=9e18, rows=list(sheet_rows))          # the 'Hand exits' tab, already read
        b = M.make_broker()
        b.smart = smart
        bot = M.Bot(NOON.replace(hour=10, minute=minute), b, None, master_loader=lambda d: {"options": []},
                    candles_loader=lambda: [])
        return bot, bot.run()

    def test_spread_closed_by_hand_is_booked_and_not_reopened(self):
        smart = FakeSmart()
        for m in (5, 10):
            bot, acts = self.run_at(smart, m)
            self.assertIsNotNone(bot.st["position"])
        bot, acts = self.run_at(smart, 15)                 # confirmed gone, price unknown: hold, ask once
        self.assertIn("waiting (hand close price)", acts)
        self.assertIsNotNone(bot.st["position"])
        self.assertTrue(any("Hand exits" in m for m in SENT))
        rows = [["2026-12-08", "MACD HA", "NIFTY29DEC2625400PE", "195", "160.40", ""],
                ["2026-12-08", "MACD HA", "NIFTY29DEC2624900PE", "195", "70.10", ""]]
        bot, acts = self.run_at(smart, 20, rows)
        self.assertIsNone(bot.st["position"])
        done = bot.st["closed"][-1]
        self.assertEqual((done["short"]["exit"], done["hedge"]["exit"]), (160.4, 70.1))
        self.assertEqual(done["reason"], hc.REASON)
        self.assertEqual(bot.st["hand_block"], "BULL")
        self.assertIn("entry skipped (closed by hand)", acts)  # the BULL signal is still on: no new bull spread
        self.assertEqual(smart.orders, [])                     # not one order in the whole sequence
        self.assertEqual(hc.events(NOON.date())[0]["symbol"], "NIFTY29DEC2625400PE")
        bot, acts = self.run_at(smart, 25, rows)
        self.assertIn("entry skipped (closed by hand)", acts)
        self.assertEqual(smart.orders, [])
        self.assertEqual(M.trade_row(done)[18], "CLOSED")


class MacdParkedTests(unittest.TestCase):
    """17 Dec 2026: a LIVE spread left open when the bot was switched to PAPER is still watched (read-only) and
    booked when the user closes it at AngelOne; no order is ever placed for it."""

    def setUp(self):
        clean()
        shutil = __import__("shutil")
        shutil.rmtree(os.environ["MHA_STATE_DIR"], ignore_errors=True)
        os.makedirs(os.environ["MHA_STATE_DIR"], exist_ok=True)
        SENT.clear()
        M.PAPER, M.MODE = True, "PAPER"
        M.save_json(M.STATE_FILE, M.new_state())
        live = M.new_state()
        live["mode"] = "LIVE"
        live["position"] = {"id": "MHA-20261203-0915-BEAR", "mode": "LIVE", "side": "BEAR", "opt": "CE",
                            "expiry": "2026-12-29", "lots": 3, "qty": 195, "opened_at": "2026-12-03T09:15:00+05:30",
                            "spot": 25577.65, "short": {"symbol": "NIFTY29DEC2626200CE", "token": "444", "strike": 26200,
                                                        "entry": 141.6, "last": 120.0},
                            "hedge": {"symbol": "NIFTY29DEC2626700CE", "token": "555", "strike": 26700, "entry": 50.0,
                                      "last": 31.5}, "margin": 175039.92, "margin_src": "AngelOne API", "why": "x"}
        self.parked = os.path.join(M.STATE_DIR, "macd_ha_state_live.json")
        M.save_json(self.parked, live)
        M.compute_signal = lambda c, n: bull_signal()

    def tearDown(self):
        M.PAPER, M.MODE = False, "LIVE"

    def test_parked_live_spread_booked_without_orders(self):
        smart = FakeSmart()
        rows = [["2026-12-16", "MACD HA", "NIFTY29DEC2626200CE", "195", "120.00", ""],
                ["2026-12-16", "MACD HA", "NIFTY29DEC2626700CE", "195", "31.50", ""]]
        for minute in (5, 10, 15):
            hc._tab_cache.update(at=9e18, rows=list(rows))
            b = M.make_broker()
            b.smart = smart
            bot = M.Bot(NOON.replace(hour=10, minute=minute), b, None, master_loader=lambda d: {"options": []},
                        candles_loader=lambda: [])
            bot.run()
        live = M._read_json(self.parked)
        self.assertIsNone(live["position"])
        done = live["closed"][-1]
        self.assertEqual((done["short"]["exit"], done["hedge"]["exit"]), (120.0, 31.5))
        self.assertTrue(done["reason"].startswith(hc.REASON))
        self.assertEqual(M.trade_row(done)[1], "LIVE")
        self.assertEqual(M.trade_row(done)[18], "CLOSED")
        self.assertEqual(smart.orders, [])
        self.assertTrue(any("booked CLOSED" in m for m in SENT))


# ------------------------------------------------------------------ Lemonn v4 (intraday, exchange stop)
class V4Tests(unittest.TestCase):
    def setUp(self):
        clean()

    def test_v4_books_hand_close_after_cancelling_own_stop(self):
        import lemonn_nifty_sideways_v4_angelone as V4
        V4.tg = lambda m: None
        V4.PAPER_MODE = False

        class Br:
            def __init__(self):
                self.cancelled, self.orders = [], []

            def _call(self, name):
                if name == "position":
                    return {"status": True, "data": [row("111", 0, buy=195, sell=195), row("444", 195, buy=195)]}
                return {"status": True, "data": [{"symboltoken": "111", "exchange": "NFO", "producttype": "INTRADAY",
                                                  "transactiontype": "BUY", "orderid": "77", "fillsize": "195",
                                                  "fillprice": "88.5", "filltime": "11:30:00"}]}

            def cancel_confirm(self, oid, variety):
                self.cancelled.append(oid)
                return {"orderstatus": "cancelled", "filledshares": "0"}

            filled_of = staticmethod(ab.AngelBroker.filled_of)
            status_of = staticmethod(ab.AngelBroker.status_of)
            avg_of = staticmethod(ab.AngelBroker.avg_of)

            def ltp(self, exch, toks):
                return {t: 50.0 for t in toks}

        bot = V4.LemonnV4AngelBot.__new__(V4.LemonnV4AngelBot)
        bot.broker, bot.realized_pnl, bot.today = Br(), 0.0, NOON.date()
        bot.save_state = lambda: None
        old = NOON.timestamp() - 3600
        bot.legs = [V4.Leg("D", "CE", 26000, "NIFTYCE", "111", "SELL", 195, 100.0, sl_order_id="SL1", opened_at=old),
                    V4.Leg("D", "CE", 26500, "NIFTYCEH", "444", "BUY", 195, 20.0, is_hedge=True, opened_at=old)]
        orig = hc.check
        hc_now = lambda *a, **k: orig(*a, **{**k, "now": NOON, "root": ROOT})
        V4.hand_close.check = hc_now
        try:
            self.assertFalse(bot.sync_hand_close())
            self.assertTrue(bot.sync_hand_close())          # second read: short booked, no short left
        finally:
            V4.hand_close.check = orig
        s = bot.legs[0]
        self.assertEqual((s.active, s.exit_px, s.exit_reason), (False, 88.5, "CLOSED_BY_HAND"))
        self.assertEqual(bot.broker.cancelled, ["SL1"])
        self.assertTrue(bot.legs[1].active)                  # the hedge is still the bot's: sold by its normal exit
        self.assertAlmostEqual(bot.realized_pnl, (100.0 - 88.5) * 195)


if __name__ == "__main__":
    unittest.main(verbosity=2)
