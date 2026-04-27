"""
Claude Routine: AI Reply Handler
Schedule: every 30 min
Trigger: cron

For every reply in the inbox without an AI draft yet, this routine:
  1. Classifies it (positive / objection / not_interested / unsubscribe / question / spam / other)
  2. Generates a contextual draft response using Claude
  3. Stores the draft in the Reply row (for human review in dashboard)
  4. Auto-handles unsubscribe replies (suppresses + sends polite confirmation, no review needed)
  5. Posts a Slack alert with classification + draft preview + dashboard link

Safety: drafts are NOT auto-sent. User reviews + clicks Send in the inbox UI.
The exception is unsubscribe — those are auto-handled (CAN-SPAM compliance).
"""
import asyncio
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import httpx
from src.core.database import SessionLocal, init_db
from src.core.models import Reply, EmailLog, Lead, Campaign, EmailAccount, Workspace, Suppression, utcnow
from src.core.integrations import slack_alert
from src.core.ai_personalize import AIPersonalizer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.ai_reply")

DASHBOARD_URL = os.getenv("DASHBOARD_URL", "https://primemailer.sovanza.net")


CLASSIFY_SYSTEM = (
    "You classify cold-email replies into ONE of: positive, interested, objection, "
    "not_interested, unsubscribe, question, spam, other. "
    "Output ONLY a single JSON object: {\"classification\":\"...\", "
    "\"summary\":\"<1-line summary of the reply>\", "
    "\"action\":\"send_draft|auto_unsubscribe|escalate|ignore\"}. "
    "Use auto_unsubscribe ONLY for explicit unsubscribe/remove requests. "
    "Use escalate for complex objections or anger. "
    "Use ignore for OOO/auto-replies/spam. "
    "Use send_draft for everything else worth a human reply."
)


DRAFT_SYSTEM = (
    "You write a polite, concise reply on behalf of a sales rep at PrimeEdits, "
    "a UK short-form video editing service (£12 per finished edit, 24-48h turnaround, "
    "no subscription, £75 for 5-credit trial pack). "
    "Tone: human, friendly, brief, no hard pitch. Match the reply's energy. "
    "If they're positive: confirm next step + propose a 15-min slot. "
    "If they have a question: answer it specifically using the product facts above. "
    "If they have an objection: acknowledge it, address it briefly, leave the door open. "
    "If unclear: ask one short clarifying question. "
    "Length: 30-80 words max. Plain text style (line breaks ok). "
    "Sign as 'Alex'. No subject line in the body. "
    "NEVER make up testimonials, names, or numbers beyond the product facts above."
)


async def classify_and_draft(reply: Reply, lead: Lead | None, original: EmailLog | None) -> dict:
    """Call Claude to classify the reply and draft a response."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        return {"classification": "other", "action": "escalate", "summary": "AI not configured", "draft_body": ""}

    ai = AIPersonalizer()
    lead_ctx = ""
    if lead:
        parts = [
            f"Name: {(lead.first_name or '') + ' ' + (lead.last_name or '')}".strip(),
            f"Company: {lead.company}" if lead.company else "",
            f"Title: {lead.title}" if lead.title else "",
            f"Industry: {lead.industry}" if lead.industry else "",
        ]
        lead_ctx = "\n".join(p for p in parts if p)

    orig_subj = original.subject if original else "(unknown)"

    reply_text = (reply.body_text or reply.snippet or "").strip()[:1500]

    # Step 1: classify
    classify_user = f"""Original cold email subject: {orig_subj}
Lead: {lead_ctx or '(no profile data)'}

Their reply:
---
{reply_text}
---

Classify and recommend an action."""
    try:
        cls_raw = await ai._call_claude(CLASSIFY_SYSTEM, classify_user, max_tokens=200)
        cls = json.loads(cls_raw.strip().strip("`").lstrip("json").strip())
    except Exception as e:
        logger.warning(f"Classification parse failed: {e}; raw={cls_raw[:200] if 'cls_raw' in dir() else 'n/a'}")
        cls = {"classification": "other", "action": "escalate", "summary": "Could not classify"}

    # Step 2: draft (skip for ignore/auto_unsubscribe)
    draft_subject = f"Re: {orig_subj}" if not orig_subj.lower().startswith("re:") else orig_subj
    draft_body = ""

    action = cls.get("action", "escalate")
    if action == "auto_unsubscribe":
        draft_body = "<p>Hi,</p><p>You're now removed from our list. Apologies for the noise — wishing you all the best.</p><p>— Alex</p>"
    elif action == "ignore":
        draft_body = ""  # No draft for OOO/spam
    else:
        draft_user = f"""Lead: {lead_ctx or '(no profile data)'}
Reply classification: {cls.get('classification','other')}
Reply summary: {cls.get('summary','')}

Their actual reply:
---
{reply_text}
---

