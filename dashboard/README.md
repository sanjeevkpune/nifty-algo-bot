# Strategy Desk (dashboard on the VM)

One password-protected page for every bot in this repo, served by the trading VM on port 8080.

Paper and live rows share each bot's tab, every row marked (Paper column, Mode column or the version text).
Live and paper P&L are kept apart and both kept for good (user's choice, 3 Dec 2026):
- The header shows two totals: **Live money** (every live trade of every bot) and **Paper** (every paper trade,
  including the paper history of bots that are live now), each with "today so far".
- Each card shows the P&L of the bot's current mode, then "Live ₹x · Paper ₹y · today ₹z".
- "Today" for a bot that is trading right now = booked + open legs at the last price (Lemonn v3 / v4 after charges, others before), read from
  the same state files as the hourly Telegram P&L (`hourly_pnl.py`), refreshed every 2 minutes. Open-leg prices come
  from the shared AngelOne session only if one is already saved; the dashboard never logs in. Once the bot is flat
  and has written its row for today, the sheet's figure is used.
- `pnl_tracker.py` (cron 15:50 IST Mon-Fri, tag `# PNL-BY-MODE`) writes the same numbers to the V2 tab
  **P&L by mode**: one row per bot per day (Today, Live total, Paper total) plus an ALL BOTS row.
The tables still list every row with its marker.

## Layout
A summary strip on every page shows today's and all-time money, live and paper apart. Pages are in a grouped menu: a
sidebar on wide screens, a bottom bar (Today, P&L, Strategies, Research) below 1200px. Bot pages move between "Live
bots" and "Paper bots" by what each bot runs with today. To add a page, put its `.tab` button in the right group.

## Bot health line
Under the summary strip: whether every live bot is reporting, and which is not (red). Read-only, from the process
list and each bot's log and state file times (`live_desk.py`, `HEALTH`). A bot is called out only when nothing has
been heard from it 15 minutes after its cron start, its last run ended in a Python error, or it holds open legs
during market hours and has been stopped and quiet for 15 minutes. A process that hangs while still running is not
detected. **When a bot's cron time, log path or state file changes, change `HEALTH` too.**

## Live desk (first tab, 9 Dec 2026)

- **Today's P&L, minute by minute.** Two lines from 9:15 to 3:45 pm: the **AngelOne account** (what AngelOne's
  positions page shows for today: real money, every product, anything placed by hand too, before charges) and
  **Live bots** (the sum of each live bot's own "today so far", the same numbers as the hourly Telegram P&L).
  Hover for each bot's figure at that minute. A thread inside `server.py` takes one point a minute on market days
  (`live_desk.py`) and keeps the day in `state/dash_pnl_<yyyymmdd>.json`, so a restart keeps the line.
- **P&L history (10 Dec 2026).** Every saved day, browsable like a trading chart: timeframe **1m / 5m / 15m / 1h /
  1D**, range **Today / 5D / 1M / 3M / 6M / 1Y / All** or any from-to dates, **Candles or Line**, AngelOne account,
  Live bots or both (both = account candles + live bots dashed line). Scroll or pinch to zoom, drag to move,
  double-click or **Fit** for the whole range; nights, weekends and holidays are skipped. A candle = open, high, low,
  close of the day's running P&L in that bar (bars start 9:15 like NSE; each bar opens at the previous close).
  1D close = that day's P&L at 3:45 pm, before charges. Above the chart: total, green/red days, best and worst day
  for the range, and how much the history takes on the VM. Hover shows each bot at the end of that bar.
  - **Storage.** Nothing new is recorded: the same one-point-a-minute day files. After the day ends the sampler
    gzips it to `state/dash_pnl_<yyyymmdd>.json.gz` (about 85 KB -> 10-25 KB a day with all 9 bots in each point),
    so about 250 trading days = **3-6 MB a year** on the VM disk, a few hundred bytes of RAM per cached day.
    The bars are built on request (`/api/pnl_history?tf=5m&from=2026-12-01&to=2026-12-10`, `live_desk.history`),
    at most 20,000 bars per request (1m over about 50 days; pick a bigger timeframe for longer ranges).
    `state/` is not in git; the VM's disk snapshots keep it, a `--from fresh` rebuild (vm_recovery) loses it.
- **AngelOne load.** About two read-only calls a minute (one `getPosition`, one batched LTP), only through the
  session the 8:10 `ao_session.py login` saved. The dashboard never logs in or out, so it cannot knock a bot off.
  No saved session = the account line is blank and the bots' line still draws from their state files.
- **Bots today.** Every bot with its mode and size today, today's P&L, open legs, live all-time P&L, and what is
  saved for the next start.
- **Change (the switches).** Paper/live, lots (ETF: rupees per buy) and the SAHI BTST indices, per bot. The page
  shows exactly what the GitHub "Bot settings" workflow would report (the server runs that workflow's own script on
  the saved settings), then starts that workflow through the GitHub API. So the rules, the timing (saved now,
  applied after market hours or at the next start) and the Telegram report are the workflow's, unchanged.
  Protection (user's choice, 9 Dec 2026): HTTPS, a separate **settings PIN** (5 wrong = locked 30 min + Telegram),
  and typing **LIVE** whenever a bot goes live or a live bot's size goes up. Posts must come from the page itself
  (custom header + same origin), on top of the password and `DASH_ALLOW_IPS`.
- **₹40L Plan B (19 Dec 2026).** Below the mix: the four pots (plan vs now), the margin cover and spare months of
  withdrawals for live now / Plan B Start / Full, whether Full lots are ready on the money side, the plan month and the
  last withdrawal plan, and settings still to match the plan. Reads `state/plan40l_status.json` and
  `state/plan40l_values.csv` (written by `plan40l/plan40l.py`). The panel also
  has the controller switch (report only / LIVE), Preview / Apply for Start and Full lots, and the **Plan B settings** form
  (22 Dec 2026, instead of repo variables): same PIN, LIVE and Bot settings workflow as the other switches.
- **Strategy mix (18 Dec 2026, lots editor 19 Dec).** One switch for the user's chosen combination (`mix12/`, see its
  README). For each mix strategy: what runs now, a tick "in the mix" and the lots to use when ON (SAHI also its
  indices). Ready-made lots: **Mix as chosen (18 Dec)** and **About ₹1 lakh a month (19 Dec)**, each shown with its
  backtest (average a month, last 3 years, drawdown, worst month, losing months, peak margin); for your own lots a
  rough per-lot estimate. **Switch the mix ON with these lots / Apply these lots** = the Bot settings workflow with
  `mix` ON + `mix_plan` (LIVE typed when bots go live or grow); **Switch the mix OFF** = no new trades in all of
  them, applied on the running VM at once. An unticked strategy is left out (no new trades) at once too.
- **Hilega-Milega daily buys.** Shows `hilega_milega/state/hm_daily.json` once the daily scanner (15:40) writes it.

### Turning the switches on (once)

1. GitHub → Settings → Developer settings → Fine-grained tokens → Generate: repository access **only
   nifty-algo-bot**, permission **Actions: Read and write** (nothing else), expiry 1 year.
2. GitHub repo → Settings → Secrets and variables → Actions → New repository secret: name `DASH_GH_TOKEN`, value
   the token. Then run **Deploy to VM** after 15:45 (it copies the secret to the VM metadata key `dash-gh-token`;
   `setup_dashboard.sh` writes it into `/etc/trade-config/dashboard.env` on every boot, so a rebuilt VM gets it back).
   (By hand instead: add `DASH_GH_TOKEN=<token>` to that file and `sudo systemctl restart strategy-dashboard`;
   that copy is lost only if the VM is rebuilt from scratch.)
3. The settings PIN was sent to Telegram when `setup_dashboard.sh` first ran after this change (it is in
   `dashboard.env` as `DASH_SETTINGS_PIN`). Without the token or the PIN the switches stay greyed out.

What the token can do if it ever leaked: start or cancel this repo's workflows (each keeps its own checks, e.g.
Deploy to VM refuses market hours, Bot settings wants LIVE). It cannot change code or read secrets.

