#!/usr/bin/env python3
"""Offline tests for ao_session.py (the one AngelOne session shared by every bot). No network, no login:
a fake SmartConnect counts logins and can reject a token.  Run:  python3 tests/test_ao_session.py"""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import datetime as dt
import os
import sys
import tempfile
import types

TMP = tempfile.mkdtemp()
os.environ.update(AO_SESSION_FILE=os.path.join(TMP, "state", "ao_session.json"), AO_SHARED_SESSION="1",
                  API_KEY="key1", CLIENT_CODE="C1", PIN="1234", TOTP_SECRET="JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP",
                  TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="")

LOGINS, VALID, CALLS = [], set(), []


class FakeSmart:
    def __init__(self, api_key=None, timeout=None, **k):
        self.api_key, self.timeout = api_key, timeout
        self.access_token = self.refresh_token = self.feed_token = self.userId = None

    def setAccessToken(self, t): self.access_token = t
    def setRefreshToken(self, t): self.refresh_token = t
    def setFeedToken(self, t): self.feed_token = t
    def setUserId(self, u): self.userId = u

    def generateSession(self, c, p, totp):
        LOGINS.append(c)
        tok = f"jwt{len(LOGINS)}"
        VALID.add(tok)
        self.access_token, self.refresh_token, self.feed_token, self.userId = tok, "r", "f", c
        return {"status": True, "data": {}}

    def _ok(self):
        return self.access_token in VALID

    def ltpData(self, *a):
        CALLS.append(("ltp", self.access_token))
        return {"status": True, "data": {"ltp": 1}} if self._ok() else \
            {"status": False, "message": "Invalid Token", "errorcode": "AG8001"}

    def rmsLimit(self):
        return {"status": True, "data": {}} if self._ok() else {"status": False, "message": "Invalid Token"}

    def placeOrder(self, params):           # like the library: None on any failure, reason hidden
        CALLS.append(("order", self.access_token))
        if not self._ok():
            return None
        return None if params.get("bad") else "OID1"

    def terminateSession(self, c):
        CALLS.append(("logout", self.access_token))
        return {"status": True}


sys.modules["SmartApi"] = types.SimpleNamespace(SmartConnect=FakeSmart)
sys.path.insert(0, _REPO)
import ao_session as S  # noqa: E402

S.time.sleep = lambda s: None
CLOCK = [dt.datetime(2026, 12, 3, 9, 6, tzinfo=S.IST)]
S.now_ist = lambda: CLOCK[0]
ok = 0
fails = []


def check(name, cond, info=""):
    global ok
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {info}"))
    if cond:
        ok += 1
    else:
        fails.append(name)


def reset():
    LOGINS.clear(); VALID.clear(); CALLS.clear()
    S._delete()


# 1. 09:05 login job, then two bots reuse it: one login in total
reset()
S.cmd_login()
a = S.connect("v4", log=lambda *x: None)
b = S.connect("sns", log=lambda *x: None)
check("one login shared by every bot", len(LOGINS) == 1 and a.access_token == b.access_token == "jwt1", LOGINS)
check("session file is owner-only", oct(os.stat(S.SESSION_FILE).st_mode & 0o777) == "0o600")
check("calls work through the shared session", a.ltpData()["status"] is True)

# 2. no session file at 09:06: a bot waits; after 09:14 the first bot logs in and saves it for the rest
reset()
waited = []
def tick(s):
    waited.append(s)
    CLOCK[0] += dt.timedelta(seconds=s)
S.time.sleep = tick
CLOCK[0] = dt.datetime(2026, 12, 3, 9, 6, tzinfo=S.IST)
a = S.connect("v4", log=lambda *x: None)
check("bot waits for the 09:05 login until 09:14", CLOCK[0] >= dt.datetime(2026, 12, 3, 9, 14, tzinfo=S.IST), CLOCK[0])
b = S.connect("v3", log=lambda *x: None)
check("then logs in itself once and the next bot reuses it", len(LOGINS) == 1 and b.access_token == a.access_token, LOGINS)
S.time.sleep = lambda s: None

