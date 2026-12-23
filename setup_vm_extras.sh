#!/bin/bash
# setup_vm_extras.sh  --  VM-wide extras that are not tied to one bot. Idempotent: safe on every boot.
# Called (as root) from the end of etf_dukan/setup_etf_dukan.sh, which startup.sh runs on every boot,
# so changes here apply on the next boot from the repo copy, without touching startup.sh:
#     bash /home/<user>/trading-bot/setup_vm_extras.sh <user> <trading-bot dir>
#
#   1. Crontab line: daily_summary.py at 15:45 IST Mon-Fri (tagged "# VM-DAILY-SUMMARY", replaced each boot)
#   1b. Crontab lines: Hilega-Milega paper trading 09:25 and 15:30 IST Mon-Fri (tagged "# HM-PAPER")
#   1b2. Crontab lines: Hilega-Milega daily F&O scan 15:40 + back-up 16:10 IST Mon-Fri (tagged "# HM-DAILY"; old "# HM-HOURLY" lines removed)
#   1c. Crontab line: Sunshine & Sunset paper bot, every 5 min 09:00-15:55 IST Mon-Thu with flock (tagged "# SNS-PAPER");
#       one process runs the day, a crashed one is restarted and resumes from its state file
#   1d. Crontab lines: Lemonn v4 sideways straddle and Lemonn v3 dual-session on AngelOne (paper unless the
#       Bot settings workflow says live): start 09:08 / 09:12 IST Mon-Fri plus a watchdog every 10 min with flock,
#       so a crashed bot is restarted and resumes its open trade from state/ (tags "# AO-LEMONN-V4", "# AO-LEMONN-V3")
#   1i. Crontab line: Adaptive Strangle start at 09:35 IST Mon-Fri (entry 09:45), replacing startup.sh's 09:39 line
#   1h. Crontab line: MACD Heikin-Ashi monthly credit spread (paper unless the Bot settings workflow says live), every
#       5 min 09:00-15:55 IST Mon-Fri with flock (tag "# MACD-HA"); each run is one short check, positions are NRML
#   1m. Crontab lines: SAHI BTST option buying (NIFTY / BANKNIFTY / SENSEX, paper unless the Bot settings workflow says
#       live): start 09:07 IST Mon-Fri plus a watchdog every 5 min 09:00-15:55 with flock (tag "# SAHI-BTST"); one
#       process runs the day, a crashed or VM-restarted one resumes from sahi_btst/state (overnight buys included)
#   1n. Crontab line: 45-21 DTE NIFTY monthly strangle (paper unless the Bot settings workflow says live), every 5 min
#       09:00-15:55 IST Mon-Fri with flock (tag "# STRANGLE-45-21"); each run is one short check, positions are NRML and
#       held for weeks in strangle_45_21/state (entry / stop / exit only at 15:15)
#   1p. Crontab lines: ORB Retest credit spread (NIFTY weekly, INTRADAY, paper unless the Bot settings workflow says
#       live): start 09:10 IST Mon-Fri plus a watchdog every 5 min 09:00-15:55 with flock (tag "# ORB-RETEST"); one
#       process runs the day (09:15-15:30), a crashed or VM-restarted one rebuilds the range from candles
#   1t. Crontab lines: option buyers (option_buy/option_buy_bot.py: CE 3-min, PE 3-min, CE 5-min on NIFTY, INTRADAY,
#       each paper unless the Bot settings workflow says live): start 09:11 IST Mon-Fri plus a watchdog every 5 min
#       09:00-15:55 with flock (tag "# OPTION-BUY"); one process runs the day (09:15-15:30), a restarted one rebuilds
#       its candles from AngelOne and resumes each strategy from option_buy/state
#   1u. Crontab lines: 62.5 BTST (btst625/btst625_bot.py, SAHI engine, NRML, paper unless the Bot settings workflow says
#       live): start 09:09 IST Mon-Fri plus a watchdog every 5 min 09:00-15:55 with flock (tag "# BTST625"); overnight
#       buys resume from btst625/state
#   1o. Crontab line: live_ledger_check.py at 15:48 IST Mon-Fri: every LIVE trade in the bots' own tabs is also in
#       the V2 tab "Live P&L"; lost rows are added from the own tabs + one Telegram note (tag "# LIVE-LEDGER-CHECK")
#   1r. m.Stock paper TEST bot (no order code): /etc/trade-config/mstock.env from the VM metadata (chmod 600), read-only
#       check 09:20 and test straddle 09:30 + watchdog every 10 min to 15:10 IST Mon-Fri (tag "# MSTOCK-TEST"), only once
#       the four MSTOCK_* GitHub secrets exist
#   1l. Crontab line: pnl_tracker.py at 15:50 IST Mon-Fri, live and paper P&L per bot to the V2 tab "P&L by mode" (tag "# PNL-BY-MODE")
#   1q. Crontab line: fill_report.py at 15:52 IST Mon-Fri: every live order's price at order time (fill_log.py, logged by
#       ao_session for all bots) against its fill from the order book -> V2 tab "Fills" + one Telegram line per bot
#       (tag "# FILL-REPORT")
#   1t. Crontab lines: ₹40L Plan B (plan40l/plan40l.py, read-only): 08:32 margin cover + withdrawal reserve check,
#       15:57 pot values (ETF / HM / liquid / cash) + month-end ₹1L withdrawal plan (tag "# PLAN40L").
#   1r. (retired 19 Dec 2026, lines removed) ₹30L plan (plan30l/plan30l.py, read-only): 08:30 margin cover check (pledged reserve + cash vs
#       the live bots' and the plan's option margin, 50% cash rule; Telegram alert when short) and 15:55 account
#       value record + month-end salary reminder (tag "# PLAN30L")
#   1s. Crontab lines: dashboard/shop_autorecord.py at 15:54 IST Mon-Fri (back-up 16:15, flock): the user's own AngelOne
#       trades in RSI shopping-list stocks (trade book + position book, read only, shared session) -> V2 tab
#       "Shopping Trades" (new legs, exits, P&L; no duplicates with the Record button) + one Telegram note (tag "# SHOP-AUTOREC")
#   2. journald capped at 200 MB / 30 days (system logs were unbounded on the 20 GB disk)
#   3. apt package cache emptied (the boot's apt-get install leaves .deb files behind)
#   4. boot_gate.sh put in front of every bot's cron line, then /run/trading-bot-ready written: after a VM restart
#      no bot starts until config.env and the paper/live settings are fully written (or 15 min after boot)
set -u

