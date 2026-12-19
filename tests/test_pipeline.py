"""End-to-end pipeline test with Google, Claude and the mailbox faked out."""

from datetime import datetime, timezone
from email.message import EmailMessage

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from skyforge import audit, db, drafting, inbox, llm, notify, reports, scoring, sender, sourcing
from skyforge.web.app import app

PLACES = {
    "places": [
        {   # no website, lots of reviews, but no email -> manual
            "id": "p1",
            "displayName": {"text": "Smile Dental"},
            "formattedAddress": "MG Road, Pune, India",
            "addressComponents": [
                {"longText": "Pune", "types": ["locality"]},
                {"shortText": "IN", "types": ["country"]},
            ],
            "rating": 4.7,
            "userRatingCount": 140,
            "businessStatus": "OPERATIONAL",
            "primaryTypeDisplayName": {"text": "Dentist"},
        },
        {   # old, insecure site with an email -> qualified
            "id": "p2",
            "displayName": {"text": "Bright Teeth Clinic"},
            "formattedAddress": "FC Road, Pune, India",
            "addressComponents": [
                {"longText": "Pune", "types": ["locality"]},
                {"shortText": "IN", "types": ["country"]},
            ],
            "websiteUri": "http://brightteeth.example.in/",
            "rating": 4.4,
            "userRatingCount": 60,
            "businessStatus": "OPERATIONAL",
        },
        {   # closed business -> disqualified
            "id": "p3",
            "displayName": {"text": "Closed Dental"},
            "addressComponents": [{"shortText": "IN", "types": ["country"]}],
            "userRatingCount": 300,
            "businessStatus": "CLOSED_PERMANENTLY",
        },
    ]
}

OLD_SITE = """<html><head><title>Bright Teeth Clinic Pune</title></head>
<body><h1>Welcome</h1><p>Call us</p><a href="/contact-us">Contact</a>
<p>&copy; 2017 Bright Teeth</p></body></html>"""
CONTACT = '<html><body><a href="mailto:hello@brightteeth.example.in">Email us</a></body></html>'


