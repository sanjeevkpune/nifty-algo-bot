"""
sheet_sync.py  --  get every trade row into the Google Sheet as it happens, even when Google says "busy" (17 Dec 2026).

Before, a bot wrote its row once (at entry, at exit) and, if Google refused it at that moment (429 quota: all bots,
the dashboard and the tests share one service account with ~60 reads a minute), the row was dropped. The next
successful write was usually the bot's day-end write, so the user saw the trade in the sheet and on the dashboard
only at EOD. A bot whose sheet could not be opened when it started (09:0x, when every bot opens it at once) wrote
nothing all day.

Now:

    q = sheet_sync.SheetQueue(os.path.join(STATE_DIR, "sheet_pending.json"), get=lambda: bot.sheet,
                              reopen=open_sheet_or_None, set_sheet=lambda s: setattr(bot, "sheet", s), log=log)
    q.write(tab, head, row)     # instead of sheet.upsert(tab, head, row); never raises
    q.retry()                   # from the bot's loop (or at the start of each cron run): resends what failed

  * A failed row is kept on disk (latest version per tab + row id), so a cron bot (MACD HA, 45-21 DTE) or a bot
    restart still sends it on the next run. A newer version of the same row replaces the older one.
  * retry() tries again at most every RETRY_SECS (60 s) and never waits/sleeps: a live bot's stop checks are
    never held up by Google.
  * When the sheet could not be opened, retry() opens it again (same 60 s pace).
  * Rows waiting for the Live P&L tab (live_ledger.py outbox) are resent on the same pace.

upsert_keyed() is for the two bots whose tabs have no id column (AO_Dual_v3, AO_v4_Trades, AO_v4_Daily): a row is
found by its key columns (e.g. Date + Session + Side + Symbol) and updated in place, else appended. Columns the bot
does not write (e.g. the extra 'Source' column) keep what the sheet has.
"""
import json
import os
import time

RETRY_SECS = float(os.environ.get("SHEET_RETRY_SECS", "60"))


def _read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def _write(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, default=str)
    os.replace(tmp, path)


class SheetQueue:
    """Upsert rows (sheet.upsert(tab, head, row), row[0] = the row's id) with a resend queue on disk."""

    def __init__(self, path, get, reopen=None, set_sheet=None, log=print, every=None):
        self.path = path
        self.get = get                    # -> the bot's sheet object (None: not open)
        self.reopen = reopen              # -> a new sheet object or None (None: sheet not configured / no reopen)
        self.set_sheet = set_sheet
        self.log = log
        self.every = RETRY_SECS if every is None else every
        self.next_try = 0.0
        self.warned = False
        data = _read(path) or {}
        self.pending = data.get("rows") if isinstance(data.get("rows"), list) else []

    # ---- queue on disk
    def _save(self):
        try:
            if self.pending:
                _write(self.path, {"rows": self.pending})
            elif os.path.exists(self.path):
                os.remove(self.path)
        except Exception as e:
            self.log(f"sheet queue not saved: {e}")

    def _put(self, tab, head, row):
        key = [tab, str(row[0]) if row else ""]
        self.pending = [p for p in self.pending if [p["tab"], p["key"]] != key]
        self.pending.append({"tab": tab, "key": key[1], "head": list(head), "row": list(row)})

    def _sheet(self):
        sh = self.get()
        if sh is None and self.reopen is not None:
            sh = self.reopen()
            if sh is not None and self.set_sheet:
                self.set_sheet(sh)
                self.log("Google Sheet opened (was not available at start)")
        return sh

    def __len__(self):
        return len(self.pending)

    # ---- public
    def write(self, tab, head, row):
        """Queue the row and send everything waiting now. True when the sheet has it. Never raises."""
        try:
            if self.get() is None and self.reopen is None:
                return False                                  # no sheet configured (tests, PC): nothing to do
            self._put(tab, head, row)
            return self.flush(force=True)
        except Exception as e:
            self.log(f"sheet queue: {e}")
            return False

    def retry(self):
        """From the bot's loop: resend waiting rows (and Live P&L rows) every `every` seconds. Never raises."""
        try:
            _ledger_retry()
        except Exception:
            pass
        if not self.pending:
            return True
        return self.flush(force=False)

    def flush(self, force=False):
        if not self.pending:
            return True
        if not force and time.time() < self.next_try:
            return False
        try:
            sh = self._sheet()
            if sh is None:
                self.next_try = time.time() + self.every
                self._save()
                return False
            while self.pending:
                p = self.pending[0]
                sh.upsert(p["tab"], p["head"], p["row"])
                self.pending.pop(0)
            self._save()
            if self.warned:
                self.log("sheet rows that had failed are now written")
            self.warned = False
            return True
        except Exception as e:
            self.next_try = time.time() + self.every
            self._save()
            self.log(f"sheet write failed ({len(self.pending)} row(s) kept, retry in {self.every:.0f}s): {str(e)[:200]}")
            self.warned = True
            return False


# ------------------------------------------------------------------ Live P&L outbox
_ledger = {"next": 0.0}


def _ledger_retry():
    """Resend rows waiting in live_ledger's outbox (a failed Live P&L write) every RETRY_SECS, not only on the next
    trade or at the 15:48 check."""
    if time.time() < _ledger["next"]:
        return
    _ledger["next"] = time.time() + RETRY_SECS
    import live_ledger
    if not live_ledger.off() and os.path.exists(live_ledger.OUTBOX):
        live_ledger.flush()


# ------------------------------------------------------------------ tabs without an id column
def col_letter(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def upsert_keyed(ws, header, keys, rows):
    """Write `rows` (lists in `header` order) to worksheet `ws`: a row whose `keys` columns match an existing row
    replaces that row's cells for our columns (other columns keep their value); new rows are appended. The tab's
    own header (row 1) decides the column order; our columns it lacks are added at the end. Raises on errors (the
    caller retries)."""
    if not rows:
        return
    values = ws.get_all_values()
    have = list(values[0]) if values else []
    if not have:
        ws.append_row(list(header))
        have, values = list(header), [list(header)]
    missing = [h for h in header if h not in have]
    if missing:
        if ws.col_count < len(have) + len(missing):
            ws.add_cols(len(have) + len(missing) - ws.col_count)
        ws.update(range_name=f"{col_letter(len(have) + 1)}1", values=[missing], value_input_option="RAW")
        have = have + missing
    pos = {h: i for i, h in enumerate(have)}
    kidx = [pos[k] for k in keys]

    def keyof(vals):
        vals = list(vals) + [""] * (len(have) - len(vals))
        return tuple(str(vals[i]).strip().upper() for i in kidx)

    index = {}
    for n, r in enumerate(values[1:], start=2):
        index.setdefault(keyof(r), n)
    updates, appends = [], []
    for row in rows:
        mine = dict(zip(header, row))
        k = tuple(str(mine.get(c, "")).strip().upper() for c in keys)
        if k in index:
            n = index[k]
            old = list(values[n - 1]) + [""] * (len(have) - len(values[n - 1]))
            new = [mine[h] if h in mine else old[i] for i, h in enumerate(have)]
            updates.append({"range": f"A{n}:{col_letter(len(have))}{n}", "values": [new]})
        else:
            appends.append([mine.get(h, "") for h in have])
    if updates:
        ws.batch_update(updates, value_input_option="USER_ENTERED")
    if appends:
        ws.append_rows(appends, value_input_option="USER_ENTERED", table_range="A1")
