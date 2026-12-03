#!/usr/bin/env python3
"""
adaptive_strangle_v2.py (V4.4)  --  Nifty intraday short strangle bot (Zero-Touch Edition)

2 Dec 2026: time exit 15:00 (AngelOne squares off intraday at 15:10); uses the shared AngelOne session
(ao_session.py) and never logs out. Entry moved from 09:50 to 09:45 (user); the opening-range filter now
measures 09:15 to the entry time; cron starts the bot at 09:35 (setup_vm_extras.sh).

V4.2 Upgrades
---------------
* Universal Skip Logging: Added central `abort_and_log` function. The bot now writes a 
  "SKIPPED" row to the Google Sheet for ALL abort scenarios (Weekends, Holidays, Late Starts, 
  Missing Contracts, Margin Failures) and generates a lock file to prevent duplicate logging.
"""
import sys
import os
import time
import json
import math
import datetime
import traceback
import signal
import csv
import urllib.request
from dataclasses import dataclass, field
from typing import Optional, Dict, List
from zoneinfo import ZoneInfo

# ==========================================
# 0. AUTO-LOAD CONFIG FOR MANUAL RUNS
# ==========================================
CONFIG_ENV_PATH = "/etc/trade-config/config.env"
if os.path.exists(CONFIG_ENV_PATH):
    with open(CONFIG_ENV_PATH, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())

import pandas as pd
import pyotp
import requests
import gspread
import live_ledger   # LIVE trades also go to the 'Live P&L' tab (paper never does)
from SmartApi import SmartConnect


def boot_id() -> str:
    """This boot's id (changes on every VM restart); '' where the system has none (e.g. a laptop)."""
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except Exception:
        return ""


LOCK_SCRIPT_MARK = "adaptive_strangle"        # the running bot's command line contains this


def lock_owner_alive(st: dict) -> bool:
    """Is the process that wrote this run lock still running? After a VM restart the old pid number can
    belong to an unrelated new process, so a lock from another boot is always dead, and the pid must also
    still be this script (its command line), not something that happened to get the same number."""
    pid = st.get("pid")
    if not pid:
        return False
    if st.get("boot") and boot_id() and st.get("boot") != boot_id():
        return False
    try:
        os.kill(int(pid), 0)
    except Exception:
        return False
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return LOCK_SCRIPT_MARK.encode() in f.read()
    except FileNotFoundError:
        return False
    except Exception:
        return True                     # no /proc (not Linux): trust the pid check

IST = ZoneInfo("Asia/Kolkata")

def now_ist() -> datetime.datetime:
    return datetime.datetime.now(IST)

def at_ist(date: datetime.date, hour: int, minute: int) -> datetime.datetime:
    return datetime.datetime.combine(date, datetime.time(hour, minute), tzinfo=IST)

# ==========================================
# 1. CONFIGURATION
# ==========================================
def env_bool(name, default):
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "y")

def env_float(name, default):
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else default

def env_int(name, default):
    v = os.environ.get(name)
    return int(v) if v not in (None, "") else default

API_KEY = os.environ.get("API_KEY")
CLIENT_CODE = os.environ.get("CLIENT_CODE")
PIN = os.environ.get("PIN")
TOTP_SECRET = os.environ.get("TOTP_SECRET")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GSHEET_ID_V2 = os.environ.get("GSHEET_ID_V2")
SERVICE_ACCOUNT_FILE = os.environ.get("SERVICE_ACCOUNT_FILE", "service_account.json")
ADAPTIVE_TAB = "Sheet1"   # this bot's log tab in the V2 sheet (the dashboard reads it by this name)

missing_env = [k for k, v in {
    "API_KEY": API_KEY, "CLIENT_CODE": CLIENT_CODE, "PIN": PIN, "TOTP_SECRET": TOTP_SECRET,
    "TELEGRAM_BOT_TOKEN": TELEGRAM_BOT_TOKEN, "TELEGRAM_CHAT_ID": TELEGRAM_CHAT_ID,
    "GSHEET_ID_V2": GSHEET_ID_V2,
}.items() if not v]
if missing_env:
    print(f"CRITICAL: missing environment variables: {', '.join(missing_env)}")
    sys.exit(1)

STRATEGY_VERSION = "V4.4_ZERO_TOUCH"

# --- Mode -------------------------------------------------------------
PAPER_MODE = env_bool("PAPER_MODE", True)          
PAPER_SLIPPAGE_PTS = env_float("PAPER_SLIPPAGE_PTS", 0.5)

# --- Strategy rules ---------------------------------------------------
NUM_LOTS = env_int("NUM_LOTS", 4)
FALLBACK_LOT_SIZE = env_int("FALLBACK_LOT_SIZE", 65)
ENTRY_HOUR, ENTRY_MIN = 9, 45     # 2 Dec 2026 (user): was 09:50. Cron starts the bot at 09:35.
ENTRY_HHMM = f"{ENTRY_HOUR:02d}:{ENTRY_MIN:02d}"
ENTRY_GRACE_MIN = env_int("ENTRY_GRACE_MIN", 5)
EXIT_HOUR, EXIT_MIN = 15, 0      # AngelOne squares off intraday at 15:10; option bots exit 15:00, 15:03, 15:06, Sunshine & Sunset 15:08

DELTA_WIDTH_MULTIPLIER = env_float("DELTA_WIDTH_MULTIPLIER", 1.25)
MAX_OPENING_RANGE_PTS = env_float("MAX_OPENING_RANGE_PTS", 140.0)
MAX_GAP_PERCENT = env_float("MAX_GAP_PERCENT", 0.60)
MAX_PREMIUM_LOSS_PCT = env_float("MAX_PREMIUM_LOSS_PCT", 0.40)
SPOT_ROLL_BUFFER = env_float("SPOT_ROLL_BUFFER", 40.0)
ROLL_DISTANCE_PTS = env_int("ROLL_DISTANCE_PTS", 100)
MAX_ROLLS_PER_SIDE = env_int("MAX_ROLLS_PER_SIDE", 1)

EXPIRY_MODE = os.environ.get("EXPIRY_MODE", "NEXT").upper()

# --- Execution --------------------------------------------------------
ORDER_MODE = "MARKET"
MARKET_WAIT_SECS = env_int("MARKET_WAIT_SECS", 15)
ORDER_POLL_SECS = 1.0

# --- Monitoring -------------------------------------------------------
API_TIMEOUT_SECS = env_int("API_TIMEOUT_SECS", 20)          # login / pre-entry calls
MONITOR_TIMEOUT_SECS = env_int("MONITOR_TIMEOUT_SECS", 7)    # once positions are open: fail fast so SL checks stay fresh
ORPHAN_AUTO_SQUAREOFF = env_bool("ORPHAN_AUTO_SQUAREOFF", True)
LOCAL_LOG_FILE = os.environ.get("LOCAL_LOG_FILE", "trade_log_local.csv")
MASTER_CACHE_FILE = os.environ.get("MASTER_CACHE_FILE", "scrip_master_nifty_cache.json")
OHLC_RETRY_SECS = env_int("OHLC_RETRY_SECS", 120)
POLL_SECS = env_float("POLL_SECS", 1.5)
DATA_FAIL_ALERT_SECS = env_int("DATA_FAIL_ALERT_SECS", 15)
DATA_FAIL_EXIT_SECS = env_int("DATA_FAIL_EXIT_SECS", 60)
STATUS_EVERY_MIN = env_int("STATUS_EVERY_MIN", 90)          # Telegram P&L update while positions are open (0 = off)

# --- Safety -----------------------------------------------------------
MIN_REQUIRED_MARGIN = env_float("MIN_REQUIRED_MARGIN", 0.0)

# --- Charges ---
BROKERAGE_PER_ORDER = env_float("BROKERAGE_PER_ORDER", 20.0)
STT_SELL_PCT = env_float("STT_SELL_PCT", 0.0015)
EXCHANGE_PCT = env_float("EXCHANGE_PCT", 0.000355299)
SEBI_PCT = 0.000001
GST_PCT = 0.18
STAMP_BUY_PCT = 0.00003

# --- Exit verification --------------------------------------------------
EXIT_BLIND_IF_POSITIONS_UNAVAILABLE = env_bool("EXIT_BLIND_IF_POSITIONS_UNAVAILABLE", False)
POSITION_READ_TRIES = env_int("POSITION_READ_TRIES", 4)
FLAT_VERIFY_ROUNDS = env_int("FLAT_VERIFY_ROUNDS", 3)

