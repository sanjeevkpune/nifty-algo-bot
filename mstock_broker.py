"""
mstock_broker.py  --  m.Stock (Mirae Asset) Trading API "Type B" helper with the same interface as
angelone_broker.AngelBroker, so an AngelOne bot can later be pointed at m.Stock with few changes.

Why Type B: m.Stock offers two API flavours. Type B uses AngelOne SmartAPI's field names (variety,
tradingsymbol, symboltoken, producttype INTRADAY/CARRYFORWARD, ordertype LIMIT/STOPLOSS_LIMIT, order book
with orderstatus/filledshares/averageprice, positions with netqty), so our AngelOne code maps almost 1:1.
Docs: https://tradingapi.mstock.com/docs/v1/typeB/User/  (read 7 Dec 2026).

No m.Stock SDK is used: the official one (mStock-TradingApi-B) turns TLS checking off and writes every
request, headers included, to mconnect.log in the working folder. This file calls the REST API with
requests, TLS on, and never logs a token.

Login (once a day, no phone needed): POST connect/login {clientcode, password} -> refreshToken, then
POST session/verifytotp {refreshToken, totp} with the API key -> jwtToken (valid until midnight).
TOTP must be enabled once at trade.mstock.com > menu > Products > Trading APIs > Enable TOTP; without it
m.Stock sends an SMS OTP and a bot cannot log in. The token is cached in state/mstock_session_<date>.json
(chmod 600) so several runs on one day log in once. m.Stock locks the login after ~10 wrong passwords,
so a process tries at most MS_MAX_LOGINS times and a day stops after 3 failed logins (state file).

Settings (from /etc/trade-config/mstock.env, written at boot from the VM metadata by setup_vm_extras.sh):
  MSTOCK_API_KEY, MSTOCK_CLIENT_CODE, MSTOCK_PASSWORD, MSTOCK_TOTP_SECRET
  MS_ORDERS_ENABLED=1   needed (with a confirmed user go-ahead) before place() sends anything. Default: off,
                        place() refuses and returns None, so this helper is read-only unless switched on.

Rate limits (docs): orders 30/s, 250/min; historical ("data") 1/s, 1000/min; quotes 20/s.
"""
import datetime
import json
import math
import os
import time
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("MSTOCK_ROOT_URL", "https://api.mstock.trade/").rstrip("/") + "/"
P = "openapi/typeb/"

TICK = 0.05
TERMINAL = {"complete", "completed", "traded", "executed", "rejected", "cancelled", "canceled"}
DONE = {"complete", "completed", "traded", "executed"}
TOKEN_ERRORS = ("IA401", "IA403", "Invalid request", "Incorrect auth", "TokenException", "token", "expired")

# Index tokens from the m.Stock Annexure (not AngelOne's 999260xx numbers).
SPOT = {"NIFTY": ("NSE", "26000"), "BANKNIFTY": ("NSE", "26009"), "SENSEX": ("BSE", "51")}
VIX = ("NSE", "26017")
FNO_EXCH = {"NIFTY": "NFO", "SENSEX": "BFO", "BANKNIFTY": "NFO"}
MAX_ORDER_QTY = {"NFO": 1755, "BFO": 1000}


def _env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def load_env_file(path="/etc/trade-config/mstock.env"):
    """KEY=VALUE lines into os.environ (existing values win). Missing file: nothing happens."""
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


MIN_CALL_GAP = float(_env("MS_MIN_CALL_GAP", "0.25"))
HIST_GAP = float(_env("MS_HIST_GAP", "1.1"))          # historical API: 1 request per second
ORDER_BOOK_MAX_AGE = float(_env("MS_ORDER_BOOK_MAX_AGE", "1.0"))
ORDER_WAIT_SECS = int(_env("MS_ORDER_WAIT_SECS", "5"))
LIMIT_BUFFERS_PCT = [float(x) for x in _env("MS_LIMIT_BUFFERS_PCT", "1,3,6,10,15,25,40").split(",") if x.strip()]
MAX_LOGINS = int(_env("MS_MAX_LOGINS", "2"))
MAX_FAILED_LOGINS_PER_DAY = 3


def now_ist() -> datetime.datetime:
    return datetime.datetime.now(IST)


def tick_up(px: float) -> float:
    return round(math.ceil(round(max(TICK, px) / TICK, 6)) * TICK, 2)


def tick_down(px: float) -> float:
    return max(TICK, round(math.floor(round(px / TICK, 6)) * TICK, 2))


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _ok(res) -> bool:
    return isinstance(res, dict) and str(res.get("status")).lower() in ("true", "success", "1")


