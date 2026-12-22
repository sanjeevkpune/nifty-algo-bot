#!/usr/bin/env python3
"""RSI shopping list for the Strategy Desk (tab "RSI shopping list", 10 Dec 2026).

What it does
  1. Keeps a read-only copy of the user's own Google Sheet "MySwingTradingTracker", tab ShoppingList (top 15 stocks
     above their 20 DMA and bottom 15 below it) and the MasterTracker rows behind it. Nothing is ever written there.
  2. Checks each "Bottom 15" stock for reversal signs on the daily and weekly chart (RSI turning up, bullish RSI
     divergence, bullish candles, buying volume, support, short-term and weekly trend; 10 points) and in its open
     interest (AngelOne, market hours: futures build-up and put writers defending a strike near the price; 2 points).
     Score out of 12 with OI (strong >= 7, early >= 4), out of 10 without (strong >= 6, early >= 3).
  3. Reads recent news for each of them (Google News RSS, India edition; Yahoo Finance search as a backup) and
     tags the headlines (results, regulator / legal, broker downgrade, stake sale, ...), then lists the likely
     reasons it is falling (with the market, group-wide, stock-specific, below the 200 DMA, the news tags).
  4. Suggests an option-selling trade for F&O stocks only: sell a put (strong signs), a put credit spread (early
     signs) or wait (still falling; a bear call spread above the 20 DMA is shown as the alternative). Strikes come
     from AngelOne's scrip master (real strikes, lot sizes, monthly expiries), premiums and margin from AngelOne.
  5. 09:00 Telegram "morning view": every bottom-15 stock with its verdict, score and idea (charts checked after the
     08:10 AngelOne login, on yesterday's candle). Then an alert (loud) when a bottom-15 stock reaches "strong reversal signs" on today's candle, 09:45-15:30,
     once per stock per day (SHOP_ALERT_LEVEL=early also alerts early signs, and again if it moves up to strong).
     With the score, the signs, OI, the first likely reason and the option idea with its credit and margin.
  6. Records the user's own manual trades on these stocks in the V2 sheet tab "Shopping Trades" (PIN-protected,
     like the bot switches) and shows open P&L at the last price and booked P&L. From 17 Dec 2026 the day-end job
     shop_autorecord.py (15:54) also reads the AngelOne trade book and writes the trades the user did not record.

Load it puts on shared limits. From 08:12 to 16:24 on weekdays (while the shared AngelOne session is saved; VM on
08:00-16:30) it keeps refreshing whether or not the tab is open (SHOP_MARKET_ALWAYS=1); otherwise only while the tab
was opened in the last SHOP_IDLE_MINS.
  * Google Sheets (one service account for every bot, ~60 reads/min): the shopping sheet is read once every
    SHOP_SYNC_SECS (120 s) = 2 reads (open + one batch). The trades tab rides in the dashboard's existing V2 batch.
  * AngelOne (5000 price calls/hour for the whole account, ao_session.quote_meter), market hours only, through the
    session the 8:10 login already saved (never logs in), every call counted in the shared meter:
      - one batched LTP call every SHOP_PRICE_SECS (300 s) for the ideas and open trades,
      - OI every SHOP_OI_SECS (900 s): FULL quotes of the futures and ~30 strikes per stock, 50 per call (~10-18
        calls), plus 4 OI build-up calls and 1 put-call-ratio call (separate AngelOne endpoints),
      - one margin call per idea every SHOP_MARGIN_SECS (3600 s).
    About 100-150 price calls an hour in all (2-3% of the account's 5000). If the whole account has already used
    SHOP_AO_MAX_PCT (85%) of its hourly limit, the tab waits (the bots slow themselves from 80%) and retries in a
    minute, showing the last prices with their time meanwhile.
  * Daily candles (17 Dec 2026): the finished candles are fetched ONCE A DAY per stock (NIFTY + bottom 15, ~16
    getCandleData calls a day, SHOP_CANDLE_GAP 1.2 s apart because the bots share that endpoint) and kept in
    state/shop_candles.json; a refused call ("exceeding access rate") waits 3 s / 10 s, then AngelOne history rests
    SHOP_CANDLE_REST (300 s). Yahoo is the backup, SHOP_YAHOO_GAP (3 s) apart, resting SHOP_YAHOO_REST (900 s) after
    a 429. Today's candle for all of them is ONE batched FULL quote every 15 minutes (1 price call). If both sources
    fail, the last saved candles are used and the tab says so.
  * Google News: 15 calls every 30 minutes.

Settings (/etc/trade-config/dashboard.env, all optional)
  SHOP_GSHEET_ID     the shopping sheet (default: the user's MySwingTradingTracker)
  SHOP_SYNC_SECS=120 SHOP_PRICE_SECS=300 SHOP_MARGIN_SECS=3600 SHOP_NEWS_SECS=1800 SHOP_IDLE_MINS=30
  SHOP_MIN_DTE=12    days to expiry below which the next month's expiry is used
  SHOP_ACTIVE_FROM=08:12 SHOP_ACTIVE_UNTIL=16:24 (always refreshing in this window) SHOP_DIGEST_AT=09:00 ("" = off)
  SHOP_ALERTS=1 SHOP_ALERT_LEVEL=strong (or early) SHOP_ALERT_FROM=09:45 SHOP_ALERT_UNTIL=15:30
  SHOP_AO_MAX_PCT=85 SHOP_OI_SECS=900 SHOP_MARKET_ALWAYS=1 (0 = only while the tab is viewed) SHOP_NEWS=1
  SHOP_CANDLE_GAP=1.2 SHOP_CANDLE_REST=300 SHOP_YAHOO_GAP=3 SHOP_YAHOO_REST=900

Run `python3 dashboard/shopping.py --scrip` to rebuild the slim F&O scrip file by hand (the dashboard does it once
a day in a child process, so the 40 MB download never sits in the dashboard's memory).
"""
import csv
import datetime as dt
import io
import json
import math
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
STATE_DIR = os.path.join(REPO, "state")
ANALYSIS_FILE = os.path.join(STATE_DIR, "shop_analysis.json")
SCRIP_FILE = os.path.join(STATE_DIR, "shop_scrip.json")
SCRIP_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
DEFAULT_SHOP_SHEET = "1XrtTIbylMBviw5mdv1TtAXarAy1w8d1-szioEuCz1w4"
TRADE_TAB = "Shopping Trades"
TRADE_HEADER = ["Trade id", "Group", "Entered (IST)", "Stock", "Instrument", "Side", "Symbol", "Token", "Exchange",
                "Expiry", "Strike", "Lots", "Lot size", "Qty", "Entry price", "Status", "Exit date", "Exit price",
                "Charges ₹", "P&L ₹", "Idea at entry", "Note", "Updated (IST)"]
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}


def _f(v):
    """'1,320.70' / '-10.20%' / '₹1,186' / 26.6 -> float, else None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[₹,%\s]", "", str(v))
    try:
        return float(s)
    except ValueError:
        return None


def now_ist():
    return dt.datetime.now(IST)


def in_window(start, end, t=None):
    """Weekday and start <= HH:MM <= end (IST)."""
    t = t or now_ist()
    return t.weekday() < 5 and start <= t.strftime("%H:%M") <= end


def market_open(t=None):
    t = t or now_ist()
    return t.weekday() < 5 and (9 * 60 + 15) <= t.hour * 60 + t.minute <= (15 * 60 + 40)


# ---------------------------------------------------------------- the user's sheet
def parse_shopping(values):
    """ShoppingList values (from row 1 or 2) -> {"top": [...], "bottom": [...]}. The header row is the one whose first
    cell is 'Name'; top 15 = columns A-F, bottom 15 = G-L (name, CMP, 20 DMA, CMP vs 20D %, 1 day %, RSI)."""
    rows = values or []
    at = next((i for i, r in enumerate(rows) if r and str(r[0]).strip().lower() == "name"), None)
    out = {"top": [], "bottom": []}
    if at is None:
        return out
    keys = ("name", "cmp", "dma20", "vs20_pct", "chg1d_pct", "rsi")
    for r in rows[at + 1:]:
        r = list(r) + [""] * 12
        for side, off in (("top", 0), ("bottom", 6)):
            name = str(r[off]).strip()
            if name:
                d = {"name": name}
                for k, v in zip(keys[1:], r[off + 1:off + 6]):
                    d[k] = _f(v)
                out[side].append(d)
    return out


MASTER_KEYS = {"ticker": "ticker", "name": "name", "cmp": "cmp", "1_day": "d1", "3_day": "d3", "5_day": "d5",
               "2_week": "w2", "1_month": "m1", "dma_20": "dma20", "cmp_vs_20d": "vs20", "dma_50": "dma50",
               "dma_100": "dma100", "dma_200": "dma200", "52_wk_high": "hi52", "52_wk_low": "lo52",
               "technical_suggestion": "tech", "general_option_strategy": "opt_note", "rsi_14": "rsi"}


def parse_master(values):
    """MasterTracker values -> {name: {...}}, with the NSE symbol from the ticker (NSE:ADANIGREEN -> ADANIGREEN)."""
    if not values:
        return {}
    head = [re.sub(r"[^a-z0-9]+", "_", str(h).lower()).strip("_") for h in values[0]]
    out = {}
    for r in values[1:]:
        d = {}
        for i, h in enumerate(head):
            k = MASTER_KEYS.get(h)
            if k and i < len(r):
                d[k] = r[i] if k in ("ticker", "name", "tech", "opt_note") else _f(r[i])
        if d.get("name"):
            tk = str(d.get("ticker") or "")
            d["symbol"] = tk.split(":", 1)[-1].strip().upper() if tk else ""
            out[str(d["name"]).strip()] = d
    return out


def sa_email(sa_file):
    try:
        with open(sa_file) as f:
            return json.load(f).get("client_email", "")
    except Exception:
        return ""


def read_sheet(client_factory, sheet_id, sa_file=""):
    """(shopping, master, source, error). Service account first (2 reads); if it has no access, the public CSV export
    (works only when the sheet is shared 'anyone with the link can view')."""
    err = None
    try:
        sh = client_factory().open_by_key(sheet_id)
        res = sh.values_batch_get(["ShoppingList!A1:L40", "MasterTracker!A1:R400"])
        vr = res.get("valueRanges", [])
        return (parse_shopping(vr[0].get("values", []) if vr else []),
                parse_master(vr[1].get("values", []) if len(vr) > 1 else []), "service account", None)
    except Exception as e:
        err = str(e)[:200]
    try:
        def csv_tab(tab):
            url = (f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&headers=0&sheet="
                   + urllib.parse.quote(tab))
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                body = r.read().decode("utf-8", "replace")
            if body.lstrip().startswith("<"):
                raise RuntimeError("sheet is not public")
            return list(csv.reader(io.StringIO(body)))
        return parse_shopping(csv_tab("ShoppingList")), parse_master(csv_tab("MasterTracker")), "public link", None
    except Exception:
        email = sa_email(sa_file)
        hint = f" Share the sheet with {email} as Viewer." if email else ""
        return None, None, None, f"Shopping sheet not readable: {err}.{hint}"


# ---------------------------------------------------------------- candles (Yahoo, daily)
YAHOO_ERR = {"last": ""}     # why the last Yahoo call failed (shown on the tab)
# Yahoo answers 429 to bursts from one address. Calls are spaced YAHOO_GAP seconds apart, a 429 is never retried
# at once, and after one Yahoo is left alone for YAHOO_REST seconds (the tab says until when).
YAHOO_GAP = float(os.environ.get("SHOP_YAHOO_GAP", "3"))
YAHOO_REST = float(os.environ.get("SHOP_YAHOO_REST", "900"))
_YAHOO = {"last_call": 0.0, "rest_until": 0.0}


def _yahoo_pace():
    wait = YAHOO_GAP - (time.time() - _YAHOO["last_call"])
    if wait > 0:
        time.sleep(wait)
    _YAHOO["last_call"] = time.time()


def yahoo_resting():
    """'' or why Yahoo is not being asked right now (resting after a 429)."""
    if time.time() < _YAHOO["rest_until"]:
        until = dt.datetime.fromtimestamp(_YAHOO["rest_until"], IST).strftime("%H:%M")
        return f"Yahoo: resting after 429 (too many requests) until {until}"
    return ""


def yahoo_daily(ysym, rng="1y", timeout=20):
    """{'t': [date], 'o','h','l','c','v': [...]} oldest first, or None. Today's candle is the day so far."""
    last = None
    rest = yahoo_resting()
    if rest:
        YAHOO_ERR["last"] = rest
        return None
    for attempt in range(2):
        host = "query1" if attempt % 2 == 0 else "query2"
        url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ysym)}?"
               + urllib.parse.urlencode({"range": rng, "interval": "1d"}))
        try:
            _yahoo_pace()
            try:
                import requests   # same client as hm_daily.py, which Yahoo answers from the VM
                rr = requests.get(url, headers=UA, timeout=timeout)
                if rr.status_code == 429:
                    raise RuntimeError("Yahoo 429 (too many requests)")
                rr.raise_for_status()
                j = rr.json()
            except ImportError:
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                    j = json.loads(r.read())
            res = ((j.get("chart") or {}).get("result") or [None])[0]
            if not res or not res.get("timestamp"):
                YAHOO_ERR["last"] = "Yahoo sent no candles"
                return None
            q = res["indicators"]["quote"][0]
            out = {k: [] for k in "tohlcv"}
            for i, ts in enumerate(res["timestamp"]):
                c = q["close"][i]
                if c is None:
                    continue
                d = dt.datetime.fromtimestamp(ts, IST).date()
                vals = [q[k][i] for k in ("open", "high", "low", "close", "volume")]
                if out["t"] and out["t"][-1] == d:
                    for k in "tohlcv":
                        out[k].pop()
                out["t"].append(d)
                for k, v in zip("ohlcv", vals):
                    out[k].append(float(v) if v is not None else (c if k != "v" else 0.0))
            if len(out["t"]) < 30:
                YAHOO_ERR["last"] = "Yahoo sent too few candles"
                return None
            return out
        except Exception as e:
            last = e
            if "429" in str(e) or "too many requests" in str(e).lower():
                _YAHOO["rest_until"] = time.time() + YAHOO_REST
                break
            time.sleep(2 + 2 * attempt)
    YAHOO_ERR["last"] = "Yahoo: " + (str(last)[:90] or type(last).__name__)
    print(f"shopping: Yahoo {ysym}: {last}", flush=True)
    return None


