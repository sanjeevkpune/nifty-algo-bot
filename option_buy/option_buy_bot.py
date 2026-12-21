#!/usr/bin/env python3
"""
Intraday NIFTY option BUYING, three strategies in one process, on AngelOne  --  PAPER by default (no orders);
a strategy is LIVE only when its OB_<ID>_PAPER_MODE=0, which the "Bot settings (paper/live, lots)" workflow sets
when LIVE is typed in its confirm box. The user chose these versions on 18 Dec 2026 (project memory
option-buying-4*.md) and to start them in PAPER ("paper first, live later").

The strategies (NIFTY spot candles, nearest weekly expiry, expiry day = the expiring contract; backtests on the
user's 1-minute NIFTY options data Jan 2020 - Oct 2026, ~65 units, Rs20/order + current charges, 0.5% slippage):

  ce3  "CE buy 3-min (version E)"  3-minute candles (1-minute OHLC from AngelOne).
       Entry on a candle CLOSE between 09:30 and 15:12 when ALL of: close > Supertrend(10,3), RSI(14) >= 75,
       close > yesterday's classic pivot R1, close >= Bollinger(20) mid + 2.0 SD, Williams %R(14) > -10.
       Buy the CE whose premium is nearest Rs250. One trade a day.
       Exit: SL 15% below the buy price; once the option is up 30%, the SL trails 30% below its highest price;
       no Supertrend exit; time exit. Backtest 2 lots: 256 trades, Rs4.50L, DD -66k (positive every year).
  pe3  "PE buy 3-min (V3)"  3-minute candles built from 1-minute CLOSES (as in the backtest).
       Entry on a candle close between 09:24 (the 09:21 candle is skipped) and 14:00 when ALL of:
       close < Supertrend(7,3), close <= Bollinger(20) mid - 2.5 SD, RSI(14) <= 25, ADX(14) >= 20,
       close < yesterday's pivot PP. Buy the PE nearest Rs200. Re-entry allowed after an exit.
       Exit: SL 30%; every +15% the SL moves up 15% (step trail); target +50%; a candle close above the
       Supertrend; time exit. Backtest 2 lots: 262 trades, Rs3.70L, DD -37k.
  ce5  "CE buy 5-min (best)"  5-minute candles built from 1-minute closes.
       Entry on a candle close between 09:20 and 15:10 when ALL of: close > Supertrend(10,3), RSI(14) > 70,
       close > yesterday's pivot R1, close >= Bollinger(20) mid + 2 SD; not on the expiry day or the calendar
       day before it. Buy the CE nearest Rs250. Re-entry allowed after an exit.
       Exit: SL 15%; once up 50% the SL moves to +25% (profit lock); no Supertrend exit; time exit.
       Backtest 2 lots: 410 trades, Rs4.68L, DD -42k (2026 slightly negative).

  Time exit: OB_EXIT_AT, default 15:15 (user, 19 Dec 2026: every intraday trade out by 3:15 pm). The backtests
  exited at 15:28 (AngelOne squares MIS off at 15:25). Last entries: CE 3-min candle closing 15:12, CE 5-min 15:10.
  Indicators run continuously over the last OB_HISTORY_DAYS calendar days of 1-minute candles (as the backtest
  did over the whole history). Pivots: yesterday's high / low / last close of the 1-minute candles.
  Days: every NSE trading day (the backtests did not skip event days). The strategy mix switch (mix12/) can stop
  new entries at any time; an open buy still gets its normal exit.

Orders: INTRADAY marketable LIMIT orders re-priced after each confirmed cancel (angelone_broker.trade). Before a
live buy the funds must cover the premium x 1.2. Exits are sized from the strategy's OWN quantity: AngelOne's net
INTRADAY quantity minus the other bots' live legs (angelone_broker.others_expected, which includes the two sibling
strategies of this process through their export files). A strike the Adaptive Strangle holds is not bought.
Paper fills: buy at the best ask, sell at the best bid (LTP when there is no depth). Prices are polled every
OB_POLL_SECS (5 s) only while a buy is open (one LTP call for all three strategies), so the account-wide
AngelOne quote meter stays low.

Process: cron 09:11 (setup_vm_extras.sh, tag # OPTION-BUY) plus a watchdog every 5 minutes 09:00-15:55
(flock /tmp/option_buy.lock); a restarted process rebuilds the candles from AngelOne and carries on from each
strategy's state file. A signal is acted on only if its candle closed at most OB_MAX_LATE_MIN (2) minutes ago.
The process ends at OB_STOP_AT (15:30). AngelOne login is the shared session (ao_session.py).

Output:
  * option_buy/state/ob_<id>_state.json   per strategy: open buy, closed trades, P&L by day (one file per mode).
  * state/ob_<id>_<yyyymmdd>.json          today's open legs + realised P&L (hourly P&L, dashboard, other bots).
  * Google Sheet GSHEET_ID_V2: OB_Trades (one row per trade, column Strategy), OB_Daily (one row per day and
    strategy). Live trades also go to the 'Live P&L' tab (live_ledger).
  * Telegram: signals and buys, exits, skips, problems (loud when live).

Usage:  python3 option_buy/option_buy_bot.py              run the day (what cron runs)
        python3 option_buy/option_buy_bot.py status       print the three state files
"""
import datetime as dt
import json
import math
import os
import signal
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)                                  # notify.py, ao_session.py, angelone_broker.py, mix12/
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


for _p in ("/etc/trade-config/config.env", os.path.join(HERE, "option_buy.env")):
    _load_env(_p)


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def flag(name, default):
    return env(name, default).lower() not in ("0", "false", "no")


ENABLED = flag("OB_ENABLED", "1")
EXIT_AT = env("OB_EXIT_AT", "15:15")
STOP_AT = env("OB_STOP_AT", "15:30")
DAY_START = "09:15"
HISTORY_DAYS = int(env("OB_HISTORY_DAYS", "7"))
MAX_LATE_MIN = int(env("OB_MAX_LATE_MIN", "2"))
CANDLE_WAIT_SECS = int(env("OB_CANDLE_WAIT_SECS", "40"))
# getCandleData is shared by every bot on the account (~3 a second in all). 21 Dec 2026 it was refused six times
# 09:16-09:27. Today's candles are asked for at most every OB_CANDLE_EVERY_SECS while the last minute is missing;
# after a refusal the bot waits OB_CANDLE_BACKOFF_SECS (10, 20, then 30 s) and fills the minute from the spot LTP.
CANDLE_EVERY = float(env("OB_CANDLE_EVERY_SECS", "8"))
CANDLE_BACKOFF = [float(x) for x in env("OB_CANDLE_BACKOFF_SECS", "10,20,30").split(",") if x.strip()]
POLL = float(env("OB_POLL_SECS", "5"))
SCAN_PTS = int(env("OB_SCAN_POINTS", "1200"))            # strikes within this many points of spot are priced
STRIKE_STEP = 50
FUNDS_BUFFER = float(env("OB_FUNDS_BUFFER", "1.2"))
DAILY_EVERY = int(env("OB_DAILY_ROW_MIN", "15"))

