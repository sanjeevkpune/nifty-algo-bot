#!/usr/bin/env python3
"""Offline tests for the ₹30L plan controller (no AngelOne login, no Telegram, no Google Sheet, no VM metadata).

    python3 plan30l/test_plan30l.py

Covers: the plan's target settings (Start / Full, paper bots, ETF paper/live untouched), the Bot settings script
with a plan in PAPER (report only: nothing changes, live bots stay live) and in LIVE (applies, needs LIVE), the
margin cover check (total, 50% cash rule, SAHI premium in cash) and its Telegram text, the account value record
and the month-end salary (0.75% of the 12-month average month-end value), last trading day of the month.
"""
import datetime as dt
import os
import subprocess
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="plan30l_test_")
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GSHEET_ID_V2"):
    os.environ[k] = ""          # blank, not pop
os.environ.update(PLAN_STATE_DIR=TMP, PLAN30L_MODE="", PLAN_LIQUID_IS_CASH="1", PLAN_LIQUID_VALUE="750000",
                  PLAN_LIQUID_HAIRCUT="0.10", PLAN_SAHI_PREMIUM_PER_LOT="10000", PLAN_SALARY_PCT="0.75",
                  PLAN_START_VALUE="3000000", PLAN_OTHER_VALUE="0")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import plan30l as P  # noqa: E402

BS = P.bot_settings_module()
SCRIPT = os.path.join(REPO, ".github", "scripts", "bot_settings.py")
# Roughly what is saved today: all 7 option bots live at 3 lots (SAHI and 45-21 1 lot), ETF paper.
LIVE_NOW = ("PAPER_MODE=0\nNUM_LOTS=3\nAO_V3_PAPER_MODE=0\nAO_V3_NUM_LOTS=3\nAO_V4_PAPER_MODE=0\nAO_V4_NUM_LOTS=3\n"
            "SNS_PAPER_MODE=0\nSNS_LOTS=3\nMHA_PAPER_MODE=0\nMHA_LOTS=3\nSB_PAPER_MODE=0\nSB_LOTS=1\nSB_INDEX_SET=1\n"
            "S45_PAPER_MODE=0\nS45_LOTS=1\nORB_PAPER_MODE=1\nORB_LOTS=3\n")


def run_script(plan, mode="", confirm="", current=LIVE_NOW, **extra):
    out, summ, gh = (os.path.join(TMP, n) for n in ("new.txt", "summary.txt", "gh.txt"))
    open(gh, "w").close()
    env = dict(os.environ, CURRENT=current, EKD_META="", STRATEGY="All strategies", MODE="keep as is", LOTS="",
               ETF_AMOUNT="", SB_INDICES="keep as is", CONFIRM=confirm, PLAN=plan, PLAN30L_MODE=mode,
               GITHUB_OUTPUT=gh, **extra)
    p = subprocess.run([sys.executable, SCRIPT, "--out", out, "--summary", summ], env=env, capture_output=True,
                       text=True, timeout=60)
    res = {"code": p.returncode, "stdout": p.stdout}
    if p.returncode == 0:
        res["new"] = BS.parse(open(out).read())
        res["summary"] = open(summ).read()
        res["gh"] = dict(l.split("=", 1) for l in open(gh).read().split())
    return res


class Plan(unittest.TestCase):
    def test_start_and_full_targets(self):
        old = BS.effective(BS.parse(LIVE_NOW), "")
        s = P.target_settings(old, "start")
        self.assertEqual((s["SB_PAPER_MODE"], s["SB_LOTS"], s["SB_INDEX_SET"]), ("0", "1", "7"))
        self.assertEqual((s["S45_PAPER_MODE"], s["S45_LOTS"]), ("0", "2"))
        self.assertEqual((s["MHA_PAPER_MODE"], s["MHA_LOTS"]), ("0", "4"))
        self.assertEqual((s["AO_V4_PAPER_MODE"], s["AO_V4_NUM_LOTS"]), ("0", "3"))
        for k in ("AO_V3_PAPER_MODE", "SNS_PAPER_MODE", "PAPER_MODE", "ORB_PAPER_MODE"):
            self.assertEqual(s[k], "1", k)
        self.assertEqual(s["AO_V3_NUM_LOTS"], "3")                  # paper bots keep their lots
        self.assertEqual((s["EKD_BUY_AMOUNT"], s["EKD_AVG_AMOUNT"]), ("20000", "20000"))
        self.assertEqual(s["EKD_PAPER_MODE"], old["EKD_PAPER_MODE"])  # ETF paper/live never touched
        f = P.target_settings(old, "full")
        self.assertEqual((f["SB_LOTS"], f["S45_LOTS"], f["MHA_LOTS"], f["AO_V4_NUM_LOTS"]), ("2", "3", "5", "4"))
        live_etf = P.target_settings(BS.effective({}, "0"), "start")
        self.assertEqual(live_etf["EKD_PAPER_MODE"], "0")


