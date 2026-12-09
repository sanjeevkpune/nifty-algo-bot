#!/usr/bin/env bash
# vm_recovery.sh  --  rebuild the trading VM (angel-one-auto-trading-bot-v2) if it is ever lost or broken.
#
# Run it in Google Cloud Shell (it has gcloud and jq, and is already logged in as you):
#     git clone https://github.com/sanjeevkpune/nifty-algo-bot.git && cd nifty-algo-bot/vm_recovery
#     bash vm_recovery.sh <command>
#
# Commands (see VM_RECOVERY.md for the full runbook):
#   capture            READ-ONLY. Saves the live VM's settings (machine type, disk, service account, scopes, tags,
#                      static IP, firewall, schedule, Bot settings) to ~/vm-recovery/vm-spec.env. No secrets saved.
#                      Run it now, while the VM is healthy, and keep a copy of the file.
#   protect            Asks first. Sets "keep boot disk when VM is deleted" + deletion protection on the live VM.
#                      Changes two settings only; does not stop, restart or touch the bots.
#   snapshot           Takes one snapshot of the boot disk now (best after 16:00 IST when the VM is off).
#   schedule-snapshots Asks first. Creates a daily snapshot schedule (16:30 IST, 14 days kept) and attaches it to the disk.
#   rebuild --from disk|snapshot[=NAME]|fresh [--yes]
#                      Creates a new VM like the old one, with its disk (or a disk restored from a snapshot, or a clean
#                      Ubuntu 24.04 disk), the static IP algo-vm-ip, the firewall rule, the on/off schedule and the
#                      Bot settings. REFUSES while the old VM still holds the IP or the disk: it never deletes or
#                      changes the old VM. Afterwards run GitHub Actions "Deploy to VM" to put the secrets back.
#   drill              Practice run: a throw-away copy "<vm>-drill" from the latest snapshot, with NO static IP,
#                      NO schedule, NO secrets, no service account, and cron + dashboard switched off at boot, so it
#                      can never trade. Refused on weekdays 08:00-16:00 IST. Delete it when done.
#
# Settings can be overridden with environment variables, e.g.  ZONE=us-central1-a bash vm_recovery.sh rebuild --from snapshot
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-streamlit-db-503313}"
VM_NAME="${VM_NAME:-angel-one-auto-trading-bot-v2}"
ZONE="${ZONE:-us-central1-c}"
STATIC_IP_NAME="${STATIC_IP_NAME:-algo-vm-ip}"
FW_RULE="${FW_RULE:-allow-strategy-dashboard-8080}"
FW_TAG="${FW_TAG:-strategy-dashboard}"
SNAP_POLICY="${SNAP_POLICY:-algo-vm-daily-snapshot}"
SPEC_DIR="${SPEC_DIR:-$HOME/vm-recovery}"
SPEC_FILE="${SPEC_FILE:-$SPEC_DIR/vm-spec.env}"
VM_USER="${VM_USER:-kumar_sanjeev_pune}"
STARTUP_URL="https://raw.githubusercontent.com/sanjeevkpune/nifty-algo-bot/main/startup.sh"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

G=(--project="$PROJECT_ID")
die()  { echo "ERROR: $*" >&2; exit 1; }
info() { echo "==> $*"; }
last() { sed 's#.*/##'; }                       # last part of a GCP resource URL
confirm() {
  [ "${ASSUME_YES:-0}" = 1 ] && return 0
  read -r -p "$1 Type yes to go ahead: " a; [ "$a" = "yes" ] || die "Stopped, nothing changed."
}
need() { command -v "$1" >/dev/null || die "$1 is not installed (use Google Cloud Shell)."; }
region_of() { echo "${1%-*}"; }
ist_hhmm() { TZ=Asia/Kolkata date +%H%M; }
ist_dow()  { TZ=Asia/Kolkata date +%u; }

