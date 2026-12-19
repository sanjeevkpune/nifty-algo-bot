#!/usr/bin/env python3
"""
live_ledger_check.py  --  day-end check that every LIVE trade made it to the 'Live P&L' tab.

Why (9 Dec 2026): each bot adds its live trades to 'Live P&L' itself (live_ledger.record). On 9 Dec both
Sunshine & Sunset sessions (SENSEX AM +1,606 and PM -7,602 net) were in the bot's own tab but never reached
'Live P&L'. Whatever stops a row on the way (a sheet error, a crash between the bot's own tab and the ledger,
a row lost while another bot was sending), this check finds it from the bots' own tabs and adds it.

How: reads 'Live P&L' and the bots' own tabs of the V2 sheet in one batch, builds the live trades of the day
from the own tabs (closed, LIVE only), and appends the ones 'Live P&L' does not have. A trade counts as already
there when its ref is there, or when a row of the same bot and date already names the same trade (its symbol or
session), so the per-leg Lemonn v3 rows of 8-9 Dec and differently-made refs never get a second row.
Added rows say "added by day-end check" in 'Logged at', and Telegram gets one note listing them.

    python3 live_ledger_check.py                  check today, add what is missing
    python3 live_ledger_check.py --days 5         check the last 5 calendar days
    python3 live_ledger_check.py --since 2026-12-03 --dry-run    only print what would be added

Cron (setup_vm_extras.sh, tag # LIVE-LEDGER-CHECK): 15:48 IST Mon-Fri, after the last exits (15:25) and before
pnl_tracker (15:50). Paper trades never go to 'Live P&L'. Safe for tests: LIVE_LEDGER_OFF=1 or an empty
GSHEET_ID_V2 writes nothing.
"""
import argparse
import datetime as dt
import json
import os
import sys
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import live_ledger as L  # noqa: E402

TABS = {
    "ledger": L.TAB,
    "adaptive": "Sheet1",
    "v4": "AO_v4_Trades",
    "v3": "AO_Dual_v3",
    "sns": "SnS_Paper_Trades",
    "macd": "MACD_HA_Trades",
    "sahi": "SAHI_BTST_Trades",
    "s45": "S45_Trades",
    "orb": "ORB_Trades",
    "ob": "OB_Trades",
    "b62": "B62_BTST_Trades",
}
BOT = {"adaptive": "Adaptive Strangle", "v4": "Lemonn v4 straddle", "v3": "Lemonn v3 dual session",
       "sns": "Sunshine & Sunset", "macd": "MACD HA credit spread", "sahi": "SAHI BTST", "s45": "45-21 DTE strangle",
       "orb": "ORB Retest credit spread", "b62": "62.5 BTST",
       # option_buy/ writes each strategy's own name in the Live P&L tab
       "ob_ce3": "CE buy 3-min (version E)", "ob_pe3": "PE buy 3-min (V3)", "ob_ce5": "CE buy 5-min (best)"}


def records(values):
    """Sheet values (header row first) -> list of dicts by header name."""
    if not values:
        return []
    head = [str(h).strip() for h in values[0]]
    return [{h: (str(r[i]).strip() if i < len(r) else "") for i, h in enumerate(head)} for r in values[1:]]


def num(v):
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip() or 0)
    except ValueError:
        return 0.0


def live_flag(v):
    """Paper column (TRUE/FALSE) -> True when the row is a LIVE trade."""
    return str(v).strip().upper() in ("FALSE", "0", "NO")


def exch_of(symbol):
    return "BFO" if str(symbol).upper().startswith(("SENSEX", "BANKEX")) else "NFO"


def date_time(v):
    """'2026-12-09 10:00', '2026-12-09T10:00:05+05:30' -> ('2026-12-09', '10:00:05')."""
    s = str(v).strip().replace("T", " ")
    d, _, t = s.partition(" ")
    return d[:10], (t[:8] if len(t) >= 8 else (t[:5] + ":00" if len(t) >= 5 else ""))


