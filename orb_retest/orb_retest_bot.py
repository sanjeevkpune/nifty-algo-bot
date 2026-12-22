#!/usr/bin/env python3
"""
ORB Retest credit spread (NIFTY weekly) on AngelOne  --  PAPER by default (no orders); LIVE only when
ORB_PAPER_MODE=0, which the "Bot settings (paper/live, lots)" workflow sets when LIVE is typed in its confirm box.

Strategy: the best version found on 10 Dec 2026 from Groww's "Backtested by Groww" opening-range-breakout videos
(Part 1 A0PszCOfm5s gives the signals, Part 2 -vVYU3-ZmFs the option structures), backtested on the user's
1-minute NIFTY options data, 3 lots, Jan 2020 - Oct 2026, net of all charges and 0.5% slippage: Rs 7.03L,
763 trades, 54% winners, max drawdown -Rs 1.56L, worst trade -Rs 21k; picked on 2020-23, still +Rs 1.86L on
2024-Oct 2026 (but only +Rs 16k in 2025 and +Rs 13k in 2026 to October: the edge has faded).
  * Opening range (OR): high and low of the NIFTY spot 1-minute CLOSES from 09:15 to 09:44 (30 candles). The
    backtest data had closes only, so the bot uses closes too (not candle highs/lows).
  * First breakout: the first 1-minute close above the OR high (up) or below the OR low (down) from 09:45 on.
  * Retest: after the first breakout a 1-minute close back INSIDE the range, then a close beyond the SAME side
    again = the entry signal, only if it comes within 30 minutes of the first breakout (ORB_RETEST_WIN). If the
    price closes beyond the OTHER side first, or the 30 minutes pass, there is no trade today. One trade a day.
  * Trade (credit spread, nearest weekly expiry, expiry day included): up -> sell the ATM PE and buy the PE whose
    delta is nearest 0.10 (ORB_HEDGE_DELTA); down -> sell the ATM CE and buy the 0.10-delta CE. Hedge bought first.
  * Stop: a NIFTY 1-minute close beyond the OTHER end of the opening range (up trade: close below the OR low)
    closes both legs at once. Else both legs are closed at 15:15 (ORB_EXIT_AT; user 19 Dec 2026: intraday out by 3:15 pm; was 15:24).
    No profit target (targets lost money in the backtest and in the video).
  * Days: not 2 trading days before the expiry (the video's and the backtest's worst day, ORB_SKIP_DTE=2); not on
    key event days (market_events, like the other intraday option bots); not on NSE holidays.
  * Size: ORB_LOTS (default 3 lots = 195 qty). Margin about Rs 45k per lot (AngelOne's figure is logged).

Orders: INTRADAY (MIS) marketable LIMIT orders re-priced after each confirmed cancel (angelone_broker.trade). Live
entry: AngelOne's margin for the spread (getMarginApi) is checked against the funds first; the hedge is BOUGHT and
confirmed, then the ATM option is sold; if the sell fails the hedge is sold back. Exit: the short leg is bought back
first, then the hedge is sold. Exits are sized from the bot's OWN quantity: the other intraday bots' live legs
(angelone_broker.others_expected, which now includes this bot for them) are taken off AngelOne's net.
A strike that another live bot holds (Adaptive Strangle, Lemonn v3/v4, Sunshine & Sunset, MACD HA, SAHI BTST,
45-21 strangle) is not used: the sell strike moves 50 points further out, the hedge to the next-nearest delta.
Price calls go through the shared session (ao_session), so they count in the account-wide quote meter.

Process: one process a day from cron at 09:10 (setup_vm_extras.sh, tag # ORB-RETEST) plus a watchdog every
5 minutes 09:00-15:55 (flock /tmp/orb_retest.lock). It reads NIFTY 1-minute candles once a minute (getCandleData),
so a restarted bot rebuilds the opening range and the signal from candles and carries on from its state file.
A signal is acted on only if it is at most ORB_MAX_LATE_MIN (3) minutes old. The process ends at ORB_STOP_AT (15:30).
AngelOne login is the shared session (ao_session.py); this bot never logs in or out by itself.

Output:
  * orb_retest/state/orb_state.json         today's range / signal, the open spread, closed trades, P&L by day.
  * state/orb_retest_<yyyymmdd>.json         today's open legs + realised P&L (hourly P&L, other bots' netting).
  * Google Sheet GSHEET_ID_V2: ORB_Trades (one row per trade), ORB_Daily (one row per day).
  * Telegram: the range at 09:45 (silent), the signal and entry, the exit, skips and problems (loud).

Usage:  python3 orb_retest/orb_retest_bot.py           run the day (what cron runs)
        python3 orb_retest/orb_retest_bot.py status    print the state file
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


for _p in ("/etc/trade-config/config.env", os.path.join(HERE, "orb_retest.env")):
    _load_env(_p)


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


ENABLED = env("ORB_ENABLED", "1").lower() not in ("0", "false", "no")
PAPER = env("ORB_PAPER_MODE", "1").lower() not in ("0", "false", "no")
LOTS = int(env("ORB_LOTS", "3"))
MODE = "PAPER" if PAPER else "LIVE"
TAG = f"🎯 ORB Retest {MODE}"

OR_START = env("ORB_OR_START", "09:15")
OR_MINUTES = int(env("ORB_OR_MINUTES", "30"))             # 09:15-09:44 candles
RETEST_WIN = int(env("ORB_RETEST_WIN", "30"))             # minutes from the first breakout to the retest entry
LAST_ENTRY = env("ORB_LAST_ENTRY", "15:10")
EXIT_AT = env("ORB_EXIT_AT", "15:15")
STOP_AT = env("ORB_STOP_AT", "15:30")
MAX_LATE_MIN = int(env("ORB_MAX_LATE_MIN", "3"))
HEDGE_DELTA = float(env("ORB_HEDGE_DELTA", "0.10"))
HEDGE_MAX_PCT = float(env("ORB_HEDGE_MAX_PCT", "3"))     # hedge candidates up to 3% of spot away from ATM
SKIP_DTE = {int(x) for x in env("ORB_SKIP_DTE", "2").split(",") if x.strip().lstrip("-").isdigit()}
SKIP_EVENT_DAYS = env("ORB_SKIP_EVENT_DAYS", env("SKIP_EVENT_DAYS", "1")).lower() not in ("0", "false", "no")
STRIKE_STEP = int(env("ORB_STRIKE_STEP", "50"))
FUNDS_BUFFER = float(env("ORB_FUNDS_BUFFER", "1.05"))
MARGIN_PER_LOT_EST = float(env("ORB_MARGIN_PER_LOT_EST", "45000"))
CANDLE_WAIT_SECS = int(env("ORB_CANDLE_WAIT_SECS", "40"))   # after this, the minute's close is taken from the LTP
POLL = float(env("ORB_POLL_SECS", "5"))

STATE_DIR = env("ORB_STATE_DIR", os.path.join(HERE, "state"))
STATE_FILE = os.path.join(STATE_DIR, "orb_state.json")
SHARED_STATE = env("ORB_SHARED_STATE_DIR", os.path.join(REPO, "state"))
MACD_STATE = env("ORB_MACD_STATE", os.path.join(REPO, "macd_ha", "state", "macd_ha_state.json"))
SAHI_STATE = env("ORB_SAHI_STATE", os.path.join(REPO, "sahi_btst", "state", "sahi_btst_state.json"))
B62_STATE = env("ORB_B62_STATE", os.path.join(REPO, "btst625", "state", "btst625_state.json"))
S45_STATE = env("ORB_S45_STATE", os.path.join(REPO, "strangle_45_21", "state", "s45_state.json"))
SHEET_ID = env("ORB_GSHEET_ID", env("GSHEET_ID_V2"))
SA_FILE = env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
if not os.path.isabs(SA_FILE):
    SA_FILE = os.path.join(REPO, SA_FILE)

SPOT_EXCH, SPOT_TOKEN, FNO = "NSE", "99926000", "NFO"
PRODUCT = "INTRADAY"
ME = "orb_retest"

BROKERAGE = float(env("ORB_BROKERAGE_PER_ORDER", "20"))
STT_SELL = float(env("ORB_STT_SELL_PCT", env("STT_SELL_PCT", "0.0015")))
EXCH_PCT = float(env("ORB_EXCHANGE_PCT", "0.0003553"))
SEBI_PCT, STAMP_BUY, GST = 0.000001, 0.00003, 0.18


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


def trading_dte(today, expiry):
    """Trading days from today to the expiry (0 = expiry day), like the backtest."""
    n, d = 0, today
    while d < expiry:
        d += dt.timedelta(days=1)
        if is_trading_day(d):
            n += 1
    return n


def event_today(day):
    try:
        import market_events
        return market_events.event_on(day)
    except ImportError:
        return None
    except Exception as e:
        log(f"market_events check failed: {e}")
        return None


# ------------------------------------------------------------------ the signal (pure, tested)
def orb_signal(closes, or_start=None, or_minutes=None, win=None):
    """closes: [(minute_of_day, close)] of completed NIFTY 1-minute candles, any order. Returns a dict:
    status   'building' (range not complete) / 'waiting' (no breakout yet) / 'broke' (waiting for the retest)
             / 'entry' (retest seen) / 'no trade' (reversal or too late)
    hi, lo, range_pct, first (minute, dir), inside (minute), entry (minute, dir), why."""
    or_start = mins(OR_START) if or_start is None else or_start
    or_minutes = OR_MINUTES if or_minutes is None else or_minutes
    win = RETEST_WIN if win is None else win
    bars = sorted({m: c for m, c in closes if m >= or_start}.items())
    rng = [c for m, c in bars if m < or_start + or_minutes]
    out = {"status": "building", "hi": None, "lo": None, "range_pct": None, "first": None, "inside": None,
           "entry": None, "why": ""}
    if not bars or bars[-1][0] < or_start + or_minutes - 1 or len(rng) < max(1, or_minutes - 5):
        return out
    hi, lo = max(rng), min(rng)
    out.update(hi=hi, lo=lo, range_pct=round((hi - lo) / rng[0] * 100, 3), status="waiting")
    rest = [(m, c) for m, c in bars if m >= or_start + or_minutes]
    first = next(((m, 1 if c > hi else -1) for m, c in rest if c > hi or c < lo), None)
    if not first:
        return out
    out.update(first=first, status="broke")
    t1, d1 = first
    inside = next((m for m, c in rest if m > t1 and lo <= c <= hi), None)
    if inside is None:
        if rest[-1][0] - t1 >= win:
            out.update(status="no trade", why=f"no close back inside the range within {win} min")
        return out
    out["inside"] = inside
    for m, c in rest:
        if m <= inside:
            continue
        same = c > hi if d1 == 1 else c < lo
        opp = c < lo if d1 == 1 else c > hi
        if opp:
            out.update(status="no trade", why=f"closed beyond the other side at {hm(m)} (reversal, not a retest)")
            return out
        if same:
            if m - t1 <= win:
                out.update(status="entry", entry=(m, d1))
            else:
                out.update(status="no trade", why=f"retest at {hm(m)} came {m - t1} min after the first break (> {win})")
            return out
    if rest[-1][0] - t1 >= win:
        out.update(status="no trade", why=f"no retest within {win} min of the first break")
    return out


def stop_hit(close, direction, hi, lo):
    """A close beyond the other end of the opening range."""
    return close < lo if direction == 1 else close > hi


# ------------------------------------------------------------------ option maths (hedge by delta)
def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(spot, strike, t, vol, opt):
    if t <= 0 or vol <= 0:
        return max(0.0, spot - strike) if opt == "CE" else max(0.0, strike - spot)
    d1 = (math.log(spot / strike) + 0.5 * vol * vol * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    if opt == "CE":
        return spot * _ncdf(d1) - strike * _ncdf(d2)
    return strike * _ncdf(-d2) - spot * _ncdf(-d1)


def implied_vol(price, spot, strike, t, opt):
    lo, hi = 0.01, 3.0
    if price <= bs_price(spot, strike, t, lo, opt):
        return lo
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(spot, strike, t, mid, opt) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def delta(price, spot, strike, t, opt):
    """Black-Scholes delta from the option's own price (r = 0)."""
    if t <= 0:
        return 0.0
    vol = implied_vol(price, spot, strike, t, opt)
    d1 = (math.log(spot / strike) + 0.5 * vol * vol * t) / (vol * math.sqrt(t))
    return _ncdf(d1) if opt == "CE" else _ncdf(d1) - 1


