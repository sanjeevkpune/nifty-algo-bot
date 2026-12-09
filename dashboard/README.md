# Strategy Desk (dashboard on the VM)

One password-protected page for every bot in this repo, served by the trading VM on port 8080.

Paper and live rows share each bot's tab, every row marked (Paper column, Mode column or the version text).
Live and paper P&L are kept apart and both kept for good (user's choice, 3 Dec 2026):
- The header shows two totals: **Live money** (every live trade of every bot) and **Paper** (every paper trade,
  including the paper history of bots that are live now), each with "today so far".
- Each card shows the P&L of the bot's current mode, then "Live ₹x · Paper ₹y · today ₹z".
- "Today" for a bot that is trading right now = booked + open legs at the last price (before charges), read from
  the same state files as the hourly Telegram P&L (`hourly_pnl.py`), refreshed every 2 minutes. Open-leg prices come
  from the shared AngelOne session only if one is already saved; the dashboard never logs in. Once the bot is flat
  and has written its row for today, the sheet's figure is used.
- `pnl_tracker.py` (cron 15:50 IST Mon-Fri, tag `# PNL-BY-MODE`) writes the same numbers to the V2 tab
  **P&L by mode**: one row per bot per day (Today, Live total, Paper total) plus an ALL BOTS row.
The tables still list every row with its marker.

## Live desk (first tab, 9 Dec 2026)

- **Today's P&L, minute by minute.** Two lines from 9:15 to 3:45 pm: the **AngelOne account** (what AngelOne's
  positions page shows for today: real money, every product, anything placed by hand too, before charges) and
  **Live bots** (the sum of each live bot's own "today so far", the same numbers as the hourly Telegram P&L).
  Hover for each bot's figure at that minute. A thread inside `server.py` takes one point a minute on market days
  (`live_desk.py`) and keeps the day in `state/dash_pnl_<yyyymmdd>.json`, so a restart keeps the line.
- **AngelOne load.** About two read-only calls a minute (one `getPosition`, one batched LTP), only through the
  session the 9:10 `ao_session.py login` saved. The dashboard never logs in or out, so it cannot knock a bot off.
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
- **Hilega-Milega hourly buys.** Shows `hilega_milega/state/hm_hourly.json` once the hourly scanner writes it.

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

## How it gets there

* `etf_dukan/setup_etf_dukan.sh` (already run by `startup.sh` on every boot or sync) calls
  `dashboard/setup_dashboard.sh`, which installs the `strategy-dashboard` systemd service.
  The first time, it makes a random password and sends the address and password to Telegram.
* Port 8080 is opened by a Google Cloud firewall rule made by hand in the console (VPC network ->
  Firewall): `allow-strategy-dashboard-8080`, ingress, allow TCP 8080, target tag `strategy-dashboard`.
  The VM carries the network tag `strategy-dashboard` (VM -> Edit -> Network tags). Set the rule's
  source range to `<your IP>/32` to allow only your own connection.
* Address: `https://<VM static IP>:8080` (plain `http://` if `DASH_TLS=0`), user `admin`. It is up only while the VM runs (the GCP instance schedule, about 08:15 to 16:00 IST).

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
