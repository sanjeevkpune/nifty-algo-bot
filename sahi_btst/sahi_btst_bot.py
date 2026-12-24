#!/usr/bin/env python3
"""
SAHI BTST momentum option buying (NIFTY, BANKNIFTY, SENSEX) on AngelOne  --  PAPER by default (no orders);
LIVE only when SB_PAPER_MODE=0, which the "Bot settings (paper/live, lots)" workflow sets when LIVE is typed.

Strategy: the "best version" the user picked on 7 Dec 2026 from the SAHI podcast idea (YouTube pPwnJt68Y9o),
backtested on the user's 1-minute options data (2020-2026, 3 indices, 5 lots net: Rs 61.6L, DD -3.6L):
  * Indices NIFTY, BANKNIFTY, SENSEX, 1 lot each (SB_LOTS). Every trading day. Which indices are traded is set in
    the "Bot settings" workflow (SB_INDEX_SET); a change made before 9:25 counts the same day.
  * 09:25: for each index pick the CE and the PE (separately) whose LTP is closest to 0.36% of the index spot
    (NIFTY 26,000 -> Rs 94, BANKNIFTY 58,000 -> Rs 209, SENSEX 85,000 -> Rs 306); it must be within +-20% of that
    target, else that side is skipped today. Tie -> the cheaper one (further OTM). (Changed 8 Dec 2026 from a fixed
    Rs 62.5 / Rs 50-75, which sat far out of the money on BANKNIFTY monthlies and SENSEX; backtest 5 lots net
    Rs 61.6L -> Rs 98.4L, DD -3.6L -> -5.3L. SB_PREMIUM_PCT=0 goes back to the fixed Rs target.) Expiry: the nearest one;
    on its expiry day the next one. BANKNIFTY has only monthly expiries now, so it uses the nearest monthly.
  * Entry: buy when the premium reaches 1.3x its 09:25 price, only between 11:00 and 15:25. Both sides may trigger
    the same day. One entry per side per day, no re-entry. If the premium is already above the trigger at 11:00 the
    bot buys at the 11:00 price (backtest: fill = max(trigger, bar open)), but from 16 Dec 2026 (user) never more
    than 30% above the trigger (SB_MAX_ABOVE_TRIGGER_PCT): above that it keeps watching and buys only if the price
    comes back to trigger +30% before 15:25.
  * Stop loss 50% below the buy price; 35% when the buy was more than 10% above the trigger (SB_GAP_SL_PCT /
    SB_GAP_SL_FROM_PCT, 16 Dec 2026). Active until the exit (also the next morning; a gap below it sells at
    market at 09:15).
  * Exit on the next trading day: from 09:15 track the option's high; sell when it falls 15% from that high,
    else sell at 10:30.
  * Event days do not apply (the SL and next-morning exit are the risk control). NSE holidays: no trading.

Orders: CARRYFORWARD (NRML) only, so AngelOne's 15:25 intraday square-off never touches the overnight position.
Live buys and sells are marketable LIMIT orders re-priced after a confirmed cancel (angelone_broker.trade), sized
from the bot's OWN quantity. While the position is held the same day, a resting STOPLOSS_LIMIT sell at the SL
(SB_EXCHANGE_SL=1) protects it if the VM dies; it is cancelled (confirmed) before any other exit. Before a live
buy the strike is refused if the Adaptive Strangle or the MACD HA spread holds it.
Paper fills: buy at the best ask, sell at the best bid (LTP when there is no depth).

Process: one process a day from cron at 09:07 (setup_vm_extras.sh, tag # SAHI-BTST) with a watchdog line every
5 minutes 09:00-15:55 (flock /tmp/sahi_btst.lock), so a crashed or VM-restarted bot is started again and carries on
from its state file: yesterday's positions are exited the next morning even though the VM is stopped overnight.
The process ends at SB_STOP_AT (15:38). AngelOne login is the shared session (ao_session.py); it never logs out.

Output:
  * sahi_btst/state/sahi_btst_state.json   open positions, closed trades, each day's picks and realised P&L.
  * state/sahi_btst_<yyyymmdd>.json         today's open legs + realised P&L for the hourly P&L message.
  * Google Sheet GSHEET_ID_V2: SAHI_BTST_Trades (one row per trade), SAHI_BTST_Daily (one row per day),
    SAHI_BTST_Picks (one row per index and side per day).
  * Telegram: picks at 09:25 (silent), buys, exits, skips, problems (loud).

Usage:  python3 sahi_btst/sahi_btst_bot.py           run the day (what cron runs)
        python3 sahi_btst/sahi_btst_bot.py status    print the state file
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


for _p in ("/etc/trade-config/config.env", os.path.join(HERE, "sahi_btst.env")):
    _load_env(_p)


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


# Identity (18 Dec 2026): the same engine also runs the "62.5 BTST" strategy (btst625/btst625_bot.py sets these and
# the rule settings below before importing this file). Defaults = SAHI BTST, unchanged.
BOT_ID = env("SB_BOT_ID", "sahi_btst")                    # state files, export file, hand_close / ledger name
BOT_NAME = env("SB_BOT_NAME", "SAHI BTST")
ID_PREFIX = env("SB_ID_PREFIX", "SB")
TAB_PREFIX = env("SB_TAB_PREFIX", "SAHI_BTST")
EMOJI = env("SB_EMOJI", "🚀")
SIBLING_STATES = [x for x in env("SB_SIBLING_STATES", os.path.join(REPO, "btst625", "state", "btst625_state.json")).split(",")
                  if x.strip()]                            # other NRML option-buying bots on this account (netting)
ENABLED = env("SB_ENABLED", "1").lower() not in ("0", "false", "no")
PAPER = env("SB_PAPER_MODE", "1").lower() not in ("0", "false", "no")
LOTS = int(env("SB_LOTS", "1"))
MODE = "PAPER" if PAPER else "LIVE"
TAG = f"{EMOJI} {BOT_NAME} {MODE}"

INDICES = [x.strip().upper() for x in env("SB_INDICES", "NIFTY,BANKNIFTY,SENSEX").split(",") if x.strip()]
# Which indices to trade, set from the "Bot settings" workflow as a number (numbers only in the VM metadata):
# 1 NIFTY + 2 BANKNIFTY + 4 SENSEX, so 7 = all three, 5 = NIFTY + SENSEX, 0 = none (no new buys; open positions
# are still exited the next morning). Read again from config.env just before the 9:25 picks, so a change made
# before 9:25 counts the same day. Not set -> SB_INDICES.
INDEX_BITS = {"NIFTY": 1, "BANKNIFTY": 2, "SENSEX": 4}
CONFIG_ENV = env("SB_CONFIG_ENV", "/etc/trade-config/config.env")
INDEX_SET_KEY = env("SB_INDEX_SET_KEY", "SB_INDEX_SET")     # the 62.5 BTST engine reads its own key (none: NIFTY)
PREMIUM_PCT = float(env("SB_PREMIUM_PCT", "0.36"))         # target premium = this % of spot; 0 = fixed Rs below
BAND_PCT = float(env("SB_BAND_PCT", "20"))                  # allowed +-% around the %-of-spot target
TARGET = float(env("SB_TARGET_PREMIUM", "62.5"))            # used only when SB_PREMIUM_PCT=0
BAND_LO, BAND_HI = float(env("SB_PREMIUM_MIN", "50")), float(env("SB_PREMIUM_MAX", "75"))
TRIGGER_X = float(env("SB_TRIGGER_X", "1.3"))
SL_PCT = float(env("SB_SL_PCT", "50"))
# Guards for buys ABOVE the trigger (16 Dec 2026, user: "whenever the fills were higher than the trigger price the
# strategy lost heavily"). Minute replay Aug 2023-Oct 2026, 1 lot on each of the 3 indices, net after costs:
#   no guard Rs 10.46L (DD -0.92L, 2025-26 Rs 5.12L)  ->  both guards Rs 9.96L (DD -1.07L, 2025-26 Rs 5.88L).
#   Weaker 2024 (1.36L vs 2.50L), stronger 2025-26. Over 2020-26 the late fills were profitable on average.
#  * SB_MAX_ABOVE_TRIGGER_PCT (30): never pay more than trigger +30%. Above it the bot keeps watching and buys only if
#    the price comes back to trigger +30% before 15:25 (the order's limit never goes above it either). 0 = off.
#  * SB_GAP_SL_PCT (35) for buys more than SB_GAP_SL_FROM_PCT (10) above the trigger: SL 35% below the buy price
#    instead of SB_SL_PCT (50%). 0 = off.
MAX_ABOVE_TRIGGER_PCT = float(env("SB_MAX_ABOVE_TRIGGER_PCT", "30"))
GAP_SL_FROM_PCT = float(env("SB_GAP_SL_FROM_PCT", "10"))
GAP_SL_PCT = float(env("SB_GAP_SL_PCT", "35"))
TRAIL_PCT = float(env("SB_TRAIL_PCT", "15"))
PICK_AT = env("SB_PICK_AT", "09:25")
ENTRY_FROM, ENTRY_UNTIL = env("SB_ENTRY_FROM", "11:00"), env("SB_ENTRY_UNTIL", "15:25")
EXIT_FROM, EXIT_BY = env("SB_EXIT_FROM", "09:15"), env("SB_EXIT_BY", "10:30")
STOP_AT = env("SB_STOP_AT", "15:38")                      # process ends (AngelOne shared logout 15:45)
POLL = float(env("SB_POLL_SECS", "2"))
SCAN_PCT = {"NIFTY": 6.0, "BANKNIFTY": 8.0, "SENSEX": 6.0}
EXCHANGE_SL = env("SB_EXCHANGE_SL", "1") not in ("0", "false", "no")
# limit of the resting SL-limit sell, this % below its trigger. NSE allows at most 20% (Rs 10 when the trigger is
# <= Rs 50); 20% exactly was refused on 8 Dec 2026 (NIFTY trigger 81, limit 64.80), so stay well inside it.
SL_LIMIT_PCT = min(float(env("SB_SL_LIMIT_PCT", "10")), 15.0)
SL_CHECK_SECS = float(env("SB_SL_CHECK_SECS", "15"))      # live: how often the resting SL order's status is read
EXIT_SETTLE_SECS = int(env("SB_EXIT_SETTLE_SECS", "15"))  # exit day: ignore LTP before 09:15:15 (still yesterday's close)
DAILY_EVERY = int(env("SB_DAILY_ROW_MIN", "15"))          # minutes between Daily-tab refreshes

STATE_DIR = env("SB_STATE_DIR", os.path.join(HERE, "state"))
STATE_FILE = os.path.join(STATE_DIR, f"{BOT_ID}_state.json")
SHARED_STATE = env("SB_SHARED_STATE_DIR", os.path.join(REPO, "state"))   # scrip master cache + hourly P&L export
MACD_STATE = env("SB_MACD_STATE", os.path.join(REPO, "macd_ha", "state", "macd_ha_state.json"))
S45_STATE = env("SB_S45_STATE", os.path.join(REPO, "strangle_45_21", "state", "s45_state.json"))
SHEET_ID = env("SB_GSHEET_ID", env("GSHEET_ID_V2"))
SA_FILE = env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
if not os.path.isabs(SA_FILE):
    SA_FILE = os.path.join(REPO, SA_FILE)
PRODUCT = "CARRYFORWARD"

SPOT = {"NIFTY": ("NSE", "99926000"), "BANKNIFTY": ("NSE", "99926009"), "SENSEX": ("BSE", "99919000")}
FNO = {"NIFTY": "NFO", "BANKNIFTY": "NFO", "SENSEX": "BFO"}

# charges (AngelOne options): Rs 20 per order, STT on sell premium, exchange fee, SEBI, stamp on buy, GST
BROKERAGE = float(env("SB_BROKERAGE_PER_ORDER", "20"))
STT_SELL = float(env("SB_STT_SELL_PCT", env("STT_SELL_PCT", "0.0015")))
EXCH_PCT = {"NFO": float(env("SB_EXCHANGE_PCT_NFO", "0.0003553")), "BFO": float(env("SB_EXCHANGE_PCT_BFO", "0.000355" if dt.date.today() >= dt.date(2027, 1, 1) else "0.000325"))}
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


def tick(px):
    return round(round(max(0.05, px) / 0.05) * 0.05, 2)


def sl_limit(trigger):
    """Limit price for the resting SL-limit SELL: SL_LIMIT_PCT below the trigger, rounded UP to the tick so the gap
    never exceeds it, and never more than Rs 9.5 below a trigger of Rs 50 or less (NSE: Rs 10 max there)."""
    gap = trigger * SL_LIMIT_PCT / 100.0
    if trigger <= 50:
        gap = min(gap, 9.5)
    px = math.ceil(round((trigger - gap) / 0.05, 6)) * 0.05
    return round(max(0.05, min(px, trigger)), 2)


def tg(text, loud=None):
    try:
        import notify
        notify.send("", text, loud=loud, retry=False)
    except Exception as e:
        log(f"Telegram error: {e}")


def mix_paused():
    """Reason string when the strategy mix switch (mix12/) is OFF and this bot is in the mix (no new buys)."""
    try:
        from mix12 import mix12
        return mix12.paused(BOT_ID)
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


def next_trading_day(day):
    d = day + dt.timedelta(days=1)
    while not is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


# ------------------------------------------------------------------ pure rules (tested offline)
def choose_expiry(today, expiries):
    """Nearest expiry; on its expiry day the next one. expiries: iso strings or dates."""
    ds = sorted({e if isinstance(e, dt.date) else dt.date.fromisoformat(e) for e in expiries})
    future = [d for d in ds if d > today]
    return future[0] if future else None


def indices_from_mask(mask):
    """1 NIFTY + 2 BANKNIFTY + 4 SENSEX -> list in that order; None for a value that isn't 0-7."""
    try:
        m = int(str(mask).strip())
    except (TypeError, ValueError):
        return None
    if not 0 <= m <= 7:
        return None
    return [k for k, b in INDEX_BITS.items() if m & b]


