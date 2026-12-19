#!/usr/bin/env python3
"""
45 -> 21 DTE NIFTY monthly short strangle on AngelOne  --  PAPER by default (no orders); LIVE only when
S45_PAPER_MODE=0, which the "Bot settings (paper/live, lots)" workflow sets when LIVE is typed in its confirm box.

Strategy (Omm, YouTube B94U_N10-R8, made defensive: the user picked this version on 7 Dec 2026 from a variant
search on the user's 1-min data, 5 lots 2020-2026: Rs 19.74L net, max drawdown -Rs 3.23L, worst trade -Rs 1.75L,
no losing year; the base ATM straddle made Rs 19.23L with a -Rs 4.99L drawdown):
  * Instrument: NIFTY monthly options (the last expiry of each month in AngelOne's scrip master).
  * Entry: at 15:15 on the first trading day with 45 calendar days or fewer to a monthly expiry, sell 1 CE at the
    strike nearest spot x 1.03 and 1 PE at the strike nearest spot x 0.97 (50-point steps; S45_WIDTH_PCT=3) of that
    expiry. The entry credit (CE + PE premium) is recorded. If that day is missed (VM off, event day, funds short),
    the entry is taken at 15:15 on a later day while the expiry is still 38 days or more away; after that the cycle
    is skipped.
  * Stop: once a day at 15:15 (from the day after the entry), if the open loss is 1.5x the entry credit or more
    (CE + PE now >= 2.5x the credit; S45_SL_X=1.5), both legs are bought back and the bot waits for the next cycle.
  * Exit: buy back both legs at 15:15 on the first trading day with 21 calendar days or fewer to the expiry. If the
    bot was down then, it exits at once on its next run.
  * No profit target, no hedges, no IV-Rank filter. One strangle at a time, one per monthly cycle.
  * Size: S45_LOTS (default 1 lot). Margin about Rs 2.2L per lot (unhedged); AngelOne's own figure is used.
  * Key event days (market_events.event_on): no NEW strangle that day (it moves to the next day in the 45-38 DTE
    window). An open strangle is held and its 21-DTE exit still happens on an event day (positional, like MACD HA).
  * NSE holidays: nothing.

Orders: CARRYFORWARD (NRML), so AngelOne's 15:25 intraday square-off never touches them. Marketable LIMIT orders
re-priced after each confirmed cancel (angelone_broker.trade). Live entry: AngelOne's margin for both legs
(getMarginApi, CARRYFORWARD) is checked against the funds first; then the CE is sold, then the PE. If the second leg
cannot be sold, the first is bought back. Every exit order is sized from the bot's OWN quantity: the other positional
bots' live CARRYFORWARD holdings (MACD HA spread, SAHI BTST) are taken off AngelOne's net, and the bot never buys back
more than it sold. A strike that another live bot holds (Adaptive Strangle, MACD HA, SAHI BTST) is not used: the
nearest free strike 50 or 100 points away (same option type) is taken instead and the trade note says so.

Funds pre-check: on an entry day, from 09:30 the bot asks AngelOne for the margin of the strangle it would sell and
compares it with the funds. If they are short (paper too, as a heads-up) Telegram rings, so money can be added before
15:15. Live: at 15:15 the entry is skipped (tried again the next day in the window) if the funds are still short.

Runs from cron every 5 minutes 09:00-15:55 Mon-Fri (setup_vm_extras.sh, tag # STRANGLE-45-21) with flock
/tmp/strangle_45_21.lock. Each run is one short check and exits, so the VM's nightly stop and any restart lose
nothing: the open strangle lives in the state file and is checked against AngelOne's position book every morning.
AngelOne login is the shared session (ao_session.py); this bot never logs in or out by itself.

Output:
  * strangle_45_21/state/s45_state.json   the open strangle, closed trades, realised P&L by day, the last mark.
  * state/s45_<yyyymmdd>.json              today's legs for the hourly P&L message (repo-level state folder).
  * Google Sheet GSHEET_ID_V2: S45_Trades (one row per strangle), S45_Daily (one row per day).
  * Telegram: entry (with the margin needed), exit, funds short, skipped entries, event-day note, position mismatch.

Usage:  python3 strangle_45_21/strangle_45_21_bot.py           one check now (what cron runs)
        python3 strangle_45_21/strangle_45_21_bot.py plan      print the next entry / exit dates (scrip master only)
        python3 strangle_45_21/strangle_45_21_bot.py status    print the state file
"""
import datetime as dt
import json
import os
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


for _p in ("/etc/trade-config/config.env", os.path.join(HERE, "strangle_45_21.env")):
    _load_env(_p)


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


ENABLED = env("S45_ENABLED", "1").lower() not in ("0", "false", "no")
PAPER = env("S45_PAPER_MODE", "1").lower() not in ("0", "false", "no")
LOTS = int(env("S45_LOTS", "1"))
MODE = "PAPER" if PAPER else "LIVE"
TAG = f"📐 45-21 Strangle {MODE}"

ENTRY_DTE = int(env("S45_ENTRY_DTE", "45"))               # calendar days to the monthly expiry
ENTRY_MIN_DTE = int(env("S45_ENTRY_MIN_DTE", "38"))       # last chance for a missed entry
EXIT_DTE = int(env("S45_EXIT_DTE", "21"))
TRADE_TIME = env("S45_TRADE_TIME", "15:15")               # entry and exit
ENTRY_UNTIL = env("S45_ENTRY_UNTIL", "15:25")             # entry retries end (next day after that)
PRECHECK_FROM = env("S45_PRECHECK_FROM", "09:30")         # funds pre-check on an entry day
DAY_FROM = env("S45_DAY_FROM", "09:15")
CATCHUP_FROM = env("S45_CATCHUP_FROM", "09:20")           # a missed exit is done from here
LAST_RUN = env("S45_LAST_RUN", "15:40")                   # after this the bot does nothing (AngelOne logout 15:45)
STRIKE_STEP = int(env("S45_STRIKE_STEP", "50"))
WIDTH_PCT = float(env("S45_WIDTH_PCT", "3"))              # CE at spot x (1 + 3%), PE at spot x (1 - 3%)
SL_X = float(env("S45_SL_X", "1.5"))                      # close when the open loss >= 1.5 x the entry credit (0 = off)
MAX_ENTRY_TRIES = int(env("S45_MAX_ENTRY_TRIES", "3"))    # failed live entries per day before waiting for tomorrow
FUNDS_BUFFER = float(env("S45_FUNDS_BUFFER", "1.05"))     # funds must cover margin x this
SKIP_EVENT_DAYS = env("S45_SKIP_EVENT_DAYS", env("SKIP_EVENT_DAYS", "1")).lower() not in ("0", "false", "no")
MARGIN_PER_LOT_EST = float(env("S45_MARGIN_PER_LOT_EST", "220000"))   # used only when AngelOne's API gives nothing

