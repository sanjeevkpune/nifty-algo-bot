#!/usr/bin/env python3
"""Offline tests for orb_retest_bot.py (no AngelOne login, no orders, no Telegram, no Google Sheet).

    python3 orb_retest/test_orb_retest.py

Covers: the signal (opening range from 09:15-09:44 closes, first break, close back inside, retest on the same side
within 30 min; a reversal or a late retest = no trade), the stop rule, the delta maths for the 0.10-delta hedge,
a full PAPER day (range -> signal -> hedge bought first -> range-stop exit), the 15:24 time exit, the skip on the day
2 trading days before expiry and on event days, a late start (signal rebuilt from candles, acted on only within
3 minutes), and the LIVE order path (hedge bought before the sell, short bought back before the hedge is sold,
INTRADAY orders, a strike held by another live bot not used, only the bot's own quantity closed).
"""
import datetime as dt
import json
import math
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="orb_test_")
os.environ.update(ORB_STATE_DIR=os.path.join(TMP, "st"), ORB_SHARED_STATE_DIR=os.path.join(TMP, "shared"),
                  ORB_LOTS="3", ORB_PAPER_MODE="1", ORB_POLL_SECS="20", ORB_MACD_STATE=os.path.join(TMP, "m.json"),
                  ORB_SAHI_STATE=os.path.join(TMP, "s.json"), ORB_S45_STATE=os.path.join(TMP, "q.json"),
                  AO_MIN_CALL_GAP="0", AO_SHARED_SESSION="0")
for k in ("GSHEET_ID_V2", "ORB_GSHEET_ID", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LIVE_LEDGER_SHEET_ID"):
    os.environ[k] = ""          # blank, not pop: config.env is loaded with setdefault and would bring real values back
os.environ["LIVE_LEDGER_OFF"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import orb_retest_bot as B  # noqa: E402
import angelone_broker as ab  # noqa: E402

IST = B.IST
SENT = []
B.tg = lambda text, loud=None: SENT.append(text)
ab.time.sleep = lambda s: None
ab.HERE = TMP                     # no real Adaptive run lock / Sunshine state from this checkout

THU = dt.date(2026, 12, 10)       # expiry Tue 15 Dec -> 3 trading days
FRI = dt.date(2026, 12, 11)       # -> 2 trading days (skipped)
EXPIRY = "2026-12-15"


def t(day, hhmm, sec=0):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m, sec), tzinfo=IST)


def master(today=None):
    rows = []
    for k in range(24000, 28050, 50):
        for opt in ("CE", "PE"):
            rows.append({"name": "NIFTY", "symbol": f"NIFTY15DEC26{k}{opt}", "token": f"{k}{opt}", "exch": "NFO",
                         "strike": float(k), "opt": opt, "expiry": EXPIRY, "lot": 65})
    return {"options": rows, "futures": []}


def path_from(points):
    """{minute: close} by linear steps between (hh:mm, price) points, 09:15-15:29."""
    pts = [(B.mins(a), p) for a, p in points]
    out = {}
    for (m0, p0), (m1, p1) in zip(pts, pts[1:]):
        for m in range(m0, m1 + 1):
            out[m] = p0 + (p1 - p0) * (m - m0) / max(1, m1 - m0)
    return out


# 09:15-09:44 inside 26000-26050, break up 09:50 (26070), back inside 09:55, retest up 10:05 (26080),
# then falls below 26000 at 11:00 (stop)
UP_STOP = [("09:15", 26020), ("09:25", 26050), ("09:35", 26000), ("09:44", 26030), ("09:50", 26070), ("09:55", 26030),
           ("10:05", 26080), ("10:30", 26090), ("11:00", 25990), ("15:29", 25950)]
UP_HOLD = [("09:15", 26020), ("09:25", 26050), ("09:35", 26000), ("09:44", 26030), ("09:50", 26070), ("09:55", 26030),
           ("10:05", 26080), ("12:00", 26200), ("15:29", 26250)]


