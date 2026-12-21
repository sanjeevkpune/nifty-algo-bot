#!/usr/bin/env python3
"""
ao_session.py  --  ONE AngelOne login a day, shared by every AngelOne bot on the VM.

Why: up to six bots use the same AngelOne account (Adaptive Strangle live, Lemonn v3 / v4, Sunshine &
Sunset, ETF ki Dukan, Hilega-Milega paper). Each used to log in on its own, and a logout (or a new
login) could end another bot's session. Now:
  * 08:10 IST  `python3 ao_session.py login`   logs in once and saves the session to (08:10 from 10 Dec 2026, user;
               VM now runs 08:00-16:30) state/ao_session.json (owner-only file, never in git). Retries every 30 s until 09:05;
               Telegram rings if it still fails, and the bots then log in on their own (see below).
  * every bot  `ao_session.connect(name)`        reuses that session. A bot started before the login (Lemonn v4
               starts 09:08) waits for it until AO_SESSION_WAIT_UNTIL (09:14). If there is still no session
               then, the first bot logs in itself and saves it for the others (file lock, so only one login).
  * mid-day    a call answered "Invalid Token" / AG8001-AG8003: the bot takes the session another bot has
               already renewed, or logs in once and saves it (file lock). At most AO_SESSION_MAX_RENEWS a day
               per bot. A rejected placeOrder (the library hides the reason) is checked with one cheap call
               and retried once only if the token really was bad, so an order is never sent twice.
  * 16:25 IST  `python3 ao_session.py logout`  waits until no AngelOne bot is still running (their cron
               locks, the Adaptive Strangle's run lock), at most until 16:28, then logs out and deletes the file.
  * No bot logs out by itself any more: terminateSession through a shared session does nothing.
  * price calls (getMarketData / ltpData) are counted for the whole account in state/ao_quota.json, because
               AngelOne allows 500 a minute and 5000 an hour per endpoint for ALL bots together. From 80% of
               that, bots not on AO_QUOTE_PRIORITY (default: the live Adaptive Strangle) wait 3 s per price call;
               a refused call ("exceeding access rate") rings Telegram with the counts. `status` shows them.
  * candle calls (getCandleData, ~3 a second for the whole account) take turns through state/ao_candle_slot.json,
               AO_CANDLE_GAP (0.5 s) apart across all bots; a refused one is tried again after 1.5 s and 3 s.

The session belongs to the app key it was made with, so every bot uses API_KEY (the optional
LEMONN_AO_API_KEY / EKD_API_KEY / SNS_API_KEY are used only with AO_SHARED_SESSION=0).

Settings (config.env, all optional): AO_SHARED_SESSION=1 (0 = every bot logs in on its own, as before),
AO_SESSION_FILE, AO_SESSION_WAIT_UNTIL=09:14, AO_SESSION_LOGIN_UNTIL=09:05, AO_SESSION_LOGOUT_LATEST=16:28,
AO_SESSION_MAX_RENEWS=4, AO_QUOTE_PRIORITY=adaptive strangle, AO_QUOTE_HOUR_LIMIT=5000, AO_QUOTE_MIN_LIMIT=500,
AO_QUOTE_SOFT_PCT=80, AO_QUOTE_SLOW_SECS=3, AO_CANDLE_GAP=0.5, AO_CANDLE_RETRY_SECS=1.5,3, AO_CANDLE_REST_SECS=2.

Usage:  python3 ao_session.py login | logout | status
"""
import contextlib
import datetime as dt
import hashlib
import json
import os
import sys
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
IST = ZoneInfo("Asia/Kolkata")
try:
    sys.path.insert(0, HERE) if HERE not in sys.path else None
    import fill_log as _fill_log      # order-time price log for slippage (16 Dec 2026)
except Exception:                     # never stops a bot
    _fill_log = None


def _load_env(path):
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())
    except OSError:
        pass


_load_env("/etc/trade-config/config.env")


