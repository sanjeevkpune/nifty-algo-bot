#!/usr/bin/env python3
"""Works out the new paper/live and size settings for the "Bot settings (paper/live, lots)" workflow.

The settings live in the VM's GCP metadata key "bot-settings" as KEY=VALUE lines (numbers only, no
secrets). On every boot, etf_dukan/setup_etf_dukan.sh writes them over the defaults that startup.sh
put in /etc/trade-config/config.env (option bots) and /etc/trade-config/etf_dukan.env (ETF bot).

Reads (environment):  CURRENT     the current bot-settings text ("" if never set)
                      EKD_META    the ekd-paper-mode metadata value (from the EKD_PAPER_MODE repo variable)
                      STRATEGY, MODE, LOTS, ETF_AMOUNT, SB_INDICES, CONFIRM   the workflow inputs
                      ORB_TOL     opening-range tolerance in % (whole number 0-25, "" = keep), stored as ORB_TOL_PCT
                      PLAN        "none" or a plan preset: ₹30L plan (plan30l/plan30l.py) or ₹40L Plan B
                                  (plan40l/plan40l.py: strategy mix ON with its lots + ETF ₹14,500 buys): every bot set
                                  as the plan says
                      MIX         "none" / MIX_ON / MIX_OFF: the strategy mix switch (mix12/mix12.py). ON sets every bot
                                  as the mix says (paper/live, lots) and MIX12_ON=1; OFF only MIX12_ON=0 (the mix bots open
                                  no new trades; open positions keep their exits). MIX12_ON is applied on a running VM at
                                  any time (the bots re-read it before each new trade).
                      MIX_PLAN    with MIX_ON only: lots per mix strategy, "s45=3,orb=4,mha=3,sb=2,ce3=5,pe3=5,ce5=5,
                                  b62=3,sbix=1" (0 = left out of the mix: MIX12_PAUSED bit, no new trades; "" = base plan)
                      PLAN_SETTINGS   the ₹40L Plan B settings to change, "KEY=VALUE;KEY=VALUE" (keys: PLAN_KEYS below;
                                  empty value = back to the default). Set from the dashboard's Live desk; stored in the
                                  same metadata text as the bot settings. No repo variables.
                      Plan mode   only "live" lets a plan change anything; otherwise ("paper", the default) the plan is a
                                  REPORT: what it would change, nothing saved. ₹40L Plan B: PLAN40L_MODE in the saved
                                  settings (dashboard switch). ₹30L plan: the PLAN30L_MODE repo variable.
                      (SB_INDICES: the SAHI BTST index choice, stored as SB_INDEX_SET = 1 NIFTY + 2 BANKNIFTY + 4 SENSEX)
Writes: --out FILE    the new bot-settings text
        --summary FILE   a plain-text report (also used as the Telegram message)
        GITHUB_OUTPUT    changed=true|false
Exits 1 (and changes nothing) on a bad input or a missing LIVE confirmation.
"""
import argparse
import datetime as dt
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
    "CE buy 3-min version E (AngelOne)": ("CE buy 3-min (version E)", "OB_CE3_PAPER_MODE", "0", "1", "OB_CE3_LOTS"),
    "PE buy 3-min V3 (AngelOne)": ("PE buy 3-min (V3)", "OB_PE3_PAPER_MODE", "0", "1", "OB_PE3_LOTS"),
    "CE buy 5-min best (AngelOne)": ("CE buy 5-min (best)", "OB_CE5_PAPER_MODE", "0", "1", "OB_CE5_LOTS"),
    "62.5 BTST option buying (AngelOne)": ("62.5 BTST option buying", "B62_PAPER_MODE", "0", "1", "B62_LOTS"),
}
ETF = "ETF ki Dukan (AngelOne)"
# The Dhan keys stay below only so settings saved before 2 Dec 2026 still parse; the Dhan bots are retired.
# What startup.sh / setup_etf_dukan.sh use when the workflow has never set a value.
DEFAULTS = {"PAPER_MODE": "1", "NUM_LOTS": "4", "DHAN_PAPER_MODE": "1", "DHAN_NUM_LOTS": "5",
            "DHAN_V4_LIVE": "0", "DHAN_V4_NUM_LOTS": "5", "EKD_PAPER_MODE": "1",
            "EKD_BUY_AMOUNT": "40000", "EKD_AVG_AMOUNT": "40000", "SNS_PAPER_MODE": "1", "SNS_LOTS": "5",
            "AO_V3_PAPER_MODE": "1", "AO_V3_NUM_LOTS": "5", "AO_V4_PAPER_MODE": "1", "AO_V4_NUM_LOTS": "5",
            "MHA_PAPER_MODE": "1", "MHA_LOTS": "5", "SB_PAPER_MODE": "1", "SB_LOTS": "1", "SB_INDEX_SET": "7",
            "S45_PAPER_MODE": "1", "S45_LOTS": "1", "ORB_PAPER_MODE": "1", "ORB_LOTS": "3",
            "ORB_TOL_PCT": "5", "OB_CE3_PAPER_MODE": "1", "OB_CE3_LOTS": "2", "OB_PE3_PAPER_MODE": "1",
            "OB_PE3_LOTS": "2", "OB_CE5_PAPER_MODE": "1", "OB_CE5_LOTS": "2", "B62_PAPER_MODE": "1", "B62_LOTS": "1",
            "MIX12_ON": "1", "MIX12_PAUSED": "0"}
