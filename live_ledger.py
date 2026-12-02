"""Live P&L ledger: one row per LIVE trade from every bot, in its own tab, for your actual (real-money) P&L.

The bots' own tabs keep recording every trade, paper and live, exactly as before. On top of that, each bot calls
record(...) only when it is in LIVE mode, and the trade is added to the "Live P&L" tab of the V2 sheet
(GSHEET_ID_V2; override with LIVE_LEDGER_SHEET_ID / LIVE_LEDGER_TAB). Paper trades never reach it.

Safe for live bots: record() never raises. Each row is first saved to state/live_ledger_outbox.jsonl, then sent;
anything the sheet refused is sent on the next call (any bot). A row is sent once only (by its ref), so a
retry or a restarted bot can't double-count.

Columns: Date, Time (IST), Bot, Broker, Trade, Qty, Gross P&L, Charges, Net P&L, Exit reason, Ref, Logged at
"""
import datetime as dt
import fcntl
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.environ.get("LIVE_LEDGER_STATE_DIR", os.path.join(HERE, "state"))
OUTBOX = os.path.join(STATE_DIR, "live_ledger_outbox.jsonl")
SENT = os.path.join(STATE_DIR, "live_ledger_sent.json")
TAB = os.environ.get("LIVE_LEDGER_TAB", "Live P&L")
HEADERS = ["Date", "Time (IST)", "Bot", "Broker", "Trade", "Qty", "Gross P&L", "Charges", "Net P&L",
           "Exit reason", "Ref", "Logged at"]
CONFIG_FILE = "/etc/trade-config/config.env"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

# AngelOne F&O option charges (same rates as the bots): Rs 20/order, STT on sell premium, exchange, SEBI, stamp, GST
BROKERAGE = float(os.environ.get("BROKERAGE_PER_ORDER", "20"))
STT_SELL = float(os.environ.get("STT_SELL_PCT", "0.0015"))
EXCH_PCT = {"NFO": 0.0003503, "BFO": 0.000325}
SEBI_PCT, STAMP_BUY, GST = 0.000001, 0.00003, 0.18


def now_ist():
    return dt.datetime.now(IST)


def option_charges(side, qty, entry, exit_px, exch="NFO"):
    """Estimated charges for one option leg: its entry order and (if closed) its exit order."""
    total = 0.0
    orders = [(side, entry)] + ([("SELL" if side.upper() == "BUY" else "BUY", exit_px)] if exit_px is not None else [])
    for s, px in orders:
        if px is None:
            continue
        value = float(qty) * float(px)
        fee = value * EXCH_PCT.get(exch, 0.00035)
        sebi = value * SEBI_PCT
        total += BROKERAGE + fee + sebi + GST * (BROKERAGE + fee + sebi)
        total += value * STT_SELL if s.upper() == "SELL" else value * STAMP_BUY
    return round(total, 2)


def _config(key):
    v = os.environ.get(key)
    if v:
        return v
    try:
        with open(CONFIG_FILE) as f:
            for line in f:
                k, _, val = line.strip().partition("=")
                if k.replace("export ", "").strip() == key:
                    return val.strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def _sheet_id():
    return _config("LIVE_LEDGER_SHEET_ID") or _config("GSHEET_ID_V2")


def _sa_file():
    p = _config("SERVICE_ACCOUNT_FILE") or "service_account.json"
    return p if os.path.isabs(p) else os.path.join(HERE, p)


def _read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def record(bot, trade, qty, gross, charges, reason="", ref="", broker="AngelOne", when=None):
    """Add one LIVE trade to the Live P&L tab. Call it only in live mode. Never raises."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        t = when or now_ist()
        gross, charges = round(float(gross or 0), 2), round(float(charges or 0), 2)
        ref = ref or f"{bot}-{t.isoformat(timespec='seconds')}-{trade}"
        row = [t.strftime("%Y-%m-%d"), t.strftime("%H:%M:%S"), bot, broker, trade, qty, gross, charges,
               round(gross - charges, 2), reason or "", ref, ""]
        with open(OUTBOX, "a") as f:
            f.write(json.dumps({"ref": ref, "row": row}) + "\n")
        flush()
    except Exception as e:
        print(f"⚠️ Live P&L ledger: could not record {trade}: {e}")


def flush():
    """Send queued rows to the sheet. Returns True when nothing is left. Never raises."""
    lock = None
    try:
        if not os.path.exists(OUTBOX):
            return True
        lock = open(OUTBOX + ".lock", "w")
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(OUTBOX) as f:
            items = [json.loads(l) for l in f if l.strip()]
        sent = set(_read_json(SENT, []))
        todo = [it for it in items if it["ref"] not in sent]
        todo = list({it["ref"]: it for it in todo}.values())
        if todo:
            sid = _sheet_id()
            if not sid:
                print("⚠️ Live P&L ledger: no sheet id (GSHEET_ID_V2); rows kept in the outbox.")
                return False
            import gspread
            sh = gspread.service_account(filename=_sa_file()).open_by_key(sid)
            try:
                ws = sh.worksheet(TAB)
            except Exception:
                ws = sh.add_worksheet(title=TAB, rows=2000, cols=len(HEADERS))
                ws.append_row(HEADERS)
            stamp = now_ist().strftime("%Y-%m-%d %H:%M:%S")
            ws.append_rows([it["row"][:-1] + [stamp] for it in todo], value_input_option="USER_ENTERED",
                           table_range="A1")
            sent.update(it["ref"] for it in todo)
            with open(SENT + ".tmp", "w") as f:
                json.dump(sorted(sent), f)
            os.replace(SENT + ".tmp", SENT)
        os.remove(OUTBOX)
        return True
    except Exception as e:
        print(f"⚠️ Live P&L ledger: sheet write failed, will retry on the next trade: {e}")
        return False
    finally:
        if lock:
            lock.close()
