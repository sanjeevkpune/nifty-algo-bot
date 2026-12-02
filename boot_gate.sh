#!/bin/sh
# boot_gate.sh  --  "is the VM's boot setup finished?"  Exit 0 = yes, go ahead; exit 1 = not yet (silent).
#
# Why: after a VM restart, cron starts straight away, but startup.sh needs a few minutes to pull the code,
# rewrite /etc/trade-config/config.env with its defaults and then apply your paper/live + lots settings
# (bot-settings). A bot started inside that window could read half-written settings, e.g. come up in paper
# mode while it is live. setup_vm_extras.sh puts this gate in front of every bot's cron line, and writes
# /run/trading-bot-ready as its last step (/run is emptied on every boot, so the flag is per boot).
# If the setup failed and never wrote the flag, the bots go ahead anyway 15 minutes after boot.
[ -f /run/trading-bot-ready ] && exit 0
UP=$(cut -d. -f1 /proc/uptime 2>/dev/null || echo 0)
[ "${UP:-0}" -ge "${BOOT_GATE_MAX_WAIT_SECS:-900}" ] && exit 0
exit 1
