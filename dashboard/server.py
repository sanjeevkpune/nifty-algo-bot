#!/usr/bin/env python3
"""Strategy Desk: a small password-protected dashboard for every bot in this repo.

It reads the Google Sheets the bots already log to (with the same service account) and serves
one page on port 8080. Nothing secret lives in the repo:
  * sheet ids come from /etc/trade-config/config.env (GSHEET_ID_V2) and etf_dukan.env (EKD_GSHEET_ID)
  * the login comes from /etc/trade-config/dashboard.env, written by setup_dashboard.sh
  * Tradetron and ETF backtest summaries are tabs in the V2 sheet ("Tradetron Backtests",
    "Tradetron v4 Monthly", "ETF Backtest"), so the VM never needs a Tradetron login.

Run:  python3 server.py            (uses the files above)
      DASH_DEMO=1 python3 server.py  (no Google access; serves the page with sample numbers)
"""
import base64
import hmac
import ipaddress
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
CACHE_SECS = int(os.environ.get("DASH_CACHE_SECS", "60"))
DEFAULT_ETF_SHEET = "1ZEWLugBHiPSsX5letLn_u7zU3dj06u9brASqJM1uo_k"


def read_env(path):
    out = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


CFG = {}
for p in ("/etc/trade-config/config.env", "/etc/trade-config/etf_dukan.env", "/etc/trade-config/dashboard.env"):
    CFG.update(read_env(p))
CFG.update({k: v for k, v in os.environ.items() if k.startswith(("DASH_", "GSHEET_", "EKD_", "SHOP_"))})

PORT = int(CFG.get("DASH_PORT", "8080"))
USER = CFG.get("DASH_USER", "admin")
PASSWORD = CFG.get("DASH_PASSWORD", "")
DEMO = CFG.get("DASH_DEMO") == "1"
V2_SHEET = CFG.get("GSHEET_ID_V2", "")
ETF_SHEET = CFG.get("EKD_GSHEET_ID", DEFAULT_ETF_SHEET)
SA_FILE = CFG.get("EKD_SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))


def parse_allow(text):
    """DASH_ALLOW_IPS: comma-separated IPs or ranges (e.g. 203.0.113.7, 49.36.0.0/16). Empty = everyone may try the
    password (the old behaviour). A bad entry is ignored with a note in the log."""
    nets = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            print(f"DASH_ALLOW_IPS: ignoring '{part}' (not an IP or range)", flush=True)
    return nets


ALLOW = parse_allow(CFG.get("DASH_ALLOW_IPS", ""))


def ip_allowed(ip, nets=None):
    nets = ALLOW if nets is None else nets
    if not nets:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_loopback or any(addr in n for n in nets)

# ---------------------------------------------------------------- reading the sheets
NUM_RE = re.compile(r"^-?\s*₹?\s*-?[\d,]+(\.\d+)?\s*%?$")


def cell(v):
    if v is None:
        return None
    s = str(v).strip()
    if s in ("", "-"):
        return None
    sign = 1
    if s.startswith("(") and s.endswith(")"):   # accounting format: "(₹15,493)" is minus 15,493
        sign, num_s = -1, s[1:-1].strip()
    else:
        num_s = s
    if NUM_RE.match(num_s):
        try:
            return sign * float(re.sub(r"[₹,%\s]", "", num_s))
        except ValueError:
            return s
    return s


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").lower()).strip("_")


def to_rows(values):
    """First row names the columns; drop empty rows; type numbers."""
    if not values:
        return []
    cols, seen = [], set()
    for i, h in enumerate(values[0]):
        k = slug(h) or f"col_{i + 1}"
        if k in seen:
            k = f"{k}_{i}"
        seen.add(k)
        cols.append(k)
    rows = []
    for r in values[1:]:
        if not any(str(c).strip() for c in r):
            continue
        rows.append({k: cell(r[i] if i < len(r) else None) for i, k in enumerate(cols)})
    return rows


CAPITAL_KEYS = [("Total capital added", "total_capital_added"), ("Total withdrawn", "total_withdrawn"),
                ("Realised net profit", "realised_net_profit"), ("Current capital", "current_capital"),
                ("Invested in open", "invested_open"), ("Held in Core", "held_in_core"),
                ("Free cash for buys", "free_cash_for_buys"), ("Free cash", "free_cash"),
                ("New buys", "new_buys_fundable"), ("Open positions", "open_positions"),
                ("Unrealised", "unrealised_pl"), ("Net worth", "net_worth"),
                ("Return on capital", "return_on_capital"), ("Withdrawal owed", "withdrawal_owed")]


def capital_row(values):
    row = {}
    for r in values or []:
        label = str(r[0]) if r else ""
        for prefix, key in CAPITAL_KEYS:
            if label.startswith(prefix) and key not in row:
                row[key] = cell(r[1] if len(r) > 1 else None)
                break
    return row


def paper_flag_live(r):
    """True for a row whose Paper column says FALSE (a live trade)."""
    return str(r.get("paper", "TRUE")).strip().upper() == "FALSE"


def current_mode(rows, is_live):
    """Rows (oldest first) of the mode the bot is in now (that of the last row). Paper and live rows share one tab,
    each marked; after a paper <-> live switch the totals count only the current mode's rows, so paper P&L never
    lands in the live total. The tables still show every row with its marker."""
    if not rows:
        return []
    live = is_live(rows[-1])
    return [r for r in rows if is_live(r) == live]


RANGES = {  # name: (sheet, range)
    "etf_holdings": ("etf", "Holdings!A4:R2000"),
    "etf_botlog": ("etf", "'Bot Log'!A1:P3000"),
    "etf_sold": ("etf", "Sold!A4:T2000"),
    "etf_capital": ("etf", "Capital!A3:B16"),
    "adaptive_log": ("v2", "Sheet1!A1:S3000"),        # S = Margin_Used (from 3 Dec 2026)
    "v3_legs": ("v2", "AO_Dual_v3!A1:N5000"),         # M = Source, N = Margin ₹ (from 3 Dec 2026)        # AngelOne copy (Dhan bots off since 2 Dec 2026)
    "v4_daily": ("v2", "AO_v4_Daily!A1:AB3000"),        # AngelOne copy
    "v4_legs": ("v2", "AO_v4_Trades!A1:N5000"),         # for v4's charges
    "tt_backtests": ("v2", "'Tradetron Backtests'!A1:M100"),
    "tt_v4_monthly": ("v2", "'Tradetron v4 Monthly'!A1:C200"),
    "etf_bt": ("v2", "'ETF Backtest'!A1:E30"),
    "hm_trades": ("v2", "HM_Trades!A1:Z3000"),
    "hm_signals": ("v2", "HM_Signals!A1:L400"),
    "hm_weekly": ("v2", "HM_Weekly!A1:T1000"),
    "hmp_trades": ("v2", "HM_Paper_Trades!A1:Y3000"),
    "hmp_daily": ("v2", "HM_Paper_Daily!A1:Q3000"),
    "sns_trades": ("v2", "SnS_Paper_Trades!A1:AP3000"),
    "sns_daily": ("v2", "SnS_Paper_Daily!A1:Q2000"),
    "mha_trades": ("v2", "MACD_HA_Trades!A1:AD2000"),
    "mha_daily": ("v2", "MACD_HA_Daily!A1:T3000"),
    "mha_signals": ("v2", "MACD_HA_Signals!A1:P5000"),
    "sb_trades": ("v2", "SAHI_BTST_Trades!A1:X3000"),
    "sb_daily": ("v2", "SAHI_BTST_Daily!A1:N3000"),
    "sb_picks": ("v2", "SAHI_BTST_Picks!A1:M5000"),
    "s45_trades": ("v2", "S45_Trades!A1:AF500"),
    "s45_daily": ("v2", "S45_Daily!A1:R3000"),
    "orb_trades": ("v2", "ORB_Trades!A1:AI3000"),
    "orb_daily": ("v2", "ORB_Daily!A1:R3000"),
    "ob_trades": ("v2", "OB_Trades!A1:Y5000"),          # option buyers: CE 3-min E / PE 3-min V3 / CE 5-min (option_buy/)
    "ob_daily": ("v2", "OB_Daily!A1:M5000"),
    "b62_trades": ("v2", "B62_BTST_Trades!A1:X3000"),   # 62.5 BTST (btst625/, SAHI engine, same columns)
    "b62_daily": ("v2", "B62_BTST_Daily!A1:N3000"),
    "b62_picks": ("v2", "B62_BTST_Picks!A1:M5000"),
    "strat_rules": ("v2", "'Strategy Rules'!A1:N60"),
    "strat_bt": ("v2", "'Strategy Backtests 5L'!A1:AA60"),
    "strat_monthly": ("v2", "'Strategy Monthly 5L'!A1:Z240"),
    "shop_trades": ("v2", "'Shopping Trades'!A1:W2000"),   # manual trades from the RSI shopping list tab (shopping.py)
}
SNAPSHOT_FILE = os.path.join(HERE, "strategy_snapshot.json")
STRAT_KEYS = ("strat_rules", "strat_bt", "strat_monthly")
PLAYBOOK_FILE = os.path.join(HERE, "strategy_playbook.json")
OWNER = CFG.get("DASH_OWNER", "Sanjeev")
SB_CAPITAL_PER_LOT = float(CFG.get("SB_CAPITAL_PER_LOT", "150000"))   # SAHI BTST: ~₹50k per lot x 3 indices
OB_CAPITAL_PER_LOT = float(CFG.get("OB_CAPITAL_PER_LOT", "20000"))    # option buyers: ~₹250 premium x 65 + room
B62_CAPITAL_PER_LOT = float(CFG.get("B62_CAPITAL_PER_LOT", "15000"))  # 62.5 BTST: CE + PE at ~₹94 x 65
# The option buyers of option_buy/option_buy_bot.py: dashboard id -> the "Strategy" name the bot writes on its rows
OB_STRATS = (("ce3", "CE buy 3-min (version E)"), ("pe3", "PE buy 3-min (V3)"), ("ce5", "CE buy 5-min (best)"))


def playbook():
    """Rules for each strategy tab (entry, exit, stop loss, target, sizing), from strategy_playbook.json in the repo."""
    try:
        with open(PLAYBOOK_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        print(f"playbook not loaded: {e}", flush=True)
        return {}


def hm_daily_scan():
    """Daily Hilega-Milega scan (hilega_milega/hm_daily.py on the VM writes this file); read fresh on every request."""
    try:
        with open(os.path.join(REPO, "hilega_milega", "state", "hm_daily.json"), encoding="utf-8") as f:
            d = json.load(f)
        return {k: d.get(k) for k in ("updated", "day", "scanned", "note", "signals", "history")}
    except (OSError, ValueError):
        return {}


def strategy_snapshot():
    """Repo copy of the three Strategy tabs: used when the sheet tabs are empty or unreadable, and in demo mode."""
    try:
        with open(SNAPSHOT_FILE, encoding="utf-8") as f:
            snap = json.load(f)
        return {k: snap.get(k, []) for k in STRAT_KEYS}
    except (OSError, ValueError):
        return {k: [] for k in STRAT_KEYS}


def _sheets_client():
    if REPO not in sys.path:
        sys.path.insert(0, REPO)
    try:
        import gsheet_client  # ../gsheet_client.py: waits and retries on Google's "429 quota exceeded"
        return gsheet_client.service_account(SA_FILE)
    except ImportError:
        import gspread  # installed on the VM by startup.sh
        return gspread.service_account(filename=SA_FILE)


def fetch_raw():
    """3 Google reads per sheet (open, tab list, one batch of ranges), whatever is missing.
    Ranges on a tab that does not exist yet (a bot that has not written its first row) are shown as empty
    and left out of the batch. Before, one missing tab made the whole batch fail and every range was read
    again one by one with a fresh open: about 40 reads a minute, which used up the shared service account's
    60-reads-a-minute Google quota and broke the bots' and tests' own sheet reads."""
    gc = _sheets_client()
    out, errors = {}, {}
    for sid_key, sid in (("etf", ETF_SHEET), ("v2", V2_SHEET)):
        names = [n for n, (k, _) in RANGES.items() if k == sid_key]
        if not sid:
            for n in names:
                errors[n] = "sheet id not configured"
            continue
        try:
            sh = gc.open_by_key(sid)
            have = {w.title for w in sh.worksheets()}
            tab = lambda rng: rng.rsplit("!", 1)[0].strip("'").replace("''", "'")
            for n in [n for n in names if tab(RANGES[n][1]) not in have]:
                out[n] = []
            names = [n for n in names if n not in out]
            if names:
                res = sh.values_batch_get([RANGES[n][1] for n in names])
                for n, vr in zip(names, res.get("valueRanges", [])):
                    out[n] = vr.get("values", [])
        except Exception as e:
            for n in names:
                out.pop(n, None)
                errors[n] = str(e)[:200]
    return out, errors


# ---------------------------------------------------------------- the numbers
def day_change(curve, key, day, base=0.0):
    """Change of a running total on `day` vs the last earlier row (None when there is no row for `day`)."""
    rows = sorted((r for r in curve if isinstance(r.get(key), (int, float))), key=lambda r: r["date"])
    now = [r for r in rows if r["date"] == day]
    if not now:
        return None
    before = [r for r in rows if r["date"] < day]
    return round(now[-1][key] - (before[-1][key] if before else base), 2)


def pct_days(rows):
    """rows: (date, pnl, margin, is_live). One entry per day and mode: P&L, the margin used that day (the highest
    margin of its trades: the capital that had to be free at once) and P&L as % of that margin. Days without a
    recorded margin keep pct None (rows from before the bots wrote margin)."""
    g = {}
    for date, pnl, margin, lv in rows:
        e = g.setdefault((date, bool(lv)), {"pnl": 0.0, "margin": 0.0})
        e["pnl"] += pnl or 0.0
        if isinstance(margin, (int, float)) and margin > e["margin"]:
            e["margin"] = float(margin)
    out = []
    for (date, lv), e in sorted(g.items()):
        m = e["margin"] or None
        out.append({"date": date, "mode": "Live" if lv else "Paper", "pnl": round(e["pnl"], 2), "margin": m,
                    "pct": round(e["pnl"] / m * 100, 2) if m else None})
    return out


def pct_summary(days):
    """Per mode: days with a margin, average daily % and total P&L / average margin (return on margin)."""
    out = {}
    for mode in ("Live", "Paper"):
        d = [r for r in days if r["mode"] == mode and r["pct"] is not None]
        if d:
            avg_m = sum(r["margin"] for r in d) / len(d)
            out[mode.lower()] = {"days": len(d), "avg_pct": round(sum(r["pct"] for r in d) / len(d), 2),
                                 "total_pct": round(sum(r["pnl"] for r in d) / avg_m * 100, 2),
                                 "avg_margin": round(avg_m, 0)}
    return out


def by_date_sum(pairs):
    d = {}
    for date, v in pairs:
        d[date] = d.get(date, 0.0) + v
    cum, rows = 0.0, []
    for date in sorted(d):
        cum += d[date]
        rows.append({"date": date, "pnl": round(d[date], 2), "cum": round(cum, 2)})
    return rows


def num(v):
    return v if isinstance(v, (int, float)) else 0.0


# ---------------------------------------------------------------- today's intraday P&L (VM only)
INTRADAY_SECS = int(CFG.get("DASH_INTRADAY_SECS", "120"))
_intraday = {"at": 0.0, "day": None, "books": {}}


def _ltp_readonly(legs):
    """{token: ltp} for open legs, through the shared AngelOne session only if one is already saved.
    Never logs in (a fresh login could knock the trading bots off their session)."""
    want = {}
    for l in legs:
        if l.get("token"):
            want.setdefault(l.get("exch") or "NFO", set()).add(str(l["token"]))
    if not want:
        return {}
    try:
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        import ao_session
        sess = ao_session.read_session()
        if not sess:
            return {}
        smart = ao_session._attach(sess, 10)
        out = {}
        for exch, toks in want.items():
            toks = sorted(toks)
            for i in range(0, len(toks), 50):
                res = smart.getMarketData("LTP", {exch: toks[i:i + 50]}) or {}
                for q in (res.get("data") or {}).get("fetched") or []:
                    if q.get("ltp"):
                        out[str(q.get("symbolToken"))] = float(q["ltp"])
        return out
    except Exception as e:
        print(f"intraday LTP not read: {e}", flush=True)
        return {}


def intraday_books(day, fresh=False):
    """{strategy id: {"mode": "Live"/"Paper", "today": booked + open, "open_legs": n,   (v3 / v4 after charges, others before)
    "unpriced": n}} from the state files the bots write during the day (same files as the hourly
    Telegram P&L). Empty when the files are not there (demo, or a PC). Cached DASH_INTRADAY_SECS."""
    now = time.time()
    if not fresh and _intraday["day"] == day and now - _intraday["at"] < INTRADAY_SECS:
        return _intraday["books"]
    books = {}
    try:
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        import hourly_pnl as hp
        if "LEMONN_STATE_DIR" in CFG and "LEMONN_STATE_DIR" not in os.environ:
            os.environ["LEMONN_STATE_DIR"] = CFG["LEMONN_STATE_DIR"]
        raw = {"adaptive": hp.adaptive_book(day),
               "v3": hp.lemonn_book(day, f"lemonn_ao_v3_{day:%Y%m%d}.json", "v3"),
               "v4": hp.lemonn_book(day, f"lemonn_ao_v4_{day:%Y%m%d}.json", "v4"),
               "sns": hp.sns_book(day), "mha": hp.macd_book(day), "sb": hp.sahi_book(day),
               "s45": hp.s45_book(day), "orb": hp.orb_book(day), "b62": hp.b62_book(day)}
        for sid, name in hp.OB_BOOKS:
            raw[sid] = hp.ob_book(day, sid, name)
        raw = {k: b for k, b in raw.items() if b}
        prices = _ltp_readonly([l for b in raw.values() if "open_pnl" not in b for l in b["legs"]])
        for k, b in raw.items():
            if "open_pnl" in b:
                open_pnl, unpriced = b["open_pnl"], 0
            else:
                open_pnl, unpriced = 0.0, 0
                for l in b["legs"]:
                    px = prices.get(str(l.get("token"))) or l.get("last")
                    if not px:
                        unpriced += 1
                        continue
                    open_pnl += (float(px) - l["entry"]) * l["qty"] * (1 if l["side"] == "BUY" else -1)
            realised = b["realised"] - b.get("charges", 0.0)          # v3 / v4 carry their charges
            books[k] = {"mode": "Live" if b["mode"] == "LIVE" else "Paper", "realised": round(realised, 2),
                        "open": round(open_pnl, 2), "today": round(realised + open_pnl, 2),
                        "open_legs": len(b["legs"]), "unpriced": unpriced}
    except Exception as e:
        print(f"intraday books not read: {e}", flush=True)
    _intraday.update(at=now, day=day, books=books)
    return books


def today_ist():
    try:
        from zoneinfo import ZoneInfo
        import datetime as dt
        return dt.datetime.now(ZoneInfo("Asia/Kolkata")).date()
    except Exception:
        import datetime as dt
        return dt.date.today()


def split_today(strategies, intraday, today):  # noqa: C901
    """Give every strategy "today" (P&L so far today) and "pnl_total" (all of its current mode, incl. today).
    For a bot with a state file today, today's figure is booked + open from that file (v3 / v4 after charges) and
    replaces whatever the sheet has for today, until the bot is flat and has written its row for today; otherwise
    the sheet's row for today is used (None if none)."""
    for s in strategies:
        hist = s.pop("_hist", None)          # P&L of the current mode before today (None: s["pnl"] already is total)
        sheet_today = s.pop("_sheet_today", None)
        b = intraday.get(s["id"])
        # a bot that is flat and already wrote today's row: the sheet's figure (net, as the bot booked it) wins
        if b and b["mode"] == s["mode"] and not (sheet_today is not None and not b["open_legs"]):
            s["today"], s["today_src"] = b["today"], "intraday"
            s["open_legs"], s["unpriced"] = b["open_legs"], b["unpriced"]
            if hist is not None:
                s["pnl"] = round(hist + b["today"], 2)
        else:
            s["today"], s["today_src"] = sheet_today, "sheet" if sheet_today is not None else None
        # the current mode's bucket follows "pnl" (incl. today); a bot with no paper/live marker counts whole
        key = "live_pnl" if s["mode"] == "Live" else "paper_pnl"
        if s.pop("_whole", False) or hist is not None or key not in s:
            s[key] = s["pnl"]


def headline(strategies):
    """Live money and paper kept apart. Each total adds every bot's P&L in that mode, ever: a bot that went
    live keeps its paper history in the paper total. "Today" counts the bots that are in that mode now."""
    live = [s for s in strategies if s["mode"] == "Live"]
    paper = [s for s in strategies if s["mode"] != "Live"]
    return {"live_total": round(sum(s.get("live_pnl") or 0 for s in strategies), 2),
            "live_today": round(sum(s["today"] or 0 for s in live), 2),
            "live_count": len(live),
            "live_intraday": any(s.get("today_src") == "intraday" for s in live),
            "paper_total": round(sum(s.get("paper_pnl") or 0 for s in strategies), 2),
            "paper_today": round(sum(s["today"] or 0 for s in paper), 2),
            "paper_count": len(paper)}


def strategy_library(raw, errors):
    """One entry per option-selling strategy: rules (Strategy Rules tab), 5-lot performance card
    (Strategy Backtests 5L) and month-by-month net P&L (Strategy Monthly 5L)."""
    source = "sheet"
    if not raw.get("strat_rules") or not raw.get("strat_bt"):
        snap = strategy_snapshot()
        raw = dict(raw, **snap)
        source = "snapshot"
        for k in STRAT_KEYS:
            errors.pop(k, None)   # the snapshot stands in, so an unreadable tab is not an error on the page
    rules = to_rows(raw.get("strat_rules"))
    perf = {str(r.get("id")): r for r in to_rows(raw.get("strat_bt")) if r.get("id")}
    monthly = to_rows(raw.get("strat_monthly"))
    if source == "sheet":
        # strategies in the snapshot that the sheet tabs do not have yet (e.g. the strategy mix rows, 18 Dec 2026)
        snap = strategy_snapshot()
        have = {str(r.get("id")) for r in rules}
        extra = [r for r in to_rows(snap.get("strat_rules")) if r.get("id") and str(r.get("id")) not in have]
        if extra:
            ids = {str(r["id"]) for r in extra}
            rules += extra
            perf.update({str(r["id"]): r for r in to_rows(snap.get("strat_bt")) if str(r.get("id")) in ids})
            by_month = {str(m.get("month")): m for m in monthly}
            for m in to_rows(snap.get("strat_monthly")):
                row = by_month.setdefault(str(m.get("month")), {"month": m.get("month")})
                for k in ids:
                    if slug(k) in m and slug(k) not in row:
                        row[slug(k)] = m[slug(k)]
            monthly = sorted(by_month.values(), key=lambda m: str(m.get("month")))
    out = []
    for r in rules:
        sid = str(r.get("id") or "")
        if not sid:
            continue
        key = slug(sid)
        cum, series = 0.0, []
        for m in monthly:
            v = m.get(key)
            if isinstance(v, float):
                cum += v
                series.append({"month": str(m.get("month")), "pnl": v, "cum": round(cum, 2)})
        p = perf.get(sid)
        years = [{"year": y, "pnl": p.get(y)} for y in ("2021", "2022", "2023", "2024", "2025", "2026")] if p else []
        out.append({"id": sid, "rules": r, "perf": p, "monthly": series, "years": years})
    return {"source": source, "list": out}


def market_calendar():
    """Every recorded NSE holiday and key event day (etf_dukan/nse_holidays.txt, market_events.txt)."""
    try:
        import sys
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        import market_events
        today = time.strftime("%Y-%m-%d")
        rows = market_events.calendar()
        for r in rows:
            r["status"] = "Past" if r["date"] < today else ("Today" if r["date"] == today else "Upcoming")
        return rows
    except Exception as e:
        print(f"market calendar not loaded: {e}", flush=True)
        return []


# ---------------------------------------------------------------- realised P&L, day by day, every bot + own trades
_MON = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}


def iso_date(v):
    """'2026-12-17', '2026-12-17 15:20', '17-Dec-2026', '17/12/2026' -> '2026-12-17' (None if not a date)."""
    s = str(v or "").strip()
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"(\d{1,2})[-/ ]([A-Za-z]{3})[A-Za-z]*[-/ ](\d{4})", s)
        if m and m.group(2).lower() in _MON:
            d, mo, y = int(m.group(1)), _MON[m.group(2).lower()], int(m.group(3))
        else:
            m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)   # Indian sheets: day first
            if not m:
                return None
            d, mo, y = (int(x) for x in m.groups())
    if not (1 <= mo <= 12 and 1 <= d <= 31 and 2000 <= y <= 2100):
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}"