# --- Live exit execution (V4.4) ------------------------------------------
# Exits no longer rely on a single MARKET order. Each attempt: make sure no earlier order on the
# symbol is still live (cancel + wait for the broker to confirm), read the broker's net qty, send a
# LIMIT priced through the best bid/ask (fills at once at the market price if there is any
# liquidity), wait EXIT_WAIT_SECS, cancel and re-price wider if it did not fill.
EXIT_WAIT_SECS = env_int("EXIT_WAIT_SECS", 6)
EXIT_MAX_ATTEMPTS = env_int("EXIT_MAX_ATTEMPTS", 8)
EXIT_LIMIT_BUFFERS_PCT = [float(x) for x in
                          os.environ.get("EXIT_LIMIT_BUFFERS_PCT", "3,6,10,15,25,40,60,100").split(",") if x.strip()]
EXIT_MIN_BUFFER_PTS = env_float("EXIT_MIN_BUFFER_PTS", 1.0)
CANCEL_CONFIRM_SECS = env_int("CANCEL_CONFIRM_SECS", 8)
MAX_ORDER_QTY = env_int("MAX_ORDER_QTY", 1755)     # one order stays under NSE's Nifty freeze qty (1800)
TICK = 0.05
# Backup stop at AngelOne (live only): a resting STOPLOSS_LIMIT BUY on every short leg, so the legs stay protected
# while the bot or the VM is down (restart, crash). It sits far beyond the bot's own hard SL, so while the bot is
# running the bot's SL always acts first: trigger = combined entry premium x (1 + MAX_PREMIUM_LOSS_PCT) x
# BACKUP_SL_BUFFER, and never below 2x the leg's own entry. Every exit / roll cancels it first (as before, the bot
# cancels all pending orders on its symbols before it sends an exit), and it is placed again after a roll.
BACKUP_SL = env_bool("ADAPTIVE_BACKUP_SL", True)
BACKUP_SL_BUFFER = env_float("ADAPTIVE_BACKUP_SL_BUFFER", 1.15)
BACKUP_SL_LIMIT_PCT = env_float("ADAPTIVE_BACKUP_SL_LIMIT_PCT", 20.0)    # limit price this % above the trigger

NIFTY_SPOT_TOKEN = "99926000"
TERMINAL_STATES = {"complete", "rejected", "cancelled", "canceled"}

class OrderError(Exception):
    pass

# ==========================================
# 2. HELPERS
# ==========================================
def tg(message: str):
    tag = ("[PAPER] " if PAPER_MODE else "[LIVE] ") + "🟠 ANGEL ONE · Adaptive Strangle\n"
    print(f"{tag}{message}")
    try:   # notify.py: routine messages silent, repeats within 10 min dropped, one retry
        import notify
        notify.send(tag, message, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, timeout=5, retry=False)
        return
    except ImportError:
        pass
    except Exception as e:
        print(f"Telegram error: {e}")
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": f"{tag}{message}"}, timeout=5)
    except Exception as e:
        print(f"Telegram error: {e}")

def wait_until(target: datetime.datetime):
    while True:
        remaining = (target - now_ist()).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 1.0))

class OrderLedger:
    def __init__(self):
        self.sell_turnover = 0.0
        self.buy_turnover = 0.0
        self.orders = 0

    def record(self, side, price, qty):
        t = float(price) * int(qty)
        if side.upper() == "SELL":
            self.sell_turnover += t
        else:
            self.buy_turnover += t
        self.orders += 1

    def charges(self):
        total = self.sell_turnover + self.buy_turnover
        brokerage = self.orders * BROKERAGE_PER_ORDER
        stt = self.sell_turnover * STT_SELL_PCT
        exch = total * EXCHANGE_PCT
        sebi = total * SEBI_PCT
        gst = (brokerage + exch + sebi) * GST_PCT
        stamp = self.buy_turnover * STAMP_BUY_PCT
        return brokerage + stt + exch + sebi + gst + stamp

@dataclass
class Leg:
    role: str
    opt_type: str
    strike: int
    symbol: str
    token: str
    side: str
    qty: int
    entry_px: float
    active: bool = True
    exit_px: float = 0.0
    sl_order_ids: List[str] = field(default_factory=list)   # backup stop(s) at AngelOne (live only)