load_spec() {
  if [ -f "$SPEC_FILE" ]; then
    # shellcheck disable=SC1090
    source "$SPEC_FILE"; info "Using saved settings from $SPEC_FILE (captured ${CAPTURED_AT:-?})"
  else
    echo "WARNING: $SPEC_FILE not found (capture was never run, or the file is elsewhere: set SPEC_FILE=...)."
    echo "         Falling back to defaults / environment variables. Check them below before you say yes."
  fi
  # Fallbacks when there is no spec file. MACHINE_TYPE has no safe guess: it must come from the spec or the environment.
  BOOT_DISK="${BOOT_DISK:-$VM_NAME}"
  DISK_TYPE="${DISK_TYPE:-pd-balanced}"
  DISK_SIZE_GB="${DISK_SIZE_GB:-20}"
  IMAGE_FAMILY="${IMAGE_FAMILY:-ubuntu-2404-lts-amd64}"
  IMAGE_PROJECT="${IMAGE_PROJECT:-ubuntu-os-cloud}"
  NETWORK="${NETWORK:-default}"
  SUBNET="${SUBNET:-default}"
  NETWORK_TIER="${NETWORK_TIER:-PREMIUM}"
  TAGS="${TAGS:-$FW_TAG}"
  SCOPES="${SCOPES:-cloud-platform}"
  SA_EMAIL="${SA_EMAIL:-}"
  PROVISIONING="${PROVISIONING:-STANDARD}"
  ON_HOST_MAINT="${ON_HOST_MAINT:-MIGRATE}"
  AUTO_RESTART="${AUTO_RESTART:-true}"
  SCHEDULE_POLICY="${SCHEDULE_POLICY:-algo-vm-schedule}"
  SCHED_START="${SCHED_START:-15 8 * * 1-5}"
  SCHED_STOP="${SCHED_STOP:-0 16 * * 1-5}"
  SCHED_TZ="${SCHED_TZ:-Asia/Kolkata}"
  FW_SOURCE_RANGES="${FW_SOURCE_RANGES:-0.0.0.0/0}"
  FW_ALLOW="${FW_ALLOW:-tcp:8080}"
  BOT_SETTINGS_B64="${BOT_SETTINGS_B64:-}"
  ENABLE_OSLOGIN="${ENABLE_OSLOGIN:-}"
  LABELS="${LABELS:-}"
  SECURE_BOOT="${SECURE_BOOT:-false}"; VTPM="${VTPM:-true}"; INTEGRITY="${INTEGRITY:-true}"
}

startup_script_file() {   # the repo's startup.sh: local copy if we run from a clone, else download main
  local f="$SPEC_DIR/startup.sh"
  mkdir -p "$SPEC_DIR"
  if [ -f "$HERE/../startup.sh" ]; then cp "$HERE/../startup.sh" "$f"; else curl -fsSL "$STARTUP_URL" -o "$f"; fi
  [ -s "$f" ] || die "could not get startup.sh"
  echo "$f"
}

