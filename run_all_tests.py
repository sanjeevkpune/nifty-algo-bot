#!/usr/bin/env python3
"""
run_all_tests.py  --  one test run for every strategy on the VM: sanity, regression and UAT.
Run it after market hours (it refuses to run the live UAT checks while the bots trade).

    python3 run_all_tests.py                 sanity + regression (offline, places no orders, ~3-5 min)
    python3 run_all_tests.py --sanity        sanity only (seconds)
    python3 run_all_tests.py --uat           sanity + regression + live read-only checks (VM, after 15:45)
    python3 run_all_tests.py --uat --telegram    ... and send the result to Telegram
    python3 run_all_tests.py --only lemonn   only the checks whose name contains "lemonn"
    python3 run_all_tests.py --list          list every check

What each level covers
  SANITY      every .py compiles, every .sh parses, the JSON files load, the holiday and key-event files
              parse (no weekends, upcoming dates present), the Bot settings script works, every cron log is
              rotated and every per-day file has a cleanup rule, and on the VM: the crontab has every bot's
              line and no retired Dhan line, the 09:00 cleanup and hourly logrotate really ran, no file is
              past its age limit, no log above 8 MB, journal under its cap, disk below the alert level.
  REGRESSION  every strategy's offline test suite (simulated market and broker: no login, no orders,
              no Telegram, no Google): Adaptive Strangle, Lemonn v3/v4 AngelOne, Sunshine & Sunset,
              Hilega-Milega alerts + paper, ETF ki Dukan universe refresh, MACD Heikin-Ashi v2 (when present),
              shared AngelOne session, key event days, hourly P&L, and the dashboard in demo mode.
  UAT         live but READ-ONLY on the VM: AngelOne login through the shared session, NIFTY and India VIX
              prices, funds, the margin calculator for a 1-lot NIFTY straddle, the V2 Google Sheet, Telegram,
              the dashboard, ETF ki Dukan's own setup check, and every report script in print-only mode.
              No order is placed.

Exit code 0 = all passed. A report is saved to logs/test_report_<date>_<time>.txt.
"""
import argparse
import datetime as dt
import glob
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
IST = ZoneInfo("Asia/Kolkata")
PY = sys.executable or "python3"
SKIP_DIRS = {".git", "__pycache__", "node_modules", "state", "logs"}

