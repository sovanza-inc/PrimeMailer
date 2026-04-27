"""
SMTP Sending Engine with smart account rotation and rate limiting.
Handles 25 accounts × 400 emails/day = 10K emails/day target.
"""
import asyncio
import logging
import os
import random
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid

import aiosmtplib
from sqlalchemy.orm import Session

from src.core.models import EmailAccount, EmailLog, Lead, Suppression, Workspace, utcnow
from src.core.deliverability import (
    expand_spintax, inject_footer_if_missing, validate_syntax,
    has_mx_record, DomainRateLimiter, html_to_text,
)
from src.core.tracking import TrackingManager

logger = logging.getLogger("prime_emails.sender")

DELAY_BETWEEN_EMAILS = int(os.getenv("DELAY_BETWEEN_EMAILS_SEC", "15"))
DEFAULT_TRACKING_DOMAIN = os.getenv("TRACKING_DOMAIN", "https://primemailer.sovanza.net")
ENABLE_OPEN_TRACKING = os.getenv("ENABLE_OPEN_TRACKING", "true").lower() == "true"
ENABLE_CLICK_TRACKING = os.getenv("ENABLE_CLICK_TRACKING", "true").lower() == "true"


class AccountRotator:
    """Round-robin account selection with rate limit awareness, scoped to a workspace."""

    def __init__(self, db: Session, workspace_id: str):
        self.db = db
        self.workspace_id = workspace_id
        self._reset_stale_counters()

    def _reset_stale_counters(self):
        """Reset daily counters for accounts whose last_reset_date is not today."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        stale = (
            self.db.query(EmailAccount)
            .filter(
                EmailAccount.workspace_id == self.workspace_id,
                EmailAccount.is_active == True,
                (EmailAccount.last_reset_date != today) | (EmailAccount.last_reset_date == None),
            )
            .all()
        )
        for acc in stale:
            acc.emails_sent_today = 0
            acc.emails_sent_this_hour = 0
            acc.last_reset_date = today
        if stale:
            self.db.commit()

    def get_available_accounts(self) -> list[EmailAccount]:
        """Get accounts (in this workspace) that haven't hit their daily or hourly limits."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        accounts = (
            self.db.query(EmailAccount)
            .filter(
                EmailAccount.workspace_id == self.workspace_id,
                EmailAccount.is_active == True,
                EmailAccount.last_reset_date == today,
                EmailAccount.emails_sent_today < EmailAccount.daily_limit,
                EmailAccount.emails_sent_this_hour < EmailAccount.hourly_limit,
            )
            .all()
        )
        random.shuffle(accounts)
        return accounts

    def pick_account(self) -> EmailAccount | None:
        accounts = self.get_available_accounts()
        if not accounts:
            return None
        return min(accounts, key=lambda a: a.emails_sent_today)

    def record_send(self, account: EmailAccount):
        """Increment counters after a successful send."""
        account.emails_sent_today += 1
        account.emails_sent_this_hour += 1
        account.last_sent_at = utcnow()
        self.db.commit()