REALISED_BOTS = [  # id, name, basis (what the number is), group: Live/Paper from the row's own marker, Own = user's trades
    ("etf", "ETF ki Dukan", "net of charges (Bot Log SELL rows)"),
    ("v4", "Lemonn v4 straddle", "net of charges"),
    ("v3", "Lemonn v3 dual session", "net of charges"),
    ("adaptive", "Adaptive strangle", "net of charges"),
    ("sns", "Sunshine & Sunset", "net of charges"),
    ("mha", "MACD HA credit spread", "net of charges"),
    ("sb", "SAHI BTST option buying", "net of charges"),
    ("s45", "45-21 DTE NIFTY Strangle", "net of charges"),
    ("orb", "ORB Retest credit spread", "net of charges"),
    ("ce3", "CE buy 3-min (version E)", "net of charges"),
    ("pe3", "PE buy 3-min (V3)", "net of charges"),
    ("ce5", "CE buy 5-min (best)", "net of charges"),
    ("b62", "62.5 BTST option buying", "net of charges"),
    ("hmp", "Hilega-Milega swing", "after charges (closed trades)"),
    ("shop", "RSI shopping list (own trades)", "net of charges (Shopping Trades, CLOSED rows)"),
]


def realised_book(R):
    """Booked (realised) P&L per day, bot and mode: one entry per (date, bot, mode) with the P&L and the number of
    closed trades / sessions behind it. Open positions are left out (only money that was booked counts).
    Mode: "Live" / "Paper" from each row's own marker (a bot that switched keeps both records), "Own" for the
    user's own RSI shopping list trades (real money, kept apart from the bots)."""
    g = {}

    def add(date, bot, mode, pnl, n=1):
        d = iso_date(date)
        if not d or not isinstance(pnl, (int, float)):
            return
        e = g.setdefault((d, bot, mode), {"pnl": 0.0, "n": 0})
        e["pnl"] += pnl
        e["n"] += n

    lv = lambda live: "Live" if live else "Paper"  # noqa: E731
    for r in R.get("etf_botlog", []):
        ev = str(r.get("event") or "").upper()
        if ev == "SELL" or ev.startswith("CORE_SELL") or ev.startswith("CORE SELL"):
            add(r.get("date"), "etf", lv(str(r.get("mode") or "").lower() == "live"), r.get("net_p_l"))
    for r in R.get("v4_daily", []):
        p = r.get("day_p_l_before_charges")
        traded = r.get("decision") and not str(r["decision"]).upper().startswith("SKIP")
        if isinstance(p, float) and (p or traded):
            add(r.get("date"), "v4", lv(paper_flag_live(r)), p)
    v3 = {}
    for r in R.get("v3_legs", []):
        if isinstance(r.get("leg_pnl"), float):
            k = (iso_date(r.get("date")), lv(paper_flag_live(r)))
            e = v3.setdefault(k, {"pnl": 0.0, "s": set()})
            e["pnl"] += r["leg_pnl"]
            e["s"].add(f'{r.get("index") or ""} {r.get("session") or ""}')   # one trade = one index session
    for (d, mode), e in v3.items():
        add(d, "v3", mode, e["pnl"], len(e["s"]) or 1)
    for r in R.get("adaptive_log", []):
        if r.get("session_status") == "TRADED":
            add(r.get("date"), "adaptive", lv("LIVE" in str(r.get("strategy_version", "")).upper()), num(r.get("net_pnl")))
    for r in R.get("sns_daily", []):
        if isinstance(r.get("day_net"), float):
            add(r.get("date"), "sns", lv(str(r.get("mode") or "").upper() == "LIVE"), r["day_net"])
    # positional bots: the Daily row's "Realised today" (one row a day and mode; the last one wins if repeated)
    for bot, daily, trades, closed_key in (("mha", "mha_daily", "mha_trades", "closed"), ("sb", "sb_daily", "sb_trades", "exit_ist"),
                                           ("s45", "s45_daily", "s45_trades", "closed"), ("orb", "orb_daily", "orb_trades", "date"),
                                           ("b62", "b62_daily", "b62_trades", "exit_ist")):
        last = {}
        for r in R.get(daily, []):
            last[(iso_date(r.get("date")), lv(str(r.get("mode") or "").upper() == "LIVE"))] = r.get("realised_today")
        count = {}
        for t in R.get(trades, []):
            if t.get("status") == "CLOSED":
                k = (iso_date(t.get(closed_key) or t.get("closed") or t.get("date")),
                     lv(str(t.get("mode") or "").upper() == "LIVE"))
                count[k] = count.get(k, 0) + 1
        for (d, mode), p in last.items():
            if isinstance(p, float) and p:
                add(d, bot, mode, p, count.get((d, mode), 1))
        # closed while the bot was in the other mode (parked position): no Daily row carries it, the trade does
        for mode in ("Live", "Paper"):
            for d, v in closed_trades_of(R.get(trades, []), mode.upper(), closed_key):
                if (d, mode) not in last:
                    add(d, bot, mode, v)
    # option buyers (one OB_Daily row a day and strategy; intraday, so "Realised today" is the day's booked P&L)
    for sid, name in OB_STRATS:
        last, count = {}, {}
        for r in R.get("ob_daily", []):
            if str(r.get("strategy") or "") == name:
                last[(iso_date(r.get("date")), lv(str(r.get("mode") or "").upper() == "LIVE"))] = r.get("realised_today")
        for t in R.get("ob_trades", []):
            if str(t.get("strategy") or "") == name and t.get("status") == "CLOSED":
                k = (iso_date(t.get("date")), lv(str(t.get("mode") or "").upper() == "LIVE"))
                count[k] = count.get(k, 0) + 1
        for (d, mode), p in last.items():
            if isinstance(p, float) and p:
                add(d, sid, mode, p, count.get((d, mode), 1))
    for r in R.get("hmp_trades", []):
        if r.get("status") == "CLOSED":
            add(r.get("sell_date"), "hmp", "Paper", r.get("p_l_after_charges"))
    for r in R.get("shop_trades", []):
        if str(r.get("status") or "").upper() == "CLOSED":
            add(r.get("exit_date"), "shop", "Own", r.get("p_l"))
    rows = [{"date": d, "bot": b, "mode": m, "pnl": round(e["pnl"], 2), "n": e["n"]}
            for (d, b, m), e in sorted(g.items())]
    return {"rows": rows, "bots": [{"id": i, "name": n, "basis": b} for i, n, b in REALISED_BOTS]}


