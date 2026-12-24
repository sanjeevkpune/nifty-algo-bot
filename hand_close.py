"""
hand_close.py  --  notice when the user has closed a bot's LIVE position by hand at AngelOne (10 Dec 2026).

The user sometimes closes a position in the AngelOne app (live chart, news, own view). Before this, a bot kept the
leg in its state: the dashboard showed it as live, the sheet row stayed OPEN, and the bot could later roll, reverse
or re-enter on it. Every live bot now asks this module, while it holds a position:

    found = hand_close.check("macd_ha", legs, fetch)

and gets back the legs that are confirmed closed at AngelOne by someone else, with the user's real fill price. The
bot then books the exit in its own state / sheet tab / Live P&L, cancels its own resting stop for that leg, stops
managing it, and does not open it again (each bot's own rule, see its code).

Safety rules (a feed gap or a slow position book must never look like a close):
  * READ ONLY. This module never places, modifies or cancels an order. It reads AngelOne's position book (and the
    trade book only when a leg looks closed), through the bot's own saved shared session.
  * An unreadable position book means "nothing known": no leg is ever marked closed on a failed read.
  * AngelOne's net quantity for the strike (same exchange, same product: INTRADAY vs CARRYFORWARD), MINUS what every
    OTHER live bot's state file says it holds there, must be exactly zero. A partial close or a quantity in the other
    direction is only reported (Telegram, once), never acted on.
  * Evidence of a close: today's position book row shows the closing side traded (a BUY on a short leg). Without
    that row (the leg is simply missing) an INTRADAY leg is never marked closed; a CARRYFORWARD leg (closed on an
    earlier day) is, but only after HC_ABSENT_READS reads over HC_ABSENT_SECS.
  * Each finding must repeat on HC_CONFIRM_READS separate position-book reads at least HC_CONFIRM_SECS apart, and a
    leg opened less than HC_GRACE_SECS ago is not checked (the book lags a new order).
  * Only 09:20-15:30 IST on the bot's clock.

Request budget: the position book is fetched at most once per HC_BOOK_MAX_AGE seconds for ALL bots together (one
shared cache file, state/ao_books.json, file-locked); the live desk dashboard reads the same cache. That is about
60 getPosition calls an hour for the whole VM, well inside AngelOne's limits, and nothing is added to the price
(getMarketData) budget of PR 52. The trade book is read only when a leg looks closed.

Fill price, best first: AngelOne's trade book today (orders that are not the bot's own) -> a price typed in the V2
sheet tab 'Hand exits' (Bot, Symbol, Exit price; for a carry-forward leg closed on an earlier day, whose fills are no
longer in today's trade book) -> the position book's average price for the day -> nothing (the bot then holds the leg
untouched until HC_PRICE_WAIT_UNTIL, asks on Telegram for the price, and after that books it at the last price).

Switch off with HAND_CLOSE=0 in config.env (the bots then behave as before).
"""
import datetime as dt
import fcntl
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _hhmm(s):
    h, m = (int(x) for x in s.split(":"))
    return h, m


ENABLED = _env("HAND_CLOSE", "1").lower() not in ("0", "false", "no")
# Offline tests (LIVE_LEDGER_OFF=1, set by every test run) must never write the real shared book cache on the VM:
# a fake position book there would be read by the live bots. They get a temp folder unless they name one.
_TEST = _env("LIVE_LEDGER_OFF", "").lower() in ("1", "true", "yes")
STATE_DIR = _env("HAND_CLOSE_STATE_DIR") or (os.path.join(__import__("tempfile").gettempdir(), "hand_close_test")
                                              if _TEST else os.path.join(HERE, "state"))
