"""Find local businesses with Google Places API (New) Text Search.

Each call returns up to 20 places. The fields requested (website, phone, rating)
are billed as "Text Search Enterprise", which has 1,000 free calls a month, so the
agent stops at PLACES_MONTHLY_CALL_CAP (default 900) to stay inside the free tier.
"""

from __future__ import annotations

import logging
from datetime import date

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from skyforge import config, db

log = logging.getLogger(__name__)

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = ",".join(
    [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.addressComponents",
        "places.websiteUri",
        "places.nationalPhoneNumber",
        "places.internationalPhoneNumber",
        "places.rating",
        "places.userRatingCount",
        "places.primaryTypeDisplayName",
        "places.businessStatus",
        "nextPageToken",
    ]
)


def _month_key() -> str:
    return "places_calls_" + date.today().strftime("%Y-%m")


def calls_this_month(s: Session) -> int:
    return int(db.kv_get(s, _month_key(), "0") or 0)


def _country_code(place: dict) -> str:
    for comp in place.get("addressComponents", []) or []:
        if "country" in comp.get("types", []):
            return (comp.get("shortText") or "").upper()
    return ""


def _city(place: dict) -> str:
    for kind in ("locality", "postal_town", "administrative_area_level_2"):
        for comp in place.get("addressComponents", []) or []:
            if kind in comp.get("types", []):
                return comp.get("longText", "")
    return ""


def parse_place(place: dict, niche: str) -> dict:
    return {
        "place_id": place.get("id"),
        "name": (place.get("displayName") or {}).get("text", ""),
        "niche": niche,
        "category": (place.get("primaryTypeDisplayName") or {}).get("text", ""),
        "city": _city(place),
        "country": _country_code(place),
        "address": place.get("formattedAddress", ""),
        "phone": place.get("internationalPhoneNumber") or place.get("nationalPhoneNumber") or "",
        "website": place.get("websiteUri", "") or "",
        "rating": place.get("rating"),
        "review_count": place.get("userRatingCount", 0) or 0,
        "business_status": place.get("businessStatus", ""),
    }


def search(client: httpx.Client, query: str, page_token: str | None = None) -> dict:
    body: dict = {"textQuery": query, "pageSize": 20}
    if page_token:
        body["pageToken"] = page_token
    resp = client.post(
        SEARCH_URL,
        json=body,
        headers={
            "X-Goog-Api-Key": config.settings.google_places_api_key,
            "X-Goog-FieldMask": FIELD_MASK,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def run(max_calls: int = 20, client: httpx.Client | None = None) -> int:
    """Run the searches in targets.toml. Returns the number of new leads saved."""
    st = config.settings
    if not st.google_places_api_key:
        log.warning("GOOGLE_PLACES_API_KEY is not set; skipping sourcing")
        return 0
    targets = st.targets().get("search", [])
    client = client or httpx.Client()
    new = 0
    calls = 0
    with db.session() as s:
        used = calls_this_month(s)
        for target in targets:
            niche = target.get("niche") or target["query"]
            pages = int(target.get("pages", 1))
            for city in target.get("cities", []):
                query = f"{target['query']} in {city}"
                done_key = f"searched:{date.today():%Y-%m}:{query.lower()}"
                if db.kv_get(s, done_key):
                    continue  # already searched this month
                token = None
                for _ in range(pages):
                    if used >= st.places_monthly_call_cap or calls >= max_calls:
                        log.info("Places call cap reached (%s this month)", used)
                        db.kv_set(s, _month_key(), str(used))
                        return new
                    data = search(client, query, token)
                    used += 1
                    calls += 1
                    for place in data.get("places", []):
                        fields = parse_place(place, niche)
                        if not fields["place_id"]:
                            continue
                        exists = s.scalar(select(db.Lead.id).where(db.Lead.place_id == fields["place_id"]))
                        if exists:
                            continue
                        lead = db.Lead(**fields, stage="found")
                        s.add(lead)
                        s.flush()
                        db.log(s, "sourced", query, lead)
                        new += 1
                    token = data.get("nextPageToken")
                    if not token:
                        break
                db.kv_set(s, done_key, "1")
                db.kv_set(s, _month_key(), str(used))
                s.commit()
        db.kv_set(s, _month_key(), str(used))
    log.info("Sourcing saved %s new leads using %s Places calls", new, calls)
    return new
