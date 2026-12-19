"""Write a personal first email plus follow-ups for each qualified lead."""

from __future__ import annotations

import hashlib
import hmac
import logging

from sqlalchemy import func, select

from skyforge import config, db, llm, services

log = logging.getLogger(__name__)

SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string", "description": "Short, lowercase-friendly subject, max 7 words"},
        "first_email": {"type": "string", "description": "Body of the first email, starting with a greeting, no signature"},
        "followups": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Follow-up bodies in send order, no signature",
        },
    },
    "required": ["subject", "first_email", "followups"],
    "additionalProperties": False,
}


def system_prompt() -> str:
    st = config.settings
    return f"""You write short cold emails for {st.sender_name}, a freelancer who runs {st.business_name}
and builds {st.services_pitch}.

Rules:
- Plain text, friendly and direct, like one busy person writing to another. No hype, no emojis.
- First email: 60 to 110 words. Greet the business by name. Open with ONE specific, verifiable
  observation from the facts given (for example, many good reviews but no website). Say in one
  sentence how {st.business_name} would fix it and why that matters to their customers.
  Pitch ONE service only: the first one under "Services that fit" (the others can appear in
  follow-ups as a new angle). Explain it in plain words a shop owner would use, not jargon.
  End with one small ask: a free quick mockup or a 10-minute call.
- Never invent facts, clients, results, numbers or prices. Do not mention prices or a portfolio.
- No links, no attachments, no signature, no unsubscribe line (they are added automatically).
- Follow-ups: each 25 to 60 words, a new angle each time, never guilt-tripping.
  The last follow-up politely closes the loop and says you will not email again.
- Write in English. Match the spelling of the lead's country (British spelling for GB, SG, IN)."""


def lead_facts(lead: db.Lead) -> str:
    audit = lead.audit or {}
    problems = audit.get("problems") or []
    lines = [
        f"Business: {lead.name}",
        f"Type: {lead.category or lead.niche}",
        f"Location: {lead.city}, {lead.country}",
        f"Google rating: {lead.rating or 'n/a'} from {lead.review_count} reviews",
        f"Website: {audit.get('url') or lead.website or 'none'}",
        "What we found: " + ("; ".join(problems) if problems else "site works but could be improved"),
    ]
    if audit.get("title"):
        lines.append(f"Their site title: {audit['title']}")
    lines.append("Services that fit, best first:\n" + services.describe(lead.services or []))
    return "\n".join(lines)


def unsubscribe_token(lead_id: int) -> str:
    return hmac.new(config.settings.secret_key.encode(), str(lead_id).encode(), hashlib.sha256).hexdigest()[:24]


def footer(lead: db.Lead) -> str:
    st = config.settings
    parts = [f"\n\n{st.sender_name}", st.business_name + (f" · {st.business_website}" if st.business_website else "")]
    if st.sender_address:
        parts.append(st.sender_address)
    opt_out = 'If this isn\'t relevant, just reply "no thanks" and I won\'t contact you again.'
    if st.public_url:
        opt_out += f"\nUnsubscribe: {st.public_url}/u/{lead.id}/{unsubscribe_token(lead.id)}"
    parts.append("\n" + opt_out)
    return "\n".join(parts)


def draft_for_lead(lead: db.Lead) -> dict:
    n = len(config.settings.followup_days)
    prompt = (
        f"Write the first email and exactly {n} follow-ups for this lead.\n\n{lead_facts(lead)}"
    )
    data = llm.ask_json(
        model=config.settings.draft_model,
        system=system_prompt(),
        prompt=prompt,
        schema=SCHEMA,
        effort="medium",
    )
    data["followups"] = list(data.get("followups", []))[:n]
    return data


def run(limit: int | None = None) -> int:
    st = config.settings
    limit = limit or st.drafts_per_run
    made = 0
    with db.session() as s:
        # Keep the approval queue about two days of sending deep, so drafts stay fresh and cheap
        from skyforge.sender import daily_cap

        backlog = s.scalar(
            select(func.count()).select_from(db.Lead).where(db.Lead.stage.in_(["draft_pending", "approved"]))
        ) or 0
        limit = min(limit, max(0, 2 * daily_cap(s) - backlog))
        if limit == 0:
            log.info("Approval queue is full (%s leads); not drafting more", backlog)
            return 0
        leads = s.scalars(
            select(db.Lead).where(db.Lead.stage == "qualified").order_by(db.Lead.score.desc()).limit(limit)
        ).all()
        for lead in leads:
            try:
                data = draft_for_lead(lead)
            except llm.RefusedError as exc:
                lead.stage = "disqualified"
                db.log(s, "draft_refused", str(exc), lead)
                continue
            except Exception as exc:
                log.exception("Drafting failed for lead %s", lead.id)
                db.log(s, "draft_failed", str(exc)[:300], lead)
                continue
            sig = footer(lead)
            s.add(db.Message(lead_id=lead.id, step=0, subject=data["subject"], body=data["first_email"].strip() + sig))
            for i, body in enumerate(data["followups"], start=1):
                s.add(db.Message(lead_id=lead.id, step=i, subject="Re: " + data["subject"], body=body.strip() + sig))
            lead.stage = "draft_pending"
            db.log(s, "drafted", f"{1 + len(data['followups'])} emails", lead)
            s.commit()
            made += 1
    log.info("Drafted sequences for %s leads", made)
    return made
