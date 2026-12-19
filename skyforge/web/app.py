"""Web dashboard: approve drafts, track the pipeline, handle replies.

Run locally:  python -m skyforge dashboard
"""

from __future__ import annotations

import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from skyforge import config, db, followup, sender as sender_mod
from skyforge.drafting import unsubscribe_token
from skyforge.sender import daily_cap, sent_today

app = FastAPI(title="Skyforge lead agent")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
security = HTTPBasic()

PIPELINE_STAGES = ["contacted", "replied", "meeting", "proposal", "won", "lost"]


def require_login(creds: HTTPBasicCredentials = Depends(security)) -> str:
    st = config.settings
    if not st.dashboard_password:
        raise HTTPException(503, "Set DASHBOARD_PASSWORD to use the dashboard")
    ok = secrets.compare_digest(creds.username, st.dashboard_user) and secrets.compare_digest(
        creds.password, st.dashboard_password
    )
    if not ok:
        raise HTTPException(401, "Wrong username or password", headers={"WWW-Authenticate": "Basic"})
    return creds.username


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("business", config.settings.business_name)
    with db.session() as s:
        ctx.setdefault(
            "inbox_count",
            (s.scalar(select(func.count()).select_from(db.Reply).where(db.Reply.handled.is_(False))) or 0)
            + (
                s.scalar(
                    select(func.count())
                    .select_from(db.Message)
                    .where(db.Message.kind == "nudge", db.Message.status == "pending")
                )
                or 0
            ),
        )
    return templates.TemplateResponse(request, name, ctx)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def queue(request: Request, user: str = Depends(require_login)):
    with db.session() as s:
        leads = s.scalars(
            select(db.Lead).where(db.Lead.stage == "draft_pending").order_by(db.Lead.score.desc())
        ).all()
        for lead in leads:
            _ = lead.messages  # load before the session closes
        counts = db.stage_counts(s)
        cap, today = daily_cap(s), sent_today(s)
        paused = db.kv_get(s, "sending_paused") == "1"
    return render(request, "queue.html", leads=leads, counts=counts, cap=cap, today=today, paused=paused)


def _apply_edits(lead: db.Lead, form) -> None:
    for m in lead.messages:
        subject = form.get(f"subject_{m.id}")
        body = form.get(f"body_{m.id}")
        if subject is not None and subject.strip():
            m.subject = subject.strip()
        if body is not None and body.strip():
            m.body = body.strip()


@app.post("/leads/{lead_id}/approve")
async def approve(lead_id: int, request: Request, user: str = Depends(require_login)):
    form = await request.form()
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        if not lead or lead.stage != "draft_pending":
            raise HTTPException(404)
        _apply_edits(lead, form)
        include_followups = form.get("include_followups", "on") == "on"
        for m in lead.messages:
            if m.status == "pending":
                m.status = "approved" if (m.step == 0 or include_followups) else "cancelled"
        lead.stage = "approved"
        db.log(s, "approved", f"by {user}", lead)
    return RedirectResponse("/", status_code=303)


@app.post("/approve-all")
async def approve_all(request: Request, user: str = Depends(require_login)):
    form = await request.form()
    ids = [int(x) for x in form.getlist("lead_ids")]
    with db.session() as s:
        for lead in s.scalars(select(db.Lead).where(db.Lead.id.in_(ids), db.Lead.stage == "draft_pending")):
            for m in lead.messages:
                if m.status == "pending":
                    m.status = "approved"
            lead.stage = "approved"
            db.log(s, "approved", f"bulk, by {user}", lead)
    return RedirectResponse("/", status_code=303)


@app.post("/leads/{lead_id}/reject")
def reject(lead_id: int, user: str = Depends(require_login)):
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        if not lead:
            raise HTTPException(404)
        for m in lead.messages:
            if m.status in ("pending", "approved"):
                m.status = "rejected"
        lead.stage = "disqualified"
        db.log(s, "rejected", f"by {user}", lead)
    return RedirectResponse("/", status_code=303)


@app.get("/pipeline", response_class=HTMLResponse)
def pipeline(request: Request, user: str = Depends(require_login)):
    with db.session() as s:
        leads = s.scalars(
            select(db.Lead).where(db.Lead.stage.in_(PIPELINE_STAGES + ["approved"])).order_by(db.Lead.updated_at.desc())
        ).all()
        counts = db.stage_counts(s)
    return render(request, "pipeline.html", leads=leads, counts=counts, stages=PIPELINE_STAGES)


@app.post("/leads/{lead_id}/stage")
def set_stage(
    lead_id: int,
    stage: str = Form(...),
    deal_value: str = Form(""),
    user: str = Depends(require_login),
):
    if stage not in db.STAGES:
        raise HTTPException(400, "Unknown stage")
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        if not lead:
            raise HTTPException(404)
        lead.stage = stage
        if deal_value.strip():
            lead.deal_value = float(deal_value.replace(",", ""))
        if stage in ("won", "lost", "meeting", "proposal"):
            for m in lead.messages:
                if m.status in ("pending", "approved"):
                    m.status = "cancelled"
        db.log(s, "stage", f"{stage} by {user}", lead)
    return RedirectResponse(f"/leads/{lead_id}", status_code=303)


