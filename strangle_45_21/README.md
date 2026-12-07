# 45-21 DTE NIFTY Strangle on AngelOne (paper or live)

`strangle_45_21_bot.py` trades the defensive version of Omm's 45→21 DTE NIFTY monthly straddle (YouTube B94U_N10-R8).
The user picked this version on 7 Dec 2026 from a search of about 3,900 variants run on their own 1-minute option data.
It sells a strangle 3% out of the money and adds a stop at 1.5x the credit, checked once a day.

Backtest at 5 lots, Dec 2019 - Oct 2026, net of ₹20/order + GST + statutory charges and 0.5% slippage:
78 cycles, **₹19.74L net**, 73% winners, worst drawdown **−₹3.23L** (mark-to-market), worst trade −₹1.75L, **no losing
year**. The stop fired 3 times. The plain ATM straddle made ₹19.23L with a −₹4.99L drawdown. The bot runs **1 lot**,
so expect about a fifth of that.

**Paper by default: no orders.** Live and the number of lots are switched with the **Bot settings (paper/live, lots)**
workflow (strategy "45-21 DTE NIFTY Strangle (AngelOne)", keys `S45_PAPER_MODE` / `S45_LOTS`; going live, or more lots
while live, needs `LIVE` typed in the confirm box).

## Rules

| | |
|---|---|
| Instrument | NIFTY monthly options (the last expiry of each month in AngelOne's scrip master) |
| Entry | 15:15 on the first trading day with **45 calendar days or fewer** to the monthly expiry. Sell the CE at the strike nearest **spot × 1.03** and the PE nearest **spot × 0.97** (50-point steps). The credit (CE + PE) is recorded |
| Missed entry | (VM off, event day, funds short) taken at 15:15 on a later day while the expiry is still **38+ days** away; after that the cycle is skipped |
| Stop | once a day at **15:15**, from the day after the entry: open loss ≥ **1.5× the entry credit** (CE + PE ≥ 2.5× the credit) → buy both back and wait for the next cycle |
| Exit | 15:15 on the first trading day with **21 calendar days or fewer** to the expiry. Missed (VM off): at 9:20 the next morning |
| Target | none |
| One at a time | one strangle per monthly cycle; the next cycle's entry comes a few days after the exit |
| Event days | key event days (`market_events.event_on`): no new strangle that day (it moves to the next day in the window). An open strangle is held and its stop or exit still happens |
| Holidays | NSE holidays (`etf_dukan/nse_holidays.txt`): nothing |
| Size | 1 lot (`S45_LOTS`), lot size from AngelOne's scrip master (NIFTY 65). Naked margin about ₹2.2L per lot |

Settings (config.env, all optional): `S45_WIDTH_PCT` (3), `S45_SL_X` (1.5; 0 = no stop), `S45_ENTRY_DTE` (45),
`S45_ENTRY_MIN_DTE` (38), `S45_EXIT_DTE` (21), `S45_TRADE_TIME` (15:15), `S45_ENTRY_UNTIL` (15:25),
`S45_PRECHECK_FROM` (09:30), `S45_SKIP_EVENT_DAYS` (1), `S45_FUNDS_BUFFER` (1.05).

Paper fills: sells at the best bid, buys at the best ask (LTP when there is no depth). P&L is after ₹20 per order,
STT, exchange, SEBI, stamp and GST.

## Funds

On an entry day, from 9:30, the bot asks AngelOne for the margin of the strangle it would sell (`getMarginApi`,
CARRYFORWARD) and compares it with the funds (`rmsLimit`). If the funds are short Telegram rings so money can be added
before 15:15. In paper mode this is only a heads-up. Live, at 15:15 the strangle is **not sold** if the funds still do
not cover the margin (× 1.05); it tries again the next day in the window. The entry message says `Margin needed: Rs X`.

## Orders (live)

* **Positional only:** every order is `CARRYFORWARD` (NRML), `NORMAL` variety, marketable LIMIT (the shared
  `angelone_broker.py` pricing, re-priced wider after each confirmed cancel). AngelOne's 15:25 intraday square-off does
  not touch them.
* Entry: CE first, then PE. If a leg cannot be filled after 3 tries (or by 15:25), what was sold is bought back and the
  entry waits for the next day. A crash between the two legs is finished on the next run.
* **Own quantity only:** before an exit the bot reads AngelOne's CARRYFORWARD position book and takes off the live
  holdings of the MACD HA spread and SAHI BTST bots (both also NRML on NFO), so it never buys back more than it sold.
  Those two bots do the same with the strangle's holdings.
* It never sells a strike that another live bot holds (Adaptive Strangle, MACD HA, SAHI BTST): the nearest free strike
  50-100 points away is used and the trade note says so.
* Every morning (from 9:20) the open strangle is checked against AngelOne's position book; a mismatch rings Telegram.
* Switching live → paper with a strangle open parks the live state and rings Telegram: close it by hand or switch back.
* The bot never logs in or out of AngelOne itself: it uses the shared session (`ao_session.py`).

## Running

Cron (written by `setup_vm_extras.sh`, tag `# STRANGLE-45-21`): every 5 minutes 09:00-15:55 Mon-Fri with
`flock /tmp/strangle_45_21.lock`. Each run is one short check and exits; nothing runs before 09:15 or after 15:40.
The VM's nightly stop loses nothing: the open strangle lives in `state/s45_state.json`.

```
python3 strangle_45_21/strangle_45_21_bot.py           one check now (what cron runs)
python3 strangle_45_21/strangle_45_21_bot.py plan      the next entry and exit dates per monthly expiry
python3 strangle_45_21/strangle_45_21_bot.py status    print the state file
python3 strangle_45_21/test_strangle_45_21.py          offline tests (fake AngelOne, no sheet, no Telegram)
```

## Output

* `strangle_45_21/state/s45_state.json`: open strangle, closed trades, realised P&L by day, last mark, funds pre-checks.
* `state/s45_<yyyymmdd>.json`: today's legs for the hourly P&L message and the dashboard's intraday figure.
* V2 Google Sheet: `S45_Trades` (one row per strangle: strikes, credit, stop level, margin, exit reason, net P&L) and
  `S45_Daily` (one row per day: position, DTE, open / realised / total P&L, margin, funds, next step).
* Telegram: funds pre-check, entry (margin needed, exit date, stop level), stop / exit, mismatches, event-day notes.
  The 15:45 daily summary has a line for it; LIVE exits also go to the `Live P&L` tab.
* Dashboard (Strategy Desk): tab **45-21 Strangle** with cards, P&L chart, % of margin, trades, days and the playbook.
