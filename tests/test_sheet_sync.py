#!/usr/bin/env python3
"""Offline tests for sheet_sync.py and the "rows as they happen" changes (17 Dec 2026).

    python3 tests/test_sheet_sync.py        (exit code 0 = all passed)

No Google, no AngelOne, no orders, no Telegram. Fake sheets only. Covers:
  * a row Google refuses (429) is kept on disk and resent; a newer version of the row replaces the older one;
  * a sheet that could not be opened at start is opened again later;
  * upsert_keyed: rows found by key columns are updated in place (other columns kept), new rows appended;
  * Lemonn v4 writes its day row and leg rows at entry and updates them at exit (not only at day end), and
    writes a row on an event day;
  * Lemonn v3 writes open legs at once and updates the same rows when they close;
  * hand_close: other bots count LIVE positions a bot parked when it switched to paper, and the ORB spread;
    a parked leg with no known price is never booked at a stale last price.
"""
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

TMP = tempfile.mkdtemp(prefix="sheet_sync_test_")
os.environ.update(LIVE_LEDGER_OFF="1", HAND_CLOSE_STATE_DIR=os.path.join(TMP, "hc"), GSHEET_ID_V2="",
                  LIVE_LEDGER_SHEET_ID="", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="",
                  LEMONN_STATE_DIR=os.path.join(TMP, "lemonn"), AO_SHARED_SESSION="0")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import sheet_sync  # noqa: E402
import hand_close as hc  # noqa: E402


class APIError(Exception):
    code = 429


class FakeUpsertSheet:
    def __init__(self, fail=0):
        self.fail, self.rows = fail, {}

    def upsert(self, tab, head, row):
        if self.fail:
            self.fail -= 1
            raise APIError("429 Quota exceeded")
        self.rows[(tab, row[0])] = list(row)


class FakeWS:
    """Enough of a gspread Worksheet for upsert_keyed."""

    def __init__(self, values=None):
        self.values = [list(r) for r in (values or [])]
        self.col_count = max([len(r) for r in self.values] + [26])
        self.calls = []

    def get_all_values(self):
        return [list(r) for r in self.values]

    def append_row(self, row, **kw):
        self.values.append(list(row))

    def append_rows(self, rows, **kw):
        self.calls.append(("append", len(rows)))
        self.values.extend(list(r) for r in rows)

    def add_cols(self, n):
        self.col_count += n

    def update(self, range_name, values, **kw):
        col = ord(range_name[0]) - 65
        self.values[0] = self.values[0] + [""] * (col - len(self.values[0])) + list(values[0])

    def batch_update(self, data, **kw):
        self.calls.append(("update", len(data)))
        for d in data:
            n = int(d["range"].split(":")[0][1:])
            self.values[n - 1] = list(d["values"][0])

    def row_values(self, n):
        return list(self.values[n - 1]) if len(self.values) >= n else []


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(TMP, "q", "sheet_pending.json")
        shutil.rmtree(os.path.dirname(self.path), ignore_errors=True)

    def test_refused_row_is_kept_on_disk_and_resent(self):
        sh = FakeUpsertSheet(fail=1)
        q = sheet_sync.SheetQueue(self.path, get=lambda: sh, log=lambda m: None, every=0)
        self.assertFalse(q.write("T", ["Id", "Status"], ["A", "OPEN"]))
        self.assertTrue(os.path.exists(self.path))                     # survives a restart / the next cron run
        q2 = sheet_sync.SheetQueue(self.path, get=lambda: sh, log=lambda m: None, every=0)
        self.assertEqual(len(q2), 1)
        self.assertTrue(q2.retry())
        self.assertEqual(sh.rows[("T", "A")], ["A", "OPEN"])
        self.assertFalse(os.path.exists(self.path))

    def test_newer_version_of_a_row_replaces_the_waiting_one(self):
        sh = FakeUpsertSheet(fail=2)
        q = sheet_sync.SheetQueue(self.path, get=lambda: sh, log=lambda m: None, every=3600)
        q.write("T", ["Id", "Status"], ["A", "OPEN"])
        q.write("T", ["Id", "Status"], ["A", "CLOSED"])
        self.assertEqual(len(q), 1)
        self.assertFalse(q.retry())                                    # paced: not before `every` seconds
        q.next_try = 0
        self.assertTrue(q.retry())
        self.assertEqual(sh.rows[("T", "A")], ["A", "CLOSED"])

    def test_sheet_not_open_at_start_is_opened_later(self):
        holder = {"sheet": None}
        target = FakeUpsertSheet()
        opens = []

        def reopen():
            opens.append(1)
            return None if len(opens) == 1 else target
        q = sheet_sync.SheetQueue(self.path, get=lambda: holder["sheet"], reopen=reopen,
                                  set_sheet=lambda s: holder.update(sheet=s), log=lambda m: None, every=0)
        self.assertFalse(q.write("T", ["Id"], ["B"]))
        self.assertTrue(q.retry())
        self.assertIs(holder["sheet"], target)
        self.assertIn(("T", "B"), target.rows)

    def test_no_sheet_configured_queues_nothing(self):
        q = sheet_sync.SheetQueue(self.path, get=lambda: None, log=lambda m: None)
        self.assertFalse(q.write("T", ["Id"], ["C"]))
        self.assertEqual(len(q), 0)
        self.assertFalse(os.path.exists(self.path))


