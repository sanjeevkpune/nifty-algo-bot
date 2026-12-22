#!/usr/bin/env python3
"""
Sunshine & Sunset bot on AngelOne  --  PAPER by default (no orders); LIVE only when SNS_PAPER_MODE=0,
which is set by the "Bot settings (paper/live, lots)" workflow with the word LIVE typed in its confirm box.

Strategy (Lemonn "Sunshine & Sunset", user's version of 30 Nov 2026, "expiry day + day before"):
  * Mon/Tue NIFTY (NFO), Wed/Thu SENSEX (BFO), and only when the nearest weekly expiry is TODAY or the
    NEXT trading day. Friday never. 5 lots on every leg (SNS_LOTS).
  * Two sessions a day. Each one: buy the hedges first (one OTM call + one OTM put, the strike nearest
    to ATM whose premium is Rs 5 or less), CONFIRM both hedges are filled, and only then, one minute
    later, sell the ATM call and ATM put. If a hedge cannot be filled, the straddle is NOT sold.
        NIFTY   morning hedges 09:21, sell 09:22, exit 10:16   afternoon hedges 14:26, sell 14:27, exit 15:20
        SENSEX  morning hedges 09:21, sell 09:22, exit 10:30   afternoon hedges 13:34, sell 13:35, exit 15:20
  * Stop loss 50% on each short leg separately (premium 1.5x its sell price): only that leg is closed.
    No re-entry. When a short leg's stop closes it, the hedge on the same side (call hedge for the short
    call, put hedge for the short put) is sold at once (8 Dec 2026, user: it protects nothing any more); the
    other side's short and hedge stay on until the session exit time. Only this bot's own quantity is sold.
  * DAY-GREEN GATE (9 Dec 2026, user): the afternoon session is not traded when the 4 intraday bots (Adaptive,
    Lemonn v3, Lemonn v4, this bot; same LIVE/PAPER mode) are together at Rs 0 or better at the afternoon hedge
    time (pm_gate.py; PM_GATE=0 off, PM_GATE_MIN_PNL threshold). Backtest 2022-Oct 2026: +Rs1.38L with v3.
  * SENSEX only: one trailing stop for the whole day, per lot: once the day's profit (all legs, hedges
    included, before charges) reaches Rs 2,000 per lot, Rs 750 per lot is locked; every further Rs 20
    per lot raises the lock by Rs 10 per lot. If the profit falls back to the lock, everything is
    closed and the day is over (the afternoon session is not traded).

Paper fills: buys at the best ask, sells at the best bid of AngelOne's FULL quote (LTP if no depth).
Live orders (INTRADAY): marketable LIMIT orders priced through the best ask / bid, re-priced and re-sent
until the whole quantity is filled (order book checked, unfilled orders cancelled and the cancel
confirmed before anything new is sent). A hedge counts as confirmed only when its order is COMPLETE
for the full quantity AND AngelOne's position book shows it; only then are the short legs sold.
Exits buy back the short legs first, then sell the hedges, and size every exit order from AngelOne's
position book so nothing is ever doubled. Before the hedges, the margin for the whole position is
checked against the available funds; if it does not fit, the session is skipped.
Stops are checked on LTP every SNS_POLL_SECS (3 s; kept slow so the live Adaptive Strangle's
AngelOne data limit is not eaten up). This bot never logs out, so the Adaptive Strangle's session is
never touched.

For each entry the margin AngelOne would block for the position (hedges + straddle, all lots) is
read from AngelOne's margin calculator API (rest/secure/angelbroking/margin/v1/batch); the margin
without hedges is recorded too. If the API does not answer, a rough estimate is written and marked
as such.

Output:
  * Google Sheet (GSHEET_ID_V2) tab SnS_Paper_Trades: one row per session entry, written at entry
    (with the margin) and updated at exit. Tab SnS_Paper_Daily: one row per day.
  * Telegram (notify.py): hedges, straddle sold (+ margin), each stop loss, each session close, day end.
  * state/sns_<yyyymmdd>.json: the day's state, so a restart (cron watchdog) resumes open positions.

Runs on the VM from cron (setup_vm_extras.sh, tag # SNS-PAPER): every 5 min 09:00-15:55 Mon-Thu with
flock, so one process runs the day and a crashed one is restarted and resumes.

Usage:  python3 sunshine_sunset/sns_paper.py          run today
        python3 sunshine_sunset/sns_paper.py plan     show today's plan (no login, no writes)
        python3 sunshine_sunset/sns_paper.py status   print today's state
"""
import datetime as dt
import json
import math
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)                                  # notify.py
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


for _p in ("/etc/trade-config/config.env", os.path.join(HERE, "sns.env")):
    _load_env(_p)


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


ENABLED = env("SNS_ENABLED", "1").lower() not in ("0", "false", "no")
PAPER = env("SNS_PAPER_MODE", "1").lower() not in ("0", "false", "no")
LOTS = int(env("SNS_LOTS", "5"))
SL_PCT = float(env("SNS_SL_PCT", "50"))
HEDGE_MAX_PREMIUM = float(env("SNS_HEDGE_MAX_PREMIUM", "5"))
HEDGE_SCAN_STRIKES = int(env("SNS_HEDGE_SCAN_STRIKES", "40"))
HEDGE_FALLBACK_STRIKES = int(env("SNS_HEDGE_FALLBACK_STRIKES", "20"))
HEDGE_RETRY_SECS = 30        # a hedge sale (its short was stopped) that failed is tried again after this
ENTRY_GRACE_MIN = int(env("SNS_ENTRY_GRACE_MIN", "5"))
POLL_SECS = float(env("SNS_POLL_SECS", "3"))
DATA_FAIL_ALERT_SECS = int(env("SNS_DATA_FAIL_ALERT_SECS", "60"))
MAX_RELOGINS = int(env("SNS_MAX_RELOGINS", "2"))
MARGIN_PRODUCT = env("SNS_MARGIN_PRODUCT", "INTRADAY")
STATE_DIR = env("SNS_STATE_DIR", os.path.join(HERE, "state"))
CACHE_DIR = os.path.join(HERE, "cache")
SHEET_ID = env("SNS_GSHEET_ID", env("GSHEET_ID_V2"))
SA_FILE = env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
if not os.path.isabs(SA_FILE):
    SA_FILE = os.path.join(REPO, SA_FILE)
API_KEY = env("SNS_API_KEY", env("API_KEY"))
CLIENT_CODE = env("SNS_CLIENT_CODE", env("CLIENT_CODE"))
PIN = env("SNS_PIN", env("PIN"))
TOTP_SECRET = env("SNS_TOTP_SECRET", env("TOTP_SECRET"))

# charges (AngelOne F&O options): Rs 20 per order, STT on sell premium, exchange, SEBI, stamp on buy, GST
BROKERAGE = float(env("SNS_BROKERAGE_PER_ORDER", "20"))
STT_SELL = float(env("SNS_STT_SELL_PCT", env("STT_SELL_PCT", "0.0015")))
EXCH_PCT = {"NFO": float(env("SNS_EXCHANGE_PCT_NSE", "0.0003553")),
            "BFO": float(env("SNS_EXCHANGE_PCT_BSE", "0.000355" if dt.date.today() >= dt.date(2027, 1, 1) else "0.000325"))}
SEBI_PCT, STAMP_BUY, GST = 0.000001, 0.00003, 0.18

INDICES = {
    "NIFTY": {"exch": "NFO", "spot_exch": "NSE", "spot_token": "99926000", "weekdays": (0, 1), "step": 50,
              "sessions": [("AM", "09:21", "09:22", "10:16"), ("PM", "14:26", "14:27", "15:20")], "trail": None},
    "SENSEX": {"exch": "BFO", "spot_exch": "BSE", "spot_token": "99919000", "weekdays": (2, 3), "step": 100,
               "sessions": [("AM", "09:21", "09:22", "10:30"), ("PM", "13:34", "13:35", "15:20")],
               "trail": {"start": 2000.0, "lock": 750.0, "step": 20.0, "add": 10.0}},     # Rs per lot
}
ROLES = ("HCE", "HPE", "SCE", "SPE")          # hedge call / hedge put / short call / short put
MODE = "PAPER" if PAPER else "LIVE"
TAG = f"🌞 Sunshine & Sunset {MODE}"
TERMINAL = ("complete", "rejected", "cancelled")
LIMIT_BUFFERS_PCT = (2, 4, 8, 15, 25)        # how far through the best bid/ask each order attempt is priced
ORDER_WAIT_SECS = int(env("SNS_ORDER_WAIT_SECS", "6"))
FLAT_RECHECK_SECS = float(env("SNS_FLAT_RECHECK_SECS", "4"))   # pause before trusting a "flat" read on a shared strike
TICK = 0.05


