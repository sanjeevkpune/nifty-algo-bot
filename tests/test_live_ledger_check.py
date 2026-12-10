"""Offline test of live_ledger_check.py: lost live trades are found in the bots' own tabs and added to 'Live P&L'
once; rows already there (by ref, or the old per-leg Lemonn v3 rows) are not added again; paper trades never.
The fixtures copy the V2 sheet as it was on 9 Dec 2026 (Sunshine & Sunset SENSEX AM / PM missing)."""
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import json
import os
import tempfile
import unittest

import live_ledger as L  # noqa: E402
import live_ledger_check as C  # noqa: E402

LEDGER = [["Date", "Time (IST)", "Bot", "Broker", "Trade", "Qty", "Gross P&L", "Charges", "Net P&L", "Exit reason", "Ref",
           "Logged at"],
          ["2026-12-09", "10:27:32", "Lemonn v3 dual session", "AngelOne", "SENSEX MORNING_OTM2 SELL SENSEX26D1084700PE",
           "60", "-8845.2", "91.54", "-8936.74", "50%_SL_HIT", "ao_v3-2026-12-09-MORNING_OTM2-SELL-SENSEX26D1084700PE", ""],
          ["2026-12-09", "10:41:58", "Adaptive Strangle", "AngelOne", "NIFTY strangle NIFTY22DEC2626750CE / NIFTY22DEC2625350PE",
           "195", "290.55", "219.46", "71.09", "Data feed lost 65s - forced exit",
           "adaptive-2026-12-09-NIFTY22DEC2626750CE-NIFTY22DEC2625350PE", ""],
          ["2026-12-07", "9:15:19", "MACD HA credit spread", "AngelOne",
           "NIFTY BEAR spread NIFTY29DEC2626400CE / NIFTY29DEC2626900CE", "130", "1647.1", "163.12", "1483.98",
           "REVERSE: bull confirmed", "macd_ha-2026-12-03T09:15:01+05:30-NIFTY29DEC2626400CE", ""]]
ADAPTIVE = [["Date", "Timestamp", "Strategy_Version", "Session_Status", "Initial_CE_Symbol", "Initial_PE_Symbol",
             "Active_Qty", "Exit_Reason", "Gross_PnL", "Charges", "Net_PnL"],
            ["2026-12-09", "09:45:52", "V4.4_ZERO_TOUCH LIVE", "ENTERED", "NIFTY22DEC2626750CE", "NIFTY22DEC2625350PE",
             "195", "OPEN", "0", "0", "0"],
            ["2026-12-09", "10:41:57", "V4.4_ZERO_TOUCH LIVE", "TRADED", "NIFTY22DEC2626750CE", "NIFTY22DEC2625350PE",
             "195", "Data feed lost 65s - forced exit", "290.55", "219.46", "71.09"]]
V3 = [["Date", "Index", "Session", "Leg", "Side", "Symbol", "Qty", "Entry", "Exit", "Reason", "Leg_PnL", "Paper"],
      ["2026-12-09", "SENSEX", "MORNING_OTM2", "PE hedge", "BUY", "SENSEX26D1081800PE", "60", "4.9", "4.4",
       "PE_SHORT_STOPPED", "-30", "FALSE"],
      ["2026-12-09", "SENSEX", "MORNING_OTM2", "PE", "SELL", "SENSEX26D1084700PE", "60", "294.83", "442.25", "50%_SL_HIT",
       "-8845.2", "FALSE"],
      ["2026-12-09", "SENSEX", "AFTERNOON_ATM", "CE", "SELL", "SENSEX26D1084400CE", "60", "296.88", "299.25", "UNWIND",
       "-142.2", "FALSE"],
      ["2026-12-09", "NIFTY", "AFTERNOON_ATM", "CE", "SELL", "NIFTY-x", "325", "10", "5", "TIME_EXIT", "1625", "TRUE"]]
