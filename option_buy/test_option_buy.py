#!/usr/bin/env python3
"""Offline tests for option_buy_bot.py (no AngelOne login, no orders, no Telegram, no Google Sheet).

    python3 option_buy/test_option_buy.py

Covers: candle building (3/5-min slots from 09:15, OHLC and closes-only), yesterday's pivots, the exit levels of
each strategy (SL, 30% trail after +30%, 15% step trail, +25% lock after +50%, +50% target), the option pick
(premium nearest the target), a real signal from a synthetic NIFTY rally through the indicators, a full PAPER day
(signal -> buy -> SL / time exit, one trade a day for ce3, export file, sheet rows), the ce5 expiry-day skip, a
late signal skipped, the strategy-mix switch (OFF = no new buys, an open buy still exits), and the LIVE order path
(INTRADAY buy, exit sized from the strategy's own quantity net of the other bots' legs).
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="ob_test_")
os.environ.update(OB_STATE_DIR=os.path.join(TMP, "st"), OB_SHARED_STATE_DIR=os.path.join(TMP, "shared"),
                  OB_POLL_SECS="5", AO_MIN_CALL_GAP="0", AO_SHARED_SESSION="0",
                  OB_CE3_PAPER_MODE="1", OB_PE3_PAPER_MODE="1", OB_CE5_PAPER_MODE="1",
                  MIX12_CONFIG_ENV=os.path.join(TMP, "config.env"))
for k in ("GSHEET_ID_V2", "OB_GSHEET_ID", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LIVE_LEDGER_SHEET_ID", "MIX12_ON"):
    os.environ[k] = ""
os.environ["LIVE_LEDGER_OFF"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import option_buy_bot as B  # noqa: E402
import angelone_broker as ab  # noqa: E402
from mix12 import mix12  # noqa: E402

IST = B.IST
SENT = []
B.tg = lambda text, loud=None: SENT.append(text)
ab.time.sleep = lambda s: None
ab.HERE = TMP

THU = dt.date(2026, 12, 10)       # expiry Tue 15 Dec
MON = dt.date(2026, 12, 14)       # calendar day before expiry (ce5 skips)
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


def bar(day, m, c, o=None, h=None, l=None):
    o = c if o is None else o
    return {"t": t(day, B.hm(m)), "o": o, "h": max(o, c) if h is None else h, "l": min(o, c) if l is None else l, "c": c}


def rally_bars(day):
    """3 flat days 25950-26050, then `day`: flat to 10:00, then a steady rally +250 points to 11:00, flat after."""
    out = []
    d0 = day - dt.timedelta(days=7)
    k = 0
    while d0 < day:
        if d0.weekday() < 5:
            for m in range(555, 930):
                c = 26000 + 50 * ((m + k) % 40 - 20) / 20.0
                out.append(bar(d0, m, c))
            k += 7
        d0 += dt.timedelta(days=1)
    for m in range(555, 930):
        if m < 600:
            c = 26000 + 5 * ((m % 6) - 3)
        elif m <= 660:
            c = 26000 + (m - 600) * 250 / 60.0
        else:
            c = 26250 - 40 * (((m - 660) % 30) / 30.0)     # drifts sideways after the rally
        out.append(bar(day, m, c))
    return out


class FakeBroker:
    def __init__(self, day, bars, live=False):
        self.day, self.bars, self.now = day, bars, t(day, "09:00")
        self.orders, self.held = [], {}
        self.live = live
        self.opt_px = {}             # token -> fixed price override

    def spot_at(self):
        m = self.now.hour * 60 + self.now.minute
        today = [b for b in self.bars if b["t"].date() == self.day and b["t"].hour * 60 + b["t"].minute <= m]
        return today[-1]["c"] if today else 26000.0

    def price(self, token):
        if token in self.opt_px:
            return self.opt_px[token]
        k, opt = float(token[:-2]), token[-2:]
        intr = max(0.0, self.spot_at() - k) if opt == "CE" else max(0.0, k - self.spot_at())
        return round(intr + 120.0 * (0.985 ** (abs(self.spot_at() - k) / 50.0)), 2)

    def candles(self, exch, token, interval, start, end):
        return [b for b in self.bars if start <= b["t"] and b["t"] + dt.timedelta(minutes=1) <= end]

    def ltp(self, exch, tokens):
        return {str(x): (self.spot_at() if str(x) == B.SPOT_TOKEN else self.price(str(x))) for x in tokens}

    def full(self, exch, token):
        p = self.price(str(token))
        return {"ltp": p, "bid": round(p * 0.995, 2), "ask": round(p * 1.005, 2)}

    def funds(self):
        return 500000.0

    def trade(self, exch, symbol, token, side, qty):
        self.orders.append((self.now.strftime("%H:%M:%S"), side, symbol, qty))
        self.held[token] = self.held.get(token, 0) + (qty if side == "BUY" else -qty)
        return self.price(token), qty, ""

    def positions(self, exch):
        return dict(self.held)


class FakeSheet:
    def __init__(self):
        self.rows = {}

    def upsert(self, title, head, row):
        self.rows.setdefault(title, {})[row[0]] = row


def reset():
    import shutil
    for d in ("st", "shared"):
        shutil.rmtree(os.path.join(TMP, d), ignore_errors=True)
    for sid in B.STRATS:
        B.STRATS[sid].update(paper=True, mode="PAPER", enabled=True)
    with open(os.path.join(TMP, "config.env"), "w") as f:
        f.write("")
    SENT.clear()


def run_day(bot, br, day, start="09:14", end="15:30", step=1):
    now = t(day, start)
    while now <= t(day, end):
        br.now = now
        bot.step(now)
        now += dt.timedelta(minutes=step)


class Pure(unittest.TestCase):
    def test_candles(self):
        bars = [bar(THU, m, 100 + m - 555, o=99 + m - 555, h=101 + m - 555, l=98 + m - 555) for m in range(555, 561)]
        c3 = B.build_candles(bars, 3, "ohlc")
        self.assertEqual([x["close_min"] for x in c3], [558, 561])
        self.assertEqual((c3[0]["o"], c3[0]["h"], c3[0]["l"], c3[0]["c"]), (99, 103, 98, 102))
        cc = B.build_candles(bars, 3, "close")
        self.assertEqual((cc[0]["o"], cc[0]["h"], cc[0]["l"], cc[0]["c"]), (100, 102, 100, 102))
        self.assertEqual(cc[1]["o"], 102)            # previous close, same day
        c5 = B.build_candles(bars, 5, "close")
        self.assertEqual([x["close_min"] for x in c5], [560, 565])

    def test_pivots(self):
        prev = dt.date(2026, 12, 9)
        bars = [bar(prev, 555, 100, h=110, l=90), bar(prev, 929, 105), bar(THU, 555, 104)]
        pp, r1, s1 = B.day_pivots(bars, "ohlc")[THU]
        self.assertAlmostEqual(pp, (110 + 90 + 105) / 3)
        self.assertAlmostEqual(r1, 2 * pp - 90)
        pp2, _, _ = B.day_pivots(bars, "close")[THU]
        self.assertAlmostEqual(pp2, (105 + 100 + 105) / 3)     # closes only
        self.assertNotIn(prev, B.day_pivots(bars, "ohlc"))

    def test_exit_levels(self):
        ce3, pe3, ce5 = B.STRATS["ce3"], B.STRATS["pe3"], B.STRATS["ce5"]
        self.assertAlmostEqual(B.exit_level(ce3, 100, 100), 85)
        self.assertAlmostEqual(B.exit_level(ce3, 100, 129), 85)          # trail only from +30%
        self.assertAlmostEqual(B.exit_level(ce3, 100, 150), 105)         # 30% below the high
        self.assertAlmostEqual(B.exit_level(pe3, 100, 114), 70)
        self.assertAlmostEqual(B.exit_level(pe3, 100, 115), 85)          # +15% -> SL up 15%
        self.assertAlmostEqual(B.exit_level(pe3, 100, 131), 100)         # +30% -> SL up 30%
        self.assertAlmostEqual(B.exit_level(ce5, 100, 149), 85)
        self.assertAlmostEqual(B.exit_level(ce5, 100, 150), 125)         # lock +25% at +50%
        tr = {"entry": 100.0}
        self.assertEqual(B.exit_reason(pe3, tr, 151), "TARGET +50%")
        tr = {"entry": 100.0}
        self.assertTrue(B.exit_reason(ce3, tr, 84.9).startswith("SL"))
        tr = {"entry": 100.0}
        self.assertIsNone(B.exit_reason(ce5, tr, 160))
        self.assertTrue(B.exit_reason(ce5, tr, 124).startswith("PROFIT SL"))

    def test_pick(self):
        self.assertEqual(B.nearest_premium({26000: 260, 26050: 240, 26100: 200}, 250), (26000, 260))   # tie -> lower
        self.assertEqual(B.nearest_premium({26000: 0, 26050: 190}, 200), (26050, 190))
        self.assertIsNone(B.nearest_premium({}, 250))

    def test_rally_gives_ce_signals(self):
        bars = rally_bars(THU)
        for sid in ("ce3", "ce5"):
            s = B.STRATS[sid]
            ev = B.evaluate(s, B.build_candles(bars, s["tf"], s["src"]), B.day_pivots(bars, s["src"]))
            hits = [x["close_min"] for x in ev if x["d"] == THU and x["entry"]]
            self.assertTrue(hits, sid)
            self.assertTrue(all(600 < m <= 670 for m in hits), (sid, hits))
        s = B.STRATS["pe3"]
        ev = B.evaluate(s, B.build_candles(bars, 3, "close"), B.day_pivots(bars, "close"))
        self.assertFalse([x for x in ev if x["d"] == THU and x["entry"]])


class PaperDay(unittest.TestCase):
    def setUp(self):
        reset()

    def test_rally_day(self):
        br = FakeBroker(THU, rally_bars(THU))
        sh = FakeSheet()
        bot = B.Bot(br, sh, master_loader=master)
        run_day(bot, br, THU)
        ce3 = bot.st["ce3"]["closed"]
        self.assertEqual(len(ce3), 1)                              # one trade a day
        self.assertTrue(ce3[0]["reason"].startswith("TIME 15:15"))
        self.assertGreater(ce3[0]["exit"], ce3[0]["entry"])
        self.assertEqual(ce3[0]["qty"], 130)
        self.assertTrue(bot.st["ce5"]["closed"])
        self.assertFalse(bot.st["pe3"]["closed"])
        self.assertIn("OB_Trades", sh.rows)
        self.assertTrue(any(k.endswith(" ce3") for k in sh.rows["OB_Daily"]))
        with open(os.path.join(TMP, "shared", "ob_ce3_20261210.json")) as f:
            ex = json.load(f)
        self.assertEqual(ex["legs"], [])
        self.assertTrue(ex["paper"])
        self.assertGreater(ex["realized_pnl"], 0)
        self.assertTrue(any("BOUGHT" in m for m in SENT))

    def test_sl_and_ce5_reentry(self):
        br = FakeBroker(THU, rally_bars(THU))
        bot = B.Bot(br, FakeSheet(), master_loader=master, strategies=["ce5"])
        now = t(THU, "09:14")
        crashed = False
        while now <= t(THU, "15:30"):
            br.now = now
            tr = bot.st["ce5"]["trade"]
            if tr and not crashed:
                br.opt_px[tr["token"]] = round(tr["entry"] * 0.8, 2)      # premium falls 20%: SL 15%
                crashed = True
            elif crashed and not tr:
                br.opt_px.clear()
            bot.step(now)
            now += dt.timedelta(minutes=1)
        c = bot.st["ce5"]["closed"]
        self.assertTrue(c[0]["reason"].startswith("SL"))
        self.assertGreaterEqual(len(c), 2)                         # re-entry on a later signal candle

    def test_ce5_skips_day_before_expiry(self):
        br = FakeBroker(MON, rally_bars(MON))
        bot = B.Bot(br, FakeSheet(), master_loader=master, strategies=["ce5"])
        run_day(bot, br, MON)
        self.assertFalse(bot.st["ce5"]["closed"])
        self.assertIn("expiry day", bot.st["ce5"]["days"][MON.isoformat()]["note"])

    def test_late_start_skips_old_signals(self):
        br = FakeBroker(THU, rally_bars(THU))
        bot = B.Bot(br, FakeSheet(), master_loader=master, strategies=["ce3"])
        run_day(bot, br, THU, start="11:30")
        self.assertFalse(bot.st["ce3"]["closed"])

    def test_mix_off_blocks_entries(self):
        with open(os.path.join(TMP, "config.env"), "w") as f:
            f.write("MIX12_ON=0\n")
        self.assertTrue(mix12.paused("ob_ce3"))
        self.assertIsNone(mix12.paused("adaptive"))
        br = FakeBroker(THU, rally_bars(THU))
        bot = B.Bot(br, FakeSheet(), master_loader=master)
        run_day(bot, br, THU)
        self.assertFalse(any(bot.st[s]["closed"] for s in B.STRATS))
        self.assertTrue(any("switched OFF" in m for m in SENT))

    def test_mix_off_after_buy_still_exits(self):
        br = FakeBroker(THU, rally_bars(THU))
        bot = B.Bot(br, FakeSheet(), master_loader=master, strategies=["ce3"])
        now = t(THU, "09:14")
        while now <= t(THU, "15:30"):
            br.now = now
            if bot.st["ce3"]["trade"]:
                with open(os.path.join(TMP, "config.env"), "w") as f:
                    f.write("MIX12_ON=0\n")
            bot.step(now)
            now += dt.timedelta(minutes=1)
        self.assertEqual(len(bot.st["ce3"]["closed"]), 1)


class Live(unittest.TestCase):
    def setUp(self):
        reset()
        B.STRATS["ce3"].update(paper=False, mode="LIVE")

    def tearDown(self):
        B.STRATS["ce3"].update(paper=True, mode="PAPER")

    def test_live_orders_net_of_others(self):
        br = FakeBroker(THU, rally_bars(THU), live=True)
        bot = B.Bot(br, FakeSheet(), master_loader=master, strategies=["ce3"])
        now = t(THU, "09:14")
        other_written = False
        while now <= t(THU, "15:30"):
            br.now = now
            tr = bot.st["ce3"]["trade"]
            if tr and not other_written:
                # another intraday bot (ORB, live) holds 65 of the same token: AngelOne net = 130 + 65
                br.held[tr["token"]] += 65
                os.makedirs(os.path.join(TMP, "shared"), exist_ok=True)
                json.dump({"paper": False, "exch": "NFO", "legs": [{"token": tr["token"], "side": "BUY", "qty": 65,
                                                                    "active": True}]},
                          open(os.path.join(TMP, "shared", "orb_retest_20261210.json"), "w"))
                other_written = True
            bot.step(now)
            now += dt.timedelta(minutes=1)
        sides = [(o[1], o[3]) for o in br.orders]
        self.assertEqual(sides, [("BUY", 130), ("SELL", 130)])
        self.assertEqual(list(br.held.values()), [65])               # the other bot's 65 untouched


class RefusedCandles(unittest.TestCase):
    """21 Dec 2026: AngelOne refused getCandleData ('exceeding access rate') several times after 09:16 and the
    day-end check said CE 3-min / CE 5-min 'did not run'."""

    def setUp(self):
        reset()

    class Refusing(FakeBroker):
        def __init__(self, day, bars, refuse_until, refuse_history_only=False):
            super().__init__(day, bars)
            self.refuse_until, self.history_only, self.calls = refuse_until, refuse_history_only, []

        def candles(self, exch, token, interval, start, end):
            self.calls.append(self.now)
            hist = start.date() < self.day
            if self.now < self.refuse_until and (hist or not self.history_only):
                return []
            return super().candles(exch, token, interval, start, end)

    def run_secs(self, bot, br, day, start, end, every=10):
        now = t(day, start)
        while now <= t(day, end):
            br.now = now
            bot.step(now)
            now += dt.timedelta(seconds=every)

    def test_quiet_day_is_still_a_day_that_ran(self):
        bars = [b for b in rally_bars(THU) if b["t"].date() != THU]
        bars += [bar(THU, m, 26000 + 3 * ((m % 4) - 2)) for m in range(555, 930)]
        br = FakeBroker(THU, bars)
        bot = B.Bot(br, FakeSheet(), master_loader=master)
        run_day(bot, br, THU)
        for sid in B.STRATS:
            self.assertIn(THU.isoformat(), bot.st[sid]["days"], sid)     # no false 'did not run today'

    def test_refusals_filled_from_ltp_and_day_still_trades(self):
        br = self.Refusing(THU, rally_bars(THU), refuse_until=t(THU, "10:20"))
        bot = B.Bot(br, FakeSheet(), master_loader=master)
        self.run_secs(bot, br, THU, "09:14", "15:30")
        for sid in B.STRATS:
            self.assertGreater(bot.st[sid]["days"][THU.isoformat()].get("candle_fails", 0), 0)
        self.assertFalse(bot.ltp_minutes)                         # LTP-filled minutes replaced by real candles
        self.assertTrue(bot.st["ce3"]["closed"] or bot.st["ce5"]["closed"])   # the rally after 10:20 traded
        # backoff: at most one candle call per 10 s while refused (not one per step)
        refused = [c for c in br.calls if c < t(THU, "10:20") and c >= t(THU, "09:15")]
        self.assertLessEqual(len(refused), (65 * 60) // 10 + 1)

    def test_no_entries_until_history_loaded(self):
        br = self.Refusing(THU, rally_bars(THU), refuse_until=t(THU, "10:30"), refuse_history_only=True)
        bot = B.Bot(br, FakeSheet(), master_loader=master)
        self.run_secs(bot, br, THU, "09:14", "15:30")
        opened = [c for sid in B.STRATS for c in bot.st[sid]["closed"]]
        self.assertTrue(all(c["opened_at"][11:16] >= "10:30" for c in opened), [c["opened_at"] for c in opened])
        self.assertEqual(bot.history_loaded, THU)
        self.assertIn("history late", bot.st["ce3"]["days"][THU.isoformat()]["note"])

    def test_calls_per_minute_on_a_normal_day(self):
        br = self.Refusing(THU, rally_bars(THU), refuse_until=t(THU, "09:00"))
        bot = B.Bot(br, FakeSheet(), master_loader=master)
        self.run_secs(bot, br, THU, "09:14", "15:30", every=5)
        mins_ = (15 * 60 + 30) - (9 * 60 + 15)
        self.assertLessEqual(len(br.calls), mins_ * 2)            # was up to 12 a minute with a buy open


if __name__ == "__main__":
    unittest.main(verbosity=2)