USER_NAME="${1:-kumar_sanjeev_pune}"
TARGET_DIR="${2:-/home/${USER_NAME}/trading-bot}"

echo "=== VM extras ==="

echo "1. Daily summary cron line (3:45 pm IST, Mon-Fri)..."
CRON_LINE="45 15 * * 1-5 cd ${TARGET_DIR} && /usr/bin/python3 daily_summary.py >> ${TARGET_DIR}/daily_summary.log 2>&1 # VM-DAILY-SUMMARY"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# VM-DAILY-SUMMARY" ; echo "${CRON_LINE}" ) | crontab -u "${USER_NAME}" -

echo "1b. Hilega-Milega paper trading cron lines (9:25 am and 3:30 pm IST, Mon-Fri)..."
mkdir -p "${TARGET_DIR}/hilega_milega/logs" && chown "${USER_NAME}" "${TARGET_DIR}/hilega_milega/logs" 2>/dev/null || true
HM_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/hm_paper.lock /usr/bin/python3 hilega_milega/hm_paper.py >> ${TARGET_DIR}/hilega_milega/logs/paper.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# HM-PAPER" ; \
  echo "25 9 * * 1-5 ${HM_CMD} # HM-PAPER" ; echo "30 15 * * 1-5 ${HM_CMD} # HM-PAPER" ) | crontab -u "${USER_NAME}" -

echo "1b2. Hilega-Milega daily F&O scan cron lines (15:40 IST + back-up 16:10, Mon-Fri; the hourly scan was dropped 10 Dec 2026)..."
HMD_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/hm_daily.lock /usr/bin/timeout 600 /usr/bin/python3 hilega_milega/hm_daily.py >> ${TARGET_DIR}/hilega_milega/logs/daily_scan.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v -e "# HM-HOURLY" -e "# HM-DAILY" ; \
  echo "40 15 * * 1-5 ${HMD_CMD} # HM-DAILY" ; echo "10 16 * * 1-5 ${HMD_CMD} # HM-DAILY" ) | crontab -u "${USER_NAME}" -

