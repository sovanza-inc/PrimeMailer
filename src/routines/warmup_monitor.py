"""
Claude Routine: Account Warmup & Health Monitor
Schedule: Every day at 8:00 AM
Trigger: Cron schedule

This routine:
1. Monitors sending reputation of each account
2. Auto-adjusts daily limits based on bounce/complaint rates
3. Flags unhealthy accounts for review
4. Gradually increases limits for warming accounts
"""
import json
import logging
import sys
import os
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.core.database import SessionLocal, init_db
from src.core.models import EmailAccount, EmailLog
from sqlalchemy import func

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.warmup_monitor")


def run():
    init_db()
    db = SessionLocal()
    try:
        accounts = db.query(EmailAccount).all()
        cutoff_7d = datetime.now(timezone.utc) - timedelta(days=7)

        results = []
        alerts = []

        for account in accounts:
            # Get last 7 days of sending stats
            logs_7d = (
                db.query(EmailLog)
                .filter(
                    EmailLog.account_id == account.id,
                    EmailLog.created_at >= cutoff_7d,
                )
                .all()
            )

            total_sent = sum(1 for l in logs_7d if l.status == "sent")
            total_bounced = sum(1 for l in logs_7d if l.status == "bounced")
            total_failed = sum(1 for l in logs_7d if l.status == "failed")

            bounce_rate = (total_bounced / total_sent * 100) if total_sent > 0 else 0
            fail_rate = (total_failed / total_sent * 100) if total_sent > 0 else 0

            # Health scoring
            health_score = 100.0
            if bounce_rate > 5:
                health_score -= (bounce_rate - 5) * 5
            if fail_rate > 10:
                health_score -= (fail_rate - 10) * 3
            health_score = max(0, min(100, health_score))

            # Auto-adjust limits
            old_limit = account.daily_limit
            if health_score < 50:
                # Reduce limit significantly
                account.daily_limit = max(50, int(account.daily_limit * 0.5))
                account.is_active = False
                alerts.append(f"DISABLED {account.email}: health={health_score:.0f}%, bounce_rate={bounce_rate:.1f}%")
            elif health_score < 70:
                # Reduce limit moderately
                account.daily_limit = max(100, int(account.daily_limit * 0.75))
                alerts.append(f"REDUCED {account.email}: limit {old_limit} -> {account.daily_limit}")
            elif health_score > 90 and total_sent > 100 and account.daily_limit < 500:
                # Healthy account, gradually increase
                account.daily_limit = min(500, account.daily_limit + 25)

            account.warmup_score = health_score

            results.append({
                "email": account.email,
                "is_active": account.is_active,
                "health_score": round(health_score, 1),
                "sent_7d": total_sent,
                "bounced_7d": total_bounced,
                "bounce_rate": round(bounce_rate, 1),
                "daily_limit": account.daily_limit,
                "previous_limit": old_limit,
            })

        db.commit()

        summary = {
            "status": "completed",
            "accounts_monitored": len(accounts),
            "active_accounts": sum(1 for a in accounts if a.is_active),
            "total_daily_capacity": sum(a.daily_limit for a in accounts if a.is_active),
            "alerts": alerts,
            "accounts": results,
        }

        logger.info(f"Warmup monitor: {len(accounts)} accounts checked, {len(alerts)} alerts")
        print(json.dumps(summary, indent=2))
        return summary

    finally:
        db.close()


if __name__ == "__main__":
    run()
