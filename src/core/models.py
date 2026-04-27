import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Column, String, Integer, Float, Boolean, Text, DateTime,
    ForeignKey, JSON, Enum, UniqueConstraint, Index
)
from sqlalchemy.orm import relationship
from src.core.database import Base


def utcnow():
    return datetime.now(timezone.utc)


def gen_id():
    return str(uuid.uuid4())


# ── Workspaces (multi-tenant: separate businesses/brands) ──

class Workspace(Base):
    __tablename__ = "workspaces"

    id = Column(String, primary_key=True, default=gen_id)
    name = Column(String, nullable=False)
    slug = Column(String, unique=True, nullable=False)  # url-safe identifier
    description = Column(Text)
    timezone = Column(String, default="UTC")
    color = Column(String, default="#4f8cff")  # UI accent color
    is_default = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)

    # ── Deliverability config ──
    tracking_domain = Column(String)  # e.g. "track.acmecorp.com" - per-workspace tracking
    company_name = Column(String)  # appears in unsubscribe footer
    company_address = Column(String)  # CAN-SPAM compliance: physical address in footer
    unsubscribe_footer_html = Column(Text)  # custom footer; {{unsubscribe_link}} gets replaced
    domain_send_limit_per_hour = Column(Integer, default=20)  # emails/hour to same recipient domain

    # ── Tracking toggles (off improves inbox placement during warmup) ──
    enable_open_tracking = Column(Boolean, default=True)
    enable_click_tracking = Column(Boolean, default=True)
    plain_text_only = Column(Boolean, default=False)  # send text/plain only, no HTML

    # ── Integrations ──
    webhook_url = Column(String)  # Outgoing webhook for events (reply, click, bounce)
    webhook_secret = Column(String)  # HMAC secret for webhook verification
    calendar_link = Column(String)  # {{calendar_link}} template variable

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    email_accounts = relationship("EmailAccount", back_populates="workspace")
    leads = relationship("Lead", back_populates="workspace")
    campaigns = relationship("Campaign", back_populates="workspace")


# ── Email Accounts (your 25 warmed-up accounts) ──

class EmailAccount(Base):
    __tablename__ = "email_accounts"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    email = Column(String, unique=True, nullable=False)
    display_name = Column(String, nullable=False)
    smtp_host = Column(String, nullable=False)
    smtp_port = Column(Integer, default=587)
    smtp_username = Column(String, nullable=False)
    smtp_password = Column(String, nullable=False)  # encrypted in production
    imap_host = Column(String)
    imap_port = Column(Integer, default=993)
    provider = Column(String, default="google")  # google, microsoft, other
    daily_limit = Column(Integer, default=400)
    hourly_limit = Column(Integer, default=50)
    is_active = Column(Boolean, default=True)
    warmup_score = Column(Float, default=100.0)
    emails_sent_today = Column(Integer, default=0)
    emails_sent_this_hour = Column(Integer, default=0)
    last_sent_at = Column(DateTime)
    last_reset_date = Column(String)  # YYYY-MM-DD for daily counter reset

    # ── Warmup ──
    # Sender warmup tracking (when warmup STARTED for this account; drives ramp)
    warmup_started_at = Column(DateTime)
    warmup_enabled = Column(Boolean, default=True)  # send warmup mail from this account
    # Recipient role — Gmail/Outlook accounts the user controls, used as warmup destination
    is_warmup_recipient = Column(Boolean, default=False)

    created_at = Column(DateTime, default=utcnow)

    workspace = relationship("Workspace", back_populates="email_accounts")
    email_logs = relationship("EmailLog", back_populates="account")


# ── Leads ──