# ==========================================
# 3. BOT
# ==========================================
class Bot:
    def __init__(self):
        self.smart: Optional[SmartConnect] = None
        self.options_df: Optional[pd.DataFrame] = None
        self.expiry: Optional[datetime.date] = None
        self.legs: List[Leg] = []
        self.traded_symbols = set()
        self.realized = 0.0
        self.margin_used = None      # highest AngelOne margin seen for the open legs today (entry, rolls): sheet column
        self.ledger = OrderLedger()
        self.rolls = {"CE": 0, "PE": 0}
        self.qty = 0
        self.last_q: Dict[str, float] = {}
        self.lock_path = ""
        self.stop_requested = False
        self.initial_premium = 0.0

    def login(self):
        """AngelOne session: the one shared by every AngelOne bot on the VM (ao_session.py logs in at
        09:05 and out at 15:45). A rejected token is renewed once and the call retried; this bot never
        logs out. AO_SHARED_SESSION=0 = its own login, as before."""
        import ao_session
        self.smart = ao_session.connect("adaptive strangle", log=print, timeout=API_TIMEOUT_SECS)
        print("➜ SmartAPI session ready.")

    def load_master(self):
        url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
        last_err = None
        data = None
        for _ in range(3):
            try:
                data = json.loads(urllib.request.urlopen(url, timeout=30).read())
                break
            except Exception as e:
                last_err = e
                time.sleep(3)
        if data is not None:
            try:   # keep only Nifty options in a small local cache for outage fallback
                slim = [r for r in data if r.get("name") == "NIFTY" and r.get("instrumenttype") == "OPTIDX"]
                with open(MASTER_CACHE_FILE, "w") as f:
                    json.dump(slim, f)
            except Exception as e:
                print(f"Scrip master cache write failed: {e}")
        else:
            try:
                age_h = (time.time() - os.path.getmtime(MASTER_CACHE_FILE)) / 3600.0
                if age_h > 96:
                    raise RuntimeError(f"cache is {age_h:.0f}h old")
                with open(MASTER_CACHE_FILE) as f:
                    data = json.load(f)
                tg(f"⚠️ Scrip master download failed ({last_err}). Using local cache ({age_h:.0f}h old).")
            except Exception as ce:
                raise RuntimeError(f"Could not download scrip master: {last_err}; cache unusable: {ce}")
        df = pd.DataFrame(data)
        df = df[(df["name"] == "NIFTY") & (df["instrumenttype"] == "OPTIDX")].copy()
        df["strike"] = pd.to_numeric(df["strike"], errors="coerce") / 100.0
        df["expirydate"] = pd.to_datetime(df["expiry"], format="%d%b%Y", errors="coerce").dt.date
        df["lotsize"] = pd.to_numeric(df["lotsize"], errors="coerce")
        today = now_ist().date()
        self.options_df = df[df["expirydate"] >= today].copy()
        expiries = sorted(self.options_df["expirydate"].dropna().unique())
        if not expiries:
            raise RuntimeError("No Nifty option expiries found in scrip master.")
        idx = 1 if (EXPIRY_MODE == "NEXT" and len(expiries) > 1) else 0
        self.expiry = expiries[idx]

    def find_contract(self, strike, opt_type) -> Optional[Dict]:
        df = self.options_df
        m = df[(df["expirydate"] == self.expiry) & (df["strike"] == float(strike)) &
               (df["symbol"].str.endswith(opt_type))]
        if m.empty:
            return None
        row = m.iloc[0]
        lot = int(row["lotsize"]) if pd.notna(row["lotsize"]) and row["lotsize"] > 0 else FALLBACK_LOT_SIZE
        return {"symbol": str(row["symbol"]), "token": str(row["token"]), "lotsize": lot}

    def get_ltps(self, request: Dict[str, List[str]]) -> Dict[str, float]:
        try:
            res = self.smart.getMarketData("LTP", request)
            if res and res.get("status") and res.get("data"):
                out = {}
                for q in res["data"].get("fetched", []):
                    p = float(q.get("ltp", 0) or 0)
                    if p > 0:
                        out[str(q.get("symbolToken"))] = p
                return out
        except Exception as e:
            print(f"LTP fetch error: {e}")
        return {}

    def get_ltp_retry(self, exch, token, tries=3) -> Optional[float]:
        for i in range(tries):
            v = self.get_ltps({exch: [str(token)]}).get(str(token))
            if v:
                return v
            time.sleep(0.5 * (i + 1))
        return None

    def _ohlc_from_quote(self):
        """FULL quote for the Nifty index. Logs the raw response so failures are diagnosable."""
        for tok in (NIFTY_SPOT_TOKEN, "26000"):
            try:
                res = self.smart.getMarketData("FULL", {"NSE": [tok]})
                fetched = ((res or {}).get("data") or {}).get("fetched") or []
                if not (res and res.get("status") and fetched):
                    print(f"OHLC quote token {tok}: unusable response: {res}")
                    time.sleep(1.2)      # stay under the 1 req/sec limit
                    continue
                q = fetched[0]
                pc = float(q.get("previousClose", 0) or q.get("pc", 0) or q.get("close", 0) or 0)
                out = {"ltp": float(q.get("ltp", 0) or 0), "open": float(q.get("open", 0) or 0),
                       "high": float(q.get("high", 0) or 0), "low": float(q.get("low", 0) or 0),
                       "close": pc}
                if out["ltp"] > 0 and out["open"] > 0 and out["close"] > 0:
                    return out
                print(f"OHLC quote token {tok}: zero/missing fields: {q}")
            except Exception as e:
                print(f"OHLC quote error ({tok}): {e}")
            time.sleep(1.2)
        return None

    def _ohlc_from_candles(self):
        """Fallback: today's 09:15-now 1-min candles + previous daily close from history."""
        try:
            today = now_ist().date()
            now_s = now_ist().strftime("%Y-%m-%d %H:%M")
            intra = self.smart.getCandleData({"exchange": "NSE", "symboltoken": NIFTY_SPOT_TOKEN,
                "interval": "ONE_MINUTE", "fromdate": f"{today} 09:15", "todate": now_s})
            time.sleep(1.2)
            daily = self.smart.getCandleData({"exchange": "NSE", "symboltoken": NIFTY_SPOT_TOKEN,
                "interval": "ONE_DAY", "fromdate": f"{today - datetime.timedelta(days=12)} 09:15",
                "todate": f"{today} {ENTRY_HHMM}"})
            c_in = (intra or {}).get("data") or []
            c_d = (daily or {}).get("data") or []
            prev = [c for c in c_d if not str(c[0]).startswith(str(today))]
            if not c_in or not prev:
                print(f"Candle fallback empty: intra={len(c_in)} daily={len(c_d)} | {intra} | {daily}")
                return None
            return {"ltp": float(c_in[-1][4]), "open": float(c_in[0][1]),
                    "high": max(float(c[2]) for c in c_in), "low": min(float(c[3]) for c in c_in),
                    "close": float(prev[-1][4])}
        except Exception as e:
            print(f"Candle fallback error: {e}")
            return None

    def spot_ohlc(self) -> Optional[Dict]:
        deadline = time.time() + OHLC_RETRY_SECS
        attempt = 0
        while True:
            attempt += 1
            o = self._ohlc_from_quote()
            if o:
                if attempt > 1:
                    tg(f"ℹ️ Nifty OHLC feed recovered on attempt {attempt}.")
                return o
            print(f"spot_ohlc: quote attempt {attempt} failed")
            if time.time() >= deadline:
                break
            time.sleep(min(5, 1.5 * attempt))
        print("spot_ohlc: quote feed failed, trying candle-data fallback")
        o = self._ohlc_from_candles()
        if o:
            tg("ℹ️ Used candle-data fallback for Nifty OHLC (quote feed was unusable).")
        return o

    def check_filters(self):
        o = self.spot_ohlc()
        if not o or o["ltp"] <= 0 or o["open"] <= 0 or o["close"] <= 0:
            return False, 0.0, 0.0, 0.0, "No valid Nifty OHLC feed available. Market closed or feed down."
        
        gap_pct = (o["open"] - o["close"]) / o["close"] * 100.0     
        orb = o["high"] - o["low"]
        
        print(f"➜ API OHLC Feed -> Open: {o['open']}, High: {o['high']}, Low: {o['low']}, PrevClose: {o['close']}")
        print(f"➜ Filter Math   -> Gap Calc: {gap_pct:+.2f}% | ORB Calc: {orb:.1f} pts")
        
        if abs(gap_pct) > MAX_GAP_PERCENT:
            return False, o["ltp"], gap_pct, orb, f"Opening gap {gap_pct:+.2f}% exceeds {MAX_GAP_PERCENT}%."
        if orb > MAX_OPENING_RANGE_PTS:
            return False, o["ltp"], gap_pct, orb, f"9:15-{ENTRY_HOUR}:{ENTRY_MIN:02d} range {orb:.1f} pts exceeds {MAX_OPENING_RANGE_PTS} pts."
        return True, o["ltp"], gap_pct, orb, "PASSED"

    def check_margin(self):
        if PAPER_MODE or MIN_REQUIRED_MARGIN <= 0:
            return True, "skipped"
        try:
            res = self.smart.rmsLimit()
            data = res.get("data") or {}
            avail = float(data.get("net") or data.get("availablecash") or 0)
            print(f"➜ Margin Check  -> Available: ₹{avail:,.0f} | Required: ₹{MIN_REQUIRED_MARGIN:,.0f}")
            return avail >= MIN_REQUIRED_MARGIN, f"available ₹{avail:,.0f} vs required ₹{MIN_REQUIRED_MARGIN:,.0f}"
        except Exception as e:
            return False, f"margin check failed: {e}"

    def margin_line(self) -> str:
        """'Margin needed: ₹X (free ₹Y)' for the legs open now, from AngelOne's margin calculator
        (getMarginApi) and rmsLimit. Only for the Telegram message: never raises, never blocks a trade."""
        try:
            legs = [l for l in self.legs if l.active]
            res = self.smart.getMarginApi({"positions": [
                {"exchange": "NFO", "qty": int(l.qty), "price": 0, "productType": "INTRADAY",
                 "token": str(l.token), "tradeType": l.side, "orderType": "MARKET"} for l in legs]})
            need = float(res["data"]["totalMarginRequired"])
            if legs and need > 0:
                self.margin_used = round(max(need, self.margin_used or 0.0), 2)
        except Exception as e:
            print(f"margin API failed: {e}")
            return "Margin needed: could not read from AngelOne"
        free = ""
        try:
            data = (self.smart.rmsLimit() or {}).get("data") or {}
            free = f" (free now ₹{float(data.get('net') or data.get('availablecash')):,.0f})"
        except Exception:
            pass
        return f"Margin needed: ₹{need:,.0f}{free}"

    @staticmethod
    def _status(info) -> str:
        return str((info or {}).get("orderstatus") or (info or {}).get("status") or "").lower()

    def _order_info(self, order_id) -> Optional[Dict]:
        try:
            ob = self.smart.orderBook()
            if ob and ob.get("status") and ob.get("data"):
                for o in ob["data"]:
                    if str(o.get("orderid", "")) == str(order_id):
                        return o
        except Exception as e:
            print(f"orderBook error: {e}")
        return None

    def _wait_terminal(self, order_id, timeout) -> Optional[Dict]:
        deadline = time.time() + timeout
        info = None
        while time.time() < deadline:
            time.sleep(ORDER_POLL_SECS)
            info = self._order_info(order_id) or info
            if self._status(info) in TERMINAL_STATES:
                return info
        return info

    def _place(self, symbol, token, side, qty, ordertype, price=0.0) -> str:
        params = {
            "variety": "NORMAL", "tradingsymbol": symbol, "symboltoken": str(token),
            "transactiontype": side.upper(), "exchange": "NFO", "ordertype": ordertype,
            "producttype": "INTRADAY", "duration": "DAY", "price": str(price),
            "squareoff": "0", "stoploss": "0", "quantity": int(qty),
        }
        self.traded_symbols.add(symbol)
        for attempt in range(2):
            try:
                res = self.smart.placeOrder(params)
            except Exception as e:
                raise OrderError(f"placeOrder exception for {symbol}: {e}")
            if isinstance(res, str) and res.strip():
                return res.strip()
            if isinstance(res, dict):
                if res.get("status") and res.get("data"):
                    d = res["data"]
                    return d if isinstance(d, str) else str(d.get("orderid"))
                print(f"Order not accepted (attempt {attempt + 1}): {res}")
                time.sleep(0.5)
                continue
            raise OrderError(f"Ambiguous placeOrder response for {symbol}: {res!r}")
        raise OrderError(f"Broker did not accept {side} {symbol}")

    def execute(self, symbol, token, side, qty, ref_ltp=None, force_market=False) -> float:
        side = side.upper()
        if PAPER_MODE:
            px = ref_ltp or self.get_ltp_retry("NFO", token)
            if not px:
                raise OrderError(f"[paper] no price for {symbol}")
            fill = px + PAPER_SLIPPAGE_PTS if side == "BUY" else max(0.05, px - PAPER_SLIPPAGE_PTS)
            self.traded_symbols.add(symbol)
            print(f"[paper] {side} {qty} {symbol} @ {fill:.2f}")
            return round(fill, 2)

        oid2 = self._place(symbol, token, side, qty, "MARKET", 0)
        info2 = self._wait_terminal(oid2, MARKET_WAIT_SECS)
        st2 = self._status(info2)
        
        if st2 == "rejected":
            tg(f"❌ ORDER REJECTED: {side} {symbol} - {(info2 or {}).get('text', '')}")
            raise OrderError(f"{symbol} market order rejected")
        if st2 != "complete":
            # Never leave an unconfirmed order live: it could fill later, behind the bot's back.
            self._cancel_confirm(order_ids={str(oid2)}, reason=f"(unconfirmed {side} {symbol})")
            raise OrderError(f"{symbol} market order not confirmed (status={st2 or 'unknown'})")
            
        avg2 = float(info2.get("averageprice") or 0)
        if avg2 <= 0:
            avg2 = ref_ltp or 0.0
            
        return avg2

    def open_leg(self, role, opt_type, strike, contract, side, ref_ltp) -> Leg:
        px = self.execute(contract["symbol"], contract["token"], side, self.qty, ref_ltp)
        self.ledger.record(side, px, self.qty)
        leg = Leg(role, opt_type, int(strike), contract["symbol"], contract["token"], side, self.qty, px)
        self.legs.append(leg)
        self.save_state()
        return leg

    # ---------- backup stop at AngelOne (see BACKUP_SL)
    def backup_sl_trigger(self, leg: Leg) -> float:
        base = self.initial_premium or leg.entry_px
        trig = max(base * (1 + MAX_PREMIUM_LOSS_PCT) * BACKUP_SL_BUFFER, leg.entry_px * 2)
        return round(math.ceil(round(trig / TICK, 6)) * TICK, 2)

    def _place_stop(self, leg: Leg, qty: int, trigger: float, limit: float) -> str:
        params = {
            "variety": "STOPLOSS", "tradingsymbol": leg.symbol, "symboltoken": str(leg.token),
            "transactiontype": "BUY", "exchange": "NFO", "ordertype": "STOPLOSS_LIMIT",
            "producttype": "INTRADAY", "duration": "DAY", "price": f"{limit:.2f}", "triggerprice": f"{trigger:.2f}",
            "squareoff": "0", "stoploss": "0", "quantity": int(qty),
        }
        res = self.smart.placeOrder(params)
        if isinstance(res, str) and res.strip():
            return res.strip()
        if isinstance(res, dict) and res.get("status") and res.get("data"):
            d = res["data"]
            return d if isinstance(d, str) else str(d.get("orderid"))
        raise OrderError(f"backup stop not accepted for {leg.symbol}: {res!r}")

    def ensure_backup_stops(self):
        """Live: every active short leg has a resting backup stop at AngelOne. Called after entry and after
        each roll (an exit / roll cancels all pending orders on the bot's symbols, the other leg's stop too)."""
        if PAPER_MODE or not BACKUP_SL:
            return
        pend = self.open_orders()
        if pend is None:
            tg("⚠️ Could not read the order book to check the backup stops at AngelOne.")
            return
        live_ids = {str(o.get("orderid")) for o in pend}
        for leg in self.active():
            if leg.side != "SELL":
                continue
            if leg.sl_order_ids and all(i in live_ids for i in leg.sl_order_ids):
                continue
            leg.sl_order_ids = [i for i in leg.sl_order_ids if i in live_ids]
            if leg.sl_order_ids:     # a part is gone (filled or cancelled): leave it to the bot's own checks
                continue
            trig = self.backup_sl_trigger(leg)
            q = self._quote(leg.token)
            upper = q.get("upper") or 0
            limit = trig * (1 + BACKUP_SL_LIMIT_PCT / 100.0)
            if upper:
                if upper <= trig:
                    print(f"Backup stop for {leg.symbol} not placed: trigger {trig:.2f} is above the upper circuit {upper:.2f}")
                    continue
                limit = min(limit, upper)
            limit = round(math.floor(round(limit / TICK, 6)) * TICK, 2)
            ids, left = [], leg.qty
            try:
                while left > 0:
                    part = min(left, MAX_ORDER_QTY)
                    ids.append(self._place_stop(leg, part, trig, limit))
                    left -= part
            except Exception as e:
                tg(f"⚠️ Backup stop for {leg.symbol} could not be placed at AngelOne ({e}). The bot's own stop still "
                   "works while it runs; the leg is unprotected only if the bot or VM goes down.")
            leg.sl_order_ids = ids
            if ids:
                print(f"Backup stop at AngelOne: BUY {leg.qty} {leg.symbol} trigger {trig:.2f} limit {limit:.2f} ({', '.join(ids)})")
        self.save_state()

    def backup_stop_fill(self, leg: Leg) -> float:
        """Average price if this leg's backup stop filled at AngelOne, else 0."""
        if PAPER_MODE or not leg.sl_order_ids:
            return 0.0
        q = v = 0.0
        for oid in leg.sl_order_ids:
            o = self._order_info(oid)
            n = float((o or {}).get("filledshares") or 0)
            if n:
                q += n
                v += n * float((o or {}).get("averageprice") or 0)
        return round(v / q, 2) if q and v else 0.0

    @staticmethod
    def _is_terminal(status: str) -> bool:
        return status in TERMINAL_STATES

    def get_net_positions(self, tries=None) -> Optional[Dict[str, int]]:
        tries = tries or POSITION_READ_TRIES
        for i in range(tries):
            try:
                res = self.smart.position()
                if res and res.get("status"):
                    out: Dict[str, int] = {}
                    for p in (res.get("data") or []):
                        sym = p.get("tradingsymbol")
                        if p.get("exchange") != "NFO" or sym not in self.traded_symbols:
                            continue
                        if str(p.get("producttype") or "INTRADAY").upper() != "INTRADAY":
                            continue
                        out[sym] = out.get(sym, 0) + int(float(p.get("netqty", 0) or 0))
                    return out
                print(f"position() not ok (try {i + 1}): {res}")
            except Exception as e:
                print(f"position() error (try {i + 1}): {e}")
            time.sleep(0.7 * (i + 1))
        return None

    def open_orders(self) -> Optional[List[Dict]]:
        try:
            ob = self.smart.orderBook()
            if not ob or not ob.get("status"):
                return None
            return [o for o in (ob.get("data") or [])
                    if o.get("tradingsymbol") in self.traded_symbols
                    and not self._is_terminal(self._status(o))]
        except Exception as e:
            print(f"orderBook error: {e}")
            return None

    def _cancel_confirm(self, order_ids=None, symbols=None, reason="") -> bool:
        """Cancel pending orders (all on the bot's symbols, or only the given ids / symbols) and WAIT
        until the order book shows none of them pending. Returns False if that could not be confirmed,
        in which case the caller must not send a new order (it could double up with the old one)."""
        if PAPER_MODE:
            return True

        def targets(pend):
            return [o for o in pend
                    if (order_ids is None or str(o.get("orderid")) in order_ids)
                    and (symbols is None or o.get("tradingsymbol") in symbols)]

        deadline = time.time() + CANCEL_CONFIRM_SECS
        sent = {}
        while True:
            pend = self.open_orders()
            if pend is not None:
                todo = targets(pend)
                if not todo:
                    if sent:
                        print(f"Cancel confirmed for {len(sent)} order(s) {reason}")
                    return True
                for o in todo:
                    oid = str(o.get("orderid"))
                    if time.time() - sent.get(oid, 0) < 3:     # re-send a cancel at most every 3 s
                        continue
                    sent[oid] = time.time()
                    try:
                        res = self.smart.cancelOrder(oid, o.get("variety") or "NORMAL")
                        print(f"Cancel sent {oid} {o.get('tradingsymbol')} ({self._status(o)}) {reason}: {res}")
                    except Exception as e:
                        print(f"Cancel failed for {oid}: {e}")
            if time.time() >= deadline:
                print(f"Could not confirm cancel {reason} (order book {'unreadable' if pend is None else 'still pending'})")
                return False
            time.sleep(ORDER_POLL_SECS)

    def cancel_pending_orders(self, reason="") -> int:
        if PAPER_MODE:
            return 0
        pend = self.open_orders()
        if pend is None:
            tg("⚠️ Could not read order book to cancel pending orders. Check Angel One for open orders.")
            return 0
        if not pend:
            return 0
        if self._cancel_confirm(reason=reason):
            tg(f"🧹 Cancelled {len(pend)} pending order(s) {reason}".strip())
        else:
            tg(f"⚠️ Cancel of {len(pend)} pending order(s) {reason} NOT confirmed by the broker.".strip())
        return len(pend)

    def _quote(self, token) -> Dict[str, float]:
        """LTP, best bid / ask and circuit limits for one NFO token (empty dict if unavailable)."""
        try:
            res = self.smart.getMarketData("FULL", {"NFO": [str(token)]})
            rows = ((res or {}).get("data") or {}).get("fetched") or []
            if rows:
                r = rows[0]
                depth = r.get("depth") or {}
                buy = [float(d.get("price") or 0) for d in (depth.get("buy") or []) if float(d.get("price") or 0) > 0]
                sell = [float(d.get("price") or 0) for d in (depth.get("sell") or []) if float(d.get("price") or 0) > 0]
                return {"ltp": float(r.get("ltp") or 0), "bid": max(buy) if buy else 0.0,
                        "ask": min(sell) if sell else 0.0,
                        "upper": float(r.get("upperCircuit") or 0), "lower": float(r.get("lowerCircuit") or 0)}
        except Exception as e:
            print(f"FULL quote error for {token}: {e}")
        ltp = self.get_ltp_retry("NFO", token, tries=2)
        return {"ltp": ltp} if ltp else {}

    @staticmethod
    def _exit_limit_price(side, q, attempt) -> float:
        """Aggressive limit: through the best ask (BUY) / bid (SELL), wider on every attempt,
        kept inside the exchange's circuit limits and on the 0.05 tick."""
        buf = EXIT_LIMIT_BUFFERS_PCT[min(attempt, len(EXIT_LIMIT_BUFFERS_PCT) - 1)] / 100.0
        ltp, bid, ask = q.get("ltp") or 0, q.get("bid") or 0, q.get("ask") or 0
        if side == "BUY":
            ref = max(ltp, ask)
            px = max(ref * (1 + buf), ref + EXIT_MIN_BUFFER_PTS)
            if q.get("upper"):
                px = min(px, q["upper"])
            return round(math.ceil(round(px / TICK, 6)) * TICK, 2)
        ref = min(x for x in (ltp, bid) if x > 0) if (ltp > 0 or bid > 0) else 0
        px = min(ref * (1 - buf), ref - EXIT_MIN_BUFFER_PTS)
        if q.get("lower"):
            px = max(px, q["lower"])
        return max(TICK, round(math.floor(round(px / TICK, 6)) * TICK, 2))

    def flatten_symbol(self, sym, token):
        """Bring the broker's net position in `sym` to zero.
        Returns (ok, fills, last_problem); fills = [(side, qty, avg_px), ...] of what actually traded.
        The broker's position is re-read before every order, so partial fills are never doubled."""
        fills, problem, use_market = [], "", False
        for attempt in range(EXIT_MAX_ATTEMPTS):
            if not self._cancel_confirm(symbols={sym}, reason=f"before exit attempt {attempt + 1} on {sym}"):
                problem = "an earlier order could not be cancelled"
                continue
            net = self.get_net_positions()
            if net is None:
                problem = "broker positions unreadable"
                continue
            n = net.get(sym, 0)
            if n == 0:
                return True, fills, ""
            side = "BUY" if n < 0 else "SELL"
            qty = min(abs(n), MAX_ORDER_QTY)
            q = {} if use_market else self._quote(token)
            if q.get("ltp") or q.get("ask") or q.get("bid"):
                otype, px = "LIMIT", self._exit_limit_price(side, q, attempt)
            else:
                otype, px = "MARKET", 0.0
            use_market = False
            print(f"Exit attempt {attempt + 1}: {side} {qty} {sym} {otype} {px or ''} (broker net {n}, quote {q})")
            try:
                oid = self._place(sym, token, side, qty, otype, px)
            except OrderError as e:
                problem = str(e)
                time.sleep(1)
                continue
            info = self._wait_terminal(oid, EXIT_WAIT_SECS)
            st = self._status(info)
            if st != "complete" and st not in TERMINAL_STATES:
                self._cancel_confirm(order_ids={str(oid)}, reason=f"(exit attempt {attempt + 1} not filled, re-pricing)")
                info = self._order_info(oid) or info
                st = self._status(info)
            filled = int(float((info or {}).get("filledshares") or 0))
            if st == "complete" and not filled:
                filled = qty
            if filled:
                avg = float((info or {}).get("averageprice") or 0) or px or (q.get("ltp") or 0)
                fills.append((side, filled, avg))
            if st == "rejected":
                problem = f"{otype} order rejected: {(info or {}).get('text', '')}"
                tg(f"❌ Exit order rejected: {side} {qty} {sym} {otype} {px or ''} - {(info or {}).get('text', '')}. Retrying.")
                use_market = otype == "LIMIT"     # a limit rejected (e.g. price band) -> try one MARKET next
            elif st != "complete":
                problem = f"{otype} order not filled in {EXIT_WAIT_SECS}s (status {st or 'unknown'})"
        net = self.get_net_positions()
        if net is not None and net.get(sym, 0) == 0 and self._cancel_confirm(symbols={sym}, reason="(final check)"):
            return True, fills, ""
        return False, fills, problem or "not flat after all attempts"

    def close_leg(self, leg: Leg, ref_ltp, force_market=False):
        expected = -leg.qty if leg.side == "SELL" else leg.qty
        close_side = "BUY" if leg.side == "SELL" else "SELL"
        qty_to_close = leg.qty
        status = "closed"

        if not PAPER_MODE:
            self.cancel_pending_orders(f"before exiting {leg.symbol}")
            net = self.get_net_positions()
            if net is None:
                msg = f"Cannot read broker positions - NOT sending exit for {leg.symbol}"
                tg(f"🚨 {msg}. CHECK AND CLOSE MANUALLY IF STILL OPEN.")
                if not EXIT_BLIND_IF_POSITIONS_UNAVAILABLE:
                    raise OrderError(msg)
                tg("⚠️ EXIT_BLIND_IF_POSITIONS_UNAVAILABLE=1: trading on the bot's own records.")
            else:
                actual = net.get(leg.symbol, 0)
                if actual == 0:
                    leg.active, status = False, "already_flat"
                    sl_px = self.backup_stop_fill(leg)
                    if sl_px:
                        status = "backup_stop"
                        tg(f"🛑 {leg.symbol} was closed by its backup stop at AngelOne @ ₹{sl_px:.2f}.")
                    px = sl_px or ref_ltp or leg.entry_px
                    leg.exit_px = px
                    pnl = ((leg.entry_px - px) if leg.side == "SELL" else (px - leg.entry_px)) * leg.qty
                    self.realized += pnl
                    self.save_state()
                    tg(f"ℹ️ {leg.symbol} is already flat at the broker - no order sent.")
                    return pnl, status
                if (actual < 0) != (expected < 0):
                    msg = (f"{leg.symbol}: broker net qty {actual} has the OPPOSITE direction to the bot's record ({expected}). No order sent.")
                    tg(f"🚨 {msg} CHECK MANUALLY.")
                    raise OrderError(msg)
                if abs(actual) != abs(expected):
                    tg(f"⚠️ {leg.symbol}: broker net qty {actual} differs from bot record {expected}. Closing the broker quantity ({abs(actual)}).")
                    qty_to_close, status = abs(actual), "partial"

        if PAPER_MODE:
            px = self.execute(leg.symbol, leg.token, close_side, qty_to_close, ref_ltp, force_market)
            self.ledger.record(close_side, px, qty_to_close)
        else:
            ok, fills, problem = self.flatten_symbol(leg.symbol, leg.token)
            for f_side, f_qty, f_px in fills:
                self.ledger.record(f_side, f_px, f_qty)
            if not ok:
                raise OrderError(f"{leg.symbol} exit not completed: {problem}")
            px = self._avg_fill(fills, close_side) or ref_ltp or leg.entry_px
        return self._book_close(leg, px, qty_to_close), status

    @staticmethod
    def _avg_fill(fills, side) -> float:
        q = sum(f[1] for f in fills if f[0] == side)
        return round(sum(f[1] * f[2] for f in fills if f[0] == side) / q, 2) if q else 0.0

    def _book_close(self, leg: Leg, px, qty) -> float:
        leg.exit_px, leg.active = px, False
        pnl = ((leg.entry_px - px) if leg.side == "SELL" else (px - leg.entry_px)) * qty
        self.realized += pnl
        self.save_state()
        return pnl

    def verify_flat(self) -> bool:
        if PAPER_MODE:
            return True
        for rnd in range(1, FLAT_VERIFY_ROUNDS + 1):
            time.sleep(2)
            self.cancel_pending_orders(f"(post-exit check, round {rnd})")
            net = self.get_net_positions()
            leftover = None if net is None else {s: q for s, q in net.items() if q != 0}
            pend = self.open_orders()
            if leftover == {} and pend == []:
                tg("✅ VERIFIED FLAT: no open positions or pending orders on the bot's symbols.")
                return True
            if leftover is None or pend is None:
                print(f"verify_flat round {rnd}: could not read positions/orders")
                continue
            if leftover:
                tg(f"⚠️ Round {rnd}: still open after exit: {leftover}. Closing again.")
                self.emergency_square_off(f"post-exit leftovers {leftover}")
            elif pend:
                print(f"verify_flat round {rnd}: {len(pend)} order(s) still pending after cancel")
        net = self.get_net_positions()
        pend = self.open_orders()
        leftover = None if net is None else {s: q for s, q in net.items() if q != 0}
        tg(f"🚨🚨 NOT VERIFIED FLAT after {FLAT_VERIFY_ROUNDS} rounds.\nPositions: {leftover if leftover is not None else 'UNREADABLE'}\nPending orders: {len(pend) if pend is not None else 'UNREADABLE'}\nOPEN ANGEL ONE AND CLOSE / CANCEL MANUALLY NOW.")
        return False

    def active(self, role=None) -> List[Leg]:
        return [l for l in self.legs if l.active and (role is None or l.role == role)]

    def emergency_square_off(self, reason=""):
        if PAPER_MODE:
            tg(f"🛑 [paper] emergency square-off triggered: {reason}")
            return
        tg(f"🛑 EMERGENCY SQUARE-OFF: {reason}")
        self.cancel_pending_orders("before emergency square-off")
        positions = None
        for i in range(POSITION_READ_TRIES):
            try:
                res = self.smart.position()
                if res and res.get("status"):
                    positions = res.get("data") or []
                    break
            except Exception as e:
                print(f"position() error (try {i + 1}): {e}")
            time.sleep(0.7 * (i + 1))
        if positions is None:
            tg("🚨 Could not read positions. CLOSE POSITIONS MANUALLY IN ANGEL ONE NOW.")
            return
        todo = []
        for p in positions:
            if p.get("exchange") != "NFO" or p.get("tradingsymbol") not in self.traded_symbols:
                continue
            if str(p.get("producttype") or "INTRADAY").upper() != "INTRADAY":
                continue
            net = int(float(p.get("netqty", 0) or 0))
            if net != 0:
                todo.append((0 if net < 0 else 1, p["tradingsymbol"], str(p["symboltoken"]), net))
        todo.sort()
        failed = []
        for _, sym, tok, net in todo:
            side = "BUY" if net < 0 else "SELL"
            try:
                ok, fills, problem = self.flatten_symbol(sym, tok)
            except Exception as e:
                ok, fills, problem = False, [], f"error: {e}"
            for f_side, f_qty, f_px in fills:
                self.ledger.record(f_side, f_px, f_qty)
            if ok:   # book the P&L of the bot's legs in this symbol (otherwise the day's P&L misses it)
                px = self._avg_fill(fills, side)
                for leg in [l for l in self.legs if l.active and l.symbol == sym]:
                    self._book_close(leg, px or self.last_q.get(leg.token) or leg.entry_px, leg.qty)
            else:
                print(f"Emergency close failed for {sym}: {problem}")
                failed.append(f"{sym} ({problem})")
        if failed:
            tg(f"🚨 STILL OPEN after emergency exit: {', '.join(failed)}. CLOSE MANUALLY NOW.")
        else:
            tg(f"✅ Emergency square-off complete ({len(todo)} positions closed).")

    def set_timeout(self, secs):
        try:
            self.smart.timeout = secs
            print(f"➜ API timeout set to {secs}s")
        except Exception as e:
            print(f"Could not change API timeout: {e}")

    def save_state(self):
        if not self.lock_path:
            return
        try:
            with open(self.lock_path, "w") as f:
                json.dump({"status": "active" if self.active() else "flat", "pid": os.getpid(), "boot": boot_id(),
                           "paper": PAPER_MODE, "expiry": str(self.expiry), "realized": self.realized,
                           "margin_used": self.margin_used, "qty": self.qty, "rolls": self.rolls,
                           "legs": [l.__dict__ for l in self.legs]}, f, indent=1)
        except Exception as e:
            print(f"State save failed: {e}")

    def log_sheet(self, row):
        headers = ["Date", "Timestamp", "Strategy_Version", "Session_Status", "Nifty_Spot_950", "Gap_Pct",
                   "ORB_915_950_Pts", "Initial_CE_Symbol", "Initial_PE_Symbol", "Initial_Combined_Premium",
                   "Final_CE_Symbol", "Final_PE_Symbol", "Active_Qty", "Rolled_Status", "Exit_Reason",
                   "Gross_PnL", "Charges", "Net_PnL", "Margin_Used"]
        if len(row) == len(headers) - 1:   # margin column: the day's highest margin for the open legs (blank if unread)
            row = list(row) + [self.margin_used if self.margin_used else ""]
        try:   # local backup first: the sheet can fail, the disk rarely does
            new_file = not os.path.exists(LOCAL_LOG_FILE)
            with open(LOCAL_LOG_FILE, "a", newline="") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(headers)
                w.writerow(row)
        except Exception as e:
            print(f"Local log write failed: {e}")
        try:
            if not os.path.exists(SERVICE_ACCOUNT_FILE):
                raise FileNotFoundError(SERVICE_ACCOUNT_FILE)
            sh = gspread.service_account(filename=SERVICE_ACCOUNT_FILE).open_by_key(GSHEET_ID_V2)
            # By name, never "first tab": 'Live P&L' became the first tab on 2 Dec 2026 and .sheet1 then wrote
            # this bot's rows there (3 Dec). Creates the tab if it is missing.
            try:
                ws = sh.worksheet(ADAPTIVE_TAB)
            except gspread.exceptions.WorksheetNotFound:
                ws = sh.add_worksheet(title=ADAPTIVE_TAB, rows=3000, cols=len(headers))
            have = ws.row_values(1)
            if not have:
                ws.append_row(headers)
            elif len(have) < len(headers) and have == headers[:len(have)]:   # add new header cells (Margin_Used)
                for i in range(len(have), len(headers)):
                    ws.update_cell(1, i + 1, headers[i])
            ws.append_row(row)
        except Exception as e:
            print(f"Sheet logging failed: {e}")
            tg(f"⚠️ SHEET LOGGING FAILED ({e}). Please log this trade manually.")

    def version_tag(self):
        return f"{STRATEGY_VERSION} {'PAPER' if PAPER_MODE else 'LIVE'}"

    def try_roll(self, opt_type, spot):
        shorts = self.active("SHORT_" + opt_type)
        if not shorts or self.rolls[opt_type] >= MAX_ROLLS_PER_SIDE:
            return
        short = shorts[0]
        if opt_type == "CE":
            triggered = spot >= short.strike - SPOT_ROLL_BUFFER
            new_strike = short.strike + ROLL_DISTANCE_PTS
        else:
            triggered = spot <= short.strike + SPOT_ROLL_BUFFER
            new_strike = short.strike - ROLL_DISTANCE_PTS
        if not triggered:
            return
        
        contract = self.find_contract(new_strike, opt_type)
        if not contract:
            self.rolls[opt_type] = MAX_ROLLS_PER_SIDE
            tg(f"⚠️ {opt_type} roll skipped: strike {new_strike} not listed. Position unchanged.")
            return
            
        old_sym = short.symbol
        leg_pnl, close_status = self.close_leg(short, self.last_q.get(short.token))
        self.rolls[opt_type] += 1
        
        if close_status in ("already_flat", "backup_stop"):
            self.ensure_backup_stops()
            self.rolls[opt_type] = MAX_ROLLS_PER_SIDE
            tg(f"⚠️ {opt_type} roll cancelled: {old_sym} was already closed at the broker. No new leg opened.")
            return
            
        new_ltp = self.get_ltp_retry("NFO", contract["token"])
        new_leg = self.open_leg("SHORT_" + opt_type, opt_type, new_strike, contract, "SELL", new_ltp)
        self.ensure_backup_stops()          # the new leg, and the other leg's stop the roll's cancel removed
        tg(f"🔄 {opt_type} {old_sym} rolled to {new_leg.symbol} @ ₹{new_leg.entry_px:.2f}\nBooked leg P&L: ₹{leg_pnl:,.2f}\n{self.margin_line()}")

    def handle_existing_lock(self):
        """Lock exists: skipped/finished earlier, still running, or a previous run died with positions open."""
        st = None
        try:
            with open(self.lock_path) as f:
                st = json.load(f)
        except Exception:
            pass
        if not st:
            tg(f"⚠️ Bot already started today ({self.lock_path} exists, no state). Not re-entering.")
            return
        if st.get("status") != "active":
            tg(f"⚠️ Bot already ran or skipped today ({st.get('status')}). Not re-entering.")
            return
        pid = st.get("pid")
        alive = lock_owner_alive(st)
        if alive:
            tg(f"⚠️ Bot is already running (pid {pid}). Not starting a second copy.")
            return
        open_legs = [l for l in st.get("legs", []) if l.get("active")]
        syms = ", ".join(f"{l.get('side')} {l.get('symbol')} x{l.get('qty')}" for l in open_legs)
        tg(f"🚨 ORPHANED POSITIONS: a previous bot process (pid {pid}) died with legs still open: {syms}")
        if not ORPHAN_AUTO_SQUAREOFF:
            tg("ORPHAN_AUTO_SQUAREOFF is off. CLOSE THESE MANUALLY NOW.")
            return
        try:
            self.login()
            self.traded_symbols = {l["symbol"] for l in st.get("legs", []) if l.get("symbol")}
            self.emergency_square_off("orphaned positions from a dead bot process")
            self.verify_flat()
            st["status"] = "flat"
            for l in st.get("legs", []):
                l["active"] = False
            with open(self.lock_path, "w") as f:
                json.dump(st, f, indent=1)
        except Exception as e:
            tg(f"🚨 Orphan square-off failed: {e}. CLOSE MANUALLY NOW.")

    def run(self):
        today = now_ist().date()
        self.lock_path = f"run_lock_{today}_{'paper' if PAPER_MODE else 'live'}.json"

        # Atomically claim today's lock (no double-start race, e.g. cron + manual run)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
        except FileExistsError:
            self.handle_existing_lock()
            return

        def abort_and_log(reason, spot=0.0, gap=0.0, orb=0.0, routine=False):
            try:
                with open(self.lock_path, "w") as lf:
                    json.dump({"status": "skipped", "reason": reason}, lf)
            except Exception:
                pass
            today_str = str(today)
            # routine = the gap / opening-range filter said no trade today: a silent message, not an alert
            tg(f"{'⏭️ NO TRADE TODAY' if routine else '⚠️ STRATEGY SKIPPED'} ({today_str})\nReason: {reason}")
            self.log_sheet([today_str, now_ist().strftime("%H:%M:%S"), self.version_tag(), "SKIPPED",
                            round(spot, 2), round(gap, 2), round(orb, 2), "N/A", "N/A", 0.0,
                            "N/A", "N/A", 0, "No", reason, 0.0, 0.0, 0.0])

        if today.weekday() >= 5:
            abort_and_log("Weekend - Non-trading day")
            return

        try:
            import pandas_market_calendars as mcal
            nse = mcal.get_calendar('BSE') 
            schedule = nse.schedule(start_date=str(today), end_date=str(today))
            if schedule.empty:
                abort_and_log(f"Auto-Holiday detected: Exchange is officially closed.")
                return
        except ImportError:
            print("⚠️ pandas_market_calendars not installed. Cannot auto-verify holidays. Proceeding...")
        except Exception as e:
            print(f"Auto-holiday API check failed: {e}")

        # Key market event day (RBI, Budget, election results, Fed): no trade, one Telegram note (market_events.txt)
        try:
            import market_events
            event = market_events.event_on(today)
        except Exception as e:
            print(f"market_events check failed ({e}); trading as normal")
            event = None
        if event:
            abort_and_log(f"Key market event day: {event}")
            return

        entry_time = at_ist(today, ENTRY_HOUR, ENTRY_MIN)
        exit_time = at_ist(today, EXIT_HOUR, EXIT_MIN)
        grace_limit = entry_time + datetime.timedelta(minutes=ENTRY_GRACE_MIN)

        print("--------------------------------------------------")
        print(f"➜ Configured Entry Time : {entry_time.strftime('%H:%M:%S %Z')}")
        print(f"➜ Configured Exit Time  : {exit_time.strftime('%H:%M:%S %Z')}")
        print(f"➜ Configured Grace Limit: {grace_limit.strftime('%H:%M:%S %Z')} (Grace: {ENTRY_GRACE_MIN} mins)")
        print(f"➜ Current System Time   : {now_ist().strftime('%H:%M:%S %Z')}")
        print("--------------------------------------------------")

        if now_ist() > grace_limit:
            abort_and_log(f"Started too late (cutoff was {grace_limit:%H:%M:%S} IST).")
            return

        self.login()
        self.load_master()
        print(f"Mode: {'PAPER' if PAPER_MODE else 'LIVE'} | Expiry: {self.expiry} ({EXPIRY_MODE})")
        print(f"Waiting for {ENTRY_HHMM} IST ...")
        wait_until(entry_time)

        ok, spot, gap_pct, orb, msg = self.check_filters()
        if not ok:
            abort_and_log(msg, spot, gap_pct, orb, routine=spot > 0)   # feed down is an alert
            return

        atm = int(round(spot / 50.0) * 50)
        atm_ce, atm_pe = self.find_contract(atm, "CE"), self.find_contract(atm, "PE")
        
        print(f"➜ Strike Math   -> Spot: {spot:.2f} | Selected ATM: {atm}")
        
        if not atm_ce or not atm_pe:
            abort_and_log(f"ATM {atm} contracts not found for expiry {self.expiry}.", spot, gap_pct, orb)
            return
            
        q = self.get_ltps({"NFO": [atm_ce["token"], atm_pe["token"]]})
        if atm_ce["token"] not in q or atm_pe["token"] not in q:
            abort_and_log("Could not read ATM straddle prices from feed.", spot, gap_pct, orb)
            return
            
        offset = (q[atm_ce["token"]] + q[atm_pe["token"]]) * DELTA_WIDTH_MULTIPLIER
        ce_strike = int(round((spot + offset) / 50.0) * 50)
        pe_strike = int(round((spot - offset) / 50.0) * 50)
        
        print(f"➜ Strike Math   -> ATM CE LTP: {q[atm_ce['token']]} | ATM PE LTP: {q[atm_pe['token']]}")
        print(f"➜ Strike Math   -> Multiplier Offset: {offset:.2f}")
        print(f"➜ Target Strikes-> CE: {ce_strike} | PE: {pe_strike}")
        
        ce_c, pe_c = self.find_contract(ce_strike, "CE"), self.find_contract(pe_strike, "PE")
        
        if not ce_c or not pe_c:
            abort_and_log(f"Required target strikes not listed (CE {ce_strike}, PE {pe_strike}).", spot, gap_pct, orb)
            return

        lot = ce_c["lotsize"]
        self.qty = NUM_LOTS * lot

        margin_ok, margin_msg = self.check_margin()
        if not margin_ok:
            abort_and_log(f"Insufficient margin: {margin_msg}", spot, gap_pct, orb)
            return

        # Deploy Strangle (lock already claimed atomically at start)
        self.set_timeout(MONITOR_TIMEOUT_SECS)
        ltps = self.get_ltps({"NFO": [c["token"] for c in (ce_c, pe_c) if c]})
        
        short_ce = self.open_leg("SHORT_CE", "CE", ce_strike, ce_c, "SELL", ltps.get(ce_c["token"]))
        short_pe = self.open_leg("SHORT_PE", "PE", pe_strike, pe_c, "SELL", ltps.get(pe_c["token"]))

        initial_premium = short_ce.entry_px + short_pe.entry_px
        self.initial_premium = initial_premium
        self.ensure_backup_stops()
        max_loss = initial_premium * MAX_PREMIUM_LOSS_PCT * self.qty
        initial_ce_sym, initial_pe_sym = short_ce.symbol, short_pe.symbol
        
        print("--------------------------------------------------")
        print(f"➜ Execution     -> Total Lots: {NUM_LOTS} (Qty {self.qty})")
        print(f"➜ CE Roll Trigger-> Spot >= {short_ce.strike - SPOT_ROLL_BUFFER:.2f}")
        print(f"➜ PE Roll Trigger-> Spot <= {short_pe.strike + SPOT_ROLL_BUFFER:.2f}")
        print("--------------------------------------------------")

        today_str = str(today)
        tg(f"🟢 STRANGLE DEPLOYED ({NUM_LOTS} lots | {self.qty} qty | {now_ist():%H:%M})\nExpiry: {self.expiry} | Spot: {spot:.2f} | Gap {gap_pct:+.2f}% | ORB {orb:.0f} pts\nCE {short_ce.symbol} @ ₹{short_ce.entry_px:.2f} | PE {short_pe.symbol} @ ₹{short_pe.entry_px:.2f}\nCombined premium ₹{initial_premium:.2f}\nHard SL: -₹{max_loss:,.0f} ({int(MAX_PREMIUM_LOSS_PCT * 100)}% of premium)\n{self.margin_line()}")
        self.log_sheet([today_str, now_ist().strftime("%H:%M:%S"), self.version_tag(), "ENTERED",
                        round(spot, 2), round(gap_pct, 2), round(orb, 2), initial_ce_sym, initial_pe_sym,
                        round(initial_premium, 2), initial_ce_sym, initial_pe_sym, self.qty, "No",
                        "OPEN", 0.0, 0.0, 0.0])

        exit_reason, force_market = "N/A", False
        last_ok, feed_alerted = time.time(), False
        last_status = now_ist()        # first P&L update STATUS_EVERY_MIN after entry (09:45 -> 11:15, 12:45, 14:15)

        while True:
            now = now_ist()
            if self.stop_requested:
                exit_reason, force_market = "Stop signal received - exiting all positions", True
                break
            if now >= exit_time:
                exit_reason = "Time Exit (3:00 PM)"
                break

            active_legs = self.active()
            need = [NIFTY_SPOT_TOKEN] + [l.token for l in active_legs]
            q = self.get_ltps({"NSE": [NIFTY_SPOT_TOKEN], "NFO": [l.token for l in active_legs]})
            
            if any(t not in q for t in need):
                stale = time.time() - last_ok
                if stale >= DATA_FAIL_EXIT_SECS:
                    exit_reason, force_market = f"Data feed lost {int(stale)}s - forced exit", True
                    break
                if stale >= DATA_FAIL_ALERT_SECS and not feed_alerted:
                    tg(f"⚠️ No market data for {int(stale)}s. Forced exit at {DATA_FAIL_EXIT_SECS}s.")
                    feed_alerted = True
                time.sleep(1)
                continue
                
            last_ok, feed_alerted = time.time(), False
            self.last_q = q
            spot_now = q[NIFTY_SPOT_TOKEN]

            open_pnl = sum(((l.entry_px - q[l.token]) if l.side == "SELL" else (q[l.token] - l.entry_px)) * l.qty
                           for l in active_legs)
            total_pnl = self.realized + open_pnl

            if STATUS_EVERY_MIN > 0 and (now - last_status).total_seconds() >= STATUS_EVERY_MIN * 60:
                last_status = now
                legs_txt = " | ".join(f"{l.opt_type} {l.strike} ₹{q[l.token]:.2f}" for l in active_legs)
                tg(f"⏱️ {now:%I:%M %p}: P&L ₹{total_pnl:+,.0f} (hard SL -₹{max_loss:,.0f}) | Spot {spot_now:.2f}\n{legs_txt}")

            if total_pnl <= -max_loss:
                exit_reason = f"Hard SL ({int(MAX_PREMIUM_LOSS_PCT * 100)}% premium loss)"
                break

            try:
                self.try_roll("CE", spot_now)
                self.try_roll("PE", spot_now)
            except OrderError as e:
                exit_reason, force_market = f"Roll order failed: {e}", True
                break

            time.sleep(POLL_SECS)

        self.cancel_pending_orders("at exit time")
        failures = []
        for leg in sorted(self.active(), key=lambda l: 0 if l.side == "SELL" else 1):
            try:
                self.close_leg(leg, self.last_q.get(leg.token), force_market)
            except Exception as e:
                failures.append(leg.symbol)
                print(f"Exit failed for {leg.symbol}: {e}")
                
        if failures:
            self.emergency_square_off(f"normal exit failed for {', '.join(failures)}")
            
        flat_ok = self.verify_flat()
        if not flat_ok:
            exit_reason += " | NOT VERIFIED FLAT - CHECK BROKER"

        gross = self.realized
        charges = self.ledger.charges()
        net = gross - charges
        rolled = "No" if not any(self.rolls.values()) else "+".join(k for k, v in self.rolls.items() if v) + " rolled"

        def last_sym(role, default):
            m = [l.symbol for l in self.legs if l.role == role]
            return m[-1] if m else default

        tg(f"🏁 BOT CLOSED | {exit_reason}\nGross ₹{gross:+,.2f} | Charges ₹{charges:,.2f} | Net ₹{net:+,.2f}")
        self.log_sheet([today_str, now_ist().strftime("%H:%M:%S"), self.version_tag(), "TRADED",
                        round(spot, 2), round(gap_pct, 2), round(orb, 2), initial_ce_sym, initial_pe_sym,
                        round(initial_premium, 2), last_sym("SHORT_CE", "N/A"), last_sym("SHORT_PE", "N/A"),
                        self.qty, rolled, exit_reason, round(gross, 2), round(charges, 2), round(net, 2)])
        if not PAPER_MODE:
            live_ledger.record("Adaptive Strangle", f"NIFTY strangle {initial_ce_sym} / {initial_pe_sym}"
                               + (f" ({rolled})" if rolled != "No" else ""), self.qty, gross, charges, exit_reason,
                               ref=f"adaptive-{today_str}-{initial_ce_sym}-{initial_pe_sym}")
        # No logout: the session is shared with the other AngelOne bots (ao_session.py logs out at 15:45).

