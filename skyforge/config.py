"""Settings, read from environment variables (or a local .env file)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value else default


def _float(name: str, default: float) -> float:
    value = _env(name)
    return float(value) if value else default


@dataclass
class Settings:
    # Business identity (used in every email footer: CAN-SPAM needs a postal address)
    business_name: str = field(default_factory=lambda: _env("BUSINESS_NAME", "Skyforge"))
    sender_name: str = field(default_factory=lambda: _env("SENDER_NAME", "Sunil"))
    sender_email: str = field(default_factory=lambda: _env("SENDER_EMAIL"))
    sender_address: str = field(default_factory=lambda: _env("SENDER_ADDRESS"))
    business_website: str = field(default_factory=lambda: _env("BUSINESS_WEBSITE"))
    services_pitch: str = field(
        default_factory=lambda: _env(
            "SERVICES_PITCH",
            "websites, online stores, digital marketing, portfolio sites, and custom software (SaaS, CRM, ERP) "
            "for small businesses",
        )
    )

    # Where reports and hot-lead alerts go (your personal Gmail is fine)
    report_email: str = field(default_factory=lambda: _env("REPORT_EMAIL"))

    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "sqlite:///skyforge.db"))

    # APIs
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    google_places_api_key: str = field(default_factory=lambda: _env("GOOGLE_PLACES_API_KEY"))
    pagespeed_api_key: str = field(default_factory=lambda: _env("PAGESPEED_API_KEY"))

    # Claude models: Sonnet 5.5 writes, Haiku 5.5 does cheap classification
    draft_model: str = field(default_factory=lambda: _env("DRAFT_MODEL", "claude-sonnet-5-5"))
    classify_model: str = field(default_factory=lambda: _env("CLASSIFY_MODEL", "claude-haiku-5-5"))

    # Mailbox (Zoho Mail Lite defaults, India data centre)
    smtp_host: str = field(default_factory=lambda: _env("SMTP_HOST", "smtp.zoho.in"))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 465))
    imap_host: str = field(default_factory=lambda: _env("IMAP_HOST", "imap.zoho.in"))
    imap_port: int = field(default_factory=lambda: _int("IMAP_PORT", 993))
    mail_username: str = field(default_factory=lambda: _env("MAIL_USERNAME"))
    mail_password: str = field(default_factory=lambda: _env("MAIL_PASSWORD"))

    # Sending limits: a slow ramp protects a new domain's reputation
    warmup_start_date: str = field(default_factory=lambda: _env("WARMUP_START_DATE"))
    warmup_start_per_day: int = field(default_factory=lambda: _int("WARMUP_START_PER_DAY", 5))
    warmup_step_per_week: int = field(default_factory=lambda: _int("WARMUP_STEP_PER_WEEK", 5))
    max_per_day: int = field(default_factory=lambda: _int("MAX_PER_DAY", 25))
    max_per_run: int = field(default_factory=lambda: _int("MAX_PER_RUN", 4))
    min_gap_seconds: int = field(default_factory=lambda: _int("MIN_GAP_SECONDS", 45))
    max_bounce_rate: float = field(default_factory=lambda: _float("MAX_BOUNCE_RATE", 0.05))
    followup_days: list[int] = field(
        default_factory=lambda: [int(x) for x in _env("FOLLOWUP_DAYS", "3,7,14").split(",") if x]
    )

    # Conversations: after we answer a reply, nudge if they go quiet (days after our last email),
    # and check back this many days after a "not now"
    nudge_days: list[int] = field(
        default_factory=lambda: [int(x) for x in _env("NUDGE_DAYS", "4,10").split(",") if x]
    )
    checkin_days: int = field(default_factory=lambda: _int("CHECKIN_DAYS", 60))

    # Lead quality
    min_score: int = field(default_factory=lambda: _int("MIN_SCORE", 60))
    places_monthly_call_cap: int = field(default_factory=lambda: _int("PLACES_MONTHLY_CALL_CAP", 900))
    drafts_per_run: int = field(default_factory=lambda: _int("DRAFTS_PER_RUN", 15))

    # Dashboard
    dashboard_user: str = field(default_factory=lambda: _env("DASHBOARD_USER", "sunil"))
    dashboard_password: str = field(default_factory=lambda: _env("DASHBOARD_PASSWORD"))
    public_url: str = field(default_factory=lambda: _env("PUBLIC_URL").rstrip("/"))
    secret_key: str = field(default_factory=lambda: _env("SECRET_KEY", "change-me"))

    targets_file: str = field(default_factory=lambda: _env("TARGETS_FILE", "targets.toml"))

    def targets(self) -> dict:
        path = Path(self.targets_file)
        if not path.exists():
            return {"search": []}
        with path.open("rb") as fh:
            return tomllib.load(fh)


settings = Settings()
