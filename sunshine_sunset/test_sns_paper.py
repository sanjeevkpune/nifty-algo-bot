"""Offline tests for sns_paper.py: a simulated clock and a fake AngelOne (no login, Telegram or Google access).

    python3 sunshine_sunset/test_sns_paper.py
"""
import datetime as dt
import os
import sys
import tempfile
import types

TMP = tempfile.mkdtemp()
os.environ.update(PM_GATE="0", SNS_STATE_DIR=TMP, GSHEET_ID_V2="", LIVE_LEDGER_OFF="1", LIVE_LEDGER_SHEET_ID="", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="", SNS_GSHEET_ID="", SNS_LOTS="5", SNS_POLL_SECS="3")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sns_paper as P  # noqa: E402

SENT = []
sys.modules["notify"] = types.SimpleNamespace(send=lambda tag, msg, **k: SENT.append(msg) or True)


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False


class Clock:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += dt.timedelta(seconds=max(s, 0.5))


def contracts(index, expiry, spot, step, lot):
    rows = []
    for k in range(-60, 61):
        strike = round(spot / step) * step + k * step
        for opt in ("CE", "PE"):
            rows.append({"symbol": f"{index}{expiry:%d%b%y}{int(strike)}{opt}".upper(), "token": f"{opt}{int(strike)}",
                         "strike": float(strike), "opt": opt, "expiry": expiry.isoformat(), "lot": lot})
    return rows


class FakeBroker:
    """Option price = max(intrinsic, 0) + time value that falls with distance; `shock(t)` adds a move to spot."""

    def __init__(self, clock, spot, spot_token, move=lambda t: 0.0, fail_tokens=()):
        self.clock, self.spot0, self.spot_token, self.move = clock, spot, spot_token, move
        self.smart = None
        self.fail_tokens = set(fail_tokens)
        self.margin_calls = []

    def login(self):
        self.smart = "fake"

    def spot(self):
        return self.spot0 + self.move(self.clock.now())

    def price(self, token):
        if token in self.fail_tokens:
            return None
        if token == self.spot_token:
            return self.spot()
        opt, k = token[:2], float(token[2:])
        s = self.spot()
        intrinsic = max(0.0, s - k) if opt == "CE" else max(0.0, k - s)
        tv = 120.0 * 0.985 ** abs(s - k) * (1 if abs(s - k) < 2000 else 0) + 0.05
        return round(intrinsic + tv, 2)

    def ltp(self, req):
        out = {}
        for toks in req.values():
            for t in toks:
                p = self.price(str(t))
                if p:
                    out[str(t)] = p
        return out

    def quote(self, exch, token):
        p = self.price(str(token))
        return {"ltp": p, "bid": round(p - 0.05, 2), "ask": round(p + 0.05, 2)} if p else {}

    def margin(self, positions):
        self.margin_calls.append(positions)
        return 98765.0 if len(positions) == 4 else 456789.0


def run_day(day, index, spot, step, lot, move=lambda t: 0.0, expiry=None, fail_tokens=(), start="09:05"):
    expiry = expiry or day
    clock = Clock(P.at(day, start))
    P.now_ist, P.sleep = clock.now, clock.sleep
    cfg = P.INDICES[index]
    br = FakeBroker(clock, spot, cfg["spot_token"], move, fail_tokens)
    loader = lambda idx, today: contracts(idx, expiry, spot, step, lot)
    SENT.clear()
    rc = P.run(today=day, broker=br, sheet=None, contracts_loader=loader)
    st = P.Day(day, br, None).load()
    return rc, st, br, clock


# 1. NIFTY Tuesday expiry day, quiet market: both sessions traded, hedges first and confirmed, time exits
tue = dt.date(2026, 12, 1)
rc, st, br, clock = run_day(tue, "NIFTY", 26000, 50, 65)
check(rc == 0 and st["index"] == "NIFTY" and st["dte"] == 0 and st["qty"] == 325, "NIFTY Tue: expiry day, 5 lots x 65")
am, pm = st["sessions"]["AM"], st["sessions"]["PM"]
check(am["status"] == "CLOSED" and pm["status"] == "CLOSED", "both sessions traded and closed")
check(am["hedged_at"] <= am["entered_at"] and am["hedged_at"].startswith("09:21") and am["entered_at"].startswith("09:22"),
      f"AM hedges confirmed {am['hedged_at']} before straddle sold {am['entered_at']}")