# ---------------------------------------------------------------------------------------------------------- capture
cmd_capture() {
  need gcloud; need jq
  mkdir -p "$SPEC_DIR"; chmod 700 "$SPEC_DIR"
  local REGION; REGION=$(region_of "$ZONE")
  info "Reading $VM_NAME in $ZONE (read-only)..."
  local J; J=$(gcloud compute instances describe "$VM_NAME" --zone="$ZONE" "${G[@]}" --format=json) \
    || die "VM $VM_NAME not found in $ZONE (wrong ZONE/VM_NAME?)"
  # Keep a copy for reference, with every metadata VALUE removed (secrets live there), keys only.
  echo "$J" | jq '.metadata.items |= ((. // []) | map({key}))' > "$SPEC_DIR/instance-describe.json"

  local BOOT_DISK; BOOT_DISK=$(echo "$J" | jq -r '.disks[] | select(.boot) | .source' | last)
  local DJ; DJ=$(gcloud compute disks describe "$BOOT_DISK" --zone="$ZONE" "${G[@]}" --format=json)
  echo "$DJ" > "$SPEC_DIR/disk-describe.json"
  local SRC_IMAGE; SRC_IMAGE=$(echo "$DJ" | jq -r '.sourceImage // ""')
  local IMAGE_FAMILY="" IMAGE_PROJECT=""
  if [ -n "$SRC_IMAGE" ]; then
    IMAGE_PROJECT=$(echo "$SRC_IMAGE" | sed -n 's#.*/projects/\([^/]*\)/global/images/.*#\1#p')
    IMAGE_FAMILY=$(gcloud compute images describe "$SRC_IMAGE" --format='value(family)' 2>/dev/null || true)
  fi

  local SCHED; SCHED=$(echo "$J" | jq -r '(.resourcePolicies // [])[]' | last | head -1)
  local S_START="" S_STOP="" S_TZ=""
  if [ -n "$SCHED" ]; then
    local PJ; PJ=$(gcloud compute resource-policies describe "$SCHED" --region="$REGION" "${G[@]}" --format=json || echo '{}')
    echo "$PJ" > "$SPEC_DIR/schedule-describe.json"
    S_START=$(echo "$PJ" | jq -r '.instanceSchedulePolicy.vmStartSchedule.schedule // ""')
    S_STOP=$(echo "$PJ"  | jq -r '.instanceSchedulePolicy.vmStopSchedule.schedule // ""')
    S_TZ=$(echo "$PJ"    | jq -r '.instanceSchedulePolicy.timeZone // ""')
  else
    echo "WARNING: no instance schedule is attached to the VM."
  fi

  local FWJ; FWJ=$(gcloud compute firewall-rules describe "$FW_RULE" "${G[@]}" --format=json 2>/dev/null || echo '{}')
  echo "$FWJ" > "$SPEC_DIR/firewall-describe.json"
  local AJ; AJ=$(gcloud compute addresses describe "$STATIC_IP_NAME" --region="$REGION" "${G[@]}" --format=json 2>/dev/null || echo '{}')
  echo "$AJ" > "$SPEC_DIR/address-describe.json"

  local BS BOT_SETTINGS_B64=""; BS=$(echo "$J" | jq -r '[(.metadata.items // [])[] | select(.key=="bot-settings") | .value][0] // ""')
  [ -n "$BS" ] && BOT_SETTINGS_B64=$(printf '%s' "$BS" | base64 -w0)
  {
    echo "# Trading VM settings captured by vm_recovery.sh capture. No secrets in here."
    printf 'CAPTURED_AT=%q\n'      "$(TZ=Asia/Kolkata date '+%Y-%m-%d %H:%M IST')"
    printf 'VM_NAME=%q\n'          "$VM_NAME"
    printf 'ZONE=%q\n'             "$ZONE"
    printf 'MACHINE_TYPE=%q\n'     "$(echo "$J" | jq -r '.machineType' | last)"
    printf 'BOOT_DISK=%q\n'        "$BOOT_DISK"
    printf 'BOOT_AUTO_DELETE=%q\n' "$(echo "$J" | jq -r '.disks[] | select(.boot) | .autoDelete')"
    printf 'DISK_TYPE=%q\n'        "$(echo "$DJ" | jq -r '.type' | last)"
    printf 'DISK_SIZE_GB=%q\n'     "$(echo "$DJ" | jq -r '.sizeGb')"
    printf 'DISK_POLICIES=%q\n'    "$(echo "$DJ" | jq -r '(.resourcePolicies // []) | map(split("/")|last) | join(",")')"
    printf 'SOURCE_IMAGE=%q\n'     "$SRC_IMAGE"
    printf 'IMAGE_FAMILY=%q\n'     "${IMAGE_FAMILY:-ubuntu-2404-lts-amd64}"
    printf 'IMAGE_PROJECT=%q\n'    "${IMAGE_PROJECT:-ubuntu-os-cloud}"
    printf 'NETWORK=%q\n'          "$(echo "$J" | jq -r '.networkInterfaces[0].network' | last)"
    printf 'SUBNET=%q\n'           "$(echo "$J" | jq -r '.networkInterfaces[0].subnetwork' | last)"
    printf 'NETWORK_TIER=%q\n'     "$(echo "$J" | jq -r '.networkInterfaces[0].accessConfigs[0].networkTier // "PREMIUM"')"
    printf 'NAT_IP=%q\n'           "$(echo "$J" | jq -r '.networkInterfaces[0].accessConfigs[0].natIP // ""')"
    printf 'STATIC_IP=%q\n'        "$(echo "$AJ" | jq -r '.address // ""')"
    printf 'SA_EMAIL=%q\n'         "$(echo "$J" | jq -r '.serviceAccounts[0].email // ""')"
    printf 'SCOPES=%q\n'           "$(echo "$J" | jq -r '(.serviceAccounts[0].scopes // []) | join(",")')"
    printf 'TAGS=%q\n'             "$(echo "$J" | jq -r '(.tags.items // []) | join(",")')"
    printf 'LABELS=%q\n'           "$(echo "$J" | jq -r '(.labels // {}) | to_entries | map("\(.key)=\(.value)") | join(",")')"
    printf 'PROVISIONING=%q\n'     "$(echo "$J" | jq -r '.scheduling.provisioningModel // "STANDARD"')"
    printf 'ON_HOST_MAINT=%q\n'    "$(echo "$J" | jq -r '.scheduling.onHostMaintenance // "MIGRATE"')"
    printf 'AUTO_RESTART=%q\n'     "$(echo "$J" | jq -r '.scheduling.automaticRestart // true')"
    printf 'DELETION_PROTECTION=%q\n' "$(echo "$J" | jq -r '.deletionProtection // false')"
    printf 'SECURE_BOOT=%q\n'      "$(echo "$J" | jq -r '.shieldedInstanceConfig.enableSecureBoot // false')"
    printf 'VTPM=%q\n'             "$(echo "$J" | jq -r '.shieldedInstanceConfig.enableVtpm // true')"
    printf 'INTEGRITY=%q\n'        "$(echo "$J" | jq -r '.shieldedInstanceConfig.enableIntegrityMonitoring // true')"
    printf 'ENABLE_OSLOGIN=%q\n'   "$(echo "$J" | jq -r '[(.metadata.items // [])[] | select(.key=="enable-oslogin") | .value][0] // ""')"
    printf 'METADATA_KEYS=%q\n'    "$(echo "$J" | jq -r '(.metadata.items // []) | map(.key) | join(",")')"
    printf 'BOT_SETTINGS_B64=%q\n' "$BOT_SETTINGS_B64"
    printf 'SCHEDULE_POLICY=%q\n'  "${SCHED:-algo-vm-schedule}"
    printf 'SCHED_START=%q\n'      "${S_START:-15 8 * * 1-5}"
    printf 'SCHED_STOP=%q\n'       "${S_STOP:-0 16 * * 1-5}"
    printf 'SCHED_TZ=%q\n'         "${S_TZ:-Asia/Kolkata}"
    printf 'FW_SOURCE_RANGES=%q\n' "$(echo "$FWJ" | jq -r '(.sourceRanges // ["0.0.0.0/0"]) | join(",")')"
    printf 'FW_ALLOW=%q\n'         "$(echo "$FWJ" | jq -r '(.allowed // [{"IPProtocol":"tcp","ports":["8080"]}]) | map(.IPProtocol as $p | if .ports then (.ports[] | "\($p):\(.)") else $p end) | join(",")')"
  } > "$SPEC_FILE"
  chmod 600 "$SPEC_FILE"
  info "Saved $SPEC_FILE"
  echo; cat "$SPEC_FILE"; echo
  echo "Download it (Cloud Shell menu > Download, path $SPEC_FILE) and keep it in D:\\AI trading algo bot\\VM recovery\\."
  [ "$(echo "$J" | jq -r '.disks[] | select(.boot) | .autoDelete')" = "true" ] && \
    echo "NOTE: the boot disk is set to be DELETED together with the VM. Run 'bash vm_recovery.sh protect' to keep it."
  [ -z "$(echo "$DJ" | jq -r '(.resourcePolicies // [])[]')" ] && \
    echo "NOTE: the boot disk has no snapshot schedule. Run 'bash vm_recovery.sh schedule-snapshots'."
  return 0
}

