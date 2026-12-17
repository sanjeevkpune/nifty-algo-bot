#!/usr/bin/env python3
"""
plan30l.py  --  the ₹30L plan as one switch: ETF ki Dukan + NIFTY option bots + a 0.75% monthly salary.

The plan (16 Dec 2026, project memory final-30l-plan):
    ETF ki Dukan ₹21.5L (₹20,000 buys) | liquid fund ₹7.5L, pledged | ₹1L cash
    SAHI BTST 1 lot on each of NIFTY / BANKNIFTY / SENSEX, 45-21 strangle 2 lots, MACD HA v2 4 lots, Lemonn v4 3 lots;
    Lemonn v3, Sunshine & Sunset, Adaptive Strangle and ORB Retest in paper.
    "Full" lots (after 2-3 months of proof): SAHI 2 per index, 45-21 3, MACD 5, v4 4; reserve about ₹11L.
    Salary: 0.75% a month of the 12-month average account value.

Three parts:
 1. THE SWITCH lives in the "Bot settings (paper/live, lots)" workflow (input "plan"). It uses target_settings()
    below. The controller starts in PAPER: the workflow only REPORTS what it would change against the saved Bot
    settings and changes nothing. It applies the plan only when the repo variable PLAN30L_MODE is "live" AND the
    confirm box says LIVE. The ETF bot's paper/live is never touched by the plan (going live there needs DDPI and
    EKD_START_DATE first: etf_dukan/README.md step 7); only its ₹ per buy is set.
 2. MORNING COVER CHECK (cron 08:30 IST Mon-Fri, tag # PLAN30L, read-only):
        python3 plan30l/plan30l.py check
    Reads AngelOne funds (rmsLimit: cash and pledged collateral) and checks that they cover the option margin
    of (a) the bots LIVE now in the saved Bot settings and (b) the plan's Start lots, also (c) Full for info:
        total   cash + collateral                      >= selling margin + SAHI premium
        50%     cash-like (cash + pledged liquid fund)  >= 50% of selling margin + SAHI premium
        premium cash                                   >= SAHI premium (option buying is paid in cash)
    A shortfall in (a) or (b) sends a ringing Telegram alert; otherwise one silent line.
 3. DAY-END VALUE + MONTH-END SALARY (cron 15:55 IST Mon-Fri, tag # PLAN30L):
        python3 plan30l/plan30l.py snapshot
    Saves today's account value (holdings value + cash + open-position MTM + PLAN_OTHER_VALUE) to
    state/plan30l_values.csv. On the last trading day of the month it sends the salary reminder:
    0.75% x average of the month-end values of the last 12 months (fewer months while the record is young;
    PLAN_START_VALUE is used when there is no record at all). The withdrawal itself stays manual.

    python3 plan30l/plan30l.py report [--preset full]   what the switch would change now (print only)
    add --print to check / snapshot: print, no Telegram, nothing saved

Settings (config.env, all optional): PLAN_MARGIN_<KEY> per-lot margin estimates (see MARGIN_PER_LOT),
PLAN_SAHI_PREMIUM_PER_LOT (₹10,000), PLAN_LIQUID_VALUE (₹7,50,000, the pledged liquid fund's value),
PLAN_LIQUID_HAIRCUT (0.10), PLAN_LIQUID_IS_CASH (1: a pledged liquid fund counts as cash for the 50% rule; confirm
with AngelOne, set 0 if it does not), PLAN_OTHER_VALUE (₹ outside the AngelOne holdings, e.g. a liquid fund held
elsewhere), PLAN_SALARY_PCT (0.75), PLAN_START_VALUE (₹30,00,000), PLAN_STATE_DIR.
"""
import argparse
import csv
import datetime as dt
import importlib.util
import os
import sys
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
IST = ZoneInfo("Asia/Kolkata")
TAG = "📋 ₹30L plan"


def _env(name, default):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _num(name, default):
    try:
        return float(_env(name, default))
    except ValueError:
        return float(default)


