#!/usr/bin/env python3
"""
fill_log.py  --  order-time price log for every AngelOne bot, so slippage can be measured (16 Dec 2026, user).

Why: the backtests assume 0.3% slippage on every short-leg fill, and at 0.5% or more the intraday bots make little
or nothing. Before this, no bot wrote down the price on the screen when it sent an order, so the real slippage
could not be measured.

How: every bot gets its SmartConnect from ao_session.connect(), wrapped in ao_session.SharedSmart. That wrapper
calls this module, so no bot needed its own change:
  * every price answer (getMarketData LTP/FULL, ltpData) is remembered per token: last price, bid/ask (FULL),
    and the time it was read;
  * every placeOrder writes one line to state/fills/<date>.jsonl: time, bot, symbol, token, side, qty, order type,
    limit / trigger price, the remembered price (with its age in seconds) and the order id. When the remembered
    price is older than FILL_LOG_MAX_AGE_SECS (default 10) or missing, ONE ltpData call reads it first (counted in
    the shared price meter like any other price call).
fill_report.py (cron 15:52 IST Mon-Fri) then reads the order book once, adds the average fill of each order,
works out slippage (buy: fill - price at order; sell: price at order - fill; positive = cost to you) and writes
the V2 sheet tab 'Fills' plus one Telegram line per bot.

Never raises: a logging problem can never stop an order. FILL_LOG=0 turns it off (config.env).
Settings: FILL_LOG=1, FILL_LOG_DIR=<repo>/state/fills, FILL_LOG_MAX_AGE_SECS=10, FILL_LOG_FETCH=1 (0 = never read a
price just for the log).
"""
import datetime as dt
import fcntl
import json
import os
import threading
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
IST = ZoneInfo("Asia/Kolkata")
_lock = threading.Lock()
PRICES = {}           # token -> {"ltp", "bid", "ask", "at" (epoch s)}


def _env(name, default):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def enabled():
    """FILL_LOG=0 turns it off. Offline tests (LIVE_LEDGER_OFF=1) log only into their own FILL_LOG_DIR."""
    if _env("FILL_LOG", "1").lower() in ("0", "false", "no"):
        return False
    if _env("LIVE_LEDGER_OFF", "").lower() in ("1", "true", "yes") and not os.environ.get("FILL_LOG_DIR"):
        return False
    return True


def log_dir():
    return _env("FILL_LOG_DIR", os.path.join(HERE, "state", "fills"))


def max_age():
    try:
        return float(_env("FILL_LOG_MAX_AGE_SECS", "10"))
    except ValueError:
        return 10.0


def now_ist():
    return dt.datetime.now(IST)


def _f(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def note_prices(endpoint, res, args=(), kwargs=None, at=None):
    """Remember the prices in a getMarketData / ltpData answer. Silently ignores anything it does not understand."""
    try:
        if not isinstance(res, dict) or not res.get("status"):
            return
        at = time.time() if at is None else at
        data = res.get("data")
        rows = []
        if endpoint == "ltpData" and isinstance(data, dict):
            tok = data.get("symboltoken")
            if tok is None and len(args) >= 3:
                tok = args[2]
            rows.append((tok, data))
        elif isinstance(data, dict):
            for r in data.get("fetched") or []:
                rows.append((r.get("symbolToken") or r.get("symboltoken"), r))
        with _lock:
            for tok, r in rows:
                ltp = _f(r.get("ltp"))
                if tok is None or not ltp:
                    continue
                e = {"ltp": ltp, "at": at, "bid": None, "ask": None}
                depth = r.get("depth") or {}
                try:
                    e["bid"] = _f((depth.get("buy") or [{}])[0].get("price")) or None
                    e["ask"] = _f((depth.get("sell") or [{}])[0].get("price")) or None
                except Exception:
                    pass
                PRICES[str(tok)] = e
    except Exception:
        pass


def _params(args, kwargs):
    p = kwargs.get("orderparams") if kwargs else None
    if p is None and args:
        p = args[0]
    return p if isinstance(p, dict) else {}


def price_before_order(smart, params, meter=None):
    """(price, age_s, bid, ask) for the order's token: remembered, or read once now if stale/missing."""
    tok = str(params.get("symboltoken") or "")
    with _lock:
        e = dict(PRICES.get(tok) or {})
    age = time.time() - e["at"] if e else None
    if (not e or age > max_age()) and _env("FILL_LOG_FETCH", "1") not in ("0", "false", "no") and tok:
        try:
            if meter:
                meter("ltpData")
            t0 = time.time()
            res = smart.ltpData(params.get("exchange"), params.get("tradingsymbol"), tok)
            note_prices("ltpData", res, (params.get("exchange"), params.get("tradingsymbol"), tok), at=t0)
            with _lock:
                e = dict(PRICES.get(tok) or {})
            age = time.time() - e["at"] if e else None
        except Exception:
            pass
    if not e:
        return None, None, None, None
    return e.get("ltp"), round(age, 1), e.get("bid"), e.get("ask")


def order_id_of(res):
    if isinstance(res, str):
        return res
    if isinstance(res, dict):
        d = res.get("data")
        if isinstance(d, dict):
            return d.get("orderid") or d.get("uniqueorderid")
        if isinstance(d, str):
            return d
    return None


def write(rec, day=None):
    day = day or now_ist().date().isoformat()
    d = log_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{day}.jsonl")
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        f.flush()
        fcntl.flock(f, fcntl.LOCK_UN)
    return path


def record_order(who, name, params, ref, res, sent_at):
    """One line per order call. ref = price_before_order(...) tuple."""
    try:
        ltp, age, bid, ask = ref if ref else (None, None, None, None)
        rec = {"ts": sent_at.isoformat(timespec="milliseconds"), "bot": who, "call": name,
               "variety": params.get("variety"), "ordertype": params.get("ordertype"),
               "exch": params.get("exchange"), "symbol": params.get("tradingsymbol"),
               "token": str(params.get("symboltoken") or ""), "side": str(params.get("transactiontype") or "").upper(),
               "qty": int(_f(params.get("quantity")) or 0), "price": _f(params.get("price")),
               "trigger": _f(params.get("triggerprice")), "ltp": ltp, "ltp_age_s": age, "bid": bid, "ask": ask,
               "order_id": order_id_of(res) or (params.get("orderid") if name != "placeOrder" else None),
               "accepted": bool(order_id_of(res)) if name == "placeOrder" else bool(res)}
        write(rec, sent_at.date().isoformat())
    except Exception:
        pass


def read_day(day, folder=None):
    path = os.path.join(folder or log_dir(), f"{day}.jsonl")
    out = []
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out