NIFTY_TOKEN = "99926000"


def ao_daily(smart, token, exchange="NSE", days=400, now=None):
    """Daily candles from AngelOne's historical API (getCandleData, ONE_DAY), same shape as yahoo_daily, or None.
    Today's candle is the day so far (in market hours)."""
    now = now or now_ist()
    frm = (now - dt.timedelta(days=days)).strftime("%Y-%m-%d 09:15")
    res = smart.getCandleData({"exchange": exchange, "symboltoken": str(token), "interval": "ONE_DAY",
                               "fromdate": frm, "todate": now.strftime("%Y-%m-%d %H:%M")}) or {}
    rows = res.get("data") or []
    out = {k: [] for k in "tohlcv"}
    for r in rows:
        try:
            d = dt.date.fromisoformat(str(r[0])[:10])
            vals = [float(x) for x in r[1:6]]
        except Exception:
            continue
        if out["t"] and out["t"][-1] == d:
            for k in "tohlcv":
                out[k].pop()
        out["t"].append(d)
        for k, v in zip("ohlcv", vals):
            out[k].append(v)
    return out if len(out["t"]) >= 30 else None


CANDLE_CACHE_FILE = os.path.join(STATE_DIR, "shop_candles.json")


def history_only(c, today):
    """The finished daily candles (before today): what the cache keeps. Today's candle comes from a quote."""
    if not c:
        return None
    n = sum(1 for d in c["t"] if d < today)
    return {k: list(v[:n]) for k, v in c.items()} if n >= 30 else None


def candles_to_json(c):
    return {**{k: c[k] for k in "ohlcv"}, "t": [d.isoformat() for d in c["t"]]}


def candles_from_json(j):
    try:
        return {**{k: [float(x) for x in j[k]] for k in "ohlcv"}, "t": [dt.date.fromisoformat(x) for x in j["t"]]}
    except Exception:
        return None


def quote_day(q):
    """The session a FULL quote is for (today when the quote does not say)."""
    try:
        return dt.datetime.strptime(str(q.get("exchTradeTime") or q.get("exchFeedTime"))[:11], "%d-%b-%Y").date()
    except Exception:
        return now_ist().date()


def previous_session(today, holidays=()):
    """The last trading day before today: every chart should reach at least this far."""
    d = today - dt.timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in holidays:
        d -= dt.timedelta(days=1)
    return d


def with_today(hist, q):
    """History + today's candle from a FULL quote {open, high, low, ltp, tradeVolume, exchTradeTime}, if the quote
    is for a day after the last finished candle (on a holiday the quote is the last session's, already in history)."""
    if not hist or not q:
        return hist
    day = quote_day(q)
    o, h, l, c = (_f(q.get(k)) for k in ("open", "high", "low", "ltp"))
    if not (o and h and l and c) or day <= hist["t"][-1]:
        return hist
    out = {k: list(v) for k, v in hist.items()}
    for k, v in zip("tohlcv", (day, o, h, l, c, _f(q.get("tradeVolume")) or 0.0)):
        out[k].append(v)
    return out


def rsi_series(closes, n=14):
    """Wilder RSI, same length as closes (None for the first n)."""
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(closes)):
        ag = (ag * (n - 1) + gains[i - 1]) / n
        al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def ema(vals, n):
    out, k, e = [], 2 / (n + 1), None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def weekly(c):
    """Daily candles -> weekly closes / lows (ISO week), oldest first."""
    wk, out = None, {"t": [], "c": [], "l": [], "h": []}
    for t, h, l, cl in zip(c["t"], c["h"], c["l"], c["c"]):
        key = t.isocalendar()[:2]
        if key != wk:
            wk = key
            out["t"].append(t)
            out["c"].append(cl)
            out["l"].append(l)
            out["h"].append(h)
        else:
            out["t"][-1], out["c"][-1] = t, cl
            out["l"][-1], out["h"][-1] = min(out["l"][-1], l), max(out["h"][-1], h)
    return out


def candle_pattern(o, h, l, c, i):
    """Bullish candle at bar i (needs i-2 .. i): name or ''."""
    if i < 2:
        return ""
    body, rng = abs(c[i] - o[i]), (h[i] - l[i]) or 1e-9
    lower, upper = min(o[i], c[i]) - l[i], h[i] - max(o[i], c[i])
    down_before = c[i - 1] < o[i - 1]
    if down_before and c[i] > o[i] and o[i] <= c[i - 1] and c[i] >= o[i - 1] and body > abs(c[i - 1] - o[i - 1]):
        return "Bullish engulfing"
    if (c[i - 2] < o[i - 2] and abs(c[i - 1] - o[i - 1]) < 0.4 * abs(c[i - 2] - o[i - 2])
            and c[i] > o[i] and c[i] > (o[i - 2] + c[i - 2]) / 2):
        return "Morning star"
    if down_before and c[i] > o[i] and o[i] < c[i - 1] and c[i] > (o[i - 1] + c[i - 1]) / 2 and c[i] < o[i - 1]:
        return "Piercing line"
    if lower >= 2 * body and upper <= max(body, 0.1 * rng) and lower >= 0.55 * rng:
        return "Hammer" if c[i] >= o[i] else "Hammer (red body)"
    if down_before and c[i] > o[i] and o[i] > c[i - 1] and c[i] < o[i - 1] and body < 0.6 * abs(c[i - 1] - o[i - 1]):
        return "Bullish harami"
    return ""


CHART_MAX, OI_MAX = 10, 2


def score_verdict(signs, max_pts=CHART_MAX):
    """Score = points of the signs found, minus 1 for each warning (at most 2). Verdict scales with the maximum:
    out of 10 (chart only) strong >= 6, early >= 3; out of 12 (with OI) strong >= 7, early >= 4."""
    score = sum(s["pts"] for s in signs) - min(2, sum(1 for s in signs if s.get("bad")))
    score = max(0, score)
    strong, early = round(0.6 * max_pts), round(0.3 * max_pts)
    return score, ("Strong reversal signs" if score >= strong else ("Early signs" if score >= early else "Still falling")), max_pts


BUILDUPS = ("Long Built Up", "Short Built Up", "Short Covering", "Long Unwinding")


def buildup_of(pct, oi_chg):
    """Futures: price up + OI up = long build-up, price up + OI down = short covering, price down + OI up = short
    build-up, price down + OI down = long unwinding."""
    if pct is None or oi_chg is None or oi_chg == 0:
        return ""
    if pct >= 0:
        return "Long Built Up" if oi_chg > 0 else "Short Covering"
    return "Short Built Up" if oi_chg > 0 else "Long Unwinding"


def oi_summary(spot, fut_q, chain_q, buildup_api=None, pcr_api=None, prev_oi=None):
    """OI picture of one stock. fut_q: FULL quote of the near-month future; chain_q: [(strike, 'CE'/'PE', quote)] of the
    near expiry; buildup_api: (label, OI change) from AngelOne's OI build-up list; prev_oi: futures OI at the last
    reading of an earlier day (for the change when the stock is not on AngelOne's list)."""
    out = {}
    if fut_q:
        oi = _f(fut_q.get("opnInterest"))
        pct = _f(fut_q.get("percentChange"))
        out.update(fut_ltp=_f(fut_q.get("ltp")), fut_pct=pct, fut_oi=oi)
        chg = None
        if buildup_api and buildup_api[1] is not None:
            chg = buildup_api[1]
        elif oi is not None and prev_oi:
            chg = oi - prev_oi
        out["fut_oi_chg"] = chg
        if chg is not None and oi:
            base = oi - chg
            out["fut_oi_chg_pct"] = round(chg / base * 100, 2) if base else None
        out["buildup"] = (buildup_api[0] if buildup_api and buildup_api[0] else buildup_of(pct, chg))
        out["buildup_src"] = "AngelOne OI build-up" if buildup_api and buildup_api[0] else ("vs last reading" if chg is not None else "")
    ce = [(k, _f(q.get("opnInterest")) or 0) for k, t, q in chain_q if t == "CE"]
    pe = [(k, _f(q.get("opnInterest")) or 0) for k, t, q in chain_q if t == "PE"]
    if ce and pe:
        ce_oi, pe_oi = sum(x for _, x in ce), sum(x for _, x in pe)
        out["pcr"] = round(pe_oi / ce_oi, 2) if ce_oi else None
        below = [(k, x) for k, x in pe if k <= spot and x > 0]
        above = [(k, x) for k, x in ce if k >= spot and x > 0]
        if below:
            k, x = max(below, key=lambda t: t[1])
            out["pe_wall"], out["pe_wall_oi"] = k, x
        if above:
            k, x = max(above, key=lambda t: t[1])
            out["ce_wall"], out["ce_wall_oi"] = k, x
    if pcr_api is not None:
        out["pcr_api"] = pcr_api
    return out


def oi_signs(oi, spot):
    """Two OI signs (1 point each) for the reversal check."""
    if not oi:
        return []
    out = []
    b = oi.get("buildup") or ""
    chg = oi.get("fut_oi_chg_pct")
    txt = f"futures {oi.get('fut_pct', 0):+.2f}%, OI {chg:+.1f}%" if chg is not None and oi.get("fut_pct") is not None else ""
    if b in ("Short Covering", "Long Built Up"):
        out.append({"key": "oi_fut", "label": "Futures OI: " + b.lower(), "ok": True, "pts": 1, "bad": False,
                    "detail": (txt + " · " if txt else "") + ("shorts are buying back" if b == "Short Covering" else "fresh buying")})
    elif b == "Short Built Up":
        out.append({"key": "oi_fut", "label": "Futures OI: short build-up", "ok": False, "pts": 0, "bad": True,
                    "detail": (txt + " · " if txt else "") + "fresh shorts while the price falls"})
    else:
        out.append({"key": "oi_fut", "label": "Futures OI", "ok": False, "pts": 0, "bad": False,
                    "detail": ((txt + " · ") if txt else "") + ("long unwinding: longs exiting, selling may be tiring"
                                                               if b == "Long Unwinding" else "no build-up data yet")})
    pw, pcr = oi.get("pe_wall"), oi.get("pcr")
    ok = bool(pw and spot and pw >= 0.95 * spot and (pcr or 0) >= 0.8)
    det = []
    if pw:
        det.append(f"highest put OI at {pw:g} ({(pw / spot - 1) * 100:+.1f}%)")
    if oi.get("ce_wall"):
        det.append(f"call wall {oi['ce_wall']:g}")
    if pcr is not None:
        det.append(f"PCR {pcr:.2f}")
    out.append({"key": "oi_put", "label": "Put writers defending", "ok": ok, "pts": 1 if ok else 0, "bad": False,
                "detail": ", ".join(det) or "option chain OI not read yet"})
    return out


