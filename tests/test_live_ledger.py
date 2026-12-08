"""Offline test: the Live P&L ledger sends each live trade once, keeps it when the sheet is down, and retries."""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import json
import os
import sys
import tempfile
import types
import unittest

FAIL = {"on": False}
SHEET = {"tabs": {}}


class FakeWS:
    def __init__(self, title):
        self.title, self.rows = title, []

    def append_row(self, row, **kw):
        self.rows.append(list(row))

    def append_rows(self, rows, **kw):
        if FAIL["on"]:
            raise RuntimeError("sheets down")
        self.rows.extend(list(r) for r in rows)


class FakeBook:
    def worksheet(self, title):
        if title not in SHEET["tabs"]:
            raise KeyError(title)
        return SHEET["tabs"][title]

    def add_worksheet(self, title, rows, cols):
        SHEET["tabs"][title] = FakeWS(title)
        return SHEET["tabs"][title]


fake = types.ModuleType("gspread")
fake.service_account = lambda filename=None: types.SimpleNamespace(open_by_key=lambda k: FakeBook())
sys.modules["gspread"] = fake

import live_ledger as L  # noqa: E402


class LiveLedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        L.STATE_DIR = self.tmp
        L.OUTBOX = os.path.join(self.tmp, "outbox.jsonl")
        L.SENT = os.path.join(self.tmp, "sent.json")
        os.environ["GSHEET_ID_V2"] = "sheet"
        os.environ.pop("LIVE_LEDGER_OFF", None)          # the test runner sets it; these tests use a fake gspread
        os.environ.pop("LIVE_LEDGER_SHEET_ID", None)
        SHEET["tabs"].clear()
        FAIL["on"] = False

    def rows(self):
        return SHEET["tabs"][L.TAB].rows

    def test_record_once_with_header_and_net(self):
        L.record("Adaptive Strangle", "NIFTY strangle", 260, 5000, 412.5, "TIME_EXIT", ref="a-1")
        L.record("Adaptive Strangle", "NIFTY strangle", 260, 5000, 412.5, "TIME_EXIT", ref="a-1")   # retry: no dup
        self.assertEqual(self.rows()[0], L.HEADERS)
        self.assertEqual(len(self.rows()), 2)
        r = self.rows()[1]
        self.assertEqual(r[2:10], ["Adaptive Strangle", "AngelOne", "NIFTY strangle", 260, 5000.0, 412.5, 4587.5,
                                   "TIME_EXIT"])
        self.assertFalse(os.path.exists(L.OUTBOX))

    def test_sheet_down_keeps_row_and_retries(self):
        L.record("Lemonn v4 straddle", "NIFTY straddle 26000", 325, -1000, 120, "SL", ref="v4-1")   # creates tab
        FAIL["on"] = True
        L.record("Lemonn v4 straddle", "NIFTY straddle 26050", 325, 2000, 120, "TIME", ref="v4-2")
        self.assertTrue(os.path.exists(L.OUTBOX))
        self.assertEqual(len(self.rows()), 2)
        FAIL["on"] = False
        self.assertTrue(L.flush())
        self.assertEqual([r[10] for r in self.rows()[1:]], ["v4-1", "v4-2"])
        self.assertEqual(json.load(open(L.SENT)), ["v4-1", "v4-2"])

    def test_never_raises_without_sheet_id(self):
        os.environ.pop("GSHEET_ID_V2")
        L.CONFIG_FILE = os.path.join(self.tmp, "none.env")
        L.record("MACD HA credit spread", "x", 75, 100, 10, ref="m-1")
        self.assertTrue(os.path.exists(L.OUTBOX))

    def test_empty_env_does_not_fall_back_to_config_file(self):
        """Tests blank GSHEET_ID_V2; the real id in /etc/trade-config/config.env must NOT be used then."""
        cfg = os.path.join(self.tmp, "config.env")
        with open(cfg, "w") as f:
            f.write("GSHEET_ID_V2=REAL-SHEET\n")
        L.CONFIG_FILE = cfg
        os.environ["GSHEET_ID_V2"] = ""
        self.assertIsNone(L._sheet_id())
        os.environ.pop("GSHEET_ID_V2")
        self.assertEqual(L._sheet_id(), "REAL-SHEET")     # a missing key still uses the file (the bots need this)

    def test_off_switch_records_nothing(self):
        os.environ["LIVE_LEDGER_OFF"] = "1"
        try:
            L.record("Lemonn v4 straddle", "x", 325, 100, 10, ref="off-1")
            self.assertFalse(os.path.exists(L.OUTBOX))
            self.assertNotIn(L.TAB, SHEET["tabs"])
        finally:
            os.environ.pop("LIVE_LEDGER_OFF")

    def test_purge_drops_only_paper_bots_rows(self):
        os.environ.update(PAPER_MODE="False", AO_V4_PAPER_MODE="1", SNS_PAPER_MODE="1")
        try:
            FAIL["on"] = True                                         # keep everything queued
            L.record("Adaptive Strangle", "x", 260, 100, 10, ref="adaptive-2026-12-03-A-B")
            L.record("Lemonn v4 straddle", "x", 325, 100, 10, ref="ao_v4-2026-12-01")
            L.record("Sunshine & Sunset", "x", 325, 100, 10, ref="sns-2026-12-15-NIFTY-AM")
            L.record("Someone new", "x", 1, 1, 0, ref="new-1")
            with open(L.SENT, "w") as f:
                json.dump(["adaptive-old", "ao_v3-2026-12-01-x", "sns-2026-12-01-NIFTY-PM"], f)
            os.environ["AO_V3_PAPER_MODE"] = "1"
            self.assertEqual(L.purge_paper_rows(), (2, 2))
            left = [json.loads(l)["ref"] for l in open(L.OUTBOX)]
            self.assertEqual(left, ["adaptive-2026-12-03-A-B", "new-1"])
            self.assertEqual(json.load(open(L.SENT)), ["adaptive-old"])
        finally:
            for k in ("PAPER_MODE", "AO_V4_PAPER_MODE", "SNS_PAPER_MODE", "AO_V3_PAPER_MODE"):
                os.environ.pop(k, None)

    def test_option_charges(self):
        ch = L.option_charges("SELL", 325, 100.0, 50.0)
        # two orders: brokerage 40 + GST, STT on the 32,500 sell, stamp on the 16,250 buy, exchange on both
        self.assertAlmostEqual(ch, 40 * 1.18 + 32500 * 0.0015 + 16250 * 0.00003 + 48750 * 0.0003503 * 1.18
                               + 48750 * 0.000001 * 1.18, places=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
