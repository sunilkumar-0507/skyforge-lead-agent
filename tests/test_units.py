from datetime import date, datetime, timezone

from skyforge import audit, db, scoring, sender


def test_extract_emails_filters_junk():
    html = (
        '<a href="mailto:Info@Clinic.example.com?subject=hi">mail</a> '
        "logo@2x.png someone@example.com contact: care@clinic.example.com."
    )
    assert audit.extract_emails(html) == ["info@clinic.example.com", "care@clinic.example.com"]


def test_pick_email_prefers_own_domain():
    assert audit.pick_email(["x@gmail.com", "hi@shop.in"], "www.shop.in") == "hi@shop.in"


def test_social_only_site_is_not_a_website():
    result, emails = audit.audit_website(None, "https://www.facebook.com/someclinic")
    assert result["status"] == "social_only" and emails == []
    assert audit.problems(result) == ["only has a social media or directory page, no real website"]


def test_problems_from_audit():
    a = {"status": "ok", "https": False, "mobile_viewport": True, "pagespeed_mobile": 42,
         "copyright_year": date.today().year - 5, "has_form": False, "has_booking": False}
    p = audit.problems(a)
    assert len(p) == 4


def test_eu_free_mail_is_not_used():
    lead = db.Lead(name="x", email="owner@gmail.com", country="FR", review_count=50, niche="n",
                   audit={"status": "no_website"})
    assert not scoring.usable_email(lead)
    lead.country = "IN"
    assert scoring.usable_email(lead)


def test_score_weak_site_can_qualify():
    lead = db.Lead(name="x", email="hi@biz.in", country="IN", review_count=25, niche="n",
                   audit={"status": "ok", "problems": ["a", "b"]})
    pts, _ = scoring.score_lead(lead, set(), {"IN"})
    assert pts == 20 + 15 + 15 + 10


def test_warmup_cap_ramps(fresh):
    fresh.warmup_start_date = "2026-12-01"
    with db.session() as s:
        assert sender.daily_cap(s, date(2026, 12, 3)) == 5
        assert sender.daily_cap(s, date(2026, 12, 9)) == 10
        assert sender.daily_cap(s, date(2027, 3, 1)) == 25


def test_business_hours_by_country():
    monday_0430_utc = datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc)  # 10:00 IST, 23:30 New York (Sun)
    assert sender.local_business_hours("IN", monday_0430_utc)
    assert not sender.local_business_hours("US", monday_0430_utc)