# Offline suites: (name, path relative to the repo, timeout seconds)
SUITES = [
    ("Adaptive Strangle: exits, rolls, lock", "tests/test_adaptive_exit.py", 300),
    ("Lemonn v3 + v4 on AngelOne: full simulated days", "tests/test_lemonn_angelone.py", 300),
    ("Hedges first: Adaptive Strangle + Lemonn v4", "tests/test_hedges.py", 300),
    ("Hedges first: Lemonn v3 dual-session", "tests/test_v3_hedges.py", 300),
    ("Shared AngelOne session", "tests/test_ao_session.py", 300),
    ("Telegram message layout (no real sends)", "tests/test_notify.py", 60),
    ("Order-time price log + day-end slippage report", "tests/test_fill_log.py", 120),
    ("Key market event days", "tests/test_market_events.py", 120),
    ("Hourly consolidated P&L", "tests/test_hourly_pnl.py", 120),
    ("Afternoon gate: skip PM straddles when day is green", "tests/test_pm_gate.py", 120),
    ("Dashboard: live and paper P&L kept apart", "tests/test_dashboard_pnl.py", 120),
    ("Dashboard: live desk (P&L line, bot switches)", "tests/test_dashboard_live.py", 120),
    ("Dashboard: RSI shopping list (check, ideas, trade record)", "tests/test_dashboard_shopping.py", 120),
    ("Dashboard: realised P&L tab (day / month / year book)", "tests/test_dashboard_realised.py", 60),
    ("Dashboard: live trade closed while on paper stays in the live total", "tests/test_dashboard_offmode.py", 60),
    ("Live P&L ledger (live trades only)", "tests/test_live_ledger.py", 120),
    ("Live P&L day-end check (lost rows added)", "tests/test_live_ledger_check.py", 120),
    ("Google Sheets quota retry + dashboard reads", "tests/test_gsheet_client.py", 120),
    ("Sunshine & Sunset: paper", "sunshine_sunset/test_sns_paper.py", 300),
    ("Sunshine & Sunset: live order path", "sunshine_sunset/test_sns_live.py", 300),
    ("Hilega-Milega weekly alerts", "hilega_milega/test_hm_alerts.py", 300),
    ("Hilega-Milega paper trading", "hilega_milega/test_hm_paper.py", 300),
    ("Hilega-Milega daily scan", "hilega_milega/test_hm_daily.py", 120),
    ("ETF ki Dukan universe refresh", "etf_dukan/test_universe_refresh.py", 300),
    ("ETF ki Dukan after a VM restart (watchdog, lock)", "etf_dukan/test_restart.py", 120),
    ("ETF ki Dukan shares sold by hand", "etf_dukan/test_hand_sales.py", 120),
    ("MACD Heikin-Ashi v2", "macd_ha/test_macd_ha.py", 300),
    ("Positions closed by hand at AngelOne (all live bots)", "tests/test_hand_close.py", 120),
    ("Sheet rows as they happen (resend queue, v3/v4 entry rows, parked LIVE)", "tests/test_sheet_sync.py", 120),
    ("SAHI BTST option buying", "sahi_btst/test_sahi_btst.py", 300),
    ("45-21 DTE NIFTY strangle", "strangle_45_21/test_strangle_45_21.py", 300),
    ("ORB Retest credit spread", "orb_retest/test_orb_retest.py", 300),
    ("Option buyers: CE 3-min, PE 3-min, CE 5-min", "option_buy/test_option_buy.py", 300),
    ("62.5 BTST option buying (SAHI engine)", "btst625/test_btst625.py", 120),
    ("Strategy mix switch (preset + runtime ON/OFF)", "mix12/test_mix12.py", 60),
    ("₹30L plan: switch (paper report), margin cover, salary", "plan30l/test_plan30l.py", 120),
    ("₹40L Plan B: switch (paper report), margin cover, reserve, ₹1L withdrawal order", "plan40l/test_plan40l.py", 120),
    ("Shopping list: day-end auto-record of your AngelOne trades", "tests/test_shop_autorecord.py", 120),
    ("m.Stock adapter + paper test bot", "mstock_test/test_mstock.py", 120),
]
# Cron tags every VM must have (setup_vm_extras.sh / setup_etf_dukan.sh / startup.sh)
CRON_TAGS = ["adaptive_strangle_v2.py", "# ADAPTIVE-START", "# AO-SESSION", "# AO-LEMONN-V4", "# AO-LEMONN-V3", "# ADAPTIVE-WATCHDOG",
             "# SNS-PAPER", "# HM-PAPER", "# VM-DAILY-SUMMARY", "# HOURLY-PNL", "# MARKET-CALENDAR",
             "# PNL-BY-MODE", "# LIVE-LEDGER-CHECK", "# FILL-REPORT", "# PLAN40L", "# SHOP-AUTOREC"]
RETIRED = ["lemonn_nifty_sideways_v4_dhan.py", "dhan_improved_with_filters.py"]


class Run:
    def __init__(self, only=None):
        self.rows, self.only = [], (only or "").lower()

    def want(self, name):
        return not self.only or self.only in name.lower()

    def add(self, level, name, status, detail="", secs=0.0):
        self.rows.append((level, name, status, detail, secs))
        mark = {"PASS": "✅", "FAIL": "❌", "WARN": "⚠️", "SKIP": "⏭️"}[status]
        print(f"{mark} [{level}] {name}" + (f"  ({secs:.0f}s)" if secs >= 1 else "") + (f"\n      {detail}" if detail else ""),
              flush=True)

    def check(self, level, name, fn):
        if not self.want(name):
            return
        t = time.time()
        try:
            res = fn()
            status, detail = res if isinstance(res, tuple) else ("PASS", res or "")
        except Exception as e:
            status, detail = "FAIL", f"{type(e).__name__}: {e}"[:400]
        self.add(level, name, status, detail, time.time() - t)

    def failed(self):
        return [r for r in self.rows if r[2] == "FAIL"]


