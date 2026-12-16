#!/usr/bin/env python3
"""Offline tests for fill_log.py (price at order time, through ao_session.SharedSmart) and fill_report.py
(slippage against the order book). No network, no sheet.  Run:  python3 tests/test_fill_log.py"""
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import os
import tempfile
import time
import unittest

TMP = tempfile.mkdtemp(prefix="fill_log_")
os.environ.update(FILL_LOG="1", FILL_LOG_DIR=os.path.join(TMP, "fills"), FILL_LOG_MAX_AGE_SECS="10",
                  AO_SHARED_SESSION="0", LIVE_LEDGER_OFF="1", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="",
                  GSHEET_ID_V2="", AO_SESSION_FILE=os.path.join(TMP, "ao_session.json"))
import ao_session  # noqa: E402
import fill_log  # noqa: E402
import fill_report  # noqa: E402

ao_session.quote_meter = lambda *a, **k: (0, 0)


class FakeSmart:
    access_token = "jwt"

    def __init__(self):
        self.px, self.ltp_calls, self.n = {"111": 100.0, "222": 50.0}, 0, 0

    def getMarketData(self, mode, req):
        out = []
        for exch, toks in req.items():
            for tk in toks:
                q = {"exchange": exch, "symbolToken": tk, "ltp": self.px[tk]}
                if mode == "FULL":
                    q["depth"] = {"buy": [{"price": self.px[tk] - 0.5}], "sell": [{"price": self.px[tk] + 0.5}]}
                out.append(q)
        return {"status": True, "data": {"fetched": out}}

    def ltpData(self, exch, sym, tok):
        self.ltp_calls += 1
        return {"status": True, "data": {"exchange": exch, "tradingsymbol": sym, "symboltoken": tok,
                                         "ltp": self.px[tok]}}

    def placeOrder(self, p):
        self.n += 1
        return f"OID{self.n}"

    def modifyOrder(self, p):
        return {"status": True, "data": {"orderid": p["orderid"]}}

    def cancelOrder(self, oid, variety):
        return {"status": True}

    def rmsLimit(self):
        return {"status": True}


def order(tok, side, price="0", variety="NORMAL", trig=None):
    p = {"variety": variety, "tradingsymbol": f"SYM{tok}", "symboltoken": tok, "transactiontype": side,
         "exchange": "NFO", "ordertype": "LIMIT", "producttype": "INTRADAY", "duration": "DAY", "price": price,
         "quantity": "65"}
    if trig:
        p.update(triggerprice=trig, ordertype="STOPLOSS_LIMIT")
    return p


class FillLogTests(unittest.TestCase):
    def setUp(self):
        fill_log.PRICES.clear()
        self.day = fill_log.now_ist().date().isoformat()
        path = os.path.join(os.environ["FILL_LOG_DIR"], f"{self.day}.jsonl")
        if os.path.exists(path):
            os.remove(path)

    def test_order_logs_price_seen_just_before(self):
        fs = FakeSmart()
        sm = ao_session.SharedSmart(fs, "lemonn", log=lambda m: None, shared=False)
        sm.getMarketData("FULL", {"NFO": ["111"]})
        oid = sm.placeOrder(order("111", "SELL", "99.00"))
        self.assertEqual(oid, "OID1")
        self.assertEqual(fs.ltp_calls, 0)                       # fresh price remembered: no extra call
        rec = fill_log.read_day(self.day)[-1]
        self.assertEqual((rec["bot"], rec["side"], rec["ltp"], rec["bid"], rec["ask"], rec["order_id"]),
                         ("lemonn", "SELL", 100.0, 99.5, 100.5, "OID1"))
        self.assertEqual(rec["qty"], 65)
        self.assertLess(rec["ltp_age_s"], 5)

    def test_stale_or_missing_price_is_read_once(self):
        fs = FakeSmart()
        sm = ao_session.SharedSmart(fs, "sahi_btst", log=lambda m: None, shared=False)
        sm.placeOrder(order("222", "BUY", "51.00"))
        self.assertEqual(fs.ltp_calls, 1)
        fill_log.PRICES["222"]["at"] = time.time() - 60
        fs.px["222"] = 52.0
        sm.placeOrder(order("222", "BUY", "53.00"))
        self.assertEqual(fs.ltp_calls, 2)
        self.assertEqual(fill_log.read_day(self.day)[-1]["ltp"], 52.0)

    def test_off_switch_and_cancel_not_logged(self):
        fs = FakeSmart()
        sm = ao_session.SharedSmart(fs, "x", log=lambda m: None, shared=False)
        sm.cancelOrder("OID9", "NORMAL")
        self.assertEqual(fill_log.read_day(self.day), [])
        os.environ["FILL_LOG"] = "0"
        try:
            sm.placeOrder(order("111", "BUY"))
        finally:
            os.environ["FILL_LOG"] = "1"
        self.assertEqual(fill_log.read_day(self.day), [])

    def test_logging_error_never_stops_the_order(self):
        fs = FakeSmart()
        sm = ao_session.SharedSmart(fs, "x", log=lambda m: None, shared=False)
        old = fill_log.write
        fill_log.write = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        try:
            self.assertEqual(sm.placeOrder(order("111", "BUY")), "OID1")
        finally:
            fill_log.write = old

    def test_report_slippage_signs_sl_and_modify(self):
        fs = FakeSmart()
        sm = ao_session.SharedSmart(fs, "v4", log=lambda m: None, shared=False)
        sm.getMarketData("LTP", {"NFO": ["111", "222"]})
        sm.placeOrder(order("111", "SELL", "98.00"))                      # OID1: sold at 99.4 vs 100 -> cost 0.6
        sm.placeOrder(order("222", "BUY", "51.00"))                       # OID2: bought at 50.1 vs 50 -> cost 0.1
        sm.placeOrder(order("111", "BUY", "155.00", "STOPLOSS", "150.00"))  # OID3: SL buy
        sm.modifyOrder({"variety": "STOPLOSS", "orderid": "OID3", "price": "125.00", "triggerprice": "120.00",
                        "symboltoken": "111", "exchange": "NFO", "tradingsymbol": "SYM111", "quantity": "65",
                        "transactiontype": "BUY"})
        book = [{"orderid": "OID1", "orderstatus": "complete", "filledshares": "65", "averageprice": "99.4"},
                {"orderid": "OID2", "orderstatus": "complete", "filledshares": "65", "averageprice": "50.1"},
                {"orderid": "OID3", "orderstatus": "complete", "filledshares": "65", "averageprice": "121.0"}]
        rows = fill_report.build_rows(fill_log.read_day(self.day), book)
        self.assertEqual(len(rows), 3)
        r1, r2, r3 = rows
        self.assertEqual((r1[17], r1[18], r1[19]), (0.6, 0.6, 39.0))
        self.assertEqual((r2[17], r2[19]), (0.1, 6.5))
        self.assertEqual(r3[8], 120.0)                                    # trigger after the modify
        self.assertEqual(r3[20], 1.0)                                     # filled 1 above the trigger
        self.assertIn("modified 1x", r3[21])
        s = fill_report.summary(rows)
        self.assertEqual(s["v4"][0], 3)
        said = []
        fill_report.run(self.day, book=book, sh=None, say=said.append)
        self.assertTrue(said and "v4: 3 fills" in said[0])


if __name__ == "__main__":
    unittest.main(verbosity=1)