# ------------------------------------------------------------------ scrip master
def parse_master(raw, today: datetime.date, names=FNO_EXCH) -> Dict:
    """m.Stock scrip master rows -> slim {date, names, options, futures} like angelone_broker.load_index_master.
    m.Stock rows: {token, symbol, name, expiry "23Oct2025", strike, lotsize, instrumenttype, exch_seg}.
    Note: in m.Stock's sample 'symbol' is the underlying (SENSEX) and 'name' the contract (SENSEX25O2382700CE),
    the other way round from AngelOne, and the strike may or may not be x100. Both are handled."""
    out = {"date": str(today), "names": sorted(names), "options": [], "futures": []}
    for r in raw:
        a, b = str(r.get("symbol") or ""), str(r.get("name") or "")
        under, contract = (a, b) if (a in names and b not in names) else (b, a)
        exch, inst = str(r.get("exch_seg") or r.get("exchange") or ""), str(r.get("instrumenttype") or "")
        if under not in names or exch != names[under] or inst not in ("OPTIDX", "FUTIDX"):
            continue
        exp = None
        for fmt in ("%d%b%Y", "%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y"):
            try:
                exp = datetime.datetime.strptime(str(r.get("expiry") or ""), fmt).date()
                break
            except ValueError:
                continue
        if exp is None or exp < today:
            continue
        row = {"name": under, "symbol": contract, "token": str(r.get("token")), "exch": exch,
               "expiry": exp.isoformat(), "lot": int(_f(r.get("lotsize")))}
        if inst == "OPTIDX":
            opt = contract[-2:].upper()
            if opt not in ("CE", "PE"):
                opt = str(r.get("optiontype") or "").upper()
                if opt not in ("CE", "PE"):
                    continue
            k = _f(r.get("strike"))
            if k > 500000:            # x100 form (NIFTY 26000 -> 2600000)
                k /= 100.0
            row.update(strike=k, opt=opt)
            out["options"].append(row)
        else:
            out["futures"].append(row)
    return out


def _parse_master_payload(content: bytes, ctype: str):
    """The scrip master comes as JSON (docs) or CSV (SDK). Returns a list of dicts."""
    txt = content.decode("utf-8", "replace").lstrip("﻿")
    if "json" in (ctype or "") or txt[:1] in "[{":
        data = json.loads(txt)
        if isinstance(data, dict):
            data = data.get("data") or []
        return data
    import csv
    import io
    return [{(k or "").strip().lower(): v for k, v in row.items()} for row in csv.DictReader(io.StringIO(txt))]