def trade(bot_key, date, time, text, qty, gross, charges, reason, ref, keys):
    """One expected Live P&L row. keys: strings any of which, found in an existing row's Trade text of the same
    bot and date, means the trade is already there (None = any row of that bot and date counts)."""
    return {"bot": BOT[bot_key], "date": date, "time": time or "", "text": text, "qty": qty,
            "gross": round(gross, 2), "charges": round(charges, 2), "reason": reason, "ref": ref, "keys": keys}


def expected(raw, days):
    """Live closed trades on the given dates, from each bot's own tab."""
    out = []
    for r in records(raw.get("adaptive")):
        if r.get("Date") in days and r.get("Session_Status") == "TRADED" and "LIVE" in r.get("Strategy_Version", ""):
            ce, pe = r.get("Initial_CE_Symbol", ""), r.get("Initial_PE_Symbol", "")
            out.append(trade("adaptive", r["Date"], r.get("Timestamp"), f"NIFTY strangle {ce} / {pe}",
                             r.get("Active_Qty"), num(r.get("Gross_PnL")), num(r.get("Charges")),
                             r.get("Exit_Reason", ""), f"adaptive-{r['Date']}-{ce}-{pe}", [ce]))

    def legs_by(rows, group):
        g = OrderedDict()
        for r in rows:
            if r.get("Date") in days and live_flag(r.get("Paper")) and r.get("Exit", "") != "":
                g.setdefault(group(r), []).append(r)
        return g

    def leg_money(legs):
        gross = sum(num(l.get("Leg_PnL")) for l in legs)
        ch = sum(L.option_charges(l.get("Side", "SELL"), num(l.get("Qty")), num(l.get("Entry")), num(l.get("Exit")),
                                  exch_of(l.get("Symbol"))) for l in legs)
        qty = max((int(num(l.get("Qty"))) for l in legs), default=0)
        reasons = ", ".join(sorted({l.get("Reason", "") for l in legs if l.get("Reason") and "hedge" not in
                                    l.get("Leg", "")}))
        return gross, ch, qty, reasons

    for (date,), legs in legs_by(records(raw.get("v4")), lambda r: (r["Date"],)).items():
        gross, ch, qty, why = leg_money(legs)
        strike = next((l["Symbol"] for l in legs if "hedge" not in l.get("Leg", "")), "")
        out.append(trade("v4", date, "", f"{legs[0].get('Index', 'NIFTY')} straddle {strike}"
                         + (" + hedges" if any("hedge" in l.get("Leg", "") for l in legs) else ""),
                         qty, gross, ch, why, f"ao_v4-{date}", None))

    for (date, idx, sess), legs in legs_by(records(raw.get("v3")),
                                           lambda r: (r["Date"], r.get("Index", ""), r.get("Session", ""))).items():
        gross, ch, qty, why = leg_money(legs)
        shorts = [l["Symbol"] for l in legs if l.get("Side") == "SELL"]
        out.append(trade("v3", date, "", f"{idx} {sess} " + " / ".join(shorts)
                         + (" + hedges" if any(l.get("Side") == "BUY" for l in legs) else ""),
                         qty, gross, ch, why, f"ao_v3-{date}-{sess}", [f"{idx} {sess}"]))

    for r in records(raw.get("sns")):
        if r.get("Date") in days and r.get("Mode") == "LIVE" and r.get("Status") == "CLOSED":
            idx, sess = r.get("Index", ""), r.get("Session", "")
            why = ", ".join(sorted({x for x in (r.get("CE exit reason"), r.get("PE exit reason")) if x}))
            out.append(trade("sns", r["Date"], r.get("Exit time"),
                             f"{idx} {sess} straddle {r.get('Short CE', '')} / {r.get('Short PE', '')} + hedges",
                             r.get("Qty"), num(r.get("Gross P&L ₹")), num(r.get("Charges ₹")), why,
                             f"sns-{r['Date']}-{idx}-{sess}", [f"{idx} {sess} "]))

    for r in records(raw.get("macd")):
        d, t = date_time(r.get("Closed", ""))
        if d in days and r.get("Mode") == "LIVE" and r.get("Status") == "CLOSED":
            out.append(trade("macd", d, t, f"NIFTY {r.get('Side', '')} spread {r.get('Short', '')} / {r.get('Hedge', '')}",
                             r.get("Qty"), num(r.get("Gross P&L ₹")), num(r.get("Charges ₹")), r.get("Exit reason", ""),
                             f"macd_ha-{r.get('Trade id', '')}", [r.get("Short", "")]))

    for r in records(raw.get("sahi")):
        d, t = date_time(r.get("Exit (IST)", ""))
        if d in days and r.get("Mode") == "LIVE" and r.get("Status") == "CLOSED":
            out.append(trade("sahi", d, t, f"{r.get('Index', '')} {r.get('Side', '')} buy {r.get('Symbol', '')}",
                             r.get("Qty"), num(r.get("Gross P&L ₹")), num(r.get("Charges ₹")), r.get("Exit reason", ""),
                             f"sahi_btst-{r.get('Trade id', '')}", [r.get("Symbol", "")]))

    for r in records(raw.get("s45")):
        d, t = date_time(r.get("Closed", ""))
        if d in days and r.get("Mode") == "LIVE" and r.get("Status") == "CLOSED":
            out.append(trade("s45", d, t, f"NIFTY {r.get('Strikes', '')} strangle {r.get('Expiry', '')}",
                             r.get("Qty"), num(r.get("Gross P&L ₹")), num(r.get("Charges ₹")), r.get("Exit reason", ""),
                             f"s45-{r.get('Trade id', '')}", [r.get("CE symbol", "")] if r.get("CE symbol") else None))

    for r in records(raw.get("orb")):
        d, t = date_time(f"{r.get('Date', '')} {r.get('Exit time', '')}".strip())
        if d in days and r.get("Mode") == "LIVE" and r.get("Status") == "CLOSED":
            out.append(trade("orb", d, t, f"NIFTY {r.get('Sell symbol', '')} / {r.get('Hedge symbol', '')} spread",
                             r.get("Qty"), num(r.get("Gross P&L ₹")), num(r.get("Charges ₹")), r.get("Exit reason", ""),
                             f"orb-{r.get('Trade id', '')}", [r.get("Sell symbol", "")] if r.get("Sell symbol") else None))

    ob_ref = {"CE buy 3-min (version E)": "ob_ce3", "PE buy 3-min (V3)": "ob_pe3", "CE buy 5-min (best)": "ob_ce5"}
    for r in records(raw.get("ob")):      # option_buy/: three strategies in one tab (column Strategy)
        d, t = date_time(f"{r.get('Date', '')} {r.get('Exit time', '')}".strip())
        if d in days and r.get("Mode") == "LIVE" and r.get("Status") == "CLOSED":
            key = ob_ref.get(r.get("Strategy", ""))
            if not key:
                continue
            out.append(trade(key, d, t, f"NIFTY {'CE' if 'CE' in key else 'PE'} buy {r.get('Symbol', '')}",
                             r.get("Qty"), num(r.get("Gross P&L ₹")), num(r.get("Charges ₹")), r.get("Exit reason", ""),
                             f"{key}-{r.get('Trade id', '')}", [r.get("Symbol", "")]))

    for r in records(raw.get("b62")):
        d, t = date_time(r.get("Exit (IST)", ""))
        if d in days and r.get("Mode") == "LIVE" and r.get("Status") == "CLOSED":
            out.append(trade("b62", d, t, f"{r.get('Index', '')} {r.get('Side', '')} buy {r.get('Symbol', '')}",
                             r.get("Qty"), num(r.get("Gross P&L ₹")), num(r.get("Charges ₹")), r.get("Exit reason", ""),
                             f"btst625-{r.get('Trade id', '')}", [r.get("Symbol", "")]))
    return out


