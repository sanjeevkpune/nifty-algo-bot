#!/usr/bin/env python3
"""Offline checks of the backtest engines on tiny made-up data."""
import datetime as dt
import os
import sys
import tempfile
import unittest

try:
    import pandas as pd
    import pyarrow  # noqa: F401
except ImportError:
    print("SKIP: pandas/pyarrow not installed (the backtester runs on a PC, not on the VM)")
    sys.exit(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtester import core, options, stocks  # noqa: E402


def write_day(root, d, prices):
    """prices = {(right, time): (open, high, low, close)} on strike 24000."""
    rows = [dict(date=d, ts=f"{d} {t}:00", expiry=dt.date(2026, 1, 8), strike=24000, right=r,
                 open=o, high=h, low=low, close=c, spot=24000.0)
            for (r, t), (o, h, low, c) in prices.items()]
    p = os.path.join(root, "underlying=NIFTY", f"year={d.year}", f"month={d.month:02d}")
    os.makedirs(p, exist_ok=True)
    pd.DataFrame(rows).to_parquet(os.path.join(p, f"{d}.parquet"))


class Options(unittest.TestCase):
    def test_straddle_stop_and_time_exit(self):
        root = tempfile.mkdtemp()
        write_day(root, dt.date(2026, 1, 5), {
            ("CE", "09:20"): (100, 101, 99, 100), ("CE", "10:00"): (140, 160, 139, 155),
            ("PE", "09:20"): (100, 101, 99, 100), ("PE", "15:15"): (40, 41, 39, 40)})
        s = dict(index="NIFTY", entry="09:20", exit="15:15",
                 legs=[dict(side="sell", right=r, strike=("atm", 0), sl=0.5) for r in ("CE", "PE")])
        raw, dates = options.run(s, root)
        got = {r.right: (r.exit, r.reason) for r in raw.itertuples()}
        self.assertEqual(got, {"CE": (150, "stop loss"), "PE": (40, "exit time")})
        daily, t = options.price(raw, dates, 0)
        self.assertAlmostEqual(t["gross"].sum(), (-50 + 60) * 65)
        self.assertLess(daily.iloc[0], t["gross"].sum())

    def test_trigger_buy_carried_overnight(self):
        root = tempfile.mkdtemp()
        write_day(root, dt.date(2026, 1, 5), {("CE", "09:25"): (100, 100, 100, 100),
                                              ("CE", "11:00"): (125, 140, 124, 135)})
        write_day(root, dt.date(2026, 1, 6), {("CE", "09:15"): (150, 150, 150, 150),
                                              ("CE", "09:20"): (160, 160, 160, 160)})
        s = dict(index="NIFTY", ref_time="09:25", entry="11:00", exit="09:20", exit_next_day=True,
                 legs=[dict(side="buy", right="CE", strike=("premium", 100), trigger=1.3, sl=0.5)])
        t, _ = options.run(s, root)
        self.assertEqual((t.entry[0], t.exit[0], t.exit_date[0]), (130, 160, dt.date(2026, 1, 6)))


class Stocks(unittest.TestCase):
    def test_next_open_entry_and_target(self):
        days = pd.bdate_range("2026-01-05", periods=4)
        bars = [(100, 101, 99, 100), (102, 103, 101, 102), (105, 115, 104, 114), (114, 116, 113, 115)]
        f = os.path.join(tempfile.mkdtemp(), "p.csv")
        pd.DataFrame([dict(sym="A", date=d, open=o, high=h, low=low, close=c, volume=1)
                      for d, (o, h, low, c) in zip(days, bars)]).to_csv(f, index=False)
        s = dict(capital=100_000, max_positions=1, target=0.10,
                 entry=lambda P: P["close"] == 100)
        daily, t = stocks.run(s, stocks.load(f))
        self.assertEqual((t.entry[0], t.reason[0]), (102, "target"))
        self.assertAlmostEqual(t.exit[0], 112.2)
        self.assertAlmostEqual(daily.sum(), t.net.sum())


class Report(unittest.TestCase):
    def test_drawdown_counts_from_starting_capital(self):
        daily = pd.Series([-100.0, 50.0], index=[dt.date(2026, 1, 1), dt.date(2026, 1, 2)])
        s = core.stats(daily, pd.DataFrame({"net": daily.values}), 1000)
        self.assertTrue(s["Worst fall from peak"].startswith("Rs -100"))


if __name__ == "__main__":
    unittest.main()
