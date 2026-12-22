#!/usr/bin/env python3
"""
daily_summary.py  --  one Telegram message at 3:45 pm IST with the day of every bot on the VM.

It only READS the files the bots already write (no broker login, no Google Sheet calls), so it can
never disturb a bot:
  Adaptive strangle (AngelOne)  trade_log_local.csv (today's last row) + run_lock_<date>_<mode>.json
  Lemonn v3 dual-session (Dhan) state/lemonn_dual_<yyyymmdd>.json
  Lemonn v4 sideways (Dhan)     state/lemonn_v4_<yyyymmdd>.json
  Lemonn v3 / v4 on AngelOne    state/lemonn_ao_v3_<yyyymmdd>.json, state/lemonn_ao_v4_<yyyymmdd>.json
  ETF ki Dukan (AngelOne)       etf_dukan/logs/<mode>_bot_log.csv + etf_dukan/locks/run_<date>_<mode>.json
  Hilega-Milega paper (AngelOne prices) hilega_milega/state/paper_state.json
  Sunshine & Sunset paper (AngelOne)    sunshine_sunset/state/sns_<yyyymmdd>.json
  MACD Heikin-Ashi credit spread         macd_ha/state/macd_ha_state.json (positional: open spread + realised)
  SAHI BTST option buying                sahi_btst/state/sahi_btst_state.json (bought today, sold today, held overnight)
  45-21 DTE NIFTY strangle               strangle_45_21/state/s45_state.json (positional: open strangle + realised)
  ORB Retest credit spread               orb_retest/state/orb_state.json (intraday: today's signal and spread)
plus the VM's disk use.

Totals are REALISED P&L only, live and paper kept apart (never mixed with unrealised gains).
Lemonn v3/v4 (after estimated charges), the adaptive strangle and the ETF bot report P&L after charges.

Usage:  python3 daily_summary.py              send today's summary
        python3 daily_summary.py --print      print only, no Telegram
        python3 daily_summary.py --date 2026-11-27 --print
"""
import argparse
import csv
import datetime as dt
import json
import os
import shutil
import sys
from zoneinfo import ZoneInfo

import live_ledger

HERE = os.path.dirname(os.path.abspath(__file__))
IST = ZoneInfo("Asia/Kolkata")


def load_env(path):
    if os.path.exists(path):
        try:
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip())
        except OSError:
            pass


load_env("/etc/trade-config/config.env")
load_env("/etc/trade-config/etf_dukan.env")


def env_on(name, default="0"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "y")


