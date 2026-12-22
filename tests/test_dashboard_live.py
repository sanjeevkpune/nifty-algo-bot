#!/usr/bin/env python3
"""test_dashboard_live.py  --  offline: the Live desk (today's P&L line, live-bots table, bot switches).

No network, no AngelOne, no GitHub: the AngelOne reader and the GitHub call are replaced by stubs, and the
settings check runs the Bot settings workflow's own script on a made-up "saved settings" text.
Run:  python3 tests/test_dashboard_live.py        (exit code 0 = all passed)
"""
import os as _os
_os.environ.setdefault("HAND_CLOSE_STATE_DIR", __import__("tempfile").mkdtemp(prefix="hc_"))   # never the real book cache
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import datetime as dt
import json
import os
import sys
import tempfile

os.environ.update({"DASH_DEMO": "0", "GSHEET_ID_V2": "", "EKD_GSHEET_ID": "", "DASH_SETTINGS_PIN": "246810",
                   "DASH_GH_TOKEN": "test-token", "DASH_PASSWORD": "x"})
sys.path.insert(0, os.path.join(_REPO, "dashboard"))
import live_desk as ld  # noqa: E402
import server  # noqa: E402

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


SAVED = ("PAPER_MODE=0\nNUM_LOTS=3\nAO_V3_PAPER_MODE=0\nAO_V3_NUM_LOTS=3\nAO_V4_PAPER_MODE=0\nAO_V4_NUM_LOTS=3\n"
         "SNS_PAPER_MODE=0\nSNS_LOTS=3\nMHA_PAPER_MODE=0\nMHA_LOTS=3\nSB_PAPER_MODE=0\nSB_LOTS=1\nSB_INDEX_SET=7\n"
         "S45_PAPER_MODE=0\nS45_LOTS=1\n")

# 1. page request -> the workflow's inputs
i = ld.to_inputs({"bot": "v4", "mode": "", "size": "5"})
check("lots go to 'lots', mode kept", i["strategy"] == "Lemonn v4 Sideways Straddle (AngelOne)" and i["lots"] == "5"
      and i["mode"] == "keep as is" and i["etf_buy_amount"] == "" and i["confirm"] == "", i)
i = ld.to_inputs({"bot": "etf", "size": "50000", "mode": "paper"})
check("ETF size goes to 'etf_buy_amount'", i["etf_buy_amount"] == "50000" and i["lots"] == "", i)
i = ld.to_inputs({"bot": "sb", "indices": 5})
check("SAHI index mask -> dropdown text", i["sahi_indices"] == "NIFTY + SENSEX", i)
check("confirm is only ever exactly LIVE", ld.to_inputs({"bot": "v4", "confirm": "live"})["confirm"] == "")
for bad in ({"bot": "zzz"}, {"bot": "v4", "mode": "yolo"}, {"bot": "v4", "size": "3; rm"}, {"bot": "v4", "indices": 1}):
    try:
        ld.to_inputs(bad)
        check(f"bad request refused {bad}", False)
    except ValueError:
        check(f"bad request refused {bad}", True)

# 2. the workflow's own rules decide (same script, same LIVE rule)
r = ld.check(ld.to_inputs({"bot": "v4", "size": "5"}), SAVED, "")
check("more lots while live needs LIVE", not r["ok"] and r["needs_live"], r["error"])
r = ld.check(ld.to_inputs({"bot": "v4", "size": "5", "confirm": "LIVE"}), SAVED, "")
check("... and passes with LIVE", r["ok"] and r["changed"] and "3 → 5 lots" in r["summary"])
r = ld.check(ld.to_inputs({"bot": "v4", "mode": "paper"}), SAVED, "")
check("going to paper needs no LIVE", r["ok"] and r["changed"] and "LIVE → PAPER" in r["summary"])
r = ld.check(ld.to_inputs({"bot": "etf", "mode": "live"}), SAVED, "")
check("ETF going live needs LIVE", not r["ok"] and r["needs_live"])
r = ld.check(ld.to_inputs({"bot": "v4", "size": "25", "confirm": "LIVE"}), SAVED, "")
check("over 20 lots refused by the script", not r["ok"] and "1 to 20" in r["error"])
r = ld.check(ld.to_inputs({"bot": "v4", "size": "3"}), SAVED, "")
check("same value = no change", r["ok"] and not r["changed"])