echo "1c. Sunshine & Sunset paper bot cron line (every 5 min 9:00-15:55 IST, Mon-Thu)..."
mkdir -p "${TARGET_DIR}/sunshine_sunset/logs" && chown "${USER_NAME}" "${TARGET_DIR}/sunshine_sunset/logs" 2>/dev/null || true
SNS_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/sns_paper.lock /usr/bin/python3 sunshine_sunset/sns_paper.py >> ${TARGET_DIR}/sunshine_sunset/logs/paper.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# SNS-PAPER" ; \
  echo "*/5 9-15 * * 1-4 ${SNS_CMD} # SNS-PAPER" ) | crontab -u "${USER_NAME}" -

echo "1d. Lemonn v4 / v3 on AngelOne cron lines (09:08 / 09:12 IST + watchdog every 10 min, Mon-Fri)..."
AO_ENV="set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR}"
AO_V4_CMD="/bin/bash -c '${AO_ENV} && /usr/bin/flock -n /tmp/lemonn_ao_v4.lock /usr/bin/python3 lemonn_nifty_sideways_v4_angelone.py >> ${TARGET_DIR}/lemonn_ao_v4.log 2>&1'"
AO_V3_CMD="/bin/bash -c '${AO_ENV} && /usr/bin/flock -n /tmp/lemonn_ao_v3.lock /usr/bin/python3 lemonn_dual_session_v3_angelone.py >> ${TARGET_DIR}/lemonn_ao_v3.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v -e "# AO-LEMONN-V4" -e "# AO-LEMONN-V3" ; \
  echo "08 9 * * 1-5 ${AO_V4_CMD} # AO-LEMONN-V4" ; \
  echo "5-55/10 9-15 * * 1-5 ${AO_V4_CMD} # AO-LEMONN-V4" ; \
  echo "12 9 * * 1-5 ${AO_V3_CMD} # AO-LEMONN-V3" ; \
  echo "7-57/10 9-15 * * 1-5 ${AO_V3_CMD} # AO-LEMONN-V3" ) | crontab -u "${USER_NAME}" -

echo "1e. Shared AngelOne session: login 08:10, logout 16:25 IST Mon-Fri (tag # AO-SESSION; VM runs 08:00-16:30, user 10 Dec 2026)..."
mkdir -p "${TARGET_DIR}/state" && chown "${USER_NAME}" "${TARGET_DIR}/state" 2>/dev/null || true
AO_SESS_CMD="cd ${TARGET_DIR} && /usr/bin/python3 ao_session.py"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# AO-SESSION" ; \
  echo "10 8 * * 1-5 ${AO_SESS_CMD} login >> ${TARGET_DIR}/ao_session.log 2>&1 # AO-SESSION" ; \
  echo "25 16 * * 1-5 ${AO_SESS_CMD} logout >> ${TARGET_DIR}/ao_session.log 2>&1 # AO-SESSION" ) | crontab -u "${USER_NAME}" -

echo "1h. MACD Heikin-Ashi credit spread cron line (every 5 min 9:00-15:55 IST, Mon-Fri, tag # MACD-HA)..."
mkdir -p "${TARGET_DIR}/macd_ha/logs" "${TARGET_DIR}/macd_ha/state" && chown -R "${USER_NAME}" "${TARGET_DIR}/macd_ha" 2>/dev/null || true
MHA_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/macd_ha.lock /usr/bin/python3 macd_ha/macd_ha_bot.py >> ${TARGET_DIR}/macd_ha/logs/bot.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# MACD-HA" ; \
  echo "*/5 9-15 * * 1-5 ${MHA_CMD} # MACD-HA" ) | crontab -u "${USER_NAME}" -

echo "1m. SAHI BTST option buying cron lines (start 09:07 + watchdog every 5 min 9:00-15:55 IST, Mon-Fri, tag # SAHI-BTST)..."
mkdir -p "${TARGET_DIR}/sahi_btst/logs" "${TARGET_DIR}/sahi_btst/state" && chown -R "${USER_NAME}" "${TARGET_DIR}/sahi_btst" 2>/dev/null || true
SB_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/sahi_btst.lock /usr/bin/python3 sahi_btst/sahi_btst_bot.py >> ${TARGET_DIR}/sahi_btst/logs/bot.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# SAHI-BTST" ; \
  echo "07 9 * * 1-5 ${SB_CMD} # SAHI-BTST" ; \
  echo "*/5 9-15 * * 1-5 ${SB_CMD} # SAHI-BTST" ) | crontab -u "${USER_NAME}" -