STATE_DIR = env("S45_STATE_DIR", os.path.join(HERE, "state"))
STATE_FILE = os.path.join(STATE_DIR, "s45_state.json")
SHARED_STATE = env("S45_SHARED_STATE_DIR", os.path.join(REPO, "state"))   # scrip master cache + hourly P&L export
MACD_STATE = env("S45_MACD_STATE", os.path.join(REPO, "macd_ha", "state", "macd_ha_state.json"))
SAHI_STATE = env("S45_SAHI_STATE", os.path.join(REPO, "sahi_btst", "state", "sahi_btst_state.json"))
B62_STATE = env("S45_B62_STATE", os.path.join(REPO, "btst625", "state", "btst625_state.json"))
SHEET_ID = env("S45_GSHEET_ID", env("GSHEET_ID_V2"))
SA_FILE = env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
if not os.path.isabs(SA_FILE):
    SA_FILE = os.path.join(REPO, SA_FILE)

SPOT_EXCH, SPOT_TOKEN, FNO = "NSE", "99926000", "NFO"
PRODUCT = "CARRYFORWARD"

# charges (AngelOne F&O options): Rs 20 per order, STT on sell premium, exchange, SEBI, stamp on buy, GST
BROKERAGE = float(env("S45_BROKERAGE_PER_ORDER", "20"))
STT_SELL = float(env("S45_STT_SELL_PCT", env("STT_SELL_PCT", "0.0015")))
EXCH_PCT = float(env("S45_EXCHANGE_PCT", "0.0003503"))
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


def event_today(day):
    """Description of today's key market event (market_events.py at the repo root), or None."""
    try:
        import market_events
        return market_events.event_on(day)
    except ImportError:
        return None
    except Exception as e:
        log(f"market_events check failed: {e}")
        return None


def monthly_expiries(options):
    """The monthly expiry of each month = the last expiry date in that month."""
    by_month = {}
    for r in options:
        d = dt.date.fromisoformat(r["expiry"])
        k = (d.year, d.month)
        by_month[k] = max(by_month.get(k, d), d)
    return sorted(by_month.values())


def first_day_at_or_below(expiry, dte, start):
    """First trading day from `start` on with (expiry - day) <= dte calendar days."""
    d = max(start, expiry - dt.timedelta(days=dte))
    while not is_trading_day(d) and d <= expiry:
        d += dt.timedelta(days=1)
    return d


def exit_day(expiry, opened):
    """First trading day after the entry day with 21 calendar days or fewer to the expiry."""
    return first_day_at_or_below(expiry, EXIT_DTE, opened + dt.timedelta(days=1))


def entry_expiry(today, monthlies, traded):
    """The monthly expiry the strangle should be sold in today (38-45 calendar days away, not traded yet), or None."""
    for e in monthlies:
        dte = (e - today).days
        if ENTRY_MIN_DTE <= dte <= ENTRY_DTE and e.isoformat() not in traded:
            return e
    return None


def next_entry(today, monthlies, traded):
    """(expiry, first entry day) of the next cycle that has not started yet (for the plan / daily row)."""
    for e in monthlies:
        if e.isoformat() in traded or (e - today).days < ENTRY_MIN_DTE:
            continue
        return e, first_day_at_or_below(e, ENTRY_DTE, today)
    return None, None


def nearest(x):
    return int(round(x / STRIKE_STEP) * STRIKE_STEP)


def target_strikes(spot):
    """(CE strike, PE strike): nearest spot x (1 + width) and spot x (1 - width)."""
    return nearest(spot * (1 + WIDTH_PCT / 100.0)), nearest(spot * (1 - WIDTH_PCT / 100.0))


def stop_hit(pos):
    """True when the open loss (premium only, before charges) is SL_X times the entry credit or more."""
    if SL_X <= 0:
        return False
    credit = (pos["ce"]["entry"] or 0) + (pos["pe"]["entry"] or 0)
    now_px = (pos["ce"].get("last") or pos["ce"]["entry"] or 0) + (pos["pe"].get("last") or pos["pe"]["entry"] or 0)
    return credit > 0 and now_px - credit >= SL_X * credit


# ------------------------------------------------------------------ money
def leg_charges(qty, sell_px, buy_px):
    """Charges of one short leg: the sell order and (if closed) the buy-back order."""
    total = 0.0
    for side, px in (("SELL", sell_px), ("BUY", buy_px)):
        if px is None:
            continue
        value = qty * px
        exch_fee = value * EXCH_PCT
        sebi = value * SEBI_PCT
        total += BROKERAGE + exch_fee + sebi + GST * (BROKERAGE + exch_fee + sebi)
        total += value * STT_SELL if side == "SELL" else value * STAMP_BUY
    return total


def strangle_money(pos):
    """(gross, charges, net) of the strangle: closed legs at their exit, open legs at their last price."""
    gross = ch = 0.0
    for leg in (pos["ce"], pos["pe"]):
        q = int(leg.get("qty") or 0)
        if not q:
            continue
        px = leg["exit"] if leg.get("exit") is not None else leg.get("last", leg["entry"])
        gross += (leg["entry"] - px) * q
        ch += leg_charges(q, leg["entry"], leg.get("exit"))
    return gross, ch, gross - ch


def open_pnl(state):
    pos = (state or {}).get("position")
    return round(strangle_money(pos)[2], 2) if pos else 0.0


# ------------------------------------------------------------------ other bots on the same AngelOne account
def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def others_cf():
    """{token: signed net qty} the other positional bots hold LIVE in CARRYFORWARD on NFO: the MACD HA spread
    (short -qty, hedge +qty) and SAHI BTST (buys +qty). Taken off AngelOne's net before this bot sizes an exit."""
    out = {}
    st = _read_json(MACD_STATE) or {}
    pos = st.get("position") if str(st.get("mode", "PAPER")).upper() == "LIVE" else None
    if pos:
        for leg, sign in ((pos.get("short") or {}, -1), (pos.get("hedge") or {}, 1)):
            if leg.get("token") is not None and leg.get("exit") is None:    # a leg closed by hand is gone
                out[str(leg["token"])] = out.get(str(leg["token"]), 0) + sign * int(pos.get("qty") or 0)
    for path in (SAHI_STATE, B62_STATE):      # SAHI BTST and 62.5 BTST (same engine) CARRYFORWARD buys
        st = _read_json(path) or {}
        if str(st.get("mode", "PAPER")).upper() == "LIVE":
            for p in st.get("positions") or []:
                if p.get("exch", FNO) == FNO:
                    q = int(p.get("qty") or 0) - int(p.get("qty_sold") or 0)
                    out[str(p["token"])] = out.get(str(p["token"]), 0) + q
    return out


