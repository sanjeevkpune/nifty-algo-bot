#!/bin/bash
# cleanup_logs.sh  --  daily disk housekeeping for ~/trading-bot (cron as the bot user, 09:00 IST, as startup.sh sets it;
# no bot is mid-trade then). Deletes only old runtime files; never today's state, the Dhan token cache,
# the ETF bot's records (state/*_state.json) or the trade CSVs.
# System-wide limits (journald size, apt cache) are set by setup_vm_extras.sh as root on every boot.
#
# Ages (days) can be changed in config.env: CLEAN_SMARTAPI_DAYS, CLEAN_STATE_DAYS, CLEAN_LOCK_DAYS, CLEAN_REPORT_DAYS.
# run_all_tests.py checks (sanity "VM housekeeping") that every bot's log is rotated and its per-day files are
# covered here; add a new bot's per-day file pattern below when you add a bot.

[ -f /etc/trade-config/config.env ] && { set -a; source /etc/trade-config/config.env 2>/dev/null; set +a; }

PROJECT_DIR="${CLEAN_PROJECT_DIR:-/home/kumar_sanjeev_pune/trading-bot}"
LOGS_DIR="$PROJECT_DIR/logs"
SMARTAPI_DAYS="${CLEAN_SMARTAPI_DAYS:-3}"   # SmartAPI's logs/<date>/ folders
STATE_DAYS="${CLEAN_STATE_DAYS:-45}"        # Dhan bots' daily state/lemonn_*_<yyyymmdd>.json
LOCK_DAYS="${CLEAN_LOCK_DAYS:-10}"          # adaptive strangle run_lock_<date>_*.json
REPORT_DAYS="${CLEAN_REPORT_DAYS:-30}"      # run_all_tests.py reports logs/test_report_*.txt
OUT="$PROJECT_DIR/cleanup.log"

log() { echo "$(date '+%F %T') $*" >> "$OUT"; }
before=$(df -P / | awk 'NR==2 {print $5}')

# 1. SmartAPI date folders (logs/2026-11-20/app.log ...)
if [ -d "$LOGS_DIR" ]; then
    find "$LOGS_DIR" -mindepth 1 -maxdepth 1 -type d -mtime +"$SMARTAPI_DAYS" -exec rm -rf {} +
    find "$LOGS_DIR" -maxdepth 1 -type f -name "test_report_*.txt" -mtime +"$REPORT_DAYS" -delete   # run_all_tests.py
fi

# 2. Adaptive strangle daily lock files (the daily summary only needs today's)
find "$PROJECT_DIR" -maxdepth 1 -name "run_lock_*.json" -type f -mtime +"$LOCK_DAYS" -delete

# 3. Per-day state files of the option bots and leftovers from interrupted saves (dhan_token.json and
#    ao_session.json are kept; ao_session.json is replaced every morning)
if [ -d "$PROJECT_DIR/state" ]; then
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "lemonn_*_2*.json" -mtime +"$STATE_DAYS" -delete   # Lemonn v3/v4 (AngelOne + Dhan)
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "macd_v2_2*.json" -mtime +"$STATE_DAYS" -delete    # MACD v2 hourly P&L export
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "sahi_btst_2*.json" -mtime +"$STATE_DAYS" -delete  # SAHI BTST hourly P&L export
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "s45_2*.json" -mtime +"$STATE_DAYS" -delete        # 45-21 DTE strangle hourly P&L export
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "orb_retest_2*.json" -mtime +"$STATE_DAYS" -delete # ORB Retest hourly P&L export
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "ob_*_2*.json" -mtime +"$STATE_DAYS" -delete # option buyers P&L exports
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "btst625_2*.json" -mtime +"$STATE_DAYS" -delete # 62.5 BTST P&L export
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "ao_master_*.json*" -mtime +3 -delete   # Lemonn AngelOne scrip-master copies
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "ms_master_*.json*" -mtime +3 -delete   # m.Stock scrip-master copies
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "mstock_session_*.json" -mtime +1 -delete   # m.Stock day tokens
    find "$PROJECT_DIR/state" -maxdepth 1 -type f -name "*.tmp" -mtime +1 -delete
