# ORB Retest credit spread on AngelOne (paper or live)

`orb_retest_bot.py` trades the best version found on 10 Dec 2026 from Groww's "Backtested by Groww" opening-range
breakout videos (Part 1 A0PszCOfm5s has the signals, Part 2 -vVYU3-ZmFs compares the option structures). About 5,400
variants were tested on the user's own 1-minute NIFTY option data. The video's own versions mostly failed
out of sample; this one held up best.

Backtest at **3 lots**, Jan 2020 - Oct 2026, net of ₹20/order + GST + statutory charges and 0.5% slippage on each leg
each side: 763 trades, 54% winners, **₹7.03L net**, worst drawdown **−₹1.56L**, worst trade −₹21k, every year
positive. Picked on 2020-23 (₹5.17L); out of sample 2024 - Oct 2026 **₹1.86L**. **The edge has faded:** 2025 +₹16k,
2026 to October +₹13k. AngelOne margin is about ₹45k per lot (hedged).

**Paper by default: no orders.** Live and the number of lots are switched with the **Bot settings (paper/live, lots)**
workflow (strategy "ORB Retest credit spread (AngelOne)", keys `ORB_PAPER_MODE` / `ORB_LOTS`; going live, or more
lots while live, needs `LIVE` typed in the confirm box).

## Rules

| | |
|---|---|
| Opening range | high and low of the NIFTY spot **1-minute closes** from 09:15 to 09:44 (30 candles). The backtest data had closes only, so the bot uses closes too |
| First breakout | the first 1-minute close above the range high (up) or below the range low (down), from 09:45 |
| Retest entry | after the first breakout, a close back **inside** the range, then a close beyond the **same** side again, within **30 minutes** of the first breakout. A close beyond the other side first, or no retest in 30 minutes = no trade today. Last entry 15:10 |
| Trade | nearest NIFTY weekly expiry (expiry day included). Up: sell the ATM PE, buy the PE nearest **0.10 delta**. Down: sell the ATM CE, buy the 0.10-delta CE. Delta from Black-Scholes on the live prices |
| Stop | a NIFTY 1-minute close beyond the **other** end of the range (up trade: close below the range low) closes both legs |
| Exit | **15:15** (user, 19 Dec 2026: intraday out by 3:15 pm; was 15:24; backtest 15:24). No profit target (targets lost money in the backtest and in the video) |
| Skip days | 2 trading days before the expiry (the worst day in the video and in the backtest), key event days, NSE holidays |
| One a day | at most one spread a day |
| Size | 3 lots (`ORB_LOTS`), lot size from AngelOne's scrip master (NIFTY 65) |

Settings (config.env, all optional): `ORB_OR_START` (09:15), `ORB_OR_MINUTES` (30), `ORB_RETEST_WIN` (30),
`ORB_LAST_ENTRY` (15:10), `ORB_EXIT_AT` (15:15), `ORB_STOP_AT` (15:30), `ORB_MAX_LATE_MIN` (3), `ORB_HEDGE_DELTA` (0.10),
`ORB_HEDGE_MAX_PCT` (3), `ORB_SKIP_DTE` (2), `ORB_SKIP_EVENT_DAYS` (1), `ORB_FUNDS_BUFFER` (1.05), `ORB_POLL_SECS` (5),
`ORB_ENABLED` (1).

Paper fills: buys at the best ask, sells at the best bid (LTP when there is no depth). P&L is after ₹20 per order,
STT, exchange, SEBI, stamp and GST.

## Orders (live)

* **Intraday:** every order is `INTRADAY` (MIS), marketable LIMIT, re-priced after each confirmed cancel (the shared
  `angelone_broker.py` pricing).
* Before the entry AngelOne's margin for the spread (`getMarginApi`) is compared with the free funds (× 1.05); if it does
  not fit, no trade and Telegram rings. Paper: both numbers are logged.
* **Hedge first:** the 0.10-delta option is bought and confirmed, then the ATM option is sold. If the sell fails the
  hedge is sold back. Exit: the short leg is bought back first, then the hedge is sold.
* **Own quantity only:** exits are sized from this bot's own quantity; the other intraday bots' live legs
  (`angelone_broker.others_expected`) are taken off AngelOne's net. The other Lemonn-style bots now also take this
  bot's legs off (`state/orb_retest_<date>.json`).
* It never uses a strike another live bot holds: the sell strike moves 50 points further out, the hedge to the
  next-nearest delta.
* Price calls go through the shared session (`ao_session.py`) and count in the account-wide quote meter. The bot never
  logs in or out by itself.

## Running

Cron (written by `setup_vm_extras.sh`, tag `# ORB-RETEST`): start at 09:10 plus a watchdog every 5 minutes 09:00-15:55
Mon-Fri, both with `flock /tmp/orb_retest.lock`, so only one process runs. The process reads NIFTY 1-minute candles once
a minute (`getCandleData`; the LTP after 40 s if the candle is late) and ends at 15:30.

After a restart the range and the signal are rebuilt from candles and the open spread from the state file. A signal
is acted on only if it is at most 3 minutes old (`ORB_MAX_LATE_MIN`), so a long outage misses the day's trade rather
than entering late. An open spread is still stopped or closed at 15:15.

```
python3 orb_retest/orb_retest_bot.py            run the day (what cron runs)
python3 orb_retest/orb_retest_bot.py status     print the state file
python3 orb_retest/test_orb_retest.py           offline tests (fake AngelOne, no sheet, no Telegram)
```

## Output

* `orb_retest/state/orb_state.json`: today's range and signal, the open spread, closed trades, realised P&L by day.
* `state/orb_retest_<yyyymmdd>.json`: today's legs for the hourly P&L message, the dashboard and the other bots' netting.
* V2 Google Sheet: `ORB_Trades` (one row per trade: range, breakout and retest times, strikes, deltas, margin, exit
  reason, net P&L) and `ORB_Daily` (one row per day, including no-trade days and why).
* Telegram: the range at 09:45 (silent), the signal and entry, the stop or exit, skips and problems (loud). The 15:45
  daily summary has a line for it; LIVE trades also go to the `Live P&L` tab (ref `orb-ORB-<date>`).
* Dashboard (Strategy Desk): tab **ORB Retest** with cards, P&L chart, % of margin, trades, days and the playbook; the
  Live desk shows its paper/live mode and lots.

Backtest files (on the user's PC): `D:\AI trading algo bot\YouTube strategies\ORB Groww\`
(`ORB_Groww_NIFTY_3lots_Backtest_2020-2026.xlsx` and the scripts).
