"""Live desk for the Strategy Desk dashboard: today's P&L line, the live-bots table and the bot switches.

Three parts, all used by server.py:

1. A sampler thread (market days, 09:15-15:45 IST) that every DASH_SAMPLE_SECS (60) records one point:
     * "account": the AngelOne account's P&L for today, as AngelOne's own positions page shows it
       (one getPosition call; the real money, every product, including anything placed by hand)
     * "live" / "paper": the sum of the bots' own "today so far" (booked + open legs at the last price)
     * "bots": each bot's "today so far"
   Points go to state/dash_pnl_<yyyymmdd>.json, so a dashboard restart keeps the day's line.
   Every day is kept (10 Dec 2026, user asked): after the day ends the file is gzipped to
   dash_pnl_<yyyymmdd>.json.gz (about 85 KB -> 10-25 KB a day, so a few MB a year), and history() turns any
   date range into 1m / 5m / 15m / 1h / 1D bars for the "P&L history" chart.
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
import glob
import gzip
import json
import os
import re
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
    ("ce3", "CE buy 3-min version E (AngelOne)", "OB_CE3_PAPER_MODE", "OB_CE3_LOTS", "lots"),
    ("pe3", "PE buy 3-min V3 (AngelOne)", "OB_PE3_PAPER_MODE", "OB_PE3_LOTS", "lots"),
    ("ce5", "CE buy 5-min best (AngelOne)", "OB_CE5_PAPER_MODE", "OB_CE5_LOTS", "lots"),
    ("b62", "62.5 BTST option buying (AngelOne)", "B62_PAPER_MODE", "B62_LOTS", "lots"),
    ("etf", "ETF ki Dukan (AngelOne)", "EKD_PAPER_MODE", "EKD_BUY_AMOUNT", "rupees"),
]
BOT_BY_ID = {b[0]: b for b in BOTS}
# The strategy mix switch (mix12/mix12.py): which dashboard ids are in the mix, and the workflow's 'mix' choices.
MIX_IDS = ("s45", "orb", "mha", "sb", "ce3", "pe3", "ce5", "b62")
MIX_ON = "Strategy mix ON (set all bots as the mix says)"
MIX_OFF = "Strategy mix OFF (no new trades)"
# ₹40L Plan B lots: preset -> the workflow's 'plan' choice.
PLAN40_CHOICES = {"start": "₹40L Plan B: Start lots (mix as chosen)", "full": "₹40L Plan B: Full lots (about ₹1L a month)"}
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
    """The day's points, from the plain file (today) or the gzipped one (finished days). [] if none."""
    path = day_file(day)
    try:
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f).get("points", [])
        with gzip.open(path + ".gz", "rt") as f:
            return json.load(f).get("points", [])
    except Exception:
        return []


def compact_old(today):
    """Gzip every finished day's file (any day before today). Safe to run any time: a day already gzipped,
    or one that fails, is left as it is. Returns how many files it packed."""
    n = 0
    try:
        names = os.listdir(STATE_DIR)
    except OSError:
        return 0
    for name in names:
        if not (name.startswith("dash_pnl_") and name.endswith(".json")) or len(name) != len("dash_pnl_20261210.json"):
            continue
        if name[9:17] >= f"{today:%Y%m%d}":
            continue
        src = os.path.join(STATE_DIR, name)
        try:
            fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".dash_pnl_gz_")
            with open(src, "rb") as fin, os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
                gz.write(fin.read())
            os.replace(tmp, src + ".gz")
            os.remove(src)
            n += 1
        except Exception as e:
            print(f"could not gzip {name}: {e}", flush=True)
    return n


def saved_days():
    """Every date that has a saved P&L file, oldest first."""
    out = set()
    try:
        for name in os.listdir(STATE_DIR):
            if name.startswith("dash_pnl_") and (name.endswith(".json") or name.endswith(".json.gz")):
                try:
                    out.add(dt.date(int(name[9:13]), int(name[13:15]), int(name[15:17])))
                except ValueError:
                    pass
    except OSError:
        pass
    return sorted(out)


