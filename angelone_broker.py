"""
angelone_broker.py  --  AngelOne SmartAPI helper for the Lemonn v3 / v4 AngelOne bots
(lemonn_dual_session_v3_angelone.py, lemonn_nifty_sideways_v4_angelone.py).

Built from the live Adaptive Strangle (adaptive_strangle_v2.py): same SmartConnect login with
TOTP, same scrip master, same marketable-LIMIT exits that are re-priced after a confirmed cancel
(a single MARKET order on AngelOne was seen to stay open, 27 Nov 2026).

Several bots share ONE AngelOne account (Adaptive Strangle live, Sunshine & Sunset, ETF ki Dukan,
these two). Rules this module keeps so they do not trip over each other:
  * One shared session (ao_session.py logs in at 08:10 and out at 16:25), never a logout here. A rejected
    token ("Invalid Token", AG8001-AG8003) is answered by the renewed shared session or one fresh login.
  * Every API call goes through one throttle (MIN_CALL_GAP seconds apart within this process) and
    the order book is read at most once per ORDER_BOOK_MAX_AGE seconds, so the live bot keeps most
    of the account's request allowance. An "exceeding access rate" answer is retried once.
  * A bot only ever closes ITS OWN quantity (trade() sizes every order from what the bot holds),
    never "flatten the symbol to zero", because another bot may hold the same strike.
  * others_expected() adds up what the OTHER bots' state files say they hold, so a restart can
    compare AngelOne's net position with this bot's own share.
  * The scrip master (a ~40 MB download) is fetched once a day and a slim NIFTY / SENSEX copy is
    shared by both bots through state/ao_master_<date>.json (file lock), to keep VM memory low.

No secrets are stored here: credentials come from /etc/trade-config/config.env (API_KEY, CLIENT_CODE,
PIN, TOTP_SECRET). LEMONN_AO_API_KEY (separate app key) is used only with AO_SHARED_SESSION=0.
"""
import datetime
import json
import math
import os
import time
import urllib.request
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIP_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"

TICK = 0.05
TERMINAL = {"complete", "rejected", "cancelled", "canceled"}
TOKEN_ERRORS = ("Invalid Token", "AG8001", "AG8002", "AG8003", "Token Expired", "invalid token")
RATE_ERRORS = ("exceeding access rate", "Access denied because of exceeding", "AB1004", "Too many requests")

# Index tokens (AngelOne): NIFTY 50 and NIFTY BANK on NSE, SENSEX on BSE, India VIX on NSE.
# BANKNIFTY was added 7 Dec 2026 for the SAHI BTST bot (sahi_btst/); the other bots only read their own index.
SPOT = {"NIFTY": ("NSE", "99926000"), "SENSEX": ("BSE", "99919000"), "BANKNIFTY": ("NSE", "99926009")}
FNO_EXCH = {"NIFTY": "NFO", "SENSEX": "BFO", "BANKNIFTY": "NFO"}
VIX_TOKEN_DEFAULT = "99926017"


def _env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


# AngelOne's intraday (MIS) auto square-off. From 7 Dec 2026 NSE F&O trades to 15:45 and brokers moved their
# square-off later: AngelOne 15:25 (user confirmed 7 Dec; it was 15:10). Override with AO_INTRADAY_SQUAREOFF=HH:MM in config.env.
# The Lemonn bots retry failed exits until 1 minute before it, and from then on check AngelOne before buying back.
_sq_h, _sq_m = (int(x) for x in _env("AO_INTRADAY_SQUAREOFF", "15:25").split(":"))
INTRADAY_SQUAREOFF = (_sq_h, _sq_m)
LAST_EXIT_TRY = divmod(_sq_h * 60 + _sq_m - 1, 60)               # (15, 24) by default
MIN_CALL_GAP = float(_env("AO_MIN_CALL_GAP", "0.35"))         # seconds between this bot's API calls
ORDER_BOOK_MAX_AGE = float(_env("AO_ORDER_BOOK_MAX_AGE", "1.0"))
MAX_RELOGINS = int(_env("AO_MAX_RELOGINS", "4"))
ORDER_WAIT_SECS = int(_env("AO_ORDER_WAIT_SECS", "5"))         # per marketable-limit attempt
LIMIT_BUFFERS_PCT = [float(x) for x in _env("AO_LIMIT_BUFFERS_PCT", "1,3,6,10,15,25,40").split(",") if x.strip()]
MAX_ORDER_QTY = {"NFO": int(_env("AO_MAX_ORDER_QTY_NFO", "1755")),   # under NSE's NIFTY freeze qty 1800
                 "BFO": int(_env("AO_MAX_ORDER_QTY_BFO", "1000"))}   # SENSEX freeze qty 1000