class Lead(Base):
    __tablename__ = "leads"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    email = Column(String, nullable=False)
    # validation_status: valid | invalid | risky | unknown | (None = not checked)
    validation_status = Column(String, index=True)
    validation_reason = Column(String)
    validation_checked_at = Column(DateTime)
    first_name = Column(String)
    last_name = Column(String)
    company = Column(String)
    title = Column(String)
    industry = Column(String)
    website = Column(String)
    phone = Column(String)
    linkedin = Column(String)
    location = Column(String)
    custom_fields = Column(JSON, default=dict)
    tags = Column(JSON, default=list)  # ["tag1", "tag2"]
    source = Column(String)  # csv_import, manual, api, scrape
    status = Column(String, default="new")  # new, contacted, replied, interested, not_interested, bounced, unsubscribed
    score = Column(Integer, default=0)  # lead scoring
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    workspace = relationship("Workspace", back_populates="leads")
    email_logs = relationship("EmailLog", back_populates="lead")

    __table_args__ = (
        Index("ix_leads_email", "email"),
        Index("ix_leads_status", "status"),
        Index("ix_leads_workspace_email", "workspace_id", "email"),
    )


# ── Campaigns ──

class Campaign(Base):
    __tablename__ = "campaigns"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    description = Column(Text)
    status = Column(String, default="draft")  # draft, active, paused, completed, archived
    campaign_type = Column(String, default="outbound")  # outbound, follow_up, nurture, re_engagement
    target_tags = Column(JSON, default=list)  # filter leads by tags
    target_statuses = Column(JSON, default=list)  # filter leads by status
    schedule_start = Column(DateTime)
    schedule_end = Column(DateTime)
    sending_window_start = Column(String, default="09:00")  # HH:MM local time
    sending_window_end = Column(String, default="17:00")
    sending_days = Column(JSON, default=lambda: [0, 1, 2, 3, 4])  # Mon-Fri
    timezone = Column(String, default="UTC")
    account_ids = Column(JSON, default=list)  # which email accounts to use
    total_sent = Column(Integer, default=0)
    total_opened = Column(Integer, default=0)
    total_clicked = Column(Integer, default=0)
    total_replied = Column(Integer, default=0)
    total_bounced = Column(Integer, default=0)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    workspace = relationship("Workspace", back_populates="campaigns")
    steps = relationship("CampaignStep", back_populates="campaign", order_by="CampaignStep.step_order")
    email_logs = relationship("EmailLog", back_populates="campaign")


class CampaignStep(Base):
    __tablename__ = "campaign_steps"

    id = Column(String, primary_key=True, default=gen_id)
    campaign_id = Column(String, ForeignKey("campaigns.id"), nullable=False)
    step_order = Column(Integer, nullable=False)  # 1, 2, 3...
    step_type = Column(String, default="email")  # email, wait, condition
    subject = Column(String)
    body_html = Column(Text)
    body_text = Column(Text)
    delay_days = Column(Integer, default=0)  # wait N days after previous step
    delay_hours = Column(Integer, default=0)
    send_if = Column(String, default="always")  # always, no_reply, no_open, opened, clicked
    ab_variants = Column(JSON)  # [{"subject": "...", "body": "...", "weight": 50}, ...]
    created_at = Column(DateTime, default=utcnow)

    campaign = relationship("Campaign", back_populates="steps")


# ── Email Logs (every sent email) ──

class EmailLog(Base):
    __tablename__ = "email_logs"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    campaign_id = Column(String, ForeignKey("campaigns.id"))
    campaign_step_id = Column(String, ForeignKey("campaign_steps.id"))
    account_id = Column(String, ForeignKey("email_accounts.id"))
    lead_id = Column(String, ForeignKey("leads.id"))
    to_email = Column(String, nullable=False)
    from_email = Column(String, nullable=False)
    subject = Column(String)
    body_preview = Column(String)  # first 200 chars
    status = Column(String, default="queued")  # queued, sending, sent, failed, bounced
    error_message = Column(Text)
    message_id = Column(String)  # SMTP message-id for threading
    tracking_id = Column(String, default=gen_id)  # unique ID for open/click tracking
    opened = Column(Boolean, default=False)
    opened_at = Column(DateTime)
    clicked = Column(Boolean, default=False)
    clicked_at = Column(DateTime)
    replied = Column(Boolean, default=False)
    replied_at = Column(DateTime)
    sent_at = Column(DateTime)
    created_at = Column(DateTime, default=utcnow)

    campaign = relationship("Campaign", back_populates="email_logs")
    lead = relationship("Lead", back_populates="email_logs")
    account = relationship("EmailAccount", back_populates="email_logs")
    tracking_events = relationship("TrackingEvent", back_populates="email_log")

    __table_args__ = (
        Index("ix_email_logs_status", "status"),
        Index("ix_email_logs_tracking_id", "tracking_id"),
        Index("ix_email_logs_campaign_lead", "campaign_id", "lead_id"),
    )