def fake_transport(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "places.googleapis.com" in url:
        assert request.headers["X-Goog-FieldMask"]
        return httpx.Response(200, json=PLACES)
    if "pagespeedonline" in url:
        return httpx.Response(200, json={"lighthouseResult": {"categories": {"performance": {"score": 0.31}}}})
    if url.endswith("/contact-us"):
        return httpx.Response(200, text=CONTACT)
    if "brightteeth" in url:
        return httpx.Response(200, text=OLD_SITE)
    return httpx.Response(404)


def fake_ask_json(*, model, system, prompt, schema, **kw):
    if "followups" in schema["properties"]:
        assert "Bright Teeth Clinic" in prompt and "not secure" in prompt
        assert "Services that fit" in prompt and "online booking" in prompt
        return {
            "subject": "quick idea for bright teeth",
            "first_email": "Hi Bright Teeth team,\n\nYour clinic has 60 strong reviews, but the site isn't secure...",
            "followups": ["Bump 1", "Bump 2", "Closing the loop", "extra one is dropped"],
        }
    if "label" in schema["properties"]:
        return {"label": "interested", "summary": "Wants a call next week"}
    if "Services that fit" in prompt and "went quiet" not in prompt and "nudge" in prompt:
        return {"body": "Just floating this back up: happy to share a quick booking page idea."}
    return {"body": "Great, does Tuesday 4pm IST work for a 10-minute call?"}


def test_full_pipeline(fresh, monkeypatch):
    client = httpx.Client(transport=httpx.MockTransport(fake_transport))
    fresh.google_places_api_key = "k"

    # 1. Source
    assert sourcing.run(client=client) == 3
    assert sourcing.run(client=client) == 0  # same city not searched twice in a month

    # 2. Audit
    assert audit.run(client=client) == 3
    with db.session() as s:
        bright = s.scalar(select(db.Lead).where(db.Lead.place_id == "p2"))
        assert bright.email == "hello@brightteeth.example.in"
        assert "website is not secure (no HTTPS)" in bright.audit["problems"]
        assert bright.audit["pagespeed_mobile"] == 31

    # 3. Score
    result = scoring.run()
    assert result == {"qualified": 1, "manual": 1, "disqualified": 1}

    # 4. Draft (Claude faked)
    monkeypatch.setattr(llm, "ask_json", fake_ask_json)
    assert drafting.run() == 1
    with db.session() as s:
        msgs = s.scalars(select(db.Message).order_by(db.Message.step)).all()
        assert [m.step for m in msgs] == [0, 1, 2, 3]
        assert all(m.status == "pending" for m in msgs)
        assert "1 Test Road" in msgs[0].body and "/u/" in msgs[0].body
        lead_id = msgs[0].lead_id

    # 5. Nothing sends before approval
    outbox: list[EmailMessage] = []
    monday_10am_ist = datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc)
    assert sender.run(send=outbox.append, sleep=lambda _: None, now_utc=monday_10am_ist) == 0

    # 6. Approve on the dashboard (with an edit)
    web = TestClient(app)
    assert web.get("/").status_code == 401
    page = web.get("/", auth=("sunil", "pw"))
    assert "Bright Teeth Clinic" in page.text
    first_id = msgs[0].id
    r = web.post(
        f"/leads/{lead_id}/approve",
        data={f"subject_{first_id}": "a quick idea for Bright Teeth", "include_followups": "on"},
        auth=("sunil", "pw"),
        follow_redirects=False,
    )
    assert r.status_code == 303

    # 7. Send: outside business hours nothing goes; inside it does
    saturday = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    assert sender.run(send=outbox.append, sleep=lambda _: None, now_utc=saturday) == 0
    assert sender.run(send=outbox.append, sleep=lambda _: None, now_utc=monday_10am_ist) == 1
    em = outbox[0]
    assert em["Subject"] == "a quick idea for Bright Teeth"
    assert em["To"] == "hello@brightteeth.example.in"
    assert "List-Unsubscribe" in em and "mailto:" in em["List-Unsubscribe"]
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        assert lead.stage == "contacted"
        assert lead.messages[1].scheduled_for is not None

    # 8. A reply arrives: follow-ups stop, owner is alerted
    raw = EmailMessage()
    raw["From"] = "Dr Rao <hello@brightteeth.example.in>"
    raw["To"] = "sunil@skyforge.test"
    raw["Subject"] = "Re: a quick idea for Bright Teeth"
    raw["In-Reply-To"] = em["Message-ID"]
    raw["Message-ID"] = "<them-1@brightteeth.example.in>"
    raw.set_content("Sounds good, can we talk next week?\n\nOn Mon, Sunil wrote:\n> Hi")
    with db.session() as s:
        assert inbox.handle(s, raw.as_bytes(), "101") == "interested"
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        assert lead.stage == "replied"
        assert all(m.status in ("sent", "cancelled") for m in lead.messages)
        assert lead.replies[0].body == "Sounds good, can we talk next week?"
        assert "Tuesday" in lead.replies[0].suggested_reply
    assert any("Hot lead" in m["Subject"] for m in notify.outbox)

    # 9. Answer from the dashboard: sent at once, threaded under their email
    sent_replies: list[EmailMessage] = []
    monkeypatch.setattr(sender, "smtp_send", sent_replies.append)
    with db.session() as s:
        reply_id = s.get(db.Lead, lead_id).replies[0].id
    assert "Tuesday" in web.get("/conversations", auth=("sunil", "pw")).text
    r = web.post(
        f"/replies/{reply_id}/send",
        data={"body": "Great, does Tuesday 4pm IST work?"},
        auth=("sunil", "pw"),
        follow_redirects=False,
    )
    assert r.status_code == 303
    out = sent_replies[0]
    assert out["To"] == "hello@brightteeth.example.in"
    assert out["Subject"] == "Re: a quick idea for Bright Teeth"
    assert out["In-Reply-To"] == "<them-1@brightteeth.example.in>"
    assert em["Message-ID"] in out["References"]
    assert "Tuesday 4pm" in out.get_content() and "Sunil" in out.get_content()
    with db.session() as s:
        assert s.get(db.Reply, reply_id).handled

    # 10. They go quiet: a nudge is drafted after 4 days, approved, then sent in the thread
    from datetime import timedelta

    from skyforge import followup

    with db.session() as s:
        sent_at = next(m for m in s.get(db.Lead, lead_id).messages if m.kind == "reply").sent_at
    assert followup.run(now=sent_at + timedelta(days=2)) == {"answers": 0, "nudges": 0}
    assert followup.run(now=sent_at + timedelta(days=5)) == {"answers": 0, "nudges": 1}
    assert followup.run(now=sent_at + timedelta(days=6))["nudges"] == 0  # one open nudge at a time
    with db.session() as s:
        nudge = next(m for m in s.get(db.Lead, lead_id).messages if m.kind == "nudge")
        assert nudge.status == "pending" and "/u/" in nudge.body
    web.post(f"/nudges/{nudge.id}/approve", data={"body": ""}, auth=("sunil", "pw"))
    later = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)  # Monday morning in India
    outbox.clear()
    assert sender.run(send=outbox.append, sleep=lambda _: None, now_utc=later) == 1
    assert outbox[0]["References"].split()[-1] == out["Message-ID"]

    # 11. Mark won with a deal value, then report
    web.post(f"/leads/{lead_id}/stage", data={"stage": "won", "deal_value": "25,000"}, auth=("sunil", "pw"))
    with db.session() as s:
        assert s.get(db.Lead, lead_id).deal_value == 25000
    for path in ("/", "/pipeline", "/manual", f"/leads/{lead_id}"):
        page = web.get(path, auth=("sunil", "pw"))
        assert page.status_code == 200, path
    assert "Smile Dental" in web.get("/manual", auth=("sunil", "pw")).text
    daily = reports.send("daily")
    assert "Leads to contact by hand (no email): 1" in daily
    weekly = reports.send("weekly")
    assert "Deals won: 1" in weekly