OPTION_KEYS = ["PAPER_MODE", "NUM_LOTS", "DHAN_PAPER_MODE", "DHAN_NUM_LOTS", "DHAN_V4_LIVE", "DHAN_V4_NUM_LOTS",
               "SNS_PAPER_MODE", "SNS_LOTS", "AO_V3_PAPER_MODE", "AO_V3_NUM_LOTS", "AO_V4_PAPER_MODE", "AO_V4_NUM_LOTS",
               "MHA_PAPER_MODE", "MHA_LOTS", "SB_PAPER_MODE", "SB_LOTS", "SB_INDEX_SET", "S45_PAPER_MODE", "S45_LOTS",
               "ORB_PAPER_MODE", "ORB_LOTS", "ORB_TOL_PCT", "OB_CE3_PAPER_MODE", "OB_CE3_LOTS", "OB_PE3_PAPER_MODE",
               "OB_PE3_LOTS", "OB_CE5_PAPER_MODE", "OB_CE5_LOTS", "B62_PAPER_MODE", "B62_LOTS", "MIX12_ON", "MIX12_PAUSED"]
# keys a running VM may take at any time of day (the bots re-read them from config.env before acting)
RUNTIME_KEYS = ["SB_INDEX_SET", "MIX12_ON", "MIX12_PAUSED"]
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


# ₹40L Plan B settings (22 Dec 2026, user: a switch on the UI instead of repo variables). Saved as extra KEY=VALUE lines
# in the same metadata text. key: (label, kind, min, max, default, the Plan B value or None)
PLAN_KEYS = {
    "PLAN40L_MODE": ("Plan B controller", "mode", None, None, "paper", None),
    "PLAN40L_START_DATE": ("Plan start date", "date", None, None, "", None),
    "PLAN40L_WITHDRAW": ("Withdrawal a month", "rupees", 0, 1_000_000, "100000", "100000"),
    "PLAN40L_WITHDRAW_FROM_MONTH": ("First withdrawal in plan month", "int", 1, 60, "7", "7"),
    "PLAN40L_RESERVE_MONTHS": ("Months of withdrawals to keep spare", "int", 0, 24, "3", "3"),
    "PLAN40L_LIQUID_VALUE": ("Liquid fund value", "rupees", 0, 100_000_000, "900000", "900000"),
    "PLAN40L_CASH_KEEP": ("Cash never used for a withdrawal", "rupees", 0, 100_000_000, "0", "0"),
    "HM_PAPER_CAPITAL": ("Hilega-Milega paper capital", "rupees", 100_000, 100_000_000, "4000000", "1450000"),
    "HM_PAPER_SLOTS": ("Hilega-Milega slots", "int", 1, 50, "15", "15"),
    "EKD_WITHDRAWAL": ("ETF bot's own withdrawal a month", "rupees", 0, 1_000_000, "15000", "0"),
    "EKD_CAPITAL": ("ETF capital for new records", "rupees", 100_000, 100_000_000, "4000000", "1450000"),
    "EKD_START_DATE": ("ETF start date for new records", "date", None, None, "", None),
}


