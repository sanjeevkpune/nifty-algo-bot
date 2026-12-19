#!/usr/bin/env python3
"""
mix12.py  --  "Your mix" as one switch (18 Dec 2026, user): the strategy combination the user picked, ON or OFF.

The combination (backtest Jan 2020 - Oct 2026, 0.5% slippage, all charges, user's lots; the four intraday
sellers are in PAPER, so the money side is these 9 books):
    45-21 DTE strangle 2 lots, ORB Retest 2 lots, MACD HA 2 lots                     (option selling, LIVE)
    CE buy 3-min (version E), PE buy 3-min (V3), CE buy 5-min (best) 2 lots each     (option buying, option_buy/)
    SAHI BTST 1 lot NIFTY + 1 lot BANKNIFTY (SB_INDEX_SET 3)                         (option buying, sahi_btst/)
    62.5 BTST (base rules) 1 lot NIFTY                                               (option buying, btst625/)
    Adaptive Strangle, Lemonn v3, Lemonn v4, Sunshine & Sunset 3 lots each           PAPER (user's choice)
The 4 new option-buying bots start in PAPER (user, 18 Dec 2026: "Paper first, live later"): NEW_BUYERS_MODE.

Three parts:
 1. PLAN + ON: the "Bot settings (paper/live, lots)" workflow input "mix" = ON, with "mix_plan" (lots per mix
    strategy, e.g. "s45=3,orb=4,mha=3,sb=2,ce3=5,pe3=5,ce5=5,b62=3,sbix=1"; empty = the base plan), sets the four
    sellers paper at 3 lots, gives each mix strategy its lots (45-21 / ORB / MACD / SAHI also LIVE; the option
    buyers keep their own paper/live) and MIX12_ON=1 (target_settings). A strategy at 0 lots is left OUT: its bit
    in MIX12_PAUSED stops its new trades. Ready-made plans: PLANS["base"] (18 Dec) and PLANS["1l"] (~Rs1L/month,
    19 Dec). Lots and paper/live take effect when each bot next starts (like every Bot settings change).
 2. OFF: "mix" = OFF sets only MIX12_ON=0. MIX12_ON and MIX12_PAUSED are written into the running VM's config.env
    at once, at any time of day.
 3. RUNTIME GATE: every bot of the mix calls paused(bot) before it OPENS a new trade. paused() reads MIX12_ON and
    MIX12_PAUSED from /etc/trade-config/config.env each time, so a change stops new entries within a minute.
    Positions already open are still managed and exited by their normal rules. Bots outside the mix are never
    affected. Keys not set = ON, nothing left out (so nothing changes until the switch is used).

    python3 mix12/mix12.py status       print the switch and the preset
"""
import os
import sys

CONFIG_ENV = os.environ.get("MIX12_CONFIG_ENV", "/etc/trade-config/config.env")
KEY = "MIX12_ON"

PAUSE_KEY = "MIX12_PAUSED"   # bitmask of mix strategies left OUT of the mix (no new trades), runtime like MIX12_ON

# The mix's strategies: dashboard id, the name each bot passes to paused(), label, lots key, mode key, pause bit.
STRATS = [
    ("s45", "strangle_45_21", "45-21 DTE strangle", "S45_LOTS", "S45_PAPER_MODE", 1),
    ("orb", "orb_retest", "ORB Retest", "ORB_LOTS", "ORB_PAPER_MODE", 2),
    ("mha", "macd_ha", "MACD HA", "MHA_LOTS", "MHA_PAPER_MODE", 4),
    ("sb", "sahi_btst", "SAHI BTST", "SB_LOTS", "SB_PAPER_MODE", 8),
    ("ce3", "ob_ce3", "CE buy 3-min (version E)", "OB_CE3_LOTS", "OB_CE3_PAPER_MODE", 16),
    ("pe3", "ob_pe3", "PE buy 3-min (V3)", "OB_PE3_LOTS", "OB_PE3_PAPER_MODE", 32),
    ("ce5", "ob_ce5", "CE buy 5-min (best)", "OB_CE5_LOTS", "OB_CE5_PAPER_MODE", 64),
    ("b62", "btst625", "62.5 BTST", "B62_LOTS", "B62_PAPER_MODE", 128),
]
BY_ID = {x[0]: x for x in STRATS}
MEMBERS = {x[1]: x[2] for x in STRATS}          # bot name -> label
BIT_OF_BOT = {x[1]: x[5] for x in STRATS}
LIVE_WHEN_ON = ("s45", "orb", "mha", "sb")      # the mix's option sellers + SAHI go LIVE when the mix is switched ON
MAX_LOTS = 10