### HTTPS

`setup_dashboard.sh` makes a self-signed certificate once (`/etc/trade-config/dashboard_tls/`, 5 years) and the page
moves to `https://<VM IP>:8080`. Each browser warns once ("Advanced → Proceed"); after that the page, password and
PIN are encrypted. `DASH_TLS=0` in `dashboard.env` (then restart) goes back to plain HTTP. The new address is sent to
Telegram.

| Tab | Reads |
|---|---|
| Overview | running P&L of every bot, the trading-day timeline, and every NSE holiday and key event day (`etf_dukan/nse_holidays.txt`, `market_events.txt`) |
| ETF ki Dukan | tracker sheet (`EKD_GSHEET_ID`): Capital, Holdings, Sold, Bot Log |
| Lemonn v4 straddle | V2 sheet (`GSHEET_ID_V2`): `AO_v4_Daily` |
| Lemonn v3 dual session | V2 sheet: `AO_Dual_v3` (older Dhan paper rows copied in, marked `Dhan` in the Source column) |
| Adaptive strangle | V2 sheet: `Sheet1` |
| Hilega-Milega alerts | V2 sheet: `HM_Trades`, `HM_Signals`, `HM_Weekly` (written by the weekly GitHub workflow; every signal, no cap) |
| Sunshine & Sunset | V2 sheet: `SnS_Paper_Trades`, `SnS_Paper_Daily` |
| MACD HA spread | V2 sheet: `MACD_HA_Trades`, `MACD_HA_Daily`, `MACD_HA_Signals` (macd_ha/macd_ha_bot.py), plus its Tradetron backtest (id `macd_v2` in the `Strategy ...` tabs) |
| RSI shopping list | your MySwingTradingTracker sheet (`SHOP_GSHEET_ID`, read-only): `ShoppingList`, `MasterTracker`; your trades in V2 `Shopping Trades` |
| Backtests | V2 sheet: `Strategy Rules`, `Strategy Backtests 5L`, `Strategy Monthly 5L` (every option-selling strategy on one basis: 5 lots, ₹12L), then `Tradetron Backtests`, `Tradetron v4 Monthly`, `ETF Backtest` |
| Backtest comparison | the same `Strategy ...` tabs, side by side: return per year bars, a ranking table (incl. return ÷ drawdown, winning months), every strategy's running total on one chart, P&L by year, and the ETF backtest on its own basis |

