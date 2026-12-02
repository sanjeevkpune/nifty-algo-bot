"""
Offline tests for what the ETF bot does after a VM restart (no network, no credentials):
  * `run --watchdog` decisions (start a missed day, resume a cut-short run at most twice, never re-run a finished day)
  * a lock written before a VM restart is never taken for a running bot (pid numbers are reused after a reboot)
    python3 test_restart.py
"""
import datetime as dt
import json
import os
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="ekd_restart_")
os.environ.update(EKD_HOME=HOME, EKD_PAPER_MODE="1", EKD_GSHEET_ID="", EKD_SHEET_MODE="off",
                  EKD_SERVICE_ACCOUNT_FILE="/nonexistent", TELEGRAM_BOT_TOKEN="", EKD_TELEGRAM_BOT_TOKEN="")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import etf_dukan_bot as B  # noqa: E402

OK = True


def check(cond, msg):
    global OK
    print(("PASS " if cond else "FAIL ") + msg)
    OK = OK and bool(cond)


os.makedirs(B.LOCK_DIR, exist_ok=True)
day = dt.date(2026, 12, 3)
clock = [B.at_ist(day, "14:50")]
B.now_ist = lambda: clock[0]
lock = os.path.join(B.LOCK_DIR, f"run_{day}_{B.MODE}.json")


def write(**st):
    with open(lock, "w") as f:
        json.dump(st, f)


check(B.watchdog_decision() is False, "VM was off at 14:45 (no lock yet), 14:50 -> start the day")
clock[0] = B.at_ist(day, "15:20")
check(B.watchdog_decision() is None, "no lock after the 15:15 cut-off -> nothing")
clock[0] = B.at_ist(day, "15:00")
write(status="done", pid=999999)
check(B.watchdog_decision() is None, "day finished -> never run again")
write(status="skipped", pid=999999)
check(B.watchdog_decision() is None, "day skipped -> nothing")
B.LOCK_SCRIPT_MARK = "test_restart"            # here the "bot" process is this test
write(status="sold", pid=os.getpid(), boot=B.boot_id())
check(B.watchdog_decision() is None, "run still going (same boot, same program) -> nothing")
write(status="sold", pid=os.getpid(), boot="an-earlier-boot")
check(not B.boot_id() or B.watchdog_decision() is True, "lock from before a VM restart -> resume (old pid ignored)")
B.LOCK_SCRIPT_MARK = "etf_dukan_bot.py"
write(status="planned", pid=os.getpid(), boot=B.boot_id())
check(B.watchdog_decision() is True, "pid alive but it is another program -> resume")
write(status="crashed", pid=999999)
r1, r2, r3 = B.watchdog_decision(), B.watchdog_decision(), B.watchdog_decision()
check((r1, r2, r3) == (True, True, None), f"a run that keeps dying is resumed at most twice ({r1}, {r2}, {r3})")

print("ALL PASSED" if OK else "SOME FAILED")
sys.exit(0 if OK else 1)
