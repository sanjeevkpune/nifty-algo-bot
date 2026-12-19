# Strategy mix switch

One ON/OFF switch, with lots you choose, for the combination the user picked on 18 Dec 2026 from the 12-strategy
backtest (`Your_Mix_12_Strategies_Combined_2020-2026.xlsx`). Where: dashboard **Live desk → Strategy mix**, or
GitHub Actions → Bot settings → `mix` + `mix_plan`.

## The strategies and the two ready-made lot plans

| Strategy | When the mix is ON | Mix as chosen (18 Dec) | About ₹1 lakh a month (19 Dec) |
|---|---|---|---|
| 45-21 DTE NIFTY Strangle | live | 2 | **3** |
| ORB Retest credit spread | live | 2 | **4** |
| MACD HA credit spread | live | 2 | **3** |
| SAHI BTST | live | 1 lot, NIFTY + BANKNIFTY | **2 lots, NIFTY only** |
| CE buy 3-min (version E) | keeps its own paper/live | 2 | **5** |
| PE buy 3-min (V3) | keeps its own paper/live | 2 | **5** |
| CE buy 5-min (best) | keeps its own paper/live | 2 | **5** |
| 62.5 BTST | keeps its own paper/live | 1 | **3** |
| Adaptive, Lemonn v3, Lemonn v4, Sunshine & Sunset | not in the mix: paper, 3 lots | | |

Backtests Jan 2020 - Oct 2026, net of ₹20/order + current charges and 0.5% slippage (the four sellers, in paper, not
counted):

| | Mix as chosen | About ₹1 lakh a month |
|---|---|---|
| Average a month | ₹56,000 | **₹1,00,300** |
| Last 3 years (Nov 2023 - Oct 2026), a month | ₹49,900 | ₹91,000 |
| Worst drawdown, day by day | −₹1,37,000 | about −₹1,60,000 (estimated, ~2x the month-end one) |
| Worst drawdown, month-end | −₹69,600 | −₹82,400 |
| Worst month | −₹62,600 | −₹77,400 |
| Losing months | 19 of 82 | 20 of 82 |
| Peak margin + premium on one day | ₹8.3L | about ₹15.2L (about ₹1.6L of it option premium: cash) |

How the ₹1L plan was found (19 Dec 2026, user asked "right mix of lots to earn on average 1 lakh a month without a
too steep drawdown"): every combination of lots (option buyers 0-5, the BTSTs 0-3, the sellers 0-4) on the monthly
backtest, keeping those averaging ₹1L a month or more and taking the smallest drawdown. SAHI BANKNIFTY drops out: it
moves with SAHI NIFTY and 62.5 BTST and has been weaker since 2024; the three intraday buyers get more weight because
they barely move with anything else. Doubling every lot of the base mix gives ₹1.12L a month but a −₹1.4L month-end
(about −₹2.7L daily) drawdown. Caveats: the three intraday buyers have no live record yet; the lots were picked on
the same data they are tested on, so expect less live. Suggested: run the base lots (paper for the new buyers) for a
month or two, then step up once fills match the backtest.

## How the switch works

* **ON with lots** (`MIX12_ON=1`, `mix_plan` e.g. `s45=3,orb=4,mha=3,sb=2,ce3=5,pe3=5,ce5=5,b62=3,sbix=1`; empty =
  the base plan): the four sellers paper at 3 lots; each mix strategy with lots > 0 gets those lots, and 45-21, ORB,
  MACD and SAHI go live (LIVE must be typed); the option buyers keep their own paper/live. `sbix` = SAHI indices
  (1 NIFTY, 2 BANKNIFTY, 3 both). Lots and paper/live apply when each bot next starts.
* **A strategy at 0 lots** (unticked on the dashboard) is **left out**: its bit in `MIX12_PAUSED` (45-21 1, ORB 2,
  MACD 4, SAHI 8, CE 3-min 16, PE 3-min 32, CE 5-min 64, 62.5 BTST 128) stops its new trades; its other settings
  are not touched.
* **OFF** (`MIX12_ON=0`): none of the mix bots opens a new trade; open positions keep their stops and exits.
* `MIX12_ON`, `MIX12_PAUSED` (and the SAHI index choice) are written into the running VM's
  `/etc/trade-config/config.env` at once, any time of day; every mix bot reads them (`mix12.paused(bot)`) just
  before a new entry.
* The dashboard editor shows the backtest of a ready-made plan, and for your own lots a rough estimate (average a
  month and peak margin, scaled per lot; the drawdown of a custom mix is not worked out).

`python3 mix12/mix12.py status` prints the switch, what is left out and the plans. Tests: `python3 mix12/test_mix12.py`.