def years_to_expiry(now, expiry):
    end = dt.datetime.combine(expiry, dt.time(15, 30), tzinfo=IST)
    return max((end - now).total_seconds(), 60.0) / (365.0 * 86400)


# ------------------------------------------------------------------ money
def order_charges(side, qty, px):
    value = qty * px
    exch_fee, sebi = value * EXCH_PCT, value * SEBI_PCT
    out = BROKERAGE + exch_fee + sebi + GST * (BROKERAGE + exch_fee + sebi)
    return out + (value * STT_SELL if side == "SELL" else value * STAMP_BUY)


def spread_money(tr):
    """(gross, charges, net): closed legs at their exit price, open legs at their last price."""
    gross = ch = 0.0
    for name, sign in (("short", -1), ("hedge", 1)):
        leg = tr.get(name) or {}
        q = int(leg.get("qty") or 0)
        if not q or leg.get("entry") is None:
            continue
        px = leg["exit"] if leg.get("exit") is not None else (leg.get("last") or leg["entry"])
        gross += sign * (px - leg["entry"]) * q
        open_side, close_side = ("SELL", "BUY") if sign < 0 else ("BUY", "SELL")
        ch += order_charges(open_side, q, leg["entry"])
        if leg.get("exit") is not None:
            ch += order_charges(close_side, q, leg["exit"])
    return gross, ch, gross - ch


