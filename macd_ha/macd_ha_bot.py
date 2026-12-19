#!/usr/bin/env python3
"""
MACD Heikin-Ashi 2h monthly credit spread (v2) on AngelOne  --  PAPER by default (no orders); LIVE only when
MHA_PAPER_MODE=0, which the "Bot settings (paper/live, lots)" workflow sets when LIVE is typed in its confirm box.

Strategy (Lemonn video IwuAxmV_ilM, the user's v2 of 30 Nov 2026, same rules as Tradetron template 999573930):
  * Chart: NIFTY 50 spot, 2-hour Heikin-Ashi candles on Tradetron's grid (9:15-10:00, 10-12, 12-14, 14-15:30),
    MACD (12, 26, 9) on the HA close. Only CLOSED candles count.
  * Bullish, confirmed: MACD above its signal line on the last closed candle AND that candle's HA close is above
    the HA high of the candle where MACD last crossed above the signal (the video's whipsaw filter).
    Bearish, confirmed: MACD below signal AND HA close below the HA low of the last down-cross candle.
  * Bullish -> put credit spread: sell the PE whose premium is nearest Rs 185, buy the PE nearest Rs 85.
    Bearish -> call credit spread: sell the CE nearest Rs 150, buy the CE nearest Rs 50. Strikes rounded to 100.
    The hedge is never more than 2% of spot away from the short. Target credit about Rs 100 (80-120).
  * Expiry: the current monthly expiry; if 7 calendar days or fewer remain, the next month's.
  * Stop-and-reverse, no stop loss: a confirmed opposite signal closes the spread and opens the other one.
    An unconfirmed cross does nothing (the spread is held).
  * Roll: from 15:15 on a day when the held expiry is 7 calendar days or fewer away, the spread is closed and,
    if the signal is still confirmed, opened again in the next month.
  * New entries 09:15-15:25. 5 lots (MHA_LOTS).
  * Event days (market_events.event_on, when that file exists) and NSE holidays: no new entry, reversal entry or
    re-entry. An open hedged spread is held, and a confirmed opposite signal still closes it.

Orders: CARRYFORWARD (NRML), so AngelOne's 3:10 pm intraday square-off never touches them and the 15:15 roll does
not clash with the other bots' 3:00-3:08 exits. Live: hedge first, confirmed COMPLETE and in AngelOne's position
book, then the short; exit buys the short back first, then sells the hedge. Every exit order is sized from the
bot's own quantity (the SAHI BTST bot's live CARRYFORWARD buys and the 45-21 DTE strangle's live shorts are taken
off AngelOne's net, and the bot never closes more than it opened).
Before the hedge, AngelOne's margin for the spread (getMarginApi, CARRYFORWARD) is checked against the funds.
Paper fills: buy at the best ask, sell at the best bid (LTP if no depth).

Runs from cron every 5 minutes 09:00-15:55 Mon-Fri (setup_vm_extras.sh, tag # MACD-HA) with flock /tmp/macd_ha.lock.
Each run does one check and exits (a few seconds), so nothing needs to stay up. AngelOne login is the shared
session (ao_session.py); this bot never logs in or out by itself.

Output:
  * macd_ha/state/macd_ha_state.json   the open spread, closed trades, realised P&L by day, the last mark.
  * state/macd_v2_<yyyymmdd>.json       today's legs for the hourly P&L message (repo-level state folder).
  * Google Sheet GSHEET_ID_V2: MACD_HA_Trades (one row per spread), MACD_HA_Daily (one row per day),
    MACD_HA_Signals (one row per closed 2h candle).
  * Telegram: entry (with the margin needed), exit, roll, skipped entries, event-day note.

Usage:  python3 macd_ha/macd_ha_bot.py           one check now (what cron runs)
        python3 macd_ha/macd_ha_bot.py signal    print the current signal (logs in for candles, no orders, no writes)
        python3 macd_ha/macd_ha_bot.py status    print the state file
"""
import datetime as dt
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)                                  # notify.py, ao_session.py, angelone_broker.py
import sheet_sync  # noqa: E402  (resend queue for sheet rows Google refused)

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _load_env(path):
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


for _p in ("/etc/trade-config/config.env", os.path.join(HERE, "macd_ha.env")):
    _load_env(_p)


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


ENABLED = env("MHA_ENABLED", "1").lower() not in ("0", "false", "no")
PAPER = env("MHA_PAPER_MODE", "1").lower() not in ("0", "false", "no")
LOTS = int(env("MHA_LOTS", "5"))
MODE = "PAPER" if PAPER else "LIVE"
TAG = f"📈 MACD HA spread {MODE}"

PREMIUM = {("BULL", "short"): float(env("MHA_PE_SHORT", "185")), ("BULL", "hedge"): float(env("MHA_PE_HEDGE", "85")),
           ("BEAR", "short"): float(env("MHA_CE_SHORT", "150")), ("BEAR", "hedge"): float(env("MHA_CE_HEDGE", "50"))}
HEDGE_MAX_PCT = float(env("MHA_HEDGE_MAX_PCT", "2"))
STRIKE_ROUND = int(env("MHA_STRIKE_ROUND", "100"))
ROLL_DTE = int(env("MHA_ROLL_DTE", "7"))                  # calendar days to the monthly expiry
ROLL_TIME = env("MHA_ROLL_TIME", "15:15")
ENTRY_FROM = env("MHA_ENTRY_FROM", "09:15")
ENTRY_UNTIL = env("MHA_ENTRY_UNTIL", "15:25")
LAST_RUN = env("MHA_LAST_RUN", "15:40")                   # after this the bot does nothing (AngelOne logout 15:45)
MACD_FAST, MACD_SLOW, MACD_SIG = 12, 26, 9
HISTORY_DAYS = int(env("MHA_HISTORY_DAYS", "120"))        # 15-min candles fetched (AngelOne allows 200 days)
MAX_ENTRY_TRIES = int(env("MHA_MAX_ENTRY_TRIES", "3"))    # failed live entries per day before giving up
SCAN_PCT = float(env("MHA_SCAN_PCT", "15"))               # strikes scanned for premium: spot +-15%
MIN_BARS = int(env("MHA_MIN_BARS", "120"))                # closed 2h candles needed before the signal is trusted

STATE_DIR = env("MHA_STATE_DIR", os.path.join(HERE, "state"))
STATE_FILE = os.path.join(STATE_DIR, "macd_ha_state.json")
SHARED_STATE = env("MHA_SHARED_STATE_DIR", os.path.join(REPO, "state"))   # scrip master cache + hourly P&L export
CACHE_DIR = os.path.join(HERE, "cache")
SHEET_ID = env("MHA_GSHEET_ID", env("GSHEET_ID_V2"))
SA_FILE = env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
if not os.path.isabs(SA_FILE):
    SA_FILE = os.path.join(REPO, SA_FILE)

SPOT_EXCH, SPOT_TOKEN, FNO = "NSE", "99926000", "NFO"
PRODUCT = "CARRYFORWARD"

# charges (AngelOne F&O options): Rs 20 per order, STT on sell premium, exchange, SEBI, stamp on buy, GST
BROKERAGE = float(env("MHA_BROKERAGE_PER_ORDER", "20"))
STT_SELL = float(env("MHA_STT_SELL_PCT", env("STT_SELL_PCT", "0.0015")))
EXCH_PCT = float(env("MHA_EXCHANGE_PCT", "0.0003503"))
SEBI_PCT, STAMP_BUY, GST = 0.000001, 0.00003, 0.18


