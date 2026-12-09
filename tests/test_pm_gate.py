"""Offline test: afternoon "day already green" gate (pm_gate.py, 9 Dec 2026) for Lemonn v3 + Sunshine & Sunset."""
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
import pm_gate


class PmGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        hp.HERE = self.tmp
        os.makedirs(os.path.join(self.tmp, "state"))
        os.makedirs(os.path.join(self.tmp, "sns"))
        os.environ["LEMONN_STATE_DIR"] = os.path.join(self.tmp, "state")
        os.environ["SNS_STATE_DIR"] = os.path.join(self.tmp, "sns")
        os.environ.pop("PM_GATE", None)
        os.environ.pop("PM_GATE_MIN_PNL", None)
        self.day = dt.date(2026, 12, 9)
        self.calls = []

    def tearDown(self):
        for k in ("LEMONN_STATE_DIR", "SNS_STATE_DIR", "PM_GATE", "PM_GATE_MIN_PNL"):
            os.environ.pop(k, None)

    def put(self, rel, obj):
        with open(os.path.join(self.tmp, rel), "w") as f:
            json.dump(obj, f)

    def ltp(self, prices):
        def f(exch, toks):
            self.calls.append((exch, list(toks)))
            return {t: prices[t] for t in toks if t in prices}
        return f

    def live_day(self, v3_realised, adaptive_open_px):
        # Adaptive LIVE: short CE 100 x 195 open; v3 LIVE: morning booked; v4 PAPER (must be ignored for LIVE)
        self.put(f"run_lock_{self.day}_live.json", {"paper": False, "realized": 0.0, "legs": [
            {"token": "1", "symbol": "A", "side": "SELL", "qty": 195, "entry_px": 100.0, "active": True}]})
        self.put("state/lemonn_ao_v3_20261209.json", {"paper": False, "exch": "BFO", "realized_pnl": v3_realised,
                                                      "legs": [{"token": "7", "symbol": "M", "side": "SELL", "qty": 60,
                                                                "entry_px": 200.0, "active": False}]})
        self.put("state/lemonn_ao_v4_20261209.json", {"paper": True, "exch": "NFO", "realized_pnl": 50000.0,
                                                      "legs": [{"token": "8", "symbol": "N", "side": "SELL", "qty": 195,
                                                                "entry_px": 90.0, "active": False}]})
        return self.ltp({"1": adaptive_open_px})

    def test_green_day_skips(self):
        f = self.live_day(v3_realised=3000.0, adaptive_open_px=90.0)        # +3000 + 1950
        skip, why = pm_gate.skip_afternoon(self.day, "LIVE", f)
        self.assertTrue(skip, why)
        self.assertIn("+₹4,950", why)

    def test_red_day_trades(self):
        f = self.live_day(v3_realised=-1000.0, adaptive_open_px=110.0)      # -1000 - 1950
        skip, why = pm_gate.skip_afternoon(self.day, "LIVE", f)
        self.assertFalse(skip, why)
        self.assertIn("-₹2,950", why)

    def test_paper_books_not_counted_for_live(self):
        f = self.live_day(v3_realised=-1000.0, adaptive_open_px=100.0)      # v4 paper +50k ignored
        total, _ = pm_gate.day_pnl(self.day, "LIVE", f)
        self.assertEqual(total, -1000.0)

    def test_sns_counted_from_its_state_dir(self):
        self.put("sns/sns_20261209.json", {"mode": "LIVE", "exch": "BFO", "sessions": {"AM": {"legs": {
            "SCE": {"token": "4", "symbol": "Y", "side": "SELL", "qty": 60, "entry": 300.0, "exit": 100.0}}}}})
        total, text = pm_gate.day_pnl(self.day, "LIVE", self.ltp({}))
        self.assertEqual(total, 12000.0)
        self.assertIn("Sunshine", text)

    def test_unpriced_leg_trades_as_before(self):
        f = self.live_day(v3_realised=9000.0, adaptive_open_px=0)
        skip, why = pm_gate.skip_afternoon(self.day, "LIVE", self.ltp({}))
        self.assertFalse(skip)
        self.assertIn("unknown", why)

    def test_switch_off_and_threshold(self):
        f = self.live_day(v3_realised=3000.0, adaptive_open_px=100.0)       # +3000
        os.environ["PM_GATE"] = "0"
        self.assertFalse(pm_gate.skip_afternoon(self.day, "LIVE", f)[0])
        os.environ["PM_GATE"] = "1"
        os.environ["PM_GATE_MIN_PNL"] = "5000"
        self.assertFalse(pm_gate.skip_afternoon(self.day, "LIVE", f)[0])
        os.environ["PM_GATE_MIN_PNL"] = "2000"
        self.assertTrue(pm_gate.skip_afternoon(self.day, "LIVE", f)[0])

    def test_ltp_error_is_safe(self):
        self.live_day(v3_realised=9000.0, adaptive_open_px=90.0)
        def boom(exch, toks):
            raise RuntimeError("rate limit")
        skip, why = pm_gate.skip_afternoon(self.day, "LIVE", boom)
        self.assertFalse(skip)


if __name__ == "__main__":
    unittest.main(verbosity=2)