class EmailSender:
    """Async SMTP email sender (workspace-scoped) with deliverability features."""

    def __init__(self, db: Session, workspace_id: str):
        self.db = db
        self.workspace_id = workspace_id
        self.rotator = AccountRotator(db, workspace_id)
        self._workspace = db.query(Workspace).filter(Workspace.id == workspace_id).first()

    def _tracking_base(self) -> str:
        """Get the tracking URL base for this workspace (custom domain or default)."""
        if self._workspace and self._workspace.tracking_domain:
            d = self._workspace.tracking_domain.rstrip("/")
            if not d.startswith("http"):
                d = "https://" + d
            return d
        return DEFAULT_TRACKING_DOMAIN.rstrip("/")

    def _unsubscribe_link(self, tracking_id: str) -> str:
        return f"{self._tracking_base()}/unsubscribe/{tracking_id}"

    def _mailto_unsubscribe(self) -> str | None:
        """Mailto unsubscribe target (RFC 8058 requires both http and mailto for one-click)."""
        # Use first active sending account in workspace
        account = self.rotator.pick_account() if False else (
            self.db.query(EmailAccount)
            .filter(
                EmailAccount.workspace_id == self.workspace_id,
                EmailAccount.is_active == True,
            )
            .first()
        )
        if account:
            return f"mailto:{account.email}?subject=unsubscribe"
        return None

    def is_suppressed(self, email: str) -> bool:
        """Check if email is on this workspace's suppression list."""
        return (
            self.db.query(Suppression)
            .filter(
                Suppression.workspace_id == self.workspace_id,
                Suppression.email == email.lower(),
            )
            .first()
            is not None
        )

    def _build_message(
        self,
        account: EmailAccount,
        to_email: str,
        subject: str,
        body_html: str,
        body_text: str | None = None,
        tracking_pixel: str | None = None,
        tracking_id: str | None = None,
        plain_text_only: bool = False,
    ) -> MIMEText | MIMEMultipart:
        """Build a MIME email message with RFC 8058 unsubscribe headers."""

        # Common headers (set on whichever container we end up using)
        def _set_headers(m):
            m["From"] = formataddr((account.display_name, account.email))
            m["To"] = to_email
            m["Subject"] = subject
            m["Message-ID"] = make_msgid(domain=account.email.split("@")[1])
            m["X-Mailer"] = "PrimeMailer/1.0"
            if tracking_id:
                unsub_url = self._unsubscribe_link(tracking_id)
                mailto = self._mailto_unsubscribe()
                unsub_targets = [f"<{unsub_url}>"]
                if mailto:
                    unsub_targets.append(f"<{mailto}>")
                m["List-Unsubscribe"] = ", ".join(unsub_targets)
                m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

        if plain_text_only:
            # Single text/plain MIME — no HTML alternative at all
            msg = MIMEText(body_text or "", "plain", "utf-8")
            _set_headers(msg)
            return msg

        msg = MIMEMultipart("alternative")
        _set_headers(msg)
        if body_text:
            msg.attach(MIMEText(body_text, "plain", "utf-8"))
        html = body_html + (tracking_pixel or "")
        msg.attach(MIMEText(html, "html", "utf-8"))
        return msg

    def _failed_log(self, to_email, subject, error, campaign_id, campaign_step_id, lead_id) -> EmailLog:
        """Helper to create and persist a failed log entry."""
        log = EmailLog(
            workspace_id=self.workspace_id,
            to_email=to_email, from_email="not_sent", subject=subject,
            status="failed", error_message=error,
            campaign_id=campaign_id, campaign_step_id=campaign_step_id, lead_id=lead_id,
        )
        self.db.add(log)
        self.db.commit()
        return log

    async def send_one(
        self,
        to_email: str,
        subject: str,
        body_html: str,
        body_text: str | None = None,
        campaign_id: str | None = None,
        campaign_step_id: str | None = None,
        lead_id: str | None = None,
        tracking_pixel: str | None = None,
        skip_validation: bool = False,
        skip_footer: bool = False,
    ) -> EmailLog:
        """Send a single email with full deliverability pipeline."""
        to_email = to_email.strip().lower()

        # ── 1. Validate recipient syntax ──
        if not skip_validation:
            ok, reason = validate_syntax(to_email)
            if not ok:
                return self._failed_log(to_email, subject, f"invalid_syntax:{reason}",
                                         campaign_id, campaign_step_id, lead_id)
            domain = to_email.split("@", 1)[1]
            if not has_mx_record(domain):
                return self._failed_log(to_email, subject, f"no_mx_record:{domain}",
                                         campaign_id, campaign_step_id, lead_id)

        # ── 2. Check suppression list ──
        if self.is_suppressed(to_email):
            return self._failed_log(to_email, subject, "Email is on suppression list",
                                     campaign_id, campaign_step_id, lead_id)

        # ── 3. Per-recipient-domain rate limit ──
        domain_limit = (self._workspace.domain_send_limit_per_hour
                         if self._workspace and self._workspace.domain_send_limit_per_hour
                         else 20)
        ok, reason = DomainRateLimiter.can_send(self.workspace_id, to_email, domain_limit)
        if not ok:
            return self._failed_log(to_email, subject, reason,
                                     campaign_id, campaign_step_id, lead_id)

        # ── 4. Pick a sending account ──
        account = self.rotator.pick_account()
        if not account:
            return self._failed_log(to_email, subject, "No available sending accounts (all at limit)",
                                     campaign_id, campaign_step_id, lead_id)

        # ── 5. Apply spintax to subject and body (each send unique) ──
        rendered_subject = expand_spintax(subject)
        rendered_html = expand_spintax(body_html or "")
        rendered_text = expand_spintax(body_text) if body_text else None

        # ── 6. Create log entry first (need tracking_id for unsub link) ──
        log = EmailLog(
            workspace_id=self.workspace_id,
            campaign_id=campaign_id,
            campaign_step_id=campaign_step_id,
            account_id=account.id,
            lead_id=lead_id,
            to_email=to_email,
            from_email=account.email,
            subject=rendered_subject,
            body_preview=rendered_html[:200] if rendered_html else "",
            status="sending",
        )
        self.db.add(log)
        self.db.flush()  # populate tracking_id

        # ── 7. Auto-inject unsubscribe footer using log's tracking_id ──
        if not skip_footer:
            unsub_link = self._unsubscribe_link(log.tracking_id)
            company_name = (self._workspace.company_name
                            if self._workspace and self._workspace.company_name
                            else (self._workspace.name if self._workspace else ""))
            company_addr = (self._workspace.company_address
                            if self._workspace else "")
            custom_footer = (self._workspace.unsubscribe_footer_html
                             if self._workspace else None)
            rendered_html = inject_footer_if_missing(
                rendered_html, unsub_link,
                company_name=company_name, company_address=company_addr,
                custom_footer_html=custom_footer,
            )

        # ── Determine tracking flags (workspace > env default) ──
        ws_click = (self._workspace.enable_click_tracking
                    if self._workspace and self._workspace.enable_click_tracking is not None
                    else ENABLE_CLICK_TRACKING)
        ws_open = (self._workspace.enable_open_tracking
                   if self._workspace and self._workspace.enable_open_tracking is not None
                   else ENABLE_OPEN_TRACKING)

        # ── 7b. Rewrite links for click tracking ──
        if ws_click and rendered_html:
            base = self._tracking_base()
            import re as _re
            def _wrap_href(m):
                url = m.group(1)
                if "unsubscribe" in url.lower() or "track/" in url.lower():
                    return m.group(0)
                from urllib.parse import quote
                return f'href="{base}/track/click/{log.tracking_id}?url={quote(url)}"'
            rendered_html = _re.sub(r'href="([^"]+)"', _wrap_href, rendered_html)

        # ── 7c. Build open-tracking pixel (auto unless caller explicitly passed one) ──
        auto_pixel = ""
        if ws_open and not tracking_pixel:
            auto_pixel = (
                f'<img src="{self._tracking_base()}/track/open/{log.tracking_id}" '
                f'width="1" height="1" alt="" style="display:none;border:0" />'
            )

        # ── 8. Build MIME — text-only or multipart ──
        plain_text_only = bool(self._workspace and self._workspace.plain_text_only)
        if plain_text_only:
            # Convert HTML to clean plain text + add simple unsub line if not present
            text_body = html_to_text(rendered_html)
            if "unsubscribe" not in text_body.lower():
                unsub_link = self._unsubscribe_link(log.tracking_id)
                text_body = f"{text_body}\n\n--\nUnsubscribe: {unsub_link}"
            msg = self._build_message(
                account, to_email, rendered_subject, "", text_body,
                None, tracking_id=log.tracking_id, plain_text_only=True,
            )
            log.body_preview = text_body[:200]
        else:
            msg = self._build_message(
                account, to_email, rendered_subject, rendered_html, rendered_text,
                tracking_pixel or auto_pixel, tracking_id=log.tracking_id,
            )
        log.message_id = msg["Message-ID"]
        self.db.commit()

        # Send via SMTP
        try:
            await aiosmtplib.send(
                msg,
                hostname=account.smtp_host,
                port=account.smtp_port,
                username=account.smtp_username,
                password=account.smtp_password,
                start_tls=True,
            )
            log.status = "sent"
            log.sent_at = utcnow()
            self.rotator.record_send(account)
            DomainRateLimiter.record_send(self.workspace_id, to_email)
            logger.info(f"Sent to {to_email} via {account.email}")
        except Exception as e:
            log.status = "failed"
            log.error_message = str(e)[:500]
            logger.error(f"Failed sending to {to_email} via {account.email}: {e}")

        self.db.commit()
        return log

    async def send_batch(
        self,
        emails: list[dict],
        campaign_id: str | None = None,
        campaign_step_id: str | None = None,
        delay: int | None = None,
    ) -> list[EmailLog]:
        """
        Send a batch of emails with throttling.
        Each item: {"to_email", "subject", "body_html", "body_text", "lead_id", "tracking_pixel"}
        """
        delay = delay or DELAY_BETWEEN_EMAILS
        results = []

        for i, email_data in enumerate(emails):
            log = await self.send_one(
                to_email=email_data["to_email"],
                subject=email_data["subject"],
                body_html=email_data["body_html"],
                body_text=email_data.get("body_text"),
                campaign_id=campaign_id,
                campaign_step_id=campaign_step_id,
                lead_id=email_data.get("lead_id"),
                tracking_pixel=email_data.get("tracking_pixel"),
            )
            results.append(log)

            # Throttle between sends (randomize slightly to look natural)
            if i < len(emails) - 1:
                jitter = random.uniform(0.5, 1.5)
                await asyncio.sleep(delay * jitter)

        return results

    def get_daily_stats(self) -> dict:
        """Get today's sending statistics for this workspace."""
        accounts = (
            self.db.query(EmailAccount)
            .filter(
                EmailAccount.workspace_id == self.workspace_id,
                EmailAccount.is_active == True,
            )
            .all()
        )
        total_sent = sum(a.emails_sent_today for a in accounts)
        total_capacity = sum(a.daily_limit for a in accounts)
        return {
            "total_sent_today": total_sent,
            "total_capacity": total_capacity,
            "remaining": total_capacity - total_sent,
            "accounts_active": len(accounts),
            "accounts_at_limit": len([a for a in accounts if a.emails_sent_today >= a.daily_limit]),
            "per_account": [
                {
                    "email": a.email,
                    "sent_today": a.emails_sent_today,
                    "daily_limit": a.daily_limit,
                    "remaining": a.daily_limit - a.emails_sent_today,
                }
                for a in accounts
            ],
        }
