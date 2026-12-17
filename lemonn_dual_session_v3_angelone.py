#!/usr/bin/env python3
"""
lemonn_dual_session_v3_angelone.py  (v1.0)
NIFTY + SENSEX dual-session options selling bot on AngelOne SmartAPI.

The AngelOne copy of dhan_improved_with_filters.py (Lemonn dual-session v3 on Dhan, deleted 8 Dec
2026; git history has it). Same rules (Tradetron "Lemonn Dual Session NIFTY+SENSEX Final", template 999489342):

  * Mon / Tue / Fri -> NIFTY  (NFO, strike step 50,  ORB limit 140 pts)
    Wed / Thu       -> SENSEX (BFO, strike step 100, ORB limit 450 pts)
    Nearest weekly expiry, AO_V3_NUM_LOTS lots (default 5), intraday ... except on expiry days (below).
  * EXPIRY DAYS -> NEXT EXPIRY (9 Dec 2026, user; replaces the 8 Dec skip): on the traded index's own weekly expiry
    day (NIFTY Tuesday, SENSEX Thursday, or the day a holiday moved it to; the real date from the scrip master) both
    sessions trade the NEXT expiry instead (strikes, hedges, everything). Same rules otherwise. Telegram says so.
    AO_V3_EXPIRY_DAY = next (default) | skip (no session that day, the 8 Dec rule) | same (trade the expiring
    contracts, the old rule). Backtest Sep 2025-Oct 2026, 5 lots, net: same -Rs3k (expiry days -Rs85k);
    next +Rs109k (expiry days +Rs27k), drawdown -Rs73k; skip +Rs82k, drawdown -Rs51k. The next-expiry edge
    is fill-sensitive: next-week premiums are ~6x bigger, so slippage costs more (SENSEX next-week chain is thinner).
  * Day skipped if the index opens more than 0.50% away from the previous close.
  * MORNING 09:50-10:00: only if the 09:15-09:50 range is within the ORB limit +ORB_TOL_PCT % (default 5%, 17 Dec 2026).
    Premium-matched OTM1-OTM4 short strangle (default OTM2).
    50% stop per leg; once one leg is stopped, the survivor's stop moves to entry + 10%.
    Time exit 14:15 (NIFTY) / 13:30 (SENSEX).
  * AFTERNOON 14:16-14:30 (NIFTY) / 13:35-13:45 (SENSEX): skipped if both morning legs were stopped
    or the morning realised P&L is <= -12,000. Synthetic-future ATM short straddle, same stops.
    Time exit 15:10 (7 Dec 2026; failed exits retried until 1 min before AngelOne's square-off, ab.LAST_EXIT_TRY).
    DAY-GREEN GATE (9 Dec 2026, user): the afternoon is also skipped when the 4 intraday bots (Adaptive, v3, v4,
    Sunshine & Sunset, same LIVE/PAPER mode) are together at Rs 0 or better at the afternoon entry time (pm_gate.py;
    PM_GATE=0 off, PM_GATE_MIN_PNL threshold). Backtest 2022-Oct 2026, 3 lots: +Rs1.38L, DD -90k -> -74k.
  * HEDGED (8 Dec 2026, user; same rule as Lemonn v4 / Adaptive Strangle, PR #36): in EACH session, first BUY one
    OTM CE beyond the short CE and one OTM PE beyond the short PE (the strike nearest the short strike whose
    premium is Rs 5 or less, AO_V3_HEDGE_MAX_PREMIUM), CONFIRM both are filled in full and (live) shown in
    AngelOne's positions as this bot's own, and only then sell. If a hedge is not filled / confirmed, whatever
    hedge was bought is sold back and that session is not traded. When a short leg is closed by its stop, the
    hedge on the same side (CE hedge for the CE short, PE hedge for the PE short) is sold at once (8 Dec 2026,
    user: it protects nothing any more); the other side's short and hedge stay on. Every exit closes the short
    legs first, then the hedges. Only this bot's own quantity is sold.
    AO_V3_HEDGE=0 turns hedging off (the old naked legs).

AngelOne specifics (connection and orders as in the live adaptive_strangle_v2.py, via angelone_broker.py):
  * SmartConnect + TOTP login, never a logout (other bots share the account).
  * Entries and exits are marketable LIMITs re-priced after a confirmed cancel, sized from THIS bot's
    own quantity (another bot may hold the same strike).
  * Exchange stops: STOPLOSS_LIMIT BUY per short leg (variety STOPLOSS); the survivor's stop is
    modified to cost + 10%. A stop the price gaps through is cancelled (confirmed) and the rest is
    bought with a marketable limit (NSE has no SL-market for options).
  * Margin check before each session against the funds free right now (shared account).
  * Restart: AngelOne's net per strike minus the other bots' holdings is compared with this bot's legs.

Paper / live: paper unless AO_V3_PAPER_MODE is exactly 0 ("Bot settings (paper/live, lots)" workflow).
Paper fills: LTP -/+ 0.25 points, as in the Dhan copy.

Output: state/lemonn_ao_v3_<yyyymmdd>.json (read by daily_summary.py), Google Sheet GSHEET_ID_V2 tab
"AO_Dual_v3" (one row per leg, hedge legs too, as soon as it closes; written by column name, with Margin ₹ and
the session's margin without hedges / hedge symbols / hedge cost), Telegram.

Usage:  python3 lemonn_dual_session_v3_angelone.py          run today (cron 09:12 + watchdog)
        python3 lemonn_dual_session_v3_angelone.py check    read-only check of today's index feeds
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
import live_ledger   # LIVE trades also go to the 'Live P&L' tab (paper never does)
from hedge_pick import choose_hedge

try:
    import gspread
except Exception:
    gspread = None

IST = ZoneInfo("Asia/Kolkata")
def now_ist(): return datetime.datetime.now(IST)
def at_ist(date, hour, minute): return datetime.datetime.combine(date, datetime.time(hour, minute), tzinfo=IST)

HERE = os.path.dirname(os.path.abspath(__file__))
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GSHEET_ID_V2 = os.environ.get("GSHEET_ID_V2")
SERVICE_ACCOUNT_FILE = os.environ.get("SERVICE_ACCOUNT_FILE", os.path.join(HERE, "service_account.json"))
SHEET_TAB = os.environ.get("AO_V3_SHEET_TAB", "AO_Dual_v3")
LEG_HEADER = ["Date", "Index", "Session", "Leg", "Side", "Symbol", "Qty", "Entry", "Exit", "Reason", "Leg_PnL", "Paper",
              "Source", "Margin ₹", "Margin without hedges ₹", "Hedge CE", "Hedge PE", "Hedge cost"]
STATE_DIR = os.environ.get("LEMONN_STATE_DIR", os.path.join(HERE, "state"))
ME = "lemonn_ao_v3"

PAPER_MODE = os.environ.get("AO_V3_PAPER_MODE", "1").strip() != "0"
NUM_LOTS = int(os.environ.get("AO_V3_NUM_LOTS", "5"))
PAPER_SLIPPAGE_PTS = 0.25

# --- Strategy rules (same as the Dhan v3 bot) ---
MAX_GAP_PCT = 0.50
SL_MULT = 1.50
SL_COST_BUFFER = 1.10
MORNING_MAX_LOSS_CB = -12000.0

PROFILES = {
    "NIFTY": dict(exch="NFO", step=50, orb=140.0, m_exit=(14, 15), a_entry=(14, 16), a_last=(14, 30),
                  calendar="NSE"),
    "SENSEX": dict(exch="BFO", step=100, orb=450.0, m_exit=(13, 30), a_entry=(13, 35), a_last=(13, 45),
                   calendar="BSE"),
}
_WD = now_ist().weekday()
INDEX = "SENSEX" if _WD in (2, 3) else "NIFTY"
if os.environ.get("LEMONN_FORCE_INDEX", "").upper() in PROFILES:      # testing only
    INDEX = os.environ["LEMONN_FORCE_INDEX"].upper()
P = PROFILES[INDEX]
EXCH = P["exch"]
SPOT_EXCH, SPOT_TOKEN = ab.SPOT[INDEX]
STRIKE_STEP = P["step"]
MAX_ORB_PTS = P["orb"]
# 17 Dec 2026 (user): a range up to ORB_TOL_PCT % over the limit still enters (Bot settings workflow, default 5).
ORB_TOL_PCT = float(os.environ.get("ORB_TOL_PCT", "5") or 5)
MAX_ORB_ALLOWED = round(MAX_ORB_PTS * (1 + ORB_TOL_PCT / 100.0), 2)
M_ENTRY, M_ENTRY_LAST, M_EXIT = (9, 50), (10, 0), P["m_exit"]
A_ENTRY, A_ENTRY_LAST, A_EXIT = P["a_entry"], P["a_last"], (15, 10)  # 7 Dec 2026 (user)

# --- Hedges (8 Dec 2026, user): bought and confirmed BEFORE each session's legs are sold ---
# --- Expiry days (9 Dec 2026, user): on the traded index's own weekly expiry day (NIFTY Tue, SENSEX Thu, or the day the
# exchange moved it to for a holiday: the real expiry date from the scrip master) trade the NEXT expiry.
# "skip" = no session that day (8 Dec rule), "same" = trade the expiring contracts (the old rule) ---
EXPIRY_DAY_MODE = os.environ.get("AO_V3_EXPIRY_DAY", "next").strip().lower()
if EXPIRY_DAY_MODE not in ("next", "skip", "same"):
    EXPIRY_DAY_MODE = "next"
HEDGE_ENABLED = os.environ.get("AO_V3_HEDGE", "1").strip() != "0"
HEDGE_MAX_PREMIUM = float(os.environ.get("AO_V3_HEDGE_MAX_PREMIUM", "5"))
HEDGE_SCAN_STRIKES = int(os.environ.get("AO_V3_HEDGE_SCAN_STRIKES", "40"))
DAILY_HARD_STOP = float(os.environ.get("DAILY_HARD_STOP", "-45000"))
SL_LIMIT_BUFFER_PCT = float(os.environ.get("SL_LIMIT_BUFFER_PCT", "0.05"))
USE_EXCHANGE_SL = os.environ.get("USE_EXCHANGE_SL", "1").strip().lower() in ("1", "true", "yes")
MARGIN_HEADROOM = float(os.environ.get("AO_MARGIN_HEADROOM", "1.10"))
POLL_SECS = float(os.environ.get("AO_POLL_SECS", "3.0"))
SL_CHECK_SECS = float(os.environ.get("AO_SL_CHECK_SECS", "4.0"))
HEDGE_RETRY_SECS = 30.0      # a hedge sale (its short was stopped) that failed is tried again after this
FEED_ALERT_SECS = int(os.environ.get("AO_FEED_ALERT_SECS", "60"))       # Telegram if no prices this long
HOLIDAY_FILE = os.path.join(HERE, "etf_dukan", "nse_holidays.txt")

BOT_TAG = f"🔷 ANGEL v3 · Dual-Session ({INDEX})"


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
        return mcal.get_calendar(P["calendar"]).schedule(start_date=str(day), end_date=str(day)).empty
    except Exception:
        return False


@dataclass
class Leg:
    session: str
    opt_type: str
    strike: int
    symbol: str
    token: str
    side: str            # "SELL" = short premium leg, "BUY" = protection wing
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
    sheet_logged: bool = False

    def pnl(self, px: float) -> float:
        return (self.entry_px - px) * self.qty if self.side == "SELL" else (px - self.entry_px) * self.qty


class LemonnDualAngelBot:
    def __init__(self, broker=None):
        self.broker = broker or ab.AngelBroker(log=log, alert=tg)
        self.options: List[dict] = []
        self.expiry = None
        self.expiry_day = False      # today is the traded index's own expiry day
        self.lot_size = 0
        self.today = now_ist().date()
        self.legs: List[Leg] = []
        self.realized_pnl = 0.0
        self.phase = "init"     # init -> morning_open -> morning_done -> afternoon_open -> done
        self.halted = False
        self.info: Dict = {}
        self._ws = None
        self._sheet_retry_at = 0.0
        self._hedge_retry_at: Dict[str, float] = {}
        self.state_path = os.path.join(STATE_DIR, f"{ME}_{self.today:%Y%m%d}.json")

    # ---------------- state
    def save_state(self):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump({"date": str(self.today), "broker": "AngelOne", "index": INDEX, "exch": EXCH,
                           "paper": PAPER_MODE, "lots": NUM_LOTS, "phase": self.phase, "halted": self.halted,
                           "realized_pnl": self.realized_pnl, "legs": [asdict(l) for l in self.legs],
                           "info": self.info}, fh, indent=1)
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
            msg = (f"♻️ Resumed state: phase={self.phase}, active legs={sum(l.active for l in self.legs)}, "
                   f"realised ₹{self.realized_pnl:,.0f}")
            print(msg) if self.phase in ("init", "done") else tg(msg)
            return True
        except Exception as e:
            tg(f"⚠️ Could not read state file ({e}). Starting fresh - CHECK ANGELONE POSITIONS MANUALLY.")
            return False

    # ---------------- master and data
    def load_master(self):
        m = ab.load_index_master(self.today, STATE_DIR, log=log)
        opts = [r for r in m["options"] if r["name"] == INDEX and r["exch"] == EXCH]
        spot = self.get_spot() or float(self.spot_ohlc().get("close") or 0)
        if spot > 0:                       # sanity: strikes within 15% of spot
            opts = [r for r in opts if spot * 0.85 < r["strike"] < spot * 1.15]
        if not opts:
            raise RuntimeError(f"Scrip master has no {INDEX} options on/after {self.today}.")
        expiries = sorted({r["expiry"] for r in opts})
        self.expiry = datetime.date.fromisoformat(expiries[0])
        self.expiry_day = self.expiry == self.today
        if self.expiry_day and EXPIRY_DAY_MODE == "next":
            if len(expiries) < 2:
                raise RuntimeError(f"Expiry day and the scrip master has no next {INDEX} expiry.")
            self.expiry = datetime.date.fromisoformat(expiries[1])      # 9 Dec 2026 (user): next expiry today
        self.info["expiry"] = self.expiry.isoformat()
        if self.expiry_day:
            self.info["expiry_day"] = EXPIRY_DAY_MODE
        self.options = [r for r in opts if r["expiry"] == self.expiry.isoformat()]
        lots = [r["lot"] for r in self.options if r["lot"] > 0]
        self.lot_size = max(set(lots), key=lots.count) if lots else 0
        if self.lot_size <= 0:
            raise RuntimeError(f"Could not read the {INDEX} lot size from the scrip master.")
        log(f"✅ Master loaded. {INDEX} expiry {self.expiry}, lot size {self.lot_size}")

    def find_contract(self, strike: int, opt_type: str) -> Optional[Dict]:
        for r in self.options:
            if r["strike"] == float(strike) and r["opt"] == opt_type:
                return {"symbol": r["symbol"], "token": r["token"], "strike": int(strike)}
        return None

    def get_spot(self) -> float:
        return self.broker.ltp(SPOT_EXCH, [SPOT_TOKEN]).get(SPOT_TOKEN, 0.0)

    def spot_ohlc(self) -> dict:
        q = self.broker.full(SPOT_EXCH, SPOT_TOKEN)
        if q.get("open") and q.get("close"):
            return q
        d = self.today
        bars = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_MINUTE", at_ist(d, 9, 15), now_ist())
        days = self.broker.candles(SPOT_EXCH, SPOT_TOKEN, "ONE_DAY", at_ist(d - datetime.timedelta(days=12), 9, 15),
                                   at_ist(d, 9, 15))
        prev = [b for b in days if b["t"].date() < d]
        if not bars or not prev:
            return {}
        return {"ltp": bars[-1]["c"], "open": bars[0]["o"], "high": max(b["h"] for b in bars),
                "low": min(b["l"] for b in bars), "close": prev[-1]["c"]}

    # ---------------- filters
    def gap_too_big(self) -> bool:
        o = self.spot_ohlc()
        op, pc = float(o.get("open") or 0), float(o.get("close") or 0)
        if op > 0 and pc > 0:
            gap = abs(op - pc) / pc * 100.0
            self.info["gap_pct"] = round(gap, 3)
            if gap > MAX_GAP_PCT:
                tg(f"🛑 Gap filter: {INDEX} opened {gap:.2f}% from previous close (> {MAX_GAP_PCT}%). No trades today.")
                return True
            log(f"✅ Gap filter passed: {gap:.2f}%")
            return False
        tg("⚠️ Gap check could not read OHLC - proceeding (same as the Dhan bot).")
        return False

    def orb_too_wide(self) -> bool:
        """True when the 09:15-09:50 range is wider than the limit + ORB_TOL_PCT % (17 Dec 2026, user)."""
        orb_end = at_ist(self.today, *M_ENTRY)
        o = self.spot_ohlc()
        hi = float(o.get("high") or 0)
        lo = float(o.get("low") or 0) or float("inf")
        lim = f"{MAX_ORB_PTS:.0f} +{ORB_TOL_PCT:g}% = {MAX_ORB_ALLOWED:g}"
        if now_ist() < orb_end:
            log(f"🔍 Watching {INDEX} 09:15-09:50 range (limit {lim} pts)...")
        while now_ist() < orb_end:
            s = self.get_spot()
            if s > 0:
                hi, lo = max(hi, s), min(lo, s)
                if hi - lo > MAX_ORB_ALLOWED:
                    self.info["orb_pts"] = round(hi - lo, 1)
                    tg(f"🛑 ORB filter: range {hi - lo:.1f} pts > {lim}. Skipping morning session.")
                    return True
            time.sleep(10)
        if hi > 0 and lo < float("inf"):
            self.info["orb_pts"] = round(hi - lo, 1)
            if hi - lo > MAX_ORB_ALLOWED:
                tg(f"🛑 ORB filter: range {hi - lo:.1f} pts > {lim}. Skipping morning session.")
                return True
            if hi - lo > MAX_ORB_PTS:
                tg(f"ℹ️ ORB {hi - lo:.1f} pts is over {MAX_ORB_PTS:.0f} but within +{ORB_TOL_PCT:g}% "
                   f"({MAX_ORB_ALLOWED:g}): morning session goes ahead.")
            else:
                log(f"✅ Opening range OK: {hi - lo:.1f} pts")
        return False

    # ---------------- strikes (same logic as the Dhan bot)
    def select_strikes(self, spot: float, session: str) -> Tuple[int, int]:
        atm = int(round(spot / STRIKE_STEP) * STRIKE_STEP)
        if session == "MORNING_OTM2":
            ce_c = {atm + i * STRIKE_STEP: self.find_contract(atm + i * STRIKE_STEP, "CE") for i in range(1, 5)}
            pe_c = {atm - i * STRIKE_STEP: self.find_contract(atm - i * STRIKE_STEP, "PE") for i in range(1, 5)}
            d_ce, d_pe = atm + 2 * STRIKE_STEP, atm - 2 * STRIKE_STEP
            if not ce_c.get(d_ce) or not pe_c.get(d_pe):
                return d_ce, d_pe
            toks = [c["token"] for c in list(ce_c.values()) + list(pe_c.values()) if c]
            ltp = self.broker.ltp(EXCH, toks)
            target = (ltp.get(ce_c[d_ce]["token"], 0) + ltp.get(pe_c[d_pe]["token"], 0)) / 2.0
            if target <= 0:
                return d_ce, d_pe
            best, best_score = (d_ce, d_pe), float("inf")
            for cs, cc in ce_c.items():
                for ps, pc in pe_c.items():
                    if not cc or not pc:
                        continue
                    c_px, p_px = ltp.get(cc["token"], 0.0), ltp.get(pc["token"], 0.0)
                    if c_px > 5.0 and p_px > 5.0:
                        score = abs(c_px - p_px) + 0.5 * abs((c_px + p_px) / 2.0 - target)
                        if score < best_score:
                            best, best_score = (cs, ps), score
            return best
        ce, pe = self.find_contract(atm, "CE"), self.find_contract(atm, "PE")
        if ce and pe:
            ltp = self.broker.ltp(EXCH, [ce["token"], pe["token"]])
            c_px, p_px = ltp.get(ce["token"], 0.0), ltp.get(pe["token"], 0.0)
            if c_px > 0 and p_px > 0:
                k = int(round((spot + c_px - p_px) / STRIKE_STEP) * STRIKE_STEP)
                return k, k
        return atm, atm

    # ---------------- orders
    def execute_order(self, symbol: str, token: str, side: str, qty: int, ref_px: float) -> Optional[Tuple[float, int]]:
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
        else:
            tg(f"⚠️ Exchange SL not accepted for {leg.symbol}. Software stop will be used.")

    def move_exchange_sl(self, leg: Leg):
        if not leg.sl_order_id:
            return
        trig = ab.tick(leg.sl_px)
        lim = ab.tick(trig * (1 + SL_LIMIT_BUFFER_PCT))
        if self.broker.modify_sl(leg.sl_order_id, EXCH, leg.symbol, leg.token, leg.qty, trig, lim):
            leg.sl_limit_px = lim
        else:
            tg(f"⚠️ Could not move exchange SL for {leg.symbol}; software stop at ₹{leg.sl_px:.2f} still active.")

    def close_leg(self, leg: Leg, ref_px: float, reason: str) -> bool:
        """Close THIS bot's quantity of the leg (never the whole symbol). A resting stop is cancelled
        first (confirmed); whatever it filled meanwhile counts."""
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
                self._book_exit(leg, done_val / done_qty, "SL_HIT_EXCHANGE" if reason == "TIME_EXIT" else reason)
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
                leg.qty -= done_qty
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

    def margin_ok(self, session: str, legs: List[Tuple[dict, str]], qty: int) -> bool:
        need = self.broker.margin([(EXCH, c["token"], qty, side) for c, side in legs])
        free = self.broker.funds()
        self.info[f"{session}_margin"] = round(need) if need else None
        self.info[f"{session}_funds_free"] = round(free) if free is not None else None
        self.save_state()
        if PAPER_MODE or need is None or free is None:
            if not PAPER_MODE:
                tg(f"⚠️ {session}: could not read margin ({need}) or funds ({free}); trading without the check.")
            return True
        if free < need * MARGIN_HEADROOM:
            tg(f"🛑 {session} skipped: margin ₹{need:,.0f} (+{(MARGIN_HEADROOM - 1) * 100:.0f}% headroom) "
               f"> free ₹{free:,.0f} (other bots on the account use the rest).")
            return False
        return True

    def deploy_session(self, session: str, ce_strike: int, pe_strike: int) -> bool:
        ce, pe = self.find_contract(ce_strike, "CE"), self.find_contract(pe_strike, "PE")
        if not ce or not pe:
            tg(f"⚠️ {session} skipped: strikes {ce_strike}/{pe_strike} not in the master.")
            return False
        clash: Dict[str, str] = {}
        if not PAPER_MODE and EXCH == "NFO":
            clash = ab.others_symbols(self.today, ME, STATE_DIR)
            if ce["token"] in clash or pe["token"] in clash:
                tg(f"🛑 {session} skipped: {ce['symbol']}/{pe['symbol']} is also held by the Adaptive Strangle, "
                   f"whose exit closes the whole symbol.")
                return False
        qty = NUM_LOTS * self.lot_size
        hedges: Dict[str, Tuple[dict, float, str]] = {}
        if HEDGE_ENABLED:
            busy = set(clash)                    # never hedge with a strike the Adaptive bot holds
            for opt, k in (("CE", ce_strike), ("PE", pe_strike)):
                c, px, note = self.pick_hedge(opt, k, busy)
                if not c:
                    self.info[f"{session}_skip"] = f"no {opt} hedge"
                    self.save_state()
                    tg(f"⚠️ {session}: no {opt} hedge ({note}) - legs NOT sold.")
                    return False
                hedges[opt] = (c, px, note)
        ltp = self.broker.ltp(EXCH, [ce["token"], pe["token"]])
        if ltp.get(ce["token"], 0) <= 0 or ltp.get(pe["token"], 0) <= 0:
            tg(f"⚠️ {session} aborted: no valid option prices.")
            return False
        plan = [(hedges[o][0], "BUY") for o in ("CE", "PE") if o in hedges] + [(ce, "SELL"), (pe, "SELL")]
        if not self.margin_ok(session, plan, qty):
            return False

        opened: List[Leg] = []
        if hedges:
            naked = self.broker.margin([(EXCH, c["token"], qty, "SELL") for c in (ce, pe)])
            self.info[f"{session}_margin_no_hedge"] = round(naked) if naked else None
            # 1) buy both hedges, 2) confirm both, 3) only then sell
            for opt in ("CE", "PE"):
                c, px, note = hedges[opt]
                f = self.execute_order(c["symbol"], c["token"], "BUY", qty, px)
                if f:
                    leg = Leg(session, opt, int(c["strike"]), c["symbol"], c["token"], "BUY", f[1], f[0], is_hedge=True)
                    self.legs.append(leg); opened.append(leg); self.save_state()
                if not f or f[1] < qty:
                    return self.abandon_hedges(session, opened, f"{opt} hedge {c['symbol']} not filled in full "
                                                                f"({f[1] if f else 0}/{qty})")
            ok, why = self.hedges_confirmed(opened, qty)
            if not ok:
                return self.abandon_hedges(session, opened, why)
            hl = {l.opt_type: l for l in opened}
            self.info.update({f"{session}_hedge_ce": hl["CE"].symbol, f"{session}_hedge_pe": hl["PE"].symbol,
                              f"{session}_hedge_cost": round(hl["CE"].entry_px + hl["PE"].entry_px, 2)})
            self.save_state()
            tg(f"🛡️ {session} hedges bought and confirmed x{qty}: {hl['CE'].symbol} @ ₹{hl['CE'].entry_px:.2f} "
               f"({hedges['CE'][2]}) · {hl['PE'].symbol} @ ₹{hl['PE'].entry_px:.2f} ({hedges['PE'][2]})")
            ltp = self.broker.ltp(EXCH, [ce["token"], pe["token"]]) or ltp     # fresh prices for the sells

        for opt, c in (("CE", ce), ("PE", pe)):
            f = self.execute_order(c["symbol"], c["token"], "SELL", qty, ltp.get(c["token"], 0.0))
            if not f:
                tg(f"↩️ {session}: {opt} sell failed - unwinding (short legs first, then the hedges).")
                self.unwind(opened, "UNWIND")
                return False
            leg = Leg(session, opt, c["strike"], c["symbol"], c["token"], "SELL", f[1], f[0],
                      sl_px=round(f[0] * SL_MULT, 1))
            self.legs.append(leg); opened.append(leg); self.save_state()

        for leg in opened:
            if leg.side == "SELL":
                self.place_exchange_sl(leg)
        self.save_state()
        lines = [f"{'BUY ' if l.is_hedge else 'SELL'} {l.symbol} x{l.qty} @ ₹{l.entry_px:.2f}"
                 + (" (hedge)" if l.is_hedge else f" (SL ₹{l.sl_px:.2f}{', exch' if l.sl_order_id else ''})")
                 for l in opened]
        m = self.info.get(f"{session}_margin")
        nh = self.info.get(f"{session}_margin_no_hedge")
        tg(f"🟢 {session} DEPLOYED ({INDEX} {self.expiry})\n" + "\n".join(lines)
           + "\n" + margin_text(m, self.info.get(f"{session}_funds_free"))
           + (f" | without hedges ₹{nh:,.0f}" if nh else ""))
        return True

    # ---------------- hedges
    def pick_hedge(self, opt: str, k: int, busy: set) -> Tuple[Optional[dict], float, str]:
        """OTM strike nearest the short strike k (beyond it) whose premium is <= HEDGE_MAX_PREMIUM."""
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

    def hedges_confirmed(self, hl: List[Leg], qty: int) -> Tuple[bool, str]:
        """Both hedges held in full; live: AngelOne's net position minus the other bots' shows them as ours."""
        if len(hl) != 2 or any(l.qty < qty for l in hl):
            return False, "both hedges are not held in full"
        if PAPER_MODE:
            return True, ""
        net = self.broker.positions(EXCH)
        if net is None:
            return False, "AngelOne positions unreadable, hedges not confirmed"
        others = ab.others_expected(self.today, EXCH, ME, STATE_DIR)
        mine = self._mine()
        for l in hl:
            have = net.get(l.token, 0) - others.get(l.token, 0)
            if have < mine.get(l.token, l.qty):
                return False, f"{l.symbol} not shown in AngelOne positions (this bot's share {have}, need +{l.qty})"
        return True, ""

    def abandon_hedges(self, session: str, opened: List[Leg], why: str) -> bool:
        """A hedge was not filled / confirmed: this session is not traded; sell back whatever hedge was bought."""
        self.info[f"{session}_skip"] = "hedge not confirmed"
        self.save_state()
        tg(f"🛑 {session}: {why}. Legs NOT sold; selling back any hedge bought.")
        self.unwind(opened, "HEDGE_UNWIND")
        return False

    def unwind(self, opened: List[Leg], reason: str):
        """Close the legs just opened (short legs first, then the hedges); a failed close is retried every
        10 s for up to a minute, then left for a manual check (Telegram)."""
        for attempt in range(7):
            rem = [l for l in opened if l.active]
            if not rem:
                break
            if attempt:
                time.sleep(10)
            ltp = self.broker.ltp(EXCH, [l.token for l in rem])
            for l in sorted(rem, key=lambda l: l.side != "SELL"):
                self.close_leg(l, ltp.get(l.token, 0.0), reason)
        if any(l.active for l in opened):
            tg("🚨 Still open after unwinding: " + ", ".join(l.symbol for l in opened if l.active)
               + ". CHECK ANGELONE MANUALLY.")
        self.flush_sheet(force=True)
        self.verify_flat()

    # ---------------- monitor
    def _on_stop(self, leg: Leg, px: float, reason: str):
        was_cost = leg.sl_moved_to_cost
        self._book_exit(leg, px, reason)
        if not was_cost:
            self._tighten_survivor(leg)

    def mtm(self, ltp: Dict[str, float]) -> float:
        return self.realized_pnl + sum(l.pnl(ltp.get(l.token, l.entry_px)) for l in self.legs if l.active)

    def close_all(self, ltp: Dict[str, float], reason: str):
        for l in [l for l in self.legs if l.active and l.side == "SELL"] + \
                 [l for l in self.legs if l.active and l.side == "BUY"]:
            self.close_leg(l, ltp.get(l.token, 0.0), reason)

    def close_orphan_hedges(self, ltp: Dict[str, float]):
        """8 Dec 2026 (user): a hedge whose own short leg (same session, same CE/PE side) is closed is sold at
        once instead of waiting for the other short or the time exit. Only this bot's quantity (close_leg); a
        failed sale is retried every HEDGE_RETRY_SECS. Also catches a short closed while the bot was down."""
        for h in [l for l in self.legs if l.active and l.is_hedge]:
            mates = [l for l in self.legs if not l.is_hedge and l.session == h.session and l.opt_type == h.opt_type]
            if not mates or any(l.active for l in mates):
                continue                       # its short is still on (or was never sold): keep the hedge
            if time.time() < self._hedge_retry_at.get(h.symbol, 0.0):
                continue
            px = ltp.get(str(h.token), 0.0) or self.broker.ltp(EXCH, [h.token]).get(str(h.token), 0.0)
            if self.close_leg(h, px, f"{h.opt_type}_SHORT_STOPPED"):
                self._hedge_retry_at.pop(h.symbol, None)
                self.flush_sheet()
                tg(f"🛡️ {h.session}: {h.opt_type} short is closed, so its hedge {h.symbol} was sold "
                   f"@ ₹{h.exit_px:.2f}. The {'PE' if h.opt_type == 'CE' else 'CE'} side stays on.")
            else:
                self._hedge_retry_at[h.symbol] = time.time() + HEDGE_RETRY_SECS

    def monitor_until(self, exit_time: datetime.datetime):
        gap_through: Dict[str, int] = {}
        last_sl_check = 0.0
        last_ok, alerted = time.time(), False
        last_hc = time.time()
        while now_ist() < exit_time and not self.halted:
            self.flush_sheet()
            if not PAPER_MODE and hand_close.due(last_hc):
                last_hc = time.time()
                self.sync_hand_close()       # a hedge whose short was closed by hand is sold by close_orphan_hedges
            active = [l for l in self.legs if l.active]
            if not any(l.side == "SELL" for l in active):
                break
            ltp = self.broker.ltp(EXCH, [l.token for l in active])
            if ltp:
                last_ok, alerted = time.time(), False
            elif not alerted and time.time() - last_ok >= FEED_ALERT_SECS:
                tg(f"⚠️ No AngelOne prices for {FEED_ALERT_SECS}s: the stops are not being checked. Still retrying.")
                alerted = True

            if ltp and self.mtm(ltp) <= DAILY_HARD_STOP:
                tg(f"🚨 HARD STOP: day MTM ₹{self.mtm(ltp):,.0f} <= ₹{DAILY_HARD_STOP:,.0f}. Closing everything.")
                self.close_all(ltp, "HARD_STOP")
                self.halted = True
                self.save_state()
                break

            check_sl = (not PAPER_MODE and any(l.sl_order_id for l in active)
                        and time.time() - last_sl_check >= SL_CHECK_SECS)
            if check_sl:
                last_sl_check = time.time()

            for leg in [l for l in active if l.side == "SELL" and l.active]:
                px = ltp.get(str(leg.token), 0.0)
                reason = "COST_SL_HIT" if leg.sl_moved_to_cost else "50%_SL_HIT"
                if leg.sl_order_id:
                    if px > 0 and px > leg.sl_limit_px:
                        # price is through the stop's limit: after 2 checks cancel it and buy the rest
                        gap_through[leg.token] = gap_through.get(leg.token, 0) + 1
                        if gap_through[leg.token] >= 2:
                            tg(f"⚡ {leg.symbol} gapped through SL limit (LTP ₹{px:.2f}); cancelling the stop "
                               f"and buying back with a marketable limit.")
                            was_cost = leg.sl_moved_to_cost
                            if self.close_leg(leg, px, reason) and not was_cost:
                                self._tighten_survivor(leg)
                            gap_through.pop(leg.token, None)
                        continue
                    if not check_sl:
                        continue
                    o = self.broker.order_info(leg.sl_order_id)
                    st = self.broker.status_of(o)
                    if st == "complete":
                        leg.sl_order_id = ""
                        self._on_stop(leg, self.broker.avg_of(o) or leg.sl_px, reason)
                        continue
                    if st in ("rejected", "cancelled", "canceled"):
                        tg(f"⚠️ Exchange SL for {leg.symbol} is {st}; switching to software stop.")
                        leg.sl_order_id = ""
                        self.save_state()
                    else:
                        continue
                if px > 0 and px >= leg.sl_px:
                    fill = self.execute_order(leg.symbol, leg.token, "BUY", leg.qty, px)
                    if fill and fill[1] >= leg.qty:
                        self._on_stop(leg, fill[0], reason)
                    elif fill:
                        leg.qty -= fill[1]
                        self.realized_pnl += (leg.entry_px - fill[0]) * fill[1]
                        self.save_state()
                        tg(f"🚨 Stop on {leg.symbol}: only {fill[1]} bought back, {leg.qty} still open - retrying.")
                    else:
                        tg(f"🚨 Stop on {leg.symbol} could not be executed - retrying next loop.")
            if HEDGE_ENABLED or any(l.is_hedge and l.active for l in self.legs):
                self.close_orphan_hedges(ltp or {})
            time.sleep(POLL_SECS)

        if not self.halted:
            rem = [l for l in self.legs if l.active]
            if rem:
                ltp = self.broker.ltp(EXCH, [l.token for l in rem])
                # time exit (a hedge still open after both shorts stopped, e.g. its sale failed, goes here too)
                self.close_all(ltp, "TIME_EXIT" if now_ist() >= exit_time else "SHORTS_CLOSED")
        # an exit that failed is retried every 10 s for 5 minutes (never past ab.LAST_EXIT_TRY, 1 min before AngelOne's square-off)
        last = min(exit_time + datetime.timedelta(minutes=5), at_ist(self.today, *ab.LAST_EXIT_TRY))
        while any(l.active for l in self.legs) and now_ist() < last:
            time.sleep(10)
            ltp = self.broker.ltp(EXCH, [l.token for l in self.legs if l.active])
            self.close_all(ltp, "EXIT_RETRY")
        if any(l.active for l in self.legs):
            tg("🚨 Still open after retrying: " + ", ".join(l.symbol for l in self.legs if l.active)
               + ". CHECK ANGELONE MANUALLY.")
        self.flush_sheet(force=True)
        self.verify_flat()

    def _tighten_survivor(self, leg: Leg):
        """After a stop that was closed by close_leg (gap-through chase): same survivor rule as _on_stop."""
        for other in [l for l in self.legs if l.active and l.session == leg.session and l.side == "SELL"]:
            new_sl = round(other.entry_px * SL_COST_BUFFER, 1)
            if new_sl < other.sl_px:
                other.sl_px, other.sl_moved_to_cost = new_sl, True
                self.move_exchange_sl(other)
                self.save_state()
                tg(f"🛡️ {other.symbol} stop tightened to cost + 10% (₹{other.sl_px:.2f})")

    # ---------------- shared-account checks
    def _mine(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for l in self.legs:
            if l.active:
                out[l.token] = out.get(l.token, 0) + (-l.qty if l.side == "SELL" else l.qty)
        return out

    def reconcile_positions(self):
        if PAPER_MODE or not any(l.active for l in self.legs):
            return
        net = self.broker.positions(EXCH)
        if net is None:
            tg("⚠️ Could not read AngelOne positions for the restart check.")
            return
        others = ab.others_expected(self.today, EXCH, ME, STATE_DIR)
        for tok, own in self._mine().items():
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
        if PAPER_MODE or not self.legs:
            return
        time.sleep(2)
        net = self.broker.positions(EXCH)
        if net is None:
            tg("⚠️ Could not read AngelOne positions after the exit. Check them in the app.")
            return
        others = ab.others_expected(self.today, EXCH, ME, STATE_DIR)
        mine = self._mine()
        bad = [f"{l.symbol} (AngelOne {net.get(l.token, 0)}, other bots {others.get(l.token, 0)})"
               for l in {x.token: x for x in self.legs}.values()
               if net.get(l.token, 0) - others.get(l.token, 0) != mine.get(l.token, 0)]
        if bad:
            tg(f"🚨 After the exit this bot's share is not flat: {', '.join(bad)}. CHECK ANGELONE MANUALLY.")
        else:
            log("✅ Verified: this bot's share of every strike is flat at AngelOne.")

    # ---------------- sheet
    def _sheet(self):
        if self._ws is None:
            sh = gspread.service_account(filename=SERVICE_ACCOUNT_FILE).open_by_key(GSHEET_ID_V2)
            try:
                ws = sh.worksheet(SHEET_TAB)
            except gspread.exceptions.WorksheetNotFound:
                ws = sh.add_worksheet(title=SHEET_TAB, rows="2000", cols=str(len(LEG_HEADER)))
            self._cols = self._ensure_header(ws)
            self._ws = ws
        return self._ws

    @staticmethod
    def _ensure_header(ws) -> List[str]:
        """The tab's own header, with any of LEG_HEADER's columns it lacks added at the end (rows are then
        written by column NAME, so an older tab or one with extra columns still lines up)."""
        have = ws.row_values(1)
        if not have:
            ws.append_row(list(LEG_HEADER))
            return list(LEG_HEADER)
        missing = [h for h in LEG_HEADER if h not in have]
        # grows the grid first: AO_Dual_v3 was made 13 columns wide, and writing past it fails
        ab.add_header_cells(ws, len(have) + 1, missing)
        return have + missing

    def _by_header(self, row: list) -> list:
        vals = dict(zip(LEG_HEADER, row))
        return [vals.get(h, "") for h in (getattr(self, "_cols", None) or LEG_HEADER)]

    def _row(self, l: Leg) -> list:
        return [str(self.today), INDEX, l.session, l.opt_type + (" hedge" if l.is_hedge else ""),
                l.side, l.symbol, l.qty, l.entry_px, l.exit_px, l.exit_reason,
                round(l.pnl(l.exit_px), 2) if not l.active else "", PAPER_MODE, "AngelOne",
                self.info.get(f"{l.session}_margin") or "",   # margin AngelOne asked for this leg's session
                self.info.get(f"{l.session}_margin_no_hedge") or "", self.info.get(f"{l.session}_hedge_ce") or "",
                self.info.get(f"{l.session}_hedge_pe") or "", self.info.get(f"{l.session}_hedge_cost") or ""]

    def ledger_live_legs(self):
        """LIVE mode only: each session goes to the 'Live P&L' tab as ONE row once all its legs (shorts and hedges)
        are closed (9 Dec 2026: was one row per leg, which mixed leg lines with the other bots' trade rows).
        Sent once per session, by its ref; live_ledger_check.py (15:48) adds it from AO_Dual_v3 if it was lost."""
        if PAPER_MODE:
            return
        done = self.__dict__.setdefault("_ledger_refs", set())
        for session in dict.fromkeys(l.session for l in self.legs):
            legs = [l for l in self.legs if l.session == session]
            ref = f"ao_v3-{self.today}-{session}"
            if ref in done or any(l.active or l.exit_px is None for l in legs):
                continue
            shorts = [l for l in legs if not l.is_hedge]
            live_ledger.record("Lemonn v3 dual session",
                               f"{INDEX} {session} " + " / ".join(l.symbol for l in shorts)
                               + (" + hedges" if any(l.is_hedge for l in legs) else ""),
                               max((l.qty for l in legs), default=0), sum(l.pnl(l.exit_px) for l in legs),
                               sum(live_ledger.option_charges(l.side, l.qty, l.entry_px, l.exit_px, EXCH) for l in legs),
                               ", ".join(sorted({l.exit_reason for l in shorts if l.exit_reason})), ref=ref)
            done.add(ref)

    def flush_sheet(self, force: bool = False, include_open: bool = True):
        """Each leg's AO_Dual_v3 row is written when the leg opens (Reason OPEN) and updated in place when it closes
        (17 Dec 2026; before, an open leg reached the sheet only at day end, so the dashboard showed a live session
        late). Rows are matched by Date + Index + Session + Side + Symbol; only legs whose row changed are sent.
        A refused write (Google busy) is tried again 60 s later from the monitor loop."""
        self.ledger_live_legs()        # Live P&L has its own sheet settings and outbox (live_ledger.py)
        if not gspread or not GSHEET_ID_V2 or not os.path.exists(SERVICE_ACCOUNT_FILE):
            return
        sigs = self.__dict__.setdefault("_sheet_sigs", {})
        rows = {}
        for l in self.legs:
            if l.active and not include_open:
                continue
            row = self._row(l)
            if l.active:
                row[8], row[9] = "", "OPEN"
            k = (l.session, l.side, l.symbol)
            if l.sheet_logged and not l.active and k not in sigs:
                continue                          # written before a restart, already final
            if sigs.get(k) != json.dumps(row, default=str):
                rows[k] = row
        if not rows or (not force and time.time() < self._sheet_retry_at):
            return
        try:
            ws = self._sheet()
            sheet_sync.upsert_keyed(ws, LEG_HEADER, ["Date", "Index", "Session", "Side", "Symbol"], list(rows.values()))
            for l in self.legs:
                k = (l.session, l.side, l.symbol)
                if k in rows:
                    sigs[k] = json.dumps(rows[k], default=str)
                    if not l.active:
                        l.sheet_logged = True
            self.save_state()
        except Exception as e:
            self._ws = None
            self._sheet_retry_at = time.time() + 60
            print(f"⚠️ Sheet logging failed (will retry): {e}")

    def log_sheet(self):
        self.flush_sheet(force=True)

    def pm_gate(self) -> Tuple[bool, str]:
        """Skip the afternoon when the intraday bots' combined day P&L is already >= 0 (pm_gate.py, 9 Dec 2026)."""
        try:
            import pm_gate
            self.save_state()           # the gate reads this bot's own morning from the state file
            skip, why = pm_gate.skip_afternoon(self.today, "PAPER" if PAPER_MODE else "LIVE",
                                               lambda exch, toks: self.broker.ltp(exch, toks), ME)
        except Exception as e:
            skip, why = False, f"gate error ({e}), afternoon traded as usual"
        log(f"PM gate: {'SKIP' if skip else 'trade'} - {why}")
        self.info["pm_gate"] = why[:300]
        return skip, why

    # ---------------- main flow
    def _in_window(self, first, last) -> bool:
        return at_ist(self.today, *first) <= now_ist() <= at_ist(self.today, *last)

    def run(self):
        if self.today.weekday() >= 5:
            return print("Weekend - nothing to trade.")
        self.load_state()
        if self.phase == "done":
            self.log_sheet()
            return print("Today's sessions are already complete.")
        if is_holiday(self.today):
            self.phase, self.info["decision"] = "done", "SKIP: holiday"
            self.save_state()
            return tg(f"📅 {P['calendar']} holiday. Sleeping.")
        event = key_event_today(self.today)
        if event:
            self.phase, self.info["decision"] = "done", f"SKIP: event day ({event})"
            self.save_state()
            return tg(f"📅 Lemonn v3 ({INDEX}): no trade today. Key market event: {event}.")
        self.broker.login()
        self.load_master()
        tg(f"🚀 LEMONN DUAL-SESSION v3 on AngelOne | {INDEX} | {NUM_LOTS} lots x {self.lot_size} | "
           f"hedges {'ON (≤ ₹' + format(HEDGE_MAX_PREMIUM, 'g') + ', bought first)' if HEDGE_ENABLED else 'OFF'} | "
           f"exch SL {'ON' if USE_EXCHANGE_SL and not PAPER_MODE else 'OFF'}")
        self.reconcile_positions()

        if self.phase == "init" and self.expiry_day and EXPIRY_DAY_MODE == "next":
            tg(f"📅 Lemonn v3 ({INDEX}): today is the {INDEX} weekly expiry day, so both sessions trade the NEXT "
               f"expiry ({self.expiry:%a %d %b}) instead (rule from 9 Dec 2026).")
        if self.phase == "init" and self.expiry_day and EXPIRY_DAY_MODE == "skip":
            self.phase, self.info["decision"] = "done", "SKIP: expiry day"
            self.save_state()
            return tg(f"📅 Lemonn v3 ({INDEX}): no trade today, it is the {INDEX} weekly expiry day "
                      f"({self.expiry:%a %d %b}). Both sessions skipped (rule from 8 Dec 2026).")

        if self.phase == "init":
            wait_until(at_ist(self.today, 9, 15))
            if self.gap_too_big():
                self.info["decision"] = "SKIP: gap"
                self.phase = "done"; self.save_state()
                return tg(f"🏁 DAY COMPLETE | gap filter, no trade")
            if not self.orb_too_wide():
                wait_until(at_ist(self.today, *M_ENTRY))
                if self._in_window(M_ENTRY, M_ENTRY_LAST):
                    spot = self.get_spot()
                    if spot > 0:
                        ce_k, pe_k = self.select_strikes(spot, "MORNING_OTM2")
                        if self.deploy_session("MORNING_OTM2", ce_k, pe_k):
                            self.flush_sheet(force=True)      # the open legs reach the sheet / dashboard now
                            self.phase = "morning_open"; self.save_state()
                    else:
                        tg("⚠️ No spot price for the morning session.")
                else:
                    tg("⏰ Started after the 09:50-10:00 entry window - morning session skipped.")
            else:
                self.info["decision"] = "SKIP morning: ORB"
            if self.phase == "init":
                self.phase = "morning_done"; self.save_state()

        if self.phase == "morning_open":
            self.monitor_until(at_ist(self.today, *M_EXIT))
            self.phase = "done" if self.halted else "morning_done"
            self.save_state()

        if self.phase == "morning_done":
            m_sl = sum(1 for l in self.legs if l.session == "MORNING_OTM2" and l.side == "SELL"
                       and l.exit_reason.startswith(("50%_SL", "COST_SL", "SL_HIT")))
            if m_sl >= 2 or self.realized_pnl <= MORNING_MAX_LOSS_CB:
                tg(f"🛑 Chop breaker: {m_sl} morning stops, realised ₹{self.realized_pnl:,.0f}. Afternoon skipped.")
                self.phase = "done"; self.save_state()
            else:
                wait_until(at_ist(self.today, *A_ENTRY))
                gate_skip, gate_why = False, ""
                if self._in_window(A_ENTRY, A_ENTRY_LAST):
                    gate_skip, gate_why = self.pm_gate()
                if gate_skip:
                    self.info["decision"] = "SKIP afternoon: day green"
                    tg(f"⏭️ Lemonn v3 ({INDEX}) afternoon NOT traded: {gate_why}")
                elif self._in_window(A_ENTRY, A_ENTRY_LAST):
                    spot = self.get_spot()
                    if spot > 0:
                        k, _ = self.select_strikes(spot, "AFTERNOON_ATM")
                        if self.deploy_session("AFTERNOON_ATM", k, k):
                            self.flush_sheet(force=True)      # the open legs reach the sheet / dashboard now
                            self.phase = "afternoon_open"; self.save_state()
                    else:
                        tg("⚠️ No spot price for the afternoon session.")
                else:
                    tg(f"⏰ Past the {A_ENTRY[0]}:{A_ENTRY[1]:02d}-{A_ENTRY_LAST[0]}:{A_ENTRY_LAST[1]:02d} "
                       f"entry window - afternoon session skipped.")
                if self.phase == "morning_done":
                    self.phase = "done"; self.save_state()

        if self.phase == "afternoon_open":
            self.monitor_until(at_ist(self.today, *A_EXIT))
            self.phase = "done"; self.save_state()

        self.log_sheet()
        tg(f"🏁 DAY COMPLETE | Realised P&L (before charges): ₹{self.realized_pnl:,.0f}")


def check():
    """Read-only: today's index feeds from AngelOne. No orders."""
    bot = LemonnDualAngelBot()
    bot.broker.login()
    bot.load_master()
    print(f"{INDEX}: expiry {bot.expiry}, lot {bot.lot_size}, {len(bot.options)} strikes")
    print("Spot:", bot.get_spot())
    print("OHLC:", bot.spot_ohlc())
    spot = bot.get_spot()
    if spot:
        ce_k, pe_k = bot.select_strikes(spot, "MORNING_OTM2")
        print("Morning strikes now:", ce_k, pe_k)
        ce, pe = bot.find_contract(ce_k, "CE"), bot.find_contract(pe_k, "PE")
        if ce and pe:
            q = NUM_LOTS * bot.lot_size
            print("Margin (no hedges):", bot.broker.margin([(EXCH, ce["token"], q, "SELL"), (EXCH, pe["token"], q, "SELL")]))
            hc, _, hcn = bot.pick_hedge("CE", ce_k, set())
            hp, _, hpn = bot.pick_hedge("PE", pe_k, set())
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
        bot = LemonnDualAngelBot()
        bot.run()
    except Exception as e:
        open_legs = [l.symbol for l in (bot.legs if bot else []) if l.active]
        tg(f"🚨 v3 (AngelOne) BOT CRASH 🚨\n{e}\nOpen legs: {open_legs or 'none'}. "
           f"Exchange stops (if live) stay in place; the watchdog restarts the bot within 10 min.")
        sys.exit(1)
