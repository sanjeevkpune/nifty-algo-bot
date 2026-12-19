#!/usr/bin/env python3
"""
62.5 BTST option buying (NIFTY) on AngelOne  --  PAPER by default (no orders); LIVE only when B62_PAPER_MODE=0,
which the "Bot settings (paper/live, lots)" workflow sets when LIVE is typed in its confirm box.

The user's Strategy 4 "Nifty option buy BTST", BASE rules (chosen 18 Dec 2026 for the strategy mix; project memory
option-buying-strategy4-btst.md). Backtest on the user's 1-minute data, Jan 2020 - Oct 2026, 1 lot (~65 units),
Rs20/order + current charges: 1,182 trades, 42% winners, net Rs5.38L (Rs4.65L at 0.5% slippage), DD -45k.
  * 09:20: for NIFTY, note the CE and the PE (separately) whose premium is closest to Rs62.5; a side is skipped
    when that premium is not within Rs50-75. Tie -> the cheaper one. Expiry: the nearest one AFTER today (on an
    expiry day the next weekly).
  * Buy when the premium reaches 1.5x the noted price, any time 09:20-15:25. Both sides may trigger the same day;
    one entry per side per day. No cap on how far above the trigger the buy is (base rules).
  * Stop loss 50% below the buy price, watched until the exit (also the next morning 09:15-09:25).
  * Exit at 09:25 on the next trading day. No target, no trail.
  * Size: B62_LOTS (default 1).

It runs the SAHI BTST engine (sahi_btst/sahi_btst_bot.py: NRML orders, resting exchange SL on the buy day, own
quantity netting, hand-close detection, paper/live state parking) with these rules and its own name, state,
sheet tabs and Telegram tag. Only these B62_* settings are read: B62_ENABLED, B62_PAPER_MODE, B62_LOTS.
The strategy mix switch (mix12/) can stop new buys at any time; an open buy is still sold the next morning.

Process: cron 09:09 (setup_vm_extras.sh, tag # BTST625) plus a watchdog every 5 minutes 09:00-15:55
(flock /tmp/btst625.lock); a restarted bot carries on from btst625/state (overnight buys included).

Output:
  * btst625/state/btst625_state.json     open buys, closed trades, each day's picks and realised P&L.
  * state/btst625_<yyyymmdd>.json         today's open legs + realised P&L (hourly P&L, dashboard).
  * Google Sheet GSHEET_ID_V2: B62_BTST_Trades, B62_BTST_Daily, B62_BTST_Picks (same columns as SAHI BTST's).

Usage:  python3 btst625/btst625_bot.py           run the day (what cron runs)
        python3 btst625/btst625_bot.py status    print the state file
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


def _read_env(path):
    out = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass
    return out


def own(name, default):
    """B62_* setting: process environment first, then config.env, then the default."""
    v = os.environ.get(name)
    if v is None or not v.strip():
        v = _read_env(os.environ.get("B62_CONFIG_ENV", "/etc/trade-config/config.env")).get(name)
    return default if v is None or not str(v).strip() else str(v).strip()


RULES = {
    # identity
    "SB_BOT_ID": "btst625", "SB_BOT_NAME": "62.5 BTST", "SB_ID_PREFIX": "B62", "SB_TAB_PREFIX": "B62_BTST",
    "SB_EMOJI": "🌙",
    "SB_STATE_DIR": own("B62_STATE_DIR", os.path.join(HERE, "state")),
    "SB_SIBLING_STATES": own("B62_SIBLING_STATES", os.path.join(REPO, "sahi_btst", "state", "sahi_btst_state.json")),
    # switches (from the Bot settings workflow)
    "SB_ENABLED": own("B62_ENABLED", "1"), "SB_PAPER_MODE": own("B62_PAPER_MODE", "1"), "SB_LOTS": own("B62_LOTS", "1"),
    # NIFTY only (never the SAHI index choice)
    "SB_INDICES": "NIFTY", "SB_INDEX_SET": "1", "SB_INDEX_SET_KEY": "B62_INDEX_SET",
    # the base rules
    "SB_PREMIUM_PCT": "0", "SB_TARGET_PREMIUM": "62.5", "SB_PREMIUM_MIN": "50", "SB_PREMIUM_MAX": "75",
    "SB_TRIGGER_X": "1.5", "SB_SL_PCT": "50", "SB_MAX_ABOVE_TRIGGER_PCT": "0", "SB_GAP_SL_PCT": "0",
    "SB_TRAIL_PCT": "0", "SB_PICK_AT": "09:20", "SB_ENTRY_FROM": "09:20", "SB_ENTRY_UNTIL": "15:25",
    "SB_EXIT_FROM": "09:15", "SB_EXIT_BY": "09:25",
}


def configure():
    """Set the engine's SB_* settings (overriding anything config.env says for SAHI BTST)."""
    for k, v in RULES.items():
        os.environ[k] = v
    for k in ("SB_STATE_DIR", "SB_SHARED_STATE_DIR"):
        if os.environ.get(k.replace("SB_", "B62_")):
            os.environ[k] = os.environ[k.replace("SB_", "B62_")]


configure()
sys.path.insert(0, os.path.join(REPO, "sahi_btst"))
sys.path.insert(0, REPO)
import sahi_btst_bot as engine  # noqa: E402

if __name__ == "__main__":
    sys.exit(engine.main(sys.argv))