def closed_trades_of(trades, mode, exit_key):
    """[(exit date, net P&L)] of the closed trades of one mode ("LIVE" / "PAPER")."""
    out = []
    for t in trades:
        if t.get("status") == "CLOSED" and str(t.get("mode") or "PAPER").upper() == mode:
            d = iso_date(t.get(exit_key) or t.get("closed") or t.get("date"))
            if d:
                out.append((d, num(t.get("net_p_l"))))
    return out


def opening_book(rows, closed, tday):
    """A positional bot's book of one mode as it stood before today: (running total, booked total).
    rows: that mode's Daily rows, oldest first; closed: closed_trades_of(). A trade booked while the bot was in the
    other mode (e.g. a parked LIVE position closed by hand) is in no row of this mode until the bot is back in it,
    so it is taken from the Trades tab; otherwise it would drop out of the total during the day."""
    prev = [r for r in rows if str(r.get("date")) < tday]
    p = prev[-1] if prev else {}
    gap = [v for d, v in closed if str(p.get("date") or "") < d < tday]
    now = next((r for r in reversed(rows) if str(r.get("date")) == tday), {})
    if isinstance(now.get("realised_total"), float):
        booked = now["realised_total"] - num(now.get("realised_today"))
    else:
        booked = num(p.get("realised_total")) + sum(gap)
    still_open = 0.0 if gap else num(p.get("total_p_l")) - num(p.get("realised_total"))
    return booked + still_open, booked


def book_changes(rows, closed):
    """[(date, change, row or None)] of one mode's running total: each Daily row's own move, with trades booked while
    the bot was in the other mode on the day they closed (row None)."""
    out, date, total, still_open = [], "", 0.0, 0.0
    for r in rows:
        v = r.get("total_p_l")
        if not isinstance(v, (int, float)):
            continue
        d = str(r.get("date"))
        gap = [(x, n) for x, n in closed if date and date < x < d]
        if gap:
            out.append((max(x for x, _ in gap), sum(n for _, n in gap) - still_open, None))
        if isinstance(r.get("realised_total"), float):
            base = r["realised_total"] - num(r.get("realised_today")) + (0.0 if gap else still_open)
            still_open = v - r["realised_total"]
        else:
            base = total
        out.append((d, v - base, r))
        date, total = d, v
    return out


def btst_section(R, key, name, tday, intraday, cap_per_lot):
    """A BTST option-buying bot on the SAHI engine (tabs <KEY>_Trades / _Daily / _Picks, same columns as SAHI BTST).
    -> (section for its tab, its strategies entry, its % rows, intraday with today's figure fixed)."""
    bt_, bd = R.get(f"{key}_trades", []), sorted(R.get(f"{key}_daily", []), key=lambda r: str(r.get("date")))
    last = bd[-1] if bd else {}
    mode = str(last.get("mode") or "PAPER").upper()
    by_mode = {mm: [r for r in bd if str(r.get("mode") or "PAPER").upper() == mm] for mm in ("LIVE", "PAPER")}
    prev_total, real_before = opening_book(by_mode.get(mode, []), closed_trades_of(bt_, mode, "exit_ist"), tday)
    closed = [r for r in bt_ if r.get("status") == "CLOSED" and str(r.get("mode") or "PAPER").upper() == mode]
    opn = [r for r in bt_ if r.get("status") == "OPEN" and str(r.get("mode") or "PAPER").upper() in (mode, "LIVE")]
    days = [{"date": str(r.get("date")), "pnl": num(r.get("realised_today")), "cum": num(r.get("total_p_l"))}
            for r in by_mode.get(mode, [])]
    reasons = {}
    for r in closed:
        k = str(r.get("exit_reason") or "").split(" ")[0] or "?"
        reasons[k] = reasons.get(k, 0) + 1
    picks = sorted(R.get(f"{key}_picks", []), key=lambda r: (str(r.get("date")), str(r.get("side"))), reverse=True)
    sec = {"days": days, "daily": list(reversed(bd)),
           "trades": sorted(bt_, key=lambda r: str(r.get("bought_ist") or ""), reverse=True), "picks": picks[:300],
           "summary": {"total": last.get("total_p_l"), "realised": last.get("realised_total"),
                       "open_pnl": last.get("open_p_l"), "open_now": len(opn),
                       "open_list": ", ".join(str(r.get("symbol")) for r in opn) or "Flat",
                       "trades": len(closed), "wins": sum(1 for r in closed if num(r.get("net_p_l")) > 0),
                       "avg_net": (round(sum(num(r.get("net_p_l")) for r in closed) / len(closed), 0) if closed else None),
                       "exits": ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])) or "—",
                       "picks_today": sum(1 for r in picks if str(r.get("date")) == tday),
                       "capital": last.get("capital_in_open_buys"), "lots": last.get("lots")}}
    strat = {"id": key, "name": name, "broker": "AngelOne prices", "basis": "realised + open, net of charges",
             "mode": "Live" if mode == "LIVE" else "Paper",
             "pnl": round(num(last.get("total_p_l")), 2), "trade_days": len(days),
             "wins": sum(1 for d_ in days if d_["pnl"] > 0), "last": str(last.get("date") or ""),
             "live_pnl": round(num((by_mode["LIVE"] or [{}])[-1].get("total_p_l")), 2),
             "paper_pnl": round(num((by_mode["PAPER"] or [{}])[-1].get("total_p_l")), 2),
             "_hist": round(prev_total, 2), "_sheet_today": (round(num(last.get("total_p_l")) - prev_total, 2)
                                                             if str(last.get("date")) == tday else None)}
    b = intraday.get(key)
    if b:
        b = dict(b)
        b["today"] = round(real_before + b["realised"] + b["open"] - prev_total, 2)
        intraday = {**intraday, key: b}
    rows = []
    for mm in ("LIVE", "PAPER"):
        for d, ch, r in book_changes(by_mode[mm], closed_trades_of(bt_, mm, "exit_ist")):
            if r is None or ch or num(r.get("triggered_today")) or num(r.get("open_now")):
                rows.append((d, ch, (num((r or {}).get("lots")) or num(last.get("lots")) or 1) * cap_per_lot,
                             mm == "LIVE"))
    return sec, strat, rows, intraday


def ob_section(R, sid, name, tday):
    """One option buyer of option_buy/option_buy_bot.py (rows of OB_Trades / OB_Daily with Strategy == name).
    Intraday: every trade is closed by 15:15, so the Daily row's total = realised total (+ the open buy in the day).
    -> (section for the Option buyers tab, its strategies entry, its % rows)."""
    tr = [r for r in R.get("ob_trades", []) if str(r.get("strategy") or "") == name]
    dl = sorted((r for r in R.get("ob_daily", []) if str(r.get("strategy") or "") == name), key=lambda r: str(r.get("date")))
    last = dl[-1] if dl else {}
    mode = str(last.get("mode") or "PAPER").upper()
    by_mode = {mm: [r for r in dl if str(r.get("mode") or "PAPER").upper() == mm] for mm in ("LIVE", "PAPER")}
    prev = [r for r in by_mode.get(mode, []) if str(r.get("date")) < tday]
    prev_total = num(prev[-1].get("total_p_l")) if prev else 0.0
    closed = [r for r in tr if r.get("status") == "CLOSED" and str(r.get("mode") or "PAPER").upper() == mode]
    opn = [r for r in tr if r.get("status") == "OPEN"]
    days = [{"date": str(r.get("date")), "pnl": num(r.get("realised_today")), "cum": num(r.get("total_p_l"))}
            for r in by_mode.get(mode, []) if num(r.get("trades")) or num(r.get("realised_today"))]
    reasons = {}
    for r in closed:
        k = str(r.get("exit_reason") or "").split(" ")[0] or "?"
        reasons[k] = reasons.get(k, 0) + 1
    wins = sum(1 for r in closed if num(r.get("net_p_l")) > 0)
    sec = {"name": name, "days": days, "daily": list(reversed(dl))[:400],
           "trades": sorted(tr, key=lambda r: (str(r.get("date") or ""), str(r.get("entry_time") or "")), reverse=True)[:500],
           "summary": {"total": last.get("total_p_l"), "realised": last.get("realised_total"),
                       "open_pnl": last.get("open_p_l"), "open_now": (opn[0].get("symbol") if opn else "Flat"),
                       "trades": len(closed), "wins": wins,
                       "avg_net": (round(sum(num(r.get("net_p_l")) for r in closed) / len(closed), 0) if closed else None),
                       "exits": ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])) or "—",
                       "lots": last.get("lots"), "mode": "Live" if mode == "LIVE" else "Paper"}}
    strat = {"id": sid, "name": name, "broker": "AngelOne prices", "basis": "realised (+ open buy in the day), net of charges",
             "mode": "Live" if mode == "LIVE" else "Paper",
             "pnl": round(num(last.get("total_p_l")), 2), "trade_days": len(days), "wins": wins,
             "last": str(last.get("date") or ""),
             "live_pnl": round(num((by_mode["LIVE"] or [{}])[-1].get("total_p_l")), 2),
             "paper_pnl": round(num((by_mode["PAPER"] or [{}])[-1].get("total_p_l")), 2),
             "_hist": round(prev_total, 2), "_sheet_today": (round(num(last.get("total_p_l")) - prev_total, 2)
                                                             if str(last.get("date")) == tday else None)}
    rows = [(str(r.get("date")), num(r.get("net_p_l")), (num(r.get("lots")) or 1) * OB_CAPITAL_PER_LOT,
             str(r.get("mode") or "").upper() == "LIVE") for r in closed]
    return sec, strat, rows


def mix_info():
    """The strategy mix (mix12/mix12.py): members, the switch as the VM has it now, and the backtest behind it."""
    try:
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        from mix12 import mix12
        on = True if DEMO else mix12.is_on()
        return {"on": on, "members": sorted(mix12.MEMBERS), "backtest": mix12.BACKTEST,
                "new_buyers_paper": mix12.NEW_BUYERS_MODE == "1", "max_lots": mix12.MAX_LOTS,
                "bits": {x[0]: x[5] for x in mix12.STRATS}, "live_when_on": list(mix12.LIVE_WHEN_ON),
                "plans": [{"id": k, **v} for k, v in mix12.PLANS.items()],
                "per_lot_month": mix12.PER_LOT_MONTH, "per_lot_peak": mix12.PER_LOT_PEAK}
    except Exception as e:
        return {"on": None, "error": str(e)[:200]}


def deduct_lemonn_charges(R):
    """Lemonn v3 and v4 tabs record P&L before charges: take the estimated charges of their closed legs off, so
    every figure shown is after charges. The sheet itself is not changed."""
    if REPO not in sys.path:
        sys.path.insert(0, REPO)
    import live_ledger

    def charges(r):
        if not num(r.get("qty")):
            return 0.0
        exch = "BFO" if str(r.get("index") or "").upper() == "SENSEX" else "NFO"
        return live_ledger.option_charges(str(r.get("side") or "SELL"), num(r.get("qty")), num(r.get("entry")),
                                          num(r.get("exit")), exch)

    for r in R.get("v3_legs", []):
        if isinstance(r.get("leg_pnl"), float):
            r["leg_pnl"] = round(r["leg_pnl"] - charges(r), 2)
    v4 = {}
    for r in R.get("v4_legs", []):
        if isinstance(r.get("leg_pnl"), float):
            k = (iso_date(r.get("date")), paper_flag_live(r))
            v4[k] = v4.get(k, 0.0) + charges(r)
    for r in R.get("v4_daily", []):
        if isinstance(r.get("day_p_l_before_charges"), float):
            ch = v4.pop((iso_date(r.get("date")), paper_flag_live(r)), 0.0)
            r["day_p_l_before_charges"] = round(r["day_p_l_before_charges"] - ch, 2)