fi

# 3b. Sunshine & Sunset per-day state and skip flags (its trades are also in the Google Sheet)
if [ -d "$PROJECT_DIR/sunshine_sunset/state" ]; then
    find "$PROJECT_DIR/sunshine_sunset/state" -maxdepth 1 -type f \( -name "sns_2*.json" -o -name "sns_skip_*.flag" \) \
         -mtime +"$STATE_DAYS" -delete
    find "$PROJECT_DIR/sunshine_sunset/state" -maxdepth 1 -type f -name "*.tmp" -mtime +1 -delete
fi

# 3c. m.Stock paper test bot: per-day state (its days are also in the Google Sheet)
if [ -d "$PROJECT_DIR/mstock_test/state" ]; then
    find "$PROJECT_DIR/mstock_test/state" -maxdepth 1 -type f -name "mstock_paper_2*.json" -mtime +"$STATE_DAYS" -delete
    find "$PROJECT_DIR/mstock_test/state" -maxdepth 1 -type f -name "*.tmp" -mtime +1 -delete
fi

# 4. Rotated logs that logrotate left behind (it keeps 8 / 60 days; this is a safety net)
find "$PROJECT_DIR" "$PROJECT_DIR/etf_dukan/logs" "$PROJECT_DIR/dashboard" "$PROJECT_DIR/hilega_milega/logs" \
     "$PROJECT_DIR/sunshine_sunset/logs" "$PROJECT_DIR/macd_ha/logs" "$PROJECT_DIR/sahi_btst/logs" "$PROJECT_DIR/strangle_45_21/logs" "$PROJECT_DIR/orb_retest/logs" "$PROJECT_DIR/mstock_test/logs" "$PROJECT_DIR/option_buy/logs" "$PROJECT_DIR/btst625/logs" -maxdepth 1 -type f \
     \( -name "*.log.[0-9]*" -o -name "*.log-*" \) -mtime +60 -delete 2>/dev/null

# 5. ETF ki Dukan bot: old daily locks, price caches and state backups (the state file itself is never touched)
EKD_DIR="$PROJECT_DIR/etf_dukan"
if [ -d "$EKD_DIR" ]; then
    find "$EKD_DIR/locks" -maxdepth 1 -name "run_*.json" -type f -mtime +10 -delete 2>/dev/null
    find "$EKD_DIR/cache" -maxdepth 1 -name "closes_*.json" -type f -mtime +3 -delete 2>/dev/null
    find "$EKD_DIR/state/backups" -maxdepth 1 -name "*.json" -type f -mtime +30 -delete 2>/dev/null
fi

# 6. Python caches
find "$PROJECT_DIR" -type d -name "__pycache__" -prune -mtime +7 -exec rm -rf {} + 2>/dev/null

# 7. Keep this script's own log short
[ -f "$OUT" ] && [ "$(wc -l < "$OUT")" -gt 500 ] && tail -n 200 "$OUT" > "$OUT.tmp" && mv "$OUT.tmp" "$OUT"

after=$(df -P / | awk 'NR==2 {print $5}')
log "cleanup done: disk ${before} -> ${after} used"

# 8. Disk alert: one Telegram message if the disk is still above DISK_WARN_PCT (default 80%)
pct=${after%\%}
if [ -n "$pct" ] && [ "$pct" -ge "${DISK_WARN_PCT:-80}" ] && [ -n "$TELEGRAM_BOT_TOKEN" ] && [ -n "$TELEGRAM_CHAT_ID" ]; then
    top=$(du -sh "$PROJECT_DIR"/* "$PROJECT_DIR"/etf_dukan/* 2>/dev/null | sort -rh | head -5 | tr '\t' ' ' | tr '\n' ';')
    curl -s -m 10 -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
        --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" \
        --data-urlencode "text=⚠️ VM disk ${after} full after the daily cleanup. Biggest: ${top}" >/dev/null
fi
exit 0