# ---------------------------------------------------------------- P&L history (bars for the chart)
TIMEFRAMES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1D": 0}
SERIES = ("account", "live")
MAX_BARS = 20000            # 1m over ~50 trading days; the page asks for a shorter range or a bigger timeframe after that
_CACHE = {}                 # finished days never change: (date, tf minutes) -> bars, only for 15m/1h/1D (small)


def _day_bars(day, today, tf_min):
    """Bars of one day. Finished days at 15m and above are kept in memory (1-27 bars a day, so even a year of
    them is a few MB); 1m/5m are rebuilt from the file each time (a gzipped day reads in a few ms)."""
    if day >= today or tf_min in (1, 5):
        return bars_for_day(day, read_day(day), tf_min)
    key = (day, tf_min)
    if key not in _CACHE:
        if len(_CACHE) > 1500:
            _CACHE.clear()
        _CACHE[key] = bars_for_day(day, read_day(day), tf_min)
    return _CACHE[key]


def _ohlc(vals, prev=None):
    """[open, high, low, close]. Like a price chart, a bar opens where the last one closed (prev), so a
    1-minute bar is a real candle and not a dash."""
    vals = [v for v in vals if isinstance(v, (int, float))]
    if not vals:
        return None
    o = prev if isinstance(prev, (int, float)) else vals[0]
    return [o, max(o, *vals), min(o, *vals), vals[-1]]


def bars_for_day(day, points, tf_min):
    """One day's points -> bars. tf_min 0 = the whole day as one bar. Buckets start at 9:15 like NSE charts
    (9:15, 9:20, ... for 5m; 9:15, 10:15, ... for 1h). Each series = [open, high, low, close]; the first bar of
    the day opens at its first reading, later bars at the previous bar's close."""
    groups = {}
    for p in points:
        try:
            h, m = map(int, p["t"].split(":"))
        except Exception:
            continue
        mins = h * 60 + m - 555
        key = 0 if tf_min == 0 else max(0, mins) // tf_min * tf_min
        groups.setdefault(key, []).append(p)
    out, prev = [], {}
    for key in sorted(groups):
        g = groups[key]
        bar = {"d": day.isoformat(), "t": "09:15" if tf_min == 0 else f"{(555 + key) // 60:02d}:{(555 + key) % 60:02d}"}
        for s in SERIES:
            bar[s] = _ohlc([p.get(s) for p in g], prev.get(s))
            if bar[s]:
                prev[s] = bar[s][3]
        last = g[-1]
        bar["bots"] = last.get("bots") or {}
        bar["last_t"] = last.get("t")
        out.append(bar)
    return out


def history(start, end, tf, today=None):
    """Bars from start to end (dates, inclusive) at timeframe tf ("1m", "5m", "15m", "1h", "1D").
    -> {"tf", "from", "to", "bars": [...], "days": n, "first_day", "truncated": bool, "bytes_on_disk"}"""
    if tf not in TIMEFRAMES:
        raise ValueError("Timeframe must be one of " + ", ".join(TIMEFRAMES))
    today = today or now_ist().date()
    all_days = saved_days()
    days = [d for d in all_days if start <= d <= end]
    bars, truncated = [], False
    for d in reversed(days):              # newest first, so a cut keeps the most recent bars
        b = _day_bars(d, today, TIMEFRAMES[tf])
        if len(bars) + len(b) > MAX_BARS:
            truncated = True
            break
        bars[:0] = b
    size = 0
    for d in all_days:
        for suffix in ("", ".gz"):
            try:
                size += os.path.getsize(day_file(d) + suffix)
            except OSError:
                pass
    return {"tf": tf, "from": start.isoformat(), "to": end.isoformat(), "bars": bars,
            "days": len({b["d"] for b in bars}), "first_day": all_days[0].isoformat() if all_days else None,
            "saved_days": len(all_days), "truncated": truncated, "bytes_on_disk": size}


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


