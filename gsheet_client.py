"""
gsheet_client.py  --  one Google Sheets client for every script, with a polite retry on Google's quota errors.

All bots, the dashboard and the tests share ONE service account, and Google allows that account about
60 read requests per minute in total. When several programs read at the same moment, Google answers
"429 Quota exceeded ... Read requests per minute per user". That is a "slow down", not "no access":
waiting until the next minute and asking again works.

    import gsheet_client
    gc = gsheet_client.service_account("service_account.json")          # like gspread.service_account(...)
    sh = gc.open_by_key(SHEET_ID)

On 429 (quota), 408 (timeout) and 5xx (Google hiccup) a request is retried after 5, 10, 20, 30, 30 s
(about 95 s in all, enough to get past a one-minute quota window). Other errors (403 no access,
404 wrong id, 400 bad range) are raised at once. GSHEET_RETRY_WAITS="5,10" changes the waits; "0" turns
the retry off. Works with gspread 6 (retry) and falls back to a plain client on older gspread.
"""
import os
import time

DEFAULT_WAITS = (5, 10, 20, 30, 30)
RETRY_CODES = {408, 429, 500, 502, 503, 504}


def retry_waits():
    raw = os.environ.get("GSHEET_RETRY_WAITS", "").strip()
    if not raw:
        return DEFAULT_WAITS
    try:
        waits = tuple(float(x) for x in raw.split(",") if x.strip())
    except ValueError:
        return DEFAULT_WAITS
    return () if waits in ((), (0.0,)) else waits


def error_code(e):
    """HTTP status of a gspread APIError (or None)."""
    code = getattr(e, "code", None)
    if code is None:
        resp = getattr(e, "response", None)
        code = getattr(resp, "status_code", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def is_quota_error(e):
    """True when Google said 'too many requests' (access itself is fine, just wait a minute)."""
    return error_code(e) == 429 or "Quota exceeded" in str(e) or "RESOURCE_EXHAUSTED" in str(e)


def is_access_error(e):
    """True when the service account cannot open the sheet: not shared (403) or wrong sheet id (404)."""
    name = type(e).__name__
    return error_code(e) in (403, 404) or name in ("SpreadsheetNotFound", "PermissionError")


def _retry_client_class():
    try:
        from gspread.http_client import HTTPClient
        from gspread.exceptions import APIError
    except ImportError:          # gspread < 6: no pluggable http client
        return None

    class RetryHTTPClient(HTTPClient):
        sleep = staticmethod(time.sleep)     # tests replace this

        def request(self, *args, **kwargs):
            waits = retry_waits()
            for i in range(len(waits) + 1):
                try:
                    return super().request(*args, **kwargs)
                except APIError as e:
                    if i >= len(waits) or error_code(e) not in RETRY_CODES:
                        raise
                    print(f"Google Sheets busy ({error_code(e)}): waiting {waits[i]:.0f}s and trying again "
                          f"({i + 1}/{len(waits)})", flush=True)
                    self.sleep(waits[i])

    return RetryHTTPClient


def service_account(filename):
    """gspread.service_account(filename=...) with the retry above."""
    import gspread
    cls = _retry_client_class()
    if cls is not None:
        try:
            return gspread.service_account(filename=filename, http_client=cls)
        except TypeError:        # an older gspread without the http_client argument
            pass
    return gspread.service_account(filename=filename)
