#!/usr/bin/env python3
"""
test_adaptive_exit.py  --  offline tests for the live exit path of adaptive_strangle_v2.py.

No broker, no network: a fake Angel One SmartConnect plays the order book and positions.
Run:  python3 tests/test_adaptive_exit.py        (exit code 0 = all passed)

Scenarios
  1. 27 Nov 2026 failure: MARKET orders sit "open" and never fill. The bot must still go flat
     (it now exits with re-priced LIMIT orders and cancels whatever does not fill).
  2. Limit fills only after re-pricing (offer moves away), with a partial fill on the way.
  3. Cancel is slow ("cancel pending" for a few polls): the bot must never stack a second order.
  4. Limit rejected (price band): one MARKET attempt follows and fills.
  5. Full run of the time exit (close_leg for CE + PE, then verify_flat) on a stuck-market broker.
  6. Watchdog decisions, incl. a run lock left from before a VM restart (pid numbers are reused).
  7. Backup stop at AngelOne: placed per short leg, re-placed after a roll, cancelled before every exit,
     and a stop that filled while the bot was down is booked at its fill price.
  9. Data feed loss: ltpData fallback, and the longer wait only while the backup stops rest at AngelOne.
  8. The day's log row goes to the 'Sheet1' tab by name, not to whichever tab is first ('Live P&L' since 2 Dec).
"""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import os
import sys
import types
import time

# --- stubs so the bot module imports without its live dependencies / credentials --------------
for k in ("API_KEY", "CLIENT_CODE", "PIN", "TOTP_SECRET"):
    os.environ.setdefault(k, "x")
for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GSHEET_ID_V2"):
    os.environ[k] = "x"          # dummy values (the runner blanks them); gspread and Telegram are stubbed below
os.environ["PAPER_MODE"] = "0"
os.environ["LIVE_LEDGER_OFF"] = "1"                      # live-mode exits must not reach the real Live P&L tab
os.environ["LIVE_LEDGER_SHEET_ID"] = ""
os.environ["SERVICE_ACCOUNT_FILE"] = "/nonexistent/service_account.json"
os.environ.setdefault("EXIT_WAIT_SECS", "1")
os.environ.setdefault("CANCEL_CONFIRM_SECS", "3")
for name in ("SmartApi", "pyotp", "gspread"):
    if name not in sys.modules:
        try:
            __import__(name)
        except ImportError:
            m = types.ModuleType(name)
            m.SmartConnect = object
            sys.modules[name] = m

import adaptive_strangle_v2 as bot_mod   # noqa: E402

bot_mod.ORDER_POLL_SECS = 0.05
bot_mod.tg = lambda msg: print(f"  [tg] {msg.splitlines()[0]}")
_real_sleep = time.sleep
bot_mod.time.sleep = lambda s: _real_sleep(min(s, 0.05))   # keep the suite fast


