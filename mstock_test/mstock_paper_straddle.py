#!/usr/bin/env python3
"""
m.Stock TEST bot  --  NIFTY ATM short straddle, PAPER ONLY (it has no order code path at all).

Purpose: prove that m.Stock's API works for our bots day after day (login with TOTP, scrip master, live
quotes, margin numbers) before any real strategy is moved there. It also records how often a quote failed
and how slow the API was, so we can judge m.Stock before trusting it with money.

Rules (simple, on purpose):
  * Trading days only (etf_dukan/nse_holidays.txt). Entry at MS_ENTRY (09:45): NIFTY spot from m.Stock,
    ATM strike (nearest 50), nearest expiry (on expiry day the next one), 1 lot (MS_LOTS).
  * Paper SELL of the CE and the PE at their m.Stock LTP.
  * Stop loss per leg MS_SL_PCT (30%) above its entry price; once one leg is stopped, the other leg's stop
    moves to its own entry price (cost).
  * Everything still open is bought back (paper) at MS_EXIT (15:15).
  * Charges: m.Stock F&O brokerage MS_BROKERAGE_PER_ORDER (Rs 10 per their price page; Rs 0 in the first 30
    days of the API) + STT on sell premium + exchange fee + SEBI + stamp on buy + 18% GST.

Process: cron 09:30 Mon-Fri with a watchdog every 10 min until 15:20 (flock /tmp/mstock_test.lock, tag
# MSTOCK-TEST in setup_vm_extras.sh). A crashed or restarted run carries on from its state file. Logs out of
m.Stock at the end of the day (only this bot uses the m.Stock account).

Output: mstock_test/state/mstock_paper_<yyyymmdd>.json, Telegram (entry, stops, exit, day summary with API
health), and one row per day in the V2 Google Sheet tab "MStock_Test_Daily".

Usage:  python3 mstock_test/mstock_paper_straddle.py           run the day
        python3 mstock_test/mstock_paper_straddle.py status    print today's state
"""
import datetime as dt
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

import mstock_broker as mb  # noqa: E402

mb.load_env_file()
mb.load_env_file("/etc/trade-config/config.env")


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


ENABLED = env("MS_TEST_ENABLED", "1") not in ("0", "false", "no")
LOTS = int(env("MS_LOTS", "1"))
ENTRY, EXIT, STOP_AT = env("MS_ENTRY", "09:45"), env("MS_EXIT", "15:15"), env("MS_STOP_AT", "15:20")
SL_PCT = float(env("MS_SL_PCT", "30"))
POLL = float(env("MS_POLL_SECS", "15"))
BROKERAGE = float(env("MS_BROKERAGE_PER_ORDER", "10"))
STT_SELL, EXCH_PCT, SEBI_PCT, STAMP_BUY, GST = 0.0015, 0.0003503, 0.000001, 0.00003, 0.18
STATE_DIR = env("MS_TEST_STATE_DIR", os.path.join(HERE, "state"))
SHARED_STATE = os.path.join(REPO, "state")
SHEET_ID = env("GSHEET_ID_V2")
SA_FILE = os.path.join(REPO, env("SERVICE_ACCOUNT_FILE", "service_account.json"))
TAG = "🧪 m.Stock TEST (paper)"
IST = mb.IST


def now_ist():
    return mb.now_ist()


def log(*a):
    print(f"[{now_ist():%Y-%m-%d %H:%M:%S}]", *a, flush=True)


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def tg(text, loud=None):
    log(text)
    try:
        import notify
        notify.send("", f"{TAG}\n{text}", loud=loud, retry=False)
    except Exception as e:
        log(f"Telegram error: {e}")


def is_trading_day(day):
    try:
        with open(os.path.join(REPO, "etf_dukan", "nse_holidays.txt")) as f:
            hol = {l.split("#")[0].strip() for l in f if l.split("#")[0].strip()}
    except OSError:
        hol = set()
    return day.weekday() < 5 and day.isoformat() not in hol


# ------------------------------------------------------------------ pure rules (tested offline)
def pick_expiry(today, expiries):
    exps = sorted({str(e) for e in expiries})
    later = [e for e in exps if e > today.isoformat()]
    return later[0] if later else None


def atm_strike(spot, step=50):
    return int(round(spot / step) * step)


def charges(entry, exit_, qty):
    """Both orders of one short leg (sell at entry, buy at exit)."""
    sell_v, buy_v = entry * qty, exit_ * qty
    brk = 2 * BROKERAGE
    exch = (sell_v + buy_v) * EXCH_PCT
    sebi = (sell_v + buy_v) * SEBI_PCT
    return round(brk + sell_v * STT_SELL + exch + sebi + buy_v * STAMP_BUY + GST * (brk + exch + sebi), 2)


