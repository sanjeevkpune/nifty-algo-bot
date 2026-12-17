"""
notify.py  --  one Telegram sender for every bot on the VM.

Why: each bot used to post every message with sound, and a message repeated in a loop
(for example "retrying next loop") was posted again every few seconds.

What it does:
  * Routine messages (entries, exits, status, plans, summaries) are sent SILENTLY: they show in
    the chat but the phone does not ring. Problems (🚨 ❌ ⚠️ ⚡, or "MANUALLY") still ring.
  * The same text from the same bot is sent at most once per TG_DEDUP_SECS (default 600 s).
    It is still printed to the bot's log every time.
  * One retry on a network error (ETF bot and daily summary only; the option bots never wait).
  * Long messages are split under Telegram's 4096-character limit.
  * Never raises: a Telegram problem can never stop a bot.
  * Every message is laid out the same way (17 Dec 2026, see pretty() below): a header with the bot's
    name and a 🔴 LIVE / 🧪 PAPER badge, the first line in bold, "a | b | c" lines split one item per
    line, "Label: value" labels in bold, ₹ amounts in Indian grouping (₹1,23,456) with the sign in
    front (+₹/−₹). The bots' own wording is not changed. If Telegram refuses the formatted text,
    the same message goes again as plain text.

Settings (config.env, all optional):
  TG_SILENT_ROUTINE=1   0 = every message rings, as before
  TG_DEDUP_SECS=600     0 = no de-duplication
  TG_STYLE=rich         plain = the old plain-text messages
"""
import html
import os
import re
import time

ALERT_MARKERS = ("🚨", "❌", "⚠️", "⚡", "MANUALLY")   # 🛑 filter skips / stops are routine: silent
_last_sent = {}


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def is_alert(text: str) -> bool:
    return any(m in text for m in ALERT_MARKERS)


# ------------------------------------------------------------------ layout
RULE = "━━━━━━━━━━━━━━━━"
_MODE_TAG = re.compile(r"\[(PAPER|LIVE|DRY RUN)\]\s*", re.I)
# "🚀 SAHI BTST PAPER: ..." / "📐 45-21 Strangle LIVE · NIFTY ..." at the start of a message
_BOT_IN_TEXT = re.compile(
    r"^(?P<lead>(?:[^\w\s]{1,4}\s+)*?)(?P<emo>[^\w\s]{1,4})\s+(?P<name>[A-Za-z0-9₹&][A-Za-z0-9₹&.\- ]{1,30}?)"
    r"\s+(?P<mode>PAPER|LIVE)(?=\s*(?::|·|\(|$))\s*(?::\s*|·\s*)?")
_MONEY = re.compile(r"(?<![\w])([+\-−]?)₹\s?([+\-−]?)(\d[\d,]*)(\.\d+)?")
_LABEL = re.compile(r"^(\W{0,4}\s*)([A-Za-z][A-Za-z0-9 &;/().'%\-]{0,38}?):(\s+)(?=\S)")
_SPLIT_PIPE = re.compile(r"\s+\|\s+")