class FakeAngel:
    """Tiny Angel One: orders, positions and FULL quotes for NFO options."""

    def __init__(self, positions, ask=70.0, bid=69.5, market_fills=False, cancel_lag_polls=0,
                 ask_moves=None, partial_first=0, reject_limits=0, upper=None):
        self.net = dict(positions)            # symbol -> netqty
        self.tokens = {s: str(1000 + i) for i, s in enumerate(positions)}
        self.ask, self.bid, self.upper = ask, bid, upper
        self.market_fills = market_fills
        self.cancel_lag_polls = cancel_lag_polls
        self.ask_moves = list(ask_moves or [])   # ask after each limit placed
        self.partial_first = partial_first
        self.reject_limits = reject_limits
        self.orders = []
        self.placed = []
        self.max_live = 0

    # orders
    def placeOrder(self, p):
        oid = str(len(self.orders) + 1)
        o = {"orderid": oid, "tradingsymbol": p["tradingsymbol"], "transactiontype": p["transactiontype"],
             "ordertype": p["ordertype"], "price": float(p["price"]), "quantity": int(p["quantity"]),
             "filledshares": 0, "averageprice": 0.0, "orderstatus": "open", "variety": p.get("variety", "NORMAL"),
             "triggerprice": float(p.get("triggerprice") or 0), "text": "", "_cancel_at": None}
        self.orders.append(o)
        self.placed.append((p["ordertype"], p["transactiontype"], int(p["quantity"]), float(p["price"])))
        if p["ordertype"] == "STOPLOSS_LIMIT":       # rests until the market reaches the trigger
            o["orderstatus"] = "trigger pending"
            return oid
        live = [x for x in self.orders if x["orderstatus"] in ("open", "cancel pending")
                and x["tradingsymbol"] == o["tradingsymbol"]]
        self.max_live = max(self.max_live, len(live))
        if p["ordertype"] == "LIMIT" and self.reject_limits > 0:
            self.reject_limits -= 1
            o["orderstatus"], o["text"] = "rejected", "Price is out of the price band"
            return oid
        self._match(o)
        if p["ordertype"] == "LIMIT" and self.ask_moves:
            self.ask = self.ask_moves.pop(0)
            self.bid = self.ask - 0.5
        return oid

    def _fill(self, o, qty, px):
        sign = 1 if o["transactiontype"] == "BUY" else -1
        self.net[o["tradingsymbol"]] = self.net.get(o["tradingsymbol"], 0) + sign * qty
        prev = o["filledshares"]
        o["averageprice"] = (o["averageprice"] * prev + px * qty) / (prev + qty)
        o["filledshares"] = prev + qty
        if o["filledshares"] == o["quantity"]:
            o["orderstatus"] = "complete"

    def _match(self, o):
        if o["orderstatus"] != "open":
            return
        if o["ordertype"] == "MARKET":
            if self.market_fills:
                self._fill(o, o["quantity"] - o["filledshares"], self.ask if o["transactiontype"] == "BUY" else self.bid)
            return
        crosses = o["price"] >= self.ask if o["transactiontype"] == "BUY" else o["price"] <= self.bid
        if crosses:
            px = self.ask if o["transactiontype"] == "BUY" else self.bid
            if self.partial_first:
                q, self.partial_first = self.partial_first, 0
                self._fill(o, q, px)
            else:
                self._fill(o, o["quantity"] - o["filledshares"], px)

    def cancelOrder(self, oid, variety):
        for o in self.orders:
            if o["orderid"] == oid and o["orderstatus"] in ("open", "trigger pending"):
                o["orderstatus"] = "cancel pending"
                o["_cancel_at"] = self.cancel_lag_polls
        return {"status": True, "data": {"orderid": oid}}

    def orderBook(self):
        for o in self.orders:
            if o["orderstatus"] == "cancel pending":
                if o["_cancel_at"] <= 0:
                    o["orderstatus"] = "cancelled"
                else:
                    o["_cancel_at"] -= 1
        return {"status": True, "data": [dict(o) for o in self.orders]}

    def fire_stops(self):
        """The market jumps through every resting stop (e.g. while the VM is down)."""
        for o in self.orders:
            if o["orderstatus"] == "trigger pending":
                o["orderstatus"] = "open"
                self._fill(o, o["quantity"], o["triggerprice"] + 1)

    def position(self):
        return {"status": True, "data": [
            {"exchange": "NFO", "tradingsymbol": s, "symboltoken": self.tokens[s], "producttype": "INTRADAY",
             "netqty": str(q)} for s, q in self.net.items()]}

    def getMarketData(self, mode, req):
        tok = req["NFO"][0]
        d = {"symbolToken": tok, "ltp": (self.ask + self.bid) / 2,
             "depth": {"buy": [{"price": self.bid, "quantity": 650}], "sell": [{"price": self.ask, "quantity": 650}]}}
        if self.upper:
            d["upperCircuit"], d["lowerCircuit"] = self.upper, 0.05
        return {"status": True, "data": {"fetched": [d]}}


def make_bot(fake):
    b = bot_mod.Bot()
    b.smart = fake
    b.traded_symbols = set(fake.net)
    return b


PE = "NIFTY08DEC2625150PE"
CE = "NIFTY08DEC2626550CE"
results = []


def check(name, cond, detail=""):
    results.append(cond)
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def no_live_orders(fake):
    return all(o["orderstatus"] in ("complete", "cancelled", "rejected") for o in fake.orders)