def step_legs(legs, prices, sl_pct, t):
    """Apply stop losses to open legs at prices {token: ltp}. Returns the list of legs stopped now."""
    hit = []
    for lg in legs:
        if lg.get("exit") is not None:
            continue
        p = prices.get(lg["token"])
        if p is None:
            continue
        lg["last"] = p
        if p >= lg["sl"]:
            lg.update(exit=p, exit_time=t, reason="SL")
            hit.append(lg)
    if hit:
        for lg in legs:
            if lg.get("exit") is None:
                lg["sl"] = min(lg["sl"], lg["entry"])     # other leg's stop to cost
    return hit


def leg_pnl(lg):
    px = lg["exit"] if lg.get("exit") is not None else lg.get("last", lg["entry"])
    return round((lg["entry"] - px) * lg["qty"], 2)


# ------------------------------------------------------------------ state
def state_path(day):
    return os.path.join(STATE_DIR, f"mstock_paper_{day:%Y%m%d}.json")


def load_state(day):
    try:
        with open(state_path(day)) as f:
            return json.load(f)
    except Exception:
        return {"date": day.isoformat(), "mode": "PAPER", "legs": [], "health": {}}


def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    p = state_path(dt.date.fromisoformat(st["date"]))
    with open(p + ".tmp", "w") as f:
        json.dump(st, f, indent=1)
    os.replace(p + ".tmp", p)


class Health:
    """Counts m.Stock quote calls, failures and the slowest answer for the day summary."""

    def __init__(self, st):
        self.h = st.setdefault("health", {})
        for k in ("calls", "fails", "max_ms", "sum_ms"):
            self.h.setdefault(k, 0)

    def timed(self, fn, *a):
        t0 = time.time()
        res = fn(*a)
        ms = int((time.time() - t0) * 1000)
        self.h["calls"] += 1
        self.h["sum_ms"] += ms
        self.h["max_ms"] = max(self.h["max_ms"], ms)
        if not res:
            self.h["fails"] += 1
        return res

    def text(self):
        c = self.h["calls"] or 1
        return f"API: {self.h['calls']} quote calls, {self.h['fails']} failed, avg {self.h['sum_ms'] // c} ms, max {self.h['max_ms']} ms"