# 3. token rejected mid-day: the first bot logs in again, the second takes the renewed session (no 2nd login)
reset()
S.cmd_login()
a = S.connect("v4", log=lambda *x: None)
b = S.connect("sns", log=lambda *x: None)
VALID.clear()                                        # AngelOne ends the session
r1 = a.ltpData()
r2 = b.ltpData()
check("rejected token: bot A renews and its call succeeds", r1["status"] is True and len(LOGINS) == 2, (r1, LOGINS))
check("bot B takes A's renewed session without a login", r2["status"] is True and len(LOGINS) == 2, LOGINS)

# 4. placeOrder hides why it failed: retried once only when the token really was bad
reset()
S.cmd_login()
a = S.connect("adaptive", log=lambda *x: None)
VALID.clear()
oid = a.placeOrder({"x": 1})
check("order with a dead token: renewed and sent once more", oid == "OID1" and [c[0] for c in CALLS].count("order") == 2, CALLS)
CALLS.clear()
oid = a.placeOrder({"bad": 1})
check("order rejected for another reason: NOT re-sent", oid is None and [c[0] for c in CALLS].count("order") == 1, CALLS)

# 5. a bot's terminateSession does nothing in shared mode; timeout reaches the real object
reset()
S.cmd_login()
a = S.connect("adaptive", log=lambda *x: None)
a.terminateSession("C1")
check("bot logout is a no-op on the shared session", not any(c[0] == "logout" for c in CALLS), CALLS)
a.timeout = 7
check("timeout setting reaches SmartConnect", a._smart.timeout == 7)

# 6. renewals are capped
reset()
S.cmd_login()
a = S.connect("v3", log=lambda *x: None)
for _ in range(S.MAX_RENEWS + 2):
    VALID.clear()
    a.ltpData()
check(f"at most {S.MAX_RENEWS} renewals a day per bot", a.renews == S.MAX_RENEWS, a.renews)

# 7. 15:45 logout waits while a bot still holds its cron lock, then logs out and deletes the file
reset()
S.cmd_login()
lock = os.path.join(TMP, "busy.lock")
S.BOT_LOCKS = [lock]
import fcntl
fh = open(lock, "w"); fcntl.flock(fh, fcntl.LOCK_EX)
CLOCK[0] = dt.datetime(2026, 12, 3, 15, 45, tzinfo=S.IST)
polls = []
def tick2(s):
    polls.append(s)
    CLOCK[0] += dt.timedelta(seconds=s)
    if len(polls) == 3:
        fh.close()                                   # the ETF bot finishes
S.time.sleep = tick2
S.cmd_logout()
check("logout waited for the running bot", len(polls) == 3, polls)
check("logged out once and removed the session file",
      [c[0] for c in CALLS].count("logout") == 1 and not os.path.exists(S.SESSION_FILE), CALLS)

# 8. yesterday's file or another API key is never used
reset()
CLOCK[0] = dt.datetime(2026, 12, 3, 9, 6, tzinfo=S.IST)
S.time.sleep = lambda s: None
S.cmd_login()
CLOCK[0] = dt.datetime(2026, 12, 4, 9, 20, tzinfo=S.IST)
check("yesterday's session is ignored", S.read_session() is None)
CLOCK[0] = dt.datetime(2026, 12, 3, 9, 20, tzinfo=S.IST)
os.environ["API_KEY"] = "key2"
check("a session made with another app key is ignored", S.read_session() is None)
os.environ["API_KEY"] = "key1"

# 9. account-wide price-call meter (9 Dec 2026: Adaptive lost prices for 65 s with 5 bots polling)
reset()
CLOCK[0] = dt.datetime(2026, 12, 3, 9, 20, tzinfo=S.IST)
S.cmd_login()
try:
    os.remove(S.QUOTA_FILE)
except OSError:
    pass
slept = []
S.time.sleep = lambda s: slept.append(s)
a = S.connect("adaptive strangle", log=lambda *x: None)
b = S.connect("lemonn", log=lambda *x: None)
for _ in range(3):
    a.ltpData(); b.ltpData()
