#!/usr/bin/env python3
"""
Offline tests for the Google Sheets quota fix (no Google, no network):
  1. gsheet_client retries 429 / 5xx with waits, then gives up; 403 is raised at once.
  2. The dashboard reads each sheet in 3 calls even when a tab is missing (it used to re-read every range).
  3. The ETF setup check reports a 429 as WARN (not FAIL) and asks about sharing only on a real 403 / 404.
"""
# Moved to tests/ on 8 Dec 2026: the repo root (bots, helpers, dashboard/) goes on the path and is the working
# folder, exactly as when this file sat in the root. run_all_tests.py runs it from there too.
import os as _os
import sys as _sys
_REPO = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _REPO not in _sys.path:
    _sys.path.insert(0, _REPO)
_os.chdir(_REPO)
import importlib.util
import io
import os
import sys
import types
import unittest
from contextlib import redirect_stdout

HERE = _REPO
sys.path.insert(0, HERE)

import gsheet_client as GC  # noqa: E402

try:
    from gspread.exceptions import APIError
    from gspread.http_client import HTTPClient
except ImportError:  # gspread < 6
    APIError = HTTPClient = None


class FakeResp:
    def __init__(self, code, msg="x"):
        self.status_code = code
        self.text = msg
        self._j = {"error": {"code": code, "message": msg, "status": "X"}}

    def json(self):
        return self._j


def api_error(code, msg="x"):
    return APIError(FakeResp(code, msg))


