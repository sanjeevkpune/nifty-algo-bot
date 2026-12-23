#!/usr/bin/env python3
"""
Hilega-Milega PAPER trading on AngelOne prices  --  PAPER ONLY, this script never places an order.

It follows the weekly NIFTY 500 alerts (hm_alerts.py, GitHub Actions, Friday evening). Every BUY / SELL
signal from the week ending HM_PAPER_START_WEEK onwards is "filled" at AngelOne's opening price of the
first trading day after the signal week (normally Monday), the same fill the alerts and the backtest use.

Rules = the NIFTY 500 "best setup" (backtest 19 Dec 2026, user chose it the same day):
  * capital Rs 40 lakh (HM_PAPER_CAPITAL), 15 slots (HM_PAPER_SLOTS): each buy is net worth / 15
    (capped by cash), whole shares, so gains are reinvested
  * the alerts only send BUYs while NIFTY 50 closes above its 10-week EMA; when there are more BUYs than
    free slots the highest momentum score (avg rank of 13-week + 52-week return) goes first, the rest are
    logged as SKIPPED (no free slot)
  * sell the whole position when the alert says SELL (weekly green line closed below red), or at +50%:
    checked on AngelOne daily highs, filled at the target (or the open if it opened above); no stop-loss
  * charges: AngelOne delivery estimate (Rs 20 or 0.1% brokerage, STT, stamp, exchange, SEBI, GST),
    same formula as the ETF bot
  * a state from the old F&O rules (version 1) is moved to state/paper_state_v1.json and a fresh
    account starts

Runs on the trading VM (cron 09:25 and 15:30 IST, Mon-Fri, from setup_vm_extras.sh). Each run:
  1. reads the alert state from the branch `hilega-milega-state` (public raw GitHub URL),
  2. logs in to AngelOne (data only), fills any signal whose fill day has come,
  3. sells positions that reached +50%, marks the rest at AngelOne LTP,
  4. writes tabs HM_Paper_Trades / HM_Paper_Daily of the V2 sheet (+ hidden HM_Paper_State backup),
  5. sends a Telegram message when something was bought, sold or skipped.
Runs are idempotent: a late run (e.g. Tuesday) still fills Monday's signals at Monday's open.

Usage:  python3 hilega_milega/hm_paper.py            run
        python3 hilega_milega/hm_paper.py status     print the portfolio, no login, no writes
        python3 hilega_milega/hm_paper.py --print    run but no Telegram / sheet writes (state still saved)

Settings (env or /etc/trade-config/config.env): HM_PAPER_ENABLED (1), HM_PAPER_CAPITAL (4000000),
HM_PAPER_SLOTS (15), HM_PAPER_START_WEEK (2026-12-24), HM_ALERT_STATE_URL / HM_ALERT_STATE_FILE,
HM_PAPER_STATE (state file), GSHEET_ID_V2, SERVICE_ACCOUNT_FILE, API_KEY / CLIENT_CODE / PIN / TOTP_SECRET
(HM_* versions of the four win if set).
"""
import datetime as dt
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)                                  # notify.py
sys.path.insert(0, os.path.join(REPO, "etf_dukan"))       # strategy.charges (same charge model as the ETF bot)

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


for _p in ("/etc/trade-config/config.env", os.path.join(HERE, "hm_paper.env")):
    _load_env(_p)


def env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


ENABLED = env("HM_PAPER_ENABLED", "1") not in ("0", "false", "no")
CAPITAL = float(env("HM_PAPER_CAPITAL", "4000000"))
SLOTS = max(1, int(float(env("HM_PAPER_SLOTS", "15"))))
TARGET = 0.50                     # +50% profit target, same as the alerts
START_WEEK = env("HM_PAPER_START_WEEK", "2026-12-24")    # first NIFTY 500 week (25 Dec is a holiday: week ends Thu 24)
ALERT_URL = env("HM_ALERT_STATE_URL",
                "https://raw.githubusercontent.com/sanjeevkpune/nifty-algo-bot/hilega-milega-state/state.json")