# ---------------------------------------------------------------- bot health
# Read-only: is each bot's process up, and when did it last write its log or state file? id -> (script, log,
# state files ({d} = yyyymmdd, {iso} = yyyy-mm-dd), first cron start (setup_vm_extras.sh), weekdays it runs).
_WEEK = (0, 1, 2, 3, 4)
HEALTH = {
    "adaptive": ("adaptive_strangle_v2.py", "algo_trade_v2.log", "run_lock_{iso}_*.json", "09:35", _WEEK),
    "v3": ("lemonn_dual_session_v3_angelone.py", "lemonn_ao_v3.log", "state/lemonn_ao_v3_{d}.json", "09:12", _WEEK),
    "v4": ("lemonn_nifty_sideways_v4_angelone.py", "lemonn_ao_v4.log", "state/lemonn_ao_v4_{d}.json", "09:08", _WEEK),
    "sns": ("sns_paper.py", "sunshine_sunset/logs/paper.log", "sunshine_sunset/state/sns_{d}.json", "09:00", (0, 1, 2, 3)),
    "mha": ("macd_ha_bot.py", "macd_ha/logs/bot.log", "macd_ha/state/macd_ha_state*.json", "09:15", _WEEK),
    "sb": ("sahi_btst_bot.py", "sahi_btst/logs/bot.log", "sahi_btst/state/sahi_btst_state*.json", "09:07", _WEEK),
    "s45": ("strangle_45_21_bot.py", "strangle_45_21/logs/bot.log", "strangle_45_21/state/s45_state*.json", "09:00", _WEEK),
    "orb": ("orb_retest_bot.py", "orb_retest/logs/bot.log", "orb_retest/state/orb_state*.json", "09:10", _WEEK),
    **{i: ("option_buy_bot.py", "option_buy/logs/bot.log", f"option_buy/state/ob_{i}_state*.json", "09:11", _WEEK)
       for i in ("ce3", "pe3", "ce5")},
    "b62": ("btst625_bot.py", "btst625/logs/bot.log", "btst625/state/btst625_state*.json", "09:09", _WEEK),
    "etf": ("etf_dukan_bot.py", "etf_dukan/logs/cron.log", "etf_dukan/state/*_state.json", "14:45", _WEEK),
}
GRACE_MIN = 15                      # the watchdog crons run every 5 or 10 minutes
SESSION = (dt.time(9, 15), dt.time(15, 30))


def judge(now, start, days, holidays, running, last, open_legs, crashed):
    """One bot's health -> (state, text). state: ok, bad, wait (not started yet) or off (no run today).
    last = when its log or state was last written (datetime or None). Only says "bad" when it is clear."""
    if now.weekday() not in days or now.date().isoformat() in holidays:
        return "off", "no run today"
    h, m = map(int, start.split(":"))
    first = now.replace(hour=h, minute=m, second=0, microsecond=0)
    heard = last if last and last.date() == now.date() and last >= first - dt.timedelta(minutes=5) else None
    if not running and not heard:
        if now < first + dt.timedelta(minutes=GRACE_MIN):
            return "wait", f"starts {start}"
        return "bad", f"nothing heard since its {start} start"
    seen = "running" if running else f"last wrote {last:%H:%M}"
    if not running:
        if crashed:
            return "bad", f"stopped with an error at {last:%H:%M}"
        quiet = (now - heard).total_seconds() > GRACE_MIN * 60
        if quiet and open_legs and SESSION[0] <= now.time() <= SESSION[1]:
            return "bad", f"open legs, but not running since {last:%H:%M}"
    return "ok", seen