def now_ist() -> datetime.datetime:
    return datetime.datetime.now(IST)


def tick_up(px: float) -> float:
    return round(math.ceil(round(max(TICK, px) / TICK, 6)) * TICK, 2)


def tick_down(px: float) -> float:
    return max(TICK, round(math.floor(round(px / TICK, 6)) * TICK, 2))


def tick(px: float) -> float:
    return round(round(max(TICK, px) / TICK) * TICK, 2)


# ------------------------------------------------------------------ sheet tabs
def add_header_cells(ws, start_col: int, names) -> None:
    """Write `names` into row 1 from column `start_col` (1-based), growing the tab's grid first. A tab made with
    cols=len(old header) has no room for new header cells, and writing past the grid fails with 'exceeds grid
    limits' - which lost the Lemonn v4 day rows from 4 Dec 2026 (the hedge columns) and the v3 rows (Margin ₹)."""
    names = list(names)
    if not names:
        return
    need = start_col - 1 + len(names) - int(getattr(ws, "col_count", 0) or 0)
    if need > 0:
        ws.add_cols(need)
    for i, h in enumerate(names):
        ws.update_cell(1, start_col + i, h)


# ------------------------------------------------------------------ scrip master
def load_index_master(today: datetime.date, state_dir: str, log=print) -> Dict:
    """Slim scrip master for the indices in FNO_EXCH (NIFTY, SENSEX, BANKNIFTY):
    {"date", "names", "options": [...], "futures": [...], "vix_token"}.
    options/futures rows: {name, symbol, token, exch, strike, opt, expiry (iso), lot}.
    Downloaded once a day; the other bots read the cached copy. A cached copy written before an index was
    added to FNO_EXCH (no "names", or a name missing) is downloaded again."""
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, f"ao_master_{today:%Y%m%d}.json")
    lock = open(path + ".lock", "w")
    try:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        except Exception:
            pass
        if os.path.exists(path):
            try:
                with open(path) as f:
                    cached = json.load(f)
                if set(cached.get("names") or ("NIFTY", "SENSEX")) >= set(FNO_EXCH):
                    return cached
                log("Cached scrip master lacks an index (e.g. BANKNIFTY): downloading it again")
            except Exception:
                pass
        raw, err = None, None
        for _ in range(3):
            try:
                raw = json.loads(urllib.request.urlopen(SCRIP_URL, timeout=90).read())
                break
            except Exception as e:
                err = e
                time.sleep(5)
        if raw is None:
            # fall back to the newest cached copy of the last 4 days
            for back in range(1, 5):
                old = os.path.join(state_dir, f"ao_master_{today - datetime.timedelta(days=back):%Y%m%d}.json")
                if os.path.exists(old):
                    log(f"⚠️ Scrip master download failed ({err}); using {os.path.basename(old)}")
                    with open(old) as f:
                        return json.load(f)
            raise RuntimeError(f"AngelOne scrip master unavailable: {err}")
        out = {"date": str(today), "names": sorted(FNO_EXCH), "options": [], "futures": [],
               "vix_token": VIX_TOKEN_DEFAULT}
        for r in raw:
            name, inst, exch = r.get("name"), r.get("instrumenttype"), r.get("exch_seg")
            if name == "INDIA VIX" and exch == "NSE":
                out["vix_token"] = str(r.get("token"))
                continue
            if name not in FNO_EXCH or exch != FNO_EXCH[name] or inst not in ("OPTIDX", "FUTIDX"):
                continue
            try:
                exp = datetime.datetime.strptime(str(r["expiry"]), "%d%b%Y").date()
            except (KeyError, ValueError):
                continue
            if exp < today:
                continue
            sym = str(r.get("symbol", ""))
            row = {"name": name, "symbol": sym, "token": str(r["token"]), "exch": exch,
                   "expiry": exp.isoformat(), "lot": int(float(r.get("lotsize") or 0))}
            if inst == "OPTIDX":
                if not sym.endswith(("CE", "PE")):
                    continue
                row.update(strike=float(r.get("strike") or 0) / 100.0, opt=sym[-2:])
                out["options"].append(row)
            else:
                out["futures"].append(row)
        del raw
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(out, f)
        os.replace(tmp, path)
        return out
    finally:
        try:
            lock.close()
        except Exception:
            pass