# ------------------------------------------------------------------ helpers
def repo_files(ext):
    out = []
    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        out += [os.path.join(root, f) for f in files if f.endswith(ext)]
    return sorted(out)


# Offline runs get these settings. They are BLANKED, not removed: the bots read /etc/trade-config/config.env with
# setdefault, so a removed key comes back with its real value on the VM. (On 2 Dec 2026 that let the Lemonn and
# Sunshine simulated days write fake trades into the real sheet and the Live P&L tab.)
SANDBOX_DIR = os.path.join(tempfile.gettempdir(), "run_all_tests_sandbox")
OFFLINE_ENV = {
    "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "",                      # never message the phone
    "GSHEET_ID_V2": "", "GSHEET_ID": "", "EKD_GSHEET_ID": "", "SNS_GSHEET_ID": "", "HM_GSHEET_ID": "",
    "MHA_GSHEET_ID": "", "SB_GSHEET_ID": "", "S45_GSHEET_ID": "", "ORB_GSHEET_ID": "", "LIVE_LEDGER_SHEET_ID": "",                     # never touch a real Google Sheet
    "SERVICE_ACCOUNT_FILE": os.path.join(SANDBOX_DIR, "no_service_account.json"),
    "EKD_SERVICE_ACCOUNT_FILE": os.path.join(SANDBOX_DIR, "no_service_account.json"),
    "GCP_SA_FILE": os.path.join(SANDBOX_DIR, "no_service_account.json"),
    "LIVE_LEDGER_OFF": "1", "LIVE_LEDGER_STATE_DIR": os.path.join(SANDBOX_DIR, "live_ledger"),
    "HAND_CLOSE_STATE_DIR": os.path.join(SANDBOX_DIR, "hand_close"),       # never the bots' shared AngelOne book cache
    "OB_GSHEET_ID": "",
    "MIX12_CONFIG_ENV": os.path.join(SANDBOX_DIR, "no_mix_switch.env"),     # the real mix switch never blocks a test
}


def run_cmd(args, timeout, cwd=HERE, env=None, offline=True):
    e = dict(os.environ)
    if offline:
        e.update(OFFLINE_ENV)
    # UAT (offline=False) keeps the real settings: those checks are read-only and run with --print /
    # --no-telegram, and the ETF setup check must SEE the Telegram token to confirm it is configured.
    e.update(env or {})
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def tail(text, n=6):
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return " | ".join(lines[-n:])[:600]


def now_ist():
    return dt.datetime.now(IST)


def load_env():
    """On the VM the bots' settings are in /etc/trade-config/*.env (only needed for UAT)."""
    for path in ("/etc/trade-config/config.env", "/etc/trade-config/etf_dukan.env"):
        try:
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip())
        except OSError:
            pass


