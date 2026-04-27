"""
Integrations:
  • Slack alerts (system-wide)
  • Outgoing webhooks (per-workspace) - fire on reply/click/bounce
  • API key generation + verification
  • Lead segments (dynamic filters)
  • A/B test auto-winner picking
  • GDPR data export
  • Lead enrichment stub (Apollo/Hunter)
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone, timedelta
from typing import Optional

import httpx
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_

from src.core.models import (
    Workspace, APIKey, Segment, Lead, EmailLog, Campaign, CampaignStep,
    Suppression, EmailAccount, utcnow,
)

logger = logging.getLogger("prime_emails.integrations")


# ─────────────────────────────────────────────────────────────
# Slack Alerts (system-wide)
# ─────────────────────────────────────────────────────────────

SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")


def slack_alert(message: str, level: str = "info", details: dict | None = None):
    """Post a Slack alert. Non-blocking on failure."""
    if not SLACK_WEBHOOK_URL:
        return
    try:
        emoji = {"error": ":rotating_light:", "warning": ":warning:", "info": ":information_source:"}.get(level, "")
        text = f"{emoji} *PrimeMailer*: {message}"
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
        if details:
            detail_text = "\n".join(f"• *{k}*: {v}" for k, v in details.items())
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": detail_text}})
        with httpx.Client(timeout=5.0) as c:
            c.post(SLACK_WEBHOOK_URL, json={"text": text, "blocks": blocks})
    except Exception as e:
        logger.warning(f"Slack alert failed: {e}")


# ─────────────────────────────────────────────────────────────
# Outgoing Webhooks (per-workspace)
# ─────────────────────────────────────────────────────────────

def fire_webhook(db: Session, workspace_id: str, event: str, data: dict) -> bool:
    """Fire an outgoing webhook for a workspace event."""
    ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    if not ws or not ws.webhook_url:
        return False

    payload = {
        "event": event,
        "workspace_id": workspace_id,
        "workspace_name": ws.name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
    body = json.dumps(payload).encode()

    headers = {"Content-Type": "application/json", "User-Agent": "PrimeMailer-Webhook/1.0"}
    if ws.webhook_secret:
        sig = hmac.new(ws.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        headers["X-PrimeMailer-Signature"] = f"sha256={sig}"

    try:
        with httpx.Client(timeout=10.0) as c:
            resp = c.post(ws.webhook_url, content=body, headers=headers)
            logger.info(f"Webhook {event} → {ws.webhook_url}: {resp.status_code}")
            return resp.status_code < 400
    except Exception as e:
        logger.error(f"Webhook delivery failed: {e}")
        return False


# ─────────────────────────────────────────────────────────────
# API Keys
# ─────────────────────────────────────────────────────────────

def generate_api_key() -> tuple[str, str, str]:
    """Generate a new API key. Returns (raw_key, hash, preview)."""
    raw = "pmk_" + secrets.token_urlsafe(32)
    h = hashlib.sha256(raw.encode()).hexdigest()
    preview = raw[:12] + "..."
    return raw, h, preview


def verify_api_key(db: Session, raw_key: str) -> APIKey | None:
    """Look up an API key. Returns the APIKey row or None if invalid/revoked."""
    if not raw_key or not raw_key.startswith("pmk_"):
        return None
    h = hashlib.sha256(raw_key.encode()).hexdigest()
    key = db.query(APIKey).filter(
        APIKey.key_hash == h,
        APIKey.revoked == False,
    ).first()
    if key:
        key.last_used_at = utcnow()
        db.commit()
    return key


# ─────────────────────────────────────────────────────────────
# Segments (dynamic lead filters)
# ─────────────────────────────────────────────────────────────

def evaluate_segment(db: Session, segment_id: str) -> list[Lead]:
    """Evaluate a segment's rules and return matching leads."""
    seg = db.query(Segment).filter(Segment.id == segment_id).first()
    if not seg:
        return []

    q = db.query(Lead).filter(Lead.workspace_id == seg.workspace_id)
    for rule in (seg.rules or []):
        field = rule.get("field")
        op = rule.get("op", "eq")
        value = rule.get("value")
        col = getattr(Lead, field, None)
        if col is None:
            continue
        if op == "eq":
            q = q.filter(col == value)
        elif op == "ne":
            q = q.filter(col != value)
        elif op == "in":
            q = q.filter(col.in_(value))
        elif op == "contains":
            q = q.filter(col.ilike(f"%{value}%"))
        elif op == "starts_with":
            q = q.filter(col.ilike(f"{value}%"))
        elif op == "is_set":
            q = q.filter(col.isnot(None))
        elif op == "is_empty":
            q = q.filter(or_(col.is_(None), col == ""))

    return q.all()


# ─────────────────────────────────────────────────────────────
# A/B Test Auto-Winner
# ─────────────────────────────────────────────────────────────