# ------------------------------------------------------------------ 1. the plan itself
# Bot-settings keys (same names as .github/scripts/bot_settings.py). Live value "0", paper "1".
PLAN = {
    "start": {"SB": 1, "S45": 2, "MHA": 4, "AO_V4": 3},
    "full": {"SB": 2, "S45": 3, "MHA": 5, "AO_V4": 4},
}
LIVE_BOTS = {"SB": ("SB_PAPER_MODE", "SB_LOTS"), "S45": ("S45_PAPER_MODE", "S45_LOTS"),
             "MHA": ("MHA_PAPER_MODE", "MHA_LOTS"), "AO_V4": ("AO_V4_PAPER_MODE", "AO_V4_NUM_LOTS")}
PAPER_BOTS = ["AO_V3_PAPER_MODE", "SNS_PAPER_MODE", "PAPER_MODE", "ORB_PAPER_MODE"]   # v3, SnS, Adaptive, ORB
SB_INDEX_SET = "7"                 # SAHI on all three indices
ETF_BUY = "20000"                  # ₹ per ETF buy (new and averaging)
CAPITAL = {"start": {"etf": 2150000, "liquid": 750000, "cash": 100000},
           "full": {"etf": 1900000, "liquid": 1100000, "cash": 100000}}


def target_settings(old, preset="start"):
    """old: effective bot settings (bot_settings.effective) -> the settings the plan wants. Paper bots keep their
    lots; the ETF bot keeps its paper/live."""
    preset = preset.lower()
    if preset not in PLAN:
        raise ValueError(f"unknown preset '{preset}'")
    new = dict(old)
    for bot, lots in PLAN[preset].items():
        mkey, lkey = LIVE_BOTS[bot]
        new[mkey], new[lkey] = "0", str(lots)
    for mkey in PAPER_BOTS:
        new[mkey] = "1"
    new["SB_INDEX_SET"] = SB_INDEX_SET
    new["EKD_BUY_AMOUNT"] = new["EKD_AVG_AMOUNT"] = ETF_BUY
    return new


# ------------------------------------------------------------------ 2. margin need and cover
# Rough per-lot margin of each SELLING bot (₹, hedged where the bot hedges). From the live record and the bots'
# own estimates (45-21: 1.71L live, MACD 0.7L, v4 4.69L for 3 lots on 8 Dec, ORB 45k). Override per key.
MARGIN_PER_LOT = {"S45_LOTS": 200000, "MHA_LOTS": 70000, "AO_V4_NUM_LOTS": 160000, "AO_V3_NUM_LOTS": 150000,
                  "SNS_LOTS": 150000, "NUM_LOTS": 150000, "ORB_LOTS": 45000}
MODE_OF = {"S45_LOTS": "S45_PAPER_MODE", "MHA_LOTS": "MHA_PAPER_MODE", "AO_V4_NUM_LOTS": "AO_V4_PAPER_MODE",
           "AO_V3_NUM_LOTS": "AO_V3_PAPER_MODE", "SNS_LOTS": "SNS_PAPER_MODE", "NUM_LOTS": "PAPER_MODE",
           "ORB_LOTS": "ORB_PAPER_MODE"}
LABEL = {"S45_LOTS": "45-21", "MHA_LOTS": "MACD", "AO_V4_NUM_LOTS": "v4", "AO_V3_NUM_LOTS": "v3",
         "SNS_LOTS": "SnS", "NUM_LOTS": "Adaptive", "ORB_LOTS": "ORB"}


