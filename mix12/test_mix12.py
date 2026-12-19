#!/usr/bin/env python3
"""Offline tests for the strategy-mix switch (mix12/mix12.py). Run: python3 mix12/test_mix12.py"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".github", "scripts"))
import mix12  # noqa: E402

ALL_BOTS = ("strangle_45_21", "orb_retest", "macd_ha", "sahi_btst", "ob_ce3", "ob_pe3", "ob_ce5", "btst625")


class Switch(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = os.path.join(self.d, "config.env")
        for k in ("MIX12_ON", "MIX12_PAUSED"):
            os.environ.pop(k, None)

    def write(self, text):
        with open(self.env, "w") as f:
            f.write(text)

    def test_default_on_when_key_missing(self):
        self.write("PAPER_MODE=1\n")
        self.assertTrue(mix12.is_on(self.env))
        self.assertTrue(mix12.is_on(os.path.join(self.d, "missing.env")))
        for bot in ALL_BOTS:
            self.assertIsNone(mix12.paused(bot, self.env))

    def test_off_pauses_members_only(self):
        self.write("PAPER_MODE=1\nMIX12_ON=0\n")
        for bot in ALL_BOTS:
            self.assertIn("OFF", mix12.paused(bot, self.env), bot)
        for bot in ("adaptive", "lemonn_v3", "lemonn_v4", "sunshine_sunset", "etf_dukan"):
            self.assertIsNone(mix12.paused(bot, self.env), bot)

    def test_left_out_strategies_pause_alone(self):
        self.write("MIX12_ON=1\nMIX12_PAUSED=40\n")        # 8 SAHI + 32 PE 3-min
        self.assertIn("left out", mix12.paused("sahi_btst", self.env))
        self.assertIn("left out", mix12.paused("ob_pe3", self.env))
        for bot in ("strangle_45_21", "orb_retest", "macd_ha", "ob_ce3", "ob_ce5", "btst625"):
            self.assertIsNone(mix12.paused(bot, self.env), bot)

    def test_switch_read_live(self):
        self.write("MIX12_ON=0\n")
        self.assertIsNotNone(mix12.paused("ob_ce3", self.env))
        self.write('export MIX12_ON="1"\n')
        self.assertIsNone(mix12.paused("ob_ce3", self.env))

    def test_plans(self):
        base, one = mix12.PLANS["base"], mix12.PLANS["1l"]
        self.assertEqual(base["lots"], {"s45": 2, "orb": 2, "mha": 2, "sb": 1, "ce3": 2, "pe3": 2, "ce5": 2, "b62": 1})
        self.assertEqual(base["sbix"], 3)
        self.assertEqual(one["lots"], {"s45": 3, "orb": 4, "mha": 3, "sb": 2, "ce3": 5, "pe3": 5, "ce5": 5, "b62": 3})
        self.assertEqual(one["sbix"], 1)
        self.assertEqual(mix12.parse_plan(mix12.plan_text(one)), {"lots": one["lots"], "sbix": 1})

    def test_parse_plan_rejects(self):
        for bad in ("s45=x", "s45=11", "foo=1", "sbix=4", "s45"):
            with self.assertRaises(ValueError, msg=bad):
                mix12.parse_plan(bad)
        self.assertEqual(mix12.parse_plan("ce3=0, sbix=2"), {"lots": {"ce3": 0}, "sbix": 2})

    def test_target_settings_base(self):
        cur = {"PAPER_MODE": "0", "NUM_LOTS": "4", "MIX12_ON": "1", "EKD_PAPER_MODE": "1", "OB_CE3_PAPER_MODE": "0",
               "MIX12_PAUSED": "0"}
        off = mix12.target_settings(cur, on=False)
        self.assertEqual(off["MIX12_ON"], "0")
        self.assertEqual(off["PAPER_MODE"], "0")     # OFF touches nothing else
        on = mix12.target_settings(off, on=True)
        self.assertEqual((on["MIX12_ON"], on["PAPER_MODE"], on["NUM_LOTS"]), ("1", "1", "3"))   # sellers paper 3 lots
        for k in ("S45_PAPER_MODE", "ORB_PAPER_MODE", "MHA_PAPER_MODE", "SB_PAPER_MODE"):
            self.assertEqual(on[k], "0", k)
        self.assertEqual((on["S45_LOTS"], on["SB_LOTS"], on["SB_INDEX_SET"], on["B62_LOTS"]), ("2", "1", "3", "1"))
        self.assertEqual(on["OB_CE3_PAPER_MODE"], "0")   # ON never changes a buyer's paper/live
        self.assertNotIn("OB_PE3_PAPER_MODE", on)
        self.assertEqual(on["EKD_PAPER_MODE"], "1")      # ETF bot is not part of the mix
        self.assertEqual(on["MIX12_PAUSED"], "0")

    def test_target_settings_custom(self):
        cur = {"S45_LOTS": "1", "S45_PAPER_MODE": "1", "OB_PE3_LOTS": "2", "MIX12_PAUSED": "0"}
        on = mix12.target_settings(cur, on=True, plan=mix12.parse_plan("s45=0,pe3=4,sbix=1"))
        self.assertEqual(on["MIX12_PAUSED"], "1")             # 45-21 left out
        self.assertEqual((on["S45_LOTS"], on["S45_PAPER_MODE"]), ("1", "1"))   # left out = settings untouched
        self.assertEqual(on["OB_PE3_LOTS"], "4")
        self.assertEqual(on["SB_INDEX_SET"], "1")
        self.assertNotIn("ORB_LOTS", on)                      # not named = unchanged

    def test_bot_settings_knows_every_key(self):
        import bot_settings
        keys = set(mix12.SELLERS) | {x[3] for x in mix12.STRATS} | {x[4] for x in mix12.STRATS} | {"MIX12_ON", "MIX12_PAUSED"}
        self.assertEqual(sorted(k for k in keys if k not in bot_settings.DEFAULTS), [])
        self.assertIn("MIX12_PAUSED", bot_settings.RUNTIME_KEYS)


if __name__ == "__main__":
    unittest.main(verbosity=1)
