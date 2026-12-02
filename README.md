# nifty-algo-bot

Trading bots for NIFTY / SENSEX options on AngelOne (the old Dhan copies of Lemonn v3/v4 are kept but not scheduled) and the ETF ki Dukan delivery strategy (AngelOne).
They run on one Google Cloud VM that is started and stopped by a **GCP instance schedule**
(Compute Engine → Instance schedules). Every boot pulls `main`, so merged code goes live on the next start.

> This repository is **public**. Never commit credentials. All secrets live in GitHub Secrets and reach
> the VM through GCP instance metadata (see below). The root `.gitignore` blocks the usual runtime files.

## What runs (Mon to Fri, IST)

| Time | Bot | File | Broker | Mode | Log |
|---|---|---|---|---|---|
| 09:05 login, 15:45 logout | One AngelOne session shared by every AngelOne bot | `ao_session.py` | AngelOne | n/a | `ao_session.log` |
| 09:08 → exit 15:06 + watchdog every 10 min | NIFTY sideways ATM straddle (Lemonn v4) | `lemonn_nifty_sideways_v4_angelone.py` | AngelOne | Paper unless `AO_V4_PAPER_MODE=0` | `lemonn_ao_v4.log` |
| 09:12 → afternoon exit 15:03 + watchdog every 10 min | NIFTY + SENSEX dual-session strangle (Lemonn v3) | `lemonn_dual_session_v3_angelone.py` | AngelOne | Paper unless `AO_V3_PAPER_MODE=0` | `lemonn_ao_v3.log` |
| 09:39 → exit 15:00 | Adaptive strangle | `adaptive_strangle_v2.py` | AngelOne | `PAPER_MODE` in config.env (startup.sh sets 0 = live) | `algo_trade_v2.log` |
| 09:00 → exit 15:08, Mon-Thu (cron every 5 min, flock) | Sunshine & Sunset: NIFTY Mon/Tue, SENSEX Wed/Thu, expiry day + day before only | `sunshine_sunset/sns_paper.py` | AngelOne | Paper unless `SNS_PAPER_MODE=0` (Bot settings workflow) | `sunshine_sunset/logs/paper.log` |
| every 5 min 09:15-15:40 (cron, flock); roll 15:15 | MACD Heikin-Ashi monthly NIFTY credit spread, positional (NRML) | `macd_ha/macd_ha_bot.py` | AngelOne | Paper unless `MHA_PAPER_MODE=0` (Bot settings workflow) | `macd_ha/logs/bot.log` |
| 09:25 and 15:30 | Hilega-Milega paper trading (AngelOne prices, no orders) | `hilega_milega/hm_paper.py` | AngelOne | Paper only | `hilega_milega/logs/paper.log` |
| 14:45 (sells 15:00, buys 15:10) | ETF ki Dukan | `etf_dukan/etf_dukan_bot.py run` | AngelOne | Paper unless `EKD_PAPER_MODE=0` | `etf_dukan/logs/cron.log` |
| 15:45 | Daily summary of all bots to Telegram (reads the bots' files only) | `daily_summary.py` | none | n/a | `daily_summary.log` |
| 09:00 daily, logrotate hourly | Disk housekeeping | `cleanup_logs.sh`, `bot_logrotate.conf` | none | n/a | `cleanup.log` |

**Option exits (2 Dec 2026):** AngelOne squares off intraday positions at 15:10, so the option bots exit one after
another before it: Adaptive Strangle 15:00, Lemonn v3 afternoon 15:03, Lemonn v4 15:06, Sunshine & Sunset 15:08. From
15:09 the Lemonn bots check AngelOne before buying back, so a leg AngelOne already squared off is booked, not bought again.
The MACD HA spread is the one positional bot: its orders are CARRYFORWARD (NRML), so the 15:10 square-off does not
touch them and its 15:15 monthly roll does not clash with the 15:00-15:08 exits.

**Dhan bots off (2 Dec 2026):** everything runs on AngelOne. `startup.sh` still writes the Dhan bots' cron lines
(`lemonn_nifty_sideways_v4_dhan.py`, `dhan_improved_with_filters.py`); `setup_vm_extras.sh` comments them out on every
boot (`# DHAN-OFF`). Their files stay in the repo; set `DHAN_BOTS_ENABLED=1` in config.env to run them again.

Paper/live and size for every bot above are set with the **Bot settings (paper/live, lots)** workflow
(Actions → Bot settings → Run workflow): pick a strategy (or all), paper / live / keep, lots (option bots,
1-20) or the ETF buy amount (₹ per buy). Going live, or adding lots to a live bot, needs `LIVE` typed in the
confirm box. Every run posts the result to Telegram; run it with everything on "keep" to see the current settings.
The values are kept in the VM metadata key `bot-settings` (numbers only) and override the defaults in
`startup.sh` / the `EKD_PAPER_MODE` variable. If the VM is running outside 09:00-15:35 IST they are applied at once,
otherwise from the next boot. A bot that is already running keeps its settings until its next start.

The crontab is written by `startup.sh` (plus `etf_dukan/setup_etf_dukan.sh` for the ETF line and `setup_vm_extras.sh`
for the 15:45 summary, the shared AngelOne session, the Hilega-Milega, Sunshine & Sunset and MACD HA bots and the two Lemonn AngelOne bots) on every boot. Edit the schedule there, not on the VM.

### Many bots on one AngelOne account

The Adaptive Strangle (live), Sunshine & Sunset, MACD HA spread, ETF ki Dukan, Hilega-Milega paper and the two Lemonn AngelOne bots all
use the same AngelOne client. Rules that keep them apart (`angelone_broker.py` for the Lemonn bots):

* **One session:** `ao_session.py` logs in once at 09:05 and saves the session to `state/ao_session.json` (owner-only,
  git-ignored); every AngelOne bot reuses it and no bot logs out. A bot started before 09:05 waits for it until 09:14;
  after that the first bot logs in and saves it for the rest (file lock: one login). If AngelOne rejects the token
  mid-day, the bot takes the session another bot already renewed or logs in once (at most 4 times a day per bot); an
  order is re-sent only if the token was really bad. The 15:45 logout waits until no AngelOne bot is still running (at
  most until 15:58). `AO_SHARED_SESSION=0` in config.env = every bot logs in on its own, as before.
* **Own quantity only:** the Lemonn bots close exactly the quantity they opened, never "the whole symbol". After a restart
  and after each exit they compare AngelOne's net position with their own share, after taking off what the other bots'
  state files say they hold. They refuse a strike the live Adaptive Strangle holds, because its exit closes the whole symbol
  (it trades the next weekly expiry and these bots the nearest one, so this should not happen).
* **Margin:** before each entry the Lemonn bots ask AngelOne for the margin of the new position and compare it with the
  funds free right now (which already reflects every other bot). Live: the entry is skipped if it does not fit with 10%
  headroom. Paper: both numbers go into the sheet, so you can see what going live would need.
* **Request limits:** the Lemonn bots poll every 3 s and read the order book at most once a second. A session belongs
  to the app key it was made with, so with the shared session every bot uses `API_KEY` (the optional `LEMONN_AO_API_KEY`
  / `EKD_API_KEY` are used only with `AO_SHARED_SESSION=0`).

### GCP instance schedule (VM on/off)

The schedule must keep the VM up from before the first bot to after the 15:45 summary. GCP can run a
schedule up to 15 minutes late, so use **start 08:15 IST, stop 16:00 IST (or later), Monday to Friday**.
The instance schedule needs the Compute Engine service agent to have permission to start/stop the VM
(GCP shows a warning on the schedule page if it does not).

### Telegram

All bots send through `notify.py`: routine messages (entries, exits, status, plans) arrive **silently**,
problems (🚨 ❌ ⚠️ ⚡ or "MANUALLY") ring, and the same message is not repeated within 10 minutes.
The adaptive strangle posts a P&L update every 90 minutes while in a trade (`STATUS_EVERY_MIN`).
The 15:45 summary rings once a day. Optional config.env settings: `TG_SILENT_ROUTINE=0` (every message rings),
`TG_DEDUP_SECS`, `STATUS_EVERY_MIN`, `DISK_WARN_PCT` (default 80).

### Disk

`bot_logrotate.conf`: every `*.log` is rotated weekly or at 5 MB, 8 gzip copies, nothing older than 60 days.
`cleanup_logs.sh` (09:00): SmartAPI `logs/<date>/` after 3 days, adaptive run locks after 10, Dhan daily state
after 45, ETF caches/backups, then a Telegram alert if the disk is still above 80%. `setup_vm_extras.sh`
caps the system journal at 200 MB and empties the apt cache on every boot.

## Repository layout

```
.github/workflows/
  bot-settings.yml          Manual: paper/live and lots per bot (or all), LIVE confirm, Telegram report
  vm-deploy.yml             Manual: push startup.sh + secrets to VM metadata (optionally re-run it now)
  etf-dukan-check.yml       Manual: runs etf_dukan/check_setup.py on the VM
  hilega-milega-weekly.yml  Fri 16:45 IST (+ Sat/Mon back-ups): Hilega-Milega weekly F&O alerts to Telegram + sheet
startup.sh                  VM boot script: packages, clone/pull main, /etc/trade-config/config.env, crontab
requirements.txt            Python packages for the root bots
cleanup_logs.sh             Daily 09:00: old log folders, run locks, old state files, ETF caches, disk alert
bot_logrotate.conf          Logrotate, checked hourly (weekly or 5 MB, keep 8 compressed)
setup_vm_extras.sh          Run on boot by etf_dukan/setup_etf_dukan.sh: 15:45 summary cron line, journald cap
ao_session.py               One AngelOne session for every AngelOne bot (login 09:05, logout 15:45)
notify.py                   Shared Telegram sender (silent routine messages, no repeats)
daily_summary.py            15:45 Telegram summary of every bot

adaptive_strangle_v2.py     AngelOne adaptive strangle (file name kept: cron uses it; code is V4.4)
dhan_improved_with_filters.py  Dhan Lemonn dual-session v3 (not in the crontab since 2 Dec 2026)
lemonn_nifty_sideways_v4_dhan.py  Dhan Lemonn v4 sideways straddle (not in the crontab since 2 Dec 2026)
lemonn_nifty_sideways_v4_angelone.py  AngelOne copy of the Lemonn v4 straddle (`... check` = read-only feed check)
lemonn_dual_session_v3_angelone.py    AngelOne copy of the Lemonn v3 dual-session (`... check` = read-only feed check)
angelone_broker.py          AngelOne helper for the two Lemonn AngelOne bots (login, data, orders, shared-account rules)

test_adaptive_exit.py            Offline tests of the AngelOne strangle's exit (fake broker): python3 test_adaptive_exit.py
test_reliability.py              Read-only diagnostics for the AngelOne strangle bot
test_lemonn_dhan_connectivity.py Pre-flight checks for the Dhan v3 bot (--order-test places and cancels test orders)
test_lemonn_v4_connectivity.py   Read-only checks for the Dhan v4 bot
test_ao_session.py               Offline tests of the shared AngelOne session (fake AngelOne)
test_lemonn_angelone.py          Offline tests of the Lemonn AngelOne bots (fake AngelOne, simulated day)

etf_dukan/                  ETF ki Dukan bot, its own README, setup script and setup check
dashboard/                  Strategy Desk: password-protected dashboard on port 8080 (see dashboard/README.md)
hilega_milega/              Hilega-Milega weekly F&O alerts (alerts only, runs on GitHub, not the VM)
sunshine_sunset/            Sunshine & Sunset NIFTY/SENSEX straddle on AngelOne, paper or live (see its README)
macd_ha/                    MACD Heikin-Ashi 2h monthly NIFTY credit spread, positional, paper or live (see its README)
```

The bot scripts stay in the repository root on purpose: the crontab, the relative run-lock files
(`run_lock_*.json`), the `state/` folder (created next to each script) and `service_account.json`
all assume `~/trading-bot/<script>.py`. Moving a script means changing `startup.sh` in the same commit.

## How a deploy works

1. Merge to `main` (never push to `main` directly).
2. Next morning the GCP instance schedule starts the VM. It runs the `startup.sh` saved in its metadata, which runs
   `git reset --hard origin/main` in `~/trading-bot`, writes `/etc/trade-config/config.env`, decodes
   `service_account.json`, installs the crontab and runs `etf_dukan/setup_etf_dukan.sh` (which also runs
   `setup_vm_extras.sh` and the dashboard setup). Code changes need nothing else.
3. Only when a **GitHub Secret/Variable** or **`startup.sh` itself** changed, run the **Deploy to VM** workflow by hand
   (`update metadata only`, or `update + re-run now` to apply it to a running VM; refused 09:00-15:35 IST unless forced).

Merging during market hours is safe: the running VM only pulls on boot or a manual re-run.

## Secrets and variables (GitHub → Settings → Secrets and variables → Actions)

Secrets: `GCP_SA_KEY`, `API_KEY`, `CLIENT_CODE`, `PIN`, `TOTP_SECRET`, `DHAN_CLIENT_ID`, `DHAN_PIN`,
`DHAN_TOTP_SECRET`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GSHEET_ID_V2`, `EKD_API_KEY` (optional),
`LEMONN_AO_API_KEY` (optional: separate SmartAPI app key for the Lemonn AngelOne bots).

Variables (ETF bot): `EKD_PAPER_MODE`, `EKD_START_DATE`, `EKD_CAPITAL`, `EKD_GSHEET_ID`.

Non-secret bot settings (lots, filters, charges) are written into `config.env` by `startup.sh`.

## On the VM

```
~/trading-bot/                   this repo (main)
~/trading-bot/service_account.json   Google service account, from metadata (git-ignored)
~/trading-bot/state/             Dhan bots' daily state + token cache (git-ignored)
/etc/trade-config/config.env     all credentials and settings, rewritten on every boot
```