def inr(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "n/a"
    return f"₹{x:+,.0f}"


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def read_csv_rows(path, date_str):
    try:
        with open(path, newline="") as f:
            return [r for r in csv.DictReader(f) if (r.get("Date") or "").strip() == date_str]
    except Exception:
        return []


def c_net(c):
    """Net P&L of a closed option_buy trade (same charges as the bot)."""
    try:
        sys.path.insert(0, os.path.join(HERE, "option_buy"))
        import option_buy_bot as ob
        return ob.money(c)[2]
    except Exception:
        return (float(c.get("exit") or 0) - float(c.get("entry") or 0)) * int(c.get("qty") or 0)


class Summary:
    def __init__(self, day: dt.date):
        self.day = day
        self.lines = []
        self.issues = []
        self.totals = {"LIVE": 0.0, "PAPER": 0.0}
        self.ran = 0

    def add(self, text, pnl=None, mode=None):
        self.lines.append(text)
        if pnl is not None and mode in self.totals:
            self.totals[mode] += pnl

    # ---------------- AngelOne adaptive strangle ----------------
    def adaptive(self):
        head = "🟠 Adaptive Strangle"
        rows = read_csv_rows(os.path.join(HERE, os.environ.get("LOCAL_LOG_FILE", "trade_log_local.csv")), str(self.day))
        mode = "PAPER" if env_on("PAPER_MODE", "1") else "LIVE"
        locks = {m: read_json(os.path.join(HERE, f"run_lock_{self.day}_{m}.json")) for m in ("live", "paper")}
        if not rows:
            lock = locks["live"] or locks["paper"]
            if lock and lock.get("status") == "active":
                self.add(f"{head} [{mode}]: ⚠️ still marked OPEN, no result row")
                self.issues.append("Adaptive strangle: positions may still be open. Check AngelOne.")
            else:
                self.add(f"{head} [{mode}]: did not run today")
                self.issues.append("Adaptive strangle did not run (no log row today).")
            return
        self.ran += 1
        r = rows[-1]
        mode = "PAPER" if "PAPER" in (r.get("Strategy_Version") or "") else "LIVE"
        status = (r.get("Session_Status") or "").upper()
        reason = r.get("Exit_Reason") or ""
        if status == "TRADED":
            net = num(r.get("Net_PnL"))
            rolled = r.get("Rolled_Status") or "No"
            self.add(f"{head} [{mode}]: traded · net {inr(net)} (charges ₹{num(r.get('Charges')):,.0f})"
                     f"{'' if rolled == 'No' else ' · ' + rolled}\n   exit: {reason}", net, mode)
            if "NOT VERIFIED FLAT" in reason:
                self.issues.append("Adaptive strangle: exit NOT verified flat. Check AngelOne.")
        elif status == "SKIPPED":
            self.add(f"{head} [{mode}]: no trade · {reason}", 0.0, mode)
        elif status == "CRASHED":
            self.add(f"{head} [{mode}]: 🚨 crashed · {reason}")
            self.issues.append("Adaptive strangle crashed today. Check AngelOne positions.")
        else:   # ENTERED with no exit row
            self.add(f"{head} [{mode}]: ⚠️ entered, no exit row yet")
            self.issues.append("Adaptive strangle has no exit row. Check AngelOne positions.")

    # ---------------- Dhan bots (shared state format) ----------------
    def dhan(self, head, fname, paper, done_phase="done"):
        mode = "PAPER" if paper else "LIVE"
        st = read_json(os.path.join(os.environ.get("LEMONN_STATE_DIR", os.path.join(HERE, "state")), fname))
        if not st:
            self.add(f"{head} [{mode}]: did not run today")
            self.issues.append(f"{head.split(' ', 1)[1]} did not run (no state file today).")
            return
        self.ran += 1
        legs = st.get("legs") or []
        sells = [l for l in legs if l.get("side") == "SELL"]
        open_legs = [l for l in legs if l.get("active")]
        pnl = num(st.get("realized_pnl"))
        basis = "before charges"
        if "lemonn_ao_" in fname:
            pnl -= live_ledger.legs_charges(legs, st.get("exch", "NFO"))
            basis = "after charges"
        decision = (st.get("info") or {}).get("decision", "")
        if open_legs:
            self.add(f"{head} [{mode}]: ⚠️ {len(open_legs)} leg(s) still open · realised {inr(pnl)}")
            self.issues.append(f"{head.split(' ', 1)[1]}: legs still open at 3:45 pm.")
            return
        if not sells:
            why = decision.replace("SKIP: ", "") if decision else ("halted" if st.get("halted") else "filters said no")
            self.add(f"{head} [{mode}]: no trade · {why}", 0.0, mode)
            return
        sessions = list(dict.fromkeys(l.get("session", "") for l in sells if l.get("session")))
        reasons = sorted({l.get("exit_reason", "") for l in sells if l.get("exit_reason")})
        self.add(f"{head} [{mode}]: traded {', '.join(s.split('_')[0].title() for s in sessions) or ''}"
                 f" · {inr(pnl)} {basis}\n   exits: {', '.join(reasons) or 'n/a'}", pnl, mode)
        if st.get("phase") != done_phase:
            self.issues.append(f"{head.split(' ', 1)[1]} did not finish its day (phase {st.get('phase')}).")

    # ---------------- ETF ki Dukan ----------------
    def etf(self):
        head = "🟢 ETF ki Dukan"
        paper = os.environ.get("EKD_PAPER_MODE", "1").strip() != "0"     # same rule as the bot: only 0 is live
        mname = "paper" if paper else "live"
        mode = mname.upper()
        home = os.environ.get("EKD_HOME", os.path.join(HERE, "etf_dukan"))
        lock = read_json(os.path.join(home, "locks", f"run_{self.day}_{mname}.json")) or {}
        rows = read_csv_rows(os.path.join(home, "logs", f"{mname}_bot_log.csv"), str(self.day))
        if not lock and not rows:
            self.add(f"{head} [{mode}]: did not run today")
            self.issues.append("ETF ki Dukan did not run (no lock or log row today).")
            return
        self.ran += 1
        ev = lambda r: (r.get("Event") or "").upper()
        sells = [r for r in rows if ev(r).startswith(("SELL", "CORE_SELL"))]
        buys = [r for r in rows if ev(r) in ("NEW", "AVG")]
        skipped = [r for r in rows if ev(r) == "SKIPPED"]
        done = [r for r in rows if ev(r) == "DAY DONE"]
        realised = sum(num(r.get("Net P&L")) for r in sells)
        if skipped and not (sells or buys):
            self.add(f"{head} [{mode}]: skipped · {skipped[-1].get('Note', '')}", 0.0, mode)
            return
        parts = []
        if sells:
            parts.append("sold " + ", ".join(f"{r.get('Symbol')} {inr(r.get('Net P&L'))}" for r in sells))
        if buys:
            parts.append("bought " + ", ".join(f"{r.get('Symbol')} ({r.get('Event', '').title()})" for r in buys))
        txt = f"{head} [{mode}]: " + ("; ".join(parts) if parts else "no trades")
        if sells:
            txt += f"\n   realised today {inr(realised)} after charges"
        if done:
            txt += f"\n   {etf_book(done[-1].get('Note', ''))}"
        self.add(txt, realised, mode)
        status = lock.get("status")
        if status and status not in ("done", "skipped"):
            self.issues.append(f"ETF ki Dukan stopped part-way (status {status}). Check the AngelOne order book.")

    # ---------------- Hilega-Milega weekly swing, paper (hilega_milega/hm_paper.py) ----------------
    def hm_paper(self):
        head = "🧪 Hilega-Milega swing"
        if os.environ.get("HM_PAPER_ENABLED", "1").strip().lower() in ("0", "false", "no"):
            return
        st = read_json(os.environ.get("HM_PAPER_STATE", os.path.join(HERE, "hilega_milega", "state", "paper_state.json")))
        if not st:
            self.add(f"{head} [PAPER]: no paper record yet")
            return
        d = str(self.day)
        last = (st.get("daily") or [{}])[-1]
        if last.get("date") != d:
            self.add(f"{head} [PAPER]: did not run today (last run {st.get('last_run') or 'never'})")
            self.issues.append("Hilega-Milega paper did not run today (cron 09:25 / 15:30).")
            return
        self.ran += 1
        tr = st.get("trades") or []
        sold = [t for t in tr if t.get("status") == "CLOSED" and t.get("exit_date") == d]
        bought = [t for t in tr if t.get("status") in ("OPEN", "CLOSED") and t.get("entry_date") == d]
        realised = sum(num(t.get("pnl")) for t in sold)
        parts = []
        if sold:
            parts.append("sold " + ", ".join(f"{t['sym']} {inr(t.get('pnl'))}"
                                             + (" (+50% target)" if t.get("exit_reason") == "+50% target" else "") for t in sold))
        if bought:
            parts.append(f"bought {len(bought)}: " + ", ".join(t["sym"] for t in bought))
        txt = f"{head} [PAPER]: " + ("; ".join(parts) if parts else "no trades")
        txt += (f"\n   net worth ₹{num(last.get('net_worth')) / 1e5:,.2f}L ({num(last.get('return_pct')):+.2f}%) · "
                f"{last.get('open', 0)}/{last.get('slots') or 15} slots, P&L {inr(last.get('open_pnl'))} · booked {inr(last.get('realised'))}")
        self.add(txt, realised, "PAPER")

    # ---------------- Sunshine & Sunset, paper (sunshine_sunset/sns_paper.py) ----------------
    def sns_paper(self):
        head = "🌞 Sunshine & Sunset"
        if os.environ.get("SNS_ENABLED", "1").strip().lower() in ("0", "false", "no") or self.day.weekday() > 3:
            return
        st = read_json(os.path.join(HERE, "sunshine_sunset", "state", f"sns_{self.day:%Y%m%d}.json"))
        flag = os.path.join(HERE, "sunshine_sunset", "state", f"sns_skip_{self.day:%Y%m%d}.flag")
        if not st and os.path.exists(flag):          # holiday / key event day: skipped on purpose
            try:
                why = open(flag).read().strip()
            except OSError:
                why = "skipped"
            self.add(f"{head} [PAPER]: no trade ({why})")
            return
        if not st:
            self.add(f"{head} [PAPER]: did not run today")
            self.issues.append("Sunshine & Sunset paper bot did not run today (cron every 5 min 09:00-15:55, Mon-Thu).")
            return
        if st.get("status") == "NO TRADE":
            self.add(f"{head} [PAPER]: no trade ({st.get('note', '')})")
            return
        self.ran += 1
        try:
            sys.path.insert(0, os.path.join(HERE, "sunshine_sunset"))
            from sns_paper import session_money
        except Exception as e:
            self.add(f"{head} [PAPER]: could not read ({e})")
            return
        parts, net = [], 0.0
        for n, s in (st.get("sessions") or {}).items():
            if s.get("legs"):
                g, c = session_money(st, s)
                net += g - c
                parts.append(f"{n} {s.get('status')} {inr(g - c)}")
            else:
                parts.append(f"{n} {s.get('status')}")
        mode = "LIVE" if str(st.get("mode", "PAPER")).upper() == "LIVE" else "PAPER"
        txt = f"{head} [{mode}] {st.get('index')} ({st.get('dte')} DTE, {st.get('lots')} lots): " + ", ".join(parts)
        if (st.get("trail") or {}).get("hit"):
            txt += " · trailing stop hit"
        self.add(txt, net, mode)
        if not st.get("done"):
            self.issues.append("Sunshine & Sunset day not finished at 3:45 pm. Check sunshine_sunset/logs/paper.log.")

    # ---------------- MACD Heikin-Ashi monthly credit spread (macd_ha/macd_ha_bot.py), positional ----------------
    def macd_ha(self):
        head = "📈 MACD HA spread"
        if os.environ.get("MHA_ENABLED", "1").strip().lower() in ("0", "false", "no"):
            return
        st = read_json(os.path.join(HERE, "macd_ha", "state", "macd_ha_state.json"))
        mode = "LIVE" if os.environ.get("MHA_PAPER_MODE", "1").strip() == "0" else "PAPER"
        if not st:
            self.add(f"{head} [{mode}]: no state yet (cron every 5 min 09:00-15:55)")
            return
        mode = "LIVE" if str(st.get("mode", "PAPER")).upper() == "LIVE" else "PAPER"
        mk, pos = st.get("mark") or {}, st.get("position")
        if not str(mk.get("time") or "").startswith(self.day.isoformat()):
            self.issues.append("MACD HA spread bot did not run today (cron every 5 min, see macd_ha/logs/bot.log).")
        real = float(((st.get("days") or {}).get(self.day.isoformat()) or {}).get("realised") or 0)
        closed = [t for t in st.get("closed") or [] if str(t.get("closed_at") or "").startswith(self.day.isoformat())]
        parts = [f"closed {len(closed)} ({inr(real)})"] if closed else []
        if pos:
            parts.append(f"holding {pos['side']} {pos['short']['strike']:.0f}/{pos['hedge']['strike']:.0f} "
                         f"{pos['opt']} exp {pos['expiry']}, open P&L {inr(mk.get('pnl'))}")
        else:
            parts.append("flat")
        sig = (st.get("signal") or {})
        txt = f"{head} [{mode}]: " + "; ".join(parts)
        if sig.get("text"):
            txt += f"\n   signal: {sig['text'][:110]}"
        if closed:
            self.ran += 1
        self.add(txt, real, mode)

    # ---------------- SAHI BTST option buying (sahi_btst/sahi_btst_bot.py), positional overnight ----------------
    def sahi_btst(self, head="🚀 SAHI BTST", key="SB", folder="sahi_btst", name="SAHI BTST", cron="09:07"):
        """SAHI BTST, and (same engine, same files) the 62.5 BTST bot: key B62, folder btst625."""
        if os.environ.get(f"{key}_ENABLED", "1").strip().lower() in ("0", "false", "no"):
            return
        st = read_json(os.path.join(HERE, folder, "state", f"{folder}_state.json"))
        mode = "LIVE" if os.environ.get(f"{key}_PAPER_MODE", "1").strip() == "0" else "PAPER"
        if not st:
            self.add(f"{head} [{mode}]: no state yet (runs {cron}-15:38)")
            return
        mode = "LIVE" if str(st.get("mode", "PAPER")).upper() == "LIVE" else "PAPER"
        day = (st.get("days") or {}).get(self.day.isoformat())
        if day is None:
            self.issues.append(f"{name} bot did not run today (cron {cron} + watchdog, see {folder}/logs/bot.log).")
            day = {}
        real = float(day.get("realised") or 0)
        exited = [p for p in st.get("closed") or [] if str(p.get("exit_time") or "").startswith(self.day.isoformat())]
        bought = [p for p in (st.get("positions") or []) + (st.get("closed") or [])
                  if p.get("pick_date") == self.day.isoformat()]
        picks = [f"{i} {o}" for i, ps in (day.get("picks") or {}).items() for o, s in ps.items()
                 if s.get("status") in ("WATCH", "BOUGHT", "NO TRIGGER")]
        parts = [f"{len(picks)} picks, {len(bought)} bought"]
        if exited:
            parts.append("sold " + ", ".join(f"{p['index']} {p['opt']} {p.get('exit_reason', '').split(' ')[0]}" for p in exited)
                         + f" ({inr(real)})")
        opn = st.get("positions") or []
        if opn:
            parts.append("holding overnight " + ", ".join(f"{p['index']} {p['opt']} {p['strike']:.0f} @ {p['entry']:.2f}"
                                                         for p in opn))
        txt = f"{head} [{mode}]: " + "; ".join(parts)
        if exited or bought:
            self.ran += 1
        self.add(txt, real, mode)

    # ---------------- option buyers (option_buy/option_buy_bot.py): CE 3-min, PE 3-min, CE 5-min, intraday ----------------
    def option_buy(self):
        if os.environ.get("OB_ENABLED", "1").strip().lower() in ("0", "false", "no"):
            return
        for sid, head in (("ce3", "📈 CE buy 3-min"), ("pe3", "📉 PE buy 3-min"), ("ce5", "⚡ CE buy 5-min")):
            if os.environ.get(f"OB_{sid.upper()}_ENABLED", "1").strip().lower() in ("0", "false", "no"):
                continue
            st = read_json(os.path.join(HERE, "option_buy", "state", f"ob_{sid}_state.json"))
            mode = "LIVE" if os.environ.get(f"OB_{sid.upper()}_PAPER_MODE", "1").strip() == "0" else "PAPER"
            if not st:
                self.add(f"{head} [{mode}]: no state yet (cron 09:11 + watchdog)")
                continue
            mode = "LIVE" if str(st.get("mode", "PAPER")).upper() == "LIVE" else "PAPER"
            d = (st.get("days") or {}).get(self.day.isoformat())
            if d is None:
                self.issues.append(f"Option buyers ({head}) did not run today (see option_buy/logs/bot.log).")
                self.add(f"{head} [{mode}]: did not run")
                continue
            real = float(d.get("realised") or 0)
            closed = [t for t in st.get("closed") or [] if t.get("date") == self.day.isoformat()]
            if st.get("trade"):
                self.issues.append(f"{head}: a buy is still open in the state file after the day (check AngelOne).")
            if closed:
                txt = ", ".join(f"{c['symbol'][-7:]} {str(c.get('reason', '')).split(' ')[0]} {inr(c_net(c))}" for c in closed)
                self.ran += 1
            else:
                txt = f"no trade ({d.get('signals', 0)} signals{'; ' + d['note'] if d.get('note') else ''})"
            if d.get("candle_fails"):
                txt += f"; {d['candle_fails']} candle calls refused by AngelOne (minutes filled from the LTP)"
            self.add(f"{head} [{mode}]: {txt}", real, mode)

    # ---------------- ORB Retest credit spread (orb_retest/orb_retest_bot.py), intraday NIFTY weekly ----------------
    def orb_retest(self):
        head = "🎯 ORB Retest"
        if os.environ.get("ORB_ENABLED", "1").strip().lower() in ("0", "false", "no"):
            return
        st = read_json(os.path.join(HERE, "orb_retest", "state", "orb_state.json"))
        mode = "LIVE" if os.environ.get("ORB_PAPER_MODE", "1").strip() == "0" else "PAPER"
        if not st:
            self.add(f"{head} [{mode}]: no state yet (cron 09:10 + watchdog; trades 09:45-15:15)")
            return
        mode = "LIVE" if str(st.get("mode", "PAPER")).upper() == "LIVE" else "PAPER"
        d = (st.get("days") or {}).get(self.day.isoformat())
        if not d:
            self.issues.append("ORB Retest bot did not run today (cron 09:10 + watchdog, see orb_retest/logs/bot.log).")
            self.add(f"{head} [{mode}]: did not run")
            return
        real = float(d.get("realised") or 0)
        closed = [t for t in st.get("closed") or [] if t.get("date") == self.day.isoformat()]
        if st.get("trade"):
            self.issues.append("ORB Retest: a spread is still open in the state file after the day (check AngelOne).")
        if closed:
            c = closed[-1]
            txt = (f"{'UP' if c.get('dir') == 1 else 'DOWN'} spread {c['short']['symbol']} / {c['hedge']['symbol']}, "
                   f"{str(c.get('reason', '')).split(':')[0]} {inr(real)}")
            self.ran += 1
        else:
            rng = f"range {d.get('range_pct')}%" if d.get("range_pct") is not None else "no range"
            txt = f"no trade ({rng}; {d.get('signal') or 'no retest'}{'; ' + d['note'] if d.get('note') else ''})"
        self.add(f"{head} [{mode}]: {txt}", real, mode)

    # ---------------- 45-21 DTE NIFTY strangle (strangle_45_21/strangle_45_21_bot.py), positional for weeks ----------------
    def strangle_45_21(self):
        head = "📐 45-21 Strangle"
        if os.environ.get("S45_ENABLED", "1").strip().lower() in ("0", "false", "no"):
            return
        st = read_json(os.path.join(HERE, "strangle_45_21", "state", "s45_state.json"))
        mode = "LIVE" if os.environ.get("S45_PAPER_MODE", "1").strip() == "0" else "PAPER"
        if not st:
            self.add(f"{head} [{mode}]: no state yet (cron every 5 min 09:00-15:55; trades only at 15:15)")
            return
        mode = "LIVE" if str(st.get("mode", "PAPER")).upper() == "LIVE" else "PAPER"
        mk, pos = st.get("mark") or {}, st.get("position")
        if not str(mk.get("time") or "").startswith(self.day.isoformat()):
            self.issues.append("45-21 strangle bot did not run today (cron every 5 min, see strangle_45_21/logs/bot.log).")
        real = float(((st.get("days") or {}).get(self.day.isoformat()) or {}).get("realised") or 0)
        closed = [t for t in st.get("closed") or [] if str(t.get("closed_at") or "").startswith(self.day.isoformat())]
        parts = [f"closed ({c.get('reason', '').split(':')[0]}) {inr(real)}" for c in closed[:1]]
        if pos:
            try:
                dte = (dt.date.fromisoformat(pos["expiry"]) - self.day).days
            except Exception:
                dte = "?"
            parts.append(f"holding {pos.get('strike')} exp {pos['expiry']} ({dte} DTE), open P&L {inr(mk.get('pnl'))}, "
                         f"exit {pos.get('exit_on', '?')} 15:15")
        else:
            parts.append("flat")
        pre = (st.get("precheck") or {}).get(self.day.isoformat()) or {}
        if pre.get("short"):
            self.issues.append(f"45-21 strangle: funds short for the entry ({inr(pre.get('funds'))} < margin {inr(pre.get('margin'))}).")
        if closed or (pos and str(pos.get("opened_at", "")).startswith(self.day.isoformat())):
            self.ran += 1
        self.add(f"{head} [{mode}]: " + "; ".join(parts), real, mode)

    # ---------------- VM ----------------
    def vm(self):
        try:
            du = shutil.disk_usage("/")
            pct = du.used / du.total * 100
            free_gb = du.free / 1e9
            warn = int(os.environ.get("DISK_WARN_PCT", "80"))
            self.add(f"🖥️ VM disk {pct:.0f}% used ({free_gb:.1f} GB free)")
            if pct >= warn:
                self.issues.append(f"VM disk is {pct:.0f}% full. Old logs are cleaned daily; check what is growing.")
        except Exception as e:
            self.add(f"🖥️ VM disk: could not read ({e})")

    def text(self):
        live, paper = self.totals["LIVE"], self.totals["PAPER"]
        out = [f"📊 DAILY SUMMARY · {self.day:%a %d-%b-%Y}", ""] + self.lines[:-1] + [
            "",
            f"Realised today: LIVE {inr(live)} | PAPER {inr(paper)}",
            self.lines[-1],
        ]
        if self.issues:
            out += ["", "⚠️ Needs a look:"] + [f"· {i}" for i in self.issues]
        else:
            out += ["✅ No problems found."]
        return "\n".join(out)


def etf_book(note):
    """'cash 1200000; open 12; core 3; net worth 4100000' -> 'cash ₹12.00L · open 12 · core 3 · net worth ₹41.00L'"""
    out = []
    for part in note.split(";"):
        k, _, v = part.strip().rpartition(" ")
        if not k:
            continue
        out.append(f"{k} ₹{num(v) / 1e5:,.2f}L" if k in ("cash", "net worth") else f"{k} {v}")
    return " · ".join(out) or note


def is_holiday(day):
    if day.weekday() >= 5:
        return True
    try:
        with open(os.path.join(HERE, "etf_dukan", "nse_holidays.txt")) as f:
            if day.isoformat() in {l.split("#")[0].strip() for l in f}:
                return True
    except OSError:
        pass
    try:
        import pandas_market_calendars as mcal
        return mcal.get_calendar("XNSE").schedule(start_date=str(day), end_date=str(day)).empty
    except Exception:
        return False


def calendar_notes(day):
    """Event-day lines for the summary: today's key event, and a heads-up for the next weekday
    if it is an NSE holiday or a key event day (the option bots will not trade then)."""
    out = []
    try:
        import market_events
        ev = market_events.event_on(day)
        if ev:
            out.append(f"📅 Key event day today ({ev}): option bots did not trade.")
        nxt = day + dt.timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += dt.timedelta(days=1)
        if is_holiday(nxt):
            out.append(f"🔔 {nxt:%a %d-%b} is an NSE holiday: no bot trades.")
        else:
            ev = market_events.event_on(nxt)
            if ev:
                out.append(f"🔔 {nxt:%a %d-%b} is a key event day ({ev}): option bots will not trade.")
    except Exception as e:
        print(f"calendar notes failed: {e}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", help="YYYY-MM-DD (default today, IST)")
    ap.add_argument("--print", dest="print_only", action="store_true", help="print only, do not send")
    a = ap.parse_args()
    day = dt.date.fromisoformat(a.date) if a.date else dt.datetime.now(IST).date()

    s = Summary(day)
    s.adaptive()
    s.dhan("🔷 Lemonn v3 Dual-Session (AngelOne)", f"lemonn_ao_v3_{day:%Y%m%d}.json",
           paper=os.environ.get("AO_V3_PAPER_MODE", "1").strip() != "0")
    s.dhan("🟣 Lemonn v4 Sideways (AngelOne)", f"lemonn_ao_v4_{day:%Y%m%d}.json",
           paper=os.environ.get("AO_V4_PAPER_MODE", "1").strip() != "0")
    s.etf()
    s.hm_paper()
    s.sns_paper()
    s.macd_ha()
    s.sahi_btst()
    s.strangle_45_21()
    s.orb_retest()
    s.option_buy()
    s.sahi_btst("🌙 62.5 BTST", "B62", "btst625", "62.5 BTST", "09:09")
    s.vm()

    if is_holiday(day):
        msg = f"📊 DAILY SUMMARY · {day:%a %d-%b-%Y}\n📅 Market holiday: no bot traded today.\n{s.lines[-1]}"
        loud = False
    else:
        msg = s.text()
        loud = True          # the one message a day that should ring
    notes = calendar_notes(day)
    if notes:
        msg += "\n\n" + "\n".join(notes)
    print(msg)
    if a.print_only:
        return
    try:
        import notify
        notify.send("", msg, loud=loud)
    except Exception as e:
        print(f"Telegram error: {e}")


if __name__ == "__main__":
    sys.exit(main())