def merge_oi(an, oi):
    """Chart analysis + OI signs -> score out of 12 (out of 10 when there is no OI reading)."""
    if not an:
        return an
    an = dict(an)
    extra = oi_signs(oi, an.get("close"))
    if not oi:
        an["max_score"] = CHART_MAX
        return an
    signs = [s for s in an["signs"] if not s["key"].startswith("oi_")] + extra
    an["signs"] = signs
    an["score"], an["verdict"], an["max_score"] = score_verdict(signs, CHART_MAX + OI_MAX)
    an["oi"] = oi
    if oi.get("pe_wall"):
        an["pe_wall"] = oi["pe_wall"]
    return an


def analyse(c, nifty=None):
    """Reversal check on daily candles c (+ NIFTY candles for the market comparison). Score 0-10 and the signs."""
    o, h, l, cl, v = c["o"], c["h"], c["l"], c["c"], c["v"]
    n = len(cl)
    r = rsi_series(cl)
    i = n - 1
    signs = []

    def sign(key, label, ok, pts, detail, bad=False):
        signs.append({"key": key, "label": label, "ok": bool(ok), "pts": pts if ok else 0, "detail": detail,
                      "bad": bad})

    # 1. RSI turning up (2)
    r_now, r_prev = r[i], r[i - 1]
    low5 = min(x for x in r[-6:] if x is not None)
    if r_now is not None and r_prev is not None:
        hook = r_now > r_prev and low5 < 35
        tick = r_now > r_prev
        sign("rsi_turn", "RSI turning up", hook or tick, 2 if hook else 1,
             f"RSI {r_prev:.1f} → {r_now:.1f}" + (f", low {low5:.1f} in 5 days (oversold hook)" if hook else
                                                    (" (ticking up)" if tick else " (still falling)")))
    # 2. bullish RSI divergence (2): a lower price low in the last 5 bars with a higher RSI low than the low 6-30 bars ago
    div, ddet = False, "no divergence"
    if n > 35:
        a = min(range(n - 5, n), key=lambda k: l[k])
        b = min(range(n - 30, n - 5), key=lambda k: l[k])
        if r[a] is not None and r[b] is not None and l[a] < l[b] and r[a] > r[b] + 2:
            div, ddet = True, f"price low {l[a]:.1f} < {l[b]:.1f} ({c['t'][b]:%d %b}) but RSI {r[a]:.1f} > {r[b]:.1f}"
    sign("rsi_div", "Bullish RSI divergence", div, 2, ddet)
    # 3. bullish candle today or yesterday (2)
    pat = candle_pattern(o, h, l, cl, i)
    when = "today"
    if not pat:
        pat, when = candle_pattern(o, h, l, cl, i - 1), "yesterday"
    sign("candle", "Bullish candle", bool(pat), 2, f"{pat} ({when})" if pat else "none today or yesterday")
    # 4. volume (1): buying volume on a green day; heavy volume on a red day is a warning
    avg20 = sum(v[-21:-1]) / 20 if n > 21 else None
    vr = (v[i] / avg20) if avg20 else None
    green = cl[i] >= o[i]
    if vr is not None:
        if green and vr >= 1.5:
            sign("volume", "Buying volume", True, 1, f"green day on {vr:.1f}x the 20-day average volume")
        elif not green and vr >= 1.5:
            sign("volume", "Buying volume", False, 1, f"red day on {vr:.1f}x average volume: still heavy selling", bad=True)
        else:
            sign("volume", "Buying volume", False, 1, f"volume {vr:.1f}x average")
    # 5. support (1): close within 3% above the 60-day swing low, the 52-week low or the 200 DMA
    levels = []
    if n > 65:
        levels.append(("60-day swing low", min(l[-65:-5])))
    levels.append(("52-week low", min(l[-250:])))
    d200 = sma(cl, 200)
    if d200:
        levels.append(("200 DMA", d200))
    near = [(nm, lv) for nm, lv in levels if lv and 0.99 * lv <= cl[i] <= 1.03 * lv]
    below = [lv for _, lv in levels if lv and lv < cl[i]]
    sign("support", "Near support", bool(near), 1,
         ", ".join(f"{nm} {lv:,.1f}" for nm, lv in near) if near else
         ("nearest support below: " + f"{max(below):,.1f}" if below else "no support level below the price"))
    # 6. short-term turn (1): close above yesterday's high, or above a rising 5-day EMA
    e5 = ema(cl, 5)
    turn = cl[i] > h[i - 1] or (cl[i] > e5[i] and e5[i] > e5[i - 1])
    sign("daily", "Daily trend turning", turn, 1,
         "close above yesterday's high" if cl[i] > h[i - 1] else
         ("close above a rising 5-day EMA" if turn else "below the 5-day EMA"))
    # 7. weekly trend (1): weekly close above the 10-week average, or weekly RSI rising from below 40
    w = weekly(c)
    wr = rsi_series(w["c"])
    w10 = sma(w["c"], 10)
    wk_ok, wdet = False, "weekly downtrend"
    if w10 and w["c"][-1] > w10:
        wk_ok, wdet = True, f"weekly close above the 10-week average ({w10:,.1f}): a pullback in an uptrend"
    elif len(wr) > 2 and wr[-1] is not None and wr[-2] is not None and wr[-1] > wr[-2] and min(wr[-3:]) < 40:
        wk_ok, wdet = True, f"weekly RSI turning up ({wr[-2]:.1f} → {wr[-1]:.1f})"
    elif wr[-1] is not None:
        wdet = f"below the 10-week average, weekly RSI {wr[-1]:.1f}"
    sign("weekly", "Weekly trend", wk_ok, 1, wdet)

    score, verdict, _ = score_verdict(signs)
    rets = [math.log(cl[k] / cl[k - 1]) for k in range(max(1, n - 20), n) if cl[k - 1]]
    hv = (sum((x - sum(rets) / len(rets)) ** 2 for x in rets) / max(1, len(rets) - 1)) ** 0.5 * math.sqrt(252) if rets else 0.3
    out = {"score": score, "verdict": verdict, "signs": signs, "rsi": round(r_now, 1) if r_now else None,
           "close": round(cl[i], 2), "day": c["t"][i].isoformat(), "hv20": round(hv, 4),
           "support": round(max(below), 2) if below else None, "dma20": sma(cl, 20), "dma50": sma(cl, 50),
           "dma200": d200, "chg5": round((cl[i] / cl[-6] - 1) * 100, 2) if n > 6 else None,
           "chg20": round((cl[i] / cl[-21] - 1) * 100, 2) if n > 21 else None,
           "spark": [round(x, 2) for x in cl[-60:]]}
    if nifty and len(nifty["c"]) > 21:
        nc = nifty["c"]
        out["nifty5"] = round((nc[-1] / nc[-6] - 1) * 100, 2)
        out["nifty20"] = round((nc[-1] / nc[-21] - 1) * 100, 2)
    return out


# ---------------------------------------------------------------- news
NEWS_TAGS = [
    ("Results / earnings", r"\bq[1-4]\b|results|earnings|profit (falls|drops|slumps|declines|down)|net loss|revenue (falls|drops|miss)|margin (pressure|contract)|misses (estimates|street)"),
    ("Regulator / legal", r"\bsebi\b|probe|investigat|\bcourt\b|lawsuit|indict|\bdoj\b|\bsec\b|\bed\b raid|income tax|penalt|\bfine[ds]?\b|show.cause|bribery|fraud|allegation"),
    ("Broker downgrade / target cut", r"downgrade|target (cut|lowered|slashed)|cuts? (target|rating)|\bsell\b rating|underweight|underperform|reduce rating"),
    ("Stake sale / supply", r"block deal|bulk deal|stake sale|sells? stake|\bofs\b|offer for sale|\bqip\b|pledge|lock-in (ends|expiry)"),
    ("Management / governance", r"resign|steps down|quits|\bceo\b|\bcfo\b|auditor|governance"),
    ("Sector / macro", r"tariff|crude|rupee|\bfii|\bfpi|sector|demand slowdown|rate hike|monsoon|global cues|selloff|sell-off|market crash"),
    ("Positive news", r"upgrade|target (raised|hiked)|\bbuy\b rating|order win|bags? .*order|wins? .*order|buyback|outperform|overweight|record high|approval"),
]
_TAG_RE = [(t, re.compile(p, re.I)) for t, p in NEWS_TAGS]


def tag_headline(title):
    return [t for t, rx in _TAG_RE if rx.search(title or "")]


def google_news(name, symbol, timeout=15, limit=6):
    """Latest headlines from Google News RSS (India, English). [{title, source, link, at, tags}]."""
    q = f'"{name}" (share OR shares OR stock) when:14d'
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        root = ET.fromstring(r.read())
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            at = parsedate_to_datetime(it.findtext("pubDate")).astimezone(IST)
        except Exception:
            at = None
        items.append({"title": title, "source": src or "Google News", "link": (it.findtext("link") or "").strip(),
                      "at": at.strftime("%Y-%m-%d %H:%M") if at else "", "tags": tag_headline(title)})
    items.sort(key=lambda x: x["at"], reverse=True)
    return items[:limit]


def yahoo_news(symbol, timeout=15, limit=6):
    url = "https://query1.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(
        {"q": symbol + ".NS", "newsCount": limit, "quotesCount": 0})
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        j = json.loads(r.read())
    out = []
    for n in j.get("news") or []:
        at = dt.datetime.fromtimestamp(n.get("providerPublishTime") or 0, IST)
        out.append({"title": n.get("title", ""), "source": n.get("publisher", "Yahoo Finance"), "link": n.get("link", ""),
                    "at": at.strftime("%Y-%m-%d %H:%M"), "tags": tag_headline(n.get("title", ""))})
    return out[:limit]


def news_for(name, symbol):
    """(items, source used). Google News first, Yahoo Finance search as backup."""
    try:
        items = google_news(name, symbol)
        if items:
            return items, "Google News RSS"
    except Exception as e:
        print(f"shopping: Google News {name}: {e}", flush=True)
    try:
        return yahoo_news(symbol), "Yahoo Finance"
    except Exception as e:
        print(f"shopping: Yahoo news {symbol}: {e}", flush=True)
        return [], "none"


def group_of(name):
    w = str(name).split()[0] if name else ""
    return w if w.lower() not in ("the", "bharat", "indian", "india", "state", "national", "one", "max") else ""