Each strategy tab opens with a **Playbook** panel: key facts, the day's timeline, and cards for what it trades,
entry, averaging/rolls, target, exit, stop loss, filters and sizing. The Overview has a table of every strategy's
trading days and entry/exit times and a "My trading day" timeline that marks what is next (IST). All of that text lives
in `strategy_playbook.json` (plain JSON, read on every refresh): edit it when a bot's rules change. Set `DASH_OWNER`
in `/etc/trade-config/dashboard.env` to change the name in the header (default Sanjeev). The page follows the
system light/dark setting, has a toggle in the header, and turns animations off when the device asks for reduced motion.

The Backtests tab starts with one entry per option-selling strategy (the three VM bots and the YouTube strategies):
its rules (entry, exit, stop loss, no-trade days), a performance card at 5 lots on ₹12L, monthly and yearly P&L.
To add or change a strategy, edit the three `Strategy ...` tabs: one row per strategy in `Strategy Rules` and
`Strategy Backtests 5L` with the same `id`, and a column named by that `id` in `Strategy Monthly 5L`. A strategy with
rules but no backtest row shows "Backtest not in yet". `strategy_snapshot.json` is a copy of those tabs (30 Nov 2026),
used only when the tabs are empty or unreadable, and in demo mode.

The other backtest tabs are copies of the Tradetron reports (and the ETF new-setup report), so the VM needs
no Tradetron login. Ask Claude to refresh them after a new backtest.

Nothing private is in the repo: sheet ids come from `/etc/trade-config/*.env`, the sheets are read with the
existing `service_account.json`, and the login lives in `/etc/trade-config/dashboard.env` on the VM.

## RSI shopping list (tab, 10 Dec 2026)

Your own Google Sheet **MySwingTradingTracker**, tab **ShoppingList** (top 15 above the 20 DMA, bottom 15 below it),
plus the MasterTracker rows behind it, shown read-only and re-read every 2 minutes while the tab is open
(`dashboard/shopping.py`). Nothing is ever written to that sheet.

