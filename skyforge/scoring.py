"""Score audited leads from 0 to 85 with simple, explainable rules."""

from __future__ import annotations

import logging

from sqlalchemy import select

from skyforge import config, db, services
from skyforge.audit import is_free_mail

log = logging.getLogger(__name__)

# EU + EEA + UK: business email to a personal (free-mail) address is treated like
# consumer marketing under GDPR / UK PECR, so those leads are not emailed.
EU_UK = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV",
    "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "IS", "LI", "NO", "GB",
}
# Canada's CASL is strict about cold email; excluded unless you add it to allowed_countries
DEFAULT_EXCLUDED = {"CA"}


def usable_email(lead: db.Lead) -> bool:
    if not lead.email:
        return False
    if lead.country in EU_UK and is_free_mail(lead.email):
        return False
    return True


def score_lead(lead: db.Lead, priority_niches: set[str], allowed_countries: set[str]) -> tuple[int, list[str]]:
    audit = lead.audit or {}
    status = audit.get("status")
    points = 0
    reasons: list[str] = []

    # 1. Gap in web presence (max 35)
    if status in ("no_website", "social_only"):
        points += 35
        reasons.append("+35 no real website")
    elif status in ("unreachable", "broken"):
        points += 30
        reasons.append("+30 website down or broken")
    else:
        found = len(audit.get("problems", []))
        gap = min(25, 10 * found)
        if gap:
            points += gap
            reasons.append(f"+{gap} website has {found} problem(s)")

    # 2. Active, real business (max 15)
    if lead.review_count >= 20:
        points += 15
        reasons.append(f"+15 active business ({lead.review_count} reviews)")
    elif lead.review_count >= 5:
        points += 8
        reasons.append(f"+8 some reviews ({lead.review_count})")

    # 3. Contactable by email (max 15)
    if usable_email(lead):
        pts = 10 if is_free_mail(lead.email) else 15
        points += pts
        reasons.append(f"+{pts} email found")

    # 4. Niche you are strong in (10)
    if lead.niche.lower() in priority_niches:
        points += 10
        reasons.append("+10 priority niche")

    # 5. Country you serve (10)
    if not allowed_countries or lead.country in allowed_countries:
        points += 10
        reasons.append("+10 target country")

    return points, reasons


def run() -> dict[str, int]:
    st = config.settings
    targets = st.targets()
    priority = {n.lower() for n in targets.get("priority_niches", [])}
    allowed = {c.upper() for c in targets.get("allowed_countries", [])}
    excluded = {c.upper() for c in targets.get("excluded_countries", list(DEFAULT_EXCLUDED))} - allowed
    preferred = {
        (t.get("niche") or t.get("query", "")).lower(): list(t.get("services", []))
        for t in targets.get("search", [])
    }
    result = {"qualified": 0, "manual": 0, "disqualified": 0}
    with db.session() as s:
        leads = s.scalars(select(db.Lead).where(db.Lead.stage == "audited")).all()
        for lead in leads:
            pts, reasons = score_lead(lead, priority, allowed)
            lead.score, lead.score_reasons = pts, reasons
            lead.services = services.match_services(lead, preferred.get(lead.niche.lower()))
            if lead.business_status and lead.business_status != "OPERATIONAL":
                lead.stage, why = "disqualified", "business not operational"
            elif lead.country in excluded:
                lead.stage, why = "disqualified", f"country {lead.country} excluded"
            elif lead.email and db.is_suppressed(s, lead.email):
                lead.stage, why = "disqualified", "email is on the suppression list"
            elif pts >= st.min_score and usable_email(lead):
                lead.stage, why = "qualified", f"score {pts}"
            elif pts + 15 >= st.min_score and not usable_email(lead):
                lead.stage, why = "manual", f"score {pts}, no usable email"
            else:
                lead.stage, why = "disqualified", f"score {pts}"
            result[lead.stage] += 1
            db.log(s, "scored", why, lead)
    log.info("Scoring: %s", result)
    return result