class Switch(unittest.TestCase):
    def test_paper_controller_reports_and_changes_nothing(self):
        r = run_script("₹30L plan: Start lots")
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertEqual(r["gh"]["changed"], "false")
        self.assertEqual(BS.effective(r["new"], ""), BS.effective(BS.parse(LIVE_NOW), ""))   # same settings
        self.assertIn("PAPER: report only", r["summary"])
        self.assertIn("Adaptive Strangle: LIVE → PAPER", r["summary"])
        self.assertIn("MACD HA credit spread: 3 → 4 lots", r["summary"])
        self.assertIn("SAHI BTST indices: NIFTY → NIFTY + BANKNIFTY + SENSEX", r["summary"])
        self.assertIn("🔴 LIVE  Adaptive Strangle", r["summary"])   # still live afterwards

    def test_paper_even_with_confirm_live(self):
        r = run_script("₹30L plan: Full lots", confirm="LIVE")
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertEqual(r["gh"]["changed"], "false")

    def test_live_controller_needs_confirm(self):
        r = run_script("₹30L plan: Start lots", mode="live")
        self.assertEqual(r["code"], 1)
        self.assertIn("Type LIVE", r["stdout"])

    def test_live_controller_applies(self):
        r = run_script("₹30L plan: Start lots", mode="live", confirm="LIVE")
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertEqual(r["gh"]["changed"], "true")
        n = r["new"]
        self.assertEqual((n["PAPER_MODE"], n["MHA_LOTS"], n["S45_LOTS"], n["SB_INDEX_SET"]), ("1", "4", "2", "7"))
        self.assertEqual(n["EKD_BUY_AMOUNT"], "20000")
        self.assertIn("₹30L plan (Start lots) applied", r["summary"])

    def test_plan_with_other_inputs_refused(self):
        out = os.path.join(TMP, "x.txt")
        p = subprocess.run([sys.executable, SCRIPT, "--out", out, "--summary", out],
                           env=dict(os.environ, CURRENT=LIVE_NOW, EKD_META="", PLAN="₹30L plan: Start lots",
                                    MODE="paper", GITHUB_OUTPUT=os.devnull), capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("leave mode", p.stdout)

    def test_no_plan_is_unchanged_behaviour(self):
        r = run_script("none")
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertEqual(r["gh"]["changed"], "false")
        self.assertIn("BOT SETTINGS (no change)", r["summary"])


class Cover(unittest.TestCase):
    def test_need(self):
        s = P.target_settings(BS.effective(BS.parse(LIVE_NOW), ""), "start")
        sell, prem, who = P.need(s)
        self.assertEqual(sell, 2 * 200000 + 4 * 70000 + 3 * 160000)       # 45-21, MACD, v4
        self.assertEqual(prem, 3 * 10000)                                # SAHI 1 lot x 3 indices
        self.assertIn("SAHI 1x3", who)

    def test_cover_rules(self):
        ok, probs, _ = P.cover({"cash": 100000, "collateral": 1500000}, 1160000, 30000)
        self.assertTrue(ok, probs)                     # liquid 6.75L cash-like + 1L >= 5.8L + 0.3L
        ok, probs, _ = P.cover({"cash": 100000, "collateral": 400000}, 1160000, 30000)
        self.assertFalse(ok)
        self.assertTrue(any("total short" in p for p in probs))
        self.assertTrue(any("50% cash rule" in p for p in probs))
        ok, probs, _ = P.cover({"cash": 20000, "collateral": 3000000}, 200000, 30000)
        self.assertEqual(len(probs), 1)
        self.assertIn("SAHI premium", probs[0])
        os.environ["PLAN_LIQUID_IS_CASH"] = "0"
        try:
            ok, probs, _ = P.cover({"cash": 100000, "collateral": 3000000}, 1160000, 30000)
            self.assertTrue(any("50% cash rule" in p for p in probs))
        finally:
            os.environ["PLAN_LIQUID_IS_CASH"] = "1"

    def test_check_text_alert(self):
        saved = BS.effective(BS.parse(LIVE_NOW), "")
        funds = {"cash": 100000, "collateral": 700000, "net": 500000, "used": 0, "mtm": 0}
        alert, msg = P.check_text(funds, saved, dt.date(2026, 12, 17))
        self.assertTrue(alert)
        self.assertIn("⚠️ Live now", msg)
        self.assertIn("Plan Start", msg)
        funds = {"cash": 700000, "collateral": 3000000, "net": 3000000, "used": 0, "mtm": 0}
        alert, msg = P.check_text(funds, saved, dt.date(2026, 12, 17))
        self.assertFalse(alert, msg)
        self.assertIn("✅ Plan Start", msg)


class FakeSmart:
    def __init__(self, hold=None):
        self.hold = hold

    def rmsLimit(self):
        return {"data": {"availablecash": "150000.5", "collateral": "675000", "net": "700000", "utiliseddebits": "0",
                         "m2munrealized": "-2500"}}

    def allholding(self):
        if self.hold is None:
            raise AttributeError("old SDK")
        return {"data": {"totalholding": {"totalholdingvalue": self.hold}}}

    def holding(self):
        return {"data": [{"quantity": "100", "ltp": "250"}, {"quantity": "10", "ltp": "1000"}]}


class Salary(unittest.TestCase):
    def test_account_value(self):
        f = P.read_funds(FakeSmart())
        v, parts = P.account_value(FakeSmart(2800000), f)
        self.assertEqual(parts, {"holdings": 2800000, "cash": 150000, "mtm": -2500, "other": 0})
        self.assertEqual(v, 2947500)
        v, parts = P.account_value(FakeSmart(None), f)            # no allholding: sum of the holdings
        self.assertEqual(parts["holdings"], 35000)

    def test_salary_12_month_average(self):
        vals = {}
        for i in range(14):                                       # Nov 2025 .. Dec 2026, two values per month
            y, m = divmod(2025 * 12 + 10 + i, 12)
            vals[dt.date(y, m + 1, 10)] = 1.0
            vals[dt.date(y, m + 1, 25)] = 3000000 + i * 100000    # month-end value counts
        amt, avg, n = P.salary(vals, dt.date(2026, 12, 31))
        self.assertEqual(n, 12)                                   # Jan .. Dec 2026 only
        exp = sum(3000000 + i * 100000 for i in range(2, 14)) / 12
        self.assertEqual(avg, round(exp))
        self.assertEqual(amt, round(exp * 0.0075))
        amt, avg, n = P.salary({}, dt.date(2026, 12, 31))
        self.assertEqual((amt, avg, n), (22500, 3000000, 0))
        self.assertIn("no record yet", P.salary_text({}, dt.date(2026, 12, 31)))

    def test_value_file(self):
        path = os.path.join(TMP, "vals.csv")
        P.save_value(dt.date(2026, 12, 16), 3000000.4, path)
        P.save_value(dt.date(2026, 12, 17), 3010000, path)
        P.save_value(dt.date(2026, 12, 16), 2990000, path)        # same day again: replaced
        self.assertEqual(P.load_values(path), {dt.date(2026, 12, 16): 2990000.0, dt.date(2026, 12, 17): 3010000.0})

    def test_last_trading_day(self):
        hol = {dt.date(2026, 12, 31)}
        self.assertTrue(P.is_last_trading_day(dt.date(2026, 12, 30), hol))
        self.assertFalse(P.is_last_trading_day(dt.date(2026, 12, 29), hol))
        self.assertTrue(P.is_last_trading_day(dt.date(2027, 4, 30), set()))     # Friday
        self.assertFalse(P.is_last_trading_day(dt.date(2027, 7, 29), set()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