STATE_DIR = env("OB_STATE_DIR", os.path.join(HERE, "state"))
SHARED_STATE = env("OB_SHARED_STATE_DIR", os.path.join(REPO, "state"))
SHEET_ID = env("OB_GSHEET_ID", env("GSHEET_ID_V2"))
SA_FILE = env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
if not os.path.isabs(SA_FILE):
    SA_FILE = os.path.join(REPO, SA_FILE)

SPOT_EXCH, SPOT_TOKEN, FNO = "NSE", "99926000", "NFO"
PRODUCT = "INTRADAY"

BROKERAGE = float(env("OB_BROKERAGE_PER_ORDER", "20"))
STT_SELL = float(env("OB_STT_SELL_PCT", env("STT_SELL_PCT", "0.0015")))
EXCH_PCT = float(env("OB_EXCHANGE_PCT", "0.0003503"))
SEBI_PCT, STAMP_BUY, GST = 0.000001, 0.00003, 0.18

# ------------------------------------------------------------------ the three strategies
# side: "CE" buys calls on an up-signal, "PE" puts on a down-signal. Times are candle CLOSE times (inclusive).
STRATS = {
    "ce3": dict(name="CE buy 3-min (version E)", short="CE 3-min", emoji="📈", opt="CE", tf=3, src="ohlc",
                st=(10, 3.0), rsi=(">=", 75), pivot="R1", bb=(20, 2.0), wr=-10, adx=None,
                first="09:30", last="15:12", max_trades=1, premium=250, skip_dte_cal=0,
                sl=15, trail_high=(30, 30), trail_step=None, lock=None, target=None, st_exit=False),
    "pe3": dict(name="PE buy 3-min (V3)", short="PE 3-min", emoji="📉", opt="PE", tf=3, src="close",
                st=(7, 3.0), rsi=("<=", 25), pivot="PP", bb=(20, 2.5), wr=None, adx=(">=", 20),
                first="09:24", last="14:00", max_trades=99, premium=200, skip_dte_cal=0,
                sl=30, trail_high=None, trail_step=15, lock=None, target=50, st_exit=True),
    "ce5": dict(name="CE buy 5-min (best)", short="CE 5-min", emoji="⚡", opt="CE", tf=5, src="close",
                st=(10, 3.0), rsi=(">", 70), pivot="R1", bb=(20, 2.0), wr=None, adx=None,
                first="09:20", last="15:10", max_trades=99, premium=250, skip_dte_cal=2,
                sl=15, trail_high=None, trail_step=None, lock=(50, 25), target=None, st_exit=False),
}
for _sid, _s in STRATS.items():
    _k = f"OB_{_sid.upper()}"
    _s["enabled"] = flag(f"{_k}_ENABLED", "1")
    _s["paper"] = flag(f"{_k}_PAPER_MODE", "1")
    _s["lots"] = int(env(f"{_k}_LOTS", "2"))
    _s["mode"] = "PAPER" if _s["paper"] else "LIVE"
    _s["tag"] = f"{_s['emoji']} {_s['short']} buy {_s['mode']}"
    _s["me"] = f"ob_{_sid}"


def now_ist():
    return dt.datetime.now(IST)


def log(*a):
    print(f"[{now_ist():%Y-%m-%d %H:%M:%S}]", *a, flush=True)


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def mins(hhmm):
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def hm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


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


def mix_paused(me):
    try:
        from mix12 import mix12
        return mix12.paused(me)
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


# ------------------------------------------------------------------ candles + indicators (pure, tested)
def build_candles(bars, tf, src):
    """bars: [{t, o, h, l, c}] 1-minute candles (start time), any days, sorted or not. Returns tf-minute candles
    [{d, close_min, o, h, l, c}] slotted from 09:15, sorted. src 'close': each minute's open = the previous minute's
    close of the same day, high / low = max / min(open, close) (the backtests' spot data had closes only)."""
    by_day = {}
    for b in bars:
        m = b["t"].hour * 60 + b["t"].minute
        if mins(DAY_START) <= m <= mins("15:29"):
            by_day.setdefault(b["t"].date(), {})[m] = b
    out = []
    for d in sorted(by_day):
        ms = sorted(by_day[d])
        prev_c = None
        slots = {}
        for m in ms:
            b = by_day[d][m]
            if src == "close":
                o = prev_c if prev_c is not None else b["c"]
                h, l = max(o, b["c"]), min(o, b["c"])
            else:
                o, h, l = b["o"], b["h"], b["l"]
            prev_c = b["c"]
            s = (m - mins(DAY_START)) // tf
            x = slots.get(s)
            if x is None:
                slots[s] = {"d": d, "close_min": mins(DAY_START) + (s + 1) * tf, "o": o, "h": h, "l": l, "c": b["c"],
                            "last_m": m}
            else:
                x.update(h=max(x["h"], h), l=min(x["l"], l), c=b["c"], last_m=m)
        out += [slots[s] for s in sorted(slots)]
    return out


def day_pivots(bars, src):
    """{date: (PP, R1, S1)} from that date's PREVIOUS trading day in `bars` (1-minute candles)."""
    days = {}
    for b in sorted(bars, key=lambda x: x["t"]):
        m = b["t"].hour * 60 + b["t"].minute
        if not mins(DAY_START) <= m <= mins("15:29"):
            continue
        hi, lo = (b["c"], b["c"]) if src == "close" else (b["h"], b["l"])
        x = days.setdefault(b["t"].date(), {"h": hi, "l": lo, "c": b["c"]})
        x.update(h=max(x["h"], hi), l=min(x["l"], lo), c=b["c"])
    out, prev = {}, None
    for d in sorted(days):
        if prev:
            pp = (prev["h"] + prev["l"] + prev["c"]) / 3
            out[d] = (pp, 2 * pp - prev["l"], 2 * pp - prev["h"])
        prev = days[d]
    return out


