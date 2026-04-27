"""
Campaign engine: multi-step sequences, scheduling, A/B testing, template rendering.
"""
import logging
import os
import random
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jinja2 import Template
from sqlalchemy.orm import Session
from sqlalchemy import func

from src.core.models import (
    Campaign, CampaignStep, EmailLog, Lead, EmailAccount, utcnow
)
from src.core.sender import EmailSender
from src.core.leads import LeadManager

logger = logging.getLogger("prime_emails.campaigns")

TRACKING_DOMAIN = os.getenv("TRACKING_DOMAIN", "https://yourdomain.com")
ENABLE_OPEN_TRACKING = os.getenv("ENABLE_OPEN_TRACKING", "true").lower() == "true"


class TemplateRenderer:
    """Render email templates with lead personalization."""

    @staticmethod
    def render(template_str: str, lead: Lead, extra_vars: dict | None = None) -> str:
        """Render a Jinja2 template with lead data."""
        variables = {
            "first_name": lead.first_name or "there",
            "last_name": lead.last_name or "",
            "full_name": f"{lead.first_name or ''} {lead.last_name or ''}".strip() or "there",
            "company": lead.company or "your company",
            "title": lead.title or "",
            "industry": lead.industry or "",
            "email": lead.email,
            "website": lead.website or "",
            "location": lead.location or "",
        }
        # Add custom fields
        if lead.custom_fields:
            variables.update(lead.custom_fields)
        if extra_vars:
            variables.update(extra_vars)

        try:
            return Template(template_str).render(**variables)
        except Exception as e:
            logger.error(f"Template render error: {e}")
            return template_str


