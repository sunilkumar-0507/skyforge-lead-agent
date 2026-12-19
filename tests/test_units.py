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


def test_service_matching():
    from types import SimpleNamespace

    from skyforge.services import match_services

    shop = SimpleNamespace(niche="boutique clothing store", category="Clothing store", review_count=80,
                           audit={"status": "no_website"})
    assert [m["service"] for m in match_services(shop)][:2] == ["ecommerce", "website"]

    photographer = SimpleNamespace(niche="photographer", category="", review_count=3, audit={"status": "social_only"})
    assert match_services(photographer)[0]["service"] == "portfolio"

    clinic = SimpleNamespace(niche="dental clinic", category="Dentist", review_count=120,
                             audit={"status": "ok", "https": False, "mobile_viewport": True, "has_booking": False,
                                    "word_count": 900, "title": "Clinic"})
    got = [m["service"] for m in match_services(clinic)]
    assert got[0] == "booking" and "website" in got and len(got) <= 3

    good_site = SimpleNamespace(niche="logistics company", category="", review_count=40,
                                audit={"status": "ok", "https": True, "mobile_viewport": True, "has_booking": False,
                                       "word_count": 900, "title": "X"})
    assert [m["service"] for m in match_services(good_site, ["saas"])] == ["saas"]


def test_old_database_gets_new_columns(tmp_path):
    import sqlalchemy as sa

    from skyforge import db

    url = f"sqlite:///{tmp_path / 'old.db'}"
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE messages (id INTEGER PRIMARY KEY, lead_id INTEGER, step INTEGER, subject TEXT, body TEXT, status TEXT)"))
        c.execute(sa.text("INSERT INTO messages (lead_id, step, subject, body, status) VALUES (1, 0, 's', 'b', 'sent')"))
    db.init(url)
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT kind FROM messages")).scalar() == "sequence"


def test_us_waits_for_both_coasts():
    from datetime import datetime, timezone

    from skyforge import sender

    assert not sender.local_business_hours("US", datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc))  # 6:30 PT
    assert sender.local_business_hours("US", datetime(2026, 12, 7, 18, 30, tzinfo=timezone.utc))  # 13:30 ET, 10:30 PT
