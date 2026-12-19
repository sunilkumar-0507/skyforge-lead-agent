"""Daily and weekly summaries, emailed to REPORT_EMAIL."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta

from sqlalchemy import func, select

from skyforge import config, db, notify
from skyforge.sender import bounce_rate, daily_cap


def _events_since(s, kind: str, since) -> int:
    return s.scalar(
        select(func.count()).select_from(db.Event).where(db.Event.kind == kind, db.Event.created_at >= since)
    ) or 0


def daily_text(s) -> str:
    since = db.utcnow() - timedelta(days=1)
    counts = db.stage_counts(s)
    pending = s.scalar(
        select(func.count(func.distinct(db.Message.lead_id))).where(
            db.Message.status == "pending", db.Message.kind == "sequence"
        )
    ) or 0
    nudges = s.scalar(
        select(func.count()).select_from(db.Message).where(db.Message.status == "pending", db.Message.kind == "nudge")
    ) or 0
    hot = s.scalars(
        select(db.Reply).where(
            db.Reply.handled.is_(False), db.Reply.label.in_(["interested", "question", "not_now", "wrong_person"])
        )
    ).all()
    lines = [
        f"{config.settings.business_name} agent, last 24 hours",
        "",
        f"New leads found: {_events_since(s, 'sourced', since)}",
        f"Leads qualified for email: {counts['qualified'] + counts['draft_pending']}",
        f"Leads to contact by hand (no email): {counts['manual']}",
        f"Drafts waiting for your approval: {pending} leads",
        f"Conversation nudges waiting for your approval: {nudges}",
        f"Emails sent: {_events_since(s, 'sent', since)} (today's limit {daily_cap(s)})",
        f"Replies: {_events_since(s, 'reply', since)}, bounces: {_events_since(s, 'bounced', since)}",
        "",
        "Pipeline: " + ", ".join(f"{k} {counts[k]}" for k in ("contacted", "replied", "meeting", "proposal", "won")),
    ]
    if hot:
        lines += ["", "Replies needing you:"]
        lines += [f"- {r.lead.name}: {r.label} ({r.lead.email})" for r in hot]
        if config.settings.public_url:
            lines.append(f"Answer them: {config.settings.public_url}/conversations")
    if db.kv_get(s, "sending_paused") == "1":
        lines += ["", "WARNING: sending is paused because of bounces. Check the dashboard."]
    if config.settings.public_url:
        lines += ["", f"Approve drafts: {config.settings.public_url}/"]
    return "\n".join(lines)


def weekly_text(s) -> str:
    since = db.utcnow() - timedelta(days=7)
    sent_first = s.scalars(
        select(db.Message).where(db.Message.kind == "sequence", db.Message.step == 0, db.Message.sent_at >= since)
    ).all()
    replies = s.scalars(select(db.Reply).where(db.Reply.received_at >= since, db.Reply.label != "bounce")).all()
    by_niche_sent = Counter(m.lead.niche for m in sent_first)
    by_niche_reply = Counter(r.lead.niche for r in replies if r.label != "auto_reply")
    by_country_sent = Counter(m.lead.country for m in sent_first)
    by_country_reply = Counter(r.lead.country for r in replies if r.label != "auto_reply")
    won = s.scalars(select(db.Lead).where(db.Lead.stage == "won", db.Lead.updated_at >= since)).all()
    rate, sample = bounce_rate(s, days=7)
    lines = [
        f"{config.settings.business_name} agent, weekly report",
        "",
        f"First emails sent: {len(sent_first)}",
        f"Replies (excluding auto-replies): {sum(by_niche_reply.values())}",
        f"Bounce rate: {rate:.1%} of {sample}",
        f"Deals won: {len(won)}, value {sum(l.deal_value or 0 for l in won):,.0f}",
        "",
        "Reply rate by niche:",
    ]
    for niche, n in by_niche_sent.most_common():
        lines.append(f"- {niche}: {by_niche_reply[niche]}/{n} ({by_niche_reply[niche] / n:.0%})")
    lines += ["", "Reply rate by country:"]
    for c, n in by_country_sent.most_common():
        lines.append(f"- {c}: {by_country_reply[c]}/{n} ({by_country_reply[c] / n:.0%})")
    def pitched(lead) -> str:
        return (lead.services or [{"service": "general"}])[0]["service"]

    by_service_sent = Counter(pitched(m.lead) for m in sent_first)
    by_service_reply = Counter(pitched(r.lead) for r in replies if r.label != "auto_reply")
    lines += ["", "Reply rate by service pitched:"]
    for sv, n in by_service_sent.most_common():
        lines.append(f"- {sv}: {by_service_reply[sv]}/{n} ({by_service_reply[sv] / n:.0%})")
    lines += ["", "Pipeline now: " + ", ".join(f"{k} {v}" for k, v in db.stage_counts(s).items() if v)]
    return "\n".join(lines)


def send(kind: str = "daily") -> str:
    with db.session() as s:
        text = daily_text(s) if kind == "daily" else weekly_text(s)
    subject = f"{config.settings.business_name} leads: {'daily' if kind == 'daily' else 'weekly'} report"
    notify.send_to_owner(subject, text)
    return text
