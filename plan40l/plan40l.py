#!/usr/bin/env python3
"""
plan40l.py  --  the ₹40L "Plan B" as one controller: ETF ki Dukan + Hilega-Milega NIFTY 500 + the strategy mix
on pledged margin, with ₹1 lakh a month taken out from month 7.

The plan (19 Dec 2026, user; backtest HM_NIFTY500_Allocation_with_1L_Monthly_Withdrawal_v4.xlsx):
    ETF ki Dukan ₹14.5L (₹14,500 buys: the ETF pot is 100 parts) | Hilega-Milega NIFTY 500 best setup ₹14.5L
    liquid fund ₹9L, pledged (the "cash" half of the F&O margin) | ₹2L cash (option premium, withdrawals)
    Options: the strategy mix (mix12/). START = Plan A lots ("Mix as chosen", mix12 PLANS["base"]);
             FULL = "About ₹1 lakh a month" (mix12 PLANS["1l"]) after 2-3 months of live proof.
    Margin: pledged liquid fund (counts as cash for the 50% rule) + pledged ETF / HM holdings (the other half).
    Withdrawal: ₹1,00,000 a month from month 7. Taken FIRST from cash (option profits land there), THEN from the
    liquid fund above what the margin needs, and only THEN by selling ETF / Hilega-Milega (the larger pot first).
    Keep 3-4 months of withdrawals spare in the liquid fund.

Four parts:
 1. THE SWITCH: "Bot settings (paper/live, lots)" workflow, input "plan" = "₹40L Plan B: Start lots" / "Full lots".
    target_settings() = the strategy mix ON with that plan's lots (mix12.target_settings: 45-21 / ORB / MACD / SAHI
    live, option buyers keep their own paper/live, Adaptive / v3 / v4 / SnS paper) + ETF ₹14,500 per buy. The ETF
    bot's paper/live is never changed. The controller starts in PAPER: the workflow only REPORTS what it would
    change. It applies only when the repo variable PLAN40L_MODE is "live" AND confirm is LIVE.
 2. MORNING COVER CHECK (cron 08:32 IST Mon-Fri, tag # PLAN40L, read-only):
        python3 plan40l/plan40l.py check
    AngelOne funds (rmsLimit: cash + pledged collateral) against the margin of the bots live now, Plan B Start and
    Plan B Full: total, 50% cash rule (cash + pledged liquid fund after haircut), option premium in cash. Also the
    withdrawal reserve (cash-like money above the margin need, in months of withdrawals) and the setup gaps
    (ETF capital / buy size / own withdrawal, HM capital). A shortfall for "live now" or "Start" rings.
 3. DAY-END VALUE + MONTH-END WITHDRAWAL (cron 15:57 IST Mon-Fri, tag # PLAN40L):
        python3 plan40l/plan40l.py snapshot
    The value of each pot (ETF bot ledger, HM paper ledger, liquid fund, AngelOne cash + open MTM) goes to
    state/plan40l_values.csv and the V2 sheet tab "Plan40L". On the last trading day of a month from month 7 it
    works out the ₹1L withdrawal (cash -> liquid above margin -> sell the larger equity pot) and sends it to
    Telegram; the plan goes to state/plan40l_withdrawals.csv and the sheet. The money is moved by hand.
 4. STATUS for the dashboard (Live desk "₹40L Plan B" panel): state/plan40l_status.json, written by 2 and 3.

    python3 plan40l/plan40l.py report [--preset full]   what the switch would change now (print only)
    python3 plan40l/plan40l.py plan                     the plan, pots and lots (print only, no login)
    add --print to check / snapshot: print only: no Telegram, no sheet, nothing saved

Settings (config.env, all optional):
    PLAN40L_START_DATE    first day of the plan (YYYY-MM-DD; month 1). Empty = no withdrawal is ever due.
    PLAN40L_WITHDRAW (100000), PLAN40L_WITHDRAW_FROM_MONTH (7), PLAN40L_RESERVE_MONTHS (3)
    PLAN40L_LIQUID_VALUE (900000: used when no liquid fund is found in the AngelOne holdings),
    PLAN40L_LIQUID_SYMBOLS (LIQUIDBEES,LIQUIDCASE,LIQUIDIETF,LIQUID1,LIQUIDADD,LIQUIDSBI,LIQUIDSHRI: holdings counted
    as the liquid fund), PLAN40L_LIQUID_HAIRCUT (0.10), PLAN40L_LIQUID_IS_CASH (1; confirm with AngelOne),
    PLAN40L_CASH_KEEP (0: cash never used for a withdrawal), PLAN40L_OTHER_VALUE (0), PLAN40L_MARGIN_<id> per-lot
    margin / premium (ids as in mix12, plus v3 / v4 / sns / adaptive), PLAN40L_STATE_DIR, PLAN40L_SHEET_OFF.
"""
import argparse
import csv
import datetime as dt
import importlib.util
import json
import os
import sys
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
IST = ZoneInfo("Asia/Kolkata")
TAG = "🏦 ₹40L Plan B"
SHEET_TAB = "Plan40L"