# ------------------------------------------------------------------ other bots on the same account
def others_expected(today: datetime.date, exch: str, me: str, state_dir: str,
                    root: Optional[str] = None) -> Dict[str, int]:
    """Net quantity per token that the OTHER bots on this AngelOne account say they hold right now
    (live INTRADAY positions only; a paper bot holds nothing at the broker). Sources:
      state/lemonn_ao_v3_<date>.json, state/lemonn_ao_v4_<date>.json   (these bots, minus `me`)
      state/orb_retest_<date>.json                                       (ORB Retest credit spread, INTRADAY)
      state/ob_ce3_<date>.json, ob_pe3_, ob_ce5_                         (option buyers, option_buy/, INTRADAY BUY legs)
      run_lock_<date>_live.json                                        (Adaptive Strangle, NFO)
      sunshine_sunset/state/sns_<yyyymmdd>.json                        (Sunshine & Sunset, when live, unless me="sns")
    root: folder holding run_lock_*.json and sunshine_sunset/ (default: this repo). The one copy of this logic:
    Sunshine & Sunset uses it too since 8 Dec 2026 (it had its own copy). The carry-forward bots (MACD, SAHI,
    45-21) trade NRML, which AngelOne books apart from INTRADAY, so they are not in this sum.
    Unreadable files are skipped (the caller says so on Telegram)."""
    root = root or HERE
    out: Dict[str, int] = {}

    def add(tok, side, qty):
        out[str(tok)] = out.get(str(tok), 0) + (-int(qty) if str(side).upper() == "SELL" else int(qty))

    for name in ("lemonn_ao_v3", "lemonn_ao_v4", "orb_retest", "ob_ce3", "ob_pe3", "ob_ce5"):
        if name == me:
            continue
        st = _read(os.path.join(state_dir, f"{name}_{today:%Y%m%d}.json"))
        if not st or st.get("paper", True) or st.get("exch", "NFO") != exch:
            continue
        for d in st.get("legs") or []:
            if d.get("active"):
                add(d.get("token"), d.get("side"), d.get("qty") or 0)
    if exch == "NFO" and me != "adaptive":
        st = _read(os.path.join(root, f"run_lock_{today}_live.json"))
        if st and not st.get("paper", False):
            for d in st.get("legs") or []:
                if d.get("active"):
                    add(d.get("token"), d.get("side"), d.get("qty") or 0)
    st = None if me == "sns" else _read(os.path.join(root, "sunshine_sunset", "state", f"sns_{today:%Y%m%d}.json"))
    if st and str(st.get("mode", "PAPER")).upper() == "LIVE" and st.get("exch") == exch:
        for s in (st.get("sessions") or {}).values():
            for d in (s.get("legs") or {}).values():
                if d.get("entry") is not None and d.get("exit") is None:
                    add(d.get("token"), d.get("side"), d.get("qty") or 0)
    return {k: v for k, v in out.items() if v}


def others_symbols(today: datetime.date, me: str, state_dir: str) -> Dict[str, str]:
    """{token: bot name} of every open LIVE leg of the Adaptive Strangle (the one bot whose exit brings
    the broker's net quantity of a symbol to zero, so it must never share a symbol with these bots)."""
    st = _read(os.path.join(HERE, f"run_lock_{today}_live.json"))
    if not st or st.get("paper", False):
        return {}
    return {str(d.get("token")): "Adaptive Strangle" for d in st.get("legs") or [] if d.get("active")}