def need(settings):
    """-> (selling margin ₹, SAHI premium ₹, text) for the bots that are LIVE in `settings`."""
    sell, parts = 0.0, []
    for lkey, per in MARGIN_PER_LOT.items():
        if settings.get(MODE_OF[lkey]) == "0":
            lots = int(settings.get(lkey) or 0)
            m = lots * _num(f"PLAN_MARGIN_{lkey}", per)
            sell += m
            parts.append(f"{LABEL[lkey]} {lots}")
    prem = 0.0
    if settings.get("SB_PAPER_MODE") == "0":
        idx = bin(int(settings.get("SB_INDEX_SET") or 0)).count("1")
        lots = int(settings.get("SB_LOTS") or 0)
        prem = idx * lots * _num("PLAN_SAHI_PREMIUM_PER_LOT", 10000)
        if idx and lots:
            parts.append(f"SAHI {lots}x{idx} idx")
    return sell, prem, ", ".join(parts) or "no live option bot"


def cover(funds, sell, prem):
    """funds: {cash, collateral}. -> (ok, [problem lines], text)."""
    cash, coll = funds["cash"], funds["collateral"]
    liquid = 0.0
    if _env("PLAN_LIQUID_IS_CASH", "1") != "0":
        liquid = min(coll, _num("PLAN_LIQUID_VALUE", 750000) * (1 - _num("PLAN_LIQUID_HAIRCUT", 0.10)))
    probs = []
    if cash + coll < sell + prem:
        probs.append(f"total short ₹{sell + prem - cash - coll:,.0f} (have ₹{cash + coll:,.0f}, need ₹{sell + prem:,.0f})")
    if cash + liquid < 0.5 * sell + prem:
        probs.append(f"50% cash rule short ₹{0.5 * sell + prem - cash - liquid:,.0f} (cash-like ₹{cash + liquid:,.0f}, "
                     f"need ₹{0.5 * sell + prem:,.0f})")
    if cash < prem:
        probs.append(f"SAHI premium needs ₹{prem:,.0f} cash, have ₹{cash:,.0f}")
    text = f"need ₹{sell / 1e5:.2f}L margin + ₹{prem / 1e3:.0f}k premium"
    return not probs, probs, text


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


def check_text(funds, saved, today=None):
    """-> (alert?, message). saved: effective bot settings now."""
    today = today or dt.datetime.now(IST).date()
    lines = [f"{TAG}: margin cover {today:%a %d-%b}",
             f"Funds: cash ₹{funds['cash']:,.0f}, pledged collateral ₹{funds['collateral']:,.0f} "
             f"(free now ₹{funds['net']:,.0f}, in use ₹{funds['used']:,.0f})"]
    alert = False
    for name, sett, rings in (("Live now", saved, True),
                              ("Plan Start", target_settings(saved, "start"), True),
                              ("Plan Full", target_settings(saved, "full"), False)):
        sell, prem, who = need(sett)
        ok, probs, txt = cover(funds, sell, prem)
        if ok:
            lines.append(f"✅ {name} ({who}): covered, {txt}")
        else:
            lines.append(f"{'⚠️' if rings else 'ℹ️'} {name} ({who}): {txt}; " + "; ".join(probs))
            alert = alert or rings
    if alert:
        lines.append("Add cash or pledge more liquid fund before the bots enter, or cut lots in Bot settings.")
    return alert, "\n".join(lines)


# ------------------------------------------------------------------ 3. account value and salary
def state_file():
    return os.path.join(_env("PLAN_STATE_DIR", os.path.join(REPO, "state")), "plan30l_values.csv")


def account_value(smart, funds):
    """Holdings at market value + cash + open-position MTM + PLAN_OTHER_VALUE. -> (value, parts dict)."""
    hold = 0.0
    try:
        res = smart.allholding() or {}
        tot = ((res.get("data") or {}).get("totalholding")) or {}
        hold = _f(tot, "totalholdingvalue")
    except Exception:
        res = None
    if not hold:
        rows = ((smart.holding() or {}).get("data")) or []
        hold = sum(_f(r, "quantity") * _f(r, "ltp") for r in rows)
    other = _num("PLAN_OTHER_VALUE", 0)
    parts = {"holdings": round(hold), "cash": round(funds["cash"]), "mtm": round(funds["mtm"]), "other": round(other)}
    return sum(parts.values()), parts


