# ₹40L Plan B: the rulebook

The whole setup in one place: where the ₹40 lakh sits, what each strategy does, how the option margin is covered,
how the ₹1 lakh a month comes out, and the daily, monthly and yearly routine. Agreed 19 Dec 2026. The code that
watches it is `plan40l/plan40l.py` (see `plan40l/README.md`).

**Status: PAPER.** The controller only reports. Nothing changes in the bots until you set the repo variable
`PLAN40L_MODE` = `live` and run Bot settings with `confirm` = `LIVE`.

---

## 1. The money: four pots, ₹40L

| Pot | ₹ | What it does | Where |
|---|---|---|---|
| ETF ki Dukan | **14.5L** | Equity pot 1: ETF/stock dip-buying, 100 parts of ₹14,500 | AngelOne demat, **pledged** |
| Hilega-Milega NIFTY 500 | **14.5L** | Equity pot 2: weekly momentum swing, 15 slots | AngelOne demat, **pledged** |
| Liquid fund | **9L** | The "cash" half of the F&O margin + the withdrawal reserve | AngelOne demat (liquid ETF/fund), **pledged** |
| Cash | **2L** | Option-buying premium (must be real cash) + first source of withdrawals | AngelOne funds |

The option bots get **no money of their own**. Their margin is borrowed against the pots by pledging:

* **SEBI 50% rule:** at least half of the F&O margin must be cash or cash-equivalent. Pledged liquid fund counts as
  cash-equivalent (after a ~10% haircut). *Confirm this with AngelOne before going live.*
* The other half can come from pledged ETF and stock holdings (after their haircuts, about 10-25%).
* **Option buying (premium) is always paid in real cash**, never from pledge.

## 2. The option bots (the strategy mix)

Two lot levels. Plan B **starts at "Start"** and steps up to **"Full"** only when section 6 says so.

| Strategy | Type | Start lots | Full lots | Paper/live when the plan is applied |
|---|---|---|---|---|
| 45-21 DTE NIFTY strangle | selling, monthly, NRML | 2 | **3** | live |
| ORB Retest credit spread | selling, intraday | 2 | **4** | live |
| MACD Heikin-Ashi credit spread | selling, positional, NRML | 2 | **3** | live |
| SAHI BTST | buying, overnight | 1 lot NIFTY + 1 BANKNIFTY | **2 lots NIFTY only** | live |
| CE buy 3-min (version E) | buying, intraday | 2 | **5** | keeps its own paper/live (paper until you switch it) |
| PE buy 3-min (V3) | buying, intraday | 2 | **5** | keeps its own paper/live |
| CE buy 5-min (best) | buying, intraday | 2 | **5** | keeps its own paper/live |
| 62.5 BTST | buying, overnight | 1 | **3** | keeps its own paper/live |
| Adaptive, Lemonn v3, Lemonn v4, Sunshine & Sunset | intraday selling | paper, 3 lots | paper, 3 lots | **not in the plan** (at 1-3 lots they lost to charges in the backtest) |

Backtest of the option side alone (Jan 2020 - Oct 2026, all charges, 0.5% slippage, before income tax):

| | Start ("mix as chosen") | Full ("about ₹1L a month") |
|---|---|---|
| Average a month | ₹56,000 | ₹1,00,300 |
| Last 3 years, a month | ₹49,900 | ₹91,000 |
| Worst drawdown (day by day) | −₹1.37L | about −₹1.6L |
| Worst month | −₹62,600 | −₹77,400 |
| Losing months | 19 of 82 | 20 of 82 |
| Peak margin + premium | ₹8.3L | ₹15.2L (₹3.2L of it premium = cash) |

Option profit is business income: set aside **31.2%** of it for tax (advance tax every quarter). After tax the Full
lots give about ₹69k a month on average, so the ₹1L withdrawal is partly paid by the equity pots and the liquid fund.

### 2a. Rules of each option strategy (short form; full rules in each bot's README)

* **45-21 DTE strangle** (`strangle_45_21/`): at 15:15 on the first day with ≤45 days to the NIFTY monthly expiry, sell
  CE at spot +3% and PE at spot −3%. Stop once a day at 15:15 if the loss is ≥1.5x the credit. Exit at 15:15 on the
  first day with ≤21 days left. No target. Skips event days for entry. Margin ~₹2.2L per lot.
* **ORB Retest** (`orb_retest/`): opening range = 1-min closes 09:15-09:44. After the first close beyond the range,
  wait for a close back inside and a close beyond the same side again within 30 min. Up: sell ATM PE + buy 0.10-delta
  PE; down: the CE version. Stop: a close beyond the other end of the range. Exit 15:15. Skips 2 days before expiry and
  event days. One trade a day. Margin ~₹45-80k per lot. *Edge has faded in 2025-26.*