def inr_group(digits: str) -> str:
    """'1234567' or '1,234,567' -> '12,34,567' (Indian grouping)."""
    d = digits.replace(",", "")
    if len(d) <= 3:
        return d
    head, tail = d[:-3], d[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


_PNL_WORD = re.compile(r"(?i)\b(net|p&amp;l|total|booked|profit|loss)\b")


def _money(line: str, bold=True) -> str:
    """₹ amounts in Indian grouping, sign in front; signed amounts bold, and a 🟢/🔴 after the
    first signed amount on a P&L line (net, P&L, total, booked, profit, loss)."""
    mark = [bool(_PNL_WORD.search(line))]

    def rep(m):
        sign = (m.group(1) or m.group(2)).replace("-", "−")
        txt = f"{sign}{chr(0x2060) if sign else ''}₹{inr_group(m.group(3))}{m.group(4) or ''}"  # word joiner: sign never wraps away
        if not sign:
            return txt
        if bold:
            txt = f"<b>{txt}</b>"
        if mark[0]:
            mark[0] = False
            digits = (m.group(3) + (m.group(4) or "")).replace(",", "").replace(".", "")
            if digits.strip("0"):
                txt += " 🟢" if sign == "+" else " 🔴"
        return txt
    return _MONEY.sub(rep, line)


def _outside_parens_split(line: str):
    """Split 'a | b | c' into items, but not inside brackets: '(3 lots | 225 qty)' stays whole."""
    out, depth, cur, i = [], 0, "", 0
    while i < len(line):
        c = line[i]
        depth += c == "(" or c == "["
        depth -= (c == ")" or c == "]") and depth > 0
        if depth == 0:
            m = _SPLIT_PIPE.match(line, i)
            if m:
                out.append(cur)
                cur, i = "", m.end()
                continue
        cur += c
        i += 1
    out.append(cur)
    return [x.strip() for x in out if x.strip()]


def _header(tag: str, message: str):
    """-> (header_line or '', mode or '', message without the bot name)."""
    mode = ""
    t = tag or ""
    for m in _MODE_TAG.finditer(t):
        w = m.group(1).upper()
        mode = "DRY RUN" if w == "DRY RUN" and not mode else (mode or w)
        if w in ("PAPER", "LIVE"):
            mode = w
    dry = "[DRY RUN]" in t.upper()
    t = _MODE_TAG.sub("", t).strip()
    t = re.sub(r"ANGEL ONE · ", "", t)
    t = re.sub(r"ANGEL (v\d) · ", r"Lemonn \1 · ", t)
    first, _, rest = message.partition("\n")
    if not t:
        m = _BOT_IN_TEXT.match(first)
        if m:
            mode = m.group("mode")
            t = f"{m.group('emo')} {m.group('name').strip()}"
            lead, after = m.group("lead"), first[m.end():].strip()
            if after[:1].islower():
                after = after[0].upper() + after[1:]
            remain = (lead + after).strip()
            message = remain + ("\n" + rest if rest else "") if remain else rest
    if not t:
        return "", mode, message
    emo, _, name = t.partition(" ")
    if re.match(r"[\w₹]", emo):              # no emoji in front: the whole tag is the name
        emo, name = "🤖", t
    head = f"{html.escape(emo)} <b>{html.escape(name.strip())}</b>"
    if mode == "LIVE":
        head += "  ·  🔴 LIVE"
    elif mode == "PAPER":
        head += "  ·  🧪 PAPER"
    if dry:
        head += " · DRY RUN"
    return head, mode, message


def pretty(tag: str, message: str) -> str:
    """The Telegram HTML text for a bot message (see the notes at the top of this file)."""
    head, _mode, body = _header(tag, message or "")
    lines = body.strip("\n").split("\n")
    out = []
    first_done = False
    for raw in lines:
        if not raw.strip():
            out.append("")
            continue
        if not first_done:
            first_done = True
            items = _outside_parens_split(raw) if " | " in raw else [raw.strip()]
            e = _money(html.escape(items[0], quote=False), bold=False)
            if len(items[0]) <= 90:
                out.append(f"<b>{e}</b>")
            else:
                m = _LABEL.match(e)
                out.append(e if not m else f"{m.group(1)}<b>{m.group(2)}:</b>{m.group(3)}{e[m.end():]}")
            for it in items[1:]:
                out.append("• " + _money(html.escape(it, quote=False)))
            continue
        items = _outside_parens_split(raw) if " | " in raw else [raw]
        bullet = len(items) > 1
        for it in items:
            e = _money(html.escape(it, quote=False))
            m = _LABEL.match(e)
            if m and not m.group(2)[:1].isdigit():
                e = f"{m.group(1)}<b>{m.group(2)}:</b>{m.group(3)}{e[m.end():]}"
            out.append(("• " + e) if bullet else e)
    text = "\n".join(out).strip("\n")
    return f"{head}\n{RULE}\n{text}" if head else text


def _plain(chunk: str) -> str:
    return html.unescape(re.sub(r"</?b>", "", chunk))


def _chunks(text: str, size=3800):
    """Split on line ends so every chunk keeps its <b> tags whole (each line closes its own tags)."""
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size:                      # one very long line: cut it as plain text
            out.append(cur) if cur else None
            cur = ""
            plain = _plain(line)
            out.append(html.escape(plain[:size], quote=False))
            line = html.escape(plain[size:], quote=False)
        if cur and len(cur) + 1 + len(line) > size:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur or not out:
        out.append(cur)
    return out


def render(tag: str, message: str):
    """-> list of (text, parse_mode) to post. TG_STYLE=plain keeps the old plain-text layout."""
    if os.environ.get("TG_STYLE", "rich").strip().lower() == "plain":
        full = tag + message
        return [(full[i:i + 3800], None) for i in range(0, max(len(full), 1), 3800)]
    try:
        return [(c, "HTML") for c in _chunks(pretty(tag, message))]
    except Exception as e:                       # a layout bug must never cost a message
        print(f"Telegram layout error ({e}); sending plain text", flush=True)
        full = tag + message
        return [(full[i:i + 3800], None) for i in range(0, max(len(full), 1), 3800)]


def send(tag: str, message: str, token=None, chat_id=None, loud=None, timeout=8, retry=True) -> bool:
    """Post `tag + message` to Telegram. loud=None decides from the message; True/False forces it.
    retry=False for the option bots' monitoring loops: one quick try, never a wait."""
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return False
    dedup = _env_int("TG_DEDUP_SECS", 600)
    key = (tag, message)
    now = time.time()
    if dedup > 0 and now - _last_sent.get(key, 0) < dedup:
        print("(Telegram: same message sent in the last "
              f"{dedup // 60} min, not sent again)", flush=True)
        return False
    _last_sent[key] = now
    if loud is None:
        loud = is_alert(message) or os.environ.get("TG_SILENT_ROUTINE", "1").strip() == "0"
    try:
        import requests
    except Exception as e:
        print(f"Telegram error: {e}", flush=True)
        return False
    ok = True
    for text, mode in render(tag, message):
        payload = {"chat_id": chat_id, "text": text, "disable_notification": not loud,
                   "disable_web_page_preview": True}
        if mode:
            payload["parse_mode"] = mode
        for attempt in ((1, 2) if retry else (2,)):
            try:
                r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=timeout)
                if r.status_code == 400 and payload.get("parse_mode"):   # formatting refused: send it plain
                    payload.pop("parse_mode")
                    payload["text"] = _plain(text)
                    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload,
                                      timeout=timeout)
                if r.status_code == 429 and attempt == 1:     # rate limited: wait as asked, once
                    try:
                        wait = int(r.json().get("parameters", {}).get("retry_after", 3))
                    except Exception:
                        wait = 3
                    time.sleep(min(wait, 10))
                    continue
                break
            except Exception as e:
                if attempt == 2:
                    print(f"Telegram error: {e}", flush=True)
                    ok = False
                else:
                    time.sleep(2)
    if not ok:
        _last_sent.pop(key, None)     # not delivered: let the next identical message try again
    return ok
