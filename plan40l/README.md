# ₹40L Plan B controller

One controller for the ₹40L "Plan B" (19 Dec 2026): ETF ki Dukan ₹14.5L (₹14,500 buys) + Hilega-Milega NIFTY 500
₹14.5L + liquid fund ₹9L (pledged) + ₹2L cash; the strategy mix trades on pledged margin; ₹1 lakh a month comes out
from month 7. **The rules of the whole setup are in [RULEBOOK.md](RULEBOOK.md).**

It replaces the ₹30L plan's crons (`plan30l/` stays in the repo; its choices are still in Bot settings).

## It starts in PAPER

In paper mode the controller **changes no bot**. It

* reports what the plan would change: GitHub → Actions → **Bot settings (paper/live, lots)** → `plan` =
  "₹40L Plan B: Start lots (mix as chosen)" or "₹40L Plan B: Full lots (about ₹1L a month)", everything else on
  keep / empty. The result comes to Telegram;
* checks every morning at **08:32** that cash + pledged collateral cover the option margin (now / Start / Full), the
  50% cash rule with the pledged liquid fund, premium in cash, and how many months of withdrawals are spare;
* records each pot's value at **15:57** (`state/plan40l_values.csv`, V2 sheet tab **Plan40L**) and, on the last trading
  day of a month from month 7, sends the ₹1L withdrawal plan: cash → liquid fund above the margin need → sell the
  larger equity pot (`state/plan40l_withdrawals.csv`). The money is moved by hand;
* writes `state/plan40l_status.json` for the dashboard's **Live desk → ₹40L Plan B** panel.

## What applying the plan sets

`target_settings()` = **Strategy mix ON** with the preset's lots (`mix12.PLANS["base"]` for Start, `["1l"]` for Full:
45-21, ORB, MACD and SAHI live; the four option buyers keep their own paper/live; Adaptive, Lemonn v3/v4 and Sunshine &
Sunset paper at 3 lots) + ETF ₹14,500 per buy (new and averaging). The ETF bot's paper/live is never changed.

## Settings

**All on the dashboard: Live desk → ₹40L Plan B** (22 Dec 2026; no repo variables). The panel has the controller switch
(report only / LIVE), Preview or Apply for the Start and Full lots, and a settings form. Each asks for the settings PIN, and
for LIVE where real orders become possible. The page starts the **Bot settings** workflow, which checks the values
(`PLAN_KEYS` in `.github/scripts/bot_settings.py`) and saves them in the VM metadata `bot-settings`. On every boot
`setup_vm_extras.sh` writes them into `/etc/trade-config/config.env`; `EKD_CAPITAL` and `EKD_START_DATE` go to
`setup_etf_dukan.sh`, which uses them only when it creates new ETF records. An emptied box goes back to the default.

The rows marked * are not on the form; they are code defaults.

| Key | Default | |
|---|---|---|
| `PLAN40L_START_DATE` | (empty) | first day of the plan, YYYY-MM-DD; empty = no withdrawal is ever worked out |
| `PLAN40L_WITHDRAW` | 100000 | ₹ a month |
| `PLAN40L_WITHDRAW_FROM_MONTH` | 7 | |
| `PLAN40L_RESERVE_MONTHS` | 3 | months of withdrawals to keep spare above the margin need |
| `PLAN40L_LIQUID_VALUE` | 900000 | used when no liquid fund is found in the AngelOne holdings |
| `PLAN40L_LIQUID_SYMBOLS` * | LIQUIDBEES,LIQUIDCASE,LIQUIDIETF,LIQUID1,LIQUIDADD,LIQUIDSBI,LIQUIDSHRI | holdings counted as the liquid fund |
| `PLAN40L_LIQUID_HAIRCUT` * | 0.10 | |
| `PLAN40L_LIQUID_IS_CASH` * | 1 | pledged liquid fund counts as cash for the 50% rule (confirm with AngelOne) |
| `PLAN40L_CASH_KEEP` | 0 | cash never used for a withdrawal |
| `PLAN40L_OTHER_VALUE` * | 0 | ₹ held outside AngelOne that belongs to the plan |
| `PLAN40L_MARGIN_<id>` * | backtest peaks | per-lot margin / premium: s45 2,19,954, orb 81,508, mha 70,000, v4 1.6L, v3/sns/adaptive 1.5L, ce3 17,872, pe3 14,619, ce5 17,810, b62 13,387, sb_nifty 16,262, sb_banknifty 15,914, sb_sensex 12,000 |
| `HM_PAPER_CAPITAL`, `HM_PAPER_SLOTS` | 4000000, 15 | Hilega-Milega pot (Plan B: 1450000); can change until the paper account's first trade |
| `EKD_WITHDRAWAL` | 15000 | ETF bot's own withdrawal (Plan B: 0) |
| `EKD_CAPITAL`, `EKD_START_DATE` | 4000000, that day | used only when new ETF records are created (Plan B: 1450000) |

Pot values: ETF = the ETF bot's ledger (cash + holdings at last price, paper or live as the bot runs), HM = the
Hilega-Milega paper ledger, liquid = holdings in `PLAN40L_LIQUID_SYMBOLS` (else `PLAN40L_LIQUID_VALUE`), cash and open
MTM = AngelOne funds.

## Going live with the controller (later, only when you decide)

1. Do the checklist in RULEBOOK.md section 8.
2. Dashboard → Live desk → ₹40L Plan B → **Switch to LIVE** (PIN + LIVE).
3. After the Telegram confirmation, **Apply Start lots** (PIN + LIVE).

**Switch to report only** stops further changes; it does not undo bots already changed.

## Commands

    python3 plan40l/plan40l.py plan                     the plan, pots and lots (no login)
    python3 plan40l/plan40l.py report [--preset full]   what the switch would change (print only)
    python3 plan40l/plan40l.py check --print            margin cover + reserve now, print only
    python3 plan40l/plan40l.py snapshot --print         pot values (+ withdrawal plan at month end), nothing saved
    python3 plan40l/test_plan40l.py                     offline tests
