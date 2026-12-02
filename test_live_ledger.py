"""Offline test: the Live P&L ledger sends each live trade once, keeps it when the sheet is down, and retries."""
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

    def test_option_charges(self):
        ch = L.option_charges("SELL", 325, 100.0, 50.0)
        # two orders: brokerage 40 + GST, STT on the 32,500 sell, stamp on the 16,250 buy, exchange on both
        self.assertAlmostEqual(ch, 40 * 1.18 + 32500 * 0.0015 + 16250 * 0.00003 + 48750 * 0.0003503 * 1.18
                               + 48750 * 0.000001 * 1.18, places=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