def todays_indices():
    """The indices for today's picks: SB_INDEX_SET from config.env as it is now (the workflow may have changed it
    after this process started), else the SB_INDEX_SET this process started with, else SB_INDICES."""
    val = None
    try:
        with open(CONFIG_ENV) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.strip() == INDEX_SET_KEY and val is None:   # first value wins, as in _load_env
                    val = v.strip().strip('"').strip("'")
    except OSError:
        pass
    for cand in (val, env("SB_INDEX_SET")):
        got = indices_from_mask(cand) if cand not in (None, "") else None
        if got is not None:
            return got
    return list(INDICES)


def premium_target(spot):
    """(target, lo, hi) premium for this spot: PREMIUM_PCT % of spot +-BAND_PCT %, or the fixed Rs settings."""
    if PREMIUM_PCT > 0 and spot:
        t = spot * PREMIUM_PCT / 100.0
        return round(t, 2), round(t * (1 - BAND_PCT / 100.0), 2), round(t * (1 + BAND_PCT / 100.0), 2)
    return TARGET, BAND_LO, BAND_HI


def pick_side(prices, spot=None):
    """prices {strike: ltp} for one side -> (strike, ltp) closest to the target premium for this spot, within its
    band, tie -> cheaper. None when no strike is in the band."""
    target, lo, hi = premium_target(spot)
    best = None
    for k, p in prices.items():
        if not p or not lo <= p <= hi:
            continue
        key = (round(abs(p - target), 4), p)
        if best is None or key < best[0]:
            best = (key, k, p)
    return (best[1], best[2]) if best else None


