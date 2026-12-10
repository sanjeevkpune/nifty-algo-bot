"""Live desk for the Strategy Desk dashboard: today's P&L line, the live-bots table and the bot switches.

Three parts, all used by server.py:

1. A sampler thread (market days, 09:15-15:45 IST) that every DASH_SAMPLE_SECS (60) records one point:
     * "account": the AngelOne account's P&L for today, as AngelOne's own positions page shows it
       (one getPosition call; the real money, every product, including anything placed by hand)
     * "live" / "paper": the sum of the bots' own "today so far" (booked + open legs at the last price)
     * "bots": each bot's "today so far"
   Points go to state/dash_pnl_<yyyymmdd>.json, so a dashboard restart keeps the day's line.
   AngelOne is read ONLY through the session the 8:10 login already saved (ao_session.read_session);
   the dashboard never logs in or out, so it can never knock a trading bot off its session.

2. The bot settings: what each bot runs with today (/etc/trade-config/*.env), what is saved for the
   next start (the VM metadata key "bot-settings", read from the metadata server), and the last few
   runs of the GitHub "Bot settings" workflow.

3. Changing a setting: the page sends the same inputs the GitHub workflow takes. The server checks
   them with the workflow's own script (.github/scripts/bot_settings.py) and, when the PIN (and LIVE
   where real orders start or grow) is right, starts that workflow through the GitHub API. So the
   rules, the timing (saved now, applied after market hours) and the Telegram report stay exactly
   the workflow's. The VM never gets rights to change its own metadata.

Settings (/etc/trade-config/dashboard.env):
  DASH_SETTINGS_PIN   PIN for the switches (setup_dashboard.sh makes one). Empty = switches off.
  DASH_GH_TOKEN       GitHub fine-grained token, this repo only, "Actions: Read and write". Empty = switches off.
  DASH_GH_REPO        default sanjeevkpune/nifty-algo-bot
  DASH_SAMPLE_SECS    default 60
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
STATE_DIR = os.path.join(REPO, "state")
SETTINGS_SCRIPT = os.path.join(REPO, ".github", "scripts", "bot_settings.py")
WORKFLOW = "bot-settings.yml"
META_URL = "http://metadata.google.internal/computeMetadata/v1/instance/attributes/"

# Dashboard id -> (name in the workflow's dropdown, mode key, size key, unit). Same keys as bot_settings.py.
BOTS = [
    ("adaptive", "Adaptive Strangle (AngelOne)", "PAPER_MODE", "NUM_LOTS", "lots"),
    ("v3", "Lemonn v3 Dual-Session (AngelOne)", "AO_V3_PAPER_MODE", "AO_V3_NUM_LOTS", "lots"),
    ("v4", "Lemonn v4 Sideways Straddle (AngelOne)", "AO_V4_PAPER_MODE", "AO_V4_NUM_LOTS", "lots"),
    ("sns", "Sunshine & Sunset (AngelOne)", "SNS_PAPER_MODE", "SNS_LOTS", "lots"),
    ("mha", "MACD Heikin-Ashi credit spread (AngelOne)", "MHA_PAPER_MODE", "MHA_LOTS", "lots"),
    ("sb", "SAHI BTST option buying (AngelOne)", "SB_PAPER_MODE", "SB_LOTS", "lots"),
    ("s45", "45-21 DTE NIFTY Strangle (AngelOne)", "S45_PAPER_MODE", "S45_LOTS", "lots"),
    ("orb", "ORB Retest credit spread (AngelOne)", "ORB_PAPER_MODE", "ORB_LOTS", "lots"),
    ("etf", "ETF ki Dukan (AngelOne)", "EKD_PAPER_MODE", "EKD_BUY_AMOUNT", "rupees"),
]
BOT_BY_ID = {b[0]: b for b in BOTS}
SB_CHOICES = {7: "All three", 1: "NIFTY only", 2: "BANKNIFTY only", 4: "SENSEX only", 3: "NIFTY + BANKNIFTY",
              5: "NIFTY + SENSEX", 6: "BANKNIFTY + SENSEX", 0: "None (no new buys)"}


def now_ist():
    return dt.datetime.now(IST)


def _read_env(path):
    out = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- 1. today's P&L line
def account_pnl():
    """(P&L today of the whole AngelOne account, number of open positions) from getPosition, through the saved
    shared session only. (None, None) if there is no saved session or the call fails."""
    try:
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        import ao_session
        sess = ao_session.read_session()
        if not sess:
            return None, None
        smart = ao_session._attach(sess, 10)
        try:     # the bots' shared, cached position book (hand_close.py): one getPosition a minute for the whole VM
            import hand_close
            rows, _ = hand_close.book(lambda name: getattr(smart, name)(), "position", max_age=50)
            if rows is None:
                return None, None
        except ImportError:
            res = smart.position() or {}
            rows = res.get("data") or []
        total, open_n = 0.0, 0
        for p in rows:
            pnl = p.get("pnl")
            if pnl in (None, ""):
                pnl = float(p.get("realised") or 0) + float(p.get("unrealised") or 0)
            total += float(pnl or 0)
            if int(float(p.get("netqty") or 0)) != 0:
                open_n += 1
        return round(total, 2), open_n
    except Exception as e:
        print(f"account P&L not read: {e}", flush=True)
        return None, None


def day_file(day):
    return os.path.join(STATE_DIR, f"dash_pnl_{day:%Y%m%d}.json")


def read_day(day):
    try:
        with open(day_file(day)) as f:
            return json.load(f).get("points", [])
    except Exception:
        return []


def _write_day(day, points):
    os.makedirs(STATE_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".dash_pnl_")
    with os.fdopen(fd, "w") as f:
        json.dump({"date": day.isoformat(), "points": points}, f, separators=(",", ":"))
    os.replace(tmp, day_file(day))


def in_session(t, holidays=()):
    return t.weekday() < 5 and t.date().isoformat() not in holidays and \
        dt.time(9, 15) <= t.time() <= dt.time(15, 45)


def make_point(t, books, account, account_open):
    """One point of the day's line. books = server.intraday_books() output."""
    live = [b for b in books.values() if b["mode"] == "Live"]
    paper = [b for b in books.values() if b["mode"] != "Live"]
    return {"t": t.strftime("%H:%M"), "account": account, "account_open": account_open,
            "live": round(sum(b["today"] for b in live), 2) if live else 0.0,
            "paper": round(sum(b["today"] for b in paper), 2) if paper else 0.0,
            "bots": {k: b["today"] for k, b in books.items()}}


