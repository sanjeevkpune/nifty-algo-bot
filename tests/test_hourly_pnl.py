"""Offline test: hourly consolidated P&L reads every bot's state file and prices the open legs."""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import datetime as dt
import json
import os
import tempfile
import unittest

import hourly_pnl as hp


class HourlyPnlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        hp.HERE = self.tmp
        os.makedirs(os.path.join(self.tmp, "state"))
        os.makedirs(os.path.join(self.tmp, "sunshine_sunset", "state"))
        os.environ["LEMONN_STATE_DIR"] = os.path.join(self.tmp, "state")
        self.day = dt.date(2026, 12, 3)

    def tearDown(self):
        os.environ.pop("LEMONN_STATE_DIR", None)

    def put(self, rel, obj):
        with open(os.path.join(self.tmp, rel), "w") as f:
            json.dump(obj, f)

    def test_all_bots_one_message(self):
        self.put(f"run_lock_{self.day}_live.json", {"status": "active", "paper": False, "realized": -500.0, "legs": [
            {"token": "1", "symbol": "NIFTY24000CE", "side": "SELL", "qty": 260, "entry_px": 100.0, "active": True},
            {"token": "2", "symbol": "NIFTY23500PE", "side": "SELL", "qty": 260, "entry_px": 90.0, "active": False}]})
        self.put("state/lemonn_ao_v4_20261203.json", {"paper": True, "exch": "NFO", "realized_pnl": 0, "legs": [
            {"token": "3", "symbol": "X", "side": "SELL", "qty": 325, "entry_px": 50.0, "active": True}]})
        self.put("sunshine_sunset/state/sns_20261203.json", {"mode": "PAPER", "exch": "BFO", "sessions": {"S1": {"legs": {
            "SCE": {"token": "4", "symbol": "Y", "side": "SELL", "qty": 100, "entry": 200.0, "exit": 150.0},
            "HCE": {"token": "5", "symbol": "Z", "side": "BUY", "qty": 100, "entry": 10.0, "exit": None, "last": 8.0}}}}})
        self.put("state/macd_v2_20261203.json", {"paper": True, "realized_pnl": 0, "unrealized_pnl": 1234.0,
                                                  "legs": [{"symbol": "M", "qty": 65, "side": "SELL", "entry_price": 40}]})
        bks = hp.books(self.day)
        self.assertEqual(len(bks), 4)
        msg = hp.build_message(dt.datetime(2026, 12, 3, 11, 15), bks, {"1": 80.0, "3": 60.0})
        self.assertIn("Adaptive Strangle [LIVE]: +₹4,700", msg)        # -500 + (100-80)*260
        self.assertIn("Lemonn v4 Sideways [PAPER]: -₹3,305", msg)      # (50-60)*325, less the entry order's charges
        self.assertIn("Sunshine & Sunset [PAPER]: +₹4,800", msg)       # 5000 booked - 200 open (hedge at 'last')
        self.assertIn("MACD Heikin-Ashi v2 [PAPER]: +₹1,234", msg)
        self.assertIn("LIVE +₹4,700 | PAPER +₹2,729", msg)

    def test_nothing_today_is_quiet(self):
        self.assertEqual(hp.books(self.day), [])

    def test_missing_price_is_flagged(self):
        self.put("state/lemonn_ao_v3_20261203.json", {"paper": True, "exch": "BFO", "realized_pnl": 100, "legs": [
            {"token": "9", "symbol": "Q", "side": "SELL", "qty": 20, "entry_px": 50.0, "active": True}]})
        msg = hp.build_message(dt.datetime(2026, 12, 3, 11, 15), hp.books(self.day), {})
        self.assertIn("no price for 1 leg", msg)


if __name__ == "__main__":
    unittest.main()