def rma(x, n):
    """Wilder's moving average; None until n values were seen (Nones skipped), first value = their mean."""
    out, acc, cnt, s = [None] * len(x), None, 0, 0.0
    for i, v in enumerate(x):
        if v is None:
            continue
        if acc is None:
            s += v
            cnt += 1
            if cnt == n:
                acc = s / n
                out[i] = acc
        else:
            acc = (v + (n - 1) * acc) / n
            out[i] = acc
    return out


def true_range(h, l, c):
    out = []
    for i in range(len(c)):
        if i == 0:
            out.append(h[0] - l[0])
        else:
            out.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    return out


def supertrend(h, l, c, n, mult):
    """TradingView ta.supertrend (ATR = RMA). Returns (line, direction 1 up / -1 down), None before ATR exists."""
    atr = rma(true_range(h, l, c), n)
    k = len(c)
    st, dirn = [None] * k, [0] * k
    fu = fd = None
    for i in range(k):
        if atr[i] is None:
            continue
        hl2 = (h[i] + l[i]) / 2
        up, dn = hl2 - mult * atr[i], hl2 + mult * atr[i]
        if fu is None:
            fu, fd, dirn[i], st[i] = up, dn, 1, up
            continue
        nfu = up if (up > fu or c[i - 1] < fu) else fu
        nfd = dn if (dn < fd or c[i - 1] > fd) else fd
        if st[i - 1] == fd:
            dirn[i] = 1 if c[i] > nfd else -1
        else:
            dirn[i] = -1 if c[i] < nfu else 1
        fu, fd = nfu, nfd
        st[i] = fu if dirn[i] == 1 else fd
    return st, dirn


def rsi(c, n=14):
    up, dn = [None], [None]
    for i in range(1, len(c)):
        ch = c[i] - c[i - 1]
        up.append(max(ch, 0.0))
        dn.append(max(-ch, 0.0))
    au, ad = rma(up, n), rma(dn, n)
    out = []
    for a, b in zip(au, ad):
        if a is None or b is None:
            out.append(None)
        else:
            out.append(100.0 if b == 0 else 100 - 100 / (1 + a / b))
    return out


def bollinger(c, n=20):
    """(mid, sd) lists: SMA and population standard deviation."""
    mid, sd = [None] * len(c), [None] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1:i + 1]
        m = sum(w) / n
        mid[i] = m
        sd[i] = math.sqrt(sum((x - m) ** 2 for x in w) / n)
    return mid, sd


def williams_r(h, l, c, n=14):
    out = [None] * len(c)
    for i in range(n - 1, len(c)):
        hh, ll = max(h[i - n + 1:i + 1]), min(l[i - n + 1:i + 1])
        out[i] = -100 * (hh - c[i]) / (hh - ll) if hh - ll > 0 else -50
    return out


def adx(h, l, c, n=14):
    k = len(c)
    pdm, mdm, tr = [None], [None], [None]
    for i in range(1, k):
        u, d = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(u if (u > d and u > 0) else 0.0)
        mdm.append(d if (d > u and d > 0) else 0.0)
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    a, p, m = rma(tr, n), rma(pdm, n), rma(mdm, n)
    dx = []
    for x, y, z in zip(a, p, m):
        if x is None or y is None or z is None or x == 0:
            dx.append(None)
            continue
        pdi, mdi = 100 * y / x, 100 * z / x
        dx.append(None if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi))
    return rma(dx, n)


def _cmp(v, op, lvl):
    if v is None:
        return False
    return {">=": v >= lvl, "<=": v <= lvl, ">": v > lvl, "<": v < lvl}[op]


def evaluate(s, candles, pivots):
    """Indicators of strategy s on its candles. Returns one dict per candle: {d, close_min, c, entry (bool),
    st_exit (bool: close beyond the Supertrend against the trade), detail}."""
    o = [x["o"] for x in candles]
    h = [x["h"] for x in candles]
    l = [x["l"] for x in candles]
    c = [x["c"] for x in candles]
    del o
    st, _ = supertrend(h, l, c, *s["st"])
    rs = rsi(c, 14)
    mid, sd = bollinger(c, s["bb"][0])
    wr = williams_r(h, l, c, 14) if s.get("wr") is not None else [None] * len(c)
    ax = adx(h, l, c, 14) if s.get("adx") else [None] * len(c)
    long = s["opt"] == "CE"
    out = []
    for i, x in enumerate(candles):
        pv = pivots.get(x["d"])
        ok = st[i] is not None and mid[i] is not None and pv is not None and rs[i] is not None
        e = False
        if ok:
            lvl = {"PP": pv[0], "R1": pv[1], "S1": pv[2]}[s["pivot"]]
            band = mid[i] + s["bb"][1] * sd[i] if long else mid[i] - s["bb"][1] * sd[i]
            e = (c[i] > st[i] if long else c[i] < st[i]) and _cmp(rs[i], *s["rsi"]) \
                and (c[i] > lvl if long else c[i] < lvl) and (c[i] >= band if long else c[i] <= band)
            if e and s.get("wr") is not None:
                e = wr[i] is not None and wr[i] > s["wr"]
            if e and s.get("adx"):
                e = _cmp(ax[i], *s["adx"])
        stx = st[i] is not None and (c[i] < st[i] if long else c[i] > st[i])
        out.append({"d": x["d"], "close_min": x["close_min"], "c": c[i], "entry": bool(e), "st_exit": bool(stx),
                    "detail": (f"close {c[i]:,.1f}, ST {st[i]:,.1f}, RSI {rs[i]:.1f}, BB mid {mid[i]:,.1f}"
                               + (f", W%R {wr[i]:.0f}" if s.get("wr") is not None and wr[i] is not None else "")
                               + (f", ADX {ax[i]:.1f}" if s.get("adx") and ax[i] is not None else "")) if ok else ""})
    return out


def exit_level(s, entry, peak):
    """The stop level for the buy now: SL, raised by the trail / step trail / profit lock rules."""
    sl = entry * (1 - s["sl"] / 100.0)
    if s.get("trail_high") and peak >= entry * (1 + s["trail_high"][0] / 100.0):
        sl = max(sl, peak * (1 - s["trail_high"][1] / 100.0))
    if s.get("trail_step"):
        step = s["trail_step"] / 100.0
        k = math.floor(max(peak / entry - 1, 0) / step + 1e-9)
        if k >= 1:
            sl = max(sl, entry * (1 - s["sl"] / 100.0 + k * step))
    if s.get("lock") and peak >= entry * (1 + s["lock"][0] / 100.0):
        sl = max(sl, entry * (1 + s["lock"][1] / 100.0))
    return sl


