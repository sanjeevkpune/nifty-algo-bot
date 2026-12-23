"""
Offline tests: shares sold by hand in the AngelOne app are recorded (no network, no credentials).
    python3 test_hand_sales.py
"""
import datetime as dt
import os
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="ekd_hand_")
os.environ.update(EKD_HOME=HOME, EKD_PAPER_MODE="0", EKD_GSHEET_ID="", EKD_SHEET_MODE="off", LIVE_LEDGER_OFF="1",
                  EKD_SERVICE_ACCOUNT_FILE="/nonexistent", TELEGRAM_BOT_TOKEN="", EKD_TELEGRAM_BOT_TOKEN="")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import etf_dukan_bot as B  # noqa: E402
import hand_close as hc  # noqa: E402

OK = True


def check(cond, msg):
    global OK
    print(("PASS " if cond else "FAIL ") + msg)
    OK = OK and bool(cond)


class Smart:
    def __init__(self):
        self.held, self.trades = {}, []

    def holding(self):
        return {"status": True, "data": [{"exchange": "NSE", "tradingsymbol": s + "-EQ", "quantity": q}
                                         for s, q in self.held.items()]}

    def position(self):
        return {"status": True, "data": []}

    def tradeBook(self):
        return {"status": True, "data": self.trades}


def sale(sym, qty, px, oid):
    return {"exchange": "NSE", "producttype": "DELIVERY", "transactiontype": "SELL", "tradingsymbol": sym + "-EQ",
            "fillsize": qty, "fillprice": px, "orderid": oid}


day, earlier = dt.date(2026, 12, 23), dt.date(2026, 12, 1)
bot = B.Bot()
bot.today = day
bot.broker.smart = smart = Smart()
asked = []
B.tg = lambda m, loud=None: asked.append(m)
tab = []
hc.sheet_exit = lambda b, s, reader=None, since=None, _f=hc.sheet_exit: _f(b, s, lambda: tab, since)


def fresh():
    bot.state = B.S.new_state(1_000_000, earlier, B.MODE)
    B.S.apply_buy(bot.state, "NIFTYBEES", "ETF", 100, 250.0, 0.0, earlier, "NEW")
    asked.clear()
    tab.clear()


def qty():
    return (bot.state["positions"].get("NIFTYBEES") or {}).get("qty", 0)


fresh()
smart.held, smart.trades = {"NIFTYBEES": 100}, []
bot.sync_hand_sales()
check(qty() == 100 and not asked, "everything still held: nothing changes")

smart.held, smart.trades = {}, [sale("NIFTYBEES", 100, 270.0, "H1")]
bot.sync_hand_sales()
bot.sync_hand_sales()
sells = [j for j in bot.state["journal"] if j["kind"] == "SELL"]
check(qty() == 0 and len(sells) == 1 and sells[0]["price"] == 270.0 and sells[0]["hand"],
      "sold by hand today: booked once, at the trade book price")
check(not B.S.todays(bot.state, day, ("SELL",)), "a hand sale does not use up the bot's one sell of the day")

fresh()
smart.held, smart.trades = {"NIFTYBEES": 60}, [sale("NIFTYBEES", 40, 270.0, "H2")]
bot.sync_hand_sales()
check(qty() == 60, "part sale: only the sold quantity is booked")

fresh()
smart.held, smart.trades = {}, []
bot.sync_hand_sales()
bot.sync_hand_sales()
check(qty() == 100 and len([m for m in asked if "Hand exits" in m]) == 1,
      "fewer shares with no sale seen: nothing booked, asked once")
tab[:] = [["2026-11-20", "ETF ki Dukan", "NIFTYBEES", "100", "240", ""]]
bot.sync_hand_sales()
check(qty() == 100, "a tab row older than the lot is ignored")
tab[:] = [["2026-12-22", "ETF ki Dukan", "NIFTYBEES", "100", "265", ""]]
bot.sync_hand_sales()
check(qty() == 0 and bot.state["journal"][-1]["price"] == 265.0, "price typed in 'Hand exits' is booked")

fresh()
B.S.apply_sell(bot.state, "NIFTYBEES", 80, 270.0, 0.0, earlier, 80, 20, "t", "O1")   # leaves a Core lot of 20
smart.held, smart.trades = {}, [sale("NIFTYBEES", 20, 280.0, "H3")]
bot.sync_hand_sales()
check(not bot.state["core"], "a Core lot sold by hand is removed")

fresh()
smart.held, smart.trades = {}, [sale("NIFTYBEES", 100, 270.0, "H4")]
B.PAPER_MODE = True
bot.sync_hand_sales()
check(qty() == 100, "paper mode: AngelOne is never compared")

print("ALL PASSED" if OK else "SOME FAILED")
sys.exit(0 if OK else 1)