# 1. 27 Nov: market orders never fill
f = FakeAngel({PE: -260}, market_fills=False)
b = make_bot(f)
ok, fills, prob = b.flatten_symbol(PE, f.tokens[PE])
check("1 stuck MARKET broker -> flat with LIMIT", ok and f.net[PE] == 0 and no_live_orders(f), f"orders={f.placed}")

# 2. needs re-pricing + partial fill
f = FakeAngel({PE: -260}, ask=70, ask_moves=[80, 95, 95, 95], partial_first=65)
b = make_bot(f)
ok, fills, prob = b.flatten_symbol(PE, f.tokens[PE])
check("2 re-price after offer moves, partial fill not doubled", ok and f.net[PE] == 0 and no_live_orders(f),
      f"orders={f.placed} fills={fills}")

# 3. slow cancel: never two live orders at once
f = FakeAngel({PE: -260}, ask=70, ask_moves=[90, 90, 90], cancel_lag_polls=3)
b = make_bot(f)
ok, fills, prob = b.flatten_symbol(PE, f.tokens[PE])
check("3 slow cancel -> no stacked orders", ok and f.net[PE] == 0 and f.max_live == 1, f"max_live={f.max_live}")

# 4. limit rejected -> market fallback
f = FakeAngel({PE: -260}, market_fills=True, reject_limits=1)
b = make_bot(f)
ok, fills, prob = b.flatten_symbol(PE, f.tokens[PE])
check("4 LIMIT rejected -> MARKET next", ok and f.net[PE] == 0 and f.placed[1][0] == "MARKET", f"orders={f.placed}")

# 4b. limit price respects the upper circuit and the tick
q = {"ltp": 64.0, "bid": 63.9, "ask": 64.1, "upper": 66.0}
px = bot_mod.Bot._exit_limit_price("BUY", q, 0)
check("4b limit capped at circuit, on 0.05 tick", px <= 66.0 and abs(px * 20 - round(px * 20)) < 1e-6, f"px={px}")

# 5. full time exit on a stuck-market broker (CE + PE short, 4 lots)
f = FakeAngel({CE: -260, PE: -260}, market_fills=False)
b = make_bot(f)
b.legs = [bot_mod.Leg("SHORT_CE", "CE", 26550, CE, f.tokens[CE], "SELL", 260, 59.09),
          bot_mod.Leg("SHORT_PE", "PE", 25150, PE, f.tokens[PE], "SELL", 260, 64.05)]
b.cancel_pending_orders("at exit time")
for leg in b.active():
    b.close_leg(leg, 70.0)
flat = b.verify_flat()
check("5 full time-exit goes flat and verified", flat and f.net == {CE: 0, PE: 0} and not b.active() and no_live_orders(f),
      f"realized={b.realized:.0f} net={f.net}")

# 6. watchdog: silent while the bot runs or after it finished; runs when the process died with legs open
import datetime as _dt, json as _json, tempfile as _tf
_cwd = os.getcwd(); os.chdir(_tf.mkdtemp())
_day = _dt.date(2026, 12, 3)
_clock = [bot_mod.at_ist(_day, 11, 0)]
bot_mod.now_ist = lambda: _clock[0]
_lock = f"run_lock_{_day}_live.json"
check("6a watchdog: no lock at 11:00 -> nothing", not bot_mod.watchdog_should_run())
_clock[0] = bot_mod.at_ist(_day, 9, 45)
check("6b watchdog: no lock at 09:45 (VM booted late) -> start the bot", bot_mod.watchdog_should_run())
check("6b2 entry time is 09:45 (5 min grace)", (bot_mod.ENTRY_HOUR, bot_mod.ENTRY_MIN, bot_mod.ENTRY_HHMM) == (9, 45, "09:45"),
      f"{bot_mod.ENTRY_HOUR}:{bot_mod.ENTRY_MIN}")