def now_ist():
    return dt.datetime.now(IST)


def log(*a):
    print(f"[{now_ist():%Y-%m-%d %H:%M:%S}]", *a, flush=True)


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def r2(x):
    return None if x is None else round(float(x), 2)


def inr(x):
    return "₹" + f"{x:,.0f}" if x is not None else "n/a"


def tg(text, loud=None):
    try:
        import notify
        notify.send("", text, loud=loud, retry=False)
    except Exception as e:
        log(f"Telegram error: {e}")


def mix_paused(bot):
    """Reason string when the strategy mix switch (mix12/, 18 Dec 2026) is OFF: no NEW position; open ones keep
    their normal exits."""
    try:
        from mix12 import mix12
        return mix12.paused(bot)
    except Exception as e:
        log(f"mix switch not readable ({e}): trading as usual")
        return None


# ------------------------------------------------------------------ calendar
def _holidays():
    try:
        with open(os.path.join(REPO, "etf_dukan", "nse_holidays.txt")) as f:
            return {l.split("#")[0].strip() for l in f if l.split("#")[0].strip()}
    except OSError:
        return set()


def is_trading_day(day):
    return day.weekday() < 5 and day.isoformat() not in _holidays()


def event_today(day):
    """Description of today's key market event (market_events.py at the repo root), or None."""
    try:
        import market_events
        return market_events.event_on(day)
    except ImportError:
        return None
    except Exception as e:
        log(f"market_events check failed: {e}")
        return None


# ------------------------------------------------------------------ signal: 2h Heikin-Ashi + MACD
SESSION_END = dt.time(15, 30)