# ---------------------------------------------------------------------------------------------------------- protect
cmd_protect() {
  need gcloud; load_spec
  echo "This will set on the LIVE VM $VM_NAME (no stop, no restart, bots keep running):"
  echo "  1. boot disk $BOOT_DISK: keep it when the VM is deleted (auto-delete off)"
  echo "  2. deletion protection on (the VM can't be deleted until you switch it off again)"
  confirm "OK?"
  gcloud compute instances set-disk-auto-delete "$VM_NAME" --zone="$ZONE" "${G[@]}" --disk="$BOOT_DISK" --no-auto-delete
  gcloud compute instances update "$VM_NAME" --zone="$ZONE" "${G[@]}" --deletion-protection
  info "Done."
}

# --------------------------------------------------------------------------------------------------------- snapshot
cmd_snapshot() {
  need gcloud; load_spec
  local name; name="${VM_NAME:0:30}-manual-$(TZ=Asia/Kolkata date +%Y%m%d-%H%M)"
  local st; st=$(gcloud compute instances describe "$VM_NAME" --zone="$ZONE" "${G[@]}" --format='value(status)' 2>/dev/null || echo "GONE")
  [ "$st" = "RUNNING" ] && echo "Note: the VM is running; the snapshot is crash-consistent (fine for state files). After 16:00 IST is best."
  info "Creating snapshot $name of disk $BOOT_DISK ..."
  gcloud compute snapshots create "$name" "${G[@]}" --source-disk="$BOOT_DISK" --source-disk-zone="$ZONE" \
    --description="Manual snapshot of the trading VM boot disk"
  info "Done: $name"
}