BOOK_MAX_AGE = float(_env("HC_BOOK_MAX_AGE", "55"))       # seconds a cached position / trade book is reused
CHECK_EVERY = float(_env("HC_CHECK_EVERY", "60"))          # loop bots: seconds between checks
GRACE_SECS = float(_env("HC_GRACE_SECS", "180"))           # a leg opened less than this ago is not checked
CONFIRM_READS = int(_env("HC_CONFIRM_READS", "2"))
CONFIRM_SECS = float(_env("HC_CONFIRM_SECS", "60"))
ABSENT_READS = int(_env("HC_ABSENT_READS", "3"))
ABSENT_SECS = float(_env("HC_ABSENT_SECS", "600"))
WINDOW = (_hhmm(_env("HC_FROM", "09:20")), _hhmm(_env("HC_UNTIL", "15:30")))
PRICE_WAIT_UNTIL = _hhmm(_env("HC_PRICE_WAIT_UNTIL", "15:00"))
TAB = _env("HC_SHEET_TAB", "Hand exits")
TAB_HEAD = ["Date closed", "Bot", "Symbol", "Qty", "Exit price", "Note"]

INTRADAY = {"INTRADAY", "MIS"}
CF = {"CARRYFORWARD", "NRML"}

BOT_NAMES = {"adaptive": "Adaptive Strangle", "lemonn_ao_v3": "Lemonn v3", "lemonn_ao_v4": "Lemonn v4",
             "sns": "Sunshine & Sunset", "macd_ha": "MACD HA", "sahi_btst": "SAHI BTST",
             "strangle_45_21": "45-21 DTE strangle", "orb_retest": "ORB Retest",
             "etf_dukan": "ETF ki Dukan",
             "ob_ce3": "CE buy 3-min", "ob_pe3": "PE buy 3-min", "ob_ce5": "CE buy 5-min", "btst625": "62.5 BTST"}
DASH_ID = {"adaptive": "adaptive", "lemonn_ao_v3": "v3", "lemonn_ao_v4": "v4", "sns": "sns", "macd_ha": "mha",
           "sahi_btst": "sb", "strangle_45_21": "s45", "orb_retest": "orb",
           "ob_ce3": "ce3", "ob_pe3": "pe3", "ob_ce5": "ce5", "btst625": "b62"}
REASON = "CLOSED BY HAND at AngelOne"


def now_ist():
    return dt.datetime.now(IST)


def pclass(product):
    """'I' for INTRADAY / MIS, 'CF' for CARRYFORWARD / NRML."""
    return "CF" if str(product or "").upper() in CF else "I"


def _read(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, default=str)
    os.replace(tmp, path)


def _f(x):
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


# ------------------------------------------------------------------ shared, cached AngelOne books
def book(fetch, name="position", max_age=None, state_dir=None):
    """(rows, fetched_at) of AngelOne's position book ("position") or trade book ("tradeBook"), shared by every bot
    on the VM through state/ao_books.json. A copy younger than max_age seconds is reused; otherwise fetch(name) is
    called once (under a file lock, so two bots never fetch together). (None, None) when it cannot be read."""
    max_age = BOOK_MAX_AGE if max_age is None else max_age
    path = os.path.join(state_dir or STATE_DIR, "ao_books.json")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lk = open(path + ".lock", "w")
    except Exception:
        lk = None
    try:
        if lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
        data = _read(path, {}) or {}
        ent = data.get(name) or {}
        if ent.get("at") and time.time() - float(ent["at"]) < max_age and isinstance(ent.get("rows"), list):
            return ent["rows"], float(ent["at"])
        try:
            res = fetch(name)
        except Exception as e:
            res = {"status": False, "message": str(e)}
        if not (isinstance(res, dict) and res.get("status")):
            return None, None
        rows = res.get("data") or []
        if not isinstance(rows, list):
            rows = []
        at = time.time()
        data[name] = {"at": at, "rows": rows}
        try:
            _write(path, data)
        except Exception:
            pass
        return rows, at
    finally:
        if lk:
            lk.close()


def fetch_from(obj):
    """fetch(name) for book(): obj is an AngelBroker-like helper with _call(name), or a SmartConnect."""
    if hasattr(obj, "_call"):
        return lambda name: obj._call(name)
    return lambda name: getattr(obj, name)()


# ------------------------------------------------------------------ what the other live bots hold
def _add(out, exch, cls, token, side, qty):
    if token is None or not qty:
        return
    k = (str(exch), cls, str(token))
    out[k] = out.get(k, 0) + (-int(qty) if str(side).upper() == "SELL" else int(qty))


