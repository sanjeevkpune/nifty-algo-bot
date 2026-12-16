#!/usr/bin/env python3
"""
fill_report.py  --  day-end slippage report: the price at order time (fill_log.py) against the actual fill.

Reads state/fills/<date>.jsonl (written by every bot through ao_session.SharedSmart), reads AngelOne's order book
ONCE, and for every order works out:
  * slippage per unit = fill - price at order (BUY) or price at order - fill (SELL); positive = it cost you;
  * for stop-loss orders also the fill against the trigger price;
  * slippage % of the price at order and in rupees for the whole quantity.
Writes one row per order to the V2 sheet tab 'Fills' (an order id already in the tab is not written again, so a
re-run is safe) and one Telegram note with the per-bot totals. Paper bots send no orders, so only live orders
appear.

    python3 fill_report.py                      today
    python3 fill_report.py --day 2026-12-16     another day (the order book only has today's orders: older days
                                                 get the logged prices without fills)
    python3 fill_report.py --dry-run            print, write nothing

Cron (setup_vm_extras.sh, tag # FILL-REPORT): 15:52 IST Mon-Fri, after the last exits and before the 16:25 logout.
Safe for tests: LIVE_LEDGER_OFF=1 or an empty GSHEET_ID_V2 writes nothing to the sheet.
"""
import argparse
import os
import sys
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fill_log  # noqa: E402

TAB = os.environ.get("FILL_REPORT_TAB", "Fills")
HEAD = ["Date", "Sent (IST)", "Bot", "Symbol", "Side", "Qty", "Order type", "Limit price", "Trigger",
        "Price at order", "Price age (s)", "Bid", "Ask", "Order id", "Status", "Filled qty", "Avg fill",
        "Slippage ₹/unit", "Slippage %", "Slippage ₹ total", "Fill vs trigger ₹/unit", "Note"]


def _f(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def orders(recs):
    """Group log lines by order id: the placeOrder line, with the last modifyOrder's price/trigger on top."""
    out = OrderedDict()
    for r in recs:
        oid = r.get("order_id")
        if r.get("call") == "placeOrder":
            key = oid or f"rejected-{r.get('ts')}-{r.get('symbol')}"
            out[key] = dict(r, modified=0)
        elif r.get("call") == "modifyOrder" and oid in out:
            o = out[oid]
            o["modified"] += 1
            for k in ("price", "trigger", "qty"):
                if r.get(k):
                    o[k] = r[k]
    return out


def slip(side, ref, fill):
    if not ref or not fill:
        return None
    return round((fill - ref) if side == "BUY" else (ref - fill), 2)


def build_rows(recs, book):
    """recs: fill-log lines of one day; book: AngelOne order book rows (dicts). Returns sheet rows."""
    by_id = {str(b.get("orderid")): b for b in (book or [])}
    rows = []
    for key, o in orders(recs).items():
        b = by_id.get(str(o.get("order_id")), {})
        status = str(b.get("orderstatus") or b.get("status") or ("not accepted" if not o.get("accepted") else ""))
        filled = int(_f(b.get("filledshares")) or 0)
        avg = _f(b.get("averageprice")) or None
        side = o.get("side") or ""
        ref = o.get("ltp")
        per = slip(side, ref, avg) if filled else None
        pct = round(100 * per / ref, 2) if per is not None and ref else None
        tot = round(per * filled, 2) if per is not None else None
        vs_trig = slip(side, o.get("trigger"), avg) if (filled and o.get("trigger")) else None
        notes = []
        if o.get("modified"):
            notes.append(f"modified {o['modified']}x")
        if ref is None:
            notes.append("no price at order")
        elif (o.get("ltp_age_s") or 0) > fill_log.max_age():
            notes.append("price at order was stale")
        if b.get("text"):
            notes.append(str(b.get("text"))[:80])
        d, _, t = str(o.get("ts") or "").partition("T")
        rows.append([d, t[:12], o.get("bot"), o.get("symbol"), side, o.get("qty"),
                     f"{o.get('variety') or ''} {o.get('ordertype') or ''}".strip(), o.get("price"), o.get("trigger"),
                     ref, o.get("ltp_age_s"), o.get("bid"), o.get("ask"), o.get("order_id") or "", status, filled,
                     avg, per, pct, tot, vs_trig, "; ".join(notes)])
    return rows


def summary(rows):
    """{bot: (filled orders, avg slippage %, total ₹)} for orders with a fill and a price at order."""
    acc = OrderedDict()
    for r in rows:
        if r[19] is None:
            continue
        n, pcts, tot = acc.get(r[2], (0, [], 0.0))
        pcts.append(r[18] or 0.0)
        acc[r[2]] = (n + 1, pcts, tot + r[19])
    return OrderedDict((k, (n, round(sum(p) / len(p), 2), round(t))) for k, (n, p, t) in acc.items())


def read_book():
    import ao_session
    smart = ao_session.connect("fill report", log=lambda m: None, wait=False)
    res = smart.orderBook()
    return (res or {}).get("data") or [] if isinstance(res, dict) else []


def _sheet():
    import live_ledger as L
    if L.off():
        return None
    sid = L._sheet_id()
    if not sid:
        return None
    import gspread
    return gspread.service_account(filename=L._sa_file()).open_by_key(sid)


def write_sheet(sh, rows):
    try:
        ws = sh.worksheet(TAB)
    except Exception:
        ws = sh.add_worksheet(title=TAB, rows=2000, cols=len(HEAD) + 2)
    if ws.row_values(1) != HEAD:
        ws.update(range_name="A1", values=[HEAD], value_input_option="RAW")
        try:
            ws.freeze(rows=1)
        except Exception:
            pass
    have = set(ws.col_values(14))
    new = [r for r in rows if not r[13] or r[13] not in have]
    if new:
        ws.append_rows([["" if v is None else v for v in r] for r in new], value_input_option="USER_ENTERED",
                       table_range="A1")
    return new


def run(day=None, dry_run=False, book=None, sh=None, say=None):
    day = day or fill_log.now_ist().date().isoformat()
    recs = fill_log.read_day(day)
    if not recs:
        print(f"no orders logged for {day}")
        return []
    if book is None:
        try:
            book = read_book() if day == fill_log.now_ist().date().isoformat() else []
        except Exception as e:
            print(f"order book not read: {e}")
            book = []
    rows = build_rows(recs, book)
    for r in rows:
        print(" | ".join("" if v is None else str(v) for v in r))
    if dry_run:
        return rows
    if sh is None:
        try:
            sh = _sheet()
        except Exception as e:
            print(f"sheet not opened: {e}")
    if sh is not None:
        write_sheet(sh, rows)
    s = summary(rows)
    if s:
        msg = f"Slippage {day} (fill vs price at order; + = cost):\n" + "\n".join(
            f"{bot}: {n} fills, avg {p:+.2f}%, ₹{t:+,}" for bot, (n, p, t) in s.items())
        (say or _tg)(msg)
    return rows


def _tg(msg):
    try:
        import notify
        notify.send("Fills", msg, loud=False)
    except Exception as e:
        print(f"telegram: {e}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--day")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    run(a.day, a.dry_run)


if __name__ == "__main__":
    main()