check(pm["hedged_at"].startswith("14:26") and pm["entered_at"].startswith("14:27"), "PM hedges 14:26, sell 14:27")
check(am["legs"]["SCE"]["exit_at"].startswith("10:16") and pm["legs"]["SPE"]["exit_at"].startswith("15:20"),
      "NIFTY exits 10:16 and 15:20")
check(all(l["reason"] == "TIME EXIT" for l in am["legs"].values()), "quiet day: all legs closed at exit time")
h = am["legs"]["HCE"]
check(h["entry"] <= 5.06 and h["strike"] > am["atm"], f"CE hedge OTM at <= Rs5 ({h['symbol']} @ {h['entry']})")
check(am["margin"] == 98765.0 and am["margin_naked"] == 456789.0 and am["margin_src"] == "AngelOne API",
      "margin from AngelOne API recorded (with and without hedges)")
check(len(br.margin_calls[0]) == 4 and all(p[2] == 325 for p in br.margin_calls[0]), "margin asked for all 4 legs at 325 qty")
row = P.trade_row(st, "AM", am)
check(len(row) == len(P.TRADE_HEAD) and row[P.TRADE_HEAD.index("Margin required ₹ (with hedges)")] == 98765.0,
      "sheet row has the margin column")
check(any("Hedges bought and confirmed" in m for m in SENT) and any("day done" in m for m in SENT), "Telegram sent")

# 2. NIFTY Monday (day before expiry), spot jumps 250 at 09:40: CE hits 50% SL, PE stays on
mon = dt.date(2026, 11, 30)
jump = lambda t: 250.0 if t >= P.at(mon, "09:40") and t < P.at(mon, "11:00") else 0.0
rc, st, br, clock = run_day(mon, "NIFTY", 26000, 50, 65, move=jump, expiry=tue)
am = st["sessions"]["AM"]
check(st["dte"] == 1, "Monday before Tuesday expiry = 1 DTE, traded")
check(am["legs"]["SCE"]["reason"] == "SL 50%" and am["legs"]["SCE"]["exit_at"].startswith("09:40"), "CE stopped at 09:40")
check(am["legs"]["HCE"]["reason"] == "CE short stopped" and am["legs"]["HCE"]["exit_at"].startswith("09:40"),
      "CE hedge sold as soon as the CE short is stopped (8 Dec 2026)")
check(am["legs"]["SPE"]["reason"] == "TIME EXIT" and am["legs"]["HPE"]["reason"] == "TIME EXIT",
      "PE short and PE hedge stay on until 10:16")
check(any("Hedge " + am["legs"]["HCE"]["symbol"] + " sold" in m for m in SENT), "Telegram says the CE hedge was sold")

# 3. Wednesday with SENSEX expiry next Thursday + 1 week -> no trade (expiry too far)
wed = dt.date(2026, 12, 2)
rc, st, br, clock = run_day(wed, "SENSEX", 85000, 100, 20, expiry=dt.date(2026, 12, 10))
check(st["status"] == "NO TRADE" and br.smart is None, "expiry 2+ days away: no trade, no login")

# 4. SENSEX Thursday: market falls 400 slowly in the morning -> both shorts lose? use small drift so the day profits,
#    then the trail. Straddle decays while spot is flat; then spot moves 250 at 10:00 to trigger the trail.
thu = dt.date(2026, 12, 3)
br_decay = {}


def sensex_move(t):
    return 0.0 if t < P.at(thu, "10:00") else 260.0


rc, st, br, clock = run_day(thu, "SENSEX", 85000, 100, 20, move=sensex_move)
check(st["sessions"]["AM"]["legs"]["SCE"]["exit_at"] is not None, "SENSEX AM traded")
check(st["sessions"]["AM"]["hedged_at"].startswith("09:21") and st["sessions"]["PM"]["entered_at"].startswith("13:35"),
      "SENSEX times 09:21/09:22 and 13:35")
check(st["sessions"]["AM"]["legs"]["SCE"]["exit_at"] <= "10:30:00", "SENSEX AM exit by 10:30")