def pick_ab_winner(db: Session, campaign_step_id: str, min_sends: int = 50) -> dict:
    """
    Analyze A/B variant performance for a step. If one variant clearly wins
    (and has min_sends), return its index and stats.
    """
    step = db.query(CampaignStep).filter(CampaignStep.id == campaign_step_id).first()
    if not step or not step.ab_variants or len(step.ab_variants) < 2:
        return {"status": "no_test", "reason": "Step has no A/B variants"}

    # NOTE: variant tracking would require recording which variant per send.
    # For a simple heuristic, look at all sends from this step and split by subject
    # match (assumes variants have unique subjects).
    logs = (
        db.query(EmailLog)
        .filter(EmailLog.campaign_step_id == campaign_step_id, EmailLog.status == "sent")
        .all()
    )

    if len(logs) < min_sends:
        return {"status": "insufficient_data", "sends": len(logs), "needed": min_sends}

    by_subject = {}
    for log in logs:
        s = log.subject or ""
        if s not in by_subject:
            by_subject[s] = {"sends": 0, "opens": 0, "clicks": 0, "replies": 0}
        by_subject[s]["sends"] += 1
        if log.opened: by_subject[s]["opens"] += 1
        if log.clicked: by_subject[s]["clicks"] += 1
        if log.replied: by_subject[s]["replies"] += 1

    # Score = open_rate * 1 + click_rate * 2 + reply_rate * 5
    ranked = []
    for subject, m in by_subject.items():
        sends = max(1, m["sends"])
        score = (m["opens"]/sends * 1) + (m["clicks"]/sends * 2) + (m["replies"]/sends * 5)
        ranked.append({"subject": subject, "stats": m, "score": round(score, 3),
                       "open_rate": round(m["opens"]/sends * 100, 1),
                       "reply_rate": round(m["replies"]/sends * 100, 1)})
    ranked.sort(key=lambda x: x["score"], reverse=True)

    return {
        "status": "ranked", "min_sends": min_sends,
        "total_sends": len(logs),
        "winner": ranked[0] if ranked else None,
        "ranking": ranked,
    }


# ─────────────────────────────────────────────────────────────
# GDPR Data Export
# ─────────────────────────────────────────────────────────────

def export_lead_data(db: Session, email: str) -> dict:
    """Export ALL data we have on a single email address (for GDPR requests)."""
    email = email.lower()

    leads = db.query(Lead).filter(Lead.email == email).all()
    logs = db.query(EmailLog).filter(EmailLog.to_email == email).all()
    suppressions = db.query(Suppression).filter(Suppression.email == email).all()

    return {
        "email": email,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "leads": [
            {
                "id": l.id, "workspace_id": l.workspace_id,
                "first_name": l.first_name, "last_name": l.last_name,
                "company": l.company, "title": l.title, "industry": l.industry,
                "phone": l.phone, "linkedin": l.linkedin, "location": l.location,
                "tags": l.tags, "status": l.status, "score": l.score,
                "source": l.source,
                "created_at": str(l.created_at), "updated_at": str(l.updated_at),
            }
            for l in leads
        ],
        "email_logs": [
            {
                "id": el.id, "workspace_id": el.workspace_id,
                "from": el.from_email, "subject": el.subject,
                "status": el.status, "sent_at": str(el.sent_at) if el.sent_at else None,
                "opened": el.opened, "opened_at": str(el.opened_at) if el.opened_at else None,
                "clicked": el.clicked, "replied": el.replied,
            }
            for el in logs
        ],
        "suppressions": [
            {"reason": s.reason, "source": s.source, "created_at": str(s.created_at)}
            for s in suppressions
        ],
    }


def delete_lead_data(db: Session, email: str) -> dict:
    """Delete ALL data for an email (right-to-erasure)."""
    email = email.lower()
    leads_count = db.query(Lead).filter(Lead.email == email).delete(synchronize_session=False)
    logs_count = db.query(EmailLog).filter(EmailLog.to_email == email).delete(synchronize_session=False)
    sup_count = db.query(Suppression).filter(Suppression.email == email).delete(synchronize_session=False)

    # Add a permanent suppression so we never email again
    db.add(Suppression(
        workspace_id=db.query(Workspace).filter(Workspace.is_default == True).first().id,
        email=email, reason="manual", source="gdpr_erasure",
    ))
    db.commit()

    return {
        "email": email, "leads_deleted": leads_count,
        "email_logs_deleted": logs_count, "suppressions_deleted": sup_count,
        "added_to_suppression": True,
    }


# ─────────────────────────────────────────────────────────────
# Lead Enrichment Stub (Apollo/Hunter integration point)
# ─────────────────────────────────────────────────────────────

def enrich_lead(db: Session, lead_id: str) -> dict:
    """
    Stub for Apollo/Hunter/Clearbit integration.
    Set ENRICHMENT_PROVIDER + ENRICHMENT_API_KEY env vars to enable.
    """
    provider = os.getenv("ENRICHMENT_PROVIDER", "").lower()
    api_key = os.getenv("ENRICHMENT_API_KEY", "")
    if not provider or not api_key:
        return {"status": "no_provider", "message": "Set ENRICHMENT_PROVIDER + ENRICHMENT_API_KEY env vars"}

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        return {"status": "not_found"}

    # Future: integrate apollo/hunter/clearbit
    return {"status": "provider_not_implemented", "provider": provider, "lead": lead.email}