def test_unsubscribe_link_and_reply(fresh):
    with db.session() as s:
        lead = db.Lead(name="A", email="a@biz.example", country="IN", stage="contacted")
        s.add(lead)
        s.flush()
        s.add(db.Message(lead_id=lead.id, step=1, subject="Re: x", body="b", status="approved"))
        lead_id = lead.id
    web = TestClient(app)
    assert web.get(f"/u/{lead_id}/wrongtoken").status_code == 404
    token = drafting.unsubscribe_token(lead_id)
    assert web.post(f"/u/{lead_id}/{token}").status_code == 200
    with db.session() as s:
        assert db.is_suppressed(s, "a@biz.example")
        assert s.get(db.Lead, lead_id).stage == "unsubscribed"
        assert s.get(db.Lead, lead_id).messages[0].status == "cancelled"


def test_unsubscribe_reply_needs_no_ai(fresh, monkeypatch):
    monkeypatch.setattr(llm, "ask_json", lambda **kw: (_ for _ in ()).throw(AssertionError("no AI call")))
    with db.session() as s:
        s.add(db.Lead(name="B", email="b@biz.example", country="GB", stage="contacted"))
    raw = EmailMessage()
    raw["From"] = "b@biz.example"
    raw["Subject"] = "Re: hello"
    raw.set_content("unsubscribe")
    with db.session() as s:
        assert inbox.handle(s, raw.as_bytes(), "7") == "unsubscribe"
        assert db.is_suppressed(s, "b@biz.example")


def test_bounce_suppresses(fresh):
    with db.session() as s:
        s.add(db.Lead(name="C", email="gone@biz.example", country="US", stage="contacted"))
    raw = EmailMessage()
    raw["From"] = "MAILER-DAEMON@mx.example"
    raw["Subject"] = "Undeliverable: hello"
    raw.set_content("Final-Recipient: rfc822; gone@biz.example\nStatus: 5.1.1")
    with db.session() as s:
        assert inbox.handle(s, raw.as_bytes(), "8") == "bounce"
    with db.session() as s:
        assert db.is_suppressed(s, "gone@biz.example")
        assert s.scalar(select(db.Lead.stage).where(db.Lead.email == "gone@biz.example")) == "bounced"


def test_not_now_gets_a_checkin_later(fresh, monkeypatch):
    from datetime import timedelta

    from skyforge import followup

    prompts = []

    def fake(*, prompt, schema, **kw):
        prompts.append(prompt)
        if "label" in schema["properties"]:
            return {"label": "not_now", "summary": "Busy until spring"}
        return {"body": "Thanks, I'll check back in a couple of months."}

    monkeypatch.setattr(llm, "ask_json", fake)
    with db.session() as s:
        lead = db.Lead(name="Cafe Uno", email="hi@cafeuno.example", country="GB", stage="contacted")
        s.add(lead)
        s.flush()
        s.add(db.Message(lead_id=lead.id, step=0, subject="idea", body="b", status="sent", sent_at=db.utcnow()))
        lead_id = lead.id
    raw = EmailMessage()
    raw["From"] = "hi@cafeuno.example"
    raw["Subject"] = "Re: idea"
    raw.set_content("Not right now, maybe in spring.")
    with db.session() as s:
        assert inbox.handle(s, raw.as_bytes(), "9") == "not_now"
    with db.session() as s:
        reply = s.get(db.Lead, lead_id).replies[0]
        assert "check back" in reply.suggested_reply
        followup.send_reply(s, reply, reply.suggested_reply, send=lambda em: None)
        received = reply.received_at
    # Our polite "ok" does not trigger quiet-nudges; the check-in waits CHECKIN_DAYS
    assert followup.run(now=received + timedelta(days=20))["nudges"] == 0
    assert followup.run(now=received + timedelta(days=61))["nudges"] == 1
    with db.session() as s:
        nudge = next(m for m in s.get(db.Lead, lead_id).messages if m.kind == "nudge")
        assert nudge.status == "pending"
    assert "not now" in prompts[-1]


def test_new_reply_cancels_pending_nudge(fresh, monkeypatch):
    monkeypatch.setattr(llm, "ask_json", lambda **kw: {"label": "question", "summary": "q"} if "label" in kw["schema"]["properties"] else {"body": "Answer"})
    with db.session() as s:
        lead = db.Lead(name="D", email="d@biz.example", country="US", stage="replied")
        s.add(lead)
        s.flush()
        s.add(db.Message(lead_id=lead.id, step=-1, kind="nudge", subject="Re: x", body="b", status="pending"))
        lead_id = lead.id
    raw = EmailMessage()
    raw["From"] = "d@biz.example"
    raw["Subject"] = "Re: x"
    raw.set_content("How long would it take?")
    with db.session() as s:
        assert inbox.handle(s, raw.as_bytes(), "10") == "question"
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        assert lead.messages[0].status == "cancelled"
        assert lead.replies[0].suggested_reply == "Answer"