class FakeBroker:
    def __init__(self, day, path, live=False):
        self.day, self.path, self.now = day, path, t(day, "09:00")
        self.orders, self.held = [], {}
        self.live = live

    def spot_at(self, m=None):
        m = m if m is not None else self.now.hour * 60 + self.now.minute
        m = max(min(self.path), min(m, max(self.path)))
        return self.path[m]

    def price(self, token):
        k, opt = float(token[:-2]), token[-2:]
        tt = B.years_to_expiry(self.now, dt.date.fromisoformat(EXPIRY))
        return round(max(0.05, B.bs_price(self.spot_at(), k, tt, 0.12, opt)), 2)

    def candles(self, exch, token, interval, start, end):
        out = []
        for m in sorted(self.path):
            ts = dt.datetime.combine(self.day, dt.time(m // 60, m % 60), tzinfo=IST)
            if ts + dt.timedelta(minutes=1) <= end:
                out.append({"t": ts, "o": self.path[m], "h": self.path[m], "l": self.path[m], "c": self.path[m], "v": 0})
        return out

    def ltp(self, exch, tokens):
        return {str(x): (self.spot_at() if str(x) == B.SPOT_TOKEN else self.price(str(x))) for x in tokens}

    def full(self, exch, token):
        p = self.price(str(token))
        return {"ltp": p, "bid": round(p * 0.995, 2), "ask": round(p * 1.005, 2)}

    def margin(self, legs):
        return 45000.0 * 3

    def funds(self):
        return 500000.0

    def trade(self, exch, symbol, token, side, qty):
        self.orders.append((self.now.strftime("%H:%M:%S"), side, symbol, qty))
        sign = 1 if side == "BUY" else -1
        self.held[token] = self.held.get(token, 0) + sign * qty
        return self.price(token), qty, ""

    def positions(self, exch):
        return dict(self.held)


class FakeSheet:
    def __init__(self):
        self.rows = {}

    def upsert(self, title, head, row):
        self.rows.setdefault(title, {})[row[0]] = dict(zip(head, row))


def run_day(day, path, start="09:10", live=False, events=lambda d: None, broker=None, sheet=None):
    b = broker or FakeBroker(day, path_from(path), live=live)
    sh = sheet or FakeSheet()
    clock = {"now": t(day, start)}

    def now():
        b.now = clock["now"]
        return clock["now"]

    def sleep(s):
        clock["now"] += dt.timedelta(seconds=s)
    B.run(broker=b, sheet=sh, clock=now, sleep=sleep, master_loader=master, events=events)
    return b, sh, json.load(open(B.STATE_FILE))


def fresh():
    for d in (os.path.join(TMP, "st"), os.path.join(TMP, "shared")):
        if os.path.isdir(d):
            for f in os.listdir(d):
                os.remove(os.path.join(d, f))
    SENT.clear()


class Signal(unittest.TestCase):
    def closes(self, points, upto="15:29"):
        p = path_from(points)
        return [(m, c) for m, c in p.items() if m <= B.mins(upto)]

    def test_retest_up(self):
        s = B.orb_signal(self.closes(UP_STOP, "10:10"))
        self.assertEqual(s["status"], "entry")
        self.assertEqual((s["hi"], s["lo"]), (26050, 26000))
        self.assertEqual(s["entry"][1], 1)
        self.assertLessEqual(s["entry"][0] - s["first"][0], 30)

    def test_building_and_waiting(self):
        self.assertEqual(B.orb_signal(self.closes(UP_STOP, "09:40"))["status"], "building")
        self.assertEqual(B.orb_signal(self.closes(UP_STOP, "09:46"))["status"], "waiting")

    def test_reversal_is_no_trade(self):
        pts = UP_STOP[:6] + [("10:05", 25980), ("15:29", 25900)]
        s = B.orb_signal(self.closes(pts))
        self.assertEqual(s["status"], "no trade")
        self.assertIn("reversal", s["why"])

    def test_late_retest_is_no_trade(self):
        pts = UP_STOP[:6] + [("10:20", 26040), ("10:40", 26080), ("15:29", 26100)]
        s = B.orb_signal(self.closes(pts))
        self.assertEqual(s["status"], "no trade")

    def test_stop_rule(self):
        self.assertTrue(B.stop_hit(25999, 1, 26050, 26000))
        self.assertFalse(B.stop_hit(26000, 1, 26050, 26000))
        self.assertTrue(B.stop_hit(26051, -1, 26050, 26000))

    def test_delta(self):
        tt = 3 / 365
        atm = B.bs_price(26000, 26000, tt, 0.12, "CE")
        self.assertAlmostEqual(B.delta(atm, 26000, 26000, tt, "CE"), 0.5, delta=0.03)
        far = B.bs_price(26000, 25500, tt, 0.12, "PE")
        self.assertLess(abs(B.delta(far, 26000, 25500, tt, "PE")), 0.15)

    def test_dte(self):
        self.assertEqual(B.trading_dte(THU, dt.date(2026, 12, 15)), 3)
        self.assertEqual(B.trading_dte(FRI, dt.date(2026, 12, 15)), 2)
        self.assertEqual(B.trading_dte(dt.date(2026, 12, 15), dt.date(2026, 12, 15)), 0)


class PaperDay(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_stop_day(self):
        b, sh, st = run_day(THU, UP_STOP)
        self.assertIsNone(st["trade"])
        self.assertEqual(len(st["closed"]), 1)
        tr = st["closed"][0]
        self.assertEqual(tr["dir"], 1)
        self.assertTrue(tr["short"]["symbol"].endswith("PE") and tr["hedge"]["symbol"].endswith("PE"))
        self.assertEqual(tr["short"]["strike"], 26050.0)            # ATM of the spot at entry (26,060 -> 26,050)
        self.assertLess(tr["hedge"]["strike"], tr["short"]["strike"])
        self.assertAlmostEqual(tr["hedge"]["delta"], 0.10, delta=0.04)
        self.assertEqual(tr["qty"], 195)
        self.assertTrue(tr["reason"].startswith("STOP"))
        self.assertEqual(tr["signal_min"], B.mins("10:00"))        # first close above 26,050 after the close back inside
        self.assertEqual(tr["opened_at"][11:16], "10:01")
        self.assertEqual(tr["closed_at"][11:16], "10:59")          # 10:58 candle closed 25,996.67 < 26,000
        self.assertLess(B.spread_money(tr)[2], 0)
        self.assertIn("ORB-2026-12-10", sh.rows["ORB_Trades"])
        self.assertEqual(sh.rows["ORB_Trades"]["ORB-2026-12-10"]["Status"], "CLOSED")
        self.assertIn("2026-12-10", sh.rows["ORB_Daily"])
        self.assertEqual(b.orders, [])                                # paper: no orders
        ex = json.load(open(os.path.join(TMP, "shared", "orb_retest_20261210.json")))
        self.assertEqual(ex["legs"], [])
        self.assertTrue(ex["paper"])

    def test_time_exit(self):
        b, sh, st = run_day(THU, UP_HOLD)
        tr = st["closed"][0]
        self.assertEqual(tr["reason"], "TIME 15:24")
        self.assertEqual(tr["closed_at"][11:16], "15:24")
        self.assertGreater(B.spread_money(tr)[2], 0)                # spot ran away from the sold PE

    def test_dte2_skipped(self):
        b, sh, st = run_day(FRI, UP_HOLD)
        self.assertEqual(st["closed"], [])
        self.assertEqual(st["days"]["2026-12-11"]["trade"], "skipped")

    def test_event_day_skipped(self):
        b, sh, st = run_day(THU, UP_HOLD, events=lambda d: "RBI policy")
        self.assertEqual(st["closed"], [])
        self.assertIn("event", st["days"]["2026-12-10"]["note"])

    def test_late_start_within_3_min(self):
        b, sh, st = run_day(THU, UP_HOLD, start="10:03")
        self.assertEqual(len(st["closed"]), 1)

    def test_late_start_missed(self):
        b, sh, st = run_day(THU, UP_HOLD, start="10:20")
        self.assertEqual(st["closed"], [])
        self.assertEqual(st["days"]["2026-12-10"]["trade"], "missed")


class LiveDay(unittest.TestCase):
    def setUp(self):
        fresh()
        B.PAPER, B.MODE = False, "LIVE"

    def tearDown(self):
        B.PAPER, B.MODE = True, "PAPER"

    def test_order_sequence_and_busy_strike(self):
        # Lemonn v4 (live) holds the ATM PE 26050 -> the bot sells 26000 instead
        os.makedirs(os.path.join(TMP, "shared"), exist_ok=True)
        json.dump({"paper": False, "exch": "NFO", "legs": [{"token": "26050PE", "side": "SELL", "qty": 195, "active": True}]},
                  open(os.path.join(TMP, "shared", "lemonn_ao_v4_20261210.json"), "w"))
        b = FakeBroker(THU, path_from(UP_STOP), live=True)
        b.held["26050PE"] = -195                                       # v4's short at the broker
        b, sh, st = run_day(THU, UP_STOP, broker=b)
        tr = st["closed"][0]
        self.assertEqual(tr["short"]["strike"], 26000.0)
        sides = [(o[1], o[2][-7:]) for o in b.orders]
        self.assertEqual(sides[0][0], "BUY")                            # hedge first
        self.assertEqual(sides[1], ("SELL", "26000PE"))
        self.assertEqual(sides[2], ("BUY", "26000PE"))                  # short bought back first
        self.assertEqual(sides[3][0], "SELL")                           # then the hedge
        self.assertEqual(len(b.orders), 4)
        self.assertEqual(b.held["26050PE"], -195)                       # v4's leg untouched
        self.assertTrue(all(v == 0 for k, v in b.held.items() if k != "26050PE"))
        os.remove(os.path.join(TMP, "shared", "lemonn_ao_v4_20261210.json"))

    def test_others_expected_sees_this_bot(self):
        os.makedirs(os.path.join(TMP, "shared"), exist_ok=True)
        json.dump({"paper": False, "exch": "NFO", "legs": [{"token": "X1", "side": "SELL", "qty": 195, "active": True}]},
                  open(os.path.join(TMP, "shared", "orb_retest_20261210.json"), "w"))
        got = ab.others_expected(THU, "NFO", "lemonn_ao_v4", os.path.join(TMP, "shared"), root=TMP)
        self.assertEqual(got.get("X1"), -195)
        self.assertNotIn("X1", ab.others_expected(THU, "NFO", "orb_retest", os.path.join(TMP, "shared"), root=TMP))


if __name__ == "__main__":
    unittest.main(verbosity=2)
