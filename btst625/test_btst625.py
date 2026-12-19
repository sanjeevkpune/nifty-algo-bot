#!/usr/bin/env python3
"""Offline tests for btst625_bot.py, the 62.5 BTST strategy on the SAHI BTST engine (no AngelOne login, no orders,
no Telegram, no Google Sheet).

    python3 btst625/test_btst625.py

Covers: the base rules reach the engine (Rs62.5 target within Rs50-75, NIFTY only even when SAHI's index choice in
config.env says otherwise, 09:20 note, 1.5x trigger from 09:20, SL 50%, no buy cap, no trail, exit next day
09:25), its own name / state / tabs / export file, a paper cycle (buy at 09:40 -> held overnight -> sold at 09:25,
SL hit the next morning), and the strategy-mix switch (OFF: no new buy).
"""
import json
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="b62_test_")
with open(os.path.join(TMP, "config.env"), "w") as f:
    f.write("SB_INDEX_SET=7\nSB_PAPER_MODE=0\nSB_LOTS=3\n")      # SAHI's own settings must not leak in
os.environ.update(B62_STATE_DIR=os.path.join(TMP, "st"), SB_SHARED_STATE_DIR=os.path.join(TMP, "shared"),
                  B62_CONFIG_ENV=os.path.join(TMP, "config.env"), SB_CONFIG_ENV=os.path.join(TMP, "config.env"),
                  MIX12_CONFIG_ENV=os.path.join(TMP, "mix.env"), B62_SIBLING_STATES=os.path.join(TMP, "sahi.json"),
                  SB_MACD_STATE=os.path.join(TMP, "m.json"), SB_S45_STATE=os.path.join(TMP, "q.json"),
                  AO_MIN_CALL_GAP="0", AO_SHARED_SESSION="0", B62_PAPER_MODE="1", B62_LOTS="1")
for k in ("GSHEET_ID_V2", "SB_GSHEET_ID", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LIVE_LEDGER_SHEET_ID", "MIX12_ON"):
    os.environ[k] = ""
os.environ["LIVE_LEDGER_OFF"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "sahi_btst"))
sys.path.insert(0, REPO)
import btst625_bot  # noqa: E402
B = btst625_bot.engine
import angelone_broker as ab  # noqa: E402
import test_sahi_btst as T  # noqa: E402  (its fake AngelOne; imported after the engine, so it shares it)

SENT = []
B.tg = lambda text, loud=None: SENT.append(text)
ab.time.sleep = lambda s: None
B.busy_tokens = lambda today: set()
D1, D2 = T.D1, T.D2
t = T.t


def new_bot(smart):
    b = B.make_broker()
    b.smart = smart
    return B.Bot(b, None, master_loader=T.master)


def nifty_62(sm):
    """Price NIFTY strikes so that one CE / PE sits near Rs62.5 at 09:20."""
    for tok in [r["token"] for r in T.master()["options"] if r["name"] == "NIFTY"]:
        sm.over.setdefault(tok, T.model_px(tok))


