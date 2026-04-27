"""
Tracking system: open pixels, click tracking, reply detection, bounce handling.
"""
import logging
import re
import os
from datetime import datetime, timezone
from urllib.parse import quote, unquote

from sqlalchemy.orm import Session

from src.core.models import EmailLog, TrackingEvent, Suppression, Lead, utcnow

logger = logging.getLogger("prime_emails.tracking")

TRACKING_DOMAIN = os.getenv("TRACKING_DOMAIN", "https://yourdomain.com")


class TrackingManager:
    """Tracking is keyed by unique tracking_id, so it's not workspace-scoped at write time.
    For analytics queries, pass workspace_id."""

    def __init__(self, db: Session, workspace_id: str | None = None):
        self.db = db
        self.workspace_id = workspace_id

    # ── Open Tracking ──

    def record_open(self, tracking_id: str, ip: str = None, user_agent: str = None) -> bool:
        """Record an email open event. Returns True if found."""
        log = self.db.query(EmailLog).filter(EmailLog.tracking_id == tracking_id).first()
        if not log:
            return False

        event = TrackingEvent(
            email_log_id=log.id, event_type="open",
            ip_address=ip, user_agent=user_agent,
        )
        self.db.add(event)

        is_first_open = not log.opened
        if is_first_open:
            log.opened = True
            log.opened_at = utcnow()

        self.db.commit()
        logger.info(f"Open tracked: {log.to_email} (tracking_id={tracking_id})")

        # Fire webhook on first open
        if is_first_open:
            try:
                from src.core.integrations import fire_webhook
                fire_webhook(self.db, log.workspace_id, "email.opened", {
                    "to": log.to_email, "subject": log.subject,
                    "campaign_id": log.campaign_id, "tracking_id": log.tracking_id,
                })
            except Exception:
                pass
        return True

    # ── Click Tracking ──

    def rewrite_links(self, html: str, tracking_id: str) -> str:
        """Replace links in HTML with tracked redirect URLs."""
        def replace_link(match):
            original_url = match.group(1)
            # Don't track unsubscribe links
            if "unsubscribe" in original_url.lower():
                return match.group(0)
            tracked_url = f"{TRACKING_DOMAIN}/track/click/{tracking_id}?url={quote(original_url)}"
            return f'href="{tracked_url}"'

        return re.sub(r'href="([^"]+)"', replace_link, html)

    def record_click(self, tracking_id: str, url: str, ip: str = None, user_agent: str = None) -> str | None:
        """Record a click event. Returns the original URL for redirect."""
        log = self.db.query(EmailLog).filter(EmailLog.tracking_id == tracking_id).first()
        if not log:
            return None

        original_url = unquote(url)

        event = TrackingEvent(
            email_log_id=log.id,
            event_type="click",
            ip_address=ip,
            user_agent=user_agent,
            link_url=original_url,
        )
        self.db.add(event)

        if not log.clicked:
            log.clicked = True
            log.clicked_at = utcnow()

        # Also mark as opened if not already
        if not log.opened:
            log.opened = True
            log.opened_at = utcnow()

        self.db.commit()
        logger.info(f"Click tracked: {log.to_email} -> {original_url}")
        return original_url

    # ── Reply Detection ──

    def record_reply(self, message_id: str = None, to_email: str = None, lead_email: str = None) -> bool:
        """Record a reply. Match by message_id or from/to emails."""
        log = None
        if message_id:
            log = self.db.query(EmailLog).filter(EmailLog.message_id == message_id).first()
        if not log and lead_email:
            log = (
                self.db.query(EmailLog)
                .filter(EmailLog.to_email == lead_email, EmailLog.status == "sent")
                .order_by(EmailLog.sent_at.desc())
                .first()
            )

        if not log:
            return False

        event = TrackingEvent(
            email_log_id=log.id,
            event_type="reply",
        )
        self.db.add(event)

        is_first = not log.replied
        log.replied = True
        log.replied_at = utcnow()

        if log.lead_id:
            lead = self.db.query(Lead).filter(Lead.id == log.lead_id).first()
            if lead:
                lead.status = "replied"
                lead.updated_at = utcnow()

        self.db.commit()
        logger.info(f"Reply detected from {log.to_email}")

        if is_first:
            try:
                from src.core.integrations import fire_webhook
                fire_webhook(self.db, log.workspace_id, "email.replied", {
                    "from": log.to_email, "subject": log.subject,
                    "campaign_id": log.campaign_id, "tracking_id": log.tracking_id,
                })
            except Exception:
                pass
        return True

    # ── Bounce Handling ──

    def record_bounce(self, to_email: str, bounce_type: str = "hard", error: str = None) -> bool:
        """Record a bounce and add to suppression list (within the email's workspace)."""
        log = (
            self.db.query(EmailLog)
            .filter(EmailLog.to_email == to_email.lower(), EmailLog.status == "sent")
            .order_by(EmailLog.sent_at.desc())
            .first()
        )

        if log:
            event = TrackingEvent(
                email_log_id=log.id,
                event_type="bounce",
                raw_data={"bounce_type": bounce_type, "error": error},
            )
            self.db.add(event)
            log.status = "bounced"
            ws_id = log.workspace_id
        else:
            ws_id = self.workspace_id

        if bounce_type == "hard" and ws_id:
            existing = self.db.query(Suppression).filter(
                Suppression.workspace_id == ws_id,
                Suppression.email == to_email.lower(),
            ).first()
            if not existing:
                self.db.add(Suppression(
                    workspace_id=ws_id,
                    email=to_email.lower(),
                    reason="bounce",
                    source=f"hard_bounce: {error or 'unknown'}",
                ))

            lead = self.db.query(Lead).filter(
                Lead.workspace_id == ws_id,
                Lead.email == to_email.lower(),
            ).first()
            if lead:
                lead.status = "bounced"

        self.db.commit()
        logger.info(f"Bounce recorded: {to_email} ({bounce_type})")

        if ws_id:
            try:
                from src.core.integrations import fire_webhook
                fire_webhook(self.db, ws_id, "email.bounced", {
                    "to": to_email, "bounce_type": bounce_type, "error": error,
                })
            except Exception:
                pass
        return True

    # ── Unsubscribe ──

    def record_unsubscribe(self, tracking_id: str = None, email: str = None) -> bool:
        """Process an unsubscribe request - scoped to the email's workspace."""
        log = None
        if tracking_id:
            log = self.db.query(EmailLog).filter(EmailLog.tracking_id == tracking_id).first()
            if log:
                email = log.to_email

        if not email:
            return False
        email = email.lower()
        ws_id = log.workspace_id if log else self.workspace_id
        if not ws_id:
            return False

        existing = self.db.query(Suppression).filter(
            Suppression.workspace_id == ws_id,
            Suppression.email == email,
        ).first()
        if not existing:
            self.db.add(Suppression(
                workspace_id=ws_id,
                email=email, reason="unsubscribe", source="user_request",
            ))

        lead = self.db.query(Lead).filter(
            Lead.workspace_id == ws_id,
            Lead.email == email,
        ).first()
        if lead:
            lead.status = "unsubscribed"

        self.db.commit()
        logger.info(f"Unsubscribe: {email}")
        return True

    # ── Analytics ──

    def get_tracking_summary(self, hours: int = 24) -> dict:
        """Get tracking events summary for the last N hours, scoped to workspace if set."""
        from datetime import timedelta
        cutoff = utcnow() - timedelta(hours=hours)

        q = self.db.query(TrackingEvent).filter(TrackingEvent.created_at >= cutoff)
        if self.workspace_id:
            q = q.join(EmailLog, TrackingEvent.email_log_id == EmailLog.id).filter(
                EmailLog.workspace_id == self.workspace_id
            )
        events = q.all()

        return {
            "period_hours": hours,
            "total_events": len(events),
            "opens": sum(1 for e in events if e.event_type == "open"),
            "clicks": sum(1 for e in events if e.event_type == "click"),
            "replies": sum(1 for e in events if e.event_type == "reply"),
            "bounces": sum(1 for e in events if e.event_type == "bounce"),
            "unsubscribes": sum(1 for e in events if e.event_type == "unsubscribe"),
        }