class CampaignManager:
    def __init__(self, db: Session, workspace_id: str):
        self.db = db
        self.workspace_id = workspace_id
        self.sender = EmailSender(db, workspace_id)
        self.leads = LeadManager(db, workspace_id)
        self.renderer = TemplateRenderer()

    # ── CRUD ──

    def create_campaign(self, name: str, **kwargs) -> Campaign:
        campaign = Campaign(workspace_id=self.workspace_id, name=name, **kwargs)
        self.db.add(campaign)
        self.db.commit()
        self.db.refresh(campaign)
        return campaign

    def add_step(self, campaign_id: str, **kwargs) -> CampaignStep:
        # Verify campaign belongs to this workspace
        campaign = self.get_campaign(campaign_id)
        if not campaign:
            raise ValueError("Campaign not found in this workspace")
        max_order = (
            self.db.query(func.max(CampaignStep.step_order))
            .filter(CampaignStep.campaign_id == campaign_id)
            .scalar()
        ) or 0
        step = CampaignStep(campaign_id=campaign_id, step_order=max_order + 1, **kwargs)
        self.db.add(step)
        self.db.commit()
        self.db.refresh(step)
        return step

    def get_campaign(self, campaign_id: str) -> Campaign | None:
        return self.db.query(Campaign).filter(
            Campaign.id == campaign_id,
            Campaign.workspace_id == self.workspace_id,
        ).first()

    def list_campaigns(self, status: str | None = None) -> list[Campaign]:
        q = self.db.query(Campaign).filter(Campaign.workspace_id == self.workspace_id)
        if status:
            q = q.filter(Campaign.status == status)
        return q.order_by(Campaign.created_at.desc()).all()

    def update_campaign_status(self, campaign_id: str, status: str) -> Campaign | None:
        campaign = self.get_campaign(campaign_id)
        if campaign:
            campaign.status = status
            campaign.updated_at = utcnow()
            self.db.commit()
        return campaign

    def duplicate_campaign(self, campaign_id: str, new_name: str | None = None) -> Campaign | None:
        """Clone a campaign and all its steps."""
        original = self.get_campaign(campaign_id)
        if not original:
            return None
        clone = Campaign(
            workspace_id=self.workspace_id,
            name=new_name or f"{original.name} (copy)",
            description=original.description,
            campaign_type=original.campaign_type,
            target_tags=list(original.target_tags or []),
            target_statuses=list(original.target_statuses or []),
            sending_window_start=original.sending_window_start,
            sending_window_end=original.sending_window_end,
            sending_days=list(original.sending_days or []),
            timezone=original.timezone,
            account_ids=list(original.account_ids or []),
            status="draft",
        )
        self.db.add(clone)
        self.db.flush()
        for step in original.steps:
            self.db.add(CampaignStep(
                campaign_id=clone.id, step_order=step.step_order,
                step_type=step.step_type, subject=step.subject,
                body_html=step.body_html, body_text=step.body_text,
                delay_days=step.delay_days, delay_hours=step.delay_hours,
                send_if=step.send_if, ab_variants=step.ab_variants,
            ))
        self.db.commit()
        self.db.refresh(clone)
        return clone

    # ── A/B Testing ──

    def _pick_ab_variant(self, step: CampaignStep) -> dict | None:
        """Pick a random A/B variant based on weights."""
        if not step.ab_variants:
            return None
        variants = step.ab_variants
        weights = [v.get("weight", 50) for v in variants]
        return random.choices(variants, weights=weights, k=1)[0]

    # ── Execution ──

    def _make_tracking_pixel(self, tracking_id: str) -> str:
        if not ENABLE_OPEN_TRACKING:
            return ""
        return f'<img src="{TRACKING_DOMAIN}/track/open/{tracking_id}" width="1" height="1" style="display:none" />'

    def _should_send_step(self, step: CampaignStep, lead_id: str, campaign_id: str) -> bool:
        """Check if a lead should receive this step based on send_if condition."""
        if step.send_if == "always":
            return True

        prev_logs = (
            self.db.query(EmailLog)
            .filter(
                EmailLog.campaign_id == campaign_id,
                EmailLog.lead_id == lead_id,
                EmailLog.status == "sent",
            )
            .all()
        )
        if not prev_logs:
            return step.send_if == "always"

        has_reply = any(l.replied for l in prev_logs)
        has_open = any(l.opened for l in prev_logs)
        has_click = any(l.clicked for l in prev_logs)

        if step.send_if == "no_reply":
            return not has_reply
        elif step.send_if == "no_open":
            return not has_open
        elif step.send_if == "opened":
            return has_open
        elif step.send_if == "clicked":
            return has_click
        return True

    def _get_step_eligible_leads(self, campaign: Campaign, step: CampaignStep) -> list[Lead]:
        """Get leads who should receive this step right now."""
        # For step 1, get fresh leads
        if step.step_order == 1:
            return self.leads.get_leads_for_campaign(
                campaign_id=campaign.id,
                target_tags=campaign.target_tags,
                target_statuses=campaign.target_statuses or ["new"],
                exclude_contacted_in_campaign=True,
            )

        # For follow-up steps, find leads who received the previous step
        # and enough time has passed
        prev_step = (
            self.db.query(CampaignStep)
            .filter(
                CampaignStep.campaign_id == campaign.id,
                CampaignStep.step_order == step.step_order - 1,
            )
            .first()
        )
        if not prev_step:
            return []

        delay = timedelta(days=step.delay_days, hours=step.delay_hours)
        cutoff = utcnow() - delay

        # Leads who got the previous step before the cutoff
        prev_sent = (
            self.db.query(EmailLog)
            .filter(
                EmailLog.campaign_id == campaign.id,
                EmailLog.campaign_step_id == prev_step.id,
                EmailLog.status == "sent",
                EmailLog.sent_at <= cutoff,
            )
            .all()
        )
        prev_lead_ids = [log.lead_id for log in prev_sent]

        # Exclude leads who already got this step
        already_got_this = (
            self.db.query(EmailLog.lead_id)
            .filter(
                EmailLog.campaign_id == campaign.id,
                EmailLog.campaign_step_id == step.id,
                EmailLog.status == "sent",
            )
            .all()
        )
        already_ids = {r[0] for r in already_got_this}

        eligible_ids = [lid for lid in prev_lead_ids if lid and lid not in already_ids]
        if not eligible_ids:
            return []

        leads = self.db.query(Lead).filter(Lead.id.in_(eligible_ids)).all()
        # Filter by send_if condition
        return [l for l in leads if self._should_send_step(step, l.id, campaign.id)]

    @staticmethod
    def is_in_sending_window(campaign: Campaign, now_utc: datetime | None = None) -> tuple[bool, str]:
        """Check if NOW falls within the campaign's sending window + days, in its timezone."""
        now_utc = now_utc or datetime.now(timezone.utc)
        try:
            tz = ZoneInfo(campaign.timezone or "UTC")
        except ZoneInfoNotFoundError:
            tz = ZoneInfo("UTC")
        local = now_utc.astimezone(tz)

        # Day check (Mon=0 .. Sun=6)
        sending_days = campaign.sending_days if campaign.sending_days is not None else [0, 1, 2, 3, 4]
        if local.weekday() not in sending_days:
            return False, f"outside sending days (today={local.strftime('%A')}, allowed={sending_days})"

        # Time window check
        try:
            ws_h, ws_m = map(int, (campaign.sending_window_start or "09:00").split(":"))
            we_h, we_m = map(int, (campaign.sending_window_end or "17:00").split(":"))
        except Exception:
            ws_h, ws_m, we_h, we_m = 9, 0, 17, 0
        cur_minutes = local.hour * 60 + local.minute
        start_minutes = ws_h * 60 + ws_m
        end_minutes = we_h * 60 + we_m
        if not (start_minutes <= cur_minutes <= end_minutes):
            return False, (
                f"outside sending window (now={local.strftime('%H:%M %Z')}, "
                f"allowed={campaign.sending_window_start}-{campaign.sending_window_end} {campaign.timezone})"
            )
        return True, "ok"

    async def execute_campaign_step(self, campaign_id: str, step_id: str, max_sends: int = 500, force: bool = False) -> dict:
        """Execute a single campaign step for eligible leads. Honors schedule unless force=True."""
        campaign = self.get_campaign(campaign_id)
        step = self.db.query(CampaignStep).filter(CampaignStep.id == step_id).first()

        if not campaign or not step:
            return {"error": "Campaign or step not found"}
        if campaign.status != "active":
            return {"error": f"Campaign is {campaign.status}, not active"}

        if not force:
            in_window, reason = self.is_in_sending_window(campaign)
            if not in_window:
                return {
                    "campaign": campaign.name, "step": step.step_order,
                    "skipped": True, "reason": reason,
                    "sent": 0, "failed": 0,
                }

        leads = self._get_step_eligible_leads(campaign, step)[:max_sends]
        if not leads:
            return {"campaign": campaign.name, "step": step.step_order, "sent": 0, "message": "No eligible leads"}

        emails_to_send = []
        for lead in leads:
            # Pick A/B variant or use default
            variant = self._pick_ab_variant(step)
            subject = variant["subject"] if variant else step.subject
            body_html = variant["body"] if variant else step.body_html

            # Render templates with personalization
            rendered_subject = self.renderer.render(subject, lead)
            rendered_body = self.renderer.render(body_html, lead)

            emails_to_send.append({
                "to_email": lead.email,
                "subject": rendered_subject,
                "body_html": rendered_body,
                "body_text": step.body_text,
                "lead_id": lead.id,
            })

        results = await self.sender.send_batch(
            emails_to_send,
            campaign_id=campaign.id,
            campaign_step_id=step.id,
        )

        # Add tracking pixels after batch creation
        for log in results:
            if log.status == "sent":
                campaign.total_sent += 1

        sent = sum(1 for r in results if r.status == "sent")
        failed = sum(1 for r in results if r.status == "failed")
        self.db.commit()

        return {
            "campaign": campaign.name,
            "step": step.step_order,
            "eligible_leads": len(leads),
            "sent": sent,
            "failed": failed,
        }

    async def run_campaign(self, campaign_id: str, force: bool = False) -> list[dict]:
        """Run all steps of a campaign that have eligible leads. Honors schedule unless force=True."""
        campaign = self.get_campaign(campaign_id)
        if not campaign or campaign.status != "active":
            return [{"error": "Campaign not active"}]

        if not force:
            in_window, reason = self.is_in_sending_window(campaign)
            if not in_window:
                return [{"campaign": campaign.name, "skipped": True, "reason": reason, "sent": 0, "failed": 0}]

        results = []
        for step in campaign.steps:
            result = await self.execute_campaign_step(campaign.id, step.id, force=force)
            results.append(result)

        return results

    # ── Analytics ──

    def get_campaign_stats(self, campaign_id: str) -> dict:
        campaign = self.get_campaign(campaign_id)
        if not campaign:
            return {"error": "Not found"}

        logs = self.db.query(EmailLog).filter(EmailLog.campaign_id == campaign_id).all()
        sent = [l for l in logs if l.status == "sent"]
        total = len(sent)

        return {
            "campaign": campaign.name,
            "status": campaign.status,
            "total_sent": total,
            "opened": sum(1 for l in sent if l.opened),
            "clicked": sum(1 for l in sent if l.clicked),
            "replied": sum(1 for l in sent if l.replied),
            "bounced": sum(1 for l in logs if l.status == "bounced"),
            "failed": sum(1 for l in logs if l.status == "failed"),
            "open_rate": round(sum(1 for l in sent if l.opened) / total * 100, 1) if total else 0,
            "click_rate": round(sum(1 for l in sent if l.clicked) / total * 100, 1) if total else 0,
            "reply_rate": round(sum(1 for l in sent if l.replied) / total * 100, 1) if total else 0,
            "steps": [
                {
                    "step": s.step_order,
                    "subject": s.subject,
                    "sent": sum(1 for l in sent if l.campaign_step_id == s.id),
                }
                for s in campaign.steps
            ],
        }