def plan_value(key, value):
    """A checked value for one Plan B setting. Raises ValueError with a message for the user."""
    if key not in PLAN_KEYS:
        raise ValueError(f"Unknown plan setting '{key}'.")
    label, kind, lo, hi, _, _ = PLAN_KEYS[key]
    v = str(value).strip()
    if kind == "mode":
        if v not in ("paper", "live"):
            raise ValueError(f"{label} must be paper or live.")
        return v
    if kind == "date":
        try:
            if dt.date.fromisoformat(v).isoformat() == v:
                return v
        except ValueError:
            pass
        raise ValueError(f"{label} must look like 2027-01-01 (got '{v}').")
    v = v.replace(",", "")
    if not (v.isascii() and v.isdigit()) or not lo <= int(v) <= hi:
        raise ValueError(f"{label} must be a whole number from {lo:,} to {hi:,} (got '{v}').")
    return str(int(v))


def parse_plan(text):
    """The Plan B settings in the saved text (bad or unknown lines are ignored)."""
    out = {}
    for line in (text or "").splitlines():
        k, _, v = line.strip().partition("=")
        if k in PLAN_KEYS:
            try:
                out[k] = plan_value(k, v)
            except ValueError:
                pass
    return out


def plan_changes(stored, text):
    """stored + "KEY=VALUE;KEY=VALUE" -> the new stored settings. An empty value removes the key (= default)."""
    new = dict(stored)
    for part in (text or "").split(";"):
        if not part.strip():
            continue
        k, eq, v = part.strip().partition("=")
        k = k.strip()
        if not eq:
            raise ValueError(f"Plan setting '{part.strip()}' needs KEY=VALUE.")
        if k in PLAN_KEYS and not v.strip():
            new.pop(k, None)
        else:
            new[k] = plan_value(k, v)
    return new


def plan_show(key, stored):
    kind, default = PLAN_KEYS[key][1], PLAN_KEYS[key][4]
    v = stored.get(key, default)
    if kind == "mode":
        return "LIVE (may change the bots)" if v == "live" else "report only"
    if not v:
        return "not set"
    return f"₹{int(v):,}" if kind == "rupees" else v


# plan choice -> (controller folder, preset). Only a controller in "live" mode changes anything; otherwise the plan is a
# report. ₹40L Plan B: PLAN40L_MODE in the saved settings. ₹30L plan: the PLAN30L_MODE repo variable.
PLAN_CHOICES = {"none": None, "₹30L plan: Start lots": ("plan30l", "start"), "₹30L plan: Full lots": ("plan30l", "full"),
                "₹40L Plan B: Start lots (mix as chosen)": ("plan40l", "start"),
                "₹40L Plan B: Full lots (about ₹1L a month)": ("plan40l", "full")}
PLAN_TITLE = {"plan30l": "₹30L plan", "plan40l": "₹40L Plan B"}
MIX_ON, MIX_OFF = "Strategy mix ON (set all bots as the mix says)", "Strategy mix OFF (no new trades)"
MIX_CHOICES = {"none": None, MIX_ON: True, MIX_OFF: False}


