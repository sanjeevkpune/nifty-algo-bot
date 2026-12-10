# MACD Heikin-Ashi monthly credit spread on AngelOne (paper or live)

`macd_ha_bot.py` trades the Lemonn MACD + Heikin-Ashi 2h strategy (YouTube IwuAxmV_ilM), the user's **v2** of
30 Nov 2026: the video's whipsaw filter and a credit of about ₹100 (80-120). It follows the same rules as the
Tradetron template 999573930 that was backtested (Oct 2021 - Oct 2026, 5 lots: ₹5.99L net, about 9.8% a year on
₹12L, 23 losing months of 61, worst month-end drawdown ₹1.11L).

**Paper by default: no orders.** Live and the number of lots are switched with the **Bot settings (paper/live, lots)**
workflow (strategy "MACD Heikin-Ashi credit spread (AngelOne)", keys `MHA_PAPER_MODE` / `MHA_LOTS`; going live, or more
lots while live, needs `LIVE` typed in the confirm box).

## Rules

| | |
|---|---|
| Chart | NIFTY 50 spot, 2-hour Heikin-Ashi candles on Tradetron's grid: 9:15-10:00, 10-12, 12-14, 14-15:30. Only closed candles count |
| Indicator | MACD (12, 26, 9) on the HA close |
| Bull confirmed | MACD above signal on the last closed candle **and** its HA close above the HA high of the candle where MACD last crossed up |
| Bear confirmed | MACD below signal **and** HA close below the HA low of the last down-cross candle |
| Bull trade | put credit spread: sell the PE nearest ₹185, buy the PE nearest ₹85 |
| Bear trade | call credit spread: sell the CE nearest ₹150, buy the CE nearest ₹50 |
| Strikes | rounded to 100; the hedge is never more than 2% of spot from the short |
| Expiry | current monthly; with 7 calendar days or fewer left, the next month |
| Reverse | a confirmed opposite signal closes the spread and opens the other one. An unconfirmed cross does nothing |
| Roll | from 15:15, when the held expiry is 7 calendar days or fewer away: close, and reopen in the next month if still confirmed |
| Stop loss | none (stop-and-reverse) |
| New entries | 09:15-15:25 |
| Event days | key event days (`market_events.event_on`, when that file is in the repo) and NSE holidays: no new entry, reversal entry or re-entry. An open hedged spread is held and still closes on a confirmed opposite signal |
| Size | 5 lots (`MHA_LOTS`), lot size from AngelOne's scrip master |

Paper fills: buys at the best ask, sells at the best bid (LTP when there is no depth). P&L is after ₹20 per order,
STT, exchange, SEBI, stamp and GST.

## Orders (live)

* **Positional only:** every entry, exit and roll order is `CARRYFORWARD` (NRML), `NORMAL` variety, marketable LIMIT
  (the shared `angelone_broker.py` pricing: re-priced wider after each confirmed cancel). AngelOne's 15:10 intraday
  square-off does not touch them. The test `test_live_orders_are_carryforward_hedge_first_own_qty` checks this.
* Before the hedge, AngelOne's margin for the spread (`getMarginApi`, CARRYFORWARD) is compared with the funds; if it
  does not fit, nothing is sent. The entry message says `Margin needed: Rs X`.
* Hedge first, confirmed COMPLETE for the full quantity **and** in AngelOne's position book; then the short. If the short
  does not fill completely, what was filled is bought back and the hedge sold.
* Exit: buy back the short first, then sell the hedge. Each order is sized from the bot's own quantity (no other bot
  trades CARRYFORWARD on NFO); if AngelOne shows less than that, only what is there is closed.
* Switching live -> paper with a spread open parks the live state and rings Telegram: the open live spread must then be
  closed by hand (or the bot switched back to live).

## Running

Cron (written by `setup_vm_extras.sh`, tag `# MACD-HA`): every 5 minutes 09:00-15:55 Mon-Fri, with
`flock /tmp/macd_ha.lock`. Each run is one short check and exits; nothing runs before 09:15 or after 15:40, so the
15:45 AngelOne logout is never held up. AngelOne login is the shared session (`ao_session.py`).

```
python3 macd_ha/macd_ha_bot.py           one check now (what cron runs)
python3 macd_ha/macd_ha_bot.py signal    print the current signal (no orders, no writes)
python3 macd_ha/macd_ha_bot.py status    print the state file
python3 macd_ha/test_macd_ha.py          offline tests (fake AngelOne)
```

## Output

* `macd_ha/state/macd_ha_state.json`: open spread, closed spreads, realised P&L by day, last mark (`mark.pnl`).
* `state/macd_v2_<yyyymmdd>.json`: today's legs, realised and open P&L, for the hourly P&L message.
* V2 Google Sheet: `MACD_HA_Trades` (one row per spread), `MACD_HA_Daily` (one row per day),
  `MACD_HA_Signals` (one row per closed 2h candle, with HA values, MACD, crosses and what the bot did).
* Strategy Desk tab "MACD HA spread" (rules, open spread, days, candles, and the Tradetron backtest), the 15:45 daily
  summary, and Telegram on every entry, exit, roll and skipped entry.

Settings (all optional, config.env or `macd_ha/macd_ha.env`): `MHA_ENABLED`, `MHA_PE_SHORT` 185, `MHA_PE_HEDGE` 85,
`MHA_CE_SHORT` 150, `MHA_CE_HEDGE` 50, `MHA_HEDGE_MAX_PCT` 2, `MHA_ROLL_DTE` 7, `MHA_ROLL_TIME` 15:15,
`MHA_ENTRY_FROM` 09:15, `MHA_ENTRY_UNTIL` 15:25, `MHA_HISTORY_DAYS` 120, `MHA_MIN_BARS` 120, `MHA_MAX_GAP_DAYS` 6.

Candle history check (10 Dec 2026): the history is fetched in two pieces, each tried up to 3 times. If a piece is
missing (a gap of more than `MHA_MAX_GAP_DAYS` calendar days between candles, or before today) nothing is cached and
the run takes no signal: no entry, no reversal, an open spread is held, one Telegram alert a day. On 7 Dec 2026 the
second piece came back empty, the history jumped from 7 Oct to 7 Dec, and the 09:15 reversal into the bull spread was
computed on that broken history.

Note: the first live check is the moment of truth for the candle history. If AngelOne returns too few 15-min candles,
the bot does nothing (fewer than 120 closed 2h candles) and the Daily tab says "not enough candles".