class KeyedTests(unittest.TestCase):
    def test_update_in_place_keeps_other_columns_and_appends_new(self):
        ws = FakeWS([["Date", "Session", "Symbol", "Exit", "Source"],
                     ["2026-12-16", "AM", "X", "", "AngelOne"]])
        sheet_sync.upsert_keyed(ws, ["Date", "Session", "Symbol", "Exit"], ["Date", "Session", "Symbol"],
                                [["2026-12-16", "AM", "X", "12.5"], ["2026-12-16", "PM", "Y", ""]])
        self.assertEqual(ws.values[1], ["2026-12-16", "AM", "X", "12.5", "AngelOne"])
        self.assertEqual(ws.values[2][:3], ["2026-12-16", "PM", "Y"])
        self.assertEqual(len(ws.values), 3)

    def test_missing_header_columns_are_added(self):
        ws = FakeWS([["Date", "A"], ["d1", "1"]])
        sheet_sync.upsert_keyed(ws, ["Date", "A", "B"], ["Date"], [["d1", "2", "new"]])
        self.assertEqual(ws.values[0], ["Date", "A", "B"])
        self.assertEqual(ws.values[1], ["d1", "2", "new"])


# ------------------------------------------------------------------ Lemonn v4 and v3: rows at entry, not at EOD
class FakeGspread:
    class exceptions:
        WorksheetNotFound = KeyError

    def __init__(self):
        self.tabs = {}
        self.opens = 0
        outer = self

        class SH:
            def worksheet(self, title):
                if title not in outer.tabs:
                    raise KeyError(title)
                return outer.tabs[title]

            def add_worksheet(self, title, rows, cols):
                outer.tabs[title] = FakeWS([])
                return outer.tabs[title]

        class GC:
            def open_by_key(self, key):
                outer.opens += 1
                return SH()
        self._gc = GC()

    def service_account(self, filename=None, **kw):
        return self._gc


class LemonnTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(os.environ["LEMONN_STATE_DIR"], ignore_errors=True)
        self.sa = os.path.join(TMP, "sa.json")
        with open(self.sa, "w") as f:
            f.write("{}")

    def _v4(self):
        import lemonn_nifty_sideways_v4_angelone as V4
        V4.tg = lambda *a, **k: None
        V4.time.sleep = lambda s: None
        fake = FakeGspread()
        V4.gspread, V4.GSHEET_ID_V2, V4.SERVICE_ACCOUNT_FILE = fake, "fake-sheet", self.sa
        return V4, fake

    def test_v4_rows_at_entry_updated_at_exit(self):
        V4, fake = self._v4()
        bot = V4.LemonnV4AngelBot.__new__(V4.LemonnV4AngelBot)
        bot.today, bot.info, bot.legs, bot.realized_pnl, bot.logged = dt.date(2026, 12, 17), {}, [], 0.0, False
        bot.state_path = os.path.join(TMP, "v4_state.json")
        bot.phase, bot.halted = "open", False
        bot.info.update(decision="TRADE", strike=25500, entry_time="10:20")
        bot.legs = [V4.Leg("MAIN", "CE", 25500, "NIFTY22DEC2625500CE", "1", "SELL", 195, 100.0),
                    V4.Leg("MAIN", "PE", 25500, "NIFTY22DEC2625500PE", "2", "SELL", 195, 90.0)]
        self.assertTrue(bot.sync_sheet(force=True))
        trades, daily = fake.tabs[V4.TRADES_TAB].values, fake.tabs[V4.SHEET_TAB].values
        self.assertEqual(len(trades), 3)                        # header + 2 open legs, written at entry
        self.assertEqual(trades[1][9], "OPEN")
        self.assertEqual(daily[1][11], "TRADE")
        self.assertTrue(bot.sync_sheet())                        # nothing changed: no write
        bot.legs[0].active, bot.legs[0].exit_px, bot.legs[0].exit_reason = False, 150.0, "SL"
        self.assertTrue(bot.sync_sheet())
        trades = fake.tabs[V4.TRADES_TAB].values
        self.assertEqual(len(trades), 3)                        # same row updated, not a new one
        self.assertEqual((trades[1][8], trades[1][9]), (150.0, "SL"))
        bot.log_sheet()
        self.assertTrue(bot.logged)
        self.assertEqual(len(fake.tabs[V4.SHEET_TAB].values), 2)

    def test_v4_busy_sheet_is_retried_not_dropped(self):
        V4, fake = self._v4()
        bot = V4.LemonnV4AngelBot.__new__(V4.LemonnV4AngelBot)
        bot.today, bot.info, bot.legs, bot.realized_pnl, bot.logged = dt.date(2026, 12, 17), {"decision": "SKIP: x"}, [], 0.0, False
        bot.state_path = os.path.join(TMP, "v4_state2.json")
        bot.phase, bot.halted = "done", False
        real = fake._gc.open_by_key
        n = {"fail": 2}

        def flaky(key):
            if n["fail"]:
                n["fail"] -= 1
                raise APIError("429")
            return real(key)
        fake._gc.open_by_key = flaky
        bot.log_sheet()                                          # 2 refusals, then written (3 tries)
        self.assertTrue(bot.logged)
        self.assertEqual(fake.tabs[V4.SHEET_TAB].values[1][11], "SKIP: x")

    def test_v3_open_legs_written_at_once_and_updated(self):
        import lemonn_dual_session_v3_angelone as V3
        fake = FakeGspread()
        V3.gspread, V3.GSHEET_ID_V2, V3.SERVICE_ACCOUNT_FILE = fake, "fake-sheet", self.sa
        V3.ab.add_header_cells = lambda ws, start, names: ws.update(range_name=f"{sheet_sync.col_letter(start)}1",
                                                                    values=[list(names)])
        bot = V3.LemonnDualAngelBot.__new__(V3.LemonnDualAngelBot)
        bot.today, bot.info, bot._ws, bot._sheet_retry_at = dt.date(2026, 12, 17), {}, None, 0.0
        bot.save_state = lambda: None
        bot.ledger_live_legs = lambda: None
        Leg = V3.Leg
        fields = Leg.__dataclass_fields__
        kw = dict(session="MORNING_OTM2", opt_type="CE", strike=84000, symbol="SENSEX26D1784000CE", token="9",
                  side="SELL", qty=40, entry_px=200.0)
        bot.legs = [Leg(**{k: v for k, v in kw.items() if k in fields})]
        bot.flush_sheet(force=True)
        ws = fake.tabs[V3.SHEET_TAB]
        self.assertEqual(len(ws.values), 2)
        self.assertEqual(ws.values[1][9], "OPEN")
        bot.legs[0].active, bot.legs[0].exit_px, bot.legs[0].exit_reason = False, 150.0, "TIME_EXIT"
        bot.flush_sheet(force=True)
        self.assertEqual(len(ws.values), 2)
        self.assertEqual((ws.values[1][8], ws.values[1][9]), (150.0, "TIME_EXIT"))
        self.assertTrue(bot.legs[0].sheet_logged)


