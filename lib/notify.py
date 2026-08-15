"""Email notifications via Resend (mirrors warmap pattern).

Reads the Resend API key from <home>/warmap/.resend-key (shared
across local projects). Sends to <operator-email> by default.

Use sparingly — gem pins, important referee verdicts, 6h digest. Not for
every spawn or every tick.
"""
from __future__ import annotations

import json
import os
import urllib.request
import urllib.error
from pathlib import Path

DEFAULT_TO = "<operator-email>"
DEFAULT_FROM = "onboarding@resend.dev"  # warmap-tested sender (free Resend)
RESEND_KEY_PATH = Path("<home>/warmap/.resend-key")
PAPERS_RESEND_KEY_PATH = Path("<home>/papers-net/.resend-key")
RESEND_URL = "https://api.resend.com/emails"


def _load_key() -> str | None:
    """Try local key first, then warmap's, then env var."""
    for p in (PAPERS_RESEND_KEY_PATH, RESEND_KEY_PATH):
        if p.exists():
            try:
                return p.read_text().strip()
            except Exception:
                continue
    return os.environ.get("RESEND_API_KEY")


def send_email(subject: str, body_text: str, *,
               to: str | list[str] | None = None,
               body_html: str | None = None,
               sender: str | None = None) -> dict:
    """POST to Resend. Returns {ok, id|error}.

    Never raises — failures log to stderr and return {ok: False}.
    """
    key = _load_key()
    if not key:
        return {"ok": False, "error": "no Resend API key found"}
    recipients = to or [DEFAULT_TO]
    if isinstance(recipients, str):
        recipients = [recipients]

    payload = {
        "from": sender or DEFAULT_FROM,
        "to": recipients,
        "subject": subject[:200],
        "text": body_text,
    }
    if body_html:
        payload["html"] = body_html

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        RESEND_URL, data=data,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "papers-net/1.0 (curl-equivalent)",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            txt = resp.read().decode("utf-8")
            try:
                d = json.loads(txt)
            except Exception:
                d = {"raw": txt}
            return {"ok": True, "id": d.get("id"), "raw": d}
    except urllib.error.HTTPError as e:
        try:
            err = e.read().decode("utf-8")
        except Exception:
            err = str(e)
        return {"ok": False, "error": f"http {e.code}: {err[:300]}"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}


# Convenience wrappers ---------------------------------------------------

def notify_gem_pinned(packet: dict, note: str = "") -> dict:
    title = packet.get("title", packet.get("id", "?"))
    paper = packet.get("paper", "?")
    pid = packet.get("id", "?")
    subject = f"papers-net ◆ gem pinned · {paper} · {title[:80]}"
    body = (
        f"You pinned a gem in papers-net.\n\n"
        f"Packet : {pid}\n"
        f"Paper  : {paper}\n"
        f"Title  : {title}\n"
        f"Note   : {note or '(none)'}\n\n"
        f"Open: http://localhost:9876/  (search for {pid})\n"
    )
    return send_email(subject, body)


def notify_referee_verdict(paper: str, verdict: str, report_id: int,
                            excerpt: str = "") -> dict:
    severity = "🔴" if verdict == "REJECT" else \
               "🟠" if verdict == "MAJOR REVISION" else \
               "🟡" if verdict == "MINOR REVISION" else "🟢"
    subject = f"papers-net referee · {paper} · {severity} {verdict}"
    body = (
        f"Referee just produced a peer-review report for `{paper}`.\n\n"
        f"Verdict : {verdict}\n"
        f"Report  : #{report_id}\n\n"
        f"Excerpt:\n{excerpt[:1500]}\n\n"
        f"Full report: http://localhost:9876/  (reports popover → referee:{paper})\n"
    )
    return send_email(subject, body)


def notify_digest(subject: str, body: str) -> dict:
    return send_email(subject, body)