def _env(name, default=None):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


SHARED = _env("AO_SHARED_SESSION", "1") != "0"
SESSION_FILE = _env("AO_SESSION_FILE", os.path.join(HERE, "state", "ao_session.json"))
WAIT_UNTIL = _env("AO_SESSION_WAIT_UNTIL", "09:14")
LOGIN_UNTIL = _env("AO_SESSION_LOGIN_UNTIL", "09:05")
LOGOUT_LATEST = _env("AO_SESSION_LOGOUT_LATEST", "16:28")
MAX_RENEWS = int(_env("AO_SESSION_MAX_RENEWS", "4"))
TOKEN_ERRORS = ("invalid token", "ag8001", "ag8002", "ag8003", "token expired", "tokenexception")
RATE_ERRORS = ("exceeding access rate", "access denied because of exceeding", "ab1004", "too many requests")
# Price calls and AngelOne's published limit for each (10/s, 500/min, 5000/hour, per endpoint). Every bot shares
# ONE API key and session, so the limit is for all of them together (9 Dec 2026: Adaptive was force-exited after
# 65 s without prices at 10:41, while 5 bots were polling prices).
QUOTE_CALLS = ("getMarketData", "ltpData")
QUOTA_FILE = _env("AO_QUOTA_FILE", os.path.join(os.path.dirname(SESSION_FILE), "ao_quota.json"))
QUOTE_HOUR_LIMIT = int(_env("AO_QUOTE_HOUR_LIMIT", "5000"))
QUOTE_MIN_LIMIT = int(_env("AO_QUOTE_MIN_LIMIT", "500"))
QUOTE_SOFT_PCT = float(_env("AO_QUOTE_SOFT_PCT", "80"))        # from here on, non-priority bots slow down
QUOTE_SLOW_SECS = float(_env("AO_QUOTE_SLOW_SECS", "3"))       # extra wait per price call for them
# Bots whose price calls are never slowed (the live Adaptive Strangle force-exits without prices).
QUOTE_PRIORITY = {x.strip().lower() for x in _env("AO_QUOTE_PRIORITY", "adaptive strangle").split(",") if x.strip()}
ORDER_CALLS = ("placeOrder", "modifyOrder", "cancelOrder")
# Historical candles (getCandleData): AngelOne allows about 3 a second for the whole account, and several bots ask
# for the last minute's candle in the same few seconds after each minute (21 Dec 2026: the option buyers were
# refused six times between 09:16 and 09:27). Every getCandleData of every bot now takes a turn from one shared
# slot file, at least AO_CANDLE_GAP s apart; a refused call waits and is tried again (AO_CANDLE_RETRY_SECS), and
# the refusal also pushes every other bot's next candle call back by AO_CANDLE_REST_SECS.
CANDLE_CALLS = ("getCandleData",)
CANDLE_GAP = float(_env("AO_CANDLE_GAP", "0.5"))
CANDLE_RETRY_SECS = [float(x) for x in _env("AO_CANDLE_RETRY_SECS", "1.5,3").split(",") if x.strip()]
CANDLE_REST_SECS = float(_env("AO_CANDLE_REST_SECS", "2"))
CANDLE_SLOT_FILE = _env("AO_CANDLE_SLOT_FILE", os.path.join(os.path.dirname(SESSION_FILE), "ao_candle_slot.json"))
# Cron locks of the AngelOne bots (setup_vm_extras.sh / setup_etf_dukan.sh); the logout waits while one is held.
BOT_LOCKS = ["/tmp/lemonn_ao_v4.lock", "/tmp/lemonn_ao_v3.lock", "/tmp/sns_paper.lock", "/tmp/etf_dukan.lock",
             "/tmp/hm_paper.lock", "/tmp/adaptive_strangle.lock", "/tmp/macd_ha.lock",
             "/tmp/sahi_btst.lock", "/tmp/strangle_45_21.lock", "/tmp/orb_retest.lock",
             "/tmp/option_buy.lock", "/tmp/btst625.lock"]