def mix_module():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "mix12", "mix12.py")
    spec = importlib.util.spec_from_file_location("mix12", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def plan_module(name="plan30l"):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", name, f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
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
    rows.append(f"Strategy mix switch: {'ON' if s['MIX12_ON'] != '0' else 'OFF (no new trades by the mix bots)'}")
    if s.get("MIX12_PAUSED", "0") not in ("", "0"):
        mm = mix_module()
        rows.append("Left out of the mix (no new trades): " + ", ".join(mm.BY_ID[i][2] for i in mm.paused_ids(s["MIX12_PAUSED"])))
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
    p_old = parse_plan(os.environ.get("CURRENT", ""))
    p_text = os.environ.get("PLAN_SETTINGS", "").strip()
    try:
        p_new = plan_changes(p_old, p_text)
    except ValueError as e:
        fail(str(e))
    p_lines = "".join(f"{k}={p_new[k]}\n" for k in PLAN_KEYS if k in p_new)

    plan_choice = os.environ.get("PLAN", "none").strip() or "none"
    if plan_choice not in PLAN_CHOICES:
        fail(f"Unknown plan '{plan_choice}'.")
    plan_ctl, preset = PLAN_CHOICES[plan_choice] or (None, None)
    if p_text and (preset or (os.environ.get("MIX", "none").strip() or "none") != "none"):
        fail("Change the plan settings on their own, not together with a plan or the strategy mix switch.")
    plan_report = False
    if preset:
        if mode != "keep as is" or lots or etf_amount or sb_choice != "keep as is" or orb_tol:
            fail("With a plan chosen, leave mode, lots, ETF amount, SAHI indices and ORB tolerance on keep / empty.")
        new = plan_module(plan_ctl).target_settings(old, preset)
        plan_mode = p_new.get("PLAN40L_MODE", "paper") if plan_ctl == "plan40l" else os.environ.get("PLAN30L_MODE", "")
        plan_report = plan_mode.strip().lower() != "live"
        strategy, mode = ALL, "keep as is"

    mix_choice = os.environ.get("MIX", "none").strip() or "none"
    if mix_choice not in MIX_CHOICES:
        fail(f"Unknown mix choice '{mix_choice}'.")
    mix_on = MIX_CHOICES[mix_choice]
    if mix_on is not None:
        if preset or mode != "keep as is" or lots or etf_amount or sb_choice != "keep as is" or orb_tol:
            fail("With the strategy mix switch, leave plan, mode, lots, ETF amount, SAHI indices and ORB tolerance on keep / empty.")
        mm = mix_module()
        plan_txt = os.environ.get("MIX_PLAN", "").strip()
        if plan_txt and not mix_on:
            fail("A mix plan (lots) goes with Strategy mix ON only.")
        try:
            mix_plan = mm.parse_plan(plan_txt) if plan_txt else None
        except ValueError as e:
            fail(str(e))
        new = mm.target_settings(old, on=mix_on, plan=mix_plan)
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
    if p_new.get("PLAN40L_MODE") == "live" and p_old.get("PLAN40L_MODE") != "live":
        risky.append("the ₹40L Plan B controller may then change the bots")
    if risky and confirm != "LIVE" and not plan_report:
        fail("This allows real orders: " + "; ".join(risky) + ". Type LIVE in the 'confirm' box and run again.")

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
    if old["MIX12_PAUSED"] != new["MIX12_PAUSED"]:
        mm = mix_module()
        changes.append("Left out of the strategy mix (no new trades): "
                       f"{', '.join(mm.BY_ID[i][2] for i in mm.paused_ids(old['MIX12_PAUSED'])) or 'none'} → "
                       f"{', '.join(mm.BY_ID[i][2] for i in mm.paused_ids(new['MIX12_PAUSED'])) or 'none'}")
    if old["MIX12_ON"] != new["MIX12_ON"]:
        changes.append(f"Strategy mix switch: {'ON' if old['MIX12_ON'] != '0' else 'OFF'} → "
                       f"{'ON' if new['MIX12_ON'] != '0' else 'OFF (no new trades; open positions keep their exits)'}")
    changes += [f"{PLAN_KEYS[k][0]}: {plan_show(k, p_old)} → {plan_show(k, p_new)}" for k in PLAN_KEYS
                if plan_show(k, p_old) != plan_show(k, p_new)]
    if plan_report:            # paper controller: show the difference, save nothing
        lines = [f"📋 {PLAN_TITLE[plan_ctl].upper()} ({preset.title()} lots), controller in PAPER: report only, "
                 "nothing changed."]
        lines += (["It would change:"] + [f"• {c}" for c in changes] if changes else
                  ["Bot settings already match the plan."])
        if risky:
            lines += ["", "Real orders it would start or grow: " + "; ".join(risky) + "."]
        lines += ["", "To apply: first switch the Plan B controller to LIVE (dashboard, Live desk, ₹40L Plan B)."
                  if plan_ctl == "plan40l" else
                  "To apply: set the repo variable PLAN30L_MODE to live, then run again with confirm LIVE.",
                  "", "Now (unchanged):", describe(old)]
        with open(a.out, "w") as f:
            f.write("".join(f"{k}={old[k]}\n" for k in OPTION_KEYS + (ETF_KEYS if any(k in stored for k in ETF_KEYS)
                                                                     else [])) + p_lines)
        with open(a.summary, "w") as f:
            f.write("\n".join(lines) + "\n")
        print("\n".join(lines))
        gh_out = os.environ.get("GITHUB_OUTPUT")
        if gh_out:
            with open(gh_out, "a") as f:
                f.write("changed=false\nsb_index_only=false\nruntime_changed=false\n"
                        f"sb_index_set={old['SB_INDEX_SET']}\nmix12_on={old['MIX12_ON']}\n"
                        f"mix12_paused={old['MIX12_PAUSED']}\n")
        return
    changed = bool(changes) or p_new != p_old
    only_index = p_new == p_old and all(old[k] == new[k] for k in DEFAULTS if k not in RUNTIME_KEYS)

    # Store every option-bot key (so v3 and v4 lots can never follow each other by accident), and the
    # ETF keys only once the workflow has set one (until then the EKD_PAPER_MODE repo variable rules).
    keep = OPTION_KEYS + (ETF_KEYS if any(k in stored for k in ETF_KEYS) or
                          any(new[k] != old[k] for k in ETF_KEYS) else [])
    with open(a.out, "w") as f:
        f.write("".join(f"{k}={new[k]}\n" for k in keep) + p_lines)

    lines = [f"📋 {PLAN_TITLE[plan_ctl]} ({preset.title()} lots) applied."] if preset and changed else []
    if mix_on is not None and changed:
        lines = ["🧩 STRATEGY MIX " + ("ON: every bot set as the mix says; new trades allowed." if mix_on else
                                       "OFF: the mix bots open no new trades (open positions keep their exits).")]
    if changed:
        lines += ["⚙️ BOT SETTINGS CHANGED"] + [f"• {c}" for c in changes] + [""]
    else:
        lines += ["⚙️ BOT SETTINGS (no change)", ""]
    lines += ["Now:", describe(new)]
    if p_new:
        lines += ["", "₹40L Plan B settings:"] + [f"{PLAN_KEYS[k][0]}: {plan_show(k, p_new)}" for k in PLAN_KEYS if k in p_new]
    if changed and is_live(new, ETF) and not is_live(old, ETF):
        lines += ["", "ETF going live: check DDPI is active and EKD_START_DATE is set (etf_dukan/README.md step 7)."]
    with open(a.summary, "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as f:
            f.write(f"changed={'true' if changed else 'false'}\n")
            # only runtime keys changed (SAHI index choice, mix switch): safe to apply on the VM in market hours
            f.write(f"sb_index_only={'true' if changed and only_index else 'false'}\n")
            f.write(f"sb_index_set={new['SB_INDEX_SET']}\n")
            f.write(f"mix12_on={new['MIX12_ON']}\n")
            f.write(f"mix12_paused={new['MIX12_PAUSED']}\n")
            f.write(f"runtime_changed={'true' if any(old[k] != new[k] for k in RUNTIME_KEYS) else 'false'}\n")


if __name__ == "__main__":
    main()
