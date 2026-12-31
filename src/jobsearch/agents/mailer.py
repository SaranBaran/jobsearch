"""Approve & send (item C): the ONLY code in the app that sends an email, and a read-only reply check.

Rules this module keeps (CLAUDE.md rule 1, as widened by the owner on 2026-12-27):
- One draft per call, after her explicit "Approve & send" click on /today. There is no loop, timer, CLI
  command or "send all" here or anywhere else; approve_and_send() takes one path and sends at most one email.
- Nothing is sent unless: the draft is an email draft with a valid To: address that matches its record,
  the Reviewer passed this exact text (any edit since needs a new review), can_contact() allows it, and
  this exact text was never sent before (the `sends` table's unique text hash stops a double click).
- The Gmail app password comes from the Keychain (mail_alerts.get_password) straight into login(); it is
  never printed, logged, stored or put into a message. Login errors are reported without the server's text.
- reply_from() opens the inbox read-only (EXAMINE) and only searches; it never reads, flags or moves mail.
"""
from __future__ import annotations

import html
import json
import mimetypes
import re
import smtplib
import sqlite3
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from .. import tracker
from . import mail_alerts, outreach, reviewer

SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
RULE = reviewer.RULE                                   # 60 dashes: app notes above, the message below
CLOSINGS = ("Best regards,", "Warm regards,")          # the drafter's closings (outreach.draft)
THREAD_KINDS = ("followup", "thank-you")               # replies in an existing conversation
VALID_EMAIL = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")
NO_SIGNATURE_NOTE = ("NOTE: no email_signature in data/outreach.yaml, so the draft's own short signature "
                     "was used")


@dataclass
class SendResult:
    sent: bool
    reason: str


def text_hash(path: Path) -> str:
    """Hash of the draft file: the same hash the Reviewer stores, so 'reviewed' and 'sent' mean the same text."""
    return reviewer.file_hash(path)


def _split_text(text: str) -> tuple[dict[str, str], str]:
    """({'To': ..., 'Subject': ...} from the note lines, message text below the rule)."""
    head, sep, body = text.partition(RULE)
    fields = {}
    for ln in head.splitlines():
        for key in ("To", "Subject"):
            if ln.startswith(f"{key}: ") and key not in fields:
                fields[key] = ln[len(key) + 2:].strip()
    return fields, body.strip("\n") if sep else ""


def _with_signature(body: str, signature: str) -> str:
    """Body with everything after the last closing line replaced by `signature` (unchanged if no signature)."""
    signature = (signature or "").strip("\n")
    lines = body.rstrip().splitlines()
    at = max((i for i, ln in enumerate(lines) if ln.strip() in CLOSINGS), default=None)
    if not signature or at is None:
        return body.rstrip() + "\n"
    return "\n".join(lines[:at + 1] + [signature]) + "\n"


def _html_body(body: str, signature_html: str) -> str:
    """HTML part: the draft text escaped (<p> per blank-line block, <br> per line) up to and including the
    closing line, then signature_html inserted as-is (it replaces the draft's short signature)."""
    lines = body.rstrip().splitlines()
    at = max((i for i, ln in enumerate(lines) if ln.strip() in CLOSINGS), default=None)
    if at is not None:
        lines = lines[:at + 1]
    blocks, cur = [], []
    for ln in lines + [""]:
        if ln.strip():
            cur.append(html.escape(ln.rstrip()))
        elif cur:
            blocks.append("<p>" + "<br>\n".join(cur) + "</p>")
            cur = []
    return ("<!DOCTYPE html>\n<html><body>\n" + "\n".join(blocks) + "\n" + signature_html.strip()
            + "\n</body></html>\n")


def build_message(draft_path: Path, sender: str, signature: str, *, signature_html: str = "",
                  reply_to: list[str] | tuple = (), bcc: str = "", text: str | None = None,
                  attachments: list[Path] | tuple = ()) -> EmailMessage:
    """The email for a draft: To/Subject from its header, body = text below the rule, your signature at the end.
    signature_html: adds an HTML alternative (escaped body + this signature); the plain part is unchanged.
    reply_to / bcc: Reply-To and Bcc headers when given (smtplib sends to Bcc and drops that header).
    text: the draft's already-read text, so a caller that read the file once does not read it again.
    Addresses are used as given: approve_and_send validates them first."""
    if text is None:
        text = Path(draft_path).read_text(encoding="utf-8")
    fields, body = _split_text(text)
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = fields.get("To", "")
    msg["Subject"] = fields.get("Subject", "")
    if reply_to:
        msg["Reply-To"] = ", ".join(a.strip() for a in reply_to)
    if bcc:
        msg["Bcc"] = bcc.strip()
    msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or None)
    msg.set_content(_with_signature(body, signature))
    if (signature_html or "").strip():
        msg.add_alternative(_html_body(body, signature_html), subtype="html")
    for p in attachments:
        kind, _, sub = (mimetypes.guess_type(p.name)[0] or "application/octet-stream").partition("/")
        msg.add_attachment(p.read_bytes(), maintype=kind, subtype=sub, filename=p.name)
    return msg