# ------------------------------------------------------------------ hand_close: parked LIVE positions, ORB
class HoldingTests(unittest.TestCase):
    def setUp(self):
        self.root = os.path.join(TMP, "root")
        shutil.rmtree(self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "sahi_btst", "state"))
        os.makedirs(os.path.join(self.root, "orb_retest", "state"))

    def w(self, rel, data):
        with open(os.path.join(self.root, rel), "w") as f:
            json.dump(data, f)

    def test_parked_live_positions_still_count(self):
        self.w("sahi_btst/state/sahi_btst_state.json", {"mode": "PAPER", "positions": [{"token": "5", "qty": 65}]})
        self.w("sahi_btst/state/sahi_btst_state_live.json",
               {"mode": "LIVE", "positions": [{"token": "7", "exch": "NFO", "qty": 65}]})
        got = hc.live_holdings(dt.date(2026, 12, 17), root=self.root)
        self.assertEqual(got, {("NFO", "CF", "7"): 65})          # the paper buy is not at AngelOne, the parked one is

    def test_orb_live_spread_counts(self):
        self.w("orb_retest/state/orb_state.json", {"mode": "LIVE", "trade": {"qty": 195,
               "short": {"token": "11", "entry": 100.0, "qty": 195}, "hedge": {"token": "12", "entry": 10.0, "qty": 195}}})
        got = hc.live_holdings(dt.date(2026, 12, 17), root=self.root)
        self.assertEqual(got, {("NFO", "I", "11"): -195, ("NFO", "I", "12"): 195})
        self.assertEqual(hc.live_holdings(dt.date(2026, 12, 17), exclude="orb_retest", root=self.root), {})

    def test_parked_leg_without_price_is_asked_not_booked(self):
        said = []
        found = [{"key": "a", "symbol": "SYM", "qty": 65, "action": "closed", "px": None, "src": "last price"},
                 {"key": "b", "symbol": "SYM2", "qty": 65, "action": "closed", "px": 12.5, "src": "trade book"},
                 {"key": "c", "symbol": "SYM3", "qty": 65, "action": "hold", "px": None, "src": "waiting"}]
        now = dt.datetime(2026, 12, 17, 15, 5, tzinfo=hc.IST)
        keep = hc.parked_found("sahi_btst", found, now=now, say=said.append)
        self.assertEqual([f["key"] for f in keep], ["b"])
        self.assertEqual(len(said), 1)
        hc.parked_found("sahi_btst", found, now=now, say=said.append)
        self.assertEqual(len(said), 1)                           # once a day


class SahiParkedTests(unittest.TestCase):
    """The two SAHI BTST buys bought LIVE on 8 Dec stayed OPEN in the sheet after the bot was switched to paper on
    9 Dec. Now the paper bot watches them (read-only) and books them once AngelOne shows them gone with a price."""

    def test_parked_live_buy_is_booked_with_the_users_price(self):
        os.environ.update(SB_STATE_DIR=os.path.join(TMP, "sb"), SB_SHARED_STATE_DIR=os.path.join(TMP, "sbsh"),
                          SB_PAPER_MODE="1", SB_GSHEET_ID="", SB_CONFIG_ENV=os.path.join(TMP, "none.env"))
        sys.path.insert(0, os.path.join(REPO, "sahi_btst"))
        import sahi_btst_bot as B
        B.tg = lambda *a, **k: None
        hc.BOOK_MAX_AGE, hc.ABSENT_SECS, hc.CONFIRM_SECS = 0, 0, 0
        os.makedirs(B.STATE_DIR, exist_ok=True)
        p = {"id": "SB-20261208-NIFTY-CE", "mode": "LIVE", "index": "NIFTY", "opt": "CE", "symbol": "NIFTY15DEC2626250CE",
             "token": "777", "exch": "NFO", "expiry": "2026-12-15", "lots": 1, "qty": 65, "pick_date": "2026-12-08",
             "ref": 92, "trigger": 119.6, "entry_time": "2026-12-08T11:00:00+05:30", "entry": 162.0, "sl": 81.0,
             "status": "OPEN", "last": 97.75}
        parked = os.path.join(B.STATE_DIR, "sahi_btst_state_live.json")
        B.save_json(parked, {"mode": "LIVE", "positions": [p], "closed": [], "days": {}})

        class Br:
            orders = []

            def _call(self, name):
                return {"status": True, "data": []}      # nothing open at AngelOne any more

            def place(self, *a, **k):
                self.orders.append(a)
        sheet = FakeUpsertSheet()
        bot = B.Bot(Br(), sheet)
        hc._tab_cache.update(at=9e18, rows=[["2026-12-09", "SAHI BTST", "NIFTY15DEC2626250CE", "65", "101.5", ""]])
        now = dt.datetime(2026, 12, 17, 10, 0, tzinfo=hc.IST)
        for i in range(3):
            bot._parked_checked = 0.0
            bot.watch_parked_live(now + dt.timedelta(minutes=i))
        with open(parked) as fh:
            st = json.load(fh)
        self.assertEqual(st["positions"], [])
        done = st["closed"][-1]
        self.assertEqual((done["status"], done["exit"], done["exit_reason"]), ("CLOSED", 101.5, hc.REASON))
        row = sheet.rows[(B.TRADES_TAB, "SB-20261208-NIFTY-CE")]
        self.assertEqual((row[1], row[14]), ("LIVE", "CLOSED"))
        self.assertEqual(Br.orders, [])


if __name__ == "__main__":
    res = unittest.main(exit=False, verbosity=1).result
    print("OK" if res.wasSuccessful() else "FAILED")
    sys.exit(0 if res.wasSuccessful() else 1)