# ------------------------------------------------------------------ other bots on the same account
def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def nrml_tokens():
    """Tokens the positional (NRML) bots hold LIVE: MACD HA spread, SAHI BTST, 45-21 strangle."""
    out = set()
    st = _read_json(MACD_STATE) or {}
    pos = st.get("position") if str(st.get("mode", "PAPER")).upper() == "LIVE" else None
    if pos:
        for leg in (pos.get("short") or {}, pos.get("hedge") or {}):
            if leg.get("token") is not None:
                out.add(str(leg["token"]))
    for path in (SAHI_STATE, B62_STATE):
        st = _read_json(path) or {}
        if str(st.get("mode", "PAPER")).upper() == "LIVE":
            out |= {str(p.get("token")) for p in st.get("positions") or [] if p.get("token")}
    st = _read_json(S45_STATE) or {}
    pos = st.get("position") if str(st.get("mode", "PAPER")).upper() == "LIVE" else None
    if pos:
        out |= {str(pos[n]["token"]) for n in ("ce", "pe") if (pos.get(n) or {}).get("token")}
    return out


def busy_tokens(today):
    """Tokens a LIVE position of another bot sits on (intraday bots via others_expected, the Adaptive Strangle,
    and the NRML bots). This bot never trades one of them."""
    out = set(nrml_tokens())
    try:
        import angelone_broker as ab
        out |= set(ab.others_expected(today, FNO, ME, SHARED_STATE, root=REPO))
        out |= set(ab.others_symbols(today, ME, SHARED_STATE))
    except Exception as e:
        log(f"busy strikes check: {e}")
    return out


def others_net(today):
    try:
        import angelone_broker as ab
        return ab.others_expected(today, FNO, ME, SHARED_STATE, root=REPO)
    except Exception:
        return {}


# ------------------------------------------------------------------ AngelOne
def make_broker():
    import angelone_broker as ab

    class OrbBroker(ab.AngelBroker):
        PRODUCT = PRODUCT

        def login(self):
            import ao_session
            if ao_session.SHARED:
                self.smart = ao_session.connect(ME, log=self.log, timeout=15)
                return
            super().login()

    return OrbBroker(log=log, alert=lambda m: tg(f"{TAG}: {m}", loud=True))


# ------------------------------------------------------------------ Google Sheet
TRADE_HEAD = ["Trade id", "Mode", "Date", "Direction", "DTE", "Expiry", "Lots", "Qty", "OR high", "OR low",
              "OR range %", "First break", "Retest at", "Entry time", "Spot at entry", "Sell symbol", "Sold at",
              "Hedge symbol", "Hedge delta", "Hedge bought at", "Credit per unit", "Margin ₹", "Margin source",
              "Funds ₹", "Status", "Exit time", "Exit reason", "Short bought back", "Hedge sold", "Gross P&L ₹",
              "Charges ₹", "Net P&L ₹", "Short last", "Hedge last", "Note"]