_clock[0] = bot_mod.at_ist(_day, 9, 50)
check("6b3 watchdog: no lock at 09:50 (last minute of the grace) -> start the bot", bot_mod.watchdog_should_run())
_clock[0] = bot_mod.at_ist(_day, 9, 51)
check("6b4 watchdog: no lock at 09:51 (past the 09:45 + 5 min cut-off) -> nothing", not bot_mod.watchdog_should_run())
_clock[0] = bot_mod.at_ist(_day, 11, 0)
bot_mod.LOCK_SCRIPT_MARK = "test_adaptive_exit"           # here the "bot" process is this test
_json.dump({"status": "active", "pid": os.getpid()}, open(_lock, "w"))
check("6c watchdog: bot alive -> nothing", not bot_mod.watchdog_should_run())
_json.dump({"status": "active", "pid": 999999}, open(_lock, "w"))
check("6d watchdog: process gone with legs open -> run (orphan square-off)", bot_mod.watchdog_should_run())
_json.dump({"status": "flat", "pid": 999999}, open(_lock, "w"))
check("6e watchdog: day finished -> nothing", not bot_mod.watchdog_should_run())
# after a VM restart the old pid number can belong to another process
_json.dump({"status": "active", "pid": os.getpid(), "boot": "an-earlier-boot"}, open(_lock, "w"))
check("6f watchdog: lock from before a VM restart -> run (pid reuse ignored)",
      not bot_mod.boot_id() or bot_mod.watchdog_should_run())
bot_mod.LOCK_SCRIPT_MARK = "adaptive_strangle_v2.py"     # this test process is not the bot
_json.dump({"status": "active", "pid": os.getpid(), "boot": bot_mod.boot_id()}, open(_lock, "w"))
check("6g watchdog: pid alive but it is another program -> run", bot_mod.watchdog_should_run())
bot_mod.LOCK_SCRIPT_MARK = "test_adaptive_exit"
check("6h watchdog: same boot, same program -> nothing", not bot_mod.watchdog_should_run())
os.chdir(_cwd)

# 7. backup stop at AngelOne
def legs_for(f):
    return [bot_mod.Leg("SHORT_CE", "CE", 26550, CE, f.tokens[CE], "SELL", 260, 60.0),
            bot_mod.Leg("SHORT_PE", "PE", 25150, PE, f.tokens[PE], "SELL", 260, 65.0)]
f = FakeAngel({CE: -260, PE: -260}, market_fills=False)
b = make_bot(f); b.legs = legs_for(f); b.initial_premium = 125.0
b.ensure_backup_stops()
stops = [o for o in f.orders if o["ordertype"] == "STOPLOSS_LIMIT"]
trig = 125.0 * (1 + bot_mod.MAX_PREMIUM_LOSS_PCT) * bot_mod.BACKUP_SL_BUFFER
check("7a backup stops placed: one STOPLOSS BUY per leg, beyond the bot's own hard SL",
      len(stops) == 2 and all(o["variety"] == "STOPLOSS" and o["transactiontype"] == "BUY" and o["quantity"] == 260
                              and o["triggerprice"] >= trig and o["price"] > o["triggerprice"] for o in stops),
      f"trigger {stops[0]['triggerprice'] if stops else '-'}")
b.ensure_backup_stops()
check("7b second call places nothing new", len([o for o in f.orders if o["ordertype"] == "STOPLOSS_LIMIT"]) == 2)
# a roll closes CE: its cancel also removes the PE stop -> re-placed
b.close_leg(b.legs[0], 70.0)
b.ensure_backup_stops()
live_stops = [o for o in f.orders if o["orderstatus"] == "trigger pending"]
check("7c after the CE exit only PE keeps a live stop (re-placed), CE flat, never long",
      [o["tradingsymbol"] for o in live_stops] == [PE] and f.net[CE] == 0, f"net={f.net}")
# time exit: the stop is cancelled first, so it can never fire after the exit and leave a long position
b.cancel_pending_orders("at exit time")
for leg in b.active():
    b.close_leg(leg, 70.0)
flat = b.verify_flat()
check("7d time exit cancels the stop and goes flat", flat and f.net == {CE: 0, PE: 0} and no_live_orders(f))
# stop fired while the bot was down: the leg is booked at the stop's fill, no order sent
f = FakeAngel({CE: -260, PE: -260}, market_fills=False)
b = make_bot(f); b.legs = legs_for(f); b.initial_premium = 125.0
b.ensure_backup_stops()
f.fire_stops()
n_before = len(f.orders)
pnl, status = b.close_leg(b.legs[0], 300.0)
check("7e stop already filled -> booked at its fill price, no new order",
      status == "backup_stop" and len(f.orders) == n_before and abs(b.legs[0].exit_px - (stops[0]["triggerprice"] + 1)) < 0.06,
      f"status={status} exit={b.legs[0].exit_px}")