def now_ist():
    return dt.datetime.now(IST)


def _at(hhmm, day=None):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day or now_ist().date(), dt.time(h, m), tzinfo=IST)


def _creds():
    return _env("API_KEY"), _env("CLIENT_CODE"), _env("PIN"), _env("TOTP_SECRET")


def _key_id(api_key):
    return hashlib.sha256((api_key or "").encode()).hexdigest()[:12]


def is_token_error(x) -> bool:
    """True for an answer or exception that says the session token is no longer valid."""
    if x is None or isinstance(x, (str, bytes)):
        return False
    if isinstance(x, dict) and x.get("status"):
        return False
    txt = str(x)[:400].lower()
    return any(s in txt for s in TOKEN_ERRORS)


def _tg(text, loud=None):
    print(f"{now_ist():%H:%M:%S} {text}", flush=True)
    try:
        sys.path.insert(0, HERE)
        import notify
        notify.send("🔑 AngelOne session\n", text, loud=loud, retry=False)
    except Exception:
        pass


# ------------------------------------------------------------------ session file
@contextlib.contextmanager
def _lock():
    os.makedirs(os.path.dirname(SESSION_FILE), exist_ok=True)
    fh = open(SESSION_FILE + ".lock", "w")
    try:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
        except Exception:
            pass
        yield
    finally:
        fh.close()


def read_session():
    """Today's saved session for the current API_KEY, or None."""
    try:
        with open(SESSION_FILE) as f:
            s = json.load(f)
    except Exception:
        return None
    if s.get("date") != now_ist().date().isoformat() or s.get("key") != _key_id(_creds()[0]) or not s.get("jwt"):
        return None
    return s


def _save(smart, who):
    os.makedirs(os.path.dirname(SESSION_FILE), exist_ok=True)
    data = {"date": now_ist().date().isoformat(), "saved_at": now_ist().strftime("%H:%M:%S"), "by": who,
            "key": _key_id(_creds()[0]), "jwt": smart.access_token, "refresh": getattr(smart, "refresh_token", None),
            "feed": getattr(smart, "feed_token", None), "user": getattr(smart, "userId", None)}
    tmp = SESSION_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, SESSION_FILE)
    return data


def _delete():
    for p in (SESSION_FILE, SESSION_FILE + ".tmp"):
        try:
            os.remove(p)
        except OSError:
            pass


def _new_smart(timeout):
    from SmartApi import SmartConnect
    try:
        return SmartConnect(api_key=_creds()[0], timeout=timeout)
    except TypeError:   # older SmartApi without a timeout argument
        return SmartConnect(api_key=_creds()[0])


def _attach(sess, timeout):
    smart = _new_smart(timeout)
    smart.setAccessToken(sess["jwt"])
    if sess.get("refresh"):
        smart.setRefreshToken(sess["refresh"])
    if sess.get("feed"):
        smart.setFeedToken(sess["feed"])
    if sess.get("user"):
        smart.setUserId(sess["user"])
    return smart


def _login(timeout, log, tries=3):
    api_key, client, pin, totp = _creds()
    missing = [k for k, v in {"API_KEY": api_key, "CLIENT_CODE": client, "PIN": pin, "TOTP_SECRET": totp}.items() if not v]
    if missing:
        raise RuntimeError("Missing AngelOne settings in /etc/trade-config/config.env: " + ", ".join(missing))
    import pyotp
    smart = _new_smart(timeout)
    for attempt in range(1, tries + 1):
        try:
            res = smart.generateSession(client, pin, pyotp.TOTP(totp).now())
            if res and res.get("status"):
                return smart
            log(f"AngelOne login attempt {attempt} rejected: {str(res)[:200]}")
        except Exception as e:
            log(f"AngelOne login attempt {attempt} error: {e}")
        if attempt < tries:   # a TOTP code is valid for 30 s: the next try waits for a fresh one
            time.sleep(max(3.0, 30.5 - (time.time() % 30)) if attempt > 1 else 3.0)
    raise RuntimeError(f"AngelOne login failed after {tries} attempts")


