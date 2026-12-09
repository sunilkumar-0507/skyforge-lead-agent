"""Check each lead's web presence and look for a public business email."""

from __future__ import annotations

import logging
import re
from datetime import date
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from sqlalchemy import select

from skyforge import config, db

log = logging.getLogger(__name__)

# A "website" on one of these is really a social profile or link page
NOT_A_REAL_SITE = (
    "facebook.com",
    "instagram.com",
    "linktr.ee",
    "wa.me",
    "whatsapp.com",
    "business.site",
    "justdial.com",
    "indiamart.com",
    "sulekha.com",
    "yelp.com",
    "linkedin.com",
    "x.com",
    "twitter.com",
)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
BAD_EMAIL_HINTS = (
    "@example.", "sentry", "wixpress", "@domain.com", "@email.com", "yourname", "@2x", ".png", ".jpg",
    ".jpeg", ".gif", ".webp", ".svg", "noreply", "no-reply", "godaddy", "schema.org",
)
FREE_MAIL = ("gmail.", "yahoo.", "hotmail.", "outlook.", "live.", "icloud.", "aol.", "rediffmail.", "proton")
CONTACT_HINTS = ("contact", "about", "reach", "enquiry", "enquire", "get-in-touch")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; SiteCheck/1.0)"}


def is_free_mail(email: str) -> bool:
    domain = email.split("@")[-1].lower()
    return domain.startswith(FREE_MAIL)


def extract_emails(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    found: list[str] = []
    for a in soup.select("a[href^=mailto]"):
        addr = a.get("href", "")[7:].split("?")[0].strip()
        found.append(addr)
    found.extend(EMAIL_RE.findall(soup.get_text(" ")))
    clean: list[str] = []
    for e in found:
        e = e.strip().strip(".").lower()
        if not EMAIL_RE.fullmatch(e) or any(h in e for h in BAD_EMAIL_HINTS):
            continue
        if e not in clean:
            clean.append(e)
    return clean


def pick_email(emails: list[str], site_domain: str) -> str:
    """Prefer an address on the business's own domain, then any other."""
    if not emails:
        return ""
    site_domain = site_domain.lower().removeprefix("www.")
    own = [e for e in emails if site_domain and e.endswith("@" + site_domain)]
    return (own or emails)[0]


def analyse_html(html: str, final_url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ")
    years = [int(y) for y in re.findall(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?((?:19|20)\d{2})", text, re.I)]
    years += [int(y) for y in re.findall(r"((?:19|20)\d{2})\s*(?:©|&copy;)", text, re.I)]
    generator = soup.find("meta", attrs={"name": re.compile("generator", re.I)})
    links = [a.get("href", "") for a in soup.find_all("a")]
    booking_words = ("book", "appointment", "schedule", "calendly", "reserve", "order online")
    return {
        "https": final_url.startswith("https://"),
        "mobile_viewport": soup.find("meta", attrs={"name": re.compile("viewport", re.I)}) is not None,
        "copyright_year": max(years) if years else None,
        "generator": generator.get("content", "") if generator else "",
        "has_form": soup.find("form") is not None,
        "has_booking": any(w in (l or "").lower() for l in links for w in booking_words)
        or any(w in text.lower() for w in ("book an appointment", "book now", "book online")),
        "title": (soup.title.string or "").strip()[:150] if soup.title and soup.title.string else "",
        "word_count": len(text.split()),
        "page_kb": round(len(html) / 1024),
    }


def contact_links(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    base_host = urlparse(base_url).netloc
    out: list[str] = []
    for a in soup.find_all("a"):
        href = a.get("href") or ""
        label = (a.get_text() or "").lower()
        if any(h in href.lower() or h in label for h in CONTACT_HINTS):
            url = urljoin(base_url, href)
            if urlparse(url).netloc == base_host and url not in out:
                out.append(url)
    return out[:3]


def pagespeed(client: httpx.Client, url: str) -> int | None:
    key = config.settings.pagespeed_api_key
    params = {"url": url, "strategy": "mobile", "category": "performance"}
    if key:
        params["key"] = key
    try:
        resp = client.get(
            "https://www.googleapis.com/pagespeedonline/v5/runPagespeed", params=params, timeout=90
        )
        resp.raise_for_status()
        score = resp.json()["lighthouseResult"]["categories"]["performance"]["score"]
        return round(score * 100) if score is not None else None
    except Exception as exc:  # PageSpeed is a nice-to-have
        log.info("PageSpeed failed for %s: %s", url, exc)
        return None


def audit_website(client: httpx.Client, website: str, use_pagespeed: bool = True) -> tuple[dict, list[str]]:
    """Return (audit dict, emails found)."""
    if not website:
        return {"status": "no_website"}, []
    host = urlparse(website).netloc.lower()
    if any(host == d or host.endswith("." + d) for d in NOT_A_REAL_SITE):
        return {"status": "social_only", "url": website}, []
    try:
        resp = client.get(website, headers=HEADERS, timeout=20, follow_redirects=True)
    except httpx.HTTPError as exc:
        return {"status": "unreachable", "url": website, "error": str(exc)[:200]}, []
    if resp.status_code >= 400:
        return {"status": "broken", "url": website, "http_status": resp.status_code}, []
    html = resp.text
    final_url = str(resp.url)
    result = {"status": "ok", "url": final_url, **analyse_html(html, final_url)}
    emails = extract_emails(html)
    if not emails:
        for link in contact_links(html, final_url):
            try:
                r = client.get(link, headers=HEADERS, timeout=15, follow_redirects=True)
                if r.status_code < 400:
                    emails = extract_emails(r.text)
            except httpx.HTTPError:
                continue
            if emails:
                break
    if use_pagespeed:
        result["pagespeed_mobile"] = pagespeed(client, final_url)
    return result, emails


def problems(audit: dict) -> list[str]:
    """Plain-English list of what is wrong, used by scoring and by the email writer."""
    status = audit.get("status")
    if status == "no_website":
        return ["has no website"]
    if status == "social_only":
        return ["only has a social media or directory page, no real website"]
    if status in ("unreachable", "broken"):
        return ["website is down or broken"]
    out = []
    if not audit.get("https"):
        out.append("website is not secure (no HTTPS)")
    if not audit.get("mobile_viewport"):
        out.append("website is not mobile friendly")
    ps = audit.get("pagespeed_mobile")
    if ps is not None and ps < 50:
        out.append(f"website is slow on mobile (PageSpeed {ps}/100)")
    year = audit.get("copyright_year")
    if year and year <= date.today().year - 3:
        out.append(f"website looks outdated (copyright {year})")
    if not audit.get("has_form") and not audit.get("has_booking"):
        out.append("no contact form or online booking")
    return out


def run(limit: int = 40, use_pagespeed: bool = True, client: httpx.Client | None = None) -> int:
    client = client or httpx.Client()
    done = 0
    with db.session() as s:
        leads = s.scalars(select(db.Lead).where(db.Lead.stage == "found").limit(limit)).all()
        for lead in leads:
            result, emails = audit_website(client, lead.website, use_pagespeed)
            result["problems"] = problems(result)
            lead.audit = result
            if emails and not lead.email:
                lead.email = pick_email(emails, urlparse(result.get("url", "")).netloc)
                lead.email_source = result.get("url", lead.website)
            lead.stage = "audited"
            db.log(s, "audited", "; ".join(result["problems"]) or "no obvious problems", lead)
            s.commit()
            done += 1
    log.info("Audited %s leads", done)
    return done