# ---- 8. sheet log goes to the 'Sheet1' tab by name, even when another tab is first (3 Dec 2026 bug) ----
import tempfile
class _NotFound(Exception):
    pass
class FakeWS:
    def __init__(self, title, cols=26):
        self.title, self.rows = title, []
        self.col_count = cols                 # like a real tab: no room past its grid (PR #44 grows it first)
    def add_cols(self, n):
        self.col_count += n
    def row_values(self, i):
        return self.rows[i - 1] if len(self.rows) >= i else []
    def append_row(self, r):
        self.rows.append(r)
    def update_cell(self, r, c, v):
        assert c <= self.col_count, "exceeds grid limits"
        while len(self.rows[r - 1]) < c:
            self.rows[r - 1].append("")
        self.rows[r - 1][c - 1] = v
class FakeSH:
    def __init__(self, titles):
        self.tabs = [FakeWS(t) for t in titles]
    @property
    def sheet1(self):
        return self.tabs[0]
    def worksheet(self, title):
        for w in self.tabs:
            if w.title == title:
                return w
        raise _NotFound(title)
    def add_worksheet(self, title, rows, cols):
        self.tabs.append(FakeWS(title, int(cols)))
        return self.tabs[-1]
tmp = tempfile.mkdtemp()
sa = os.path.join(tmp, "sa.json"); open(sa, "w").write("{}")
saved = (bot_mod.SERVICE_ACCOUNT_FILE, bot_mod.LOCAL_LOG_FILE, bot_mod.GSHEET_ID_V2)
bot_mod.SERVICE_ACCOUNT_FILE, bot_mod.LOCAL_LOG_FILE, bot_mod.GSHEET_ID_V2 = sa, os.path.join(tmp, "log.csv"), "fake-sheet"
real_gs = bot_mod.gspread
for titles in (["Live P&L", "Sheet1", "AO_v4_Daily"], ["Live P&L", "AO_v4_Daily"]):
    sh = FakeSH(titles)
    bot_mod.gspread = types.SimpleNamespace(
        service_account=lambda filename: types.SimpleNamespace(open_by_key=lambda k: sh),
        exceptions=types.SimpleNamespace(WorksheetNotFound=_NotFound))
    make_bot(FakeAngel({CE: 0, PE: 0})).log_sheet(["2026-12-03", "09:45:01", "V4.4_ZERO_TOUCH LIVE", "SKIPPED"])
    by = {w.title: len(w.rows) for w in sh.tabs}
    check(f"8 log row lands in 'Sheet1', never the first tab (tabs {titles})",
          by.get("Live P&L") == 0 and by.get("Sheet1") == 2, f"rows per tab={by}")
# 8c. an older Sheet1 (18 columns) gets the Margin_Used header; the row carries the day's margin
sh = FakeSH(["Live P&L", "Sheet1"])
old_hdr = ["Date", "Timestamp", "Strategy_Version", "Session_Status", "Nifty_Spot_950", "Gap_Pct", "ORB_915_950_Pts",
           "Initial_CE_Symbol", "Initial_PE_Symbol", "Initial_Combined_Premium", "Final_CE_Symbol", "Final_PE_Symbol",
           "Active_Qty", "Rolled_Status", "Exit_Reason", "Gross_PnL", "Charges", "Net_PnL"]
sh.tabs[1].rows.append(list(old_hdr))
sh.tabs[1].col_count = len(old_hdr)     # the old tab is only 18 columns wide: the bot must grow it first
bot_mod.gspread = types.SimpleNamespace(
    service_account=lambda filename: types.SimpleNamespace(open_by_key=lambda k: sh),
    exceptions=types.SimpleNamespace(WorksheetNotFound=_NotFound))