# ── Tracking Events ──

class TrackingEvent(Base):
    __tablename__ = "tracking_events"

    id = Column(String, primary_key=True, default=gen_id)
    email_log_id = Column(String, ForeignKey("email_logs.id"))
    event_type = Column(String, nullable=False)  # open, click, reply, bounce, unsubscribe
    ip_address = Column(String)
    user_agent = Column(String)
    link_url = Column(String)  # for click events
    raw_data = Column(JSON)
    created_at = Column(DateTime, default=utcnow)

    email_log = relationship("EmailLog", back_populates="tracking_events")

    __table_args__ = (
        Index("ix_tracking_event_type", "event_type"),
    )


# ── Suppression List (bounces, unsubscribes, complaints) ──

class User(Base):
    """Login user (dashboard access)."""
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=gen_id)
    username = Column(String, unique=True, nullable=False, index=True)
    email = Column(String, index=True)
    password_hash = Column(String, nullable=False)
    name = Column(String)
    role = Column(String, default="admin")  # admin, member, viewer
    is_active = Column(Boolean, default=True)
    last_login_at = Column(DateTime)
    created_at = Column(DateTime, default=utcnow)


class Reply(Base):
    """A real reply received in the unibox (workspace-scoped)."""
    __tablename__ = "replies"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    account_id = Column(String, ForeignKey("email_accounts.id"), index=True)  # account that received it
    email_log_id = Column(String, ForeignKey("email_logs.id"), index=True)  # original email this is replying to
    lead_id = Column(String, ForeignKey("leads.id"), index=True)
    campaign_id = Column(String, ForeignKey("campaigns.id"), index=True)

    from_email = Column(String, nullable=False, index=True)
    from_name = Column(String)
    to_email = Column(String)  # which of our accounts received it
    subject = Column(String)
    body_text = Column(Text)
    body_html = Column(Text)
    snippet = Column(String)  # first 200 chars for list view

    message_id = Column(String, index=True)
    in_reply_to = Column(String)
    refs = Column(Text)  # References header

    is_read = Column(Boolean, default=False, index=True)
    is_archived = Column(Boolean, default=False)
    is_starred = Column(Boolean, default=False)
    sentiment = Column(String)  # positive | neutral | negative | unknown

    # AI-drafted reply (sits in DB until user approves)
    ai_classification = Column(String)  # positive | interested | objection | not_interested | unsubscribe | question | spam | other
    ai_draft_subject = Column(String)
    ai_draft_body_html = Column(Text)
    ai_drafted_at = Column(DateTime)
    ai_draft_sent = Column(Boolean, default=False)
    ai_action = Column(String)  # what AI recommended: send_draft | auto_unsubscribe | escalate | ignore

    received_at = Column(DateTime, index=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (
        Index("ix_replies_ws_received", "workspace_id", "received_at"),
        Index("ix_replies_ws_unread", "workspace_id", "is_read"),
    )


class APIKey(Base):
    """API keys for external integrations (workspace-scoped)."""
    __tablename__ = "api_keys"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)  # human-readable label
    key_hash = Column(String, nullable=False, index=True)  # sha256 of actual key
    key_preview = Column(String)  # first 8 chars for UI display
    last_used_at = Column(DateTime)
    revoked = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)


class Segment(Base):
    """Saved lead filter (dynamic segment) — workspace-scoped."""
    __tablename__ = "segments"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    rules = Column(JSON, default=list)  # [{"field": "industry", "op": "eq", "value": "SaaS"}, ...]
    created_at = Column(DateTime, default=utcnow)


class Suppression(Base):
    __tablename__ = "suppressions"

    id = Column(String, primary_key=True, default=gen_id)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    email = Column(String, nullable=False)
    reason = Column(String, nullable=False)  # bounce, unsubscribe, complaint, manual
    source = Column(String)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (
        Index("ix_suppression_email", "email"),
        Index("ix_suppression_workspace_email", "workspace_id", "email", unique=True),
    )
