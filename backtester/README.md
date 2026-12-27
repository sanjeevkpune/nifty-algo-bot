# Backtester

Test a strategy on your own data and get one HTML report: profit, falls, month-by-month table,
slippage sensitivity and a trades CSV. It places no orders and does not touch any bot.

Setup (once, on your PC): `pip install pandas pyarrow`

Run from the repo folder:

    python -m backtester.run backtester/strategies/short_straddle.py --data "D:\AI trading algo bot\indian market options data\extracted\options"
    python -m backtester.run backtester/strategies/momentum_stocks.py --data prices.csv --universe fno_universe.json

Open `backtest_results/<strategy>.html` in a browser.

To test your own idea, copy a file in `strategies/`, change the rules and run it (or describe the
rules to Claude and ask for the file). `--split 2025-01-01` shows results before and after a date,
so you can see whether a rule tuned on old data still works on newer data.

## What it assumes

- Options: 1-minute bars. Entries and exits at the bar's open. A stop that gaps fills at the worse price.
  If stop and target are both inside one bar, the stop is taken.
- Options: today's lot sizes for every year; today's charges (STT 0.15%, Rs20 per order).
- Stocks: signal at the close, order at the next open; AngelOne delivery charges including DP.
- Stocks: give `--universe` (the list as it was each month), or results look far better than real.
- Default slippage: 0.5% per side for options, 0.1% for stocks.
- Not covered: margin needed for option selling, and tax. Set `capital` in the strategy yourself.