class Rules(unittest.TestCase):
    def test_settings_reach_engine(self):
        self.assertEqual((B.BOT_ID, B.BOT_NAME, B.TAB_PREFIX), ("btst625", "62.5 BTST", "B62_BTST"))
        self.assertEqual(B.TRADES_TAB, "B62_BTST_Trades")
        self.assertTrue(B.STATE_FILE.endswith("btst625_state.json"))
        self.assertTrue(B.PAPER)
        self.assertEqual(B.LOTS, 1)
        self.assertEqual((B.PREMIUM_PCT, B.TARGET, B.BAND_LO, B.BAND_HI), (0.0, 62.5, 50.0, 75.0))
        self.assertEqual((B.TRIGGER_X, B.SL_PCT, B.MAX_ABOVE_TRIGGER_PCT, B.GAP_SL_PCT, B.TRAIL_PCT),
                         (1.5, 50.0, 0.0, 0.0, 0.0))
        self.assertEqual((B.PICK_AT, B.ENTRY_FROM, B.ENTRY_UNTIL, B.EXIT_BY), ("09:20", "09:20", "15:25", "09:25"))
        self.assertEqual(B.todays_indices(), ["NIFTY"])            # SAHI's SB_INDEX_SET=7 ignored
        self.assertIsNone(B.buy_cap(100.0))
        self.assertEqual(B.entry_sl_pct(150.0, 100.0), 50.0)

    def test_exit_rule_no_trail(self):
        p = {"sl": 40.0, "high": 0}
        self.assertIsNone(B.exit_signal(p, 150.0, t(D2, "09:16")))
        self.assertIsNone(B.exit_signal(p, 90.0, t(D2, "09:20")))   # 40% off the high: no trail here
        self.assertEqual(B.exit_signal(p, 39.0, t(D2, "09:21")), "SL")
        self.assertEqual(B.exit_signal({"sl": 40.0, "high": 0}, 90.0, t(D2, "09:25")), "TIME 09:25")


class PaperCycle(unittest.TestCase):
    def setUp(self):
        for f in os.listdir(os.environ["B62_STATE_DIR"]) if os.path.isdir(os.environ["B62_STATE_DIR"]) else []:
            os.remove(os.path.join(os.environ["B62_STATE_DIR"], f))
        with open(os.environ["MIX12_CONFIG_ENV"], "w") as f:
            f.write("")
        SENT.clear()

    def test_cycle(self):
        sm = T.FakeSmart()
        nifty_62(sm)
        bot = new_bot(sm)
        bot.step(t(D1, "09:20"))
        picks = bot.day(D1)["picks"]
        self.assertEqual(set(picks), {"NIFTY"})
        ce = picks["NIFTY"]["CE"]
        self.assertEqual(ce["status"], "WATCH")
        self.assertTrue(50 <= ce["ref"] <= 75)
        self.assertAlmostEqual(ce["trigger"], B.tick(ce["ref"] * 1.5))
        sm.over[ce["token"]] = ce["trigger"] * 1.4                  # far above the trigger: still bought (no cap)
        bot.step(t(D1, "09:40"))
        self.assertEqual(len(bot.st["positions"]), 1)
        p = bot.st["positions"][0]
        self.assertTrue(p["id"].startswith("B62-"))
        self.assertAlmostEqual(p["sl"], B.tick(p["entry"] * 0.5))
        bot.step(t(D1, "15:30"))
        with open(os.path.join(B.SHARED_STATE, "btst625_20261209.json")) as f:
            self.assertEqual(json.load(f)["bot"], "btst625")
        # next morning: held to 09:25 although up 50% and down from its high
        bot2 = new_bot(sm)
        sm.over[p["token"]] = p["entry"] * 1.6
        bot2.step(t(D2, "09:16"))
        sm.over[p["token"]] = p["entry"] * 1.1
        bot2.step(t(D2, "09:20"))
        self.assertEqual(len(bot2.st["positions"]), 1)
        bot2.step(t(D2, "09:25"))
        self.assertEqual(bot2.st["positions"], [])
        self.assertEqual(bot2.st["closed"][-1]["exit_reason"], "TIME 09:25")
        self.assertTrue(any("62.5 BTST" in m for m in SENT))

    def test_mix_off(self):
        with open(os.environ["MIX12_CONFIG_ENV"], "w") as f:
            f.write("MIX12_ON=0\n")
        sm = T.FakeSmart()
        nifty_62(sm)
        bot = new_bot(sm)
        bot.step(t(D1, "09:20"))
        ce = bot.day(D1)["picks"]["NIFTY"]["CE"]
        sm.over[ce["token"]] = ce["trigger"] + 1
        bot.step(t(D1, "09:40"))
        self.assertEqual(bot.st["positions"], [])
        self.assertTrue(any("switched OFF" in m for m in SENT))


if __name__ == "__main__":
    unittest.main(verbosity=2)
