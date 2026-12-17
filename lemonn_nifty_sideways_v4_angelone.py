#!/usr/bin/env python3
"""
lemonn_nifty_sideways_v4_angelone.py  (v1.0)
NIFTY intraday sideways-day ATM short straddle on AngelOne SmartAPI.

The AngelOne copy of lemonn_nifty_sideways_v4_dhan.py (deleted 8 Dec 2026; git history has it). Same rules
(Tradetron "Nifty Sideways-Day ATM Straddle Seller v4", template 999505270):

  * NIFTY weekly options (nearest expiry), AO_V4_NUM_LOTS lots (default 5), intraday, one trade a day.
  * Entry 10:20-10:25 (moved from 10:00 on 8 Dec 2026, user), only if ALL of these hold:
      - opening gap vs previous close <= 0.5%
      - 09:15-09:59 NIFTY range <= 140 points +ORB_TOL_PCT % (default 5% = 147, 17 Dec 2026; range kept at 09:59 when the entry moved to 10:20)
      - 0 to 3 NSE trading days to the weekly expiry
      - at least 2 of these 4 "sideways" signs:
          1. India VIX <= previous close + 3%
          2. NIFTY current-month future within 0.25% of its VWAP (AngelOne FULL quote avgPrice)
          3. ATM straddle premium at 10:20 below the same strike's premium at 09:20
          4. 5-minute ADX(14) of NIFTY below 20
  * HEDGED (3 Dec 2026, user, same as Sunshine & Sunset): first BUY one OTM CE and one OTM PE (the strike
    nearest the ATM whose premium is Rs 5 or less, AO_V4_HEDGE_MAX_PREMIUM), CONFIRM both are filled in full
    and (live) shown in AngelOne's positions as this bot's own, and only then sell the straddle. If a hedge is
    not filled / confirmed, whatever was bought is sold back and the straddle is NOT sold that day.
    The hedges stay on until the straddle is closed; every exit closes the short legs first, then the hedges.
    AO_V4_HEDGE=0 turns hedging off (the old naked straddle).
  * Sell the ATM CE + PE (strike = spot rounded to 50).
  * Combined stop: exit both legs when CE + PE premium rises 40% above the combined entry. Hard exit 15:15 (7 Dec 2026).

AngelOne specifics (connection and orders as in the live adaptive_strangle_v2.py, via angelone_broker.py):
  * SmartConnect + TOTP login, never a logout (other bots share the account), one re-login on a
    rejected token.
  * Orders are marketable LIMITs, re-priced after a confirmed cancel. Every order is sized from THIS
    bot's own quantity, never from "close the symbol to zero" (another bot may hold the same strike).
  * Backup exchange stop on each leg: STOPLOSS_LIMIT BUY at BACKUP_SL_MULT x entry (default 2.5x).
  * Before entry the margin AngelOne would block is read (getMarginApi) and compared with the funds
    available (rmsLimit). Live: the trade is skipped if it does not fit. Paper: both are recorded.
  * On a restart AngelOne's net position per strike is compared with this bot's share, after taking
    off what the other bots' state files say they hold (angelone_broker.others_expected).

Paper / live: paper unless AO_V4_PAPER_MODE is exactly 0 (set with the "Bot settings (paper/live, lots)"
workflow). Paper fills: LTP -/+ 0.25 points, the same as the Dhan copy, so the two can be compared.

Output: state/lemonn_ao_v4_<yyyymmdd>.json (same format as the Dhan bot, read by daily_summary.py),
Google Sheet GSHEET_ID_V2 tabs "AO_v4_Trades" (one row per leg) and "AO_v4_Daily" (one row per day),
Telegram through notify.py.

Usage:  python3 lemonn_nifty_sideways_v4_angelone.py           run today (cron 09:08 + watchdog)
        python3 lemonn_nifty_sideways_v4_angelone.py check     read-only check of every data feed
"""
import sys
import os
import json
import time
import datetime
from dataclasses import dataclass, asdict, field
from typing import Optional, Dict, List, Tuple
from zoneinfo import ZoneInfo

CONFIG_ENV_PATH = "/etc/trade-config/config.env"
if os.path.exists(CONFIG_ENV_PATH):
    with open(CONFIG_ENV_PATH, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())

import requests
import angelone_broker as ab
import sheet_sync    # sheet rows written as they happen, resent when Google is busy (17 Dec 2026)
import hand_close    # legs the user closed by hand in the AngelOne app (10 Dec 2026)
from hedge_pick import choose_hedge
import live_ledger   # LIVE trades also go to the 'Live P&L' tab (paper never does)

try:
    import gspread
except Exception:  # sheet logging is optional
    gspread = None

IST = ZoneInfo("Asia/Kolkata")
def now_ist(): return datetime.datetime.now(IST)
def at_ist(date, hour, minute): return datetime.datetime.combine(date, datetime.time(hour, minute), tzinfo=IST)

HERE = os.path.dirname(os.path.abspath(__file__))
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GSHEET_ID_V2 = os.environ.get("GSHEET_ID_V2")
SERVICE_ACCOUNT_FILE = os.environ.get("SERVICE_ACCOUNT_FILE", os.path.join(HERE, "service_account.json"))
TRADES_TAB = os.environ.get("AO_V4_TRADES_TAB", "AO_v4_Trades")
SHEET_TAB = os.environ.get("AO_V4_SHEET_TAB", "AO_v4_Daily")
STATE_DIR = os.environ.get("LEMONN_STATE_DIR", os.path.join(HERE, "state"))
ME = "lemonn_ao_v4"

# Paper unless AO_V4_PAPER_MODE is exactly 0 (a missing value can never switch this bot live).
PAPER_MODE = os.environ.get("AO_V4_PAPER_MODE", "1").strip() != "0"
NUM_LOTS = int(os.environ.get("AO_V4_NUM_LOTS", "5"))
PAPER_SLIPPAGE_PTS = 0.25

# --- Strategy rules (same as the Dhan v4 bot) ---
INDEX = "NIFTY"
EXCH = "NFO"
SPOT_EXCH, SPOT_TOKEN = ab.SPOT[INDEX]
STRIKE_STEP = 50
MAX_GAP_PCT = 0.50
MAX_ORB_PTS = 140.0
# 17 Dec 2026 (user): a range up to ORB_TOL_PCT % over the limit still enters (Bot settings workflow, default 5).
ORB_TOL_PCT = float(os.environ.get("ORB_TOL_PCT", "5") or 5)
MAX_ORB_ALLOWED = round(MAX_ORB_PTS * (1 + ORB_TOL_PCT / 100.0), 2)
MAX_DTE = 3
MIN_SCORE = 2
VIX_MAX_RISE = 1.03
VWAP_BAND = 0.0025
ADX_PERIOD, ADX_MAX = 14, 20.0
COMBINED_SL = 1.40
REF_TIME, REF_LAST = (9, 20), (9, 30)
ENTRY, ENTRY_LAST, EXIT = (10, 20), (10, 25), (15, 15)  # entry 10:20 from 8 Dec 2026, exit 15:15 from 7 Dec (user)
ENTRY_HHMM = f"{ENTRY[0]:02d}:{ENTRY[1]:02d}"
ENTRY_LAST_HHMM = f"{ENTRY_LAST[0]:02d}:{ENTRY_LAST[1]:02d}"
ORB_START, ORB_LAST = (9, 15), (9, 59)   # opening range stays 09:15-09:59 (user, 8 Dec 2026, after the backtest)
ORB_LAST_HHMM = f"{ORB_LAST[0]:02d}:{ORB_LAST[1]:02d}"