cmd_schedule_snapshots() {
  need gcloud; load_spec
  local REGION; REGION=$(region_of "$ZONE")
  echo "Daily snapshot of disk $BOOT_DISK at 16:30 IST (11:00 UTC, VM is off by then), kept 14 days,"
  echo "kept even if the disk itself is deleted. Policy name: $SNAP_POLICY (region $REGION). Cost: a few rupees a month."
  confirm "Create and attach it?"
  if ! gcloud compute resource-policies describe "$SNAP_POLICY" --region="$REGION" "${G[@]}" >/dev/null 2>&1; then
    gcloud compute resource-policies create snapshot-schedule "$SNAP_POLICY" "${G[@]}" --region="$REGION" \
      --daily-schedule --start-time=11:00 --max-retention-days=14 --on-source-disk-delete=keep-auto-snapshots \
      --description="Daily snapshot of the trading VM boot disk"
  fi
  gcloud compute disks add-resource-policies "$BOOT_DISK" --zone="$ZONE" "${G[@]}" --resource-policies="$SNAP_POLICY" \
    || echo "(already attached?)"
  info "Done. Snapshots appear under Compute Engine > Snapshots after 16:30 IST."
}

# ------------------------------------------------------------------------------------------------------ shared bits
latest_snapshot() {
  gcloud compute snapshots list "${G[@]}" --filter="sourceDisk~/disks/${BOOT_DISK}\$" \
    --sort-by=~creationTimestamp --limit=1 --format='value(name)'
}

create_disk_from_snapshot() {   # $1 snapshot  $2 new disk name  $3 zone
  info "Restoring disk $2 from snapshot $1 ..."
  gcloud compute disks create "$2" --zone="$3" "${G[@]}" --source-snapshot="$1" --type="$DISK_TYPE" --size="${DISK_SIZE_GB}GB"
}