# 5. Trail maths per lot (5 lots): starts at 10,000 with 3,750 locked, +50 per 100
tr = P.INDICES["SENSEX"]["trail"]
check(P.trail_lock(9999, tr, 5) is None and P.trail_lock(10000, tr, 5) == 3750 and P.trail_lock(10199, tr, 5) == 3800
      and P.trail_lock(10200, tr, 5) == 3850, "trailing lock 10k->3,750, +Rs50 per Rs100")

# 6. Trail hit closes everything and the afternoon is not traded
day = P.Day(thu, None, None)
day.st = {"index": "SENSEX", "exch": "BFO", "lots": 5, "qty": 100,
          "sessions": {"AM": {"legs": {"SCE": {"side": "SELL", "qty": 100, "entry": 300.0, "last": 190.0}}}},
          "trail": {"peak": 0.0, "lock": None, "hit": False}}
P.tg = lambda *a, **k: None
check(day.check_trail(tr) is False and day.st["trail"]["lock"] == 4250, "profit 11,000 -> lock 4,250")
day.st["sessions"]["AM"]["legs"]["SCE"]["last"] = 261.0
check(day.check_trail(tr) is True and day.st["trail"]["hit"], "profit back to 3,900 (<= 4,250) -> trail hit")

# 7. A hedge that cannot be filled: straddle NOT sold, the other hedge sold back
P.tg = lambda *a, **k: SENT.append(a[0])
tue2 = dt.date(2026, 12, 8)
fail = [f"PE{k}" for k in range(20000, 32000, 50)]           # no put prices at all
rc, st, br, clock = run_day(tue2, "NIFTY", 26000, 50, 65, fail_tokens=fail)
am = st["sessions"]["AM"]
check(am["status"] == "SKIPPED" and "SCE" not in am["legs"], f"no PE hedge -> straddle not sold ({am['note'][:70]})")

# 8. Restart after a crash: state resumes an OPEN session instead of re-entering
clock = Clock(P.at(tue, "09:30"))
P.now_ist, P.sleep = clock.now, clock.sleep
import json  # noqa: E402
p = os.path.join(TMP, f"sns_{tue:%Y%m%d}.json")
with open(p) as f:
    st = json.load(f)
st["done"] = False
st["sessions"]["AM"]["status"] = "OPEN"
for l in st["sessions"]["AM"]["legs"].values():
    l.update(exit=None, exit_at=None, reason=None)
st["sessions"]["PM"].update(status="WAIT", legs={})
with open(p, "w") as f:
    json.dump(st, f)
br = FakeBroker(clock, 26000, "99926000")
P.run(today=tue, broker=br, sheet=None, contracts_loader=lambda i, d: contracts(i, tue, 26000, 50, 65))
st = P.Day(tue, br, None).load()
check(st["sessions"]["AM"]["entered_at"].startswith("09:22") and st["sessions"]["AM"]["status"] == "CLOSED",
      "restart at 09:30 resumes the open morning straddle (not re-sold)")

# 9. Late start: bot first runs at 09:40 -> morning skipped, afternoon traded
tue3 = dt.date(2026, 12, 15)
rc, st, br, clock = run_day(tue3, "NIFTY", 26000, 50, 65, start="09:40")
check(st["sessions"]["AM"]["status"] == "SKIPPED" and st["sessions"]["PM"]["status"] == "CLOSED", "late start skips AM only")

# 10. Friday / holiday do nothing
check(P.run(today=dt.date(2026, 12, 4), broker=FakeBroker(clock, 1, "x"), sheet=None) == 0, "Friday: nothing")

# 11. Index price unavailable: spot from put-call parity, straddle still at the right ATM
tue4 = dt.date(2026, 12, 22)
rc, st, br, clock = run_day(tue4, "NIFTY", 26010, 50, 65, fail_tokens=["99926000"])
check(st["sessions"]["AM"]["atm"] == 26000 and abs(st["sessions"]["AM"]["spot"] - 26010) < 1,
      f"no index price: spot {st['sessions']['AM']['spot']} from options, ATM 26000")

print("\nALL PASSED" if not check.failed else "\nSOME TESTS FAILED")
sys.exit(1 if check.failed else 0)