def sheet_row(st):
    if not (SHEET_ID and os.path.exists(SA_FILE)):
        return
    head = ["Date", "Mode", "Expiry", "Strike", "Lots", "CE entry", "CE exit", "CE reason", "PE entry", "PE exit",
            "PE reason", "Gross P&L", "Charges", "Net P&L", "Margin (m.Stock)", "Quote calls", "Quote fails",
            "Avg ms", "Max ms", "Note"]
    legs = {lg["opt"]: lg for lg in st["legs"]}
    ce, pe = legs.get("CE", {}), legs.get("PE", {})
    h = st.get("health", {})
    row = [st["date"], "PAPER", st.get("expiry", ""), st.get("strike", ""), LOTS, ce.get("entry"), ce.get("exit"),
           ce.get("reason", ""), pe.get("entry"), pe.get("exit"), pe.get("reason", ""), st.get("gross"),
           st.get("charges"), st.get("net"), st.get("margin"), h.get("calls"), h.get("fails"),
           (h.get("sum_ms", 0) // max(1, h.get("calls", 0))), h.get("max_ms"), st.get("note", "")]
    try:
        try:
            import gsheet_client
            gc = gsheet_client.service_account(SA_FILE)
        except ImportError:
            import gspread
            gc = gspread.service_account(filename=SA_FILE)
        sh = gc.open_by_key(SHEET_ID)
        try:
            ws = sh.worksheet("MStock_Test_Daily")
        except Exception:
            ws = sh.add_worksheet(title="MStock_Test_Daily", rows=300, cols=len(head) + 1)
            ws.update(range_name="A1", values=[head], value_input_option="RAW")
        ids = ws.col_values(1)
        if st["date"] in ids:
            ws.update(range_name=f"A{ids.index(st['date']) + 1}", values=[row], value_input_option="RAW")
        else:
            ws.append_row(row, value_input_option="RAW", table_range="A1")
    except Exception as e:
        log(f"Google Sheet: {e}")


# ------------------------------------------------------------------ day
def finish(b, st):
    gross = sum(leg_pnl(lg) for lg in st["legs"])
    ch = sum(charges(lg["entry"], lg["exit"], lg["qty"]) for lg in st["legs"] if lg.get("exit") is not None)
    st.update(gross=round(gross, 2), charges=round(ch, 2), net=round(gross - ch, 2), done=True)
    save_state(st)
    lines = [f"{lg['opt']} {lg['symbol']}: sold {lg['entry']} bought {lg['exit']} ({lg.get('reason')})"
             for lg in st["legs"]]
    tg("Day done\n" + "\n".join(lines) + f"\nGross ₹{gross:,.0f}, charges ₹{ch:,.0f}, net ₹{gross - ch:,.0f}\n"
       + Health(st).text())
    sheet_row(st)
    try:
        b.logout()
    except Exception:
        pass


def run():
    now = now_ist()
    day = now.date()
    if not ENABLED:
        log("MS_TEST_ENABLED=0: not running")
        return 0
    if not is_trading_day(day):
        log("Not a trading day")
        return 0
    st = load_state(day)
    if st.get("done"):
        log("Today already finished")
        return 0
    if now >= at(day, STOP_AT):
        log("Past the stop time")
        return 0
    b = mb.MStockBroker(log=log, alert=lambda m: tg(m, loud=True), state_dir=SHARED_STATE)
    try:
        b.login()
    except Exception as e:
        if not st.get("login_alerted"):
            st["login_alerted"] = True
            save_state(st)
            tg(f"❌ m.Stock login failed: {e}", loud=True)
        else:
            log(f"login failed: {e}")
        return 1
    hl = Health(st)

    if not st["legs"]:
        while now_ist() < at(day, ENTRY):
            time.sleep(10)
        if now_ist() > at(day, ENTRY) + dt.timedelta(minutes=20):
            st["note"] = "started after the entry window: no trade today"
            st["done"] = True
            save_state(st)
            tg("Started after 10:05: no test trade today")
            return 0
        master = b.load_index_master(day)
        opts = [o for o in master["options"] if o["name"] == "NIFTY"]
        exp = pick_expiry(day, [o["expiry"] for o in opts])
        spot = hl.timed(b.ltp, "NSE", [mb.SPOT["NIFTY"][1]]).get(mb.SPOT["NIFTY"][1])
        if not exp or not spot:
            tg(f"❌ no NIFTY expiry ({exp}) or spot ({spot}) from m.Stock: no trade today", loud=True)
            st.update(note="no expiry/spot", done=True)
            save_state(st)
            return 1
        k = atm_strike(spot)
        pair = {o["opt"]: o for o in opts if o["expiry"] == exp and abs(o["strike"] - k) < 0.01}
        if len(pair) != 2:
            tg(f"❌ NIFTY {k} CE/PE {exp} not in the m.Stock scrip master: no trade today", loud=True)
            st.update(note="strike missing", done=True)
            save_state(st)
            return 1
        px = hl.timed(b.ltp, "NFO", [pair["CE"]["token"], pair["PE"]["token"]])
        if len(px) != 2:
            time.sleep(3)
            px = hl.timed(b.ltp, "NFO", [pair["CE"]["token"], pair["PE"]["token"]])
        if len(px) != 2:
            tg("❌ no option prices from m.Stock at entry: no trade today", loud=True)
            st.update(note="no option prices", done=True)
            save_state(st)
            return 1
        t = now_ist().strftime("%H:%M:%S")
        for opt in ("CE", "PE"):
            o = pair[opt]
            e = px[o["token"]]
            st["legs"].append({"opt": opt, "symbol": o["symbol"], "token": o["token"], "qty": o["lot"] * LOTS,
                               "entry": e, "entry_time": t, "sl": mb.tick_up(e * (1 + SL_PCT / 100)), "last": e})
        st.update(expiry=exp, strike=k, spot=spot)
        st["margin"] = b.margin([("NFO", lg["token"], lg["qty"], "SELL") for lg in st["legs"]],
                                symbols={lg["token"]: lg["symbol"] for lg in st["legs"]},
                                prices={lg["token"]: lg["entry"] for lg in st["legs"]})
        save_state(st)
        tg(f"Paper SELL NIFTY {k} straddle ({exp}), spot {spot}\n"
           + "\n".join(f"{lg['opt']} {lg['symbol']} @ {lg['entry']} SL {lg['sl']} qty {lg['qty']}" for lg in st["legs"])
           + f"\nm.Stock margin for it: {('₹%s' % format(st['margin'], ',.0f')) if st.get('margin') else 'n/a'}")

    last_save = time.time()
    while True:
        now = now_ist()
        open_legs = [lg for lg in st["legs"] if lg.get("exit") is None]
        if not open_legs:
            break
        px = hl.timed(b.ltp, "NFO", [lg["token"] for lg in open_legs])
        if now >= at(day, EXIT):
            for lg in open_legs:
                p = px.get(lg["token"]) or lg.get("last") or lg["entry"]
                lg.update(exit=p, exit_time=now.strftime("%H:%M:%S"), reason="time exit")
            break
        for lg in step_legs(st["legs"], px, SL_PCT, now.strftime("%H:%M:%S")):
            tg(f"Paper SL hit: {lg['opt']} {lg['symbol']} bought back @ {lg['exit']} (entry {lg['entry']})")
        if time.time() - last_save > 60:
            save_state(st)
            last_save = time.time()
        time.sleep(POLL)
    finish(b, st)
    return 0


def main(argv):
    if argv[:1] == ["status"]:
        print(json.dumps(load_state(now_ist().date()), indent=1))
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