# ---------------------------------------------------------------------------------------------------------- rebuild
cmd_rebuild() {
  need gcloud; need jq
  local FROM="" YES=0
  while [ $# -gt 0 ]; do case "$1" in
      --from) FROM="$2"; shift 2;;
      --from=*) FROM="${1#--from=}"; shift;;
      --yes) YES=1; shift;;
      *) die "unknown option $1";;
  esac; done
  [ -n "$FROM" ] || die "say where the disk comes from: --from disk | --from snapshot | --from snapshot=NAME | --from fresh"
  local NEW_ZONE="$ZONE"            # ZONE from the environment wins over the spec file
  load_spec
  ZONE="$NEW_ZONE"
  [ -n "${MACHINE_TYPE:-}" ] || die "MACHINE_TYPE unknown: no spec file. Set it, e.g. MACHINE_TYPE=e2-medium bash vm_recovery.sh rebuild ..."
  local REGION; REGION=$(region_of "$ZONE")

  # 1. The new VM's name must be free in this zone.
  if gcloud compute instances describe "$VM_NAME" --zone="$ZONE" "${G[@]}" >/dev/null 2>&1; then
    die "A VM named $VM_NAME still exists in $ZONE. This script never deletes it. If it is truly broken: in the console,
       make sure its boot disk is NOT deleted with it (or take a snapshot first: bash vm_recovery.sh snapshot), delete
       the VM yourself, then run this again."
  fi

  # 2. Static IP: must exist in this region and be free.
  local AJ IP
  if AJ=$(gcloud compute addresses describe "$STATIC_IP_NAME" --region="$REGION" "${G[@]}" --format=json 2>/dev/null); then
    [ "$(echo "$AJ" | jq -r '.status')" = "IN_USE" ] && die "static IP $STATIC_IP_NAME is still attached to: $(echo "$AJ" | jq -r '.users[]?' | last). Free it first (delete/stop that VM yourself)."
    IP=$(echo "$AJ" | jq -r '.address')
    [ -n "${STATIC_IP:-}" ] && [ "$IP" != "$STATIC_IP" ] && echo "WARNING: $STATIC_IP_NAME is now $IP (was $STATIC_IP). Update the IP at AngelOne SmartAPI if it is registered there."
  else
    echo "Static IP $STATIC_IP_NAME does not exist in region $REGION."
    [ "$YES" = 1 ] || confirm "Reserve a NEW static IP named $STATIC_IP_NAME? (it will be a different number: update it at AngelOne SmartAPI)"
    gcloud compute addresses create "$STATIC_IP_NAME" --region="$REGION" "${G[@]}" --network-tier="$NETWORK_TIER"
    IP=$(gcloud compute addresses describe "$STATIC_IP_NAME" --region="$REGION" "${G[@]}" --format='value(address)')
  fi

  # 3. Boot disk.
  local DISK_ARG DISK_NOTE
  case "$FROM" in
    disk)
      local DJ; DJ=$(gcloud compute disks describe "$BOOT_DISK" --zone="$ZONE" "${G[@]}" --format=json 2>/dev/null) \
        || die "disk $BOOT_DISK not found in $ZONE. Use --from snapshot (or --from fresh)."
      [ -n "$(echo "$DJ" | jq -r '(.users // [])[]')" ] && die "disk $BOOT_DISK is still attached to $(echo "$DJ" | jq -r '.users[]' | last)."
      DISK_ARG="name=$BOOT_DISK,boot=yes,auto-delete=no"; DISK_NOTE="existing disk $BOOT_DISK (all state kept)";;
    snapshot|snapshot=*)
      local SNAP="${FROM#snapshot}"; SNAP="${SNAP#=}"
      [ -n "$SNAP" ] || SNAP=$(latest_snapshot)
      [ -n "$SNAP" ] || die "no snapshot of disk $BOOT_DISK found. Use --from fresh."
      local SNAP_TIME; SNAP_TIME=$(gcloud compute snapshots describe "$SNAP" "${G[@]}" --format='value(creationTimestamp)')
      local NEWDISK; NEWDISK="${VM_NAME:0:40}-r$(TZ=Asia/Kolkata date +%y%m%d%H%M)"
      DISK_ARG="name=$NEWDISK,boot=yes,auto-delete=no"
      DISK_NOTE="new disk $NEWDISK from snapshot $SNAP ($SNAP_TIME); bot state as of that time";;
    fresh)
      DISK_ARG="name=${VM_NAME:0:40}-f$(TZ=Asia/Kolkata date +%y%m%d%H%M),image-family=$IMAGE_FAMILY,image-project=$IMAGE_PROJECT,size=${DISK_SIZE_GB}GB,type=$DISK_TYPE,boot=yes,auto-delete=no"
      DISK_NOTE="CLEAN $IMAGE_FAMILY disk: startup.sh installs everything, but state/ files (open positions, ETF book,
                SAHI overnight buys, dashboard password/cert) are GONE";;
    *) die "--from must be disk, snapshot, snapshot=NAME or fresh";;
  esac

  # 4. Show the plan.
  cat <<PLAN

  New VM        : $VM_NAME   zone $ZONE   project $PROJECT_ID
  Machine type  : $MACHINE_TYPE   ($PROVISIONING, maintenance $ON_HOST_MAINT)
  Boot disk     : $DISK_NOTE
  Static IP     : $STATIC_IP_NAME = $IP   (network $NETWORK / $SUBNET, tier $NETWORK_TIER)
  Service acct  : ${SA_EMAIL:-<project default compute SA>}   scopes ${SCOPES}
  Tags          : $TAGS
  Startup script: startup.sh from the repo
  Bot settings  : $( [ -n "$BOT_SETTINGS_B64" ] && echo "restored from capture" || echo "NONE saved: bots use startup.sh defaults until you run Bot settings" )
  Schedule      : $SCHEDULE_POLICY  start "$SCHED_START" stop "$SCHED_STOP" $SCHED_TZ
  Firewall      : $FW_RULE  $FW_ALLOW from $FW_SOURCE_RANGES to tag $FW_TAG
  Snapshots     : daily policy $SNAP_POLICY attached if it exists