SNS = [["Entry id", "Date", "Index", "Session", "Status", "Qty", "Short CE", "CE exit reason", "Short PE",
        "PE exit reason", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Exit time", "Mode"],
       ["2026-12-08 NIFTY PM", "2026-12-08", "NIFTY", "PM", "CLOSED", "195", "NIFTY08DEC2625950CE", "SL 50%",
        "NIFTY08DEC2625950PE", "SL 50%", "-6834.75", "215.76", "-7050.51", "15:20:06", "LIVE"],
       ["2026-12-09 SENSEX AM", "2026-12-09", "SENSEX", "AM", "CLOSED", "60", "SENSEX26D1084700CE", "TIME EXIT",
        "SENSEX26D1084700PE", "TIME EXIT", "1903.2", "296.97", "1606.23", "10:30:26", "LIVE"],
       ["2026-12-09 SENSEX PM", "2026-12-09", "SENSEX", "PM", "CLOSED", "60", "SENSEX26D1084300CE", "SL 50%",
        "SENSEX26D1084300PE", "TIME EXIT", "-7317", "284.78", "-7601.78", "15:20:13", "LIVE"],
       ["2026-12-02 SENSEX AM", "2026-12-02", "SENSEX", "AM", "CLOSED", "100", "a", "TIME EXIT", "b", "TIME EXIT",
        "2200", "382.7", "1817.3", "10:30:05", "PAPER"]]
MACD = [["Trade id", "Mode", "Side", "Qty", "Short", "Hedge", "Status", "Closed", "Exit reason", "Gross P&L ₹",
         "Charges ₹"],
        ["MHA-20261203-0915-BEAR", "LIVE", "BEAR", "130", "NIFTY29DEC2626400CE", "NIFTY29DEC2626900CE", "CLOSED",
         "2026-12-07 09:15", "REVERSE: bull confirmed", "1647.1", "163.12"],
        ["MHA-20261207-0915-BULL", "LIVE", "BULL", "195", "NIFTY29DEC2625400PE", "NIFTY29DEC2624900PE", "OPEN", "", "",
         "7400.25", "126.14"]]
SAHI = [["Trade id", "Mode", "Index", "Side", "Symbol", "Qty", "Status", "Exit (IST)", "Exit reason", "Gross P&L ₹",
         "Charges ₹"],
        ["SB-20261208-NIFTY-CE", "LIVE", "NIFTY", "CE", "NIFTY15DEC2626250CE", "65", "CLOSED", "2026-12-09 10:12",
         "TRAIL 15%", "-4176.25", "64.05"],
        ["SB-20261209-NIFTY-PE", "PAPER", "NIFTY", "PE", "NIFTY15DEC2625750PE", "65", "CLOSED", "2026-12-09 10:30",
         "SL", "-1768", "62.14"]]


class WS:
    def __init__(self, title, values):
        self.title, self.values = title, values

    def append_rows(self, rows, **kw):
        self.values.extend(list(r) for r in rows)


class Book:
    def __init__(self, tabs):
        self.tabs = {t: WS(t, [list(r) for r in v]) for t, v in tabs.items()}

    def worksheets(self):
        return list(self.tabs.values())

    def worksheet(self, title):
        return self.tabs[title]

    def values_batch_get(self, ranges):
        out = []
        for r in ranges:
            title = r.split("!")[0].strip("'")
            out.append({"values": self.tabs[title].values})
        return {"valueRanges": out}


def book():
    return Book({"Live P&L": LEDGER, "Sheet1": ADAPTIVE, "AO_Dual_v3": V3, "SnS_Paper_Trades": SNS,
                 "MACD_HA_Trades": MACD, "SAHI_BTST_Trades": SAHI})


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        L.STATE_DIR = self.tmp
        L.OUTBOX = os.path.join(self.tmp, "outbox.jsonl")
        L.SENT = os.path.join(self.tmp, "sent.json")
        os.environ.pop("LIVE_LEDGER_OFF", None)
        self.said = []

    def tearDown(self):
        os.environ["LIVE_LEDGER_OFF"] = "1"

    def run_check(self, sh, days=("2026-12-09",), dry=False):
        return C.run(list(days), dry, sh=sh, say=self.said.append)

    def test_finds_the_lost_sns_rows_and_the_sahi_exit(self):
        sh = book()
        rows = self.run_check(sh)
        refs = [r[10] for r in rows]
        self.assertEqual(refs, ["ao_v3-2026-12-09-AFTERNOON_ATM", "sns-2026-12-09-SENSEX-AM",
                                "sns-2026-12-09-SENSEX-PM", "sahi_btst-SB-20261208-NIFTY-CE"])
        am = rows[1]
        self.assertEqual(am[:3], ["2026-12-09", "10:30:26", "Sunshine & Sunset"])
        self.assertEqual((am[6], am[7], am[8]), (1903.2, 296.97, 1606.23))
        self.assertTrue(am[11].startswith("added by day-end check"))
        self.assertEqual(len(sh.tabs["Live P&L"].values), len(LEDGER) + 4)
        self.assertEqual(len(self.said), 1)
        self.assertIn("Sunshine & Sunset", self.said[0])
        with open(L.SENT) as f:
            self.assertIn("sns-2026-12-09-SENSEX-PM", json.load(f))

    def test_second_run_adds_nothing(self):
        sh = book()
        self.run_check(sh)
        self.assertEqual(self.run_check(sh), [])
        self.assertEqual(len(self.said), 1)

    def test_old_per_leg_v3_rows_count_as_there_and_paper_never_added(self):
        rows = self.run_check(book())
        texts = " | ".join(r[4] for r in rows)
        self.assertNotIn("MORNING_OTM2", texts)        # its leg rows are already in Live P&L
        self.assertNotIn("NIFTY-x", texts)              # paper v3 leg
        self.assertNotIn("NIFTY15DEC2625750PE", texts)  # paper SAHI
        self.assertNotIn("Adaptive", " ".join(r[2] for r in rows))

    def test_macd_ref_made_differently_still_matched_by_symbol(self):
        self.assertEqual(self.run_check(book(), days=("2026-12-07",)), [])

    def test_dry_run_writes_nothing(self):
        sh = book()
        rows = self.run_check(sh, dry=True)
        self.assertEqual(len(rows), 4)
        self.assertEqual(len(sh.tabs["Live P&L"].values), len(LEDGER))
        self.assertEqual(self.said, [])

    def test_off_switch(self):
        os.environ["LIVE_LEDGER_OFF"] = "1"
        self.assertEqual(self.run_check(book()), [])


class RaceTest(unittest.TestCase):
    """record() appends under the same lock flush() holds while sending, so a row queued meanwhile survives."""

    def test_row_added_while_sending_is_kept(self):
        import types
        tmp = tempfile.mkdtemp()
        L.STATE_DIR, L.OUTBOX, L.SENT = tmp, os.path.join(tmp, "o.jsonl"), os.path.join(tmp, "s.json")
        os.environ.pop("LIVE_LEDGER_OFF", None)
        os.environ["GSHEET_ID_V2"] = "sheet"
        sent_rows = []
        import fcntl
        import threading

        def append_rows(rows, **kw):
            # another bot records while this flush is sending: with the lock it must wait, not be wiped
            t = threading.Thread(target=lambda: L.record("Other", "late trade", 1, 10, 1, ref="late"))
            t.start()
            t.join(0.5)
            self.assertTrue(t.is_alive(), "record() should wait for the sending flush")
            sent_rows.extend(rows)
            append_rows.t = t

        ws = types.SimpleNamespace(append_rows=append_rows)
        book_ = types.SimpleNamespace(worksheet=lambda t: ws)
        fake = types.ModuleType("gspread")
        fake.service_account = lambda filename=None: types.SimpleNamespace(open_by_key=lambda k: book_)
        old = sys.modules.get("gspread")
        sys.modules["gspread"] = fake
        try:
            with open(L.OUTBOX, "w") as f:
                f.write(json.dumps({"ref": "first", "row": ["d"] * 10 + ["first", ""]}) + "\n")
            L.flush()
            append_rows.t.join(5)
            refs = [r[10] for r in sent_rows]
            self.assertIn("first", refs)
            self.assertIn("late", refs)                 # the late row was sent by its own flush afterwards
            _ = fcntl
        finally:
            if old is not None:
                sys.modules["gspread"] = old
            else:
                sys.modules.pop("gspread", None)
            os.environ["LIVE_LEDGER_OFF"] = "1"


import sys  # noqa: E402

if __name__ == "__main__":
    unittest.main()