ALERT_FILE = env("HM_ALERT_STATE_FILE")
STATE_FILE = env("HM_PAPER_STATE", os.path.join(HERE, "state", "paper_state.json"))
CACHE_DIR = os.path.join(HERE, "cache")
SHEET_ID = env("HM_GSHEET_ID", env("GSHEET_ID_V2"))
SA_FILE = env("SERVICE_ACCOUNT_FILE", os.path.join(REPO, "service_account.json"))
if not os.path.isabs(SA_FILE):
    SA_FILE = os.path.join(REPO, SA_FILE)
API_KEY = env("HM_API_KEY", env("API_KEY"))
CLIENT_CODE = env("HM_CLIENT_CODE", env("CLIENT_CODE"))
PIN = env("HM_PIN", env("PIN"))
TOTP_SECRET = env("HM_TOTP_SECRET", env("TOTP_SECRET"))
NO_PRICE_GIVE_UP_DAYS = 10        # calendar days after the signal week before a fill with no price is dropped


def log(*a):
    print(f"[{dt.datetime.now(IST):%H:%M:%S}]", *a, flush=True)


def now_ist():
    return dt.datetime.now(IST)


def charge(side, value):
    from strategy import charges, STOCK
    return round(charges(side, STOCK, value), 2)


def r2(x, n=2):
    return None if x is None else round(float(x), n)


# ------------------------------------------------------------------ calendar
def is_trading_day(day):
    if day.weekday() >= 5:
        return False
    try:
        with open(os.path.join(REPO, "etf_dukan", "nse_holidays.txt")) as f:
            if day.isoformat() in {l.split("#")[0].strip() for l in f}:
                return False
    except OSError:
        pass
    return True