b8 = make_bot(FakeAngel({CE: 0, PE: 0}))
b8.margin_used = 254321.5
b8.log_sheet(["2026-12-03", "15:10:00", "V4.4_ZERO_TOUCH LIVE", "TRADED"] + [0] * 14)
ws1 = sh.tabs[1]
check("8c Margin_Used header added to an older Sheet1, the row carries the margin",
      ws1.rows[0][18] == "Margin_Used" and ws1.rows[0][19:] == ["Margin_No_Hedge", "Hedge_CE_Symbol", "Hedge_PE_Symbol",
      "Hedge_Premium"] and len(ws1.rows[1]) == 23 and ws1.rows[1][18] == 254321.5, f"{ws1.rows[0][-6:]} {ws1.rows[1][-6:]}")
# 8d. margin_line keeps the day's highest margin for the open legs
f8 = FakeAngel({CE: -260, PE: -260})
f8.getMarginApi = lambda p: {"data": {"totalMarginRequired": 180000.0}}
f8.rmsLimit = lambda: {"data": {"net": 500000}}
b8 = make_bot(f8); b8.legs = legs_for(f8)
b8.margin_line()
f8.getMarginApi = lambda p: {"data": {"totalMarginRequired": 150000.0}}
b8.margin_line()
check("8d margin_used = highest margin seen today (entry 1.8L, later 1.5L)", b8.margin_used == 180000.0, f"{b8.margin_used}")
bot_mod.gspread = real_gs
bot_mod.SERVICE_ACCOUNT_FILE, bot_mod.LOCAL_LOG_FILE, bot_mod.GSHEET_ID_V2 = saved

# ---- 9. data feed loss (9 Dec 2026: forced exit after 65 s without prices at 10:41) ----
class FeedFake(FakeAngel):
    """getMarketData refused for the request limit; ltpData (its own limit) may still answer."""
    def __init__(self, *a, ltp_ok=True, **k):
        super().__init__(*a, **k)
        self.ltp_ok, self.ltp_calls = ltp_ok, []

    def getMarketData(self, mode, req):
        if mode == "LTP":
            raise Exception("Couldn't parse the JSON response received from the server: "
                            "b'Access denied because of exceeding access rate'")
        return super().getMarketData(mode, req)

    def ltpData(self, exch, sym, tok):
        self.ltp_calls.append(sym)
        if not self.ltp_ok:
            return {"status": False, "message": "Access denied because of exceeding access rate"}
        return {"status": True, "data": {"ltp": 26035.0 if tok == bot_mod.NIFTY_SPOT_TOKEN else 70.0}}

def hedged_legs(f):
    return legs_for(f) + [bot_mod.Leg("HEDGE_CE", "CE", 26850, "HCE", "2001", "BUY", 260, 5.0),
                          bot_mod.Leg("HEDGE_PE", "PE", 24850, "HPE", "2002", "BUY", 260, 5.0)]

f = FeedFake({CE: -260, PE: -260})
b = make_bot(f); b.legs = legs_for(f); b.initial_premium = 125.0
q = b.read_prices(b.active())
check("9a batch LTP refused -> spot + both legs read from ltpData",
      set(q) == {bot_mod.NIFTY_SPOT_TOKEN, f.tokens[CE], f.tokens[PE]} and "exceeding access rate" in b.feed_error,
      f"q={q} calls={f.ltp_calls}")
f = FeedFake({CE: -260, PE: -260}, ltp_ok=False)
b = make_bot(f); b.legs = legs_for(f); b.initial_premium = 125.0
check("9b both endpoints refused -> no prices", b.read_prices(b.active()) == {})
# stops resting + hedges held -> wait up to the protected limit
f = FeedFake({CE: -260, PE: -260, "HCE": 260, "HPE": 260}, ltp_ok=False)
b = make_bot(f); b.legs = hedged_legs(f); b.initial_premium = 125.0
b.ensure_backup_stops()
out = {}
check("9c backup stops resting + hedges held -> waits DATA_FAIL_EXIT_PROTECTED_SECS",
      b.feed_loss_limit(20, out) == bot_mod.DATA_FAIL_EXIT_PROTECTED_SECS and out["protected"] is True)
# a stop disappears (cancelled at AngelOne) -> next recheck falls back to the short limit
for o in f.orders:
    if o["ordertype"] == "STOPLOSS_LIMIT" and o["tradingsymbol"] == PE:
        o["orderstatus"] = "cancelled"