# 2b. ₹40L Plan B: controller switch, lot sets and settings (they were repo variables before)
i = ld.to_inputs({"bot": "plan_settings", "values": {"HM_PAPER_CAPITAL": "1450000", "PLAN40L_START_DATE": ""}})
check("plan settings -> workflow input", i["plan_settings"] == "HM_PAPER_CAPITAL=1450000;PLAN40L_START_DATE=", i)
r = ld.check(i, SAVED, "")
check("... passes the workflow's check, no LIVE", r["ok"] and r["changed"] and "₹1,450,000" in r["summary"], r["error"])
r = ld.check(ld.to_inputs({"bot": "plan_settings", "values": {"PLAN40L_MODE": "live"}}), SAVED, "")
check("Plan B controller to LIVE needs LIVE", not r["ok"] and r["needs_live"], r["error"])
r = ld.check(ld.to_inputs({"bot": "plan40", "preset": "start"}), SAVED, "")
check("report only: preview, nothing to apply", r["ok"] and not r["changed"] and "It would change" in r["summary"], r["error"])
live_saved = SAVED + "PLAN40L_MODE=live\n"
r = ld.check(ld.to_inputs({"bot": "plan40", "preset": "start"}), live_saved, "")
check("controller live: applying lots needs LIVE", not r["ok"] and r["needs_live"], r["error"])
r = ld.check(ld.to_inputs({"bot": "plan40", "preset": "start", "confirm": "LIVE"}), live_saved, "")
check("... and passes with LIVE", r["ok"] and r["changed"])
for bad in ({"bot": "plan40", "preset": "huge"}, {"bot": "plan_settings", "values": {}},
            {"bot": "plan_settings", "values": {"API_KEY": "1"}}, {"bot": "plan_settings", "values": {"HM_PAPER_SLOTS": "3;PLAN40L_MODE=live"}}):
    try:
        ld.to_inputs(bad)
        check(f"bad plan request refused {bad}", False)
    except ValueError:
        check(f"bad plan request refused {bad}", True)
fv = {f["key"]: f for f in ld.plan_fields(SAVED + "HM_PAPER_SLOTS=10\n", "1450000", "auto")}
check("form shows saved value, metadata fallback, default", fv["HM_PAPER_SLOTS"]["value"] == "10"
      and fv["EKD_CAPITAL"]["value"] == "1450000" and fv["EKD_START_DATE"]["value"] == "" and fv["PLAN40L_MODE"]["value"] == "paper")
wf = open(os.path.join(_REPO, ".github", "workflows", "bot-settings.yml"), encoding="utf-8").read()
check("workflow offers every input the page sends", all(f"      {k}:" in wf for k in ("plan", "plan_settings", "mix", "mix_plan"))
      and all(c in wf for c in ld.PLAN40_CHOICES.values()))

# 3. PIN lock-out
g = ld.PinGuard("1111")
ok, _ = g.check("1111")
check("right PIN passes", ok)
for _ in range(4):
    g.check("0")
ok, why = g.check("0")
check("5th wrong PIN locks", not ok and why == "locked")
ok, why = g.check("1111")
check("locked even with the right PIN", not ok and "Locked" in why)
check("no PIN set = switches off", not ld.PinGuard("").check("")[0])

# 4. apply: PIN checked, workflow started with the checked inputs, nothing sent on a refusal
sent = []
ld.dispatch = lambda token, repo, inputs: sent.append(inputs)
ld.current_settings = lambda demo=False: {"running": {}, "saved": {}, "saved_known": True, "_saved_text": SAVED, "_ekd": ""}
server.alert = lambda msg: sent.append({"alert": msg})
res = server.settings_change({"bot": "v4", "mode": "paper", "pin": "000000"}, apply=True, ip="t")
check("wrong PIN: nothing sent", not res["ok"] and not sent, res.get("error"))
res = server.settings_change({"bot": "v4", "size": "5", "pin": "246810"}, apply=True, ip="t")
check("missing LIVE: nothing sent", not res["ok"] and not sent and res.get("needs_live"))
res = server.settings_change({"bot": "v4", "mode": "paper", "pin": "246810"}, apply=True, ip="t")
check("right PIN: workflow started once", res["ok"] and res.get("dispatched") and len(sent) == 1
      and sent[0]["mode"] == "paper" and sent[0]["strategy"].startswith("Lemonn v4"), sent)