def reasons(stock, an, news, bottom_names):
    """Plain-language list of why it is likely falling."""
    out = []
    g = group_of(stock["name"])
    same = [n for n in bottom_names if g and group_of(n) == g]
    if len(same) >= 2:
        out.append(f"Group-wide selling: {len(same)} {g} stocks are in the bottom 15 ({', '.join(same)}).")
    if an:
        s5, n5 = an.get("chg5"), an.get("nifty5")
        if s5 is not None and n5 is not None:
            if n5 <= -1.5 and s5 >= 2 * n5:
                out.append(f"Falling with the market: {s5:+.1f}% in 5 days, NIFTY {n5:+.1f}%.")
            elif s5 < n5 - 2:
                out.append(f"Stock-specific weakness: {s5:+.1f}% in 5 days while NIFTY is {n5:+.1f}%.")
        if an.get("dma200") and an["close"] < an["dma200"]:
            out.append(f"Below its 200 DMA ({an['dma200']:,.0f}): long-term downtrend, buyers wait for a base.")
        elif an.get("dma50") and an["close"] < an["dma50"]:
            out.append(f"Below its 50 DMA ({an['dma50']:,.0f}) but above the 200 DMA: a pullback in a longer uptrend.")
        oi = an.get("oi") or {}
        if oi.get("buildup") == "Short Built Up":
            c = oi.get("fut_oi_chg_pct")
            out.append("Fresh short selling: futures open interest " + (f"up {c:.1f}% " if c else "up ")
                       + "while the price falls (short build-up).")
        elif oi.get("buildup") == "Long Unwinding":
            out.append("Long unwinding: futures OI falling with the price, buyers are exiting.")
        if oi.get("ce_wall") and an.get("close") and oi["ce_wall"] <= an["close"] * 1.04:
            out.append(f"Heavy call writing just above at {oi['ce_wall']:g}: sellers expect a cap there.")
        vol = next((s for s in an.get("signs", []) if s["key"] == "volume" and s["bad"]), None)
        if vol:
            out.append("Heavy volume on the latest red candle: institutions may still be selling.")
    tags = {}
    for it in news or []:
        for t in it["tags"]:
            tags.setdefault(t, it)
    for t, it in tags.items():
        if t != "Positive news":
            out.append(f"News, {t.lower()}: \"{it['title']}\" ({it['source']}, {it['at'][:10]}).")
    if "Positive news" in tags:
        it = tags["Positive news"]
        out.append(f"Some positive news too: \"{it['title']}\" ({it['source']}).")
    if not out:
        out.append("No clear news trigger in the last 2 weeks: looks like a technical pullback.")
    return out


# ---------------------------------------------------------------- AngelOne scrip master (F&O stocks)
def build_scrip(path=SCRIP_FILE, url=SCRIP_URL):
    """Download the AngelOne scrip master once and keep only stock options (OPTSTK, NFO) and the NSE -EQ tokens
    of their underlyings. Run in a child process (python3 shopping.py --scrip)."""
    raw = json.loads(urllib.request.urlopen(url, timeout=120).read())
    opt, lot, eq, fut = {}, {}, {}, {}
    for s in raw:
        if s.get("exch_seg") == "NFO" and s.get("instrumenttype") == "FUTSTK":
            try:
                exp = dt.datetime.strptime(s["expiry"], "%d%b%Y").date().isoformat()
            except Exception:
                continue
            fut.setdefault(s.get("name"), []).append([exp, str(s.get("symbol", "")), str(s["token"])])
    for s in raw:
        if s.get("exch_seg") == "NFO" and s.get("instrumenttype") == "OPTSTK":
            sym = str(s.get("symbol", ""))
            name = s.get("name")
            try:
                exp = dt.datetime.strptime(s["expiry"], "%d%b%Y").date().isoformat()
                strike = float(s["strike"]) / 100.0
            except Exception:
                continue
            opt.setdefault(name, []).append([exp, strike, sym[-2:], sym, str(s["token"]), int(float(s.get("lotsize") or 0))])
            lot[name] = int(float(s.get("lotsize") or 0))
    for s in raw:
        if s.get("exch_seg") == "NSE" and str(s.get("symbol", "")).endswith("-EQ"):
            eq[s["symbol"][:-3]] = str(s["token"])     # every NSE stock (charts for non-F&O names too)
    data = {"date": now_ist().date().isoformat(), "opt": opt, "lot": lot, "eq": eq,
            "fut": {k: sorted(v) for k, v in fut.items() if k in opt}, "v": 3}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".shop_scrip_")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)
    return len(opt)


def load_scrip(path=SCRIP_FILE):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def pick_expiry(rows, today, min_dte):
    exps = sorted({r[0] for r in rows if r[0] >= today.isoformat()})
    for e in exps:
        if (dt.date.fromisoformat(e) - today).days >= min_dte:
            return e
    return exps[-1] if exps else None


def suggest(stock, an, scrip, today, min_dte=12):
    """Option-selling idea for one bottom-15 stock. Legs carry tokens so prices and margin can be filled in."""
    sym = stock.get("symbol") or ""
    if not scrip or not sym:
        return {"fno": None, "action": "Checking F&O list…", "legs": []}
    rows = scrip["opt"].get(sym)
    if not rows:
        return {"fno": False, "action": "Not in F&O: no options on this stock",
                "why": "Cash buy only, and only after the reversal is confirmed.", "legs": []}
    lot = scrip["lot"].get(sym) or rows[0][5]
    exp = pick_expiry(rows, today, min_dte)
    if not an or not exp:
        return {"fno": True, "lot": lot, "action": "Waiting for the chart check", "legs": []}
    if an.get("behind"):
        return {"fno": True, "lot": lot, "action": "No idea: the chart is out of date", "legs": [],
                "why": f"The daily candles stop at {an.get('day')}. No strikes until they refresh."}
    spot, hv = an["close"], an.get("hv20") or 0.3
    dte = (dt.date.fromisoformat(exp) - today).days
    move = spot * hv * math.sqrt(max(dte, 1) / 365)
    pe = sorted((r for r in rows if r[0] == exp and r[2] == "PE"), key=lambda r: r[1])
    ce = sorted((r for r in rows if r[0] == exp and r[2] == "CE"), key=lambda r: r[1])

    def below(lst, x):
        c = [r for r in lst if r[1] <= x]
        return c[-1] if c else None

    def above(lst, x):
        c = [r for r in lst if r[1] >= x]
        return c[0] if c else None

    sup = an.get("support")
    target = spot - move
    if sup and spot - 2 * move <= sup < target:
        target = sup                      # sell at or below the support when it is within 2 expected moves
    wall = an.get("pe_wall")
    if wall and spot - 2 * move <= wall < target:
        target = wall                     # ... and at or below the strike with the most put open interest
    sell_pe = below(pe, target)
    hedge_pe = below(pe, sell_pe[1] - 0.04 * spot) if sell_pe else None
    d20 = an.get("dma20") or spot
    sell_ce = above(ce, max(spot + move, d20))
    hedge_ce = above(ce, sell_ce[1] + 0.04 * spot) if sell_ce else None

    def leg(r, side):
        return {"symbol": r[3], "token": r[4], "strike": r[1], "type": r[2], "side": side, "expiry": exp}

    v = an["verdict"]
    base = {"fno": True, "lot": lot, "expiry": exp, "dte": dte, "move": round(move, 1), "spot": spot}
    if v == "Strong reversal signs" and sell_pe:
        legs = [leg(sell_pe, "SELL")]
        alt = [leg(sell_pe, "SELL"), leg(hedge_pe, "BUY")] if hedge_pe else []
        return {**base, "kind": "sell_pe", "action": f"Sell {sym} {sell_pe[1]:g} PE ({exp[5:]})", "legs": legs,
                "alt_action": f"Safer: put credit spread {sell_pe[1]:g}/{hedge_pe[1]:g} PE" if hedge_pe else "", "alt_legs": alt,
                "why": (f"Strong reversal signs. Strike about 1 expected move ({move:,.0f}) below the price"
                        + (f", at or below support {sup:,.0f}" if sup and sell_pe[1] <= sup else "")
                        + (f", at or below the biggest put OI strike {wall:g}" if wall and sell_pe[1] <= wall else "")
                        + ". Only sell a naked put if you are happy to own the shares at the strike minus the premium.")}
    if v == "Early signs" and sell_pe and hedge_pe:
        return {**base, "kind": "put_spread", "action": f"Put credit spread {sym} {sell_pe[1]:g}/{hedge_pe[1]:g} PE ({exp[5:]})",
                "legs": [leg(sell_pe, "SELL"), leg(hedge_pe, "BUY")],
                "alt_action": f"Or wait for a green close above yesterday's high, then sell the {sell_pe[1]:g} PE",
                "alt_legs": [],
                "why": "Early signs only: keep the risk capped with the bought put until the reversal is confirmed."}
    out = {**base, "kind": "wait", "action": "Wait: no put selling yet", "legs": [],
           "why": "Still falling: selling a put now is catching a falling knife. Re-check after a bullish candle or an RSI hook."}
    if sell_ce and hedge_ce:
        out.update(alt_action=f"Alternative: bear call spread {sell_ce[1]:g}/{hedge_ce[1]:g} CE ({exp[5:]}) above the 20 DMA",
                   alt_legs=[leg(sell_ce, "SELL"), leg(hedge_ce, "BUY")])
    return out


def price_idea(idea, ltp, margin):
    """Fill premium, credit, margin, return on margin and break-even for an idea's legs (ltp: {token: price})."""
    for key in ("legs", "alt_legs"):
        legs = idea.get(key) or []
        if not legs:
            continue
        px = [ltp.get(str(l["token"])) for l in legs]
        for l, p in zip(legs, px):
            l["ltp"] = p
        info = {}
        lot = idea.get("lot") or 0
        if all(p is not None for p in px):
            credit = sum(p if l["side"] == "SELL" else -p for l, p in zip(legs, px))
            info["credit_unit"] = round(credit, 2)
            info["credit_lot"] = round(credit * lot, 0)
            short = next(l for l in legs if l["side"] == "SELL")
            info["breakeven"] = round(short["strike"] - credit if short["type"] == "PE" else short["strike"] + credit, 2)
            if len(legs) == 2:
                width = abs(legs[0]["strike"] - legs[1]["strike"])
                info["max_loss_lot"] = round((width - credit) * lot, 0)
            spot = idea.get("spot")
            if spot:
                info["otm_pct"] = round((short["strike"] / spot - 1) * 100, 1)
        m = (margin or {}).get(_basket_key(legs))
        if m:
            info["margin"], info["margin_src"] = round(m, 0), "AngelOne"
        else:
            spot = idea.get("spot") or 0
            if len(legs) == 2:
                info["margin"] = round(abs(legs[0]["strike"] - legs[1]["strike"]) * lot, 0)
            else:
                info["margin"] = round(0.2 * spot * lot, 0)
            info["margin_src"] = "estimate"
        if info.get("credit_lot") and info.get("margin"):
            info["rom_pct"] = round(info["credit_lot"] / info["margin"] * 100, 2)
        idea["price" if key == "legs" else "alt_price"] = info
    return idea


def _basket_key(legs):
    return "|".join(f"{l['side']}:{l['token']}" for l in legs)


# ---------------------------------------------------------------- trades (V2 sheet, tab "Shopping Trades")
def est_charges(instrument, side, entry, exit_, qty):
    """Rough AngelOne charges for a round trip (₹20/order, STT, exchange, GST, stamp, DP on a delivery sell)."""
    buy_px, sell_px = (entry, exit_) if side == "BUY" else (exit_, entry)
    bv, sv = (buy_px or 0) * qty, (sell_px or 0) * qty
    dp = 0.0
    if instrument in ("PE", "CE"):
        brok, stt, exch, stamp = 40.0, 0.0015 * sv, 0.0003553 * (bv + sv), 0.00003 * bv
    elif instrument == "FUT":
        brok, stt, exch, stamp = 40.0, 0.0005 * sv, 0.0000183 * (bv + sv), 0.00002 * bv
    else:   # delivery
        brok, stt, exch, stamp = 40.0, 0.001 * (bv + sv), 0.0000307 * (bv + sv), 0.00015 * bv
        dp = 20.0 * 1.18 if sv else 0.0
    gst = 0.18 * (brok + exch)
    return round(brok + stt + exch + gst + stamp + dp + 0.000001 * (bv + sv), 2)   # last term: SEBI fee ₹10/crore


def trade_pnl(side, entry, price, qty):
    return round((price - entry) * qty * (1 if side == "BUY" else -1), 2)


def trade_rows(values):
    """Sheet values -> list of dicts keyed by TRADE_HEADER position (index = row number - 2)."""
    out = []
    for n, r in enumerate((values or [])[1:]):
        r = list(r) + [""] * (len(TRADE_HEADER) - len(r))
        if not str(r[0]).strip():
            continue
        d = dict(zip(["id", "group", "entered", "stock", "instrument", "side", "symbol", "token", "exchange", "expiry",
                      "strike", "lots", "lot_size", "qty", "entry", "status", "exit_date", "exit", "charges", "pnl",
                      "idea", "note", "updated"], r))
        for k in ("strike", "lots", "lot_size", "qty", "entry", "exit", "charges", "pnl"):
            d[k] = _f(d[k])
        d["row"] = n + 2
        out.append(d)
    return out