echo "1n. 45-21 DTE NIFTY strangle cron line (every 5 min 9:00-15:55 IST, Mon-Fri, tag # STRANGLE-45-21)..."
mkdir -p "${TARGET_DIR}/strangle_45_21/logs" "${TARGET_DIR}/strangle_45_21/state" && chown -R "${USER_NAME}" "${TARGET_DIR}/strangle_45_21" 2>/dev/null || true
S45_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/strangle_45_21.lock /usr/bin/timeout 600 /usr/bin/python3 strangle_45_21/strangle_45_21_bot.py >> ${TARGET_DIR}/strangle_45_21/logs/bot.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# STRANGLE-45-21" ; \
  echo "*/5 9-15 * * 1-5 ${S45_CMD} # STRANGLE-45-21" ) | crontab -u "${USER_NAME}" -

echo "1p. ORB Retest credit spread cron lines (start 09:10 + watchdog every 5 min 9:00-15:55 IST, Mon-Fri, tag # ORB-RETEST)..."
mkdir -p "${TARGET_DIR}/orb_retest/logs" "${TARGET_DIR}/orb_retest/state" && chown -R "${USER_NAME}" "${TARGET_DIR}/orb_retest" 2>/dev/null || true
ORB_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/orb_retest.lock /usr/bin/python3 orb_retest/orb_retest_bot.py >> ${TARGET_DIR}/orb_retest/logs/bot.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# ORB-RETEST" ; \
  echo "10 9 * * 1-5 ${ORB_CMD} # ORB-RETEST" ; \
  echo "*/5 9-15 * * 1-5 ${ORB_CMD} # ORB-RETEST" ) | crontab -u "${USER_NAME}" -

echo "1t. Option buyers cron lines (start 09:11 + watchdog every 5 min 9:00-15:55 IST, Mon-Fri, tag # OPTION-BUY)..."
mkdir -p "${TARGET_DIR}/option_buy/logs" "${TARGET_DIR}/option_buy/state" && chown -R "${USER_NAME}" "${TARGET_DIR}/option_buy" 2>/dev/null || true
OB_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/option_buy.lock /usr/bin/python3 option_buy/option_buy_bot.py >> ${TARGET_DIR}/option_buy/logs/bot.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# OPTION-BUY" ; \
  echo "11 9 * * 1-5 ${OB_CMD} # OPTION-BUY" ; \
  echo "*/5 9-15 * * 1-5 ${OB_CMD} # OPTION-BUY" ) | crontab -u "${USER_NAME}" -

echo "1u. 62.5 BTST cron lines (start 09:09 + watchdog every 5 min 9:00-15:55 IST, Mon-Fri, tag # BTST625)..."
mkdir -p "${TARGET_DIR}/btst625/logs" "${TARGET_DIR}/btst625/state" && chown -R "${USER_NAME}" "${TARGET_DIR}/btst625" 2>/dev/null || true
B62_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/btst625.lock /usr/bin/python3 btst625/btst625_bot.py >> ${TARGET_DIR}/btst625/logs/bot.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# BTST625" ; \
  echo "9 9 * * 1-5 ${B62_CMD} # BTST625" ; \
  echo "*/5 9-15 * * 1-5 ${B62_CMD} # BTST625" ) | crontab -u "${USER_NAME}" -