**One-time step:** share that sheet with the service account (the `client_email` in `service_account.json`,
`algo-logger@...iam.gserviceaccount.com`) as **Viewer**. Until then the tab says so (it can also read the sheet if it
is shared "anyone with the link can view"). Another sheet: `SHOP_GSHEET_ID=<id>` in `dashboard.env`.

For each **bottom 15** stock:
- **Reversal check, score 0-10** on daily candles from AngelOne's historical API (from the 08:10 shared login; Yahoo
  as backup; weekly built from them): RSI(14) turning up / hooking up from
  below 35, bullish RSI divergence, bullish candle (engulfing, morning star, piercing, hammer, harami), buying volume
  (1.5x the 20-day average on a green day; heavy volume on a red day costs a point), near support (60-day swing low,
  52-week low, 200 DMA), daily turn (close above yesterday's high / rising 5-day EMA), weekly trend.
  Plus **open interest** from AngelOne in market hours (2 points, refreshed every 15 min): futures short covering or
  long build-up (+1; short build-up is a warning, -1), and put writers defending (+1: the strike with the most put OI
  is within 5% below the price and the option-chain PCR is 0.8 or more). The card also shows the futures OI change,
  PCR and the put / call OI walls. With OI the score is out of 12 (7+ strong, 4-6 early, 0-3 still falling); before
  9:15 or with no session it is out of 10 (6+ / 3-5 / 0-2). The put strike also moves down to the biggest put-OI
  strike when that is within 2 expected moves.
- **News and why it is falling**: Google News RSS (India, English, last 14 days; Yahoo Finance search as backup), both
  reachable from the VM with no key. Headlines are tagged (results, regulator / legal, broker downgrade, stake sale,
  management, sector / macro, positive) and combined with group-wide selling (2+ of the same group in the list), the
  NIFTY 5-day move and the 50/200 DMA into a "likely reasons" list.
- **Option-selling idea, F&O stocks only** (AngelOne scrip master: real strikes, lot sizes, monthly expiries; nearest
  expiry with 12+ days left). Strong signs: sell a put about one expected move below (or at support), with a put
  credit spread as the safer choice. Early signs: put credit spread. Still falling: wait (a bear call spread above the
  20 DMA is shown as the alternative). Premium, credit per lot, break-even, max loss and **margin** (AngelOne margin
  calculator, carry-forward; "estimate" when not read: 20% of contract value naked, spread width for a spread).
- **Your trades**: "Record a trade" (or the button on an idea) saves your manual trade, one row per leg, to the V2 sheet
  tab **Shopping Trades** (made on first use); "Close…" records the exit price and charges (blank = estimate) and
  books the P&L; "Cancel trade" marks a mistaken entry CANCELLED. Same settings PIN and lock-out as the bot switches.
  Open P&L at AngelOne's last price. These trades are not part of the bots' Live P&L or the header totals.

**Telegram** (user's ask, 10 Dec 2026):
- 09:00 **morning view**: every bottom-15 stock with its verdict, score and idea, from the charts checked after the
  08:10 login (yesterday's candle). `SHOP_DIGEST_AT=` (empty) turns it off.
- **Reversal alert** (rings): when a stock reaches "strong reversal signs" on today's candle, 09:45-15:30, once per
  stock per day, with the signs, OI, the first likely reason and the idea with credit and margin.
  `SHOP_ALERT_LEVEL=early` also alerts early signs (and again if it turns strong); `SHOP_ALERTS=0` turns both off.
  A 🔔 marks the stocks alerted today on the tab.

Limits it respects. From 08:12 to 16:24 on weekdays (while the shared AngelOne session is saved: login 08:10, logout
16:25, VM on 08:00-16:30) it keeps refreshing whether or not the tab is open, so the page is current when you look
(`SHOP_MARKET_ALWAYS=0` = only while the tab is open). Otherwise it refreshes only while the tab was opened in the last
30 minutes.
- Google Sheets: 2 reads per sync of your sheet (every 2 min, about 60 an hour against the shared account's 3,600);
  the Shopping Trades tab rides in the dashboard's existing V2 batch read; a record or close is 1-3 writes.
- AngelOne, market hours only, through the session the 8:10 login saved (it never logs in): one batched LTP call every
  5 minutes, OI every 15 minutes (futures + about 30 strikes per stock in batches of 50, plus 4 OI build-up calls and
  1 put-call-ratio call), one margin call per idea per hour. About 100-150 price calls an hour, 2-3% of the account's
  5,000, all counted in the shared `state/ao_quota.json` meter. If the whole account has already used 85% of its
  hourly limit (`SHOP_AO_MAX_PCT`), the tab waits and retries a minute later (the bots slow themselves from 80%),
  showing the last prices with their time meanwhile.
- Daily candles (changed 17 Dec 2026 after "exceeding access rate" / Yahoo 429 left 10 of 15 cards empty): the
  finished candles (before today) are fetched **once a day** per stock and kept in `state/shop_candles.json`, so
  about 16 AngelOne history calls a day instead of 16 every 15 minutes. AngelOne's historical API first
  (getCandleData, shared with the bots: ORB Retest every minute, Adaptive, ETF, HM), calls `SHOP_CANDLE_GAP` 1.2 s
  apart; a refused call waits 3 s, then 10 s, and after a third refusal AngelOne history rests `SHOP_CANDLE_REST`
  (300 s). Yahoo is the backup, calls `SHOP_YAHOO_GAP` 3 s apart, a 429 is not retried and Yahoo then rests
  `SHOP_YAHOO_REST` (900 s). **Today's candle** for NIFTY and all 15 comes from ONE batched AngelOne FULL quote
  (open/high/low/last/volume) every 15 min from 08:12 to 16:24 (3 h otherwise), counted in the meter. If both
  sources fail, the last saved candles are used and the tab says from which day; with nothing saved at all, each
  card shows "No chart data" with the reason (AngelOne's and Yahoo's answer). Either way it tries again every
  3 minutes in that window. If no shared session is saved by 09:15 (the 08:10 login failed), the chart
  check logs in once (at most every 10 min, never after 16:24) and saves the session for everyone, the same
  fallback the bots use after 09:14 (`SHOP_AO_LOGIN=0` turns it off, `SHOP_AO_LOGIN_FROM=09:15`). News every 30 min. The scrip master (40 MB) is fetched
  once a day in a child process and slimmed to `state/shop_scrip.json` (options, futures, lot sizes). The last
  results are kept in `state/shop_analysis.json`, so an evening view still shows the day's premiums and OI.

Settings (`dashboard.env`, optional): `SHOP_GSHEET_ID`, `SHOP_SYNC_SECS=120`, `SHOP_PRICE_SECS=300`,
`SHOP_MARGIN_SECS=3600`, `SHOP_OI_SECS=900`, `SHOP_NEWS_SECS=1800`, `SHOP_IDLE_MINS=30`, `SHOP_MIN_DTE=12`,
`SHOP_AO_MAX_PCT=85`, `SHOP_MARKET_ALWAYS=1`, `SHOP_ACTIVE_FROM=08:12`, `SHOP_ACTIVE_UNTIL=16:24`, `SHOP_DIGEST_AT=09:00`,
`SHOP_AO_LOGIN=1`, `SHOP_AO_LOGIN_FROM=09:15`, `SHOP_ALERTS=1`, `SHOP_ALERT_LEVEL=strong`, `SHOP_ALERT_FROM=09:45`, `SHOP_ALERT_UNTIL=15:30`, `SHOP_NEWS=0`.
Test: `python3 tests/test_dashboard_shopping.py` (offline).

## Realised P&L (tab, 17 Dec 2026)

Every booked trade, day by day: all bots (live and paper, each row by its own marker) plus your own RSI shopping
list option trades (V2 'Shopping Trades', CLOSED rows, by exit date). Buttons group it by **Day / Month / Year**,
pick **Real money** (live bots + your own trades), **Paper** or **All**, a date range (1M / 3M / 1Y / All) and one
strategy or all of them. Paper is never added to real money; the cards always show live bots, own trades, real
money and paper apart. Open positions are not counted until they are closed.

Where each number comes from (no new sheet tab, nothing written; `server.realised_book()`):

| Strategy | Source | Basis |
|---|---|---|
| ETF ki Dukan | Bot Log SELL / CORE_SELL rows, Net P&L | net |
| Lemonn v4 | AO_v4_Daily, Day P&L (traded days), less the charges of its AO_v4_Trades legs | net of charges (estimated) |
| Lemonn v3 | AO_Dual_v3 legs summed per day, less each leg's charges | net of charges (estimated) |
| Adaptive | Sheet1 TRADED rows, Net_PnL | net |
| Sunshine & Sunset | SnS_Paper_Daily, Day net | net |
| MACD HA, SAHI BTST, 45-21, ORB Retest, 62.5 BTST | their Daily tab, Realised today (last row of the day) | net |
| CE buy 3-min, PE buy 3-min, CE buy 5-min | OB_Daily, Realised today per Strategy (trades counted from OB_Trades) | net |
| Hilega-Milega paper | HM_Paper_Trades CLOSED, by sell date | after charges |
| RSI shopping list | Shopping Trades CLOSED, by exit date, P&L ₹ | net |

The Hilega-Milega weekly alerts are signals, not trades, so they are not in it. Test: `tests/test_dashboard_realised.py`.

## Option buyers and 62.5 BTST tabs (18 Dec 2026)

**Option buyers** shows the three intraday strategies of `option_buy/` one under the other (cards, daily P&L, P&L as %
of capital at about ₹20k per lot, trades, days), from V2 `OB_Trades` / `OB_Daily`. **62.5 BTST** is laid out like SAHI
BTST, from `B62_BTST_Trades` / `_Daily` / `_Picks`. Both are on the Overview, the Live desk and the Realised P&L tab.

**Backtests tab:** rows `ob_ce3`, `ob_pe3`, `ob_ce5`, `btst625`, `sahi_n_bn` and `mix12` (the combined mix) are in
`strategy_snapshot.json`, at the mix's lots (not 5 lots; said in each row's notes). While the sheet's 'Strategy …'
tabs do not have them, the server adds them from the snapshot.

## How it gets there

* `etf_dukan/setup_etf_dukan.sh` (already run by `startup.sh` on every boot or sync) calls
  `dashboard/setup_dashboard.sh`, which installs the `strategy-dashboard` systemd service.
  The first time, it makes a random password and sends the address and password to Telegram.
* Port 8080 is opened by a Google Cloud firewall rule made by hand in the console (VPC network ->
  Firewall): `allow-strategy-dashboard-8080`, ingress, allow TCP 8080, target tag `strategy-dashboard`.
  The VM carries the network tag `strategy-dashboard` (VM -> Edit -> Network tags). Set the rule's
  source range to `<your IP>/32` to allow only your own connection.
* Address: `https://<VM static IP>:8080` (plain `http://` if `DASH_TLS=0`), user `admin`. It is up only while the VM runs (the GCP instance schedule, 08:00 to 16:30 IST).

The page refreshes every minute (the Live desk every 30 seconds); the server caches sheet reads for 60 seconds.

**Security (8 Dec 2026 review).** The dashboard runs as the same Linux user as the trading bots, so whoever gets
past it could reach the AngelOne settings. Three layers, strongest first:
1. Firewall rule source range = your own IP (`<your IP>/32`), not `0.0.0.0/0`. Check this in the GCP console.
2. `DASH_ALLOW_IPS=<your IP>` (comma-separated IPs or ranges such as `49.36.0.0/16`) in
   `/etc/trade-config/dashboard.env`, then `sudo systemctl restart strategy-dashboard`: any other address gets 403
   before the password is even asked. Empty = everyone may try the password (the old behaviour).
3. For HTTPS with a Google sign-in and no open port, put it behind Google IAP or a Cloudflare tunnel and delete the
   8080 firewall rule.

## On the VM

```
sudo systemctl status strategy-dashboard      # is it running
journalctl -u strategy-dashboard -n 50        # its log
sudo nano /etc/trade-config/dashboard.env     # change DASH_PASSWORD, then:
sudo systemctl restart strategy-dashboard
```

Local test without Google access: `DASH_DEMO=1 DASH_PASSWORD=x python3 dashboard/server.py`, then open
`http://localhost:8080` (user `admin`, password `x`). Demo numbers are samples.
