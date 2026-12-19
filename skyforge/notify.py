"""Emails to you (Sunil): hot-lead alerts and reports."""

from __future__ import annotations

import logging
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from skyforge import config

log = logging.getLogger(__name__)

# Tests replace this to capture outgoing mail
outbox: list[EmailMessage] | None = None


def send_to_owner(subject: str, text: str, html: str | None = None) -> bool:
    st = config.settings
    if not st.report_email:
        log.info("REPORT_EMAIL not set; would have sent: %s", subject)
        return False
    em = EmailMessage()
    em["From"] = formataddr((f"{st.business_name} agent", st.sender_email))
    em["To"] = st.report_email
    em["Subject"] = subject
    em["Date"] = formatdate()
    em["Message-ID"] = make_msgid()
    em.set_content(text)
    if html:
        em.add_alternative(html, subtype="html")
    if outbox is not None:
        outbox.append(em)
        return True
    from skyforge.sender import smtp_send  # local import avoids a cycle

    try:
        smtp_send(em)
        return True
    except Exception as exc:
        log.warning("Could not email the owner: %s", exc)
        return False


def hot_lead(lead, reply, summary: str) -> None:
    st = config.settings
    link = f"{st.public_url}/leads/{lead.id}" if st.public_url else f"lead #{lead.id} on the dashboard"
    text = (
        f"{lead.name} ({lead.city}, {lead.country}) replied: {reply.label}.\n"
        f"{summary}\n\nTheir message:\n{reply.body}\n\n"
        f"Suggested reply:\n{reply.suggested_reply or '(none)'}\n\nOpen: {link}\n"
        f"Edit and send the reply from the dashboard (it threads under their email), "
        f"or reply from your outreach mailbox ({st.sender_email})."
    )
    send_to_owner(f"Hot lead: {lead.name} replied ({reply.label})", text)