def _default_sender() -> str:
    from .scout_profile import load_profile
    account = str(load_profile().get("gmail_address") or "").strip()
    return "" if account.endswith("@example.com") else account    # the example profile's placeholder


def _default_signature() -> str:
    try:
        return outreach.load_profile().email_signature
    except outreach.OutreachError:
        return ""


def _profile_or_none():
    try:
        return outreach.load_profile()
    except outreach.OutreachError:
        return None


def _read_signature_html(path_text: str) -> str:
    """The HTML signature file named in data/outreach.yaml (relative to the project root). Raises OSError."""
    path = Path(path_text)
    if not path.is_absolute():
        path = outreach.ROOT / path
    return path.read_text(encoding="utf-8")


def _mark_pick_sent(conn, draft: Path) -> None:
    for pick in conn.execute("SELECT id, draft_path FROM daily_picks WHERE status = 'open' AND draft_path IS NOT NULL"):
        if Path(pick["draft_path"]).resolve() == draft:
            conn.execute("UPDATE daily_picks SET status = 'sent' WHERE id = ?", (pick["id"],))


def approve_and_send(conn, draft_path: Path, *, today: date, smtp_factory=None, password_fn=None,
                     sender: str | None = None, signature: str | None = None,
                     signature_html: str | None = None, reply_to: list[str] | None = None,
                     bcc: str | None = None, expected_hash: str | None = None,
                     attachments: list[Path] | tuple = ()) -> SendResult:
    """Send ONE approved draft, after the owner's click. Any failed check: nothing is sent and the reason is returned.
    sender/signature default to gmail_address (data/scout.yaml) and email_signature (data/outreach.yaml);
    signature_html / reply_to / bcc default to data/outreach.yaml (email_signature_html file, reply_to, bcc).
    An invalid configured address or a missing signature file: nothing is sent.
    expected_hash: hash of the text the page showed her; if the file differs now, nothing is sent.
    attachments: files that go along; when one is missing, nothing is sent.
    The file is read ONCE: the review check, the To: check and the message all use those same bytes."""
    import hashlib
    draft = Path(draft_path).resolve()
    try:
        data = draft.read_bytes()
    except OSError:
        return SendResult(False, f"draft not found: {draft.name}")
    h = hashlib.sha256(data).hexdigest()              # the same hash reviewer.file_hash stores
    if expected_hash is not None and expected_hash != h:
        return SendResult(False, "draft changed since you looked: reload")
    if conn.execute("SELECT 1 FROM sends WHERE text_hash = ?", (h,)).fetchone():
        return SendResult(False, "already sent")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return SendResult(False, "draft is not UTF-8 text: make the draft again")

    status = reviewer.status_for_hash(conn, draft, h)
    if status is None:
        return SendResult(False, "edited since review: re-check first")
    if status not in ("pass", "pass_with_ok"):
        return SendResult(False, f"Reviewer verdict is {status}: fix it and re-check first")

    recf = draft.with_suffix(".facts.json")
    try:
        rec = json.loads(recf.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return SendResult(False, "no draft record (.facts.json): make the draft again")
    if rec.get("channel") != "email":
        return SendResult(False, "not an email draft: send it on LinkedIn yourself")
    to = (rec.get("to") or "").strip()
    if not VALID_EMAIL.match(to):
        return SendResult(False, "no valid To: address in the tracker for this person")
    fields, _ = _split_text(text)
    if fields.get("To") != to:
        return SendResult(False, "the To: line was edited and no longer matches the tracker: make the draft again")

    person_id, org_id = rec.get("person_id"), rec.get("org_id")
    chk = tracker.can_contact(conn, org_id, person_id, today, thread=rec.get("kind") in THREAD_KINDS)
    if not chk.ok:
        return SendResult(False, " ".join(chk.reasons))

    sender = _default_sender() if sender is None else sender
    if not VALID_EMAIL.match(sender or ""):
        return SendResult(False, "set gmail_address in data/scout.yaml (the account the app sends from)")
    signature = _default_signature() if signature is None else signature
    profile = None
    if None in (signature_html, reply_to, bcc):
        profile = _profile_or_none()
        if profile is None:      # never send silently without the Reply-To / Bcc she set up
            return SendResult(False, "data/outreach.yaml could not be read: fix it before sending")
    reply_to = list(profile.reply_to if profile else []) if reply_to is None else list(reply_to)
    bcc = (profile.bcc if profile else "") if bcc is None else bcc
    bad = [a for a in [*reply_to, *([bcc] if bcc else [])] if not outreach.valid_email(a)]
    if bad:
        return SendResult(False, "reply_to / bcc in data/outreach.yaml has an address that is not valid: "
                                 "fix it first, nothing sent")
    if signature_html is None:
        signature_html = ""
        if profile and profile.email_signature_html.strip():
            try:
                signature_html = _read_signature_html(profile.email_signature_html.strip())
            except (OSError, UnicodeDecodeError):
                return SendResult(False, "email_signature_html in data/outreach.yaml: file not readable, "
                                         "nothing sent")
    attachments = [Path(p) for p in attachments]
    if gone := [p.name for p in attachments if not p.is_file()]:
        return SendResult(False, f"attachment not found: {', '.join(gone)}")
    msg = build_message(draft, sender, signature, signature_html=signature_html, reply_to=reply_to, bcc=bcc,
                        text=text, attachments=attachments)

    # Claim this text first: the unique hash means a second, simultaneous click cannot send it again.
    try:
        conn.execute("INSERT INTO sends (draft_path, text_hash, person_id, org_id, to_addr, sent_at, message_id, label) "
                     "VALUES (?,?,?,?,?,?,?,'todo')",      # 'todo': network_label adds the Gmail label
                     (str(draft), h, person_id, org_id, to, today.isoformat(), msg["Message-ID"]))
        conn.commit()
    except sqlite3.IntegrityError:
        return SendResult(False, "already sent")

    def unclaim():
        conn.execute("DELETE FROM sends WHERE text_hash = ?", (h,))
        conn.commit()

    password_fn = password_fn or mail_alerts.get_password
    try:
        smtp = (smtp_factory or (lambda: smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30)))()
    except (OSError, smtplib.SMTPException):
        unclaim()
        return SendResult(False, "could not reach Gmail: nothing sent, try again later")
    try:
        try:
            smtp.login(sender, password_fn(sender))    # the password goes straight in; no variable holds it
        except mail_alerts.NoPassword as e:
            unclaim()
            return SendResult(False, str(e))
        except (smtplib.SMTPException, UnicodeError):
            unclaim()                                  # server text is dropped: it could echo what was sent
            return SendResult(False, "Gmail login failed: check the app password")
        try:
            smtp.send_message(msg)
        except (OSError, smtplib.SMTPException):
            unclaim()
            return SendResult(False, "Gmail did not accept the message: nothing recorded, check Sent before retrying")
    finally:
        try:
            smtp.quit()
        except (OSError, smtplib.SMTPException):
            pass

    tracker.record_event(conn, "sent", person_id=person_id, org_id=org_id, at=today,
                         notes=f"sent by app after approval: {draft.name}")
    _mark_pick_sent(conn, draft)
    conn.commit()
    reason = f"sent to {to}"
    if not (signature or "").strip() and not (signature_html or "").strip():
        reason += f". {NO_SIGNATURE_NOTE}"
    return SendResult(True, reason)