def exit_reason(s, tr, ltp):
    """'SL' / 'TRAIL SL' / 'TARGET' or None for the open buy tr at price ltp (updates tr['peak'] and tr['sl'])."""
    tr["peak"] = max(float(tr.get("peak") or tr["entry"]), ltp)
    tr["sl"] = round(exit_level(s, tr["entry"], tr["peak"]), 2)
    if s.get("target") and ltp >= tr["entry"] * (1 + s["target"] / 100.0):
        return f"TARGET +{s['target']}%"
    if ltp <= tr["sl"]:
        base = round(tr["entry"] * (1 - s["sl"] / 100.0), 2)
        if tr["sl"] <= base + 0.01:
            return f"SL {s['sl']}%"
        return f"TRAIL SL {tr['sl']:.2f}" if tr["sl"] < tr["entry"] else f"PROFIT SL {tr['sl']:.2f} (peak {tr['peak']:.2f})"
    return None


def nearest_premium(prices, target):
    """{strike: ltp} -> (strike, ltp) nearest the target premium (tie -> lower strike)."""
    best = None
    for k, p in prices.items():
        if not p or p <= 0:
            continue
        key = (round(abs(p - target), 4), k)
        if best is None or key < best[0]:
            best = (key, k, p)
    return (best[1], best[2]) if best else None


# ------------------------------------------------------------------ money
def order_charges(side, qty, px):
    value = qty * px
    fee, sebi = value * EXCH_PCT, value * SEBI_PCT
    out = BROKERAGE + fee + sebi + GST * (BROKERAGE + fee + sebi)
    return out + (value * STT_SELL if side == "SELL" else value * STAMP_BUY)


def money(tr):
    """(gross, charges, net): closed at its exit price, open at its last price (charges incl. the sell)."""
    px = tr["exit"] if tr.get("exit") is not None else (tr.get("last") or tr["entry"])
    q = int(tr["qty"])
    gross = (px - tr["entry"]) * q
    ch = order_charges("BUY", q, tr["entry"]) + order_charges("SELL", q, px)
    return gross, ch, gross - ch


# ------------------------------------------------------------------ AngelOne
def make_broker():
    import angelone_broker as ab

    class ObBroker(ab.AngelBroker):
        PRODUCT = PRODUCT

        def login(self):
            import ao_session
            if ao_session.SHARED:
                self.smart = ao_session.connect("option_buy", log=self.log, timeout=15)
                return
            super().login()

    return ObBroker(log=log, alert=lambda m: tg(f"🛒 Option buyers: {m}", loud=True))


def others_net(today, me):
    try:
        import angelone_broker as ab
        return ab.others_expected(today, FNO, me, SHARED_STATE, root=REPO)
    except Exception:
        return {}


def adaptive_tokens(today, me):
    try:
        import angelone_broker as ab
        return set(ab.others_symbols(today, me, SHARED_STATE))
    except Exception:
        return set()


