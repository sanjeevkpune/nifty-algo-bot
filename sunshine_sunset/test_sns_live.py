"""Offline tests of the LIVE order path of sns_paper.py against a simulated AngelOne SmartAPI
(order book, positions, cancels, rejections). Nothing is sent anywhere.

    python3 sunshine_sunset/test_sns_live.py
"""
import datetime as dt
import os
import sys
import tempfile

TMP = tempfile.mkdtemp()
OTH = tempfile.mkdtemp()
os.environ.update(PM_GATE="0", SNS_STATE_DIR=TMP, SNS_OTHERS_DIR=OTH, GSHEET_ID_V2="", LIVE_LEDGER_OFF="1", LIVE_LEDGER_SHEET_ID="",
                  TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="", SNS_GSHEET_ID="", SNS_LOTS="5", SNS_POLL_SECS="3",
                  SNS_PAPER_MODE="0")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sns_paper as P  # noqa: E402


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed = True


class Clock:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += dt.timedelta(seconds=max(s, 0.5))


def contracts(index, expiry, spot, step, lot):
    rows = []
    for k in range(-60, 61):
        strike = round(spot / step) * step + k * step
        for opt in ("CE", "PE"):
            rows.append({"symbol": f"{index}{expiry:%d%b%y}{int(strike)}{opt}".upper(), "token": f"{opt}{int(strike)}",
                         "strike": float(strike), "opt": opt, "expiry": expiry.isoformat(), "lot": lot})
    return rows


SENT = []
P.tg = lambda text, loud=None: SENT.append(text)
check.failed = False
assert P.PAPER is False and P.MODE == "LIVE"