DAILY_HEAD = ["Date", "Mode", "DTE", "Expiry", "OR high", "OR low", "OR range %", "First break", "Signal",
              "Trade", "Realised today ₹", "Realised total ₹", "Open P&L ₹", "Total P&L ₹", "Margin ₹", "Lots",
              "Note", "Updated (IST)"]
TRADES_TAB, DAILY_TAB = "ORB_Trades", "ORB_Daily"


def _clean(vals):
    return ["" if v is None else v for v in vals]


def trade_row(tr):
    gross, ch, net = spread_money(tr)
    s, h = tr["short"], tr["hedge"]
    first = tr.get("first") or [None, None]
    return _clean([tr["id"], tr.get("mode", MODE), tr["date"], "UP (sell PE spread)" if tr["dir"] == 1 else
                   "DOWN (sell CE spread)", tr.get("dte"), tr.get("expiry"), tr.get("lots"), tr.get("qty"),
                   r2(tr.get("hi")), r2(tr.get("lo")), tr.get("range_pct"),
                   hm(first[0]) if first[0] is not None else "", hm(tr["signal_min"]),
                   (tr.get("opened_at") or "")[11:19], r2(tr.get("spot")), s["symbol"], r2(s.get("entry")),
                   h["symbol"], r2(h.get("delta")), r2(h.get("entry")),
                   r2((s.get("entry") or 0) - (h.get("entry") or 0)), r2(tr.get("margin")), tr.get("margin_src", ""),
                   r2(tr.get("funds")), tr.get("status", "OPEN"), (tr.get("closed_at") or "")[11:19],
                   tr.get("reason", ""), r2(s.get("exit")), r2(h.get("exit")), r2(gross), r2(ch), r2(net),
                   r2(s.get("last")), r2(h.get("last")), tr.get("note", "")])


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
    return {"mode": MODE, "trade": None, "closed": [], "days": {}, "notes": {}}


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, default=str)
    os.replace(tmp, path)


