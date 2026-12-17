#!/usr/bin/env python3
"""tests/test_notify.py -- the Telegram message layout in notify.py (17 Dec 2026).

Offline: requests.post is replaced by a fake, so no real Telegram message is ever sent.
    python3 tests/test_notify.py
"""
import html
import os
import re
import sys
import types
import unittest
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import notify  # noqa: E402


class _TagCheck(HTMLParser):
    """Telegram HTML: only <b> here, every tag closed, nothing nested."""
    def __init__(self):
        super().__init__()
        self.open, self.bad = 0, []

    def handle_starttag(self, tag, attrs):
        if tag != "b" or self.open:
            self.bad.append(tag)
        self.open += 1

    def handle_endtag(self, tag):
        self.open -= 1
        if self.open < 0:
            self.bad.append("/" + tag)


def valid(text):
    p = _TagCheck()
    p.feed(text)
    p.close()
    return not p.bad and p.open == 0


class FakeResp:
    def __init__(self, code):
        self.status_code = code

    def json(self):
        return {}


class Layout(unittest.TestCase):
    def test_indian_grouping(self):
        self.assertEqual(notify.inr_group("1234567"), "12,34,567")
        self.assertEqual(notify.inr_group("1,234,567"), "12,34,567")
        self.assertEqual(notify.inr_group("999"), "999")
        self.assertEqual(notify.inr_group("100000"), "1,00,000")

    def test_tag_header_live(self):
        t = notify.pretty("[LIVE] 🟠 ANGEL ONE · Adaptive Strangle\n",
                          "🏁 BOT CLOSED | Time exit 15:05\nGross ₹+18,450.00 | Charges ₹1,236.40 | Net ₹+17,213.60")
        lines = t.split("\n")
        self.assertEqual(lines[0], "🟠 <b>Adaptive Strangle</b>  ·  🔴 LIVE")
        self.assertEqual(lines[1], notify.RULE)
        self.assertEqual(lines[2], "<b>🏁 BOT CLOSED</b>")
        self.assertIn("• Net <b>+\u2060₹17,213.60</b> 🟢", lines)
        self.assertIn("• Charges ₹1,236.40", lines)
        self.assertTrue(valid(t))

    def test_tag_header_paper_v3(self):
        t = notify.pretty("[PAPER] 🔷 ANGEL v3 · Dual-Session (NIFTY)\n", "⏱️ P&L ₹-4,320 | Spot 25874.10")
        self.assertTrue(t.startswith("🔷 <b>Lemonn v3 · Dual-Session (NIFTY)</b>  ·  🧪 PAPER"))
        self.assertIn("P&amp;L −\u2060₹4,320 🔴", t)
        self.assertTrue(valid(t))

    def test_bot_name_in_text(self):
        t = notify.pretty("", "🚨 📐 45-21 Strangle LIVE: exit not complete: X still open. CHECK ANGELONE.")
        self.assertTrue(t.startswith("📐 <b>45-21 Strangle</b>  ·  🔴 LIVE\n"))
        self.assertIn("<b>🚨 Exit not complete: X still open. CHECK ANGELONE.</b>", t)
        t = notify.pretty("", "🚀 SAHI BTST PAPER · NIFTY CE\n⏭️ Not traded: no trigger")
        self.assertTrue(t.startswith("🚀 <b>SAHI BTST</b>  ·  🧪 PAPER\n"))
        self.assertIn("<b>NIFTY CE</b>", t)

    def test_no_false_bot_name(self):
        t = notify.pretty("", "🚨 the bot is now PAPER but a LIVE spread is open")
        self.assertNotIn(notify.RULE, t)          # no header made up from a sentence

    def test_escaping(self):
        t = notify.pretty("Live P&L", "check <a> & </b> tags: x < y\nnet ₹+5")
        self.assertIn("&lt;a&gt; &amp; &lt;/b&gt;", t)
        self.assertTrue(valid(t))
        self.assertEqual(notify._plain(t).split("\n")[2], "check <a> & </b> tags: x < y")

    def test_pipes_inside_brackets_stay(self):
        t = notify.pretty("", "head\nA (1 | 2) | B")
        self.assertIn("• A (1 | 2)", t)
        self.assertIn("• B", t)

    def test_long_message_chunks_valid(self):
        msg = "title\n" + "\n".join(f"Row {i}: net ₹+{i * 1000:,} | x {i}" for i in range(900))
        chunks = notify.render("", msg)
        self.assertGreater(len(chunks), 1)
        for c, mode in chunks:
            self.assertEqual(mode, "HTML")
            self.assertLessEqual(len(c), 3800)
            self.assertTrue(valid(c))

    def test_plain_style(self):
        os.environ["TG_STYLE"] = "plain"
        try:
            self.assertEqual(notify.render("T\n", "hello"), [("T\nhello", None)])
        finally:
            os.environ.pop("TG_STYLE")


class Sending(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.codes = []
        fake = types.ModuleType("requests")

        def post(url, json=None, timeout=None):
            self.sent.append(dict(json))
            return FakeResp(self.codes.pop(0) if self.codes else 200)
        fake.post = post
        self._real = sys.modules.get("requests")
        sys.modules["requests"] = fake
        notify._last_sent.clear()
        os.environ["TG_DEDUP_SECS"] = "0"

    def tearDown(self):
        if self._real is not None:
            sys.modules["requests"] = self._real
        else:
            sys.modules.pop("requests", None)
        os.environ.pop("TG_DEDUP_SECS", None)

    def test_html_sent(self):
        self.assertTrue(notify.send("[LIVE] 🟢 ANGEL ONE · ETF ki Dukan\n", "🛒 BUY", token="t", chat_id="c"))
        self.assertEqual(self.sent[0]["parse_mode"], "HTML")
        self.assertTrue(self.sent[0]["disable_notification"])

    def test_refused_html_goes_plain(self):
        self.codes = [400]
        notify.send("", "🚨 X & Y | net ₹+5", token="t", chat_id="c")
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("parse_mode", self.sent[1])
        self.assertNotIn("<b>", self.sent[1]["text"])
        self.assertIn("X & Y", self.sent[1]["text"])
        self.assertFalse(self.sent[1]["disable_notification"])    # 🚨 still rings

    def test_no_token_no_send(self):
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        os.environ.pop("TELEGRAM_CHAT_ID", None)
        self.assertFalse(notify.send("", "x"))
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    r = unittest.main(exit=False, verbosity=1).result
    print("OK" if r.wasSuccessful() else "FAIL")
    sys.exit(0 if r.wasSuccessful() else 1)
