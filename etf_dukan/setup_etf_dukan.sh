#!/bin/bash
# setup_etf_dukan.sh  --  set up / refresh the ETF ki Dukan bot on the VM. Idempotent: safe on every boot.
# Called by startup.sh (as root) after the repo is cloned and the main crontab is written:
#     bash /home/<user>/trading-bot/etf_dukan/setup_etf_dukan.sh <user> <trading-bot dir>
#
# Settings come from GCP instance metadata, written by .github/workflows/vm-deploy.yml from repo
# Variables (not secret) and Secrets. Every one has a safe default, so nothing has to be set by hand:
#   ekd-paper-mode   vars.EKD_PAPER_MODE    default 1 (paper). Only the exact value 0 turns on live orders.
#   ekd-start-date   vars.EKD_START_DATE    default auto (the first day this script creates the records)
#   ekd-capital      vars.EKD_CAPITAL       default 4000000
#   ekd-gsheet-id    vars.EKD_GSHEET_ID     default: the ETF ki Dukan tracker sheet
#   ekd-api-key      secrets.EKD_API_KEY    optional separate SmartAPI app key; else the shared API_KEY is used
#   bot-settings     written by the "Bot settings (paper/live, lots)" workflow (.github/workflows/bot-settings.yml):
#                    paper/live and lots for every bot, KEY=number lines. It wins over the values above and over
#                    the defaults startup.sh writes into config.env (PAPER_MODE, NUM_LOTS, DHAN_PAPER_MODE, ...,
#                    SNS_PAPER_MODE, SNS_LOTS for the Sunshine & Sunset bot, AO_V3_* / AO_V4_* for the Lemonn
#                    bots on AngelOne, MHA_PAPER_MODE / MHA_LOTS for the MACD Heikin-Ashi credit spread bot,
#                    OB_CE3/OB_PE3/OB_CE5 _PAPER_MODE / _LOTS (option buyers, option_buy/), B62_PAPER_MODE / B62_LOTS
#                    (62.5 BTST, btst625/), MIX12_ON (strategy mix switch, mix12/: 0 = no new trades by the mix bots),
#                    SB_PAPER_MODE / SB_LOTS / SB_INDEX_SET (1 NIFTY + 2 BANKNIFTY + 4 SENSEX) for the SAHI BTST option-buying bot, S45_PAPER_MODE / S45_LOTS (and ORB_PAPER_MODE / ORB_LOTS, ORB Retest credit spread, default paper 3 lots) for the
#                    45-21 DTE NIFTY strangle bot; missing = paper, 5 lots (SAHI and the strangle: 1 lot)).
# AngelOne login, Telegram and the Google service account are the ones startup.sh already writes
# (/etc/trade-config/config.env and <trading-bot>/service_account.json).
set -u

USER_NAME="${1:-kumar_sanjeev_pune}"
TARGET_DIR="${2:-/home/${USER_NAME}/trading-bot}"
BOT_DIR="${TARGET_DIR}/etf_dukan"
DEFAULT_SHEET="1ZEWLugBHiPSsX5letLn_u7zU3dj06u9brASqJM1uo_k"
META_URL="http://metadata.google.internal/computeMetadata/v1/instance/attributes"

meta() { curl -sf -H "Metadata-Flavor: Google" "${META_URL}/$1" 2>/dev/null || true; }

# Paper/live and lots from the "Bot settings" workflow. Only known keys with whole-number values are used.
for _ in 1 2 3; do BOT_SETTINGS=$(meta bot-settings); [ -n "${BOT_SETTINGS}" ] && break; sleep 2; done
setting() { printf '%s\n' "${BOT_SETTINGS}" | tr -d '\r ' | grep -E "^$1=[0-9]+$" | tail -1 | cut -d= -f2; }

echo "=== Bot settings (paper/live, lots) from the workflow ==="
CONF=/etc/trade-config/config.env
if [ -z "${BOT_SETTINGS}" ]; then
    echo "None saved yet: startup.sh defaults stay."
elif [ -f "${CONF}" ]; then
    for KEY in PAPER_MODE NUM_LOTS DHAN_PAPER_MODE DHAN_NUM_LOTS DHAN_V4_LIVE DHAN_V4_NUM_LOTS SNS_PAPER_MODE SNS_LOTS \
               AO_V3_PAPER_MODE AO_V3_NUM_LOTS AO_V4_PAPER_MODE AO_V4_NUM_LOTS MHA_PAPER_MODE MHA_LOTS \
               SB_PAPER_MODE SB_LOTS SB_INDEX_SET S45_PAPER_MODE S45_LOTS ORB_PAPER_MODE ORB_LOTS ORB_TOL_PCT \
               OB_CE3_PAPER_MODE OB_CE3_LOTS OB_PE3_PAPER_MODE OB_PE3_LOTS OB_CE5_PAPER_MODE OB_CE5_LOTS \
               B62_PAPER_MODE B62_LOTS MIX12_ON MIX12_PAUSED; do
        VAL=$(setting "${KEY}")
        [ -n "${VAL}" ] || continue
        # Replace the line in place (some bots read config.env themselves and keep the FIRST value).
        if grep -q "^${KEY}=" "${CONF}"; then
            sed -i "s/^${KEY}=.*/${KEY}=${VAL}/" "${CONF}"
        else
            echo "${KEY}=${VAL}" >> "${CONF}"
        fi
        echo "  ${KEY}=${VAL}"
    done
