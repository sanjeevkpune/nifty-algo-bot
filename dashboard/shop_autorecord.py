#!/usr/bin/env python3
"""shop_autorecord.py  --  day-end: record the user's own AngelOne trades in shopping-list stocks (17 Dec 2026, user).

The RSI shopping list tab suggests option trades on the bottom-15 stocks. The user places them by hand in the AngelOne
app and, until now, had to record each leg with the tab's "Record a trade" button. That button stays; on top of it
this job reads the AngelOne account once after the close and fills in the V2 sheet tab "Shopping Trades" itself:

  * new trades  -> a new row per leg (entry price = average fill, qty, lots), status OPEN;
  * exits       -> the open row is CLOSED with the average exit fill, estimated charges and P&L (a part exit splits the
                   row: the closed part and a new OPEN row for the rest);
  * bought and sold the same day -> one CLOSED row;
  * expiry day  -> an option still open on its expiry day is closed at its value at the stock's closing price
                   (0 if out of the money; in the money stock options settle by delivery, the note says so);
  * a position AngelOne shows open in a shopping-list stock with no row at all -> a Telegram ask, no row: the real
    entry price is not in today's books (AngelOne's carry-forward price is the previous day's close).

Exits of trades made on earlier days always close the existing row at ITS entry price, also when that row was recorded
with the button today (the position book's carry-forward quantity says the position is older than today). Contracts
are matched by exchange + token (NSE and NFO token numbers overlap). For each contract, today's bought and sold
quantities in the trade book must equal the position book's; otherwise nothing is booked and Telegram asks.

Which trades: today's AngelOne trade book (and the position book), only
  * stock options (NFO OPTSTK; shares too with SHOP_REC_EQ=1), never index options;
  * on stocks that were in the shopping list (top or bottom 15) in the last SHOP_REC_SEEN_DAYS (30) days, or that
    already have a row in the tab (SHOP_REC_ANY_STOCK=1 takes every stock option);
  * never an order placed by a bot: every bot order goes through ao_session.SharedSmart, which writes its order id
    to state/fills/<date>.jsonl (fill_log.py); those ids and ETF ki Dukan's "EKD" order tags are left out.

No duplicates with the button: legs the user already recorded today (same contract, same side) count first; only
what is left over is written. The job can run any number of times a day: its own rows count as "already recorded"
the next time, so a re-run writes nothing new.

AngelOne load: read only, through the session the 08:10 login saved (never logs in). Trade book + position book
through hand_close.book (the shared cache every bot uses, state/ao_books.json), so 2 calls at most; on expiry days
one LTP call for the stocks' closing prices, counted in the shared price meter. Google: one tab read, one batch
update, one append.

    python3 dashboard/shop_autorecord.py              today (cron 15:54 IST Mon-Fri, back-up 16:15, tag # SHOP-AUTOREC)
    python3 dashboard/shop_autorecord.py --dry-run    print what would be written, write and send nothing

Settings (config.env, all optional): SHOP_AUTOREC=1 (0 = off), SHOP_REC_SEEN_DAYS=30, SHOP_REC_ANY_STOCK=0,
SHOP_REC_EQ=0, SHOP_REC_SKIP_TAGS=EKD (order tags of bot orders, comma separated).
Tests: LIVE_LEDGER_OFF=1 or an empty GSHEET_ID_V2 writes nothing to the sheet and sends no Telegram.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (HERE, REPO):
    if p not in sys.path:
        sys.path.insert(0, p)
import shopping as sp  # noqa: E402

COLS = "ABCDEFGHIJKLMNOPQRSTUVW"
C = {k: COLS[i] for i, k in enumerate(["id", "group", "entered", "stock", "instrument", "side", "symbol", "token",
                                        "exchange", "expiry", "strike", "lots", "lot_size", "qty", "entry", "status",
                                        "exit_date", "exit", "charges", "pnl", "idea", "note", "updated"])}
INDEXES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX", "SENSEX50"}
MONTHS = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
OPT_RE = re.compile(r"^([A-Z0-9&\-]+?)(\d{2})([A-Z]{3})(\d{2})(\d+(?:\.\d+)?)(CE|PE)$")
TAG = "auto: AngelOne"


def _env(k, d):
    v = os.environ.get(k)
    return d if v is None or not v.strip() else v.strip()


def _f(v):
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return None


def seen_file():
    return os.path.join(sp.STATE_DIR, "shop_seen.json")


# ------------------------------------------------------------------ which stocks
def list_symbols(today, days=None, analysis_file=None, seen_path=None, save=True):
    """Stocks in the shopping list now (state/shop_analysis.json, saved by the dashboard) plus every stock seen there
    in the last `days` days (state/shop_seen.json, kept by this job). The seen file is updated."""
    days = int(_env("SHOP_REC_SEEN_DAYS", "30")) if days is None else days
    seen_path = seen_path or seen_file()
    try:
        with open(analysis_file or sp.ANALYSIS_FILE) as f:
            st = json.load(f)
    except Exception:
        st = {}
    try:
        with open(seen_path) as f:
            seen = json.load(f)
    except Exception:
        seen = {}
    lst, master = st.get("list") or {}, st.get("master") or {}
    for s in (lst.get("bottom") or []) + (lst.get("top") or []):
        sym = (master.get(s.get("name")) or {}).get("symbol") or s.get("symbol")
        if sym:
            seen[str(sym).upper()] = today.isoformat()
    cut = (today - dt.timedelta(days=days)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cut}
    if save:
        try:
            os.makedirs(os.path.dirname(seen_path), exist_ok=True)
            with open(seen_path + ".tmp", "w") as f:
                json.dump(seen, f, indent=1, sort_keys=True)
            os.replace(seen_path + ".tmp", seen_path)
        except Exception as e:
            print(f"seen list not saved: {e}")
    return set(seen)


def bot_order_ids(day, folder=None):
    """Order ids every bot sent today (fill_log, written by ao_session.SharedSmart for every placeOrder)."""
    try:
        import fill_log
        return {str(r.get("order_id")) for r in fill_log.read_day(day, folder) if r.get("order_id")}
    except Exception:
        return set()


# ------------------------------------------------------------------ AngelOne rows -> legs
def _scrip_tokens(scrip):
    out = {}
    for stock, rows in ((scrip or {}).get("opt") or {}).items():
        for r in rows:   # [expiry, strike, CE/PE, symbol, token, lot]
            out[("NFO", str(r[4]))] = {"stock": stock, "expiry": r[0], "strike": r[1], "instrument": r[2], "symbol": r[3], "lot": r[5]}
            out[("SYM", "NFO", str(r[3]).upper())] = str(r[4])
    for stock, tok in ((scrip or {}).get("eq") or {}).items():
        out.setdefault(("NSE", str(tok)), {"stock": stock, "instrument": "EQ", "symbol": stock + "-EQ", "lot": 1, "expiry": "", "strike": ""})
        out[("SYM", "NSE", f"{stock}-EQ")] = str(tok)
    return out


def contract(row, tokmap):
    """What an AngelOne trade/position row is: {stock, instrument, expiry, strike, symbol, lot, token, exch} or None
    (index options, futures, anything else)."""
    tok = str(row.get("symboltoken") or "")
    exch = str(row.get("exchange") or "").upper()
    sym = str(row.get("tradingsymbol") or "").upper()
    if not tok:     # AngelOne's trade book can leave symboltoken empty (17 Dec 2026): find it by the symbol
        tok = str(tokmap.get(("SYM", exch, sym)) or "")
    hit = tokmap.get((exch, tok)) if tok else None     # token numbers repeat across exchanges: always with the exchange
    if hit:
        return dict(hit, token=tok, exch=exch)
    if exch == "NFO":
        m = OPT_RE.match(sym)
        if not m:
            return None
        stock, dd, mon, yy, strike, typ = m.groups()
        if stock in INDEXES or mon not in MONTHS:
            return None
        try:
            exp = dt.date(2000 + int(yy), MONTHS[mon], int(dd)).isoformat()
        except ValueError:
            return None
        lot = int(_f(row.get("lotsize") or row.get("marketlot")) or 0) or 1
        return {"stock": stock, "instrument": typ, "expiry": exp, "strike": float(strike), "symbol": sym,
                "lot": lot, "token": tok, "exch": exch}
    if exch in ("NSE", "BSE") and sym.endswith("-EQ"):
        return {"stock": sym[:-3], "instrument": "EQ", "expiry": "", "strike": "", "symbol": sym, "lot": 1,
                "token": tok, "exch": exch}
    return None


def in_scope(c, stocks, any_stock=None, eq=None):
    any_stock = _env("SHOP_REC_ANY_STOCK", "0") == "1" if any_stock is None else any_stock
    eq = _env("SHOP_REC_EQ", "0") == "1" if eq is None else eq
    if not c or c["stock"] in INDEXES:
        return False
    if c["instrument"] == "EQ" and not eq:
        return False
    return any_stock or c["stock"] in stocks


def manual_fills(trades, tokmap, stocks, bot_oids, skip_tags=None, any_stock=None, eq=None):
    """Today's trade-book fills that are the user's own, in scope. Each: contract + side, qty, price, time, order."""
    tags = [t.strip().upper() for t in (skip_tags if skip_tags is not None else _env("SHOP_REC_SKIP_TAGS", "EKD")).split(",") if t.strip()]
    out, skipped_bot = [], 0
    for t in trades or []:
        c = contract(t, tokmap)
        if not in_scope(c, stocks, any_stock, eq):
            continue
        tag = str(t.get("ordertag") or "").upper()
        if str(t.get("orderid")) in bot_oids or any(tag.startswith(x) for x in tags):
            skipped_bot += 1
            continue
        q, px = _f(t.get("fillsize") or t.get("quantity")), _f(t.get("fillprice") or t.get("price"))
        side = str(t.get("transactiontype") or "").upper()
        if not q or q <= 0 or px is None or px < 0 or side not in ("BUY", "SELL"):
            continue
        out.append(dict(c, side=side, qty=int(q), price=px, time=str(t.get("filltime") or ""),
                        order=str(t.get("orderid") or ""), product=str(t.get("producttype") or "")))
    out.sort(key=lambda x: (x["time"], x["order"]))
    return out, skipped_bot


# ------------------------------------------------------------------ the plan (pure: no network)
def _date(s):
    return str(s or "")[:10]


class Plan:
    def __init__(self, today, now):
        self.today, self.now = today, now
        self.updates = []     # (row dict, {col letter: value})
        self.appends = []     # full sheet rows
        self.log = []         # (kind, text) for Telegram: new / closed / known / warn
        self.ids = set()

    def new_id(self, group, n=1):
        while f"{group}-{n}" in self.ids:
            n += 1
        self.ids.add(f"{group}-{n}")
        return f"{group}-{n}"


def _label(c):
    if c["instrument"] == "EQ":
        return f"{c['stock']} shares"
    k = c.get("strike")
    k = int(k) if isinstance(k, float) and k == int(k) else k
    try:
        e = dt.date.fromisoformat(str(c.get("expiry"))).strftime("%d %b")
    except ValueError:
        e = c.get("expiry")
    return f"{c['stock']} {e} {k} {c['instrument']}"


def _lots(c, qty):
    lot = c.get("lot") or 1
    return "" if c["instrument"] == "EQ" else (qty // lot if qty % lot == 0 else round(qty / lot, 2))


def _row(plan, c, side, qty, entry, entered, note, exit_px=None, idea=""):
    group = f"AO-{plan.today:%Y%m%d}-{c['stock']}"
    status, ch, pnl, xd = "OPEN", "", "", ""
    if exit_px is not None:
        ch = sp.est_charges(c["instrument"], side, entry, exit_px, qty)
        pnl = round(sp.trade_pnl(side, entry, exit_px, qty) - ch, 2)
        status, xd = "CLOSED", plan.today.isoformat()
    return [plan.new_id(group), group, entered, c["stock"], c["instrument"], side, c["symbol"], c["token"],
            c["exch"], c.get("expiry") or "", c.get("strike") if c.get("strike") not in (None, "") else "",
            _lots(c, qty), c.get("lot") if c["instrument"] != "EQ" else "", qty, round(entry, 2), status, xd,
            "" if exit_px is None else round(exit_px, 2), ch, pnl, idea, note,
            plan.now.strftime("%Y-%m-%d %H:%M")]


def _close_row(plan, r, qty, px, note):
    """Close `qty` of sheet row r at px: the whole row, or split it (closed part + new OPEN row for the rest)."""
    rq = int(r["qty"] or 0)
    ch = sp.est_charges(r["instrument"], r["side"], r["entry"] or 0, px, qty)
    pnl = round(sp.trade_pnl(r["side"], r["entry"] or 0, px, qty) - ch, 2)
    upd = {C["status"]: "CLOSED", C["exit_date"]: plan.today.isoformat(), C["exit"]: round(px, 2),
           C["charges"]: ch, C["pnl"]: pnl, C["updated"]: plan.now.strftime("%Y-%m-%d %H:%M"),
           C["note"]: ((str(r.get("note") or "") + " | ") if r.get("note") else "") + note}
    if qty < rq:
        lot = int(r["lot_size"] or 0) or 1
        upd[C["qty"]] = qty
        upd[C["lots"]] = "" if r["instrument"] == "EQ" else (qty // lot if qty % lot == 0 else round(qty / lot, 2))
        rest = rq - qty
        base = r["id"]
        n = 2
        while f"{base}-r{n}" in plan.ids:
            n += 1
        nid = f"{base}-r{n}"
        plan.ids.add(nid)
        raw = r["_raw"][:]
        raw[0] = nid
        raw[COLS.index(C["qty"])] = rest
        raw[COLS.index(C["lots"])] = "" if r["instrument"] == "EQ" else (rest // lot if rest % lot == 0 else round(rest / lot, 2))
        raw[COLS.index(C["updated"])] = plan.now.strftime("%Y-%m-%d %H:%M")
        raw[COLS.index(C["note"])] = ((str(r.get("note") or "") + " | ") if r.get("note") else "") + f"rest of {base} (part exit)"
        plan.appends.append(raw)
    plan.updates.append((r, upd))
    r["status"], r["exit_date"] = "CLOSED", plan.today.isoformat()
    return pnl


def build(fills, sheet_values, today, now=None, positions=None, tokmap=None, stocks=None, expiry_px=None,
          any_stock=None, eq=None):
    """What to write. fills: manual_fills(); sheet_values: the tab as get_all_values(); positions: AngelOne position
    book rows (for open positions with no row); expiry_px: {stock: closing price} for options expiring today."""
    now = now or sp.now_ist()
    plan = Plan(today, now)
    rows = sp.trade_rows(sheet_values)
    for i, r in enumerate(rows):
        raw = list((sheet_values or [])[r["row"] - 1]) + [""] * len(COLS)
        r["_raw"] = raw[:len(COLS)]
        plan.ids.add(r["id"])
        r["entered_day"] = _date(r["entered"])
    tday = today.isoformat()
    by_tok = {}
    for fl in fills:
        by_tok.setdefault((fl["exch"], str(fl["symbol"]).upper()), []).append(fl)

    for (exch, sym), fl in by_tok.items():
        c = fl[0]
        tok = str(c.get("token") or "")

        def same(tk, sy, ex):
            return str(ex or "NFO").upper() == exch and (str(sy or "").upper() == sym or (tok and str(tk or "") == tok))
        prow = [p for p in positions or [] if same(p.get("symboltoken"), p.get("tradingsymbol"), p.get("exchange"))]
        # AngelOne's position book is the check: today's bought / sold quantity must be what the fills add up to
        if prow:
            bq = sum(int(_f(p.get("buyqty")) or 0) for p in prow)
            sq = sum(int(_f(p.get("sellqty")) or 0) for p in prow)
            fb = sum(f["qty"] for f in fl if f["side"] == "BUY")
            fs = sum(f["qty"] for f in fl if f["side"] == "SELL")
            if (bq, sq) != (fb, fs) and (bq or sq):
                plan.log.append(("warn", f"{_label(c)}: the trade book ({fb} bought, {fs} sold) does not match the position "
                                         f"book ({bq} bought, {sq} sold) today; nothing booked, record it with the button"))
                continue
        mine = [r for r in rows if same(r["token"], r["symbol"], r["exchange"]) and r["status"] in ("OPEN", "CLOSED")]
        # Positions carried in from earlier days (position book cfbuyqty / cfsellqty). A row the user recorded with the
        # button TODAY for a trade made days ago (17 Dec 2026: CGPOWER sold at 8.16 days back, recorded today, bought
        # back today at 5) is part of that carried position, not a new trade of today: its entry stays the row's own.
        cf = {"BUY": sum(int(_f(p.get("cfbuyqty")) or 0) for p in prow),
              "SELL": sum(int(_f(p.get("cfsellqty")) or 0) for p in prow)}
        for side in ("BUY", "SELL"):
            cf[side] -= sum(int(r["qty"] or 0) for r in mine if r["side"] == side and r["entered_day"] < tday
                            and (r["status"] == "OPEN" or _date(r["exit_date"]) == tday))
        # One button row can also hold the older lot AND today's lot at their average (17 Dec 2026: SHRIRAMFIN 2 lots
        # at 21.25 = 1 lot from earlier days + 1 lot sold today at 25.5). Only the carried part of such a row is old;
        # the rest counts as today's trade already recorded, so nothing is added for it.
        early, extra = {}, []
        for r in sorted([r for r in mine if r["entered_day"] == tday], key=lambda r: r["entered"]):
            if cf[r["side"]] > 0 and (r["status"] == "OPEN" or _date(r["exit_date"]) == tday):
                q = int(r["qty"] or 0)
                early[r["id"]] = min(q, cf[r["side"]])
                if q > early[r["id"]]:
                    extra.append(dict(r, qty=q - early[r["id"]], _part=True))
                cf[r["side"]] -= early[r["id"]]
        old = [r for r in mine if r["entered_day"] < tday or r["id"] in early]
        carried_closed = [r for r in old if r["status"] == "CLOSED" and _date(r["exit_date"]) == tday]
        carried_open = sorted([r for r in old if r["status"] == "OPEN"], key=lambda r: r["entered"])
        today_rows = [r for r in mine if r["entered_day"] == tday and r["id"] not in early] + extra
        # FIFO over the day: what was open this morning first (rows already closed today by the button come first:
        # their exits are recorded), then today's own opening fills.
        oq = lambda r: early.get(r["id"], int(r["qty"] or 0))  # noqa: E731  (carried part of the row)
        lots = [{"kind": "done", "side": r["side"], "qty": oq(r)} for r in carried_closed] + \
               [{"kind": "row", "side": r["side"], "qty": oq(r), "row": r, "cq": 0, "cv": 0.0} for r in carried_open]
        new = {}   # side -> {"q", "v", "cq", "cv", "t"}
        for f in fl:
            q = f["qty"]
            for lot in lots:
                if q <= 0:
                    break
                if lot["side"] == f["side"] or lot["qty"] <= 0:
                    continue
                take = min(q, lot["qty"])
                lot["qty"] -= take
                q -= take
                if lot["kind"] == "row":
                    lot["cq"] += take
                    lot["cv"] += take * f["price"]
                elif lot["kind"] == "new":
                    agg = new[lot["side"]]
                    agg["cq"] += take
                    agg["cv"] += take * f["price"]
            if q > 0:
                agg = new.setdefault(f["side"], {"q": 0, "v": 0.0, "cq": 0, "cv": 0.0, "t": f["time"][:5]})
                agg["q"] += q
                agg["v"] += q * f["price"]
                lots.append({"kind": "new", "side": f["side"], "qty": q})
        # exits of rows that were open this morning
        for lot in lots:
            if lot["kind"] == "row" and lot["cq"]:
                px = lot["cv"] / lot["cq"]
                pnl = _close_row(plan, lot["row"], lot["cq"], px, f"{TAG} exit {lot['cq']} @ {px:.2f}")
                plan.log.append(("closed", f"{_label(c)} {lot['row']['side']} {lot['cq']} closed @ {px:.2f}: P&L ₹{pnl:+,.0f}"))
        # A closing trade of a position that has no row (opened before auto-record): AngelOne shows the contract flat
        # today, yet the trades would leave an open leg here. Never book that as a new position: ask instead.
        book_net = sum(int(_f(p.get("netqty")) or 0) for p in prow) if prow else None
        open_here = sum((a["q"] - a["cq"]) * (1 if sd == "BUY" else -1) for sd, a in new.items())
        if book_net == 0 and open_here and not carried_open and not [r for r in today_rows if r["status"] == "OPEN"]:
            plan.log.append(("warn", f"{_label(c)}: today's trades close a position that has no row in the tab "
                                     "(AngelOne shows it flat); record its entry and exit with the button"))
            continue
        # today's new legs, less what the user already recorded today
        for side, agg in new.items():
            entry = agg["v"] / agg["q"]
            closed_q, open_q = agg["cq"], agg["q"] - agg["cq"]
            exit_px = agg["cv"] / agg["cq"] if agg["cq"] else None
            known = [r for r in today_rows if r["side"] == side]
            known_closed = sum(int(r["qty"] or 0) for r in known if r["status"] == "CLOSED")
            known_open = [r for r in known if r["status"] == "OPEN"]
            k = min(closed_q, known_closed)
            closed_q -= k
            done = k
            avail = {r["id"]: int(r["qty"] or 0) for r in known_open}
            for r in known_open:              # recorded with the button, exited today: close that row
                if closed_q <= 0:
                    break
                if r.get("_part"):            # part of a mixed old+today row: leave that row to the user
                    plan.log.append(("warn", f"{_label(c)}: today's lot in your averaged row was also exited today; "
                                             "close that row with the button"))
                    continue
                take = min(closed_q, avail[r["id"]])
                pnl = _close_row(plan, r, take, exit_px, f"{TAG} exit {take} @ {exit_px:.2f}")
                plan.log.append(("closed", f"{_label(c)} {side} {take} closed @ {exit_px:.2f}: P&L ₹{pnl:+,.0f}"))
                closed_q -= take
                avail[r["id"]] -= take        # a part exit: the rest is the new OPEN row _close_row added
            left_open = sum(avail.values())
            k2 = min(open_q, left_open)
            open_q -= k2
            done += k2
            if done:
                plan.log.append(("known", f"{_label(c)} {side} {done}: already recorded by you"))
            extra = known_closed + left_open - (k + k2)
            if extra > 0:
                plan.log.append(("warn", f"{_label(c)} {side}: you recorded {extra} more today than AngelOne shows traded; check the row"))
            note = f"{TAG} trade book, {agg['t']}"
            if closed_q > 0:
                r = _row(plan, c, side, closed_q, entry, f"{tday} {agg['t']}", note + " (in and out today)", exit_px)
                plan.appends.append(r)
                plan.log.append(("new", f"{_label(c)} {side} {closed_q} @ {entry:.2f} -> {exit_px:.2f} (in and out today): P&L ₹{r[19]:+,.0f}"))
            if open_q > 0:
                plan.appends.append(_row(plan, c, side, open_q, entry, f"{tday} {agg['t']}", note))
                plan.log.append(("new", f"{_label(c)} {side} {_lots_txt(c, open_q)} @ {entry:.2f} (open)"))

    # positions AngelOne shows open in scope with no OPEN row at all (opened before this job existed, or missed)
    if positions is not None and tokmap is not None:
        open_net = {}
        for r in rows:
            if r["status"] == "OPEN" and r.get("qty"):
                k = (str(r["exchange"] or "NFO").upper(), str(r["symbol"]).upper())
                open_net[k] = open_net.get(k, 0) + int(r["qty"]) * (1 if r["side"] == "BUY" else -1)
        for a in plan.appends:
            if a[15] == "OPEN":
                k = (str(a[8]).upper(), str(a[6]).upper())
                open_net[k] = open_net.get(k, 0) + int(a[13]) * (1 if a[5] == "BUY" else -1)
        for p in positions:
            c = contract(p, tokmap)
            if not in_scope(c, stocks or set(), any_stock, eq) or c["instrument"] == "EQ":
                continue
            net = int(_f(p.get("netqty")) or 0)
            have = open_net.get((c["exch"], str(c["symbol"]).upper()), 0)
            if net == 0 or net == have:
                continue
            if have == 0:
                plan.log.append(("warn", f"{_label(c)}: AngelOne shows {net:+d} open and the tab has no row; record it "
                                         "with the button (your entry price is not in today's AngelOne books)"))
                continue
            plan.log.append(("warn", f"{_label(c)}: AngelOne shows {net:+d} open, the tab {have:+d}; check the rows"))

    # options open on (or past) their expiry day
    seen = set()
    for r in rows + [_as_row(a) for a in plan.appends]:
        if r["status"] != "OPEN" or r["instrument"] not in ("CE", "PE") or not r.get("expiry") or r["id"] in seen:
            continue
        seen.add(r["id"])
        exp = _date(r["expiry"])
        if exp > tday:
            continue
        spot = (expiry_px or {}).get(r["stock"]) if exp == tday else None
        if spot is None:
            plan.log.append(("warn", f"{r['stock']} {r['strike']} {r['instrument']} expired {exp} and is still OPEN: "
                                     "close it with the button (exit price 0 if worthless)"))
            continue
        k = float(r["strike"] or 0)
        val = round(max(0.0, (spot - k) if r["instrument"] == "CE" else (k - spot)), 2)
        note = f"{TAG} expired at {spot:.2f}" + (": in the money, settles by delivery, check your demat/ledger" if val > 0 else ": worthless")
        if "_new" in r:
            a = r["_new"]
            ch = sp.est_charges(r["instrument"], r["side"], r["entry"], val, int(r["qty"]))
            a[15], a[16], a[17], a[18] = "CLOSED", tday, val, ch
            a[19] = round(sp.trade_pnl(r["side"], r["entry"], val, int(r["qty"])) - ch, 2)
            a[21] = (a[21] + " | " if a[21] else "") + note
            pnl = a[19]
        else:
            pnl = _close_row(plan, r, int(r["qty"] or 0), val, note)
        plan.log.append(("closed", f"{r['stock']} {r['strike']} {r['instrument']} {r['side']} expired today @ {val:.2f}: P&L ₹{pnl:+,.0f}"))
    return plan


def _as_row(a):
    return {"id": a[0], "stock": a[3], "instrument": a[4], "side": a[5], "token": a[7], "expiry": a[9],
            "strike": _f(a[10]), "qty": int(_f(a[13]) or 0), "entry": _f(a[14]) or 0.0, "status": a[15], "_new": a}


def _lots_txt(c, qty):
    if c["instrument"] == "EQ":
        return f"{qty} shares"
    lots = _lots(c, qty)
    return f"{lots} lot{'s' if lots != 1 else ''} ({qty})"


def expiring_stocks(rows, today):
    return {r["stock"] for r in rows if r.get("status") == "OPEN" and r.get("instrument") in ("CE", "PE")
            and _date(r.get("expiry")) == today.isoformat()}


def message(plan, skipped_bot=0):
    """Telegram text, or '' when there is nothing to say."""
    if not any(k != "known" for k, _ in plan.log):     # a re-run that only finds its own rows stays quiet
        return ""
    head = {"new": "➕ New", "closed": "✅ Closed", "known": "☑️ Already recorded", "warn": "⚠️ Check"}
    out = [f"🛒 Shopping Trades, {plan.today:%d %b}: your AngelOne trades in shopping-list stocks"]
    for kind in ("new", "closed", "known", "warn"):
        items = [t for k, t in plan.log if k == kind]
        if items:
            out.append(f"{head[kind]}:")
            out += [f"  • {t}" for t in items]
    out.append("Written to the V2 tab 'Shopping Trades' (P&L after estimated charges). The Record button still works.")
    return "\n".join(out)


# ------------------------------------------------------------------ the run
def _smart():
    import ao_session
    sess = ao_session.read_session()
    if not sess:
        return None, None
    return ao_session.SharedSmart(ao_session._attach(sess, 15), "shopping auto-record", lambda m: print(m)), ao_session


def _sheet():
    import live_ledger as L
    if L.off():
        return None
    sid = L._sheet_id()
    if not sid:
        return None
    import gspread
    return gspread.service_account(filename=L._sa_file()).open_by_key(sid)


def apply(ws, plan, values):
    """Write the plan: row updates (each row re-checked by its id first), then the new rows."""
    ids = [str((r or [""])[0]) for r in values]
    data = []
    for r, upd in plan.updates:
        n = r["row"]
        if n - 1 >= len(ids) or ids[n - 1] != r["id"]:
            if r["id"] not in ids:
                print(f"row {r['id']} not found, skipped")
                continue
            n = ids.index(r["id"]) + 1
        data += [{"range": f"{c}{n}", "values": [[v]]} for c, v in upd.items()]
    if data:
        ws.batch_update(data, value_input_option="RAW")
    if plan.appends:
        ws.append_rows([["" if v is None else v for v in a] for a in plan.appends], value_input_option="RAW",
                       table_range="A1")


def run(dry_run=False, now=None, smart=None, sh=None, say=None, books=None):
    if _env("SHOP_AUTOREC", "1") == "0":
        print("SHOP_AUTOREC=0: off")
        return None
    now = now or sp.now_ist()
    today = now.date()
    tokmap = _scrip_tokens(sp.load_scrip(sp.SCRIP_FILE))
    stocks = list_symbols(today, save=not dry_run)
    aos = None
    if books is None:
        if smart is None:
            smart, aos = _smart()
        if smart is None:
            msg = "🛒 Shopping Trades: not checked today, no AngelOne session saved (the 08:10 login). Record by hand."
            print(msg)
            if not dry_run:
                (say or _tg)(msg)
            return None
        import hand_close
        fetch = hand_close.fetch_from(smart)
        trades, _ = hand_close.book(fetch, "tradeBook")
        positions, _ = hand_close.book(fetch, "position")
        if trades is None:
            msg = "🛒 Shopping Trades: AngelOne trade book not read today; nothing recorded. Record by hand or run again."
            print(msg)
            if not dry_run:
                (say or _tg)(msg)
            return None
    else:
        trades, positions = books
    oids = bot_order_ids(today.isoformat())
    if sh is None and not dry_run:
        try:
            sh = _sheet()
        except Exception as e:
            print(f"sheet not opened: {e}")
    ws = values = None
    if sh is not None:
        ws = sp.ensure_tab(sh)
        values = ws.get_all_values()
    elif dry_run:
        try:
            s2 = _sheet()
            values = s2.worksheet(sp.TRADE_TAB).get_all_values() if s2 else None
        except Exception:
            values = None
    if values is None:
        values = [sp.TRADE_HEADER]
    stocks |= {r["stock"] for r in sp.trade_rows(values)}
    fills, skipped = manual_fills(trades, tokmap, stocks, oids)
    # options expiring today that may still be open: the stocks' closing prices (one LTP call)
    pre = sp.trade_rows(values) + [dict(f, status="OPEN") for f in fills]
    exp_px = {}
    exp_stocks = expiring_stocks(pre, today) | {
        c["stock"] for c in (contract(p, tokmap) for p in positions or [])
        if c and c["instrument"] in ("CE", "PE") and c.get("expiry") == today.isoformat() and in_scope(c, stocks)}
    if exp_stocks and now.time() >= dt.time(15, 30):
        exp_px = closing_prices(smart, aos, exp_stocks, tokmap, (sp.load_scrip(sp.SCRIP_FILE) or {}).get("eq") or {})
    plan = build(fills, values, today, now, positions=positions, tokmap=tokmap, stocks=stocks, expiry_px=exp_px)
    print(f"{len(fills)} manual fills in scope, {skipped} bot fills left out, {len(plan.updates)} rows updated, "
          f"{len(plan.appends)} rows added")
    for k, t in plan.log:
        print(f"  {k}: {t}")
    if dry_run:
        for a in plan.appends:
            print("  + " + " | ".join(str(v) for v in a))
        return plan
    if ws is not None and (plan.updates or plan.appends):
        apply(ws, plan, values)
    elif ws is None and (plan.updates or plan.appends):
        print("no sheet (V2 sheet id empty or tests): nothing written")
    msg = message(plan, skipped)
    if msg:
        (say or _tg)(msg)
    return plan


def closing_prices(smart, aos, stocks, tokmap, eq):
    toks = {str(eq.get(s)): s for s in stocks if eq.get(s)}
    if not toks or smart is None:
        return {}
    try:
        if aos is not None:
            aos.quote_meter("getMarketData", add=1)
        res = smart.getMarketData("LTP", {"NSE": sorted(toks)}) or {}
        return {toks[str(q.get("symbolToken"))]: float(q["ltp"]) for q in (res.get("data") or {}).get("fetched") or []
                if str(q.get("symbolToken")) in toks and q.get("ltp") is not None}
    except Exception as e:
        print(f"closing prices not read: {e}")
        return {}


def _tg(msg):
    try:
        import live_ledger as L
        if L.off():
            return
        import notify
        notify.send("", msg, loud=False)
    except Exception as e:
        print(f"telegram: {e}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    run(dry_run=a.dry_run)


if __name__ == "__main__":
    main()