echo "1i. Adaptive Strangle start 09:35 IST Mon-Fri (entry 09:45; tag # ADAPTIVE-START)..."
# 2 Dec 2026 (user): entry moved from 09:50 to 09:45, so the bot now starts at 09:35 instead of 09:39.
# startup.sh (VM metadata copy) still writes a 09:39 line; it is replaced here on every boot, so no
# metadata deploy is needed. Any non-watchdog adaptive_strangle_v2.py line is swapped for this one.
AD_START_CMD="set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/python3 adaptive_strangle_v2.py >> ${TARGET_DIR}/algo_trade_v2.log 2>&1"
( crontab -u "${USER_NAME}" -l 2>/dev/null \
    | awk '/^[[:space:]]*#/ { if (index($0, "Angel One Strategy (9:39 AM IST)")) next; print; next }
           index($0, "adaptive_strangle_v2.py") && !index($0, "--watchdog") { next }
           { print }' ; \
  echo "35 9 * * 1-5 ${AD_START_CMD} # ADAPTIVE-START" ) | crontab -u "${USER_NAME}" -

echo "1g. Adaptive Strangle watchdog (every 10 min 09:40-15:10 IST, Mon-Fri, tag # ADAPTIVE-WATCHDOG)..."
# Silent unless the bot's process died with legs open (then it squares them off) or the VM booted after the
# 09:35 start and before the 09:50 entry cut-off (09:45 entry + 5 min grace).
AD_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/adaptive_strangle.lock /usr/bin/python3 adaptive_strangle_v2.py --watchdog >> ${TARGET_DIR}/algo_trade_v2.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# ADAPTIVE-WATCHDOG" ; \
  echo "40-59/10 9 * * 1-5 ${AD_CMD} # ADAPTIVE-WATCHDOG" ; \
  echo "*/10 10-14 * * 1-5 ${AD_CMD} # ADAPTIVE-WATCHDOG" ; \
  echo "0-10/10 15 * * 1-5 ${AD_CMD} # ADAPTIVE-WATCHDOG" ) | crontab -u "${USER_NAME}" -

echo "1j. Hourly consolidated P&L of every option strategy (10:15-15:15 IST, Mon-Fri, tag # HOURLY-PNL)..."
HP_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/hourly_pnl.lock /usr/bin/timeout 120 /usr/bin/python3 hourly_pnl.py >> ${TARGET_DIR}/hourly_pnl.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# HOURLY-PNL" ; \
  echo "15 10-15 * * 1-5 ${HP_CMD} # HOURLY-PNL" ) | crontab -u "${USER_NAME}" -

echo "1k. Holidays + key event days to the V2 sheet tab 'Market Calendar' (09:00 IST Mon-Fri, tag # MARKET-CALENDAR)..."
MC_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/timeout 120 /usr/bin/python3 market_calendar_sync.py >> ${TARGET_DIR}/market_calendar.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# MARKET-CALENDAR" ; \
  echo "00 9 * * 1-5 ${MC_CMD} # MARKET-CALENDAR" ) | crontab -u "${USER_NAME}" -

echo "1o. Day-end check that every LIVE trade is in the V2 'Live P&L' tab; adds lost ones from the bots' own tabs (15:48 IST Mon-Fri, tag # LIVE-LEDGER-CHECK)..."
LC_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/timeout 180 /usr/bin/python3 live_ledger_check.py >> ${TARGET_DIR}/live_ledger_check.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# LIVE-LEDGER-CHECK" ; \
  echo "48 15 * * 1-5 ${LC_CMD} # LIVE-LEDGER-CHECK" ) | crontab -u "${USER_NAME}" -

echo "1l. Live and paper P&L of every bot, kept apart, to the V2 sheet tab 'P&L by mode' (15:50 IST Mon-Fri, tag # PNL-BY-MODE)..."
PT_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/timeout 180 /usr/bin/python3 pnl_tracker.py >> ${TARGET_DIR}/pnl_tracker.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# PNL-BY-MODE" ; \
  echo "50 15 * * 1-5 ${PT_CMD} # PNL-BY-MODE" ) | crontab -u "${USER_NAME}" -

