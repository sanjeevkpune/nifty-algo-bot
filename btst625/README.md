# 62.5 BTST (base rules), NIFTY

The user's "Nifty option buy BTST" Strategy 4, base rules, chosen on 18 Dec 2026 for the strategy mix. It runs on the
SAHI BTST engine: `btst625_bot.py` sets the engine's settings and runs it under its own name, state, sheet tabs, lock
and Telegram tag. **Paper by default** (`B62_PAPER_MODE=0` + LIVE in the Bot settings workflow to go live), 1 lot.

* **9:20:** note the NIFTY CE and PE whose premium is nearest ₹62.5 (₹50-75), nearest expiry after today (on an expiry
  day the next weekly).
* **Buy** each when it reaches **1.5x** its 9:20 price, 9:20-15:25. NRML (held overnight).
* **Stop loss 50%** below the buy price, also overnight.
* **Sell** the next trading day at **9:25**. No trail, no gap SL, no premium cap.
* Backtest 1 lot, Jan 2020 - Oct 2026, 0.5% slippage: ₹4.97L, 1,182 trades, 42% win, drawdown −₹51k (since Mar 2026,
  not yet recovered: the edge is fading in 2026).

Cron (`setup_vm_extras.sh`, tag `# BTST625`): start 09:09, watchdog every 5 min, `flock /tmp/btst625.lock`; log
`btst625/logs/bot.log`. Settings: `B62_PAPER_MODE`, `B62_LOTS`, `B62_ENABLED`; `MIX12_ON=0` stops new buys.

Records: V2 tabs `B62_BTST_Trades`, `B62_BTST_Daily`, `B62_BTST_Picks`; live trades in `Live P&L` (ref `btst625-…`);
state `btst625/state/btst625_state.json`; dashboard tab **62.5 BTST**. SAHI BTST and 62.5 BTST both hold NIFTY NRML
options on one account, so each nets the other's positions (`SIBLING_STATES`), as do MACD, 45-21 and ORB.

Tests: `python3 btst625/test_btst625.py`.
