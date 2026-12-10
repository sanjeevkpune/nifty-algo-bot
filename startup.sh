#!/bin/bash
set -e

echo "=== System Optimization & Time Sync ==="
# apt waits up to 5 min for the package lock (Ubuntu's own unattended-upgrades often holds it just after a boot)
# and a failure there is only a warning: these packages are already installed, and the code update, config and
# crontab below must still run (9 Dec 2026: a held lock stopped this script before the git pull).
APT_LOCK="-o DPkg::Lock::Timeout=300"
sudo apt-get $APT_LOCK update || echo "Warning: apt-get update failed; carrying on."
# Install chrony to fix TOTP drift, along with Python and Git
sudo apt-get $APT_LOCK install -y chrony python3-pip git python3-venv openssh-client || echo "Warning: apt-get install failed; carrying on."

# Force system clock synchronization immediately
sudo systemctl enable chrony
sudo systemctl restart chrony
chronyc -a makestep

echo "=== Installing Python Dependencies ==="
# Using --break-system-packages for Ubuntu 24.04 compliance
sudo pip3 install --break-system-packages \
    requests pandas urllib3 gspread google-auth \
    pyotp SmartApi-python pandas_market_calendars
    
# Fix for fatal: $HOME not set when running as root during GCP boot
export HOME=/root

REPO_URL="https://github.com/sanjeevkpune/nifty-algo-bot.git"
USER_NAME="kumar_sanjeev_pune"
TARGET_DIR="/home/${USER_NAME}/trading-bot"

echo "1. Setting system timezone to Asia/Kolkata..."
timedatectl set-timezone Asia/Kolkata

echo "2. Allocating 2GB Swap File for memory stability..."
if [ ! -f /swapfile ]; then
    fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile
    swapon /swapfile
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "3. Installing system packages (Ubuntu 24.04 / Python 3.12)..."
export DEBIAN_FRONTEND=noninteractive
apt-get $APT_LOCK update -y || echo "Warning: apt-get update failed; carrying on."
apt-get $APT_LOCK install -y --no-install-recommends git python3-pip python3-dev build-essential cron nano curl ca-certificates \
    || echo "Warning: apt-get install failed; carrying on."

echo "4. Setting up user & cloning repository..."
# Temporarily disable exit-on-error and enable debug logging for this fragile block
set +e  
set -x  

# 4a. Create user safely (Bypass if GCP OS Login already manages it)
if ! id -u "$USER_NAME" >/dev/null 2>&1; then
    useradd -m -s /bin/bash "$USER_NAME" || echo "Warning: useradd returned non-zero, bypassing..."
fi

# 4b. Setup directory
mkdir -p "$TARGET_DIR"
git config --global --add safe.directory "$TARGET_DIR" || true
cd "$TARGET_DIR"