echo "1r. m.Stock test bot (paper only): credentials from the VM metadata, cron lines (tag # MSTOCK-TEST)..."
# GitHub secrets MSTOCK_API_KEY / MSTOCK_CLIENT_CODE / MSTOCK_PASSWORD / MSTOCK_TOTP_SECRET reach the VM metadata
# through the "Deploy to VM" workflow. They go to their own file, readable by the bot user only (not config.env).
# Until all four exist nothing m.Stock-related is scheduled. The test bot has no order code; it never trades.
MS_META="http://metadata.google.internal/computeMetadata/v1/instance/attributes"
ms_meta() { curl -sf -H "Metadata-Flavor: Google" "${MS_META}/$1" 2>/dev/null || true; }
MS_ENV=/etc/trade-config/mstock.env
MS_KEY=$(ms_meta mstock-api-key); MS_CLIENT=$(ms_meta mstock-client-code)
MS_PASS=$(ms_meta mstock-password); MS_TOTP=$(ms_meta mstock-totp-secret)
if [ -n "${MS_KEY}" ] && [ -n "${MS_CLIENT}" ] && [ -n "${MS_PASS}" ] && [ -n "${MS_TOTP}" ]; then
    mkdir -p /etc/trade-config
    umask 077
    printf 'MSTOCK_API_KEY=%s\nMSTOCK_CLIENT_CODE=%s\nMSTOCK_PASSWORD=%s\nMSTOCK_TOTP_SECRET=%s\n' \
        "${MS_KEY}" "${MS_CLIENT}" "${MS_PASS}" "${MS_TOTP}" > "${MS_ENV}"
    umask 022
    chown "${USER_NAME}" "${MS_ENV}" 2>/dev/null || true
    chmod 600 "${MS_ENV}"
    mkdir -p "${TARGET_DIR}/mstock_test/logs" "${TARGET_DIR}/mstock_test/state" && chown -R "${USER_NAME}" "${TARGET_DIR}/mstock_test" 2>/dev/null || true
    MS_CHECK_CMD="cd ${TARGET_DIR} && /usr/bin/timeout 300 /usr/bin/python3 mstock_test/mstock_check.py --telegram >> ${TARGET_DIR}/mstock_test/logs/check.log 2>&1"
    MS_BOT_CMD="cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/mstock_test.lock /usr/bin/python3 mstock_test/mstock_paper_straddle.py >> ${TARGET_DIR}/mstock_test/logs/bot.log 2>&1"
    ( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# MSTOCK-TEST" ; \
      echo "20 9 * * 1-5 ${MS_CHECK_CMD} # MSTOCK-TEST" ; \
      echo "30 9 * * 1-5 ${MS_BOT_CMD} # MSTOCK-TEST" ; \
      echo "*/10 10-14 * * 1-5 ${MS_BOT_CMD} # MSTOCK-TEST" ; \
      echo "0-10/10 15 * * 1-5 ${MS_BOT_CMD} # MSTOCK-TEST" ) | crontab -u "${USER_NAME}" -
    echo "  m.Stock settings written, test bot scheduled"
else
    crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# MSTOCK-TEST" | crontab -u "${USER_NAME}" -
    echo "  m.Stock secrets not set: nothing scheduled"
fi

echo "1q. Slippage report: price at order time vs fill for every live order, to the V2 sheet tab 'Fills' (15:52 IST Mon-Fri, tag # FILL-REPORT)..."
FR_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/timeout 180 /usr/bin/python3 fill_report.py >> ${TARGET_DIR}/fill_report.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# FILL-REPORT" ; \
  echo "52 15 * * 1-5 ${FR_CMD} # FILL-REPORT" ) | crontab -u "${USER_NAME}" -

echo "1s. Shopping list: record the user's own AngelOne trades in shopping-list stocks in the V2 tab 'Shopping Trades' (15:54 + back-up 16:15 IST Mon-Fri, tag # SHOP-AUTOREC)..."
SA_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/shop_autorecord.lock /usr/bin/timeout 180 /usr/bin/python3 dashboard/shop_autorecord.py >> ${TARGET_DIR}/shop_autorecord.log 2>&1'"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# SHOP-AUTOREC" ; \
  echo "54 15 * * 1-5 ${SA_CMD} # SHOP-AUTOREC" ; \
  echo "15 16 * * 1-5 ${SA_CMD} # SHOP-AUTOREC" ) | crontab -u "${USER_NAME}" -

echo "1r. ₹30L plan crons retired (replaced by the ₹40L Plan B controller, 19 Dec 2026; plan30l/ kept for the record)..."
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# PLAN30L" ) | crontab -u "${USER_NAME}" -

