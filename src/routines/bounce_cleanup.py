"""
Claude Routine: Bounce & Suppression Cleanup
Schedule: Every day at 7:00 AM
Trigger: Cron schedule

This routine:
1. Scans for failed/bounced emails in the last 24h
2. Adds hard bounces to suppression list
3. Updates lead statuses
4. Cleans up dead leads that have bounced across multiple campaigns
"""
import json
import logging
import sys
import os
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.core.database import SessionLocal, init_db
from src.core.models import EmailLog, Lead, Suppression
from src.core.leads import LeadManager
from sqlalchemy import func

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.bounce_cleanup")


def run():
    init_db()
    db = SessionLocal()
    try:
        mgr = LeadManager(db)
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)

        # Find bounced emails not yet suppressed
        bounced_logs = (
            db.query(EmailLog)
            .filter(
                EmailLog.status.in_(["bounced", "failed"]),
                EmailLog.created_at >= cutoff,
            )
            .all()
        )

        new_suppressions = 0
        status_updates = 0

        for log in bounced_logs:
            email = log.to_email.lower()

            # Check if already suppressed
            existing = db.query(Suppression).filter(Suppression.email == email).first()
            if not existing:
                # Check if this email has bounced multiple times
                bounce_count = (
                    db.query(func.count(EmailLog.id))
                    .filter(
                        EmailLog.to_email == email,
                        EmailLog.status.in_(["bounced", "failed"]),
                    )
                    .scalar()
                )

                # Suppress after 2+ bounces or any hard bounce keyword
                error = (log.error_message or "").lower()
                is_hard = any(kw in error for kw in ["not exist", "rejected", "invalid", "no such user", "unknown", "5.1.1"])

                if bounce_count >= 2 or is_hard:
                    mgr.add_suppression(email, reason="bounce", source=f"auto_cleanup: {error[:100]}")
                    new_suppressions += 1

                    lead = db.query(Lead).filter(Lead.email == email).first()
                    if lead and lead.status not in ["bounced", "unsubscribed"]:
                        lead.status = "bounced"
                        status_updates += 1

        db.commit()

        # Count total suppressions
        total_suppressed = db.query(func.count(Suppression.id)).scalar()

        summary = {
            "status": "completed",
            "bounced_emails_checked": len(bounced_logs),
            "new_suppressions": new_suppressions,
            "lead_status_updates": status_updates,
            "total_suppressed": total_suppressed,
        }

        logger.info(f"Bounce cleanup: {new_suppressions} new suppressions, {status_updates} leads updated")
        print(json.dumps(summary, indent=2))
        return summary

    finally:
        db.close()


if __name__ == "__main__":
    run()
