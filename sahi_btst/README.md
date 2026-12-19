# SAHI BTST option buying on AngelOne (paper or live)

`sahi_btst_bot.py` trades the "best version" of the SAHI podcast momentum option-buying idea (YouTube pPwnJt68Y9o)
that the user picked on 7 Dec 2026, on **NIFTY, BANKNIFTY and SENSEX, 1 lot each**. Bought in the afternoon, sold the
next morning (BTST).

Backtest of these exact rules on the user's own 1-minute option data (Jan 2020 - Oct 2026, 3 indices together, 5 lots,
net of ₹20/order + GST + statutory charges and 0.5% slippage each side): **₹61.6L net**, out-of-sample 2025-26 ₹8.2L,
worst drawdown −₹3.6L. 57-61% of days lose; a few big winners carry the result, and the edge was smaller from 2023.
At 1 lot expect about a fifth of that, a little less because brokerage weighs more.

**Paper by default: no orders.** Live and the number of lots are switched with the **Bot settings (paper/live, lots)**
workflow (strategy "SAHI BTST option buying (AngelOne)", keys `SB_PAPER_MODE` / `SB_LOTS`, default paper and 1 lot;
going live, or more lots while live, needs `LIVE` typed in the confirm box).

## Rules

| | |
|---|---|
| Indices | NIFTY (weekly), BANKNIFTY (monthly only now), SENSEX (weekly). CE and PE separately: up to 6 buys a day |
| Expiry | the nearest one; on its expiry day the next one |
| 09:25 pick | per index and side, the strike whose LTP is closest to **0.36% of the index spot**, within **±20%** of that target, else that side is skipped today. Today that is about NIFTY ₹94 (₹75-112), BANKNIFTY ₹209 (₹167-250), SENSEX ₹306 (₹245-367). Tie: the cheaper one (further OTM). Changed 8 Dec 2026 from a fixed ₹62.5 (₹50-75), which was far out of the money on BANKNIFTY monthlies and SENSEX |
| Entry | buy when the premium reaches **1.3x** its 9:25 price, only **11:00-15:25**. Both sides may trigger the same day. One buy per side per day, no re-entry |
| Buys above the trigger (16 Dec 2026) | Never more than **30%** above the trigger (`SB_MAX_ABOVE_TRIGGER_PCT`, 0 = off): above it the bot keeps watching and buys only if the price comes back to trigger +30% before 15:25; the order's limit never goes above it either |
| Stop loss | **50%** below the buy price; **35%** when the buy was more than 10% above the trigger (`SB_GAP_SL_PCT` / `SB_GAP_SL_FROM_PCT`, 0 = off; 16 Dec 2026). Active until the exit, including the next morning. A gap below it sells at market at 9:15 |
| Exit | next trading day: from 09:15 track the option's high; sell when the price is **15% below that high**, else at **10:30** |
| No-trade days | NSE holidays (`etf_dukan/nse_holidays.txt`). Key event days are **not** skipped: the SL and the next-morning exit cap the risk |
| Size | `SB_LOTS` lots per index (default 1); lot sizes from AngelOne's scrip master |

Paper fills: buys at the best ask, sells at the best bid (LTP when there is no depth). P&L is after ₹20 per order,
STT on the sell, exchange, SEBI, stamp and GST.

## How it runs

* Cron (written by `setup_vm_extras.sh`, tag `# SAHI-BTST`): start **09:07** Mon-Fri, plus a watchdog every 5 minutes
  09:00-15:55 with `flock -n /tmp/sahi_btst.lock`, so exactly one process runs the day and a crashed one comes back.
  The process polls prices every 2 s (`SB_POLL_SECS`) and stops at **15:38** (`SB_STOP_AT`), before the shared
  AngelOne logout at 15:45 (which waits for this lock).
* **The VM is stopped every night.** Everything the bot needs is in `sahi_btst/state/sahi_btst_state.json`
  (git-ignored, on the VM's disk): the next morning's process reads yesterday's buys and manages their exit.
* Restart after 9:25: the 9:25 prices are rebuilt from AngelOne's 1-minute candle that closed at 9:25.
  Restart during the next-day exit: the high since 9:15 is rebuilt from 1-minute candles; if the trail or the SL would
  already have fired while the bot was down, it sells at once. A position whose exit day was missed altogether is sold
  at the next start. A trigger that was crossed and lost again while the bot was down is missed.
* Paper ↔ live switch: the old mode's state is parked as `sahi_btst_state_<mode>.json` (and comes back if you switch
  back). Live buys still open when it goes back to paper trigger a loud Telegram message: sell them by hand.

## Orders (live)