@app.get("/leads/{lead_id}", response_class=HTMLResponse)
def lead_detail(lead_id: int, request: Request, user: str = Depends(require_login)):
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        if not lead:
            raise HTTPException(404)
        _ = (lead.messages, lead.replies, lead.events)
    return render(request, "lead.html", lead=lead, stages=db.STAGES)


@app.post("/leads/{lead_id}/notes")
def save_notes(lead_id: int, notes: str = Form(""), user: str = Depends(require_login)):
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        if not lead:
            raise HTTPException(404)
        lead.notes = notes
    return RedirectResponse(f"/leads/{lead_id}", status_code=303)


@app.post("/replies/{reply_id}/handled")
def reply_handled(reply_id: int, user: str = Depends(require_login)):
    with db.session() as s:
        reply = s.get(db.Reply, reply_id)
        if not reply:
            raise HTTPException(404)
        reply.handled = True
        lead_id = reply.lead_id
    return RedirectResponse(f"/leads/{lead_id}", status_code=303)


@app.get("/conversations", response_class=HTMLResponse)
def conversations(request: Request, user: str = Depends(require_login)):
    with db.session() as s:
        replies = s.scalars(
            select(db.Reply).where(db.Reply.handled.is_(False)).order_by(db.Reply.received_at.desc())
        ).all()
        nudges = s.scalars(
            select(db.Message).where(db.Message.kind == "nudge", db.Message.status == "pending")
        ).all()
        for item in [*replies, *nudges]:
            _ = item.lead
        mailbox_ready = bool(config.settings.mail_password)
    return render(request, "conversations.html", replies=replies, nudges=nudges, mailbox_ready=mailbox_ready)


@app.post("/replies/{reply_id}/send")
def reply_send(
    reply_id: int,
    body: str = Form(...),
    subject: str = Form(""),
    back: str = Form("/conversations"),
    user: str = Depends(require_login),
):
    if not body.strip():
        raise HTTPException(400, "The reply is empty")
    with db.session() as s:
        reply = s.get(db.Reply, reply_id)
        if not reply:
            raise HTTPException(404)
        if not config.settings.mail_password and sender_mod.smtp_send is sender_mod.real_smtp_send:
            raise HTTPException(503, "Set up the mailbox (MAIL_PASSWORD) before sending from the dashboard")
        try:
            followup.send_reply(s, reply, body, subject, send=sender_mod.smtp_send)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except Exception as exc:
            raise HTTPException(502, f"The mail server refused the email: {exc}")
    return RedirectResponse(back if back.startswith("/") else "/conversations", status_code=303)


@app.post("/nudges/{message_id}/approve")
def nudge_approve(message_id: int, body: str = Form(""), user: str = Depends(require_login)):
    with db.session() as s:
        msg = s.get(db.Message, message_id)
        if not msg or msg.kind != "nudge" or msg.status != "pending":
            raise HTTPException(404)
        if body.strip():
            msg.body = body.strip()
        msg.status = "approved"
        msg.scheduled_for = db.utcnow()
        db.log(s, "nudge_approved", f"by {user}", msg.lead)
    return RedirectResponse("/conversations", status_code=303)


@app.post("/nudges/{message_id}/reject")
def nudge_reject(message_id: int, user: str = Depends(require_login)):
    with db.session() as s:
        msg = s.get(db.Message, message_id)
        if not msg or msg.kind != "nudge":
            raise HTTPException(404)
        msg.status = "rejected"
        db.log(s, "nudge_rejected", f"by {user}", msg.lead)
    return RedirectResponse("/conversations", status_code=303)


@app.get("/manual", response_class=HTMLResponse)
def manual(request: Request, user: str = Depends(require_login)):
    with db.session() as s:
        leads = s.scalars(select(db.Lead).where(db.Lead.stage == "manual").order_by(db.Lead.score.desc())).all()
    return render(request, "manual.html", leads=leads)


@app.post("/settings/resume")
def resume_sending(user: str = Depends(require_login)):
    with db.session() as s:
        db.kv_set(s, "sending_paused", "0")
        db.log(s, "sending_resumed", f"by {user}")
    return RedirectResponse("/", status_code=303)


# Public unsubscribe link (no login). GET shows a button; POST is the one-click endpoint.
def _check_token(lead_id: int, token: str) -> None:
    if not secrets.compare_digest(token, unsubscribe_token(lead_id)):
        raise HTTPException(404)


@app.get("/u/{lead_id}/{token}", response_class=HTMLResponse)
def unsubscribe_page(lead_id: int, token: str, request: Request):
    _check_token(lead_id, token)
    return render(request, "unsubscribe.html", done=False, lead_id=lead_id, token=token)


@app.post("/u/{lead_id}/{token}", response_class=HTMLResponse)
def unsubscribe(lead_id: int, token: str, request: Request):
    _check_token(lead_id, token)
    with db.session() as s:
        lead = s.get(db.Lead, lead_id)
        if lead:
            db.suppress(s, lead.email, "unsubscribe link")
            for m in lead.messages:
                if m.status in ("pending", "approved"):
                    m.status = "cancelled"
            lead.stage = "unsubscribed"
            db.log(s, "unsubscribed", "via link", lead)
    return render(request, "unsubscribe.html", done=True, lead_id=lead_id, token=token)