HOLIDAY_FILE = os.path.join(HERE, "etf_dukan", "nse_holidays.txt")

# --- Risk / execution extras ---
DAILY_HARD_STOP = float(os.environ.get("DAILY_HARD_STOP", "-45000"))
BACKUP_SL_MULT = float(os.environ.get("BACKUP_SL_MULT", "2.5"))
SL_LIMIT_BUFFER_PCT = float(os.environ.get("SL_LIMIT_BUFFER_PCT", "0.05"))
USE_EXCHANGE_SL = os.environ.get("USE_EXCHANGE_SL", "1").strip().lower() in ("1", "true", "yes")
MARGIN_HEADROOM = float(os.environ.get("AO_MARGIN_HEADROOM", "1.10"))   # live: funds must cover margin x 1.10
POLL_SECS = float(os.environ.get("AO_POLL_SECS", "3.0"))
SL_CHECK_SECS = float(os.environ.get("AO_SL_CHECK_SECS", "4.0"))        # order book read for exchange stops
FEED_ALERT_SECS = int(os.environ.get("AO_FEED_ALERT_SECS", "60"))       # Telegram if no prices this long
EXIT_RETRY_UNTIL = ab.LAST_EXIT_TRY                                     # 1 min before AngelOne's intraday square-off (15:24 by default)

# --- Hedges (3 Dec 2026, user): bought and confirmed BEFORE the straddle is sold ---
HEDGE_ENABLED = os.environ.get("AO_V4_HEDGE", "1").strip() != "0"
HEDGE_MAX_PREMIUM = float(os.environ.get("AO_V4_HEDGE_MAX_PREMIUM", "5"))
HEDGE_SCAN_STRIKES = int(os.environ.get("AO_V4_HEDGE_SCAN_STRIKES", "40"))

BOT_TAG = "🟣 ANGEL v4 · Sideways Straddle (NIFTY)"


def trading_days_to_expiry(today: datetime.date, expiry: datetime.date) -> int:
    """NSE trading days after today up to and including expiry (expiry day itself = 0)."""
    if expiry <= today:
        return 0
    days = [today + datetime.timedelta(days=i) for i in range(1, (expiry - today).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    hol = set()
    try:
        with open(HOLIDAY_FILE) as f:
            hol = {l.split("#")[0].strip() for l in f} - {""}
    except OSError:
        pass
    try:
        import pandas_market_calendars as mcal
        open_days = {d.date().isoformat() for d in mcal.get_calendar("XNSE").valid_days(
            start_date=str(days[0]), end_date=str(days[-1]))} if days else set()
        days = [d for d in days if d.isoformat() in open_days]
    except Exception:
        pass
    return sum(1 for d in days if d.isoformat() not in hol or d == expiry)


def tg(message: str):
    tag = ("[PAPER] " if PAPER_MODE else "[LIVE] ") + BOT_TAG + "\n"
    print(f"{now_ist():%H:%M:%S} {tag}{message}", flush=True)
    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        try:
            import notify
            notify.send(tag, message, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, timeout=5, retry=False)
            return
        except ImportError:
            pass
        except Exception:
            return
        try:
            requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                          json={"chat_id": TELEGRAM_CHAT_ID, "text": f"{tag}{message}"}, timeout=5)
        except Exception:
            pass


def log(msg: str):
    print(f"{now_ist():%H:%M:%S} {msg}", flush=True)


def wait_until(target):
    while True:
        rem = (target - now_ist()).total_seconds()
        if rem <= 0:
            return
        time.sleep(min(rem, 1.0))


def margin_text(need, free) -> str:
    """The margin line of an order-placed Telegram message."""
    if not need:
        return "Margin needed: could not read from AngelOne"
    return f"Margin needed: ₹{need:,.0f}" + (f" (free ₹{free:,.0f})" if free is not None else "")


def key_event_today(day):
    """Key market event (RBI, Budget, election results, Fed) from market_events.txt, else None."""
    try:
        import market_events
        return market_events.event_on(day)
    except Exception as e:
        print(f"market_events check failed ({e}); trading as normal", flush=True)
        return None


def is_holiday(day: datetime.date) -> bool:
    try:
        with open(HOLIDAY_FILE) as f:
            if day.isoformat() in {l.split("#")[0].strip() for l in f}:
                return True
    except OSError:
        pass
    try:
        import pandas_market_calendars as mcal
        return mcal.get_calendar("NSE").schedule(start_date=str(day), end_date=str(day)).empty
    except Exception:
        return False


@dataclass
class Leg:
    session: str
    opt_type: str
    strike: int
    symbol: str
    token: str
    side: str            # "SELL" = short premium leg
    qty: int
    entry_px: float
    sl_px: float = 0.0
    is_hedge: bool = False
    active: bool = True
    sl_moved_to_cost: bool = False
    sl_order_id: str = ""
    sl_limit_px: float = 0.0
    exit_px: float = 0.0
    exit_reason: str = ""
    opened_at: float = field(default_factory=time.time)   # epoch; hand_close.py skips a leg opened moments ago

    def pnl(self, px: float) -> float:
        return (self.entry_px - px) * self.qty if self.side == "SELL" else (px - self.entry_px) * self.qty


def adx(h: List[float], l: List[float], c: List[float], n: int = 14) -> Optional[float]:
    """Wilder ADX (same method as TA-Lib and the Dhan bot)."""
    if len(c) < 2 * n + 1:
        return None
    tr, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    atr, p, m = sum(tr[:n]), sum(pdm[:n]), sum(mdm[:n])
    dx = []
    for i in range(n, len(tr) + 1):
        if i > n:
            atr = atr - atr / n + tr[i - 1]
            p = p - p / n + pdm[i - 1]
            m = m - m / n + mdm[i - 1]
        pdi = 100 * p / atr if atr else 0.0
        mdi = 100 * m / atr if atr else 0.0
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) else 0.0)
    if len(dx) < n:
        return None
    a = sum(dx[:n]) / n
    for v in dx[n:]:
        a = (a * (n - 1) + v) / n
    return a