res = server.settings_change({"bot": "v4", "size": "3", "pin": "246810"}, apply=True, ip="t")
check("no change: nothing sent", not res["ok"] and len(sent) == 1)
res = server.settings_change({"bot": "v4", "mode": "paper"}, apply=False, ip="t")
check("check never sends", res["ok"] and len(sent) == 1)

# 5. today's line: points from the bots' books + the AngelOne account, kept in a file per day
tmp = tempfile.mkdtemp()
ld.STATE_DIR = tmp
ld.account_pnl = lambda: (1234.5, 2)
books = {"adaptive": {"mode": "Live", "today": 800.0}, "v4": {"mode": "Live", "today": -300.0},
         "etf": {"mode": "Paper", "today": 50.0}}
calls = []


def fake_books(day, fresh=False):
    calls.append(fresh)
    return books


s = ld.Sampler(fake_books, holidays=["2026-12-25"])
t = dt.datetime(2026, 12, 9, 10, 1, tzinfo=ld.IST)
p = s.sample_once(t)
check("point: live = sum of live bots, paper apart", p["live"] == 500.0 and p["paper"] == 50.0 and p["account"] == 1234.5, p)
check("sampler asks for fresh books", calls == [True])
s.sample_once(t.replace(second=40))
s.sample_once(t.replace(minute=2))
pts = ld.read_day(t.date())
check("one point per minute, saved to the day file", [x["t"] for x in pts] == ["10:01", "10:02"], pts)
ld.account_pnl = lambda: (None, None)
p = s.sample_once(t.replace(minute=3))
check("no AngelOne session: account blank, bots still drawn", p["account"] is None and p["live"] == 500.0)
check("session hours", ld.in_session(t) and not ld.in_session(t.replace(hour=9, minute=10))
      and not ld.in_session(t.replace(hour=15, minute=50)) and not ld.in_session(dt.datetime(2026, 12, 12, 11, 0, tzinfo=ld.IST))
      and not ld.in_session(dt.datetime(2026, 12, 25, 11, 0, tzinfo=ld.IST), {"2026-12-25"}))

# 6. the account reader never logs in: no saved session -> nothing, and no login call made
import importlib  # noqa: E402
ld2 = importlib.reload(ld)
import ao_session  # noqa: E402
logins = []
orig = (ao_session.read_session, getattr(ao_session, "_login", None))
ao_session.read_session = lambda: None
ao_session._login = lambda *a, **k: logins.append(1)
check("no saved session: no reading, no login", ld2.account_pnl() == (None, None) and not logins)


class FakeSmart:
    def position(self):
        return {"status": True, "data": [{"pnl": "1500.5", "netqty": "-65"}, {"realised": "-200", "unrealised": "0", "netqty": "0"}]}


ao_session.read_session = lambda: {"jwt": "x"}
ao_session._attach = lambda sess, timeout: FakeSmart()
check("account P&L = sum of positions, open count", ld2.account_pnl() == (1300.5, 1) and not logins)
ao_session.read_session = orig[0]

# P&L history: every day kept, finished days gzipped, bars at any timeframe
hd = tempfile.mkdtemp(prefix="dash_hist_")
ld.STATE_DIR, ld._CACHE = hd, {}
d0 = dt.date(2026, 12, 8)
for k, day in enumerate([d0, d0 + dt.timedelta(days=1), d0 + dt.timedelta(days=2)]):
    pts = [{"t": f"{(555 + i) // 60:02d}:{(555 + i) % 60:02d}", "account": float(i - 100 * k), "live": float(2 * i),
            "bots": {"v4": float(i)}} for i in range(391)]
    ld._write_day(day, pts)