def charges(exch, qty, buy_px, sell_px=None):
    total = 0.0
    for side, px in (("BUY", buy_px), ("SELL", sell_px)):
        if px is None:
            continue
        value = qty * px
        fee, sebi = value * EXCH_PCT.get(exch, EXCH_PCT["NFO"]), value * SEBI_PCT
        total += BROKERAGE + fee + sebi + GST * (BROKERAGE + fee + sebi)
        total += value * STT_SELL if side == "SELL" else value * STAMP_BUY
    return total


def money(p):
    """(gross, charges, net) of a position: closed at its exit, open at its last price (charges incl. the sell)."""
    px = p.get("exit") if p.get("exit") is not None else p.get("last", p["entry"])
    gross = (px - p["entry"]) * p["qty"]
    ch = charges(p["exch"], p["qty"], p["entry"], px)
    return gross, ch, gross - ch


def exit_signal(p, ltp, now):
    """Next-day exit rule for an open position. Returns a reason or None. Updates p['high']."""
    if ltp is None:
        return f"TIME {EXIT_BY}" if now >= at(now.date(), EXIT_BY) else None
    p["high"] = max(float(p.get("high") or 0), ltp)
    if ltp <= p["sl"]:
        return "SL"
    if TRAIL_PCT > 0 and ltp <= p["high"] * (1 - TRAIL_PCT / 100.0):     # SB_TRAIL_PCT=0: no trail (62.5 BTST)
        return f"TRAIL {TRAIL_PCT:.0f}% off high {p['high']:.2f}"
    if now >= at(now.date(), EXIT_BY):
        return f"TIME {EXIT_BY}"
    return None


# ------------------------------------------------------------------ AngelOne
def make_broker():
    import angelone_broker as ab

    class SbBroker(ab.AngelBroker):
        PRODUCT = PRODUCT

        def login(self):
            import ao_session
            if ao_session.SHARED:
                self.smart = ao_session.connect(BOT_ID, log=self.log, timeout=15)
                return
            super().login()

        def cf_positions(self, exch):
            """Net CARRYFORWARD quantity per token on exch (all bots), or None if unreadable."""
            for i in range(3):
                res = self._call("position")
                if isinstance(res, dict) and res.get("status"):
                    out = {}
                    for p in res.get("data") or []:
                        if p.get("exchange") != exch or str(p.get("producttype") or "").upper() not in ("CARRYFORWARD", "NRML"):
                            continue
                        t = str(p.get("symboltoken"))
                        out[t] = out.get(t, 0) + int(float(p.get("netqty") or 0))
                    return out
                time.sleep(1 + i)
            return None

    return SbBroker(log=log, alert=lambda m: tg(f"{TAG}: {m}", loud=True))


def others_cf(today):
    """{token: net qty} the MACD HA spread bot and the 45-21 DTE strangle bot hold LIVE (the other CARRYFORWARD bots on NFO)."""
    out = {}
    try:
        with open(MACD_STATE) as f:
            st = json.load(f)
        pos = st.get("position") if str(st.get("mode", "PAPER")).upper() == "LIVE" else None
        if pos:
            for leg, sign in ((pos["short"], -1), (pos["hedge"], 1)):
                if leg.get("exit") is None:                  # a leg closed by hand (hand_close.py) is gone
                    out[str(leg["token"])] = out.get(str(leg["token"]), 0) + sign * int(pos["qty"])
    except Exception:
        pass
    try:   # the 45-21 DTE strangle bot (strangle_45_21/, from 7 Dec 2026): LIVE short CE + PE, NIFTY monthly
        with open(S45_STATE) as f:
            st = json.load(f)
        pos = st.get("position") if str(st.get("mode", "PAPER")).upper() == "LIVE" else None
        for n in ("ce", "pe"):
            leg = (pos or {}).get(n) or {}
            q = int(leg.get("qty") or 0) - int(leg.get("qty_closed") or 0)
            if q and leg.get("token") is not None and leg.get("exit") is None:
                out[str(leg["token"])] = out.get(str(leg["token"]), 0) - q
    except Exception:
        pass
    for path in SIBLING_STATES:   # the other NRML option-buying bot (SAHI BTST <-> 62.5 BTST, from 18 Dec 2026)
        try:
            with open(path.strip()) as f:
                st = json.load(f)
            if str(st.get("mode", "PAPER")).upper() != "LIVE":
                continue
            for p in st.get("positions") or []:
                q = int(p.get("qty") or 0) - int(p.get("qty_sold") or 0)
                if q > 0 and p.get("token") is not None and p.get("status", "OPEN") == "OPEN":
                    out[str(p["token"])] = out.get(str(p["token"]), 0) + q
        except Exception:
            pass
    return out


def busy_tokens(today):
    """Tokens a live position of another bot sits on: the Adaptive Strangle (closes by net) and the MACD spread."""
    out = set(others_cf(today))
    try:
        import angelone_broker as ab
        out |= set(ab.others_symbols(today, BOT_ID, SHARED_STATE))
    except Exception:
        pass
    return out