class LemonnV4AngelBot:
    def __init__(self, broker=None):
        self.broker = broker or ab.AngelBroker(log=log, alert=tg)
        self.options: List[dict] = []
        self.expiry: Optional[datetime.date] = None
        self.lot_size = 0
        self.fut: Optional[dict] = None
        self.vix_token = ab.VIX_TOKEN_DEFAULT
        self.today = now_ist().date()
        self.legs: List[Leg] = []
        self.realized_pnl = 0.0
        self.phase = "init"     # init -> open -> done
        self.halted = False
        self.info: Dict = {}
        self.logged = False
        self.state_path = os.path.join(STATE_DIR, f"{ME}_{self.today:%Y%m%d}.json")

    # ---------------- state
    def save_state(self):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump({"date": str(self.today), "broker": "AngelOne", "exch": EXCH, "paper": PAPER_MODE,
                           "lots": NUM_LOTS, "phase": self.phase, "halted": self.halted,
                           "realized_pnl": self.realized_pnl, "legs": [asdict(l) for l in self.legs],
                           "info": self.info, "logged": self.logged}, fh, indent=1)
            os.replace(tmp, self.state_path)
        except Exception as e:
            print(f"⚠️ State save failed: {e}")

    def load_state(self) -> bool:
        if not os.path.exists(self.state_path):
            return False
        try:
            with open(self.state_path) as fh:
                st = json.load(fh)
            legs_open = any(d.get("active") for d in st.get("legs", []))
            if "paper" in st and bool(st["paper"]) != PAPER_MODE and legs_open and st.get("phase") != "done":
                # e.g. a VM restart where the bot came up before the paper/live settings were applied
                tg(f"🚨 {ME}: today's trade was opened in {'PAPER' if st['paper'] else 'LIVE'} mode but the settings now "
                   f"say {'PAPER' if PAPER_MODE else 'LIVE'}. Not resuming; CHECK ANGELONE POSITIONS.")
                raise SystemExit(1)
            self.phase = st.get("phase", "init")
            self.halted = st.get("halted", False)
            self.realized_pnl = float(st.get("realized_pnl", 0.0))
            self.legs = [Leg(**d) for d in st.get("legs", [])]
            self.info = st.get("info", {}) or {}
            self.logged = bool(st.get("logged", False))
            msg = (f"♻️ Resumed state: phase={self.phase}, active legs={sum(l.active for l in self.legs)}, "
                   f"realised ₹{self.realized_pnl:,.0f}")
            print(msg) if self.phase in ("init", "done") else tg(msg)
            return True
        except Exception as e:
            tg(f"⚠️ Could not read state file ({e}). Starting fresh - CHECK ANGELONE POSITIONS MANUALLY.")
            return False

    # ---------------- master
    def load_master(self):
        m = ab.load_index_master(self.today, STATE_DIR, log=log)
        self.vix_token = os.environ.get("AO_INDIA_VIX_TOKEN") or m.get("vix_token") or ab.VIX_TOKEN_DEFAULT
        opts = [r for r in m["options"] if r["name"] == INDEX and r["exch"] == EXCH]
        if not opts:
            raise RuntimeError(f"Scrip master has no {INDEX} options on/after {self.today}.")
        self.expiry = datetime.date.fromisoformat(sorted({r["expiry"] for r in opts})[0])
        self.options = [r for r in opts if r["expiry"] == self.expiry.isoformat()]
        lots = [r["lot"] for r in self.options if r["lot"] > 0]
        self.lot_size = max(set(lots), key=lots.count) if lots else 0
        if self.lot_size <= 0:
            raise RuntimeError("Could not read the NIFTY lot size from the scrip master.")
        futs = sorted([r for r in m["futures"] if r["name"] == INDEX and r["exch"] == EXCH], key=lambda r: r["expiry"])
        self.fut = futs[0] if futs else None
        log(f"✅ Master loaded. Expiry {self.expiry}, lot {self.lot_size}, future {self.fut and self.fut['symbol']}, "
            f"VIX token {self.vix_token}")

    def find_contract(self, strike: int, opt_type: str) -> Optional[Dict]:
        for r in self.options:
            if r["strike"] == float(strike) and r["opt"] == opt_type:
                return {"symbol": r["symbol"], "token": r["token"], "strike": int(strike)}
        return None

    # ---------------- data
    def get_spot(self) -> float:
        return self.broker.ltp(SPOT_EXCH, [SPOT_TOKEN]).get(SPOT_TOKEN, 0.0)

    def spot_ohlc(self) -> dict:
        q = self.broker.full(SPOT_EXCH, SPOT_TOKEN)
        if q.get("open") and q.get("close"):
            return q
        # fallback: today's 1-minute candles + previous daily close (as the adaptive bot does)
        d = self.today
        bars = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_MINUTE", at_ist(d, 9, 15), now_ist())
        days = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_DAY", at_ist(d - datetime.timedelta(days=12), 9, 15),
                                   at_ist(d, 9, 15))
        prev = [b for b in days if b["t"].date() < d]
        if not bars or not prev:
            return {}
        return {"ltp": bars[-1]["c"], "open": bars[0]["o"], "high": max(b["h"] for b in bars),
                "low": min(b["l"] for b in bars), "close": prev[-1]["c"]}

    def straddle_px(self, strike: int) -> Tuple[float, float]:
        ce, pe = self.find_contract(strike, "CE"), self.find_contract(strike, "PE")
        if not ce or not pe:
            return 0.0, 0.0
        ltp = self.broker.ltp(EXCH, [ce["token"], pe["token"]])
        return ltp.get(ce["token"], 0.0), ltp.get(pe["token"], 0.0)

    # ---------------- the entry-time (10:20) decision
    def check_gap(self) -> bool:
        o = self.spot_ohlc()
        op, pc = float(o.get("open") or 0), float(o.get("close") or 0)
        if op > 0 and pc > 0:
            gap = abs(op - pc) / pc * 100.0
            self.info.update(gap_pct=round(gap, 3), open=op, prev_close=pc)
            return gap <= MAX_GAP_PCT
        self.info.update(gap_pct=None)
        tg("⚠️ Could not read NIFTY open / previous close - gap check treated as passed.")
        return True

    def capture_ref_straddle(self):
        spot = self.get_spot()
        if spot <= 0:
            return
        k = int(round(spot / STRIKE_STEP) * STRIKE_STEP)
        c, p = self.straddle_px(k)
        if c > 0 and p > 0:
            self.info.update(ref_strike=k, straddle_920=round(c + p, 2))
            self.save_state()
            log(f"📌 09:20 reference straddle {k}: ₹{c + p:.2f}")

    def evaluate(self) -> bool:
        I, d = self.info, self.today
        entry_at = at_ist(d, *ENTRY)
        bars = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_MINUTE", at_ist(d, *ORB_START), entry_at)
        bars = [b for b in bars if at_ist(d, *ORB_START) <= b["t"] <= at_ist(d, *ORB_LAST)]   # 09:15-09:59 bars
        if bars:
            I["orb_pts"] = round(max(b["h"] for b in bars) - min(b["l"] for b in bars), 2)
        else:
            o = self.spot_ohlc()
            I["orb_pts"] = round(float(o.get("high") or 0) - float(o.get("low") or 0), 2)
            I["orb_note"] = "day OHLC fallback"
        I["dte"] = trading_days_to_expiry(d, self.expiry)

        # 1. India VIX vs previous close
        v = self.broker.full("NSE", self.vix_token)
        I["vix"], I["vix_prev"] = (v.get("ltp") or None), (v.get("close") or None)
        s1 = bool(I["vix"] and I["vix_prev"] and I["vix"] <= I["vix_prev"] * VIX_MAX_RISE)
        # 2. Future within 0.25% of VWAP
        s2 = False
        if self.fut:
            q = self.broker.full(EXCH, self.fut["token"])
            fl, vw = float(q.get("ltp") or 0), float(q.get("avg") or 0)
            I["fut"], I["fut_vwap"] = fl or None, vw or None
            if fl and vw:
                I["fut_vwap_pct"] = round((fl - vw) / vw * 100, 3)
                s2 = abs(fl - vw) / vw <= VWAP_BAND
        # 3. Straddle decaying since 09:20 (same strike)
        s3 = False
        if I.get("ref_strike") and I.get("straddle_920"):
            c, p = self.straddle_px(int(I["ref_strike"]))
            if c > 0 and p > 0:
                I["straddle_1000"] = round(c + p, 2)
                s3 = (c + p) < I["straddle_920"]
        # 4. 5-minute ADX(14) of NIFTY, last closed bar
        b5 = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "FIVE_MINUTE", at_ist(d - datetime.timedelta(days=7), 9, 15),
                                 entry_at)
        b5 = [b for b in b5 if b["t"] + datetime.timedelta(minutes=5) <= now_ist()]
        a = adx([b["h"] for b in b5], [b["l"] for b in b5], [b["c"] for b in b5], ADX_PERIOD) if b5 else None
        I["adx"] = round(a, 2) if a is not None else None
        s4 = a is not None and a < ADX_MAX

        I["score"] = int(s1) + int(s2) + int(s3) + int(s4)
        checks = {"gap": I.get("gap_pct") is None or I["gap_pct"] <= MAX_GAP_PCT,
                  "orb": I["orb_pts"] <= MAX_ORB_ALLOWED, "dte": I["dte"] <= MAX_DTE, "score": I["score"] >= MIN_SCORE}
        ok = all(checks.values())
        mk = lambda b: "✅" if b else "❌"
        tg(f"🧭 NIFTY v4 {ENTRY_HHMM} check\n"
           f"{mk(checks['gap'])} Gap {I.get('gap_pct')}% (max {MAX_GAP_PCT}%)\n"
           f"{mk(checks['orb'])} 09:15-{ORB_LAST_HHMM} range {I['orb_pts']} pts (max {MAX_ORB_PTS:.0f} +{ORB_TOL_PCT:g}% = {MAX_ORB_ALLOWED:g})\n"
           f"{mk(checks['dte'])} {I['dte']} trading day(s) to expiry {self.expiry} (max {MAX_DTE})\n"
           f"{mk(checks['score'])} Sideways score {I['score']}/4 (need {MIN_SCORE}):\n"
           f"   {mk(s1)} VIX {I.get('vix')} vs prev {I.get('vix_prev')}\n"
           f"   {mk(s2)} Future vs VWAP {I.get('fut_vwap_pct')}%\n"
           f"   {mk(s3)} Straddle {ENTRY_HHMM} {I.get('straddle_1000')} vs 09:20 {I.get('straddle_920')}\n"
           f"   {mk(s4)} ADX(14, 5m) {I.get('adx')}\n"
           f"➡️ {'TRADE' if ok else 'NO TRADE today'}")
        I["decision"] = "TRADE" if ok else "SKIP: " + ", ".join(k for k, v in checks.items() if not v)
        self.save_state()
        return ok

    # ---------------- margin (shared account)
    def margin_ok(self, legs: List[Tuple[dict, str]], qty: int) -> bool:
        """Margin AngelOne would block for the new position vs the funds free right now. The funds figure
        already reflects what the other bots hold. Live: skip if it does not fit. Paper: record only."""
        need = self.broker.margin([(EXCH, c["token"], qty, side) for c, side in legs])
        free = self.broker.funds()
        self.info.update(margin_needed=round(need) if need else None, funds_free=round(free) if free is not None else None)
        self.save_state()
        if PAPER_MODE or need is None or free is None:
            if not PAPER_MODE:
                tg(f"⚠️ Could not read margin ({need}) or funds ({free}); placing the trade without the check.")
            return True
        if free < need * MARGIN_HEADROOM:
            tg(f"🛑 Not enough margin: need ₹{need:,.0f} (+{(MARGIN_HEADROOM - 1) * 100:.0f}% headroom), "
               f"free ₹{free:,.0f} (other bots on the account use the rest). No trade.")
            return False
        return True

    # ---------------- trade
    def deploy(self) -> bool:
        spot = self.get_spot()
        if spot <= 0:
            tg("⚠️ No NIFTY price at entry - no trade.")
            return False
        k = int(round(spot / STRIKE_STEP) * STRIKE_STEP)
        ce, pe = self.find_contract(k, "CE"), self.find_contract(k, "PE")
        if not ce or not pe:
            tg(f"⚠️ ATM {k} contracts not found - no trade.")
            return False
        if not PAPER_MODE:
            clash = ab.others_symbols(self.today, ME, STATE_DIR)
            if ce["token"] in clash or pe["token"] in clash:
                tg(f"🛑 {k} straddle is also held by the {clash.get(ce['token']) or clash.get(pe['token'])} "
                   f"bot, whose exit closes the whole symbol. No trade.")
                return False
        qty = NUM_LOTS * self.lot_size
        hedges: Dict[str, Tuple[dict, float, str]] = {}
        if HEDGE_ENABLED:
            busy = set(clash) if not PAPER_MODE else set()      # never hedge with a strike the Adaptive bot holds
            for opt in ("CE", "PE"):
                c, px, note = self.pick_hedge(opt, k, busy)
                if not c:
                    self.info["decision"] = f"SKIP: no {opt} hedge"
                    tg(f"⚠️ No {opt} hedge ({note}) - straddle NOT sold.")
                    return False
                hedges[opt] = (c, px, note)
        plan = [(hedges[o][0], "BUY") for o in ("CE", "PE") if o in hedges] + [(ce, "SELL"), (pe, "SELL")]
        if not self.margin_ok(plan, qty):
            return False
        if hedges:
            naked = self.broker.margin([(EXCH, c["token"], qty, "SELL") for c in (ce, pe)])
            self.info["margin_no_hedge"] = round(naked) if naked else None
            # 1) buy both hedges, 2) confirm both, 3) only then sell
            for opt in ("CE", "PE"):
                c, px, note = hedges[opt]
                f = self.execute_order(c["symbol"], c["token"], "BUY", qty, px)
                if f:
                    self.legs.append(Leg("HEDGE", opt, int(c["strike"]), c["symbol"], c["token"], "BUY", f[1], f[0],
                                         is_hedge=True))
                    self.save_state()
                if not f or f[1] < qty:
                    return self.abandon_hedges(f"{opt} hedge {c['symbol']} not filled in full "
                                               f"({f[1] if f else 0}/{qty})")
            ok, why = self.hedges_confirmed(qty)
            if not ok:
                return self.abandon_hedges(why)
            hl = {l.opt_type: l for l in self.legs if l.is_hedge and l.active}
            self.info.update(hedge_ce=hl["CE"].symbol, hedge_pe=hl["PE"].symbol,
                             hedge_cost=round(hl["CE"].entry_px + hl["PE"].entry_px, 2))
            self.save_state()
            tg(f"🛡️ Hedges bought and confirmed x{qty}: {hl['CE'].symbol} @ ₹{hl['CE'].entry_px:.2f} "
               f"({hedges['CE'][2]}) · {hl['PE'].symbol} @ ₹{hl['PE'].entry_px:.2f} ({hedges['PE'][2]})")
        ltp = self.broker.ltp(EXCH, [ce["token"], pe["token"]])
        opened: List[Leg] = []
        for opt, c in (("CE", ce), ("PE", pe)):
            f = self.execute_order(c["symbol"], c["token"], "SELL", qty, ltp.get(c["token"], 0.0))
            if not f:
                tg(f"↩️ {opt} sell failed - unwinding (short legs first, then the hedges).")
                self.unwind_all("UNWIND")
                return False
            leg = Leg("STRADDLE", opt, k, c["symbol"], c["token"], "SELL", f[1], f[0],
                      sl_px=round(f[0] * BACKUP_SL_MULT, 1))
            self.legs.append(leg); opened.append(leg); self.save_state()
        for leg in opened:
            self.place_exchange_sl(leg)
        e = sum(l.entry_px for l in opened)
        self.info.update(strike=k, ce_entry=opened[0].entry_px, pe_entry=opened[1].entry_px,
                         combined_entry=round(e, 2), stop_level=round(e * COMBINED_SL, 2),
                         entry_time=f"{now_ist():%H:%M}")
        self.save_state()
        tg(f"🟢 SOLD NIFTY {k} straddle ({self.expiry}) x{qty}\n"
           f"CE ₹{opened[0].entry_px:.2f} + PE ₹{opened[1].entry_px:.2f} = ₹{e:.2f}\n"
           f"Combined stop ₹{e * COMBINED_SL:.2f} (+40%), exit {EXIT[0]}:{EXIT[1]:02d}"
           + (f"\nHedges {self.info.get('hedge_ce')} / {self.info.get('hedge_pe')} (₹{self.info.get('hedge_cost'):.2f})"
              if hedges else "")
           + "\n" + margin_text(self.info.get("margin_needed"), self.info.get("funds_free"))
           + (f" | without hedges ₹{self.info['margin_no_hedge']:,.0f}" if self.info.get("margin_no_hedge") else "")
           + (f"\nBackup exchange stops at {BACKUP_SL_MULT}x each leg" if any(l.sl_order_id for l in opened) else ""))
        return True

    # ---------------- hedges
    def pick_hedge(self, opt: str, k: int, busy: set) -> Tuple[Optional[dict], float, str]:
        """OTM strike nearest the ATM k whose premium is <= HEDGE_MAX_PREMIUM (Sunshine & Sunset rule)."""
        ks = sorted({int(r["strike"]) for r in self.options if r["opt"] == opt})
        side = [s for s in ks if s > k] if opt == "CE" else sorted([s for s in ks if s < k], reverse=True)
        cands = [self.find_contract(s, opt) for s in side[:HEDGE_SCAN_STRIKES]]
        cands = [c for c in cands if c and c["token"] not in busy]
        if not cands:
            return None, 0.0, "no OTM contracts"
        prices: Dict[str, float] = {}
        for j in range(0, len(cands), 50):
            prices.update(self.broker.ltp(EXCH, [c["token"] for c in cands[j:j + 50]]))
        return choose_hedge(cands, prices, HEDGE_MAX_PREMIUM)

    def hedges_confirmed(self, qty: int) -> Tuple[bool, str]:
        """Both hedges held in full; live: AngelOne's net position minus the other bots' shows them as ours."""
        hl = [l for l in self.legs if l.is_hedge and l.active]
        if len(hl) != 2 or any(l.qty < qty for l in hl):
            return False, "both hedges are not held in full"
        if PAPER_MODE:
            return True, ""
        net = self.broker.positions(EXCH)
        if net is None:
            return False, "AngelOne positions unreadable, hedges not confirmed"
        others = ab.others_expected(self.today, EXCH, ME, STATE_DIR)
        for l in hl:
            have = net.get(l.token, 0) - others.get(l.token, 0)
            if have < l.qty:
                return False, f"{l.symbol} not shown in AngelOne positions (this bot's share {have}, need +{l.qty})"
        return True, ""

    def abandon_hedges(self, why: str) -> bool:
        """A hedge was not filled / confirmed: no straddle today; sell back whatever hedge was bought."""
        self.info["decision"] = "SKIP: hedge not confirmed"
        tg(f"🛑 {why}. Straddle NOT sold; selling back any hedge bought.")
        self.unwind_all("HEDGE_UNWIND")
        return False

    def unwind_all(self, reason: str):
        ltp = self.broker.ltp(EXCH, [l.token for l in self.legs if l.active]) if any(l.active for l in self.legs) else {}
        self.close_all(ltp, reason)
        self.retry_open_exits(reason)
        self.verify_flat()

    def close_all(self, ltp: Dict[str, float], reason: str):
        """Short legs first (they carry the margin and the risk), then the hedges."""
        for l in sorted([l for l in self.legs if l.active], key=lambda l: l.side != "SELL"):
            self.close_leg(l, ltp.get(l.token, 0.0), reason)

    def monitor(self):
        exit_at = at_ist(self.today, *EXIT)
        shorts = [l for l in self.legs if l.side == "SELL"]
        entry = sum(l.entry_px for l in shorts)
        stop = entry * COMBINED_SL
        last_sl_check = 0.0
        last_ok, alerted = time.time(), False
        last_hc = time.time()
        while now_ist() < exit_at and not self.halted:
            self.sync_sheet()              # an exit (stop, hand close) reaches the sheet within the minute
            active = [l for l in self.legs if l.active]
            if not active:
                break
            if not PAPER_MODE and hand_close.due(last_hc):
                last_hc = time.time()
                if self.sync_hand_close():
                    rem = [l for l in self.legs if l.active]
                    if rem:
                        tg("✋ Both shorts were closed by hand at AngelOne: the bot sells its own hedges and is done "
                           "for the day (no new trade).")
                        self.close_all(self.broker.ltp(EXCH, [l.token for l in rem]), "SHORTS_CLOSED_BY_HAND")
                    break
                active = [l for l in self.legs if l.active]
                if not active:
                    break
            ltp = self.broker.ltp(EXCH, [l.token for l in active])
            if ltp:
                last_ok, alerted = time.time(), False
            elif not alerted and time.time() - last_ok >= FEED_ALERT_SECS:
                tg(f"⚠️ No AngelOne prices for {FEED_ALERT_SECS}s: the stops are not being checked. Still retrying.")
                alerted = True
            # Backup exchange stop filled? -> close the rest
            if not PAPER_MODE and any(l.sl_order_id for l in active) and time.time() - last_sl_check >= SL_CHECK_SECS:
                last_sl_check = time.time()
                hit = False
                for l in active:
                    if not l.sl_order_id:
                        continue
                    o = self.broker.order_info(l.sl_order_id)
                    st = self.broker.status_of(o)
                    if st == "complete":
                        l.sl_order_id = ""
                        self._book_exit(l, self.broker.avg_of(o) or l.sl_px, "BACKUP_SL")
                        hit = True
                    elif st in ("rejected", "cancelled", "canceled"):
                        tg(f"⚠️ Backup stop for {l.symbol} is {st}; the combined software stop still works.")
                        l.sl_order_id = ""
                        self.save_state()
                if hit:
                    self.close_all(ltp, "BACKUP_SL_OTHER_LEG")
                    break
            if ltp and all(ltp.get(l.token, 0) > 0 for l in shorts if l.active):
                cur = sum(ltp.get(l.token, l.exit_px) if l.active else l.exit_px for l in shorts)
                if cur >= stop:
                    tg(f"🛑 Combined stop: CE+PE ₹{cur:.2f} >= ₹{stop:.2f}")
                    self.close_all(ltp, "COMBINED_STOP_40")
                    break
                mtm = self.realized_pnl + sum(l.pnl(ltp.get(l.token, l.entry_px)) for l in self.legs if l.active)
                if mtm <= DAILY_HARD_STOP:
                    tg(f"🚨 HARD STOP: MTM ₹{mtm:,.0f} <= ₹{DAILY_HARD_STOP:,.0f}")
                    self.close_all(ltp, "HARD_STOP")
                    self.halted = True
                    break
            time.sleep(POLL_SECS)
        if any(l.active for l in self.legs):
            ltp = self.broker.ltp(EXCH, [l.token for l in self.legs if l.active])
            self.close_all(ltp, "TIME_EXIT")
        self.retry_open_exits("TIME_EXIT")
        self.verify_flat()

    def retry_open_exits(self, reason: str):
        """A leg whose exit failed is retried every 10 s until EXIT_RETRY_UNTIL (1 min before AngelOne's square-off), so the day
        is never marked done with a leg the bot gave up on."""
        last = at_ist(self.today, *EXIT_RETRY_UNTIL)
        while any(l.active for l in self.legs) and now_ist() < last:
            time.sleep(10)
            ltp = self.broker.ltp(EXCH, [l.token for l in self.legs if l.active])
            self.close_all(ltp, reason + "_RETRY")
        if any(l.active for l in self.legs):
            tg(f"🚨 Still open after retrying until {last:%H:%M}: "
               + ", ".join(l.symbol for l in self.legs if l.active) + ". CHECK ANGELONE MANUALLY.")

    # ---------------- orders
    def execute_order(self, symbol: str, token: str, side: str, qty: int, ref_px: float) -> Optional[Tuple[float, int]]:
        """(average fill, filled qty) or None if nothing filled. Paper: LTP -/+ slippage."""
        if PAPER_MODE:
            if ref_px <= 0:
                ref_px = self.broker.ltp(EXCH, [token]).get(str(token), 0.0)
            if ref_px <= 0:
                return None
            px = ref_px + PAPER_SLIPPAGE_PTS if side == "BUY" else max(0.05, ref_px - PAPER_SLIPPAGE_PTS)
            return round(px, 2), qty
        avg, filled, problem = self.broker.trade(EXCH, symbol, token, side, qty)
        if filled <= 0:
            tg(f"❌ {symbol} {side} NOT filled ({problem or 'no fill'}).")
            return None
        if filled < qty:
            tg(f"⚠️ {symbol} {side}: only {filled}/{qty} filled ({problem}).")
        return avg or ref_px, filled

    def place_exchange_sl(self, leg: Leg) -> None:
        if PAPER_MODE or not USE_EXCHANGE_SL:
            return
        trig = ab.tick(leg.sl_px)
        lim = ab.tick(trig * (1 + SL_LIMIT_BUFFER_PCT))
        oid = self.broker.place_sl(EXCH, leg.symbol, leg.token, leg.qty, trig, lim)
        if oid:
            leg.sl_order_id, leg.sl_limit_px = oid, lim
            self.save_state()
        else:
            tg(f"⚠️ Backup exchange stop not accepted for {leg.symbol}. The software stop still works.")

    def close_leg(self, leg: Leg, ref_px: float, reason: str) -> bool:
        """Close THIS bot's quantity of the leg (never the whole symbol)."""
        if not leg.active:
            return True
        qty, done_qty, done_val = leg.qty, 0, 0.0
        if leg.sl_order_id and not PAPER_MODE:
            info = self.broker.cancel_confirm(leg.sl_order_id, "STOPLOSS")
            if info is None:
                tg(f"🚨 Could not cancel the stop order of {leg.symbol}; not sending a second order. "
                   f"CHECK ANGELONE AND CLOSE MANUALLY IF NEEDED.")
                return False
            f = self.broker.filled_of(info) or (qty if self.broker.status_of(info) == "complete" else 0)
            if f:
                done_qty, done_val = f, f * (self.broker.avg_of(info) or leg.sl_px)
            leg.sl_order_id = ""
            self.save_state()
            if done_qty >= qty:
                self._book_exit(leg, done_val / done_qty, "SL_HIT_EXCHANGE")
                return True
        if self._squared_off_by_angelone(leg):
            px = self.broker.ltp(EXCH, [leg.token]).get(str(leg.token)) or ref_px or leg.entry_px
            tg(f"⚠️ {leg.symbol}: AngelOne's {ab.INTRADAY_SQUAREOFF[0]}:{ab.INTRADAY_SQUAREOFF[1]:02d} square-off already closed this bot's quantity; "
               f"no order sent, booked at LTP ₹{px:.2f} (check AngelOne's fill).")
            self._book_exit(leg, round((done_val + px * (qty - done_qty)) / qty, 2), "SQUARED_OFF_BY_ANGELONE")
            return True
        side = "BUY" if leg.side == "SELL" else "SELL"
        fill = self.execute_order(leg.symbol, leg.token, side, qty - done_qty, ref_px)
        if fill:
            done_val += fill[0] * fill[1]
            done_qty += fill[1]
        if done_qty < qty:
            tg(f"🚨 FAILED TO CLOSE {leg.symbol} fully ({done_qty}/{qty}, {reason}). Close the rest manually in AngelOne now!")
            if done_qty:
                leg.qty -= done_qty          # keep the open remainder tracked; book what closed
                self.realized_pnl += Leg(**{**asdict(leg), "qty": done_qty}).pnl(done_val / done_qty)
                self.save_state()
            return False
        self._book_exit(leg, round(done_val / done_qty, 2), reason)
        return True

    def _squared_off_by_angelone(self, leg: Leg) -> bool:
        """Live, from ab.LAST_EXIT_TRY only (1 min before AngelOne's intraday square-off, 15:24 by default): True if AngelOne's net position,
        after the other bots' holdings, shows this bot's share of the leg already closed, so a buy-back would
        open a new position. Before that it is never assumed (other bots' state files can lag a moment)."""
        if PAPER_MODE or now_ist() < at_ist(self.today, *ab.LAST_EXIT_TRY):
            return False
        net = self.broker.positions(EXCH)
        if net is None:
            return False
        others = ab.others_expected(self.today, EXCH, ME, STATE_DIR)
        return net.get(str(leg.token), 0) - others.get(str(leg.token), 0) == 0

    def sync_hand_close(self) -> bool:
        """Live: legs the user closed by hand in the AngelOne app (hand_close.py, 10 Dec 2026). Each one is booked
        at the user's fill from AngelOne's trade book (reason CLOSED_BY_HAND) after its own resting stop is cancelled
        (if that stop had filled, it is booked as the stop). Nothing is ever bought or sold here. Returns True when
        a leg was booked and no short leg is left open."""
        if PAPER_MODE:
            return False
        legs = [{"key": str(i), "token": l.token, "symbol": l.symbol, "exch": EXCH, "side": l.side, "qty": l.qty,
                 "product": "INTRADAY", "opened_at": l.opened_at, "own_oids": [l.sl_order_id]}
                for i, l in enumerate(self.legs) if l.active]
        try:
            found = hand_close.check(ME, legs, hand_close.fetch_from(self.broker), say=tg)
        except Exception as e:
            log(f"hand close check failed: {e}")
            return False
        booked = False
        for f in found:
            leg = self.legs[int(f["key"])]
            if f["action"] != "closed" or not leg.active:
                continue
            if leg.sl_order_id:
                info = self.broker.cancel_confirm(leg.sl_order_id, "STOPLOSS")
                if info is None:
                    tg(f"⚠️ {leg.symbol} looks closed by hand, but its stop order could not be cancelled yet; "
                       "trying again in a minute.")
                    continue
                filled = self.broker.filled_of(info) or (leg.qty if self.broker.status_of(info) == "complete" else 0)
                leg.sl_order_id = ""
                self.save_state()
                if filled >= leg.qty:
                    self._book_exit(leg, self.broker.avg_of(info) or leg.sl_px, "SL_HIT_EXCHANGE")
                    booked = True
                    continue
            px = f["px"] or self.broker.ltp(EXCH, [leg.token]).get(str(leg.token)) or leg.entry_px
            f["px"] = round(px, 2)
            hand_close.note_event(ME, leg.symbol, leg.qty, f["px"], f["src"])
            tg(hand_close.text(f))
            self._book_exit(leg, f["px"], "CLOSED_BY_HAND")
            booked = True
        return booked and not any(l.active and l.side == "SELL" for l in self.legs)

    def _book_exit(self, leg: Leg, px: float, reason: str):
        leg.exit_px, leg.active, leg.exit_reason = px, False, reason
        pnl = leg.pnl(px)
        self.realized_pnl += pnl
        self.save_state()
        tg(f"🔴 CLOSED {leg.symbol} @ ₹{px:.2f} | {reason} | P&L ₹{pnl:,.0f} | Day ₹{self.realized_pnl:,.0f}")

    # ---------------- shared-account checks
    def reconcile_positions(self):
        """After a restart: AngelOne's net per strike, minus what the other bots hold, must equal ours."""
        if PAPER_MODE or not any(l.active for l in self.legs):
            return
        net = self.broker.positions(EXCH)
        if net is None:
            tg("⚠️ Could not read AngelOne positions for the restart check.")
            return
        others = ab.others_expected(self.today, EXCH, ME, STATE_DIR)
        mine: Dict[str, int] = {}
        for l in self.legs:
            if l.active:
                mine[l.token] = mine.get(l.token, 0) + (-l.qty if l.side == "SELL" else l.qty)
        for tok, own in mine.items():
            legs = [l for l in self.legs if l.active and l.token == tok]
            have = net.get(tok, 0) - others.get(tok, 0)
            if have == own:
                continue
            if have == 0:
                for leg in legs:
                    if leg.sl_order_id:
                        o = self.broker.order_info(leg.sl_order_id, fresh=True)
                        if self.broker.status_of(o) == "complete":
                            leg.sl_order_id = ""
                            self._book_exit(leg, self.broker.avg_of(o) or leg.sl_px, "SL_HIT_EXCHANGE (while offline)")
                            continue
                    px = self.broker.ltp(EXCH, [leg.token]).get(leg.token, leg.entry_px)
                    tg(f"⚠️ {leg.symbol} is flat at AngelOne (after the other bots' {others.get(tok, 0)}); "
                       f"marking closed at LTP ₹{px:.2f} (check fills).")
                    self._book_exit(leg, px, "FLAT_AT_BROKER")
            else:
                tg(f"⚠️ {legs[0].symbol}: AngelOne net {net.get(tok, 0)}, other bots {others.get(tok, 0)}, "
                   f"so this bot has {have} but expected {own}. Please check manually.")

    def verify_flat(self):
        """Live, after the exit: this bot's share of every strike it traded must be zero."""
        if PAPER_MODE or not self.legs:
            return
        time.sleep(2)
        net = self.broker.positions(EXCH)
        if net is None:
            tg("⚠️ Could not read AngelOne positions after the exit. Check them in the app.")
            return
        others = ab.others_expected(self.today, EXCH, ME, STATE_DIR)
        mine = {}
        for l in self.legs:
            if l.active:
                mine[l.token] = mine.get(l.token, 0) + (-l.qty if l.side == "SELL" else l.qty)
        bad = [f"{l.symbol} (AngelOne {net.get(l.token, 0)}, other bots {others.get(l.token, 0)})"
               for l in {x.token: x for x in self.legs}.values()
               if net.get(l.token, 0) - others.get(l.token, 0) != mine.get(l.token, 0)]
        if bad:
            tg(f"🚨 After the exit this bot's share is not flat: {', '.join(bad)}. CHECK ANGELONE MANUALLY.")
        else:
            log("✅ Verified: this bot's share of every strike is flat at AngelOne.")

    # ---------------- sheet
    TRADES_HEADER = ["Date", "Index", "Session", "Leg", "Side", "Symbol", "Qty", "Entry", "Exit",
                     "Reason", "Leg_PnL", "Paper"]
    # Column names "Range 09:15-09:59" / "Straddle 10:00" (and state key straddle_1000) kept on purpose for the
    # existing AO_v4_Daily rows; from 8 Dec 2026 "Straddle 10:00" holds the 10:20 straddle (the range is still 09:15-09:59).
    HEADER = ["Date", "Gap %", "Range 09:15-09:59", "Days to expiry", "VIX", "VIX prev", "Fut vs VWAP %",
              "Straddle 09:20", "Straddle 10:00", "ADX 5m", "Score", "Decision", "Strike", "Combined entry",
              "Stop level", "Entry time", "Exit time", "Exit reason", "Day P&L (before charges)", "Lots", "Paper",
              "Margin needed", "Funds free", "Margin without hedges", "Hedge CE", "Hedge PE", "Hedge cost"]

    @staticmethod
    def _tab(sh, title, header):
        try:
            return sh.worksheet(title)
        except Exception:
            ws = sh.add_worksheet(title=title, rows="2000", cols=str(len(header)))
            ws.append_row(header)
            return ws

    @staticmethod
    def _append_by_header(ws, header, row):
        """Append `row` (in `header` order) under the tab's own header: columns are matched by name, and any of
        ours the tab does not have yet are added at the end (the tab has an extra 'Source' column)."""
        have = ws.row_values(1)
        if not have:
            ws.append_row(list(header))
            have = list(header)
        missing = [h for h in header if h not in have]
        if missing:
            ab.add_header_cells(ws, len(have) + 1, missing)
            have.extend(missing)
        vals = dict(zip(header, row))
        ws.append_row([vals.get(h, "") for h in have], value_input_option="USER_ENTERED")

    def _sheet_rows(self):
        I = self.info
        trades = [[str(self.today), INDEX, l.session, l.opt_type + (" hedge" if l.is_hedge else ""), l.side, l.symbol,
                   l.qty, l.entry_px, "" if l.active else l.exit_px, l.exit_reason or ("OPEN" if l.active else ""),
                   round(l.pnl(l.exit_px), 2) if not l.active else "", PAPER_MODE] for l in self.legs]
        row = [str(self.today), I.get("gap_pct"), I.get("orb_pts"), I.get("dte"), I.get("vix"), I.get("vix_prev"),
               I.get("fut_vwap_pct"), I.get("straddle_920"), I.get("straddle_1000"), I.get("adx"), I.get("score"),
               I.get("decision", ""), I.get("strike"), I.get("combined_entry"), I.get("stop_level"),
               I.get("entry_time"), I.get("exit_time"),
               ", ".join(sorted({l.exit_reason for l in self.legs if l.exit_reason})),
               round(self.realized_pnl, 2) if self.legs else 0, NUM_LOTS, PAPER_MODE,
               I.get("margin_needed"), I.get("funds_free"), I.get("margin_no_hedge"), I.get("hedge_ce"),
               I.get("hedge_pe"), I.get("hedge_cost")]
        return trades, ["" if v is None else v for v in row]

    def sync_sheet(self, force: bool = False) -> bool:
        """Write today's rows as they happen (17 Dec 2026): the AO_v4_Daily row and one AO_v4_Trades row per leg at
        entry (legs marked OPEN), updated in place at every exit and at day end. Before, both were written only at
        day end, so a live trade showed in the sheet and on the dashboard only at EOD. Rows are found by Date
        (Daily) and Date + Session + Leg + Side + Symbol (Trades); only changed rows cause a write. A refused write
        (Google busy) is tried again after 60 s; it never waits. True when the sheet has the latest rows."""
        if not gspread or not GSHEET_ID_V2 or not os.path.exists(SERVICE_ACCOUNT_FILE):
            return True
        trades, row = self._sheet_rows()
        sig = json.dumps([trades, row], default=str)
        if sig == getattr(self, "_sheet_sig", None):
            return True
        if not force and time.time() < getattr(self, "_sheet_retry_at", 0.0):
            return False
        try:
            sh = gspread.service_account(filename=SERVICE_ACCOUNT_FILE).open_by_key(GSHEET_ID_V2)
            if trades:
                sheet_sync.upsert_keyed(self._tab(sh, TRADES_TAB, self.TRADES_HEADER), self.TRADES_HEADER,
                                        ["Date", "Session", "Leg", "Side", "Symbol"], trades)
            sheet_sync.upsert_keyed(self._tab(sh, SHEET_TAB, self.HEADER), self.HEADER, ["Date"], [row])
            self._sheet_sig = sig
            return True
        except Exception as e:
            self._sheet_retry_at = time.time() + 60
            print(f"⚠️ Sheet logging failed (tried again in 60s): {e}")
            return False

    def log_sheet(self):
        """Day-end write (also on skip days). A busy sheet gets up to 3 tries over a minute: the positions are
        closed by now, so a short wait harms nothing."""
        if self.logged or not gspread or not GSHEET_ID_V2 or not os.path.exists(SERVICE_ACCOUNT_FILE):
            pass
        else:
            for wait in (20, 40, 0):
                if self.sync_sheet(force=True):
                    self.logged = True
                    self.save_state()
                    break
                if wait:
                    time.sleep(wait)
            else:
                tg("⚠️ NIFTY v4: Google Sheet busy, today's AO_v4 rows not written. They are written on the next run "
                   "(the Live P&L row has its own resend).")
        if not PAPER_MODE and self.legs and not getattr(self, "ledger_logged", False):
            closed = [l for l in self.legs if not l.active]
            ch = sum(live_ledger.option_charges(l.side, l.qty, l.entry_px, l.exit_px, EXCH) for l in self.legs)
            live_ledger.record("Lemonn v4 straddle", f"{INDEX} straddle {self.info.get('strike') or ''}".strip()
                               + (" + hedges" if any(l.is_hedge for l in self.legs) else ""),
                               max((l.qty for l in self.legs), default=0),
                               sum(l.pnl(l.exit_px) for l in closed), ch,
                               ", ".join(sorted({l.exit_reason for l in self.legs if l.exit_reason})),
                               ref=f"ao_v4-{self.today}")
            self.ledger_logged = True

    def finish(self, note: str = ""):
        self.phase = "done"
        self.save_state()
        self.log_sheet()
        tg(f"🏁 NIFTY v4 day complete{(' - ' + note) if note else ''} | P&L (before charges): ₹{self.realized_pnl:,.0f}")

    # ---------------- main flow
    def run(self):
        if self.today.weekday() >= 5:
            return print("Weekend - nothing to trade.")
        self.load_state()
        if self.phase == "done":
            if not self.logged:
                self.log_sheet()           # the day-end write had failed (Google busy): try again now
            return print("Today's NIFTY v4 session is already complete.")
        if is_holiday(self.today):
            self.phase, self.info["decision"] = "done", "SKIP: NSE holiday"
            self.save_state()
            return tg("📅 NSE holiday. NIFTY v4 sleeping.")
        event = key_event_today(self.today)
        if event:
            self.phase, self.info["decision"] = "done", f"SKIP: event day ({event})"
            self.save_state()
            self.log_sheet()               # the day's row (was missing on event days, e.g. 10 Dec 2026)
            return tg(f"📅 NIFTY v4: no trade today. Key market event: {event}.")
        self.broker.login()
        self.load_master()
        tg(f"🚀 LEMONN NIFTY v4 on AngelOne | {NUM_LOTS} lots x {self.lot_size} | expiry {self.expiry} "
           f"({trading_days_to_expiry(self.today, self.expiry)} trading days) | {'PAPER' if PAPER_MODE else 'LIVE'}")
        self.reconcile_positions()

        if self.phase == "init":
            wait_until(at_ist(self.today, 9, 15))
            if not self.check_gap():
                self.info["decision"] = "SKIP: gap"
                return self.finish(f"gap {self.info.get('gap_pct')}% > {MAX_GAP_PCT}%, no trade")
            dte = trading_days_to_expiry(self.today, self.expiry)
            if dte > MAX_DTE:
                self.info.update(dte=dte, decision="SKIP: dte")
                return self.finish(f"{dte} trading days to expiry (> {MAX_DTE}), no trade")
            if now_ist() <= at_ist(self.today, *REF_LAST) and not self.info.get("straddle_920"):
                wait_until(at_ist(self.today, *REF_TIME))
                self.capture_ref_straddle()
            wait_until(at_ist(self.today, *ENTRY))
            if now_ist() > at_ist(self.today, *ENTRY_LAST):
                self.info["decision"] = f"SKIP: started after {ENTRY_LAST_HHMM}"
                return self.finish(f"started after the {ENTRY_HHMM}-{ENTRY_LAST_HHMM} window")
            if not self.evaluate():
                return self.finish("filters not met")
            if not self.deploy():
                if not str(self.info.get("decision", "")).startswith("SKIP"):
                    self.info["decision"] = "SKIP: entry failed"
                return self.finish("entry failed")
            self.phase = "open"
            self.save_state()
            self.sync_sheet(force=True)    # entry rows now, not at day end

        if self.phase == "open":
            self.monitor()
            if any(not l.active for l in self.legs):
                self.info["exit_time"] = f"{now_ist():%H:%M}"
            self.finish()


