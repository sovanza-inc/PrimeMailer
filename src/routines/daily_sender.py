"""
Claude Routine: Daily Campaign Sender
Schedule: Every day at 9:00 AM (your timezone)
Trigger: Cron schedule or API trigger

This routine:
1. Checks all active campaigns
2. Finds eligible leads for each campaign step
3. Sends emails with smart account rotation
4. Reports results
"""
import asyncio
import json
import logging
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.core.database import SessionLocal, init_db
from src.core.models import Workspace
from src.core.campaigns import CampaignManager
from src.core.sender import EmailSender

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.daily_sender")


async def run():
    """Run daily sender across ALL active workspaces."""
    init_db()
    db = SessionLocal()
    try:
        workspaces = db.query(Workspace).filter(Workspace.is_active == True).all()
        logger.info(f"Processing {len(workspaces)} workspaces")

        all_workspace_results = []
        grand_total_sent = 0
        grand_total_failed = 0

        for ws in workspaces:
            logger.info(f"=== Workspace: {ws.name} ({ws.slug}) ===")
            mgr = CampaignManager(db, ws.id)
            sender = EmailSender(db, ws.id)

            stats = sender.get_daily_stats()
            logger.info(f"  Capacity: {stats['remaining']}/{stats['total_capacity']}")

            if stats["remaining"] <= 0:
                all_workspace_results.append({
                    "workspace": ws.name, "status": "no_capacity",
                    "remaining": 0, "campaigns": [],
                })
                continue

            active_campaigns = mgr.list_campaigns(status="active")
            results = []
            for campaign in active_campaigns:
                logger.info(f"  Running: {campaign.name}")
                campaign_results = await mgr.run_campaign(campaign.id)
                results.append({
                    "campaign": campaign.name,
                    "campaign_id": campaign.id,
                    "steps": campaign_results,
                })

            ws_sent = sum(r.get("sent", 0) for cr in results for r in cr["steps"])
            ws_failed = sum(r.get("failed", 0) for cr in results for r in cr["steps"])
            grand_total_sent += ws_sent
            grand_total_failed += ws_failed

            all_workspace_results.append({
                "workspace": ws.name, "workspace_id": ws.id,
                "status": "completed",
                "campaigns_processed": len(active_campaigns),
                "sent": ws_sent, "failed": ws_failed,
                "campaigns": results,
            })

        summary = {
            "status": "completed",
            "workspaces_processed": len(workspaces),
            "total_sent": grand_total_sent,
            "total_failed": grand_total_failed,
            "details": all_workspace_results,
        }

        logger.info(f"Daily send complete: {grand_total_sent} sent across {len(workspaces)} workspaces")
        print(json.dumps(summary, indent=2))
        return summary

    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(run())
