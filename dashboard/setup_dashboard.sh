#!/bin/bash
# setup_dashboard.sh  --  install / refresh the Strategy Desk dashboard on the VM. Idempotent: safe on every boot.
# Called (as root) from etf_dukan/setup_etf_dukan.sh, which startup.sh already runs on every boot or sync:
#     bash <trading-bot>/dashboard/setup_dashboard.sh <user> <trading-bot dir>
#
# What it does:
#   1. Creates /etc/trade-config/dashboard.env once, with a random password (never in the repo).
#   2. Installs and (re)starts the systemd service "strategy-dashboard" (python3 dashboard/server.py, port 8080).
#   3. Adds a settings PIN (for the Live desk bot switches) and HTTPS with a self-signed certificate, once each.
#   4. Sends the address (and, the first time, the password and the PIN) to your Telegram chat.
# Port 8080 is opened by the manual GCP firewall rule "allow-strategy-dashboard-8080" (TCP 8080, VMs with
# network tag "strategy-dashboard"), made by hand in the console.
set -u

USER_NAME="${1:-kumar_sanjeev_pune}"
TARGET_DIR="${2:-/home/${USER_NAME}/trading-bot}"
DASH_DIR="${TARGET_DIR}/dashboard"
ENV_FILE="/etc/trade-config/dashboard.env"
STATE_DIR="/var/lib/strategy-dashboard"
PORT=8080

echo "=== Strategy Desk dashboard: setup ==="
[ -f "${DASH_DIR}/server.py" ] || { echo "Dashboard code not found; skipping."; exit 0; }
mkdir -p /etc/trade-config "${STATE_DIR}"

NEW_PASSWORD=""
if [ ! -s "${ENV_FILE}" ] || ! grep -q '^DASH_PASSWORD=.\+' "${ENV_FILE}"; then
    NEW_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(15))')
    cat <<ENVEOF > "${ENV_FILE}"
# Written once by dashboard/setup_dashboard.sh. Change the password here and run: sudo systemctl restart strategy-dashboard
DASH_USER=admin
DASH_PASSWORD=${NEW_PASSWORD}
DASH_PORT=${PORT}
ENVEOF
fi
# Settings PIN for the bot switches on the Live desk (made once, sent to Telegram once). Remove the line to turn
# the switches off. The switches also need DASH_GH_TOKEN (see dashboard/README.md); without it they stay off.
NEW_PIN=""
if ! grep -q '^DASH_SETTINGS_PIN=' "${ENV_FILE}"; then
    NEW_PIN=$(python3 -c 'import secrets; print(f"{secrets.randbelow(10**6):06d}")')
    printf '\n# PIN for the bot switches (Live desk). Change it here, then restart the service.\nDASH_SETTINGS_PIN=%s\n' "${NEW_PIN}" >> "${ENV_FILE}"
fi
# GitHub token for the switches: from the GitHub secret DASH_GH_TOKEN, which "Deploy to VM" puts in the VM metadata
# key dash-gh-token. Written here on every boot, so a rebuilt VM gets it back. An empty secret leaves the file alone.
META_TOKEN=$(curl -sf -H "Metadata-Flavor: Google" \
     "http://metadata.google.internal/computeMetadata/v1/instance/attributes/dash-gh-token" 2>/dev/null || true)
if [ -n "${META_TOKEN}" ] && ! grep -qxF "DASH_GH_TOKEN=${META_TOKEN}" "${ENV_FILE}"; then
    sed -i '/^DASH_GH_TOKEN=/d' "${ENV_FILE}"
    echo "DASH_GH_TOKEN=${META_TOKEN}" >> "${ENV_FILE}"
    echo "GitHub token for the switches written from the VM metadata."
fi
# HTTPS with a self-signed certificate (made once, 5 years). DASH_TLS=0 in the env file goes back to plain HTTP.
TLS_DIR=/etc/trade-config/dashboard_tls
if ! grep -q '^DASH_TLS=' "${ENV_FILE}"; then
    printf '\n# HTTPS with the self-signed certificate in %s (0 = plain HTTP)\nDASH_TLS=1\nDASH_TLS_CERT=%s/cert.pem\nDASH_TLS_KEY=%s/key.pem\n' \
        "${TLS_DIR}" "${TLS_DIR}" "${TLS_DIR}" >> "${ENV_FILE}"
