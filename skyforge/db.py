"""Database models. SQLite locally, Postgres (e.g. Supabase free tier) in the cloud."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from skyforge import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Pipeline stages, in order
STAGES = [
    "found",          # sourced, not yet audited
    "audited",        # website checked, not yet scored
    "qualified",      # score >= MIN_SCORE and has an email: ready to draft
    "manual",         # good lead but no email: shown on the dashboard for a manual touch
    "disqualified",   # low score, closed business, or excluded by compliance rules
    "draft_pending",  # waiting for approval
    "approved",       # approved, waiting to send
    "contacted",      # first email sent
    "replied",
    "meeting",
    "proposal",
    "won",
    "lost",
    "unsubscribed",
    "bounced",
]
OPEN_STAGES = {"contacted", "replied", "meeting", "proposal"}


class Base(DeclarativeBase):
    pass


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    place_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    niche: Mapped[str] = mapped_column(String(120), default="")
    category: Mapped[str] = mapped_column(String(120), default="")
    city: Mapped[str] = mapped_column(String(120), default="")
    country: Mapped[str] = mapped_column(String(8), default="")  # ISO code, e.g. IN, SG, GB, US, FR
    address: Mapped[str] = mapped_column(String(500), default="")
    phone: Mapped[str] = mapped_column(String(60), default="")
    website: Mapped[str] = mapped_column(String(500), default="")
    rating: Mapped[float | None] = mapped_column(Float)
    review_count: Mapped[int] = mapped_column(Integer, default=0)
    business_status: Mapped[str] = mapped_column(String(40), default="")
    email: Mapped[str] = mapped_column(String(255), default="")
    email_source: Mapped[str] = mapped_column(String(255), default="")
    audit: Mapped[dict] = mapped_column(JSON, default=dict)
    score: Mapped[int] = mapped_column(Integer, default=0)
    score_reasons: Mapped[list] = mapped_column(JSON, default=list)
    services: Mapped[list] = mapped_column(JSON, default=list)  # [{"service", "why"}], best first
    stage: Mapped[str] = mapped_column(String(30), default="found", index=True)
    deal_value: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_contacted_at: Mapped[datetime | None] = mapped_column(DateTime)

    messages: Mapped[list["Message"]] = relationship(back_populates="lead", order_by="Message.step")
    replies: Mapped[list["Reply"]] = relationship(back_populates="lead", order_by="Reply.received_at")
    events: Mapped[list["Event"]] = relationship(back_populates="lead", order_by="Event.created_at")


class Message(Base):
    """One email to a lead.

    kind "sequence": the cold sequence; step 0 is the first email, 1..n are follow-ups.
    kind "reply": our answer to something they wrote (sent from the dashboard).
    kind "nudge": a follow-up in an ongoing conversation (they went quiet, or said "not now").
    """

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    step: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(20), default="sequence", index=True)
    subject: Mapped[str] = mapped_column(String(255))
    body: Mapped[str] = mapped_column(Text)
    # pending -> approved -> sent | rejected | cancelled | failed
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    message_id_header: Mapped[str] = mapped_column(String(255), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    lead: Mapped[Lead] = relationship(back_populates="messages")


class Reply(Base):
    __tablename__ = "replies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    from_addr: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    # interested | question | not_now | not_interested | unsubscribe | wrong_person | auto_reply | bounce
    label: Mapped[str] = mapped_column(String(30), default="")
    suggested_reply: Mapped[str] = mapped_column(Text, default="")
    handled: Mapped[bool] = mapped_column(default=False)
    imap_uid: Mapped[str] = mapped_column(String(120), default="", index=True)
    message_id_header: Mapped[str] = mapped_column(String(255), default="")

    lead: Mapped[Lead] = relationship(back_populates="replies")


class Suppression(Base):
    """Addresses that must never be emailed again (opt-outs, bounces, complaints)."""

    __tablename__ = "suppressions"

    email: Mapped[str] = mapped_column(String(255), primary_key=True)
    reason: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    lead: Mapped[Lead | None] = relationship(back_populates="events")


class KV(Base):
    """Small key/value store for counters (e.g. Places API calls this month)."""

    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


_engine = None
_SessionLocal: sessionmaker | None = None


def _normalise_url(url: str) -> str:
    # Supabase / Heroku style URLs -> psycopg3 driver
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def init(url: str | None = None) -> None:
    global _engine, _SessionLocal
    _engine = create_engine(_normalise_url(url or config.settings.database_url), pool_pre_ping=True)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    Base.metadata.create_all(_engine)
    _add_missing_columns(_engine)


def _add_missing_columns(engine) -> None:
    """Tiny migration: add columns introduced after a database was first created."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                ddl_type = col.type.compile(dialect=engine.dialect)
                default = ""
                if col.default is not None and getattr(col.default, "is_scalar", False):
                    value = col.default.arg
                    default = f" DEFAULT '{value}'" if isinstance(value, str) else f" DEFAULT {value}"
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl_type}{default}'))


@contextmanager
def session() -> Iterator[Session]:
    if _SessionLocal is None:
        init()
    assert _SessionLocal is not None
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def log(s: Session, kind: str, detail: str = "", lead: Lead | None = None) -> None:
    s.add(Event(kind=kind, detail=detail, lead_id=lead.id if lead else None))


def is_suppressed(s: Session, email: str) -> bool:
    return s.get(Suppression, email.lower()) is not None


def suppress(s: Session, email: str, reason: str) -> None:
    if email and not is_suppressed(s, email):
        s.add(Suppression(email=email.lower(), reason=reason))


def kv_get(s: Session, key: str, default: str = "") -> str:
    row = s.get(KV, key)
    return row.value if row else default


def kv_set(s: Session, key: str, value: str) -> None:
    row = s.get(KV, key)
    if row:
        row.value = value
    else:
        s.add(KV(key=key, value=value))


def stage_counts(s: Session) -> dict[str, int]:
    rows = s.execute(select(Lead.stage, func.count()).group_by(Lead.stage)).all()
    counts = {stage: 0 for stage in STAGES}
    counts.update({stage: n for stage, n in rows})
    return counts