def busy_tokens(today):
    """Tokens a LIVE position of another bot sits on (MACD HA, SAHI BTST and the Adaptive Strangle, which closes by
    AngelOne's net per symbol). The strangle never sells one of them."""
    out = {t for t, q in others_cf().items() if q}
    try:
        import angelone_broker as ab
        out |= set(ab.others_symbols(today, "strangle_45_21", SHARED_STATE))
    except Exception:
        pass
    return out


# ------------------------------------------------------------------ AngelOne
def make_broker():
    import angelone_broker as ab

    class S45Broker(ab.AngelBroker):
        """The shared AngelOne helper with CARRYFORWARD (NRML) orders and margin, plus the CARRYFORWARD position book."""
        PRODUCT = PRODUCT

        def login(self):
            import ao_session
            if ao_session.SHARED:
                self.smart = ao_session.connect("strangle_45_21", log=self.log, timeout=15)
                return
            super().login()

        def cf_positions(self):
            """Net CARRYFORWARD quantity per NFO token (all bots), or None if unreadable."""
            for i in range(3):
                res = self._call("position")
                if isinstance(res, dict) and res.get("status"):
                    out = {}
                    for p in res.get("data") or []:
                        if p.get("exchange") != FNO or str(p.get("producttype") or "").upper() not in ("CARRYFORWARD", "NRML"):
                            continue
                        t = str(p.get("symboltoken"))
                        out[t] = out.get(t, 0) + int(float(p.get("netqty") or 0))
                    return out
                time.sleep(1 + i)
            return None

    return S45Broker(log=log, alert=lambda m: tg(f"{TAG}: {m}", loud=True))


# ------------------------------------------------------------------ Google Sheet
TRADE_HEAD = ["Trade id", "Mode", "Expiry", "Lots", "Qty", "Opened", "DTE at entry", "Spot at entry", "Strikes",
              "CE symbol", "CE sold", "PE symbol", "PE sold", "Credit per unit", "Credit ₹", "Stop at CE+PE", "Margin ₹",
              "Margin source", "Funds at entry ₹", "Status", "Closed", "DTE at exit", "CE bought back",
              "PE bought back", "Exit reason", "Gross P&L ₹", "Charges ₹", "Net P&L ₹", "Days held", "CE last",
              "PE last", "Note"]
DAILY_HEAD = ["Date", "Mode", "Position", "Expiry", "DTE", "Spot", "CE last", "PE last", "Open P&L ₹",
              "Realised today ₹", "Realised total ₹", "Total P&L ₹", "Margin ₹", "Funds ₹", "Lots", "Next step",
              "Note", "Updated (IST)"]
TRADES_TAB, DAILY_TAB = "S45_Trades", "S45_Daily"


def _clean(vals):
    return ["" if v is None else v for v in vals]


def trade_row(p):
    gross, ch, net = strangle_money(p)
    closed = p.get("closed_at") is not None
    held, dte_exit = "", ""
    try:
        end = dt.datetime.fromisoformat(p["closed_at"]) if closed else now_ist()
        held = (end.date() - dt.datetime.fromisoformat(p["opened_at"]).date()).days
        if closed:
            dte_exit = (dt.date.fromisoformat(p["expiry"]) - end.date()).days
    except Exception:
        pass
    ce, pe = p["ce"], p["pe"]
    credit = (ce["entry"] or 0) + (pe["entry"] or 0)
    return _clean([p["id"], p.get("mode", MODE), p["expiry"], p["lots"], p["qty"], p["opened_at"][:16].replace("T", " "),
                   p.get("dte_entry"), r2(p.get("spot")), p.get("strike"), ce["symbol"], r2(ce["entry"]), pe["symbol"],
                   r2(pe["entry"]), r2(credit), r2(credit * p["qty"]),
                   r2((1 + SL_X) * credit) if SL_X > 0 else "", r2(p.get("margin")), p.get("margin_src", ""),
                   r2(p.get("funds")), "CLOSED" if closed else p.get("status", "OPEN"),
                   p["closed_at"][:16].replace("T", " ") if closed else "", dte_exit, r2(ce.get("exit")),
                   r2(pe.get("exit")), p.get("reason", ""), r2(gross), r2(ch), r2(net), held, r2(ce.get("last")),
                   r2(pe.get("last")), p.get("note", "")])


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
    return {"mode": MODE, "position": None, "closed": [], "days": {}, "mark": None, "traded": [], "notes": {},
            "entry_tries": {}, "precheck": {}}


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, default=str)
    os.replace(tmp, path)