def build(raw, errors):
    R = {k: to_rows(v) for k, v in raw.items() if k != "etf_capital"}
    deduct_lemonn_charges(R)
    cap = capital_row(raw.get("etf_capital"))
    botlog = R.get("etf_botlog", [])

    nav = {}
    for r in botlog:
        if r.get("event") == "DAY DONE":
            m = re.search(r"net worth (-?\d+(?:\.\d+)?)", str(r.get("note") or ""))
            if m:
                nav[str(r.get("date"))] = float(m.group(1))
    etf_nav = [{"date": d, "net_worth": nav[d]} for d in sorted(nav)]
    trade_days = {str(r.get("date")) for r in botlog if r.get("event") in ("NEW", "AVG", "SELL", "CORE 3X")}
    etf_mode = str((botlog[-1] if botlog else {}).get("mode") or "paper").lower()

    v4 = sorted(R.get("v4_daily", []), key=lambda r: str(r.get("date")))
    v4_days = by_date_sum((str(r.get("date")), num(r.get("day_p_l_before_charges")))
                          for r in current_mode(v4, paper_flag_live))
    v4_traded = [r for r in v4 if r.get("decision") and not str(r["decision"]).upper().startswith("SKIP")]

    legs = sorted(R.get("v3_legs", []), key=lambda r: str(r.get("date")))
    v3_days = by_date_sum((str(r.get("date")), r["leg_pnl"]) for r in current_mode(legs, paper_flag_live)
                          if isinstance(r.get("leg_pnl"), float))

    ad = R.get("adaptive_log", [])
    ad_days = by_date_sum((str(r.get("date")), num(r.get("net_pnl")))
                          for r in current_mode(ad, lambda r: "LIVE" in str(r.get("strategy_version", "")).upper())
                          if r.get("session_status") == "TRADED")
    status_by_day = {}
    for r in ad:
        status_by_day.setdefault(str(r.get("date")), set()).add(r.get("session_status"))
    last_day = max(status_by_day) if status_by_day else None
    open_now = (f"Open since {last_day}" if last_day and "ENTERED" in status_by_day[last_day]
                and "TRADED" not in status_by_day[last_day] else "Flat")
    skipped = sum(1 for s in status_by_day.values() if s == {"SKIPPED"})

    today = today_ist()
    tday = today.isoformat()
    intraday = {} if DEMO else intraday_books(today)

    def summ(pairs, mode, last):
        """pairs: (date, pnl, is_live) for EVERY row of the bot. Live and paper P&L are kept apart and both
        kept for good (a bot going live never wipes its paper record); "pnl" = the current mode's total."""
        pairs = list(pairs)
        live_days = by_date_sum((d, v) for d, v, lv in pairs if lv)
        paper_days = by_date_sum((d, v) for d, v, lv in pairs if not lv)
        days = live_days if mode == "Live" else paper_days
        t = next((d["pnl"] for d in days if d["date"] == tday), None)
        tot = round(sum(d["pnl"] for d in days), 2)
        return {"pnl": tot, "trade_days": len(days),
                "wins": sum(1 for d in days if d["pnl"] > 0), "mode": mode, "last": last,
                "live_pnl": round(sum(d["pnl"] for d in live_days), 2), "live_days": len(live_days),
                "paper_pnl": round(sum(d["pnl"] for d in paper_days), 2), "paper_days": len(paper_days),
                "_hist": round(tot - (t or 0), 2), "_sheet_today": t}

    ad_live = lambda r: "LIVE" in str(r.get("strategy_version", "")).upper()  # noqa: E731

    last_v4 = v4[-1] if v4 else {}
    v4_live = bool(last_v4) and str(last_v4.get("paper", "TRUE")).upper() == "FALSE"
    strategies = [
        {"id": "etf", "name": "ETF ki Dukan", "broker": "AngelOne", "basis": "realised + unrealised",
         "mode": "Live" if etf_mode == "live" else "Paper",
         "pnl": round(num(cap.get("realised_net_profit")) + num(cap.get("unrealised_pl")), 2),
         "trade_days": len(trade_days), "wins": None, "last": str(botlog[-1].get("date")) if botlog else "",
         # the ETF tracker tabs have no paper/live marker (paper rows are cleared before going live)
         "live_pnl": 0.0, "paper_pnl": 0.0, "_whole": True,
         "_sheet_today": day_change([{"date": r["date"], "nw": r["net_worth"]} for r in etf_nav], "nw", tday,
                                    num(cap.get("total_capital_added")) or 4000000.0)},
        dict(id="v4", name="Lemonn v4 straddle", broker="AngelOne", basis="net of charges",
             **summ(((str(r.get("date")), num(r.get("day_p_l_before_charges")), paper_flag_live(r)) for r in v4),
                    "Live" if str(last_v4.get("paper", "TRUE")).upper() == "FALSE" else "Paper",
                    str(last_v4.get("date") or "")), days_logged=len(v4), traded=len(v4_traded),
             last_decision=str(last_v4.get("decision") or "none yet")),
        dict(id="v3", name="Lemonn v3 dual session", broker="AngelOne", basis="net of charges",
             **summ(((str(r.get("date")), r["leg_pnl"], paper_flag_live(r)) for r in legs
                     if isinstance(r.get("leg_pnl"), float)),
                    "Live" if legs and str(legs[-1].get("paper")).upper() == "FALSE" else "Paper",
                    v3_days[-1]["date"] if v3_days else "")),
        dict(id="adaptive", name="Adaptive strangle", broker="AngelOne", basis="net of charges",
             **summ(((str(r.get("date")), num(r.get("net_pnl")), ad_live(r)) for r in ad
                     if r.get("session_status") == "TRADED"),
                    "Live" if ad and "LIVE" in str(ad[-1].get("strategy_version", "")).upper() else "Paper",
                    last_day or ""), open_now=open_now, skipped=skipped),
    ]
    # v4 writes a row on skipped days too: count only the days it traded
    strategies[1]["trade_days"] = len({str(r.get("date")) for r in v4_traded if paper_flag_live(r) == v4_live})

    etf_bt_vals = raw.get("etf_bt", [])
    etf_bt_summary = {}
    for r in etf_bt_vals[1:]:
        if not r or not str(r[0]).strip():
            break
        etf_bt_summary[str(r[0])] = cell(r[1] if len(r) > 1 else None)
    yr_at = next((i for i, r in enumerate(etf_bt_vals) if r and r[0] == "Year"), None)
    etf_bt_yearly = to_rows(etf_bt_vals[yr_at:]) if yr_at is not None else []
    for r in etf_bt_yearly:
        if isinstance(r.get("year"), float):
            r["year"] = str(int(r["year"]))

    # Hilega-Milega weekly NIFTY 500 alerts (hilega_milega/hm_alerts.py on GitHub Actions): every signal, no cap;
    # buys only while NIFTY is above its 10-week EMA, sell when green < red or at +50%
    hm_t, hm_w = R.get("hm_trades", []), R.get("hm_weekly", [])
    hm_open = [r for r in hm_t if r.get("status") != "CLOSED"]
    hm_closed = [r for r in hm_t if r.get("status") == "CLOSED"]
    last_w = hm_w[0] if hm_w else {}
    hm_curve = sorted(({"date": str(r.get("week_ending")), "total": r.get("total_p_l_live"), "booked": r.get("booked_p_l_live")}
                       for r in hm_w if isinstance(r.get("total_p_l_live"), float)), key=lambda r: r["date"])
    hm = {"summary": {"week": str(last_w.get("week_ending") or ""),
                      "open_all": last_w.get("open_signals_all"), "open_live": last_w.get("open_live_signals"),
                      "closed_live": last_w.get("closed_live_signals"), "win_rate": last_w.get("win_rate"),
                      "avg_net": last_w.get("avg_net_return"), "vs_nifty": last_w.get("avg_net_vs_nifty"),
                      "open_pnl": last_w.get("open_p_l_live"), "booked_pnl": last_w.get("booked_p_l_live"),
                      "buys": last_w.get("buy_signals"), "sells": last_w.get("sell_signals"),
                      "market": last_w.get("market_filter"), "nifty": last_w.get("nifty"),
                      "nifty_ema10": last_w.get("nifty_10w_ema"), "blocked": last_w.get("signals_not_taken_filter_off"),
                      "targets": last_w.get("target_exits"),
                      "targets_total": sum(1 for r in hm_closed if str(r.get("exit_reason") or "").startswith("+50"))},
          "curve": hm_curve, "open": hm_open, "closed": hm_closed, "signals": R.get("hm_signals", [])[:200]}

    # Hilega-Milega paper trading (hilega_milega/hm_paper.py on the VM): ₹40L, 15 slots of net worth / 15, +50% target
    pt, pd_ = R.get("hmp_trades", []), R.get("hmp_daily", [])
    p_last = pd_[0] if pd_ else {}
    p_closed = [r for r in pt if r.get("status") == "CLOSED"]
    hmp = {"summary": p_last,
           "curve": sorted(({"date": str(r.get("date")), "total": r.get("total_p_l"), "booked": r.get("booked_p_l")}
                            for r in pd_ if isinstance(r.get("total_p_l"), float)), key=lambda r: r["date"]),
           "open": [r for r in pt if r.get("status") == "OPEN"], "closed": p_closed,
           "skipped": [r for r in pt if r.get("status") == "SKIPPED"]}
    strategies.append({"id": "hmp", "name": "Hilega-Milega swing", "broker": "AngelOne prices",
                       "basis": "realised + unrealised, after charges", "mode": "Paper",
                       "pnl": round(num(p_last.get("total_p_l")), 2),
                       "trade_days": len({str(r.get("buy_date")) for r in pt if r.get("status") in ("OPEN", "CLOSED")}
                                         | {str(r.get("sell_date")) for r in p_closed}),
                       "wins": sum(1 for r in p_closed if num(r.get("p_l_after_charges")) > 0),
                       "last": str(p_last.get("date") or ""), "_sheet_today": day_change(hmp["curve"], "total", tday),
                       "live_pnl": 0.0, "paper_pnl": 0.0, "_whole": True})

    # Sunshine & Sunset paper (sunshine_sunset/sns_paper.py on the VM): NIFTY Mon/Tue, SENSEX Wed/Thu, near expiry only
    st_, sd_ = R.get("sns_trades", []), R.get("sns_daily", [])
    sns_days = by_date_sum((str(r.get("date")), r["day_net"])
                           for r in current_mode(sorted(sd_, key=lambda r: str(r.get("date"))),
                                                 lambda r: str(r.get("mode") or "").upper() == "LIVE")
                           if isinstance(r.get("day_net"), float))
    margins = [r["margin_required_with_hedges"] for r in st_ if isinstance(r.get("margin_required_with_hedges"), float)]
    sns = {"days": sns_days, "daily": sorted(sd_, key=lambda r: str(r.get("date")), reverse=True),
           "trades": sorted(st_, key=lambda r: (str(r.get("date")), str(r.get("entry_time") or "")), reverse=True),
           "summary": {"sessions": sum(1 for r in st_ if r.get("status") in ("OPEN", "CLOSED")),
                       "sl_hits": sum(1 for r in st_ for k in ("ce_exit_reason", "pe_exit_reason")
                                      if str(r.get(k) or "").startswith("SL")),
                       "avg_margin": round(sum(margins) / len(margins), 0) if margins else None,
                       "max_margin": max(margins) if margins else None,
                       "open_now": next((f"{r.get('index')} {r.get('session')}" for r in st_ if r.get("status") == "OPEN"), "Flat")}}
    strategies.append(dict(id="sns", name="Sunshine & Sunset", broker="AngelOne prices", basis="net of charges",
                           **summ(((str(r.get("date")), r["day_net"], str(r.get("mode") or "").upper() == "LIVE")
                                   for r in sd_ if isinstance(r.get("day_net"), float)),
                                  "Live" if str((sorted(sd_, key=lambda r: str(r.get("date")))[-1] if sd_ else {}).get("mode") or "").upper() == "LIVE" else "Paper",
                                  sns_days[-1]["date"] if sns_days else
                                  (str(sd_[-1].get("date")) if sd_ else ""))))

    # MACD Heikin-Ashi monthly credit spread (macd_ha/macd_ha_bot.py on the VM): positional NIFTY put / call spreads
    mt, md = R.get("mha_trades", []), sorted(R.get("mha_daily", []), key=lambda r: str(r.get("date")))
    m_last = md[-1] if md else {}
    m_mode = str(m_last.get("mode") or "PAPER").upper()
    m_by_mode = {mm: [r for r in md if str(r.get("mode") or "PAPER").upper() == mm] for mm in ("LIVE", "PAPER")}
    prev_total, realised_before = opening_book(m_by_mode.get(m_mode, []), closed_trades_of(mt, m_mode, "closed"), tday)
    m_closed = [r for r in mt if r.get("status") == "CLOSED" and str(r.get("mode") or "PAPER").upper() == m_mode]
    m_open = [r for r in mt if r.get("status") == "OPEN"]
    m_days = [{"date": str(r.get("date")), "pnl": num(r.get("realised_today")), "cum": num(r.get("total_p_l"))} for r in md]
    mha = {"days": m_days, "daily": list(reversed(md)),
           "trades": sorted(mt, key=lambda r: str(r.get("opened") or ""), reverse=True),
           "signals": list(reversed(R.get("mha_signals", [])))[:240],
           "summary": {"total": m_last.get("total_p_l"), "realised": m_last.get("realised_total"),
                       "open_pnl": m_last.get("open_p_l"), "position": m_last.get("position") or "Flat",
                       "expiry": m_last.get("expiry"), "dte": m_last.get("dte"), "signal": m_last.get("signal"),
                       "signal_text": m_last.get("note"), "margin": m_last.get("margin"),
                       "closed": len(m_closed), "wins": sum(1 for r in m_closed if num(r.get("net_p_l")) > 0),
                       "avg_credit": (round(sum(num(r.get("credit_per_unit")) for r in mt) / len(mt), 2) if mt else None),
                       "open_now": (m_open[0].get("spread") if m_open else "Flat")}}
    strategies.append({"id": "mha", "name": "MACD HA credit spread", "broker": "AngelOne prices",
                       "basis": "realised + open, net of charges",
                       "mode": "Live" if str(m_last.get("mode") or "").upper() == "LIVE" else "Paper",
                       "pnl": round(num(m_last.get("total_p_l")), 2), "trade_days": len(md),
                       "wins": mha["summary"]["wins"], "last": str(m_last.get("date") or ""),
                       # the bot keeps one book per mode, so each mode's P&L is its own last row's running total
                       "live_pnl": round(num((m_by_mode["LIVE"] or [{}])[-1].get("total_p_l")), 2),
                       "paper_pnl": round(num((m_by_mode["PAPER"] or [{}])[-1].get("total_p_l")), 2),
                       # today = change since yesterday's closing total of the same mode
                       "_hist": round(prev_total, 2), "_sheet_today": (round(num(m_last.get("total_p_l")) - prev_total, 2)
                                                                    if str(m_last.get("date")) == tday else None)})
    # MACD's state file gives booked today + the WHOLE open spread P&L (not just today's move), so for
    # this bot today's figure = (realised before today + booked today + open now) - yesterday's total
    mb = intraday.get("mha")
    if mb:
        mb = dict(mb)
        mb["today"] = round(realised_before + mb["realised"] + mb["open"] - prev_total, 2)
        intraday = {**intraday, "mha": mb}

    # SAHI BTST option buying (sahi_btst/sahi_btst_bot.py on the VM): NIFTY / BANKNIFTY / SENSEX, bought 11:00-15:25,
    # sold next morning by 10:30. Same book-keeping as MACD: one book per mode, Daily row = realised + open, net.
    bt_, bd = R.get("sb_trades", []), sorted(R.get("sb_daily", []), key=lambda r: str(r.get("date")))
    b_last = bd[-1] if bd else {}
    b_mode = str(b_last.get("mode") or "PAPER").upper()
    b_by_mode = {mm: [r for r in bd if str(r.get("mode") or "PAPER").upper() == mm] for mm in ("LIVE", "PAPER")}
    b_prev_total, b_real_before = opening_book(b_by_mode.get(b_mode, []), closed_trades_of(bt_, b_mode, "exit_ist"), tday)
    b_closed = [r for r in bt_ if r.get("status") == "CLOSED" and str(r.get("mode") or "PAPER").upper() == b_mode]
    b_open = [r for r in bt_ if r.get("status") == "OPEN" and str(r.get("mode") or "PAPER").upper() in (b_mode, "LIVE")]
    b_days = [{"date": str(r.get("date")), "pnl": num(r.get("realised_today")), "cum": num(r.get("total_p_l"))}
              for r in b_by_mode.get(b_mode, [])]
    reasons = {}
    for r in b_closed:
        k = str(r.get("exit_reason") or "").split(" ")[0] or "?"
        reasons[k] = reasons.get(k, 0) + 1
    b_picks = sorted(R.get("sb_picks", []), key=lambda r: (str(r.get("date")), str(r.get("index")), str(r.get("side"))),
                     reverse=True)
    sb = {"days": b_days, "daily": list(reversed(bd)),
          "trades": sorted(bt_, key=lambda r: str(r.get("bought_ist") or ""), reverse=True),
          "picks": b_picks[:300],
          "summary": {"total": b_last.get("total_p_l"), "realised": b_last.get("realised_total"),
                      "open_pnl": b_last.get("open_p_l"), "open_now": len(b_open),
                      "open_list": ", ".join(str(r.get("symbol")) for r in b_open) or "Flat",
                      "trades": len(b_closed), "wins": sum(1 for r in b_closed if num(r.get("net_p_l")) > 0),
                      "avg_net": (round(sum(num(r.get("net_p_l")) for r in b_closed) / len(b_closed), 0) if b_closed else None),
                      "exits": ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])) or "—",
                      "picks_today": sum(1 for r in b_picks if str(r.get("date")) == tday and r.get("status") in ("WATCH", "BOUGHT", "NO TRIGGER")),
                      "indices_today": " + ".join(sorted({str(r.get("index")) for r in b_picks if str(r.get("date")) == tday},
                                                         key=lambda x: ["NIFTY", "BANKNIFTY", "SENSEX"].index(x)
                                                         if x in ("NIFTY", "BANKNIFTY", "SENSEX") else 9)) or "—",
                      "capital": b_last.get("capital_in_open_buys"), "lots": b_last.get("lots")}}
    strategies.append({"id": "sb", "name": "SAHI BTST option buying", "broker": "AngelOne prices",
                       "basis": "realised + open, net of charges",
                       "mode": "Live" if b_mode == "LIVE" else "Paper",
                       "pnl": round(num(b_last.get("total_p_l")), 2), "trade_days": len(b_days),
                       "wins": sum(1 for d_ in b_days if d_["pnl"] > 0), "last": str(b_last.get("date") or ""),
                       "live_pnl": round(num((b_by_mode["LIVE"] or [{}])[-1].get("total_p_l")), 2),
                       "paper_pnl": round(num((b_by_mode["PAPER"] or [{}])[-1].get("total_p_l")), 2),
                       "_hist": round(b_prev_total, 2), "_sheet_today": (round(num(b_last.get("total_p_l")) - b_prev_total, 2)
                                                                       if str(b_last.get("date")) == tday else None)})
    bb = intraday.get("sb")
    if bb:
        bb = dict(bb)
        bb["today"] = round(b_real_before + bb["realised"] + bb["open"] - b_prev_total, 2)
        intraday = {**intraday, "sb": bb}

    # 45-21 DTE NIFTY strangle (strangle_45_21/strangle_45_21_bot.py on the VM): positional for weeks, NRML. Same
    # book-keeping as MACD: one book per mode, the Daily row's total = realised + the open strangle, net of charges.
    st5, sd5 = R.get("s45_trades", []), sorted(R.get("s45_daily", []), key=lambda r: str(r.get("date")))
    q_last = sd5[-1] if sd5 else {}
    q_mode = str(q_last.get("mode") or "PAPER").upper()
    q_by_mode = {mm: [r for r in sd5 if str(r.get("mode") or "PAPER").upper() == mm] for mm in ("LIVE", "PAPER")}
    q_prev_total, q_real_before = opening_book(q_by_mode.get(q_mode, []), closed_trades_of(st5, q_mode, "closed"), tday)
    q_closed = [r for r in st5 if r.get("status") == "CLOSED" and str(r.get("mode") or "PAPER").upper() == q_mode]
    q_open = [r for r in st5 if r.get("status") in ("OPEN", "OPENING", "CLOSING")]
    q_days = [{"date": str(r.get("date")), "pnl": num(r.get("realised_today")), "cum": num(r.get("total_p_l"))}
              for r in q_by_mode.get(q_mode, [])]
    q_stops = sum(1 for r in q_closed if str(r.get("exit_reason") or "").startswith("STOP"))
    s45 = {"days": q_days, "daily": list(reversed(sd5)),
           "trades": sorted(st5, key=lambda r: str(r.get("opened") or ""), reverse=True),
           "summary": {"total": q_last.get("total_p_l"), "realised": q_last.get("realised_total"),
                       "open_pnl": q_last.get("open_p_l"), "position": q_last.get("position") or "Flat",
                       "expiry": q_last.get("expiry"), "dte": q_last.get("dte"), "next": q_last.get("next_step"),
                       "margin": q_last.get("margin"), "funds": q_last.get("funds"),
                       "closed": len(q_closed), "wins": sum(1 for r in q_closed if num(r.get("net_p_l")) > 0),
                       "stops": q_stops,
                       "credit": (q_open[0].get("credit_per_unit") if q_open else None),
                       "stop_at": (q_open[0].get("stop_at_ce_pe") if q_open else None),
                       "open_now": (q_open[0].get("strikes") if q_open else "Flat")}}
    strategies.append({"id": "s45", "name": "45-21 DTE NIFTY Strangle", "broker": "AngelOne prices",
                       "basis": "realised + open, net of charges",
                       "mode": "Live" if q_mode == "LIVE" else "Paper",
                       "pnl": round(num(q_last.get("total_p_l")), 2), "trade_days": len(q_days),
                       "wins": s45["summary"]["wins"], "last": str(q_last.get("date") or ""),
                       "live_pnl": round(num((q_by_mode["LIVE"] or [{}])[-1].get("total_p_l")), 2),
                       "paper_pnl": round(num((q_by_mode["PAPER"] or [{}])[-1].get("total_p_l")), 2),
                       "_hist": round(q_prev_total, 2), "_sheet_today": (round(num(q_last.get("total_p_l")) - q_prev_total, 2)
                                                                       if str(q_last.get("date")) == tday else None)})
    qb = intraday.get("s45")
    if qb:
        qb = dict(qb)
        qb["today"] = round(q_real_before + qb["realised"] + qb["open"] - q_prev_total, 2)
        intraday = {**intraday, "s45": qb}

    # ORB Retest credit spread (orb_retest/orb_retest_bot.py on the VM): intraday NIFTY weekly spread, one a day.
    # One book per mode; the Daily row's total = realised total (+ the open spread during the day), net of charges.
    otr, odl = R.get("orb_trades", []), sorted(R.get("orb_daily", []), key=lambda r: str(r.get("date")))
    o_last = odl[-1] if odl else {}
    o_mode = str(o_last.get("mode") or "PAPER").upper()
    o_by_mode = {mm: [r for r in odl if str(r.get("mode") or "PAPER").upper() == mm] for mm in ("LIVE", "PAPER")}
    o_prev_total, o_real_before = opening_book(o_by_mode.get(o_mode, []), closed_trades_of(otr, o_mode, "date"), tday)
    o_closed = [r for r in otr if r.get("status") == "CLOSED" and str(r.get("mode") or "PAPER").upper() == o_mode]
    o_open = [r for r in otr if r.get("status") in ("OPEN", "OPENING", "CLOSING")]
    o_days = [{"date": str(r.get("date")), "pnl": num(r.get("realised_today")), "cum": num(r.get("total_p_l"))}
              for r in o_by_mode.get(o_mode, [])]
    orb = {"days": o_days, "daily": list(reversed(odl)),
           "trades": sorted(otr, key=lambda r: (str(r.get("date") or ""), str(r.get("entry_time") or "")), reverse=True),
           "summary": {"total": o_last.get("total_p_l"), "realised": o_last.get("realised_total"),
                       "open_pnl": o_last.get("open_p_l"), "today": o_last.get("trade") or o_last.get("signal"),
                       "range": (f"{o_last.get('or_low')} - {o_last.get('or_high')} ({o_last.get('or_range')}%)"
                                 if o_last.get("or_high") not in (None, "") else None),
                       "dte": o_last.get("dte"), "closed": len(o_closed),
                       "wins": sum(1 for r in o_closed if num(r.get("net_p_l")) > 0),
                       "stops": sum(1 for r in o_closed if str(r.get("exit_reason") or "").startswith("STOP")),
                       "margin": (o_open[0].get("margin") if o_open else o_last.get("margin")),
                       "open_now": (f"{o_open[0].get('sell_symbol')} / {o_open[0].get('hedge_symbol')}" if o_open else "Flat")}}
    strategies.append({"id": "orb", "name": "ORB Retest credit spread", "broker": "AngelOne prices",
                       "basis": "realised (+ open spread in the day), net of charges",
                       "mode": "Live" if o_mode == "LIVE" else "Paper",
                       "pnl": round(num(o_last.get("total_p_l")), 2), "trade_days": len([r for r in o_closed]),
                       "wins": orb["summary"]["wins"], "last": str(o_last.get("date") or ""),
                       "live_pnl": round(num((o_by_mode["LIVE"] or [{}])[-1].get("total_p_l")), 2),
                       "paper_pnl": round(num((o_by_mode["PAPER"] or [{}])[-1].get("total_p_l")), 2),
                       "_hist": round(o_prev_total, 2), "_sheet_today": (round(num(o_last.get("total_p_l")) - o_prev_total, 2)
                                                                       if str(o_last.get("date")) == tday else None)})
    ob = intraday.get("orb")
    if ob:
        ob = dict(ob)
        ob["today"] = round(o_real_before + ob["realised"] + ob["open"] - o_prev_total, 2)
        intraday = {**intraday, "orb": ob}

    # 62.5 BTST (btst625/btst625_bot.py, the SAHI engine with the 62.5 rules): NIFTY CE + PE, bought 09:20-15:25 at
    # 1.5x the 9:20 price, sold next day 09:25. Same tabs layout and book-keeping as SAHI BTST.
    b62, b62_strat, b62_rows, intraday = btst_section(R, "b62", "62.5 BTST option buying", tday, intraday,
                                                      B62_CAPITAL_PER_LOT)
    strategies.append(b62_strat)

    # Option buyers (option_buy/option_buy_bot.py): three intraday NIFTY option-buying strategies, one book each.
    obs, ob_pct = {}, {}
    for sid, name in OB_STRATS:
        obs[sid], st_, ob_pct[sid] = ob_section(R, sid, name, tday)
        strategies.append(st_)

    split_today(strategies, intraday, today)
    head = headline(strategies)

    # ---- daily P&L as % of the margin used that day (options bots) / of capital (ETF, Hilega-Milega paper)
    def diffs(rows, key, base):
        out, prev = [], base
        for r in rows:
            v = r.get(key)
            if isinstance(v, (int, float)):
                out.append((r, v - prev))
                prev = v
        return out
    etf_cap = num(cap.get("total_capital_added")) or 4000000.0
    hmp_cap = num(p_last.get("capital")) or 4000000.0
    mha_rows = []
    for mm in ("LIVE", "PAPER"):
        for d, ch, r in book_changes(m_by_mode[mm], closed_trades_of(mt, mm, "closed")):
            if r is None or r.get("position") not in (None, "", "Flat", "FLAT") or ch:
                mha_rows.append((d, ch, (r or {}).get("margin"), mm == "LIVE"))
    sb_rows = []
    for mm in ("LIVE", "PAPER"):
        for d, ch, r in book_changes(b_by_mode[mm], closed_trades_of(bt_, mm, "exit_ist")):
            # basis: the capital the strategy needs, about ₹50k per lot per index (3 indices), not the premium held
            cap_ = (num((r or {}).get("lots")) or num(b_last.get("lots")) or 1) * SB_CAPITAL_PER_LOT
            if r is None or ch or num(r.get("triggered_today")) or num(r.get("open_now")):
                sb_rows.append((d, ch, cap_, mm == "LIVE"))
    s45_rows = []
    for mm in ("LIVE", "PAPER"):
        for d, ch, r in book_changes(q_by_mode[mm], closed_trades_of(st5, mm, "closed")):
            if r is None or r.get("position") not in (None, "", "Flat", "FLAT") or ch:
                s45_rows.append((d, ch, (r or {}).get("margin"), mm == "LIVE"))
    orb_rows = [(str(r.get("date")), num(r.get("net_p_l")), r.get("margin"), str(r.get("mode") or "").upper() == "LIVE")
                for r in otr if r.get("status") == "CLOSED"]
    pct_src = {
        "v4": [(str(r.get("date")), num(r.get("day_p_l_before_charges")), r.get("margin_needed"), paper_flag_live(r))
               for r in v4_traded],
        "v3": [(str(r.get("date")), r["leg_pnl"], r.get("margin"), paper_flag_live(r))
               for r in legs if isinstance(r.get("leg_pnl"), float)],
        "adaptive": [(str(r.get("date")), num(r.get("net_pnl")), r.get("margin_used"), ad_live(r))
                     for r in ad if r.get("session_status") == "TRADED"],
        "sns": [(str(r.get("date")), r["day_net"], r.get("max_margin_with_hedges"),
                 str(r.get("mode") or "").upper() == "LIVE") for r in sd_ if isinstance(r.get("day_net"), float)],
        "mha": mha_rows,
        "sb": sb_rows,
        "s45": s45_rows,
        "orb": orb_rows,
        "b62": b62_rows,
        **ob_pct,
        "etf": [(r["date"], ch, etf_cap, etf_mode == "live") for r, ch in diffs(etf_nav, "net_worth", etf_cap)],
        "hmp": [(r["date"], ch, hmp_cap, False) for r, ch in diffs(hmp["curve"], "total", 0.0)],
    }
    pct = {}
    for k, rows in pct_src.items():
        days = pct_days(rows)
        pct[k] = {"days": days, "summary": pct_summary(days),
                  "basis": "capital" if k in ("etf", "hmp", "sb", "b62", "ce3", "pe3", "ce5") else "margin"}
    return {
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "owner": OWNER,
        "playbook": playbook(),
        "calendar": market_calendar(),
        "errors": errors,
        **head,
        "total_pnl": head["live_total"],      # the header number: live money only (user's choice, 3 Dec 2026)
        "strategies": strategies,
        "pct": pct,
        "realised": demo_realised(realised_book(R)) if DEMO else realised_book(R),
        "etf": {"capital": cap, "nav": etf_nav,
                "open": [r for r in R.get("etf_holdings", []) if r.get("status") == "OPEN"],
                "botlog": list(reversed(botlog))[:80], "sold": list(reversed(R.get("etf_sold", [])))},
        "v4": {"days": v4_days, "log": list(reversed(v4))},
        "v3": {"days": v3_days, "legs": list(reversed(legs))},
        "adaptive": {"days": ad_days, "log": list(reversed(ad))},
        "hm": hm,
        "hmp": hmp,
        "sns": sns,
        "mha": mha,
        "sb": sb,
        "s45": s45,
        "orb": orb,
        "b62": b62,
        "ob": obs,
        "mix": mix_info(),
        "backtests": {"library": strategy_library(raw, errors), "tradetron": R.get("tt_backtests", []), "v4_monthly": R.get("tt_v4_monthly", []),
                      "etf_summary": etf_bt_summary, "etf_yearly": etf_bt_yearly},
    }