def mark_trades(trades, ltp):
    """Open P&L at the last price for OPEN trades; totals."""
    open_pnl = booked = 0.0
    for t in trades:
        if t["status"] == "OPEN":
            p = ltp.get(str(t.get("token")))
            t["ltp"] = p
            if p is not None and t["entry"] is not None and t["qty"]:
                t["open_pnl"] = trade_pnl(t["side"], t["entry"], p, t["qty"])
                open_pnl += t["open_pnl"]
        elif t["status"] == "CLOSED" and isinstance(t.get("pnl"), float):
            booked += t["pnl"]
    return {"open_pnl": round(open_pnl, 2), "booked": round(booked, 2), "total": round(open_pnl + booked, 2),
            "open": sum(1 for t in trades if t["status"] == "OPEN"),
            "unpriced": sum(1 for t in trades if t["status"] == "OPEN" and "open_pnl" not in t),
            "closed": sum(1 for t in trades if t["status"] == "CLOSED"),
            "wins": sum(1 for t in trades if t["status"] == "CLOSED" and (t.get("pnl") or 0) > 0)}


INSTRUMENTS = ("PE", "CE", "FUT", "EQ")


def make_legs(req, scrip, now=None):
    """Validate an 'add trade' request from the page and resolve symbol / token / lot size. Returns sheet rows."""
    now = now or now_ist()
    stock = re.sub(r"[^A-Z0-9&\-]", "", str(req.get("stock", "")).upper())[:20]
    if not stock:
        raise ValueError("Pick a stock.")
    legs_in = req.get("legs") or []
    if not isinstance(legs_in, list) or not 1 <= len(legs_in) <= 4:
        raise ValueError("One to four legs.")
    group = f"ST-{now:%Y%m%d-%H%M%S}-{stock}-{secrets.token_hex(2)}"   # unique even for two saves in one second
    rows = []
    for k, lg in enumerate(legs_in):
        inst = str(lg.get("instrument", "")).upper()
        side = str(lg.get("side", "")).upper()
        if inst not in INSTRUMENTS:
            raise ValueError(f"Leg {k + 1}: instrument must be PE, CE, FUT or EQ.")
        if side not in ("BUY", "SELL"):
            raise ValueError(f"Leg {k + 1}: side must be BUY or SELL.")
        price = _f(lg.get("price"))
        if price is None or not 0 < price < 1e6:
            raise ValueError(f"Leg {k + 1}: enter the price you got.")
        lots = _f(lg.get("lots"))
        sym, token, exch, expiry, strike, lot = stock, "", "NSE", "", "", 1
        if inst in ("PE", "CE"):
            strike = _f(lg.get("strike"))
            expiry = str(lg.get("expiry", ""))[:10]
            opts = (scrip or {}).get("opt", {}).get(stock) or []
            hit = next((r for r in opts if r[0] == expiry and r[2] == inst and strike is not None and abs(r[1] - strike) < 1e-6), None)
            if not opts:
                raise ValueError(f"{stock} has no options in AngelOne's F&O list.")
            if not hit:
                raise ValueError(f"Leg {k + 1}: {stock} {strike} {inst} {expiry} is not a listed contract.")
            sym, token, exch, lot = hit[3], hit[4], "NFO", hit[5]
        elif inst == "FUT":
            raise ValueError("Futures are not supported yet: record options or shares.")
        else:
            token = str(((scrip or {}).get("eq") or {}).get(stock, ""))
        if inst == "EQ":
            qty = _f(lg.get("qty")) or lots
            if not qty or qty != int(qty) or not 0 < qty <= 100000:
                raise ValueError(f"Leg {k + 1}: quantity (shares) must be a whole number.")
            lots, qty = "", int(qty)
        else:
            if not lots or lots != int(lots) or not 0 < lots <= 50:
                raise ValueError(f"Leg {k + 1}: lots must be a whole number from 1 to 50.")
            lots = int(lots)
            qty = lots * lot
        note = re.sub(r"[\r\n\t]+", " ", str(req.get("note", "")))[:200]
        idea = re.sub(r"[\r\n\t]+", " ", str(req.get("idea", "")))[:200]
        if note and note[0] in "=+-@":   # never let a typed note become a formula
            note = "'" + note
        if idea and idea[0] in "=+-@":
            idea = "'" + idea
        rows.append([f"{group}-{k + 1}", group, now.strftime("%Y-%m-%d %H:%M"), stock, inst, side, sym, token, exch, expiry,
                     strike if strike != "" else "", lots, lot if inst != "EQ" else "", qty, price, "OPEN", "", "", "", "",
                     idea, note, now.strftime("%Y-%m-%d %H:%M")])
    return rows


def ensure_tab(sh):
    """The trades tab with its header (made the first time a trade is recorded)."""
    try:
        return sh.worksheet(TRADE_TAB)
    except Exception:
        ws = sh.add_worksheet(title=TRADE_TAB, rows=1000, cols=len(TRADE_HEADER))
        ws.update(range_name="A1", values=[TRADE_HEADER])
        return ws


