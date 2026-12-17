#!/usr/bin/env python3
"""Works out the new paper/live and size settings for the "Bot settings (paper/live, lots)" workflow.

The settings live in the VM's GCP metadata key "bot-settings" as KEY=VALUE lines (numbers only, no
secrets). On every boot, etf_dukan/setup_etf_dukan.sh writes them over the defaults that startup.sh
put in /etc/trade-config/config.env (option bots) and /etc/trade-config/etf_dukan.env (ETF bot).

Reads (environment):  CURRENT     the current bot-settings text ("" if never set)
                      EKD_META    the ekd-paper-mode metadata value (from the EKD_PAPER_MODE repo variable)
                      STRATEGY, MODE, LOTS, ETF_AMOUNT, SB_INDICES, CONFIRM   the workflow inputs
                      ORB_TOL     opening-range tolerance in % (whole number 0-25, "" = keep), stored as ORB_TOL_PCT
                      PLAN        "none" or a ₹30L plan preset (plan30l/plan30l.py): every bot set as the plan says
                      PLAN30L_MODE   repo variable: only "live" lets the plan change anything; otherwise ("paper",
                                  the default) the plan is a REPORT: what it would change, nothing saved
                      (SB_INDICES: the SAHI BTST index choice, stored as SB_INDEX_SET = 1 NIFTY + 2 BANKNIFTY + 4 SENSEX)
Writes: --out FILE    the new bot-settings text
        --summary FILE   a plain-text report (also used as the Telegram message)
        GITHUB_OUTPUT    changed=true|false
Exits 1 (and changes nothing) on a bad input or a missing LIVE confirmation.
"""
import argparse
import importlib.util
import os
import sys

ALL = "All strategies"
BOTS = {
    # name in the dropdown: (label, mode key, value meaning LIVE, value meaning PAPER, size key)
    "Adaptive Strangle (AngelOne)": ("Adaptive Strangle", "PAPER_MODE", "0", "1", "NUM_LOTS"),
    "ETF ki Dukan (AngelOne)": ("ETF ki Dukan", "EKD_PAPER_MODE", "0", "1", "EKD_BUY_AMOUNT"),
    "Sunshine & Sunset (AngelOne)": ("Sunshine & Sunset", "SNS_PAPER_MODE", "0", "1", "SNS_LOTS"),
    "Lemonn v3 Dual-Session (AngelOne)": ("Lemonn v3 Dual-Session (AngelOne)", "AO_V3_PAPER_MODE", "0", "1", "AO_V3_NUM_LOTS"),
    "Lemonn v4 Sideways Straddle (AngelOne)": ("Lemonn v4 Sideways (AngelOne)", "AO_V4_PAPER_MODE", "0", "1", "AO_V4_NUM_LOTS"),
    "MACD Heikin-Ashi credit spread (AngelOne)": ("MACD HA credit spread", "MHA_PAPER_MODE", "0", "1", "MHA_LOTS"),
    "SAHI BTST option buying (AngelOne)": ("SAHI BTST option buying", "SB_PAPER_MODE", "0", "1", "SB_LOTS"),
    "45-21 DTE NIFTY Strangle (AngelOne)": ("45-21 DTE NIFTY Strangle", "S45_PAPER_MODE", "0", "1", "S45_LOTS"),
    "ORB Retest credit spread (AngelOne)": ("ORB Retest credit spread", "ORB_PAPER_MODE", "0", "1", "ORB_LOTS"),
}
ETF = "ETF ki Dukan (AngelOne)"
# The Dhan keys stay below only so settings saved before 2 Dec 2026 still parse; the Dhan bots are retired.
# What startup.sh / setup_etf_dukan.sh use when the workflow has never set a value.
DEFAULTS = {"PAPER_MODE": "0", "NUM_LOTS": "4", "DHAN_PAPER_MODE": "1", "DHAN_NUM_LOTS": "5",
            "DHAN_V4_LIVE": "0", "DHAN_V4_NUM_LOTS": "5", "EKD_PAPER_MODE": "1",
            "EKD_BUY_AMOUNT": "40000", "EKD_AVG_AMOUNT": "40000", "SNS_PAPER_MODE": "1", "SNS_LOTS": "5",
            "AO_V3_PAPER_MODE": "1", "AO_V3_NUM_LOTS": "5", "AO_V4_PAPER_MODE": "1", "AO_V4_NUM_LOTS": "5",
            "MHA_PAPER_MODE": "1", "MHA_LOTS": "5", "SB_PAPER_MODE": "1", "SB_LOTS": "1", "SB_INDEX_SET": "7",
            "S45_PAPER_MODE": "1", "S45_LOTS": "1", "ORB_PAPER_MODE": "1", "ORB_LOTS": "3",
            "ORB_TOL_PCT": "5"}
