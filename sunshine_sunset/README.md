# Sunshine & Sunset on AngelOne (paper or live)

`sns_paper.py` trades the Lemonn "Sunshine & Sunset" index straddle (user's version of 30 Nov 2026,
"expiry day + day before"). **Paper by default: no orders.** Live and the number of lots are switched with the
**Bot settings (paper/live, lots)** workflow (strategy "Sunshine & Sunset (AngelOne)"; going live, or more lots
while live, needs `LIVE` typed in the confirm box). The change is used from the bot's next start: applied at once
if the VM is running outside 09:00-15:35 IST, otherwise from the next boot. The bot never logs out of AngelOne,
so the live Adaptive Strangle's session is left alone.

## Rules

| | NIFTY (NFO) | SENSEX (BFO) |
|---|---|---|
| Days | Mon, Tue | Wed, Thu |
| Only when | weekly expiry is today or the next trading day | same |
| Morning | hedges 09:21, sell ATM straddle 09:22, exit 10:16 | hedges 09:21, sell 09:22, exit 10:30 |
| Afternoon | hedges 14:26, sell 14:27, exit 15:20 | hedges 13:34, sell 13:35, exit 15:20 |
| Afternoon skipped | when Adaptive + Lemonn v3 + v4 + this bot are together at ₹0 or better at the hedge time (`pm_gate.py`, 9 Dec 2026) | same |
| Stop loss | 50% on each short leg; only that leg closes | same |
| Trailing stop | none | one for the whole day, per lot: at ₹2,000/lot profit lock ₹750/lot, +₹10/lot for every further ₹20/lot (5 lots: ₹10,000 → ₹3,750, +₹50 per ₹100). When hit, everything closes and the afternoon is not traded |

* Size: 5 lots on every leg (`SNS_LOTS`). Lot size comes from AngelOne's scrip master.
* Hedges: the OTM call and the OTM put nearest to ATM whose premium is ₹5 or less (scanning 40 strikes;
  if nothing is that cheap, the cheapest one; with no quotes at all, 20 strikes OTM).
* **Hedges first, then sells**: both hedges must be bought and confirmed filled before the straddle is sold.
  If either hedge cannot be filled, the other is sold back and the session is skipped. The sell step checks
  the confirmation again before selling.
* When a short leg is stopped, the hedge on the same side is sold at once (from 8 Dec 2026, user; only this bot's
  quantity, sized from AngelOne's positions). The other side's short and hedge stay on until the session exit. No re-entry.
* Friday is never traded. Holidays come from `etf_dukan/nse_holidays.txt`.

## Live orders

* INTRADAY marketable LIMIT orders, priced 2% (then 4, 8, 15, 25%) through the best ask / bid, kept inside the
  circuit limits. An order that does not fill in 6 s is cancelled, the cancel is confirmed in the order book, and
  the rest is re-sent at the next price. Partial fills are topped up.
* A hedge is confirmed only when its orders are COMPLETE for the full quantity **and** AngelOne's position book
  shows it. The straddle is sold only after both hedges are confirmed (checked again just before selling).
* Before the hedges, AngelOne's margin for the whole planned position is compared with the available funds
  (`rmsLimit`); below 105% of it, the session is skipped and nothing is sent.
* Exits (stop loss, time, trailing stop) buy back the short legs first, then sell the hedges. The bot closes only
  **its own** quantity (from its own fills), never "the symbol to zero", and cancels only its own pending orders:
  other bots on the same AngelOne account (Adaptive Strangle, Lemonn v3/v4 on AngelOne) may hold the same strike.
  Its share of AngelOne's net position = net minus what the other bots' state files say they hold
  (`run_lock_<date>_live.json`, `state/lemonn_ao_v3|v4_<date>.json`); that share is used for the hedge
  confirmation, restarts and the end-of-day flat check.
* It never trades a strike the live Adaptive Strangle holds (that bot's exit flattens a symbol to zero): such a
  hedge strike is passed over, and if the ATM strike is held the session is skipped. If an
  exit cannot be completed the bot keeps retrying and sends a 🚨 Telegram alert to close it by hand.
* After a restart, a leg whose order was in flight is checked against AngelOne's positions. At the end of the day
  every symbol traded is checked flat; if not, a 🚨 alert is sent.
* Stops are watched by the bot (no stop orders rest at AngelOne), like the Adaptive Strangle.

## Paper fills and charges

Buys fill at the best ask and sells at the best bid of AngelOne's FULL quote (LTP when there is no depth).
Stops are checked on LTP every 3 s (`SNS_POLL_SECS`), kept slow so the live bot's AngelOne data limit is not used up.
P&L after charges: ₹20 per order, STT on sell premium, exchange and SEBI fees, stamp duty, 18% GST.

## Margin

At each entry the bot asks AngelOne's margin calculator (`getMarginApi`, product `INTRADAY`) for the margin of the
whole 5-lot position (2 hedges + 2 shorts) and of the straddle without hedges, and writes both. If the API does not
answer, a rough estimate is written instead and the "Margin source" column says so.

## Where to look

* Google Sheet (V2, `GSHEET_ID_V2`): tab **SnS_Paper_Trades** (one row per session entry, written at entry with the
  margin and updated at exit) and tab **SnS_Paper_Daily** (one row per day). Both are created on the first run.
* Dashboard (port 8080): tab **Sunshine & Sunset paper**.
* Telegram: day plan, hedges confirmed, straddle sold with margin, each stop loss, each session close, day end;
  plus a line in the 3:45 pm daily summary.
* VM: `sunshine_sunset/logs/paper.log`, state `sunshine_sunset/state/sns_<yyyymmdd>.json`.

## Running

Cron (written by `setup_vm_extras.sh` on every boot, tag `# SNS-PAPER`): every 5 minutes 09:00-15:55 Mon-Thu under
`flock`. The first start runs the whole day; if it crashes, the next cron tick restarts it and it resumes from the
state file (an open straddle is monitored again, never sold twice). A start after an entry time + 5 min skips that session.

```
python3 sunshine_sunset/sns_paper.py          # run today
python3 sunshine_sunset/sns_paper.py plan     # what today would trade (no login)
python3 sunshine_sunset/sns_paper.py status   # today's state
python3 sunshine_sunset/test_sns_paper.py     # offline tests (simulated clock and broker)
```

Settings (config.env, all optional): `SNS_ENABLED` (1), `SNS_LOTS` (5), `SNS_SL_PCT` (50), `SNS_HEDGE_MAX_PREMIUM` (5),
`SNS_POLL_SECS` (3), `SNS_ENTRY_GRACE_MIN` (5), `SNS_MARGIN_PRODUCT` (INTRADAY), `SNS_GSHEET_ID` (defaults to
`GSHEET_ID_V2`), `SNS_API_KEY` / `SNS_CLIENT_CODE` / `SNS_PIN` / `SNS_TOTP_SECRET` (default: the AngelOne ones).

`SNS_PAPER_MODE` (1 = paper) and `SNS_LOTS` are written into config.env by the Bot settings workflow.
`python3 sunshine_sunset/test_sns_live.py` tests the live order path against a simulated AngelOne.