def running_scripts(proc="/proc"):
    """File names of the .py scripts that are running now."""
    out = set()
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        try:
            with open(os.path.join(proc, pid, "cmdline"), "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if args and os.path.basename(args[0]).startswith(b"python"):
            out.update(os.path.basename(a).decode(errors="ignore") for a in args[1:] if a.endswith(b".py"))
    return out


def ends_in_error(path):
    """True when the log's last line is a Python exception (a run that crashed)."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 2000))
            lines = f.read().decode(errors="ignore").strip().splitlines()
    except OSError:
        return False
    return bool(lines) and re.match(r"[\w.]+(Error|Exception)(:|$)", lines[-1]) is not None


def bot_health(open_legs, holidays=(), now=None, repo=REPO):
    """{id: {"state", "text"}} for every bot. open_legs = {id: number of open legs}."""
    now = now or now_ist()
    up = running_scripts()
    out = {}
    for bid, (script, log, state, start, days) in HEALTH.items():
        log = os.path.join(repo, log)
        pattern = state.format(d=f"{now:%Y%m%d}", iso=now.date().isoformat())
        times = []
        for path in [log, *glob.glob(os.path.join(repo, pattern))]:
            try:
                times.append(os.path.getmtime(path))
            except OSError:
                pass
        last = dt.datetime.fromtimestamp(max(times), IST) if times else None
        st, text = judge(now, start, days, holidays, script in up, last, open_legs.get(bid), ends_in_error(log))
        out[bid] = {"state": st, "text": text}
    return out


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
        packed_for = None
        while True:
            t = now_ist()
            if packed_for != t.date():      # once a day (and at start): gzip the finished days
                try:
                    compact_old(t.date())
                except Exception as e:
                    print(f"P&L files not packed: {e}", flush=True)
                packed_for = t.date()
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
    try:
        paused = int(str(eff.get("MIX12_PAUSED", "0") or "0"))
    except ValueError:
        paused = 0
    out["mix"] = {"on": str(eff.get("MIX12_ON", "1")).strip() != "0", "paused": paused}
    return out


def plan_fields(text, ekd_capital="", ekd_start=""):
    """The ₹40L Plan B settings saved for the next start, for the page's form. The ETF capital / start date fall back
    to the values the Deploy workflow put in the metadata."""
    bs = _bs()
    stored, base = bs.parse_plan(text), {}
    for key, v in (("EKD_CAPITAL", ekd_capital), ("EKD_START_DATE", ekd_start)):
        try:
            base[key] = bs.plan_value(key, v)
        except ValueError:
            pass
    return [{"key": k, "label": label, "kind": kind, "min": lo, "max": hi, "want": want, "saved": k in stored,
             "value": stored.get(k, base.get(k, default))}
            for k, (label, kind, lo, hi, default, want) in bs.PLAN_KEYS.items()]


def current_settings(demo=False):
    """{"running": per bot (today's config files), "saved": per bot (next start), "saved_known": bool}"""
    bs = _bs()
    if demo:
        text = ("PAPER_MODE=0\nNUM_LOTS=3\nAO_V3_PAPER_MODE=0\nAO_V3_NUM_LOTS=3\nAO_V4_PAPER_MODE=0\nAO_V4_NUM_LOTS=3\n"
                "SNS_PAPER_MODE=0\nSNS_LOTS=3\nMHA_PAPER_MODE=0\nMHA_LOTS=3\nSB_PAPER_MODE=0\nSB_LOTS=1\n"
                "S45_PAPER_MODE=0\nS45_LOTS=1\nORB_PAPER_MODE=1\nORB_LOTS=3\nMIX12_ON=1\n")
        eff = bs.effective(bs.parse(text), "")
        return {"running": _view(eff), "saved": _view(eff), "saved_known": True, "_saved_text": text, "_ekd": "",
                "plan": plan_fields(text)}
    run = dict(bs.DEFAULTS)
    run.update({k: v for k, v in _read_env("/etc/trade-config/config.env").items() if k in bs.DEFAULTS})
    run.update({k: v for k, v in _read_env("/etc/trade-config/etf_dukan.env").items() if k in bs.DEFAULTS})
    saved_text, ekd = metadata("bot-settings"), metadata("ekd-paper-mode")
    saved = bs.effective(bs.parse(saved_text or ""), ekd or "") if saved_text is not None else None
    return {"running": _view(run), "saved": _view(saved) if saved else None, "saved_known": saved is not None,
            "_saved_text": saved_text or "", "_ekd": ekd or "",
            "plan": plan_fields(saved_text, metadata("ekd-capital") or "", metadata("ekd-start-date") or "")
            if saved_text is not None else None}


# ---------------------------------------------------------------- 3. changing a setting
def to_inputs(req):
    """Page request -> the workflow's inputs. req: {bot, mode ("live"/"paper"/""), size, indices, confirm}
    or {bot: "plan40", preset: "start"/"full"} (₹40L Plan B lots), {bot: "plan_settings", values: {KEY: value}} ("" = default)
    or, for the strategy mix switch, {bot: "mix", on: true/false, plan: {s45: 3, ..., sbix: 1} (ON only), confirm}."""
    confirm = "LIVE" if str(req.get("confirm") or "").strip() == "LIVE" else ""
    if req.get("bot") == "mix":
        if not isinstance(req.get("on"), bool):
            raise ValueError("Say ON or OFF for the strategy mix.")
        plan = req.get("plan")
        text = ""
        if plan not in (None, "", {}):
            if not req["on"]:
                raise ValueError("Lots go with switching the mix ON.")
            if not isinstance(plan, dict):
                raise ValueError("Bad mix plan.")
            parts = []
            for k in list(MIX_IDS) + ["sbix"]:
                if k in plan:
                    v = str(plan[k]).strip()
                    if not v.isdigit():
                        raise ValueError("Lots must be whole numbers.")
                    parts.append(f"{k}={int(v)}")
            unknown = set(plan) - set(MIX_IDS) - {"sbix"}
            if unknown:
                raise ValueError(f"Unknown mix strategy: {', '.join(sorted(unknown))}")
            text = ",".join(parts)
        return {"strategy": "All strategies", "mode": "keep as is", "lots": "", "etf_buy_amount": "",
                "sahi_indices": "keep as is", "mix": MIX_ON if req["on"] else MIX_OFF, "mix_plan": text,
                "confirm": confirm}
    if req.get("bot") in ("plan40", "plan_settings"):
        base = {"strategy": "All strategies", "mode": "keep as is", "lots": "", "etf_buy_amount": "",
                "sahi_indices": "keep as is", "confirm": confirm}
        if req["bot"] == "plan40":
            if req.get("preset") not in PLAN40_CHOICES:
                raise ValueError("Choose Start or Full lots.")
            return {**base, "plan": PLAN40_CHOICES[req["preset"]]}
        vals = req.get("values")
        if not isinstance(vals, dict) or not vals:
            raise ValueError("No plan setting was changed.")
        bs, parts = _bs(), []
        for k, v in vals.items():
            v = "" if v is None else str(v).strip()
            if k not in bs.PLAN_KEYS:
                raise ValueError(f"Unknown plan setting '{k}'.")
            parts.append(f"{k}={bs.plan_value(k, v) if v else ''}")
        return {**base, "plan_settings": ";".join(parts)}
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
            "mix": "none", "mix_plan": "", "confirm": confirm}


def check(inputs, saved_text, ekd):
    """Run the workflow's script on the saved settings. -> {"ok", "needs_live", "summary", "changed", "error"}"""
    env = dict(os.environ, CURRENT=saved_text, EKD_META=ekd, STRATEGY=inputs["strategy"], MODE=inputs["mode"],
               LOTS=inputs["lots"], ETF_AMOUNT=inputs["etf_buy_amount"], SB_INDICES=inputs["sahi_indices"],
               CONFIRM=inputs["confirm"], MIX=inputs.get("mix", "none"), MIX_PLAN=inputs.get("mix_plan", ""),
               PLAN=inputs.get("plan", "none"), PLAN_SETTINGS=inputs.get("plan_settings", ""))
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