# ---------- reply check (read-only) ----------

def reply_from(imap, addresses: list[str], since: date) -> str | None:
    """The first address with an email in the inbox since `since`, or None. Read-only: EXAMINE + SEARCH only."""
    imap.select("INBOX", readonly=True)                # readonly=True sends EXAMINE, never SELECT
    for addr in addresses:
        if not mail_alerts._SAFE_SENDER.match(addr or ""):
            continue                                   # odd characters could change the IMAP command
        typ, data = imap.search(None, "FROM", f'"{addr}"', "SINCE", mail_alerts._imap_date(since))
        if typ == "OK" and any((chunk or b"").split() for chunk in data):
            return addr
    return None


def replies_since(imap, wanted: dict) -> set:
    """The addresses in `wanted` ({address: date}) with at least one inbox email since their own date.
    Read-only like reply_from: EXAMINE + SEARCH only, and odd addresses are skipped (same guard)."""
    imap.select("INBOX", readonly=True)                # readonly=True sends EXAMINE, never SELECT
    found = set()
    for addr, since in wanted.items():
        if not mail_alerts._SAFE_SENDER.fullmatch(addr or ""):   # fullmatch: no trailing newline slips past $
            continue                                   # odd characters could change the IMAP command
        typ, data = imap.search(None, "FROM", f'"{addr}"', "SINCE", mail_alerts._imap_date(since))
        if typ == "OK" and any((chunk or b"").split() for chunk in data):
            found.add(addr)
    return found


def check_replies(addresses: list[str], since: date, *, account: str | None = None, imap_factory=None,
                  password_fn=None) -> str | None:
    """reply_check for chain.next_step: logs in read-only, runs reply_from, logs out."""
    account = _default_sender() if account is None else account
    if not account:
        return None
    imap = (imap_factory or mail_alerts.connect_gmail)()
    try:
        mail_alerts._login(imap, account, password_fn or mail_alerts.get_password)
        return reply_from(imap, addresses, since)
    finally:
        try:
            imap.logout()
        except Exception:                              # logout is best effort
            pass
