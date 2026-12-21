#!/usr/bin/env python3
"""Offline tests for the ₹40L Plan B controller (no AngelOne login, no Telegram, no Google Sheet, no VM metadata).

    python3 plan40l/test_plan40l.py

Covers: Plan B target settings (Start = mix as chosen, Full = about ₹1L a month, ETF ₹14,500 buys, ETF paper/live
untouched), the Bot settings script with a Plan B choice in PAPER (report only) and LIVE (applies, needs LIVE),
the margin need and cover (total, 50% cash rule with the pledged liquid fund, premium in cash), the withdrawal
reserve, the ₹1L withdrawal order (cash -> liquid above margin -> larger equity pot), plan months, pot values from
the bot ledgers and the liquid fund in the holdings, the day-end snapshot and its month-end message, setup gaps.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="plan40l_test_")
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GSHEET_ID_V2", "PLAN40L_START_DATE", "PLAN40L_MODE",
          "PLAN30L_MODE", "EKD_WITHDRAWAL", "HM_PAPER_CAPITAL"):
    os.environ[k] = ""          # blank, not pop
os.environ.update(PLAN40L_STATE_DIR=TMP, PLAN40L_SHEET_OFF="1", PLAN40L_LIQUID_IS_CASH="1",
                  PLAN40L_LIQUID_VALUE="900000", PLAN40L_LIQUID_HAIRCUT="0.10", PLAN40L_WITHDRAW="100000",
                  PLAN40L_WITHDRAW_FROM_MONTH="7", PLAN40L_RESERVE_MONTHS="3", PLAN40L_OTHER_VALUE="0",
                  PLAN40L_CASH_KEEP="0", PLAN40L_ETF_STATE=os.path.join(TMP, "none_etf.json"),
                  PLAN40L_HM_STATE=os.path.join(TMP, "none_hm.json"))
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import plan40l as P  # noqa: E402

P.ETF_ENV = P.CONF_ENV = os.path.join(TMP, "no.env")     # never read the VM's real files
BS = P.bot_settings_module()
SCRIPT = os.path.join(REPO, ".github", "scripts", "bot_settings.py")
LIVE_NOW = ("PAPER_MODE=0\nNUM_LOTS=3\nAO_V3_PAPER_MODE=0\nAO_V3_NUM_LOTS=3\nAO_V4_PAPER_MODE=0\nAO_V4_NUM_LOTS=3\n"
            "SNS_PAPER_MODE=0\nSNS_LOTS=3\nMHA_PAPER_MODE=0\nMHA_LOTS=3\nSB_PAPER_MODE=0\nSB_LOTS=1\nSB_INDEX_SET=1\n"
            "S45_PAPER_MODE=0\nS45_LOTS=1\nORB_PAPER_MODE=1\nORB_LOTS=3\n")
START = "₹40L Plan B: Start lots (mix as chosen)"
FULL = "₹40L Plan B: Full lots (about ₹1L a month)"


def run_script(plan, mode="", confirm="", current=LIVE_NOW, settings=""):
    current += f"PLAN40L_MODE={mode}\n" if mode else ""
    out, summ, gh = (os.path.join(TMP, n) for n in ("new.txt", "summary.txt", "gh.txt"))
    open(gh, "w").close()
    env = dict(os.environ, CURRENT=current, EKD_META="", STRATEGY="All strategies", MODE="keep as is", LOTS="",
               ETF_AMOUNT="", SB_INDICES="keep as is", CONFIRM=confirm, PLAN=plan, PLAN_SETTINGS=settings,
               GITHUB_OUTPUT=gh)
    p = subprocess.run([sys.executable, SCRIPT, "--out", out, "--summary", summ], env=env, capture_output=True,
                       text=True, timeout=60)
    res = {"code": p.returncode, "stdout": p.stdout + p.stderr}
    if p.returncode == 0:
        res["new"] = BS.parse(open(out).read())
        res["summary"] = open(summ).read()
        res["plan"] = BS.parse_plan(open(out).read())
        res["gh"] = dict(l.split("=", 1) for l in open(gh).read().split())
    return res


FUNDS = {"cash": 200000.0, "collateral": 2500000.0, "net": 0.0, "used": 0.0, "mtm": 0.0}


class Switch(unittest.TestCase):
    def test_targets(self):
        old = BS.effective(BS.parse(LIVE_NOW), "")
        s = P.target_settings(old, "start")
        self.assertEqual(s["MIX12_ON"], "1")
        self.assertEqual((s["S45_PAPER_MODE"], s["S45_LOTS"], s["ORB_LOTS"], s["MHA_LOTS"]), ("0", "2", "2", "2"))
        self.assertEqual((s["SB_LOTS"], s["SB_INDEX_SET"]), ("1", "3"))
        self.assertEqual((s["EKD_BUY_AMOUNT"], s["EKD_AVG_AMOUNT"]), ("14500", "14500"))
        self.assertEqual(s["EKD_PAPER_MODE"], old["EKD_PAPER_MODE"])
        self.assertEqual((s["PAPER_MODE"], s["AO_V4_PAPER_MODE"]), ("1", "1"))    # intraday sellers paper
        f = P.target_settings(old, "full")
        self.assertEqual([f[k] for k in ("S45_LOTS", "ORB_LOTS", "MHA_LOTS", "SB_LOTS", "OB_CE3_LOTS",
                                         "OB_PE3_LOTS", "OB_CE5_LOTS", "B62_LOTS", "SB_INDEX_SET")],
                         ["3", "4", "3", "2", "5", "5", "5", "3", "1"])
        self.assertEqual(f["OB_CE3_PAPER_MODE"], "1")                              # buyers keep their paper mode
        with self.assertRaises(ValueError):
            P.target_settings(old, "huge")

    def test_paper_report_changes_nothing(self):
        r = run_script(FULL)
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertIn("₹40L PLAN B", r["summary"])
        self.assertIn("switch the Plan B controller to LIVE", r["summary"])
        self.assertEqual(r["gh"]["changed"], "false")
        self.assertEqual(r["new"]["PAPER_MODE"], "0")                              # Adaptive still live

    def test_live_needs_confirm_then_applies(self):
        r = run_script(START, mode="live")
        self.assertNotEqual(r["code"], 0)
        r = run_script(START, mode="live", confirm="LIVE")
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertEqual(r["gh"]["changed"], "true")
        self.assertEqual((r["new"]["MIX12_ON"], r["new"]["S45_LOTS"], r["new"]["PAPER_MODE"]), ("1", "2", "1"))
        self.assertIn("₹40L Plan B", r["summary"])

    def test_plan_settings_saved_and_kept(self):
        r = run_script("none", settings="HM_PAPER_CAPITAL=14,50,000;PLAN40L_START_DATE=2027-01-01;EKD_WITHDRAWAL=0")
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertEqual(r["plan"], {"HM_PAPER_CAPITAL": "1450000", "PLAN40L_START_DATE": "2027-01-01", "EKD_WITHDRAWAL": "0"})
        self.assertEqual((r["gh"]["changed"], r["gh"]["runtime_changed"], r["gh"]["sb_index_only"]), ("true", "false", "false"))
        self.assertEqual(r["new"], {**r["new"], **BS.parse(LIVE_NOW)})              # no bot setting moved
        self.assertIn("Hilega-Milega paper capital: ₹4,000,000 → ₹1,450,000", r["summary"])
        saved = LIVE_NOW + "HM_PAPER_CAPITAL=1450000\nPLAN40L_START_DATE=2027-01-01\n"
        for kw in ({"plan": FULL}, {"plan": START, "mode": "live", "confirm": "LIVE"}):     # report and apply keep them
            self.assertEqual(run_script(current=saved, **kw)["plan"]["HM_PAPER_CAPITAL"], "1450000")
        r = run_script("none", current=saved, settings="PLAN40L_START_DATE=")               # empty = back to default
        self.assertEqual(r["plan"], {"HM_PAPER_CAPITAL": "1450000"})

    def test_plan_settings_refused(self):
        for bad in ("HM_PAPER_CAPITAL=5", "HM_PAPER_CAPITAL=1450000|x", "PLAN40L_START_DATE=2027-02-30", "API_KEY=x",
                    "PLAN40L_MODE=on", "HM_PAPER_CAPITAL"):
            self.assertNotEqual(run_script("none", settings=bad)["code"], 0, bad)
        self.assertNotEqual(run_script(START, settings="HM_PAPER_SLOTS=10")["code"], 0)

    def test_controller_live_needs_confirm(self):
        r = run_script("none", settings="PLAN40L_MODE=live")
        self.assertNotEqual(r["code"], 0)
        self.assertIn("Type LIVE", r["stdout"])
        r = run_script("none", settings="PLAN40L_MODE=live", confirm="LIVE")
        self.assertEqual((r["code"], r["plan"]["PLAN40L_MODE"]), (0, "live"))
        self.assertEqual(run_script("none", mode="live", settings="PLAN40L_MODE=paper")["plan"]["PLAN40L_MODE"], "paper")

    def test_vm_scripts_take_the_same_keys(self):
        sh = open(os.path.join(REPO, "setup_vm_extras.sh"), encoding="utf-8").read()
        etf = open(os.path.join(REPO, "etf_dukan", "setup_etf_dukan.sh"), encoding="utf-8").read()
        block = sh[sh.index('echo "1t0.'):]
        loop = block[block.index("for K in"):block.index("; do")].split()
        for k in BS.PLAN_KEYS:
            if k in ("EKD_CAPITAL", "EKD_START_DATE"):
                self.assertIn(k, etf)
            else:
                self.assertIn(k, loop)

    def test_30l_plan_still_works(self):
        r = run_script("₹30L plan: Start lots")
        self.assertEqual(r["code"], 0, r["stdout"])
        self.assertIn("₹30L PLAN", r["summary"])


class Margin(unittest.TestCase):
    def test_need_full(self):
        old = BS.effective(BS.parse(LIVE_NOW), "")
        sell, prem, who = P.need(P.target_settings(old, "full"))
        self.assertAlmostEqual(sell, 3 * 219954 + 4 * 81508 + 3 * 70000)
        self.assertAlmostEqual(prem, 2 * 16262)             # buyers paper; SAHI NIFTY 2 lots live
        self.assertIn("SAHI 2x1 idx", who)

    def test_need_skips_paused_and_off(self):
        s = {"S45_PAPER_MODE": "0", "S45_LOTS": "2", "MHA_PAPER_MODE": "0", "MHA_LOTS": "2", "MIX12_PAUSED": "1"}
        self.assertEqual(P.need(s)[0], 2 * 70000)
        s["MIX12_ON"] = "0"
        self.assertEqual(P.need(s)[0], 0)

    def test_cover_and_spare(self):
        c = P.cover(FUNDS, 1196000, 32524, 900000)
        self.assertTrue(c["ok"])
        self.assertAlmostEqual(c["spare"], 200000 + 810000 - (598000 + 32524))
        c = P.cover({**FUNDS, "cash": 10000}, 1196000, 32524, 300000)
        self.assertFalse(c["ok"])
        self.assertTrue(any("50% cash rule" in x for x in c["problems"]))
        self.assertTrue(any("premium" in x for x in c["problems"]))

    def test_check_text(self):
        saved = BS.effective(BS.parse(LIVE_NOW), "")
        alert, msg, st = P.check_text(FUNDS, saved, 900000, dt.date(2027, 1, 4), gaps=[("x", "1", "2")])
        self.assertTrue(alert, msg)                       # today's 7 live sellers need ₹22.6L: 50% rule short
        self.assertIn("⚠️ Live now", msg)
        self.assertIn("Setup still to match", msg)
        self.assertIn("✅ Plan B Start", msg)
        self.assertTrue(st["cover"]["start"]["ok"])
        # Full with the option buyers live needs ~₹3.24L premium in cash: ₹2L cash is not enough
        self.assertFalse(st["cover"]["full"]["ok"])
        self.assertTrue(any("premium" in x for x in st["cover"]["full"]["problems"]))
        self.assertIn("Full lots: not yet", msg)
        # ₹3.5L cash: covered, but only ~2.4 months of withdrawals spare -> still not ready
        _, _, st = P.check_text({**FUNDS, "cash": 350000}, saved, 900000, dt.date(2027, 1, 4), gaps=[])
        self.assertTrue(st["cover"]["full"]["ok"])
        self.assertLess(st["cover"]["full"]["reserve_months"], 3)
        self.assertFalse(st["cover"]["full_ready"])
        alert, msg, st = P.check_text({**FUNDS, "cash": 350000}, P.target_settings(saved, "start"), 1200000,
                                      dt.date(2027, 1, 4), gaps=[])
        self.assertFalse(alert, msg)
        self.assertTrue(st["cover"]["full_ready"])
        self.assertIn("Plan B Full", msg)
        self.assertIn("full_ready", st["cover"])
        alert, msg, _ = P.check_text({**FUNDS, "cash": 0, "collateral": 100000}, saved, 0, dt.date(2027, 1, 4), gaps=[])
        self.assertTrue(alert)


class Withdrawal(unittest.TestCase):
    def test_cash_first(self):
        w = P.withdrawal_plan(100000, {**FUNDS, "cash": 300000}, 900000, 743000, 0, 1500000, 1500000)
        self.assertEqual((w["cash"], w["liquid"], w["etf"], w["hm"]), (100000, 0, 0, 0))

    def test_liquid_then_equity(self):
        # cash only covers premium; spare cash-like = 50k + 810k - (598k + 32.5k) ≈ 229.5k -> liquid gives the rest
        w = P.withdrawal_plan(100000, {**FUNDS, "cash": 82524}, 900000, 1196000, 32524, 1600000, 1400000)
        self.assertEqual(w["cash"], 50000)
        self.assertEqual(w["liquid"], 50000)
        self.assertEqual(w["etf"] + w["hm"], 0)
        # no spare at all: equity, larger pot first
        w = P.withdrawal_plan(100000, {**FUNDS, "cash": 32524}, 600000, 1196000, 32524, 1600000, 1400000)
        self.assertEqual((w["cash"], w["liquid"]), (0, 0))
        self.assertEqual((w["etf"], w["hm"]), (100000, 0))
        w = P.withdrawal_plan(100000, {**FUNDS, "cash": 32524}, 600000, 1196000, 32524, 1450000, 1430000)
        self.assertEqual((w["etf"], w["hm"]), (60000, 40000))
        self.assertIn("equity has to be sold", P.withdrawal_text(w, 7, dt.date(2027, 7, 30)))

    def test_month_no(self):
        s = dt.date(2027, 1, 4)
        self.assertEqual(P.month_no(dt.date(2027, 1, 29), s), 1)
        self.assertEqual(P.month_no(dt.date(2027, 7, 30), s), 7)
        self.assertEqual(P.month_no(dt.date(2026, 12, 31), s), 0)
        self.assertEqual(P.month_no(dt.date(2027, 7, 30), None), 0)


class FakeSmart:
    def __init__(self, rows):
        self.rows = rows

    def holding(self):
        return {"data": self.rows}


class Pots(unittest.TestCase):
    def test_ledgers_and_liquid(self):
        etf = {"cash": 100000, "deposited": 1450000, "positions": {"NIFTYBEES": {"qty": 100, "last": 280.0}}}
        hm = {"cash": 50000, "positions": {"ABC": {"qty": 10, "entry_px": 100.0, "last_px": 120.0}}}
        rows = [{"tradingsymbol": "LIQUIDBEES-EQ", "quantity": "900", "ltp": "1000"},
                {"tradingsymbol": "TCS-EQ", "quantity": "1", "ltp": "4000"}]
        p = P.pots(FUNDS, rows, etf, hm)
        self.assertEqual((p["etf"], p["hm"], p["liquid"], p["liquid_src"]), (128000, 51200, 900000, "AngelOne holdings"))
        self.assertEqual(p["total"], 128000 + 51200 + 900000 + 200000)
        p = P.pots(FUNDS, [], {}, None)
        self.assertEqual((p["liquid"], p["liquid_src"]), (900000, "PLAN40L_LIQUID_VALUE"))
        self.assertIn("Hilega-Milega paper ledger not found", p["notes"])

    def test_setup_gaps(self):
        g = P.setup_gaps({"deposited": 4000000})
        whats = " | ".join(x[0] for x in g)
        self.assertIn("ETF bot's own monthly withdrawal", whats)
        self.assertIn("Hilega-Milega capital", whats)
        self.assertIn("ledger capital", whats)
        os.environ.update(EKD_WITHDRAWAL="0", HM_PAPER_CAPITAL="1450000")
        try:
            self.assertEqual(P.setup_gaps({"deposited": 1450000}), [])
        finally:
            os.environ.update(EKD_WITHDRAWAL="", HM_PAPER_CAPITAL="")

    def test_snapshot_month_end(self):
        os.environ["PLAN40L_START_DATE"] = "2027-01-04"
        try:
            saved = BS.effective(BS.parse(LIVE_NOW), "")
            day = dt.date(2027, 7, 30)            # Friday, last trading day of July (plan month 7)
            msg, loud = P.snapshot(FakeSmart([]), FUNDS, saved, day, dry=False, hols=set())
            self.assertIn("withdrawal for July 2027", msg)
            self.assertTrue(loud)
            vals = P.read_csv("plan40l_values.csv")
            self.assertEqual(vals[-1]["date"], "2027-07-30")
            self.assertEqual(vals[-1]["month"], "7")
            self.assertEqual(P.read_csv("plan40l_withdrawals.csv")[-1]["amount"], "100000")
            st = json.load(open(os.path.join(TMP, "plan40l_status.json")))
            self.assertEqual(st["month"], 7)
            msg, _ = P.snapshot(FakeSmart([]), FUNDS, saved, dt.date(2027, 3, 31), dry=True, hols=set())
            self.assertIn("No withdrawal yet", msg)
            msg, _ = P.snapshot(FakeSmart([]), FUNDS, saved, dt.date(2027, 3, 30), dry=True, hols=set())
            self.assertIsNone(msg)                # not month end
        finally:
            os.environ["PLAN40L_START_DATE"] = ""

    def test_plan_text_and_static(self):
        self.assertIn("₹14.50L", P.plan_text())
        s = P.static_info()
        self.assertEqual(sum(s["pots"].values()), 4000000)
        self.assertEqual(s["presets"]["full"]["lots"]["ce3"], 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
