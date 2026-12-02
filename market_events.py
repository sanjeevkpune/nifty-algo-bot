"""
market_events.py  --  key market event days (RBI rate decision, Union Budget, election results,
US Fed decisions) on which the intraday option bots do not trade.

The dates live in market_events.txt (one "YYYY-MM-DD | what happens" per line).
NSE holidays stay in etf_dukan/nse_holidays.txt.

Settings (config.env, optional):
  SKIP_EVENT_DAYS=1   0 = trade on event days as usual (the file is ignored)
"""
import datetime as dt
import os

HERE = os.path.dirname(os.path.abspath(__file__))
EVENT_FILE = os.path.join(HERE, "market_events.txt")
HOLIDAY_FILE = os.path.join(HERE, "etf_dukan", "nse_holidays.txt")


def load(path=EVENT_FILE):
    """{date: description} from the event file. A missing or broken file gives {}."""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                day, _, what = line.partition("|")
                try:
                    d = dt.date.fromisoformat(day.strip())
                except ValueError:
                    print(f"market_events: bad line ignored: {line!r}", flush=True)
                    continue
                out[d] = (out[d] + "; " if d in out else "") + (what.strip() or "key market event")
    except OSError:
        pass
    return out


def enabled():
    return os.environ.get("SKIP_EVENT_DAYS", "1").strip() != "0"


def event_on(day, path=EVENT_FILE):
    """The event description if `day` is a key event day and skipping is on, else None."""
    if not enabled():
        return None
    return load(path).get(day)


def skip_message(bot, day, what):
    return f"📅 {bot}: no trade today ({day:%a %d-%b}). Key market event: {what}."


def holidays(path=HOLIDAY_FILE):
    """{date: name} from etf_dukan/nse_holidays.txt. A name may follow the date as a comment:
    "2026-12-25  # Christmas" (the bots read only the date part)."""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                day, _, name = line.partition("#")
                try:
                    out[dt.date.fromisoformat(day.strip())] = name.strip() or "NSE holiday"
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def calendar(since=None, event_path=EVENT_FILE, holiday_path=HOLIDAY_FILE):
    """Every recorded NSE holiday and key event day (from `since`, if given), oldest first:
    [{date, day, type: "Holiday"/"Key event", what, bots}]."""
    rows = [(d, "Holiday", n, "No bot trades (exchange closed)") for d, n in holidays(holiday_path).items()]
    rows += [(d, "Key event", w, "Option bots skip the day" if enabled() else "Bots trade (SKIP_EVENT_DAYS=0)")
             for d, w in load(event_path).items()]
    return [{"date": d.isoformat(), "day": d.strftime("%a"), "type": t, "what": w, "bots": b}
            for d, t, w, b in sorted(rows) if since is None or d >= since]