def check():
    """Read-only: every feed the v4 filters need, from AngelOne. No orders."""
    bot = LemonnV4AngelBot()
    bot.broker.login()
    bot.load_master()
    d = bot.today
    print(f"Expiry {bot.expiry}, lot {bot.lot_size}, future {bot.fut}, VIX token {bot.vix_token}")
    print("NIFTY spot:", bot.get_spot())
    print("NIFTY OHLC:", bot.spot_ohlc())
    print("India VIX:", bot.broker.full("NSE", bot.vix_token))
    if bot.fut:
        q = bot.broker.full(EXCH, bot.fut["token"])
        print("Future ltp / VWAP:", q.get("ltp"), q.get("avg"))
    b1 = bot.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_MINUTE", at_ist(d, 9, 15), now_ist())
    b5 = bot.broker.candles(SPOT_EXCH, SPOT_TOKEN, "FIVE_MINUTE", at_ist(d - datetime.timedelta(days=7), 9, 15), now_ist())
    print(f"1-min candles today: {len(b1)}; 5-min candles 7 days: {len(b5)}; ADX now:",
          adx([b["h"] for b in b5], [b["l"] for b in b5], [b["c"] for b in b5]))
    spot = bot.get_spot()
    if spot:
        k = int(round(spot / STRIKE_STEP) * STRIKE_STEP)
        print(f"ATM {k} straddle:", bot.straddle_px(k))
        ce, pe = bot.find_contract(k, "CE"), bot.find_contract(k, "PE")
        if ce and pe:
            q = NUM_LOTS * bot.lot_size
            print("Margin for the straddle (no hedges):", bot.broker.margin([(EXCH, ce["token"], q, "SELL"),
                                                                             (EXCH, pe["token"], q, "SELL")]))
            hc, hcp, hcn = bot.pick_hedge("CE", k, set())
            hp, hpp, hpn = bot.pick_hedge("PE", k, set())
            print("Hedges:", hc and hc["symbol"], hcn, "|", hp and hp["symbol"], hpn)
            if hc and hp:
                print("Margin with hedges:", bot.broker.margin([(EXCH, hc["token"], q, "BUY"), (EXCH, hp["token"], q, "BUY"),
                                                                (EXCH, ce["token"], q, "SELL"), (EXCH, pe["token"], q, "SELL")]))
    print("Funds free:", bot.broker.funds())
    print("Mode:", "PAPER" if PAPER_MODE else "LIVE")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        sys.exit(check())
    bot = None
    try:
        bot = LemonnV4AngelBot()
        bot.run()
    except Exception as e:
        open_legs = [l.symbol for l in (bot.legs if bot else []) if l.active]
        tg(f"🚨 NIFTY v4 (AngelOne) BOT CRASH 🚨\n{e}\nOpen legs: {open_legs or 'none'}. "
           f"Backup exchange stops (if live) stay in place; the watchdog restarts the bot within 10 min.")
        sys.exit(1)
