"""Send approved emails over SMTP, slowly and safely.

Safety rails:
- daily cap that ramps up week by week (new domains get blocked if they start fast)
- only sends during the recipient's local business hours on weekdays
- skips suppressed addresses and leads that already replied
- pauses everything if the bounce rate goes above MAX_BOUNCE_RATE
"""

from __future__ import annotations

import imaplib
import logging
import random
import smtplib
import time
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Callable
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from skyforge import config, db
from skyforge.drafting import unsubscribe_token

log = logging.getLogger(__name__)

COUNTRY_TZ = {
    "IN": "Asia/Kolkata", "SG": "Asia/Singapore", "MY": "Asia/Kuala_Lumpur", "AE": "Asia/Dubai",
    "GB": "Europe/London", "IE": "Europe/Dublin", "FR": "Europe/Paris", "DE": "Europe/Berlin",
    "NL": "Europe/Amsterdam", "BE": "Europe/Brussels", "ES": "Europe/Madrid", "IT": "Europe/Rome",
    "PT": "Europe/Lisbon", "SE": "Europe/Stockholm", "CH": "Europe/Zurich", "DK": "Europe/Copenhagen", "AU": "Australia/Sydney",
    "NZ": "Pacific/Auckland", "US": "America/New_York", "CA": "America/Toronto",
}


# Countries that span several time zones: send only when it is business hours on both coasts
WIDE_COUNTRIES = {"US": ("America/New_York", "America/Los_Angeles")}


def local_business_hours(country: str, now_utc: datetime | None = None) -> bool:
    now_utc = now_utc or datetime.now(timezone.utc)
    zones = WIDE_COUNTRIES.get(country) or (COUNTRY_TZ.get(country, "UTC"),)
    for zone in zones:
        local = now_utc.astimezone(ZoneInfo(zone))
        if not (local.weekday() < 5 and 9 <= local.hour < 17):
            return False
    return True


