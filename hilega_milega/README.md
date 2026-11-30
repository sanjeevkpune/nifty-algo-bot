# Hilega-Milega weekly F&O alerts (+ paper trading)

**Paper trading** (from 30 Nov 2026, `hm_paper.py`, on the trading VM): see the last section.

**Alerts only.** Nothing here logs in to a broker or places an order. It runs on GitHub Actions, so the
trading VM can be off. **Every signal is alerted, no 15-stock cap** (a separate setup from the backtest's
15-slot portfolio).

## The rule

Weekly candles. RSI(9) of weekly closes, **green** = EMA(3) of the RSI, **red** = WMA(21) of the RSI.

* **BUY**: the first week the RSI closes above 50 **and** above both green and red. Every stock in the
  current NSE F&O list with 20-day average turnover above ₹5 crore. No NIFTY filter (removed at your
  request on 28 Nov 2026).
* **SELL**: an open signal's weekly RSI closes below 50.
* Act at the next open (normally Monday). Each signal is measured from that open to the open after its
  sell signal.

Backtest of exactly this, 2016 to Nov 2026, point-in-time F&O list: 5,914 signals, 30% winners,
average +2.7% net per signal (median -2.9%), +0.8% better than NIFTY over the same weeks, about 9 weeks
held. A few big winners carry the average.

## When it runs

`.github/workflows/hilega-milega-weekly.yml`: Friday 16:45 IST, after the close. Back-up runs Saturday
09:00 and Monday 08:00 send only if Friday's run did not. Run it by hand from Actions > "Hilega-Milega:
weekly F&O alerts" > Run workflow (tick *dry run* to only see the alert in the log, or *resend* to send the
latest week again).

## What you get

* **Telegram** (same bot and chat as the other bots), short and action-first:
  1. "To do at Monday's open": SELLs for stocks that were alerted as BUY, with buy price and gain.
  2. BUY top picks: up to 5 signals with the biggest positive 3-month gain (`HM_TOP_PICKS`).
  3. One line with the other buy signals (weaker 3-month trend, optional).
  4. Weakening alerted stocks (no action yet) and the running score of all alerts.
  Stocks that were already in a buy state before the alerts started (`backtest seed`) are tracked in the
  sheet only, not in Telegram. It rings only when there is something to do.
* **Google Sheet** "V2-Algo Trade Logs", three tabs rewritten each run (don't edit them by hand):
  * `HM_Trades`: one row per signal: buy signal week and close, entry (next open), sell signal, exit,
    return, net return after 0.18% a side, NIFTY over the same period, net vs NIFTY, ₹ P&L on a notional
    ₹1 lakh per signal (repository variable `HM_PER_SIGNAL`), weeks held. `Source` = `live`, or
    `backtest seed` for stocks already in a buy state when tracking started (they get sell alerts but are
    left out of the performance numbers).
  * `HM_Signals`: every alert line: BUY, SELL, WATCH (an open signal turned weak).
  * `HM_Weekly`: one row a week: NIFTY, signals, open signals, live P&L, closed
    signals, win rate, average net return, average vs NIFTY.
* **Strategy Desk** dashboard: tab "Hilega-Milega alerts" reads those three tabs.

## Data

* F&O list: NSE `fo_mktlots.csv`, read every run. If NSE refuses GitHub's servers, the last list read is
  used, then `fno_list.txt` (28 Nov 2026), and the alert says so.
* Prices: Yahoo Finance daily candles (3 years), split-adjusted, turned into weekly candles as in the
  backtest. After a split or bonus, an open signal's entry price is re-read from the adjusted prices, and
  last week's signal is re-checked before it is filled.

## State

`seed_state.json`: the stocks in a buy state on 20 Nov 2026 (backtest replay from 2016 with the
point-in-time F&O list) and that week's pending orders. After each run the state is committed to the
branch `hilega-milega-state` (only `state.json`; main is never touched). To start over, delete that branch.

## Test

    python3 hilega_milega/test_hm_alerts.py        # offline, synthetic prices

## Paper trading on AngelOne prices (`hm_paper.py`)

**Paper only: no order is ever placed.** Runs on the trading VM at 9:25 am and 3:30 pm IST, Mon-Fri
(cron lines tagged `# HM-PAPER`, written on every boot by `setup_vm_extras.sh`; log
`hilega_milega/logs/paper.log`).

* Follows this alert run exactly: every BUY and SELL line from the week ending 27 Nov 2026 onwards
  (`HM_PAPER_START_WEEK`), read from the `hilega-milega-state` branch. Stocks that were already in a buy
  state before the alerts started (backtest seed) are not bought.
* Filled at **AngelOne's opening price** of the first trading day after the signal week (normally
  Monday). A late run (Tuesday, or after the VM was off) still fills at that Monday's open.
* **₹40 lakh capital, ₹50,000 per buy**, whole shares (`HM_PAPER_CAPITAL`, `HM_PAPER_PER_BUY`). When cash
  is short, the biggest 3-month gain goes first; the rest are logged as SKIPPED. A share priced above
  ₹50,000 is skipped.
* **Sell** the whole position at the open after the weekly RSI closes below 50. No profit target (your
  choice, 30 Nov 2026).
* Charges: AngelOne delivery estimate (₹20 or 0.1% brokerage, STT, stamp, exchange, SEBI, GST), the same
  formula as the ETF bot. Open positions are marked at AngelOne LTP, after the charges a sell would cost.
* Google Sheet "V2-Algo Trade Logs": `HM_Paper_Trades` (open, closed, skipped), `HM_Paper_Daily` (one
  row per day: cash, invested, open and booked P&L, net worth), hidden `HM_Paper_State` (backup, restored
  if the VM loses `hilega_milega/state/paper_state.json`). Dashboard tab "Hilega-Milega paper".
* Telegram: a message when something is bought, sold or skipped, and a line in the 3:45 pm daily summary.
* Uses the AngelOne login in `/etc/trade-config/config.env` for prices only (`HM_API_KEY` etc. override).
  Turn it off with `HM_PAPER_ENABLED=0`.

Commands on the VM: `python3 hilega_milega/hm_paper.py status` (portfolio), `... --print` (run without
Telegram or sheet). Test: `python3 hilega_milega/test_hm_paper.py` (offline).