class FakeSmart:
    """Simulated SmartAPI. Option price as in the paper tests; a LIMIT order fills at once when it is
    marketable, except where a scenario says otherwise."""

    def __init__(self, clock, spot, move=lambda t: 0.0, reject=(), stuck_first=(), partial_first=(), funds=5e6):
        self.clock, self.spot0, self.move = clock, spot, move
        self.orders, self.pos, self.n = {}, {}, 0
        self.reject, self.stuck_first, self.partial_first = set(reject), set(stuck_first), set(partial_first)
        self.seen, self.funds, self.cancels = set(), funds, 0

    def price(self, token):
        s = self.spot0 + self.move(self.clock.now())
        if token in ("99926000", "99919000"):
            return s
        opt, k = token[:2], float(token[2:])
        intrinsic = max(0.0, s - k) if opt == "CE" else max(0.0, k - s)
        return round(intrinsic + 120.0 * 0.985 ** abs(s - k) * (1 if abs(s - k) < 2000 else 0) + 0.05, 2)

    def getMarketData(self, mode, req):
        out = []
        for toks in req.values():
            for t in toks:
                p = self.price(str(t))
                row = {"symbolToken": str(t), "ltp": p}
                if mode == "FULL":
                    row["depth"] = {"buy": [{"price": round(p - 0.05, 2)}], "sell": [{"price": round(p + 0.05, 2)}]}
                    row.update(upperCircuit=p * 3 + 20, lowerCircuit=0.05)
                out.append(row)
        return {"status": True, "data": {"fetched": out}}

    def placeOrder(self, p):
        self.n += 1
        oid = f"O{self.n}"
        sym, qty, side, px = p["tradingsymbol"], int(p["quantity"]), p["transactiontype"], float(p["price"])
        o = {"orderid": oid, "tradingsymbol": sym, "symboltoken": p["symboltoken"], "transactiontype": side,
             "quantity": qty, "price": px, "status": "open", "filledshares": "0", "averageprice": 0, "text": ""}
        self.orders[oid] = o
        mkt = self.price(p["symboltoken"])
        if sym in self.reject:
            o.update(status="rejected", text="RMS: test rejection")
        elif sym in self.stuck_first and sym not in self.seen:
            self.seen.add(sym)                                    # first order rests unfilled
        elif sym in self.partial_first and sym not in self.seen:
            self.seen.add(sym)
            self._fill(o, qty // 2, mkt)                          # half fills, rest rests
        elif (side == "BUY" and px >= mkt) or (side == "SELL" and px <= mkt):
            self._fill(o, qty, mkt)
            o["status"] = "complete"
        return oid

    def _fill(self, o, q, px):
        o["filledshares"] = str(q)
        o["averageprice"] = px
        self.pos[o["tradingsymbol"]] = self.pos.get(o["tradingsymbol"], 0) + (q if o["transactiontype"] == "BUY" else -q)

    def orderBook(self):
        return {"status": True, "data": list(self.orders.values())}

    def cancelOrder(self, oid, variety):
        self.cancels += 1
        o = self.orders[oid]
        if o["status"] == "open":
            o["status"] = "cancelled"

    def position(self):
        return {"status": True, "data": [{"tradingsymbol": s, "exchange": "NFO" if s.startswith("NIFTY") else "BFO",
                                          "producttype": "INTRADAY", "netqty": str(n)} for s, n in self.pos.items()]}

    def rmsLimit(self):
        return {"status": True, "data": {"net": str(self.funds)}}

    def getMarginApi(self, params):
        return {"status": True, "data": {"totalMarginRequired": 150000.0 if len(params["positions"]) == 4 else 600000.0}}


def live_day(day, index, spot, step, lot, **kw):
    clock = Clock(P.at(day, kw.pop("start", "09:05")))
    P.now_ist, P.sleep = clock.now, clock.sleep
    br = P.Broker()
    br.smart = FakeSmart(clock, spot, **kw)
    SENT.clear()
    P.run(today=day, broker=br, sheet=None, contracts_loader=lambda i, d: contracts(i, day, spot, step, lot))
    return P.Day(day, br, None).load(), br.smart


print("\n--- LIVE order path ---")
tue = dt.date(2026, 12, 1)
st, sm = live_day(tue, "NIFTY", 26000, 50, 65)
am = st["sessions"]["AM"]
check(st["mode"] == "LIVE" and am["status"] == "CLOSED" and st["sessions"]["PM"]["status"] == "CLOSED", "live day traded")
first4 = [o for o in sm.orders.values()][:4]
check([o["transactiontype"] for o in first4] == ["BUY", "BUY", "SELL", "SELL"], "orders: 2 hedge BUYs, then 2 SELLs")
check(all(o["status"] == "complete" and int(o["filledshares"]) == 325 for o in first4), "each order complete for 325")
check(all(v == 0 for v in sm.pos.values()), "flat at AngelOne at the end of the day")
exits = [o for o in sm.orders.values()][4:8]
check([o["transactiontype"] for o in exits] == ["BUY", "BUY", "SELL", "SELL"], "exit: shorts bought back first, then hedges sold")
check(not any("NOT FLAT" in m or "MANUALLY" in m for m in SENT), "no manual-action alerts")

# hedge rejected -> no sell order at all, the filled hedge is sold back
tue2 = dt.date(2026, 12, 8)
st, sm = live_day(tue2, "NIFTY", 26000, 50, 65, reject={"NIFTY08DEC2625750PE"})
am = st["sessions"]["AM"]
sells_before_any_buyback = [o for o in sm.orders.values() if o["transactiontype"] == "SELL"
                            and o["tradingsymbol"].endswith("26000CE")]
check(am["status"] == "SKIPPED" and "straddle NOT sold" in am["note"], "PE hedge rejected -> session skipped")
check(not [o for o in sm.orders.values() if o["tradingsymbol"].endswith(("26000CE", "26000PE"))
           and o["tradingsymbol"].startswith("NIFTY08DEC") and o["status"] != "rejected"
           and o["orderid"] in [x["orderid"] for x in list(sm.orders.values())[:6]]],
      "no ATM short sold in the morning")
check(all(v == 0 for v in sm.pos.values()), "the CE hedge that filled was sold back: flat")

# first hedge order rests unfilled -> cancelled (confirmed) and re-priced, then fills; sells only after
tue3 = dt.date(2026, 12, 15)
st, sm = live_day(tue3, "NIFTY", 26000, 50, 65, stuck_first={"NIFTY15DEC2626250CE"})
am = st["sessions"]["AM"]
seq = [(o["tradingsymbol"][-7:], o["transactiontype"], o["status"]) for o in sm.orders.values()][:5]
check(seq[0][2] == "cancelled" and seq[1][2] == "complete" and seq[1][1] == "BUY", f"unfilled hedge cancelled and re-sent {seq[:2]}")
check(am["status"] == "CLOSED" and am["legs"]["HCE"]["qty"] == 325, "then the session traded normally")

# partial fill on a short leg -> rest re-sent until 325
tue4 = dt.date(2026, 12, 22)
st, sm = live_day(tue4, "NIFTY", 26000, 50, 65, partial_first={"NIFTY22DEC2626000PE"})
pe_sells = [o for o in sm.orders.values() if o["tradingsymbol"] == "NIFTY22DEC2626000PE" and o["transactiontype"] == "SELL"]
check(sum(int(o["filledshares"]) for o in pe_sells[:2]) == 325, "partial fill topped up to 325")
check(st["sessions"]["AM"]["legs"]["SPE"]["qty"] == 325 and all(v == 0 for v in sm.pos.values()), "and flat at the end")

# not enough funds -> nothing sent
tue5 = dt.date(2026, 12, 29)
st, sm = live_day(tue5, "NIFTY", 26000, 50, 65, funds=100000)
check(not sm.orders and st["sessions"]["AM"]["status"] == "SKIPPED" and "margin" in st["sessions"]["AM"]["note"],
      "funds below margin: no orders, session skipped")

# stop loss in live: CE bought back at once, PE and hedges stay
mon = dt.date(2026, 11, 30)
jump = lambda t: 250.0 if P.at(mon, "09:40") <= t < P.at(mon, "11:00") else 0.0
clock = Clock(P.at(mon, "09:05"))
P.now_ist, P.sleep = clock.now, clock.sleep
br = P.Broker()
br.smart = FakeSmart(clock, 26000, move=jump)
P.run(today=mon, broker=br, sheet=None, contracts_loader=lambda i, d: contracts(i, tue, 26000, 50, 65))
am = P.Day(mon, br, None).load()["sessions"]["AM"]
check(am["legs"]["SCE"]["reason"] == "SL 50%" and am["legs"]["SCE"]["exit_at"] < "09:41", "live SL bought back the CE at 09:40")
check(am["legs"]["SPE"]["reason"] == "TIME EXIT" and all(v == 0 for v in br.smart.pos.values()), "rest closed at 10:16, flat")
hce = am["legs"]["HCE"]
hce_sells = [o for o in br.smart.orders.values() if o["tradingsymbol"] == hce["symbol"] and o["transactiontype"] == "SELL"]
check(hce["reason"] == "CE short stopped" and hce["exit_at"] < "09:41", "live: CE hedge sold right after the CE stop (8 Dec 2026)")
check(int(hce_sells[0]["filledshares"]) == 325, "CE hedge sale (the AM one) is exactly the bot's own 325")
check(am["legs"]["HPE"]["reason"] == "TIME EXIT", "PE hedge stays with the PE short until 10:16")

# another bot (live Lemonn v4 on AngelOne) is short the same ATM CE: S&S closes only its own 325
import json as _json  # noqa: E402
wed = dt.date(2026, 12, 9)
os.makedirs(os.path.join(OTH, "state"), exist_ok=True)
other_tok = "CE85000"
with open(os.path.join(OTH, "state", f"lemonn_ao_v4_{wed:%Y%m%d}.json"), "w") as f:
    _json.dump({"paper": False, "exch": "BFO", "legs": [{"token": other_tok, "side": "SELL", "qty": 100, "active": True}]}, f)
clock = Clock(P.at(wed, "09:05"))
P.now_ist, P.sleep = clock.now, clock.sleep
br = P.Broker()
br.smart = FakeSmart(clock, 85000)
br.smart.pos["SENSEX09DEC2685000CE"] = -100              # the other bot's short, already at AngelOne
SENT.clear()
P.run(today=wed, broker=br, sheet=None, contracts_loader=lambda i, d: contracts(i, wed, 85000, 100, 20))
st = P.Day(wed, br, None).load()
check(st["sessions"]["AM"]["legs"]["SCE"]["symbol"] == "SENSEX09DEC2685000CE", "S&S also short the shared ATM CE")
check(br.smart.pos["SENSEX09DEC2685000CE"] == -100, "after S&S exits, the other bot's -100 is untouched")
check(not any("NOT FLAT" in m for m in SENT), "no false 'not flat' alarm with another bot in the same strike")

# the live Adaptive Strangle holds the ATM strike -> S&S does not trade it (NFO)
tue6 = dt.date(2027, 1, 5)
with open(os.path.join(OTH, f"run_lock_{tue6}_live.json"), "w") as f:
    _json.dump({"paper": False, "legs": [{"token": "PE26000", "side": "SELL", "qty": 260, "active": True}]}, f)
st, sm = live_day(tue6, "NIFTY", 26000, 50, 65)
am = st["sessions"]["AM"]
check(am["status"] == "SKIPPED" and "Adaptive Strangle" in am["note"], "ATM held by the live Strangle -> session skipped")
check(all(v == 0 for v in sm.pos.values()), "hedges sold back, flat")

# 8 Dec 2026 review: another bot (v3/v4) was just stopped out on the shared strike but has not saved its state yet.
# AngelOne net minus its (stale) state reads "S&S is flat". S&S must NOT mark its short closed on that read.
class StubBroker(P.Broker):
    def __init__(self):
        super().__init__()
        self.sent = []

    def trade(self, exch, symbol, token, side, qty, attempts=5):
        self.sent.append((side, qty))
        return 100.0, qty, ""


sb = StubBroker()
reads = iter([0, 0])                                     # stale: still flat after the re-check
ok, avg, prob = sb.flatten("NFO", "NIFTYX", "T1", 195, "SELL", own_open=lambda: next(reads), others_hold=lambda: True)
check(not ok and not sb.sent and "another bot" in prob, "flat read on a shared strike: not marked closed, no order")
sb = StubBroker()
reads = iter([0, 195, 0])                                # other bot saved its state during the pause -> close 195
ok, avg, prob = sb.flatten("NFO", "NIFTYX", "T1", 195, "SELL", own_open=lambda: next(reads), others_hold=lambda: True)
check(ok and sb.sent == [("BUY", 195)], "after the re-check the own short is bought back")
sb = StubBroker()
ok, avg, prob = sb.flatten("NFO", "NIFTYX", "T1", 195, "SELL", own_open=lambda: 0, others_hold=lambda: False)
check(ok and not sb.sent, "nobody else on the strike: a flat read is trusted as before")

print("\nALL PASSED" if not check.failed else "\nSOME TESTS FAILED")
sys.exit(1 if check.failed else 0)