check("9d same outage, before the recheck -> still protected", b.feed_loss_limit(40, out) == bot_mod.DATA_FAIL_EXIT_PROTECTED_SECS)
check("9e a backup stop gone at the recheck -> forced exit at DATA_FAIL_EXIT_SECS",
      b.feed_loss_limit(20 + bot_mod.DATA_FAIL_STOPS_RECHECK_SECS, out) == bot_mod.DATA_FAIL_EXIT_SECS)
# no hedges held -> not protected
f = FeedFake({CE: -260, PE: -260}, ltp_ok=False)
b = make_bot(f); b.legs = legs_for(f); b.initial_premium = 125.0
b.ensure_backup_stops()
check("9f stops resting but no hedges -> DATA_FAIL_EXIT_SECS", b.feed_loss_limit(20, {}) == bot_mod.DATA_FAIL_EXIT_SECS)
saved_hedge = bot_mod.HEDGE_ENABLED
bot_mod.HEDGE_ENABLED = False
check("9g hedges switched off + stops resting -> protected", b.feed_loss_limit(20, {}) == bot_mod.DATA_FAIL_EXIT_PROTECTED_SECS)
bot_mod.HEDGE_ENABLED = saved_hedge
# order book unreadable -> not protected
f = FeedFake({CE: -260, PE: -260, "HCE": 260, "HPE": 260}, ltp_ok=False)
b = make_bot(f); b.legs = hedged_legs(f); b.initial_premium = 125.0
b.ensure_backup_stops()
f.orderBook = lambda: {"status": False, "message": "Access denied because of exceeding access rate"}
check("9h order book unreadable -> DATA_FAIL_EXIT_SECS", b.feed_loss_limit(20, {}) == bot_mod.DATA_FAIL_EXIT_SECS)

# ---- 10. a strike another bot also holds (22 Dec 2026): only this bot's part is closed ----
def shared(net_ce, others, name, want_net, want_orders):
    f = FakeAngel({CE: net_ce, PE: 0}, market_fills=False)
    b = make_bot(f); b.legs = legs_for(f)[:1]
    b.others_net = lambda tok: others if tok == f.tokens[CE] else 0
    b.close_leg(b.legs[0], 70.0)
    flat = b.verify_flat()
    check(name, f.net[CE] == want_net and len(f.orders) == want_orders and flat and not b.legs[0].active, f"net={f.net[CE]}")
shared(-455, -195, "10a other bot short too: buys only own 260, the other's short stays", -195, 1)
shared(-195, 65, "10b other bot long: buys own 260, the other's long stays", 65, 1)
shared(-260, -195, "10c stale claim of a same-side short: own short is still fully closed", 0, 1)
shared(-195, -195, "10d own leg already gone: at most the broker's short is bought, never more than own", 0, 1)

f = FakeAngel({CE: -455, PE: -195}, market_fills=False)
b = make_bot(f); b.legs = legs_for(f)[:1]
b.others_net = lambda tok: -195
b.emergency_square_off("test")
check("10e emergency square-off: own leg closed, shared strike with no own leg untouched",
      f.net == {CE: -195, PE: -195} and not b.legs[0].active, f"net={f.net}")

f = FakeAngel({CE: -455, PE: 0}, market_fills=False)
b = make_bot(f); b.legs = legs_for(f)[:1]
b.others_net = lambda tok: -195
b.ensure_backup_stops()
f.fire_stops()
n = len(f.orders)
_, status = b.close_leg(b.legs[0], 300.0)
check("10f own backup stop had fired: the other bot's short is not bought back",
      status == "backup_stop" and len(f.orders) == n and f.net[CE] == -195, f"status={status} net={f.net[CE]}")

import json as _json, tempfile as _tf, datetime as _dt
import angelone_broker as _ab
with _tf.TemporaryDirectory() as d:
    day = _dt.date(2026, 12, 22)
    with open(os.path.join(d, f"run_lock_{day}_live.json"), "w") as fh:
        _json.dump({"legs": [{"token": "1", "side": "SELL", "qty": 260, "active": True}]}, fh)
    check("10g Adaptive's own lock file is not counted as another bot",
          _ab.others_expected(day, "NFO", "adaptive", d, root=d) == {} and
          _ab.others_expected(day, "NFO", "sns", d, root=d) == {"1": -260})

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