fi
# 22 Dec 2026: if the saved settings do not say whether the Adaptive Strangle is live or paper (not read, or never
# saved), it runs on PAPER and the phone rings. It used to fall back to LIVE with startup.sh's 4 lots.
if [ -f "${CONF}" ] && ! printf '%s\n' "${BOT_SETTINGS}" | tr -d '\r ' | grep -qE '^PAPER_MODE=[0-9]+$'; then
    sed -i '/^PAPER_MODE=/d' "${CONF}"
    echo "PAPER_MODE=1" >> "${CONF}"
    MSG="🚨 Saved Bot settings could not be read at boot: Adaptive Strangle is on PAPER. Check the Bot settings, and check AngelOne for open positions."
    echo "${MSG}"
    ( set -a; . "${CONF}"; set +a; cd "${TARGET_DIR}" && timeout 30 python3 -c 'import sys, notify; notify.send("BOOT", sys.argv[1])' "${MSG}" ) \
        || echo "Warning: Telegram alert not sent."
fi
# 8 Dec 2026 review: config.env holds the AngelOne PIN and TOTP secret. startup.sh writes it world-readable (644);
# here it becomes readable by the bot user only (every bot, cron line, the dashboard and the test workflow run as
# that user; root still reads it). Runs on every boot right after startup.sh writes the file.
if [ -f "${CONF}" ]; then
    chown "${USER_NAME}:${USER_NAME}" "${CONF}" 2>/dev/null || true
    chmod 600 "${CONF}"
fi

# Optional separate SmartAPI app key for the Lemonn v3/v4 AngelOne bots (GitHub secret LEMONN_AO_API_KEY, pushed
# by the Deploy to VM workflow). Gives them their own request allowance, apart from the live Adaptive Strangle.
LEMONN_AO_KEY=$(meta lemonn-ao-api-key)
if [ -n "${LEMONN_AO_KEY}" ] && [ -f "${CONF}" ]; then
    sed -i '/^LEMONN_AO_API_KEY=/d' "${CONF}"
    echo "LEMONN_AO_API_KEY=${LEMONN_AO_KEY}" >> "${CONF}"
    echo "  LEMONN_AO_API_KEY set (separate SmartAPI app for the Lemonn AngelOne bots)"
fi

echo "=== ETF ki Dukan bot: setup ==="
if [ ! -f "${BOT_DIR}/etf_dukan_bot.py" ]; then
    echo "ETF bot code not found in ${BOT_DIR}; skipping."
    exit 0
fi

PAPER=$(meta ekd-paper-mode);  [ "${PAPER}" = "0" ] || PAPER=1
START=$(meta ekd-start-date);  [ -n "${START}" ] || START=auto
CAPITAL=$(meta ekd-capital);   [ -n "${CAPITAL}" ] || CAPITAL=4000000
SHEET=$(meta ekd-gsheet-id);   [ -n "${SHEET}" ] || SHEET="${DEFAULT_SHEET}"
EKD_KEY=$(meta ekd-api-key)
# The workflow's ETF settings win over the repo variable.
S_PAPER=$(setting EKD_PAPER_MODE); if [ -n "${S_PAPER}" ]; then PAPER="${S_PAPER}"; [ "${PAPER}" = "0" ] || PAPER=1; fi
BUY_AMT=$(setting EKD_BUY_AMOUNT)
AVG_AMT=$(setting EKD_AVG_AMOUNT)
# So do the ETF capital and start date saved on the dashboard (used only when new records are created below).
S_CAPITAL=$(setting EKD_CAPITAL); [ -z "${S_CAPITAL}" ] || CAPITAL="${S_CAPITAL}"
S_START=$(printf '%s\n' "${BOT_SETTINGS}" | tr -d '\r ' | grep -E '^EKD_START_DATE=[0-9]{4}-[0-9]{2}-[0-9]{2}$' | tail -1 | cut -d= -f2)
[ -z "${S_START}" ] || START="${S_START}"

echo "1. Python packages (already installed by startup.sh; this only fills gaps)..."
pip3 install --break-system-packages -q smartapi-python pyotp requests gspread google-auth logzero websocket-client pycryptodome \
    || echo "Warning: pip install returned non-zero (packages may already be present)."

echo "2. Folders..."
mkdir -p "${BOT_DIR}/state/backups" "${BOT_DIR}/locks" "${BOT_DIR}/logs" "${BOT_DIR}/cache"

