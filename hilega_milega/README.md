# Hilega-Milega weekly NIFTY 500 alerts (+ paper trading)

**Rules changed on 19 Dec 2026** from the F&O "B2" rule (buy when RSI first closes above 50, sell when RSI
closes below 50) to the NIFTY 500 **best setup** below, which you chose after the NIFTY 500 backtest. The first
week on the new rules is the week ending Thu 24 Dec 2026 (Fri 25 Dec is a holiday). The old alert history is
kept inside the state (`archive`), and the old paper account is saved as `state/paper_state_v1.json`.

**Alerts only.** `hm_alerts.py` never logs in to a broker or places an order. It runs on GitHub Actions, so the
trading VM can be off. **Every signal is alerted and tracked, no cap.** The 15-slot portfolio is the paper bot
(`hm_paper.py`, last section).

## The rule (best setup)

Weekly candles. RSI(9) of weekly closes, **green** = EMA(3) of the RSI, **red** = WMA(21) of the RSI.

* **Stocks:** today's NIFTY 500 list, 20-day average turnover above ₹20 crore.
* **BUY:** the week green crosses above red (last week green ≤ red, this week green > red) **and** RSI closes
  above 50.
* **Market filter:** new buys only while the NIFTY 50 weekly close is above its 10-week EMA. In a week below
  it, buy signals are logged as "BUY (NIFTY filter off, not taken)" and not tracked. Open signals are kept.
* **Ranking:** momentum score 0-100 = average percentile rank (within that week's NIFTY 500) of the 13-week
  and 52-week return. The paper bot fills its free slots from the top.
* **SELL:** green closes below red (weekly), sold at the next open.
* **Target:** +50% from the entry, sold on the first day the high reaches it (at the target, or at the open if
  it opened above).
* **No stop-loss.** WATCH lines flag an open signal whose RSI fell below 50 (no action).
* Act at the next open (normally Monday).

**Backtest** (point-in-time NIFTY 500 lists, Yahoo daily prices, 15 slots of net worth / 15, 0.18% a side,
capital-gains tax each year): last 5 years ₹40L → ₹93.9L after tax, **18.6% a year, worst fall −21.8%**,
498 trades, worst year 2022 −9.8%. 2016-2021, not used to pick the rules: 22.3% a year (−24.9%). 22 of 24
rolling 5-year windows since 2016 doubled. In the same test, the old F&O rule on NIFTY 500 made 9.5% (−35.9%);
fixed stop-losses (8-20%) and trailing stops (15-20%) lowered returns; without the NIFTY filter returns fell
to about 6% a year. Files: project `hilega-milega/n500/` and
`D:\AI trading algo bot\Hilega Milega\`.

## When it runs

`.github/workflows/hilega-milega-weekly.yml`: Friday 16:45 IST, after the close. Back-up runs Saturday
09:00 and Monday 08:00 send only if Friday's run did not. Run it by hand from Actions > "Hilega-Milega:
weekly NIFTY 500 alerts" > Run workflow (tick *dry run* to only see the alert in the log, or *resend* to send
the latest week again).

## What you get

* **Telegram** (same bot and chat as the other bots), short and action-first:
  1. The NIFTY filter line: NIFTY vs its 10-week EMA, buys allowed or not.
  2. "To do at Monday's open": SELLs (green below red) with buy price and gain, and +50% targets hit.
  3. BUY: the top 15 by momentum score (`HM_TOP_PICKS`), then one line with the rest.
  4. Signals not taken because the filter is off, WATCH lines, and the running score of all alerts.
  It rings only when there is something to do.
* **Google Sheet** "V2-Algo Trade Logs", three tabs rewritten each run (don't edit them by hand):
  * `HM_Trades`: one row per signal: buy signal week, momentum score, 3-month and 1-year gain, entry (next
    open), target price, exit reason (green below red / +50% target), exit, return, net return after 0.18% a
    side, NIFTY over the same period, net vs NIFTY, ₹ P&L on a notional ₹1 lakh per signal (repository
    variable `HM_PER_SIGNAL`), weeks held.
  * `HM_Signals`: every alert line: BUY, BUY (NIFTY filter off, not taken), SELL, TARGET +50%, WATCH.
  * `HM_Weekly`: one row a week: NIFTY, its 10-week EMA, the filter, signals, targets, open signals, live P&L,
    closed signals, win rate, average net return, average vs NIFTY.
* **Strategy Desk** dashboard: tab "Hilega-Milega alerts" reads those three tabs.

## Data

* NIFTY 500 list: NSE `ind_nifty500list.csv` (nsearchives, then niftyindices), read every run. If NSE refuses
  GitHub's servers, the last list read is used, then `nifty500_list.txt` (members on 2 Dec 2026), and the
  alert says so.
* Prices: Yahoo Finance daily candles (3 years), split-adjusted, turned into weekly candles as in the
  backtest, plus NIFTY 50 (`^NSEI`) for the filter. After a split or bonus, an open signal's entry price is
  re-read from the adjusted prices, and last week's signal is re-checked before it is filled.

## State

`seed_state.json` is an empty state on the new rules. After each run the state is committed to the branch
`hilega-milega-state` (only `state.json`; main is never touched). On the first run after this change, the old
F&O state on that branch is moved into `archive` and tracking restarts. To start over, delete that branch.

## Test

    python3 hilega_milega/test_hm_alerts.py        # offline, synthetic prices

## Paper trading on AngelOne prices (`hm_paper.py`)

**Paper only: no order is ever placed.** Runs on the trading VM at 9:25 am and 3:30 pm IST, Mon-Fri
(cron lines tagged `# HM-PAPER`, written on every boot by `setup_vm_extras.sh`; log
`hilega_milega/logs/paper.log`).