fi
SCHEME=http
if grep -q '^DASH_TLS=1' "${ENV_FILE}"; then
    SCHEME=https
    if [ ! -s "${TLS_DIR}/cert.pem" ] || [ ! -s "${TLS_DIR}/key.pem" ]; then
        mkdir -p "${TLS_DIR}"
        IP_SAN=$(curl -sf -H "Metadata-Flavor: Google" \
             "http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip" || true)
        SAN="DNS:localhost,IP:127.0.0.1"; [ -n "${IP_SAN}" ] && SAN="${SAN},IP:${IP_SAN}"
        openssl req -x509 -newkey rsa:2048 -nodes -days 1825 -subj "/CN=Strategy Desk" -addext "subjectAltName=${SAN}" \
            -keyout "${TLS_DIR}/key.pem" -out "${TLS_DIR}/cert.pem" >/dev/null 2>&1 \
            && echo "Self-signed HTTPS certificate made." || { echo "Warning: certificate not made; plain HTTP."; SCHEME=http; }
    fi
    chown -R root:"${USER_NAME}" "${TLS_DIR}" 2>/dev/null; chmod 750 "${TLS_DIR}" 2>/dev/null; chmod 640 "${TLS_DIR}"/*.pem 2>/dev/null
fi
chown root:"${USER_NAME}" "${ENV_FILE}"
chmod 640 "${ENV_FILE}"

cat <<UNIT > /etc/systemd/system/strategy-dashboard.service
[Unit]
Description=Strategy Desk dashboard (port ${PORT})
After=network-online.target
Wants=network-online.target

[Service]
User=${USER_NAME}
WorkingDirectory=${DASH_DIR}
ExecStart=/usr/bin/python3 ${DASH_DIR}/server.py
Restart=always
RestartSec=5
Nice=10
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable strategy-dashboard >/dev/null 2>&1
systemctl restart strategy-dashboard
sleep 2
systemctl is-active --quiet strategy-dashboard && echo "Service running." || echo "Warning: service did not start (journalctl -u strategy-dashboard)."

# Tell the user where it is: on the first install, and whenever the address changes.
IP=$(curl -sf -H "Metadata-Flavor: Google" \
     "http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip" || true)
TG_TOKEN=$(grep -E '^TELEGRAM_BOT_TOKEN=' /etc/trade-config/config.env 2>/dev/null | cut -d= -f2-)
TG_CHAT=$(grep -E '^TELEGRAM_CHAT_ID=' /etc/trade-config/config.env 2>/dev/null | cut -d= -f2-)
LAST_URL=$(cat "${STATE_DIR}/last_url" 2>/dev/null || true)
URL="${SCHEME}://${IP}:${PORT}"
if [ -n "${IP}" ] && { [ -n "${NEW_PASSWORD}" ] || [ -n "${NEW_PIN}" ] || [ "${URL}" != "${LAST_URL}" ]; }; then
    MSG="📊 Strategy Desk dashboard: ${URL}  (user: admin)"
    [ "${SCHEME}" = "https" ] && MSG="${MSG}
It now uses HTTPS with its own certificate: the browser warns once per device (Advanced → Proceed). The page and password are then encrypted."
    [ -n "${NEW_PASSWORD}" ] && MSG="${MSG}
Password: ${NEW_PASSWORD}
Save it; it is only sent this once. It is stored on the VM in ${ENV_FILE}."
    [ -n "${NEW_PIN}" ] && MSG="${MSG}
Settings PIN for the bot switches (Live desk → Change): ${NEW_PIN}
Sent only this once; stored in ${ENV_FILE}."
    if [ -n "${TG_TOKEN}" ] && [ -n "${TG_CHAT}" ]; then
        curl -sf -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
             --data-urlencode "chat_id=${TG_CHAT}" --data-urlencode "text=${MSG}" >/dev/null \
            && echo "${URL}" > "${STATE_DIR}/last_url" && echo "Address sent to Telegram."
    else
        echo "Telegram not configured; dashboard is at ${URL}"
    fi
fi
echo "Strategy Desk ready on port ${PORT}."