# ------------------------------------------------------------------ Google Sheet
TRADE_HEAD = ["Trade id", "Mode", "Index", "Side", "Symbol", "Expiry", "Lots", "Qty", "Pick date", f"{PICK_AT.lstrip('0')} price",
              "Trigger", "Bought (IST)", "Buy price", "SL", "Status", "Exit (IST)", "Exit price", "Exit reason",
              "Next-day high", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Last price", "Note"]
DAILY_HEAD = ["Date", "Mode", "Picks", "Triggered today", "Exited today", "Open now", "Realised today ₹",
              "Open P&L ₹", "Realised total ₹", "Total P&L ₹", "Capital in open buys ₹", "Lots", "Note", "Updated (IST)"]
PICK_HEAD = ["Pick id", "Date", "Mode", "Index", "Side", "Expiry", "Strike", "Symbol", f"{PICK_AT.lstrip('0')} price", "Trigger",
             "Status", "Detail", "Updated (IST)"]
TRADES_TAB, DAILY_TAB, PICKS_TAB = f"{TAB_PREFIX}_Trades", f"{TAB_PREFIX}_Daily", f"{TAB_PREFIX}_Picks"


def _clean(vals):
    return ["" if v is None else v for v in vals]


def buy_cap(trigger):
    """Highest price the bot pays: trigger + SB_MAX_ABOVE_TRIGGER_PCT (None = no cap)."""
    if MAX_ABOVE_TRIGGER_PCT <= 0 or not trigger:
        return None
    return tick(trigger * (1 + MAX_ABOVE_TRIGGER_PCT / 100.0))


def entry_sl_pct(px, trigger):
    """SB_GAP_SL_PCT for a buy more than SB_GAP_SL_FROM_PCT above the trigger, else SB_SL_PCT."""
    if GAP_SL_PCT > 0 and trigger and px > trigger * (1 + GAP_SL_FROM_PCT / 100.0):
        return GAP_SL_PCT
    return SL_PCT


def trade_row(p):
    gross, ch, net = money(p)
    t = lambda s: (s or "")[:16].replace("T", " ")
    return _clean([p["id"], p.get("mode", MODE), p["index"], p["opt"], p["symbol"], p["expiry"], p["lots"], p["qty"],
                   p["pick_date"], r2(p["ref"]), r2(p["trigger"]), t(p["entry_time"]), r2(p["entry"]), r2(p["sl"]),
                   p["status"], t(p.get("exit_time")), r2(p.get("exit")), p.get("exit_reason", ""), r2(p.get("high")),
                   r2(gross), r2(ch), r2(net), r2(p.get("last")), p.get("note", "")])


def pick_row(day, idx, opt, s, now):
    return _clean([f"{day} {idx} {opt}", day, MODE, idx, opt, s.get("expiry"), s.get("strike"), s.get("symbol"),
                   r2(s.get("ref")), r2(s.get("trigger")), s.get("status"), s.get("detail", ""), f"{now:%Y-%m-%d %H:%M}"])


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
                ws = self.sh.add_worksheet(title=title, rows=500, cols=len(head) + 2)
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
def new_state():
    return {"mode": MODE, "positions": [], "closed": [], "days": {}}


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
    sahi_btst_state_<mode>.json and the new mode's parked file (if any) comes back."""
    st = _read_json(STATE_FILE)
    if st and st.get("mode", MODE) != MODE:
        old = st.get("mode")
        save_json(os.path.join(STATE_DIR, f"{BOT_ID}_state_{old.lower()}.json"), st)
        if old == "LIVE" and st.get("positions"):
            tg(f"🚨 {TAG}: the bot is now PAPER but LIVE option buys are still open at AngelOne: "
               + ", ".join(p["symbol"] for p in st["positions"]) + ". The bot no longer manages them: sell them by "
               "hand or switch back to live.", loud=True)
        st = _read_json(os.path.join(STATE_DIR, f"{BOT_ID}_state_{MODE.lower()}.json"))
        log(f"mode changed {old} -> {MODE}")
    if not st:
        st = new_state()
    for k, v in new_state().items():
        st.setdefault(k, v)
    st["mode"] = MODE
    return st


# ------------------------------------------------------------------ the bot
class Bot:
    def __init__(self, broker, sheet, master_loader=None):
        self.broker = broker
        self.sheet = sheet
        self.sheetq = sheet_sync.SheetQueue(os.path.join(STATE_DIR, "sheet_pending.json"), get=lambda: self.sheet,
                                            set_sheet=lambda sh: setattr(self, "sheet", sh), log=log)
        self.master_loader = master_loader
        self.st = load_state()
        self.options = None
        self.master_day = None
        self.last_daily = None
        self.stopping = False
        self._sl_checked = 0.0
        self._hc_checked = 0.0
        self._hc_hold = set()

    # ---- helpers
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

    def master(self, today):
        if self.options is None or self.master_day != today:
            if self.master_loader:
                m = self.master_loader(today)
            else:
                import angelone_broker as ab
                m = ab.load_index_master(today, SHARED_STATE, log=log)
            self.options = [r for r in m.get("options", []) if r.get("name") in FNO and r.get("exch") == FNO[r["name"]]]
            self.master_day = today
        return self.options

    def day(self, today):
        return self.st["days"].setdefault(today.isoformat(), {"picks": {}, "picked": False, "realised": 0.0})

    def quote(self, exch, token):
        q = self.broker.full(exch, token) or {}
        if not q.get("ltp"):
            q["ltp"] = (self.broker.ltp(exch, [token]) or {}).get(str(token), 0.0)
        return q

    def fill(self, exch, token, side):
        q = self.quote(exch, token)
        px = q.get("ask") if side == "BUY" else q.get("bid")
        return round(px if px and px > 0 else q.get("ltp") or 0.0, 2) or None

    def ltps(self, items):
        """items [(exch, token)] -> {token: ltp}, one call per exchange."""
        by = {}
        for e, t in items:
            by.setdefault(e, set()).add(str(t))
        out = {}
        for e, toks in by.items():
            out.update(self.broker.ltp(e, sorted(toks)) or {})
        return out

    # ---- 09:25 picks
    def do_picks(self, now):
        today = now.date()
        d = self.day(today)
        late = now >= at(today, PICK_AT) + dt.timedelta(minutes=2)
        lines = []
        chosen = todays_indices()
        d["indices"] = chosen
        off = [i for i in INDEX_BITS if i not in chosen]
        if off:
            lines.append("not traded today (Bot settings): " + ", ".join(off))
        for idx in chosen:
            picks = d["picks"].setdefault(idx, {})
            if picks.get("CE") and picks.get("PE"):
                continue
            try:
                res = self.pick_index(idx, now, late)
            except Exception as e:
                res = {o: {"status": "SKIP", "detail": f"pick failed: {str(e)[:80]}"} for o in ("CE", "PE")}
            for opt in ("CE", "PE"):
                picks.setdefault(opt, res[opt])
                s = picks[opt]
                self.write(PICKS_TAB, PICK_HEAD, pick_row(today.isoformat(), idx, opt, s, now))
                if s["status"] == "WATCH":
                    lines.append(f"{idx} {opt} {s['strike']:.0f} ({s['expiry'][5:]}): {s['ref']:.2f} -> buy at {s['trigger']:.2f}")
                else:
                    lines.append(f"{idx} {opt}: skipped ({s.get('detail', '')})")
        d["picked"] = True
        self.save(now)
        self.say(f"{TAG}: today's picks ({'rebuilt from the ' + PICK_AT + ' candles' if late else PICK_AT + ' LTP'}; "
                 f"buy window {ENTRY_FROM}-{ENTRY_UNTIL})\n" + "\n".join(lines), loud=False)

    def pick_index(self, idx, now, late):
        today = now.date()
        rows = [r for r in self.master(today) if r["name"] == idx]
        exp = choose_expiry(today, {r["expiry"] for r in rows})
        if not exp:
            return {o: {"status": "SKIP", "detail": "no expiry in the scrip master"} for o in ("CE", "PE")}
        se, stok = SPOT[idx]
        spot = (self.broker.ltp(se, [stok]) or {}).get(stok)
        if not spot:
            raise RuntimeError(f"no {idx} spot price")
        band = spot * SCAN_PCT.get(idx, 6.0) / 100.0
        cand = [r for r in rows if r["expiry"] == exp.isoformat() and abs(r["strike"] - spot) <= band]
        exch = FNO[idx]
        px = self.ltps([(exch, r["token"]) for r in cand])
        busy = busy_tokens(today) if not PAPER else set()
        target, lo, hi = premium_target(spot)
        out = {}
        for opt in ("CE", "PE"):
            side = [r for r in cand if r["opt"] == opt and str(r["token"]) not in busy]
            if late:
                # the bot started after 9:25: rebuild the 9:25 price from the 1-minute candle that closed at 9:25
                near = sorted((r for r in side if 0.3 * target <= (px.get(str(r["token"])) or 0) <= 4 * target),
                              key=lambda r: abs(px[str(r["token"])] - target))[:8]
                prices = {}
                for r in near:
                    c = self.broker.candles(exch, r["token"], "ONE_MINUTE", at(today, PICK_AT) - dt.timedelta(minutes=1),
                                            at(today, PICK_AT))
                    bar = [x for x in c if x["t"] < at(today, PICK_AT)]
                    if bar:
                        prices[r["strike"]] = bar[-1]["c"]
            else:
                prices = {r["strike"]: px.get(str(r["token"])) for r in side}
            got = pick_side(prices, spot)
            if not got:
                inband = sorted(p for p in prices.values() if p)
                out[opt] = {"status": "SKIP", "expiry": exp.isoformat(),
                            "detail": f"no premium in {lo:.0f}-{hi:.0f} (target {target:.0f}) "
                                      f"({len(inband)} strikes priced; spot {spot:,.0f})"}
                continue
            strike, ref = got
            r = next(x for x in side if x["strike"] == strike)
            out[opt] = {"status": "WATCH", "expiry": exp.isoformat(), "strike": strike, "symbol": r["symbol"],
                        "token": str(r["token"]), "exch": exch, "lot": int(r.get("lot") or 0), "ref": round(ref, 2),
                        "trigger": tick(ref * TRIGGER_X), "spot": round(spot, 2),
                        "detail": f"spot {spot:,.0f}, target {target:.0f} ({lo:.0f}-{hi:.0f})"}
        return out

    # ---- entries 11:00-15:25
    def check_triggers(self, now):
        today = now.date()
        d = self.day(today)
        watch = [(idx, opt, s) for idx, ps in d["picks"].items() for opt, s in ps.items() if s.get("status") == "WATCH"]
        if not watch:
            return
        px = self.ltps([(s["exch"], s["token"]) for _, _, s in watch])
        for idx, opt, s in watch:
            ltp = px.get(s["token"])
            if ltp and ltp >= s["trigger"]:
                cap = buy_cap(s["trigger"])
                if cap and ltp > cap:
                    if not s.get("capped"):
                        s["capped"] = True
                        s["detail"] = (f"price {ltp:.2f} is {100 * (ltp / s['trigger'] - 1):.0f}% above the trigger; "
                                       f"buys only at or below {cap:.2f} (+{MAX_ABOVE_TRIGGER_PCT:g}%)")
                        self.say(f"{TAG}: {s['symbol']} {s['detail']}", loud=False)
                        self.write(PICKS_TAB, PICK_HEAD, pick_row(today.isoformat(), idx, opt, s, now))
                    continue
                why = mix_paused()
                if why:
                    if not s.get("mix_note"):
                        s["mix_note"] = True
                        self.say(f"⏸️ {TAG}: {s['symbol']} reached its trigger but is not bought: {why}.", loud=False)
                    continue
                self.buy(idx, opt, s, ltp, now)

    def buy(self, idx, opt, s, ltp, now):
        today = now.date()
        qty = LOTS * (s.get("lot") or 1)
        if PAPER:
            px, got = self.fill(s["exch"], s["token"], "BUY") or ltp, qty
        else:
            if s["token"] in busy_tokens(today):
                s.update(status="SKIP", detail="another live bot holds this strike")
                self.say(f"⚠️ {TAG}: {s['symbol']} not bought: another live bot holds it.", loud=True)
                return
            funds = self.broker.funds()
            if funds is not None and funds < qty * ltp * 1.2:
                s.update(status="SKIP", detail=f"funds {funds:,.0f} too low")
                self.say(f"⚠️ {TAG}: {s['symbol']} NOT bought: funds {inr(funds)} < cost {inr(qty * ltp)}.", loud=True)
                return
            px, got, prob = self.broker.trade(s["exch"], s["symbol"], s["token"], "BUY", qty,
                                              max_price=buy_cap(s["trigger"]))
            if not got and prob.startswith("price above"):
                log(f"{s['symbol']}: {prob}; still watching")      # moved above the cap: wait, no try counted
                return
            if got < qty:
                if got:
                    self.broker.trade(s["exch"], s["symbol"], s["token"], "SELL", got)
                s["tries"] = int(s.get("tries") or 0) + 1
                if s["tries"] >= 3:
                    s.update(status="SKIP", detail=f"buy failed 3 times ({prob})")
                self.say(f"❌ {TAG}: buy {s['symbol']} filled {got}/{qty} ({prob})"
                         f"{'; sold back' if got else ''}. {'Giving up for today.' if s['status'] == 'SKIP' else 'Trying again.'}",
                         loud=True)
                self.save(now)
                return
        if not px:
            return
        sl_pct = entry_sl_pct(px, s["trigger"])
        sl = tick(px * (1 - sl_pct / 100.0))
        p = {"id": f"{ID_PREFIX}-{today:%Y%m%d}-{idx}-{opt}", "mode": MODE, "index": idx, "opt": opt, "symbol": s["symbol"],
             "token": s["token"], "exch": s["exch"], "strike": s["strike"], "expiry": s["expiry"], "lots": LOTS,
             "qty": qty, "pick_date": today.isoformat(), "ref": s["ref"], "trigger": s["trigger"],
             "entry_time": now.isoformat(timespec="seconds"), "entry": round(px, 2), "sl": sl, "sl_pct": sl_pct, "last": round(px, 2),
             "status": "OPEN", "exit_on": next_trading_day(today).isoformat()}
        s.update(status="BOUGHT", detail=f"bought {px:.2f} at {now:%H:%M:%S}")
        self.st["positions"].append(p)
        if not PAPER and EXCHANGE_SL:
            self.place_exchange_sl(p)
        self.save(now)
        self.say(f"{TAG}: BOUGHT {p['symbol']} @ {px:.2f} ({LOTS} lot = {qty})\n"
                 f"{PICK_AT} price {s['ref']:.2f} x{TRIGGER_X} = trigger {s['trigger']:.2f} · SL {sl:.2f} ({sl_pct:g}%"
                 f"{' tighter: bought ' + format(100 * (px / s['trigger'] - 1), '.0f') + '% above the trigger' if sl_pct != SL_PCT else ''})\n"
                 + (f"Exit {p['exit_on']} from {EXIT_FROM}: {TRAIL_PCT:g}% off the high, else {EXIT_BY}" if TRAIL_PCT > 0
                    else f"Exit {p['exit_on']} at {EXIT_BY} (SL watched until then)"), loud=not PAPER)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(p))
        self.write(PICKS_TAB, PICK_HEAD, pick_row(today.isoformat(), idx, opt, s, now))

    # ---- exchange SL (live, same day only)
    def place_exchange_sl(self, p):
        limit = sl_limit(p["sl"])
        oid = self.broker.place(p["exch"], p["symbol"], p["token"], "SELL", p["qty"], price=limit,
                                ordertype="STOPLOSS_LIMIT", variety="STOPLOSS", trigger=p["sl"])
        if oid:
            p["sl_oid"] = oid
            log(f"exchange SL {p['symbol']} trigger {p['sl']} limit {limit} -> {oid}")
        else:
            self.say(f"⚠️ {TAG}: exchange SL for {p['symbol']} not accepted; the bot watches the SL itself.", loud=True)

    def sl_order_filled(self, p):
        """Live: True (and the position closed) when the resting SL order has filled."""
        oid = p.get("sl_oid")
        if not oid:
            return False
        info = self.broker.order_info(oid)
        st = self.broker.status_of(info)
        if st == "complete":
            p["sl_oid"] = None
            self.closed(p, self.broker.avg_of(info) or p["sl"], "SL (exchange order)")
            return True
        if st in ("rejected", "cancelled", "canceled"):
            p["sl_oid"] = None
        return False

    def sl_lapsed(self, p, now):
        """True when the resting SL is from an earlier day: it is a DAY order, so it has ended and AngelOne's order
        book (today's orders only) no longer lists it. It can't be cancelled and can't sell (21 Dec 2026)."""
        if p["pick_date"] >= now.date().isoformat():
            return False
        book = self.broker.order_book(fresh=True)
        return book is not None and self.broker.order_info(p["sl_oid"]) is None

    def cancel_exchange_sl(self, p, now):
        """Cancel the resting SL before another exit. False if it filled meanwhile (then the position is closed)."""
        oid = p.get("sl_oid")
        if not oid:
            return True
        if self.sl_lapsed(p, now):
            log(f"exchange SL {oid} for {p['symbol']} ended with its day")
            p["sl_oid"] = None
            return True
        info = self.broker.cancel_confirm(oid, "STOPLOSS")
        st = self.broker.status_of(info)
        if st == "complete":
            p["sl_oid"] = None
            self.closed(p, self.broker.avg_of(info) or p["sl"], "SL (exchange order)")
            return False
        if info is None:
            self.say(f"🚨 {TAG}: SL order {oid} for {p['symbol']} could not be cancelled; exit NOT sent (it could sell "
                     "twice). CHECK ANGELONE.", loud=True)
            return False
        p["sl_oid"] = None
        return True

    # ---- exits
    def sell(self, p, reason, now, ltp=None):
        if p["status"] != "OPEN":
            return
        if PAPER:
            px = self.fill(p["exch"], p["token"], "SELL") or ltp or p.get("last")
            self.closed(p, px, reason, now)
            return
        if not self.cancel_exchange_sl(p, now):
            return
        held = self.broker.cf_positions(p["exch"])
        own = p["qty"] - int(p.get("qty_sold") or 0)
        if held is not None:
            mine = held.get(str(p["token"]), 0) - others_cf(now.date()).get(str(p["token"]), 0)
            if mine < own:
                p["note"] = f"AngelOne showed {max(0, mine)}/{own} before the exit"
                own = max(0, mine)
        if own <= 0:
            if self.book_sheet_exit(p):
                return
            self.closed(p, ltp or p.get("last"), reason + " (not in AngelOne positions)", now)
            self.say(f"⚠️ {TAG}: {p['symbol']} was not in AngelOne's positions at exit; marked closed. CHECK ANGELONE.",
                     loud=True)
            return
        px, got, prob = self.broker.trade(p["exch"], p["symbol"], p["token"], "SELL", own)
        if got < own:
            p["sell_tries"] = int(p.get("sell_tries") or 0) + 1
            self.say(f"🚨 {TAG}: sell {p['symbol']} filled {got}/{own} ({prob}). Trying again. CHECK ANGELONE.", loud=True)
            if got:
                p["qty_sold"] = int(p.get("qty_sold") or 0) + got
            return
        self.closed(p, px or ltp or p.get("last"), reason, now)

    def book_sheet_exit(self, p):
        """A buy no longer at AngelOne, with its fill typed in the 'Hand exits' tab: book it at that price and date."""
        try:
            import hand_close as hc
        except Exception:
            return False
        px, day = hc.sheet_exit(BOT_NAME, p["symbol"], since=p["pick_date"], with_day=True) or (None, None)
        if not day:
            return False
        p["note"] = "; ".join(x for x in (p.get("note"), f"closed by hand @ {px:.2f} ('{hc.TAB}' sheet tab)") if x)
        p["hand_closed"] = True
        self.closed(p, px, hc.REASON, at(dt.date.fromisoformat(day), "15:30"))     # the tab has no exit time
        return True

    def closed(self, p, px, reason, now=None):
        now = now or now_ist()
        p.update(status="CLOSED", exit=r2(px), exit_time=now.isoformat(timespec="seconds"), exit_reason=reason, last=r2(px))
        gross, ch, net = money(p)
        d = self.day(now.date())
        d["realised"] = round(float(d.get("realised") or 0) + net, 2)
        self.st["positions"] = [x for x in self.st["positions"] if x["id"] != p["id"]]
        self.st["closed"].append(p)
        self.save(now)
        self.say(f"{TAG}: SOLD {p['symbol']} @ {p['exit']:.2f} ({reason})\nBought {p['entry']:.2f} on "
                 f"{p['pick_date']} · net {inr(net)} (gross {inr(gross)}, charges {inr(ch)})", loud=not PAPER)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(p))
        if not PAPER:
            try:
                import live_ledger   # LIVE trades also go to the 'Live P&L' tab (paper never does)
                live_ledger.record(BOT_NAME, f"{p['index']} {p['opt']} buy {p['symbol']}", p["qty"], gross, ch, reason,
                                   ref=f"{BOT_ID}-{p['id']}", when=now)
            except Exception as e:
                log(f"live ledger: {e}")

    def seed_high(self, p, now):
        """After a (re)start past 09:15 on the exit day: the high since 09:15 from 1-minute candles, and whether the
        trail or SL would already have hit while the bot was down."""
        today = now.date()
        c = self.broker.candles(p["exch"], p["token"], "ONE_MINUTE", at(today, EXIT_FROM), now)
        hi, missed = float(p.get("high") or 0), None
        for x in c:
            if x["t"] < at(today, EXIT_FROM) or x["t"] >= now.replace(second=0, microsecond=0):
                continue
            hi = max(hi, x["h"])
            if x["l"] <= p["sl"]:
                missed = missed or "SL"
            elif TRAIL_PCT > 0 and x["l"] <= hi * (1 - TRAIL_PCT / 100.0):
                missed = missed or f"TRAIL {TRAIL_PCT:.0f}% off high {hi:.2f}"
        p["high"] = hi or p.get("high")
        p["seeded"] = today.isoformat()
        return missed

    def sync_hand_close(self, now):
        """Live: buys the user sold by hand in the AngelOne app (hand_close.py, 10 Dec 2026) are booked at the user's
        fill (own resting SL cancelled first) and not bought again (the pick stays BOUGHT). Checked every
        HC_CHECK_EVERY seconds. Positions whose fill price is not known yet go in self._hc_hold: no order on them."""
        opn = [p for p in self.st["positions"] if p.get("status") == "OPEN"]
        if PAPER or not opn or self.broker is None:
            return
        try:
            import hand_close as hc
        except Exception as e:
            log(f"hand_close not available: {e}")
            return
        if not hc.due(self._hc_checked):
            return
        self._hc_checked = time.time()
        legs = [{"key": p["id"], "token": p["token"], "symbol": p["symbol"], "exch": p["exch"], "side": "BUY",
                 "qty": int(p["qty"]) - int(p.get("qty_sold") or 0), "product": PRODUCT,
                 "opened_at": p.get("entry_time"), "own_oids": [p.get("sl_oid")]} for p in opn]
        found = hc.check(BOT_ID, legs, hc.fetch_from(self.broker), now=now,
                         say=lambda t: self.say(f"{TAG}: {t}", loud=True))
        self._hc_hold = {f["key"] for f in found if f["action"] == "hold"}
        for f in found:
            if f["action"] != "closed":
                continue
            p = next((x for x in opn if x["id"] == f["key"]), None)
            if not p or not self.cancel_exchange_sl(p, now):     # SL filled (booked as SL) or could not be cancelled
                continue
            px = round(f["px"] or p.get("last") or p["entry"], 2)
            f["px"] = px
            p["note"] = "; ".join(x for x in (p.get("note"), f"closed by hand @ {px:.2f} ({f['src']})") if x)
            p["hand_closed"] = True
            hc.note_event(BOT_ID, p["symbol"], f["qty"], px, f["src"], now=now)
            self.say(f"{TAG}: " + hc.text(f), loud=True)
            self.closed(p, px, hc.REASON, now)

    def watch_parked_live(self, now):
        """PAPER mode: LIVE buys left open when the bot was switched to paper (it no longer sells them) are still
        watched, read-only. Once AngelOne shows one gone (sold by hand, or expired) and its exit price is known
        (trade book, the 'Hand exits' tab, the position book), it is booked: CLOSED in SAHI_BTST_Trades and a row in
        Live P&L (17 Dec 2026: the two 8 Dec LIVE buys stayed OPEN in the sheet after the switch on 9 Dec)."""
        if not PAPER or self.broker is None:
            return
        try:
            import hand_close as hc
        except Exception:
            return
        if not hc.due(getattr(self, "_parked_checked", 0.0)):
            return
        self._parked_checked = time.time()
        path = os.path.join(STATE_DIR, f"{BOT_ID}_state_live.json")
        st = _read_json(path)
        opn = [p for p in (st or {}).get("positions") or [] if p.get("status") == "OPEN"]
        if not opn or str(st.get("mode", "LIVE")).upper() != "LIVE":
            return
        legs = [{"key": p["id"], "token": p["token"], "symbol": p["symbol"], "exch": p["exch"], "side": "BUY",
                 "qty": int(p["qty"]) - int(p.get("qty_sold") or 0), "product": PRODUCT,
                 "opened_at": p.get("entry_time"), "own_oids": [p.get("sl_oid")]} for p in opn]
        say = lambda t: self.say(f"{TAG} (LIVE before the switch to paper): {t}", loud=True)
        found = hc.parked_found(BOT_ID, hc.check(BOT_ID, legs, hc.fetch_from(self.broker), now=now, say=say),
                                now=now, say=say)
        for f in found:
            p = next((x for x in opn if x["id"] == f["key"]), None)
            if not p:
                continue
            px = round(f["px"], 2)
            p.update(status="CLOSED", exit=px, exit_time=now.isoformat(timespec="seconds"), exit_reason=hc.REASON,
                     last=px, hand_closed=True,
                     note="; ".join(x for x in (p.get("note"), f"closed at AngelOne @ {px:.2f} ({f['src']})") if x))
            gross, ch, net = money(p)
            d = st.setdefault("days", {}).setdefault(now.date().isoformat(), {"realised": 0.0})
            d["realised"] = round(float(d.get("realised") or 0) + net, 2)
            st["positions"] = [x for x in st["positions"] if x["id"] != p["id"]]
            st.setdefault("closed", []).append(p)
            save_json(path, st)
            hc.note_event(BOT_ID, p["symbol"], f["qty"], px, f["src"], now=now)
            say(hc.text(f) + f" Booked: net {inr(net)} (gross {inr(gross)}, charges {inr(ch)}).")
            self.write(TRADES_TAB, TRADE_HEAD, trade_row(p))
            try:
                import live_ledger
                live_ledger.record(BOT_NAME, f"{p['index']} {p['opt']} buy {p['symbol']}", p["qty"], gross, ch,
                                   hc.REASON, ref=f"{BOT_ID}-{p['id']}", when=now)
            except Exception as e:
                log(f"live ledger: {e}")

    def manage_positions(self, now):
        today = now.date()
        self.watch_parked_live(now)
        self.sync_hand_close(now)
        opn = [p for p in self.st["positions"] if p["id"] not in self._hc_hold]
        if not opn:
            return
        px = self.ltps([(p["exch"], p["token"]) for p in opn])
        for p in opn:
            ltp = px.get(str(p["token"]))
            if ltp:
                p["last"] = round(ltp, 2)
            if not PAPER and p.get("sl_oid") and time.time() - self._sl_checked >= SL_CHECK_SECS:
                self._sl_checked = time.time()
                if self.sl_order_filled(p):
                    continue
            if p["pick_date"] == today.isoformat():
                if ltp and ltp <= p["sl"]:                       # same-day SL
                    self.sell(p, "SL", now, ltp)
                continue
            # exit day (or later, if the bot missed it)
            if now < at(today, EXIT_FROM) + dt.timedelta(seconds=EXIT_SETTLE_SECS):
                continue
            if today.isoformat() > p.get("exit_on", today.isoformat()):
                self.sell(p, f"LATE: exit day {p.get('exit_on')} was missed", now, ltp)
                continue
            if p.get("seeded") != today.isoformat() and now >= at(today, EXIT_FROM) + dt.timedelta(minutes=2):
                missed = self.seed_high(p, now)
                if missed:
                    self.sell(p, missed + " (while the bot was down)", now, ltp)
                    continue
            p["seeded"] = today.isoformat()
            why = exit_signal(p, ltp, now)
            if why:
                self.sell(p, why, now, ltp)

    # ---- records
    def save(self, now):
        save_json(STATE_FILE, self.st)
        self.export(now)

    def export(self, now):
        """state/sahi_btst_<yyyymmdd>.json for the hourly P&L message and the dashboard's intraday number."""
        today = now.date()
        legs = [{"symbol": p["symbol"], "token": p["token"], "exch": p["exch"], "qty": p["qty"], "side": "BUY",
                 "entry_price": p["entry"], "ltp": p.get("last"), "active": True} for p in self.st["positions"]]
        out = {"bot": BOT_ID, "name": BOT_NAME, "date": today.isoformat(), "paper": PAPER, "mode": MODE,
               "product": PRODUCT, "legs": legs,
               "realized_pnl": round(float((self.st["days"].get(today.isoformat()) or {}).get("realised") or 0), 2),
               "unrealized_pnl": round(sum(money(p)[2] for p in self.st["positions"]), 2),
               "updated": now.isoformat(timespec="seconds")}
        try:
            save_json(os.path.join(SHARED_STATE, f"{BOT_ID}_{today:%Y%m%d}.json"), out)
        except Exception as e:
            log(f"export failed: {e}")

    def daily_row(self, now):
        today = now.date().isoformat()
        d = self.day(now.date())
        picks = sum(1 for ps in d["picks"].values() for s in ps.values() if s.get("status") in ("WATCH", "BOUGHT"))
        bought = [p for p in self.st["positions"] + self.st["closed"] if p["pick_date"] == today]
        exited = [p for p in self.st["closed"] if str(p.get("exit_time", "")).startswith(today)]
        real_today = float(d.get("realised") or 0)
        real_total = sum(float(x.get("realised") or 0) for x in self.st["days"].values())
        open_p = sum(money(p)[2] for p in self.st["positions"])
        cap = sum(p["entry"] * p["qty"] for p in self.st["positions"])
        note = "; ".join(f"{p['index']} {p['opt']} {p['exit_reason']} {money(p)[2]:+,.0f}" for p in exited)
        return _clean([today, MODE, picks, len(bought), len(exited), len(self.st["positions"]), r2(real_today),
                       r2(open_p), r2(real_total), r2(real_total + open_p), r2(cap), LOTS, note[:300],
                       f"{now:%Y-%m-%d %H:%M}"])

    def maybe_daily(self, now, force=False):
        if force or self.last_daily is None or (now - self.last_daily).total_seconds() >= DAILY_EVERY * 60:
            self.last_daily = now
            self.save(now)                    # refresh the hourly P&L export with the latest prices
            self.write(DAILY_TAB, DAILY_HEAD, self.daily_row(now))
            for p in self.st["positions"]:
                self.write(TRADES_TAB, TRADE_HEAD, trade_row(p))

    # ---- one tick
    def step(self, now):
        today = now.date()
        self.retry_sheet()
        self.manage_positions(now)
        d = self.day(today)
        if not d.get("picked") and now >= at(today, PICK_AT) and now <= at(today, ENTRY_UNTIL):
            self.do_picks(now)
        if at(today, ENTRY_FROM) <= now <= at(today, ENTRY_UNTIL):
            self.check_triggers(now)
        if now > at(today, ENTRY_UNTIL) and not d.get("closed_picks"):
            d["closed_picks"] = True
            for idx, ps in d["picks"].items():
                for opt, s in ps.items():
                    if s.get("status") == "WATCH":
                        s.update(status="NO TRIGGER", detail=f"never reached {s['trigger']:.2f} by {ENTRY_UNTIL}")
                        self.write(PICKS_TAB, PICK_HEAD, pick_row(today.isoformat(), idx, opt, s, now))
            self.save(now)
        self.maybe_daily(now)


