# Option buyers: CE buy 3-min (version E), PE buy 3-min (V3), CE buy 5-min (best)

Three of the user's NIFTY option-buying strategies, chosen on 18 Dec 2026 for the strategy mix, in one process on
AngelOne. **Paper by default**: each strategy is live only when its `OB_<ID>_PAPER_MODE=0` (Bot settings workflow,
LIVE typed). The user chose to start all three in paper ("paper first, live later").

| | CE buy 3-min (version E) | PE buy 3-min (V3) | CE buy 5-min (best) |
|---|---|---|---|
| Candles | 3-min, from 1-min OHLC | 3-min, from 1-min closes | 5-min, from 1-min closes |
| Entry (all true, on a candle close) | close > Supertrend(10,3), RSI(14) ≥ 75, close > pivot R1, close ≥ BB(20) mid + 2 SD, Williams %R(14) > −10 | close < Supertrend(7,3), RSI(14) ≤ 25, close < pivot PP, close ≤ BB(20) mid − 2.5 SD, ADX(14) ≥ 20 | close > Supertrend(10,3), RSI(14) > 70, close > pivot R1, close ≥ BB(20) upper |
| Window | 09:30-15:12, one trade a day | 09:24-14:00, re-entry | 09:20-15:10, re-entry; not on expiry day or the day before |
| Option | weekly CE nearest ₹250 | weekly PE nearest ₹200 | weekly CE nearest ₹250 |
| Stop / exit | SL 15%; from +30% trail 30% below the high | SL 30% stepping up 15%; target +50%; close above Supertrend | SL 15%; at +50% the SL moves to +25% |
| Time exit | 15:15 | 15:15 | 15:15 |
| Backtest, 2 lots, Jan 2020 - Oct 2026, 0.5% slip | ₹4.50L, 256 trades, DD −₹66k | ₹3.70L, 262 trades, DD −₹37k | ₹4.68L, 410 trades, DD −₹42k |

The backtests exited at 15:28. The user's rule (19 Dec 2026) is every intraday trade out by 3:15 pm, so the bot sells
at 15:15 (`OB_EXIT_AT`), like the ORB Retest bot.

## Running

* Cron (from `setup_vm_extras.sh`, tag `# OPTION-BUY`): start 09:11, watchdog every 5 minutes 09:xx-15:xx, `flock
  /tmp/option_buy.lock`; log `option_buy/logs/bot.log`. Uses the shared AngelOne session (`ao_session`).
* Settings (config.env, written by the Bot settings workflow): `OB_CE3_PAPER_MODE`, `OB_CE3_LOTS`, `OB_PE3_*`,
  `OB_CE5_*` (default paper, 2 lots), `OB_<ID>_ENABLED` (default 1). `MIX12_ON=0` (strategy mix switch OFF) stops new
  buys; an open buy keeps its exit.
* Indicators are TradingView-style (Wilder RSI / ATR / ADX, Bollinger with population SD, classic pivots from the
  previous day's 1-minute candles) over the last 7 days of 1-minute candles; checked against the backtest code.
* Candles (21 Dec 2026 fix): one `getCandleData` call serves all three strategies. The 7-day history is fetched
  before 09:15; after that today's candles at most every 8 s while the last minute is missing (about one call a
  minute). AngelOne allows ~3 candle calls a second for the whole account, so every bot's candle calls take turns
  0.5 s apart (`ao_session`, `state/ao_candle_slot.json`) and a refusal is retried after 1.5 s and 3 s. If calls are
  still refused, the bot waits 10 / 20 / 30 s and fills each missing minute from the spot LTP (40 s after it ends);
  real candles replace those minutes once calls work. Until the history has loaded no new buys are taken (exits
  still run). Every strategy records the day even without a signal, so the day-end check no longer says "did not
  run" on a quiet day; refused calls show as "N candle calls refused" in `OB_Daily` and the summary.
* A signal more than 2 minutes old (VM restarted) is not traded. Live exits are sized from the strategy's own quantity
  (AngelOne net INTRADAY quantity minus the other bots' live legs).

## Records

* Google Sheet V2: `OB_Trades` (one row per trade, column Strategy) and `OB_Daily` (one row per day and strategy).
* Live trades also go to `Live P&L` (refs `ob_ce3-…`, `ob_pe3-…`, `ob_ce5-…`); day-end check `live_ledger_check.py`.
* Telegram: entry, exit, and a section in the 15:45 day summary; hourly P&L from `state/ob_<id>_<date>.json`.
* Dashboard: **Option buyers** tab, Realised P&L tab, Live desk (switches + strategy mix), Backtests tab.
* State: `option_buy/state/ob_<id>_state.json`. A position closed by hand at AngelOne is detected (`hand_close.py`).

## Tests

`python3 option_buy/test_option_buy.py` (offline: candles, pivots, signals, exits, paper days, mix switch, live netting, refused candle calls).