* Follows the alerts: BUY and SELL lines from the week ending 24 Dec 2026 onwards (`HM_PAPER_START_WEEK`),
  read from the `hilega-milega-state` branch. Filtered buys and the alerts' own target lines are ignored (the
  paper bot checks the target itself).
* Filled at **AngelOne's opening price** of the first trading day after the signal week (normally
  Monday). A late run (Tuesday, or after the VM was off) still fills at that Monday's open.
* **₹40 lakh capital, 15 slots** (`HM_PAPER_CAPITAL`, `HM_PAPER_SLOTS`): each buy is net worth / 15 in whole
  shares, capped by cash, so gains are reinvested. When there are more buys than free slots, the highest
  momentum score goes first; the rest are logged as SKIPPED (no free slot).
* **Sell** the whole position at the open after green closes below red, or at **+50%**: each run checks
  AngelOne daily highs since the last check (fill at the target, or the open if it opened above); during
  market hours an LTP at or above the target sells at the LTP. No stop-loss.
* Charges: AngelOne delivery estimate (₹20 or 0.1% brokerage, STT, stamp, exchange, SEBI, GST, DP on a sell), the same
  formula as the ETF bot. Open positions are marked at AngelOne LTP, after the charges a sell would cost.
* Google Sheet "V2-Algo Trade Logs": `HM_Paper_Trades` (open, closed with exit reason, skipped),
  `HM_Paper_Daily` (one row per day: cash, invested, open and booked P&L, net worth, slots, target exits),
  hidden `HM_Paper_State` (backup, restored if the VM loses `hilega_milega/state/paper_state.json`).
  Dashboard tab "Hilega-Milega paper".
* On the first run after the rules change, a version 1 state (old F&O account, ₹50k per buy) is moved to
  `state/paper_state_v1.json`, a fresh ₹40L account starts, and Telegram says so.
* Telegram: a message when something is bought, sold, hit its target or was skipped, and a line in the 3:45 pm
  daily summary.
* Uses the AngelOne login in `/etc/trade-config/config.env` for prices only (`HM_API_KEY` etc. override).
  Turn it off with `HM_PAPER_ENABLED=0`. `HM_PAPER_PER_BUY` is no longer used.

Commands on the VM: `python3 hilega_milega/hm_paper.py status` (portfolio), `... --print` (run without
Telegram or sheet). Test: `python3 hilega_milega/test_hm_paper.py` (offline).

## Daily F&O buy scan (`hm_daily.py`, from 10 Dec 2026)

Replaced the hourly scan (`hm_hourly.py`, 9-10 Dec 2026), which the user found misleading and too noisy; its
backtest had the signals 1.0% behind NIFTY on average.

Alerts only, on the trading VM (cron lines tagged `# HM-DAILY`, written on every boot by `setup_vm_extras.sh`,
which also removes the old `# HM-HOURLY` lines; log `hilega_milega/logs/daily_scan.log`). Runs at 15:40 IST
Mon-Fri on today's finished daily candle, with a back-up run at 16:10 that does nothing if 15:40 ran. On a
holiday Yahoo has no candle for today and it does nothing.

**Buy signal** = all of:
1. today is the first day the daily RSI(9) closes above 50 and above both green (EMA 3 of RSI) and red (WMA 21 of
   RSI), the weekly B2 rule on daily candles;
2. in today's NSE F&O list, 20-day average turnover above ₹5 crore;
3. not alerted in the last `HMD_REALERT_DAYS` trading days (default 5).

Data comes from Yahoo Finance daily candles, so the scan never calls AngelOne. One silent Telegram message a day,
only when there is a signal: the top `HMD_TOP` (5) by 3-month gain are named, the rest are only counted. The full
list goes to `hilega_milega/state/hm_daily.json`, shown in the dashboard tab "Hilega-Milega daily" and the Live
desk card. `HMD_ENABLED=0` in config.env switches it off; `HMD_TELEGRAM=0` keeps the dashboard but sends no
Telegram. Test: `python3 hilega_milega/test_hm_daily.py` (offline). Dry run on the VM:
`HMD_DRY_RUN=1 HMD_NOW="2026-12-10 15:40" python3 hilega_milega/hm_daily.py`.

**Backtest (10 Dec 2026): no proven edge.** Jun 2022 - Dec 2026, point-in-time F&O list each month, buy at the
next day's open, 0.18% a side, one open signal per stock, sold at the next open after daily RSI closes below 50:

| Signals | Signals / month | Win % | Avg net per signal | vs NIFTY | 20 days later vs NIFTY |
|---|---|---|---|---|---|
| All daily signals | 213 | 27% | 0.00% | -0.34% | -0.12% |
| Top 5 by 3-month gain each day (the ones named on Telegram) | 56 | 30% | +0.04% | -0.28% | -0.04% |
| Hourly cross + daily confirm (the old hourly scan, Mar 2024 - Dec 2026) | 248 | 25% | -0.96% | -1.00% | -0.74% |

By year (all daily signals vs NIFTY): 2022 -0.4%, 2023 +0.4%, 2024 -0.5%, 2025 -0.6%, 2026 -0.4%. Better than the
hourly scan, but still a watch-list, not buy orders; the weekly rule (`hm_alerts.py`) is the one with a tested
edge. Scripts and output: project files `hilega-milega/hourly_scan/` (`daily.py` for this table).