PLAN
  [ "$YES" = 1 ] || confirm "Create it?"

  # 5. Disk from snapshot (created separately so its size/type follow the old disk).
  if [[ "$FROM" == snapshot* ]]; then create_disk_from_snapshot "$SNAP" "$NEWDISK" "$ZONE"; fi

  # 6. Create the VM.
  local SS; SS=$(startup_script_file)
  local MDF="startup-script=$SS"
  if [ -n "$BOT_SETTINGS_B64" ]; then echo "$BOT_SETTINGS_B64" | base64 -d > "$SPEC_DIR/bot-settings.txt"; MDF="$MDF,bot-settings=$SPEC_DIR/bot-settings.txt"; fi
  local ARGS=(compute instances create "$VM_NAME" --zone="$ZONE" "${G[@]}"
      --machine-type="$MACHINE_TYPE"
      --network-interface="network=$NETWORK,subnet=$SUBNET,address=$IP,network-tier=$NETWORK_TIER"
      --metadata-from-file="$MDF"
      --tags="$TAGS"
      --deletion-protection)
  if [ "$FROM" = fresh ]; then ARGS+=(--create-disk="$DISK_ARG"); else ARGS+=(--disk="$DISK_ARG"); fi
  if [ -n "$SA_EMAIL" ]; then ARGS+=(--service-account="$SA_EMAIL" --scopes="$SCOPES"); else ARGS+=(--scopes="$SCOPES"); fi
  [ -n "$LABELS" ] && ARGS+=(--labels="$LABELS")
  [ -n "$ENABLE_OSLOGIN" ] && ARGS+=(--metadata="enable-oslogin=$ENABLE_OSLOGIN")
  if [ "$PROVISIONING" = SPOT ]; then
    ARGS+=(--provisioning-model=SPOT --instance-termination-action=STOP)
  else
    ARGS+=(--maintenance-policy="$ON_HOST_MAINT")
    [ "$AUTO_RESTART" = true ] && ARGS+=(--restart-on-failure) || ARGS+=(--no-restart-on-failure)
  fi
  [ "$SECURE_BOOT" = true ] && ARGS+=(--shielded-secure-boot) || ARGS+=(--no-shielded-secure-boot)
  [ "$VTPM" = true ] && ARGS+=(--shielded-vtpm) || ARGS+=(--no-shielded-vtpm)
  [ "$INTEGRITY" = true ] && ARGS+=(--shielded-integrity-monitoring) || ARGS+=(--no-shielded-integrity-monitoring)
  info "Creating the VM ..."
  gcloud "${ARGS[@]}"

  # 7. Firewall rule for the dashboard (project-wide; usually still there).
  if gcloud compute firewall-rules describe "$FW_RULE" "${G[@]}" >/dev/null 2>&1; then
    info "Firewall rule $FW_RULE already exists."
  else
    info "Re-creating firewall rule $FW_RULE ..."
    gcloud compute firewall-rules create "$FW_RULE" "${G[@]}" --network="$NETWORK" --direction=INGRESS --action=ALLOW \
      --rules="$FW_ALLOW" --target-tags="$FW_TAG" --source-ranges="$FW_SOURCE_RANGES" \
      --description="Strategy Desk dashboard (password protected)"
  fi

  # 8. On/off schedule.
  if ! gcloud compute resource-policies describe "$SCHEDULE_POLICY" --region="$REGION" "${G[@]}" >/dev/null 2>&1; then
    info "Re-creating instance schedule $SCHEDULE_POLICY ..."
    gcloud compute resource-policies create instance-schedule "$SCHEDULE_POLICY" --region="$REGION" "${G[@]}" \
      --vm-start-schedule="$SCHED_START" --vm-stop-schedule="$SCHED_STOP" --timezone="$SCHED_TZ" \
      --description="Trading VM on/off (Mon-Fri)"
  fi
  gcloud compute instances add-resource-policies "$VM_NAME" --zone="$ZONE" "${G[@]}" --resource-policies="$SCHEDULE_POLICY" \
    || echo "WARNING: could not attach the schedule. Attach it in Compute Engine > Instance schedules."

  # 9. Daily snapshots on the new disk.
  local NEWBOOT; NEWBOOT=$(echo "$DISK_ARG" | sed 's/^name=\([^,]*\).*/\1/')
  if gcloud compute resource-policies describe "$SNAP_POLICY" --region="$REGION" "${G[@]}" >/dev/null 2>&1; then
    gcloud compute disks add-resource-policies "$NEWBOOT" --zone="$ZONE" "${G[@]}" --resource-policies="$SNAP_POLICY" || true
  fi

  cat <<NEXT