# 4c. Read-only access to the GitHub repo (needed once the repo is private).
# The deploy key comes from the VM metadata 'repo-deploy-key-b64', which "Deploy to VM" copies from the
# GitHub secret REPO_DEPLOY_KEY. With a key, git fetches over SSH; the key is also saved as the repo's
# core.sshCommand, so the workflows' "sudo git fetch origin main" and the Hilega-Milega paper bot use it.
# Without a key (or if SSH fails), plain HTTPS is tried, which only works while the repo is public.
# If every fetch fails the VM keeps running the code already on its disk.
REPO_SSH_URL="git@github.com:sanjeevkpune/nifty-algo-bot.git"
KEY_FILE=/etc/trade-config/repo_deploy_key
KNOWN_HOSTS=/etc/trade-config/github_known_hosts
GIT_SSH_CMD="ssh -i ${KEY_FILE} -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${KNOWN_HOSTS}"
{ set +x; } 2>/dev/null   # never print the key into the boot log
mkdir -p /etc/trade-config
USE_SSH=0
REPO_KEY_B64=$(curl -sf -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/instance/attributes/repo-deploy-key-b64")
if [ -n "$REPO_KEY_B64" ] && echo "$REPO_KEY_B64" | base64 -d > "${KEY_FILE}.new" 2>/dev/null && grep -q "PRIVATE KEY" "${KEY_FILE}.new"; then
    [ -n "$(tail -c1 "${KEY_FILE}.new")" ] && echo >> "${KEY_FILE}.new"   # ssh rejects a key without the final newline
    mv "${KEY_FILE}.new" "$KEY_FILE"
    chown ${USER_NAME}:${USER_NAME} "$KEY_FILE"
    chmod 600 "$KEY_FILE"
    # GitHub's SSH host keys from its HTTPS API (certificate-checked); ssh-keyscan only if the API is unreachable
    if curl -sf --max-time 20 https://api.github.com/meta \
         | python3 -c 'import json,sys; [print("github.com", k) for k in json.load(sys.stdin)["ssh_keys"]]' > "${KNOWN_HOSTS}.new" \
       && [ -s "${KNOWN_HOSTS}.new" ]; then
        mv "${KNOWN_HOSTS}.new" "$KNOWN_HOSTS"
    elif ssh-keyscan -t ed25519,ecdsa,rsa github.com > "${KNOWN_HOSTS}.new" 2>/dev/null && [ -s "${KNOWN_HOSTS}.new" ]; then
        mv "${KNOWN_HOSTS}.new" "$KNOWN_HOSTS"
    fi
    rm -f "${KNOWN_HOSTS}.new"
    chmod 644 "$KNOWN_HOSTS" 2>/dev/null
    [ -s "$KNOWN_HOSTS" ] && USE_SSH=1 || echo "Warning: could not get GitHub's SSH host keys; using plain HTTPS."
else
    rm -f "${KEY_FILE}.new"
    echo "No repo deploy key in the VM metadata: using plain HTTPS (works only while the repo is public)."
fi
unset REPO_KEY_B64
set -x

# 4d. Clone or Update Repository
if [ -d ".git" ]; then
    if [ "$USE_SSH" = "1" ]; then
        git remote set-url origin "$REPO_SSH_URL"
        git config core.sshCommand "$GIT_SSH_CMD"
    else
        git remote set-url origin "$REPO_URL"
        git config --unset core.sshCommand
    fi
    if git fetch origin; then
        git reset --hard origin/main || echo "Warning: Git reset failed."
    elif [ "$USE_SSH" = "1" ] && git -c core.sshCommand= fetch "$REPO_URL" "+refs/heads/main:refs/remotes/origin/main"; then
        echo "Warning: fetch with the deploy key failed (is the key added under the repo's Settings > Deploy keys?); got the code over plain HTTPS instead."
        git reset --hard origin/main || echo "Warning: Git reset failed."
    else
        echo "Warning: Git fetch failed: the VM runs the code already on its disk."
        echo "If the repo is PRIVATE, check the REPO_DEPLOY_KEY secret and run 'Deploy to VM' (update metadata only)."
    fi
else
    CLONE_STATUS=1
    if [ "$USE_SSH" = "1" ]; then
        git clone -c core.sshCommand="$GIT_SSH_CMD" "$REPO_SSH_URL" . && CLONE_STATUS=0
    fi
    if [ $CLONE_STATUS -ne 0 ]; then
        git clone "$REPO_URL" . && CLONE_STATUS=0
        [ $CLONE_STATUS -eq 0 ] && [ "$USE_SSH" = "1" ] && git remote set-url origin "$REPO_SSH_URL" && git config core.sshCommand "$GIT_SSH_CMD"
    fi
    if [ $CLONE_STATUS -ne 0 ]; then
        echo "CRITICAL ERROR: git clone failed."
        echo "If the repo is PRIVATE, add the read-only deploy key (GitHub secret REPO_DEPLOY_KEY) and run 'Deploy to VM' (update metadata only)."
        exit 1
    fi
fi

# Disable debug logging and re-enable exit-on-error
set +x  
set -e  

echo "5. Installing Python dependencies..."
pip3 install --break-system-packages -r requirements.txt || pip3 install --break-system-packages --ignore-installed -r requirements.txt

echo "6. Fetching secrets from GCP Metadata..."
META_URL="http://metadata.google.internal/computeMetadata/v1/instance/attributes"
HEADER="Metadata-Flavor: Google"

# Angel One Secrets
API_KEY=$(curl -sf -H "$HEADER" "$META_URL/api-key")
CLIENT_CODE=$(curl -sf -H "$HEADER" "$META_URL/client-code")
PIN=$(curl -sf -H "$HEADER" "$META_URL/pin")
TOTP_SECRET=$(curl -sf -H "$HEADER" "$META_URL/totp-secret")

# Shared Secrets
TELEGRAM_BOT_TOKEN=$(curl -sf -H "$HEADER" "$META_URL/telegram-token")
TELEGRAM_CHAT_ID=$(curl -sf -H "$HEADER" "$META_URL/telegram-chat")
GSHEET_ID_V2=$(curl -sf -H "$HEADER" "$META_URL/gsheet-v2")
GCP_SA_B64=$(curl -sf -H "$HEADER" "$META_URL/gcp-sa-b64")


# Decode Google Service Account JSON into the trading directory
if [ -n "$GCP_SA_B64" ]; then
    echo "$GCP_SA_B64" | base64 -d > "${TARGET_DIR}/service_account.json"
    chmod 600 "${TARGET_DIR}/service_account.json"
fi

mkdir -p /etc/trade-config
cat <<EOF > /etc/trade-config/config.env
API_KEY=${API_KEY}
CLIENT_CODE=${CLIENT_CODE}
PIN=${PIN}
TOTP_SECRET=${TOTP_SECRET}
TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN}
TELEGRAM_CHAT_ID=${TELEGRAM_CHAT_ID}
GSHEET_ID_V2=${GSHEET_ID_V2}