# ------------------------------------------------------------------ AngelOne (data only)
class Broker:
    SCRIP_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"

    def __init__(self):
        self.smart = None
        self.tokens = {}

    def login(self):
        import ao_session                      # one AngelOne session shared by every bot (ao_session.py)
        if ao_session.SHARED:
            self.smart = ao_session.connect("hilega-milega paper", log=log)
            return
        missing = [k for k, v in {"API_KEY": API_KEY, "CLIENT_CODE": CLIENT_CODE, "PIN": PIN,
                                  "TOTP_SECRET": TOTP_SECRET}.items() if not v]
        if missing:
            raise RuntimeError("missing AngelOne settings: " + ", ".join(missing))
        import pyotp
        from SmartApi import SmartConnect
        self.smart = SmartConnect(api_key=API_KEY)
        for attempt in range(3):
            try:
                res = self.smart.generateSession(CLIENT_CODE, PIN, pyotp.TOTP(TOTP_SECRET).now())
                if res and res.get("status"):
                    log("AngelOne session ok (data only)")
                    return
                log(f"login rejected: {res}")
            except Exception as e:
                log(f"login error: {e}")
            time.sleep(3)
        raise RuntimeError("AngelOne login failed 3 times")

    def logout(self):
        # Several bots share this AngelOne account (the live Adaptive Strangle among them). A logout could end
        # their sessions too, so it is skipped unless AO_ALLOW_LOGOUT=1; the session expires by itself at night.
        if os.environ.get("AO_ALLOW_LOGOUT", "0").strip() != "1":
            return
        try:
            if self.smart:
                self.smart.terminateSession(CLIENT_CODE)
        except Exception:
            pass

    def load_tokens(self, syms):
        os.makedirs(CACHE_DIR, exist_ok=True)
        cache = os.path.join(CACHE_DIR, "scrip_master_nse_eq.json")
        data = None
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 20 * 3600:
            with open(cache) as f:
                data = json.load(f)
        if data is None:
            try:
                raw = json.loads(urllib.request.urlopen(self.SCRIP_URL, timeout=120).read())
                data = {r["symbol"]: r["token"] for r in raw
                        if r.get("exch_seg") == "NSE" and str(r.get("symbol", "")).endswith("-EQ")}
                with open(cache, "w") as f:
                    json.dump(data, f)
            except Exception as e:
                if not os.path.exists(cache):
                    raise RuntimeError(f"AngelOne scrip master unavailable: {e}")
                with open(cache) as f:
                    data = json.load(f)
        for s in syms:
            t = data.get(f"{s}-EQ")
            if t:
                self.tokens[s] = str(t)
        return [s for s in syms if s not in self.tokens]

    def _candles(self, token, interval, frm, to):
        for attempt in range(4):
            try:
                res = self.smart.getCandleData({"exchange": "NSE", "symboltoken": token, "interval": interval,
                                                "fromdate": frm, "todate": to})
                if res and res.get("status"):
                    return res.get("data") or []
                log(f"candles not ok ({attempt + 1}): {str(res)[:120]}")
            except Exception as e:
                log(f"candles error ({attempt + 1}): {e}")
            time.sleep(min(2.0 * 2 ** attempt, 15))
        return None

    def first_open_after(self, sym, week, today):
        """(date, open) of the first trading day after `week` (YYYY-MM-DD), up to today. None = not yet / no data."""
        tok = self.tokens.get(sym)
        if not tok:
            return None
        d0 = dt.date.fromisoformat(week) + dt.timedelta(days=1)
        if d0 > today:
            return None
        rows = self._candles(tok, "ONE_DAY", f"{d0} 09:15", f"{today} 15:30")
        time.sleep(0.4)
        for c in sorted(rows or [], key=lambda c: str(c[0])):
            d = str(c[0])[:10]
            if d >= d0.isoformat() and float(c[1]) > 0:
                return d, float(c[1])
        # today's daily candle may not be published yet during market hours: use the first minute
        if is_trading_day(today) and now_ist().time() >= dt.time(9, 16):
            rows = self._candles(tok, "ONE_MINUTE", f"{today} 09:15", f"{today} 09:30")
            time.sleep(0.4)
            for c in sorted(rows or [], key=lambda c: str(c[0])):
                if str(c[0])[:10] == today.isoformat() and float(c[1]) > 0:
                    return today.isoformat(), float(c[1])
        return None

    def daily_bars(self, sym, frm, to):
        """[(date, open, high)] of daily candles from `frm` to `to` (dates). None = no data."""
        tok = self.tokens.get(sym)
        if not tok or frm > to:
            return None
        rows = self._candles(tok, "ONE_DAY", f"{frm} 09:15", f"{to} 15:30")
        time.sleep(0.4)
        if rows is None:
            return None
        return [(str(c[0])[:10], float(c[1]), float(c[2])) for c in sorted(rows, key=lambda c: str(c[0]))
                if float(c[1]) > 0]

    def ltp_many(self, syms):
        toks = {self.tokens[s]: s for s in syms if s in self.tokens}
        out, items = {}, list(toks)
        for i in range(0, len(items), 50):
            for attempt in range(3):
                try:
                    res = self.smart.getMarketData("LTP", {"NSE": items[i:i + 50]})
                    if res and res.get("status") and res.get("data"):
                        for q in res["data"].get("fetched", []):
                            p = float(q.get("ltp", 0) or 0)
                            if p > 0:
                                out[toks[str(q.get("symbolToken"))]] = p
                        break
                except Exception as e:
                    log(f"LTP error: {e}")
                time.sleep(1.2)
            time.sleep(1.1)
        return out


# ------------------------------------------------------------------ state
STATE_VERSION = 2                 # 2 = NIFTY 500 best setup (15 slots, +50% target)


def new_state():
    return {"version": STATE_VERSION, "rules": "n500-best-setup", "mode": "paper", "capital": CAPITAL, "slots": SLOTS,
            "start_week": START_WEEK, "started": now_ist().strftime("%Y-%m-%d %H:%M"), "cash": CAPITAL,
            "realised": 0.0, "positions": {}, "trades": [], "done": [], "daily": [], "last_run": None}


def migrate(st):
    """A state from the old F&O rules (Rs 50k per buy, no target) is archived and a fresh account starts."""
    if st.get("version", 1) >= STATE_VERSION:
        return st, None
    arch = os.path.join(os.path.dirname(STATE_FILE), "paper_state_v1.json")
    try:
        os.makedirs(os.path.dirname(arch), exist_ok=True)
        with open(arch, "w") as f:
            json.dump(st, f, indent=1, default=str)
    except OSError as e:
        log(f"could not archive the old paper state: {e}")
    b = book(st) if st.get("trades") is not None and "capital" in st else {}
    note = (f"Switched to the NIFTY 500 best setup: the old F&O paper account (net worth "
            f"{lakh(b['net_worth']) if b.get('net_worth') else '?'}, {b.get('open', 0)} open) is archived and a fresh "
            f"{lakh(CAPITAL)} account starts with {SLOTS} slots from the week ending {START_WEEK}.")
    log(note)
    return new_state(), note


