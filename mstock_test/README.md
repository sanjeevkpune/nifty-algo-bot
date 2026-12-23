# m.Stock test bot (paper only)

Goal: check that m.Stock (Mirae Asset, zero/low brokerage) can carry our AngelOne option bots, before moving
any real strategy there. Nothing here can place an order.

## What is here

| File | What it does |
|---|---|
| `../mstock_broker.py` | m.Stock **Type B** API helper with the same methods as `angelone_broker.AngelBroker` (login, ltp, full, candles, funds, margin, order_book, place, trade, positions...). `place()` refuses unless `MS_ORDERS_ENABLED=1`, which nothing sets. |
| `mstock_check.py` | Read-only check: login, funds, scrip master, NIFTY/SENSEX/VIX and ATM option prices, 1-min candles, margin for a 1-lot NIFTY straddle, order book, positions. `--telegram` sends the result. |
| `mstock_paper_straddle.py` | Paper NIFTY ATM short straddle, 1 lot: sell 09:45, 30% SL per leg (other leg to cost after one stop), exit 15:15. Records API failures and speed. Has no order code at all. |
| `test_mstock.py` | Offline tests (fake m.Stock answers). |

## Setup (one time, by you)

1. At **trade.mstock.com** > menu > Products > **Trading APIs**: create an API key of **Type B**, and click
   **Enable TOTP** (scan the QR in an authenticator app and keep the secret text, like the AngelOne one).
   Without TOTP m.Stock sends an SMS OTP at every login and a bot cannot log in.
2. If the Trading APIs page asks for a static IP, enter the VM's static IP (SEBI requires API orders to come
   from a registered IP; reading prices may not need it).
3. GitHub > repo Settings > Secrets and variables > Actions > New repository secret, four times:
   `MSTOCK_API_KEY`, `MSTOCK_CLIENT_CODE`, `MSTOCK_PASSWORD` (m.Stock login password), `MSTOCK_TOTP_SECRET`.
   A comma in the password breaks the metadata copy (same as the other secrets).
4. Actions > **Deploy to VM (manual)** > Run (update metadata only). From the next VM boot:
   09:20 the check runs and posts to Telegram, 09:30 the paper test straddle starts.

Results: Telegram, `mstock_test/logs/`, and the V2 sheet tab `MStock_Test_Daily` (one row per day,
with quote calls / failures / speed).

## Not done yet (needs your go-ahead)

* Any live order on m.Stock. The order path in `mstock_broker.py` is written but untested against the real
  API and switched off.
* Moving a real strategy. Plan: once the test bot has run cleanly for a week or two, point a paper copy of one
  bot at `MStockBroker`, compare it with the AngelOne paper run, then decide.