def _live_state(state_dir, stem):
    """A carry-forward bot's LIVE state: its state file when the bot is LIVE, else the file it parked when it was
    switched to PAPER (<stem>_live.json): LIVE positions left open at that switch are still held at AngelOne."""
    st = _read(os.path.join(state_dir, f"{stem}.json")) or {}
    if str(st.get("mode", "PAPER")).upper() == "LIVE":
        return st
    st = _read(os.path.join(state_dir, f"{stem}_live.json")) or {}
    return st if str(st.get("mode", "LIVE")).upper() == "LIVE" else {}


def live_holdings(today, exclude=None, root=None):
    """{(exch, 'I'/'CF', token): signed qty} that each LIVE bot's own state file says it holds now, without the bot
    named `exclude`. Paper bots hold nothing at AngelOne. Unreadable files count as holding nothing."""
    root = root or HERE
    sd = _env("LEMONN_STATE_DIR", os.path.join(root, "state"))
    ymd = f"{today:%Y%m%d}"
    out = {}
    if exclude != "adaptive":
        st = _read(os.path.join(root, f"run_lock_{today}_live.json"))
        if st and not st.get("paper", False):
            for d in st.get("legs") or []:
                if d.get("active"):
                    _add(out, "NFO", "I", d.get("token"), d.get("side"), d.get("qty"))
    for name in ("lemonn_ao_v3", "lemonn_ao_v4", "ob_ce3", "ob_pe3", "ob_ce5"):   # ob_*: option_buy/ (INTRADAY buys)
        if name == exclude:
            continue
        st = _read(os.path.join(sd, f"{name}_{ymd}.json"))
        if not st or st.get("paper", True):
            continue
        for d in st.get("legs") or []:
            if d.get("active"):
                _add(out, st.get("exch", "NFO"), "I", d.get("token"), d.get("side"), d.get("qty"))
    if exclude != "sns":
        st = _read(os.path.join(_env("SNS_STATE_DIR", os.path.join(root, "sunshine_sunset", "state")), f"sns_{ymd}.json"))
        if st and str(st.get("mode", "PAPER")).upper() == "LIVE":
            for s in (st.get("sessions") or {}).values():
                for d in (s.get("legs") or {}).values():
                    if d.get("entry") is not None and d.get("exit") is None:
                        _add(out, st.get("exch", "NFO"), "I", d.get("token"), d.get("side"), d.get("qty"))
    if exclude != "macd_ha":
        st = _live_state(os.path.join(root, "macd_ha", "state"), "macd_ha_state")
        pos = st.get("position")
        if pos:
            for leg, side in ((pos.get("short") or {}, "SELL"), (pos.get("hedge") or {}, "BUY")):
                if leg.get("exit") is None:
                    _add(out, "NFO", "CF", leg.get("token"), side, pos.get("qty"))
    if exclude != "sahi_btst":
        st = _live_state(os.path.join(root, "sahi_btst", "state"), "sahi_btst_state")
        if st:
            for p in st.get("positions") or []:
                _add(out, p.get("exch", "NFO"), "CF", p.get("token"), "BUY",
                     int(p.get("qty") or 0) - int(p.get("qty_sold") or 0))
    if exclude != "btst625":      # 62.5 BTST (btst625/, SAHI engine): CARRYFORWARD buys
        st = _live_state(os.path.join(root, "btst625", "state"), "btst625_state")
        if st:
            for p in st.get("positions") or []:
                _add(out, p.get("exch", "NFO"), "CF", p.get("token"), "BUY",
                     int(p.get("qty") or 0) - int(p.get("qty_sold") or 0))
    if exclude != "strangle_45_21":
        st = _live_state(os.path.join(root, "strangle_45_21", "state"), "s45_state")
        pos = st.get("position")
        for n in ("ce", "pe"):
            leg = (pos or {}).get(n) or {}
            if leg.get("exit") is None:
                _add(out, "NFO", "CF", leg.get("token"), "SELL", int(leg.get("qty") or 0) - int(leg.get("qty_closed") or 0))
    if exclude != "orb_retest":
        st = _read(os.path.join(root, "orb_retest", "state", "orb_state.json")) or {}
        tr = st.get("trade") if str(st.get("mode", "PAPER")).upper() == "LIVE" else None
        for n, side in (("short", "SELL"), ("hedge", "BUY")):
            leg = (tr or {}).get(n) or {}
            if leg.get("entry") is not None and leg.get("exit") is None:
                _add(out, "NFO", "I", leg.get("token"), side, leg.get("qty") or (tr or {}).get("qty"))
    return {k: v for k, v in out.items() if v}


