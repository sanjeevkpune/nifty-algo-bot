# Rebuilding the trading VM

If the VM `angel-one-auto-trading-bot-v2` (project `streamlit-db-503313`, zone `us-central1-c`) is ever lost,
corrupted or deleted, `vm_recovery.sh` builds a new one just like it: same machine type, zone, service account,
scopes, network tags, startup script, Bot settings, the same static IP `algo-vm-ip`, the dashboard firewall rule
and the 08:15-16:00 on/off schedule, with the old disk (or a copy restored from a snapshot).

The script never deletes, stops or restarts the live VM. `rebuild` refuses to start while a VM of that name
still exists or still holds the IP or the disk.

Run everything in **Google Cloud Shell** (console.cloud.google.com, the `>_` button at the top right). It already has
`gcloud`, `jq` and your login:

```bash
git clone https://github.com/sanjeevkpune/nifty-algo-bot.git
cd nifty-algo-bot/vm_recovery
```

If the repo is private, the clone asks for a login: run `gh auth login` in Cloud Shell first (pick GitHub.com, HTTPS,
log in with a browser), or give your GitHub user name and a fine-grained token with "Contents: Read" when asked.
A rebuilt VM gets its read-only deploy key back with everything else when you run **Deploy to VM**.

## Do once now, while the VM is healthy (10 minutes)

| Step | Command | What it does |
|---|---|---|
| 1 | `bash vm_recovery.sh capture` | **Read-only.** Saves the VM's real settings to `~/vm-recovery/vm-spec.env` (machine type, disk, IP, service account, scopes, tags, schedule, firewall, Bot settings). No secrets. Download that file (Cloud Shell `⋮` > Download) and keep it in `D:\AI trading algo bot\VM recovery\`. |
| 2 | `bash vm_recovery.sh protect` | Asks first. Ticks "keep the boot disk when the VM is deleted" and turns on deletion protection. GCP's default deletes the disk with the VM, and the disk holds all bot state. Bots keep running. |
| 3 | `bash vm_recovery.sh schedule-snapshots` | Asks first. Daily snapshot of the disk at 16:30 IST (VM is off), kept 14 days, and kept even if the disk is deleted. Usually under ₹150 a month (snapshots only store changes). |
| 4 | `bash vm_recovery.sh snapshot` | Optional: one snapshot right now (best after 16:00 IST). |
| 5 | `bash vm_recovery.sh drill` | Optional practice, evenings or weekends only: makes a throw-away copy `…-drill` from the latest snapshot with no static IP, no schedule, no secrets, no service account, and cron + dashboard switched off at boot, so it cannot trade. Check it, then delete it with the command it prints. |

Run `capture` again after you change the VM (machine type, Bot settings, schedule), so the file stays current.

## On the bad day

1. **Decide what is wrong.** VM won't start, disk is corrupted, VM deleted by mistake, zone outage.
2. **If the old VM still exists but is broken:** take a snapshot first (`bash vm_recovery.sh snapshot`), then delete
   the VM yourself in the console. In the delete dialog make sure the boot disk is **kept** (step 2 above does this
   for you; deletion protection must be switched off first: VM > Edit > untick "Enable deletion protection").
   The static IP `algo-vm-ip` is kept automatically when a VM is deleted.
3. **Rebuild**, picking where the disk comes from:

   | Command | Use when | Bot state (`state/` files) |
   |---|---|---|
   | `bash vm_recovery.sh rebuild --from disk` | The old disk is fine (VM deleted, disk kept) | Kept exactly |
   | `bash vm_recovery.sh rebuild --from snapshot` | Disk lost or damaged: restores the newest snapshot | As of that snapshot (yesterday 16:30) |
   | `bash vm_recovery.sh rebuild --from snapshot=NAME` | A specific older snapshot | As of that snapshot |
   | `bash vm_recovery.sh rebuild --from fresh` | No disk and no snapshot | Lost: clean Ubuntu 24.04, startup.sh installs everything |

   It shows the plan and asks `yes` before creating anything. If the saved file is not in `~/vm-recovery/`
   (new Cloud Shell), upload your copy there first. If the zone itself is down: `ZONE=us-central1-a bash vm_recovery.sh rebuild --from snapshot`
   (same region keeps the static IP; then change `ZONE:` in the 5 workflow files under `.github/workflows/`).
4. **Put the secrets back:** GitHub > Actions > **Deploy to VM (manual)** > Run workflow > *update + re-run now*.
   Secrets are not in the script or the snapshot metadata; they come only from GitHub Secrets. During market
   hours it refuses unless you tick *force*.
5. **Check:** GitHub Actions **Bot settings** with everything on *keep* (paper/live and lots are right), then
   **Run all tests (after hours)** > VM sanity + regression + UAT after 15:45 IST. Dashboard: `https://<IP>:8080`.
6. If the static IP number changed (only when `algo-vm-ip` itself was released), update it wherever it is
   registered, e.g. the AngelOne SmartAPI app's static IP.
7. Run `bash vm_recovery.sh capture` again for the new VM.

## Good to know

* Option positions are at AngelOne, not on the VM. If the VM dies mid-day, Adaptive's backup stops and the Lemonn
  exchange stops stay at AngelOne; check open positions in the AngelOne app while you rebuild.
* The new VM's first boot runs before the secrets are back, so the bots fail to log in until step 4. That is expected.
* A restored or fresh disk gets the Bot settings saved by `capture`. Without a capture file the bots use the
  `startup.sh` defaults until you run Bot settings.
* Settings can be overridden with environment variables: `PROJECT_ID`, `VM_NAME`, `ZONE`, `STATIC_IP_NAME`,
  `MACHINE_TYPE`, `SPEC_FILE`, `SNAP_POLICY`.