NEW_BUYERS_MODE = "1"      # the 4 new option-buying bots start PAPER (user, 18 Dec 2026); ON never changes their mode
# The four intraday sellers are not in the mix: switching ON keeps them in PAPER at 3 lots (user, 18 Dec 2026).
SELLERS = {"PAPER_MODE": "1", "NUM_LOTS": "3", "AO_V3_PAPER_MODE": "1", "AO_V3_NUM_LOTS": "3",
           "AO_V4_PAPER_MODE": "1", "AO_V4_NUM_LOTS": "3", "SNS_PAPER_MODE": "1", "SNS_LOTS": "3"}

# Ready-made lot plans (lots 0 = strategy left out of the mix). sbix = SAHI indices: 1 NIFTY, 2 BANKNIFTY, 3 both.
# Backtests Jan 2020 - Oct 2026, all charges, 0.5% slippage, the four sellers (paper) not counted.
PLANS = {
    "base": {"name": "Mix as chosen (18 Dec 2026)",
             "lots": {"s45": 2, "orb": 2, "mha": 2, "sb": 1, "ce3": 2, "pe3": 2, "ce5": 2, "b62": 1}, "sbix": 3,
             "backtest": {"avg_month": 56000, "recent_avg_month": 49900, "max_dd_daily": -137000,
                          "max_dd_month_end": -69600, "worst_month": -62600, "losing_months": 19, "months": 82,
                          "peak_margin": 830000, "net": 4590000}},
    "1l": {"name": "About ₹1 lakh a month (19 Dec 2026)",
           "lots": {"s45": 3, "orb": 4, "mha": 3, "sb": 2, "ce3": 5, "pe3": 5, "ce5": 5, "b62": 3}, "sbix": 1,
           "backtest": {"avg_month": 100300, "recent_avg_month": 91000, "max_dd_daily": -160000,
                        "max_dd_month_end": -82400, "worst_month": -77400, "losing_months": 20, "months": 82,
                        "peak_margin": 1520000, "net": 8220000},
           "note": ("Lot search over every combination (buyers 0-5, BTSTs 0-3, sellers 0-4 lots) for the smallest "
                    "drawdown at an average of at least Rs1L a month. SAHI BANKNIFTY drops out (moves with SAHI NIFTY "
                    "and 62.5 BTST, weaker since 2024). Daily drawdown estimated (~2x the month-end one, as in the "
                    "base mix). Picked on the same data it is tested on: expect less live. Step up only after the "
                    "paper fills match the backtest.")},
}
# Per lot, from the same backtest (for the dashboard's rough estimate of a custom plan; drawdown is not linear):
# average net a month (Jan 2020 - Oct 2026, 0.5% slippage) and the most margin + premium one lot needed on a day.
PER_LOT_MONTH = {"s45": 4736, "orb": 2677, "mha": 1388, "sb_nifty": 6872, "sb_banknifty": 9756,
                 "ce3": 2743, "pe3": 2256, "ce5": 2856, "b62": 6062}
PER_LOT_PEAK = {"s45": 219954, "orb": 81508, "mha": 70000, "sb_nifty": 16262, "sb_banknifty": 15914,
                "ce3": 17872, "pe3": 14619, "ce5": 17810, "b62": 13387}
# the base plan's headline numbers (older name)
BACKTEST = {"net": 4590000, "max_dd": -137000, "peak_margin": 830000, "per_year_pct": 70}


def plan_text(plan):
    """{"lots": {...}, "sbix": n} -> "s45=2,orb=2,...,sbix=3" (the Bot settings workflow's 'mix_plan' input)."""
    return ",".join([f"{sid}={int(plan['lots'].get(sid, 0))}" for sid, *_ in STRATS] + [f"sbix={int(plan.get('sbix', 3))}"])