def load_state():
    """The state of the CURRENT mode. On a paper <-> live switch the old mode's file is parked as
    s45_state_<mode>.json and the new mode's parked file (if any) comes back."""
    st = _read_json(STATE_FILE)
    if st and st.get("mode", MODE) != MODE:
        old = st.get("mode")
        save_json(os.path.join(STATE_DIR, f"s45_state_{old.lower()}.json"), st)
        if old == "LIVE" and st.get("position"):
            p = st["position"]
            tg(f"🚨 {TAG}: the bot is now PAPER but the LIVE strangle {p['ce']['symbol']} / {p['pe']['symbol']} is "
               "still open at AngelOne. The bot no longer manages it: close it by hand or switch back to live.", loud=True)
        st = _read_json(os.path.join(STATE_DIR, f"s45_state_{MODE.lower()}.json"))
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
    def __init__(self, now, broker, sheet, master_loader=None, events=event_today):
        self.now = now
        self.today = now.date()
        self.broker = broker
        self.sheet = sheet
        self.sheetq = sheet_sync.SheetQueue(os.path.join(STATE_DIR, "sheet_pending.json"), get=lambda: self.sheet,
                                            set_sheet=lambda sh: setattr(self, "sheet", sh), log=log)
        self.st = load_state()
        self.master_loader = master_loader
        self.events = events
        self.options = None
        self.lot = None
        self.spot = None
        self.funds_now = None
        self.next_step = ""

    # ---- data
    def master(self):
        if self.options is None:
            if self.master_loader:
                m = self.master_loader(self.today)
            else:
                import angelone_broker as ab
                m = ab.load_index_master(self.today, SHARED_STATE, log=log)
            self.options = [r for r in m.get("options", []) if r.get("name") == "NIFTY" and r.get("exch") == FNO]
            self.lot = next((r["lot"] for r in self.options if r.get("lot")), 65)
        return self.options

    def contract(self, expiry, strike, opt):
        for r in self.master():
            if r["expiry"] == expiry and r["opt"] == opt and abs(r["strike"] - strike) < 0.01:
                return r
        return None

    def quote(self, token):
        q = self.broker.full(FNO, token) or {}
        if not q.get("ltp"):
            q["ltp"] = (self.broker.ltp(FNO, [token]) or {}).get(str(token), 0.0)
        return q

    def fill(self, token, side):
        """Paper fill: buy at the best ask, sell at the best bid; LTP when there is no depth."""
        q = self.quote(token)
        px = q.get("ask") if side == "BUY" else q.get("bid")
        return round(px if px and px > 0 else q.get("ltp") or 0.0, 2) or None

    def get_spot(self):
        if self.spot is None:
            self.spot = (self.broker.ltp(SPOT_EXCH, [SPOT_TOKEN]) or {}).get(SPOT_TOKEN)
        return self.spot

    def say(self, text, loud=None):
        log(text.replace("\n", " | "))
        tg(text, loud=loud)

    def once(self, key):
        """True the first time `key` is seen (Telegram notes that should go out once)."""
        if self.st["notes"].get(key):
            return False
        self.st["notes"][key] = self.now.isoformat(timespec="seconds")
        return True

    def write(self, tab, head, row):
        """Upsert one row; a row Google refuses (429 busy, ...) is kept on disk and resent by retry_sheet()
        (sheet_sync.py, 17 Dec 2026: before, it was dropped until the next write of that row, often at day end)."""
        if self.sheet or self.sheetq.reopen:
            self.sheetq.write(tab, head, row)

    def retry_sheet(self):
        self.sheetq.retry()

    # ---- strike + margin
    def pick_strike(self, expiry, spot):
        """(label, ce, pe, note): CE nearest spot x 1.03, PE nearest spot x 0.97; a strike another live bot holds is
        swapped for the nearest free one 50 / 100 points away (same option type)."""
        busy = busy_tokens(self.today) if not PAPER else set()
        out, notes = {}, []
        for opt, base in zip(("CE", "PE"), target_strikes(spot)):
            for k in sorted({base + i * STRIKE_STEP for i in (0, -1, 1, -2, 2)}, key=lambda x: (abs(x - base), x)):
                c = self.contract(expiry, k, opt)
                if c and str(c["token"]) not in busy:
                    out[opt] = c
                    if k != base:
                        notes.append(f"{opt} {base} is held by another live bot: used {k}")
                    break
        if len(out) < 2:
            return None, None, None, ""
        label = f"{out['CE']['strike']:.0f} CE / {out['PE']['strike']:.0f} PE"
        return label, out["CE"], out["PE"], "; ".join(notes)

    def margin_for(self, ce, pe, qty):
        v = self.broker.margin([(FNO, ce["token"], qty, "SELL"), (FNO, pe["token"], qty, "SELL")])
        if v:
            return float(v), "AngelOne API"
        return MARGIN_PER_LOT_EST * qty / max(1, (ce.get("lot") or self.lot or 65)), "estimate"

    def funds(self):
        if self.funds_now is None:
            try:
                self.funds_now = self.broker.funds()
            except Exception:
                self.funds_now = None
        return self.funds_now

    # ---- funds pre-check (entry days, from 09:30)
    def precheck(self, expiry):
        key = self.today.isoformat()
        if self.st["precheck"].get(key):
            return
        spot = self.get_spot()
        if not spot:
            return
        k, ce, pe, _ = self.pick_strike(expiry.isoformat(), spot)
        if not ce:
            return
        qty = LOTS * (ce.get("lot") or self.lot)
        margin, src = self.margin_for(ce, pe, qty)
        funds = self.funds()
        short = funds is not None and margin * FUNDS_BUFFER > funds
        self.st["precheck"][key] = {"margin": round(margin, 0), "src": src, "funds": funds, "short": short,
                                    "strikes": k, "time": self.now.isoformat(timespec="seconds")}
        dte = (expiry - self.today).days
        if short:
            self.say(f"⚠️ {TAG}: FUNDS SHORT for today's 15:15 entry. Strangle {k} {expiry:%d %b} ({LOTS} lot = {qty}) "
                     f"needs {inr(margin)} margin ({src}); AngelOne funds {inr(funds)}. "
                     + ("Add funds before 15:15 or the entry waits for tomorrow." if not PAPER else
                        "Paper mode: no real order, this is a heads-up for going live."), loud=True)
        else:
            self.say(f"{TAG}: entry today at 15:15: sell NIFTY {expiry:%d %b} strangle {WIDTH_PCT:g}% out ({dte} days to expiry, "
                     f"about {k} now). Margin {inr(margin)} ({src}), funds {inr(funds)}: OK.", loud=False)

    # ---- open
    def open_strangle(self, expiry):
        _why = mix_paused("strangle_45_21")
        if _why:
            _k = f"mix {self.today}"
            if not self.st["notes"].get(_k):
                self.st["notes"][_k] = True
                self.say(f"⏸️ {TAG}: no new position: {_why}.")
            return False
        today, exp = self.today, expiry.isoformat()
        tries = self.st["entry_tries"].get(today.isoformat(), 0)
        if tries >= MAX_ENTRY_TRIES:
            return False
        spot = self.get_spot()
        if not spot:
            log("no NIFTY spot price; entry waits for the next run")
            return False
        k, ce, pe, note = self.pick_strike(exp, spot)
        if not ce:
            self.st["entry_tries"][today.isoformat()] = tries + 1
            self.say(f"⚠️ {TAG}: no free CE+PE contract near {target_strikes(spot)} for {exp} in AngelOne's scrip master; "
                     "trying again next run.")
            return False
        qty = LOTS * (ce.get("lot") or self.lot)
        margin, msrc = self.margin_for(ce, pe, qty)
        funds = self.funds()
        if funds is not None and margin * FUNDS_BUFFER > funds:
            if not PAPER:
                self.st["entry_tries"][today.isoformat()] = MAX_ENTRY_TRIES
                last = (expiry - today).days <= ENTRY_MIN_DTE
                self.say(f"⚠️ {TAG}: strangle NOT sold: margin {inr(margin)} ({msrc}) is more than the funds "
                         f"{inr(funds)}. " + ("This was the last day for this cycle: it is skipped." if last else
                                              "Trying again tomorrow at 15:15."), loud=True)
                return False
            note = (note + "; " if note else "") + f"paper: funds {funds:,.0f} < margin {margin:,.0f}"
        pos = {"id": f"S45-{exp}", "mode": MODE, "status": "OPENING", "expiry": exp, "lots": LOTS, "qty": qty,
               "opened_at": self.now.isoformat(timespec="seconds"), "dte_entry": (expiry - today).days, "spot": spot,
               "strike": k, "margin": round(margin, 0), "margin_src": msrc, "funds": funds, "note": note,
               "ce": {"symbol": ce["symbol"], "token": str(ce["token"]), "strike": ce["strike"], "entry": None, "qty": 0},
               "pe": {"symbol": pe["symbol"], "token": str(pe["token"]), "strike": pe["strike"], "entry": None, "qty": 0}}
        self.st["position"] = pos
        self.save()
        return self.complete_entry()

    def complete_entry(self):
        """Sell whatever part of the strangle is not sold yet (also after a crash mid-entry)."""
        pos = self.st["position"]
        q = pos["qty"]
        for name in ("ce", "pe"):
            leg = pos[name]
            rem = q - int(leg.get("qty") or 0)
            if rem <= 0:
                continue
            if PAPER:
                px, got, prob = self.fill(leg["token"], "SELL"), rem, ""
                if not px:
                    got, prob = 0, "no price"
            else:
                px, got, prob = self.broker.trade(FNO, leg["symbol"], leg["token"], "SELL", rem)
            if got:
                old = int(leg.get("qty") or 0)
                leg["entry"] = round(((leg["entry"] or 0) * old + px * got) / (old + got), 2)
                leg["qty"] = old + got
                leg["last"] = leg["entry"]
                self.save()
            if got < rem:
                tries = self.st["entry_tries"].get(self.today.isoformat(), 0) + 1
                self.st["entry_tries"][self.today.isoformat()] = tries
                if tries >= MAX_ENTRY_TRIES or self.now > at(self.today, ENTRY_UNTIL):
                    self.unwind_entry(f"{leg['symbol']} sold {leg['qty']}/{q} ({prob})")
                else:
                    self.say(f"❌ {TAG}: sell {leg['symbol']} filled {got}/{rem} ({prob}); the rest is tried again "
                             "next run.", loud=True)
                    self.save()
                return False
        pos["status"] = "OPEN"
        note = ""
        if not PAPER:
            held = self.broker.cf_positions()
            if held is not None:
                oth = others_cf()
                mine = {n: -(held.get(pos[n]["token"], 0) - oth.get(pos[n]["token"], 0)) for n in ("ce", "pe")}
                if any(mine[n] < q for n in mine):
                    note = f"AngelOne shows CE {mine['ce']}/{q}, PE {mine['pe']}/{q} short after the entry"
                    pos["note"] = (pos.get("note", "") + "; " + note).strip("; ")
        ce, pe = pos["ce"], pos["pe"]
        credit = ce["entry"] + pe["entry"]
        exp = dt.date.fromisoformat(pos["expiry"])
        out_day = exit_day(exp, self.today)
        pos["exit_on"] = out_day.isoformat()
        self.st["traded"].append(pos["expiry"])
        self.say(f"{TAG}: STRANGLE SOLD\n"
                 f"Sell {ce['symbol']} @ {ce['entry']:.2f} + {pe['symbol']} @ {pe['entry']:.2f} ({LOTS} lot = {q})\n"
                 f"Credit {credit:.2f} per unit = {inr(credit * q)} · spot {pos['spot']:,.1f} · expiry {exp:%d %b} "
                 f"({pos['dte_entry']} days)\n"
                 f"Margin needed: Rs {pos['margin']:,.0f} ({pos['margin_src']}) · funds {inr(pos.get('funds'))}\n"
                 f"Exit: {out_day:%a %d %b} at {TRADE_TIME} (21 days to expiry). Stop: checked daily at {TRADE_TIME}, "
                 f"closes if the loss reaches {SL_X:g}x the credit ({inr(SL_X * credit * q)}, CE+PE at "
                 f"{(1 + SL_X) * credit:.2f}). No target."
                 + (f"\nNote: {pos['note']}" if pos.get("note") else ""), loud=not PAPER or bool(note))
        if note:
            self.say(f"🚨 {TAG}: {note}. CHECK ANGELONE.", loud=True)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))
        self.save()
        return True

    def unwind_entry(self, why):
        """The strangle could not be completed: buy back what was sold and stay flat (the cycle may retry tomorrow)."""
        pos = self.st["position"]
        left = []
        for name in ("ce", "pe"):
            leg = pos[name]
            q = int(leg.get("qty") or 0)
            if not q:
                continue
            if PAPER:
                got = q
            else:
                _, got, prob = self.broker.trade(FNO, leg["symbol"], leg["token"], "BUY", q)
            if got < q:
                left.append(f"{leg['symbol']} {q - got}")
        self.st["position"] = None
        self.save()
        self.say(f"❌ {TAG}: strangle NOT opened ({why})."
                 + (f" Could NOT buy back: {', '.join(left)}. CHECK ANGELONE." if left else
                    " What was sold has been bought back. Trying again tomorrow at 15:15 if still 38+ days to expiry."),
                 loud=True)

    # ---- close
    def close_strangle(self, reason):
        pos = self.st["position"]
        pos["status"] = "CLOSING"
        pos.setdefault("reason", reason)
        oth = others_cf() if not PAPER else {}
        held = self.broker.cf_positions() if not PAPER else None
        problems = []
        for name in ("ce", "pe"):
            leg = pos[name]
            if leg.get("exit") is not None:
                continue
            own = int(leg.get("qty") or 0) - int(leg.get("qty_closed") or 0)
            if PAPER:
                px, got = self.fill(leg["token"], "BUY") or leg.get("last"), own
                leg["exit"], leg["qty_closed"] = px, int(leg.get("qty") or 0)
                continue
            if held is not None:
                mine = -(held.get(leg["token"], 0) - oth.get(leg["token"], 0))
                if mine < own:
                    pos["note"] = (pos.get("note", "") + f"; AngelOne showed {leg['symbol']} {max(0, mine)}/{own} "
                                   "short before the exit").strip("; ")
                    own = max(0, mine)
            if own <= 0:
                leg["exit"] = self.quote(leg["token"]).get("ltp") or leg.get("last")
                leg["qty_closed"] = int(leg.get("qty") or 0)
                problems.append(f"{leg['symbol']} was not short at AngelOne (booked at {leg['exit']})")
                continue
            px, got, prob = self.broker.trade(FNO, leg["symbol"], leg["token"], "BUY", own)
            if got:
                done = int(leg.get("qty_closed") or 0)
                leg["exit_sum"] = float(leg.get("exit_sum") or 0) + px * got
                leg["qty_closed"] = done + got
            if leg["qty_closed"] >= int(leg.get("qty") or 0):
                leg["exit"] = round(leg["exit_sum"] / max(1, leg["qty_closed"]), 2) if leg.get("exit_sum") else (px or leg.get("last"))
            else:
                problems.append(f"buy-back {leg['symbol']} filled {got}/{own} ({prob})")
        if any(pos[n].get("exit") is None for n in ("ce", "pe")):
            self.save()
            self.say(f"🚨 {TAG}: exit not complete: {'; '.join(problems)}. Trying again next run. CHECK ANGELONE.",
                     loud=True)
            return False
        pos["closed_at"] = self.now.isoformat(timespec="seconds")
        pos["reason"] = pos.get("reason") or reason
        pos["status"] = "CLOSED"
        gross, ch, net = strangle_money(pos)
        day = self.st["days"].setdefault(self.today.isoformat(), {"realised": 0.0})
        day["realised"] = round(float(day.get("realised") or 0) + net, 2)
        self.st["closed"].append(pos)
        self.st["position"] = None
        ce, pe = pos["ce"], pos["pe"]
        self.say(f"{TAG}: STRANGLE CLOSED ({reason})\n"
                 f"Buy back {ce['symbol']} @ {ce['exit']:.2f} (sold {ce['entry']:.2f}) · {pe['symbol']} @ "
                 f"{pe['exit']:.2f} (sold {pe['entry']:.2f})\n"
                 f"Net P&L {inr(net)} (gross {inr(gross)}, charges {inr(ch)})"
                 + (f"\nNote: {'; '.join(problems)}" if problems else ""), loud=not PAPER or bool(problems))
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))
        if not PAPER:
            try:
                import live_ledger   # LIVE trades also go to the 'Live P&L' tab (paper never does)
                live_ledger.record("45-21 DTE strangle", f"NIFTY {pos['strike']} strangle {pos['expiry']}",
                                   pos["qty"], gross, ch, reason, ref=f"s45-{pos['opened_at']}-{pos['ce']['symbol']}")
            except Exception as e:
                log(f"live ledger: {e}")
        return True

    # ---- morning check against AngelOne (live)
    def reconcile(self):
        pos = self.st["position"]
        if PAPER or not pos or pos.get("status") != "OPEN" or self.now < at(self.today, CATCHUP_FROM):
            return
        key = f"reconcile {self.today}"
        if self.st["notes"].get(key):
            return
        held = self.broker.cf_positions()
        if held is None:
            return
        self.st["notes"][key] = True
        oth = others_cf()
        bad = []
        for n in ("ce", "pe"):
            leg = pos[n]
            mine = -(held.get(leg["token"], 0) - oth.get(leg["token"], 0))
            if mine != int(leg.get("qty") or 0):
                bad.append(f"{leg['symbol']}: bot {leg['qty']} short, AngelOne {mine}")
        if bad:
            self.say(f"🚨 {TAG}: AngelOne's positions do not match the open strangle ({'; '.join(bad)}). The bot will "
                     "still buy back only what is really short at the exit. CHECK ANGELONE.", loud=True)

    def sync_hand_close(self):
        """Live: did the user buy back a leg (or both) by hand in the AngelOne app? (hand_close.py, 10 Dec 2026)
        A leg closed by hand is booked at the user's fill and never bought again; the other leg stays on and keeps
        its exit day. Both gone -> the strangle is closed (sheet row, Live P&L) and the cycle is not re-sold.
        Returns True when the bot must place no order this run (a leg is gone but its price is not known yet)."""
        pos = self.st["position"]
        if PAPER or not pos or pos.get("status") != "OPEN" or self.broker is None:
            return False
        try:
            import hand_close as hc
        except Exception as e:
            log(f"hand_close not available: {e}")
            return False
        legs = [{"key": n, "token": pos[n]["token"], "symbol": pos[n]["symbol"], "exch": FNO, "side": "SELL",
                 "qty": int(pos[n].get("qty") or 0) - int(pos[n].get("qty_closed") or 0), "product": PRODUCT,
                 "opened_at": pos["opened_at"]}
                for n in ("ce", "pe") if pos[n].get("exit") is None and int(pos[n].get("qty") or 0)]
        found = hc.check("strangle_45_21", legs, hc.fetch_from(self.broker), now=self.now,
                         say=lambda t: self.say(f"{TAG}: {t}", loud=True))
        if any(f["action"] == "hold" for f in found):
            return True
        if not found:
            return False
        for f in found:
            leg = pos[f["key"]]
            px = round(f["px"] or self.quote(leg["token"]).get("ltp") or leg.get("last") or leg["entry"], 2)
            f["px"] = px
            leg.update(exit=px, last=px, qty_closed=int(leg.get("qty") or 0), hand_closed=True, exit_src=f["src"])
            hc.note_event("strangle_45_21", leg["symbol"], f["qty"], px, f["src"], now=self.now)
            pos["note"] = "; ".join(x for x in (pos.get("note"), f"{leg['symbol']} closed by hand @ {px:.2f} ({f['src']})") if x)
        self.say(f"{TAG}:\n" + "\n".join(hc.text(f) for f in found), loud=True)
        if all(pos[n].get("exit") is not None for n in ("ce", "pe")):
            self.close_strangle(hc.REASON)
        else:
            other = next(n for n in ("ce", "pe") if pos[n].get("exit") is None)
            self.say(f"{TAG}: {pos[other]['symbol']} is still short and stays on until its exit day "
                     f"{pos.get('exit_on', '')} (or the daily stop).")
            self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))
        self.save()
        return False

    def watch_parked_live(self):
        """PAPER mode: a LIVE strangle left open when the bot was switched to paper (it no longer trades it) is still
        watched, read-only. Each leg AngelOne shows gone, with a known exit price (trade book, 'Hand exits' tab,
        position book), is booked; when both are, the strangle is CLOSED in S45_Trades and goes to Live P&L
        (17 Dec 2026). No order is ever placed for it."""
        if not PAPER or self.broker is None:
            return
        try:
            import hand_close as hc
        except Exception:
            return
        path = os.path.join(STATE_DIR, "s45_state_live.json")
        st = _read_json(path)
        pos = (st or {}).get("position")
        if not pos or pos.get("status") != "OPEN" or str(st.get("mode", "LIVE")).upper() != "LIVE":
            return
        legs = [{"key": n, "token": pos[n]["token"], "symbol": pos[n]["symbol"], "exch": FNO, "side": "SELL",
                 "qty": int(pos[n].get("qty") or 0) - int(pos[n].get("qty_closed") or 0), "product": PRODUCT,
                 "opened_at": pos["opened_at"]}
                for n in ("ce", "pe") if pos[n].get("exit") is None and int(pos[n].get("qty") or 0)]
        say = lambda t: self.say(f"{TAG} (LIVE before the switch to paper): {t}", loud=True)
        found = hc.parked_found("strangle_45_21", hc.check("strangle_45_21", legs, hc.fetch_from(self.broker),
                                                           now=self.now, say=say), now=self.now, say=say)
        if not found:
            return
        for f in found:
            leg = pos[f["key"]]
            px = round(f["px"], 2)
            leg.update(exit=px, last=px, qty_closed=int(leg.get("qty") or 0), hand_closed=True, exit_src=f["src"])
            hc.note_event("strangle_45_21", leg["symbol"], f["qty"], px, f["src"], now=self.now)
            pos["note"] = "; ".join(x for x in (pos.get("note"), f"{leg['symbol']} closed at AngelOne @ {px:.2f} "
                                                f"({f['src']})") if x)
            say(hc.text(f))
        if all(pos[n].get("exit") is not None for n in ("ce", "pe")):
            pos["closed_at"] = self.now.isoformat(timespec="seconds")
            pos["status"] = "CLOSED"
            pos["reason"] = hc.REASON + " (after the switch to paper)"
            gross, ch, net = strangle_money(pos)
            d = st.setdefault("days", {}).setdefault(self.today.isoformat(), {"realised": 0.0})
            d["realised"] = round(float(d.get("realised") or 0) + net, 2)
            st.setdefault("closed", []).append(pos)
            st["position"] = None
            say(f"LIVE strangle booked CLOSED: net {inr(net)} (gross {inr(gross)}, charges {inr(ch)}).")
            try:
                import live_ledger
                live_ledger.record("45-21 DTE strangle", f"NIFTY {pos['strike']} strangle {pos['expiry']}", pos["qty"],
                                   gross, ch, pos["reason"], ref=f"s45-{pos['opened_at']}-{pos['ce']['symbol']}", when=self.now)
            except Exception as e:
                log(f"live ledger: {e}")
        save_json(path, st)
        self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))

    def mark(self):
        pos = self.st["position"]
        if pos:
            toks = [pos[n]["token"] for n in ("ce", "pe")]
            px = self.broker.ltp(FNO, toks) or {}
            for n in ("ce", "pe"):
                if px.get(pos[n]["token"]) and pos[n].get("exit") is None:   # a leg closed by hand keeps its exit
                    pos[n]["last"] = px[pos[n]["token"]]
        gross, ch, net = strangle_money(pos) if pos else (0.0, 0.0, 0.0)
        self.st["mark"] = {"time": self.now.isoformat(timespec="seconds"), "pnl": round(net, 2), "gross": round(gross, 2),
                           "ltp_ce": pos["ce"].get("last") if pos else None, "ltp_pe": pos["pe"].get("last") if pos else None}

    # ---- one run
    def run(self):
        self.retry_sheet()
        now, today = self.now, self.today
        actions = []
        trade_time = now >= at(today, TRADE_TIME)
        pos = self.st["position"]

        # 0. an entry cut short by a crash or a partial fill
        if pos and pos.get("status") == "OPENING":
            if self.complete_entry():
                actions.append("entry completed")
            pos = self.st["position"]

        # 0b. closed by hand in the AngelOne app? (live)
        self.watch_parked_live()      # paper: a LIVE strangle left from before the switch (read-only)
        hold = self.sync_hand_close()
        if hold:
            actions.append("waiting (hand close price)")
        pos = self.st["position"]

        # 1. exit at 21 DTE (15:15), or at once if that day was missed
        if pos and not hold and pos.get("status") in ("OPEN", "CLOSING"):
            self.reconcile()
            exp = dt.date.fromisoformat(pos["expiry"])
            due = dt.date.fromisoformat(pos.get("exit_on") or exit_day(exp, dt.date.fromisoformat(pos["opened_at"][:10])).isoformat())
            dte = (exp - today).days
            if pos.get("status") == "CLOSING" and now >= at(today, CATCHUP_FROM):
                if self.close_strangle(pos.get("reason") or f"EXIT {dte} DTE (retry)"):
                    actions.append("exit")
            elif today == due and trade_time:
                if self.close_strangle(f"EXIT {dte} DTE at {TRADE_TIME}"):
                    actions.append("exit")
            elif (trade_time and today < due and today > dt.date.fromisoformat(pos["opened_at"][:10])
                  and not self.st["notes"].get(f"stop check {today}")):
                self.mark()
                self.st["notes"][f"stop check {today}"] = True
                credit = pos["ce"]["entry"] + pos["pe"]["entry"]
                now_px = (pos["ce"].get("last") or 0) + (pos["pe"].get("last") or 0)
                if stop_hit(pos):
                    if self.close_strangle(f"STOP: CE+PE {now_px:.2f} vs credit {credit:.2f} "
                                           f"(loss >= {SL_X:g}x credit)"):
                        actions.append("stop exit")
                else:
                    log(f"stop check {TRADE_TIME}: CE+PE {now_px:.2f}, credit {credit:.2f}, stop at "
                        f"{(1 + SL_X) * credit:.2f}: held")
            elif today > due and now >= at(today, CATCHUP_FROM):
                if self.close_strangle(f"EXIT {dte} DTE, late: the {due:%d %b} exit was missed"):
                    actions.append("late exit")
            elif today == due and self.once(f"exit day {today}"):
                self.say(f"{TAG}: exit day: the strangle {pos['strike']} {exp:%d %b} is bought back at {TRADE_TIME} "
                         f"({dte} days to expiry). Open P&L now {inr(open_pnl(self.st))}.", loud=False)

        # 2. entry when flat
        pos = self.st["position"]
        monthlies = monthly_expiries(self.master())
        exp = entry_expiry(today, monthlies, set(self.st["traded"])) if not pos else None
        if exp:
            ev = self.events(today) if SKIP_EVENT_DAYS else None
            last_day = (exp - today).days <= ENTRY_MIN_DTE
            if ev:
                if self.once(f"event {today}"):
                    self.say(f"📅 {TAG}: {ev}. No new strangle today; the {exp:%d %b} entry moves to the next trading "
                             f"day ({(exp - today).days} days to expiry now, entry allowed down to {ENTRY_MIN_DTE})."
                             + (" Today was the last day: this cycle is SKIPPED." if last_day else ""))
                actions.append("entry skipped (event day)")
                if last_day:
                    self.st["traded"].append(exp.isoformat())
            elif now >= at(today, PRECHECK_FROM) and not trade_time:
                self.precheck(exp)
            elif trade_time and now <= at(today, ENTRY_UNTIL):
                if self.open_strangle(exp):
                    actions.append("entry")
            elif now > at(today, ENTRY_UNTIL) and last_day and self.st["entry_tries"].get(today.isoformat()):
                self.st["traded"].append(exp.isoformat())
                self.say(f"⚠️ {TAG}: the {exp:%d %b} strangle could not be sold by its last day; this cycle is skipped.",
                         loud=True)
        elif pos and self.events(today) and SKIP_EVENT_DAYS and self.once(f"event {today}"):
            self.say(f"📅 {TAG}: {self.events(today)}. The open strangle is held (positional); its exit day is unchanged.")

        # 3. mark, files, sheet
        self.mark()
        pos = self.st["position"]
        if pos:
            e = dt.date.fromisoformat(pos["expiry"])
            self.next_step = f"exit {pos.get('exit_on') or ''} {TRADE_TIME} ({(e - today).days} DTE now)"
        else:
            ne, nd = next_entry(today, monthlies, set(self.st["traded"]))
            self.next_step = (f"entry {nd:%Y-%m-%d} {TRADE_TIME}: {ne:%d %b} expiry at {(ne - nd).days} DTE" if ne
                              else "no monthly expiry in the scrip master")
        if pos and (actions or trade_time):
            self.write(TRADES_TAB, TRADE_HEAD, trade_row(pos))
        self.save()
        if actions or trade_time or not self.st["notes"].get(f"daily {today}"):
            self.st["notes"][f"daily {today}"] = True
            self.save()
            self.write(DAILY_TAB, DAILY_HEAD, self.daily_row())
        return actions

    def daily_row(self):
        st, pos = self.st, self.st["position"]
        mk = st.get("mark") or {}
        today = self.today.isoformat()
        real_today = float((st["days"].get(today) or {}).get("realised") or 0)
        real_total = realised_total(st)
        open_p = float(mk.get("pnl") or 0) if pos else 0.0
        posn = f"NIFTY {pos['strike']} strangle" if pos else "Flat"
        dte = (dt.date.fromisoformat(pos["expiry"]) - self.today).days if pos else None
        pre = st["precheck"].get(today) or {}
        note = pos.get("note", "") if pos else ""
        if pre.get("short"):
            note = (note + "; " if note else "") + f"funds short at pre-check ({pre.get('funds')} < {pre.get('margin')})"
        return _clean([today, MODE, posn, pos["expiry"] if pos else "", dte, r2(self.spot),
                       r2(pos["ce"].get("last")) if pos else None, r2(pos["pe"].get("last")) if pos else None,
                       r2(open_p), r2(real_today), r2(real_total), r2(real_total + open_p),
                       r2(pos.get("margin")) if pos else r2(pre.get("margin")), r2(self.funds_now or pre.get("funds")),
                       LOTS, self.next_step, note, self.now.strftime("%Y-%m-%d %H:%M")])

    def save(self):
        save_json(STATE_FILE, self.st)
        self.export()

    def export(self):
        """state/s45_<yyyymmdd>.json for the hourly P&L message: today's legs, realised and open P&L."""
        pos = self.st["position"]
        legs = []
        if pos:
            for n in ("ce", "pe"):
                leg = pos[n]
                if leg.get("qty") and leg.get("entry") is not None and leg.get("exit") is None:
                    legs.append({"symbol": leg["symbol"], "token": leg["token"], "qty": leg["qty"], "side": "SELL",
                                 "entry_price": leg["entry"], "ltp": leg.get("last"), "active": True})
        out = {"bot": "strangle_45_21", "name": "45-21 DTE strangle", "date": self.today.isoformat(), "paper": PAPER,
               "mode": MODE, "exch": FNO, "product": PRODUCT, "legs": legs,
               "realized_pnl": round(float((self.st["days"].get(self.today.isoformat()) or {}).get("realised") or 0), 2),
               "unrealized_pnl": open_pnl(self.st) if pos and pos.get("ce", {}).get("entry") is not None else 0.0,
               "updated": self.now.isoformat(timespec="seconds")}
        try:
            save_json(os.path.join(SHARED_STATE, f"s45_{self.today:%Y%m%d}.json"), out)
        except Exception as e:
            log(f"export failed: {e}")


