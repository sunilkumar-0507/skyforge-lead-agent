"""Keep conversations going after a lead replies.

- Drafts an answer to every reply that needs one (shown on the dashboard to edit and send).
- Sends that answer from the dashboard, threaded under their email.
- If they go quiet after our answer, drafts a nudge after NUDGE_DAYS (for approval).
- If they said "not now", drafts a friendly check-in after CHECKIN_DAYS (for approval).

Nothing in a conversation is sent without you approving it on the dashboard.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Callable

from sqlalchemy import select

from skyforge import config, db, llm, services

log = logging.getLogger(__name__)

# Reply labels that get a drafted answer
ANSWER_LABELS = {"interested", "question", "not_now", "wrong_person"}
# Pipeline stages where a conversation is still open
CONVERSATION_STAGES = ["replied", "meeting", "proposal"]
CONVERSATION_STEP = -1  # conversation emails sit outside the cold sequence's step numbers

TEXT_SCHEMA = {
    "type": "object",
    "properties": {"body": {"type": "string"}},
    "required": ["body"],
    "additionalProperties": False,
}


def _persona() -> str:
    st = config.settings
    return (
        f"You write emails for {st.sender_name} of {st.business_name}, a freelancer who builds "
        f"{st.services_pitch}. Plain text, warm, brief, like one busy person to another. "
        "Never invent prices, clients, results or availability you were not told. If they ask about "
        "price, say it depends on scope and offer a short call to give a quote. No signature."
    )


def transcript(lead: db.Lead, limit: int = 6) -> str:
    """The conversation so far, oldest first, for Claude to read."""
    items: list[tuple[datetime, str]] = []
    for m in lead.messages:
        if m.status == "sent" and m.sent_at:
            items.append((m.sent_at, f"US ({m.sent_at:%d %b}):\n{_strip_footer(m.body)}"))
    for r in lead.replies:
        if r.label not in ("bounce", "auto_reply") and r.body:
            items.append((r.received_at, f"THEM ({r.received_at:%d %b}):\n{r.body}"))
    items.sort(key=lambda x: x[0])
    return "\n\n".join(text for _, text in items[-limit:])


def _strip_footer(body: str) -> str:
    st = config.settings
    marker = f"\n\n{st.sender_name}\n"
    return body.split(marker)[0] if marker in body else body


def _service_note(lead: db.Lead) -> str:
    matches = lead.services or []
    return "Services that fit them:\n" + services.describe(matches) if matches else ""


def draft_answer(lead: db.Lead, reply: db.Reply) -> str:
    guidance = {
        "interested": "They are interested. Thank them and propose a 10 to 15 minute call; ask which day suits them.",
        "question": "Answer their question honestly from what you know; if you cannot, offer to cover it on a short call.",
        "not_now": "They said not now. Thank them, keep it to two or three sentences, and ask if it is fine to check back in a couple of months.",
        "wrong_person": "They are not the right person. Thank them and politely ask who handles their website or marketing.",
    }[reply.label]
    data = llm.ask_json(
        model=config.settings.draft_model,
        system=_persona() + " Under 90 words.",
        prompt=f"Lead: {lead.name} ({lead.category or lead.niche}, {lead.city}, {lead.country})\n"
        f"{_service_note(lead)}\n\nConversation so far:\n{transcript(lead)}\n\n{guidance}\nWrite our reply.",
        schema=TEXT_SCHEMA,
        effort="medium",
    )
    return data["body"].strip()


def draft_nudge(lead: db.Lead, reason: str) -> str:
    guidance = {
        "quiet": "They replied earlier but have not answered our last email. Write a short, friendly nudge "
        "(25 to 50 words) that adds one useful thought and makes replying easy. No guilt-tripping.",
        "checkin": "Some time ago they said not now. Write a short check-in (30 to 60 words) asking whether now "
        "is a better time, with one specific idea for their business. Easy to say no to.",
    }[reason]
    data = llm.ask_json(
        model=config.settings.draft_model,
        system=_persona(),
        prompt=f"Lead: {lead.name} ({lead.category or lead.niche}, {lead.city}, {lead.country})\n"
        f"{_service_note(lead)}\n\nConversation so far:\n{transcript(lead)}\n\n{guidance}",
        schema=TEXT_SCHEMA,
        effort="medium",
    )
    return data["body"].strip()


def signature() -> str:
    st = config.settings
    return f"\n\n{st.sender_name}\n{st.business_name}" + (f" · {st.business_website}" if st.business_website else "")


def thread_subject(lead: db.Lead, reply: db.Reply | None = None) -> str:
    subject = (reply.subject if reply and reply.subject else "") or next(
        (m.subject for m in lead.messages if m.kind == "sequence" and m.step == 0), "hello"
    )
    return subject if subject.lower().startswith("re:") else "Re: " + subject


def thread_ids(lead: db.Lead) -> list[str]:
    """Message-IDs of the whole conversation, oldest first, for the References header."""
    items: list[tuple[datetime, str]] = []
    for m in lead.messages:
        if m.message_id_header and m.sent_at:
            items.append((m.sent_at, m.message_id_header))
    for r in lead.replies:
        if r.message_id_header:
            items.append((r.received_at, r.message_id_header))
    items.sort(key=lambda x: x[0])
    return [mid for _, mid in items]


def build_threaded(msg: db.Message, lead: db.Lead) -> EmailMessage:
    from skyforge.sender import build_email

    em = build_email(msg, lead)
    ids = thread_ids(lead)
    if ids:
        em["In-Reply-To"] = ids[-1]
        em["References"] = " ".join(ids[-10:])
    return em


def send_reply(
    s,
    reply: db.Reply,
    body: str,
    subject: str = "",
    send: Callable[[EmailMessage], None] | None = None,
    now: datetime | None = None,
) -> db.Message:
    """Send our answer to `reply` right away (you approved it by pressing Send)."""
    from skyforge import sender

    lead = reply.lead
    if db.is_suppressed(s, lead.email):
        raise ValueError("This address is on the do-not-contact list")
    now = now or db.utcnow()
    msg = db.Message(
        lead_id=lead.id,
        step=CONVERSATION_STEP,
        kind="reply",
        subject=(subject.strip() or thread_subject(lead, reply)),
        body=body.strip() + signature(),
        status="approved",
    )
    s.add(msg)
    s.flush()
    s.refresh(lead)
    em = build_threaded(msg, lead)
    send_fn = send or sender.smtp_send
    send_fn(em)
    if send_fn is sender.real_smtp_send:
        sender.save_to_sent_folder(em)
    msg.status, msg.sent_at, msg.message_id_header = "sent", now, em["Message-ID"]
    reply.handled = True
    reply.suggested_reply = body.strip()
    lead.last_contacted_at = now
    db.log(s, "reply_sent", msg.subject, lead)
    return msg


def _has_open_nudge(lead: db.Lead) -> bool:
    return any(m.kind == "nudge" and m.status in ("pending", "approved") for m in lead.messages)


def nudge_reason(lead: db.Lead, now: datetime) -> str | None:
    """Decide whether this conversation needs a nudge drafted now."""
    st = config.settings
    if _has_open_nudge(lead):
        return None
    inbound = [r for r in lead.replies if r.label not in ("bounce", "auto_reply")]
    last_in = max(inbound, key=lambda r: r.received_at, default=None)
    outbound = [m for m in lead.messages if m.kind in ("reply", "nudge") and m.status == "sent" and m.sent_at]
    last_out = max(outbound, key=lambda m: m.sent_at, default=None)

    if last_in and last_in.label == "not_now" and (not last_out or last_out.sent_at <= last_in.received_at
                                                   or _only_ack_since(lead, last_in)):
        if now - last_in.received_at >= timedelta(days=st.checkin_days) and not _checkin_sent(lead, last_in):
            return "checkin"
        return None

    if last_out and (not last_in or last_out.sent_at > last_in.received_at):
        since = last_in.received_at if last_in else datetime.min
        nudges_sent = sum(1 for m in outbound if m.kind == "nudge" and m.sent_at > since)
        if nudges_sent < len(st.nudge_days) and now - last_out.sent_at >= timedelta(days=st.nudge_days[nudges_sent]):
            return "quiet"
    return None


def _only_ack_since(lead: db.Lead, last_in: db.Reply) -> bool:
    """After a "not now", our polite acknowledgement does not start the quiet-nudge clock."""
    return all(
        m.kind == "reply" for m in lead.messages if m.status == "sent" and m.sent_at and m.sent_at > last_in.received_at
    )


def _checkin_sent(lead: db.Lead, last_in: db.Reply) -> bool:
    return any(
        m.kind == "nudge" and m.status == "sent" and m.sent_at and m.sent_at > last_in.received_at
        for m in lead.messages
    )


def run(now: datetime | None = None, limit: int = 10) -> dict[str, int]:
    """Draft answers that are missing and nudges that are due. Returns counts."""
    now = now or db.utcnow()
    counts = {"answers": 0, "nudges": 0}
    with db.session() as s:
        # 1. Replies still waiting for a drafted answer (e.g. drafting failed earlier)
        waiting = s.scalars(
            select(db.Reply).where(
                db.Reply.handled.is_(False), db.Reply.label.in_(ANSWER_LABELS), db.Reply.suggested_reply == ""
            )
        ).all()
        for reply in waiting[:limit]:
            try:
                reply.suggested_reply = draft_answer(reply.lead, reply)
                counts["answers"] += 1
                s.commit()
            except Exception as exc:
                log.warning("Could not draft an answer for reply %s: %s", reply.id, exc)

        # 2. Nudges for quiet conversations and check-ins after "not now"
        from skyforge.drafting import footer

        leads = s.scalars(select(db.Lead).where(db.Lead.stage.in_(CONVERSATION_STAGES))).all()
        for lead in leads:
            if counts["nudges"] >= limit:
                break
            if db.is_suppressed(s, lead.email):
                continue
            reason = nudge_reason(lead, now)
            if not reason:
                continue
            try:
                body = draft_nudge(lead, reason)
            except Exception as exc:
                log.warning("Could not draft a nudge for lead %s: %s", lead.id, exc)
                continue
            s.add(
                db.Message(
                    lead_id=lead.id,
                    step=CONVERSATION_STEP,
                    kind="nudge",
                    subject=thread_subject(lead, max(lead.replies, key=lambda r: r.received_at, default=None)),
                    body=body + footer(lead),
                    status="pending",
                )
            )
            db.log(s, "nudge_drafted", reason, lead)
            s.commit()
            counts["nudges"] += 1
    log.info("Conversations: %s", counts)
    return counts