def bucket_of(t):
    """Tradetron's 2h grid starts at midnight: a 15-min candle at t belongs to the 2h candle starting at
    floor(hour / 2) * 2 (9:15 -> 08:00 bucket, shown as 9:15-10:00; 14:00-15:30 is the day's last)."""
    return dt.datetime.combine(t.date(), dt.time((t.hour // 2) * 2, 0), tzinfo=IST)


def bucket_end(start):
    end = start + dt.timedelta(hours=2)
    close = dt.datetime.combine(start.date(), SESSION_END, tzinfo=IST)
    return min(end, close)


def two_hour_bars(c15, now):
    """15-min candles [{t,o,h,l,c}] -> closed 2h candles [{t (first 15-min start), end, o, h, l, c}]."""
    groups = {}
    for c in sorted(c15, key=lambda x: x["t"]):
        if c["t"].time() < dt.time(9, 15) or c["t"].time() >= SESSION_END:
            continue
        groups.setdefault(bucket_of(c["t"]), []).append(c)
    bars = []
    for b in sorted(groups):
        cs = groups[b]
        end = bucket_end(b)
        if now < end:
            continue                                 # still forming
        bars.append({"t": cs[0]["t"], "end": end, "o": cs[0]["o"], "h": max(x["h"] for x in cs),
                     "l": min(x["l"] for x in cs), "c": cs[-1]["c"]})
    return bars


def heikin_ashi(bars):
    out, po, pc = [], None, None
    for b in bars:
        hc = (b["o"] + b["h"] + b["l"] + b["c"]) / 4.0
        ho = (b["o"] + b["c"]) / 2.0 if po is None else (po + pc) / 2.0
        out.append({"t": b["t"], "end": b["end"], "o": ho, "h": max(b["h"], ho, hc), "l": min(b["l"], ho, hc), "c": hc,
                    "raw": b})
        po, pc = ho, hc
    return out


def ema(values, n):
    """EMA seeded with the simple average of the first n values (TA-Lib style)."""
    out = [None] * len(values)
    if len(values) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    out[n - 1] = e
    for i in range(n, len(values)):
        e = values[i] * k + e * (1 - k)
        out[i] = e
    return out


def compute_signal(c15, now):
    """Signal on the last CLOSED 2h HA candle. Returns a dict (also the rows for the Signals tab)."""
    ha = heikin_ashi(two_hour_bars(c15, now))
    closes = [b["c"] for b in ha]
    fast, slow = ema(closes, MACD_FAST), ema(closes, MACD_SLOW)
    macd = [f - s if f is not None and s is not None else None for f, s in zip(fast, slow)]
    first = next((i for i, v in enumerate(macd) if v is not None), None)
    sig = [None] * len(macd)
    if first is not None:
        part = ema(macd[first:], MACD_SIG)
        sig[first:] = part
    rows, bull_ref, bear_ref = [], None, None
    for i, b in enumerate(ha):
        cross = ""
        if i > 0 and None not in (macd[i], sig[i], macd[i - 1], sig[i - 1]):
            if macd[i - 1] <= sig[i - 1] and macd[i] > sig[i]:
                cross, bull_ref = "UP", b["h"]
            elif macd[i - 1] >= sig[i - 1] and macd[i] < sig[i]:
                cross, bear_ref = "DOWN", b["l"]
        ok = macd[i] is not None and sig[i] is not None
        bull = bool(ok and macd[i] > sig[i] and bull_ref is not None and b["c"] > bull_ref)
        bear = bool(ok and macd[i] < sig[i] and bear_ref is not None and b["c"] < bear_ref)
        rows.append({"t": b["t"], "end": b["end"], "raw": b["raw"], "ha": {k: b[k] for k in "ohlc"},
                     "macd": macd[i], "signal": sig[i], "cross": cross, "bull_ref": bull_ref, "bear_ref": bear_ref,
                     "bull": bull, "bear": bear})
    last = rows[-1] if rows else None
    return {"bars": rows, "last": last, "bull": bool(last and last["bull"]), "bear": bool(last and last["bear"]),
            "ready": bool(last and last["signal"] is not None and len(rows) >= MIN_BARS)}


def signal_text(s):
    l = s.get("last")
    if not l or l.get("signal") is None or not s.get("ready"):
        return f"not enough candles ({len(s.get('bars') or [])} closed 2h candles, {MIN_BARS} needed)"
    d = "BULL confirmed" if l["bull"] else "BEAR confirmed" if l["bear"] else (
        "MACD above signal, not confirmed" if l["macd"] > l["signal"] else "MACD below signal, not confirmed")
    ref = (f"cross-candle HA high {l['bull_ref']:,.1f}" if l["macd"] > l["signal"] and l["bull_ref"] is not None else
           f"cross-candle HA low {l['bear_ref']:,.1f}" if l["bear_ref"] is not None else "no cross yet")
    return (f"{d} (2h candle {l['t']:%d %b %H:%M}-{l['end']:%H:%M}: HA close {l['ha']['c']:,.1f}, {ref}, "
            f"MACD {l['macd']:.1f} / signal {l['signal']:.1f})")


# ------------------------------------------------------------------ contracts, expiry, strikes
def monthly_expiries(options):
    """The monthly expiry of each month = the last expiry date in that month."""
    by_month = {}
    for r in options:
        d = dt.date.fromisoformat(r["expiry"])
        k = (d.year, d.month)
        by_month[k] = max(by_month.get(k, d), d)
    return sorted(by_month.values())


def choose_expiry(today, monthlies):
    """(expiry, days to the CURRENT monthly expiry). Within ROLL_DTE days the next month is used."""
    future = [d for d in monthlies if d >= today]
    if not future:
        return None, None
    cur = future[0]
    dte = (cur - today).days
    if dte <= ROLL_DTE:
        return (future[1] if len(future) > 1 else None), dte
    return cur, dte


def round_strike(x):
    return int(math.floor(x / STRIKE_ROUND + 0.5) * STRIKE_ROUND)


def find_strike(ltps, target):
    """Strike whose premium is nearest `target` (Tradetron Find Strike 'ltp' 'any')."""
    best = None
    for k, p in ltps.items():
        if p and p > 0 and (best is None or abs(p - target) < abs(ltps[best] - target)):
            best = k
    return best


def pick_strikes(side, spot, ltps):
    """(short strike, hedge strike) for a BULL (PE) or BEAR (CE) spread. ltps {strike: premium}."""
    s_raw, h_raw = find_strike(ltps, PREMIUM[(side, "short")]), find_strike(ltps, PREMIUM[(side, "hedge")])
    if s_raw is None or h_raw is None:
        return None, None
    short, hedge = round_strike(s_raw), round_strike(h_raw)
    gap = round_strike(spot * HEDGE_MAX_PCT / 100.0)
    if side == "BULL":
        hedge = max(hedge, short - gap)
        if hedge >= short:
            hedge = short - STRIKE_ROUND
    else:
        hedge = min(hedge, short + gap)
        if hedge <= short:
            hedge = short + STRIKE_ROUND
    return short, hedge


# ------------------------------------------------------------------ money
def leg_charges(side, qty, entry, exit_px):
    """Charges for the entry order and (if closed) the exit order of one leg."""
    total = 0.0
    orders = [(side, entry)] + ([("SELL" if side == "BUY" else "BUY", exit_px)] if exit_px is not None else [])
    for s, px in orders:
        if px is None:
            continue
        value = qty * px
        exch_fee = value * EXCH_PCT
        sebi = value * SEBI_PCT
        total += BROKERAGE + exch_fee + sebi + GST * (BROKERAGE + exch_fee + sebi)
        total += value * STT_SELL if s == "SELL" else value * STAMP_BUY
    return total


def spread_money(pos):
    """(gross, charges, net) of a spread: closed legs at their exit, open legs at their last price."""
    q = pos["qty"]
    s, h = pos["short"], pos["hedge"]
    s_px = s.get("exit") if s.get("exit") is not None else s.get("last", s["entry"])
    h_px = h.get("exit") if h.get("exit") is not None else h.get("last", h["entry"])
    gross = (s["entry"] - s_px) * q + (h_px - h["entry"]) * q
    ch = leg_charges("SELL", q, s["entry"], s.get("exit")) + leg_charges("BUY", q, h["entry"], h.get("exit"))
    return gross, ch, gross - ch


def open_pnl(state):
    """Open spread's P&L in rupees, net of the charges paid so far (0 when flat). Used by the hourly P&L message."""
    pos = (state or {}).get("position")
    return round(spread_money(pos)[2], 2) if pos else 0.0


# ------------------------------------------------------------------ AngelOne
def make_broker():
    import angelone_broker as ab

    class MhaBroker(ab.AngelBroker):
        """The shared AngelOne helper, with CARRYFORWARD (NRML) orders, margin and positions."""

        def login(self):
            import ao_session
            if ao_session.SHARED:
                self.smart = ao_session.connect("macd_ha", log=self.log, timeout=15)
                return
            super().login()

        def margin(self, positions):
            params = {"positions": [{"exchange": e, "qty": int(q), "price": 0, "productType": PRODUCT,
                                     "token": str(t), "tradeType": s, "orderType": "MARKET"}
                                    for e, t, q, s in positions]}
            res = self._call("getMarginApi", params)
            try:
                v = float(res["data"]["totalMarginRequired"])
                return v if v > 0 else None
            except Exception:
                self.log(f"margin API: {str(res)[:160]}")
                return None

        def place(self, exch, symbol, token, side, qty, price=0.0, ordertype="LIMIT", variety="NORMAL", trigger=0.0):
            params = {"variety": variety, "tradingsymbol": symbol, "symboltoken": str(token),
                      "transactiontype": side.upper(), "exchange": exch, "ordertype": ordertype,
                      "producttype": PRODUCT, "duration": "DAY", "price": f"{price:.2f}",
                      "squareoff": "0", "stoploss": "0", "quantity": str(int(qty))}
            res = None
            for attempt in range(2):
                self._throttle()
                try:
                    res = self.smart.placeOrder(params)
                except Exception as e:
                    res = {"status": False, "message": str(e)}
                if attempt == 0 and self._token_rejected(res):
                    if not self._relogin():
                        break
                    continue
                break
            if isinstance(res, dict):
                d = res.get("data") if res.get("status") else None
                if not d:
                    self.log(f"placeOrder {side} {symbol} not accepted: {str(res)[:200]}")
                    return None
                res = d if isinstance(d, str) else d.get("orderid")
            self._book = None
            return str(res).strip() if res else None

        def cf_positions(self):
            """Net CARRYFORWARD quantity per NFO token held by THIS bot, or None. The SAHI BTST bot (sahi_btst/, from
            7 Dec 2026) also buys CARRYFORWARD NIFTY / BANKNIFTY options: its live holdings are taken off."""
            for i in range(3):
                res = self._call("position")
                if isinstance(res, dict) and res.get("status"):
                    out = {}
                    for p in res.get("data") or []:
                        if p.get("exchange") != FNO or str(p.get("producttype") or "").upper() not in ("CARRYFORWARD", "NRML"):
                            continue
                        t = str(p.get("symboltoken"))
                        out[t] = out.get(t, 0) + int(float(p.get("netqty") or 0))
                    for t, q in list(sahi_live_holdings().items()) + list(s45_live_holdings().items()):
                        if t in out:
                            out[t] -= q
                    return out
                time.sleep(1 + i)
            return None

    return MhaBroker(log=log, alert=lambda m: tg(f"{TAG}: {m}", loud=True))


def sahi_live_holdings():
    """{token: qty} of the SAHI BTST bot's and the 62.5 BTST bot's (btst625/, same engine, from 18 Dec 2026) open
    LIVE option buys (CARRYFORWARD, same account)."""
    out = {}
    for path in (os.path.join(REPO, "sahi_btst", "state", "sahi_btst_state.json"),
                 os.path.join(REPO, "btst625", "state", "btst625_state.json")):
        st = _read_json(path) or {}
        if str(st.get("mode", "PAPER")).upper() != "LIVE":
            continue
        for p in st.get("positions") or []:
            if p.get("exch") == FNO:
                out[str(p["token"])] = out.get(str(p["token"]), 0) + int(p.get("qty") or 0) - int(p.get("qty_sold") or 0)
    return out


def s45_live_holdings():
    """{token: signed qty} of the 45-21 DTE strangle bot's open LIVE short legs (CARRYFORWARD, same account, from
    7 Dec 2026): negative = short. Taken off AngelOne's net like SAHI's buys."""
    st = _read_json(env("MHA_S45_STATE", os.path.join(REPO, "strangle_45_21", "state", "s45_state.json"))) or {}
    pos = st.get("position") if str(st.get("mode", "PAPER")).upper() == "LIVE" else None
    out = {}
    for n in ("ce", "pe"):
        leg = (pos or {}).get(n) or {}
        q = int(leg.get("qty") or 0) - int(leg.get("qty_closed") or 0)
        if q and leg.get("token") is not None and leg.get("exit") is None:
            out[str(leg["token"])] = out.get(str(leg["token"]), 0) - q
    return out


def history_gap(hist, today, max_gap_days=None):
    """None when the 15-min history up to yesterday is whole, else what is wrong. A gap of more than
    MHA_MAX_GAP_DAYS calendar days (default 6: a weekend plus the longest NSE holiday run) between two candles,
    or between the last candle and today, means AngelOne left a piece out."""
    max_gap = dt.timedelta(days=max_gap_days or int(env("MHA_MAX_GAP_DAYS", "6")))
    if not hist:
        return "no candles"
    days = sorted({x["t"].date() for x in hist})
    for a, b in zip(days, days[1:] + [today]):
        if b - a > max_gap:
            return f"nothing between {a} and {b}"
    return None


def load_candles(broker, today, now):
    """15-min NIFTY candles: history up to yesterday (cached once a day) + today's so far."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, "nifty_15m.json")
    hist = None
    try:
        with open(path) as f:
            c = json.load(f)
        if c.get("date") == today.isoformat():
            hist = [{**x, "t": dt.datetime.fromisoformat(x["t"])} for x in c["rows"]]
    except Exception:
        pass
    if hist is None:
        hist = []
        start = dt.datetime.combine(today - dt.timedelta(days=HISTORY_DAYS), dt.time(9, 15), tzinfo=IST)
        end = dt.datetime.combine(today - dt.timedelta(days=1), dt.time(15, 30), tzinfo=IST)
        # in two pieces: AngelOne caps how many 15-min candles one call returns
        mid = start + (end - start) / 2
        for a, b in ((start, mid), (mid + dt.timedelta(minutes=15), end)):
            part = []
            for _ in range(3):                       # a refused call returns nothing: try again before giving up
                part = broker.candles(SPOT_EXCH, SPOT_TOKEN, "FIFTEEN_MINUTE", a, b)
                if part:
                    break
                time.sleep(2)
            hist += part
        hist = sorted({x["t"]: x for x in hist}.values(), key=lambda x: x["t"])
        problem = history_gap(hist, today)
        if problem:     # 7 Dec 2026: the 2nd piece came back empty, history ended 7 Oct and the MACD was wrong
            raise RuntimeError(f"15-min candle history incomplete ({problem}); not cached, no signal this run")
        if hist:
            with open(path + ".tmp", "w") as f:
                json.dump({"date": today.isoformat(), "rows": [{**x, "t": x["t"].isoformat()} for x in hist]}, f)
            os.replace(path + ".tmp", path)
    todays = []
    if now >= at(today, "09:30"):
        todays = broker.candles(SPOT_EXCH, SPOT_TOKEN, "FIFTEEN_MINUTE", at(today, "09:15"), now)
    rows = {x["t"]: x for x in hist if x["t"].date() < today}
    rows.update({x["t"]: x for x in todays})
    return [rows[k] for k in sorted(rows)]


# ------------------------------------------------------------------ Google Sheet
TRADE_HEAD = ["Trade id", "Mode", "Side", "Spread", "Expiry", "Lots", "Qty", "Opened", "Spot at entry", "Short",
              "Short sell", "Hedge", "Hedge buy", "Credit per unit", "Credit ₹", "Margin ₹", "Margin source",
              "Entry signal", "Status", "Closed", "Short exit", "Hedge exit", "Exit reason", "Gross P&L ₹",
              "Charges ₹", "Net P&L ₹", "Days held", "Short last", "Hedge last", "Note"]
DAILY_HEAD = ["Date", "Mode", "Position", "Expiry", "DTE", "Signal", "MACD", "Signal line", "HA close",
              "Bull ref (HA high of up-cross)", "Bear ref (HA low of down-cross)", "Spot", "Open P&L ₹",
              "Realised today ₹", "Realised total ₹", "Total P&L ₹", "Margin ₹", "Lots", "Note", "Updated (IST)"]
SIGNAL_HEAD = ["Candle (IST)", "Open", "High", "Low", "Close", "HA open", "HA high", "HA low", "HA close", "MACD",
               "Signal", "Histogram", "Cross", "Bull confirmed", "Bear confirmed", "Bot action"]
TRADES_TAB, DAILY_TAB, SIGNALS_TAB = "MACD_HA_Trades", "MACD_HA_Daily", "MACD_HA_Signals"


def trade_row(p):
    gross, ch, net = spread_money(p)
    closed = p.get("closed_at") is not None
    held = ""
    try:
        end = dt.datetime.fromisoformat(p["closed_at"]) if closed else now_ist()
        held = (end.date() - dt.datetime.fromisoformat(p["opened_at"]).date()).days
    except Exception:
        pass
    s, h = p["short"], p["hedge"]
    vals = [p["id"], p.get("mode", MODE), p["side"], "Put credit spread" if p["side"] == "BULL" else "Call credit spread",
            p["expiry"], p["lots"], p["qty"], p["opened_at"][:16].replace("T", " "), r2(p.get("spot")),
            s["symbol"], r2(s["entry"]), h["symbol"], r2(h["entry"]), r2(s["entry"] - h["entry"]),
            r2((s["entry"] - h["entry"]) * p["qty"]), r2(p.get("margin")), p.get("margin_src", ""),
            p.get("why", ""), "CLOSED" if closed else "OPEN",
            p["closed_at"][:16].replace("T", " ") if closed else "", r2(s.get("exit")), r2(h.get("exit")),
            p.get("reason", ""), r2(gross), r2(ch), r2(net), held, r2(s.get("last")), r2(h.get("last")), p.get("note", "")]
    return ["" if v is None else v for v in vals]


def signal_row(b, action=""):
    raw, ha = b["raw"], b["ha"]
    vals = [f"{b['t']:%Y-%m-%d %H:%M}-{b['end']:%H:%M}", raw["o"], raw["h"], raw["l"], raw["c"],
            r2(ha["o"]), r2(ha["h"]), r2(ha["l"]), r2(ha["c"]), r2(b["macd"]), r2(b["signal"]),
            r2(b["macd"] - b["signal"]) if b["signal"] is not None else None, b["cross"],
            "YES" if b["bull"] else "", "YES" if b["bear"] else "", action]
    return ["" if v is None else v for v in vals]


class Sheet:
    def __init__(self):
        import gspread
        self.sh = gspread.service_account(filename=SA_FILE).open_by_key(SHEET_ID)
        self.ws = {}

    def _ws(self, title, head):
        if title not in self.ws:
            try:
                ws = self.sh.worksheet(title)
            except Exception:
                ws = self.sh.add_worksheet(title=title, rows=500, cols=len(head) + 2)
            if ws.row_values(1) != head:
                ws.update(range_name="A1", values=[head], value_input_option="RAW")
                try:
                    ws.freeze(rows=1)
                except Exception:
                    pass
            self.ws[title] = ws
        return self.ws[title]

    def upsert(self, title, head, row):
        ws = self._ws(title, head)
        ids = ws.col_values(1)
        if row[0] in ids:
            ws.update(range_name=f"A{ids.index(row[0]) + 1}", values=[row], value_input_option="RAW")
        else:
            ws.append_row(row, value_input_option="RAW", table_range="A1")


def open_sheet():
    if not (SHEET_ID and os.path.exists(SA_FILE)):
        log("Google Sheet not configured (GSHEET_ID_V2 / service_account.json): rows not written")
        return None
    try:
        return Sheet()
    except Exception as e:
        log(f"Google Sheet open failed: {e}")
        return None


# ------------------------------------------------------------------ state
def new_state():
    return {"mode": MODE, "position": None, "closed": [], "days": {}, "mark": None, "signal": None,
            "last_bar": None, "notes": {}, "entry_tries": {}}


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, default=str)
    os.replace(tmp, path)


def load_state():
    """The state of the CURRENT mode. On a paper <-> live switch the old mode's file is parked as
    macd_ha_state_<mode>.json and the new mode's parked file (if any) comes back."""
    st = _read_json(STATE_FILE)
    if st and st.get("mode", MODE) != MODE:
        old = st.get("mode")
        save_json(os.path.join(STATE_DIR, f"macd_ha_state_{old.lower()}.json"), st)
        if old == "LIVE" and st.get("position"):
            tg(f"🚨 {TAG}: the bot is now PAPER but the LIVE spread {st['position']['short']['symbol']} / "
               f"{st['position']['hedge']['symbol']} is still open at AngelOne. The bot no longer manages it: "
               "close it by hand or switch back to live.", loud=True)
        st = _read_json(os.path.join(STATE_DIR, f"macd_ha_state_{MODE.lower()}.json"))
        log(f"mode changed {old} -> {MODE}")
    if not st:
        st = new_state()
    for k, v in new_state().items():
        st.setdefault(k, v)
    st["mode"] = MODE
    return st


def realised_total(st):
    return sum(float(d.get("realised") or 0) for d in st["days"].values())


# ------------------------------------------------------------------ the bot
class Bot:
    def __init__(self, now, broker, sheet, master_loader=None, candles_loader=None, events=event_today):
        self.now = now
        self.today = now.date()
        self.broker = broker
        self.sheet = sheet
        self.sheetq = sheet_sync.SheetQueue(os.path.join(STATE_DIR, "sheet_pending.json"), get=lambda: self.sheet,
                                            set_sheet=lambda sh: setattr(self, "sheet", sh), log=log)
        self.st = load_state()
        self.master_loader = master_loader
        self.candles_loader = candles_loader or (lambda: load_candles(self.broker, self.today, self.now))
        self.events = events
        self.lot = None
        self.options = None
        self.sig = None
        self.spot = None
        self.msgs = []

    # ---- data
    def master(self):
        if self.options is None:
            if self.master_loader:
                m = self.master_loader(self.today)
            else:
                import angelone_broker as ab
                m = ab.load_index_master(self.today, SHARED_STATE, log=log)
            self.options = [r for r in m.get("options", []) if r.get("name") == "NIFTY" and r.get("exch") == FNO]
            self.lot = next((r["lot"] for r in self.options if r.get("lot")), 65)
        return self.options

    def contract(self, expiry, strike, opt):
        for r in self.master():
            if r["expiry"] == expiry and r["opt"] == opt and abs(r["strike"] - strike) < 0.01:
                return r
        return None

    def quote(self, token):
        q = self.broker.full(FNO, token) or {}
        if not q.get("ltp"):
            q["ltp"] = (self.broker.ltp(FNO, [token]) or {}).get(str(token), 0.0)
        return q

    def fill(self, token, side):
        """Paper fill: buy at the best ask, sell at the best bid; LTP when there is no depth."""
        q = self.quote(token)
        px = q.get("ask") if side == "BUY" else q.get("bid")
        return round(px if px and px > 0 else q.get("ltp") or 0.0, 2) or None

    def get_spot(self):
        if self.spot is None:
            self.spot = (self.broker.ltp(SPOT_EXCH, [SPOT_TOKEN]) or {}).get(SPOT_TOKEN)
        return self.spot

    # ---- sheet + telegram
    def say(self, text, loud=None):
        log(text.replace("\n", " | "))
        tg(text, loud=loud)

    def write(self, tab, head, row):
        """Upsert one row; a row Google refuses (429 busy, ...) is kept on disk and resent by retry_sheet()
        (sheet_sync.py, 17 Dec 2026: before, it was dropped until the next write of that row, often at day end)."""
        if self.sheet or self.sheetq.reopen:
            self.sheetq.write(tab, head, row)

    def retry_sheet(self):
        self.sheetq.retry()

    def margin_for(self, short, hedge, qty):
        legs = [(FNO, hedge["token"], qty, "BUY"), (FNO, short["token"], qty, "SELL")]
        try:
            import angelone_broker as ab
            if hasattr(ab, "margin_for"):     # the shared helper (event-days PR), if present
                v = ab.margin_for([{"exchange": e, "token": t, "qty": q, "side": s, "product": PRODUCT}
                                   for e, t, q, s in legs])
                if v:
                    return float(v), "AngelOne API"
        except Exception:
            pass
        v = self.broker.margin(legs)
        if v:
            return v, "AngelOne API"
        spot = self.get_spot() or 0
        return round(spot * qty * 0.12 * 0.35, 0), "estimate"      # rough: hedged spread ~1/3 of a naked short

    # ---- open / close
    def open_spread(self, side, why):
        _why = mix_paused("macd_ha")
        if _why:
            _k = f"mix {self.today}"
            if not self.st["notes"].get(_k):
                self.st["notes"][_k] = True
                self.say(f"⏸️ {TAG}: no new position: {_why}.")
            return False
        today = self.today
        tries = self.st["entry_tries"].get(today.isoformat(), 0)
        if tries >= MAX_ENTRY_TRIES:
            return False
        expiry, cur_dte = choose_expiry(today, monthly_expiries(self.master()))
        if not expiry:
            self.say(f"⚠️ {TAG}: no monthly expiry found in AngelOne's scrip master; no entry.")
            return False
        exp = expiry.isoformat()
        spot = self.get_spot()
        if not spot:
            log("no NIFTY spot price; entry waits for the next run")
            return False
        opt = "PE" if side == "BULL" else "CE"
        lo, hi = (spot * (1 - SCAN_PCT / 100), spot * 1.01) if opt == "PE" else (spot * 0.99, spot * (1 + SCAN_PCT / 100))
        rows = [r for r in self.master() if r["expiry"] == exp and r["opt"] == opt and lo <= r["strike"] <= hi]
        prices = self.broker.ltp(FNO, [r["token"] for r in rows])
        ltps = {r["strike"]: prices.get(r["token"]) for r in rows if prices.get(r["token"])}
        s_k, h_k = pick_strikes(side, spot, ltps)
        sc, hc = (self.contract(exp, s_k, opt), self.contract(exp, h_k, opt)) if s_k else (None, None)
        if not (sc and hc):
            self.say(f"⚠️ {TAG}: could not pick strikes for the {side} spread ({exp}, {len(ltps)} prices); "
                     "trying again next run.")
            self.st["entry_tries"][today.isoformat()] = tries + 1
            return False
        qty = LOTS * (sc.get("lot") or self.lot)
        margin, msrc = self.margin_for(sc, hc, qty)
        if not PAPER:
            funds = self.broker.funds()
            if margin and funds is not None and msrc != "estimate" and margin > funds:
                self.st["entry_tries"][today.isoformat()] = MAX_ENTRY_TRIES
                self.say(f"⚠️ {TAG}: {side} spread NOT opened: margin {inr(margin)} is more than the funds "
                         f"{inr(funds)}.", loud=True)
                return False
        # hedge first
        if PAPER:
            h_px, h_q = self.fill(hc["token"], "BUY"), qty
        else:
            h_px, h_q, prob = self.broker.trade(FNO, hc["symbol"], hc["token"], "BUY", qty)
            pos = self.broker.cf_positions() if h_q >= qty else None
            if h_q < qty or pos is None or pos.get(str(hc["token"]), 0) < qty:
                self.st["entry_tries"][today.isoformat()] = tries + 1
                if h_q:
                    self.broker.trade(FNO, hc["symbol"], hc["token"], "SELL", h_q)
                self.say(f"❌ {TAG}: hedge {hc['symbol']} not confirmed ({h_q}/{qty} filled; {prob or 'not in positions'})"
                         f"; spread NOT opened{', hedge sold back' if h_q else ''}.", loud=True)
                return False
        if not h_px:
            self.say(f"⚠️ {TAG}: no price for {hc['symbol']}; entry waits for the next run.")
            return False
        if PAPER:
            s_px, s_q = self.fill(sc["token"], "SELL"), qty
        else:
            s_px, s_q, prob = self.broker.trade(FNO, sc["symbol"], sc["token"], "SELL", qty)
            if s_q < qty:
                self.st["entry_tries"][today.isoformat()] = tries + 1
                if s_q:
                    self.broker.trade(FNO, sc["symbol"], sc["token"], "BUY", s_q)
                self.broker.trade(FNO, hc["symbol"], hc["token"], "SELL", qty)
                self.say(f"❌ {TAG}: short {sc['symbol']} filled {s_q}/{qty} ({prob}); unwound, spread NOT opened.",
                         loud=True)
                return False
        if not s_px:
            self.say(f"⚠️ {TAG}: no price for {sc['symbol']}; entry waits for the next run.")
            return False
        pos = {"id": f"MHA-{self.now:%Y%m%d-%H%M}-{side}", "mode": MODE, "side": side, "opt": opt, "expiry": exp,
               "lots": LOTS, "qty": qty, "opened_at": self.now.isoformat(timespec="seconds"), "spot": spot,
               "short": {"symbol": sc["symbol"], "token": sc["token"], "strike": sc["strike"], "entry": s_px, "last": s_px},
               "hedge": {"symbol": hc["symbol"], "token": hc["token"], "strike": hc["strike"], "entry": h_px, "last": h_px},
               "margin": margin, "margin_src": msrc, "why": why}
        self.st["position"] = pos
        credit = s_px - h_px
        name = "PUT credit spread (bullish)" if side == "BULL" else "CALL credit spread (bearish)"
        self.say(f"{TAG}: {name} OPENED\n"
                 f"Sell {sc['symbol']} @ {s_px:.2f} · Buy {hc['symbol']} @ {h_px:.2f} ({LOTS} lots = {qty})\n"
                 f"Credit {credit:.2f} per unit = {inr(credit * qty)} · spot {spot:,.1f} · expiry {expiry:%d %b} "
                 f"({(expiry - today).days} days)\n"
                 f"Margin needed: Rs {margin:,.0f} ({msrc})\nWhy: {why}", loud=not PAPER)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))
        return True

    def close_spread(self, reason):
        pos = self.st["position"]
        q = pos["qty"]
        s, h = pos["short"], pos["hedge"]
        note = ""
        if PAPER:
            s["exit"] = self.fill(s["token"], "BUY") or s.get("last")
            h["exit"] = self.fill(h["token"], "SELL") or h.get("last")
        elif s.get("exit") is not None and h.get("exit") is not None:
            pass                     # both legs were closed by hand at AngelOne (sync_hand_close): nothing to order
        else:
            held = self.broker.cf_positions()
            own_s = q if held is None else max(0, min(q, -held.get(str(s["token"]), 0)))
            own_h = q if held is None else max(0, min(q, held.get(str(h["token"]), 0)))
            if s.get("exit") is not None:       # closed by hand already: never buy it again
                own_s = 0
            if h.get("exit") is not None:
                own_h = 0
            if held is not None and ((own_s < q and s.get("exit") is None) or (own_h < q and h.get("exit") is None)):
                note = f"AngelOne showed short {own_s}/{q}, hedge {own_h}/{q} before the exit"
            ok = True
            if s.get("exit") is not None:
                pass
            elif own_s:
                px, f, prob = self.broker.trade(FNO, s["symbol"], s["token"], "BUY", own_s)
                ok = f >= own_s
                s["exit"] = px if px else s.get("last")
                if not ok:
                    self.say(f"🚨 {TAG}: buy-back of {s['symbol']} filled {f}/{own_s} ({prob}). Hedge kept. "
                             "CHECK ANGELONE.", loud=True)
                    return False
            else:
                s["exit"] = self.quote(s["token"]).get("ltp") or s.get("last")
            if h.get("exit") is not None:
                pass
            elif own_h:
                px, f, prob = self.broker.trade(FNO, h["symbol"], h["token"], "SELL", own_h)
                h["exit"] = px if px else h.get("last")
                if f < own_h:
                    self.say(f"🚨 {TAG}: hedge {h['symbol']} sold {f}/{own_h} ({prob}); the rest is still held. "
                             "CHECK ANGELONE.", loud=True)
            else:
                h["exit"] = self.quote(h["token"]).get("ltp") or h.get("last")
        pos["closed_at"] = self.now.isoformat(timespec="seconds")
        pos["reason"] = reason
        if note:
            pos["note"] = note
        gross, ch, net = spread_money(pos)
        day = self.st["days"].setdefault(self.today.isoformat(), {"realised": 0.0})
        day["realised"] = round(float(day.get("realised") or 0) + net, 2)
        self.st["closed"].append(pos)
        self.st["position"] = None
        self.say(f"{TAG}: {pos['side']} spread CLOSED ({reason})\n"
                 f"Buy back {s['symbol']} @ {s['exit']:.2f} (sold {s['entry']:.2f}) · sell {h['symbol']} @ "
                 f"{h['exit']:.2f} (bought {h['entry']:.2f})\n"
                 f"Net P&L {inr(net)} (gross {inr(gross)}, charges {inr(ch)})", loud=not PAPER)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))
        if not PAPER:
            try:
                import live_ledger   # LIVE spreads also go to the 'Live P&L' tab (paper never does)
                live_ledger.record("MACD HA credit spread", f"NIFTY {pos['side']} spread {s['symbol']} / {h['symbol']}",
                                   pos["qty"], gross, ch, reason, ref=f"macd_ha-{pos.get('opened_at', '')}-{s['symbol']}")
            except Exception as e:
                log(f"live ledger: {e}")
        return True

    def sync_hand_close(self):
        """Live: did the user close the spread (or a leg) by hand in the AngelOne app? (hand_close.py, 10 Dec 2026)
        Both legs gone -> booked as closed at the user's fill. Short gone -> booked, and the bot sells its hedge (the
        8 Dec rule: a hedge whose short is closed is sold). Hedge gone -> booked, the short is kept and alerted.
        After a hand close the bot does not open the same side again until the opposite signal is confirmed.
        Returns True when the bot must place no order this run (a leg is gone but its price is not known yet)."""
        pos = self.st["position"]
        if PAPER or not pos or self.broker is None:
            return False
        try:
            import hand_close as hc
        except Exception as e:
            log(f"hand_close not available: {e}")
            return False
        legs = [{"key": n, "token": pos[n]["token"], "symbol": pos[n]["symbol"], "exch": FNO, "side": side,
                 "qty": pos["qty"], "product": PRODUCT, "opened_at": pos["opened_at"]}
                for n, side in (("short", "SELL"), ("hedge", "BUY")) if pos[n].get("exit") is None]
        found = hc.check("macd_ha", legs, hc.fetch_from(self.broker), now=self.now,
                         say=lambda t: self.say(f"{TAG}: {t}", loud=True))
        if any(f["action"] == "hold" for f in found):
            return True
        if not found:
            return False
        for f in found:
            leg = pos[f["key"]]
            px = f["px"] or self.quote(leg["token"]).get("ltp") or leg.get("last") or leg["entry"]
            leg.update(exit=round(px, 2), last=round(px, 2), hand_closed=True, exit_src=f["src"])
            f["px"] = round(px, 2)
            hc.note_event("macd_ha", leg["symbol"], pos["qty"], f["px"], f["src"], now=self.now)
            pos["note"] = "; ".join(x for x in (pos.get("note"), f"{leg['symbol']} closed by hand @ {f['px']:.2f} "
                                                f"({f['src']})") if x)
        s, h = pos["short"], pos["hedge"]
        self.say(f"{TAG}:\n" + "\n".join(hc.text(f) for f in found), loud=True)
        if s.get("exit") is not None:
            self.st["hand_block"] = pos["side"]
            why = hc.REASON if h.get("exit") is not None else hc.REASON + " (short); hedge sold by the bot"
            self.close_spread(why)
            self.say(f"{TAG}: no new {pos['side']} spread until the opposite signal is confirmed "
                     "(the bot does not re-open what you closed).")
        else:
            self.say(f"🚨 {TAG}: the hedge {h['symbol']} was closed by hand but the short {s['symbol']} is still "
                     "open at AngelOne (unhedged). The bot keeps managing the short (reverse / roll).", loud=True)
            self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))
        self.save()
        return False

    def watch_parked_live(self):
        """PAPER mode: a LIVE spread left open when the bot was switched to paper (it no longer trades it) is still
        watched, read-only. Each leg AngelOne shows gone, with a known exit price (trade book, 'Hand exits' tab,
        position book), is booked; when both are, the spread is CLOSED in MACD_HA_Trades and goes to Live P&L
        (17 Dec 2026). No order is ever placed for it."""
        if not PAPER or self.broker is None:
            return
        try:
            import hand_close as hc
        except Exception:
            return
        path = os.path.join(STATE_DIR, "macd_ha_state_live.json")
        st = _read_json(path)
        pos = (st or {}).get("position")
        if not pos or str(st.get("mode", "LIVE")).upper() != "LIVE":
            return
        legs = [{"key": n, "token": pos[n]["token"], "symbol": pos[n]["symbol"], "exch": FNO, "side": side,
                 "qty": pos["qty"], "product": PRODUCT, "opened_at": pos["opened_at"]}
                for n, side in (("short", "SELL"), ("hedge", "BUY")) if pos[n].get("exit") is None]
        say = lambda t: self.say(f"{TAG} (LIVE before the switch to paper): {t}", loud=True)
        found = hc.parked_found("macd_ha", hc.check("macd_ha", legs, hc.fetch_from(self.broker), now=self.now, say=say),
                                now=self.now, say=say)
        if not found:
            return
        for f in found:
            leg = pos[f["key"]]
            px = round(f["px"], 2)
            leg.update(exit=px, last=px, hand_closed=True, exit_src=f["src"])
            hc.note_event("macd_ha", leg["symbol"], pos["qty"], px, f["src"], now=self.now)
            pos["note"] = "; ".join(x for x in (pos.get("note"), f"{leg['symbol']} closed at AngelOne @ {px:.2f} "
                                                f"({f['src']})") if x)
            say(hc.text(f))
        if all(pos[n].get("exit") is not None for n in ("short", "hedge")):
            pos["closed_at"] = self.now.isoformat(timespec="seconds")
            pos["reason"] = hc.REASON + " (after the switch to paper)"
            gross, ch, net = spread_money(pos)
            d = st.setdefault("days", {}).setdefault(self.today.isoformat(), {"realised": 0.0})
            d["realised"] = round(float(d.get("realised") or 0) + net, 2)
            st.setdefault("closed", []).append(pos)
            st["position"] = None
            say(f"LIVE {pos['side']} spread booked CLOSED: net {inr(net)} (gross {inr(gross)}, charges {inr(ch)}).")
            try:
                import live_ledger
                live_ledger.record("MACD HA credit spread", f"NIFTY {pos['side']} spread {pos['short']['symbol']} / "
                                   f"{pos['hedge']['symbol']}", pos["qty"], gross, ch, pos["reason"],
                                   ref=f"macd_ha-{pos.get('opened_at', '')}-{pos['short']['symbol']}", when=self.now)
            except Exception as e:
                log(f"live ledger: {e}")
        save_json(path, st)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))

    def mark(self):
        pos = self.st["position"]
        if pos:
            px = self.broker.ltp(FNO, [pos["short"]["token"], pos["hedge"]["token"]])
            for leg in (pos["short"], pos["hedge"]):
                if px.get(str(leg["token"])):
                    leg["last"] = px[str(leg["token"])]
        gross, ch, net = spread_money(pos) if pos else (0.0, 0.0, 0.0)
        self.st["mark"] = {"time": self.now.isoformat(timespec="seconds"), "pnl": round(net, 2),
                           "gross": round(gross, 2), "ltp_short": pos["short"].get("last") if pos else None,
                           "ltp_hedge": pos["hedge"].get("last") if pos else None}

    # ---- one run
    def run(self):
        now, today = self.now, self.today
        self.retry_sheet()
        try:
            candles = self.candles_loader()
        except RuntimeError as e:      # incomplete candle history: no signal, so no new entry and no reversal
            log(str(e))
            key = f"candles {today}"
            if not self.st["notes"].get(key):
                self.st["notes"][key] = True
                self.say(f"⚠️ {TAG}: {e}. An open spread is held as it is; the bot tries again on its next run.",
                         loud=True)
            candles = []
        self.sig = compute_signal(candles, now)
        last = self.sig["last"]
        self.st["signal"] = {"text": signal_text(self.sig), "bull": self.sig["bull"], "bear": self.sig["bear"],
                             "bar": f"{last['t']:%Y-%m-%d %H:%M}" if last else None,
                             "macd": r2(last["macd"]) if last else None, "signal": r2(last["signal"]) if last else None,
                             "ha_close": r2(last["ha"]["c"]) if last else None,
                             "bull_ref": r2(last["bull_ref"]) if last else None,
                             "bear_ref": r2(last["bear_ref"]) if last else None}
        new_bar = bool(last) and self.st["signal"]["bar"] != self.st.get("last_bar")
        actions = []
        if not self.sig["ready"]:
            log("not enough 2h candles for MACD yet; nothing to do")
        pos = self.st["position"]
        in_window = at(today, ENTRY_FROM) <= now <= at(today, ENTRY_UNTIL)

        # 0. closed by hand in the AngelOne app? (live; in paper: a LIVE spread left from before the switch)
        self.watch_parked_live()
        hold = self.sync_hand_close()
        if hold:
            log("a leg is gone at AngelOne and its exit price is not known yet: no order this run")
            actions.append("waiting (hand close price)")
        pos = self.st["position"]
        want_now = "BULL" if self.sig["bull"] else "BEAR" if self.sig["bear"] else None
        if self.st.get("hand_block") and want_now and want_now != self.st["hand_block"]:
            log(f"{want_now} confirmed: the {self.st['hand_block']} block after the hand close is lifted")
            self.st.pop("hand_block", None)

        # 1. exits: confirmed opposite signal, then the monthly roll
        if pos and self.sig["ready"] and not hold:
            opposite = (pos["side"] == "BULL" and self.sig["bear"]) or (pos["side"] == "BEAR" and self.sig["bull"])
            if opposite:
                if self.close_spread("REVERSE: " + ("bear" if pos["side"] == "BULL" else "bull") + " confirmed"):
                    actions.append("reverse exit")
        pos = self.st["position"]
        if pos and not hold and now >= at(today, ROLL_TIME) and (dt.date.fromisoformat(pos["expiry"]) - today).days <= ROLL_DTE:
            if self.close_spread(f"ROLL: {(dt.date.fromisoformat(pos['expiry']) - today).days} days to expiry"):
                actions.append("roll exit")

        # 2. entry when flat and confirmed
        pos = self.st["position"]
        want = "BULL" if self.sig["bull"] else "BEAR" if self.sig["bear"] else None
        if not pos and want and self.st.get("hand_block") == want:
            if not self.st["notes"].get(f"hand block {today}"):
                self.st["notes"][f"hand block {today}"] = True
                log(f"{want} signal but the last {want} spread was closed by hand: waiting for the opposite signal")
            actions.append("entry skipped (closed by hand)")
        elif not pos and want and in_window and self.sig["ready"]:
            ev = self.events(today)
            if ev:
                key = f"event {today}"
                if not self.st["notes"].get(key):
                    self.st["notes"][key] = True
                    self.say(f"📅 {TAG}: {ev}. No new spread today ({want} signal waits); "
                             "an open spread would be held.")
                actions.append("entry skipped (event day)")
            elif self.open_spread(want, signal_text(self.sig)):
                actions.append(f"{want} entry")
        elif pos and self.events(today):
            key = f"event {today}"
            if not self.st["notes"].get(key):
                self.st["notes"][key] = True
                self.say(f"📅 {TAG}: {self.events(today)}. The open {pos['side']} spread is held; no new spread today.")

        # 3. mark, files, sheet
        self.mark()
        if new_bar:
            self.st["last_bar"] = self.st["signal"]["bar"]
            self.write(SIGNALS_TAB, SIGNAL_HEAD, signal_row(last, ", ".join(actions)))
        elif actions and last:
            self.write(SIGNALS_TAB, SIGNAL_HEAD, signal_row(last, ", ".join(actions)))
        if self.st["position"]:
            self.write(TRADES_TAB, TRADE_HEAD, trade_row(self.st["position"]))
        self.save()
        self.write(DAILY_TAB, DAILY_HEAD, self.daily_row())
        return actions

    def daily_row(self):
        st, pos, s = self.st, self.st["position"], self.st.get("signal") or {}
        mk = st.get("mark") or {}
        today = self.today.isoformat()
        real_today = float((st["days"].get(today) or {}).get("realised") or 0)
        real_total = realised_total(st)
        open_p = float(mk.get("pnl") or 0) if pos else 0.0
        posn = f"{pos['side']} {pos['opt']} {pos['short']['strike']:.0f}/{pos['hedge']['strike']:.0f}" if pos else "Flat"
        dte = (dt.date.fromisoformat(pos["expiry"]) - self.today).days if pos else None
        sig = "BULL" if s.get("bull") else "BEAR" if s.get("bear") else "none"
        vals = [today, MODE, posn, pos["expiry"] if pos else "", dte, sig, s.get("macd"), s.get("signal"),
                s.get("ha_close"), s.get("bull_ref"), s.get("bear_ref"), r2(self.spot), r2(open_p), r2(real_today),
                r2(real_total), r2(real_total + open_p), r2(pos.get("margin")) if pos else None, LOTS,
                s.get("text", ""), self.now.strftime("%Y-%m-%d %H:%M")]
        return ["" if v is None else v for v in vals]

    def save(self):
        save_json(STATE_FILE, self.st)
        self.export()

    def export(self):
        """state/macd_v2_<yyyymmdd>.json for the hourly P&L message: today's legs, realised and open P&L."""
        pos = self.st["position"]
        legs = []
        if pos:
            for leg, side in ((pos["short"], "SELL"), (pos["hedge"], "BUY")):
                legs.append({"symbol": leg["symbol"], "token": leg["token"], "qty": pos["qty"], "side": side,
                             "entry_price": leg["entry"], "ltp": leg.get("last"), "active": True})
        out = {"bot": "macd_v2", "name": "MACD HA credit spread", "date": self.today.isoformat(), "paper": PAPER,
               "mode": MODE, "exch": FNO, "product": PRODUCT, "legs": legs,
               "realized_pnl": round(float((self.st["days"].get(self.today.isoformat()) or {}).get("realised") or 0), 2),
               "unrealized_pnl": open_pnl(self.st), "updated": self.now.isoformat(timespec="seconds")}
        try:
            save_json(os.path.join(SHARED_STATE, f"macd_v2_{self.today:%Y%m%d}.json"), out)
        except Exception as e:
            log(f"export failed: {e}")


def run(now=None, broker=None, sheet="open"):
    now = now or now_ist()
    today = now.date()
    if not ENABLED:
        log("MHA_ENABLED=0: nothing to do")
        return []
    if not is_trading_day(today):
        log("not a trading day")
        return []
    if now < at(today, ENTRY_FROM) or now > at(today, LAST_RUN):
        log("outside 09:15-15:40: nothing to do")
        return []
    if broker is None:
        broker = make_broker()
        broker.login()
    reopen = sheet == "open"
    if reopen:
        sheet = open_sheet()
    bot = Bot(now, broker, sheet)
    if reopen:
        bot.sheetq.reopen = open_sheet       # the sheet could not be opened at start (Google busy): try again later
    try:
        return bot.run()
    except Exception as e:
        bot.save()
        tg(f"⚠️ {TAG}: run failed: {str(e)[:200]}. The next run (5 min) tries again.")
        raise


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "status":
        print(json.dumps(_read_json(STATE_FILE) or {}, indent=1))
        return 0
    if cmd == "signal":
        b = make_broker()
        b.login()
        now = now_ist()
        print(signal_text(compute_signal(load_candles(b, now.date(), now), now)))
        return 0
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