def parse_plan(text):
    """'s45=3,orb=4,...,sbix=1' -> {"lots": {id: n}, "sbix": n}. Strategies not named keep lots None (unchanged).
    Raises ValueError on anything else."""
    out = {"lots": {}, "sbix": None}
    for part in [x.strip() for x in str(text or "").replace(";", ",").split(",") if x.strip()]:
        k, _, v = part.partition("=")
        k, v = k.strip().lower(), v.strip()
        if not v.isdigit():
            raise ValueError(f"mix plan: '{part}' needs a whole number")
        n = int(v)
        if k == "sbix":
            if n not in (1, 2, 3):
                raise ValueError("mix plan: sbix must be 1 (NIFTY), 2 (BANKNIFTY) or 3 (both)")
            out["sbix"] = n
        elif k in BY_ID:
            if n > MAX_LOTS:
                raise ValueError(f"mix plan: {BY_ID[k][2]} at most {MAX_LOTS} lots")
            out["lots"][k] = n
        else:
            raise ValueError(f"mix plan: unknown strategy '{k}'")
    return out


def paused_ids(mask):
    m = int(mask or 0)
    return [x[0] for x in STRATS if m & x[5]]


def _read_key(path, key):
    try:
        with open(path) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.replace("export ", "").strip() == key:
                    return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def is_on(config_env=None):
    """The switch as it is NOW in config.env (default ON when the key is not there)."""
    v = _read_key(config_env or CONFIG_ENV, KEY)
    if v is None:
        v = os.environ.get(KEY)
    return str(v if v is not None else "1").strip().lower() not in ("0", "false", "no", "off")


def paused(bot, config_env=None):
    """A reason string when `bot` must not open a new trade now, else None: the mix is OFF, or this strategy is left
    out of the mix (its bit in MIX12_PAUSED; lots 0 in the mix plan). Bots outside the mix: always None."""
    if bot not in MEMBERS:
        return None
    path = config_env or CONFIG_ENV
    if not is_on(path):
        return "the strategy mix is switched OFF (MIX12_ON=0): no new trades; open positions keep their exits"
    v = _read_key(path, PAUSE_KEY)
    if v is None:
        v = os.environ.get(PAUSE_KEY)
    try:
        mask = int(str(v or "0").strip() or 0)
    except ValueError:
        mask = 0
    if mask & BIT_OF_BOT[bot]:
        return ("left out of the strategy mix (0 lots in the mix plan, MIX12_PAUSED): no new trades; "
                "open positions keep their exits")
    return None


def target_settings(current, on=True, plan=None):
    """current: effective bot-settings dict -> the new dict.
    OFF: only MIX12_ON=0. ON: MIX12_ON=1; the four sellers paper at 3 lots; each mix strategy with lots > 0 gets
    those lots (45-21, ORB, MACD, SAHI also go LIVE; the option buyers keep their own paper/live); a strategy at
    0 lots keeps its settings and is left out (MIX12_PAUSED bit: no new trades). plan: a parse_plan() dict;
    None = the base plan. A strategy the plan does not name keeps its lots and stays in."""
    new = dict(current)
    new[KEY] = "1" if on else "0"
    if not on:
        return new
    plan = plan or PLANS["base"]
    new.update(SELLERS)
    mask = 0
    for sid, _, _, lots_key, mode_key, bit in STRATS:
        n = plan["lots"].get(sid)
        if n is None:
            mask |= int(current.get(PAUSE_KEY, "0") or 0) & bit
            continue
        if n == 0:
            mask |= bit
            continue
        new[lots_key] = str(n)
        if sid in LIVE_WHEN_ON:
            new[mode_key] = "0"
    if plan.get("sbix"):
        new["SB_INDEX_SET"] = str(plan["sbix"])
    new[PAUSE_KEY] = str(mask)
    return new


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "status":
        print(f"Strategy mix switch: {'ON' if is_on() else 'OFF'} ({CONFIG_ENV})")
        out = paused_ids(_read_key(CONFIG_ENV, PAUSE_KEY) or 0)
        print(f"Left out of the mix: {', '.join(BY_ID[i][2] for i in out) or 'none'}")
        for pid, p in PLANS.items():
            print(f"  plan {pid}: {p['name']}: {plan_text(p)}")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
