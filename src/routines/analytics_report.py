"""
Claude Routine: Daily Analytics Report
Schedule: Every day at 6:00 PM
Trigger: Cron schedule

This routine:
1. Compiles full pipeline analytics
2. Identifies top-performing campaigns
3. Flags issues (high bounce rates, low opens)
4. Generates an actionable summary
"""
import json
import logging
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.core.database import SessionLocal, init_db
from src.core.models import EmailLog, Lead, Campaign, EmailAccount, Suppression
from src.core.sender import EmailSender
from src.core.campaigns import CampaignManager
from src.core.tracking import TrackingManager
from sqlalchemy import func

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.analytics")


def run():
    init_db()
    db = SessionLocal()
    try:
        sender = EmailSender(db)
        tracker = TrackingManager(db)

        # Today's sending stats
        daily = sender.get_daily_stats()

        # Last 24h tracking
        tracking = tracker.get_tracking_summary(24)

        # Campaign performance
        mgr = CampaignManager(db)
        campaigns = mgr.list_campaigns(status="active")
        campaign_stats = []
        for c in campaigns:
            stats = mgr.get_campaign_stats(c.id)
            campaign_stats.append(stats)

        # Lead pipeline
        lead_counts = dict(
            db.query(Lead.status, func.count(Lead.id)).group_by(Lead.status).all()
        )

        # Alerts
        alerts = []
        if daily["total_sent_today"] < daily["total_capacity"] * 0.5:
            alerts.append("WARNING: Under 50% sending capacity used today. Check campaign schedules.")
        if tracking.get("bounces", 0) > tracking.get("opens", 0) * 0.1:
            alerts.append("HIGH BOUNCE RATE: Bounces exceed 10% of opens. Review lead list quality.")

        low_open_campaigns = [c for c in campaign_stats if c.get("open_rate", 0) < 10 and c.get("total_sent", 0) > 50]
        for c in low_open_campaigns:
            alerts.append(f"LOW OPENS: Campaign '{c['campaign']}' has {c['open_rate']}% open rate. Consider A/B testing subjects.")

        # Hot leads (replied in last 24h)
        from datetime import datetime, timedelta, timezone
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        hot = (
            db.query(EmailLog)
            .filter(EmailLog.replied == True, EmailLog.replied_at >= cutoff)
            .all()
        )
        hot_leads = [{"email": h.to_email, "campaign_id": h.campaign_id} for h in hot]

        report = {
            "report_type": "daily_analytics",
            "sending": {
                "sent_today": daily["total_sent_today"],
                "capacity": daily["total_capacity"],
                "utilization": round(daily["total_sent_today"] / daily["total_capacity"] * 100, 1) if daily["total_capacity"] else 0,
                "accounts_active": daily["accounts_active"],
                "accounts_at_limit": daily["accounts_at_limit"],
            },
            "engagement_24h": tracking,
            "lead_pipeline": lead_counts,
            "campaign_performance": campaign_stats,
            "hot_leads": hot_leads,
            "alerts": alerts,
        }

        logger.info("Analytics report generated")
        print(json.dumps(report, indent=2))
        return report

    finally:
        db.close()


if __name__ == "__main__":
    run()