check("price calls of every bot are counted in one meter", S.quote_meter("ltpData")[0] == 6, S.quote_meter("ltpData"))
check("meter file sits next to the session file", os.path.dirname(S.QUOTA_FILE) == os.path.dirname(S.SESSION_FILE))
check("below 80% of the limit nobody is slowed", slept == [], slept)
saved = S.QUOTE_HOUR_LIMIT
S.QUOTE_HOUR_LIMIT = 8                           # 6 calls already + this one = 7 >= 80% of 8
b.ltpData()
check("near the limit a non-priority bot waits before its price call", slept == [S.QUOTE_SLOW_SECS], slept)
slept.clear()
a.ltpData()
check("the priority bot (Adaptive) is never slowed", slept == [], slept)
S.QUOTE_HOUR_LIMIT = saved
# old minutes drop out of the 60-minute window
import time as _t
check("calls older than 60 min are not counted", S.quote_meter("ltpData", now=_t.time() + 3700)[0] == 0)
# a refused price call is reported with the counts (log + Telegram at most every 10 min)
said, logs = [], []
S._tg = lambda text, loud=None: said.append(text)
def refused(*a, **k):
    raise Exception("Couldn't parse the JSON response received from the server: b'Access denied because of exceeding access rate'")
FakeSmart.getMarketData = refused
c = S.connect("adaptive strangle", log=logs.append)
for _ in range(2):
    try:
        c.getMarketData("LTP", {"NSE": ["99926000"]})
    except Exception:
        pass
check("request-limit refusal: logged each time, Telegram once", len(logs) >= 2 and len(said) == 1
      and "calls in the last 60 min" in said[0], (logs, said))
check("is_rate_error spots the AB1004 answer", S.is_rate_error({"status": False, "errorcode": "AB1004"})
      and not S.is_rate_error({"status": True}))
S.time.sleep = lambda s: None

# 10. getCandleData takes account-wide turns and a refusal is retried (21 Dec 2026: option buyers refused 6 times)
try:
    os.remove(S.CANDLE_SLOT_FILE)
except OSError:
    pass
import time as _t2
t0 = _t2.time()
w = [S.candle_slot(now=t0) for _ in range(3)]
check("candle calls of all bots are spaced AO_CANDLE_GAP apart", [round(x, 2) for x in w] ==
      [0.0, round(S.CANDLE_GAP, 2), round(2 * S.CANDLE_GAP, 2)], w)
S.candle_slot(rest=5, now=t0)
check("a refusal holds every bot's next candle call back", S.candle_slot(now=t0) >= 5 - 0.01)
os.remove(S.CANDLE_SLOT_FILE)
slept = []
S.time.sleep = lambda s: slept.append(s)
answers = ["refused", "refused", "ok"]
def candles(params):
    a_ = answers.pop(0)
    if a_ == "refused":
        raise Exception("Couldn't parse the JSON response received from the server: "
                        "b'Access denied because of exceeding access rate'")
    return {"status": True, "data": [["2026-12-21T09:15:00+05:30", 1, 2, 0.5, 1.5, 0]]}
FakeSmart.getCandleData = lambda self, params: candles(params)
logs = []
c = S.connect("option_buy", log=logs.append)
res = c.getCandleData({"exchange": "NSE"})
check("a refused candle call is tried again and its answer returned", res.get("status") and not answers, (res, answers))
check("retries wait AO_CANDLE_RETRY_SECS", [x for x in slept if x in S.CANDLE_RETRY_SECS] == S.CANDLE_RETRY_SECS, slept)
answers[:] = ["refused"] * 3
try:
    c.getCandleData({"exchange": "NSE"})
    gave_up = False
except Exception as e:
    gave_up = S.is_rate_error(e)
check("after the last retry the refusal is passed on (the bot falls back)", gave_up and not answers)
check("candle calls are counted in the meter", S.quote_meter("getCandleData")[0] >= 6, S.quote_meter("getCandleData"))
S.time.sleep = lambda s: None

print(f"\n{ok}/{ok + len(fails)} passed")
sys.exit(1 if fails else 0)