def run(broker=None, sheet="open", clock=now_ist, sleep=time.sleep):
    now = clock()
    today = now.date()
    if not ENABLED:
        log("SB_ENABLED=0: nothing to do")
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
    bot = Bot(broker, sheet)
    if reopen:
        bot.sheetq.reopen = open_sheet       # the sheet could not be opened at start (Google busy): try again later
    try:
        bot.master(today)                 # the scrip master download (once a day) happens before 9:25, not at it
    except Exception as e:
        log(f"scrip master not loaded yet: {e}")

    def _term(*_):
        bot.stopping = True
    try:
        signal.signal(signal.SIGTERM, _term)
    except Exception:
        pass
    opn = bot.st["positions"]
    log(f"start {MODE}, {LOTS} lot(s), {len(opn)} open: " + ", ".join(p["symbol"] for p in opn))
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
                tg(f"⚠️ {TAG}: repeated errors: {str(e)[:200]}", loud=True)
            sleep(min(30, 2 * errors))
        sleep(POLL)
    bot.maybe_daily(clock(), force=True)
    bot.save(clock())
    if bot.st["positions"] and clock() >= at(today, STOP_AT):
        tg(f"{TAG}: day done. Holding overnight: " + ", ".join(
            f"{p['symbol']} @ {p['entry']:.2f} (SL {p['sl']:.2f})" for p in bot.st["positions"]), loud=False)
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