# ---------------------------------------------------------------- the desk: caches + background refresh
class ShopDesk:
    def __init__(self, cfg, client_factory, v2_sheet, sa_file="", demo=False):
        g = lambda k, d: cfg.get(k) or d  # noqa: E731
        self.sheet_id = g("SHOP_GSHEET_ID", DEFAULT_SHOP_SHEET)
        self.sync_secs = int(g("SHOP_SYNC_SECS", "120"))
        self.price_secs = int(g("SHOP_PRICE_SECS", "300"))
        self.margin_secs = int(g("SHOP_MARGIN_SECS", "3600"))
        self.news_secs = int(g("SHOP_NEWS_SECS", "1800"))
        self.idle = int(g("SHOP_IDLE_MINS", "30")) * 60
        self.min_dte = int(g("SHOP_MIN_DTE", "12"))
        self.ao_max_pct = float(g("SHOP_AO_MAX_PCT", "85"))
        self.oi_secs = int(g("SHOP_OI_SECS", "900"))
        self.always_mkt = g("SHOP_MARKET_ALWAYS", "1") != "0"
        self.active_from = g("SHOP_ACTIVE_FROM", "08:12")      # just after the 08:10 shared AngelOne login
        self.active_until = g("SHOP_ACTIVE_UNTIL", "16:24")    # just before the 16:25 logout
        self.alerts_on = g("SHOP_ALERTS", "1") != "0"
        self.alert_level = 1 if g("SHOP_ALERT_LEVEL", "strong").lower().startswith("early") else 2
        self.alert_from = g("SHOP_ALERT_FROM", "09:45")
        self.alert_until = g("SHOP_ALERT_UNTIL", "15:30")
        self.tg = (cfg.get("TELEGRAM_BOT_TOKEN", ""), cfg.get("TELEGRAM_CHAT_ID", ""))
        self.digest_at = g("SHOP_DIGEST_AT", "09:00")          # morning view of the bottom 15 ("" = off)
        self.send = self._telegram
        self.news_on = g("SHOP_NEWS", "1") != "0"
        # No shared session inside the active window (the 08:10 login failed, or it was logged out early):
        # from SHOP_AO_LOGIN_FROM the tab logs in once and saves the session for everyone, exactly as the bots do
        # after 09:14 (ao_session.connect). Never after SHOP_ACTIVE_UNTIL, so the 16:25 logout always has the last word.
        self.ao_login = g("SHOP_AO_LOGIN", "1") != "0"
        self.ao_login_from = g("SHOP_AO_LOGIN_FROM", "09:15")
        self.ao_login_tried = 0.0
        # AngelOne history (getCandleData, ~3/s for the whole account, shared with the bots): spacing + rest
        self.candle_gap = float(g("SHOP_CANDLE_GAP", "1.2"))
        self.candle_rest = float(g("SHOP_CANDLE_REST", "300"))
        self.ao_hist_last, self.ao_hist_rest = 0.0, 0.0
        global YAHOO_GAP, YAHOO_REST
        YAHOO_GAP = float(g("SHOP_YAHOO_GAP", str(YAHOO_GAP)))
        YAHOO_REST = float(g("SHOP_YAHOO_REST", str(YAHOO_REST)))
        self.client_factory, self.v2_sheet, self.sa_file, self.demo = client_factory, v2_sheet, sa_file, demo
        self.lock = threading.Lock()
        self.viewed = 0.0
        self.holidays = lambda: ()    # server.py plugs in the NSE holiday list
        self.at = {"list": 0.0, "candles": 0.0, "news": 0.0, "prices": 0.0, "margin": 0.0, "scrip": 0.0, "oi": 0.0}
        self.st = {"list": None, "master": {}, "list_src": "", "list_error": "", "list_at": "",
                   "analysis": {}, "news": {}, "news_src": "", "news_at": "", "candles_at": "",
                   "ltp": {}, "ltp_at": "", "margin": {}, "margin_at": "", "ao_note": "", "nifty": None,
                   "oi": {}, "oi_at": "", "fut_oi_days": {}, "alerted": {},
                   "candles_src": "", "candles_note": "", "digest_day": "", "candle_fail": {}, "candles_tried": ""}
        self.trade_tokens = set()
        self.scrip = None
        self._load_saved()
        if demo:
            self._demo()

    # -- persistence: the last analysis survives a restart (evening views keep the day's premiums)
    def _load_saved(self):
        try:
            with open(ANALYSIS_FILE) as f:
                saved = json.load(f)
            for k in ("list", "master", "list_src", "list_at", "analysis", "news", "news_src", "news_at",
                      "candles_at", "ltp", "ltp_at", "margin", "margin_at", "oi", "oi_at", "fut_oi_days", "alerted", "candles_src", "digest_day",
                      "candle_fail", "candles_tried", "candles_note"):
                if k in saved:
                    self.st[k] = saved[k]
        except Exception:
            pass

    def _save(self):
        if self.demo:
            return
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".shop_")
            with os.fdopen(fd, "w") as f:
                json.dump({k: v for k, v in self.st.items() if k != "nifty"}, f)
            os.replace(tmp, ANALYSIS_FILE)
        except Exception as e:
            print(f"shopping: state not saved: {e}", flush=True)

    # -- steps
    def refresh_list(self):
        shop, master, src, err = read_sheet(self.client_factory, self.sheet_id, self.sa_file)
        with self.lock:
            if shop is not None:
                self.st.update(list=shop, master=master, list_src=src, list_error="",
                               list_at=now_ist().strftime("%Y-%m-%d %H:%M:%S"))
            else:
                self.st["list_error"] = err
        self.at["list"] = time.time()

    def bottom(self):
        lst = self.st.get("list") or {}
        out = []
        for s in lst.get("bottom", []):
            m = (self.st.get("master") or {}).get(s["name"], {})
            out.append({**s, "symbol": m.get("symbol", ""), "master": m})
        return out

    def refresh_scrip(self):
        today = now_ist().date().isoformat()
        sc = load_scrip()
        if not sc or sc.get("date") != today or sc.get("v", 0) < 3:
            try:
                subprocess.run([sys.executable, os.path.abspath(__file__), "--scrip"], timeout=600, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                sc = load_scrip()
            except Exception as e:
                print(f"shopping: scrip master not refreshed: {e}", flush=True)
        if sc:
            self.scrip = sc
        self.at["scrip"] = time.time()

    def _load_candle_cache(self):
        try:
            with open(CANDLE_CACHE_FILE) as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_candle_cache(self, cache):
        if self.demo:
            return
        try:
            d = os.path.dirname(CANDLE_CACHE_FILE)
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".shopc_")
            with os.fdopen(fd, "w") as f:
                json.dump(cache, f)
            os.replace(tmp, CANDLE_CACHE_FILE)
        except Exception as e:
            print(f"shopping: candle cache not saved: {e}", flush=True)

    def _ao_history(self, smart, aos, sym, token, exch="NSE"):
        """(candles or None, why). getCandleData is shared with the bots (ORB Retest every minute, Adaptive,
        ETF, HM): calls are spaced SHOP_CANDLE_GAP s apart, a refused call ("exceeding access rate") waits and is
        tried twice more, and after that AngelOne history is left alone for SHOP_CANDLE_REST s."""
        if time.time() < self.ao_hist_rest:
            return None, "AngelOne: resting after 'exceeding access rate' until " + \
                dt.datetime.fromtimestamp(self.ao_hist_rest, IST).strftime("%H:%M")
        why = "AngelOne sent no candles"
        for attempt in range(3):
            wait = self.candle_gap - (time.time() - self.ao_hist_last)
            if wait > 0:
                time.sleep(wait)
            self.ao_hist_last = time.time()
            try:
                aos.quote_meter("getCandleData", add=1)
                c = ao_daily(smart, token, exch)
                return c, ("" if c else why)
            except Exception as e:
                rate = (aos.is_rate_error(e) if hasattr(aos, "is_rate_error") else False) \
                    or "exceeding access rate" in str(e).lower()
                why = "AngelOne: " + ("exceeding access rate (request limit)" if rate else str(e)[:90])
                print(f"shopping: AngelOne candles {sym} (try {attempt + 1}): {str(e)[:160]}", flush=True)
                if not rate:
                    return None, why
                time.sleep((3, 10, 0)[attempt])
        self.ao_hist_rest = time.time() + self.candle_rest
        return None, why

    def refresh_candles(self):
        """Daily candles for NIFTY + the bottom 15. The finished candles (before today) are fetched once a day per
        stock and kept in state/shop_candles.json: AngelOne's historical API first (shared session, paced),
        Yahoo as the backup (paced, rests after a 429). Today's candle for all of them comes from ONE batched
        AngelOne FULL quote (open/high/low/last/volume) each pass, so a 15-minute refresh costs 1 price call,
        not 16 history calls. If both sources fail, the last saved history is used (with a note)."""
        self.at["candles"] = time.time()
        smart, aos, why = self._ao(login=True)
        eq = (self.scrip or {}).get("eq") or {}
        today = now_ist().date()
        cache = self._load_candle_cache()
        src, fails, errs, stale = set(), [], {}, {}
        want = [("NIFTY", NIFTY_TOKEN)] + [(s["symbol"], eq.get(s["symbol"])) for s in self.bottom() if s["symbol"]]
        hist, dirty = {}, False
        for sym, token in want:
            ent = cache.get(sym) or {}
            if ent.get("fetched") == today.isoformat():
                h = candles_from_json(ent.get("candles") or {})
                if h:
                    hist[sym] = h
                    src.add(ent.get("src") or "saved")
                    continue
            ao_err = why or ("no AngelOne token for " + sym)
            h = None
            if smart and token:
                c, e = self._ao_history(smart, aos, sym, token)
                h = history_only(c, today)
                if h:
                    src.add("AngelOne")
                    ent = {"fetched": today.isoformat(), "src": "AngelOne"}
                else:
                    ao_err = e or "AngelOne sent too few candles"
            if not h:
                h = history_only(yahoo_daily("^NSEI" if sym == "NIFTY" else sym + ".NS"), today)
                if h:
                    src.add("Yahoo")
                    ent = {"fetched": today.isoformat(), "src": "Yahoo"}
                else:
                    errs[sym] = f"{ao_err}; {YAHOO_ERR['last'] or 'Yahoo did not answer'}"
            if h:
                cache[sym] = {**ent, "candles": candles_to_json(h)}
                dirty = True
            elif (cache.get(sym) or {}).get("candles"):
                h = candles_from_json(cache[sym]["candles"])
                if h:
                    stale[sym] = h["t"][-1].isoformat()
            if h:
                hist[sym] = h
        if dirty:
            keep = {sym for sym, _ in want}
            cache = {k: v for k, v in cache.items() if k in keep or v.get("fetched") == today.isoformat()}
            self._save_candle_cache(cache)

        # today's candle: one FULL quote for every token (counted in the shared meter like the bots' calls)
        quotes = {}
        toks = {str(t): sym for sym, t in want if t and sym in hist}
        if smart and toks and today.weekday() < 5:
            try:
                for i in range(0, len(toks), 50):
                    part = list(toks)[i:i + 50]
                    aos.quote_meter("getMarketData", add=1)
                    res = smart.getMarketData("FULL", {"NSE": part}) or {}
                    for q in (res.get("data") or {}).get("fetched") or []:
                        sym = toks.get(str(q.get("symbolToken")))
                        if sym:
                            quotes[sym] = q
            except Exception as e:
                print(f"shopping: today's candle quote: {str(e)[:160]}", flush=True)
        if quotes:
            src.add("AngelOne quote")

        nifty = with_today(hist.get("NIFTY"), quotes.get("NIFTY"))
        if not nifty:
            fails_n = errs.get("NIFTY")
            if fails_n:
                print(f"shopping: no NIFTY candles: {fails_n}", flush=True)
        res = {}
        prev = previous_session(today, set(self.holidays()))
        for sym, _ in want[1:]:
            h, q = hist.get(sym), quotes.get(sym)
            # saved history that stops before the last session: today's candle on top would hide the missing day
            if sym in stale and q and h["t"][-1] < prev and quote_day(q) != prev:
                q = None
            c = with_today(h, q)
            if not c:
                fails.append(sym)
                continue
            try:
                res[sym] = analyse(c, nifty)
            except Exception as e:
                fails.append(sym)
                errs[sym] = f"chart check failed: {str(e)[:90]}"
                print(f"shopping: analyse {sym}: {e}", flush=True)
        now = now_ist()
        if now.strftime("%H:%M") >= "15:45":    # the day is over: keep its candle, in case tomorrow's download fails
            kept = False
            for sym, _ in want:
                q = quotes.get(sym)
                if sym in cache and sym in hist and sym not in stale and q and quote_day(q) == today:
                    cache[sym] = {**cache[sym], "candles": candles_to_json(with_today(hist[sym], q))}
                    kept = True
            if kept:
                self._save_candle_cache(cache)
        with self.lock:
            # a failed download must not replace a newer chart with an older one
            res = {k: v for k, v in res.items()
                   if str(v.get("day")) >= str((self.st["analysis"].get(k) or {}).get("day") or "")}
            if res:
                self.st["analysis"].update(res)
                self.st["candles_at"] = now.strftime("%Y-%m-%d %H:%M")
            self.st["candles_tried"] = now.strftime("%Y-%m-%d %H:%M")
            self.st["candle_fail"] = {k: errs.get(k, "no candles") for k in fails}
            if res:
                self.st["candles_src"] = " + ".join(sorted(src))
            notes = []
            if fails:
                first = errs.get(fails[0], "no candles")
                notes.append(f"no chart data for {len(fails)} of {len(fails) + len(res)} stocks "
                             f"({first}); trying again in a few minutes")
            st_stocks = [k for k in stale if k != "NIFTY"]
            if st_stocks:
                notes.append(f"{len(st_stocks)} stock(s) on saved candles to {min(stale[k] for k in st_stocks)} "
                             "(AngelOne and Yahoo busy); refreshing again in a few minutes")
            self.st["candles_note"] = "; ".join(notes)
        if (fails or stale) and in_window(self.active_from, self.active_until):
            self.at["candles"] = time.time() - 900 + 180    # active window: try again in 3 minutes, not 15

    def refresh_news(self):
        res, src = {}, set()
        for s in self.bottom():
            items, used = news_for(s["name"], s["symbol"] or s["name"])
            res[s["name"]] = items
            src.add(used)
            time.sleep(0.5)
        with self.lock:
            self.st["news"].update(res)
            self.st["news_src"] = " + ".join(sorted(x for x in src if x != "none")) or "none reachable"
            self.st["news_at"] = now_ist().strftime("%Y-%m-%d %H:%M")
        self.at["news"] = time.time()

    def ideas(self):
        today = now_ist().date()
        out = {}
        for s in self.bottom():
            out[s["name"]] = suggest(s, self.merged(s["symbol"]), self.scrip, today, self.min_dte)
        return out

    def merged(self, sym, st=None):
        st = st or self.st
        an = merge_oi(st["analysis"].get(sym), (st.get("oi") or {}).get(sym))
        if an and an.get("day") and str(an["day"]) < previous_session(now_ist().date(), set(self.holidays())).isoformat():
            an = {**an, "behind": True}     # a whole session is missing: not a signal about the price now
        return an

    def refresh_oi(self):
        """Futures + option-chain open interest for the F&O stocks in the bottom 15 (AngelOne, saved session only):
        FULL quotes of the near-month future and the strikes within 10% of the price (at most 15 a side), 50 per call,
        plus AngelOne's own OI build-up lists (4 calls) and put-call ratios (1 call)."""
        self.at["oi"] = time.time()
        sc = self.scrip or {}
        if not sc.get("fut"):
            return
        smart, aos, why = self._ao()
        if not smart:
            self.st["ao_note"] = why
            return
        today = now_ist().date()
        plan = {}
        for s in self.bottom():
            sym, an = s["symbol"], self.st["analysis"].get(s["symbol"])
            rows, futs = sc["opt"].get(sym), sc["fut"].get(sym)
            if not rows or not futs or not an:
                continue
            spot = an["close"]
            fut = next((f for f in futs if f[0] >= today.isoformat()), None)
            exp = pick_expiry(rows, today, 3)
            chain = []
            for typ in ("CE", "PE"):
                near = sorted((r for r in rows if r[0] == exp and r[2] == typ and abs(r[1] / spot - 1) <= 0.10),
                              key=lambda r: abs(r[1] - spot))[:15]
                chain += [(r[1], typ, r[4]) for r in near]
            plan[sym] = {"spot": spot, "fut": fut, "chain": chain, "expiry": exp}
        toks = sorted({p["fut"][2] for p in plan.values() if p["fut"]} | {t for p in plan.values() for _, _, t in p["chain"]})
        quotes = {}
        try:
            for i in range(0, len(toks), 50):
                aos.quote_meter("getMarketData", add=1)
                res = smart.getMarketData("FULL", {"NFO": toks[i:i + 50]}) or {}
                for q in (res.get("data") or {}).get("fetched") or []:
                    quotes[str(q.get("symbolToken"))] = q
                time.sleep(0.15)
        except Exception as e:
            self.st["ao_note"] = f"AngelOne OI not read: {str(e)[:120]}"
            return
        build, pcr = {}, {}
        sym_re = re.compile(r"^(.+?)\d{2}[A-Z]{3}\d{2}FUT$")
        for label in BUILDUPS:
            try:
                aos.quote_meter("oIBuildup", add=1)
                r = smart.oIBuildup({"expirytype": "NEAR", "datatype": label}) or {}
                for x in r.get("data") or []:
                    m = sym_re.match(str(x.get("tradingSymbol", "")))
                    if m:
                        build[m.group(1)] = (label, _f(x.get("netChangeOpnInterest")))
            except Exception as e:
                print(f"shopping: OI build-up {label}: {e}", flush=True)
            time.sleep(0.3)
        try:
            aos.quote_meter("putCallRatio", add=1)
            for x in (smart.putCallRatio() or {}).get("data") or []:
                m = sym_re.match(str(x.get("tradingSymbol", "")))
                if m:
                    pcr[m.group(1)] = _f(x.get("pcr"))
        except Exception as e:
            print(f"shopping: PCR: {e}", flush=True)
        day = today.isoformat()
        res = {}
        with self.lock:
            days = self.st.setdefault("fut_oi_days", {})
            for sym, p in plan.items():
                fq = quotes.get(p["fut"][2]) if p["fut"] else None
                hist = days.get(sym) or {}
                prev = hist.get("oi") if hist.get("day") and hist["day"] < day else hist.get("prev")
                chain_q = [(k, t, quotes[tok]) for k, t, tok in p["chain"] if tok in quotes]
                o = oi_summary(p["spot"], fq, chain_q, build.get(sym), pcr.get(sym), prev)
                o["expiry"], o["at"] = p["expiry"], now_ist().strftime("%Y-%m-%d %H:%M")
                res[sym] = o
                if fq and _f(fq.get("opnInterest")):
                    days[sym] = {"day": day, "oi": _f(fq.get("opnInterest")), "prev": prev}
            self.st["oi"].update(res)
            if res:
                self.st["oi_at"] = now_ist().strftime("%Y-%m-%d %H:%M")

    def _ao(self, login=False):
        """SmartConnect on the saved shared session, or (None, why). login=True: with no saved session inside
        SHOP_AO_LOGIN_FROM..SHOP_ACTIVE_UNTIL on a weekday, log in once (at most every 10 min) and save it for all."""
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        try:
            import ao_session
        except Exception as e:
            return None, None, f"AngelOne not available here ({e})"
        sess = ao_session.read_session()
        if not sess and login and self.ao_login and now_ist().weekday() < 5 \
                and in_window(self.ao_login_from, self.active_until) and time.time() - self.ao_login_tried > 600:
            self.ao_login_tried = time.time()
            try:
                ao_session._get_or_login("dashboard shopping list", 15, lambda m: print("shopping: " + m, flush=True))
                print("shopping: no shared AngelOne session, logged in and saved it", flush=True)
            except Exception as e:
                print(f"shopping: AngelOne login failed: {e}", flush=True)
                return None, ao_session, f"no AngelOne session saved and the login failed ({str(e)[:80]})"
            sess = ao_session.read_session()
        if not sess:
            when = (f"the 8:10 am login; the tab logs in itself from {self.ao_login_from} if it is still missing"
                    if self.ao_login else "the 8:10 am login")
            return None, ao_session, f"no AngelOne session saved (AngelOne is used between 8:10 am and 4:25 pm: {when})"
        hour, _ = ao_session.quote_meter("getMarketData")
        if hour >= self.ao_max_pct / 100 * getattr(ao_session, "QUOTE_HOUR_LIMIT", 5000):
            return None, ao_session, f"AngelOne price calls busy ({hour} in the last hour): bots go first"
        try:
            return ao_session._attach(sess, 10), ao_session, ""
        except Exception as e:
            return None, ao_session, f"AngelOne session not usable: {e}"

    def refresh_prices(self):
        ideas = self.ideas()
        want = {}
        for idea in ideas.values():
            for l in (idea.get("legs") or []) + (idea.get("alt_legs") or []):
                want.setdefault("NFO", set()).add(str(l["token"]))
        for t in self.trade_tokens:
            exch, tok = t
            want.setdefault(exch, set()).add(tok)
        self.at["prices"] = time.time()
        if not want:
            return
        smart, aos, why = self._ao()
        if not smart:
            self.st["ao_note"] = why
            if "busy" in why:
                self.at["prices"] = time.time() - self.price_secs + 60   # try again in a minute
            return
        got = {}
        try:
            for exch, toks in want.items():
                toks = sorted(toks)
                for i in range(0, len(toks), 50):
                    aos.quote_meter("getMarketData", add=1)
                    res = smart.getMarketData("LTP", {exch: toks[i:i + 50]}) or {}
                    for q in (res.get("data") or {}).get("fetched") or []:
                        if q.get("ltp") is not None:
                            got[str(q.get("symbolToken"))] = float(q["ltp"])
            with self.lock:
                self.st["ltp"].update(got)
                self.st["ltp_at"] = now_ist().strftime("%Y-%m-%d %H:%M")
                self.st["ao_note"] = ""
        except Exception as e:
            self.st["ao_note"] = f"AngelOne prices not read: {str(e)[:120]}"

    def refresh_margin(self):
        self.at["margin"] = time.time()
        smart, aos, why = self._ao()
        if not smart:
            return
        res = {}
        for idea in self.ideas().values():
            lot = idea.get("lot") or 0
            for legs in (idea.get("legs"), idea.get("alt_legs")):
                if not legs or not lot:
                    continue
                params = {"positions": [{"exchange": "NFO", "qty": int(lot), "price": 0, "productType": "CARRYFORWARD",
                                         "token": str(l["token"]), "tradeType": l["side"], "orderType": "MARKET"} for l in legs]}
                try:
                    aos.quote_meter("getMarginApi", add=1)
                    r = smart.getMarginApi(params)
                    v = float(((r or {}).get("data") or {}).get("totalMarginRequired") or 0)
                    if v > 0:
                        res[_basket_key(legs)] = v
                except Exception as e:
                    print(f"shopping: margin: {e}", flush=True)
                time.sleep(0.2)
        with self.lock:
            if res:
                self.st["margin"].update(res)
                self.st["margin_at"] = now_ist().strftime("%Y-%m-%d %H:%M")

    def step(self, force=False):
        """One pass: whatever is due. Called by the thread every 20 s (and once on the first view)."""
        t, mkt = time.time(), market_open()
        active = in_window(self.active_from, self.active_until)     # the AngelOne session is saved 08:10-16:25
        if not force and not (active and self.always_mkt) and t - self.viewed > self.idle:
            return
        changed = False
        if t - self.at["list"] >= self.sync_secs:
            self.refresh_list()
            changed = True
        if t - self.at["scrip"] >= 3600 or not self.scrip:
            self.refresh_scrip()
        if t - self.at["candles"] >= (900 if active else 10800):
            self.refresh_candles()
            changed = True
        if self.news_on and t - self.at["news"] >= self.news_secs:
            self.refresh_news()
            changed = True
        if mkt and t - self.at["prices"] >= self.price_secs:
            self.refresh_prices()
            changed = True
        if mkt and t - self.at["oi"] >= self.oi_secs:
            self.refresh_oi()
            changed = True
        if mkt and t - self.at["margin"] >= self.margin_secs:
            self.refresh_margin()
            changed = True
        if changed and mkt:
            self.check_alerts()
        if active and self.morning_digest():
            changed = True
        if changed:
            self._save()

    # -- Telegram: a bottom-15 stock showing reversal signs
    def _telegram(self, text):
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        try:
            import notify
            return notify.send("", text, token=self.tg[0] or None, chat_id=self.tg[1] or None, loud=True)
        except Exception as e:
            print(f"shopping: Telegram not sent: {e}", flush=True)
            return False

    def alert_text(self, s, an, idea, why):
        oi = an.get("oi") or {}
        lines = [f"📈 RSI shopping list: {an['verdict'].lower()} in {s['name']} ({s['symbol']})",
                 f"Score {an['score']}/{an.get('max_score', 10)} · CMP {an['close']:,.2f} · RSI {an.get('rsi')}"
                 + (f" · {s['vs20_pct']:+.1f}% vs 20 DMA" if isinstance(s.get("vs20_pct"), (int, float)) else "")]
        lines += ["✓ " + g.get("label", g["key"]) + ": " + g.get("detail", "") for g in an["signs"] if g["ok"]]
        lines += ["⚠ " + g.get("label", g["key"]) + ": " + g.get("detail", "") for g in an["signs"] if g.get("bad")]
        if oi.get("pcr") is not None or oi.get("pe_wall"):
            lines.append("OI: " + ", ".join(x for x in [oi.get("buildup", "").lower(),
                                                       f"PCR {oi['pcr']:.2f}" if oi.get("pcr") is not None else "",
                                                       f"put wall {oi['pe_wall']:g}" if oi.get("pe_wall") else "",
                                                       f"call wall {oi['ce_wall']:g}" if oi.get("ce_wall") else ""] if x))
        if why:
            lines.append("Why it fell: " + why[0])
        if idea:
            pr = idea.get("price") or {}
            txt = "Idea: " + idea.get("action", "")
            if pr.get("credit_lot"):
                txt += f" · credit ₹{pr['credit_lot']:,.0f}/lot, margin ₹{pr.get('margin', 0):,.0f} ({pr.get('margin_src')})"
                if pr.get("breakeven"):
                    txt += f", break-even {pr['breakeven']:,.2f}"
            lines.append(txt)
            if idea.get("alt_action"):
                lines.append(idea["alt_action"])
        lines.append("Details: dashboard → RSI shopping list. Not advice; check the chart before trading.")
        return "\n".join(lines)

    def check_alerts(self, now=None):
        """Telegram once per stock per day when it reaches the alert level (strong by default; SHOP_ALERT_LEVEL=early
        also alerts early signs), and again the same day only if it moves up from early to strong."""
        if not self.alerts_on:
            return []
        now = now or now_ist()
        hm = now.strftime("%H:%M")
        if not (self.alert_from <= hm <= self.alert_until):
            return []
        day = now.date().isoformat()
        rank = {"Early signs": 1, "Strong reversal signs": 2}
        ideas = self.ideas() if self.scrip else {}
        names = [x["name"] for x in self.bottom()]
        sent = []
        for s in self.bottom():
            an = self.merged(s["symbol"])
            if not an or an.get("day") != day:          # only on today's candle
                continue
            lvl = rank.get(an.get("verdict"), 0)
            prev = self.st["alerted"].get(s["symbol"]) or {}
            done = prev.get("level", 0) if prev.get("day") == day else 0
            if lvl < self.alert_level or lvl <= done:
                continue
            idea = price_idea(json.loads(json.dumps(ideas.get(s["name"]) or {})), self.st["ltp"], self.st["margin"]) if ideas else {}
            why = reasons(s, an, self.st["news"].get(s["name"], []), names)
            if self.send(self.alert_text(s, an, idea, why)):
                self.st["alerted"][s["symbol"]] = {"day": day, "level": lvl, "at": now.strftime("%H:%M"), "score": an["score"]}
                sent.append(s["symbol"])
        return sent

    def morning_digest(self, now=None):
        """Once a weekday at SHOP_DIGEST_AT (09:00): one Telegram with the view on every bottom-15 stock (score,
        verdict and the idea), from the charts checked after the 08:10 login (yesterday's candle) and the news."""
        if not (self.alerts_on and self.digest_at):
            return False
        now = now or now_ist()
        day = now.date().isoformat()
        if now.strftime("%H:%M") < self.digest_at or self.st.get("digest_day") == day or now.weekday() >= 5:
            return False
        rows, days = [], []
        ideas = self.ideas() if self.scrip else {}
        for s in self.bottom():
            an = self.merged(s["symbol"])
            if not an:
                continue
            if an.get("behind"):
                rows.append((-1, f"⚪ {s['name']}: no view, chart only to {an.get('day')}"))
                continue
            days.append(str(an.get("day") or ""))
            idea = ideas.get(s["name"]) or {}
            rows.append((an["score"] / an.get("max_score", 10),
                         f"{'🟢' if an['verdict'].startswith('Strong') else '🟡' if an['verdict'].startswith('Early') else '🔴'} "
                         f"{s['name']}: {an['verdict'].lower()} {an['score']}/{an.get('max_score', 10)}, RSI {an.get('rsi')}"
                         + (f" · {idea.get('action')}" if idea.get("action") else "")))
        if not rows:
            return False
        rows.sort(key=lambda r: -r[0])
        text = (f"🛒 RSI shopping list, morning view {now:%d %b} (bottom 15, charts to {max(days, default='n/a')})\n"
                + "\n".join(r[1] for r in rows)
                + "\nDuring the day you get an alert when a stock turns to strong reversal signs. Details: dashboard → RSI shopping list.")
        if self.send(text):
            self.st["digest_day"] = day
            return True
        return False

    def start(self):
        def loop():
            while True:
                try:
                    self.step()
                except Exception as e:
                    print(f"shopping: refresh failed: {e}", flush=True)
                time.sleep(20)
        threading.Thread(target=loop, name="shopping", daemon=True).start()

    # -- what the page gets
    def snapshot(self, trade_values):
        self.viewed = time.time()
        if self.st.get("list") is None and not self.demo and time.time() - self.at["list"] > 30:
            threading.Thread(target=self.step, kwargs={"force": True}, daemon=True).start()
        trades = trade_rows(trade_values)
        self.trade_tokens = {(t["exchange"] or "NFO", str(t["token"])) for t in trades if t["status"] == "OPEN" and t["token"]}
        with self.lock:
            st = json.loads(json.dumps(self.st, default=str))
        ideas = self.ideas() if self.scrip or self.demo else {}
        bottom = []
        names = [s["name"] for s in self.bottom()]
        for s in self.bottom():
            an = self.merged(s["symbol"], st)
            news = st["news"].get(s["name"], [])
            idea = price_idea(ideas.get(s["name"]) or {"fno": None, "action": "Loading the F&O list…", "legs": []},
                              st["ltp"], st["margin"])
            bottom.append({**s, "analysis": an, "news": news, "reasons": reasons(s, an, news, names), "idea": idea})
        bottom.sort(key=lambda x: -((x.get("analysis") or {}).get("score") or -1))
        summ = mark_trades(trades, st["ltp"])
        fno = sorted((self.scrip or {}).get("opt", {}).keys())
        return {"top": (st.get("list") or {}).get("top", []), "bottom": bottom, "list_at": st["list_at"],
                "list_src": st["list_src"], "list_error": st["list_error"], "candles_at": st["candles_at"], "candles_src": st.get("candles_src", ""),
                "candles_note": st.get("candles_note", ""), "candle_fail": st.get("candle_fail") or {},
                "candles_tried": st.get("candles_tried", ""),
                "news_src": st["news_src"], "news_at": st["news_at"], "ltp_at": st["ltp_at"],
                "margin_at": st["margin_at"], "oi_at": st.get("oi_at", ""), "alerted": st.get("alerted", {}),
                "alerts": {"on": self.alerts_on and bool(self.tg[0] or os.environ.get("TELEGRAM_BOT_TOKEN")),
                           "level": "early" if self.alert_level == 1 else "strong",
                           "window": f"{self.alert_from}-{self.alert_until}"}, "ao_note": st.get("ao_note", ""), "trades": trades, "trade_summary": summ,
                "fno": fno, "expiries": self.expiries(), "sync_secs": self.sync_secs, "market_open": market_open()}

    def expiries(self):
        """{symbol: [expiries]} for the stocks in the list (for the trade form)."""
        out = {}
        sc = self.scrip or {}
        for s in self.bottom() + [{"symbol": (self.st.get("master") or {}).get(t["name"], {}).get("symbol", "")}
                                  for t in (self.st.get("list") or {}).get("top", [])]:
            rows = sc.get("opt", {}).get(s.get("symbol") or "")
            if rows:
                out[s["symbol"]] = {"lot": sc["lot"].get(s["symbol"]),
                                    "expiries": sorted({r[0] for r in rows if r[0] >= now_ist().date().isoformat()})[:3]}
        return out

    # -- trades
    def add_trade(self, req):
        if self.demo:
            rows = make_legs(req, self.scrip)
            self._demo_trades.extend(rows)
            return {"ok": True, "added": [r[0] for r in rows], "note": "Demo mode: kept in memory only."}
        if not self.v2_sheet:
            return {"ok": False, "error": "V2 sheet id (GSHEET_ID_V2) not configured on the VM."}
        if not self.scrip:
            self.scrip = load_scrip()
        rows = make_legs(req, self.scrip)
        ws = ensure_tab(self.client_factory().open_by_key(self.v2_sheet))
        ws.append_rows(rows, value_input_option="RAW", table_range="A1")
        return {"ok": True, "added": [r[0] for r in rows]}

    def close_trade(self, req, trades_values):
        tid = str(req.get("id", ""))
        price = _f(req.get("price"))
        action = str(req.get("action") or "close")
        rows = self._demo_rows() if self.demo else trade_rows(trades_values)
        t = next((r for r in rows if r["id"] == tid), None)
        if not t:
            return {"ok": False, "error": "Trade not found (refresh the page)."}
        if t["status"] != "OPEN":
            return {"ok": False, "error": f"Trade is already {t['status']}."}
        now = now_ist()
        if action == "cancel":
            upd = {"P": "CANCELLED"}
        else:
            if price is None or price < 0:
                return {"ok": False, "error": "Enter the exit price (0 if it expired worthless)."}
            ch = _f(req.get("charges"))
            if ch is None:
                ch = est_charges(t["instrument"], t["side"], t["entry"], price, t["qty"] or 0)
            pnl = round(trade_pnl(t["side"], t["entry"] or 0, price, t["qty"] or 0) - ch, 2)
            upd = {"P": "CLOSED", "Q": now.strftime("%Y-%m-%d"), "R": price, "S": ch, "T": pnl}
        upd["W"] = now.strftime("%Y-%m-%d %H:%M")
        if self.demo:
            col = {c: i for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVW")}
            r = next(x for x in self._demo_trades if x[0] == tid)
            for c, v in upd.items():
                r[col[c]] = v
            return {"ok": True, "note": "Demo mode: kept in memory only."}
        if not self.v2_sheet:
            return {"ok": False, "error": "V2 sheet id (GSHEET_ID_V2) not configured on the VM."}
        ws = self.client_factory().open_by_key(self.v2_sheet).worksheet(TRADE_TAB)
        if str(ws.acell(f"A{t['row']}").value) != tid:      # the row moved (edited by hand): find it again
            ids = ws.col_values(1)
            if tid not in ids:
                return {"ok": False, "error": "Trade row not found in the sheet."}
            t["row"] = ids.index(tid) + 1
        ws.batch_update([{"range": f"{c}{t['row']}", "values": [[v]]} for c, v in upd.items()],
                        value_input_option="RAW")
        return {"ok": True}

    # -- demo
    def _demo_rows(self):
        return trade_rows([TRADE_HEADER] + self._demo_trades)

    def demo_trade_values(self):
        return [TRADE_HEADER] + self._demo_trades

    def _demo(self):
        import random
        rnd = random.Random(7)
        names = [("Adani Green Energy", "ADANIGREEN", 1186, 26.6), ("Adani Power", "ADANIPOWER", 185.7, 27.9),
                 ("Adani Energy Solutions", "ADANIENSOL", 1290, 28.9), ("Adani Enterprises", "ADANIENT", 2514, 24.6),
                 ("Suzlon Energy", "SUZLON", 34.52, 45.3), ("Ashok Leyland", "ASHOKLEY", 149.9, 52.9),
                 ("Tata Steel", "TATASTEEL", 163.75, 35.9), ("Jubilant Foodworks", "JUBLFOOD", 409.2, 31.7)]
        bottom, master, an, news = [], {}, {}, {}
        today = now_ist().date()
        exps = [(today + dt.timedelta(days=d)).isoformat() for d in (20, 48, 83)]
        opt, lot = {}, {}
        for k, (nm, sym, px, rsi) in enumerate(names):
            bottom.append({"name": nm, "cmp": px, "dma20": round(px * 1.06, 2), "vs20_pct": -6.0 + k * 0.4,
                           "chg1d_pct": -1.2, "rsi": rsi})
            master[nm] = {"name": nm, "symbol": sym, "ticker": "NSE:" + sym, "d1": -1.2, "d5": -4.1, "m1": -8.0,
                          "dma200": px * 1.04, "hi52": px * 1.4, "lo52": px * 0.7, "tech": "Long-Term Bearish (Price < 200D)"}
            score = [7, 4, 2, 6, 1, 3, 5, 2][k]
            closes = [round(px * (1.1 - 0.12 * i / 59 + 0.02 * math.sin(i / 3)), 2) for i in range(60)]
            labels = [("rsi_turn", "RSI turning up", 2), ("rsi_div", "Bullish RSI divergence", 2), ("candle", "Bullish candle", 2),
                      ("volume", "Buying volume", 1), ("support", "Near support", 1), ("daily", "Daily trend turning", 1),
                      ("weekly", "Weekly trend", 1)]
            left, signs = score, []
            for key, lab, pts in labels:
                ok = left >= pts and rnd.random() > 0.25
                left -= pts if ok else 0
                signs.append({"key": key, "label": lab, "ok": ok, "pts": pts if ok else 0, "bad": False,
                              "detail": "sample" if ok else "not yet (sample)"})
            sc = sum(s["pts"] for s in signs)
            an[sym] = {"score": sc, "verdict": "Strong reversal signs" if sc >= 6 else ("Early signs" if sc >= 3 else "Still falling"),
                       "signs": signs, "rsi": rsi, "close": px, "day": today.isoformat(), "hv20": 0.35, "support": round(px * 0.95, 2),
                       "dma20": px * 1.06, "dma50": px * 1.08, "dma200": px * 1.04, "chg5": -4.1, "chg20": -8.0,
                       "nifty5": -0.6, "nifty20": 1.2, "spark": closes}
            news[nm] = [{"title": f"{nm} shares fall for third day (sample headline)", "source": "Sample", "link": "",
                         "at": f"{today} 10:1{k}", "tags": ["Sector / macro"] if k % 2 else []}]
            step = 5 if px < 500 else (20 if px < 2000 else 50)
            rows = []
            for e in exps:
                for j in range(-12, 13):
                    stv = round(round(px / step) * step + j * step, 2)
                    for typ in ("CE", "PE"):
                        rows.append([e, stv, typ, f"{sym}{e[2:4]}{stv:g}{typ}", f"{k}{j + 50}{typ}{e[-2:]}",
                                     [1875, 3575, 1300, 300, 8000, 5000, 5500, 2500][k]])
            opt[sym], lot[sym] = rows, rows[0][5]
        self.st.update(list={"top": [{"name": "HCL Technologies", "cmp": 1604.6, "dma20": 1416.34, "vs20_pct": 13.29,
                                      "chg1d_pct": 3.19, "rsi": 74.04}], "bottom": bottom},
                       master=master, list_src="demo", list_at=now_ist().strftime("%Y-%m-%d %H:%M:%S"),
                       analysis=an, news=news, news_src="sample", news_at=now_ist().strftime("%Y-%m-%d %H:%M"),
                       candles_at=now_ist().strftime("%Y-%m-%d %H:%M"))
        self.scrip = {"date": today.isoformat(), "opt": opt, "lot": lot, "eq": {}}
        ltp = {}
        for sym, rows in opt.items():
            px = next(b["cmp"] for b in bottom if master[b["name"]]["symbol"] == sym)
            for r in rows:
                intrinsic = max(0.0, (px - r[1]) if r[2] == "CE" else (r[1] - px))
                ltp[r[4]] = round(intrinsic + px * 0.035 * math.exp(-abs(r[1] - px) / (px * 0.08)), 2)
        self.st["ltp"], self.st["ltp_at"] = ltp, now_ist().strftime("%Y-%m-%d %H:%M")
        kinds = ["Short Covering", "Short Built Up", "Long Unwinding", "Long Built Up", "Short Built Up", "", "Short Covering", "Long Unwinding"]
        for k, (nm, sym, px, rsi) in enumerate(names):
            step = 5 if px < 500 else (20 if px < 2000 else 50)
            self.st["oi"][sym] = {"fut_ltp": px * 1.002, "fut_pct": -1.2 if "Short B" in kinds[k] or "Unw" in kinds[k] else 0.8,
                                  "fut_oi": 4.2e6, "fut_oi_chg": 2.1e5 * (1 if k % 2 else -1), "fut_oi_chg_pct": 5.3 * (1 if k % 2 else -1),
                                  "buildup": kinds[k], "buildup_src": "sample", "pcr": [1.1, 0.6, 0.9, 1.3, 0.7, 0.8, 1.0, 0.9][k],
                                  "pe_wall": round(px / step) * step - step, "pe_wall_oi": 9e5,
                                  "ce_wall": round(px / step) * step + 2 * step, "ce_wall_oi": 1.2e6,
                                  "expiry": exps[0], "at": now_ist().strftime("%Y-%m-%d %H:%M")}
        self.st["oi_at"] = now_ist().strftime("%Y-%m-%d %H:%M")
        r0 = next(r for r in opt["ADANIENT"] if r[0] == exps[0] and r[2] == "PE" and r[1] <= 2400)
        self._demo_trades = [[f"ST-DEMO-ADANIENT-1", "ST-DEMO-ADANIENT", f"{today} 10:05", "ADANIENT", "PE", "SELL", r0[3], r0[4],
                              "NFO", exps[0], r0[1], 1, r0[5], r0[5], round(ltp[r0[4]] * 1.2, 2), "OPEN", "", "", "", "",
                              "Sell PE (sample)", "", f"{today} 10:05"],
                             ["ST-DEMO-TATASTEEL-1", "ST-DEMO-TATASTEEL", f"{today} 09:40", "TATASTEEL", "EQ", "BUY", "TATASTEEL",
                              "", "NSE", "", "", "", "", 100, 160.0, "CLOSED", str(today), 166.5, 52.0, 598.0, "", "sample", f"{today} 14:00"]]


if __name__ == "__main__":
    if "--scrip" in sys.argv:
        n = build_scrip()
        print(f"slim F&O scrip file written: {n} stocks with options -> {SCRIP_FILE}")