* **MACD Heikin-Ashi** (`macd_ha/`): 2-hour HA candles of NIFTY, MACD(12,26,9). Confirmed bull = put credit spread (sell
  PE ~₹185, buy PE ~₹85); confirmed bear = call credit spread (sell CE ~₹150, buy ~₹50). Monthly expiry, roll at
  ≤7 days. No stop: stop-and-reverse on the opposite confirmed signal. Margin ~₹70k per lot.
* **SAHI BTST** (`sahi_btst/`): at 09:25 pick the CE and PE whose premium is nearest 0.36% of spot (±20%). Buy when the
  premium reaches 1.3x, 11:00-15:25, never more than 30% above the trigger. Stop 50% (35% if bought >10% above the
  trigger). Next day: sell 15% off the high from 09:15, or at 10:30.
* **62.5 BTST** (`btst625/`): at 09:20 pick the NIFTY CE and PE nearest ₹62.5 (₹50-75). Buy at 1.5x, 09:20-15:25. Stop
  50% (overnight too). Sell next day at 09:25.
* **CE buy 3-min / PE buy 3-min / CE buy 5-min** (`option_buy/`): Supertrend + RSI + pivot + Bollinger breakouts on 3- or
  5-minute NIFTY candles, weekly options near ₹200-250, tight stops (15-30%) with trails/targets, all out by **15:15**.
* **Every intraday trade is out by 3:15 pm** (your rule, 19 Dec 2026).

## 3. The equity pots

### 3a. ETF ki Dukan, ₹14.5L (`etf_dukan/`)

* Universe: 47 ETFs (incl. GOLDBEES, SILVERBEES) + 30 NIFTY 50 stocks (≤4 financials, ≤3 per other sector), refreshed
  1 Apr / 1 Oct by liquidity.
* Each day: rank by RSI(14); look at the **top 8 ETFs + top 2 stocks**.
* **Buy** a new counter for **₹14,500** (fixed, the pot is 100 parts); max **30 positions**; no re-buy of a counter sold
  in the last **7 days**. Buy at about 3:10 pm.
* **Average** (one a day) ₹14,500 more when a holding is down **4% (ETF) / 8% (stock)** from its last buy.
* **Sell** (one a day, at about 3:00 pm) at **+5% (ETF) / +8% (stock)**: sell 80% of the lot, keep **20% as core**. Core is
  sold whole only at **3x**.
* Charges ₹20/order + statutory, no DP.
* Under Plan B the ETF bot's **own ₹15k withdrawal is switched off** (`EKD_WITHDRAWAL=0`): the plan takes the ₹1L for the
  whole account.

### 3b. Hilega-Milega NIFTY 500 best setup, ₹14.5L (`hilega_milega/`)

* Universe: NIFTY 500 stocks with 20-day average turnover > ₹20 crore.
* Weekly chart, RSI(9); **green** = EMA(3) of RSI, **red** = WMA(21) of RSI.
* **Buy** on the Friday close when green crosses above red (last week green ≤ red) and RSI > 50, **only when NIFTY 50's
  weekly close is above its 10-week EMA**. Fill at Monday's open.
* **15 slots**; each buy = net worth / 15, capped by cash. More signals than slots: rank by the average rank of 13-week
  and 52-week return.
* **Sell** when green falls below red on the weekly close, or at **+50%** (on the day the high reaches it). **No stop-loss.**
* Backtest (last 5 yrs, ₹40L, after tax): 18.6%/yr, drawdown −21.8%. The NIFTY filter is the key part.

## 4. The ₹1 lakh a month

* Starts at the end of **month 7** (month 1 = the month of `PLAN40L_START_DATE`). Months 1-6 build the reserve.
* Order of sources, every month-end (the controller works it out and sends it to Telegram at 15:57 on the last
  trading day):
  1. **Cash at AngelOne** (option profits land here), keeping what the option buyers need for premium and what the 50%
     rule needs.
  2. **Liquid fund above the margin need** (unpledge, redeem). Each ₹1 redeemed lowers the cash-like cover by ₹0.90.
  3. Only then **sell equity**: from the larger of the two pots first, then half and half. For the ETF part run
     `python3 etf_dukan/etf_dukan_bot.py withdraw <₹>` so its ledger knows; in Hilega-Milega sell the weakest holding.
* **Keep 3-4 months of withdrawals (₹3-4L) spare** in cash + liquid fund above the margin need, so a bad options month
  never forces a stock sale at a low.
* If equity had to be sold two months running, or the option side is in a drawdown worse than its backtest, cut the
  withdrawal for that month or step the lots back to Start.