echo "3. Writing /etc/trade-config/etf_dukan.env (paper mode = ${PAPER})..."
mkdir -p /etc/trade-config
cat <<ENVEOF > /etc/trade-config/etf_dukan.env
# Written by etf_dukan/setup_etf_dukan.sh on every boot. Edit the repo Variables, not this file.
EKD_PAPER_MODE=${PAPER}
EKD_HOME=${BOT_DIR}
EKD_SERVICE_ACCOUNT_FILE=${TARGET_DIR}/service_account.json
EKD_GSHEET_ID=${SHEET}
EKD_SHEET_MODE=tracker
EKD_SIGNAL_POLICY=bot
EKD_BROKER_CASH_FLOOR=500000
ENVEOF
if [ -n "${EKD_KEY}" ]; then echo "EKD_API_KEY=${EKD_KEY}" >> /etc/trade-config/etf_dukan.env; fi
if [ -n "${BUY_AMT}" ]; then echo "EKD_BUY_AMOUNT=${BUY_AMT}" >> /etc/trade-config/etf_dukan.env; fi
if [ -n "${AVG_AMT}" ]; then echo "EKD_AVG_AMOUNT=${AVG_AMT}" >> /etc/trade-config/etf_dukan.env; fi
chown root:"${USER_NAME}" /etc/trade-config/etf_dukan.env
chmod 640 /etc/trade-config/etf_dukan.env

chown -R "${USER_NAME}:${USER_NAME}" "${BOT_DIR}"

echo "4. Records: restore from the sheet if this VM has none, else create them (never overwrites)..."
MODE_NAME=paper; [ "${PAPER}" = "0" ] && MODE_NAME=live
STATE_FILE="${BOT_DIR}/state/${MODE_NAME}_state.json"
if [ ! -f "${STATE_FILE}" ]; then
    sudo -u "${USER_NAME}" -H bash -c "cd '${BOT_DIR}' && /usr/bin/python3 etf_dukan_bot.py restore-state --if-missing" \
        || echo "Warning: restore-state failed."
fi
sudo -u "${USER_NAME}" -H bash -c "cd '${BOT_DIR}' && /usr/bin/python3 etf_dukan_bot.py init --if-missing --capital '${CAPITAL}' --start '${START}'" \
    || echo "Warning: init failed."

echo "5. Crontab lines (2:45 pm IST + watchdog every 5 min 2:50-3:15 pm, Mon-Fri; VM clock is Asia/Kolkata)..."
# The watchdog is silent unless the VM was off at 2:45 (it starts the day) or a restart / crash cut today's
# run short (it resumes it, at most twice; a finished or skipped day is never run again).
CRON_LINE="45 14 * * 1-5 cd ${BOT_DIR} && /usr/bin/flock -n /tmp/etf_dukan.lock /usr/bin/python3 etf_dukan_bot.py run >> ${BOT_DIR}/logs/cron.log 2>&1 # EKD-ETF-DUKAN"
WD_LINE="50-55/5 14 * * 1-5 cd ${BOT_DIR} && /usr/bin/flock -n /tmp/etf_dukan.lock /usr/bin/python3 etf_dukan_bot.py run --watchdog >> ${BOT_DIR}/logs/cron.log 2>&1 # EKD-ETF-DUKAN"
WD_LINE2="0-15/5 15 * * 1-5 cd ${BOT_DIR} && /usr/bin/flock -n /tmp/etf_dukan.lock /usr/bin/python3 etf_dukan_bot.py run --watchdog >> ${BOT_DIR}/logs/cron.log 2>&1 # EKD-ETF-DUKAN"
# Live only (the command does nothing in paper): record shares you sold by hand that day, after the close.
HS_LINE="50 15 * * 1-5 cd ${BOT_DIR} && /usr/bin/flock -n /tmp/etf_dukan.lock /usr/bin/timeout 600 /usr/bin/python3 etf_dukan_bot.py hand-sync >> ${BOT_DIR}/logs/cron.log 2>&1 # EKD-ETF-DUKAN"
( crontab -u "${USER_NAME}" -l 2>/dev/null | grep -v "# EKD-ETF-DUKAN" ; echo "${CRON_LINE}" ; echo "${WD_LINE}" ; echo "${WD_LINE2}" ; echo "${HS_LINE}" ) \
    | crontab -u "${USER_NAME}" -

echo "ETF ki Dukan bot ready (mode ${MODE_NAME}, sheet ${SHEET})."

# VM-wide extras: 3:45 pm daily summary cron line, journald size limit. Its failure never affects the bots.
if [ -f "${TARGET_DIR}/setup_vm_extras.sh" ]; then
    bash "${TARGET_DIR}/setup_vm_extras.sh" "${USER_NAME}" "${TARGET_DIR}" \
        || echo "Warning: VM extras setup failed; the bots are unaffected."
fi

# Strategy Desk dashboard (separate service, port 8080). Its failure never affects the bots.
if [ -f "${TARGET_DIR}/dashboard/setup_dashboard.sh" ]; then
    bash "${TARGET_DIR}/dashboard/setup_dashboard.sh" "${USER_NAME}" "${TARGET_DIR}" \
        || echo "Warning: dashboard setup failed; the bots are unaffected."
fi