def load_values(path=None):
    out = {}
    try:
        with open(path or state_file(), newline="") as f:
            for r in csv.DictReader(f):
                try:
                    out[dt.date.fromisoformat(r["date"])] = float(r["value"])
                except (KeyError, ValueError):
                    continue
    except OSError:
        pass
    return out


def save_value(day, value, path=None):
    path = path or state_file()
    vals = load_values(path)
    vals[day] = value
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "value"])
        for d in sorted(vals):
            w.writerow([d.isoformat(), round(vals[d])])
    os.replace(tmp, path)


def salary(values, today, pct=None, start_value=None):
    """0.75% x average of the month-end values of the 12 months up to and including today's month.
    -> (amount, average, months used)."""
    pct = _num("PLAN_SALARY_PCT", 0.75) if pct is None else pct
    start_value = _num("PLAN_START_VALUE", 3000000) if start_value is None else start_value
    first = today.year * 12 + today.month - 12           # months after this one are in the window: 12 of them
    month_end = {}
    for d in sorted(values):
        if first < d.year * 12 + d.month and d <= today:
            month_end[(d.year, d.month)] = values[d]
    used = list(month_end.values()) or [start_value]
    avg = sum(used) / len(used)
    return round(avg * pct / 100), round(avg), len(month_end)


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


def salary_text(values, today):
    amt, avg, n = salary(values, today)
    note = "" if n >= 12 else (f" (only {n} month{'s' if n != 1 else ''} on record so far)" if n
                               else " (no record yet: plan start value used)")
    return (f"{TAG}: 💰 salary for {today:%B %Y}: ₹{amt:,.0f}\n"
            f"= {_num('PLAN_SALARY_PCT', 0.75):g}% of ₹{avg:,.0f}, the average month-end account value of the "
            f"last 12 months{note}.\nWithdraw it from the liquid fund / cash (not the ETF bot), by hand.")


# ------------------------------------------------------------------ plumbing
def bot_settings_module():
    spec = importlib.util.spec_from_file_location("bot_settings", os.path.join(REPO, ".github", "scripts",
                                                                                "bot_settings.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
    text = _env("PLAN_BOT_SETTINGS_TEXT", None) or meta("bot-settings")
    return bs.effective(bs.parse(text), meta("ekd-paper-mode"))


def report(saved, preset):
    new = target_settings(saved, preset)
    diff = [f"• {k}: {saved.get(k)} → {new[k]}" for k in sorted(new) if saved.get(k) != new[k]]
    mode = _env("PLAN30L_MODE", "paper")
    head = f"{TAG} ({preset.title()} lots), controller mode {mode.upper()}"
    return head + ("\nWould change:\n" + "\n".join(diff) if diff else "\nBot settings already match the plan.")


def tg(text, loud=None):
    sys.path.insert(0, REPO)
    import notify
    notify.send("", text, loud=loud)


def connect():
    sys.path.insert(0, REPO)
    import ao_session
    return ao_session.connect("plan30l", log=lambda m: print(m, flush=True))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "snapshot", "report"])
    ap.add_argument("--preset", default="start", choices=list(PLAN))
    ap.add_argument("--print", dest="dry", action="store_true", help="print only: no Telegram, nothing saved")
    a = ap.parse_args(argv)
    today = dt.datetime.now(IST).date()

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

    if a.cmd == "check":
        alert, msg = check_text(funds, saved_settings(), today)
        print(msg)
        if not a.dry:
            tg(msg, loud=alert)
        return 0

    value, parts = account_value(smart, funds)
    print(f"{today}: account value ₹{value:,.0f} " + str(parts))
    values = load_values()
    values[today] = value
    if not a.dry:
        save_value(today, value)
    if is_last_trading_day(today):
        msg = salary_text(values, today)
        print(msg)
        if not a.dry:
            tg(msg, loud=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