def resize_unused(st):
    """HM_PAPER_CAPITAL / HM_PAPER_SLOTS changed (dashboard, ₹40L Plan B settings) before the account's first trade:
    take the new size. Once it has traded, the size stays, so the results stay comparable. -> note or None."""
    if st.get("trades") or st.get("positions") or (st.get("capital"), st.get("slots")) == (CAPITAL, SLOTS):
        return None
    st.update(capital=CAPITAL, cash=CAPITAL, slots=SLOTS)
    note = f"Paper account size changed before its first trade: {lakh(CAPITAL)}, {SLOTS} slots."
    log(note)
    return note


def load_state(sheet):
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    if sheet:
        try:
            st = sheet.restore_state()
            if st:
                log("state restored from the sheet's HM_Paper_State tab")
                return st
        except Exception as e:
            log(f"no state in the sheet ({e}); starting fresh")
    return new_state()


def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1, default=str)
    os.replace(tmp, STATE_FILE)


def _alert_state_from_git():
    """state.json from the hilega-milega-state branch, read with git. Works when the repo is private: on the VM,
    startup.sh saves the read-only deploy key as this repo's core.sshCommand."""
    def git(*a):
        return subprocess.run(["git", "-C", REPO, *a], capture_output=True, text=True, timeout=120)
    r = git("fetch", "-q", "origin", "hilega-milega-state")
    if r.returncode != 0:
        raise RuntimeError(f"git fetch failed: {r.stderr.strip()[-200:]}")
    r = git("show", "FETCH_HEAD:state.json")
    if r.returncode != 0:
        raise RuntimeError(f"git show failed: {r.stderr.strip()[-200:]}")
    return json.loads(r.stdout)


def fetch_alert_state():
    if ALERT_FILE:
        with open(ALERT_FILE) as f:
            return json.load(f)
    if os.path.isdir(os.path.join(REPO, ".git")):
        try:
            return _alert_state_from_git()
        except Exception as e:                      # e.g. no deploy key yet: the public URL below still works
            log(f"alert state via git failed ({e}); trying {ALERT_URL}")
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(f"{ALERT_URL}?t={int(time.time())}", headers={"User-Agent": "hm-paper"})
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception as e:
            last = e
            time.sleep(3)
    raise RuntimeError(f"could not read the alert state ({last})")


def actionable(alert, st):
    """BUY / SELL alert lines not yet handled, oldest week first; per week sells first, buys by momentum score."""
    done, out = set(st["done"]), []
    for s in alert.get("signals", []):
        kind = s.get("signal")
        if kind not in ("BUY", "SELL") or str(s.get("signal_week")) < st["start_week"]:
            continue
        key = f"{kind}|{s['signal_week']}|{s['sym']}"
        if key in done:
            continue
        done.add(key)
        out.append(dict(s, key=key))
    sc = lambda s: s.get("score") if s.get("score") is not None else -1e9
    out.sort(key=lambda s: (s["signal_week"], s["signal"] != "SELL", -sc(s)))
    return out