OPTION_KEYS = ["PAPER_MODE", "NUM_LOTS", "DHAN_PAPER_MODE", "DHAN_NUM_LOTS", "DHAN_V4_LIVE", "DHAN_V4_NUM_LOTS",
               "SNS_PAPER_MODE", "SNS_LOTS", "AO_V3_PAPER_MODE", "AO_V3_NUM_LOTS", "AO_V4_PAPER_MODE", "AO_V4_NUM_LOTS",
               "MHA_PAPER_MODE", "MHA_LOTS", "SB_PAPER_MODE", "SB_LOTS", "SB_INDEX_SET", "S45_PAPER_MODE", "S45_LOTS",
               "ORB_PAPER_MODE", "ORB_LOTS", "ORB_TOL_PCT"]
ETF_KEYS = ["EKD_PAPER_MODE", "EKD_BUY_AMOUNT", "EKD_AVG_AMOUNT"]
# Opening-range tolerance (17 Dec 2026, user): Adaptive, Lemonn v3 (morning) and Lemonn v4 still enter when the
# opening range is up to this many % over their limit (140 pts NIFTY / 450 SENSEX). Whole number, 0 = strict.
ORB_TOL_MAX = 25
ORB_BOTS = "Adaptive Strangle, Lemonn v3 (morning), Lemonn v4"
MAX_LOTS = 20                     # NIFTY freeze limit is 1800 qty (27 lots of 65), SENSEX 1000 (50 lots of 20)
ETF_MIN, ETF_MAX = 5_000, 200_000
SAHI = "SAHI BTST option buying (AngelOne)"
SB_BITS = {"NIFTY": 1, "BANKNIFTY": 2, "SENSEX": 4}
SB_CHOICES = {"All three": 7, "NIFTY only": 1, "BANKNIFTY only": 2, "SENSEX only": 4, "NIFTY + BANKNIFTY": 3,
              "NIFTY + SENSEX": 5, "BANKNIFTY + SENSEX": 6, "None (no new buys)": 0}


PLAN_CHOICES = {"none": None, "₹30L plan: Start lots": "start", "₹30L plan: Full lots": "full"}