def _install_signal_handlers(bot):
    def _handler(signum, frame):
        if bot.legs:
            bot.stop_requested = True
            print(f"Signal {signum} received - will square off and exit.")
        else:
            print(f"Signal {signum} received before entry - exiting.")
            try:
                if bot.lock_path and os.path.exists(bot.lock_path) and os.path.getsize(bot.lock_path) == 0:
                    os.remove(bot.lock_path)
            except Exception:
                pass
            sys.exit(0)
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _handler)
        except Exception:
            pass

def watchdog_should_run() -> bool:
    """Cron watchdog (every 10 min, flock): run the bot only when it is needed, silently otherwise.
      * today's run lock is 'active' but its process is gone -> run: handle_existing_lock() squares off
        the orphaned legs (the strangle is not resumed: its rolls and stop are not rebuilt mid-day);
      * no run lock yet within the entry grace window (e.g. the VM booted after the 09:35 start) -> run normally;
      * anything else (running, finished, skipped, before 09:40) -> do nothing, send nothing."""
    today = now_ist().date()
    lock = f"run_lock_{today}_{'paper' if PAPER_MODE else 'live'}.json"
    if not os.path.exists(lock):
        start = at_ist(today, 9, 40)
        return start <= now_ist() <= at_ist(today, ENTRY_HOUR, ENTRY_MIN) + datetime.timedelta(minutes=ENTRY_GRACE_MIN)
    try:
        with open(lock) as f:
            st = json.load(f)
    except Exception:
        return False
    if st.get("status") != "active":
        return False
    return not lock_owner_alive(st)     # still running -> nothing to do