# ------------------------------------------------------------------ Google Sheet
TRADE_HEAD = ["Trade id", "Strategy", "Mode", "Date", "Signal candle", "Entry time", "Spot", "Symbol", "Strike",
              "Expiry", "Lots", "Qty", "Buy price", "SL now", "Peak", "Status", "Exit time", "Exit price",
              "Exit reason", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Last price", "Signal detail", "Note"]
DAILY_HEAD = ["Day id", "Date", "Strategy", "Mode", "Signals", "Trades", "Realised today ₹", "Open P&L ₹",
              "Realised total ₹", "Total P&L ₹", "Lots", "Note", "Updated (IST)"]
TRADES_TAB, DAILY_TAB = "OB_Trades", "OB_Daily"


def _clean(vals):
    return ["" if v is None else v for v in vals]


def trade_row(sid, tr):
    gross, ch, net = money(tr)
    t = lambda x: (x or "")[11:19]  # noqa: E731
    return _clean([tr["id"], STRATS[sid]["name"], tr.get("mode"), tr["date"], hm(tr["signal_min"]),
                   t(tr.get("opened_at")), r2(tr.get("spot")), tr["symbol"], tr.get("strike"), tr.get("expiry"),
                   tr.get("lots"), tr["qty"], r2(tr["entry"]), r2(tr.get("sl")), r2(tr.get("peak")),
                   tr.get("status", "OPEN"), t(tr.get("closed_at")), r2(tr.get("exit")), tr.get("reason", ""),
                   r2(gross), r2(ch), r2(net), r2(tr.get("last")), tr.get("detail", ""), tr.get("note", "")])


class Sheet:
    def __init__(self):
        try:
            import gsheet_client
            gc = gsheet_client.service_account(SA_FILE)
        except ImportError:
            import gspread
            gc = gspread.service_account(filename=SA_FILE)
        self.sh = gc.open_by_key(SHEET_ID)
        self.ws, self.ids = {}, {}

    def _ws(self, title, head):
        if title not in self.ws:
            try:
                ws = self.sh.worksheet(title)
            except Exception:
                ws = self.sh.add_worksheet(title=title, rows=1000, cols=len(head) + 2)
            if ws.row_values(1) != head:
                ws.update(range_name="A1", values=[head], value_input_option="RAW")
                try:
                    ws.freeze(rows=1)
                except Exception:
                    pass
            self.ws[title] = ws
            self.ids[title] = ws.col_values(1)
        return self.ws[title]

    def upsert(self, title, head, row):
        ws = self._ws(title, head)
        ids = self.ids[title]
        if row[0] in ids:
            ws.update(range_name=f"A{ids.index(row[0]) + 1}", values=[row], value_input_option="RAW")
        else:
            ws.append_row(row, value_input_option="RAW", table_range="A1")
            ids.append(row[0])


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


def state_file(sid):
    return os.path.join(STATE_DIR, f"ob_{sid}_state.json")


def new_state(sid):
    return {"mode": STRATS[sid]["mode"], "trade": None, "closed": [], "days": {}, "notes": {}}


def load_state(sid):
    """The state of the strategy's CURRENT mode (a paper <-> live switch parks the other mode's file)."""
    s = STRATS[sid]
    path = state_file(sid)
    st = _read_json(path)
    if st and st.get("mode", s["mode"]) != s["mode"]:
        old = st.get("mode")
        save_json(os.path.join(STATE_DIR, f"ob_{sid}_state_{old.lower()}.json"), st)
        if old == "LIVE" and st.get("trade"):
            tg(f"🚨 {s['tag']}: the strategy is now PAPER but a LIVE buy {st['trade']['symbol']} is still open at "
               "AngelOne. The bot no longer manages it: sell it by hand (AngelOne squares off MIS at 15:25).", loud=True)
        st = _read_json(os.path.join(STATE_DIR, f"ob_{sid}_state_{s['mode'].lower()}.json"))
        log(f"{sid}: mode changed {old} -> {s['mode']}")
    if not st:
        st = new_state(sid)
    for k, v in new_state(sid).items():
        st.setdefault(k, v)
    st["mode"] = s["mode"]
    return st


# ------------------------------------------------------------------ the bot
class Bot:
    def __init__(self, broker, sheet, master_loader=None, strategies=None):
        self.broker = broker
        self.sheet = sheet
        self.sheetq = sheet_sync.SheetQueue(os.path.join(STATE_DIR, "sheet_pending.json"), get=lambda: self.sheet,
                                            set_sheet=lambda sh: setattr(self, "sheet", sh), log=log)
        self.sids = [k for k in (strategies or STRATS) if STRATS[k]["enabled"]]
        self.st = {k: load_state(k) for k in self.sids}
        self.master_loader = master_loader
        self.options = None
        self.bars = {}               # (date, minute) -> 1-minute candle {t,o,h,l,c}
        self.ltp_minutes = set()
        self.history_loaded = None
        self.next_fetch = None       # no candle call before this time (spacing / backoff after a refusal)
        self.fetch_fails = 0         # refused / empty candle calls in a row
        self.today = None
        self.last_daily = None
        self.stopping = False
        self._hc_checked = {}
        self.history_note = False

    # ---- data
    def master(self, today):
        if self.options is None:
            if self.master_loader:
                m = self.master_loader(today)
            else:
                import angelone_broker as ab
                m = ab.load_index_master(today, SHARED_STATE, log=log)
            self.options = [r for r in m.get("options", []) if r.get("name") == "NIFTY" and r.get("exch") == FNO]
        return self.options

    def expiry(self, today):
        exps = sorted({r["expiry"] for r in self.master(today) if r["expiry"] >= today.isoformat()})
        return dt.date.fromisoformat(exps[0]) if exps else None

    def quote(self, token):
        q = self.broker.full(FNO, token) or {}
        if not q.get("ltp"):
            q["ltp"] = (self.broker.ltp(FNO, [token]) or {}).get(str(token), 0.0)
        return q

    def fill(self, token, side):
        q = self.quote(token)
        px = q.get("ask") if side == "BUY" else q.get("bid")
        return round(px if px and px > 0 else q.get("ltp") or 0.0, 2) or None

    def spot(self):
        return (self.broker.ltp(SPOT_EXCH, [SPOT_TOKEN]) or {}).get(SPOT_TOKEN)

    def say(self, text, loud=None):
        log(text.replace("\n", " | "))
        tg(text, loud=loud)

    def write(self, tab, head, row):
        if self.sheet or self.sheetq.reopen:
            self.sheetq.write(tab, head, row)

    def day(self, sid, today):
        return self.st[sid]["days"].setdefault(today.isoformat(), {"realised": 0.0, "signals": 0, "trades": 0,
                                                                   "note": ""})

    def _fetch(self, now, start, today):
        """One getCandleData for all three strategies (they share the 1-minute NIFTY candles). Spaced and backed
        off: returns None without a call while waiting. A refused / empty answer is counted on today's rows."""
        if self.next_fetch and now < self.next_fetch:
            return None
        cs = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_MINUTE", start, now) or []
        if cs:
            self.fetch_fails = 0
            self.next_fetch = now + dt.timedelta(seconds=CANDLE_EVERY)
            return cs
        self.fetch_fails += 1
        wait = CANDLE_BACKOFF[min(self.fetch_fails, len(CANDLE_BACKOFF)) - 1] if CANDLE_BACKOFF else CANDLE_EVERY
        self.next_fetch = now + dt.timedelta(seconds=wait)
        if now >= at(today, DAY_START):
            for sid in self.sids:
                d = self.day(sid, today)
                d["candle_fails"] = int(d.get("candle_fails") or 0) + 1
        log(f"candles not received ({self.fetch_fails} in a row): next try in {wait:g}s; "
            "missing minutes are filled from the spot LTP meanwhile")
        return None

    def update_bars(self, now):
        """History once (OB_HISTORY_DAYS of 1-minute candles, which also brings today's), then today's candles up
        to the last finished minute; a minute whose candle is still missing CANDLE_WAIT_SECS after it ended (or
        while candle calls are refused) is taken from the spot LTP, and replaced once a candle call works again."""
        today = now.date()
        last_done = now.hour * 60 + now.minute - 1
        if self.history_loaded != today:
            start = at(today - dt.timedelta(days=HISTORY_DAYS), DAY_START)
            cs = self._fetch(now, start, today)
            if cs:
                self.history_loaded = today
                if self.history_note:
                    log("candle history loaded: entries allowed again")
                    self.history_note = False
        elif last_done < mins(DAY_START) or (today, last_done) in self.bars and last_done not in self.ltp_minutes:
            return
        else:
            cs = self._fetch(now, at(today, DAY_START), today)
        for c in cs or []:
            m = c["t"].hour * 60 + c["t"].minute
            if c["t"].date() != today:
                self.bars[(c["t"].date(), m)] = c
            elif m <= last_done:
                self.bars[(today, m)] = c
                self.ltp_minutes.discard(m)
        if last_done < mins(DAY_START):
            return
        if (today, last_done) not in self.bars and now.second >= CANDLE_WAIT_SECS:
            px = self.spot()
            if px:
                t = at(today, hm(last_done))
                self.bars[(today, last_done)] = {"t": t, "o": px, "h": px, "l": px, "c": px}
                self.ltp_minutes.add(last_done)
                log(f"candle {hm(last_done)} late: close taken from the LTP {px}")

    def signals(self, sid, today):
        """Evaluated candles of strategy sid for TODAY (complete candles only). Cached until a new 1-minute candle."""
        key = (len(self.bars), max(self.bars) if self.bars else None, self.bars[max(self.bars)]["c"] if self.bars else None)
        cache = getattr(self, "_sig_cache", {})
        if cache.get(sid, (None,))[0] == key:
            return cache[sid][1]
        s = STRATS[sid]
        bars = list(self.bars.values())
        cand = build_candles(bars, s["tf"], s["src"])
        piv = day_pivots(bars, s["src"])
        ev = evaluate(s, cand, piv)
        done = {m for (d, m) in self.bars if d == today}
        out = []
        for x, c in zip(ev, cand):
            if x["d"] != today:
                continue
            need = range(c["close_min"] - s["tf"], c["close_min"])
            if all(m in done for m in need):
                out.append(x)
        cache[sid] = (key, out)
        self._sig_cache = cache
        return out

    # ---- entry
    def pick(self, sid, now, spot, expiry):
        s = STRATS[sid]
        exp = expiry.isoformat()
        busy = adaptive_tokens(now.date(), s["me"]) if not s["paper"] else set()
        cand = [r for r in self.master(now.date()) if r["expiry"] == exp and r["opt"] == s["opt"]
                and abs(r["strike"] - spot) <= SCAN_PTS and str(r["token"]) not in busy]
        px = self.broker.ltp(FNO, [r["token"] for r in cand]) or {}
        got = nearest_premium({r["strike"]: px.get(str(r["token"])) for r in cand}, s["premium"])
        if not got:
            return None, None
        return next(r for r in cand if r["strike"] == got[0]), got[1]

    def open_buy(self, sid, now, sig):
        s = STRATS[sid]
        today = now.date()
        d = self.day(sid, today)
        exp = self.expiry(today)
        if not exp:
            d["note"] = "no NIFTY expiry in the scrip master"
            return False
        if s["skip_dte_cal"] and (exp - today).days < s["skip_dte_cal"]:
            d["note"] = f"signal {hm(sig['close_min'])} skipped: expiry day or the day before (rule)"
            log(f"{sid}: {d['note']}")
            return False
        spot = self.spot() or sig["c"]
        row, ref = self.pick(sid, now, spot, exp)
        if not row:
            self.say(f"⚠️ {s['tag']}: signal at {hm(sig['close_min'])} but no {s['opt']} priced near "
                     f"₹{s['premium']}: no trade.", loud=not s["paper"])
            return False
        qty = s["lots"] * int(row.get("lot") or 65)
        note = ""
        if s["paper"]:
            px, got = self.fill(row["token"], "BUY") or ref, qty
        else:
            try:
                funds = self.broker.funds()
            except Exception:
                funds = None
            if funds is not None and funds < qty * ref * FUNDS_BUFFER:
                self.say(f"⚠️ {s['tag']}: {row['symbol']} NOT bought: funds {inr(funds)} < cost "
                         f"{inr(qty * ref)} x {FUNDS_BUFFER}.", loud=True)
                d["note"] = f"funds {funds:,.0f} short"
                return False
            px, got, prob = self.broker.trade(FNO, row["symbol"], row["token"], "BUY", qty)
            if got < qty:
                note = f"bought {got}/{qty} ({prob})"
                if not got:
                    self.say(f"❌ {s['tag']}: buy {row['symbol']} failed ({prob}).", loud=True)
                    return False
                self.say(f"⚠️ {s['tag']}: {note}; keeping what filled.", loud=True)
        px = round(float(px), 2)
        tr = {"id": f"{sid.upper()}-{now:%Y%m%d-%H%M}", "mode": s["mode"], "date": today.isoformat(),
              "signal_min": sig["close_min"], "opened_at": now.isoformat(timespec="seconds"), "spot": r2(spot),
              "symbol": row["symbol"], "token": str(row["token"]), "strike": row["strike"], "expiry": exp,
              "lots": s["lots"], "qty": int(got), "entry": px, "last": px, "peak": px,
              "sl": round(exit_level(s, px, px), 2), "status": "OPEN", "detail": sig.get("detail", ""), "note": note}
        self.st[sid]["trade"] = tr
        d["trades"] = int(d.get("trades") or 0) + 1
        self.save(sid, now)
        rules = [f"SL {s['sl']}% ({tr['sl']:.2f})"]
        if s.get("trail_high"):
            rules.append(f"trail {s['trail_high'][1]}% below the high once +{s['trail_high'][0]}%")
        if s.get("trail_step"):
            rules.append(f"SL up {s['trail_step']}% per +{s['trail_step']}%")
        if s.get("lock"):
            rules.append(f"SL to +{s['lock'][1]}% once +{s['lock'][0]}%")
        if s.get("target"):
            rules.append(f"target +{s['target']}%")
        if s.get("st_exit"):
            rules.append("exit on a candle close beyond the Supertrend")
        rules.append(f"time exit {EXIT_AT}")
        self.say(f"{s['tag']}: BOUGHT {row['symbol']} @ {px:.2f} ({s['lots']} lot = {tr['qty']})\n"
                 f"Signal: {s['tf']}-min candle closed {hm(sig['close_min'])} ({sig.get('detail', '')})\n"
                 f"Spot {spot:,.1f} · cost {inr(px * tr['qty'])}\n" + " · ".join(rules), loud=not s["paper"])
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(sid, tr))
        return True

    # ---- exit
    def own_qty(self, sid, tr, held, oth):
        own = int(tr["qty"]) - int(tr.get("qty_closed") or 0)
        if held is None:
            return own
        mine = held.get(tr["token"], 0) - oth.get(tr["token"], 0)
        return max(0, min(own, mine))

    def close_buy(self, sid, now, reason, ltp=None):
        s = STRATS[sid]
        tr = self.st[sid]["trade"]
        tr.setdefault("reason", reason)
        tr["status"] = "CLOSING"
        if s["paper"]:
            px = self.fill(tr["token"], "SELL") or ltp or tr.get("last") or tr["entry"]
        else:
            held = self.broker.positions(FNO)
            own = self.own_qty(sid, tr, held, others_net(now.date(), s["me"]))
            if own <= 0:
                px = ltp or self.quote(tr["token"]).get("ltp") or tr.get("last") or tr["entry"]
                tr["note"] = "; ".join(x for x in (tr.get("note"), f"not open at AngelOne at exit (booked at {px})") if x)
            else:
                got_px, got, prob = self.broker.trade(FNO, tr["symbol"], tr["token"], "SELL", own)
                if got:
                    tr["exit_sum"] = float(tr.get("exit_sum") or 0) + got_px * got
                    tr["qty_closed"] = int(tr.get("qty_closed") or 0) + got
                if got < own:
                    self.save(sid, now)
                    self.say(f"🚨 {s['tag']}: sell {tr['symbol']} filled {got}/{own} ({prob}). Trying again. "
                             "CHECK ANGELONE.", loud=True)
                    return False
                px = tr["exit_sum"] / max(1, int(tr["qty_closed"]))
        self.booked(sid, now, round(float(px), 2))
        return True

    def booked(self, sid, now, px):
        s = STRATS[sid]
        tr = self.st[sid]["trade"]
        tr.update(exit=px, last=px, status="CLOSED", closed_at=now.isoformat(timespec="seconds"))
        gross, ch, net = money(tr)
        d = self.day(sid, now.date())
        d["realised"] = round(float(d.get("realised") or 0) + net, 2)
        self.st[sid]["closed"].append(tr)
        self.st[sid]["trade"] = None
        self.save(sid, now)
        self.say(f"{s['tag']}: SOLD {tr['symbol']} @ {px:.2f} ({tr['reason']})\nBought {tr['entry']:.2f} at "
                 f"{tr['opened_at'][11:16]} · net {inr(net)} (gross {inr(gross)}, charges {inr(ch)})",
                 loud=not s["paper"])
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(sid, tr))
        if not s["paper"]:
            try:
                import live_ledger   # LIVE trades also go to the 'Live P&L' tab (paper never does)
                live_ledger.record(s["name"], f"NIFTY {s['opt']} buy {tr['symbol']}", tr["qty"], gross, ch,
                                   tr["reason"], ref=f"{s['me']}-{tr['id']}")
            except Exception as e:
                log(f"live ledger: {e}")

    def sync_hand_close(self, sid, now):
        """Live: a buy the user sold by hand in the AngelOne app (hand_close.py) is booked at the user's fill."""
        s = STRATS[sid]
        tr = self.st[sid]["trade"]
        if s["paper"] or not tr or self.broker is None:
            return False
        try:
            import hand_close as hc
        except Exception:
            return False
        if not hc.due(self._hc_checked.get(sid, 0.0)):
            return False
        self._hc_checked[sid] = time.time()
        legs = [{"key": "buy", "token": tr["token"], "symbol": tr["symbol"], "exch": FNO, "side": "BUY",
                 "qty": int(tr["qty"]) - int(tr.get("qty_closed") or 0), "product": PRODUCT,
                 "opened_at": tr.get("opened_at")}]
        found = [f for f in hc.check(s["me"], legs, hc.fetch_from(self.broker), now=now,
                                     say=lambda t: self.say(f"{s['tag']}: {t}", loud=True)) if f["action"] == "closed"]
        if not found:
            return False
        f = found[0]
        px = round(f["px"] or tr.get("last") or tr["entry"], 2)
        f["px"] = px
        hc.note_event(s["me"], tr["symbol"], f["qty"], px, f["src"], now=now)
        tr["reason"] = hc.REASON
        tr["note"] = "; ".join(x for x in (tr.get("note"), f"closed by hand @ {px:.2f} ({f['src']})") if x)
        self.say(f"{s['tag']}: " + hc.text(f), loud=True)
        self.booked(sid, now, px)
        return True

    # ---- one step
    def step(self, now):
        self.sheetq.retry()
        today = now.date()
        if self.today != today:
            self.today = today
        # carried-over INTRADAY buys (bot was down at the day end): AngelOne squared them off at 15:25
        for sid in self.sids:
            tr = self.st[sid]["trade"]
            if tr and tr["date"] != today.isoformat():
                tr["reason"] = "carried over: squared off by AngelOne at 15:25 (bot was down)"
                self.booked(sid, now, tr.get("last") or tr["entry"])
                self.say(f"🚨 {STRATS[sid]['tag']}: the {tr['date']} buy was still open in the state file; booked at "
                         "its last price. CHECK ANGELONE.", loud=True)
        if now < at(today, DAY_START):
            if self.history_loaded != today:
                self.update_bars(now)  # past days' candles before 09:15, when no other bot asks for candles
            return
        for sid in self.sids:
            self.day(sid, today)       # the bot ran today, even with no signal (the day-end check looks for it)
        self.update_bars(now)
        # exits on price (one LTP call for every open buy)
        opn = [sid for sid in self.sids if self.st[sid]["trade"]]
        if opn:
            px = self.broker.ltp(FNO, [self.st[sid]["trade"]["token"] for sid in opn]) or {}
            for sid in opn:
                tr = self.st[sid]["trade"]
                if tr.get("status") == "CLOSING":
                    self.close_buy(sid, now, tr.get("reason") or "exit (retry)")
                    continue
                if self.sync_hand_close(sid, now):
                    continue
                ltp = px.get(tr["token"])
                if ltp:
                    tr["last"] = round(ltp, 2)
                if now >= at(today, EXIT_AT):
                    self.close_buy(sid, now, f"TIME {EXIT_AT}", ltp)
                    continue
                why = exit_reason(STRATS[sid], tr, ltp) if ltp else None
                if why:
                    self.close_buy(sid, now, why, ltp)
        # candle closes: Supertrend exits and entries (only on full indicator history; until then price exits only)
        last_done = now.hour * 60 + now.minute - 1
        if self.history_loaded != today:
            if not self.history_note:
                self.history_note = True
                log("candle history not loaded yet (AngelOne refused / sent none): no entries until it is")
                for sid in self.sids:
                    self.day(sid, today)["note"] = "candle history late: entries waited for it"
            for sid in self.sids:
                self.save(sid, now)
            self.maybe_daily(now)
            return
        for sid in self.sids:
            s = STRATS[sid]
            st = self.st[sid]
            last_seen = int((st["notes"].get("seen") or {}).get(today.isoformat(), 0))
            new = [x for x in self.signals(sid, today) if x["close_min"] > last_seen]
            for x in new:
                st["notes"].setdefault("seen", {})[today.isoformat()] = x["close_min"]
                tr = st["trade"]
                if tr and tr.get("status") == "OPEN" and s.get("st_exit") and x["st_exit"] \
                        and x["close_min"] > tr["signal_min"]:
                    self.close_buy(sid, now, f"SUPERTREND: {s['tf']}-min close {x['c']:,.1f} at {hm(x['close_min'])}")
                    continue
                if not x["entry"] or st["trade"]:
                    continue
                d = self.day(sid, today)
                if not mins(s["first"]) <= x["close_min"] <= mins(s["last"]):
                    continue
                d["signals"] = int(d.get("signals") or 0) + 1
                closed_after = [c for c in st["closed"] if c["date"] == today.isoformat()
                                and c.get("closed_at", "")[11:16] > hm(x["close_min"])]
                if closed_after:
                    continue                       # this candle closed while an earlier buy was still open
                if int(d.get("trades") or 0) >= s["max_trades"]:
                    continue
                late = last_done + 1 - x["close_min"]
                if late > MAX_LATE_MIN:
                    log(f"{sid}: signal {hm(x['close_min'])} seen {late} min late: skipped")
                    d["note"] = f"signal {hm(x['close_min'])} seen late (bot started late)"
                    continue
                if now >= at(today, EXIT_AT):
                    continue
                why = mix_paused(s["me"])
                if why:
                    if self.once(sid, f"mix {today}"):
                        self.say(f"⏸️ {s['tag']}: signal at {hm(x['close_min'])} not taken: {why}.", loud=False)
                    d["note"] = "mix OFF: signals not taken"
                    continue
                self.open_buy(sid, now, x)
            self.save(sid, now)
        self.maybe_daily(now)

    def once(self, sid, key):
        n = self.st[sid]["notes"]
        if n.get(key):
            return False
        n[key] = now_ist().isoformat(timespec="seconds")
        return True

    # ---- files
    def save(self, sid, now):
        save_json(state_file(sid), self.st[sid])
        self.export(sid, now)

    def export(self, sid, now):
        """state/ob_<id>_<yyyymmdd>.json: hourly P&L, dashboard, other intraday bots' netting (others_expected)."""
        s = STRATS[sid]
        tr = self.st[sid]["trade"]
        legs = []
        if tr and tr.get("exit") is None:
            legs.append({"symbol": tr["symbol"], "token": tr["token"], "qty": int(tr["qty"]) - int(tr.get("qty_closed") or 0),
                         "side": "BUY", "entry_px": tr["entry"], "ltp": tr.get("last"), "active": True})
        today = now.date()
        out = {"bot": s["me"], "name": s["name"], "date": today.isoformat(), "paper": s["paper"], "mode": s["mode"],
               "exch": FNO, "product": PRODUCT, "legs": legs,
               "realized_pnl": round(float((self.st[sid]["days"].get(today.isoformat()) or {}).get("realised") or 0), 2),
               "unrealized_pnl": round(money(tr)[2], 2) if tr else 0.0, "updated": now.isoformat(timespec="seconds")}
        try:
            save_json(os.path.join(SHARED_STATE, f"{s['me']}_{today:%Y%m%d}.json"), out)
        except Exception as e:
            log(f"export failed: {e}")

    def daily_row(self, sid, now):
        s = STRATS[sid]
        st = self.st[sid]
        today = now.date().isoformat()
        d = st["days"].get(today) or {}
        tr = st["trade"]
        open_p = money(tr)[2] if tr else 0.0
        real_today = float(d.get("realised") or 0)
        real_total = sum(float(x.get("realised") or 0) for x in st["days"].values())
        closed = [c for c in st["closed"] if c["date"] == today]
        note = "; ".join(f"{c['symbol']} {c.get('reason', '')} {money(c)[2]:+,.0f}" for c in closed)
        fails = int(d.get("candle_fails") or 0)
        note = "; ".join(x for x in (note, d.get("note", ""), f"{fails} candle calls refused" if fails else "") if x)
        return _clean([f"{today} {sid}", today, s["name"], s["mode"], d.get("signals", 0), d.get("trades", 0),
                       r2(real_today), r2(open_p), r2(real_total), r2(real_total + open_p), s["lots"], note[:300],
                       f"{now:%Y-%m-%d %H:%M}"])

    def maybe_daily(self, now, force=False):
        if force or self.last_daily is None or (now - self.last_daily).total_seconds() >= DAILY_EVERY * 60:
            self.last_daily = now
            for sid in self.sids:
                self.write(DAILY_TAB, DAILY_HEAD, self.daily_row(sid, now))
                if self.st[sid]["trade"]:
                    self.write(TRADES_TAB, TRADE_HEAD, trade_row(sid, self.st[sid]["trade"]))