Backtest Jan 2022 - Oct 2026 with ₹1L a month from month 7 (₹52L taken out): Plan B ended at **₹60.2L**, lowest **₹39.6L**;
the money came ₹39L from options/cash, ₹4L from the liquid fund and ₹9L from selling equity. Over 12 different start
dates it never ended below ₹40L (worst ending ₹41.5L). Without withdrawals Plan B made **24.0% a year after tax**
(₹40L → ₹113L), month-end drawdown −7.9% (day-to-day about 4-5 points deeper). **All of it depends on the option bots
earning live what they earned in the backtest.**

## 5. Daily routine (all automatic, Mon-Fri)

| Time (IST) | What |
|---|---|
| 08:00 / 08:10 | VM starts; shared AngelOne login |
| **08:32** | **Plan B check** (Telegram): cash + pledged collateral vs margin for the bots live now, Plan B Start and Full; 50% cash rule; premium cash; withdrawal reserve in months; settings still to match the plan. Rings when "live now" or "Start" is short |
| 09:07-09:30 | Option bots start (SAHI, 62.5, option buyers, ORB, MACD, 45-21) |
| 15:00 / 15:10 | ETF ki Dukan sells / buys |
| 15:15 | All intraday option trades out |
| 09:25, 15:30 | Hilega-Milega paper bot (weekly signals acted on Monday) |
| 15:45 | Day summary |
| **15:57** | **Plan B snapshot**: value of each pot to `state/plan40l_values.csv` and the V2 sheet tab **Plan40L**; on the last trading day of the month, the withdrawal plan |
| 16:25 / 16:30 | Logout, VM stops |

If the 08:32 check rings: add cash or pledge more liquid fund before 09:15, or cut lots in Bot settings.

## 6. When to step up from Start to Full

All four must be true:

1. **2-3 months of live trading** of the option bots at Start lots, with fills close to the backtest (Fills tab:
   slippage ≤ 0.3-0.5%) and no month worse than the backtest's worst (−₹62,600).
2. The option buyers (CE3, PE3, CE5, 62.5) have been switched **live** and behaved like paper.
3. **Cash ≥ ₹3.3L** (Full lots need ~₹3.2L of option premium in cash, Start ~₹1.5L).
4. The 08:32 check says **"Full lots: money side ready"**: Full margin covered **and** 3 months of withdrawals spare.
   With ₹9L of liquid fund and ₹2L cash this is **not** true on day 1 (spare ≈ ₹0.9L); it becomes true once
   months 1-6 of option profit (no withdrawals yet) have topped up cash/liquid to about ₹12L cash-like.

Then: Bot settings → `plan` = "₹40L Plan B: Full lots (about ₹1L a month)", `confirm` = LIVE.

Step back to Start (same workflow) if: two losing months in a row beyond −₹80k, a drawdown beyond −₹1.6L, or the
08:32 check rings for Full two days running.

## 7. Monthly and yearly routine

* **Month-end:** do the withdrawal as the Telegram plan says. Check the Plan40L sheet tab: pots vs plan.
* **Quarterly:** pay advance tax on option profit (31.2%) and equity gains. Rebalance only by where the withdrawal is
  taken from (larger pot first); no other rebalancing.
* **April:** no automatic 50% profit taking in Plan B (the ₹1L a month is the payout).
* **1 Apr / 1 Oct:** ETF universe refresh (automatic).

## 8. Going live: checklist (in this order)

1. DDPI active at AngelOne (needed for the bots to sell holdings).
2. Buy the liquid fund (₹9L) and **pledge** it with the ETF/HM holdings; ask AngelOne to confirm it counts as cash for
   the 50% rule.
3. Repo variable **`PLAN40L_SETTINGS`** (Settings → Secrets and variables → Actions → Variables), one line, `;` between items:
   `PLAN40L_START_DATE=2027-01-01;HM_PAPER_CAPITAL=1450000;EKD_WITHDRAWAL=0;PLAN40L_LIQUID_VALUE=900000`
   then **Deploy to VM** after 15:45.
4. ETF bot: repo variables `EKD_CAPITAL=1450000`, `EKD_START_DATE`, start its ledger again (`init --capital 1450000`),
   then `EKD_PAPER_MODE=0` (`etf_dukan/README.md` step 7).
5. Hilega-Milega: live trading for it is a separate step (today it is a paper bot); until then buy its signals by hand.
6. Repo variable `PLAN40L_MODE=live`, then Bot settings `plan` = "₹40L Plan B: Start lots (mix as chosen)", `confirm` = LIVE.
7. Watch the 08:32 check for a week. Switch the option buyers live one at a time.

To stop everything new at once: the **Strategy mix OFF** switch (dashboard Live desk or Bot settings `mix`). Open
positions keep their stops and exits.