def plan_module():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plan30l", "plan30l.py")
    spec = importlib.util.spec_from_file_location("plan30l", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sb_names(mask):
    names = [k for k, b in SB_BITS.items() if int(mask) & b]
    return " + ".join(names) if names else "none (no new buys)"


def parse(text):
    out = {}
    for line in (text or "").splitlines():
        k, _, v = line.strip().partition("=")
        if k in DEFAULTS and v.strip().isdigit():
            out[k] = v.strip()
    return out


def effective(stored, ekd_meta):
    eff = dict(DEFAULTS)
    if ekd_meta.strip() == "0":
        eff["EKD_PAPER_MODE"] = "0"
    if "DHAN_V4_NUM_LOTS" not in stored and "DHAN_NUM_LOTS" in stored:
        eff["DHAN_V4_NUM_LOTS"] = stored["DHAN_NUM_LOTS"]       # v4 falls back to DHAN_NUM_LOTS
    eff.update(stored)
    return eff


def is_live(s, name):
    _, key, live, _, _ = BOTS[name]
    return s[key] == live


def describe(s):
    rows = []
    for name, (label, _, _, _, size_key) in BOTS.items():
        mode = "🔴 LIVE" if is_live(s, name) else "🟢 PAPER"
        size = f"₹{int(s[size_key]):,} per buy" if name == ETF else f"{s[size_key]} lots"
        if name == SAHI:
            size += f", indices: {sb_names(s['SB_INDEX_SET'])}"
        rows.append(f"{mode}  {label}: {size}")
    rows.append(f"Opening-range tolerance: +{s['ORB_TOL_PCT']}% ({ORB_BOTS}; NIFTY 140 → "
                f"{140 * (1 + int(s['ORB_TOL_PCT']) / 100):g} pts)")
    return "\n".join(rows)


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--summary", required=True)
    a = ap.parse_args()

    strategy = os.environ.get("STRATEGY", ALL)
    mode = os.environ.get("MODE", "keep as is").strip().lower()
    lots = os.environ.get("LOTS", "").strip()
    etf_amount = os.environ.get("ETF_AMOUNT", "").strip().replace(",", "")
    confirm = os.environ.get("CONFIRM", "").strip()
    sb_choice = os.environ.get("SB_INDICES", "keep as is").strip() or "keep as is"
    orb_tol = os.environ.get("ORB_TOL", "").strip().rstrip("%").strip()

    stored = parse(os.environ.get("CURRENT", ""))
    old = effective(stored, os.environ.get("EKD_META", ""))
    new = dict(old)

    plan_choice = os.environ.get("PLAN", "none").strip() or "none"
    if plan_choice not in PLAN_CHOICES:
        fail(f"Unknown plan '{plan_choice}'.")
    preset = PLAN_CHOICES[plan_choice]
    plan_report = False
    if preset:
        if mode != "keep as is" or lots or etf_amount or sb_choice != "keep as is" or orb_tol:
            fail("With a plan chosen, leave mode, lots, ETF amount, SAHI indices and ORB tolerance on keep / empty.")
        new = plan_module().target_settings(old, preset)
        plan_report = os.environ.get("PLAN30L_MODE", "").strip().lower() != "live"
        strategy, mode = ALL, "keep as is"

    if strategy != ALL and strategy not in BOTS:
        fail(f"Unknown strategy '{strategy}'.")
    targets = list(BOTS) if strategy == ALL else [strategy]
    option_targets = [t for t in targets if t != ETF]

    if mode not in ("keep as is", "paper", "live"):
        fail(f"Unknown mode '{mode}'.")
    if mode != "keep as is":
        for t in targets:
            _, key, live, paper, _ = BOTS[t]
            new[key] = live if mode == "live" else paper

    if lots:
        if not option_targets:
            fail("The ETF bot has no lots. Leave 'lots' empty and use 'ETF buy amount' instead.")
        if not lots.isdigit() or not 1 <= int(lots) <= MAX_LOTS:
            fail(f"Lots must be a whole number from 1 to {MAX_LOTS} (got '{lots}').")
        for t in option_targets:
            new[BOTS[t][4]] = str(int(lots))

    if sb_choice != "keep as is":
        if sb_choice not in SB_CHOICES:
            fail(f"Unknown SAHI BTST index choice '{sb_choice}'.")
        new["SB_INDEX_SET"] = str(SB_CHOICES[sb_choice])

    if orb_tol:
        if not orb_tol.isdigit() or not 0 <= int(orb_tol) <= ORB_TOL_MAX:
            fail(f"ORB tolerance must be a whole number of % from 0 to {ORB_TOL_MAX} (got '{orb_tol}').")
        new["ORB_TOL_PCT"] = str(int(orb_tol))

    if etf_amount:
        if ETF not in targets:
            fail("'ETF buy amount' only applies when the strategy is 'ETF ki Dukan' or 'All strategies'.")
        if not etf_amount.isdigit() or not ETF_MIN <= int(etf_amount) <= ETF_MAX:
            fail(f"ETF buy amount must be a whole rupee amount from {ETF_MIN} to {ETF_MAX} (got '{etf_amount}').")
        new["EKD_BUY_AMOUNT"] = new["EKD_AVG_AMOUNT"] = str(int(etf_amount))   # one size for new and averaging buys

    # Anything that makes real orders bigger or starts them needs the word LIVE.
    risky = []
    for name, (label, _, _, _, size_key) in BOTS.items():
        if not is_live(new, name):
            continue
        if not is_live(old, name):
            risky.append(f"{label} goes LIVE")
        elif int(new[size_key]) > int(old[size_key]):
            risky.append(f"{label} size goes up while live ({old[size_key]} → {new[size_key]})")
    if is_live(new, SAHI) and is_live(old, SAHI):
        added = int(new["SB_INDEX_SET"]) & ~int(old["SB_INDEX_SET"])
        if added:
            risky.append(f"SAHI BTST adds {sb_names(added)} while live")
    if risky and confirm != "LIVE" and not plan_report:
        fail("This places real orders: " + "; ".join(risky) + ". Type LIVE in the 'confirm' box and run again.")

    changes = []
    for name, (label, key, _, _, size_key) in BOTS.items():
        if old[key] != new[key]:
            changes.append(f"{label}: {'PAPER' if not is_live(old, name) else 'LIVE'} → "
                           f"{'LIVE' if is_live(new, name) else 'PAPER'}")
        if old[size_key] != new[size_key]:
            unit = "₹/buy" if name == ETF else "lots"
            changes.append(f"{label}: {old[size_key]} → {new[size_key]} {unit}")
    if old["ORB_TOL_PCT"] != new["ORB_TOL_PCT"]:
        changes.append(f"Opening-range tolerance: +{old['ORB_TOL_PCT']}% → +{new['ORB_TOL_PCT']}% ({ORB_BOTS})")
    if old["SB_INDEX_SET"] != new["SB_INDEX_SET"]:
        changes.append(f"SAHI BTST indices: {sb_names(old['SB_INDEX_SET'])} → {sb_names(new['SB_INDEX_SET'])}")
    if plan_report:            # paper controller: show the difference, save nothing
        lines = [f"📋 ₹30L PLAN ({preset.title()} lots), controller in PAPER: report only, nothing changed."]
        lines += (["It would change:"] + [f"• {c}" for c in changes] if changes else
                  ["Bot settings already match the plan."])
        if risky:
            lines += ["", "Real orders it would start or grow: " + "; ".join(risky) + "."]
        lines += ["", "To apply: set the repo variable PLAN30L_MODE to live, then run again with confirm LIVE.",
                  "", "Now (unchanged):", describe(old)]
        with open(a.out, "w") as f:
            f.write("".join(f"{k}={old[k]}\n" for k in OPTION_KEYS + (ETF_KEYS if any(k in stored for k in ETF_KEYS)
                                                                     else [])))
        with open(a.summary, "w") as f:
            f.write("\n".join(lines) + "\n")
        print("\n".join(lines))
        gh_out = os.environ.get("GITHUB_OUTPUT")
        if gh_out:
            with open(gh_out, "a") as f:
                f.write("changed=false\nsb_index_only=false\n" f"sb_index_set={old['SB_INDEX_SET']}\n")
        return
    changed = bool(changes)
    only_index = all(old[k] == new[k] for k in DEFAULTS if k != "SB_INDEX_SET")

    # Store every option-bot key (so v3 and v4 lots can never follow each other by accident), and the
    # ETF keys only once the workflow has set one (until then the EKD_PAPER_MODE repo variable rules).
    keep = OPTION_KEYS + (ETF_KEYS if any(k in stored for k in ETF_KEYS) or
                          any(new[k] != old[k] for k in ETF_KEYS) else [])
    with open(a.out, "w") as f:
        f.write("".join(f"{k}={new[k]}\n" for k in keep))

    lines = [f"📋 ₹30L plan ({preset.title()} lots) applied."] if preset and changed else []
    if changed:
        lines += ["⚙️ BOT SETTINGS CHANGED"] + [f"• {c}" for c in changes] + [""]
    else:
        lines += ["⚙️ BOT SETTINGS (no change)", ""]
    lines += ["Now:", describe(new)]
    if changed and is_live(new, ETF) and not is_live(old, ETF):
        lines += ["", "ETF going live: check DDPI is active and EKD_START_DATE is set (etf_dukan/README.md step 7)."]
    with open(a.summary, "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as f:
            f.write(f"changed={'true' if changed else 'false'}\n")
            # only the SAHI index choice changed: safe to apply on the VM in market hours (the bot reads it at 9:25)
            f.write(f"sb_index_only={'true' if changed and only_index else 'false'}\n")
            f.write(f"sb_index_set={new['SB_INDEX_SET']}\n")


if __name__ == "__main__":
    main()