Write the response (plain text, sign as Alex, 30-80 words):"""
        try:
            draft_text = await ai._call_claude(DRAFT_SYSTEM, draft_user, max_tokens=300)
            # Convert plain text to simple HTML
            paragraphs = [p.strip() for p in draft_text.split("\n\n") if p.strip()]
            draft_body = "\n".join(f"<p>{p.replace(chr(10), '<br>')}</p>" for p in paragraphs)
        except Exception as e:
            logger.warning(f"Draft generation failed: {e}")
            draft_body = ""

    return {
        "classification": cls.get("classification", "other"),
        "action": action,
        "summary": cls.get("summary", ""),
        "draft_subject": draft_subject,
        "draft_body": draft_body,
    }


async def send_draft(db, reply: Reply, account: EmailAccount, subject: str, body_html: str) -> bool:
    """Send a draft reply via the same account that received the original."""
    import aiosmtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formataddr, make_msgid

    msg = MIMEMultipart("alternative")
    msg["From"] = formataddr((account.display_name, account.email))
    msg["To"] = reply.from_email
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=account.email.split("@")[1])
    if reply.message_id:
        msg["In-Reply-To"] = f"<{reply.message_id}>"
        existing = (reply.refs or "").strip()
        msg["References"] = f"{existing} <{reply.message_id}>".strip()
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    try:
        await aiosmtplib.send(
            msg,
            hostname=account.smtp_host, port=account.smtp_port,
            username=account.smtp_username, password=account.smtp_password,
            start_tls=True, timeout=30,
        )
        return True
    except Exception as e:
        logger.error(f"Auto-unsubscribe send failed: {e}")
        return False


async def run():
    init_db()
    db = SessionLocal()
    try:
        # Find replies that haven't been processed by AI yet
        unprocessed = (
            db.query(Reply)
            .filter(Reply.ai_classification == None, Reply.is_archived == False)
            .order_by(Reply.received_at.desc())
            .limit(20)
            .all()
        )
        if not unprocessed:
            logger.info("No new replies to process")
            print(json.dumps({"status": "no_replies", "processed": 0}))
            return {"status": "no_replies", "processed": 0}

        logger.info(f"Processing {len(unprocessed)} new replies...")

        processed = 0
        auto_handled = 0
        drafts_made = 0

        for reply in unprocessed:
            lead = db.query(Lead).filter(Lead.id == reply.lead_id).first() if reply.lead_id else None
            original = db.query(EmailLog).filter(EmailLog.id == reply.email_log_id).first() if reply.email_log_id else None
            account = db.query(EmailAccount).filter(EmailAccount.id == reply.account_id).first() if reply.account_id else None
            ws = db.query(Workspace).filter(Workspace.id == reply.workspace_id).first()

            try:
                result = await classify_and_draft(reply, lead, original)
            except Exception as e:
                logger.error(f"AI processing failed for reply {reply.id}: {e}")
                continue

            reply.ai_classification = result["classification"]
            reply.ai_action = result["action"]
            reply.ai_draft_subject = result["draft_subject"]
            reply.ai_draft_body_html = result["draft_body"]
            reply.ai_drafted_at = utcnow()
            reply.sentiment = (
                "positive" if result["classification"] in ("positive", "interested")
                else "negative" if result["classification"] in ("not_interested", "unsubscribe", "objection")
                else "neutral"
            )

            # Auto-handle unsubscribe (CAN-SPAM compliance — must remove)
            if result["action"] == "auto_unsubscribe":
                # Add to suppression list
                existing_sup = db.query(Suppression).filter(
                    Suppression.workspace_id == reply.workspace_id,
                    Suppression.email == reply.from_email.lower(),
                ).first()
                if not existing_sup:
                    db.add(Suppression(
                        workspace_id=reply.workspace_id,
                        email=reply.from_email.lower(),
                        reason="unsubscribe",
                        source="ai_auto_unsubscribe",
                    ))
                if lead:
                    lead.status = "unsubscribed"

                # Send the polite confirmation
                if account and result["draft_body"]:
                    sent = await send_draft(db, reply, account, result["draft_subject"], result["draft_body"])
                    if sent:
                        reply.ai_draft_sent = True
                        reply.is_read = True
                        auto_handled += 1

            elif result["action"] in ("send_draft", "escalate") and result["draft_body"]:
                drafts_made += 1
                # Slack alert with classification + dashboard link
                slack_alert(
                    f"AI reply draft ready · {result['classification']}",
                    level="info" if result["classification"] in ("positive", "interested") else "warning" if result["action"] == "escalate" else "info",
                    details={
                        "From": reply.from_email,
                        "Workspace": ws.name if ws else reply.workspace_id,
                        "Summary": result["summary"][:140],
                        "Subject": reply.subject[:80] if reply.subject else "",
                        "Action": result["action"],
                        "Open inbox": f"{DASHBOARD_URL}/#/inbox",
                    },
                )

            processed += 1
            db.commit()

        summary = {
            "status": "completed",
            "processed": processed,
            "auto_handled_unsubscribes": auto_handled,
            "drafts_ready_for_review": drafts_made,
        }
        logger.info(f"AI reply handler done: {summary}")
        print(json.dumps(summary, indent=2))
        return summary
    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(run())