def now_ist():
    return dt.datetime.now(IST)


def sleep(secs):
    time.sleep(secs)


def log(*a):
    print(f"[{now_ist():%H:%M:%S}]", *a, flush=True)


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def r2(x):
    return None if x is None else round(float(x), 2)


def tg(text, loud=None):
    try:
        import notify
        notify.send("", text, loud=loud, retry=False)
    except Exception as e:
        log(f"Telegram error: {e}")


# ------------------------------------------------------------------ calendar
def _holidays():
    try:
        with open(os.path.join(REPO, "etf_dukan", "nse_holidays.txt")) as f:
            return {l.split("#")[0].strip() for l in f if l.split("#")[0].strip()}
    except OSError:
        return set()


def key_event_today(day):
    """Key market event (RBI, Budget, election results, Fed) from market_events.txt, else None."""
    try:
        import market_events
        return market_events.event_on(day)
    except Exception as e:
        log(f"market_events check failed ({e}); trading as normal")
        return None


def skip_once(day, why):
    """No trade today: one Telegram note per day (cron runs every 5 min), then quiet."""
    log(f"{day:%a %d %b}: no trade ({why})")
    mark = os.path.join(STATE_DIR, f"sns_skip_{day:%Y%m%d}.flag")
    if not os.path.exists(mark):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            open(mark, "w").write(why)
        except OSError:
            pass
        tg(f"📅 Sunshine & Sunset: no trade today ({day:%a %d-%b}). {why}.")
    return 0


def is_trading_day(day):
    return day.weekday() < 5 and day.isoformat() not in _holidays()


def next_trading_day(day):
    d = day + dt.timedelta(days=1)
    while not is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


def index_for(day):
    for name, cfg in INDICES.items():
        if day.weekday() in cfg["weekdays"]:
            return name
    return None


# ------------------------------------------------------------------ contracts (AngelOne scrip master)
SCRIP_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"


def load_contracts(index, today):
    """Options of `index` with expiry >= today: list of {symbol, token, strike, opt, expiry, lot}."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f"{index.lower()}_options.json")
    if os.path.exists(path):
        with open(path) as f:
            cached = json.load(f)
        if cached.get("date") == today.isoformat():
            return cached["rows"]
    exch = INDICES[index]["exch"]
    raw, err = None, None
    for _ in range(3):
        try:
            raw = json.loads(urllib.request.urlopen(SCRIP_URL, timeout=90).read())
            break
        except Exception as e:
            err = e
            sleep(5)
    if raw is None:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < 4 * 86400:
            log(f"scrip master download failed ({err}); using the cached list")
            with open(path) as f:
                rows = json.load(f)["rows"]
            return [r for r in rows if r["expiry"] >= today.isoformat()]
        raise RuntimeError(f"AngelOne scrip master unavailable: {err}")
    rows = []
    for r in raw:
        if r.get("name") != index or r.get("instrumenttype") != "OPTIDX" or r.get("exch_seg") != exch:
            continue
        sym = str(r.get("symbol", ""))
        if not sym.endswith(("CE", "PE")):
            continue
        try:
            exp = dt.datetime.strptime(str(r["expiry"]), "%d%b%Y").date()
        except (KeyError, ValueError):
            continue
        if exp < today:
            continue
        rows.append({"symbol": sym, "token": str(r["token"]), "strike": float(r["strike"]) / 100.0,
                     "opt": sym[-2:], "expiry": exp.isoformat(), "lot": int(float(r.get("lotsize") or 0))})
    with open(path, "w") as f:
        json.dump({"date": today.isoformat(), "rows": rows}, f)
    return rows


def plan_day(today, contracts_loader=load_contracts):
    """(index, expiry, dte, contracts, reason). index None = no trade today."""
    if not is_trading_day(today):
        return None, None, None, [], "market holiday"
    index = index_for(today)
    if index is None:
        return None, None, None, [], "no Sunshine & Sunset trade on " + today.strftime("%A")
    rows = contracts_loader(index, today)
    exps = sorted({r["expiry"] for r in rows})
    if not exps:
        return None, None, None, [], f"no {index} option expiries in the AngelOne scrip master"
    nearest = dt.date.fromisoformat(exps[0])
    if nearest == today:
        dte = 0
    elif nearest == next_trading_day(today):
        dte = 1
    else:
        return None, nearest.isoformat(), None, [], (f"{index} expiry {nearest:%a %d %b} is more than one trading day "
                                                     "away (rule: expiry day and the day before only)")
    return index, nearest.isoformat(), dte, [r for r in rows if r["expiry"] == exps[0]], "trade"


# ------------------------------------------------------------------ other bots on the same AngelOne account
OTHERS_DIR = env("SNS_OTHERS_DIR", REPO)     # where the other bots keep run_lock_*.json and state/
def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def others_expected(today, exch):
    """{token: net qty} the OTHER bots on this AngelOne account say they hold now (live legs only): the live
    Adaptive Strangle (NFO) and Lemonn v3/v4 on AngelOne. AngelOne's net position minus this is Sunshine &
    Sunset's share. Shared with the Lemonn bots (angelone_broker.others_expected) since 8 Dec 2026."""
    import angelone_broker as ab
    return ab.others_expected(today, exch, "sns", os.path.join(OTHERS_DIR, "state"), root=OTHERS_DIR)


def strangle_tokens(today):
    """Tokens of the live Adaptive Strangle's open legs. Its exit flattens a symbol to zero, so this bot
    never trades a strike it holds."""
    st = _read_json(os.path.join(OTHERS_DIR, f"run_lock_{today}_live.json"))
    if not st or st.get("paper", False):
        return set()
    return {str(d.get("token")) for d in st.get("legs") or [] if d.get("active")}