echo "1t0. ₹40L Plan B settings (dashboard Live desk -> Bot settings workflow -> metadata bot-settings -> config.env)..."
# The same metadata text as the bot settings, checked by .github/scripts/bot_settings.py (PLAN_KEYS) before it is saved.
# A key that is not saved is removed from config.env, so each bot falls back to its own default. If the metadata cannot
# be read, nothing is touched. EKD_CAPITAL / EKD_START_DATE are used by etf_dukan/setup_etf_dukan.sh instead.
P4_CONF=/etc/trade-config/config.env
if [ -f "${P4_CONF}" ] && P4_SET=$(curl -sf -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/bot-settings" 2>/dev/null); then
    for K in PLAN40L_MODE PLAN40L_START_DATE PLAN40L_WITHDRAW PLAN40L_WITHDRAW_FROM_MONTH PLAN40L_RESERVE_MONTHS \
             PLAN40L_LIQUID_VALUE PLAN40L_CASH_KEEP HM_PAPER_CAPITAL HM_PAPER_SLOTS EKD_WITHDRAWAL; do
        V=$(printf '%s\n' "${P4_SET}" | tr -d '\r ' | grep -E "^${K}=[0-9a-z-]+$" | tail -1 | cut -d= -f2)
        sed -i "/^${K}=/d" "${P4_CONF}"
        if [ -n "${V}" ]; then echo "${K}=${V}" >> "${P4_CONF}"; echo "  ${K}=${V}"; fi
    done
fi

echo "1t. ₹40L Plan B: margin cover + reserve check 08:32, pot values / month-end ₹1L withdrawal plan 15:57 IST Mon-Fri (tag # PLAN40L)..."
P4_CMD="/bin/bash -c 'set -a && source /etc/trade-config/config.env && set +a && cd ${TARGET_DIR} && /usr/bin/flock -n /tmp/plan40l.lock /usr/bin/timeout 300 /usr/bin/python3 plan40l/plan40l.py"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# PLAN40L" ; \
  echo "32 8 * * 1-5 ${P4_CMD} check >> ${TARGET_DIR}/plan40l.log 2>&1' # PLAN40L" ; \
  echo "57 15 * * 1-5 ${P4_CMD} snapshot >> ${TARGET_DIR}/plan40l.log 2>&1' # PLAN40L" ) | crontab -u "${USER_NAME}" -

echo "1f. Dhan bots (Lemonn v4 / v3 on Dhan) kept out of the crontab (user, 2 Dec 2026: everything on AngelOne)..."
# startup.sh no longer writes their lines and their files were deleted on 8 Dec 2026 (git history has them); this only
# comments out a line left in a crontab from before 2 Dec 2026.
crontab -u "${USER_NAME}" -l 2>/dev/null \
    | sed -E '/^[^#].*(lemonn_nifty_sideways_v4_dhan\.py|dhan_improved_with_filters\.py)/s/^/# DHAN-OFF /' \
    | crontab -u "${USER_NAME}" -

echo "2. journald size limit..."
mkdir -p /etc/systemd/journald.conf.d
cat <<'EOF' > /etc/systemd/journald.conf.d/90-trading-bot.conf
# Written by trading-bot/setup_vm_extras.sh
[Journal]
SystemMaxUse=200M
MaxRetentionSec=30day
EOF
systemctl restart systemd-journald 2>/dev/null || true

echo "3. apt cache..."
apt-get clean 2>/dev/null || true

echo "4. Boot gate in front of every bot's cron line, then 'boot setup finished' flag..."
# After a VM restart cron runs at once, while startup.sh is still rewriting config.env and applying the
# paper/live settings. boot_gate.sh holds each bot back until the flag below exists (max 15 min after boot).
# Lines that already have the gate, comments and the log housekeeping lines are left as they are.
GATE="/bin/sh ${TARGET_DIR}/boot_gate.sh &&"
crontab -u "${USER_NAME}" -l 2>/dev/null | awk -v gate="${GATE}" '
    /^[[:space:]]*#/ || /^[A-Z_]+=/ || NF < 6 || index($0, "boot_gate.sh") || !index($0, "python3") { print; next }
    { n = 0; pos = 0
      for (i = 1; i <= 5; i++) { match(substr($0, pos + 1), /^[[:space:]]*[^[:space:]]+/); pos += RLENGTH }
      print substr($0, 1, pos) " " gate substr($0, pos + 1) }' | crontab -u "${USER_NAME}" -
touch /run/trading-bot-ready 2>/dev/null || true

df -h / | tail -1 | awk '{print "Disk: " $3 " used of " $2 " (" $5 ")"}'
echo "VM extras done."