def _env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _num(name, default):
    try:
        return float(_env(name, default))
    except (TypeError, ValueError):
        return float(default)


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def mix_module():
    return _load("mix12", os.path.join("mix12", "mix12.py"))


def bot_settings_module():
    return _load("bot_settings", os.path.join(".github", "scripts", "bot_settings.py"))


def L(x):
    """₹ in lakh, 2 decimals: 1450000 -> '₹14.50L'."""
    return f"₹{x / 1e5:.2f}L"


def R(x):
    return f"₹{x:,.0f}"


# ------------------------------------------------------------------ 1. the plan itself
POTS = {"etf": 1450000, "hm": 1450000, "liquid": 900000, "cash": 200000}      # ₹40L in all
POT_NAME = {"etf": "ETF ki Dukan", "hm": "Hilega-Milega NIFTY 500", "liquid": "Liquid fund (pledged)",
            "cash": "Cash at AngelOne"}
ETF_BUY = str(POTS["etf"] // 100)          # 14,500: the ETF pot is 100 parts (new and averaging buys)
PRESETS = {"start": "base", "full": "1l"}  # Plan B preset -> mix12 plan id
PRESET_NAME = {"start": "Start: Plan A lots (mix as chosen)", "full": "Full: about ₹1 lakh a month"}
# Settings the plan wants outside bot-settings (repo variables / config.env). Reported, never changed here.
SETUP = [  # (file, key, wanted, what); set through the repo variable PLAN40L_SETTINGS (see README)
    ("conf", "EKD_WITHDRAWAL", "0", "ETF bot's own monthly withdrawal (the plan takes ₹1L for the whole account)"),
    ("conf", "HM_PAPER_CAPITAL", "1450000", "Hilega-Milega capital"),
]
ETF_ENV = "/etc/trade-config/etf_dukan.env"
CONF_ENV = "/etc/trade-config/config.env"


def mix_plan(preset):
    preset = preset.lower()
    if preset not in PRESETS:
        raise ValueError(f"unknown preset '{preset}'")
    return mix_module().PLANS[PRESETS[preset]]


def target_settings(old, preset="start"):
    """old: effective bot settings -> what Plan B wants: the strategy mix ON with the preset's lots + ETF ₹ per buy.
    The ETF bot keeps its paper/live; the option buyers keep theirs (mix12 rule)."""
    p = mix_plan(preset)
    new = mix_module().target_settings(old, on=True, plan={"lots": dict(p["lots"]), "sbix": p["sbix"]})
    new["EKD_BUY_AMOUNT"] = new["EKD_AVG_AMOUNT"] = ETF_BUY
    return new


# ------------------------------------------------------------------ 2. margin need and cover
# Per lot: most margin (sellers) or premium (buyers) one lot needed on a day in the backtest (mix12.PER_LOT_PEAK),
# plus the four intraday sellers outside the mix (live record estimates, as in plan30l). Override PLAN40L_MARGIN_<id>.
SELLERS = {  # id: (lots key, mode key, ₹ per lot)
    "s45": ("S45_LOTS", "S45_PAPER_MODE", 219954), "orb": ("ORB_LOTS", "ORB_PAPER_MODE", 81508),
    "mha": ("MHA_LOTS", "MHA_PAPER_MODE", 70000), "v4": ("AO_V4_NUM_LOTS", "AO_V4_PAPER_MODE", 160000),
    "v3": ("AO_V3_NUM_LOTS", "AO_V3_PAPER_MODE", 150000), "sns": ("SNS_LOTS", "SNS_PAPER_MODE", 150000),
    "adaptive": ("NUM_LOTS", "PAPER_MODE", 150000)}
BUYERS = {  # id: (lots key, mode key, ₹ premium per lot); SAHI is per index
    "ce3": ("OB_CE3_LOTS", "OB_CE3_PAPER_MODE", 17872), "pe3": ("OB_PE3_LOTS", "OB_PE3_PAPER_MODE", 14619),
    "ce5": ("OB_CE5_LOTS", "OB_CE5_PAPER_MODE", 17810), "b62": ("B62_LOTS", "B62_PAPER_MODE", 13387)}
SAHI_PER_INDEX = {1: ("sb_nifty", 16262), 2: ("sb_banknifty", 15914), 4: ("sb_sensex", 12000)}
MIX_BIT = {"s45": 1, "orb": 2, "mha": 4, "sb": 8, "ce3": 16, "pe3": 32, "ce5": 64, "b62": 128}
SHORT = {"s45": "45-21", "orb": "ORB", "mha": "MACD", "v4": "v4", "v3": "v3", "sns": "SnS", "adaptive": "Adaptive",
         "ce3": "CE3", "pe3": "PE3", "ce5": "CE5", "b62": "62.5", "sb": "SAHI"}


def _int(s, k):
    try:
        return int(str(s.get(k) or 0))
    except ValueError:
        return 0


def need(settings):
    """-> (selling margin ₹, option premium ₹ (cash), text) for what is LIVE in `settings` and not left out of
    the mix (MIX12_PAUSED bit / mix switched OFF)."""
    paused = _int(settings, "MIX12_PAUSED")
    mix_off = str(settings.get("MIX12_ON", "1")) == "0"

    def out(sid):
        return sid in MIX_BIT and (mix_off or paused & MIX_BIT[sid])
    sell, prem, parts = 0.0, 0.0, []
    for sid, (lk, mk, per) in SELLERS.items():
        if settings.get(mk) == "0" and not out(sid) and _int(settings, lk):
            n = _int(settings, lk)
            sell += n * _num(f"PLAN40L_MARGIN_{sid}", per)
            parts.append(f"{SHORT[sid]} {n}")
    for sid, (lk, mk, per) in BUYERS.items():
        if settings.get(mk) == "0" and not out(sid) and _int(settings, lk):
            n = _int(settings, lk)
            prem += n * _num(f"PLAN40L_MARGIN_{sid}", per)
            parts.append(f"{SHORT[sid]} {n}")
    if settings.get("SB_PAPER_MODE") == "0" and not out("sb") and _int(settings, "SB_LOTS"):
        n, ix = _int(settings, "SB_LOTS"), _int(settings, "SB_INDEX_SET")
        k = 0
        for bit, (pid, per) in SAHI_PER_INDEX.items():
            if ix & bit:
                prem += n * _num(f"PLAN40L_MARGIN_{pid}", per)
                k += 1
        if k:
            parts.append(f"SAHI {n}x{k} idx")
    return sell, prem, ", ".join(parts) or "no live option bot"


def cover(funds, sell, prem, liquid):
    """funds {cash, collateral}; liquid = liquid fund ₹ (market value). -> dict with ok, problems, spare."""
    cash, coll = funds["cash"], funds["collateral"]
    h = _num("PLAN40L_LIQUID_HAIRCUT", 0.10)
    liq_h = liquid * (1 - h) if _env("PLAN40L_LIQUID_IS_CASH", "1") != "0" else 0.0
    if coll:
        liq_h = min(liq_h, coll)                  # it can only count once it is pledged
    probs = []
    if cash + coll < sell + prem:
        probs.append(f"total short {R(sell + prem - cash - coll)} (have {R(cash + coll)}, need {R(sell + prem)})")
    half = 0.5 * sell + prem
    if cash + liq_h < half:
        probs.append(f"50% cash rule short {R(half - cash - liq_h)} (cash + pledged liquid {R(cash + liq_h)}, "
                     f"need {R(half)})")
    if cash < prem:
        probs.append(f"option premium needs {R(prem)} cash, have {R(cash)}")
    spare = cash + liq_h - half                   # cash-like money the margin does not need
    return {"ok": not probs, "problems": probs, "spare": spare, "half": half, "liquid_h": liq_h,
            "text": f"need {L(sell)} margin + {L(prem)} premium"}


def _f(d, k):
    try:
        return float(str(d.get(k) or 0).replace(",", ""))
    except ValueError:
        return 0.0


def read_funds(smart):
    d = (smart.rmsLimit() or {}).get("data") or {}
    if not d:
        raise RuntimeError("rmsLimit gave no data")
    return {"cash": _f(d, "availablecash"), "collateral": _f(d, "collateral"), "net": _f(d, "net"),
            "used": _f(d, "utiliseddebits"), "mtm": _f(d, "m2munrealized")}


# ------------------------------------------------------------------ pots (account value)
def liquid_symbols():
    return {s.strip().upper() for s in _env("PLAN40L_LIQUID_SYMBOLS", "LIQUIDBEES,LIQUIDCASE,LIQUIDIETF,LIQUID1,"
                                                                     "LIQUIDADD,LIQUIDSBI,LIQUIDSHRI").replace("+", ",").split(",")
            if s.strip()}


def liquid_from_holdings(rows):
    """AngelOne holding rows -> ₹ of the liquid fund held (None when none of PLAN40L_LIQUID_SYMBOLS is held)."""
    syms, tot, found = liquid_symbols(), 0.0, False
    for r in rows or []:
        sym = str(r.get("tradingsymbol") or "").upper().replace("-EQ", "").replace("-BE", "")
        if sym in syms:
            found = True
            tot += _f(r, "quantity") * _f(r, "ltp")
    return tot if found else None


def _read_env(path):
    out = {}
    try:
        with open(path) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k and not k.startswith("#"):
                    out[k.replace("export ", "").strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def etf_state_path():
    mode = "paper" if _read_env(ETF_ENV).get("EKD_PAPER_MODE", os.environ.get("EKD_PAPER_MODE", "1")) != "0" else "live"
    return _env("PLAN40L_ETF_STATE", os.path.join(REPO, "etf_dukan", "state", f"{mode}_state.json"))


def hm_state_path():
    return _env("PLAN40L_HM_STATE", _env("HM_PAPER_STATE", os.path.join(REPO, "hilega_milega", "state",
                                                                         "paper_state.json")))


def ledger_value(state, last_keys=("last", "last_px", "ltp", "entry_px")):
    """A bot ledger ({cash, positions: {sym: {qty, last...}}}) -> ₹ (None when there is no ledger)."""
    if not state:
        return None
    v = float(state.get("cash") or 0)
    for p in (state.get("positions") or {}).values():
        px = next((float(p[k]) for k in last_keys if p.get(k) not in (None, "")), 0.0)
        v += float(p.get("qty") or 0) * px
    return v


def pots(funds, holding_rows=None, etf_state=None, hm_state=None):
    """-> {etf, hm, liquid, cash, mtm, other, total, liquid_src, notes}."""
    notes = []
    etf = ledger_value(etf_state if etf_state is not None else _json(etf_state_path()))
    hm = ledger_value(hm_state if hm_state is not None else _json(hm_state_path()))
    if etf is None:
        etf, _ = 0.0, notes.append("ETF bot ledger not found")
    if hm is None:
        hm, _ = 0.0, notes.append("Hilega-Milega paper ledger not found")
    liq = liquid_from_holdings(holding_rows)
    src = "AngelOne holdings"
    if liq is None:
        liq, src = _num("PLAN40L_LIQUID_VALUE", POTS["liquid"]), "PLAN40L_LIQUID_VALUE"
    out = {"etf": round(etf), "hm": round(hm), "liquid": round(liq), "cash": round(funds["cash"]),
           "mtm": round(funds.get("mtm", 0)), "other": round(_num("PLAN40L_OTHER_VALUE", 0))}
    out["total"] = sum(out.values())
    out["liquid_src"], out["notes"] = src, notes
    return out


def holdings(smart):
    try:
        return ((smart.holding() or {}).get("data")) or []
    except Exception:
        return []


# ------------------------------------------------------------------ 3. withdrawal
def month_no(today, start):
    """Plan month of `today` (the start month is month 1); 0 before the start / no start date."""
    if not start or today < start:
        return 0
    return (today.year * 12 + today.month) - (start.year * 12 + start.month) + 1


def start_date():
    v = _env("PLAN40L_START_DATE")
    try:
        return dt.date.fromisoformat(v) if v else None
    except ValueError:
        return None


def withdrawal_plan(amount, funds, liquid, sell, prem, etf_value, hm_value):
    """The order the plan takes money out in: cash (above option premium + PLAN40L_CASH_KEEP and within what the
    50% rule leaves spare) -> liquid fund above the margin need (₹ redeemed; each ₹ redeemed lowers the cash-like
    cover by 1 - haircut) -> sell the larger equity pot (ETF / HM). -> dict of ₹ amounts + notes."""
    c = cover(funds, sell, prem, liquid)
    h = _num("PLAN40L_LIQUID_HAIRCUT", 0.10)
    spare = max(0.0, c["spare"])
    cash_free = max(0.0, funds["cash"] - prem - _num("PLAN40L_CASH_KEEP", 0))
    take_cash = min(amount, cash_free, spare)
    left = amount - take_cash
    spare -= take_cash
    liq_free = min(liquid, spare / (1 - h)) if (1 - h) > 0 and c["liquid_h"] > 0 else 0.0
    take_liq = min(left, max(0.0, liq_free))
    left -= take_liq
    take_etf = take_hm = 0.0
    if left > 0:                                  # sell equity: bring the larger pot down first, then split
        e, m = max(etf_value, 0.0), max(hm_value, 0.0)
        gap = abs(e - m)
        first = min(left, gap)
        if e >= m:
            take_etf += first
        else:
            take_hm += first
        rest = left - first
        take_etf += rest / 2
        take_hm += rest / 2
    plan = {"amount": round(amount), "cash": round(take_cash), "liquid": round(take_liq), "etf": round(take_etf),
            "hm": round(take_hm)}
    plan["spare_after"] = round(spare - take_liq * (1 - h))
    return plan


def withdrawal_text(plan, month, today):
    lines = [f"{TAG}: 💸 withdrawal for {today:%B %Y} (plan month {month}): {R(plan['amount'])}"]
    steps = [("cash", "from AngelOne cash (option profits)"), ("liquid", "redeem from the liquid fund (unpledge first)"),
             ("etf", "sell ETF ki Dukan holdings (then: python3 etf_dukan/etf_dukan_bot.py withdraw <₹>)"),
             ("hm", "sell Hilega-Milega holdings (top-ranked last: sell the weakest)")]
    n = 1
    for k, what in steps:
        if plan[k]:
            lines.append(f"{n}. {R(plan[k])} {what}")
            n += 1
    if plan["etf"] or plan["hm"]:
        lines.append("⚠️ Cash and spare liquid fund were not enough: equity has to be sold this month. "
                     "Check the option bots and think about cutting the withdrawal.")
    lines.append(f"Spare cash-like money after this (above the margin need): {R(plan['spare_after'])} "
                 f"= {plan['spare_after'] / max(1, plan['amount']):.1f} months of withdrawals.")
    lines.append("Move the money by hand; the bots do not withdraw anything.")
    return "\n".join(lines)


# ------------------------------------------------------------------ status / records
def state_dir():
    return _env("PLAN40L_STATE_DIR", os.path.join(REPO, "state"))


def _path(name):
    return os.path.join(state_dir(), name)


VALUE_COLS = ["date", "month", "etf", "hm", "liquid", "cash", "mtm", "other", "total"]
WD_COLS = ["date", "month", "amount", "cash", "liquid", "etf", "hm", "spare_after"]


def append_csv(name, cols, row):
    path = _path(name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = []
    try:
        with open(path, newline="") as f:
            rows = [r for r in csv.DictReader(f) if r.get("date") != row["date"]]
    except OSError:
        pass
    rows.append({k: row.get(k, "") for k in cols})
    rows.sort(key=lambda r: r["date"])
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def read_csv(name):
    try:
        with open(_path(name), newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def save_status(update):
    path = _path("plan40l_status.json")
    st = _json(path) or {}
    st.update(update)
    st["updated"] = dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1, default=str)
    os.replace(tmp, path)


def static_info():
    """The plan itself, for the dashboard and `plan` (no login)."""
    mm = mix_module()
    out = {"pots": POTS, "pot_names": POT_NAME, "etf_buy": int(ETF_BUY),
           "withdraw": _num("PLAN40L_WITHDRAW", 100000), "from_month": int(_num("PLAN40L_WITHDRAW_FROM_MONTH", 7)),
           "reserve_months": _num("PLAN40L_RESERVE_MONTHS", 3), "start_date": _env("PLAN40L_START_DATE", ""),
           "mode": _env("PLAN40L_MODE", "paper"), "presets": {}}
    for pid, mid in PRESETS.items():
        p = mm.PLANS[mid]
        out["presets"][pid] = {"name": PRESET_NAME[pid], "lots": p["lots"], "sbix": p["sbix"],
                               "backtest": p.get("backtest", {})}
    out["backtest"] = {"window": "Jan 2022 - Oct 2026, monthly, options 0.5% slippage, 31.2% tax on option profit",
                       "no_withdrawal": {"cagr": 24.0, "end": 11300000, "dd_month_end": -7.9},
                       "with_1l": {"taken": 5200000, "end": 6020000, "low": 3960000, "worst_rolling_end": 4150000,
                                   "paid_from": {"options_cash": 3900000, "liquid": 400000, "equity": 900000}}}
    return out


def setup_gaps(etf_state=None):
    """Settings outside bot-settings that do not match the plan yet: [(what, now, wanted)]."""
    envs = {"etf": _read_env(ETF_ENV), "conf": _read_env(CONF_ENV)}
    defaults = {"EKD_WITHDRAWAL": "15000", "HM_PAPER_CAPITAL": "4000000"}
    gaps = []
    for src, key, want, what in SETUP:
        now = os.environ.get(key) or envs["etf"].get(key) or envs[src].get(key) or defaults.get(key, "")
        if str(now).replace(",", "").split(".")[0] != want:
            gaps.append((what, now or "not set", want))
    st = etf_state if etf_state is not None else _json(etf_state_path())
    dep = float((st or {}).get("deposited") or 0)
    if st and abs(dep - POTS["etf"]) > 1:
        gaps.append(("ETF bot ledger capital (start the ledger again with init --capital 1450000 before going live)",
                     f"{dep:,.0f}", f"{POTS['etf']:,}"))
    return gaps


# ------------------------------------------------------------------ check text
def all_live(settings):
    """The plan's end state: the option buyers live too (they start in paper), so their premium is counted."""
    s = dict(settings)
    for _, mk, _ in BUYERS.values():
        s[mk] = "0"
    return s


def check_text(funds, saved, liquid, today=None, gaps=None):
    """-> (alert?, message, status dict)."""
    today = today or dt.datetime.now(IST).date()
    wd = _num("PLAN40L_WITHDRAW", 100000)
    want_months = _num("PLAN40L_RESERVE_MONTHS", 3)
    lines = [f"{TAG}: margin cover {today:%a %d-%b}",
             f"Funds: cash {R(funds['cash'])}, pledged collateral {R(funds['collateral'])} "
             f"(free now {R(funds['net'])}, in use {R(funds['used'])}); liquid fund {L(liquid)}"]
    alert, rows = False, {}
    for key, name, sett, rings in (("now", "Live now", saved, True),
                                   ("start", "Plan B Start", all_live(target_settings(saved, "start")), True),
                                   ("full", "Plan B Full", all_live(target_settings(saved, "full")), False)):
        sell, prem, who = need(sett)
        c = cover(funds, sell, prem, liquid)
        months = c["spare"] / wd if wd else 0
        rows[key] = {"sell": round(sell), "prem": round(prem), "ok": c["ok"], "problems": c["problems"],
                     "spare": round(c["spare"]), "reserve_months": round(months, 1), "who": who}
        res = f"spare {R(c['spare'])} = {months:.1f} months of withdrawals"
        if c["ok"]:
            lines.append(f"✅ {name} ({who}): covered, {c['text']}; {res}")
        else:
            lines.append(f"{'⚠️' if rings else 'ℹ️'} {name} ({who}): {c['text']}; " + "; ".join(c["problems"]))
            alert = alert or rings
        if key == "now" and c["ok"] and months < want_months:
            lines.append(f"ℹ️ Withdrawal reserve below {want_months:g} months: top up the liquid fund from option "
                         "profits before stepping up lots.")
    full = rows["full"]
    rows["full_ready"] = full["ok"] and full["reserve_months"] >= want_months
    lines.append("Full lots: " + ("money side ready (cover + reserve). Step up only after 2-3 months of live proof."
                                  if rows["full_ready"] else
                                  f"not yet: needs the Full margin covered AND {want_months:g} months of withdrawals "
                                  "spare (top up the liquid fund)."))
    gaps = setup_gaps() if gaps is None else gaps
    if gaps:
        lines.append("Setup still to match the plan: " + "; ".join(f"{w}: {n} → {v}" for w, n, v in gaps))
    if alert:
        lines.append("Add cash or pledge more liquid fund before the bots enter, or cut lots in Bot settings.")
    status = {"cover": rows, "funds": {k: round(v) for k, v in funds.items()}, "liquid": round(liquid),
              "gaps": [{"what": w, "now": n, "want": v} for w, n, v in gaps], "check_day": today.isoformat()}
    return alert, "\n".join(lines), status


# ------------------------------------------------------------------ sheet
SHEET_HEAD = ["Date", "Plan month", "ETF ₹", "HM ₹", "Liquid ₹", "Cash ₹", "Open MTM ₹", "Other ₹", "Total ₹",
              "Margin need ₹", "Premium ₹", "Spare cash-like ₹", "Reserve months", "Withdrawal ₹", "From cash ₹",
              "From liquid ₹", "From ETF ₹", "From HM ₹", "Note"]


def sheet_row(day, month, p, sell, prem, spare, wplan, note=""):
    w = wplan or {}
    wd = _num("PLAN40L_WITHDRAW", 100000)
    return [day.isoformat(), month, p["etf"], p["hm"], p["liquid"], p["cash"], p["mtm"], p["other"], p["total"],
            round(sell), round(prem), round(spare), round(spare / wd, 1) if wd else "", w.get("amount", ""),
            w.get("cash", ""), w.get("liquid", ""), w.get("etf", ""), w.get("hm", ""), note]


def write_sheet(row):
    """Append (or replace today's) row in the V2 sheet tab 'Plan40L'. Quiet on any problem (returns False)."""
    sid = _env("GSHEET_ID_V2")
    sa = _env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
    if _env("PLAN40L_SHEET_OFF", "0") == "1" or not sid or not os.path.exists(sa):
        return False
    try:
        sys.path.insert(0, REPO)
        import gsheet_client
        sh = gsheet_client.service_account(sa).open_by_key(sid)
        try:
            ws = sh.worksheet(SHEET_TAB)
        except Exception:
            ws = sh.add_worksheet(title=SHEET_TAB, rows=400, cols=len(SHEET_HEAD))
            ws.update(range_name="A1", values=[SHEET_HEAD])
        dates = ws.col_values(1)
        if row[0] in dates:
            r = dates.index(row[0]) + 1
            ws.update(range_name=f"A{r}", values=[row], value_input_option="USER_ENTERED")
        else:
            ws.append_row(row, value_input_option="USER_ENTERED")
        return True
    except Exception as e:
        print(f"sheet write skipped: {str(e)[:160]}")
        return False


# ------------------------------------------------------------------ plumbing
def saved_settings():
    """The saved Bot settings (VM metadata 'bot-settings'), as effective values."""
    import urllib.request
    bs = bot_settings_module()

    def meta(key):
        req = urllib.request.Request(f"http://metadata.google.internal/computeMetadata/v1/instance/attributes/{key}",
                                     headers={"Metadata-Flavor": "Google"})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                return r.read().decode()
        except Exception:
            return ""
    text = _env("PLAN40L_BOT_SETTINGS_TEXT") or meta("bot-settings")
    return bs.effective(bs.parse(text), meta("ekd-paper-mode"))


def report(saved, preset):
    new = target_settings(saved, preset)
    diff = [f"• {k}: {saved.get(k)} → {new[k]}" for k in sorted(new) if saved.get(k) != new[k]]
    head = f"{TAG} ({PRESET_NAME[preset]}), controller mode {_env('PLAN40L_MODE', 'paper').upper()}"
    return head + ("\nWould change:\n" + "\n".join(diff) if diff else "\nBot settings already match the plan.")


def plan_text():
    s = static_info()
    lines = [f"{TAG}: ₹40L in four pots"]
    lines += [f"• {POT_NAME[k]}: {L(v)}" for k, v in POTS.items()]
    lines.append(f"ETF buys {R(s['etf_buy'])} (new and averaging). Withdrawal {R(s['withdraw'])} a month from month "
                 f"{s['from_month']} (start date: {s['start_date'] or 'not set'}). Controller mode: {s['mode'].upper()}")
    mm = mix_module()
    for pid, p in s["presets"].items():
        lines.append(f"{p['name']}: {mm.plan_text(p)}")
    return "\n".join(lines)


def holidays():
    sys.path.insert(0, REPO)
    try:
        import market_events
        return set(market_events.holidays())
    except Exception:
        return set()


def is_last_trading_day(day, hols=None):
    hols = holidays() if hols is None else hols
    nxt = day + dt.timedelta(days=1)
    while nxt.weekday() >= 5 or nxt in hols:
        nxt += dt.timedelta(days=1)
    return nxt.month != day.month


def tg(text, loud=None):
    sys.path.insert(0, REPO)
    import notify
    notify.send("", text, loud=loud)


def connect():
    sys.path.insert(0, REPO)
    import ao_session
    return ao_session.connect("plan40l", log=lambda m: print(m, flush=True))


def snapshot(smart, funds, saved, today, dry=False, hols=None):
    """Day-end value + (month end, from month 7) the withdrawal plan. -> (message or None, loud)."""
    rows = holdings(smart)
    p = pots(funds, rows)
    sell, prem, _ = need(saved)
    c = cover(funds, sell, prem, p["liquid"])
    start = start_date()
    m = month_no(today, start)
    print(f"{today}: plan month {m}, pots {json.dumps({k: p[k] for k in VALUE_COLS[2:]})} "
          f"(liquid from {p['liquid_src']})")
    wplan, msg = None, None
    if is_last_trading_day(today, hols) and m:
        if m >= int(_num("PLAN40L_WITHDRAW_FROM_MONTH", 7)):
            wplan = withdrawal_plan(_num("PLAN40L_WITHDRAW", 100000), funds, p["liquid"], sell, prem, p["etf"], p["hm"])
            msg = withdrawal_text(wplan, m, today)
        else:
            left = int(_num("PLAN40L_WITHDRAW_FROM_MONTH", 7)) - m
            msg = (f"{TAG}: month {m} done, account {L(p['total'])}. No withdrawal yet: the first one is due at the "
                   f"end of month {m + left} ({left} month{'s' if left != 1 else ''} to go).")
    if not dry:
        append_csv("plan40l_values.csv", VALUE_COLS, {"date": today.isoformat(), "month": m,
                                                       **{k: p[k] for k in VALUE_COLS[2:]}})
        if wplan:
            append_csv("plan40l_withdrawals.csv", WD_COLS, {"date": today.isoformat(), "month": m, **wplan})
        save_status({"pots": {k: p[k] for k in VALUE_COLS[2:]}, "liquid_src": p["liquid_src"], "notes": p["notes"],
                     "month": m, "snapshot_day": today.isoformat(), "last_withdrawal": wplan,
                     "spare_now": round(c["spare"])})
        write_sheet(sheet_row(today, m, p, sell, prem, c["spare"], wplan, "; ".join(p["notes"])))
    return msg, bool(wplan and (wplan["etf"] or wplan["hm"])) or bool(wplan)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "snapshot", "report", "plan"])
    ap.add_argument("--preset", default="start", choices=list(PRESETS))
    ap.add_argument("--print", dest="dry", action="store_true", help="print only: no Telegram, sheet or saving")
    a = ap.parse_args(argv)
    today = dt.datetime.now(IST).date()

    if a.cmd == "plan":
        print(plan_text())
        return 0
    if a.cmd == "report":
        print(report(saved_settings(), a.preset))
        return 0
    if today.weekday() >= 5 or today in holidays():
        print(f"{today}: market closed, nothing to do.")
        return 0
    try:
        smart = connect()
        funds = read_funds(smart)
    except Exception as e:
        msg = f"{TAG}: ⚠️ could not read AngelOne funds ({str(e)[:120]}); {a.cmd} skipped today."
        print(msg)
        if not a.dry:
            tg(msg)
        return 1
    saved = saved_settings()
    if a.cmd == "check":
        liq = liquid_from_holdings(holdings(smart))
        liq = _num("PLAN40L_LIQUID_VALUE", POTS["liquid"]) if liq is None else liq
        alert, msg, status = check_text(funds, saved, liq, today)
        print(msg)
        if not a.dry:
            save_status(status)
            tg(msg, loud=alert)
        return 0
    msg, loud = snapshot(smart, funds, saved, today, dry=a.dry)
    if msg:
        print(msg)
        if not a.dry:
            tg(msg, loud=loud)
    return 0


if __name__ == "__main__":
    sys.exit(main())