* **NRML only:** every order is `CARRYFORWARD`, marketable LIMIT re-priced wider after each confirmed cancel (the shared
  `angelone_broker.py`), so AngelOne's 15:25 intraday square-off never touches the overnight buy.
* Before a buy: funds must cover 1.2x the premium; a strike that the live Adaptive Strangle or the live MACD HA spread
  holds is refused. A buy that does not fill completely is sold back (up to 3 tries a side).
* On the buy day a resting **STOPLOSS_LIMIT** sell at the SL (limit 10% below, `SB_SL_LIMIT_PCT`) protects the position if the VM dies
  (`SB_EXCHANGE_SL=0` turns it off). Its status is read every 15 s. Before any other exit it is cancelled and the
  cancel is confirmed; if it cannot be confirmed, no sell is sent (that could sell twice) and Telegram rings.
* Exits sell only the bot's own quantity: AngelOne's CARRYFORWARD net minus what the MACD HA spread holds. The MACD bot
  likewise takes this bot's live holdings off its own exits.
* The bot never logs in or out by itself: it uses the shared session (`ao_session.py`).

## Output

* **Telegram:** picks at 9:25 (silent), every buy and sell, skips, problems (loud), "holding overnight" at 15:38.
* **V2 sheet** (`GSHEET_ID_V2`): `SAHI_BTST_Trades` (one row per trade), `SAHI_BTST_Daily` (one row per day,
  refreshed every 15 min), `SAHI_BTST_Picks` (one row per index and side per day). Live closes also go to `Live P&L`.
* `state/sahi_btst_<yyyymmdd>.json` for the hourly P&L message and the dashboard's "today"; the 15:45 daily summary
  and the dashboard tab **SAHI BTST** read the state file and the sheet.

## Choosing the indices

Bot settings workflow → **SAHI BTST: which indices to trade**: All three, any one, any two, or None (no new buys).
It is stored as `SB_INDEX_SET` = 1 NIFTY + 2 BANKNIFTY + 4 SENSEX (7 = all). The bot reads it again from
`config.env` just before the 9:25 picks, and the workflow writes that one line on a running VM even during market
hours, so a change made **before 9:25 counts the same day**; after 9:25 it counts from the next day. Positions
already open are always exited the next morning, whatever the choice. While live, adding an index needs `LIVE`
typed in the confirm box. Today's choice shows in the picks message, the `indices` field of the day in the state
file, and the dashboard's *Indices today* card.

## Settings (config.env, all optional)

`SB_PAPER_MODE` (1), `SB_LOTS` (1), `SB_INDEX_SET` (7; set by the Bot settings workflow, see below), `SB_ENABLED` (1), `SB_INDICES` (NIFTY,BANKNIFTY,SENSEX; used only when `SB_INDEX_SET` is not set), `SB_PREMIUM_PCT` (0.36, % of spot),
`SB_BAND_PCT` (20), `SB_TARGET_PREMIUM` / `SB_PREMIUM_MIN` / `SB_PREMIUM_MAX` (62.5 / 50 / 75, used only when `SB_PREMIUM_PCT=0`), `SB_TRIGGER_X` (1.3), `SB_SL_PCT` (50), `SB_TRAIL_PCT` (15),
`SB_PICK_AT` (09:25), `SB_ENTRY_FROM` / `SB_ENTRY_UNTIL` (11:00 / 15:25), `SB_EXIT_FROM` / `SB_EXIT_BY` (09:15 / 10:30),
`SB_MAX_ABOVE_TRIGGER_PCT` (30), `SB_GAP_SL_FROM_PCT` (10), `SB_GAP_SL_PCT` (35),
`SB_STOP_AT` (15:38), `SB_POLL_SECS` (2), `SB_EXCHANGE_SL` (1), `SB_SL_LIMIT_PCT` (10: the SL order's limit is this % below its trigger; NSE allows at most 20%, capped at 15).

## Commands

```
python3 sahi_btst/sahi_btst_bot.py           # run the day (what cron runs)
python3 sahi_btst/sahi_btst_bot.py status    # print the state file
python3 sahi_btst/test_sahi_btst.py          # offline tests (no login, no orders, no sheet, no Telegram)
```

## One engine, two bots (18 Dec 2026)

`btst625/btst625_bot.py` runs this same engine for the 62.5 BTST strategy by setting `SB_BOT_ID`, `SB_BOT_NAME`,
`SB_ID_PREFIX`, `SB_TAB_PREFIX`, `SB_EMOJI`, `SB_STATE_DIR`, `SB_INDEX_SET_KEY` and the rule settings before importing
it (defaults unchanged, so this bot behaves exactly as before). Each bot nets the other's NIFTY positions
(`SB_SIBLING_STATES`). The strategy mix switch (`MIX12_ON=0`, `mix12/`) stops new buys of both; open buys keep their exits.
