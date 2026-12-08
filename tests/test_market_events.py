"""Offline tests: key market event days (market_events.txt) and the option bots' skip."""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import datetime as dt
import os
import tempfile
import unittest

import market_events


class MarketEventsTest(unittest.TestCase):
    def test_file_parses_and_has_rbi_day(self):
        ev = market_events.load()
        self.assertIn(dt.date(2026, 12, 4), ev)
        self.assertIn("RBI", ev[dt.date(2026, 12, 4)])
        for d in ev:
            self.assertLess(d.weekday(), 5, f"{d} is a weekend: no need to list it")

    def test_comment_bad_line_and_switch_off(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("# header\n2027-01-05 | Test event\nnot-a-date | x\n# 2027-01-06 | commented out\n")
        try:
            self.assertEqual(market_events.event_on(dt.date(2027, 1, 5), f.name), "Test event")
            self.assertIsNone(market_events.event_on(dt.date(2027, 1, 6), f.name))
            os.environ["SKIP_EVENT_DAYS"] = "0"
            self.assertIsNone(market_events.event_on(dt.date(2027, 1, 5), f.name))
        finally:
            os.environ.pop("SKIP_EVENT_DAYS", None)
            os.unlink(f.name)

    def test_missing_file_is_no_event(self):
        self.assertIsNone(market_events.event_on(dt.date(2026, 12, 4), "/nonexistent/x.txt"))


    def test_sunshine_sunset_skips_event_day_with_one_note(self):
        import sys
        sys.path.insert(0, os.path.join(_REPO, "sunshine_sunset"))
        import sns_paper
        sent = []
        sns_paper.tg = lambda text, loud=None: sent.append(text)
        sns_paper.STATE_DIR = tempfile.mkdtemp()
        day = dt.date(2026, 12, 10)                  # Thursday, Fed decision overnight
        for _ in range(3):                          # cron runs every 5 min
            self.assertEqual(sns_paper.run(today=day, broker=object(), sheet=None), 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("Key market event", sent[0])


if __name__ == "__main__":
    unittest.main()
