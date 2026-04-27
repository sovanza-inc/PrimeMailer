"""
Routine: Bulk-validate all unverified leads in a workspace.

For each lead with validation_status IS NULL:
  1. Run SMTP-level RCPT TO check (with catch-all domain detection)
  2. Update lead.validation_status (valid / invalid / risky / unknown)
  3. Auto-suppress invalid emails (so they never get sent to)
  4. Update lead.status to 'bounced' if invalid

Run:
    python -m src.routines.validate_leads [workspace_id] [limit]
"""
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.core.database import SessionLocal, init_db
from src.core.models import Lead, Suppression, Workspace, utcnow
from src.core.email_validator import validate_batch

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.validate_leads")


BATCH_SIZE = 100  # validate in chunks
MAX_LEADS_PER_RUN = int(os.getenv("VALIDATE_MAX_PER_RUN", "500"))


async def run(workspace_id: str | None = None, limit: int | None = None):
    init_db()
    db = SessionLocal()
    try:
        if workspace_id:
            workspaces = db.query(Workspace).filter(Workspace.id == workspace_id).all()
        else:
            workspaces = db.query(Workspace).filter(Workspace.is_active == True).all()

        max_leads = limit or MAX_LEADS_PER_RUN
        totals = {"valid": 0, "invalid": 0, "risky": 0, "unknown": 0, "suppressed": 0}

        for ws in workspaces:
            leads = (
                db.query(Lead)
                .filter(
                    Lead.workspace_id == ws.id,
                    Lead.validation_status == None,
                    Lead.status == "new",
                )
                .limit(max_leads)
                .all()
            )
            if not leads:
                logger.info(f"[{ws.name}] no unverified leads")
                continue

            logger.info(f"[{ws.name}] validating {len(leads)} leads...")

            for i in range(0, len(leads), BATCH_SIZE):
                chunk = leads[i:i + BATCH_SIZE]
                emails = [l.email for l in chunk]
                results = await validate_batch(emails)

                for lead in chunk:
                    res = results.get(lead.email, {"status": "unknown", "reason": "no_result"})
                    lead.validation_status = res["status"]
                    lead.validation_reason = res.get("reason", "")[:120]
                    lead.validation_checked_at = utcnow()
                    totals[res["status"]] = totals.get(res["status"], 0) + 1

                    # Auto-suppress invalid
                    if res["status"] == "invalid":
                        existing = db.query(Suppression).filter(
                            Suppression.workspace_id == ws.id,
                            Suppression.email == lead.email,
                        ).first()
                        if not existing:
                            db.add(Suppression(
                                workspace_id=ws.id,
                                email=lead.email,
                                reason="bounce",
                                source=f"validator:{res.get('reason', 'invalid')}"[:200],
                            ))
                            totals["suppressed"] += 1
                        lead.status = "bounced"

                db.commit()
                logger.info(f"  Chunk {i // BATCH_SIZE + 1}: {len(chunk)} validated · running totals {totals}")

        summary = {"status": "completed", "totals": totals}
        logger.info(f"Done: {summary}")
        import json
        print(json.dumps(summary, indent=2))
        return summary
    finally:
        db.close()


if __name__ == "__main__":
    ws_id = sys.argv[1] if len(sys.argv) > 1 else None
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else None
    asyncio.run(run(ws_id, limit))