# ------------------------------------------------------------------ SANITY
def sanity(r):
    def compile_all():
        bad = []
        files = repo_files(".py")
        for f in files:
            try:
                with open(f, encoding="utf-8") as fh:
                    compile(fh.read(), f, "exec")
            except (SyntaxError, ValueError) as e:
                bad.append(f"{os.path.relpath(f, HERE)}: {e}")
        return ("FAIL", "; ".join(bad)) if bad else f"{len(files)} files"
    r.check("SANITY", "Every Python file compiles", compile_all)

    def bash_all():
        bad = []
        files = repo_files(".sh")
        for f in files:
            code, out = run_cmd(["bash", "-n", f], 30)
            if code:
                bad.append(f"{os.path.relpath(f, HERE)}: {tail(out, 2)}")
        return ("FAIL", "; ".join(bad)) if bad else f"{len(files)} scripts"
    r.check("SANITY", "Every shell script parses", bash_all)

    def json_all():
        files = [f for f in repo_files(".json") if "/state/" not in f]
        for f in files:
            with open(f, encoding="utf-8") as fh:
                json.load(fh)
        return f"{len(files)} files"
    r.check("SANITY", "JSON files load (playbook, snapshot, seeds)", json_all)

    def calendar_files():
        sys.path.insert(0, HERE)
        import market_events
        ev, hol = market_events.load(), market_events.holidays()
        weekend = [str(d) for d in list(ev) + list(hol) if d.weekday() >= 5]
        if weekend:
            return "FAIL", "weekend dates listed: " + ", ".join(weekend)
        today = now_ist().date()
        nxt = [d for d in ev if d >= today]
        warn = []
        if not nxt:
            warn.append("no upcoming key event day in market_events.txt")
        elif min(nxt) > today + dt.timedelta(days=75):
            warn.append(f"next key event day is {min(nxt)}: check RBI / election dates were added")
        if not any(d.year == today.year + 1 for d in hol) and today.month >= 12:
            warn.append(f"no {today.year + 1} NSE holidays yet in etf_dukan/nse_holidays.txt (NSE circular, mid-Dec)")
        msg = f"{len(ev)} event days, {len(hol)} holidays; next event {min(nxt) if nxt else '-'}"
        return ("WARN", msg + "; " + "; ".join(warn)) if warn else msg
    r.check("SANITY", "Holiday and key event files", calendar_files)

    def settings_script():
        code, out = run_cmd([PY, ".github/scripts/bot_settings.py", "--out", os.devnull, "--summary", os.devnull], 60,
                            env={"CURRENT": "", "EKD_META": "", "STRATEGY": "All strategies", "MODE": "keep as is",
                                 "GITHUB_OUTPUT": os.devnull})
        return ("FAIL", tail(out)) if code else "dry run ok"
    r.check("SANITY", "Bot settings workflow script", settings_script)

    def crontab():
        try:
            code, out = run_cmd(["crontab", "-l"], 20)
        except FileNotFoundError:
            code = 1
        if code:
            return "SKIP", "no crontab here (not the VM)"
        tags = CRON_TAGS + (["# MACD-HA"] if os.path.exists(os.path.join(HERE, "macd_ha", "macd_ha_bot.py")) else []) \
            + (["# SAHI-BTST"] if os.path.exists(os.path.join(HERE, "sahi_btst", "sahi_btst_bot.py")) else []) \
            + (["# STRANGLE-45-21"] if os.path.exists(os.path.join(HERE, "strangle_45_21", "strangle_45_21_bot.py")) else []) \
            + (["# ORB-RETEST"] if os.path.exists(os.path.join(HERE, "orb_retest", "orb_retest_bot.py")) else []) \
            + (["# OPTION-BUY"] if os.path.exists(os.path.join(HERE, "option_buy", "option_buy_bot.py")) else []) \
            + (["# BTST625"] if os.path.exists(os.path.join(HERE, "btst625", "btst625_bot.py")) else [])
        missing = [t for t in tags if t not in out]
        active = [l for l in out.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        retired = [x for x in RETIRED if any(x in l for l in active)]
        if retired:
            return "FAIL", "retired Dhan bot still scheduled: " + ", ".join(retired)
        if missing:
            return "WARN", "missing cron lines: " + ", ".join(missing) + " (re-run setup_vm_extras.sh)"
        return f"{len(active)} active lines, every bot scheduled"
    r.check("SANITY", "VM crontab: every bot on AngelOne, no Dhan", crontab)

    def log_coverage():
        """Every log a cron line appends to is rotated by bot_logrotate.conf, and every per-day file the bots
        write has a delete rule in cleanup_logs.sh."""
        import fnmatch
        import re
        cron_src = ""
        for f in ("startup.sh", "setup_vm_extras.sh", "etf_dukan/setup_etf_dukan.sh"):
            try:
                cron_src += open(os.path.join(HERE, f), encoding="utf-8").read()
            except OSError:
                pass
        logs = set(re.findall(r">>\s*(?:\$\{TARGET_DIR\}|\$TARGET_DIR|/home/[^/\s]+/trading-bot)/([\w./-]+\.log)", cron_src))
        logs |= {"etf_dukan/" + l for l in re.findall(r">>\s*\$\{BOT_DIR\}/([\w./-]+\.log)", cron_src)}   # setup_etf_dukan.sh
        conf = open(os.path.join(HERE, "bot_logrotate.conf"), encoding="utf-8").read()
        globs = [g.split("/trading-bot/", 1)[1] for g in re.findall(r"^(/\S+\.log)", conf, re.M) if "/trading-bot/" in g]
        unrotated = sorted(l for l in logs if not any(fnmatch.fnmatch(l, g) and l.count("/") == g.count("/") for g in globs))
        clean = open(os.path.join(HERE, "cleanup_logs.sh"), encoding="utf-8").read()
        daily = {"run_lock_*.json": "adaptive run locks", "lemonn_*_2*.json": "Lemonn state", "sns_2*.json": "Sunshine & Sunset state",
                 "sns_skip_*.flag": "Sunshine & Sunset skip flags", "macd_v2_2*.json": "MACD v2 P&L export",
                 "sahi_btst_2*.json": "SAHI BTST P&L export", "s45_2*.json": "45-21 strangle P&L export",
                 "orb_retest_2*.json": "ORB Retest P&L export", "ob_*_2*.json": "option buyers P&L exports",
                 "btst625_2*.json": "62.5 BTST P&L export",
                 "mstock_paper_2*.json": "m.Stock test bot state",
                 "ms_master_*.json": "m.Stock scrip master copies", "mstock_session_*.json": "m.Stock day tokens",
                 "ao_master_*.json": "scrip master copies", "test_report_*.txt": "test reports", "closes_*.json": "ETF price cache"}
        uncovered = [what for pat, what in daily.items() if pat not in clean]
        if unrotated or uncovered:
            return "FAIL", ("logs not rotated: " + ", ".join(unrotated) if unrotated else "") + \
                ("; per-day files never deleted: " + ", ".join(uncovered) if uncovered else "")
        return f"{len(logs)} cron logs all rotated (weekly / 5 MB, 60 days); {len(daily)} per-day file types cleaned"
    r.check("SANITY", "Logging and cleanup rules cover every bot", log_coverage)

    def vm_housekeeping():
        """On the VM: the 09:00 cleanup and the hourly logrotate really ran, nothing outlived its limit."""
        if not os.path.exists(os.path.join(HERE, "cleanup.log")) and not os.path.exists(os.path.join(HERE, "logrotate.status")):
            return "SKIP", "not the VM (no cleanup.log / logrotate.status)"
        now, bad, warn = time.time(), [], []
        age_h = lambda p: (now - os.path.getmtime(p)) / 3600 if os.path.exists(p) else None
        a = age_h(os.path.join(HERE, "cleanup.log"))
        if a is None or a > 96:
            bad.append("daily cleanup has not run for " + ("ever" if a is None else f"{a / 24:.0f} days"))
        a = age_h(os.path.join(HERE, "logrotate.status"))
        if a is None or a > 26:
            bad.append("hourly logrotate has not run" + ("" if a is None else f" for {a:.0f} h"))
        limit_d = {"run_lock_*.json": int(os.environ.get("CLEAN_LOCK_DAYS", 10)),
                   "state/lemonn_*_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "state/macd_v2_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "state/sahi_btst_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "state/s45_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "state/orb_retest_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "state/ob_*_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "state/btst625_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "sunshine_sunset/state/sns_2*.json": int(os.environ.get("CLEAN_STATE_DAYS", 45)),
                   "logs/test_report_*.txt": int(os.environ.get("CLEAN_REPORT_DAYS", 30)),
                   "logs/20*-*-*": int(os.environ.get("CLEAN_SMARTAPI_DAYS", 3))}
        for pat, days in limit_d.items():
            old = [p for p in glob.glob(os.path.join(HERE, pat)) if (now - os.path.getmtime(p)) / 86400 > days + 2]
            if old:
                bad.append(f"{len(old)} x {pat} older than {days} days")
        big = [os.path.relpath(p, HERE) for d in ("", "etf_dukan/logs", "hilega_milega/logs", "sunshine_sunset/logs", "macd_ha/logs", "sahi_btst/logs", "strangle_45_21/logs", "orb_retest/logs", "mstock_test/logs", "option_buy/logs", "btst625/logs", "dashboard")
               for p in glob.glob(os.path.join(HERE, d, "*.log")) if os.path.getsize(p) > 8e6]
        if big:
            warn.append("logs above 8 MB (rotation should cap them at 5 MB): " + ", ".join(big))
        try:
            out = subprocess.run(["journalctl", "--disk-usage"], capture_output=True, text=True, timeout=20).stdout
            import re
            m = re.search(r"take up ([\d.]+)([KMG])", out)
            if m and float(m.group(1)) * {"K": 1e-3, "M": 1, "G": 1e3}[m.group(2)] > 260:
                warn.append(f"system journal {m.group(1)}{m.group(2)} (cap is 200M)")
        except Exception:
            pass
        import shutil
        du = shutil.disk_usage("/")
        pct = du.used / du.total * 100
        if pct >= int(os.environ.get("DISK_WARN_PCT", 80)):
            warn.append(f"disk {pct:.0f}% full")
        if bad:
            return "FAIL", "; ".join(bad + warn)
        if warn:
            return "WARN", "; ".join(warn)
        return f"cleanup + logrotate running; nothing past its age limit; disk {pct:.0f}% used"
    r.check("SANITY", "VM housekeeping: cleanup and log rotation working", vm_housekeeping)

    def ledger_queue():
        """The Live P&L queue on this machine holds no rows from bots in paper mode (a test leftover: paper bots
        never record). Any found are removed from the local queue; the sheet itself is not touched."""
        sys.path.insert(0, HERE)
        import live_ledger
        if not os.path.exists(live_ledger.OUTBOX) and not os.path.exists(live_ledger.SENT):
            return "SKIP", "no Live P&L queue here"
        q, s = live_ledger.purge_paper_rows()
        if q or s:
            return "WARN", f"removed {q} queued row(s) and {s} sent mark(s) from bots in paper mode (test leftovers)"
        return "only live bots' rows"
    r.check("SANITY", "Live P&L queue: no test or paper rows", ledger_queue)


# ------------------------------------------------------------------ REGRESSION
def regression(r):
    for name, rel, timeout in SUITES:
        def one(rel=rel, timeout=timeout):
            path = os.path.join(HERE, rel)
            if not os.path.exists(path):
                return "SKIP", f"{rel} not in this checkout"
            with open(path, encoding="utf-8") as f:
                has_main = "__main__" in f.read()
            args = [PY, rel] if has_main else [PY, "-m", "unittest", "-q", rel[:-3].replace("/", ".")]
            try:
                code, out = run_cmd(args, timeout)
            except subprocess.TimeoutExpired:
                return "FAIL", f"timed out after {timeout}s"
            if code:
                fails = [l for l in out.splitlines() if l.startswith(("FAIL", "ERROR", "Traceback"))]
                return "FAIL", ("; ".join(fails[:5]) or tail(out))[:600]
            return tail(out, 1)
        r.check("REGRESSION", name, one)

    def dashboard_demo():
        port = "8097"
        env = dict(os.environ, **OFFLINE_ENV, DASH_DEMO="1", DASH_PASSWORD="t", DASH_PORT=port)
        p = subprocess.Popen([PY, "dashboard/server.py"], cwd=HERE, env=env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        try:
            data = None
            for _ in range(30):
                time.sleep(0.5)
                try:
                    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/data")
                    req.add_header("Authorization", "Basic " + __import__("base64").b64encode(b"admin:t").decode())
                    data = json.loads(urllib.request.urlopen(req, timeout=5).read())
                    break
                except Exception:
                    continue
            if not data:
                return "FAIL", "server did not answer /api/data"
            need = ["strategies", "backtests", "calendar", "playbook"]
            miss = [k for k in need if k not in data]
            if miss:
                return "FAIL", "missing in /api/data: " + ", ".join(miss)
            lib = len((data["backtests"].get("library") or {}).get("list") or [])
            return f"{len(data['strategies'])} strategy cards, {lib} backtests to compare, {len(data['calendar'])} calendar days"
        finally:
            p.terminate()
    r.check("REGRESSION", "Dashboard (demo data): page data incl. comparison + calendar", dashboard_demo)


# ------------------------------------------------------------------ UAT (live, read-only)
def uat(r):
    load_env()
    sys.path.insert(0, HERE)
    state = {}

    def session():
        import ao_session
        state["smart"] = ao_session.connect("run_all_tests UAT", log=lambda m: None, wait=False)
        return "logged in / reused today's shared session"
    r.check("UAT", "AngelOne login (shared session)", session)

    def prices():
        s = state.get("smart")
        if not s:
            return "SKIP", "no session"
        res = s.getMarketData("LTP", {"NSE": ["26000", "26017"]}) or {}
        got = {str(q.get("symbolToken")): q.get("ltp") for q in (res.get("data") or {}).get("fetched") or []}
        if not got.get("26000"):
            return "FAIL", f"no NIFTY price: {str(res)[:200]}"
        state["spot"] = float(got["26000"])
        return f"NIFTY {got.get('26000')}, India VIX {got.get('26017')}"
    r.check("UAT", "Market data: NIFTY and India VIX", prices)

    def funds():
        s = state.get("smart")
        if not s:
            return "SKIP", "no session"
        d = (s.rmsLimit() or {}).get("data") or {}
        return f"net ₹{float(d.get('net') or 0):,.0f}, cash ₹{float(d.get('availablecash') or 0):,.0f}"
    r.check("UAT", "Funds (rmsLimit)", funds)

    def margin():
        s = state.get("smart")
        if not s or not state.get("spot"):
            return "SKIP", "no session or spot"
        import angelone_broker as ab
        master = ab.load_index_master(now_ist().date(), os.path.join(HERE, "state"), log=lambda m: None)
        atm = round(state["spot"] / 50) * 50
        opts = [c for c in master.get("options") or [] if c.get("name") == "NIFTY" and float(c.get("strike") or 0) == atm]
        if not opts:
            return "WARN", "no NIFTY ATM contract in the scrip master; margin API not called"
        exp = min(c["expiry"] for c in opts)
        legs = [c for c in opts if c["expiry"] == exp][:2]
        lot = int(legs[0].get("lot") or 65)
        res = s.getMarginApi({"positions": [{"exchange": "NFO", "qty": lot, "price": 0, "productType": "INTRADAY",
                                             "token": str(c.get("token")), "tradeType": "SELL", "orderType": "MARKET"} for c in legs]})
        need = float(((res or {}).get("data") or {}).get("totalMarginRequired") or 0)
        return ("PASS", f"1-lot NIFTY {atm} straddle needs ₹{need:,.0f}") if need > 0 else ("FAIL", str(res)[:200])
    r.check("UAT", "Margin calculator (used in order messages)", margin)

    def sheet():
        sid = os.environ.get("GSHEET_ID_V2")
        if not sid:
            return "SKIP", "GSHEET_ID_V2 not set"
        import gsheet_client      # retries Google's "429 quota exceeded" (shared service account)
        sa = os.environ.get("SERVICE_ACCOUNT_FILE", os.path.join(HERE, "service_account.json"))
        try:
            tabs = [w.title for w in gsheet_client.service_account(sa).open_by_key(sid).worksheets()]
        except Exception as e:
            if gsheet_client.is_quota_error(e):
                return "WARN", "Google said 'too many reads this minute' (429): the service account is busy; rerun later"
            raise
        want = ["Market Calendar"]
        miss = [t for t in want if t not in tabs]
        return ("WARN", f"{len(tabs)} tabs; missing {miss} (runs at 09:00)") if miss else f"{len(tabs)} tabs readable"
    r.check("UAT", "Google Sheet (V2)", sheet)

    def dashboard():
        import ssl
        err = None
        for url in ("https://127.0.0.1:8080/healthz", "http://127.0.0.1:8080/healthz"):
            try:   # HTTPS uses the dashboard's own self-signed certificate: only "is it up" is checked here
                urllib.request.urlopen(url, timeout=5, context=ssl._create_unverified_context()).read()
                return f"running on port 8080 ({url.split(':')[0]})"
            except Exception as e:
                err = e
        return "WARN", f"not answering on 8080: {err}"
    r.check("UAT", "Dashboard service", dashboard)

    for name, args, timeout in [
        ("Daily summary (print only)", [PY, "daily_summary.py", "--print"], 120),
        ("Hourly P&L (print only)", [PY, "hourly_pnl.py", "--print"], 120),
        ("Market calendar to sheet (print only)", [PY, "market_calendar_sync.py", "--print"], 60),
        ("Sunshine & Sunset plan for today", [PY, "sunshine_sunset/sns_paper.py", "plan"], 120),
        ("ETF ki Dukan setup check (read-only)", [PY, "etf_dukan/check_setup.py", "--quick", "--no-telegram"], 600),
    ]:
        def one(args=args, timeout=timeout):
            if not os.path.exists(os.path.join(HERE, args[1])):
                return "SKIP", f"{args[1]} not here"
            try:
                code, out = run_cmd(args, timeout, offline=False)
            except subprocess.TimeoutExpired:
                return "FAIL", f"timed out after {timeout}s"
            return ("FAIL", tail(out)) if code else tail(out, 2)
        r.check("UAT", name, one)


# ------------------------------------------------------------------ main
def report(r, started):
    n = {s: sum(1 for x in r.rows if x[2] == s) for s in ("PASS", "FAIL", "WARN", "SKIP")}
    head = (f"🧪 TEST RUN {started:%a %d-%b %H:%M} IST · {n['PASS']} passed, {n['FAIL']} failed, "
            f"{n['WARN']} warnings, {n['SKIP']} skipped")
    lines = [head]
    for lvl, name, st, detail, _ in r.rows:
        if st in ("FAIL", "WARN"):
            lines.append(f"{'❌' if st == 'FAIL' else '⚠️'} {name}: {detail[:200]}")
    if not n["FAIL"]:
        lines.append("✅ Everything that ran passed.")
    return "\n".join(lines), n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sanity", action="store_true", help="sanity checks only")
    ap.add_argument("--uat", action="store_true", help="also the live read-only checks (VM, after hours)")
    ap.add_argument("--force", action="store_true", help="allow --uat during market hours")
    ap.add_argument("--telegram", action="store_true", help="send the summary to Telegram")
    ap.add_argument("--only", help="run only checks whose name contains this text")
    ap.add_argument("--list", action="store_true", help="list the checks and exit")
    a = ap.parse_args()
    if a.list:
        print("SANITY: compile, shell scripts, JSON, holiday/event files, Bot settings script, VM crontab")
        print("REGRESSION:\n  " + "\n  ".join(f"{n}  ({p})" for n, p, _ in SUITES) + "\n  Dashboard (demo data)")
        print("UAT (--uat): AngelOne session, NIFTY/VIX, funds, margin API, Google Sheet, dashboard, report scripts, ETF check")
        return 0
    started = now_ist()
    t = started.time()
    if a.uat and not a.force and started.weekday() < 5 and dt.time(9, 0) <= t <= dt.time(15, 45):
        print("The bots are trading (09:00-15:45 IST): run --uat after 15:45, or add --force.")
        return 2
    r = Run(a.only)
    sanity(r)
    if not a.sanity:
        regression(r)
    if a.uat:
        uat(r)
    text, n = report(r, started)
    print("\n" + text)
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    path = os.path.join(HERE, "logs", f"test_report_{started:%Y%m%d_%H%M}.txt")
    with open(path, "w", encoding="utf-8") as f:
        for lvl, name, st, detail, secs in r.rows:
            f.write(f"{st}\t{lvl}\t{name}\t{secs:.1f}s\t{detail}\n")
        f.write("\n" + text + "\n")
    print(f"Report: {path}")
    if a.telegram:
        load_env()
        try:
            sys.path.insert(0, HERE)
            import notify
            notify.send("", text, loud=bool(n["FAIL"]))
        except Exception as e:
            print(f"Telegram error: {e}")
    return 1 if n["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