@unittest.skipIf(HTTPClient is None, "gspread 6 not installed")
class RetryClient(unittest.TestCase):
    def setUp(self):
        self.cls = GC._retry_client_class()
        self.slept = []
        self.cls.sleep = staticmethod(self.slept.append)
        self.orig = HTTPClient.request
        os.environ.pop("GSHEET_RETRY_WAITS", None)

    def tearDown(self):
        HTTPClient.request = self.orig
        os.environ.pop("GSHEET_RETRY_WAITS", None)

    def client(self, outcomes):
        calls = []

        def fake(_self, *a, **k):
            calls.append(1)
            o = outcomes.pop(0)
            if isinstance(o, Exception):
                raise o
            return o
        HTTPClient.request = fake
        c = self.cls.__new__(self.cls)   # skip auth setup; only request() is exercised
        return c, calls

    def test_429_then_ok(self):
        c, calls = self.client([api_error(429, "Quota exceeded for quota metric 'Read requests'"), api_error(503), "ok"])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(c.request("get", "u"), "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.slept, [5, 10])

    def test_gives_up_after_all_waits(self):
        c, calls = self.client([api_error(429)] * 10)
        with redirect_stdout(io.StringIO()), self.assertRaises(APIError):
            c.request("get", "u")
        self.assertEqual(len(calls), len(GC.DEFAULT_WAITS) + 1)
        self.assertEqual(sum(self.slept), sum(GC.DEFAULT_WAITS))

    def test_403_not_retried(self):
        c, calls = self.client([api_error(403, "The caller does not have permission")])
        with self.assertRaises(APIError) as cm:
            c.request("get", "u")
        self.assertEqual(len(calls), 1)
        self.assertTrue(GC.is_access_error(cm.exception))
        self.assertFalse(GC.is_quota_error(cm.exception))

    def test_env_off(self):
        os.environ["GSHEET_RETRY_WAITS"] = "0"
        c, calls = self.client([api_error(429)])
        with self.assertRaises(APIError):
            c.request("get", "u")
        self.assertEqual(len(calls), 1)

    def test_classifiers(self):
        self.assertTrue(GC.is_quota_error(api_error(429)))
        self.assertFalse(GC.is_access_error(api_error(429)))
        self.assertTrue(GC.is_access_error(api_error(404)))


class FakeWS:
    def __init__(self, title):
        self.title = title


class FakeBook:
    def __init__(self, titles, log):
        self.titles, self.log = titles, log

    def worksheets(self):
        self.log.append("worksheets")
        return [FakeWS(t) for t in self.titles]

    def values_batch_get(self, ranges):
        self.log.append(("batch", len(ranges)))
        for r in ranges:
            assert r.rsplit("!", 1)[0].strip("'") in self.titles, f"batch asked for a missing tab: {r}"
        return {"valueRanges": [{"values": [["h"], ["1"]]} for _ in ranges]}

    def values_get(self, rng):
        self.log.append("values_get")
        return {"values": []}


class FakeGC:
    def __init__(self, titles_by_id):
        self.titles_by_id, self.log = titles_by_id, []

    def open_by_key(self, sid):
        self.log.append("open")
        return FakeBook(self.titles_by_id[sid], self.log)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DashboardReads(unittest.TestCase):
    def test_missing_tab_costs_no_extra_reads(self):
        srv = load("dashboard/server.py", "dash_server_t")
        srv.ETF_SHEET, srv.V2_SHEET = "E", "V"
        tab = lambda rng: rng.rsplit("!", 1)[0].strip("'")
        etf = sorted({tab(r) for k, r in srv.RANGES.values() if k == "etf"})
        v2 = sorted({tab(r) for k, r in srv.RANGES.values() if k == "v2"} - {"MACD_HA_Trades", "MACD_HA_Daily", "MACD_HA_Signals"})
        gc = FakeGC({"E": etf, "V": v2})
        srv._sheets_client = lambda: gc
        out, errors = srv.fetch_raw()
        reads = [x for x in gc.log if x == "open" or x == "worksheets" or isinstance(x, tuple) or x == "values_get"]
        self.assertEqual(len(reads), 6, gc.log)            # 3 per sheet
        self.assertNotIn("values_get", gc.log)
        self.assertEqual(errors, {})
        self.assertEqual(out["mha_trades"], [])
        self.assertEqual(out["adaptive_log"], [["h"], ["1"]])
        self.assertEqual(set(out), set(srv.RANGES))


class SetupCheckQuota(unittest.TestCase):
    def run_access(self, exc):
        cs = load("etf_dukan/check_setup.py", "ekd_check_t")
        cs.RESULTS.clear()

        class SL:
            def _book(self):
                raise exc

        B = types.SimpleNamespace(SheetLogger=SL)
        with redirect_stdout(io.StringIO()):
            cs.sheet_access(B, "bot@example.iam.gserviceaccount.com")
        return [(s, n) for s, n, _ in cs.RESULTS]

    @unittest.skipIf(APIError is None, "gspread 6 not installed")
    def test_429_is_warn_without_sharing_hint(self):
        res = self.run_access(api_error(429, "Quota exceeded for quota metric 'Read requests'"))
        self.assertEqual(res, [("WARN", "Google Sheet access")])

    @unittest.skipIf(APIError is None, "gspread 6 not installed")
    def test_403_is_fail_with_sharing_hint(self):
        res = self.run_access(api_error(403, "The caller does not have permission"))
        self.assertEqual(res, [("FAIL", "Google Sheet access"), ("WARN", "Sheet sharing")])

    def test_other_error_is_fail_without_sharing_hint(self):
        res = self.run_access(RuntimeError("network down"))
        self.assertEqual(res, [("FAIL", "Google Sheet access")])


class OfflineSandbox(unittest.TestCase):
    """run_all_tests.py gives every offline suite BLANK sheet ids / Telegram settings (blank, not removed: the bots
    load /etc/trade-config/config.env with setdefault, which would bring a removed key back with its real value)."""

    def test_offline_env_blanks_every_sheet_and_phone_setting(self):
        rt = load("run_all_tests.py", "rat_t")
        env = rt.OFFLINE_ENV
        for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GSHEET_ID_V2", "GSHEET_ID", "EKD_GSHEET_ID",
                  "SNS_GSHEET_ID", "HM_GSHEET_ID", "MHA_GSHEET_ID", "LIVE_LEDGER_SHEET_ID"):
            self.assertEqual(env.get(k), "", k)
        self.assertEqual(env["LIVE_LEDGER_OFF"], "1")
        self.assertFalse(os.path.exists(env["SERVICE_ACCOUNT_FILE"]))

    def test_uat_keeps_real_telegram_settings(self):
        """The read-only UAT checks (ETF setup check) must see the real Telegram settings."""
        rt = load("run_all_tests.py", "rat_t2")
        seen = {}
        orig = rt.subprocess.run
        rt.subprocess.run = lambda args, **kw: seen.update(kw["env"]) or types.SimpleNamespace(returncode=0, stdout="", stderr="")
        os.environ["TELEGRAM_BOT_TOKEN"] = "real-token"
        try:
            rt.run_cmd(["true"], 5, offline=False)
            self.assertEqual(seen["TELEGRAM_BOT_TOKEN"], "real-token")
            rt.run_cmd(["true"], 5)
            self.assertEqual(seen["TELEGRAM_BOT_TOKEN"], "")
        finally:
            rt.subprocess.run = orig
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)

    def test_config_file_cannot_refill_blank_keys(self):
        env = dict(GSHEET_ID_V2="")
        for line in ["GSHEET_ID_V2=REAL"]:                # what every bot's config loader does
            k, v = line.split("=", 1)
            env.setdefault(k, v)
        self.assertEqual(env["GSHEET_ID_V2"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