def run(now=None, broker=None, sheet="open", master_loader=None):
    now = now or now_ist()
    today = now.date()
    if not ENABLED:
        log("S45_ENABLED=0: nothing to do")
        return []
    if not is_trading_day(today):
        log("not a trading day")
        return []
    if now < at(today, DAY_FROM) or now > at(today, LAST_RUN):
        log(f"outside {DAY_FROM}-{LAST_RUN}: nothing to do")
        return []
    if broker is None:
        broker = make_broker()
        broker.login()
    reopen = sheet == "open"
    if reopen:
        sheet = open_sheet()
    bot = Bot(now, broker, sheet, master_loader=master_loader)
    if reopen:
        bot.sheetq.reopen = open_sheet       # the sheet could not be opened at start (Google busy): try again later
    try:
        return bot.run()
    except Exception as e:
        bot.save()
        tg(f"⚠️ {TAG}: run failed: {str(e)[:200]}. The next run (5 min) tries again.")
        raise


def plan(today=None):
    """The next entry and exit dates from AngelOne's scrip master (cached copy if there is one)."""
    import angelone_broker as ab
    today = today or now_ist().date()
    m = ab.load_index_master(today, SHARED_STATE, log=log)
    opts = [r for r in m.get("options", []) if r.get("name") == "NIFTY" and r.get("exch") == FNO]
    st = load_state()
    lines = []
    for e in monthly_expiries(opts):
        if e < today:
            continue
        ent = first_day_at_or_below(e, ENTRY_DTE, today)
        lines.append(f"expiry {e:%a %d %b %Y}: entry {ent:%a %d %b} ({(e - ent).days} DTE), exit "
                     f"{exit_day(e, ent):%a %d %b} ({(e - exit_day(e, ent)).days} DTE)"
                     + ("  [traded]" if e.isoformat() in st["traded"] else ""))
    return "\n".join(lines)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "status":
        print(json.dumps(_read_json(STATE_FILE) or {}, indent=1))
        return 0
    if cmd == "plan":
        print(plan())
        return 0
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
