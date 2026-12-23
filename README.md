# nifty-algo-bot

Automated trading for one person's AngelOne account: intraday NIFTY / SENSEX option-selling bots, one positional
NIFTY credit spread, the **ETF ki Dukan** delivery strategy and the **Hilega-Milega** swing strategy. Everything runs
on one Google Cloud VM, on **AngelOne SmartAPI only** (the old Dhan copies are retired), and reports to Telegram,
a Google Sheet and a password-protected dashboard.

> This repository is **public**. Never commit credentials. All secrets live in GitHub Secrets and reach
> the VM through GCP instance metadata (see below). The root `.gitignore` blocks the usual runtime files.

**New here? Read in this order:** [How the system works](#how-the-system-works) →
[The strategies](#the-strategies) → [A trading day](#what-runs-mon-to-fri-ist) → [Testing](#testing) →
[How a deploy works](#how-a-deploy-works).

## How the system works

```
 GitHub (main)                         Google Cloud VM  (on 08:00 - 16:30 IST, Mon-Fri, GCP instance schedule)
 ─────────────                         ───────────────────────────────────────────────────────────────────────
 merge PR ──► next boot: startup.sh ──► git reset --hard origin/main ─► /etc/trade-config/config.env (secrets
                                        from VM metadata) ─► crontab (startup.sh + setup_vm_extras.sh
                                        + etf_dukan/setup_etf_dukan.sh) ─► dashboard service (port 8080)

 cron (IST) ──► 09:00 market_calendar_sync.py     holidays + key event days → sheet tab "Market Calendar"
               08:10 ao_session.py login          ONE AngelOne session, reused by every bot (state/ao_session.json)
               09:08 ... 15:20 option bots        each: holiday / key-event check → filters → orders → stops → exit
               10:15 ... 15:15 hourly_pnl.py      one Telegram with every strategy's P&L (paper and live)
               14:45 ETF ki Dukan                 3:00 pm sell, 3:10 pm buys (delivery)
               09:25 / 15:30 Hilega-Milega paper  weekly-signal swing book (AngelOne prices, no orders)
               15:45 daily_summary.py             one Telegram with the day of every bot + tomorrow's warnings
               16:25 ao_session.py logout

 every bot ──► Telegram (notify.py: routine silent, problems ring)   ──► Google Sheet V2 (one tab per bot)
           ──► state/*.json (crash-safe; restarts resume)            ──► dashboard reads the sheet + repo files
 GitHub Actions ──► Bot settings (paper/live, lots) · Deploy to VM · ETF check / list sync · Hilega-Milega weekly alerts
```

Key ideas, in one place:

* **Everything is on AngelOne.** One SmartAPI session is made at 08:10 by `ao_session.py` and shared by every bot,
  so no bot logs another out. Bots only close the quantity they opened (several bots share one account).
* **Paper first.** Every bot except the Adaptive Strangle starts in paper mode (real prices, simulated fills,
  same Telegram and sheet rows). Live and lots are switched only with the **Bot settings** workflow and a typed `LIVE`.
  This README does not record which bots are live today (it went stale too often): the latest **Bot settings** run
  summary and the dashboard (each row is marked live or paper) are the record.
* **No trade on NSE holidays and key event days.** `etf_dukan/nse_holidays.txt` lists NSE holidays (nothing trades);
  `market_events.txt` lists key event days (RBI rate decision, Union Budget, election results, US Fed decision): the
  intraday option bots do not trade, each sends one Telegram note, and the 15:45 summary warns the evening before.
  ETF ki Dukan and Hilega-Milega are positional and carry on. `SKIP_EVENT_DAYS=0` in config.env turns the event skip off.
  Both lists are shown on the dashboard Overview and copied to the sheet tab **Market Calendar** every morning.
  Add new dates to the two files (one line each) as soon as they are announced.
* **Messages you get on Telegram:** every order (with the **margin needed** from AngelOne's margin calculator and the
  funds free), every stop / exit, an **hourly P&L** of all open trades (10:15-15:15), and the **15:45 daily summary**.
* **Crash-safe.** Each bot saves its state after every change and a watchdog cron line restarts it; on restart it
  reconciles with AngelOne's positions and resumes (or squares off orphaned legs).
* **Afternoon exits (7 Dec 2026), 5 minutes apart:** Adaptive 15:05, Lemonn v3 15:10, Lemonn v4 15:15,
  Sunshine & Sunset 15:20, all before AngelOne's intraday auto square-off (15:25 from 7 Dec 2026, `AO_INTRADAY_SQUAREOFF`).

## The strategies

All option backtests are on one basis: **5 lots, ₹12 lakh, Tradetron 1-minute option data, net of taxes, 0.05%
slippage and ₹20/order + GST.** "% / yr" = average month × 12 on ₹12 lakh. Full reports, monthly P&L and a
side-by-side ranking are on the dashboard (**Backtests** and **Backtest comparison** tabs). Past results are not a
promise of future returns.

| Strategy | Instrument | Holding | Mode | File | Backtest (window) | % / yr | Worst DD | Losing months |
|---|---|---|---|---|---|---|---|---|
| Adaptive Strangle (V4.4) | NIFTY next-week options | Intraday | Bot settings | `adaptive_strangle_v2.py` | ₹3.91L (Oct 23 - Oct 26) | 10.6% | −₹28k | 11 / 37 |
| Lemonn v4 sideways straddle | NIFTY weekly, 0-3 days to expiry | Intraday | Bot settings | `lemonn_nifty_sideways_v4_angelone.py` | ₹10.99L (Oct 21 - Oct 26) | 18.0% | −₹1.36L | 17 / 61 |
| Lemonn v3 dual-session (₹5 hedges, next expiry on expiry days) | NIFTY Mon/Tue/Fri, SENSEX Wed/Thu; on the index's expiry day the next expiry | Intraday, 2 sessions, hedged | Bot settings | `lemonn_dual_session_v3_angelone.py` | ₹2.59L (Aug 23 - Oct 26, user's 1-min data**) | 6.6% | −₹1.49L | 17 / 39 |
| Sunshine & Sunset (expiry day + day before) | NIFTY Mon/Tue, SENSEX Wed/Thu | Intraday, 2 sessions, hedged | Bot settings | `sunshine_sunset/sns_paper.py` | ₹4.90L (Oct 21 - Oct 26) | 8.0% | −₹44k | 9 / 61 |
| MACD Heikin-Ashi 2h credit spread v2 | NIFTY monthly | Positional (weeks) | Bot settings | `macd_ha/macd_ha_bot.py` | ₹5.99L (Oct 21 - Oct 26) | 9.8% | −₹1.11L month-end | 23 / 61 |
| 45-21 DTE NIFTY Strangle (3% OTM, 1.5x credit stop) | NIFTY monthly, short CE + PE | Positional (~3 weeks) | Bot settings | `strangle_45_21/strangle_45_21_bot.py` | ₹19.7L at 5 lots (Dec 19 - Oct 26, user's 1-min data*) | 23.8% | −₹3.23L MTM | 21 / 83 |
| ORB Retest credit spread (Groww ORB, 30-min range, 0.10-delta hedge) | NIFTY weekly, ATM short + 0.10-delta hedge | Intraday | Bot settings | `orb_retest/orb_retest_bot.py` | ₹7.03L at 3 lots (Jan 20 - Oct 26, user's 1-min data*; 2025-26 only +₹29k) | — | −₹1.56L | 763 trades, 54% win |
| SAHI BTST option buying (best version) | NIFTY + SENSEX weekly, BANKNIFTY monthly, CE and PE | Overnight (BTST) | Bot settings | `sahi_btst/sahi_btst_bot.py` | ₹98.4L at 5 lots, 3 indices (Jan 20 - Oct 26, user's 1-min data*) | — | −₹5.3L | 57-61% losing days |
| CE buy 3-min version E (strategy mix) | NIFTY weekly CE ~₹250 | Intraday | Bot settings (paper) | `option_buy/option_buy_bot.py` | ₹4.50L at 2 lots (Jan 20 - Oct 26, user's 1-min data*) | — | −₹66k | 256 trades, 50% win |
| PE buy 3-min V3 (strategy mix) | NIFTY weekly PE ~₹200 | Intraday | Bot settings (paper) | `option_buy/option_buy_bot.py` | ₹3.70L at 2 lots (Jan 20 - Oct 26*) | — | −₹37k | 262 trades, 44% win |
| CE buy 5-min best (strategy mix) | NIFTY weekly CE ~₹250 | Intraday | Bot settings (paper) | `option_buy/option_buy_bot.py` | ₹4.68L at 2 lots (Jan 20 - Oct 26*) | — | −₹42k | 410 trades, 42% win |
| 62.5 BTST base rules (strategy mix) | NIFTY CE + PE ~₹62.5 | Overnight (BTST) | Bot settings (paper) | `btst625/btst625_bot.py` | ₹4.97L at 1 lot (Jan 20 - Oct 26*) | — | −₹51k | 1,182 trades, 42% win |
| ETF ki Dukan | 47 ETFs + 30 NIFTY 50 stocks, delivery | Positional | Bot settings (₹40L plan) | `etf_dukan/etf_dukan_bot.py` | ₹40L → ₹80.9L incl. withdrawals (Jan 21 - Nov 26) | 16.1% | −11.7% | — |
| Hilega-Milega weekly swing | F&O stocks, delivery | Positional (~3 months) | Alerts + paper (₹40L) | `hilega_milega/hm_alerts.py`, `hm_paper.py` | weekly rule, 15 slots (2016 - 2026) | 14.9% CAGR | −26.7% | — |

**Strategy mix (18 Dec 2026, user's choice; one switch, `mix12/`):** 45-21, ORB Retest and MACD at 2 lots live, SAHI
BTST NIFTY + BANKNIFTY 1 lot live, the three intraday option buyers at 2 lots and 62.5 BTST at 1 lot (paper first),
Adaptive / Lemonn v3 / v4 / Sunshine & Sunset in paper at 3 lots. Backtest of the 8 trading bots together, Jan 2020 -
Oct 2026, net of charges and 0.5% slippage: **₹45.9L**, daily max drawdown −₹1.37L, 19 losing months of 82, peak margin
+ premium on one day **₹8.3L** (about 70% a year on peak + drawdown). See "Strategy mix switch" below.

\* SAHI BTST, the 45-21 strangle, ORB Retest and the strategy-mix option buyers were backtested on the user's own 1-minute option data (net of ₹20/order + GST + statutory charges and 0.5%
slippage each side), not on Tradetron. At 1 lot expect about a fifth of it (a bit less, as brokerage weighs more).

\*\* Lemonn v3 as it runs from 10 Dec 2026 (₹5 hedges bought first, next expiry on expiry days), on the user's own 1-minute
option data, net of ₹20/order + GST, STT and exchange charges, 0.3% slippage per short-leg side (backtest 8 Dec 2026). Same run,
other rules: trading the expiring contracts ₹74.5k (DD −₹1.70L); skipping expiry days ₹1.66L (DD −₹1.49L). Sep 2025 - Oct 2026
only (today's Tue/Thu expiries): expiring contracts −₹3k (DD −₹80k), next expiry +₹1.09L (DD −₹73k), skip +₹82k (DD −₹51k).
The next-expiry edge is fill-sensitive (next-week premiums are ~6x bigger; SENSEX next-week chain is thinner). The older Tradetron mirror (no hedges, expiry days traded, Tradetron fills) showed ₹9.04L.

The ETF and Hilega-Milega numbers come from their own Python backtests (daily closes, delivery charges) and are not
comparable rupee for rupee with the option strategies. Hilega-Milega's paper book uses the same 15 slots (net worth / 15)
as its NIFTY 500 backtest.

### Adaptive Strangle

* **What:** **hedged** short strangle on NIFTY's **next-week** expiry. Each short strike is (ATM CE + ATM PE premium)
  × 1.25 points away from ATM.
* **Hedges first (from 3 Dec 2026, same rule as Sunshine & Sunset):** once the filters pass, the bot buys one OTM CE
  and one OTM PE (the strike nearest the short strike at **₹5 or less**, at least 150 pts beyond it so a 100-pt roll
  stays inside the hedge), confirms both in AngelOne's position book, and only then sells the strangle. If a hedge
  cannot be bought or confirmed, any hedge bought is sold back and the strangle is **not** sold that day (SKIPPED row
  with the cost). Live: skipped if free funds are below the margin of the whole hedged position (× 1.05). The hedges
  stay on through rolls; exits buy back the shorts first, then sell the hedges. `ADAPTIVE_HEDGE=0` = old naked
  strangle; `ADAPTIVE_HEDGE_MAX_PREMIUM` (default 5).
* **When:** every weekday, bot starts 09:35, entry **09:45** (5 min grace), exit **15:05**.
* **Filters (no trade):** opening gap > 0.6%; 09:15-09:45 range > 140 pts; weekend, NSE holiday, key event day; late
  start, missing contract or margin shortfall (logged as SKIPPED).
* **Risk:** hard stop when the total loss reaches 40% of the premium collected. **Backup stop at AngelOne (live):** a
  resting STOPLOSS_LIMIT BUY on each short leg at combined premium × 1.4 × 1.15 (never below 2× the leg's entry), far
  beyond the bot's own stop, so the legs stay protected while the bot or VM is down; every exit / roll cancels it first
  and it is placed again after a roll (`ADAPTIVE_BACKUP_SL=0` turns it off). **Roll:** if spot comes within 40 pts of a
  short strike, that leg is bought back and re-sold 100 pts further out (once per side).
* **Price feed lost (from 10 Dec 2026, PR #55):** with no prices from AngelOne the bot alerts after 15 s and closes
  everything after 60 s (`DATA_FAIL_EXIT_SECS`), but while every short leg's backup stop rests at AngelOne and both
  hedges are held it waits up to 300 s (`DATA_FAIL_EXIT_PROTECTED_SECS`) first, retrying every 3 s and reading missing
  prices from `ltpData` too. (9 Dec 2026 10:41 the live strangle was force-exited after 65 s without prices.)
* **Telegram:** deployed (hedges, margin with and without hedges), rolls (with margin), P&L every 90 min, exit.
  **Sheet:** `Sheet1` of V2 (+ columns `Margin_No_Hedge`, `Hedge_CE_Symbol`, `Hedge_PE_Symbol`, `Hedge_Premium`).
* **Tests:** `tests/test_adaptive_exit.py`, `tests/test_hedges.py`. Read-only diagnostics: `tests/test_reliability.py`.

### Lemonn v4 sideways straddle

* **What:** sell a **hedged** NIFTY ATM CE + ATM PE (nearest weekly expiry) when the market looks sideways.
* **Hedges first (from 3 Dec 2026, same rule as Sunshine & Sunset):** buy the OTM CE and PE nearest ATM at **₹5 or
  less**, confirm both are filled in full (live: shown in AngelOne positions as this bot's own share), and only then
  sell the straddle; otherwise any hedge bought is sold back and there is no trade that day. Exits close the short
  legs first, then the hedges. `AO_V4_HEDGE=0` = old naked straddle; `AO_V4_HEDGE_MAX_PREMIUM` (default 5).
* **When:** only 0 to 3 NSE trading days before the weekly expiry (with the Tuesday expiry: Thu, Fri, Mon, Tue). Entry
  10:20-10:25 (moved from 10:00 on 8 Dec 2026), time exit **15:15**.
* **Filters:** opening gap ≤ 0.5%; 09:15-09:59 range ≤ 140 pts; at least 2 of 4 sideways signs (India VIX ≤ previous
  close +3%, NIFTY future within 0.25% of VWAP, ATM straddle at 10:20 below its 09:20 price, ADX low); not a holiday or key event day.
* **Risk:** combined stop when CE + PE is 40% above the entry premium (checked every ~2 s) + backup exchange stop per leg.
  Margin check before entry on the hedged position (live: skip if funds < margin × 1.10).
* **Sheet:** `AO_v4_Daily` (+ columns Margin without hedges, Hedge CE, Hedge PE, Hedge cost; hedge legs in
  `AO_v4_Trades`). **Tests:** `tests/test_lemonn_angelone.py` (simulated full days), `tests/test_hedges.py`.

### Lemonn v3 dual-session

* **Rules as they run from 9 Dec 2026:** ₹5 hedges bought first (PR #45), a hedge sold as soon as its own short leg
  is stopped and no trade on expiry days (PR #50). Paper / live and lots: Bot settings workflow.
* **What:** NIFTY on Mon/Tue/Fri, SENSEX on Wed/Thu, nearest weekly expiry, but never on that index's own expiry day
  (so in a normal week NIFTY trades Mon + Fri and SENSEX Wed).
  Morning 09:50-10:00: premium-matched OTM2 short strangle. Afternoon (NIFTY 14:16-14:30, SENSEX 13:35-13:45):
  synthetic-future ATM short straddle. Both sessions are **hedged**.
* **Backtest (8 Dec 2026, user's 1-min data, 5 lots, all costs):** Aug 2023 - Oct 2026 +₹1.66L, drawdown −₹1.49L,
  19 / 39 losing months. Expiry days were the loss: since Sep 2025 they made −₹85k (34% winning days).
* **Hedges first (from 8 Dec 2026, same rule as Lemonn v4 / Adaptive):** in each session the bot buys the OTM CE
  beyond the short CE and the OTM PE beyond the short PE, each the strike nearest the short at **₹5 or less**, confirms
  both are filled in full (live: shown in AngelOne positions as this bot's own share), and only then sells; otherwise
  any hedge bought is sold back and that session is not traded. When a short leg is stopped, the hedge on the same
  side is sold at once (from 8 Dec 2026; only this bot's quantity); every exit closes the short legs first, then the hedges. The
  morning hedges are sold at the morning exit and the afternoon buys its own. Never a strike the Adaptive Strangle
  holds. `AO_V3_HEDGE=0` = old naked legs; `AO_V3_HEDGE_MAX_PREMIUM` (default 5).
* **Exits:** morning 14:15 (NIFTY) / 13:30 (SENSEX); afternoon **15:10**.
* **Expiry days (9 Dec 2026):** on the index's own **weekly expiry day** (NIFTY Tuesday, SENSEX Thursday, or the day
  a holiday moves it to; real date from the scrip master) both sessions trade the **next expiry** (strikes and hedges).
  `AO_V3_EXPIRY_DAY` = `next` (default) / `skip` (no trade that day, the 8 Dec rule) / `same` (expiring contracts).
  Backtest Sep 2025-Oct 2026, 5 lots, net: same −₹3k, next +₹1.09L (DD −₹73k), skip +₹82k (DD −₹51k).
* **Filters:** whole day skipped if the index opens > 0.5% from the
  previous close, or on a holiday / key event day;
  morning skipped if the 09:15-09:50 range is above 140 pts (NIFTY) / 450 pts (SENSEX); afternoon skipped if both
  morning legs were stopped, the morning lost ≥ ₹12,000, or the 4 intraday bots (Adaptive, Lemonn v3, Lemonn v4, Sunshine & Sunset) are together at ₹0 or better at the afternoon entry (from 9 Dec 2026; `pm_gate.py`, `PM_GATE=0` off).
* **Risk:** 50% stop on each short leg (resting SL-limit order at the exchange); once one leg is stopped the other's stop
  moves to entry +10%; daily hard stop −₹45,000.
  Margin check before each session on the hedged position (live: skip if funds < margin × 1.10).
* **Sheet:** `AO_Dual_v3`, one row per leg incl. hedge legs (+ columns Margin without hedges ₹, Hedge CE, Hedge PE,
  Hedge cost, written by column name). `Live P&L`: one row per session (from 10 Dec 2026; 8-9 Dec rows are per leg). **Tests:** `tests/test_lemonn_angelone.py`, `tests/test_v3_hedges.py`.

### Sunshine & Sunset

* **What:** Lemonn's hedged ATM straddle, user's "expiry day + day before" version: NIFTY Mon/Tue, SENSEX Wed/Thu, only
  when the weekly expiry is today or the next trading day.
* **When:** hedges (≤ ₹5 OTM) 09:21 then ATM straddle 09:22, morning exit 10:16 (NIFTY) / 10:30 (SENSEX); afternoon hedges
  + straddle 14:27 (NIFTY) / 13:35 (SENSEX), exit **15:20**.
* **Risk:** 50% stop per short leg (only that leg closes); SENSEX day trailing stop (lock ₹750/lot at ₹2,000/lot profit,
  +₹10 per further ₹20). Hedges are confirmed filled before the straddle is sold.
* **Skips:** Fridays, holidays, key event days (one Telegram note). Afternoon not traded when the 4 intraday bots (Adaptive, Lemonn v3, Lemonn v4, Sunshine & Sunset) are together at ₹0 or better at the afternoon entry (from 9 Dec 2026; `pm_gate.py`, `PM_GATE=0` off).
  Details: `sunshine_sunset/README.md`.
* **Sheet:** `SnS_Paper_Trades`, `SnS_Paper_Daily`. **Tests:** `sunshine_sunset/test_sns_paper.py`, `test_sns_live.py`.

### Afternoon "day already green" gate (`pm_gate.py`, 9 Dec 2026)

* Lemonn v3 and Sunshine & Sunset ask it just before their afternoon hedges: today's booked + open P&L of Adaptive,
  Lemonn v3, Lemonn v4 and Sunshine & Sunset (same LIVE/PAPER mode, before charges, open legs at AngelOne LTP). At or above
  `PM_GATE_MIN_PNL` (default ₹0) the afternoon session is skipped with a Telegram note. If an open leg has no price the
  afternoon is traded as before. `PM_GATE=0` turns it off. **Test:** `tests/test_pm_gate.py`.
* Why: minute-replay backtest Jan 2022-Oct 2026, 3 lots each: +₹1.38L vs doing nothing (₹16.56L), max drawdown −₹90k → −₹74k
  (lost 2023 −₹5k and 2024 −₹36k). Every "lock the day's profit after 2 pm" rule tested lost money (−₹0.17L to −₹2.8L).

### MACD Heikin-Ashi 2h credit spread v2

* **What:** NIFTY current-month credit spread, always in a position after the first signal. 2-hour Heikin-Ashi candles,
  MACD (12,26,9): MACD crosses above signal → put credit spread; below → call credit spread. v2 waits for a candle to close
  beyond the crossover candle's high / low (whipsaw filter) and targets ₹80-120 credit.
* **Exit:** reverse on the confirmed opposite signal; roll to next month at 15:15 when ≤ 7 days to expiry. No stop loss
  (the spread is hedged). On holidays and key event days: no new entry or reversal; an open spread is held.
* **Candle history check (from 10 Dec 2026):** if AngelOne's 15-min history has a hole (more than `MHA_MAX_GAP_DAYS`,
  default 6, calendar days between candles or before today) the run takes no signal: no entry, no reversal, the open
  spread is held, one Telegram alert, nothing cached, next run tries again. On 7 Dec 2026 the second history piece came
  back empty, the history ended on 7 Oct, and the 09:15 "bull confirmed" reversal was computed on that broken data
  (a real bull cross followed at 14:00 the same day, so the position now matches the correct signal).
* Code `macd_ha/macd_ha_bot.py` (AngelOne, NRML, cron every 5 min, `# MACD-HA`, see `macd_ha/README.md`); state `macd_ha/state/macd_ha_state.json`; its hourly P&L is read from `state/macd_v2_<date>.json`. **Tests:** `macd_ha/test_macd_ha.py`.

### 45-21 DTE NIFTY Strangle

* **What:** the defensive version of Omm's 45→21 DTE straddle (YouTube B94U_N10-R8), picked by the user on 7 Dec 2026
  from a search of about 3,900 variants: a NIFTY monthly short strangle, NRML, no hedges, 1 lot.
* **Entry:** **3:15 pm** on the first trading day with **45 calendar days or fewer** to the monthly expiry: sell the CE
  nearest **spot × 1.03** and the PE nearest **spot × 0.97**; the credit (CE + PE) is recorded. A missed entry is taken
  on a later day while 38+ days remain. Funds pre-check from 9:30 on an entry day (Telegram rings if short).
* **Stop:** once a day at **3:15 pm**, if the open loss is **1.5× the entry credit** or more, both legs are bought back;
  the bot waits for the next cycle. No target.
* **Exit:** 3:15 pm on the first trading day with **21 calendar days or fewer** left (missed: 9:20 the next morning).
  Event days: no new entry (moves a day), an open strangle is held.
* Code `strangle_45_21/strangle_45_21_bot.py` (AngelOne, NRML, cron every 5 min, `# STRANGLE-45-21`, see
  `strangle_45_21/README.md`); state `strangle_45_21/state/s45_state.json`; hourly P&L from `state/s45_<date>.json`.
  **Sheet:** `S45_Trades`, `S45_Daily`. **Tests:** `strangle_45_21/test_strangle_45_21.py`.

### ORB Retest credit spread

* **What:** the best version found on 10 Dec 2026 from Groww's opening-range-breakout videos (YouTube A0PszCOfm5s,
  -vVYU3-ZmFs), from about 5,400 variants on the user's own 1-minute data. NIFTY weekly, intraday, paper by default, 3 lots.
* **Signal:** opening range = NIFTY 1-minute closes 9:15-9:44. First close beyond it, a close back inside, then a close
  beyond the **same** side within 30 minutes = entry (by 15:10). One trade a day.
* **Trade:** up → sell the ATM PE + buy the 0.10-delta PE; down → sell the ATM CE + buy the 0.10-delta CE (hedge first).
* **Exit:** a 1-minute close beyond the other end of the range, else 15:15. No target. Skips the day 2 trading days
  before expiry, key event days and holidays.
* **Backtest (3 lots, Jan 2020 - Oct 2026):** ₹7.03L net, 763 trades, drawdown −₹1.56L; out of sample 2024-26 ₹1.86L,
  but only +₹16k in 2025 and +₹13k in 2026: the edge has faded.
* Code `orb_retest/orb_retest_bot.py` (AngelOne, INTRADAY, start 09:10 + watchdog every 5 min, `# ORB-RETEST`, see
  `orb_retest/README.md`); state `orb_retest/state/orb_state.json`; hourly P&L from `state/orb_retest_<date>.json`.
  **Sheet:** `ORB_Trades`, `ORB_Daily`. **Tests:** `orb_retest/test_orb_retest.py`.

### SAHI BTST option buying

* **What:** momentum option buying, bought in the afternoon and sold the next morning, on NIFTY, BANKNIFTY and SENSEX,
  CE and PE separately (1 lot each). At **9:25** the strike with a premium closest to **0.36% of spot** (±20%; NIFTY ≈ ₹94,
  BANKNIFTY ≈ ₹209, SENSEX ≈ ₹306; tie → cheaper) on the nearest expiry (expiry day → next; BANKNIFTY nearest monthly).
* **Entry:** buy when the premium reaches **1.3x** its 9:25 price, only **11:00-15:25**; both sides may trigger, no re-entry.
* **Exit:** next trading day from 9:15 sell when the price is **15% below its high**, else at **10:30**. Stop loss **50%**
  below the buy price until the exit (live: also a resting SL order at AngelOne on the buy day). Holidays only; event days
  are not skipped.
* Code `sahi_btst/sahi_btst_bot.py` (AngelOne, NRML only, start 09:07 + watchdog every 5 min, `# SAHI-BTST`, see
  `sahi_btst/README.md`); state `sahi_btst/state/sahi_btst_state.json`, so the overnight buys survive the VM's nightly
  stop; hourly P&L from `state/sahi_btst_<date>.json`. **Sheet:** `SAHI_BTST_Trades`, `SAHI_BTST_Daily`,
  `SAHI_BTST_Picks`. **Tests:** `sahi_btst/test_sahi_btst.py`.

### Option buyers: CE 3-min, PE 3-min, CE 5-min (strategy mix, 18 Dec 2026)

* **What:** three of the user's NIFTY option-buying strategies in one bot, `option_buy/option_buy_bot.py` (AngelOne,
  **INTRADAY**, start 09:11 + watchdog every 5 min, `# OPTION-BUY`, see `option_buy/README.md`). Each has its own paper /
  live switch and lots in Bot settings (`OB_CE3_*`, `OB_PE3_*`, `OB_CE5_*`); all three start in **paper** (user, 18 Dec).
* **CE buy 3-min (version E):** 3-min candle close > Supertrend(10,3), RSI(14) ≥ 75, close > pivot R1, close ≥ BB(20)
  mid + 2 SD, Williams %R > −10 → buy the weekly CE nearest ₹250; 9:30-15:12, 1 a day; SL 15%, from +30% trail 30% off the high.
* **PE buy 3-min (V3):** close < Supertrend(7,3), RSI ≤ 25, close < pivot, close ≤ BB mid − 2.5 SD, ADX ≥ 20 → weekly PE
  nearest ₹200; 9:24-14:00, re-entry; SL 30% stepping 15%, target +50%, exit on a close above Supertrend.
* **CE buy 5-min (best):** close > Supertrend(10,3), RSI > 70, close > R1, close ≥ BB upper → weekly CE nearest ₹250;
  9:20-15:10, re-entry, no trades on expiry day or the day before; SL 15%, at +50% the stop moves to +25%.
* **Exit time 15:15** for all three (user, 19 Dec 2026: intraday trades out by 3:15 pm; the backtests used 15:28).
* Indicators match TradingView (Wilder RSI / ATR / ADX, population SD Bollinger, classic pivots from the previous day),
  checked against the backtest code. **Sheet:** `OB_Trades`, `OB_Daily`. **Tests:** `option_buy/test_option_buy.py`.

### 62.5 BTST (strategy mix, 18 Dec 2026)

* **What:** the 62.5 BTST base rules on the SAHI BTST engine (`btst625/btst625_bot.py` sets the SAHI bot's settings and
  runs it under its own name, state, tabs and lock; start 09:09 + watchdog, NRML, `# BTST625`). NIFTY only, 1 lot, paper.
* **Rules:** at 9:20 note the CE and PE nearest ₹62.5 (₹50-75, nearest expiry after today); buy each at 1.5x its 9:20
  price until 15:25; SL 50% (also overnight); sell the next trading day at 9:25. No trail, no gap SL, no cap.
* **Sheet:** `B62_BTST_Trades`, `B62_BTST_Daily`, `B62_BTST_Picks`. **Tests:** `btst625/test_btst625.py`. SAHI and
  62.5 BTST net each other's NIFTY positions (same account, both NRML).

### Strategy mix switch (`mix12/`, 18 Dec 2026)

* One ON/OFF switch, with lots per strategy, on the dashboard's **Live desk** ("Strategy mix" panel) and in the Bot
  settings workflow (`mix` + `mix_plan` inputs). Members: 45-21, ORB Retest, MACD HA, SAHI BTST, the three option
  buyers, 62.5 BTST. Full details and backtests: `mix12/README.md`.
* **OFF** = `MIX12_ON=0`: the member bots open **no new trades**; open positions keep their stops and exits.
* **ON** with lots: the 4 intraday sellers paper at 3 lots; 45-21 / ORB / MACD / SAHI live at the chosen lots; the
  option buyers keep their own paper/live; a strategy at 0 lots is left out (`MIX12_PAUSED`, no new trades).
* Two ready-made lot plans: **Mix as chosen** (45-21 / ORB / MACD 2, SAHI N+BN 1, buyers 2, 62.5 BTST 1: ₹56k a month,
  drawdown −₹1.37L, peak ₹8.3L) and **About ₹1 lakh a month** (45-21 3, ORB 4, MACD 3, SAHI NIFTY 2, buyers 5 each,
  62.5 BTST 3: ₹1.0L a month, last 3 years ₹91k, drawdown about −₹1.6L, peak about ₹15.2L), backtests Jan 2020 -
  Oct 2026 with 0.5% slippage.
* The ON/OFF and left-out parts reach a running VM at once; lots and live/paper at the next VM start.
  **Tests:** `mix12/test_mix12.py`.

### ₹40L Plan B (`plan40l/`, 19 Dec 2026, PAPER = report only)

* ETF ki Dukan ₹14.5L (₹14,500 buys) + Hilega-Milega NIFTY 500 ₹14.5L + liquid fund ₹9L pledged + ₹2L cash; the
  strategy mix on pledged margin (Start = "mix as chosen", Full = "about ₹1 lakh a month"); ₹1L a month out from
  month 7 (cash → liquid above margin → sell the larger equity pot). **Rules: `plan40l/RULEBOOK.md`.**
* Bot settings `plan` = "₹40L Plan B: Start / Full lots" reports what it would change; it applies only with the controller
  switched to LIVE (dashboard) + LIVE typed. Cron `# PLAN40L`: 08:32 margin cover + reserve check, 15:57 pot values (V2 tab
  `Plan40L`) + month-end withdrawal plan. Dashboard: Live desk "₹40L Plan B"
  panel, which also has the controller switch, Start / Full lots and all plan settings (no repo variables). **Tests:** `plan40l/test_plan40l.py`. (The ₹30L plan's crons are retired; `plan30l/` stays.)

### ETF ki Dukan (₹40 lakh plan)

* **What:** buy the weakest ETFs / NIFTY 50 stocks by RSI(14), sell into strength. Universe 47 ETFs (incl. GOLDBEES,
  SILVERBEES) + 30 NIFTY 50 stocks; refreshed every 1 Apr / 1 Oct by liquidity.
* **Rules:** fixed ₹40k buys (new and averaging), max 30 positions, top 8 ETFs + top 2 stocks by lowest RSI; target ETF +5%
  / stock +8% (sell 80%, keep 20% as core; core sold whole at 3x); average ETF −4% / stock −8%; 1 sell and 1 averaging
  buy a day; no re-buy of a sold counter for 7 days. Sell ~15:00, buys ~15:10, delivery (CNC).
* **Backtest:** ₹40L → ₹80.9L including ₹15k/month withdrawals after 6 months, 16.1% a year, max drawdown −11.7%.
* Details, setup and the go-live checklist: `etf_dukan/README.md`. **Tests:** `etf_dukan/test_universe_refresh.py`,
  read-only VM check `etf_dukan/check_setup.py`.

### Hilega-Milega weekly swing (alerts + paper)

* **What (NIFTY 500 best setup, from 19 Dec 2026):** weekly RSI(9) with its WMA21 ("red") and EMA3 ("green") on NIFTY 500
  stocks with turnover above ₹20 cr. Buy when green crosses above red with RSI above 50, only while NIFTY 50 closes above its
  10-week EMA; rank by momentum (13-week + 52-week return); sell when green closes below red or at +50%. No stop-loss.
* **Alerts:** GitHub Actions every Friday 16:45 IST (`hilega-milega-weekly.yml`), every signal to Telegram + sheet tabs
  `HM_Trades`, `HM_Signals`, `HM_Weekly`.
* **Paper book:** `hilega_milega/hm_paper.py` on the VM (09:25 / 15:30), ₹40L in 15 slots (net worth / 15) at AngelOne's
  open price, +50% target checked on daily highs.
* **Backtest (point-in-time NIFTY 500, 15 slots, after costs and tax):** last 5 years 18.6% a year, worst fall −21.8%
  (₹40L → ₹93.9L); 2016-2021 22.3%. The old F&O rule had 14.9% CAGR, −26.7% (2016-2026, before tax).
  **Tests:** `hilega_milega/test_hm_alerts.py`, `test_hm_paper.py`.

### Live P&L record (all bots)

Every bot keeps writing all its trades, paper and live, to its own tab, each row marked paper or live. On top of
that, **live trades only** are added to the `Live P&L` tab of the V2 sheet (one row per closed trade, session or
sale: gross, estimated charges, net) by `live_ledger.py`. Paper trades never go there, so that tab is your actual
P&L. A row that can't be written is kept in `state/live_ledger_outbox.jsonl` and sent with the next one; each row
is sent once. Tab and sheet can be changed with `LIVE_LEDGER_TAB` / `LIVE_LEDGER_SHEET_ID`.

One row per trade: Adaptive one per day, Lemonn v4 one per day, Lemonn v3 and Sunshine & Sunset one per session
(v3 was one per leg until 9 Dec 2026), MACD / 45-21 one per closed spread or strangle, SAHI one per sale, ORB one per trade.

**Day-end check (`live_ledger_check.py`, 15:48, from 10 Dec 2026):** on 9 Dec both Sunshine & Sunset sessions were in
the bot's own tab but never reached `Live P&L`. The check reads the bots' own tabs (`Sheet1`, `AO_v4_Trades`,
`AO_Dual_v3`, `SnS_Paper_Trades`, `MACD_HA_Trades`, `SAHI_BTST_Trades`, `S45_Trades`, `ORB_Trades`), finds the day's closed LIVE
trades that `Live P&L` lacks (by ref, or same bot + date + symbol / session), adds them with "added by day-end check"
in `Logged at`, and sends one Telegram note listing them. `python3 live_ledger_check.py --since 2026-12-03 --dry-run`
shows what it would add for older days. Also since 10 Dec a bot that queues a row waits while another bot is sending,
so a row can no longer be wiped together with the sent ones.

**Rows as they happen (`sheet_sync.py`, from 17 Dec 2026):** some live trades reached the sheet and the dashboard only
at day end. Two causes: (1) when Google refused a write (429 "busy": every bot, the dashboard and the tests share one
service account) the row was dropped until that bot's next write of it, usually the day-end one, and a bot whose sheet
could not be opened at start wrote nothing all day; (2) Lemonn v4 wrote its `AO_v4_Daily` / `AO_v4_Trades` rows only
at day end, and Lemonn v3 wrote a leg only after it closed. Now every bot keeps a refused row on disk
(`<bot>/state/sheet_pending.json`, Adaptive `adaptive_sheet_pending.json`) and resends it every minute from its loop
(cron bots: on their next run), without ever waiting on Google; the sheet is opened again if it failed at start; rows
waiting for `Live P&L` are resent on the same minute pace (not only with the next trade or at 15:48). v4 writes its day
row and its legs (Reason `OPEN`) at entry and updates the same rows at each exit; v3 writes a session's legs when they
open and updates them when they close; v4 also writes its row on key event days (10 Dec had none).

**Slippage log (`fill_log.py` + `fill_report.py`, from 16 Dec 2026):** every bot gets its AngelOne connection from
`ao_session.connect()`, and that shared wrapper now remembers every price it reads and writes one line per
`placeOrder` / `modifyOrder` to `state/fills/<date>.jsonl`: time, bot, symbol, side, qty, limit / trigger and the price on
the screen when the order went out (with its age; read once more if older than 10 s). At 15:52 `fill_report.py` reads
the order book once, adds each order's average fill and writes the V2 tab `Fills` (slippage ₹/unit, %, ₹ total, and fill
vs trigger for stop orders; + = it cost you) plus one Telegram line per bot. No bot needed its own change. `FILL_LOG=0`
in config.env turns it off; `python3 fill_report.py --dry-run` prints today's rows.

### Retired

The old Dhan copies of Lemonn v3 / v4 (`dhan_improved_with_filters.py`, `lemonn_nifty_sideways_v4_dhan.py`) and their
two connectivity tests were deleted on 8 Dec 2026 (every strategy runs on AngelOne since 2 Dec 2026); git history
keeps them. `setup_vm_extras.sh` still comments out a Dhan line left in an old crontab.

## Testing

`run_all_tests.py` is one run for every strategy. Use it after market hours (the live part refuses to start between
09:00 and 15:45 IST so it cannot disturb the bots):

```
cd ~/trading-bot
python3 run_all_tests.py                  # sanity + regression: offline, no orders, a few minutes
python3 run_all_tests.py --uat --telegram # + live READ-ONLY checks on the VM, result to Telegram
python3 run_all_tests.py --sanity         # seconds: compile, scripts, JSON, calendar files, crontab
python3 run_all_tests.py --only sunshine  # one area
python3 run_all_tests.py --list           # what is checked
```

* **Sanity:** every `.py` compiles, every `.sh` parses, JSON loads, holiday / event files parse (warns when the next
  key event or next year's holidays are missing), the Bot settings script runs, and on the VM the crontab has every bot
  and no retired Dhan line.
* **Regression:** every strategy's offline suite on a simulated market and broker (no login, orders, Telegram or
  Google): Adaptive, Lemonn v3/v4, shared session, key event days, hourly P&L, Sunshine & Sunset paper + live path,
  Hilega-Milega alerts + paper, ETF universe refresh, MACD v2 (when present), and the dashboard in demo mode.
* **UAT (`--uat`):** on the VM, read-only: AngelOne login via the shared session, NIFTY and India VIX prices, funds, the
  margin calculator for a 1-lot NIFTY straddle, the V2 Google Sheet, the dashboard, ETF ki Dukan's setup check and every
  report script in print-only mode. **No order is placed.**

Exit code 0 means everything passed; a report is saved to `logs/test_report_<date>_<time>.txt`.

**From GitHub (no SSH needed):** Actions → **Run all tests (after hours)** → Run workflow. Pick *VM: sanity + regression
+ UAT* (after 15:45 IST; refused while the bots trade), *VM: sanity + regression only*, *VM: sanity only*, or
*GitHub only* (offline suites on a GitHub runner, any time, VM not needed). Optional: a name filter and Telegram on/off.

## What runs (Mon to Fri, IST)

| Time | Bot | File | Broker | Mode | Log |
|---|---|---|---|---|---|
| 08:10 login, 16:25 logout | One AngelOne session shared by every AngelOne bot | `ao_session.py` | AngelOne | n/a | `ao_session.log` |
| 08:32 | ₹40L Plan B check: margin cover (now / Start / Full), 50% cash rule, premium cash, months of withdrawals spare (Telegram; rings when short) | `plan40l/plan40l.py check` | AngelOne funds + holdings (read only) | n/a | `plan40l.log` |
| 09:08 → exit 15:15 + watchdog every 10 min | NIFTY sideways ATM straddle (Lemonn v4) | `lemonn_nifty_sideways_v4_angelone.py` | AngelOne | Paper unless `AO_V4_PAPER_MODE=0` | `lemonn_ao_v4.log` |
| 09:12 → afternoon exit 15:10 + watchdog every 10 min | NIFTY + SENSEX dual-session strangle (Lemonn v3) | `lemonn_dual_session_v3_angelone.py` | AngelOne | Paper unless `AO_V3_PAPER_MODE=0` | `lemonn_ao_v3.log` |
| 09:35 start, 09:45 entry → exit 15:05 | Adaptive strangle | `adaptive_strangle_v2.py` | AngelOne | `PAPER_MODE` in config.env (Bot settings workflow; paper with an alert if the saved settings cannot be read at boot) | `algo_trade_v2.log` |
| 09:00 → exit 15:20, Mon-Thu (cron every 5 min, flock) | Sunshine & Sunset: NIFTY Mon/Tue, SENSEX Wed/Thu, expiry day + day before only | `sunshine_sunset/sns_paper.py` | AngelOne | Paper unless `SNS_PAPER_MODE=0` (Bot settings workflow) | `sunshine_sunset/logs/paper.log` |
| every 5 min 09:15-15:40 (cron, flock); roll 15:15 | MACD Heikin-Ashi monthly NIFTY credit spread, positional (NRML) | `macd_ha/macd_ha_bot.py` | AngelOne | Paper unless `MHA_PAPER_MODE=0` (Bot settings workflow) | `macd_ha/logs/bot.log` |
| every 5 min 09:15-15:40 (cron, flock); entry / stop / exit only at 15:15 | 45-21 DTE NIFTY monthly strangle, positional (NRML) | `strangle_45_21/strangle_45_21_bot.py` | AngelOne | Paper unless `S45_PAPER_MODE=0` (Bot settings workflow) | `strangle_45_21/logs/bot.log` |
| 09:07 → 15:38 + watchdog every 5 min (flock); picks 09:25, buys 11:00-15:25, next-day exits 09:15-10:30 | SAHI BTST option buying: NIFTY, BANKNIFTY, SENSEX, held overnight (NRML) | `sahi_btst/sahi_btst_bot.py` | AngelOne | Paper unless `SB_PAPER_MODE=0` (Bot settings workflow) | `sahi_btst/logs/bot.log` |
| 09:10 → 15:30 + watchdog every 5 min (flock); range 09:15-09:44, entries by 15:10, exit 15:15 | ORB Retest NIFTY weekly credit spread, intraday | `orb_retest/orb_retest_bot.py` | AngelOne | Paper unless `ORB_PAPER_MODE=0` (Bot settings workflow) | `orb_retest/logs/bot.log` |
| 09:11 → 15:30 + watchdog every 5 min (flock); entries 09:20-15:10, all sold by 15:15 | Option buyers: CE 3-min E, PE 3-min V3, CE 5-min, NIFTY weekly, intraday | `option_buy/option_buy_bot.py` | AngelOne | Paper unless `OB_<CE3/PE3/CE5>_PAPER_MODE=0` (Bot settings workflow) | `option_buy/logs/bot.log` |
| 09:09 → 15:38 + watchdog every 5 min (flock); picks 09:20, buys 09:20-15:25, next-day exit 09:25 | 62.5 BTST NIFTY option buying, overnight (NRML) | `btst625/btst625_bot.py` | AngelOne | Paper unless `B62_PAPER_MODE=0` (Bot settings workflow) | `btst625/logs/bot.log` |
| 09:25 and 15:30 | Hilega-Milega paper trading (AngelOne prices, no orders) | `hilega_milega/hm_paper.py` | AngelOne | Paper only | `hilega_milega/logs/paper.log` |
| 14:45 (sells 15:00, buys 15:10) + watchdog every 5 min 14:50-15:15 | ETF ki Dukan | `etf_dukan/etf_dukan_bot.py run` | AngelOne | Paper unless `EKD_PAPER_MODE=0` | `etf_dukan/logs/cron.log` |
| 10:15, 11:15 ... 15:15 | Hourly P&L of every option strategy with a trade today, paper and live, in one Telegram message | `hourly_pnl.py` | AngelOne prices | n/a | `hourly_pnl.log` |
| 15:40 (back-up 16:10) | Hilega-Milega daily F&O buy scan (fresh daily RSI cross; Telegram top 5 + dashboard tab, no orders; replaced the hourly scan 10 Dec 2026) | `hilega_milega/hm_daily.py` | Yahoo prices | Alerts only | `hilega_milega/logs/daily_scan.log` |
| 15:48 | Day-end check: every LIVE trade in the bots' own tabs is also in `Live P&L`; lost rows added + one Telegram note | `live_ledger_check.py` | none | n/a | `live_ledger_check.log` |
| 15:50 | Live and paper P&L of every bot to the V2 tab "P&L by mode" | `pnl_tracker.py` | none | n/a | `pnl_tracker.log` |
| 15:52 | Slippage: price at order time vs fill for every live order, to the V2 tab "Fills" + one Telegram line per bot | `fill_report.py` | AngelOne order book | n/a | `fill_report.log` |
| 15:54 (back-up 16:15) | Your own AngelOne trades in RSI shopping-list stocks (stock options; bots' orders left out) to the V2 tab "Shopping Trades": new legs, exits with P&L, expiry; no duplicates with the Record button + one Telegram note | `dashboard/shop_autorecord.py` | AngelOne trade + position book (read only) | n/a | `shop_autorecord.log` |
| 15:57 | ₹40L Plan B: value of each pot to the V2 tab "Plan40L"; last trading day of a month from month 7: the ₹1L withdrawal plan (Telegram) | `plan40l/plan40l.py snapshot` | AngelOne funds + holdings, bot ledgers (read only) | n/a | `plan40l.log` |
| 09:00 | NSE holidays + key event days to the V2 sheet tab "Market Calendar" | `market_calendar_sync.py` | none | n/a | `market_calendar.log` |
| 15:45 | Daily summary of all bots to Telegram (reads the bots' files only), plus a warning when tomorrow is a holiday or key event day | `daily_summary.py` | none | n/a | `daily_summary.log` |
| 09:00 daily, logrotate hourly | Disk housekeeping | `cleanup_logs.sh`, `bot_logrotate.conf` | none | n/a | `cleanup.log` |

**Option exits (7 Dec 2026, replaces the 2 Dec 15:00-15:08 rule):** from 7 Dec NSE F&O trades until 15:45 and
brokers moved their intraday auto square-off later (AngelOne was 15:10). The option bots exit one after another:
Adaptive Strangle 15:05, Lemonn v3 afternoon 15:10, Lemonn v4 15:15, Sunshine & Sunset 15:20, ORB Retest and the option buyers 15:15 (user, 19 Dec 2026). AngelOne's square-off time
is set once in `angelone_broker.py` (`AO_INTRADAY_SQUAREOFF`, default 15:25, AngelOne's time from 7 Dec 2026; change it in config.env if
AngelOne moves it again). The Lemonn bots retry a failed exit until 1 minute before it (15:24), and from then on check AngelOne before
buying back, so a leg AngelOne already squared off is booked, not bought again. The Adaptive watchdog now also runs at
15:00 and 15:10. The MACD HA spread, SAHI BTST and the 45-21 strangle are the positional bots: their orders are CARRYFORWARD
(NRML), so the square-off does not touch them; MACD's 15:15 monthly roll and the strangle's 15:15 entry / stop / exit run at the
same minute as the Lemonn v4 exit (separate orders and strikes). Each of the three takes the others' live CARRYFORWARD holdings
off AngelOne's net before it sizes an exit, and the strangle never sells a strike another live bot holds.

**Everything on AngelOne (2 Dec 2026):** `startup.sh` no longer schedules the Dhan bots; see [Retired](#retired).

Paper/live and size for every bot above are set with the **Bot settings (paper/live, lots)** workflow
(Actions → Bot settings → Run workflow): pick a strategy (or all), paper / live / keep, lots (option bots,
1-20) or the ETF buy amount (₹ per buy). Going live, or adding lots to a live bot, needs `LIVE` typed in the
confirm box. Every run posts the result to Telegram; run it with everything on "keep" to see the current settings.
The values are kept in the VM metadata key `bot-settings` (numbers only) and override the defaults in
`startup.sh` / the `EKD_PAPER_MODE` variable. If the VM is running outside 09:00-15:35 IST they are applied at once,
otherwise from the next boot. A bot that is already running keeps its settings until its next start.
**SAHI BTST indices** (NIFTY / BANKNIFTY / SENSEX, any mix, or none) is a separate dropdown in the same workflow. When
it is the only change it is written on a running VM at any time and the bot reads it before its 9:25 picks, so it
can be changed for a particular day (see `sahi_btst/README.md`).

The crontab is written by `startup.sh` (plus `etf_dukan/setup_etf_dukan.sh` for the ETF line and `setup_vm_extras.sh`
for the 15:45 summary, the shared AngelOne session, the Hilega-Milega, Sunshine & Sunset, MACD HA, SAHI BTST, 45-21 strangle, ORB Retest, option buyers, 62.5 BTST bots and the two Lemonn AngelOne bots) on every boot. Edit the schedule there, not on the VM.

### Many bots on one AngelOne account

The Adaptive Strangle, Sunshine & Sunset, MACD HA spread, SAHI BTST, 45-21 strangle, ORB Retest, ETF ki Dukan, Hilega-Milega paper and the two Lemonn AngelOne bots all
use the same AngelOne client. Rules that keep them apart (`angelone_broker.py` for the Lemonn bots):

* **One session:** `ao_session.py` logs in once at 08:10 and saves the session to `state/ao_session.json` (owner-only,
  git-ignored); every AngelOne bot reuses it and no bot logs out. A bot started before 09:05 waits for it until 09:14;
  after that the first bot logs in and saves it for the rest (file lock: one login). If AngelOne rejects the token
  mid-day, the bot takes the session another bot already renewed or logs in once (at most 4 times a day per bot); an
  order is re-sent only if the token was really bad. The 16:25 logout waits until no AngelOne bot is still running (at
  most until 15:58). `AO_SHARED_SESSION=0` in config.env = every bot logs in on its own, as before.
* **Own quantity only:** the Lemonn bots close exactly the quantity they opened, never "the whole symbol". After a restart
  and after each exit they compare AngelOne's net position with their own share, after taking off what the other bots'
  state files say they hold. They refuse a strike the live Adaptive Strangle holds, because its exit closes the whole symbol
  (it trades the next weekly expiry and these bots the nearest one, so this should not happen).
* **Margin:** before each entry the Lemonn bots ask AngelOne for the margin of the new position and compare it with the
  funds free right now (which already reflects every other bot). Live: the entry is skipped if it does not fit with 10%
  headroom. Paper: both numbers go into the sheet, so you can see what going live would need.
* **Price-call meter (from 10 Dec 2026, PR #55):** AngelOne allows about 500 price calls a minute and 5,000 an hour per
  endpoint for the whole account. `ao_session.py` counts every bot's `getMarketData` / `ltpData` call in
  `state/ao_quota.json`; from 80% of a limit, bots other than `AO_QUOTE_PRIORITY` (default: the Adaptive Strangle) wait
  3 s per price call, and a refused call ("exceeding access rate") is logged and rings Telegram with the counts.
* **Positions you close by hand (`hand_close.py`, from 10 Dec 2026):** every LIVE option bot (Adaptive, Lemonn v3/v4,
  Sunshine & Sunset, MACD HA, SAHI BTST, 45-21) checks AngelOne's position book about once a minute (every run for the
  cron bots). A leg whose quantity is gone at AngelOne, after taking off what the other bots hold, is booked as
  `CLOSED BY HAND at AngelOne` at your fill price from AngelOne's trade book, in the bot's own tab, `Live P&L` and the
  Live desk (✋ note on the bot's row). The bot cancels its own resting stop for that leg, sells its own hedge if the
  short is gone (same rule as a stopped short), never re-opens the position you closed (MACD HA: not the same side
  until the opposite signal; Lemonn v3 and Sunshine & Sunset still run their next session of the day as usual), and
  keeps managing any leg you left open. It is read only: a failed or empty read, a
  partial close or a leg opened in the last 3 minutes changes nothing, and a close must show on two reads a minute
  apart (an intraday leg also needs today's closing trade in the book). A carry-forward leg you closed on an earlier
  day has no fill in today's trade book: the bot then places no order on it, asks on Telegram, and takes the price you
  type in the V2 tab `Hand exits` (Date closed, Bot, Symbol, Qty, Exit price, Note), or the last price at 15:00. One
  cached position book (`state/ao_books.json`, under a minute old) serves all bots and the Live desk, so this adds
  about 60 `getPosition` calls an hour and no price calls. `HAND_CLOSE=0` in config.env turns it off.
  From 23 Dec 2026 a LIVE ETF ki Dukan records shares you sell yourself too (see `etf_dukan/README.md`).
  From 17 Dec 2026 ORB Retest is covered too, and a LIVE position a bot still held when it was switched to PAPER
  (SAHI BTST, MACD HA, 45-21: the bot parks it and stops trading it) is still watched, read only. When AngelOne shows
  it gone (closed by you, or expired) it is booked CLOSED in the bot's tab (Mode LIVE) and in `Live P&L`, but only with
  a real price (trade book, `Hand exits` tab, position book): never at a stale last price. Without one, Telegram asks
  once a day for the price in `Hand exits` (0.05 for an option that expired worthless). The other bots count these
  parked positions as held, so they never look like a hand close of their own.
* **Request limits:** the Lemonn bots poll every 3 s and read the order book at most once a second. A session belongs
  to the app key it was made with, so with the shared session every bot uses `API_KEY` (the optional `LEMONN_AO_API_KEY`
  / `EKD_API_KEY` are used only with `AO_SHARED_SESSION=0`).

### If the VM restarts during the day

State files live on the VM's disk (git-ignored, so the boot's `git reset --hard` keeps them) and the watchdog cron
lines bring each bot back. After a reboot `boot_gate.sh` (put in front of every bot's cron line by
`setup_vm_extras.sh`) holds the bots until the boot setup has rewritten config.env and applied the Bot settings
(flag `/run/trading-bot-ready`, or 15 min after boot if the setup failed), so no bot comes up in the wrong paper/live mode.
Run locks carry the boot id, so a pid number reused after the reboot is never taken for a running bot.

| Bot | After a mid-day restart |
|---|---|
| Adaptive Strangle | Not resumed: the watchdog squares off the open legs (on a clean shutdown the bot tries to close them itself). Its backup stops at AngelOne protect the legs while the VM is down. Booted before 09:55: it still trades the day. |
| Lemonn v3 / v4 | Resume open legs, stops and exits from `state/` within 10 min. Refuse to resume (alert) if the paper/live mode changed. |
| Sunshine & Sunset | Resumes open sessions; a session whose entry passed while the VM was down is skipped. |
| MACD HA | Nothing lost: positional (NRML) and checks every 5 min. |
| 45-21 strangle | Nothing lost: positional (NRML), checks every 5 min, state in `strangle_45_21/state`. A missed 15:15 exit is done at 9:20 the next morning; a missed entry is taken on a later day while 38+ days remain; a crash mid-entry finishes the second leg on the next run. Live: checked against AngelOne's position book every morning. |
| SAHI BTST | Back within 5 min from `sahi_btst/state`. Overnight buys are picked up every morning (the VM is off at night). Missed 9:25: the 9:25 prices are rebuilt from 1-minute candles. Restarted during the next-day exit: the high since 9:15 is rebuilt from candles, and an exit (trail or SL) that should have happened while it was down is done at once. A trigger crossed and lost while down is missed. |
| ORB Retest | Back within 5 min from `orb_retest/state`; the range and signal are rebuilt from 1-minute candles. A signal more than 3 minutes old is not traded (the day is missed rather than entered late); an open spread is still stopped or closed at 15:15. |
| Option buyers | Back within 5 min from `option_buy/state`; candles rebuilt from AngelOne. A signal more than 2 minutes old is not traded; an open buy is still stopped or sold at 15:15. |
| 62.5 BTST | As SAHI BTST (same engine), from `btst625/state`. |
| ETF ki Dukan | Watchdog: starts the day if the VM was off at 14:45, or resumes a run that was cut short (at most twice); orders already sent are recovered; a finished day is never run again. |
| Hilega-Milega, hourly P&L, daily summary | Only the slot inside the outage is missed. |
| Shared AngelOne login | Booted after 08:10: the first bot logs in and shares it. |

### If the VM is lost: rebuild it

`vm_recovery/vm_recovery.sh` (run in Google Cloud Shell) saves the VM's settings, protects its disk, schedules daily
snapshots and, on a bad day, rebuilds the same VM with its disk (or a snapshot) and the static IP. Runbook:
[vm_recovery/VM_RECOVERY.md](vm_recovery/VM_RECOVERY.md).

### GCP instance schedule (VM on/off)

The schedule must keep the VM up from before the first bot to after the 15:45 summary. GCP can run a
schedule up to 15 minutes late, so use **start 08:00 IST, stop 16:30 IST, Monday to Friday** (user's schedule from 10 Dec 2026; the shared AngelOne login is 08:10 and the logout 16:25).
The instance schedule needs the Compute Engine service agent to have permission to start/stop the VM
(GCP shows a warning on the schedule page if it does not).

### Telegram

All bots send through `notify.py`: routine messages (entries, exits, status, plans) arrive **silently**,
problems (🚨 ❌ ⚠️ ⚡ or "MANUALLY") ring, and the same message is not repeated within 10 minutes.
The adaptive strangle posts a P&L update every 90 minutes while in a trade (`STATUS_EVERY_MIN`).
The 15:45 summary rings once a day. Optional config.env settings: `TG_SILENT_ROUTINE=0` (every message rings),
`TG_DEDUP_SECS`, `STATUS_EVERY_MIN`, `DISK_WARN_PCT` (default 80).

### Disk

`bot_logrotate.conf`: every `*.log` is rotated weekly or at 5 MB, 8 gzip copies, nothing older than 60 days.
`cleanup_logs.sh` (09:00): SmartAPI `logs/<date>/` after 3 days, adaptive run locks after 10, Dhan daily state
after 45, ETF caches/backups, then a Telegram alert if the disk is still above 80%. `setup_vm_extras.sh`
caps the system journal at 200 MB and empties the apt cache on every boot.

## Repository layout

```
.github/workflows/
  bot-settings.yml          Manual: paper/live and lots per bot (or all), LIVE confirm, Telegram report
  vm-deploy.yml             Manual: push startup.sh + secrets to VM metadata (optionally re-run it now)
  etf-dukan-check.yml       Manual: runs etf_dukan/check_setup.py on the VM
  run-tests.yml             Manual: run_all_tests.py on the VM (sanity, regression, read-only UAT) or on GitHub
  hilega-milega-weekly.yml  Fri 16:45 IST (+ Sat/Mon back-ups): Hilega-Milega weekly NIFTY 500 alerts to Telegram + sheet
startup.sh                  VM boot script: packages, clone/pull main, /etc/trade-config/config.env, crontab
requirements.txt            Python packages for the root bots
cleanup_logs.sh             Daily 09:00: old log folders, run locks, old state files, ETF caches, disk alert
bot_logrotate.conf          Logrotate, checked hourly (weekly or 5 MB, keep 8 compressed)
setup_vm_extras.sh          Run on boot by etf_dukan/setup_etf_dukan.sh: cron lines for the AngelOne session, Lemonn, SNS, HM,
                            hourly P&L, market calendar, 15:45 summary, Live P&L check, P&L by mode, fill report; journald cap
ao_session.py               One AngelOne session for every AngelOne bot (login 08:10, logout 16:25)
notify.py                   Shared Telegram sender (silent routine messages, no repeats)
daily_summary.py            15:45 Telegram summary of every bot (+ tomorrow's holiday / key event warning)
hourly_pnl.py               10:15-15:15 hourly Telegram: P&L of every option strategy, paper and live
live_ledger.py              Live trades of every bot to the V2 tab 'Live P&L' (outbox, sent once by ref)
live_ledger_check.py        15:48 day-end check: live trades missing from 'Live P&L' added from the bots' own tabs
fill_log.py                 Price at order time for every order of every bot (hooked into ao_session), state/fills/
fill_report.py              15:52 slippage report: logged price vs order-book fill -> V2 tab 'Fills' + Telegram
dashboard/shop_autorecord.py 15:54 your AngelOne trades in shopping-list stocks -> V2 tab 'Shopping Trades' + Telegram
hand_close.py               Positions closed by hand in the AngelOne app: read-only check shared by every live bot
sheet_sync.py               Sheet rows as they happen: resend queue for rows Google refused, key-matched row updates
market_events.txt           Key market event days (RBI, Budget, election results, Fed): option bots skip them
market_events.py            Reads market_events.txt and etf_dukan/nse_holidays.txt (event_on(day), calendar())
market_calendar_sync.py     09:00: both lists to the V2 sheet tab "Market Calendar"
run_all_tests.py            One after-hours run: sanity + regression (+ --uat live read-only checks)

adaptive_strangle_v2.py     AngelOne adaptive strangle (file name kept: cron uses it; code is V4.4)
lemonn_nifty_sideways_v4_angelone.py  AngelOne copy of the Lemonn v4 straddle (`... check` = read-only feed check)
lemonn_dual_session_v3_angelone.py    AngelOne copy of the Lemonn v3 dual-session (`... check` = read-only feed check)
angelone_broker.py          AngelOne helper for the two Lemonn AngelOne bots (login, data, orders, shared-account rules)

tests/                      Offline tests of the root bots and helpers (run_all_tests.py runs them all; each also runs
                            alone, e.g. python3 tests/test_adaptive_exit.py): Adaptive exit and hedges, Lemonn AngelOne
                            days, shared session, key event days, hourly P&L, dashboard P&L, Live P&L ledger, Sheets
                            quota retry; test_reliability.py = read-only diagnostics of the Adaptive Strangle on the VM

etf_dukan/                  ETF ki Dukan bot, its own README, setup script and setup check
dashboard/                  Strategy Desk: password-protected dashboard on port 8080, incl. the RSI shopping list tab
                            (your sheet + bottom-15 reversal check, news, option ideas, your own trades; see dashboard/README.md)
hilega_milega/              Hilega-Milega weekly NIFTY 500 alerts (alerts only, runs on GitHub, not the VM) + paper bot
sunshine_sunset/            Sunshine & Sunset NIFTY/SENSEX straddle on AngelOne, paper or live (see its README)
macd_ha/                    MACD Heikin-Ashi 2h monthly NIFTY credit spread, positional, paper or live (see its README)
sahi_btst/                  SAHI BTST option buying on NIFTY / BANKNIFTY / SENSEX, overnight, paper or live (see its README)
option_buy/                 Option buyers (CE 3-min E, PE 3-min V3, CE 5-min), NIFTY intraday, paper or live (see its README)
btst625/                    62.5 BTST NIFTY option buying on the SAHI engine, overnight, paper or live (see its README)
mix12/                      Strategy mix switch: one ON/OFF for the user's chosen combination (see its README)
plan40l/                    ₹40L Plan B controller (paper = report only) + RULEBOOK.md for the whole setup
orb_retest/                 ORB Retest NIFTY weekly credit spread (Groww opening-range videos), intraday, paper or live (see its README)
strangle_45_21/             45-21 DTE NIFTY monthly strangle (3% OTM, 1.5x credit stop), positional, paper or live (see its README)
```

The bot scripts stay in the repository root on purpose: the crontab, the relative run-lock files
(`run_lock_*.json`), the `state/` folder (created next to each script) and `service_account.json`
all assume `~/trading-bot/<script>.py`. Moving a script means changing `startup.sh` in the same commit.

## How a deploy works

1. Merge to `main` (never push to `main` directly).
2. Next morning the GCP instance schedule starts the VM. It runs the `startup.sh` saved in its metadata, which runs
   `git reset --hard origin/main` in `~/trading-bot`, writes `/etc/trade-config/config.env`, decodes
   `service_account.json`, installs the crontab and runs `etf_dukan/setup_etf_dukan.sh` (which also runs
   `setup_vm_extras.sh` and the dashboard setup). Code changes need nothing else.
3. Only when a **GitHub Secret/Variable** or **`startup.sh` itself** changed, run the **Deploy to VM** workflow by hand
   (`update metadata only`, or `update + re-run now` to apply it to a running VM; refused 09:00-15:35 IST unless forced).

Merging during market hours is safe: the running VM only pulls on boot or a manual re-run.

### Private repo (read-only deploy key)

The VM can pull a private repo with a read-only **deploy key**:

1. On any computer: `ssh-keygen -t ed25519 -N "" -C nifty-vm-readonly -f nifty_vm_key` (makes `nifty_vm_key` and
   `nifty_vm_key.pub`).
2. Repo **Settings → Deploy keys → Add deploy key**: paste `nifty_vm_key.pub`, leave **Allow write access** unticked.
3. Repo **Settings → Secrets and variables → Actions → New repository secret** `REPO_DEPLOY_KEY`: paste the whole
   `nifty_vm_key` file (from `-----BEGIN` to `-----END ... KEY-----`). Then delete both key files from your computer.
4. After 15:45 IST run **Deploy to VM** → `update metadata only` (or `update + re-run now` if the VM is on).
5. Next boot, `startup.sh` saves the key as `/etc/trade-config/repo_deploy_key` (600, bot user), GitHub's host keys
   as `/etc/trade-config/github_known_hosts`, and switches `~/trading-bot` to `git@github.com:...` with the key as
   `core.sshCommand`, so the workflows' `sudo git fetch origin main` and the Hilega-Milega paper bot (which now reads
   its alert state with `git fetch origin hilega-milega-state`) use it too. The boot log (`sudo journalctl -u
   google-startup-scripts`) shows `git fetch origin` with no "Warning: Git fetch failed".
6. Then make the repo private (Settings → General → Danger Zone → Change visibility).

If the key is missing or wrong, the VM tries plain HTTPS (works only while the repo is public); if that fails too it
keeps running the code already on its disk and the boot log says why. Actions minutes: private repos get 2,000 free
minutes a month.

## Secrets and variables (GitHub → Settings → Secrets and variables → Actions)

Secrets: `GCP_SA_KEY`, `API_KEY`, `CLIENT_CODE`, `PIN`, `TOTP_SECRET`, `DHAN_CLIENT_ID`, `DHAN_PIN`,
`DHAN_TOTP_SECRET`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GSHEET_ID_V2`, `EKD_API_KEY` (optional),
`LEMONN_AO_API_KEY` (optional: separate SmartAPI app key for the Lemonn AngelOne bots), `REPO_DEPLOY_KEY`
(optional: read-only deploy key so the VM can pull a private repo, see "Private repo" above).

Variables: none are needed. Settings are changed on the dashboard's Live desk (bots, strategy mix, ₹40L Plan B) and win over
the older optional variables `EKD_PAPER_MODE`, `EKD_START_DATE`, `EKD_CAPITAL`. Others with working defaults:
`EKD_GSHEET_ID`, `HM_PER_SIGNAL`, `PLAN30L_MODE` (old ₹30L plan).

Non-secret bot settings (lots, filters, charges) are written into `config.env` by `startup.sh`.

## On the VM

```
~/trading-bot/                   this repo (main)
~/trading-bot/service_account.json   Google service account, from metadata (git-ignored)
~/trading-bot/state/             Dhan bots' daily state + token cache (git-ignored)
/etc/trade-config/config.env     all credentials and settings, rewritten on every boot
```