# --- COMPLETE BOT CONFIGURATION VARIABLES ---
PAPER_MODE=0
PAPER_SLIPPAGE_PTS=0.5
NUM_LOTS=4
FALLBACK_LOT_SIZE=65
ENTRY_GRACE_MIN=5
DELTA_WIDTH_MULTIPLIER=1.25
MAX_OPENING_RANGE_PTS=140.0
MAX_GAP_PERCENT=0.60
MAX_PREMIUM_LOSS_PCT=0.40
SPOT_ROLL_BUFFER=40.0
ROLL_DISTANCE_PTS=100
MAX_ROLLS_PER_SIDE=1
EXPIRY_MODE=NEXT
ORDER_MODE=MARKET
MARKET_WAIT_SECS=15
POLL_SECS=1.5
DATA_FAIL_ALERT_SECS=15
DATA_FAIL_EXIT_SECS=60
MIN_REQUIRED_MARGIN=0.0
BROKERAGE_PER_ORDER=20.0
STT_SELL_PCT=0.0015
EXCHANGE_PCT=0.000355299
EXIT_BLIND_IF_POSITIONS_UNAVAILABLE=0
POSITION_READ_TRIES=4
FLAT_VERIFY_ROUNDS=3
EOF
# Holds the AngelOne PIN and TOTP secret: readable by the bot user only (8 Dec 2026 review; was 644)
chown ${USER_NAME}:${USER_NAME} /etc/trade-config/config.env
chmod 600 /etc/trade-config/config.env

chown -R ${USER_NAME}:${USER_NAME} $TARGET_DIR
chmod +x /home/kumar_sanjeev_pune/trading-bot/cleanup_logs.sh

echo "7. Configuring Crontab for Angel One (09:39)..."
cat <<'EOF' > /tmp/crontab.txt
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# Angel One Strategy (9:39 AM IST)
39 9 * * 1-5 set -a && source /etc/trade-config/config.env && set +a && cd /home/kumar_sanjeev_pune/trading-bot && /usr/bin/python3 adaptive_strangle_v2.py >> /home/kumar_sanjeev_pune/trading-bot/algo_trade_v2.log 2>&1

# All other strategies run on AngelOne too. Their cron lines are added after this by
# setup_vm_extras.sh (called from etf_dukan/setup_etf_dukan.sh below):
#   AngelOne shared session (# AO-SESSION), Lemonn v3/v4 AngelOne (# AO-LEMONN-V3/V4),
#   Adaptive watchdog, Sunshine & Sunset (# SNS-PAPER), Hilega-Milega (# HM-PAPER),
#   hourly P&L (# HOURLY-PNL), daily summary (# VM-DAILY-SUMMARY); ETF ki Dukan by setup_etf_dukan.sh.
# The old Dhan bots (lemonn_nifty_sideways_v4_dhan.py, dhan_improved_with_filters.py) are retired
# (2 Dec 2026: every strategy runs on AngelOne) and are no longer scheduled.

# Run log cleanup daily at 00:00 AM
00 09 * * * /home/kumar_sanjeev_pune/trading-bot/cleanup_logs.sh >/dev/null 2>&1

# Check log sizes every hour against the 10MB limit using logrotate (user-mode)
0 * * * * /usr/sbin/logrotate -s /home/kumar_sanjeev_pune/trading-bot/logrotate.status /home/kumar_sanjeev_pune/trading-bot/bot_logrotate.conf >/dev/null 2>&1
EOF

crontab -u $USER_NAME /tmp/crontab.txt
rm -f /tmp/crontab.txt
systemctl enable cron
systemctl restart cron

echo "8. ETF ki Dukan bot (paper mode unless the repo variable EKD_PAPER_MODE is 0)..."
bash "${TARGET_DIR}/etf_dukan/setup_etf_dukan.sh" "${USER_NAME}" "${TARGET_DIR}" || echo "Warning: ETF ki Dukan setup failed; the other bots are unaffected."

echo "Startup script completed successfully at $(date)"