def load_state():
    """The state of the CURRENT mode (a paper <-> live switch parks the other mode's file)."""
    st = _read_json(STATE_FILE)
    if st and st.get("mode", MODE) != MODE:
        old = st.get("mode")
        save_json(os.path.join(STATE_DIR, f"orb_state_{old.lower()}.json"), st)
        if old == "LIVE" and st.get("trade"):
            tg(f"🚨 {TAG}: the bot is now PAPER but a LIVE ORB spread is still open at AngelOne. The bot no longer "
               "manages it: close it by hand (AngelOne squares off intraday positions at 15:25).", loud=True)
        st = _read_json(os.path.join(STATE_DIR, f"orb_state_{MODE.lower()}.json"))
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
    def __init__(self, broker, sheet, master_loader=None, events=event_today):
        self.broker = broker
        self.sheet = sheet
        self.sheetq = sheet_sync.SheetQueue(os.path.join(STATE_DIR, "sheet_pending.json"), get=lambda: self.sheet,
                                            set_sheet=lambda sh: setattr(self, "sheet", sh), log=log)
        self.st = load_state()
        self.master_loader = master_loader
        self.events = events
        self.options = None
        self.closes = {}            # minute -> close (today)
        self.ltp_minutes = set()    # minutes whose close came from the LTP (candle late)
        self.stopping = False
        self.today = None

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

    def contract(self, expiry, strike, opt):
        for r in self.master(self.today):
            if r["expiry"] == expiry and r["opt"] == opt and abs(r["strike"] - strike) < 0.01:
                return r
        return None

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

    def once(self, key):
        if self.st["notes"].get(key):
            return False
        self.st["notes"][key] = now_ist().isoformat(timespec="seconds")
        return True

    def write(self, tab, head, row):
        """Upsert one row; a row Google refuses (429 busy, ...) is kept on disk and resent by retry_sheet()
        (sheet_sync.py, 17 Dec 2026: before, it was dropped until the next write of that row, often at day end)."""
        if self.sheet or self.sheetq.reopen:
            self.sheetq.write(tab, head, row)

    def retry_sheet(self):
        self.sheetq.retry()

    def day(self, today):
        return self.st["days"].setdefault(today.isoformat(), {"realised": 0.0, "signal": "", "trade": "", "note": ""})

    # ---- candles
    def update_closes(self, now):
        """Complete NIFTY 1-minute closes up to the last finished minute. Candles first; a minute whose candle is
        still missing CANDLE_WAIT_SECS after it ended is taken from the spot LTP."""
        today = now.date()
        last_done = now.hour * 60 + now.minute - 1
        if last_done < mins(OR_START):
            return
        if last_done in self.closes:
            return
        cs = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_MINUTE", at(today, OR_START), now) or []
        for c in cs:
            m = c["t"].hour * 60 + c["t"].minute
            if c["t"].date() == today and m <= last_done:
                self.closes[m] = c["c"]
                self.ltp_minutes.discard(m)
        if last_done not in self.closes and now.second >= CANDLE_WAIT_SECS:
            px = self.spot()
            if px:
                self.closes[last_done] = px
                self.ltp_minutes.add(last_done)
                log(f"candle {hm(last_done)} late: close taken from the LTP {px}")

    # ---- entry
    def pick_legs(self, now, direction, spot, expiry):
        """(short contract, hedge contract, hedge delta, note) for the spread, avoiding strikes other live bots hold."""
        opt = "PE" if direction == 1 else "CE"
        exp = expiry.isoformat()
        busy = busy_tokens(self.today) if not PAPER else set()
        atm = int(round(spot / STRIKE_STEP) * STRIKE_STEP)
        notes, short = [], None
        out_dir = -1 if opt == "PE" else 1           # further out of the money
        for i in range(0, 3):
            c = self.contract(exp, atm + out_dir * i * STRIKE_STEP, opt)
            if c and str(c["token"]) not in busy:
                short = c
                if i:
                    notes.append(f"ATM {atm} {opt} is held by another live bot: sold {c['strike']:.0f}")
                break
        if not short:
            return None, None, None, "no free ATM contract"
        k0 = short["strike"]
        cands = []
        for i in range(1, int(spot * HEDGE_MAX_PCT / 100 / STRIKE_STEP) + 1):
            c = self.contract(exp, k0 + out_dir * i * STRIKE_STEP, opt)
            if c and str(c["token"]) not in busy:
                cands.append(c)
        if not cands:
            return short, None, None, "no hedge contract"
        px = self.broker.ltp(FNO, [c["token"] for c in cands]) or {}
        t = years_to_expiry(now, expiry)
        best = None
        for c in cands:
            p = px.get(str(c["token"]))
            if not p or p <= 0:
                continue
            dl = abs(delta(p, spot, c["strike"], t, opt))
            if best is None or abs(dl - HEDGE_DELTA) < abs(best[1] - HEDGE_DELTA):
                best = (c, dl)
        if not best:
            return short, None, None, "no hedge price"
        return short, best[0], round(best[1], 3), "; ".join(notes)

    def margin_for(self, short, hedge, qty):
        v = self.broker.margin([(FNO, hedge["token"], qty, "BUY"), (FNO, short["token"], qty, "SELL")])
        if v:
            return float(v), "AngelOne API"
        return MARGIN_PER_LOT_EST * LOTS, "estimate"

    def open_spread(self, now, sig, expiry, dte):
        _why = mix_paused("orb_retest")
        if _why:
            _k = f"mix {now.date()}"
            if not self.st["notes"].get(_k):
                self.st["notes"][_k] = True
                self.say(f"⏸️ {TAG}: no new position: {_why}.")
            return False
        today = now.date()
        direction = sig["entry"][1]
        spot = self.spot() or self.closes.get(sig["entry"][0])
        short, hedge, hdelta, note = self.pick_legs(now, direction, spot, expiry)
        if not (short and hedge):
            self.say(f"⚠️ {TAG}: retest signal at {hm(sig['entry'][0])} but no trade: {note}.", loud=True)
            self.day(today).update(trade="no trade", note=note)
            return False
        qty = LOTS * int(short.get("lot") or 65)
        margin, msrc = self.margin_for(short, hedge, qty)
        try:
            funds = self.broker.funds()
        except Exception:
            funds = None
        if funds is not None and margin * FUNDS_BUFFER > funds:
            if not PAPER:
                self.say(f"⚠️ {TAG}: spread NOT opened: margin {inr(margin)} ({msrc}) is more than the funds {inr(funds)}.",
                         loud=True)
                self.day(today).update(trade="skipped: funds short", note=f"margin {margin:,.0f} > funds {funds:,.0f}")
                return False
            note = (note + "; " if note else "") + f"paper: funds {funds:,.0f} < margin {margin:,.0f}"
        tr = {"id": f"ORB-{today.isoformat()}", "mode": MODE, "date": today.isoformat(), "dir": direction,
              "dte": dte, "expiry": expiry.isoformat(), "lots": LOTS, "qty": qty, "hi": sig["hi"], "lo": sig["lo"],
              "range_pct": sig["range_pct"], "first": list(sig["first"]), "signal_min": sig["entry"][0],
              "opened_at": now.isoformat(timespec="seconds"), "spot": spot, "margin": round(margin, 0),
              "margin_src": msrc, "funds": funds, "note": note, "status": "OPENING",
              "short": {"symbol": short["symbol"], "token": str(short["token"]), "strike": short["strike"],
                        "entry": None, "qty": 0},
              "hedge": {"symbol": hedge["symbol"], "token": str(hedge["token"]), "strike": hedge["strike"],
                        "delta": hdelta, "entry": None, "qty": 0}}
        self.st["trade"] = tr
        self.save(now)
        # 1. hedge first (bought and confirmed), 2. then the short
        for name, side in (("hedge", "BUY"), ("short", "SELL")):
            leg = tr[name]
            if PAPER:
                px, got, prob = self.fill(leg["token"], side), qty, ""
                if not px:
                    got, prob = 0, "no price"
            else:
                px, got, prob = self.broker.trade(FNO, leg["symbol"], leg["token"], side, qty)
            if got:
                leg.update(entry=round(px, 2), qty=got, last=round(px, 2))
            if got < qty:
                self.unwind(now, f"{side} {leg['symbol']} filled {got}/{qty} ({prob})")
                return False
            self.save(now)
        tr["status"] = "OPEN"
        s, h = tr["short"], tr["hedge"]
        credit = s["entry"] - h["entry"]
        stop = tr["lo"] if direction == 1 else tr["hi"]
        self.day(today).update(trade=f"{'UP' if direction == 1 else 'DOWN'}: sell {s['symbol']} / buy {h['symbol']}")
        self.say(f"{TAG}: SPREAD OPENED ({'UP' if direction == 1 else 'DOWN'} retest at {hm(sig['entry'][0])})\n"
                 f"Buy {h['symbol']} @ {h['entry']:.2f} (delta {hdelta}) then sell {s['symbol']} @ {s['entry']:.2f} "
                 f"({LOTS} lot = {qty})\nCredit {credit:.2f} per unit = {inr(credit * qty)} · spot {spot:,.1f} · "
                 f"DTE {dte}\nStop: NIFTY 1-min close {'below' if direction == 1 else 'above'} {stop:,.2f}; else exit "
                 f"{EXIT_AT}. Margin {inr(margin)} ({msrc})" + (f"\nNote: {note}" if note else ""), loud=not PAPER)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(tr))
        self.save(now)
        return True

    def unwind(self, now, why):
        """The spread could not be completed: undo what was filled (short first, then hedge), stay flat today."""
        tr = self.st["trade"]
        left = []
        for name, side in (("short", "BUY"), ("hedge", "SELL")):
            leg = tr[name]
            q = int(leg.get("qty") or 0)
            if not q:
                continue
            if PAPER:
                got = q
            else:
                _, got, _ = self.broker.trade(FNO, leg["symbol"], leg["token"], side, q)
            if got < q:
                left.append(f"{leg['symbol']} {q - got}")
        self.st["trade"] = None
        self.day(now.date()).update(trade="not opened", note=why)
        self.save(now)
        self.say(f"❌ {TAG}: spread NOT opened ({why})."
                 + (f" Could NOT undo: {', '.join(left)}. CHECK ANGELONE." if left else " Anything filled was undone."),
                 loud=True)

    # ---- exit
    def own_qty(self, leg, held, oth, sign):
        """The bot's own open quantity of a leg, capped by AngelOne's net minus the other bots' (live)."""
        own = int(leg.get("qty") or 0) - int(leg.get("qty_closed") or 0)
        if held is None:
            return own
        mine = sign * (held.get(leg["token"], 0) - oth.get(leg["token"], 0))
        return max(0, min(own, mine))

    def close_spread(self, now, reason):
        tr = self.st["trade"]
        tr["status"] = "CLOSING"
        tr.setdefault("reason", reason)
        held = self.broker.positions(FNO) if not PAPER else None
        oth = others_net(now.date()) if not PAPER else {}
        problems = []
        for name, side, sign in (("short", "BUY", -1), ("hedge", "SELL", 1)):
            leg = tr[name]
            if leg.get("exit") is not None:
                continue
            if name == "hedge" and tr["short"].get("exit") is None:
                break                                   # never sell the hedge while the short is open
            if PAPER:
                leg["exit"] = self.fill(leg["token"], side) or leg.get("last") or leg["entry"]
                leg["qty_closed"] = leg["qty"]
                continue
            own = self.own_qty(leg, held, oth, sign)
            if own <= 0:
                leg["exit"] = self.quote(leg["token"]).get("ltp") or leg.get("last") or leg["entry"]
                leg["qty_closed"] = leg["qty"]
                problems.append(f"{leg['symbol']} was not open at AngelOne (booked at {leg['exit']})")
                continue
            px, got, prob = self.broker.trade(FNO, leg["symbol"], leg["token"], side, own)
            if got:
                leg["exit_sum"] = float(leg.get("exit_sum") or 0) + px * got
                leg["qty_closed"] = int(leg.get("qty_closed") or 0) + got
            if int(leg.get("qty_closed") or 0) >= int(leg["qty"]):
                leg["exit"] = round(leg["exit_sum"] / leg["qty_closed"], 2)
            else:
                problems.append(f"{side} {leg['symbol']} filled {got}/{own} ({prob})")
        if any(tr[n].get("exit") is None for n in ("short", "hedge")):
            self.save(now)
            self.say(f"🚨 {TAG}: exit not complete: {'; '.join(problems)}. Trying again in a minute. CHECK ANGELONE.",
                     loud=True)
            return False
        tr["closed_at"] = now.isoformat(timespec="seconds")
        tr["status"] = "CLOSED"
        gross, ch, net = spread_money(tr)
        d = self.day(now.date())
        d["realised"] = round(float(d.get("realised") or 0) + net, 2)
        self.st["closed"].append(tr)
        self.st["trade"] = None
        s, h = tr["short"], tr["hedge"]
        self.say(f"{TAG}: SPREAD CLOSED ({tr['reason']})\nBuy back {s['symbol']} @ {s['exit']:.2f} (sold {s['entry']:.2f})"
                 f" · sell {h['symbol']} @ {h['exit']:.2f} (bought {h['entry']:.2f})\n"
                 f"Net P&L {inr(net)} (gross {inr(gross)}, charges {inr(ch)})"
                 + (f"\nNote: {'; '.join(problems)}" if problems else ""), loud=not PAPER or bool(problems))
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(tr))
        if not PAPER:
            try:
                import live_ledger   # LIVE trades also go to the 'Live P&L' tab (paper never does)
                live_ledger.record("ORB Retest credit spread", f"NIFTY {s['symbol']} / {h['symbol']} spread",
                                   tr["qty"], gross, ch, tr["reason"], ref=f"orb-{tr['id']}")
            except Exception as e:
                log(f"live ledger: {e}")
        return True

    def sync_hand_close(self, now):
        """Live: legs the user closed by hand in the AngelOne app (hand_close.py; ORB added 17 Dec 2026). A leg
        closed by hand is booked at the user's fill and never ordered again. Short gone -> the spread is closed now
        (the bot sells its own hedge, as at any exit); hedge gone -> booked, the short is kept with its stop.
        Returns True when the trade changed."""
        tr = self.st["trade"]
        if PAPER or not tr or self.broker is None:
            return False
        try:
            import hand_close as hc
        except Exception as e:
            log(f"hand_close not available: {e}")
            return False
        if not hc.due(getattr(self, "_hc_checked", 0.0)):
            return False
        self._hc_checked = time.time()
        legs = [{"key": n, "token": tr[n]["token"], "symbol": tr[n]["symbol"], "exch": FNO, "side": side,
                 "qty": int(tr[n].get("qty") or 0) - int(tr[n].get("qty_closed") or 0), "product": PRODUCT,
                 "opened_at": tr.get("opened_at")}
                for n, side in (("short", "SELL"), ("hedge", "BUY"))
                if tr[n].get("entry") is not None and tr[n].get("exit") is None]
        found = [f for f in hc.check("orb_retest", legs, hc.fetch_from(self.broker), now=now,
                                     say=lambda t: self.say(f"{TAG}: {t}", loud=True)) if f["action"] == "closed"]
        if not found:
            return False
        for f in found:
            leg = tr[f["key"]]
            px = round(f["px"] or leg.get("last") or leg["entry"], 2)
            f["px"] = px
            leg.update(exit=px, last=px, qty_closed=int(leg.get("qty") or 0), hand_closed=True, exit_src=f["src"])
            hc.note_event("orb_retest", leg["symbol"], f["qty"], px, f["src"], now=now)
            tr["note"] = "; ".join(x for x in (tr.get("note"), f"{leg['symbol']} closed by hand @ {px:.2f} ({f['src']})") if x)
        self.say(f"{TAG}:\n" + "\n".join(hc.text(f) for f in found), loud=True)
        if tr["short"].get("exit") is not None:
            self.close_spread(now, hc.REASON if tr["hedge"].get("exit") is not None
                              else hc.REASON + " (short); hedge sold by the bot")
        else:
            self.say(f"🚨 {TAG}: the hedge {tr['hedge']['symbol']} was closed by hand but the short "
                     f"{tr['short']['symbol']} is still open (unhedged). The bot keeps its stop and exit time.", loud=True)
            self.write(TRADES_TAB, TRADE_HEAD, trade_row(tr))
        self.save(now)
        return True

    def mark(self, now):
        """Last prices of the two legs, once a minute (price calls count in the account-wide quote meter)."""
        tr = self.st["trade"]
        if not tr or tr["short"].get("entry") is None:
            return
        key = now.strftime("%H:%M")
        if tr.get("marked") == key:
            return
        tr["marked"] = key
        px = self.broker.ltp(FNO, [tr["short"]["token"], tr["hedge"]["token"]]) or {}
        for n in ("short", "hedge"):
            if px.get(tr[n]["token"]):
                tr[n]["last"] = px[tr[n]["token"]]

    # ---- one step (once per finished minute is enough; cheap otherwise)
    def step(self, now):
        self.retry_sheet()
        today = now.date()
        if self.today != today:
            self.today, self.closes, self.ltp_minutes = today, {}, set()
        d = self.day(today)
        tr = self.st["trade"]
        if tr and tr.get("date") != today.isoformat():
            # an INTRADAY spread from an earlier day: AngelOne squared it off at 15:25 that day
            tr.update(status="CLOSED", reason="carried over: squared off by AngelOne at 15:25 (bot was down)",
                      closed_at=now.isoformat(timespec="seconds"))
            for n in ("short", "hedge"):
                tr[n]["exit"] = tr[n].get("exit") if tr[n].get("exit") is not None else tr[n].get("last") or tr[n].get("entry")
            self.st["closed"].append(tr)
            self.st["trade"] = None
            self.say(f"🚨 {TAG}: the {tr['date']} spread was still open in the state file. AngelOne squares off at "
                     "15:25, so it is booked closed at its last price. CHECK ANGELONE.", loud=True)
            tr = None
        if now >= at(today, OR_START):
            self.update_closes(now)
        last_done = now.hour * 60 + now.minute - 1
        if tr and tr.get("status") == "OPENING":
            self.unwind(now, "the bot stopped during the entry")
            tr = None
        # exits
        if tr and tr.get("status") == "OPEN" and self.sync_hand_close(now):
            tr = self.st["trade"]
        if tr and tr.get("status") in ("OPEN", "CLOSING"):
            self.mark(now)
            if tr.get("status") == "CLOSING":
                self.close_spread(now, tr.get("reason") or "exit (retry)")
            elif now >= at(today, EXIT_AT):
                self.close_spread(now, f"TIME {EXIT_AT}")
            else:
                # every finished minute after the entry is checked once (a slow loop cannot skip one)
                done_to = int(tr.get("checked_to") or tr["signal_min"])
                for m in sorted(k for k in self.closes if done_to < k <= last_done):
                    tr["checked_to"] = m
                    c = self.closes[m]
                    if stop_hit(c, tr["dir"], tr["hi"], tr["lo"]):
                        lvl = tr["lo"] if tr["dir"] == 1 else tr["hi"]
                        self.close_spread(now, f"STOP: NIFTY closed {c:,.2f} at {hm(m)} "
                                               f"({'below the range low' if tr['dir'] == 1 else 'above the range high'} {lvl:,.2f})")
                        break
        # signal + entry (one trade a day)
        traded = any(c.get("date") == today.isoformat() for c in self.st["closed"]) or self.st["trade"]
        if not traded and not d.get("done"):
            sig = orb_signal(self.closes.items())
            if sig["hi"] is not None and self.once(f"range {today}"):
                self.say(f"{TAG}: opening range 09:15-09:44 (closes): high {sig['hi']:,.2f}, low {sig['lo']:,.2f} "
                         f"({sig['range_pct']}%). Waiting for a breakout, a close back inside and a retest within "
                         f"{RETEST_WIN} min.", loud=False)
                d.update(hi=sig["hi"], lo=sig["lo"], range_pct=sig["range_pct"])
            if sig["first"] and not d.get("first"):
                d["first"] = f"{'UP' if sig['first'][1] == 1 else 'DOWN'} {hm(sig['first'][0])}"
            if sig["status"] == "no trade":
                d.update(done=True, signal="no trade", note=sig["why"])
                log(f"no trade today: {sig['why']}")
            elif sig["status"] == "entry":
                d["done"] = True
                m, direction = sig["entry"]
                d["signal"] = f"retest {'UP' if direction == 1 else 'DOWN'} {hm(m)}"
                exp = self.expiry(today)
                dte = trading_dte(today, exp) if exp else None
                d.update(dte=dte, expiry=exp.isoformat() if exp else "")
                ev = self.events(today) if SKIP_EVENT_DAYS else None
                late = last_done - m
                if not exp:
                    d.update(trade="no trade", note="no NIFTY expiry in the scrip master")
                elif dte in SKIP_DTE:
                    d.update(trade="skipped", note=f"{dte} trading days to expiry (rule: skip DTE {sorted(SKIP_DTE)})")
                    self.say(f"{TAG}: retest {d['signal']} but today is {dte} trading days before expiry: no trade "
                             "(the backtest's worst day).", loud=False)
                elif ev:
                    d.update(trade="skipped", note=f"event day: {ev}")
                    self.say(f"📅 {TAG}: retest {d['signal']} but {ev}: no trade today.", loud=False)
                elif late > MAX_LATE_MIN:
                    d.update(trade="missed", note=f"signal {late} min old when seen (bot started late)")
                    self.say(f"⚠️ {TAG}: retest signal at {hm(m)} seen {late} min late: skipped.", loud=True)
                elif now >= at(today, LAST_ENTRY):
                    d.update(trade="skipped", note=f"signal after {LAST_ENTRY}")
                else:
                    self.open_spread(now, sig, exp, dte)
        self.save(now)

    # ---- files
    def save(self, now):
        save_json(STATE_FILE, self.st)
        self.export(now)

    def export(self, now):
        """state/orb_retest_<yyyymmdd>.json: hourly P&L + other intraday bots' netting (others_expected)."""
        tr = self.st["trade"]
        legs = []
        if tr:
            for n, side in (("short", "SELL"), ("hedge", "BUY")):
                leg = tr[n]
                if leg.get("qty") and leg.get("entry") is not None and leg.get("exit") is None:
                    legs.append({"symbol": leg["symbol"], "token": leg["token"], "qty": int(leg["qty"]) -
                                 int(leg.get("qty_closed") or 0), "side": side, "entry_px": leg["entry"],
                                 "ltp": leg.get("last"), "active": True})
        today = now.date()
        out = {"bot": ME, "name": "ORB Retest credit spread", "date": today.isoformat(), "paper": PAPER, "mode": MODE,
               "exch": FNO, "product": PRODUCT, "legs": legs,
               "realized_pnl": round(float((self.st["days"].get(today.isoformat()) or {}).get("realised") or 0), 2),
               "unrealized_pnl": round(spread_money(tr)[2], 2) if tr and tr["short"].get("entry") is not None else 0.0,
               "updated": now.isoformat(timespec="seconds")}
        try:
            save_json(os.path.join(SHARED_STATE, f"orb_retest_{today:%Y%m%d}.json"), out)
        except Exception as e:
            log(f"export failed: {e}")

    def daily_row(self, now):
        today = now.date().isoformat()
        d = self.st["days"].get(today) or {}
        tr = self.st["trade"]
        open_p = spread_money(tr)[2] if tr and tr["short"].get("entry") is not None else 0.0
        real_today, real_total = float(d.get("realised") or 0), realised_total(self.st)
        closed = [c for c in self.st["closed"] if c.get("date") == today]
        margin = (tr or (closed[-1] if closed else {})).get("margin")
        exp = d.get("expiry")
        if d.get("dte") is None and self.options:
            e = self.expiry(now.date())
            exp, dte = (e.isoformat(), trading_dte(now.date(), e)) if e else ("", None)
        else:
            dte = d.get("dte")
        return _clean([today, MODE, dte, exp, r2(d.get("hi")), r2(d.get("lo")), d.get("range_pct"), d.get("first", ""),
                       d.get("signal", ""), d.get("trade", ""), r2(real_today), r2(real_total), r2(open_p),
                       r2(real_total + open_p), r2(margin), LOTS, d.get("note", ""), now.strftime("%Y-%m-%d %H:%M")])

    def maybe_daily(self, now, force=False):
        key = f"daily {now:%Y-%m-%d %H}"
        if force or self.once(key):
            self.write(DAILY_TAB, DAILY_HEAD, self.daily_row(now))