def missing(raw, days):
    have = records(raw.get("ledger"))
    refs = {r.get("Ref", "") for r in have}
    out = []
    for e in expected(raw, days):
        if e["ref"] in refs:
            continue
        same = [r.get("Trade", "") + " " for r in have if r.get("Bot") == e["bot"] and r.get("Date") == e["date"]]
        if same and (e["keys"] is None or any(k and k in t for k in e["keys"] for t in same)):
            continue
        out.append(e)
    return out


def fetch(sh):
    names = list(TABS)
    have = {ws.title for ws in sh.worksheets()}
    use = [n for n in names if TABS[n] in have]
    res = sh.values_batch_get([f"'{TABS[n]}'!A1:AZ" for n in use])
    return {n: vr.get("values", []) for n, vr in zip(use, res.get("valueRanges", []))}


def run(days, dry_run=False, sh=None, say=None):
    """Returns the list of rows added (or that would be added)."""
    if L.off():
        print("LIVE_LEDGER_OFF is set: nothing checked")
        return []
    L.flush()                                    # anything still queued goes first, under its own ref
    if sh is None:
        sid = L._sheet_id()
        if not sid:
            print("no sheet id (GSHEET_ID_V2): nothing checked")
            return []
        import gspread
        sh = gspread.service_account(filename=L._sa_file()).open_by_key(sid)
    raw = fetch(sh)
    todo = missing(raw, set(days))
    stamp = L.now_ist().strftime("%Y-%m-%d %H:%M:%S")
    rows = [[e["date"], e["time"], e["bot"], "AngelOne", e["text"], e["qty"], e["gross"], e["charges"],
             round(e["gross"] - e["charges"], 2), e["reason"], e["ref"], f"added by day-end check {stamp}"]
            for e in todo]
    for r in rows:
        print(("WOULD ADD " if dry_run else "ADD ") + " | ".join(str(x) for x in r))
    if not rows:
        print(f"Live P&L complete for {', '.join(sorted(days))}")
        return []
    if dry_run:
        return rows
    ws = sh.worksheet(L.TAB)
    ws.append_rows(rows, value_input_option="USER_ENTERED", table_range="A1")
    sent = set(L._read_json(L.SENT, []))
    sent.update(e["ref"] for e in todo)
    os.makedirs(L.STATE_DIR, exist_ok=True)
    with open(L.SENT + ".tmp", "w") as f:
        json.dump(sorted(sent), f)
    os.replace(L.SENT + ".tmp", L.SENT)
    msg = ("⚠️ Live P&L check: these live trades were missing from the 'Live P&L' tab and have been added "
           "from the bots' own tabs:\n" + "\n".join(f"{e['date']} {e['bot']}: {e['text'][:70]} net ₹"
                                                     f"{e['gross'] - e['charges']:+,.0f}" for e in todo))
    (say or _tg)(msg)
    return rows


def _tg(msg):
    try:
        import notify
        notify.send("Live P&L", msg, loud=False)
    except Exception as e:
        print(f"telegram: {e}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=1, help="check this many calendar days back from today (default 1)")
    ap.add_argument("--since", help="check every day from this date (YYYY-MM-DD) to today")
    ap.add_argument("--dry-run", action="store_true", help="print only, add nothing")
    a = ap.parse_args(argv)
    today = L.now_ist().date()
    start = dt.date.fromisoformat(a.since) if a.since else today - dt.timedelta(days=max(a.days, 1) - 1)
    days = [(start + dt.timedelta(days=i)).isoformat() for i in range((today - start).days + 1)]
    try:
        run(days, a.dry_run)
    except Exception as e:
        print(f"⚠️ Live P&L check failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