def held_days(d0, d1):
    return (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days


def net_worth(st):
    return st["cash"] + sum(p["qty"] * p.get("last_px", p["entry_px"]) for p in st["positions"].values())


def close_position(st, sym, day, px, reason, extra=None):
    pos = st["positions"].pop(sym)
    qty = pos["qty"]
    value = qty * px
    ch = charge("SELL", value)
    pnl = value - ch - pos["cost"]
    st["cash"] += value - ch
    st["realised"] += pnl
    t = next(t for t in st["trades"] if t["id"] == pos["id"])
    t.update(status="CLOSED", exit_reason=reason, exit_date=day, exit_px=r2(px), sell_value=r2(value), sell_charges=ch,
             last_px=r2(px), pnl=r2(pnl), ret_pct=r2(pnl / pos["cost"] * 100),
             days_held=held_days(pos["entry_date"], day), **(extra or {}))
    return {"kind": "TARGET" if reason.startswith("+") else "SELL", "sym": sym, "qty": qty, "px": px, "date": day,
            "pnl": pnl, "ret_pct": pnl / pos["cost"] * 100, "entry_px": pos["entry_px"]}


def check_targets(st, broker, today, ltp=None):
    """+50% target on AngelOne daily highs since the last check (fill at target, or the open if it opened above).
    Today's candle may not be published yet during market hours: then LTP at or above the target sells at LTP."""
    events = []
    for sym in list(st["positions"]):
        p = st["positions"][sym]
        tgt = p.get("target_px") or p["entry_px"] * (1 + TARGET)
        frm = (dt.date.fromisoformat(p["checked_to"]) + dt.timedelta(days=1)) if p.get("checked_to") \
            else dt.date.fromisoformat(p["entry_date"])
        hit = None
        bars = broker.daily_bars(sym, frm, today) if frm <= today else []
        for d, o, h in bars or []:
            if d < frm.isoformat():
                continue
            if h >= tgt:
                hit = (d, tgt if d == p["entry_date"] else max(o, tgt))
                break
        if bars is not None and not hit:
            done = [d for d, _, _ in bars if d < today.isoformat()]
            if done:
                p["checked_to"] = max(done)
        if not hit and ltp and ltp.get(sym, 0) >= tgt:
            hit = (today.isoformat(), ltp[sym])
        if hit:
            events.append(close_position(st, sym, hit[0], hit[1], "+50% target"))
    return events


def process(st, acts, broker, today):
    """Fill what can be filled. Returns the list of events of this run."""
    events = []
    for s in acts:
        sym, week = s["sym"], s["signal_week"]
        pos = st["positions"].get(sym)
        if s["signal"] == "SELL" and not pos:
            st["done"].append(s["key"])           # a sell for a stock the paper account never bought
            continue
        if s["signal"] == "BUY" and pos:
            st["done"].append(s["key"])
            continue
        fill = broker.first_open_after(sym, week, today)
        if fill is None:
            if (today - dt.date.fromisoformat(week)).days > NO_PRICE_GIVE_UP_DAYS:
                st["done"].append(s["key"])
                note = "no AngelOne price"
                if s["signal"] == "BUY":
                    st["trades"].append(skip_row(s, note))
                events.append({"kind": "SKIP" if s["signal"] == "BUY" else "SELL-STUCK", "sym": sym, "note": note})
            continue                                # not yet: try again next run
        day, px = fill
        if s["signal"] == "SELL":
            events.append(close_position(st, sym, day, px, "green below red",
                                         dict(sell_signal_week=week, sell_rsi=s.get("rsi"))))
        elif len(st["positions"]) >= st.get("slots", SLOTS):
            st["trades"].append(skip_row(s, f"no free slot ({st.get('slots', SLOTS)} held)", day, px))
            events.append({"kind": "SKIP", "sym": sym, "note": "no free slot"})
        else:
            size = net_worth(st) / st.get("slots", SLOTS)
            qty = int(min(size, st["cash"] / 1.002) // px)        # keep a little cash back for charges
            if qty < 1:
                note = f"price ₹{px:,.0f} is above the slot size (₹{size:,.0f})" if px > size else f"not enough cash (₹{st['cash']:,.0f} left)"
                st["trades"].append(skip_row(s, note, day, px))
                events.append({"kind": "SKIP", "sym": sym, "note": note})
            else:
                value = qty * px
                ch = charge("BUY", value)
                tid = f"{sym}-{week}"
                st["cash"] -= value + ch
                st["positions"][sym] = {"id": tid, "qty": qty, "entry_date": day, "entry_px": px, "cost": value + ch,
                                        "signal_week": week, "last_px": px, "target_px": r2(px * (1 + TARGET)),
                                        "checked_to": None}
                st["trades"].append({"id": tid, "sym": sym, "status": "OPEN", "signal_week": week,
                                     "buy_rsi": s.get("rsi"), "score": s.get("score"), "roc52w_pct": s.get("roc52w_pct"),
                                     "entry_date": day, "entry_px": r2(px), "target_px": r2(px * (1 + TARGET)), "qty": qty,
                                     "buy_value": r2(value), "buy_charges": ch, "sell_signal_week": None, "sell_rsi": None,
                                     "exit_reason": None, "exit_date": None, "exit_px": None, "sell_value": None,
                                     "sell_charges": None, "last_px": r2(px), "pnl": None, "ret_pct": None, "days_held": 0,
                                     "note": f"slot {len(st['positions'])}/{st.get('slots', SLOTS)}"})
                events.append({"kind": "BUY", "sym": sym, "qty": qty, "px": px, "date": day, "value": value,
                               "score": s.get("score")})
        st["done"].append(s["key"])
    return events


def skip_row(s, note, day=None, px=None):
    return {"id": f"{s['sym']}-{s['signal_week']}", "sym": s["sym"], "status": "SKIPPED", "signal_week": s["signal_week"],
            "buy_rsi": s.get("rsi"), "score": s.get("score"), "roc52w_pct": s.get("roc52w_pct"), "entry_date": day,
            "entry_px": r2(px) if px else None,
            "qty": 0, "note": note}


def mark(st, ltp, today):
    for sym, p in st["positions"].items():
        if sym in ltp:
            p["last_px"] = ltp[sym]
        t = next((t for t in st["trades"] if t["id"] == p["id"]), None)
        if t:
            sell_ch = charge("SELL", p["qty"] * p["last_px"])
            pnl = p["qty"] * p["last_px"] - sell_ch - p["cost"]          # what selling now would book, after charges
            t.update(last_px=r2(p["last_px"]), pnl=r2(pnl), ret_pct=r2(pnl / p["cost"] * 100),
                     days_held=held_days(p["entry_date"], today.isoformat()))


def book(st):
    pos = st["positions"].values()
    invested = sum(p["cost"] for p in pos)
    value = sum(p["qty"] * p["last_px"] for p in pos)
    open_pnl = sum(t["pnl"] or 0 for t in st["trades"] if t["status"] == "OPEN")
    closed = [t for t in st["trades"] if t["status"] == "CLOSED"]
    wins = sum(1 for t in closed if (t.get("pnl") or 0) > 0)
    total = st["realised"] + open_pnl
    return {"cash": r2(st["cash"], 0), "invested": r2(invested, 0), "value": r2(value, 0), "open_pnl": r2(open_pnl, 0),
            "realised": r2(st["realised"], 0), "total_pnl": r2(total, 0), "net_worth": r2(st["capital"] + total, 0),
            "return_pct": r2(total / st["capital"] * 100), "open": len(st["positions"]), "closed": len(closed),
            "slots": st.get("slots", SLOTS), "targets": sum(1 for t in closed if t.get("exit_reason") == "+50% target"),
            "win_rate_pct": r2(wins / len(closed) * 100, 1) if closed else None,
            "skipped": sum(1 for t in st["trades"] if t["status"] == "SKIPPED")}


def daily_row(st, today):
    b = book(st)
    row = dict(date=today.isoformat(), time=now_ist().strftime("%H:%M"), capital=r2(st["capital"], 0), **b)
    st["daily"] = [d for d in st["daily"] if d["date"] != row["date"]] + [row]
    return row


# ------------------------------------------------------------------ Google Sheet
TRADE_HEAD = ["Trade id", "Symbol", "Status", "Buy signal week", "Buy RSI", "Momentum score", "1Y gain % at signal",
              "Buy date", "Buy price", "Target price", "Qty", "Buy value ₹", "Buy charges ₹", "Sell signal week", "Sell RSI",
              "Exit reason", "Sell date", "Sell price", "Sell value ₹", "Sell charges ₹", "Last price",
              "P&L ₹ (after charges)", "Return %", "Days held", "Note"]
TRADE_KEYS = ["id", "sym", "status", "signal_week", "buy_rsi", "score", "roc52w_pct", "entry_date", "entry_px", "target_px",
              "qty", "buy_value", "buy_charges", "sell_signal_week", "sell_rsi", "exit_reason", "exit_date", "exit_px",
              "sell_value", "sell_charges", "last_px", "pnl", "ret_pct", "days_held", "note"]
DAILY_HEAD = ["Date", "Time (IST)", "Capital ₹", "Cash ₹", "Invested ₹ (cost)", "Market value ₹", "Open P&L ₹",
              "Booked P&L ₹", "Total P&L ₹", "Net worth ₹", "Return %", "Open positions", "Closed trades", "Win rate %",
              "Skipped signals", "Slots", "Target exits"]
DAILY_KEYS = ["date", "time", "capital", "cash", "invested", "value", "open_pnl", "realised", "total_pnl", "net_worth",
              "return_pct", "open", "closed", "win_rate_pct", "skipped", "slots", "targets"]
STATE_TAB = "HM_Paper_State"


def sheet_tables(st):
    rows = lambda items, keys: [["" if it.get(k) is None else it.get(k) for k in keys] for it in items]
    order = {"OPEN": 0, "CLOSED": 1, "SKIPPED": 2}
    trades = sorted(st["trades"], key=lambda t: (order.get(t["status"], 3),
                                                 str(t.get("exit_date") or t.get("entry_date") or t["signal_week"])))
    opn = [t for t in trades if t["status"] == "OPEN"]
    rest = sorted([t for t in trades if t["status"] != "OPEN"],
                  key=lambda t: str(t.get("exit_date") or t.get("entry_date") or t["signal_week"]), reverse=True)
    return {"HM_Paper_Trades": [TRADE_HEAD] + rows(opn + rest, TRADE_KEYS),
            "HM_Paper_Daily": [DAILY_HEAD] + rows(list(reversed(st["daily"])), DAILY_KEYS)}


class Sheet:
    CHUNK = 45000

    def __init__(self):
        import gspread
        self.sh = gspread.service_account(filename=SA_FILE).open_by_key(SHEET_ID)

    def _ws(self, title, rows, cols, hide=False):
        try:
            return self.sh.worksheet(title)
        except Exception:
            ws = self.sh.add_worksheet(title=title, rows=rows, cols=cols)
            if hide:
                try:
                    ws.hide()
                except Exception:
                    pass
            return ws

    def write(self, st):
        for name, vals in sheet_tables(st).items():
            ws = self._ws(name, max(200, len(vals) + 50), len(vals[0]) + 2)
            if ws.row_count < len(vals) + 10:
                ws.add_rows(len(vals) + 50 - ws.row_count)
            ws.batch_clear(["A1:Z"])
            ws.update(range_name="A1", values=vals, value_input_option="RAW")
            try:
                ws.freeze(rows=1)
            except Exception:
                pass

    def backup_state(self, st):
        txt = json.dumps(st, separators=(",", ":"), default=str)
        chunks = [txt[i:i + self.CHUNK] for i in range(0, len(txt), self.CHUNK)]
        ws = self._ws(STATE_TAB, max(50, len(chunks) + 5), 2, hide=True)
        ws.clear()
        ws.update(range_name=f"A1:A{len(chunks)}", values=[[c] for c in chunks], value_input_option="RAW")
        ws.update(range_name="B1", values=[[f"saved {now_ist():%Y-%m-%d %H:%M} IST by hm_paper.py, do not edit"]],
                  value_input_option="RAW")

    def restore_state(self):
        txt = "".join(self.sh.worksheet(STATE_TAB).col_values(1))
        return json.loads(txt) if txt else None


def open_sheet():
    if not (SHEET_ID and os.path.exists(SA_FILE)):
        log("Google Sheet not configured (GSHEET_ID_V2 / service_account.json): skipped")
        return None
    try:
        return Sheet()
    except Exception as e:
        log(f"Google Sheet open failed: {e}")
        return None


# ------------------------------------------------------------------ Telegram
def lakh(x):
    return f"₹{x / 1e5:,.2f}L"


def message(st, events, today, note=None):
    b = book(st)
    L = [f"🧪 Hilega-Milega PAPER · NIFTY 500 (AngelOne prices) · {today:%a %d %b %Y}"]
    if note:
        L.append("ℹ️ " + note)
    sells = [e for e in events if e["kind"] == "SELL"]
    tgts = [e for e in events if e["kind"] == "TARGET"]
    buys = [e for e in events if e["kind"] == "BUY"]
    skips = [e for e in events if e["kind"] in ("SKIP", "SELL-STUCK")]
    if sells:
        L.append(f"🔴 Sold {len(sells)} at the open:")
        L += [f"• {e['sym']} {e['qty']} @ {e['px']:,.2f} (bought {e['entry_px']:,.2f}) → ₹{e['pnl']:+,.0f} ({e['ret_pct']:+.1f}%)"
              for e in sells]
    if tgts:
        L.append(f"🎯 +50% target hit, sold {len(tgts)}:")
        L += [f"• {e['sym']} {e['qty']} @ {e['px']:,.2f} on {e['date']} (bought {e['entry_px']:,.2f}) → ₹{e['pnl']:+,.0f}"
              for e in tgts]
    if buys:
        L.append(f"🟢 Bought {len(buys)} at the open (net worth / {st.get('slots', SLOTS)} each, best momentum first):")
        L += [f"• {e['sym']} {e['qty']} @ {e['px']:,.2f} = ₹{e['value']:,.0f}"
              + (f" · score {e['score']:.0f}" if e.get("score") is not None else "") for e in buys]
    if skips:
        L.append("Skipped: " + ", ".join(f"{e['sym']} ({e['note']})" for e in skips))
    L.append(f"📊 Net worth {lakh(b['net_worth'])} ({b['return_pct']:+.2f}%) · cash {lakh(b['cash'])} · "
             f"{b['open']}/{b['slots']} slots (P&L ₹{b['open_pnl']:+,.0f}) · booked ₹{b['realised']:+,.0f}"
             + (f" · {b['closed']} closed, {b['win_rate_pct']}% won" if b["closed"] else ""))
    L.append("Sheet tabs HM_Paper_Trades / HM_Paper_Daily · dashboard tab \"Hilega-Milega paper\". No real orders.")
    return "\n".join(L)


def tg(text, loud=None):
    try:
        import notify
        notify.send("", text, loud=loud, retry=True)
    except Exception as e:
        log(f"Telegram error: {e}")


# ------------------------------------------------------------------ main
def run(print_only=False, broker=None, today=None):
    today = today or now_ist().date()
    if not ENABLED:
        log("HM_PAPER_ENABLED=0: nothing to do")
        return 0
    if not is_trading_day(today):
        log(f"{today} is not a trading day")
        return 0
    sheet = None if print_only else open_sheet()
    st, switch_note = migrate(load_state(sheet))
    switch_note = switch_note or resize_unused(st)
    alert = fetch_alert_state()
    acts = actionable(alert, st)
    syms = sorted({a["sym"] for a in acts} | set(st["positions"]))
    log(f"alert state week {alert.get('last_week')} · {len(acts)} signal(s) to handle · {len(st['positions'])} open")
    broker = broker or Broker()
    events = []
    try:
        if syms:
            if broker.smart is None:
                broker.login()
            missing = broker.load_tokens(syms)
            if missing:
                log("not in AngelOne scrip master: " + ", ".join(missing))
            events = process(st, acts, broker, today)
            ltp = broker.ltp_many(list(st["positions"]))
            events += check_targets(st, broker, today, ltp)
            mark(st, ltp, today)
    finally:
        if broker.smart is not None and not isinstance(broker, FakeBrokerBase):
            broker.logout()
    row = daily_row(st, today)
    st["last_run"] = now_ist().strftime("%Y-%m-%d %H:%M")
    save_state(st)
    msg = message(st, events, today, switch_note)
    log("\n" + msg)
    log(f"book: {row}")
    if print_only:
        return 0
    note = ""
    if sheet:
        try:
            sheet.write(st)
            sheet.backup_state(st)
        except Exception as e:
            log(f"sheet write failed: {e}")
            note = f"\n⚠️ Google Sheet not updated: {str(e)[:150]}"
    if events or note or switch_note:
        tg(msg + note, loud=bool([e for e in events if e["kind"] in ("BUY", "SELL", "TARGET")]) or None)
    return 0


class FakeBrokerBase:      # tests subclass this so run() does not try to log out
    pass


def status():
    if not os.path.exists(STATE_FILE):
        print("no paper state yet")
        return 0
    with open(STATE_FILE) as f:
        st = json.load(f)
    print(json.dumps(book(st), indent=1))
    for s, p in sorted(st["positions"].items()):
        print(f"{s:14s} {p['qty']:>6} @ {p['entry_px']:>10,.2f}  last {p['last_px']:>10,.2f}  since {p['entry_date']}")
    return 0


def main(argv):
    if "status" in argv:
        return status()
    try:
        return run(print_only="--print" in argv)
    except Exception as e:
        log(f"run failed: {e}")
        if "--print" not in argv:
            tg(f"⚠️ Hilega-Milega paper run failed: {str(e)[:200]}. The next run (09:25 / 15:30) tries again.")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