def daily_cap(s, today: date | None = None) -> int:
    st = config.settings
    today = today or date.today()
    start_str = st.warmup_start_date or db.kv_get(s, "first_send_date")
    if not start_str:
        return min(st.warmup_start_per_day, st.max_per_day)
    start = date.fromisoformat(start_str)
    weeks = max(0, (today - start).days // 7)
    return min(st.max_per_day, st.warmup_start_per_day + weeks * st.warmup_step_per_week)


def sent_today(s) -> int:
    midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    return s.scalar(select(func.count()).select_from(db.Message).where(db.Message.sent_at >= midnight)) or 0


def bounce_rate(s, days: int = 14) -> tuple[float, int]:
    since = db.utcnow() - timedelta(days=days)
    sent = s.scalar(
        select(func.count()).select_from(db.Message).where(db.Message.sent_at >= since, db.Message.step == 0)
    ) or 0
    bounced = s.scalar(
        select(func.count()).select_from(db.Reply).where(db.Reply.label == "bounce", db.Reply.received_at >= since)
    ) or 0
    return (bounced / sent if sent else 0.0), sent


def build_email(msg: db.Message, lead: db.Lead, thread_id: str = "") -> EmailMessage:
    st = config.settings
    em = EmailMessage()
    em["From"] = formataddr((f"{st.sender_name} from {st.business_name}", st.sender_email))
    em["To"] = lead.email
    em["Subject"] = msg.subject
    em["Date"] = formatdate(localtime=False)
    domain = st.sender_email.split("@")[-1] or None
    em["Message-ID"] = make_msgid(domain=domain)
    unsub = [f"<mailto:{st.sender_email}?subject=unsubscribe>"]
    if st.public_url:
        unsub.insert(0, f"<{st.public_url}/u/{lead.id}/{unsubscribe_token(lead.id)}>")
        em["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    em["List-Unsubscribe"] = ", ".join(unsub)
    if thread_id:
        em["In-Reply-To"] = thread_id
        em["References"] = thread_id
    em.set_content(msg.body)
    return em


def smtp_send(em: EmailMessage) -> None:
    st = config.settings
    if st.smtp_port == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(st.smtp_host, st.smtp_port, timeout=30)
    else:
        server = smtplib.SMTP(st.smtp_host, st.smtp_port, timeout=30)
        server.starttls()
    with server:
        server.login(st.mail_username or st.sender_email, st.mail_password)
        server.send_message(em)


real_smtp_send = smtp_send  # lets the dashboard tell a test double from the real sender


def save_to_sent_folder(em: EmailMessage) -> None:
    """Best effort: keep a copy in the mailbox's Sent folder so you can see it in Zoho."""
    st = config.settings
    try:
        with imaplib.IMAP4_SSL(st.imap_host, st.imap_port) as box:
            box.login(st.mail_username or st.sender_email, st.mail_password)
            box.append("Sent", "\\Seen", imaplib.Time2Internaldate(time.time()), em.as_bytes())
    except Exception as exc:
        log.info("Could not save copy to Sent: %s", exc)


def due_messages(s, now: datetime) -> list[db.Message]:
    rows = s.scalars(
        select(db.Message)
        .join(db.Lead)
        .where(db.Message.status == "approved")
        .where(
            ((db.Message.kind == "sequence") & db.Lead.stage.in_(["approved", "contacted"]))
            | ((db.Message.kind == "nudge") & db.Lead.stage.in_(["replied", "meeting", "proposal"]))
        )
        .order_by(db.Message.step.desc(), db.Message.created_at)
    ).all()
    out = []
    for m in rows:
        if m.step == 0 or m.kind == "nudge" or (m.scheduled_for and m.scheduled_for <= now):
            out.append(m)
    return out


def run(
    send: Callable[[EmailMessage], None] = smtp_send,
    sleep: Callable[[float], None] = time.sleep,
    now_utc: datetime | None = None,
    copy_to_sent: bool = True,
) -> int:
    st = config.settings
    if not (st.sender_email and st.mail_password) and send is smtp_send:
        log.warning("Mailbox not configured; skipping send")
        return 0
    now_utc = now_utc or datetime.now(timezone.utc)
    now = now_utc.replace(tzinfo=None)
    count = 0
    with db.session() as s:
        if db.kv_get(s, "sending_paused") == "1":
            log.warning("Sending is paused (bounce guard). Resume from the dashboard.")
            return 0
        rate, sample = bounce_rate(s)
        if sample >= 20 and rate > st.max_bounce_rate:
            db.kv_set(s, "sending_paused", "1")
            db.log(s, "sending_paused", f"bounce rate {rate:.0%} over last {sample} sends")
            return 0
        remaining = min(daily_cap(s) - sent_today(s), st.max_per_run)
        for msg in due_messages(s, now):
            if remaining <= 0:
                break
            lead = msg.lead
            if db.is_suppressed(s, lead.email):
                msg.status = "cancelled"
                continue
            if not local_business_hours(lead.country, now_utc):
                continue
            first = next((m for m in lead.messages if m.kind == "sequence" and m.step == 0), None)
            if msg.step > 0 and (not first or first.status != "sent"):
                continue
            if msg.kind == "nudge":
                from skyforge.followup import build_threaded

                em = build_threaded(msg, lead)
            else:
                em = build_email(msg, lead, thread_id=first.message_id_header if msg.step > 0 and first else "")
            if count:
                sleep(random.uniform(st.min_gap_seconds, st.min_gap_seconds * 2))
            try:
                send(em)
            except Exception as exc:
                msg.status = "failed"
                msg.error = str(exc)[:500]
                db.log(s, "send_failed", str(exc)[:300], lead)
                s.commit()
                continue
            if copy_to_sent and send is smtp_send:
                save_to_sent_folder(em)
            msg.status = "sent"
            msg.sent_at = now
            msg.message_id_header = em["Message-ID"]
            if msg.kind == "sequence" and msg.step == 0:
                lead.stage = "contacted"
                for later in lead.messages:
                    if later.step > 0 and later.step <= len(st.followup_days):
                        later.scheduled_for = now + timedelta(days=st.followup_days[later.step - 1])
                if not db.kv_get(s, "first_send_date"):
                    db.kv_set(s, "first_send_date", date.today().isoformat())
            lead.last_contacted_at = now
            db.log(s, "sent", f"step {msg.step}: {msg.subject}", lead)
            s.commit()
            count += 1
            remaining -= 1
    log.info("Sent %s emails", count)
    return count