today = d0 + dt.timedelta(days=2)
check("finished days gzipped, today left plain", ld.compact_old(today) == 2 and
      sorted(os.listdir(hd)) == ["dash_pnl_20261208.json.gz", "dash_pnl_20261209.json.gz", "dash_pnl_20261210.json"])
check("gzipped day reads back", len(ld.read_day(d0)) == 391 and ld.read_day(d0)[5]["t"] == "09:20")
check("packing twice does nothing", ld.compact_old(today) == 0)
h = ld.history(d0, today, "5m", today)
b0, b1 = h["bars"][0], h["bars"][1]
check("5m bars: 79 a day, start 9:15", len(h["bars"]) == 3 * 79 and b0["t"] == "09:15" and b1["t"] == "09:20", len(h["bars"]))
check("5m OHLC; next bar opens at last close", b0["account"] == [0.0, 4.0, 0.0, 4.0] and b1["account"] == [4.0, 9.0, 4.0, 9.0],
      (b0["account"], b1["account"]))
h1 = ld.history(d0, today, "1h", today)
check("1h bars start 9:15, 10:15 ... 15:15", [b["t"] for b in h1["bars"] if b["d"] == "2026-12-08"] ==
      ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"])
hD = ld.history(d0, today, "1D", today)
check("1D = one bar a day, close = 3:45 value", len(hD["bars"]) == 3 and hD["bars"][1]["account"][3] == 290.0
      and hD["bars"][1]["last_t"] == "15:45", hD["bars"][1])
check("range filter", ld.history(today, today, "1D", today)["days"] == 1)
try:
    ld.history(d0, today, "7m", today)
    check("bad timeframe refused", False)
except ValueError:
    check("bad timeframe refused", True)
ld.MAX_BARS, keep = 500, ld.MAX_BARS
h = ld.history(d0, today, "1m", today)
check("too many bars: newest days kept, flagged", h["truncated"] and h["bars"][-1]["d"] == "2026-12-10" and len(h["bars"]) <= 500)
ld.MAX_BARS = keep
check("disk size reported", 0 < h["bytes_on_disk"] < 200000, h["bytes_on_disk"])

# bot health: says "bad" only when it is clear
mon = dt.datetime(2026, 12, 21, 11, 0, tzinfo=ld.IST)
def health(now=mon, start="09:12", days=(0, 1, 2, 3, 4), hol=(), running=False, ago=None, legs=0, crashed=False):
    last = None if ago is None else now - dt.timedelta(minutes=ago)
    return ld.judge(now, start, days, hol, running, last, legs, crashed)[0]
check("running process is ok", health(running=True) == "ok")
check("wrote recently, not running (between cron runs) is ok", health(ago=4) == "ok")
check("nothing since its start is bad", health() == "bad" and health(ago=24 * 60) == "bad")
check("before start + grace it is waiting", health(now=mon.replace(hour=9, minute=20)) == "wait")
check("open legs, process gone and quiet is bad", health(ago=40, legs=2) == "bad")
check("... but running with open legs is ok", health(running=True, ago=40, legs=2) == "ok")
check("... and quiet with no open legs is ok (day done)", health(ago=40) == "ok")
check("crashed last run is bad", health(ago=2, crashed=True) == "bad")
check("weekend, holiday, off-day: no run", health(now=mon + dt.timedelta(days=5)) == "off"
      and health(hol=["2026-12-21"]) == "off" and health(days=(1,)) == "off")
with tempfile.TemporaryDirectory() as tmp:
    log = os.path.join(tmp, "x.log")
    open(log, "w").write("Traceback (most recent call last):\n  File\nModuleNotFoundError: No module named 'x'\n")
    check("log ending in an exception is a crash", ld.ends_in_error(log))
    open(log, "a").write("09:20 all fine\n")
    check("... not once a later line follows", not ld.ends_in_error(log))
    got = ld.bot_health({}, (), mon, tmp)
    check("every bot has a health entry", set(got) == set(ld.BOT_BY_ID), sorted(got))

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