def run(broker=None, sheet="open", clock=now_ist, sleep=time.sleep, master_loader=None, events=event_today):
    now = clock()
    today = now.date()
    if not ENABLED:
        log("ORB_ENABLED=0: nothing to do")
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
    bot = Bot(broker, sheet, master_loader=master_loader, events=events)
    if reopen:
        bot.sheetq.reopen = open_sheet       # the sheet could not be opened at start (Google busy): try again later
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
    log(f"start {MODE}, {LOTS} lot(s)" + (f", open spread {bot.st['trade']['id']}" if bot.st.get("trade") else ""))
    errors = 0
    while not bot.stopping:
        now = clock()
        if now >= at(today, STOP_AT):
            break
        try:
            if now >= at(today, OR_START) or bot.st.get("trade"):
                bot.step(now)
            if now >= at(today, OR_START):
                bot.maybe_daily(now)
            errors = 0
        except Exception as e:
            errors += 1
            log(f"step error: {e}")
            if errors in (3, 30):
                tg(f"⚠️ {TAG}: repeated errors: {str(e)[:200]}", loud=True)
            sleep(min(30, 2 * errors))
        sleep(POLL)
    now = clock()
    if bot.st.get("trade") and now >= at(today, EXIT_AT):
        try:
            bot.close_spread(now, f"TIME {EXIT_AT} (at stop)")
        except Exception as e:
            log(f"final exit failed: {e}")
    bot.maybe_daily(now, force=True)
    bot.save(now)
    log("stopped")
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "status":
        print(json.dumps(_read_json(STATE_FILE) or {}, indent=1))
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