def demo_raw():
    return {**strategy_snapshot(),
        "etf_capital": [["Total capital added", "₹4,000,000"], ["Realised net profit", "-"], ["Free cash", "₹3,920,235"],
                        ["Open positions / max", "2 / 30"], ["Unrealised P/L (open + core)", "₹130"],
                        ["Net worth (capital + unrealised)", "₹4,000,130"]],
        "etf_holdings": [["Buy date", "NSE symbol", "Type", "Qty", "Buy price", "Status", "CMP", "Current value", "Lot P/L %", "row id"],
                         ["25-Nov-2026", "SAMPLE1", "ETF", "288", "₹138.52", "OPEN", "₹138.58", "₹39,911", "0.0%", "5"]],
        "etf_botlog": [["Date", "Time", "Mode", "Event", "Symbol", "Qty", "Price", "Value", "Net P&L", "Note"],
                       ["2026-11-25", "15:10:07", "paper", "DAY DONE", "", "", "", "", "0", "cash 1; net worth 4000000"]],
        "v4_daily": [["Date", "Decision", "Day P&L (before charges)", "Paper"], ["2026-11-25", "SKIP: gap", "0", "TRUE"]],
        "v3_legs": [["Date", "Session", "Symbol", "Leg_PnL", "Paper"], ["2026-11-23", "AFTERNOON_ATM", "SAMPLE", "-100", "TRUE"]],
        "adaptive_log": [["Date", "Timestamp", "Strategy_Version", "Session_Status", "Net_PnL"],
                         ["2026-11-24", "15:20:00", "SAMPLE LIVE", "TRADED", "500"]],
        "hm_trades": [["Trade id", "Symbol", "Status", "Source", "Buy signal week", "Momentum score",
                       "Entry date (next open)", "Entry price", "Target price (+50%)", "Exit reason", "Last price", "Return %",
                       "Net return % (after 0.18%/side)", "NIFTY same period %", "Net vs NIFTY %", "P&L ₹ per signal",
                       "Weeks held"],
                      ["", "SAMPLE2", "BUY AT NEXT OPEN", "live", "2026-12-24", "88", "", "", "", "", "", "", "", "", "", "", ""],
                      ["SAMPLE1-2026-11-06", "SAMPLE1", "OPEN", "backtest seed", "2026-11-06", "74", "2026-11-09", "100", "150",
                       "", "104", "4", "", "1.2", "", "3800", "3"]],
        "hmp_trades": [["Trade id", "Symbol", "Status", "Buy signal week", "Buy RSI", "Momentum score", "1Y gain % at signal",
                        "Buy date", "Buy price", "Target price", "Qty", "Buy value ₹", "Buy charges ₹", "Sell signal week",
                        "Sell RSI", "Exit reason", "Sell date", "Sell price", "Sell value ₹", "Sell charges ₹", "Last price",
                        "P&L ₹ (after charges)", "Return %", "Days held", "Note"],
                       ["SAMPLE2-2026-12-24", "SAMPLE2", "OPEN", "2026-12-24", "56", "88", "45", "2026-12-28", "250", "375",
                        "1066", "266500", "290", "", "", "", "", "", "", "", "262", "12210", "4.6", "0", "slot 1/15"],
                       ["SAMPLE3-2026-12-24", "SAMPLE3", "SKIPPED", "2026-12-24", "55", "40", "30", "2026-12-28", "61000", "",
                        "0", "", "", "", "", "", "", "", "", "", "", "", "", "", "no free slot (15 held)"]],
        "hmp_daily": [["Date", "Time (IST)", "Capital ₹", "Cash ₹", "Invested ₹ (cost)", "Market value ₹", "Open P&L ₹",
                       "Booked P&L ₹", "Total P&L ₹", "Net worth ₹", "Return %", "Open positions", "Closed trades",
                       "Win rate %", "Skipped signals", "Slots", "Target exits"],
                      ["2026-12-28", "15:30", "4000000", "3733210", "266790", "279292", "12210", "0", "12210", "4012210",
                       "0.31", "1", "0", "", "1", "15", "0"]],
        "sns_trades": [["Entry id", "Date", "Day", "Index", "Expiry", "DTE", "Session", "Status", "Lots", "Qty",
                        "Spot at entry", "ATM strike", "Hedge CE", "Hedge CE buy", "Hedge CE sell", "Hedge PE",
                        "Hedge PE buy", "Hedge PE sell", "Hedges confirmed at", "Short CE", "CE sell", "CE SL", "CE exit",
                        "CE exit time", "CE exit reason", "Short PE", "PE sell", "PE SL", "PE exit", "PE exit time",
                        "PE exit reason", "Premium collected ₹", "Gross P&L ₹", "Charges ₹", "Net P&L ₹",
                        "Margin required ₹ (with hedges)", "Margin without hedges ₹", "Margin source", "Entry time",
                        "Exit time", "Note"],
                       ["2026-12-01 NIFTY AM", "2026-12-01", "Tue", "NIFTY", "2026-12-01", "0", "AM", "CLOSED", "5", "325",
                        "26010", "26000", "SAMPLE26250CE", "4.9", "1.2", "SAMPLE25750PE", "4.7", "2.1", "09:21:01",
                        "SAMPLE26000CE", "120", "180", "95", "10:16:00", "TIME EXIT", "SAMPLE26000PE", "110", "165",
                        "166", "09:48:12", "SL 50%", "74750", "-11427", "512", "-11939", "98765", "456789",
                        "AngelOne API", "09:22:01", "10:16:01", ""]],
        "sns_daily": [["Date", "Day", "Index", "Expiry", "DTE", "Status", "AM net ₹", "PM net ₹", "Day gross ₹", "Charges ₹",
                       "Day net ₹", "Trailing SL", "Max margin ₹ (with hedges)", "Lots", "Note", "Updated (IST)"],
                      ["2026-12-01", "Tue", "NIFTY", "2026-12-01", "0", "TRADED", "-11939", "6200", "-4700", "1039",
                       "-5739", "", "98765", "5", "", "2026-12-01 15:14"]],
        "mha_trades": [["Trade id", "Mode", "Side", "Spread", "Expiry", "Lots", "Qty", "Opened", "Spot at entry", "Short",
                        "Short sell", "Hedge", "Hedge buy", "Credit per unit", "Credit ₹", "Margin ₹", "Margin source",
                        "Entry signal", "Status", "Closed", "Short exit", "Hedge exit", "Exit reason", "Gross P&L ₹",
                        "Charges ₹", "Net P&L ₹", "Days held", "Short last", "Hedge last", "Note"],
                       ["MHA-20261202-1001-BULL", "PAPER", "BULL", "Put credit spread", "2026-12-29", "5", "325",
                        "2026-12-02 10:01", "26010", "SAMPLE25800PE", "186.5", "SAMPLE25300PE", "88.2", "98.3", "31948",
                        "612000", "AngelOne API", "BULL confirmed (sample)", "OPEN", "", "", "", "", "3250", "120",
                        "3130", "0", "176.5", "88.2", ""]],
        "mha_daily": [["Date", "Mode", "Position", "Expiry", "DTE", "Signal", "MACD", "Signal line", "HA close",
                       "Bull ref (HA high of up-cross)", "Bear ref (HA low of down-cross)", "Spot", "Open P&L ₹",
                       "Realised today ₹", "Realised total ₹", "Total P&L ₹", "Margin ₹", "Lots", "Note", "Updated (IST)"],
                      ["2026-12-02", "PAPER", "BULL PE 25800/25300", "2026-12-29", "27", "BULL", "21.4", "15.2",
                       "26040", "25980", "25700", "26030", "3130", "0", "0", "3130", "612000", "5", "BULL confirmed (sample)",
                       "2026-12-02 15:35"]],
        "mha_signals": [["Candle (IST)", "Open", "High", "Low", "Close", "HA open", "HA high", "HA low", "HA close", "MACD",
                         "Signal", "Histogram", "Cross", "Bull confirmed", "Bear confirmed", "Bot action"],
                        ["2026-12-02 09:15-10:00", "25990", "26060", "25970", "26040", "25960", "26060", "25960", "26015",
                         "21.4", "15.2", "6.2", "", "YES", "", "BULL entry"]],
        "sb_trades": [["Trade id", "Mode", "Index", "Side", "Symbol", "Expiry", "Lots", "Qty", "Pick date", "9:25 price",
                       "Trigger", "Bought (IST)", "Buy price", "SL", "Status", "Exit (IST)", "Exit price", "Exit reason",
                       "Next-day high", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Last price", "Note"],
                      ["SB-20261201-NIFTY-CE", "PAPER", "NIFTY", "CE", "SAMPLE26300CE", "2026-12-08", "1", "65", "2026-12-01",
                       "62.4", "81.1", "2026-12-01 13:42", "81.3", "40.65", "CLOSED", "2026-12-02 09:48", "104.2",
                       "TRAIL 15% off high 122.80", "122.8", "1488", "62", "1426", "104.2", ""],
                      ["SB-20261202-SENSEX-PE", "PAPER", "SENSEX", "PE", "SAMPLE84500PE", "2026-12-04", "1", "20", "2026-12-02",
                       "60.1", "78.15", "2026-12-02 11:20", "78.4", "39.2", "OPEN", "", "", "", "", "210", "45", "165", "88.9", ""]],
        "sb_daily": [["Date", "Mode", "Picks", "Triggered today", "Exited today", "Open now", "Realised today ₹",
                      "Open P&L ₹", "Realised total ₹", "Total P&L ₹", "Capital in open buys ₹", "Lots", "Note", "Updated (IST)"],
                     ["2026-12-01", "PAPER", "6", "1", "0", "1", "0", "560", "0", "560", "5285", "1", "", "2026-12-01 15:38"],
                     ["2026-12-02", "PAPER", "5", "1", "1", "1", "1426", "165", "1426", "1591", "1568", "1",
                      "NIFTY CE TRAIL 15% +1,426", "2026-12-02 15:38"]],
        "sb_picks": [["Pick id", "Date", "Mode", "Index", "Side", "Expiry", "Strike", "Symbol", "9:25 price", "Trigger",
                      "Status", "Detail", "Updated (IST)"],
                     ["2026-12-02 SENSEX PE", "2026-12-02", "PAPER", "SENSEX", "PE", "2026-12-04", "84500", "SAMPLE84500PE",
                      "60.1", "78.15", "BOUGHT", "bought 78.40 at 11:20:04", "2026-12-02 11:20"],
                     ["2026-12-02 NIFTY CE", "2026-12-02", "PAPER", "NIFTY", "CE", "2026-12-08", "26350", "SAMPLE26350CE",
                      "63.0", "81.9", "NO TRIGGER", "never reached 81.90 by 15:25", "2026-12-02 15:26"]],
        "s45_trades": [["Trade id", "Mode", "Expiry", "Lots", "Qty", "Opened", "DTE at entry", "Spot at entry", "Strikes",
                        "CE symbol", "CE sold", "PE symbol", "PE sold", "Credit per unit", "Credit ₹", "Stop at CE+PE",
                        "Margin ₹", "Margin source", "Funds at entry ₹", "Status", "Closed", "DTE at exit",
                        "CE bought back", "PE bought back", "Exit reason", "Gross P&L ₹", "Charges ₹", "Net P&L ₹",
                        "Days held", "CE last", "PE last", "Note"],
                       ["S45-2026-12-29", "PAPER", "2026-12-29", "1", "65", "2026-11-13 15:15", "46", "25900",
                        "26700 CE / 25100 PE", "SAMPLE26700CE", "52.1", "SAMPLE25100PE", "61.4", "113.5", "7378", "283.75",
                        "228400", "AngelOne API", "512000", "CLOSED", "2026-12-08 15:15", "21", "21.3", "24.9",
                        "EXIT 21 DTE at 15:15", "4290", "121", "4169", "25", "21.3", "24.9", ""],
                       ["S45-2027-01-26", "PAPER", "2027-01-26", "1", "65", "2026-12-14 15:15", "43", "26020",
                        "26800 CE / 25250 PE", "SAMPLE26800CE", "49.8", "SAMPLE25250PE", "50.6", "100.4", "6526", "251",
                        "231000", "AngelOne API", "498000", "OPEN", "", "", "", "", "", "910", "60", "850", "3",
                        "41.2", "45.2", ""]],
        "s45_daily": [["Date", "Mode", "Position", "Expiry", "DTE", "Spot", "CE last", "PE last", "Open P&L ₹",
                       "Realised today ₹", "Realised total ₹", "Total P&L ₹", "Margin ₹", "Funds ₹", "Lots", "Next step",
                       "Note", "Updated (IST)"],
                      ["2026-12-08", "PAPER", "Flat", "", "", "25980", "", "", "0", "4169", "4169", "4169", "", "",
                       "1", "entry 2026-12-14 15:15: 26 Jan expiry at 43 DTE", "", "2026-12-08 15:15"],
                      ["2026-12-15", "PAPER", "NIFTY 26800 CE / 25250 PE strangle", "2027-01-26", "42", "26050",
                       "41.2", "45.2", "850", "0", "4169", "5019", "231000", "498000", "1",
                       "exit 2027-01-05 15:15 (42 DTE now)", "", "2026-12-15 15:15"]],
        "orb_trades": [["Trade id", "Mode", "Date", "Direction", "DTE", "Expiry", "Lots", "Qty", "OR high", "OR low",
                        "OR range %", "First break", "Retest at", "Entry time", "Spot at entry", "Sell symbol", "Sold at",
                        "Hedge symbol", "Hedge delta", "Hedge bought at", "Credit per unit", "Margin ₹", "Margin source",
                        "Funds ₹", "Status", "Exit time", "Exit reason", "Short bought back", "Hedge sold", "Gross P&L ₹",
                        "Charges ₹", "Net P&L ₹", "Short last", "Hedge last", "Note"],
                       ["ORB-2026-12-10", "PAPER", "2026-12-10", "UP (sell PE spread)", "3", "2026-12-15", "3", "195",
                        "26050", "26000", "0.192", "09:50", "10:00", "10:01:05", "26060", "SAMPLE26050PE", "143.6",
                        "SAMPLE25600PE", "0.106", "19.3", "124.3", "135000", "AngelOne API", "500000", "CLOSED",
                        "15:15:00", "TIME 15:15", "68.5", "5.4", "11957", "158", "11799", "68.5", "5.4", ""]],
        "orb_daily": [["Date", "Mode", "DTE", "Expiry", "OR high", "OR low", "OR range %", "First break", "Signal",
                       "Trade", "Realised today ₹", "Realised total ₹", "Open P&L ₹", "Total P&L ₹", "Margin ₹", "Lots",
                       "Note", "Updated (IST)"],
                      ["2026-12-09", "PAPER", "4", "2026-12-15", "25990", "25890", "0.385", "DOWN 10:12", "no trade",
                       "", "0", "0", "0", "0", "", "3", "closed beyond the other side at 10:40 (reversal, not a retest)",
                       "2026-12-09 15:30"],
                      ["2026-12-10", "PAPER", "3", "2026-12-15", "26050", "26000", "0.192", "UP 09:50", "retest UP 10:00",
                       "UP: sell SAMPLE26050PE / buy SAMPLE25600PE", "11799", "11799", "0", "11799", "135000", "3", "",
                       "2026-12-10 15:30"]],
        "ob_trades": [["Trade id", "Strategy", "Mode", "Date", "Signal candle", "Entry time", "Spot", "Symbol", "Strike",
                       "Expiry", "Lots", "Qty", "Buy price", "SL now", "Peak", "Status", "Exit time", "Exit price",
                       "Exit reason", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Last price", "Signal detail", "Note"],
                      ["OB-ce3-20261217-1", "CE buy 3-min (version E)", "PAPER", "2026-12-17", "10:42", "10:45:03", "26180",
                       "SAMPLE26300CE", "26300", "2026-12-22", "2", "130", "251.2", "213.5", "331.0", "CLOSED", "13:51:07",
                       "301.5", "TRAIL SL 301.5", "6539", "92", "6447", "301.5", "RSI 78.1, close 26180 > R1 26120", ""],
                      ["OB-pe3-20261218-1", "PE buy 3-min (V3)", "PAPER", "2026-12-18", "11:06", "11:09:02", "26010",
                       "SAMPLE25900PE", "25900", "2026-12-22", "2", "130", "198.4", "138.9", "214.0", "CLOSED", "11:57:05",
                       "171.9", "ST EXIT", "-3445", "88", "-3533", "171.9", "RSI 22.4, ADX 27", ""],
                      ["OB-ce5-20261218-1", "CE buy 5-min (best)", "PAPER", "2026-12-18", "14:10", "14:15:04", "26090",
                       "SAMPLE26200CE", "26200", "2026-12-22", "2", "130", "246.0", "209.1", "262.0", "OPEN", "", "", "",
                       "1040", "45", "995", "254.0", "RSI 72.3, close > R1 and BB upper", ""]],
        "ob_daily": [["Day id", "Date", "Strategy", "Mode", "Signals", "Trades", "Realised today ₹", "Open P&L ₹",
                      "Realised total ₹", "Total P&L ₹", "Lots", "Note", "Updated (IST)"],
                     ["2026-12-17 ce3", "2026-12-17", "CE buy 3-min (version E)", "PAPER", "1", "1", "6447", "0", "6447",
                      "6447", "2", "SAMPLE26300CE TRAIL SL +6,447", "2026-12-17 15:30"],
                     ["2026-12-18 pe3", "2026-12-18", "PE buy 3-min (V3)", "PAPER", "1", "1", "-3533", "0", "-3533",
                      "-3533", "2", "SAMPLE25900PE ST EXIT -3,533", "2026-12-18 15:30"],
                     ["2026-12-18 ce5", "2026-12-18", "CE buy 5-min (best)", "PAPER", "1", "1", "0", "995", "0", "995",
                      "2", "", "2026-12-18 14:30"]],
        "b62_trades": [["Trade id", "Mode", "Index", "Side", "Symbol", "Expiry", "Lots", "Qty", "Pick date", "9:20 price",
                        "Trigger", "Bought (IST)", "Buy price", "SL", "Status", "Exit (IST)", "Exit price", "Exit reason",
                        "Next-day high", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Last price", "Note"],
                       ["B62-20261216-NIFTY-PE", "PAPER", "NIFTY", "PE", "SAMPLE25800PE", "2026-12-22", "1", "65",
                        "2026-12-16", "61.8", "92.7", "2026-12-16 12:05", "93.0", "46.5", "CLOSED", "2026-12-17 09:25",
                        "121.4", "TIME 09:25", "130.2", "1846", "58", "1788", "121.4", ""]],
        "b62_daily": [["Date", "Mode", "Picks", "Triggered today", "Exited today", "Open now", "Realised today ₹",
                       "Open P&L ₹", "Realised total ₹", "Total P&L ₹", "Capital in open buys ₹", "Lots", "Note", "Updated (IST)"],
                      ["2026-12-16", "PAPER", "2", "1", "0", "1", "0", "420", "0", "420", "6045", "1", "", "2026-12-16 15:38"],
                      ["2026-12-17", "PAPER", "2", "0", "1", "0", "1788", "0", "1788", "1788", "0", "1",
                       "NIFTY PE TIME 09:25 +1,788", "2026-12-17 15:38"]],
        "b62_picks": [["Pick id", "Date", "Mode", "Index", "Side", "Expiry", "Strike", "Symbol", "9:20 price", "Trigger",
                       "Status", "Detail", "Updated (IST)"],
                      ["2026-12-17 NIFTY CE", "2026-12-17", "PAPER", "NIFTY", "CE", "2026-12-22", "26350", "SAMPLE26350CE",
                       "63.1", "94.65", "NO TRIGGER", "never reached 94.65 by 15:25", "2026-12-17 15:26"]],
        "hm_signals": [["Alert time (IST)", "Signal week", "Signal", "Symbol", "Weekly close", "RSI(9)", "Green EMA3",
                        "Red WMA21", "Momentum score", "3M gain %", "1Y gain %", "Note"],
                       ["2026-12-24 16:45", "2026-12-24", "BUY", "SAMPLE2", "250", "61.2", "58", "52", "88", "18", "45", ""]],
        "hm_weekly": [["Week ending", "NIFTY", "NIFTY 10w EMA", "Market filter", "Buy signals", "Signals not taken (filter off)",
                       "Sell signals", "Target exits", "Open signals (all)", "Open live signals", "Open P&L ₹ (live)",
                       "Booked P&L ₹ (live)", "Total P&L ₹ (live)", "Closed live signals"],
                      ["2026-12-31", "26100", "25900", "ON (buys allowed)", "9", "0", "3", "1", "40", "9", "12000", "0", "12000", "0"],
                      ["2026-12-24", "25800", "25850", "OFF (no new buys)", "0", "8", "12", "0", "38", "0", "0", "0", "0", "0"]],
    }


def demo_realised(book):
    """Demo page only: about 14 months of made-up booked days so the day / month / year views have something to show."""
    import datetime as dt
    import random
    rnd = random.Random(7)
    rows = list(book["rows"])
    d, end = dt.date(2025, 10, 1), today_ist()
    while d <= end:
        if d.weekday() < 5:
            for bot, mode, p, size in (("v4", "Paper", 0.35, 9000), ("adaptive", "Live", 0.45, 7000), ("sns", "Paper", 0.3, 6000),
                                       ("orb", "Paper", 0.2, 8000), ("sb", "Live", 0.25, 5000), ("etf", "Paper", 0.15, 4000),
                                       ("ce3", "Paper", 0.12, 5000), ("pe3", "Paper", 0.12, 4000), ("b62", "Paper", 0.3, 2500),
                                       ("shop", "Own", 0.08, 6000)):
                if rnd.random() < p:
                    rows.append({"date": d.isoformat(), "bot": bot, "mode": mode,
                                 "pnl": round(rnd.gauss(size * 0.12, size), 2), "n": 1 + (rnd.random() < 0.2)})
        d += dt.timedelta(days=1)
    rows.sort(key=lambda r: (r["date"], r["bot"]))
    return {**book, "rows": rows}


_cache = {"at": 0.0, "data": None}
_lock = threading.Lock()


def get_data():
    with _lock:
        if _cache["data"] is None or time.time() - _cache["at"] > CACHE_SECS:
            if DEMO:
                raw, errors = demo_raw(), {}
            else:
                raw, errors = fetch_raw()
            _cache["shop"] = raw.get("shop_trades", [])
            _cache["data"] = build(raw, errors)
            _cache["at"] = time.time()
        return {**_cache["data"], "hm_daily": hm_daily_scan()}


# ---------------------------------------------------------------- live desk: today's line, live bots, switches
_DASH_DIR = os.path.dirname(os.path.abspath(__file__))
if _DASH_DIR not in sys.path:   # also when server.py is loaded by path (tests, run_all_tests)
    sys.path.insert(0, _DASH_DIR)
import live_desk  # noqa: E402

import shopping  # noqa: E402

GH_TOKEN = CFG.get("DASH_GH_TOKEN", "")
GH_REPO = CFG.get("DASH_GH_REPO", "sanjeevkpune/nifty-algo-bot")
PIN = live_desk.PinGuard(CFG.get("DASH_SETTINGS_PIN", ""))
_runs = {"at": 0.0, "runs": []}
_apply_lock = threading.Lock()


def switches_off_reason():
    if not CFG.get("DASH_SETTINGS_PIN"):
        return "Add DASH_SETTINGS_PIN to /etc/trade-config/dashboard.env to turn the switches on."
    if not GH_TOKEN and not DEMO:
        return "Add DASH_GH_TOKEN (GitHub token, this repo, Actions read and write) to /etc/trade-config/dashboard.env."
    return ""


def settings_runs():
    if time.time() - _runs["at"] > 30:
        _runs.update(at=time.time(), runs=live_desk.recent_runs(GH_TOKEN, GH_REPO))
    return _runs["runs"]


def demo_points():
    import math
    pts, t = [], 9 * 60 + 15
    while t <= 15 * 60 + 30:
        k = (t - 555) / 375
        live = round(4200 * math.sin(k * 3.1) + 2600 * k + 300 * math.sin(k * 23), 0)
        pts.append({"t": f"{t // 60:02d}:{t % 60:02d}", "account": live + 180, "account_open": 4, "live": live,
                    "paper": round(900 * k, 0), "bots": {"adaptive": round(live * .4), "v4": round(live * .35),
                                                          "sns": round(live * .25)}})
        t += 5
    return pts


def demo_history(start, end, tf):
    """Fake saved days for the demo page: the last ~120 trading days, minute points, a random walk per day."""
    import datetime as dt
    import random
    tfm = live_desk.TIMEFRAMES[tf]
    bars, d, today = [], start, today_ist()
    now = live_desk.now_ist()
    while d <= min(end, today):
        if d.weekday() < 5 and (today - d).days < 170:
            r = random.Random(d.toordinal())
            acc = live = gap = 0.0
            pts = []
            for i in range(391 if d < today else min(391, max(1, now.hour * 60 + now.minute - 554))):
                live += r.gauss(0.6, 160)
                gap = (gap if i else 0.0) + r.gauss(-1.5, 25)       # hand trades / charges make the account drift off
                acc = live + gap
                t = 555 + i
                pts.append({"t": f"{t // 60:02d}:{t % 60:02d}", "account": round(acc), "live": round(live),
                            "bots": {"adaptive": round(live * .4), "v4": round(live * .35), "sns": round(live * .25)}})
            bars += live_desk.bars_for_day(d, pts, tfm)
        d += dt.timedelta(days=1)
    bars = bars[-live_desk.MAX_BARS:]
    return {"tf": tf, "from": start.isoformat(), "to": end.isoformat(), "bars": bars,
            "days": len({b["d"] for b in bars}), "first_day": (today - dt.timedelta(days=169)).isoformat(),
            "saved_days": 120, "truncated": False, "bytes_on_disk": 120 * 15000}


def pnl_history(query):
    """/api/pnl_history?tf=5m&from=2026-11-01&to=2026-12-10 -> bars (live_desk.history)."""
    import datetime as dt
    from urllib.parse import parse_qs
    q = {k: v[-1] for k, v in parse_qs(query or "").items()}
    today = today_ist()
    try:
        end = dt.date.fromisoformat(q.get("to") or today.isoformat())
        start = dt.date.fromisoformat(q.get("from") or (end - dt.timedelta(days=30)).isoformat())
    except ValueError:
        raise ValueError("Dates must look like 2026-12-10.")
    if start > end:
        start, end = end, start
    tf = q.get("tf") or "5m"
    if DEMO:
        if tf not in live_desk.TIMEFRAMES:
            raise ValueError("Unknown timeframe.")
        return demo_history(start, end, tf)
    return live_desk.history(start, end, tf, today)


def hm_daily():
    """Daily Hilega-Milega scan results, if that scanner has written its file (hilega_milega/state/hm_daily.json)."""
    try:
        with open(os.path.join(REPO, "hilega_milega", "state", "hm_daily.json")) as f:
            return json.load(f)
    except Exception:
        return None


def plan40l_info(fields=None):
    """₹40L Plan B (plan40l/plan40l.py): the plan itself + what its 08:32 check and 15:57 snapshot last wrote
    (state/plan40l_status.json) + the last 90 day-end pot values. Demo mode makes up a believable status."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("plan40l", os.path.join(REPO, "plan40l", "plan40l.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out = {"plan": mod.static_info(), "settings": fields}
        v = {f["key"]: f["value"] for f in fields or []}      # the saved settings, not this process's environment
        if v:
            out["plan"].update(mode=v["PLAN40L_MODE"], start_date=v["PLAN40L_START_DATE"],
                               withdraw=int(v["PLAN40L_WITHDRAW"]), from_month=int(v["PLAN40L_WITHDRAW_FROM_MONTH"]),
                               reserve_months=int(v["PLAN40L_RESERVE_MONTHS"]))
        if DEMO:
            pots = {"etf": 1462000, "hm": 1438000, "liquid": 900000, "cash": 215000, "mtm": 0, "other": 0}
            pots["total"] = sum(pots.values())
            out["status"] = {"updated": "demo", "month": 0, "pots": pots, "liquid_src": "PLAN40L_LIQUID_VALUE",
                             "cover": {"now": {"ok": True, "sell": 743000, "prem": 32176, "spare": 606362,
                                               "reserve_months": 6.1, "problems": []},
                                       "start": {"ok": True, "sell": 743000, "prem": 146000, "spare": 492000,
                                                 "reserve_months": 4.9, "problems": []},
                                       "full": {"ok": False, "sell": 1196000, "prem": 324190, "spare": 102810,
                                                "reserve_months": 1.0,
                                                "problems": ["option premium needs ₹324,190 cash, have ₹215,000"]},
                                       "full_ready": False},
                             "gaps": [{"what": "Hilega-Milega capital", "now": "4000000", "want": "1450000"}]}
            out["values"] = []
            return out
        out["status"] = mod._json(os.path.join(mod.state_dir(), "plan40l_status.json")) or {}
        out["values"] = mod.read_csv("plan40l_values.csv")[-90:]
        out["withdrawals"] = mod.read_csv("plan40l_withdrawals.csv")[-24:]
        return out
    except Exception as e:
        return {"error": str(e)[:200]}


def hand_closed_today(day):
    """Legs the user closed by hand in the AngelOne app today, as the bots booked them (hand_close.py)."""
    try:
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        import hand_close
        return hand_close.events(day)
    except Exception as e:
        print(f"hand-close events not read: {e}", flush=True)
        return []


def live_data():
    today = today_ist()
    data = get_data()
    st = live_desk.current_settings(DEMO)
    run, saved = st["running"], st["saved"]
    by_id = {s["id"]: s for s in data.get("strategies", [])}
    hand = [] if DEMO else hand_closed_today(today)
    bots = []
    for bid, _, _, _, unit in live_desk.BOTS:
        s, r = by_id.get(bid, {}), run[bid]
        nxt = (saved or {}).get(bid)
        bots.append({"id": bid, "name": s.get("name", bid), "live": r["live"], "size": r["size"], "unit": unit,
                     "today": s.get("today"), "today_src": s.get("today_src"), "open_legs": s.get("open_legs"),
                     "unpriced": s.get("unpriced"), "live_pnl": s.get("live_pnl"), "paper_pnl": s.get("paper_pnl"),
                     "next": nxt, "indices": r.get("indices"),
                     "hand": [e for e in hand if e.get("id") == bid]})
    if DEMO:
        health = {b["id"]: {"state": "ok", "text": "sample data"} for b in bots}
    else:
        health = live_desk.bot_health({b["id"]: b["open_legs"] for b in bots}, holidays())
    for b in bots:
        b["health"] = health.get(b["id"])
    pts = demo_points() if DEMO else live_desk.read_day(today)
    mix = {**mix_info(), "on": run["mix"]["on"], "next": (saved or {}).get("mix", {}).get("on"),
           "paused": run["mix"].get("paused", 0), "next_paused": (saved or {}).get("mix", {}).get("paused"),
           "ids": list(live_desk.MIX_IDS)}
    return {"day": today.isoformat(), "points": pts, "bots": bots, "mix": mix,
            "saved_known": st["saved_known"], "switches_off": switches_off_reason(),
            "runs": [] if DEMO else settings_runs(), "hm_daily": hm_daily(), "plan40l": plan40l_info(st.get("plan")),
            "headline": data.get("headline"), "sample_secs": SAMPLE_SECS}


def settings_change(req, apply, ip):
    off = switches_off_reason()
    if off:
        return {"ok": False, "error": off}
    try:
        inputs = live_desk.to_inputs(req)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    st = live_desk.current_settings(DEMO)
    if not st["saved_known"] and not DEMO:
        return {"ok": False, "error": "Could not read the saved settings from the VM metadata; nothing changed."}
    res = live_desk.check(inputs, st.get("_saved_text", ""), st.get("_ekd", ""))
    if not apply or not res["ok"]:
        return res
    if not res["changed"]:
        return {**res, "ok": False, "error": "Nothing to change."}
    ok, why = PIN.check(req.get("pin"))
    if not ok:
        if why == "locked":
            alert(f"⚠️ Strategy Desk: 5 wrong settings PINs from {ip}. Switches locked for 30 minutes.")
            why = "Too many wrong PINs: switches locked for 30 minutes (Telegram told)."
        return {"ok": False, "error": why}
    if DEMO:
        return {**res, "dispatched": False, "note": "Demo mode: nothing sent to GitHub."}
    with _apply_lock:
        try:
            live_desk.dispatch(GH_TOKEN, GH_REPO, inputs)
        except Exception as e:
            return {"ok": False, "error": f"Could not start the Bot settings workflow: {e}"}
    _runs["at"] = 0.0
    print(f"settings change sent from {ip}: {inputs['strategy']} {inputs['mode']} {inputs['lots'] or inputs['etf_buy_amount']}"
          f" {inputs['sahi_indices']} {inputs.get('mix', '')} {inputs.get('mix_plan', '')} {inputs.get('plan', '')}"
          f" {inputs.get('plan_settings', '')}", flush=True)
    return {**res, "dispatched": True}


SHOP = shopping.ShopDesk(CFG, _sheets_client, V2_SHEET, SA_FILE, DEMO)


def shop_data():
    """RSI shopping list tab: the user's sheet (read-only copy), the bottom-15 check, ideas and the manual trades."""
    get_data()      # the trades tab rides in the dashboard's own V2 batch read (no extra Google read)
    values = SHOP.demo_trade_values() if DEMO else _cache.get("shop", [])
    return SHOP.snapshot(values)


def shop_change(req, path, ip):
    """Record / close / cancel a manual trade. Same settings PIN (and lock-out) as the bot switches."""
    if not CFG.get("DASH_SETTINGS_PIN"):
        return {"ok": False, "error": "Add DASH_SETTINGS_PIN to /etc/trade-config/dashboard.env to record trades."}
    ok, why = PIN.check(req.get("pin"))
    if not ok:
        if why == "locked":
            alert(f"⚠️ Strategy Desk: 5 wrong PINs from {ip} (trade record). Locked for 30 minutes.")
            why = "Too many wrong PINs: locked for 30 minutes (Telegram told)."
        return {"ok": False, "error": why}
    try:
        with _apply_lock:
            if path.endswith("/add"):
                res = SHOP.add_trade(req)
            else:
                get_data()
                res = SHOP.close_trade(req, _cache.get("shop", []))
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"Could not write to the V2 sheet: {str(e)[:200]}"}
    if res.get("ok"):
        _cache["at"] = 0.0          # read the trades tab again on the next request
        print(f"shopping trade {path.rsplit('/', 1)[-1]} from {ip}: {res.get('added') or req.get('id')}", flush=True)
    return res


def alert(msg):
    try:
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        import notify
        notify.send("", msg, token=CFG.get("TELEGRAM_BOT_TOKEN"), chat_id=CFG.get("TELEGRAM_CHAT_ID"), loud=True)
    except Exception as e:
        print(f"alert not sent: {e}", flush=True)


SAMPLE_SECS = int(CFG.get("DASH_SAMPLE_SECS", "60"))


def holidays():
    try:
        return [r["date"] for r in market_calendar() if r.get("type", "").lower().startswith("nse holiday")
                or "holiday" in str(r.get("type", "")).lower()]
    except Exception:
        return []


SHOP.holidays = holidays


# ---------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    server_version = "StrategyDesk/1.0"

    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args), flush=True)

    def authed(self):
        if not PASSWORD:
            return False
        h = self.headers.get("Authorization", "")
        if not h.startswith("Basic "):
            return False
        try:
            u, _, p = base64.b64decode(h[6:]).decode("utf-8").partition(":")
        except Exception:
            return False
        return hmac.compare_digest(u, USER) and hmac.compare_digest(p, PASSWORD)

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            return self.send(200, b"ok", "text/plain")
        if not self.gate():   # allowed IP, then password (a wrong one waits 1 s, which slows guessing)
            return
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "static", "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/data":
            try:
                body = json.dumps(get_data()).encode()
                return self.send(200, body, "application/json")
            except Exception as e:
                return self.send(500, json.dumps({"error": str(e)[:300]}).encode(), "application/json")
        if path == "/api/shop":
            try:
                return self.send(200, json.dumps(shop_data(), default=str).encode(), "application/json")
            except Exception as e:
                return self.send(500, json.dumps({"error": str(e)[:300]}).encode(), "application/json")
        if path == "/api/pnl_history":
            try:
                body = json.dumps(pnl_history(self.path.partition("?")[2]), separators=(",", ":")).encode()
                return self.send(200, body, "application/json")
            except ValueError as e:
                return self.send(400, json.dumps({"error": str(e)[:300]}).encode(), "application/json")
            except Exception as e:
                return self.send(500, json.dumps({"error": str(e)[:300]}).encode(), "application/json")
        if path == "/api/live":
            try:
                return self.send(200, json.dumps(live_data()).encode(), "application/json")
            except Exception as e:
                return self.send(500, json.dumps({"error": str(e)[:300]}).encode(), "application/json")
        self.send(404, b"not found", "text/plain")

    def gate(self):
        """Shared checks for every request: allowed IP and password. True when the request may go on."""
        if not ip_allowed(self.client_address[0]):
            self.send(403, b"forbidden", "text/plain")
            return False
        if not self.authed():
            time.sleep(1)
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Strategy Desk", charset="UTF-8"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def do_POST(self):
        if not self.gate():
            return
        # Only the page itself may post: a custom header (a cross-site form cannot set it) and, when the
        # browser sends one, an Origin that matches this server.
        origin, host = self.headers.get("Origin", ""), self.headers.get("Host", "")
        if self.headers.get("X-Desk") != "1" or (origin and origin.split("://", 1)[-1] != host):
            return self.send(403, b"forbidden", "text/plain")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
        except Exception:
            return self.send(400, b"bad request", "text/plain")
        path = self.path.split("?")[0]
        if path in ("/api/shop/add", "/api/shop/close"):
            res = shop_change(req, path, self.client_address[0])
            return self.send(200 if res.get("ok") else 400, json.dumps(res).encode(), "application/json")
        if path not in ("/api/settings/check", "/api/settings/apply"):
            return self.send(404, b"not found", "text/plain")
        res = settings_change(req, apply=path.endswith("apply"), ip=self.client_address[0])
        return self.send(200 if res.get("ok") else 400, json.dumps(res).encode(), "application/json")


if __name__ == "__main__":
    if not PASSWORD:
        raise SystemExit("DASH_PASSWORD is not set (setup_dashboard.sh writes /etc/trade-config/dashboard.env).")
    if not DEMO:
        live_desk.Sampler(intraday_books, holidays(), SAMPLE_SECS).start()
        SHOP.start()      # refreshes only while the RSI shopping list tab was viewed in the last SHOP_IDLE_MINS
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    cert, key = CFG.get("DASH_TLS_CERT", ""), CFG.get("DASH_TLS_KEY", "")
    scheme = "http"
    if CFG.get("DASH_TLS", "0") == "1" and cert and key and os.path.exists(cert) and os.path.exists(key):
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        # handshake in the request thread, so a slow or plain-HTTP client can never block accept()
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        scheme = "https"
    print(f"Strategy Desk on {scheme}://0.0.0.0:{PORT} (demo={DEMO}, switches={'off' if switches_off_reason() else 'on'})",
          flush=True)
    srv.serve_forever()
