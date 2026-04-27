"""
Lead management: import, dedup, scoring, tagging, suppression.
"""
import csv
import io
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session
from sqlalchemy import func

from src.core.models import Lead, Suppression, EmailLog, utcnow

logger = logging.getLogger("prime_emails.leads")


class LeadManager:
    def __init__(self, db: Session, workspace_id: str):
        self.db = db
        self.workspace_id = workspace_id

    # ── Import ──

    def import_from_csv(self, csv_content: str, tags: list[str] | None = None, source: str = "csv_import") -> dict:
        """
        Import leads from CSV string. Scoped to current workspace.
        Expected columns: email, first_name, last_name, company, title, industry, etc.
        """
        reader = csv.DictReader(io.StringIO(csv_content))
        stats = {"total": 0, "imported": 0, "duplicates": 0, "suppressed": 0, "errors": 0}

        for row in reader:
            stats["total"] += 1
            email = row.get("email", "").strip().lower()
            if not email or "@" not in email:
                stats["errors"] += 1
                continue

            # Check suppression (workspace-scoped)
            if self.db.query(Suppression).filter(
                Suppression.workspace_id == self.workspace_id,
                Suppression.email == email,
            ).first():
                stats["suppressed"] += 1
                continue

            # Check duplicate within workspace
            existing = self.db.query(Lead).filter(
                Lead.workspace_id == self.workspace_id,
                Lead.email == email,
            ).first()
            if existing:
                stats["duplicates"] += 1
                for field in ["first_name", "last_name", "company", "title", "industry", "website", "phone", "linkedin", "location"]:
                    if row.get(field) and not getattr(existing, field):
                        setattr(existing, field, row[field].strip())
                if tags:
                    existing_tags = existing.tags or []
                    existing.tags = list(set(existing_tags + tags))
                continue

            lead = Lead(
                workspace_id=self.workspace_id,
                email=email,
                first_name=row.get("first_name", "").strip() or None,
                last_name=row.get("last_name", "").strip() or None,
                company=row.get("company", "").strip() or None,
                title=row.get("title", "").strip() or None,
                industry=row.get("industry", "").strip() or None,
                website=row.get("website", "").strip() or None,
                phone=row.get("phone", "").strip() or None,
                linkedin=row.get("linkedin", "").strip() or None,
                location=row.get("location", "").strip() or None,
                tags=tags or [],
                source=source,
                status="new",
            )
            self.db.add(lead)
            stats["imported"] += 1

        self.db.commit()
        logger.info(f"CSV import: {stats}")
        return stats

    # ── Query ──

    def get_leads(
        self,
        status: str | None = None,
        tags: list[str] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Lead]:
        q = self.db.query(Lead).filter(Lead.workspace_id == self.workspace_id)
        if status:
            q = q.filter(Lead.status == status)
        if tags:
            for tag in tags:
                q = q.filter(Lead.tags.contains(tag))
        return q.order_by(Lead.created_at.desc()).offset(offset).limit(limit).all()

    def get_lead_by_email(self, email: str) -> Lead | None:
        return self.db.query(Lead).filter(
            Lead.workspace_id == self.workspace_id,
            Lead.email == email.lower(),
        ).first()

    def count_leads(self, status: str | None = None) -> int:
        q = self.db.query(func.count(Lead.id)).filter(Lead.workspace_id == self.workspace_id)
        if status:
            q = q.filter(Lead.status == status)
        return q.scalar()

    # ── Update ──

    def update_lead_status(self, lead_id: str, status: str) -> Lead | None:
        lead = self.db.query(Lead).filter(
            Lead.id == lead_id,
            Lead.workspace_id == self.workspace_id,
        ).first()
        if lead:
            lead.status = status
            lead.updated_at = utcnow()
            self.db.commit()
        return lead

    def tag_leads(self, lead_ids: list[str], tags: list[str]):
        leads = self.db.query(Lead).filter(
            Lead.id.in_(lead_ids),
            Lead.workspace_id == self.workspace_id,
        ).all()
        for lead in leads:
            existing = lead.tags or []
            lead.tags = list(set(existing + tags))
        self.db.commit()

    # ── Bulk operations ──

    def bulk_delete(self, lead_ids: list[str]) -> int:
        q = self.db.query(Lead).filter(
            Lead.id.in_(lead_ids), Lead.workspace_id == self.workspace_id,
        )
        count = q.count()
        q.delete(synchronize_session=False)
        self.db.commit()
        return count

    def bulk_set_status(self, lead_ids: list[str], status: str) -> int:
        q = self.db.query(Lead).filter(
            Lead.id.in_(lead_ids), Lead.workspace_id == self.workspace_id,
        )
        count = q.update({Lead.status: status, Lead.updated_at: utcnow()},
                         synchronize_session=False)
        self.db.commit()
        return count

    def bulk_remove_tags(self, lead_ids: list[str], tags_to_remove: list[str]) -> int:
        leads = self.db.query(Lead).filter(
            Lead.id.in_(lead_ids), Lead.workspace_id == self.workspace_id,
        ).all()
        for lead in leads:
            lead.tags = [t for t in (lead.tags or []) if t not in tags_to_remove]
        self.db.commit()
        return len(leads)

    def bulk_move_to_workspace(self, lead_ids: list[str], target_workspace_id: str) -> int:
        """Move leads to another workspace (admin operation)."""
        q = self.db.query(Lead).filter(
            Lead.id.in_(lead_ids), Lead.workspace_id == self.workspace_id,
        )
        count = q.update({Lead.workspace_id: target_workspace_id},
                         synchronize_session=False)
        self.db.commit()
        return count

    # ── Scoring ──

    def score_lead(self, lead_id: str) -> int:
        """Simple engagement-based lead scoring."""
        lead = self.db.query(Lead).filter(
            Lead.id == lead_id,
            Lead.workspace_id == self.workspace_id,
        ).first()
        if not lead:
            return 0

        score = 0
        logs = self.db.query(EmailLog).filter(
            EmailLog.lead_id == lead_id,
            EmailLog.workspace_id == self.workspace_id,
        ).all()

        for log in logs:
            if log.opened:
                score += 10
            if log.clicked:
                score += 25
            if log.replied:
                score += 50

        # Bonus for profile completeness
        if lead.company:
            score += 5
        if lead.title:
            score += 5
        if lead.linkedin:
            score += 5

        lead.score = score
        self.db.commit()
        return score

    def score_all_leads(self) -> int:
        """Re-score all leads in this workspace. Returns count scored."""
        leads = self.db.query(Lead).filter(Lead.workspace_id == self.workspace_id).all()
        for lead in leads:
            self.score_lead(lead.id)
        return len(leads)

    # ── Suppression (workspace-scoped) ──

    def add_suppression(self, email: str, reason: str, source: str = "manual"):
        email = email.lower()
        existing = self.db.query(Suppression).filter(
            Suppression.workspace_id == self.workspace_id,
            Suppression.email == email,
        ).first()
        if not existing:
            self.db.add(Suppression(
                workspace_id=self.workspace_id,
                email=email, reason=reason, source=source,
            ))
            self.db.commit()

        lead = self.db.query(Lead).filter(
            Lead.workspace_id == self.workspace_id,
            Lead.email == email,
        ).first()
        if lead:
            lead.status = "unsubscribed" if reason == "unsubscribe" else "bounced"
            self.db.commit()

    def get_suppressions(self, limit: int = 100) -> list[Suppression]:
        return (
            self.db.query(Suppression)
            .filter(Suppression.workspace_id == self.workspace_id)
            .order_by(Suppression.created_at.desc())
            .limit(limit)
            .all()
        )

    # ── Cleanup ──

    def get_leads_for_campaign(
        self,
        campaign_id: str,
        target_tags: list[str] | None = None,
        target_statuses: list[str] | None = None,
        exclude_contacted_in_campaign: bool = True,
        limit: int = 500,
    ) -> list[Lead]:
        """Get leads (in this workspace) eligible for a campaign."""
        q = self.db.query(Lead).filter(Lead.workspace_id == self.workspace_id)

        if target_statuses:
            q = q.filter(Lead.status.in_(target_statuses))
        else:
            q = q.filter(Lead.status.in_(["new", "contacted"]))

        if target_tags:
            for tag in target_tags:
                q = q.filter(Lead.tags.contains(tag))

        if exclude_contacted_in_campaign:
            already_sent = (
                self.db.query(EmailLog.lead_id)
                .filter(
                    EmailLog.workspace_id == self.workspace_id,
                    EmailLog.campaign_id == campaign_id,
                    EmailLog.status == "sent",
                )
                .subquery()
            )
            q = q.filter(~Lead.id.in_(already_sent))

        suppressed = (
            self.db.query(Suppression.email)
            .filter(Suppression.workspace_id == self.workspace_id)
            .subquery()
        )
        q = q.filter(~Lead.email.in_(suppressed))

        return q.order_by(Lead.score.desc()).limit(limit).all()
