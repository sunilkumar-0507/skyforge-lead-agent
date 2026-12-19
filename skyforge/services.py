"""Match each lead to the Skyforge digital services it most likely needs.

The match uses only what the agent actually saw (the business type and the website
audit), so every pitch can be traced back to a real, checkable reason.
"""

from __future__ import annotations

# key -> how the service is described to Claude and on the dashboard
CATALOGUE: dict[str, str] = {
    "website": "a fast, modern, mobile-friendly business website",
    "ecommerce": "an online store so customers can browse and buy online",
    "digital_marketing": "digital marketing: Google search visibility (SEO), Google Business profile and social ads",
    "portfolio": "a portfolio website that shows their work and wins clients",
    "booking": "online booking or enquiry forms that turn visitors into appointments",
    "saas": "custom software or a simple web app (CRM, client portal, internal tools) to replace manual work",
}

# Words in the niche or Google category that suggest a service fits this kind of business
NICHE_HINTS: dict[str, tuple[str, ...]] = {
    "ecommerce": (
        "store", "shop", "boutique", "bakery", "florist", "jewel", "clothing", "fashion", "furniture",
        "gift", "cosmetic", "skincare", "handicraft", "pet", "book", "electronics", "wine", "tea", "coffee roaster",
    ),
    "portfolio": (
        "photograph", "architect", "interior", "designer", "artist", "studio", "wedding", "makeup",
        "tattoo", "videograph", "freelance", "consultant", "coach", "agency", "event planner",
    ),
    "booking": (
        "dental", "dentist", "clinic", "salon", "spa", "physio", "gym", "fitness", "yoga", "restaurant",
        "cafe", "hotel", "tutor", "coaching", "doctor", "vet", "barber", "massage", "therapist",
    ),
    "saas": (
        "school", "institute", "academy", "logistics", "transport", "manufactur", "distributor", "wholesale",
        "clinic", "hospital", "real estate", "property", "recruit", "travel agency", "accounting", "law firm",
        "coaching centre", "coaching center", "startup", "software",
    ),
    "digital_marketing": (
        "restaurant", "real estate", "hotel", "salon", "gym", "clinic", "dental", "lawyer", "law firm",
        "travel", "car", "plumb", "electric", "roof", "cleaning", "builder", "contractor",
    ),
}


def _niche_text(lead) -> str:
    return f"{lead.niche} {lead.category}".lower()


def match_services(lead, preferred: list[str] | None = None) -> list[dict]:
    """Return up to 3 services, best first, each as {"service", "why"}.

    `preferred` comes from the lead's [[search]] block in targets.toml and is tried first
    when the audit supports it.
    """
    audit = lead.audit or {}
    status = audit.get("status")
    text = _niche_text(lead)
    out: list[dict] = []

    def add(service: str, why: str) -> None:
        if service in CATALOGUE and all(o["service"] != service for o in out):
            out.append({"service": service, "why": why})

    def niche_fits(service: str) -> bool:
        return any(h in text for h in NICHE_HINTS.get(service, ()))

    # 1. No usable website: the site itself is the first job
    if status in ("no_website", "social_only"):
        if niche_fits("ecommerce"):
            add("ecommerce", "sells products but has no website or online store")
        elif niche_fits("portfolio"):
            add("portfolio", "creative or expert business with no website to show their work")
        add("website", "no website" if status == "no_website" else "only a social media page, no website")
    elif status in ("unreachable", "broken"):
        add("website", "their website is down or showing an error")

    # 2. Website exists but has visible gaps
    elif status == "ok":
        outdated = (
            not audit.get("https")
            or not audit.get("mobile_viewport")
            or (audit.get("pagespeed_mobile") is not None and audit["pagespeed_mobile"] < 50)
        )
        if niche_fits("ecommerce") and not audit.get("has_booking"):
            add("ecommerce", "sells products but customers cannot order online")
        if niche_fits("booking") and not audit.get("has_booking"):
            add("booking", "appointment-based business with no online booking")
        if outdated:
            add("website", "site is slow, insecure or not mobile-friendly")
        if (audit.get("word_count") or 0) < 250 or not audit.get("title"):
            add("digital_marketing", "very little text or no page title, so it is hard to find on Google")

    # 3. Preferences from targets.toml and niche fit fill the rest
    for service in preferred or []:
        if niche_fits(service) or service in ("website", "digital_marketing"):
            add(service, "fits this type of business")
    if lead.review_count >= 50 and niche_fits("digital_marketing"):
        add("digital_marketing", f"well-reviewed ({lead.review_count} reviews) but could win more from search and ads")
    if niche_fits("saas") and lead.review_count >= 30:
        add("saas", "busy business of a type that often runs on spreadsheets and phone calls")

    return out[:3]


def describe(matches: list[dict]) -> str:
    if not matches:
        return "No specific service matched; offer a general website improvement."
    lines = [f"- {CATALOGUE[m['service']]} (because: {m['why']})" for m in matches]
    return "\n".join(lines)