=== VM created: $VM_NAME  ($IP), boot disk $NEWBOOT ===
It is booting now and runs startup.sh (about 5 minutes). It has NO secrets yet. Next:
  1. GitHub > Actions > "Deploy to VM (manual)" > Run workflow > "update + re-run now"
     (puts AngelOne / Telegram / Sheets secrets back and rewrites config.env; refused 09:00-15:35 IST unless you tick force).
  2. GitHub > Actions > "Bot settings" with everything on keep: check paper/live and lots are right.
  3. GitHub > Actions > "Run all tests (after hours)" > VM: sanity + regression + UAT  (after 15:45 IST).
  4. Dashboard: https://$IP:8080  (fresh disk: new password + certificate come by Telegram).
  5. If the zone changed from us-central1-c: edit ZONE in .github/workflows/*.yml (5 files).
  6. Run 'bash vm_recovery.sh capture' again so the saved settings match the new VM.
NEXT
}

# ------------------------------------------------------------------------------------------------------------ drill
cmd_drill() {
  need gcloud; need jq
  load_spec
  local DOW HH; DOW=$(ist_dow); HH=$(ist_hhmm)
  if [ "$DOW" -le 5 ] && [ "$HH" -ge 0800 ] && [ "$HH" -le 1600 ]; then
    die "drill is refused on weekdays 08:00-16:00 IST. Run it in the evening or at the weekend."
  fi
  local NAME="${VM_NAME:0:50}-drill" SNAP; SNAP="${1:-$(latest_snapshot)}"
  [ -n "$SNAP" ] || die "no snapshot of $BOOT_DISK yet. Run: bash vm_recovery.sh snapshot"
  [ -n "${MACHINE_TYPE:-}" ] || die "MACHINE_TYPE unknown: run capture first."
  cat > "$SPEC_DIR/drill-startup.sh" <<EOF
#!/bin/bash
# DRILL VM: switch off everything that could trade or write anywhere.
systemctl disable --now cron strategy-dashboard 2>/dev/null
crontab -r -u $VM_USER 2>/dev/null
rm -f /etc/trade-config/config.env /etc/trade-config/dashboard.env /home/$VM_USER/trading-bot/service_account.json
echo "DRILL COPY of the trading VM: bots, cron and dashboard are OFF. Delete this VM when done." > /etc/motd
EOF
  echo "Drill: VM $NAME from snapshot $SNAP, ephemeral IP, no schedule, no secrets, no service account,"
  echo "cron + dashboard switched off at boot (and bots are held by boot_gate for the first 15 min anyway)."
  confirm "Create the drill VM?"
  local D; D="${NAME:0:45}-$(date +%m%d%H%M)"
  gcloud compute instances create "$NAME" --zone="$ZONE" "${G[@]}" --machine-type="$MACHINE_TYPE" \
    --create-disk="name=$D,source-snapshot=$SNAP,boot=yes,auto-delete=yes,type=$DISK_TYPE" \
    --no-service-account --no-scopes --metadata-from-file=startup-script="$SPEC_DIR/drill-startup.sh" \
    --network-interface="network=$NETWORK,subnet=$SUBNET"
  cat <<EOF

Drill VM is up. Check it (after ~1 min):
  gcloud compute ssh $NAME --zone=$ZONE --project=$PROJECT_ID --command='systemctl is-active cron; ls ~$VM_USER/trading-bot/state | head; cat /etc/motd'
Expect "inactive" for cron and your state files listed. Then delete it (its disk goes with it):
  gcloud compute instances delete $NAME --zone=$ZONE --project=$PROJECT_ID
EOF
}

case "${1:-}" in
  capture) shift; cmd_capture "$@";;
  protect) shift; cmd_protect "$@";;
  snapshot) shift; cmd_snapshot "$@";;
  schedule-snapshots) shift; cmd_schedule_snapshots "$@";;
  rebuild) shift; [ "${*}" != "${*/--yes/}" ] && ASSUME_YES=1; cmd_rebuild "$@";;
  drill) shift; cmd_drill "$@";;
  *) sed -n '2,30p' "$0"; exit 1;;
esac