if __name__ == "__main__":
    if "--watchdog" in sys.argv and not watchdog_should_run():
        sys.exit(0)
    bot = Bot()
    _install_signal_handlers(bot)
    try:
        bot.run()
    except Exception as e:
        print(f"CRITICAL FAILURE:\n{traceback.format_exc()}")
        tg(f"🚨 FATAL BOT CRASH 🚨\n{e}\nAttempting emergency square-off...")
        try:
            if bot.smart and bot.traded_symbols:
                bot.emergency_square_off(f"crash: {e}")
                bot.verify_flat()
            if bot.legs:
                bot.log_sheet([str(now_ist().date()), now_ist().strftime("%H:%M:%S"), bot.version_tag(), "CRASHED",
                               0, 0, 0, "N/A", "N/A", 0.0, "N/A", "N/A", bot.qty, "N/A",
                               f"CRASH: {e}", round(bot.realized, 2), 0.0, 0.0])
            elif bot.lock_path and os.path.exists(bot.lock_path) and os.path.getsize(bot.lock_path) == 0:
                os.remove(bot.lock_path)   # failed before any order: allow a manual re-run today
        except Exception as e2:
            tg(f"🚨 Emergency square-off itself failed: {e2}. CLOSE POSITIONS MANUALLY NOW.")
        sys.exit(1)
