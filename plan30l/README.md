# ₹30L plan controller

One switch for the final ₹30L plan (16 Dec 2026): ETF ki Dukan ₹21.5L (₹20,000 buys), liquid fund ₹7.5L pledged,
₹1L cash; SAHI BTST 1 lot on NIFTY / BANKNIFTY / SENSEX, 45-21 strangle 2 lots, MACD HA v2 4 lots, Lemonn v4 3 lots;
Lemonn v3, Sunshine & Sunset, Adaptive Strangle and ORB Retest in paper; salary 0.75% a month of the 12-month
average account value. Full lots (after 2-3 months of proof): SAHI 2 per index, 45-21 3, MACD 5, v4 4.

## It starts in PAPER

The controller in paper mode **changes no bot**: bots that are live stay live with their lots. It only

* reports what the plan would change (GitHub > Actions > **Bot settings (paper/live, lots)** > `plan` =
  "₹30L plan: Start lots" or "Full lots", everything else on keep / empty). The result comes to Telegram.
* checks every morning at 08:30 that cash + pledged collateral cover the option margin (Telegram alert when short);
* records the account value at 15:55 and, on the last trading day of the month, sends the salary amount.

## Going live with the plan (later, only when you decide)

1. GitHub > Settings > Secrets and variables > Actions > Variables: add `PLAN30L_MODE` = `live`.
2. Run **Bot settings** with `plan` = "₹30L plan: Start lots" and `confirm` = `LIVE`.
3. The ETF bot's paper/live is never changed by the plan (go-live needs DDPI and EKD_START_DATE first:
   `etf_dukan/README.md` step 7). The liquid fund purchase, the pledge and the salary withdrawal stay manual.

To switch the controller back to report-only, delete the variable or set it to `paper`.

## Margin cover check (08:30, read-only)

From AngelOne funds (cash and pledged collateral), for the bots live now, the plan's Start lots and (for info) Full:

| rule | test |
|---|---|
| total | cash + collateral ≥ selling margin + SAHI premium |
| 50% cash | cash + pledged liquid fund (after haircut) ≥ 50% of selling margin + SAHI premium |
| premium | cash ≥ SAHI premium (option buying is paid in cash) |

Per-lot margins are estimates (`PLAN_MARGIN_S45_LOTS` 2,00,000, `PLAN_MARGIN_MHA_LOTS` 70,000,
`PLAN_MARGIN_AO_V4_NUM_LOTS` 1,60,000, v3 / SnS / Adaptive 1,50,000, ORB 45,000; SAHI premium
`PLAN_SAHI_PREMIUM_PER_LOT` 10,000 per index). A pledged liquid fund counts as cash for the 50% rule
(`PLAN_LIQUID_IS_CASH=1`, `PLAN_LIQUID_VALUE` 7,50,000, `PLAN_LIQUID_HAIRCUT` 0.10): confirm this with AngelOne and set
`PLAN_LIQUID_IS_CASH=0` in config.env if they do not treat it as cash.

## Salary (15:55, month end)

Account value = AngelOne holdings at market value + cash + open-position MTM + `PLAN_OTHER_VALUE` (anything held
outside AngelOne). One value a day goes to `state/plan30l_values.csv`. Salary = 0.75% × average of the month-end values
of the last 12 months (fewer while the record is young; ₹30L when there is none).

    python3 plan30l/plan30l.py report [--preset full]    what the switch would change (print only)
    python3 plan30l/plan30l.py check --print             margin cover now, print only
    python3 plan30l/plan30l.py snapshot --print          account value + salary, print only, nothing saved
    python3 plan30l/test_plan30l.py                      offline tests