def _get_or_login(who, timeout, log, stale_jwt=None):
    """Under the file lock: today's saved session (if it is not the one just rejected), else a new login."""
    with _lock():
        s = read_session()
        if s and s["jwt"] != stale_jwt:
            return _attach(s, timeout), False
        smart = _login(timeout, log)
        _save(smart, who)
        return smart, True


# ------------------------------------------------------------------ account-wide price-call meter
def is_rate_error(x) -> bool:
    """True for an answer or exception that says AngelOne's request limit was hit."""
    if x is None or isinstance(x, bytes) or (isinstance(x, dict) and x.get("status")):
        return False
    txt = str(x)[:400].lower()
    return any(s in txt for s in RATE_ERRORS)


def quote_meter(endpoint="getMarketData", add=0, now=None):
    """Price calls the whole account made (every bot on the VM, one shared file): (last 60 min, last minute).
    add=1 counts one more call first. Never raises: a meter problem must not stop a bot."""
    now = now or time.time()
    minute = int(now // 60)
    try:
        import fcntl
        os.makedirs(os.path.dirname(QUOTA_FILE), exist_ok=True)
        with open(QUOTA_FILE + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                with open(QUOTA_FILE) as f:
                    data = json.load(f)
            except Exception:
                data = {}
            per = {int(k): int(v) for k, v in (data.get(endpoint) or {}).items() if minute - int(k) < 60}
            if add:
                per[minute] = per.get(minute, 0) + add
                data[endpoint] = {str(k): v for k, v in per.items()}
                tmp = QUOTA_FILE + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(data, f)
                os.replace(tmp, QUOTA_FILE)
            return sum(per.values()), per.get(minute, 0)
    except Exception:
        return 0, 0


def candle_slot(rest=0.0, now=None, gap=None):
    """Account-wide turn for one getCandleData call (every bot on the VM, one shared file). Returns how many
    seconds the caller must wait before its call; that moment is booked, so the next caller waits CANDLE_GAP
    longer. rest > 0 (after a refusal) instead moves the next free moment rest seconds ahead and books nothing.
    Never raises: a slot-file problem must not stop a bot."""
    now = time.time() if now is None else now
    gap = CANDLE_GAP if gap is None else gap
    try:
        import fcntl
        os.makedirs(os.path.dirname(CANDLE_SLOT_FILE), exist_ok=True)
        with open(CANDLE_SLOT_FILE + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                with open(CANDLE_SLOT_FILE) as f:
                    nxt = float(json.load(f).get("next", 0))
            except Exception:
                nxt = 0.0
            if rest > 0:
                new, wait = max(nxt, now + rest), 0.0
            else:
                start = max(now, nxt)
                new, wait = start + gap, start - now
            tmp = CANDLE_SLOT_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"next": new}, f)
            os.replace(tmp, CANDLE_SLOT_FILE)
            return min(wait, 30.0)
    except Exception:
        return 0.0


def quote_status(endpoint="getMarketData") -> str:
    hour, minute = quote_meter(endpoint)
    return (f"{endpoint}: {hour} calls in the last 60 min (AngelOne limit {QUOTE_HOUR_LIMIT}), "
            f"{minute} this minute (limit {QUOTE_MIN_LIMIT})")


_rate_told = {}


def _tell_rate_limit(who, endpoint, log):
    """AngelOne refused a price call for the request limit: say so (Telegram at most every 10 min)."""
    msg = f"AngelOne request limit hit ({who}). {quote_status(endpoint)}."
    log(f"⚠️ {msg}")
    if time.time() - _rate_told.get(endpoint, 0) >= 600:
        _rate_told[endpoint] = time.time()
        _tg("⚠️ " + msg + " Prices may be missing for a while.", loud=True)


# ------------------------------------------------------------------ what the bots use
class SharedSmart:
    """Wraps a SmartConnect. Every call goes to the real object; a rejected token is answered by taking
    the renewed shared session (or one new login) and one retry. terminateSession does nothing."""

    def __init__(self, smart, who="bot", log=print, shared=True, timeout=15):
        object.__setattr__(self, "_smart", smart)
        object.__setattr__(self, "_who", who)
        object.__setattr__(self, "_log", log)
        object.__setattr__(self, "_shared", shared)
        object.__setattr__(self, "_timeout", timeout)
        object.__setattr__(self, "renews", 0)

    def __setattr__(self, name, value):      # e.g. bot.smart.timeout = 7 reaches the real object
        if name == "timeout":
            object.__setattr__(self, "_timeout", value)
        setattr(self._smart, name, value)

    def __getattr__(self, name):
        attr = getattr(self._smart, name)
        if not callable(attr):
            return attr
        if name == "terminateSession":
            if self._shared:
                return lambda *a, **k: {"status": True, "message": "shared session: logout is done by ao_session.py at 16:25"}
            return attr
        if name in ("generateSession", "setAccessToken", "setRefreshToken", "setFeedToken", "setUserId"):
            return attr

        if name in CANDLE_CALLS:
            return lambda *a, **k: self._candle_call(name, a, k)

        def call(*a, **k):
            if name in QUOTE_CALLS:
                self._before_quote(name)
            ref = sent = None
            if name in ("placeOrder", "modifyOrder") and _fill_log and _fill_log.enabled():
                try:   # the price on the screen when the order is sent (slippage log, 16 Dec 2026)
                    ref = _fill_log.price_before_order(self._smart, _fill_log._params(a, k),
                                                       meter=lambda ep: quote_meter(ep, add=1))
                except Exception:
                    ref = None
                sent = now_ist()
            try:
                res = self._logged(name, a, k, ref, sent)
            except Exception as e:
                if name in QUOTE_CALLS and is_rate_error(e):
                    _tell_rate_limit(self._who, name, self._log)
                if not is_token_error(e) or not self.reauth():
                    raise
                return self._logged(name, a, k, ref, sent)
            if name in QUOTE_CALLS and is_rate_error(res):
                _tell_rate_limit(self._who, name, self._log)
            if is_token_error(res):
                if self.reauth():
                    return self._logged(name, a, k, ref, sent)
                return res
            if name in ORDER_CALLS and (not res or (isinstance(res, dict) and not res.get("status"))):
                # The library hides why an order call failed. Retry only if the token itself is bad
                # (then the first call cannot have reached the exchange).
                try:
                    probe = self._smart.rmsLimit()
                except Exception as e:
                    probe = e
                if is_token_error(probe) and self.reauth():
                    return self._logged(name, a, k, ref, sent)
            return res
        return call

    def _logged(self, name, a, k, ref, sent):
        """The real call. Price answers are remembered and order calls written to the fill log (fill_log.py)."""
        res = getattr(self._smart, name)(*a, **k)
        if _fill_log and _fill_log.enabled():
            if name in QUOTE_CALLS:
                _fill_log.note_prices(name, res, a, k)
            elif name in ("placeOrder", "modifyOrder"):
                _fill_log.record_order(self._who, name, _fill_log._params(a, k), ref, res, sent or now_ist())
        return res

    def _candle_call(self, name, a, k):
        """getCandleData in its account-wide turn (candle_slot). A refusal for the request limit is tried again
        after CANDLE_RETRY_SECS (and holds the other bots back too); the last refusal is passed on as before."""
        tries = [0.0] + CANDLE_RETRY_SECS
        for i, pause in enumerate(tries):
            if pause:
                time.sleep(pause)
            wait = candle_slot()
            if wait > 0:
                time.sleep(wait)
            quote_meter(name, add=1)
            try:
                res = getattr(self._smart, name)(*a, **k)
                err = res if is_rate_error(res) else None
            except Exception as e:
                if is_token_error(e) and self.reauth():
                    return getattr(self._smart, name)(*a, **k)
                if not is_rate_error(e):
                    raise
                err, res = e, None
            if err is None:
                if is_token_error(res) and self.reauth():
                    return getattr(self._smart, name)(*a, **k)
                return res
            candle_slot(rest=CANDLE_REST_SECS)
            last = i == len(tries) - 1
            self._log(f"⚠️ {self._who}: {name} refused for AngelOne's request limit"
                      + (" (gave up for now)" if last else f"; trying again in {tries[i + 1]:g}s"))
            if last:
                if isinstance(err, Exception):
                    raise err
                return res
        return res

    def _before_quote(self, endpoint):
        """Count this price call in the account-wide meter. Near AngelOne's limit, a bot that is not on
        AO_QUOTE_PRIORITY waits AO_QUOTE_SLOW_SECS first, so the live Adaptive Strangle keeps getting prices."""
        hour, minute = quote_meter(endpoint, add=1)
        if str(self._who).lower() in QUOTE_PRIORITY:
            return
        if (hour >= QUOTE_HOUR_LIMIT * QUOTE_SOFT_PCT / 100.0 or minute >= QUOTE_MIN_LIMIT * QUOTE_SOFT_PCT / 100.0):
            if not getattr(self, "_slow_told", False):
                object.__setattr__(self, "_slow_told", True)
                self._log(f"⚠️ Near AngelOne's price-request limit ({hour}/h, {minute}/min for the whole account): "
                          f"{self._who} slows its price calls by {QUOTE_SLOW_SECS:g}s to leave room for the priority bot.")
            time.sleep(QUOTE_SLOW_SECS)

    def reauth(self) -> bool:
        """Swap in a valid session: the one another bot already renewed, or one new login."""
        if self.renews >= MAX_RENEWS:
            self._log(f"⚠️ AngelOne token rejected again; {MAX_RENEWS} renewals already used today.")
            return False
        object.__setattr__(self, "renews", self.renews + 1)
        try:
            if self._shared:
                smart, fresh = _get_or_login(self._who, self._timeout, self._log, stale_jwt=self._smart.access_token)
            else:
                smart, fresh = _login(self._timeout, self._log), True
        except Exception as e:
            self._log(f"⚠️ AngelOne re-login failed: {e}")
            return False
        object.__setattr__(self, "_smart", smart)
        self._log(f"⚠️ AngelOne token was rejected; {'logged in again' if fresh else 'took the renewed shared session'} "
                  f"({self.renews}/{MAX_RENEWS}).")
        return True


def connect(who, log=print, timeout=15, wait=True):
    """The SmartConnect a bot should use (wrapped in SharedSmart). Shared mode: reuse today's session,
    waiting for the 08:10 login until AO_SESSION_WAIT_UNTIL; after that the first bot logs in and saves it."""
    if not SHARED:
        return SharedSmart(_login(timeout, log), who, log, shared=False, timeout=timeout)
    deadline = _at(WAIT_UNTIL)
    told = False
    while True:
        s = read_session()
        if s:
            log(f"✅ Using the shared AngelOne session (logged in {s.get('saved_at')} by {s.get('by')}); "
                "this bot never logs out.")
            return SharedSmart(_attach(s, timeout), who, log, timeout=timeout)
        if not wait or now_ist() >= deadline:
            break
        if not told:
            log(f"Waiting for the shared AngelOne session (08:10 login) until {WAIT_UNTIL}...")
            told = True
        time.sleep(5)
    smart, fresh = _get_or_login(who, timeout, log)
    log("✅ No shared session yet: logged in and saved it for the other bots." if fresh else
        "✅ Using the shared AngelOne session.")
    return SharedSmart(smart, who, log, timeout=timeout)


# ------------------------------------------------------------------ cron jobs
def cmd_login(force=False):
    if not SHARED:
        print("AO_SHARED_SESSION=0: nothing to do (every bot logs in on its own).")
        return 0
    if not force and read_session():
        print("Today's shared session already exists.")
        return 0
    until = _at(LOGIN_UNTIL)
    fails, err = 0, ""
    while True:
        try:
            with _lock():
                if force or not read_session():
                    _save(_login(15, print, tries=1), "ao_session login")
            _tg(f"✅ Logged in at {now_ist():%H:%M:%S}; every AngelOne bot uses this one session today.", loud=False)
            return 0
        except Exception as e:
            fails, err = fails + 1, str(e)
            print(f"{now_ist():%H:%M:%S} login failed ({fails}): {e}", flush=True)
            if fails == 2:
                _tg(f"⚠️ AngelOne login failed twice ({err[:150]}). Retrying every 30 s until {LOGIN_UNTIL}; "
                    f"from {WAIT_UNTIL} each bot logs in by itself, so no trade is missed for this.")
        if now_ist() >= until:
            _tg(f"🚨 AngelOne shared login still failing at {LOGIN_UNTIL}: {err[:150]}. The bots log in on their "
                "own; check the AngelOne PIN / TOTP secret if they fail too.")
            return 1
        time.sleep(max(1.0, 30.5 - (time.time() % 30)))   # next 30-s TOTP window


def _lock_held(path):
    if not os.path.exists(path):
        return False
    try:
        import fcntl
        with open(path) as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
                return False
            except OSError:
                return True
    except OSError:
        return False


def _adaptive_running():
    try:
        with open(os.path.join(HERE, f"run_lock_{now_ist().date()}_live.json")) as f:
            st = json.load(f)
        if st.get("status") != "active":
            return False
        with open("/proc/sys/kernel/random/boot_id") as f:
            if st.get("boot") and st.get("boot") != f.read().strip():
                return False                    # written before a VM restart: that process is gone
        os.kill(int(st.get("pid")), 0)
        return True
    except Exception:
        return False


def busy_bots():
    out = [os.path.basename(p) for p in BOT_LOCKS if _lock_held(p)]
    if _adaptive_running():
        out.append("adaptive strangle")
    return out


def cmd_logout():
    latest = _at(LOGOUT_LATEST)
    busy = busy_bots()
    while busy and now_ist() < latest:
        print(f"{now_ist():%H:%M:%S} waiting: still running {', '.join(busy)}", flush=True)
        time.sleep(20)
        busy = busy_bots()
    s = read_session()
    if not s:
        print("No shared session today: nothing to log out.")
        _delete()
        return 0
    if busy:
        _tg(f"⚠️ Still running at {LOGOUT_LATEST}: {', '.join(busy)}. Logging out anyway (the VM stops at 16:30).")
    try:
        res = _attach(s, 15).terminateSession(_creds()[1])
        ok = bool(res and res.get("status"))
    except Exception as e:
        ok, res = False, e
    _delete()
    if ok:
        _tg(f"👋 Logged out of AngelOne at {now_ist():%H:%M}.", loud=False)
    else:
        print(f"Logout answer: {str(res)[:200]} (the session ends by itself at night)", flush=True)
    return 0


def cmd_status():
    s = read_session()
    print(json.dumps({k: v for k, v in (s or {}).items() if k not in ("jwt", "refresh", "feed")} or "no session today",
                     indent=1))
    print("busy:", busy_bots() or "none")
    for ep in QUOTE_CALLS + CANDLE_CALLS:
        print(("candle" if ep in CANDLE_CALLS else "price") + " calls:", quote_status(ep))
    return 0


if __name__ == "__main__":
    arg = (sys.argv[1:] or ["status"])[0]
    sys.exit({"login": lambda: cmd_login("--force" in sys.argv), "logout": cmd_logout,
              "status": cmd_status}.get(arg, cmd_status)())
