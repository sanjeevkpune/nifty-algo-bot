"""Run one strategy file and write an HTML report plus a trades CSV.

  python -m backtester.run backtester/strategies/short_straddle.py --data <options folder>
  python -m backtester.run backtester/strategies/momentum_stocks.py --data prices.csv --universe u.json
"""
import argparse
import os
import runpy

from . import core, options, stocks


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("strategy", help="python file that defines STRATEGY")
    a.add_argument("--data", required=True, help="options: folder holding underlying=*; stocks: price CSV")
    a.add_argument("--universe", help="stocks: point-in-time universe JSON")
    a.add_argument("--renames", help="stocks: symbol rename JSON")
    a.add_argument("--start", default="2019-01-01")
    a.add_argument("--end", default="2099-12-31")
    a.add_argument("--split", default="2025-01-01", help="show results before and from this date separately")
    a.add_argument("--slippage", type=float, default=0.5, help="percent per side (stocks default 0.1)")
    a.add_argument("--out", default="backtest_results")
    x = a.parse_args(argv)
    s = runpy.run_path(x.strategy)["STRATEGY"]
    name = os.path.splitext(os.path.basename(x.strategy))[0]
    if s["kind"] == "options":
        raw, dates = options.run(s, x.data, x.start, x.end)
        if raw.empty:
            raise SystemExit("No trades. Check the data folder, dates and entry rules.")
        levels, main_slip = [0, 0.25, 0.5, 1.0], x.slippage
        runs = {f"{v}% slippage": options.price(raw, dates, v / 100) for v in levels}
        daily, trades = options.price(raw, dates, main_slip / 100)
        capital = s["capital"]
        notes = ["Today's lot sizes are used for every year.", "Fall from peak counts a trade on the day it closes."]
    else:
        P = stocks.load(x.data, x.universe, x.renames)
        main_slip = 0.1 if x.slippage == 0.5 else x.slippage
        runs = {f"{v}% slippage": stocks.run(s, P, v / 100, x.start, x.end) for v in [0, 0.1, 0.25, 0.5]}
        daily, trades = stocks.run(s, P, main_slip / 100, x.start, x.end)
        if trades.empty:
            raise SystemExit("No trades. Check the price file, dates and entry rules.")
        capital = s["capital"]
        notes = [] if x.universe else ["No point-in-time universe given: results are likely too good."]
    path, summary = core.report(name, runs, daily, trades, capital, x.out, x.split,
                                [f"Main figures use {main_slip}% slippage per side."] + notes)
    for k, v in summary.items():
        print(f"{k:36s} {v}")
    print("Report:", path)


if __name__ == "__main__":
    main()