# ------------------------------------------------------------------ AngelOne (data + margin only)
class Broker:
    def __init__(self):
        self.smart = None
        self.relogins = 0

    def login(self):
        import ao_session                      # one AngelOne session shared by every bot (ao_session.py)
        if ao_session.SHARED:
            self.smart = ao_session.connect("sunshine & sunset", log=log, timeout=10)
            return
        missing = [k for k, v in {"API_KEY": API_KEY, "CLIENT_CODE": CLIENT_CODE, "PIN": PIN,
                                  "TOTP_SECRET": TOTP_SECRET}.items() if not v]
        if missing:
            raise RuntimeError("missing AngelOne settings: " + ", ".join(missing))
        import pyotp
        from SmartApi import SmartConnect
        try:
            self.smart = SmartConnect(api_key=API_KEY, timeout=10)
        except TypeError:
            self.smart = SmartConnect(api_key=API_KEY)
        for _ in range(3):
            try:
                res = self.smart.generateSession(CLIENT_CODE, PIN, pyotp.TOTP(TOTP_SECRET).now())
                if res and res.get("status"):
                    log("AngelOne session ok (data and margin only, no orders)")
                    return
                log(f"login rejected: {res}")
            except Exception as e:
                log(f"login error: {e}")
            sleep(3)
        raise RuntimeError("AngelOne login failed 3 times")

    def _call(self, fn, *args):
        """One API call; on an expired / invalid token log in again (at most MAX_RELOGINS a day) and retry once."""
        try:
            res = getattr(self.smart, fn)(*args)
        except Exception as e:
            res = {"status": False, "message": str(e)}
        txt = str(res)[:300] if not (res and res.get("status")) else ""
        if txt and any(s in txt for s in ("Invalid Token", "AG8001", "AG8002", "AG8003", "Token Expired")) \
                and self.relogins < MAX_RELOGINS:
            self.relogins += 1
            log(f"AngelOne token rejected ({txt[:80]}); logging in again ({self.relogins}/{MAX_RELOGINS})")
            if hasattr(self.smart, "reauth"):      # shared session: take the renewed one, or log in once
                self.smart.reauth()
            else:
                self.login()
            try:
                res = getattr(self.smart, fn)(*args)
            except Exception as e:
                res = {"status": False, "message": str(e)}
        return res

    def ltp(self, req):
        """req {exch: [tokens]} -> {token: ltp}"""
        res = self._call("getMarketData", "LTP", req)
        out = {}
        if res and res.get("status") and res.get("data"):
            for q in res["data"].get("fetched", []) or []:
                p = float(q.get("ltp") or 0)
                if p > 0:
                    out[str(q.get("symbolToken"))] = p
        return out

    def quote(self, exch, token):
        """{ltp, bid, ask} of one option (empty if unavailable)."""
        res = self._call("getMarketData", "FULL", {exch: [str(token)]})
        try:
            q = res["data"]["fetched"][0]
            depth = q.get("depth") or {}
            bid = float((depth.get("buy") or [{}])[0].get("price") or 0)
            ask = float((depth.get("sell") or [{}])[0].get("price") or 0)
            return {"ltp": float(q.get("ltp") or 0), "bid": bid, "ask": ask}
        except Exception:
            return {}

    def margin(self, positions):
        """positions: [(exch, token, qty, 'BUY'/'SELL')] -> total margin Rs, or None."""
        params = {"positions": [{"exchange": e, "qty": int(q), "price": 0, "productType": MARGIN_PRODUCT,
                                 "token": str(t), "tradeType": s, "orderType": "MARKET"} for e, t, q, s in positions]}
        res = self._call("getMarginApi", params)
        try:
            v = float(res["data"]["totalMarginRequired"])
            return v if v > 0 else None
        except Exception:
            log(f"margin API: {str(res)[:200]}")
            return None

    def available_funds(self):
        res = self._call("rmsLimit")
        try:
            d = res.get("data") or {}
            return float(d.get("net") or d.get("availablecash") or 0)
        except Exception:
            return None

    # ---- live orders (never called in paper mode)
    def full_quote(self, exch, token):
        res = self._call("getMarketData", "FULL", {exch: [str(token)]})
        try:
            q = res["data"]["fetched"][0]
            depth = q.get("depth") or {}
            bids = [float(d.get("price") or 0) for d in (depth.get("buy") or []) if float(d.get("price") or 0) > 0]
            asks = [float(d.get("price") or 0) for d in (depth.get("sell") or []) if float(d.get("price") or 0) > 0]
            return {"ltp": float(q.get("ltp") or 0), "bid": max(bids) if bids else 0.0, "ask": min(asks) if asks else 0.0,
                    "upper": float(q.get("upperCircuit") or 0), "lower": float(q.get("lowerCircuit") or 0)}
        except Exception:
            return {}

    @staticmethod
    def limit_price(side, q, attempt):
        buf = LIMIT_BUFFERS_PCT[min(attempt, len(LIMIT_BUFFERS_PCT) - 1)] / 100.0
        ltp, bid, ask = q.get("ltp") or 0, q.get("bid") or 0, q.get("ask") or 0
        if side == "BUY":
            ref = max(ltp, ask)
            px = max(ref * (1 + buf), ref + 0.5)
            if q.get("upper"):
                px = min(px, q["upper"])
            return round(math.ceil(round(px / TICK, 6)) * TICK, 2)
        ref = min(x for x in (ltp, bid) if x > 0) if (ltp > 0 or bid > 0) else 0
        px = min(ref * (1 - buf), ref - 0.5)
        if q.get("lower"):
            px = max(px, q["lower"])
        return max(TICK, round(math.floor(round(px / TICK, 6)) * TICK, 2))

    def place(self, exch, symbol, token, side, qty, price):
        params = {"variety": "NORMAL", "tradingsymbol": symbol, "symboltoken": str(token), "transactiontype": side,
                  "exchange": exch, "ordertype": "LIMIT", "producttype": "INTRADAY", "duration": "DAY",
                  "price": f"{price:.2f}", "squareoff": "0", "stoploss": "0", "quantity": str(int(qty))}
        try:
            res = self.smart.placeOrder(params)
        except Exception as e:
            log(f"placeOrder error {side} {symbol}: {e}")
            return None
        if isinstance(res, dict):
            d = res.get("data") if res.get("status") else None
            res = (d if isinstance(d, str) else (d or {}).get("orderid")) if d else None
        return str(res).strip() if res else None

    def order_book(self):
        res = self._call("orderBook")
        if res and res.get("status"):
            return res.get("data") or []
        return None

    def order_info(self, oid):
        for o in self.order_book() or []:
            if str(o.get("orderid")) == str(oid):
                return o
        return None

    @staticmethod
    def status_of(info):
        return str((info or {}).get("orderstatus") or (info or {}).get("status") or "").lower()

    def wait_terminal(self, oid, secs):
        info = None
        for _ in range(max(1, int(secs))):
            sleep(1)
            info = self.order_info(oid) or info
            if self.status_of(info) in TERMINAL:
                return info
        return info

    def cancel_confirm(self, oid):
        """Cancel one order and wait until the order book shows it finished. Returns its last info,
        or None if that could not be confirmed (then nothing new may be sent for that symbol)."""
        for _ in range(3):
            info = self.order_info(oid)
            if self.status_of(info) in TERMINAL:
                return info
            try:
                self.smart.cancelOrder(str(oid), "NORMAL")
            except Exception as e:
                log(f"cancelOrder {oid}: {e}")
            info = self.wait_terminal(oid, 8)
            if self.status_of(info) in TERMINAL:
                return info
        return None

    def cancel_pending(self, symbol):
        book = self.order_book()
        if book is None:
            return False
        ok = True
        mine = getattr(self, "my_orders", set())
        for o in book:
            if o.get("tradingsymbol") == symbol and str(o.get("orderid")) in mine and self.status_of(o) not in TERMINAL:
                ok = self.cancel_confirm(o.get("orderid")) is not None and ok
        return ok

    def net_qty(self, exch, symbol):
        """Net INTRADAY quantity of one symbol in AngelOne's position book (None if unreadable)."""
        for i in range(3):
            res = self._call("position")
            if res and res.get("status"):
                n = 0
                for p in res.get("data") or []:
                    if p.get("tradingsymbol") == symbol and p.get("exchange") == exch and \
                            str(p.get("producttype") or "INTRADAY").upper() == "INTRADAY":
                        n += int(float(p.get("netqty") or 0))
                return n
            sleep(1 + i)
        return None

    def trade(self, exch, symbol, token, side, qty, attempts=5):
        """Send marketable LIMIT orders until `qty` is filled. Returns (avg_price, filled_qty, problem)."""
        filled, value, problem = 0, 0.0, ""
        self.my_orders = getattr(self, "my_orders", set())
        for attempt in range(attempts):
            rem = qty - filled
            if rem <= 0:
                break
            q = self.full_quote(exch, token)
            if not (q.get("ltp") or q.get("bid") or q.get("ask")):
                problem = "no quote"
                sleep(1)
                continue
            px = self.limit_price(side, q, attempt)
            oid = self.place(exch, symbol, token, side, rem, px)
            if not oid:
                problem = "order not accepted"
                sleep(1)
                continue
            self.my_orders.add(str(oid))
            log(f"LIVE {side} {rem} {symbol} LIMIT {px} -> order {oid}")
            info = self.wait_terminal(oid, ORDER_WAIT_SECS)
            if self.status_of(info) not in TERMINAL:
                info = self.cancel_confirm(oid)
                if info is None:
                    return (value / filled if filled else None), filled, f"order {oid} could not be cancelled"
            st = self.status_of(info)
            f = int(float((info or {}).get("filledshares") or 0))
            if st == "complete" and not f:
                f = rem
            if f:
                filled += f
                value += f * (float((info or {}).get("averageprice") or 0) or px)
            if st == "rejected":
                problem = f"rejected: {(info or {}).get('text', '')}"[:160]
                tg(f"❌ {TAG}: {side} {symbol} order rejected: {(info or {}).get('text', '')}"[:300])
                if any(w in problem.lower() for w in ("margin", "fund", "rms", "insufficient")):
                    break
        return (round(value / filled, 2) if filled else None), filled, problem

    def flatten(self, exch, symbol, token, held_qty, held_side, own_open=None, others_hold=None):
        """Close exactly the bot's OWN quantity in `symbol` (held_qty, held_side), never "flatten the symbol
        to zero": another bot on the account may hold the same strike. Order sizes come from the bot's own
        fills (order book), and only this bot's pending orders on the symbol are cancelled first.
        own_open(): optional callback giving this bot's share of AngelOne's net position (None if unreadable),
        used to stop early if the position is already gone. others_hold(): optional callback, True when another
        bot's state file says it holds this strike too. Then a flat reading may only mean that bot has just
        closed and not yet saved its state (8 Dec 2026 review): it is read again after a pause, and if it
        still looks flat the leg is NOT marked closed (the caller retries and alerts) instead of leaving a
        short open until AngelOne's 15:25 square-off. Returns (ok, avg_exit_price, problem)."""
        close_side = "SELL" if held_side == "BUY" else "BUY"
        closed, value, problem = 0, 0.0, ""
        for attempt in range(6):
            rem = held_qty - closed
            if rem <= 0:
                break
            if own_open is not None:
                mine = own_open()
                if mine is not None and mine <= 0 and others_hold is not None and others_hold():
                    sleep(FLAT_RECHECK_SECS)                 # let the other bot save its state, then look again
                    mine = own_open()
                    if mine is not None and mine <= 0 and others_hold():
                        problem = ("own share reads flat but another bot holds this strike too; "
                                   "not marked closed, will check again")
                        log(f"{symbol}: {problem}")
                        return False, (round(value / closed, 2) if closed else None), problem
                if mine is not None and mine <= 0:
                    log(f"{symbol}: this bot's share is already flat at AngelOne; no order sent")
                    break
                if mine is not None:
                    rem = min(rem, mine)
            px, f, problem = self.trade(exch, symbol, token, close_side, rem, attempts=1 + attempt // 2)
            if f:
                closed += f
                value += f * px
                sleep(1.5)
            elif problem.startswith("order") and "could not be cancelled" in problem:
                sleep(3)
        ok = closed >= held_qty or (own_open is not None and (own_open() or 0) <= 0
                                    and not (others_hold is not None and others_hold()))
        return ok, (round(value / closed, 2) if closed else None), ("" if ok else problem or "position still open")


# ------------------------------------------------------------------ money
def leg_charges(exch, side, qty, entry, exit_px):
    """Charges for the entry order and (if closed) the exit order of one leg."""
    total = 0.0
    orders = [(side, entry)] + ([("SELL" if side == "BUY" else "BUY", exit_px)] if exit_px is not None else [])
    for s, px in orders:
        if px is None:
            continue
        value = qty * px
        exch_fee = value * EXCH_PCT.get(exch, 0.00035)
        sebi = value * SEBI_PCT
        total += BROKERAGE + exch_fee + sebi + GST * (BROKERAGE + exch_fee + sebi)
        total += value * STT_SELL if s == "SELL" else value * STAMP_BUY
    return total


def leg_pnl(leg):
    px = leg["exit"] if leg.get("exit") is not None else leg.get("last", leg["entry"])
    if leg.get("entry") is None or px is None:
        return 0.0
    return (px - leg["entry"]) * leg["qty"] * (1 if leg["side"] == "BUY" else -1)


def session_money(st, s):
    legs = [l for l in s.get("legs", {}).values() if l.get("entry") is not None]
    gross = sum(leg_pnl(l) for l in legs)
    ch = sum(leg_charges(st["exch"], l["side"], l["qty"], l["entry"], l.get("exit")) for l in legs)
    return gross, ch


def day_gross(st):
    return sum(session_money(st, s)[0] for s in st["sessions"].values())


def trail_lock(peak, trail, lots):
    """Locked profit for a peak day profit (None until the trail starts)."""
    start = trail["start"] * lots
    if peak < start:
        return None
    steps = math.floor((peak - start) / (trail["step"] * lots) + 1e-9)
    return trail["lock"] * lots + steps * trail["add"] * lots


def estimate_margin(spot, qty, hedged):
    naked = spot * qty * 0.10                  # rough: short ATM straddle ~10% of one side's notional
    return naked * 0.35 if hedged else naked   # far OTM hedges cut it by roughly two thirds


# ------------------------------------------------------------------ Google Sheet
TRADE_HEAD = ["Entry id", "Date", "Day", "Index", "Expiry", "DTE", "Session", "Status", "Lots", "Qty",
              "Spot at entry", "ATM strike", "Hedge CE", "Hedge CE buy", "Hedge CE sell", "Hedge PE", "Hedge PE buy",
              "Hedge PE sell", "Hedges confirmed at", "Short CE", "CE sell", "CE SL", "CE exit", "CE exit time",
              "CE exit reason", "Short PE", "PE sell", "PE SL", "PE exit", "PE exit time", "PE exit reason",
              "Premium collected ₹", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Margin required ₹ (with hedges)",
              "Margin without hedges ₹", "Margin source", "Entry time", "Exit time", "Note", "Mode"]
DAILY_HEAD = ["Date", "Day", "Index", "Expiry", "DTE", "Status", "AM net ₹", "PM net ₹", "Day gross ₹", "Charges ₹",
              "Day net ₹", "Trailing SL", "Max margin ₹ (with hedges)", "Lots", "Note", "Updated (IST)", "Mode"]
TRADES_TAB, DAILY_TAB = "SnS_Paper_Trades", "SnS_Paper_Daily"


def trade_row(st, name, s):
    L = s.get("legs", {})
    g = lambda role, k: L.get(role, {}).get(k)
    gross, ch = session_money(st, s)
    entered = g("SCE", "entry") is not None
    prem = ((g("SCE", "entry") or 0) + (g("SPE", "entry") or 0)) * st["qty"] if entered else None
    day = dt.date.fromisoformat(st["date"])
    vals = [f"{st['date']} {st['index']} {name}", st["date"], day.strftime("%a"), st["index"], st["expiry"], st["dte"],
            name, s["status"], st["lots"], st["qty"], r2(s.get("spot")), s.get("atm"),
            g("HCE", "symbol"), r2(g("HCE", "entry")), r2(g("HCE", "exit")),
            g("HPE", "symbol"), r2(g("HPE", "entry")), r2(g("HPE", "exit")), s.get("hedged_at"),
            g("SCE", "symbol"), r2(g("SCE", "entry")), r2(g("SCE", "sl")), r2(g("SCE", "exit")), g("SCE", "exit_at"),
            g("SCE", "reason"), g("SPE", "symbol"), r2(g("SPE", "entry")), r2(g("SPE", "sl")), r2(g("SPE", "exit")),
            g("SPE", "exit_at"), g("SPE", "reason"), r2(prem),
            r2(gross) if s.get("legs") else None, r2(ch) if s.get("legs") else None,
            r2(gross - ch) if s.get("legs") else None,
            r2(s.get("margin")), r2(s.get("margin_naked")), s.get("margin_src"), s.get("entered_at"), s.get("closed_at"),
            s.get("note", ""), st.get("mode", "PAPER")]
    return ["" if v is None else v for v in vals]


def daily_row(st):
    nets = {}
    for name, s in st["sessions"].items():
        gross, ch = session_money(st, s)
        nets[name] = (gross, ch) if s.get("legs") else None
    gross = sum(v[0] for v in nets.values() if v)
    ch = sum(v[1] for v in nets.values() if v)
    tr = st.get("trail") or {}
    trail_txt = ""
    if tr.get("hit"):
        trail_txt = f"hit at ₹{tr['hit_pnl']:,.0f} (peak ₹{tr['peak']:,.0f})"
    elif tr.get("lock") is not None:
        trail_txt = f"active, lock ₹{tr['lock']:,.0f}"
    margins = [s.get("margin") for s in st["sessions"].values() if s.get("margin")]
    day = dt.date.fromisoformat(st["date"])
    traded = any(v for v in nets.values())
    vals = [st["date"], day.strftime("%a"), st.get("index"), st.get("expiry"), st.get("dte"),
            st.get("status") or ("DONE" if st.get("done") else "RUNNING"),
            r2(nets["AM"][0] - nets["AM"][1]) if nets.get("AM") else None,
            r2(nets["PM"][0] - nets["PM"][1]) if nets.get("PM") else None,
            r2(gross) if traded else None, r2(ch) if traded else None, r2(gross - ch) if traded else None,
            trail_txt, r2(max(margins)) if margins else None, st.get("lots"), st.get("note", ""),
            now_ist().strftime("%Y-%m-%d %H:%M"), st.get("mode", MODE)]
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


# ------------------------------------------------------------------ the day
class Day:
    def __init__(self, today, broker, sheet, contracts_loader=load_contracts):
        self.today = today
        self.broker = broker
        self.sheet = sheet
        self.sheetq = sheet_sync.SheetQueue(os.path.join(STATE_DIR, "sheet_pending.json"), get=lambda: self.sheet,
                                            set_sheet=lambda sh: setattr(self, "sheet", sh), log=log)
        self.loader = contracts_loader
        self.path = os.path.join(STATE_DIR, f"sns_{today:%Y%m%d}.json")
        self.st = None
        self.contracts = []
        self.sheet_warned = False
        self.data_fail_since = None
        self.last_hc = time.time()

    # ---- state
    def save(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.st, f, indent=1, default=str)
        os.replace(tmp, self.path)

    def load(self):
        if os.path.exists(self.path):
            with open(self.path) as f:
                return json.load(f)
        return None

    def write_sheet(self, *session_names):
        """Upsert the sessions' trade rows and the day row. A row Google refuses (429 busy, ...) is kept on disk and
        resent from the monitor / wait loops every minute (sheet_sync.py, 17 Dec 2026). Before, it waited for the
        next write, which was often the day-end one: the trade showed in the sheet and on the dashboard only at EOD."""
        if not self.sheet and not self.sheetq.reopen:
            return
        ok = True
        for n in session_names:
            ok = self.sheetq.write(TRADES_TAB, TRADE_HEAD, trade_row(self.st, n, self.st["sessions"][n])) and ok
        ok = self.sheetq.write(DAILY_TAB, DAILY_HEAD, daily_row(self.st)) and ok
        if not ok and not self.sheet_warned:
            self.sheet_warned = True
            tg(f"⚠️ {TAG}: Google Sheet busy, rows not written yet. The bot resends them every minute; trades are "
               "tracked in its state file meanwhile.")

    # ---- prices
    def cfg(self):
        return INDICES[self.st["index"]]

    def spot(self):
        c = self.cfg()
        for _ in range(5):
            v = self.broker.ltp({c["spot_exch"]: [c["spot_token"]]}).get(c["spot_token"])
            if v:
                return v
            sleep(1)
        return self.spot_from_options()

    def spot_from_options(self):
        """Fallback when the index price is unavailable: spot ~ K + CE - PE at the strike where CE and PE
        are closest (put-call parity), searched over the listed strikes in two passes."""
        ks = self.strikes()
        if not ks:
            return None
        lo, hi = 0, len(ks) - 1
        best = None
        for _ in range(2):
            idx = sorted({lo + round(i * (hi - lo) / 23) for i in range(24)})
            pairs = [(ks[i], self.contract(ks[i], "CE"), self.contract(ks[i], "PE")) for i in idx]
            pairs = [p for p in pairs if p[1] and p[2]]
            q = self.broker.ltp({self.st["exch"]: [c["token"] for _, ce, pe in pairs for c in (ce, pe)]})
            priced = [(abs(q[ce["token"]] - q[pe["token"]]), k, q[ce["token"]] - q[pe["token"]], ks.index(k))
                      for k, ce, pe in pairs if q.get(ce["token"]) and q.get(pe["token"])]
            if not priced:
                return None
            best = min(priced)
            step = max(1, (hi - lo) // 23)
            lo, hi = max(0, best[3] - step), min(len(ks) - 1, best[3] + step)
        log(f"index price unavailable: spot taken from option prices ({best[1] + best[2]:.1f})")
        return best[1] + best[2]

    def contract(self, strike, opt):
        for r in self.contracts:
            if r["opt"] == opt and abs(r["strike"] - strike) < 1e-6:
                return r
        return None

    def fill(self, token, side, fallback=None):
        """Paper fill: buy at best ask, sell at best bid (LTP if no depth). None if no price at all."""
        for i in range(3):
            q = self.broker.quote(self.st["exch"], token)
            px = q.get("ask") if side == "BUY" else q.get("bid")
            if px and px > 0:
                return px
            if q.get("ltp"):
                return q["ltp"]
            v = self.broker.ltp({self.st["exch"]: [token]}).get(str(token))
            if v:
                return v
            sleep(1 + i)
        return fallback

    def strikes(self):
        return sorted({r["strike"] for r in self.contracts})

    def atm(self, spot):
        ks = self.strikes()
        return min(ks, key=lambda k: (abs(k - spot), k))

    def pick_hedge(self, opt, atm):
        """OTM strike nearest to ATM whose premium is <= HEDGE_MAX_PREMIUM (scan up to 40 strikes)."""
        ks = self.strikes()
        i = ks.index(atm)
        side = ks[i + 1:i + 1 + HEDGE_SCAN_STRIKES] if opt == "CE" else list(reversed(ks[max(0, i - HEDGE_SCAN_STRIKES):i]))
        busy = strangle_tokens(self.today) if not PAPER else set()
        cands = [self.contract(k, opt) for k in side]
        cands = [c for c in cands if c and c["token"] not in busy]
        if not cands:
            return None, "no OTM contracts"
        q = {}
        for j in range(0, len(cands), 50):
            q.update(self.broker.ltp({self.st["exch"]: [c["token"] for c in cands[j:j + 50]]}))
        priced = [(n, c, q[c["token"]]) for n, c in enumerate(cands, 1) if q.get(c["token"])]
        under = [x for x in priced if x[2] <= HEDGE_MAX_PREMIUM]
        if under:
            n, c, px = under[0]
            return c, f"{n} strikes OTM, ₹{px:.2f}"
        if priced:
            n, c, px = priced[-1]
            return c, f"nothing at ₹{HEDGE_MAX_PREMIUM:g} or less within {len(cands)} strikes; took the cheapest ({n} OTM, ₹{px:.2f})"
        c = cands[min(HEDGE_FALLBACK_STRIKES, len(cands)) - 1]
        return c, f"no quotes; took {min(HEDGE_FALLBACK_STRIKES, len(cands))} strikes OTM"

    # ---- legs
    def new_leg(self, c, side):
        return {"symbol": c["symbol"], "token": c["token"], "strike": c["strike"], "opt": c["opt"], "side": side,
                "qty": self.st["qty"], "entry": None, "entry_at": None, "exit": None, "exit_at": None, "reason": None,
                "last": None, "sl": None}

    def own_net(self, leg):
        """This bot's share of AngelOne's net position in the leg's symbol, signed in the leg's direction
        (AngelOne net minus what the other bots' state files say they hold). None if unreadable."""
        n = self.broker.net_qty(self.st["exch"], leg["symbol"])
        if n is None:
            return None
        n -= others_expected(self.today, self.st["exch"]).get(str(leg["token"]), 0)
        return n if leg["side"] == "BUY" else -n

    def others_hold(self, leg):
        """True when another bot's state file says it holds this leg's strike now (live legs only)."""
        return bool(others_expected(self.today, self.st["exch"]).get(str(leg["token"]), 0))

    def open_leg(self, leg):
        """Paper: fill at the quote. Live: orders until the full qty is filled and AngelOne shows the
        position. Returns True when the leg is fully open (entry set)."""
        if PAPER:
            px = self.fill(leg["token"], leg["side"])
            if px:
                leg.update(entry=px, last=px, entry_at=now_ist().strftime("%H:%M:%S"))
            return bool(px)
        leg["pending"] = True
        self.save()
        px, f, problem = self.broker.trade(self.st["exch"], leg["symbol"], leg["token"], leg["side"], leg["qty"])
        mine = self.own_net(leg) if f else 0
        shown = mine is not None and mine >= leg["qty"]
        if f >= leg["qty"] and shown:
            leg.update(entry=px, last=px, entry_at=now_ist().strftime("%H:%M:%S"), pending=False)
            self.save()
            return True
        leg["note"] = f"filled {f} of {leg['qty']}" + (f", {problem}" if problem else "") + \
            ("" if shown or not f else ", not yet in AngelOne positions")
        if f:                                    # partly open: record it so it is closed with the rest
            leg.update(entry=px, last=px, entry_at=now_ist().strftime("%H:%M:%S"), qty=f, partial=True)
        leg["pending"] = False
        self.save()
        return False

    def close_leg(self, leg, reason, px=None):
        """Returns True when the leg is closed (or was never open)."""
        if leg.get("exit") is not None or leg.get("entry") is None:
            return True
        side = "SELL" if leg["side"] == "BUY" else "BUY"
        if PAPER:
            px = px or self.fill(leg["token"], side, fallback=leg.get("last") or leg["entry"])
        else:
            ok, avg, problem = self.broker.flatten(self.st["exch"], leg["symbol"], leg["token"], leg["qty"], leg["side"],
                                                   own_open=lambda: self.own_net(leg),
                                                   others_hold=lambda: self.others_hold(leg))
            if not ok:
                log(f"EXIT FAILED {leg['symbol']}: {problem}")
                tg(f"🚨 {TAG}: could not close {leg['symbol']} ({problem}). The bot keeps trying; "
                   "CHECK ANGELONE AND CLOSE MANUALLY if it stays open.")
                return False
            px = avg or leg.get("last") or leg["entry"]
        leg.update(exit=px, exit_at=now_ist().strftime("%H:%M:%S"), reason=reason, last=px)
        self.save()
        return True

    def unwind(self, s, reason, tries=20):
        """Close every open leg of a session: short legs first (margin), then hedges. Keeps retrying."""
        for i in range(tries):
            legs = [l for r in ("SCE", "SPE", "HCE", "HPE") for l in [s.get("legs", {}).get(r)] if l]
            if all(self.close_leg(l, reason) for l in legs):
                return True
            sleep(10)
        return False

    # ---- one session
    def hedge(self, name, s):
        spot = self.spot()
        if not spot:
            return self.skip(name, s, "no index price from AngelOne at hedge time")
        atm = self.atm(spot)
        legs = {}
        notes = []
        for role, opt in (("HCE", "CE"), ("HPE", "PE")):
            c, why = self.pick_hedge(opt, atm)
            if not c:
                return self.skip(name, s, f"no {opt} hedge: {why}")
            legs[role] = self.new_leg(c, "BUY")
            notes.append(f"{opt} {why}")
        if not PAPER and not self.margin_fits(legs, atm, spot):
            return self.skip(name, s, getattr(self, "why", "not enough margin"))
        # buy both hedges and CONFIRM both fills before anything is sold
        s["legs"] = legs
        for role in ("HCE", "HPE"):
            leg = legs[role]
            if not self.open_leg(leg):
                self.unwind(s, "hedge pair not complete")
                s["legs"] = {k: v for k, v in legs.items() if v.get("entry") is not None}
                return self.skip(name, s, f"hedge {leg['symbol']} not filled ({leg.get('note', 'no price')}): "
                                          "straddle NOT sold")
        s.update(status="HEDGED", legs=legs, hedge_spot=r2(spot), atm_at_hedge=atm,
                 hedged_at=now_ist().strftime("%H:%M:%S"), note="; ".join(notes))
        self.save()
        L = legs
        log(f"{name}: hedges bought and confirmed: {L['HCE']['symbol']} @ {L['HCE']['entry']:.2f}, "
            f"{L['HPE']['symbol']} @ {L['HPE']['entry']:.2f}")
        tg(f"{TAG} · {self.st['index']} {name}\n🛡️ Hedges bought and confirmed ({self.st['lots']} lots, qty {self.st['qty']}): "
           f"{L['HCE']['symbol']} @ ₹{L['HCE']['entry']:.2f} · {L['HPE']['symbol']} @ ₹{L['HPE']['entry']:.2f}")
        return True

    def hedges_confirmed(self, s):
        L = s.get("legs", {})
        if not all(L.get(r, {}).get("entry") and L[r].get("exit") is None and not L[r].get("partial")
                   for r in ("HCE", "HPE")):
            return False
        if PAPER:
            return True
        for r in ("HCE", "HPE"):                  # live: AngelOne must still show both hedges (this bot's share)
            mine = self.own_net(L[r])
            if mine is None or mine < L[r]["qty"]:
                log(f"hedge {L[r]['symbol']} not confirmed in AngelOne positions (this bot's share {mine})")
                return False
        return True

    def margin_fits(self, hedges, atm, spot):
        """Live only: margin of the planned position (hedges + ATM straddle) vs AngelOne available funds."""
        ce, pe = self.contract(atm, "CE"), self.contract(atm, "PE")
        exch, qty = self.st["exch"], self.st["qty"]
        pos = [(exch, hedges["HCE"]["token"], qty, "BUY"), (exch, hedges["HPE"]["token"], qty, "BUY")]
        pos += [(exch, c["token"], qty, "SELL") for c in (ce, pe) if c]
        need = self.broker.margin(pos) or estimate_margin(spot, qty, True)
        have = self.broker.available_funds()
        if have is None:
            log("available funds unreadable; going ahead (AngelOne rejects orders without margin)")
            return True
        log(f"margin check: need ₹{need:,.0f}, available ₹{have:,.0f}")
        if have < need * 1.05:
            self.why = f"not enough margin: need ₹{need:,.0f}, available ₹{have:,.0f}"
            return False
        return True

    def sell(self, name, s):
        if not self.hedges_confirmed(s):
            self.unwind(s, "hedges not confirmed")
            return self.skip(name, s, "hedges not confirmed: straddle NOT sold")
        spot = self.spot()
        if not spot:
            self.unwind(s, "no index price")
            return self.skip(name, s, "no index price from AngelOne at entry time")
        atm = self.atm(spot)
        ce, pe = self.contract(atm, "CE"), self.contract(atm, "PE")
        if not (ce and pe):
            self.unwind(s, "ATM contract missing")
            return self.skip(name, s, f"ATM {atm:g} contracts missing")
        busy = strangle_tokens(self.today) if not PAPER else set()
        if ce["token"] in busy or pe["token"] in busy:
            self.unwind(s, "strike held by the Adaptive Strangle")
            return self.skip(name, s, f"ATM {atm:g} is held by the live Adaptive Strangle: not traded")
        for role, c in (("SCE", ce), ("SPE", pe)):
            leg = self.new_leg(c, "SELL")
            s["legs"][role] = leg
            if not self.open_leg(leg):
                self.unwind(s, "short leg not filled")
                if leg.get("entry") is None:
                    s["legs"].pop(role)
                return self.skip(name, s, f"{c['symbol']} not sold ({leg.get('note', 'no price')}): session closed")
            leg["sl"] = round(leg["entry"] * (1 + SL_PCT / 100), 2)
        s.update(status="OPEN", spot=r2(spot), atm=atm, entered_at=now_ist().strftime("%H:%M:%S"))
        self.save()
        self.margins(s, spot)
        self.save()
        self.write_sheet(name)
        L = s["legs"]
        prem = (L["SCE"]["entry"] + L["SPE"]["entry"]) * self.st["qty"]
        mtxt = f"₹{s['margin']:,.0f}" + (" (AngelOne)" if s["margin_src"] == "AngelOne API" else " (estimate)") \
            if s.get("margin") else "n/a"
        tg(f"{TAG} · {self.st['index']} {name} · expiry {self.st['expiry']} ({self.st['dte']} DTE)\n"
           f"🟢 Sold ATM {atm:g} straddle, spot {spot:,.1f}\n"
           f"CE {L['SCE']['symbol']} @ ₹{L['SCE']['entry']:.2f} (SL {L['SCE']['sl']:.2f}) · "
           f"PE {L['SPE']['symbol']} @ ₹{L['SPE']['entry']:.2f} (SL {L['SPE']['sl']:.2f})\n"
           f"Premium ₹{prem:,.0f} · margin for {self.st['lots']} lots with hedges {mtxt}"
           + (f", without hedges ₹{s['margin_naked']:,.0f}" if s.get("margin_naked") else "")
           + f"\nExit {s['exit_time']}")
        return True

    def margins(self, s, spot):
        exch, qty = self.st["exch"], self.st["qty"]
        L = s["legs"]
        full = [(exch, L[r]["token"], qty, L[r]["side"]) for r in ROLES]
        naked = [(exch, L[r]["token"], qty, "SELL") for r in ("SCE", "SPE")]
        m1 = m2 = None
        try:
            m1 = self.broker.margin(full)
            m2 = self.broker.margin(naked)
        except Exception as e:
            log(f"margin API error: {e}")
        if m1:
            s.update(margin=m1, margin_naked=m2, margin_src="AngelOne API")
        else:
            s.update(margin=estimate_margin(spot, qty, True), margin_naked=m2 or estimate_margin(spot, qty, False),
                     margin_src="estimate (AngelOne margin API did not answer)")
        log(f"margin: {s.get('margin')} (no hedges {s.get('margin_naked')}) from {s['margin_src']}")

    def skip(self, name, s, why):
        s.update(status="SKIPPED", note=(s.get("note", "") + "; " if s.get("note") else "") + why,
                 closed_at=now_ist().strftime("%H:%M:%S"))
        self.save()
        log(f"{name} skipped: {why}")
        tg(f"{TAG} · {self.st['index']} {name}\n⏭️ Not traded: {why}")
        self.write_sheet(name)
        return False

    def monitor(self, name, s, exit_at):
        trail = self.cfg()["trail"]
        last_save = 0.0
        while True:
            open_legs = [l for l in s["legs"].values() if l.get("exit") is None]
            if not open_legs:
                break
            if now_ist() >= exit_at:
                if self.unwind(s, "TIME EXIT", tries=1):
                    break
                sleep(10)
                continue
            q = self.broker.ltp({self.st["exch"]: [l["token"] for l in open_legs]})
            if q:
                self.data_fail_since = None
            elif self.data_fail_since is None:
                self.data_fail_since = time.time()
            elif time.time() - self.data_fail_since > DATA_FAIL_ALERT_SECS:
                tg(f"⚠️ {TAG}: no AngelOne prices for {DATA_FAIL_ALERT_SECS}s; stops are not being checked. Still retrying.")
                self.data_fail_since = time.time()
            for l in open_legs:
                if q.get(l["token"]):
                    l["last"] = q[l["token"]]
            for role in ("SCE", "SPE"):
                l = s["legs"][role]
                if l.get("exit") is None and l.get("last") and l["last"] >= l["sl"]:
                    if not self.close_leg(l, f"SL {SL_PCT:g}%"):
                        continue
                    self.write_sheet(name)
                    log(f"{name}: SL hit {l['symbol']} exit {l['exit']:.2f}")
                    tg(f"{TAG} · {self.st['index']} {name}\n🛑 Stop loss {l['symbol']}: sold {l['entry']:.2f}, "
                       f"bought back {l['exit']:.2f} (SL {l['sl']:.2f}) → ₹{leg_pnl(l):+,.0f}. "
                       f"Its hedge is sold now; the other side stays on.")
            self.sync_hand_close(name, s)
            self.close_orphan_hedges(name, s)
            if trail and ((self.st.get("trail") or {}).get("hit") or self.check_trail(trail)):
                if self.unwind(s, "TRAILING SL", tries=1):
                    break
                sleep(10)
                continue
            if time.time() - last_save > 30:
                self.save()
                last_save = time.time()
            self.sheetq.retry()
            sleep(POLL_SECS)

    def sync_hand_close(self, name, s):
        """Live: legs of this session the user closed by hand in the AngelOne app (hand_close.py, 10 Dec 2026) are
        booked at the user's fill from AngelOne's trade book (reason CLOSED BY HAND) and never traded again; a hedge
        whose short was closed this way is then sold by close_orphan_hedges (8 Dec rule). Read only: no order here."""
        if PAPER or not hasattr(self.broker, "_call"):
            return
        try:
            import hand_close as hc
        except Exception as e:
            log(f"hand_close not available: {e}")
            return
        if not hc.due(self.last_hc):
            return
        self.last_hc = time.time()
        legs = []
        for role, l in s.get("legs", {}).items():
            if l.get("entry") is None or l.get("exit") is not None:
                continue
            opened = None
            try:
                opened = dt.datetime.combine(self.today, dt.time.fromisoformat(l["entry_at"]), tzinfo=IST)
            except Exception:
                pass
            legs.append({"key": role, "token": l["token"], "symbol": l["symbol"], "exch": self.st["exch"],
                         "side": l["side"], "qty": l["qty"], "product": "INTRADAY", "opened_at": opened})
        found = hc.check("sns", legs, hc.fetch_from(self.broker), say=lambda t: tg(f"{TAG}: {t}", loud=True))
        done = []
        for f in found:
            l = s["legs"].get(f["key"])
            if f["action"] != "closed" or not l or l.get("exit") is not None:
                continue
            px = round(f["px"] or l.get("last") or l["entry"], 2)
            f["px"] = px
            l.update(exit=px, exit_at=now_ist().strftime("%H:%M:%S"), reason=hc.REASON, last=px, exit_src=f["src"])
            hc.note_event("sns", l["symbol"], l["qty"], px, f["src"])
            done.append(hc.text(f) + f" ₹{leg_pnl(l):+,.0f}")
        if done:
            self.save()
            self.write_sheet(name)
            tg(f"{TAG} · {self.st['index']} {name}\n" + "\n".join(done), loud=True)

    def close_orphan_hedges(self, name, s):
        """8 Dec 2026 (user): a hedge whose own short (HCE for SCE, HPE for SPE) is closed is sold at once,
        instead of being held to the session exit. Only this bot's quantity (close_leg sizes it from AngelOne's
        positions); a failed sale is tried again after HEDGE_RETRY_SECS. Also catches a stop hit before a restart."""
        L = s.get("legs", {})
        for short_role, hedge_role in (("SCE", "HCE"), ("SPE", "HPE")):
            sh, h = L.get(short_role), L.get(hedge_role)
            if not sh or not h or sh.get("entry") is None or sh.get("exit") is None:
                continue                      # no short sold on this side, or it is still on
            if h.get("entry") is None or h.get("exit") is not None:
                continue
            if time.time() < h.get("retry_at", 0):
                continue
            if self.close_leg(h, f"{short_role[1:]} short stopped"):
                h.pop("retry_at", None)
                self.save()
                self.write_sheet(name)
                log(f"{name}: hedge {h['symbol']} sold at {h['exit']:.2f} (its short {sh['symbol']} was stopped)")
                tg(f"{TAG} · {self.st['index']} {name}\n🛡️ Hedge {h['symbol']} sold @ {h['exit']:.2f} "
                   f"(bought {h['entry']:.2f}) → ₹{leg_pnl(h):+,.0f}, because {sh['symbol']} was stopped.", loud=False)
            else:
                h["retry_at"] = time.time() + HEDGE_RETRY_SECS

    def check_trail(self, trail):
        tr = self.st.setdefault("trail", {"peak": 0.0, "lock": None, "hit": False})
        pnl = day_gross(self.st)
        lots = self.st["lots"]
        if pnl > tr["peak"]:
            tr["peak"] = pnl
            lock = trail_lock(pnl, trail, lots)
            if lock is not None and (tr["lock"] is None or lock > tr["lock"]):
                if tr["lock"] is None:
                    tg(f"{TAG} · SENSEX\n🔒 Day profit ₹{pnl:,.0f}: trailing stop on, ₹{lock:,.0f} locked.")
                tr["lock"] = lock
        if tr["lock"] is not None and pnl <= tr["lock"]:
            tr.update(hit=True, hit_pnl=pnl, hit_at=now_ist().strftime("%H:%M:%S"))
            log(f"trailing stop hit: day profit {pnl:.0f} <= lock {tr['lock']:.0f}")
            return True
        return False

    def finish_session(self, name, s):
        s.update(status="CLOSED", closed_at=now_ist().strftime("%H:%M:%S"))
        self.save()
        self.write_sheet(name)
        gross, ch = session_money(self.st, s)
        if not PAPER:
            try:     # LIVE sessions also go to the 'Live P&L' tab (paper never does); live_ledger_check.py adds
                import live_ledger   # it at 15:48 from SnS_Paper_Trades if this row gets lost on the way
                shorts = [l for r, l in s["legs"].items() if r in ("SCE", "SPE") and l.get("entry") is not None]
                live_ledger.record("Sunshine & Sunset", f"{self.st['index']} {name} straddle "
                                   + " / ".join(l["symbol"] for l in shorts) + " + hedges",
                                   max((l["qty"] for l in shorts), default=0), gross, ch,
                                   ", ".join(sorted({str(l.get("reason")) for l in shorts if l.get("reason")})),
                                   ref=f"sns-{self.st.get('date', '')}-{self.st['index']}-{name}")
            except Exception as e:
                log(f"live ledger: {e}")
        L = s["legs"]
        parts = []
        for role in ROLES:
            l = L.get(role)
            if l and l.get("entry") is not None:
                parts.append(f"{l['symbol']} {l['entry']:.2f}→{(l['exit'] or 0):.2f} ({l['reason']}) ₹{leg_pnl(l):+,.0f}")
        tg(f"{TAG} · {self.st['index']} {name} closed\n" + "\n".join(parts)
           + f"\nSession: gross ₹{gross:+,.0f} · charges ₹{ch:,.0f} · net ₹{gross - ch:+,.0f}")

    def run_session(self, name, hedge_t, entry_t, exit_t):
        s = self.st["sessions"][name]
        if s["status"] in ("CLOSED", "SKIPPED"):
            return
        hedge_at, entry_at, exit_at = at(self.today, hedge_t), at(self.today, entry_t), at(self.today, exit_t)
        grace = dt.timedelta(minutes=ENTRY_GRACE_MIN)
        if (self.st.get("trail") or {}).get("hit"):
            self.unwind(s, "TRAILING SL (day done)")
            return self.skip(name, s, "trailing stop already hit today: day is over")
        if s["status"] == "WAIT":
            if now_ist() > entry_at + grace:
                return self.skip(name, s, f"bot was not running at {entry_t} (started {now_ist():%H:%M})")
            self.wait_until(hedge_at)
            if name == "PM":
                skip, why = self.pm_gate()
                if skip:
                    return self.skip(name, s, why)
            if not self.hedge(name, s):
                return
        if s["status"] == "HEDGED":
            self.wait_until(entry_at)
            if now_ist() > entry_at + grace:
                self.unwind(s, "late, straddle not sold")
                return self.skip(name, s, f"straddle not sold by {entry_t} + {ENTRY_GRACE_MIN} min")
            if not self.sell(name, s):
                return
        if s["status"] == "OPEN":
            self.monitor(name, s, exit_at)
            self.finish_session(name, s)

    def pm_gate(self):
        """Skip the afternoon when the intraday bots' combined day P&L is already >= 0 (pm_gate.py, 9 Dec 2026)."""
        try:
            import pm_gate
            self.save()                 # the gate reads this bot's own morning from the state file
            skip, why = pm_gate.skip_afternoon(self.today, MODE, lambda exch, toks: self.broker.ltp({exch: toks}),
                                               "sns")
        except Exception as e:
            skip, why = False, f"gate error ({e}), afternoon traded as usual"
        log(f"PM gate: {'SKIP' if skip else 'trade'} - {why}")
        self.st["pm_gate"] = why[:300]
        return skip, why

    def wait_until(self, t):
        while True:
            left = (t - now_ist()).total_seconds()
            if left <= 0:
                return
            self.sheetq.retry()
            sleep(min(left, 30))

    # ---- whole day
    def start(self):
        st = self.load()
        if st and st.get("done"):
            log(f"day already done ({st.get('status')}): nothing to do")
            return 0
        index, expiry, dte, contracts, reason = plan_day(self.today, self.loader)
        if index is None:
            if self.today.weekday() < 4 and is_trading_day(self.today):      # Mon-Thu: leave a NO TRADE row
                idx = index_for(self.today)
                self.st = {"date": self.today.isoformat(), "index": idx, "expiry": expiry, "dte": None, "lots": LOTS,
                           "qty": None, "exch": INDICES[idx]["exch"] if idx else None, "sessions": {},
                           "status": "NO TRADE", "note": reason, "done": True, "mode": MODE}
                self.save()
                if self.sheet or self.sheetq.reopen:
                    self.sheetq.write(DAILY_TAB, DAILY_HEAD, daily_row(self.st))
                tg(f"{TAG}: no trade today. {reason}.", loud=False)
            log(f"no trade today: {reason}")
            return 0
        self.contracts = contracts
        lot = next((c["lot"] for c in contracts if c["lot"] > 0), 0)
        if lot <= 0:
            raise RuntimeError(f"no lot size for {index} in the scrip master")
        cfg = INDICES[index]
        if not st:
            st = {"date": self.today.isoformat(), "index": index, "expiry": expiry, "dte": dte, "lots": LOTS,
                  "lot_size": lot, "qty": LOTS * lot, "exch": cfg["exch"], "mode": MODE,
                  "sessions": {n: {"status": "WAIT", "legs": {}, "hedge_time": h, "entry_time": e, "exit_time": x}
                               for n, h, e, x in cfg["sessions"]},
                  "trail": {"peak": 0.0, "lock": None, "hit": False} if cfg["trail"] else None,
                  "done": False, "started": now_ist().strftime("%H:%M:%S")}
            self.st = st
            self.save()
            tg(f"{TAG}: today {index}, expiry {expiry} ({dte} DTE), {LOTS} lots × {lot}. "
               + " · ".join(f"{n} hedges {h}, sell {e}, exit {x}" for n, h, e, x in cfg["sessions"])
               + (" · trailing stop on the day (₹2,000/lot → lock ₹750/lot)" if cfg["trail"] else ""), loud=False)
        else:
            self.st = st
            log(f"resuming today's state ({', '.join(f'{n} {s['status']}' for n, s in st['sessions'].items())})")
            if st.get("mode", "PAPER").upper() != MODE:
                tg(f"🚨 {TAG}: today's run started in {st.get('mode')} mode but the settings now say {MODE}. "
                   "Not resuming; CHECK ANGELONE for open positions.")
                return 1
        log(f"{index} expiry {expiry} ({dte} DTE), lot {lot}, qty {self.st['qty']}")

        first = min(at(self.today, h) for _, h, _, _ in cfg["sessions"])
        self.wait_until(first - dt.timedelta(minutes=2))
        if self.broker.smart is None:
            self.broker.login()
        if not PAPER:
            self.reconcile()
        for n, h, e, x in cfg["sessions"]:
            self.run_session(n, h, e, x)
        self.end_day()
        return 0

    def reconcile(self):
        """Live restart: a leg whose order was in flight when the bot stopped is checked against AngelOne."""
        for name, s in self.st["sessions"].items():
            for role, leg in list(s.get("legs", {}).items()):
                if leg.get("pending") and leg.get("entry") is None:
                    held = self.own_net(leg)
                    if held and held > 0:
                        px = self.broker.ltp({self.st["exch"]: [leg["token"]]}).get(leg["token"])
                        leg.update(entry=px, last=px, qty=held, pending=False, partial=held < self.st["qty"],
                                   entry_at=now_ist().strftime("%H:%M:%S"), note="found open at AngelOne after a restart")
                        tg(f"⚠️ {TAG}: after a restart {leg['symbol']} ({held}) was found open at AngelOne; "
                           "it is tracked and closed with its session.")
                    elif held == 0:
                        s["legs"].pop(role)
        self.save()

    def verify_flat(self):
        """Live: every symbol the bot traded today must be flat at AngelOne at the end of the day."""
        if PAPER:
            return True
        bad = []
        for s in self.st["sessions"].values():
            for leg in s.get("legs", {}).values():
                if leg.get("entry") is None:
                    continue
                mine = self.own_net(leg)
                if mine is None or mine != 0:
                    bad.append(f"{leg['symbol']} (this bot's share {mine})")
        if bad:
            tg(f"🚨 {TAG}: NOT FLAT at the end of the day: {', '.join(sorted(set(bad)))} (after taking out what the "
               "other bots hold). CHECK ANGELONE AND CLOSE MANUALLY if it is this bot's.")
        return not bad

    def end_day(self):
        self.verify_flat()
        self.st["done"] = True
        tr = self.st.get("trail") or {}
        self.st["status"] = "TRAIL HIT" if tr.get("hit") else (
            "TRADED" if any(s.get("legs") for s in self.st["sessions"].values()) else "SKIPPED")
        self.save()
        self.write_sheet(*self.st["sessions"].keys())
        lines = []
        tot_g = tot_c = 0.0
        for n, s in self.st["sessions"].items():
            g, c = session_money(self.st, s)
            tot_g += g
            tot_c += c
            lines.append(f"{n}: {s['status']}" + (f" net ₹{g - c:+,.0f}" if s.get("legs") else "")
                         + (f" · margin ₹{s['margin']:,.0f}" if s.get("margin") else ""))
        if tr.get("hit"):
            lines.append(f"Trailing stop hit at {tr.get('hit_at')} (peak ₹{tr['peak']:,.0f}, lock ₹{tr['lock']:,.0f})")
        tg(f"{TAG} · day done · {self.st['index']} {self.st['date']}\n" + "\n".join(lines)
           + f"\nDay: gross ₹{tot_g:+,.0f} · charges ₹{tot_c:,.0f} · net ₹{tot_g - tot_c:+,.0f}\n"
           "Sheet tabs SnS_Paper_Trades / SnS_Paper_Daily · dashboard tab \"Sunshine & Sunset paper\"."
           + (" No real orders." if PAPER else " LIVE orders at AngelOne."))


# ------------------------------------------------------------------ main
def run(today=None, broker=None, sheet="open", contracts_loader=load_contracts):
    today = today or now_ist().date()
    if not ENABLED:
        log("SNS_ENABLED=0: nothing to do")
        return 0
    if today.weekday() > 3:
        log(f"{today:%a %d %b}: not a Sunshine & Sunset day")
        return 0
    if not is_trading_day(today):
        return skip_once(today, "NSE holiday")
    event = key_event_today(today)
    if event:
        return skip_once(today, f"Key market event: {event}")
    reopen = sheet == "open"
    if reopen:
        sheet = open_sheet()
    day = Day(today, broker or Broker(), sheet, contracts_loader)
    if reopen:
        day.sheetq.reopen = open_sheet       # the sheet could not be opened at start (Google busy): try again later
    return day.start()


def status():
    p = os.path.join(STATE_DIR, f"sns_{now_ist():%Y%m%d}.json")
    if not os.path.exists(p):
        print("no state for today")
        return 0
    with open(p) as f:
        st = json.load(f)
    print(json.dumps(st, indent=1))
    return 0


def plan():
    today = now_ist().date()
    index, expiry, dte, contracts, reason = plan_day(today)
    if index is None:
        print(f"{today}: no trade ({reason})")
    else:
        print(f"{today}: {index} expiry {expiry} ({dte} DTE), {len(contracts)} contracts, lot {contracts[0]['lot']}")
        for n, h, e, x in INDICES[index]["sessions"]:
            print(f"  {n}: hedges {h}, sell {e}, exit {x}")
    return 0


def main(argv):
    if "status" in argv:
        return status()
    if "plan" in argv:
        return plan()
    try:
        return run()
    except Exception as e:
        import traceback
        traceback.print_exc()
        tg(f"⚠️ {TAG}: bot stopped with an error: {str(e)[:200]}. The cron watchdog restarts it within 5 minutes "
           "and it resumes from its saved state.")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