def _read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


# ------------------------------------------------------------------ broker
class AngelBroker:
    # Product of every order this helper places. INTRADAY for the Lemonn bots; a positional bot (SAHI BTST)
    # sets PRODUCT = "CARRYFORWARD" (NRML) in its subclass so AngelOne's 15:25 square-off never touches it.
    PRODUCT = "INTRADAY"

    def __init__(self, log=print, alert=None):
        self.smart = None
        self.log = log
        self.alert = alert or log
        self.relogins = 0
        self._last_call = 0.0
        self._book = None
        self._book_at = 0.0
        self.api_key = _env("LEMONN_AO_API_KEY", _env("API_KEY"))
        self.client = _env("CLIENT_CODE")
        self.pin = _env("PIN")
        self.totp = _env("TOTP_SECRET")

    # ---- session
    def login(self):
        """The AngelOne session shared by every AngelOne bot (ao_session.py: login 08:10, logout 16:25).
        With AO_SHARED_SESSION=0 this bot logs in on its own (LEMONN_AO_API_KEY if set), as before."""
        import ao_session
        if ao_session.SHARED:
            self.smart = ao_session.connect("lemonn", log=self.log, timeout=15)
            return
        missing = [k for k, v in {"API_KEY": self.api_key, "CLIENT_CODE": self.client, "PIN": self.pin,
                                  "TOTP_SECRET": self.totp}.items() if not v]
        if missing:
            raise RuntimeError("Missing AngelOne settings in /etc/trade-config/config.env: " + ", ".join(missing))
        import pyotp
        from SmartApi import SmartConnect
        try:
            self.smart = SmartConnect(api_key=self.api_key, timeout=15)
        except TypeError:   # older SmartApi without a timeout argument
            self.smart = SmartConnect(api_key=self.api_key)
        for attempt in range(1, 4):
            try:
                res = self.smart.generateSession(self.client, self.pin, pyotp.TOTP(self.totp).now())
                if res and res.get("status"):
                    self.log("✅ AngelOne session ok (this bot never logs out: other bots share the account).")
                    return
                self.log(f"⚠️ AngelOne login attempt {attempt} rejected: {res}")
            except Exception as e:
                self.log(f"⚠️ AngelOne login attempt {attempt} error: {e}")
            time.sleep(max(3.0, 30.5 - (time.time() % 30)) if attempt > 1 else 3.0)
        raise RuntimeError("AngelOne authentication failed after 3 attempts.")

    def _throttle(self):
        wait = MIN_CALL_GAP - (time.time() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.time()

    def _call(self, fn, *args):
        """One SmartAPI call, throttled. Rate-limit answers are retried once after 1.2 s; a rejected
        token is answered with one fresh login and one retry. Never raises."""
        res = None
        for attempt in range(3):
            self._throttle()
            try:
                res = getattr(self.smart, fn)(*args)
            except Exception as e:
                res = {"status": False, "message": str(e)}
            ok = (isinstance(res, dict) and res.get("status")) or (isinstance(res, str) and res.strip())
            if ok:
                return res
            txt = str(res)[:300]
            # getCandleData is already retried account-wide by ao_session (candle slot), so not again here
            if any(s.lower() in txt.lower() for s in RATE_ERRORS) and attempt == 0 \
                    and not (fn == "getCandleData" and hasattr(type(self.smart), "_candle_call")):
                time.sleep(1.2)
                continue
            if self._token_rejected(res) and attempt < 2:
                if not self._relogin():
                    return res
                continue
            return res
        return res

    @staticmethod
    def _token_rejected(res) -> bool:
        if isinstance(res, str) and res.strip():
            return False
        if isinstance(res, dict) and res.get("status"):
            return False
        txt = str(res)[:300].lower()
        return any(s.lower() in txt for s in TOKEN_ERRORS)

    def _relogin(self) -> bool:
        if self.relogins >= MAX_RELOGINS:
            return False
        self.relogins += 1
        self.log(f"⚠️ AngelOne token rejected; logging in again ({self.relogins}/{MAX_RELOGINS})")
        try:
            if hasattr(self.smart, "reauth"):          # shared session: take the renewed one, or log in once
                return bool(self.smart.reauth())
            self.login()
            return True
        except Exception as e:
            self.log(f"⚠️ re-login failed: {e}")
            return False

    # ---- market data
    def ltp(self, exch: str, tokens: List[str]) -> Dict[str, float]:
        toks = sorted({str(t) for t in tokens if t})
        out: Dict[str, float] = {}
        for i in range(0, len(toks), 50):
            res = self._call("getMarketData", "LTP", {exch: toks[i:i + 50]})
            if isinstance(res, dict) and res.get("status") and res.get("data"):
                for q in res["data"].get("fetched", []) or []:
                    p = float(q.get("ltp") or 0)
                    if p > 0:
                        out[str(q.get("symbolToken"))] = p
        return out

    def full(self, exch: str, token: str) -> Dict[str, float]:
        """FULL quote: ltp, open, high, low, close (= previous close), avg (VWAP), bid, ask, upper, lower.
        Empty dict if unavailable."""
        res = self._call("getMarketData", "FULL", {exch: [str(token)]})
        try:
            q = res["data"]["fetched"][0]
        except Exception:
            return {}
        depth = q.get("depth") or {}
        bids = [float(d.get("price") or 0) for d in (depth.get("buy") or []) if float(d.get("price") or 0) > 0]
        asks = [float(d.get("price") or 0) for d in (depth.get("sell") or []) if float(d.get("price") or 0) > 0]
        f = lambda k: float(q.get(k) or 0)
        return {"ltp": f("ltp"), "open": f("open"), "high": f("high"), "low": f("low"),
                "close": f("close") or f("previousClose"), "avg": f("avgPrice"),
                "bid": max(bids) if bids else 0.0, "ask": min(asks) if asks else 0.0,
                "upper": f("upperCircuit"), "lower": f("lowerCircuit")}

    def candles(self, exch: str, token: str, interval: str, start: datetime.datetime,
                end: datetime.datetime) -> List[dict]:
        """getCandleData -> [{t, o, h, l, c, v}] with t = candle start (IST). interval: ONE_MINUTE, FIVE_MINUTE..."""
        res = self._call("getCandleData", {"exchange": exch, "symboltoken": str(token), "interval": interval,
                                           "fromdate": start.strftime("%Y-%m-%d %H:%M"),
                                           "todate": end.strftime("%Y-%m-%d %H:%M")})
        out = []
        for c in ((res or {}).get("data") if isinstance(res, dict) else None) or []:
            try:
                t = datetime.datetime.fromisoformat(str(c[0]))
                t = t.astimezone(IST) if t.tzinfo else t.replace(tzinfo=IST)
                out.append({"t": t, "o": float(c[1]), "h": float(c[2]), "l": float(c[3]), "c": float(c[4]),
                            "v": float(c[5] if len(c) > 5 else 0)})
            except Exception:
                continue
        if not out:
            self.log(f"⚠️ getCandleData {exch}/{token} {interval}: {str(res)[:160]}")
        return out

    def funds(self) -> Optional[float]:
        res = self._call("rmsLimit")
        try:
            d = res.get("data") or {}
            return float(d.get("net") or d.get("availablecash") or 0)
        except Exception:
            return None

    def margin(self, positions: List[Tuple[str, str, int, str]]) -> Optional[float]:
        """positions [(exch, token, qty, BUY/SELL)] -> margin AngelOne would block (INTRADAY), or None."""
        params = {"positions": [{"exchange": e, "qty": int(q), "price": 0, "productType": self.PRODUCT,
                                 "token": str(t), "tradeType": s, "orderType": "MARKET"}
                                for e, t, q, s in positions]}
        res = self._call("getMarginApi", params)
        try:
            v = float(res["data"]["totalMarginRequired"])
            return v if v > 0 else None
        except Exception:
            self.log(f"margin API: {str(res)[:160]}")
            return None

    # ---- orders and positions
    def order_book(self, fresh=False) -> Optional[List[dict]]:
        if not fresh and self._book is not None and time.time() - self._book_at < ORDER_BOOK_MAX_AGE:
            return self._book
        res = self._call("orderBook")
        if isinstance(res, dict) and res.get("status"):
            self._book, self._book_at = res.get("data") or [], time.time()
            return self._book
        return None

    def order_info(self, oid: str, fresh=False) -> Optional[dict]:
        for o in self.order_book(fresh) or []:
            if str(o.get("orderid")) == str(oid):
                return o
        return None

    @staticmethod
    def status_of(info) -> str:
        return str((info or {}).get("orderstatus") or (info or {}).get("status") or "").lower()

    @staticmethod
    def filled_of(info) -> int:
        return int(float((info or {}).get("filledshares") or 0))

    @staticmethod
    def avg_of(info) -> float:
        return float((info or {}).get("averageprice") or 0)

    def place(self, exch, symbol, token, side, qty, price=0.0, ordertype="LIMIT", variety="NORMAL",
              trigger=0.0) -> Optional[str]:
        params = {"variety": variety, "tradingsymbol": symbol, "symboltoken": str(token),
                  "transactiontype": side.upper(), "exchange": exch, "ordertype": ordertype,
                  "producttype": self.PRODUCT, "duration": "DAY", "price": f"{price:.2f}",
                  "squareoff": "0", "stoploss": "0", "quantity": str(int(qty))}
        if trigger:
            params["triggerprice"] = f"{trigger:.2f}"
        res = None
        for attempt in range(2):
            self._throttle()
            try:
                res = self.smart.placeOrder(params)
            except Exception as e:
                res = {"status": False, "message": str(e)}
            # another bot's logout (or the nightly expiry) can end this session: log in again, send once more
            if attempt == 0 and self._token_rejected(res):
                self.log(f"⚠️ placeOrder {side} {symbol}: token rejected; logging in again")
                if not self._relogin():
                    break
                continue
            break
        if isinstance(res, dict):
            d = res.get("data") if res.get("status") else None
            if not d:
                self.log(f"⚠️ placeOrder {side} {symbol} not accepted: {str(res)[:200]}")
                return None
            res = d if isinstance(d, str) else d.get("orderid")
        self._book = None                              # the next read must see the new order
        return str(res).strip() if res else None

    def wait_terminal(self, oid, secs) -> Optional[dict]:
        info = None
        deadline = time.time() + secs
        while time.time() < deadline:
            time.sleep(1.0)
            info = self.order_info(oid, fresh=True) or info
            if self.status_of(info) in TERMINAL:
                return info
        return info

    def cancel_confirm(self, oid, variety="NORMAL") -> Optional[dict]:
        """Cancel one order and wait until the order book shows it finished (complete / cancelled /
        rejected). Returns its last info, or None if that could not be confirmed."""
        for _ in range(3):
            info = self.order_info(oid, fresh=True)
            if self.status_of(info) in TERMINAL:
                return info
            self._throttle()
            try:
                self.smart.cancelOrder(str(oid), variety)
            except Exception as e:
                self.log(f"⚠️ cancelOrder {oid}: {e}")
            info = self.wait_terminal(oid, 6)
            if self.status_of(info) in TERMINAL:
                return info
        return None

    def limit_price(self, side, q, attempt) -> float:
        """Marketable limit: through the best ask (BUY) / bid (SELL), wider on every attempt, inside the
        circuit limits, on the 0.05 tick."""
        buf = LIMIT_BUFFERS_PCT[min(attempt, len(LIMIT_BUFFERS_PCT) - 1)] / 100.0
        ltp, bid, ask = q.get("ltp") or 0, q.get("bid") or 0, q.get("ask") or 0
        if side == "BUY":
            ref = max(ltp, ask)
            px = max(ref * (1 + buf), ref + 0.5)
            if q.get("upper"):
                px = min(px, q["upper"])
            return tick_up(px)
        ref = min(x for x in (ltp, bid) if x > 0) if (ltp > 0 or bid > 0) else 0
        px = min(ref * (1 - buf), ref - 0.5)
        if q.get("lower"):
            px = max(px, q["lower"])
        return tick_down(px)

    def trade(self, exch, symbol, token, side, qty, attempts=7, max_price=None) -> Tuple[Optional[float], int, str]:
        """Buy/sell exactly `qty` (the bot's own quantity) with marketable LIMIT orders, re-priced wider
        after each confirmed cancel. Returns (avg_price or None, filled_qty, problem).
        max_price (BUY only): the limit never goes above it, and no order is sent while the price is above it
        (problem "price above ...")."""
        side = side.upper()
        filled, value, problem = 0, 0.0, ""
        for attempt in range(attempts):
            rem = qty - filled
            if rem <= 0:
                break
            rem = min(rem, MAX_ORDER_QTY.get(exch, rem))
            q = self.full(exch, token)
            if not (q.get("ltp") or q.get("bid") or q.get("ask")):
                problem = "no quote"
                time.sleep(1)
                continue
            px = self.limit_price(side, q, attempt)
            if max_price and side == "BUY":
                now_px = q.get("ltp") or q.get("ask") or 0
                if now_px > max_price:
                    problem = f"price above {max_price:.2f} (now {now_px:.2f})"
                    break
                px = min(px, tick_down(max_price))
            oid = self.place(exch, symbol, token, side, rem, px)
            if not oid:
                problem = "order not accepted"
                time.sleep(1)
                continue
            self.log(f"LIVE {side} {rem} {symbol} LIMIT {px} -> order {oid}")
            info = self.wait_terminal(oid, ORDER_WAIT_SECS)
            if self.status_of(info) not in TERMINAL:
                info = self.cancel_confirm(oid)
                if info is None:
                    problem = f"order {oid} could not be cancelled"
                    self.alert(f"🚨 {side} {symbol}: order {oid} neither filled nor cancelled. "
                               f"CHECK ANGELONE ORDER BOOK MANUALLY.")
                    break
            st = self.status_of(info)
            f = self.filled_of(info)
            if st == "complete" and not f:
                f = rem
            if f:
                filled += f
                value += f * (self.avg_of(info) or px)
            if st == "rejected":
                problem = f"rejected: {(info or {}).get('text', '')}"[:160]
                self.alert(f"❌ {side} {symbol} order rejected: {(info or {}).get('text', '')}"[:300])
                if any(w in problem.lower() for w in ("margin", "fund", "rms", "insufficient", "freeze")):
                    break
        return (round(value / filled, 2) if filled else None), filled, problem

    def place_sl(self, exch, symbol, token, qty, trigger, limit) -> Optional[str]:
        """Resting stop-loss limit BUY (variety STOPLOSS) for a short leg."""
        return self.place(exch, symbol, token, "BUY", qty, price=limit, ordertype="STOPLOSS_LIMIT",
                          variety="STOPLOSS", trigger=trigger)

    def modify_sl(self, oid, exch, symbol, token, qty, trigger, limit) -> bool:
        params = {"variety": "STOPLOSS", "orderid": str(oid), "ordertype": "STOPLOSS_LIMIT",
                  "producttype": self.PRODUCT, "duration": "DAY", "price": f"{limit:.2f}",
                  "triggerprice": f"{trigger:.2f}", "quantity": str(int(qty)), "tradingsymbol": symbol,
                  "symboltoken": str(token), "exchange": exch}
        res = self._call("modifyOrder", params)
        self._book = None
        return bool(isinstance(res, dict) and res.get("status"))

    def positions(self, exch: str) -> Optional[Dict[str, int]]:
        """Net INTRADAY quantity per token on `exch` (all bots together), or None if unreadable."""
        for i in range(3):
            res = self._call("position")
            if isinstance(res, dict) and res.get("status"):
                out: Dict[str, int] = {}
                for p in res.get("data") or []:
                    if p.get("exchange") != exch or str(p.get("producttype") or "INTRADAY").upper() != "INTRADAY":
                        continue
                    t = str(p.get("symboltoken"))
                    out[t] = out.get(t, 0) + int(float(p.get("netqty") or 0))
                return out
            time.sleep(1 + i)
        return None