# ------------------------------------------------------------------ fill price
def _trade_fill(trades, leg, close_side):
    """Average price of today's trades on the leg's strike and product, on the closing side, that are not the bot's
    own orders (latest fills first, up to the leg's quantity). (price, qty) or (None, 0)."""
    own = {str(x) for x in (leg.get("own_oids") or []) if x}
    cls = pclass(leg.get("product"))
    rows = [t for t in trades or []
            if str(t.get("symboltoken")) == str(leg["token"]) and t.get("exchange", leg.get("exch")) == leg.get("exch")
            and pclass(t.get("producttype")) == cls and str(t.get("transactiontype", "")).upper() == close_side
            and str(t.get("orderid")) not in own]
    rows.sort(key=lambda t: str(t.get("filltime") or ""), reverse=True)
    q = v = 0.0
    for t in rows:
        n = _f(t.get("fillsize") or t.get("quantity"))
        px = _f(t.get("fillprice") or t.get("price"))
        if n <= 0 or px <= 0:
            continue
        take = min(n, max(0.0, float(leg["qty"]) - q))
        if take <= 0:
            break
        q += take
        v += take * px
    return (round(v / q, 2), int(q)) if q else (None, 0)


_tab_cache = {"at": 0.0, "rows": None}


def _day(text):
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return dt.datetime.strptime(str(text).strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def sheet_exit(bot, symbol, reader=None, since=None, with_day=False):
    """Exit price the user typed in the V2 sheet tab 'Hand exits' for this symbol (and bot, if given), or None.
    reader() -> list of rows (tests). The tab is read at most every 5 minutes per process. since (YYYY-MM-DD): only
    rows dated that day or later, so an old row for a share bought again is never used twice. with_day: (price, date)."""
    try:
        if reader:
            rows = reader()
        else:
            if _tab_cache["rows"] is None or time.time() - _tab_cache["at"] > 300:
                import gspread
                import live_ledger
                sid = live_ledger._sheet_id()
                if not sid:
                    return None
                sh = gspread.service_account(filename=live_ledger._sa_file()).open_by_key(sid)
                try:
                    ws = sh.worksheet(TAB)
                    _tab_cache["rows"] = ws.get_all_values()[1:]
                except Exception:
                    _tab_cache["rows"] = []
                _tab_cache["at"] = time.time()
            rows = _tab_cache["rows"]
        names = {bot.lower(), BOT_NAMES.get(bot, bot).lower(), DASH_ID.get(bot, bot).lower()}
        for r in reversed(rows or []):
            r = list(r) + [""] * 6
            if str(r[2]).strip().upper() != str(symbol).upper():
                continue
            if str(r[1]).strip() and str(r[1]).strip().lower() not in names:
                continue
            if since and (_day(r[0]) or "") < since:
                continue
            px = _f(str(r[4]).replace(",", "").replace("₹", ""))
            if px > 0:
                return (round(px, 2), _day(r[0])) if with_day else round(px, 2)
    except Exception as e:
        print(f"hand_close: '{TAB}' tab not read: {e}", flush=True)
    return None


# ------------------------------------------------------------------ the check
def _pending_path(bot, state_dir=None):
    return os.path.join(state_dir or STATE_DIR, f"hand_close_pending_{bot}.json")


def _when(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    try:
        d = x if isinstance(x, dt.datetime) else dt.datetime.fromisoformat(str(x))
        if d.tzinfo is None:
            d = d.replace(tzinfo=IST)
        return d.timestamp()
    except Exception:
        return None


def check(bot, legs, fetch, now=None, say=None, root=None, state_dir=None, sheet_reader=None):
    """Which of `legs` (this bot's LIVE open legs) are confirmed closed at AngelOne by someone else.

    legs: [{"key": unique id, "token", "symbol", "exch", "side": "BUY"/"SELL", "qty": this bot's open qty,
            "product": "INTRADAY"/"CARRYFORWARD", "opened_at": datetime/iso/epoch, "own_oids": [bot's order ids]}]
    fetch(name) -> AngelOne answer for "position" / "tradeBook" (see fetch_from).
    say(text): Telegram for the once-only notes (partial close, missing price).

    Returns [{"key", "symbol", "qty", "action": "closed" | "hold", "px": price or None, "src": where the price
    came from}]. "closed": book the exit now (px None = use your last price; src says so). "hold": the leg is gone
    but its price is not known yet: place NO order for it (no exit, roll, reversal or re-entry) and ask again next
    run. Legs not in the list are unchanged at AngelOne as far as can be told."""
    if not ENABLED or not legs:
        return []
    now = now or now_ist()
    if not (dt.time(*WINDOW[0]) <= now.time() <= dt.time(*WINDOW[1])):
        return []
    say = say or (lambda t: print(t, flush=True))
    rows, at = book(fetch, "position", state_dir=state_dir)
    if rows is None:
        return []
    others = live_holdings(now.date(), exclude=bot, root=root)
    ppath = _pending_path(bot, state_dir)
    pend = _read(ppath, {}) or {}
    if pend.get("_day") != now.date().isoformat():
        pend = {"_day": now.date().isoformat()}
    out, seen = [], set()
    trades = None
    t_now = now.timestamp()
    for leg in legs:
        key = str(leg["key"])
        opened = _when(leg.get("opened_at"))
        if opened is not None and t_now - opened < GRACE_SECS:
            continue
        cls, exch, tok = pclass(leg.get("product")), leg.get("exch", "NFO"), str(leg["token"])
        mine = -int(leg["qty"]) if str(leg["side"]).upper() == "SELL" else int(leg["qty"])
        close_side = "BUY" if mine < 0 else "SELL"
        mrows = [r for r in rows if str(r.get("symboltoken")) == tok and r.get("exchange", exch) == exch
                 and pclass(r.get("producttype")) == cls]
        net = sum(int(_f(r.get("netqty"))) for r in mrows)
        left = net - others.get((exch, cls, tok), 0)
        if left == mine:
            continue                                   # still fully held: nothing to do
        if left != 0:                                  # partly closed, or more / the other way: report only
            note = f"mismatch {left}"
            if (pend.get(key) or {}).get("told") != note:
                say(f"⚠️ {BOT_NAMES.get(bot, bot)}: {leg['symbol']} shows {left} at AngelOne for this bot "
                    f"(after the other bots' {others.get((exch, cls, tok), 0)}) but the bot holds {mine}. "
                    "Nothing is changed or ordered for it; please check AngelOne.")
                pend[key] = {"told": note}
            seen.add(key)
            continue
        traded = any(_f(r.get("buyqty" if close_side == "BUY" else "sellqty")) > 0 for r in mrows)
        kind = "traded" if traded else "absent"
        if kind == "absent" and cls == "I":
            continue                                   # an intraday leg is never assumed closed without the trade
        seen.add(key)
        p = pend.get(key) or {}
        if p.get("kind") != kind:
            p = {"kind": kind, "first": at, "reads": 0, "last_at": None}
        if p.get("last_at") != at:
            p["reads"] = int(p.get("reads") or 0) + 1
            p["last_at"] = at
        pend[key] = p
        need_n, need_s = (CONFIRM_READS, CONFIRM_SECS) if kind == "traded" else (ABSENT_READS, ABSENT_SECS)
        if p["reads"] < need_n or at - float(p["first"]) < need_s:
            continue
        if trades is None:
            trades, _ = book(fetch, "tradeBook", state_dir=state_dir)
        px, n = _trade_fill(trades, leg, close_side)
        src = f"AngelOne trade book ({n} filled)" if px else ""
        if not px:
            px = sheet_exit(bot, leg["symbol"], sheet_reader)
            src = f"'{TAB}' sheet tab" if px else ""
        if not px and mrows:
            avg = _f(mrows[0].get("buyavgprice" if close_side == "BUY" else "sellavgprice"))
            px, src = (round(avg, 2), "AngelOne position book (day average)") if avg > 0 else (None, "")
        if not px and now.time() < dt.time(*PRICE_WAIT_UNTIL):
            if not p.get("asked"):
                p["asked"] = True
                say(f"✋ {BOT_NAMES.get(bot, bot)}: {leg['symbol']} ({leg['qty']}) is no longer open at AngelOne - closed "
                    f"by hand on an earlier day? Its fill is not in today's trade book. The bot places no order on it. "
                    f"Type the exit price in the '{TAB}' tab of the V2 sheet (columns: {', '.join(TAB_HEAD)}); "
                    f"otherwise it is booked at the last price at {PRICE_WAIT_UNTIL[0]}:{PRICE_WAIT_UNTIL[1]:02d}.")
            out.append({"key": key, "symbol": leg["symbol"], "qty": int(leg["qty"]), "action": "hold", "px": None,
                        "src": "waiting for the exit price"})
            continue
        out.append({"key": key, "symbol": leg["symbol"], "qty": int(leg["qty"]), "action": "closed", "px": px,
                    "src": src or "last price (fill not found)"})
    for k in [k for k in pend if k != "_day" and k not in seen]:
        pend.pop(k, None)
    for f in out:
        if f["action"] == "closed":
            pend.pop(f["key"], None)
    try:
        _write(ppath, pend)
    except Exception:
        pass
    return out


def parked_found(bot, found, now=None, say=None, state_dir=None):
    """For LIVE positions a bot left open when it was switched to PAPER (it no longer trades them, it only watches
    them, 17 Dec 2026). Of check()'s answer, keep only the legs with a real exit price; a leg whose price is not known
    (px None after the wait) is never booked at a stale last price: the user is asked once a day to type it in the
    'Hand exits' tab."""
    now = now or now_ist()
    say = say or (lambda t: print(t, flush=True))
    keep = []
    for f in found:
        if f.get("action") != "closed":
            continue
        if f.get("px"):
            keep.append(f)
            continue
        path = os.path.join(state_dir or STATE_DIR, f"hand_close_parked_asked_{bot}.json")
        asked = _read(path, {}) or {}
        if asked.get(f["symbol"]) != now.date().isoformat():
            asked[f["symbol"]] = now.date().isoformat()
            try:
                _write(path, asked)
            except Exception:
                pass
            say(f"✋ {BOT_NAMES.get(bot, bot)}: the LIVE position {f['symbol']} ({f['qty']}) from before the switch to "
                f"paper is no longer open at AngelOne, but its exit price is not known. Type it in the '{TAB}' tab "
                f"of the V2 sheet (columns: {', '.join(TAB_HEAD)}; 0.05 if it expired worthless) and the bot books "
                "it in the sheet and Live P&L.")
    return keep


def due(last_check, every=None):
    """Loop bots: True when CHECK_EVERY seconds have passed since last_check (epoch)."""
    return ENABLED and time.time() - (last_check or 0) >= (every or CHECK_EVERY)


# ------------------------------------------------------------------ records for the dashboard
def note_event(bot, symbol, qty, px, src, now=None, state_dir=None):
    """Remember a booked hand close in state/hand_close_events.json (last 10 days) for the Live desk."""
    now = now or now_ist()
    path = os.path.join(state_dir or STATE_DIR, "hand_close_events.json")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            data = _read(path, {}) or {}
            day = now.date().isoformat()
            data.setdefault(day, []).append({"bot": bot, "id": DASH_ID.get(bot, bot), "name": BOT_NAMES.get(bot, bot),
                                             "symbol": symbol, "qty": qty, "px": px, "src": src,
                                             "time": now.strftime("%H:%M")})
            for d in sorted(data)[:-10]:
                data.pop(d, None)
            _write(path, data)
    except Exception as e:
        print(f"hand_close: event not saved: {e}", flush=True)


def events(day, state_dir=None):
    """Booked hand closes of `day` (date): [{"bot", "id", "name", "symbol", "qty", "px", "src", "time"}]."""
    return (_read(os.path.join(state_dir or STATE_DIR, "hand_close_events.json"), {}) or {}).get(day.isoformat(), [])


def text(f, name=None):
    """One Telegram line for a booked hand close."""
    px = f"₹{f['px']:.2f}" if f.get("px") else "the last price"
    return f"✋ {name + ': ' if name else ''}{f['symbol']} ({f['qty']}) was closed by hand at AngelOne @ {px} ({f['src']})."
