"""Read replies and bounces from the mailbox, label them, and update the pipeline."""

from __future__ import annotations

import email
import imaplib
import logging
import re
from email.message import Message as RawEmail
from email.policy import default as default_policy
from email.utils import parseaddr

from bs4 import BeautifulSoup
from sqlalchemy import select

from skyforge import config, db, llm, notify

log = logging.getLogger(__name__)

LABELS = ["interested", "question", "not_now", "not_interested", "unsubscribe", "wrong_person", "auto_reply"]

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "enum": LABELS},
        "summary": {"type": "string", "description": "One sentence: what they said"},
    },
    "required": ["label", "summary"],
    "additionalProperties": False,
}
REPLY_SCHEMA = {
    "type": "object",
    "properties": {"reply": {"type": "string"}},
    "required": ["reply"],
    "additionalProperties": False,
}


def plain_text(msg: RawEmail) -> str:
    part = msg.get_body(preferencelist=("plain", "html")) if hasattr(msg, "get_body") else None
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = BeautifulSoup(text, "html.parser").get_text("\n")
    return text


def strip_quoted(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if line.startswith(">") or re.match(r"^On .+ wrote:\s*$", line.strip()):
            break
        if re.match(r"^-{2,}\s*Original Message", line.strip(), re.I):
            break
        lines.append(line)
    return "\n".join(lines).strip()[:4000]


def is_bounce(msg: RawEmail) -> bool:
    sender = parseaddr(msg.get("From", ""))[1].lower()
    return (
        sender.startswith(("mailer-daemon", "postmaster"))
        or msg.get_content_type() == "multipart/report"
        or "delivery status notification" in (msg.get("Subject", "") or "").lower()
        or "undeliverable" in (msg.get("Subject", "") or "").lower()
    )


def bounced_recipient(msg: RawEmail, known: list[str]) -> str:
    raw = msg.as_string().lower()
    m = re.search(r"final-recipient:\s*rfc822;\s*([^\s<>]+)", raw)
    if m:
        return m.group(1).strip()
    for addr in known:
        if addr and addr.lower() in raw:
            return addr.lower()
    return ""


def classify(lead: db.Lead, body: str) -> dict:
    return llm.ask_json(
        model=config.settings.classify_model,
        system="You label replies to a cold sales email from a freelance web and software developer.",
        prompt=f"Lead: {lead.name}\nTheir reply:\n\"\"\"\n{body}\n\"\"\"\nPick the single best label.",
        schema=CLASSIFY_SCHEMA,
        effort="low",
        max_tokens=1000,
    )


def suggest_reply(lead: db.Lead, body: str) -> str:
    st = config.settings
    first = next((m for m in lead.messages if m.step == 0), None)
    data = llm.ask_json(
        model=st.draft_model,
        system=(
            f"You draft replies for {st.sender_name} of {st.business_name}, who builds {st.services_pitch}. "
            "Be warm, brief (under 90 words) and move toward a short call. Never invent prices, clients or "
            "results; if they ask about price, say it depends on scope and offer a quick call to quote. "
            "No signature."
        ),
        prompt=f"Our first email:\n{first.body if first else ''}\n\nTheir reply:\n{body}\n\nDraft our reply.",
        schema=REPLY_SCHEMA,
        effort="medium",
    )
    return data["reply"]


def find_lead(s, msg: RawEmail) -> db.Lead | None:
    sender = parseaddr(msg.get("From", ""))[1].lower()
    if sender:
        lead = s.scalar(select(db.Lead).where(db.Lead.email == sender))
        if lead:
            return lead
    for header in ("In-Reply-To", "References"):
        for mid in re.findall(r"<[^>]+>", msg.get(header, "") or ""):
            m = s.scalar(select(db.Message).where(db.Message.message_id_header == mid))
            if m:
                return m.lead
    return None


def cancel_followups(lead: db.Lead) -> None:
    for m in lead.messages:
        if m.status in ("pending", "approved"):
            m.status = "cancelled"


def handle(s, raw: bytes, uid: str) -> str | None:
    """Process one email. Returns the label applied, or None if it was not about a lead."""
    msg = email.message_from_bytes(raw, policy=default_policy)
    if is_bounce(msg):
        known = [e for (e,) in s.execute(select(db.Lead.email).where(db.Lead.stage.in_(db.OPEN_STAGES)))]
        addr = bounced_recipient(msg, known)
        lead = s.scalar(select(db.Lead).where(db.Lead.email == addr)) if addr else None
        if not lead:
            return None
        s.add(db.Reply(lead_id=lead.id, from_addr=addr, subject=msg.get("Subject", ""), label="bounce", imap_uid=uid, handled=True))
        db.suppress(s, addr, "bounce")
        cancel_followups(lead)
        lead.stage = "bounced"
        db.log(s, "bounced", addr, lead)
        return "bounce"

    lead = find_lead(s, msg)
    if not lead:
        return None
    body = strip_quoted(plain_text(msg))
    if body.strip().lower() in ("unsubscribe", "stop", "remove", "no thanks", "no thank you") or (
        (msg.get("Subject", "") or "").strip().lower() == "unsubscribe"
    ):
        result = {"label": "unsubscribe", "summary": "asked not to be contacted"}
    else:
        result = classify(lead, body)
    label = result["label"]
    reply = db.Reply(
        lead_id=lead.id,
        from_addr=parseaddr(msg.get("From", ""))[1].lower(),
        subject=msg.get("Subject", "") or "",
        body=body,
        label=label,
        imap_uid=uid,
    )
    s.add(reply)
    if label == "auto_reply":
        reply.handled = True
    elif label in ("unsubscribe", "not_interested"):
        db.suppress(s, lead.email, label)
        cancel_followups(lead)
        lead.stage = "unsubscribed" if label == "unsubscribe" else "lost"
        reply.handled = True
    else:
        cancel_followups(lead)
        if lead.stage in ("contacted", "approved"):
            lead.stage = "replied"
        if label in ("interested", "question"):
            try:
                reply.suggested_reply = suggest_reply(lead, body)
            except Exception as exc:
                log.warning("Could not draft suggested reply: %s", exc)
            notify.hot_lead(lead, reply, result.get("summary", ""))
    db.log(s, "reply", f"{label}: {result.get('summary', '')}", lead)
    return label


def run() -> dict[str, int]:
    st = config.settings
    if not (st.imap_host and st.mail_password):
        log.warning("Mailbox not configured; skipping inbox check")
        return {}
    counts: dict[str, int] = {}
    with db.session() as s, imaplib.IMAP4_SSL(st.imap_host, st.imap_port) as box:
        box.login(st.mail_username or st.sender_email, st.mail_password)
        box.select("INBOX", readonly=True)
        last = int(db.kv_get(s, "imap_last_uid", "0") or 0)
        typ, data = box.uid("search", None, f"UID {last + 1}:*")
        uids = [u for u in (data[0] or b"").split() if int(u) > last]
        for uid in uids:
            typ, parts = box.uid("fetch", uid, "(RFC822)")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if raw:
                try:
                    label = handle(s, raw, uid.decode())
                except Exception:
                    log.exception("Failed to process email uid %s", uid)
                    label = "error"
                if label:
                    counts[label] = counts.get(label, 0) + 1
            db.kv_set(s, "imap_last_uid", uid.decode())
            s.commit()
    log.info("Inbox: %s", counts)
    return counts