# ------------------------------------------------------------------ broker
class MStockBroker:
    PRODUCT = "INTRADAY"        # CARRYFORWARD for positional bots, as with AngelBroker

    def __init__(self, log=print, alert=None, state_dir=None):
        load_env_file()
        self.log = log
        self.alert = alert or log
        self.api_key = _env("MSTOCK_API_KEY")
        self.client = _env("MSTOCK_CLIENT_CODE")
        self.password = _env("MSTOCK_PASSWORD")
        self.totp = _env("MSTOCK_TOTP_SECRET")
        self.jwt = None
        self.logins = 0
        self._last_call = 0.0
        self._last_hist = 0.0
        self._book = None
        self._book_at = 0.0
        self.state_dir = state_dir or os.path.join(HERE, "state")
        import requests
        self.http = requests.Session()

    # ---- session
    def _session_file(self, day=None):
        return os.path.join(self.state_dir, f"mstock_session_{(day or now_ist().date()):%Y%m%d}.json")

    def _read_session(self) -> dict:
        try:
            with open(self._session_file()) as f:
                return json.load(f)
        except Exception:
            return {}

    def _write_session(self, d: dict):
        os.makedirs(self.state_dir, exist_ok=True)
        path = self._session_file()
        tmp = path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.replace(tmp, path)
        for back in range(1, 6):              # yesterday's tokens are dead: remove them
            try:
                os.remove(self._session_file(now_ist().date() - datetime.timedelta(days=back)))
            except OSError:
                pass

    def login(self, force=False):
        """Reuse today's cached token, else log in (password + TOTP). Raises on failure."""
        missing = [k for k, v in {"MSTOCK_API_KEY": self.api_key, "MSTOCK_CLIENT_CODE": self.client,
                                  "MSTOCK_PASSWORD": self.password, "MSTOCK_TOTP_SECRET": self.totp}.items() if not v]
        if missing:
            raise RuntimeError("Missing m.Stock settings (GitHub secrets -> /etc/trade-config/mstock.env): "
                               + ", ".join(missing))
        st = self._read_session()
        if not force and st.get("jwt"):
            self.jwt = st["jwt"]
            return
        if int(st.get("failed", 0)) >= MAX_FAILED_LOGINS_PER_DAY:
            raise RuntimeError(f"m.Stock login failed {st.get('failed')} times today: not trying again "
                               f"(m.Stock locks the account after ~10 wrong passwords). Check the secrets.")
        if self.logins >= MAX_LOGINS:
            raise RuntimeError("m.Stock: login limit for this process reached")
        self.logins += 1
        import pyotp
        err = ""
        try:
            r1 = self._raw("POST", "connect/login", body={"clientcode": self.client, "password": self.password,
                                                         "totp": "", "state": ""}, auth=False)
            d1 = (r1 or {}).get("data") or {}
            ref = d1.get("refreshToken") or d1.get("jwtToken")
            if not _ok(r1) or not ref:
                err = f"login: {self._msg(r1)}"
            else:
                if time.time() % 30 > 27:          # a TOTP about to roll over: wait for the next one
                    time.sleep(30.5 - time.time() % 30)
                r2 = self._raw("POST", "session/verifytotp",
                               body={"api_key": self.api_key, "refreshToken": ref,
                                     "totp": pyotp.TOTP(self.totp).now()}, auth=False)
                d2 = (r2 or {}).get("data") or {}
                if _ok(r2) and d2.get("jwtToken"):
                    self.jwt = d2["jwtToken"]
                    self._write_session({"jwt": self.jwt, "at": now_ist().isoformat(timespec="seconds"),
                                         "failed": int(st.get("failed", 0))})
                    self.log("✅ m.Stock session ok")
                    return
                err = f"verifytotp: {self._msg(r2)}"
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        st["failed"] = int(st.get("failed", 0)) + 1
        st.pop("jwt", None)
        self._write_session(st)
        raise RuntimeError(f"m.Stock login failed ({err})")

    @staticmethod
    def _msg(res) -> str:
        if isinstance(res, dict):
            return f"{res.get('errorcode') or res.get('error_type') or ''} {res.get('message') or ''}".strip()[:200]
        return str(res)[:200]

    def _headers(self, auth=True) -> dict:
        h = {"X-Mirae-Version": "1", "Content-Type": "application/json"}
        if self.api_key:
            h["X-PrivateKey"] = self.api_key
        if auth and self.jwt:
            h["Authorization"] = f"Bearer {self.jwt}"
        return h

    def _raw(self, method, route, body=None, params=None, auth=True, timeout=15, raw=False):
        """One HTTP call. Returns the parsed JSON dict (a list answer is wrapped as {'status': True, 'data': list}),
        or the requests.Response when raw=True. Errors come back as {'status': False, 'message': ...}."""
        wait = MIN_CALL_GAP - (time.time() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.time()
        try:
            r = self.http.request(method, ROOT + P + route, headers=self._headers(auth), json=body,
                                  params=params, timeout=timeout)
        except Exception as e:
            return {"status": False, "message": f"{type(e).__name__}: {e}"}
        if raw:
            return r
        try:
            d = r.json()
        except ValueError:
            return {"status": False, "message": f"HTTP {r.status_code}: {r.text[:150]}", "http": r.status_code}
        if isinstance(d, list):
            d = {"status": True, "data": d}
        if isinstance(d, dict):
            d.setdefault("http", r.status_code)
        return d

    def _call(self, method, route, body=None, params=None):
        """Authenticated call; a rejected token gets one fresh login and one retry. Never raises."""
        if not self.jwt:
            try:
                self.login()
            except Exception as e:
                return {"status": False, "message": str(e)}
        res = self._raw(method, route, body=body, params=params)
        if not _ok(res) and (res.get("http") in (401, 403) or str(res.get("errorcode")) == "IA401"):
            self.log(f"⚠️ m.Stock token rejected on {route} ({self._msg(res)}); logging in again")
            try:
                self.login(force=True)
            except Exception as e:
                return {"status": False, "message": str(e)}
            res = self._raw(method, route, body=body, params=params)
        return res

    # ---- reference data
    def load_index_master(self, today: Optional[datetime.date] = None) -> Dict:
        """Slim NIFTY / BANKNIFTY / SENSEX options+futures list, cached as state/ms_master_<date>.json."""
        today = today or now_ist().date()
        os.makedirs(self.state_dir, exist_ok=True)
        path = os.path.join(self.state_dir, f"ms_master_{today:%Y%m%d}.json")
        if os.path.exists(path):
            try:
                with open(path) as f:
                    return json.load(f)
            except Exception:
                pass
        if not self.jwt:
            self.login()
        r = self._raw("GET", "instruments/OpenAPIScripMaster", raw=True, timeout=120)
        if not hasattr(r, "status_code") or r.status_code != 200:
            raise RuntimeError(f"m.Stock scrip master unavailable: {getattr(r, 'status_code', r)}")
        rows = _parse_master_payload(r.content, r.headers.get("content-type", ""))
        out = parse_master(rows, today)
        out["rows_total"] = len(rows)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(out, f)
        os.replace(tmp, path)
        return out

    # ---- market data
    def _quote(self, mode: str, exch: str, tokens: List[str]) -> List[dict]:
        body = {"mode": mode, "exchangeTokens": {exch: [str(t) for t in tokens]}}
        res = self._call("POST", "instruments/quote", body=body)       # the official SDK uses POST
        if not _ok(res):
            res2 = self._call("GET", "instruments/quote", body=body)   # the docs say GET with a JSON body
            if _ok(res2):
                res = res2
        if not _ok(res):
            self.log(f"⚠️ m.Stock quote {mode} {exch}: {self._msg(res)}")
            return []
        d = res.get("data") or {}
        return (d.get("fetched") if isinstance(d, dict) else d) or []

    def ltp(self, exch: str, tokens: List[str]) -> Dict[str, float]:
        toks = sorted({str(t) for t in tokens if t})
        out: Dict[str, float] = {}
        for i in range(0, len(toks), 50):
            for q in self._quote("LTP", exch, toks[i:i + 50]):
                p = _f(q.get("ltp"))
                if p > 0:
                    out[str(q.get("symbolToken") or q.get("symboltoken") or q.get("token"))] = p
        return out

    def full(self, exch: str, token: str) -> Dict[str, float]:
        """OHLC quote in AngelBroker.full's shape. m.Stock's REST quote has no depth or circuit limits,
        so bid/ask/upper/lower are 0 (limit_price then works from the LTP)."""
        qs = self._quote("OHLC", exch, [str(token)])
        if not qs:
            return {}
        q = qs[0]
        g = lambda k: _f(q.get(k))
        return {"ltp": g("ltp"), "open": g("open"), "high": g("high"), "low": g("low"), "close": g("close"),
                "avg": 0.0, "bid": 0.0, "ask": 0.0, "upper": 0.0, "lower": 0.0}

    def candles(self, exch: str, token: str, interval: str, start: datetime.datetime,
                end: datetime.datetime) -> List[dict]:
        """Historical candles -> [{t, o, h, l, c, v}], t = candle start (IST). interval as AngelOne: ONE_MINUTE..."""
        wait = HIST_GAP - (time.time() - self._last_hist)
        if wait > 0:
            time.sleep(wait)
        self._last_hist = time.time()
        body = {"exchange": exch, "symboltoken": str(token), "interval": interval,
                "fromdate": start.strftime("%Y-%m-%d %H:%M"), "todate": end.strftime("%Y-%m-%d %H:%M")}
        res = self._call("POST", "instruments/historical", body=body)
        if not _ok(res):
            time.sleep(HIST_GAP)
            res2 = self._call("GET", "instruments/historical", body=body)
            if _ok(res2):
                res = res2
        data = res.get("data") if isinstance(res, dict) else None
        rows = (data.get("candles") if isinstance(data, dict) else data) or []
        out = []
        for c in rows:
            try:
                s = str(c[0]).replace("T", " ")[:19]
                t = datetime.datetime.strptime(s[:16], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
                out.append({"t": t, "o": _f(c[1]), "h": _f(c[2]), "l": _f(c[3]), "c": _f(c[4]),
                            "v": _f(c[5]) if len(c) > 5 else 0.0})
            except Exception:
                continue
        out.sort(key=lambda x: x["t"])
        if not out:
            self.log(f"⚠️ m.Stock candles {exch}/{token} {interval}: {self._msg(res)}")
        return out

    def funds(self) -> Optional[float]:
        res = self._call("GET", "user/fundsummary")
        try:
            d = res.get("data")
            d = d[0] if isinstance(d, list) else d
            return _f(d.get("AVAILABLE_BALANCE") or d.get("availablecash") or d.get("net"), None)
        except Exception:
            self.log(f"⚠️ m.Stock funds: {self._msg(res)}")
            return None

    def margin(self, positions: List[Tuple[str, str, int, str]], symbols: Optional[Dict[str, str]] = None,
               prices: Optional[Dict[str, float]] = None) -> Optional[float]:
        """[(exch, token, qty, BUY/SELL)] -> margin m.Stock would block, or None. Sums SPAN + exposure (+VAR)
        from the answer's summary; falls back to total_charges. UNVERIFIED field meaning until the first
        real answer is seen (the check script prints the raw answer)."""
        orders = [{"product_type": self.PRODUCT, "transaction_type": s, "quantity": str(int(q)),
                   "price": str((prices or {}).get(str(t), 0)), "exchange": e,
                   "symbol_name": (symbols or {}).get(str(t), ""), "token": str(t), "trigger_price": "0"}
                  for e, t, q, s in positions]
        res = self._call("POST", "margins/orders", body={"orders": orders})
        self.last_margin_raw = res
        try:
            summ = res["data"]["summary"]
            parts = {b.get("name"): _f(b.get("amount")) for b in summ.get("breakup") or []}
            m = sum(parts.get(k, 0.0) for k in ("SPANMARGIN", "EXPOMARGIN", "VARELMMARGIN"))
            m = m or _f(summ.get("total_charges"))
            return m if m > 0 else None
        except Exception:
            self.log(f"m.Stock margin API: {self._msg(res)}")
            return None

    # ---- orders and positions
    def order_book(self, fresh=False) -> Optional[List[dict]]:
        if not fresh and self._book is not None and time.time() - self._book_at < ORDER_BOOK_MAX_AGE:
            return self._book
        res = self._call("GET", "orders")
        if _ok(res):
            d = res.get("data")
            self._book, self._book_at = (d if isinstance(d, list) else []), time.time()
            return self._book
        # an empty order book may come back as status false + "no data"
        if "no data" in str(res.get("message", "")).lower() or "not found" in str(res.get("message", "")).lower():
            self._book, self._book_at = [], time.time()
            return []
        return None

    def order_info(self, oid: str, fresh=False) -> Optional[dict]:
        for o in self.order_book(fresh) or []:
            if str(o.get("orderid")).strip() == str(oid).strip():
                return o
        return None

    @staticmethod
    def status_of(info) -> str:
        return str((info or {}).get("orderstatus") or (info or {}).get("status") or "").strip().lower()

    @staticmethod
    def filled_of(info) -> int:
        return int(_f((info or {}).get("filledshares")))

    @staticmethod
    def avg_of(info) -> float:
        return _f((info or {}).get("averageprice"))

    def place(self, exch, symbol, token, side, qty, price=0.0, ordertype="LIMIT", variety="NORMAL",
              trigger=0.0, tag="") -> Optional[str]:
        """Send one order. Refused (None) unless MS_ORDERS_ENABLED=1."""
        if _env("MS_ORDERS_ENABLED", "0") != "1":
            self.log(f"🛑 m.Stock order NOT sent (MS_ORDERS_ENABLED is off): {side} {qty} {symbol} {ordertype} {price}")
            return None
        body = {"variety": variety, "tradingsymbol": symbol, "symboltoken": str(token), "exchange": exch,
                "transactiontype": side.upper(), "ordertype": ordertype, "quantity": str(int(qty)),
                "producttype": self.PRODUCT, "price": f"{price:.2f}", "triggerprice": f"{trigger:.2f}" if trigger else "0",
                "squareoff": "0", "stoploss": "0", "trailingStopLoss": "", "disclosedquantity": "0",
                "duration": "DAY", "ordertag": tag[:19]}
        res = self._call("POST", "orders/regular", body=body)
        self._book = None
        d = res.get("data") if _ok(res) else None
        oid = (d or {}).get("orderid") if isinstance(d, dict) else d
        if not oid:
            self.log(f"⚠️ m.Stock order {side} {symbol} not accepted: {self._msg(res)}")
            return None
        return str(oid).strip()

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
        for _ in range(3):
            info = self.order_info(oid, fresh=True)
            if self.status_of(info) in TERMINAL:
                return info
            res = self._call("DELETE", f"orders/regular/{oid}", body={"variety": variety, "orderid": str(oid)})
            if not _ok(res):
                self.log(f"⚠️ m.Stock cancel {oid}: {self._msg(res)}")
            info = self.wait_terminal(oid, 6)
            if self.status_of(info) in TERMINAL:
                return info
        return None

    def limit_price(self, side, q, attempt) -> float:
        buf = LIMIT_BUFFERS_PCT[min(attempt, len(LIMIT_BUFFERS_PCT) - 1)] / 100.0
        ltp, bid, ask = q.get("ltp") or 0, q.get("bid") or 0, q.get("ask") or 0
        if side == "BUY":
            ref = max(ltp, ask)
            return tick_up(max(ref * (1 + buf), ref + 0.5))
        ref = min(x for x in (ltp, bid) if x > 0) if (ltp > 0 or bid > 0) else 0
        return tick_down(min(ref * (1 - buf), ref - 0.5))

    def trade(self, exch, symbol, token, side, qty, attempts=7) -> Tuple[Optional[float], int, str]:
        """Same marketable-LIMIT loop as AngelBroker.trade (re-priced after a confirmed cancel)."""
        side = side.upper()
        filled, value, problem = 0, 0.0, ""
        for attempt in range(attempts):
            rem = qty - filled
            if rem <= 0:
                break
            rem = min(rem, MAX_ORDER_QTY.get(exch, rem))
            q = self.full(exch, token)
            if not q.get("ltp"):
                problem = "no quote"
                time.sleep(1)
                continue
            px = self.limit_price(side, q, attempt)
            oid = self.place(exch, symbol, token, side, rem, px)
            if not oid:
                problem = "order not accepted"
                break
            info = self.wait_terminal(oid, ORDER_WAIT_SECS)
            if self.status_of(info) not in TERMINAL:
                info = self.cancel_confirm(oid)
                if info is None:
                    problem = f"order {oid} could not be cancelled"
                    self.alert(f"🚨 {side} {symbol}: m.Stock order {oid} neither filled nor cancelled. "
                               f"CHECK M.STOCK ORDER BOOK MANUALLY.")
                    break
            st, f = self.status_of(info), self.filled_of(info)
            if st in DONE and not f:
                f = rem
            if f:
                filled += f
                value += f * (self.avg_of(info) or px)
            if st == "rejected":
                problem = f"rejected: {(info or {}).get('text', '')}"[:160]
                self.alert(f"❌ {side} {symbol} m.Stock order rejected: {(info or {}).get('text', '')}"[:300])
                break
        return (round(value / filled, 2) if filled else None), filled, problem

    def place_sl(self, exch, symbol, token, qty, trigger, limit) -> Optional[str]:
        return self.place(exch, symbol, token, "BUY", qty, price=limit, ordertype="STOPLOSS_LIMIT",
                          variety="STOPLOSS", trigger=trigger)

    def modify_sl(self, oid, exch, symbol, token, qty, trigger, limit) -> bool:
        if _env("MS_ORDERS_ENABLED", "0") != "1":
            return False
        body = {"variety": "STOPLOSS", "orderid": str(oid), "ordertype": "STOPLOSS_LIMIT",
                "producttype": self.PRODUCT, "duration": "DAY", "price": f"{limit:.2f}",
                "quantity": str(int(qty)), "tradingsymbol": symbol, "symboltoken": str(token),
                "exchange": exch, "triggerprice": f"{trigger:.2f}"}
        res = self._call("PUT", f"orders/regular/{oid}", body=body)
        self._book = None
        return _ok(res)

    def positions(self, exch: str) -> Optional[Dict[str, int]]:
        """Net quantity per token for this helper's PRODUCT on `exch`, or None if unreadable."""
        for i in range(3):
            res = self._call("GET", "portfolio/positions")
            if _ok(res) or "no data" in str(res.get("message", "")).lower():
                out: Dict[str, int] = {}
                for p in (res.get("data") or []) if isinstance(res.get("data"), list) else []:
                    if str(p.get("producttype") or self.PRODUCT).upper() != self.PRODUCT:
                        continue
                    pe = str(p.get("exchange") or "")
                    # m.Stock's sample shows NIFTY options under "NSE": accept that for NFO option rows
                    if pe != exch and not (exch == "NFO" and pe == "NSE" and str(p.get("instrumenttype", "")).startswith(("OPT", "FUT"))):
                        continue
                    t = str(p.get("symboltoken"))
                    out[t] = out.get(t, 0) + int(_f(p.get("netqty")))
                return out
            time.sleep(1 + i)
        return None

    def logout(self):
        """Ends the session (only the m.Stock test bot uses this account, so this is safe)."""
        res = self._raw("GET", "logout")
        try:
            os.remove(self._session_file())
        except OSError:
            pass
        return _ok(res)