class Sampler(threading.Thread):
    def __init__(self, intraday_books, holidays=(), every=60):
        super().__init__(daemon=True, name="pnl-sampler")
        self.intraday_books, self.holidays, self.every = intraday_books, set(holidays), every

    def sample_once(self, t=None):
        t = t or now_ist()
        books = self.intraday_books(t.date(), fresh=True)
        acc, acc_open = account_pnl()
        pts = read_day(t.date())
        p = make_point(t, books, acc, acc_open)
        if pts and pts[-1]["t"] == p["t"]:
            pts[-1] = p
        else:
            pts.append(p)
        _write_day(t.date(), pts)
        return p

    def run(self):
        while True:
            t = now_ist()
            if in_session(t, self.holidays):
                try:
                    self.sample_once(t)
                except Exception as e:
                    print(f"P&L sample failed: {e}", flush=True)
            time.sleep(self.every - (time.time() % self.every) + 1)


# ---------------------------------------------------------------- 2. settings: now and saved
def metadata(key):
    """A VM metadata value (no credentials needed from inside the VM), "" if unset, None if not on GCP."""
    try:
        req = urllib.request.Request(META_URL + key, headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.read().decode()
    except urllib.error.HTTPError as e:
        return "" if e.code == 404 else None
    except Exception:
        return None


def _bs():
    """The workflow's own script, imported (parse/effective/DEFAULTS)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("bot_settings", SETTINGS_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _view(eff):
    out = {}
    for bid, _, mkey, skey, unit in BOTS:
        out[bid] = {"live": eff.get(mkey) == "0", "size": int(eff.get(skey) or 0), "unit": unit}
    out["sb"]["indices"] = int(eff.get("SB_INDEX_SET") or 0)
    return out


def current_settings(demo=False):
    """{"running": per bot (today's config files), "saved": per bot (next start), "saved_known": bool}"""
    bs = _bs()
    if demo:
        text = ("PAPER_MODE=0\nNUM_LOTS=3\nAO_V3_PAPER_MODE=0\nAO_V3_NUM_LOTS=3\nAO_V4_PAPER_MODE=0\nAO_V4_NUM_LOTS=3\n"
                "SNS_PAPER_MODE=0\nSNS_LOTS=3\nMHA_PAPER_MODE=0\nMHA_LOTS=3\nSB_PAPER_MODE=0\nSB_LOTS=1\n"
                "S45_PAPER_MODE=0\nS45_LOTS=1\nORB_PAPER_MODE=1\nORB_LOTS=3\n")
        eff = bs.effective(bs.parse(text), "")
        return {"running": _view(eff), "saved": _view(eff), "saved_known": True, "_saved_text": text, "_ekd": ""}
    run = dict(bs.DEFAULTS)
    run.update({k: v for k, v in _read_env("/etc/trade-config/config.env").items() if k in bs.DEFAULTS})
    run.update({k: v for k, v in _read_env("/etc/trade-config/etf_dukan.env").items() if k in bs.DEFAULTS})
    saved_text, ekd = metadata("bot-settings"), metadata("ekd-paper-mode")
    saved = bs.effective(bs.parse(saved_text or ""), ekd or "") if saved_text is not None else None
    return {"running": _view(run), "saved": _view(saved) if saved else None, "saved_known": saved is not None,
            "_saved_text": saved_text or "", "_ekd": ekd or ""}


# ---------------------------------------------------------------- 3. changing a setting
def to_inputs(req):
    """Page request -> the workflow's inputs. req: {bot, mode ("live"/"paper"/""), size, indices, confirm}"""
    bot = BOT_BY_ID.get(req.get("bot"))
    if not bot:
        raise ValueError("Unknown bot.")
    mode = req.get("mode") or "keep as is"
    if mode not in ("keep as is", "live", "paper"):
        raise ValueError("Unknown mode.")
    size = str(req.get("size") or "").strip()
    if size and not size.isdigit():
        raise ValueError("Size must be a whole number.")
    ind = req.get("indices")
    if ind not in (None, ""):
        if bot[0] != "sb" or int(ind) not in SB_CHOICES:
            raise ValueError("Index choice is only for SAHI BTST.")
    return {"strategy": bot[1], "mode": mode,
            "lots": size if bot[4] == "lots" else "",
            "etf_buy_amount": size if bot[4] == "rupees" else "",
            "sahi_indices": SB_CHOICES[int(ind)] if ind not in (None, "") else "keep as is",
            "confirm": "LIVE" if str(req.get("confirm") or "").strip() == "LIVE" else ""}


def check(inputs, saved_text, ekd):
    """Run the workflow's script on the saved settings. -> {"ok", "needs_live", "summary", "changed", "error"}"""
    env = dict(os.environ, CURRENT=saved_text, EKD_META=ekd, STRATEGY=inputs["strategy"], MODE=inputs["mode"],
               LOTS=inputs["lots"], ETF_AMOUNT=inputs["etf_buy_amount"], SB_INDICES=inputs["sahi_indices"],
               CONFIRM=inputs["confirm"])
    env.pop("GITHUB_OUTPUT", None)
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run([sys.executable, SETTINGS_SCRIPT, "--out", os.path.join(d, "o"),
                            "--summary", os.path.join(d, "s")], env=env, capture_output=True, text=True, timeout=20)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        err = next((l.split("::error::", 1)[1] for l in out.splitlines() if "::error::" in l), out.strip()[-300:])
        return {"ok": False, "needs_live": "Type LIVE" in err, "error": err, "summary": "", "changed": False}
    return {"ok": True, "needs_live": False, "summary": out.strip(), "changed": "CHANGED" in out, "error": ""}


class PinGuard:
    """PIN check with a lock-out: MAX_TRIES wrong PINs in a row lock the switches for LOCK_SECS."""
    MAX_TRIES, LOCK_SECS = 5, 1800

    def __init__(self, pin):
        self.pin, self.bad, self.until = pin or "", 0, 0.0
        self.lock = threading.Lock()

    def check(self, given):
        import hmac
        with self.lock:
            if not self.pin:
                return False, "Switches are off: no DASH_SETTINGS_PIN on the VM."
            if time.time() < self.until:
                return False, f"Too many wrong PINs. Locked until {dt.datetime.fromtimestamp(self.until, IST):%H:%M} IST."
            if hmac.compare_digest(str(given or ""), self.pin):
                self.bad = 0
                return True, ""
            self.bad += 1
            if self.bad >= self.MAX_TRIES:
                self.until, self.bad = time.time() + self.LOCK_SECS, 0
                return False, "locked"
            return False, f"Wrong PIN ({self.MAX_TRIES - self.bad} tries left)."


def _gh(token, method, path, body=None):
    req = urllib.request.Request("https://api.github.com" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "strategy-desk"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def dispatch(token, repo, inputs):
    code, body = _gh(token, "POST", f"/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches",
                     {"ref": "main", "inputs": inputs})
    if code != 204:
        raise RuntimeError(f"GitHub said {code}: {(body or {}).get('message', '')}".strip())


def recent_runs(token, repo, n=5):
    if not token:
        return []
    code, body = _gh(token, "GET", f"/repos/{repo}/actions/workflows/{WORKFLOW}/runs?per_page={n}")
    if code != 200:
        return []
    return [{"at": r.get("created_at"), "status": r.get("status"), "result": r.get("conclusion"),
             "url": r.get("html_url")} for r in body.get("workflow_runs", [])]