def run(broker=None, sheet="open", clock=now_ist, sleep=time.sleep, master_loader=None):
    now = clock()
    today = now.date()
    if not ENABLED:
        log("OB_ENABLED=0: nothing to do")
        return 0
    if not is_trading_day(today):
        log("not a trading day")
        return 0
    if now >= at(today, STOP_AT):
        log(f"after {STOP_AT}: nothing to do")
        return 0
    if broker is None:
        broker = make_broker()
        broker.login()
    reopen = sheet == "open"
    if reopen:
        sheet = open_sheet()
    bot = Bot(broker, sheet, master_loader=master_loader)
    if reopen:
        bot.sheetq.reopen = open_sheet
    if not bot.sids:
        log("all three strategies are disabled")
        return 0
    try:
        bot.master(today)
    except Exception as e:
        log(f"scrip master not loaded yet: {e}")

    def _term(*_):
        bot.stopping = True
    try:
        signal.signal(signal.SIGTERM, _term)
    except Exception:
        pass
    log("start: " + ", ".join(f"{sid} {STRATS[sid]['mode']} {STRATS[sid]['lots']} lot(s)" for sid in bot.sids))
    errors = 0
    while not bot.stopping:
        now = clock()
        if now >= at(today, STOP_AT):
            break
        try:
            bot.step(now)
            errors = 0
        except Exception as e:
            errors += 1
            log(f"step error: {e}")
            if errors in (3, 30):
                tg(f"⚠️ 🛒 Option buyers: repeated errors: {str(e)[:200]}", loud=True)
            sleep(min(30, 2 * errors))
        opn = any(bot.st[sid]["trade"] for sid in bot.sids)
        sleep(POLL if opn else max(POLL, 10))
    now = clock()
    for sid in bot.sids:
        if bot.st[sid]["trade"] and now >= at(today, EXIT_AT):
            try:
                bot.close_buy(sid, now, f"TIME {EXIT_AT} (at stop)")
            except Exception as e:
                log(f"final exit {sid} failed: {e}")
        bot.save(sid, now)
    bot.maybe_daily(now, force=True)
    log("stopped")
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "status":
        print(json.dumps({sid: _read_json(state_file(sid)) or {} for sid in STRATS}, indent=1))
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
