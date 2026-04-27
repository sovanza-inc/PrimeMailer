"""
Claude Routine: Reply Monitor + Bounce DSN Parser
Schedule: Every 2 hours
Trigger: Cron schedule

This routine:
  1. Connects to each account's IMAP inbox
  2. Detects REPLIES via In-Reply-To / References (proper threading)
  3. Detects BOUNCES from MAILER-DAEMON / postmaster (RFC 3464 DSN parsing)
  4. Updates lead statuses (replied / bounced)
  5. Adds hard bounces to suppression list
  6. Reports hot leads with reply preview
"""
import asyncio
import email
import imaplib
import json
import logging
import re
import sys
import os
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses, parseaddr

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.core.database import SessionLocal, init_db
from src.core.models import (
    EmailAccount, EmailLog, Lead, Suppression, Workspace, Reply, utcnow,
)
from src.core.tracking import TrackingManager

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.reply_monitor")


BOUNCE_SENDERS = {"mailer-daemon", "postmaster", "mail delivery subsystem", "noreply"}
HARD_BOUNCE_PATTERNS = [
    r"\b550\b", r"\b551\b", r"\b553\b",
    r"5\.1\.1", r"5\.1\.2", r"5\.1\.3",
    r"address\s+(rejected|invalid|unknown)",
    r"no\s+such\s+(user|mailbox|recipient)",
    r"user\s+(unknown|not\s+found)",
    r"recipient\s+(rejected|address\s+rejected)",
    r"mailbox\s+(does\s+not\s+exist|unavailable|not\s+found)",
    r"account\s+(disabled|suspended)",
]
SOFT_BOUNCE_PATTERNS = [
    r"\b421\b", r"\b450\b", r"\b451\b", r"\b452\b",
    r"4\.\d\.\d",
    r"mailbox\s+full",
    r"quota\s+exceeded",
    r"temporary",
    r"try\s+again\s+later",
]


def is_bounce_sender(from_addr: str) -> bool:
    if not from_addr:
        return False
    lower = from_addr.lower()
    return any(s in lower for s in BOUNCE_SENDERS)


def parse_bounce(msg: email.message.Message) -> dict | None:
    """
    Parse an RFC 3464 DSN message to extract:
      - bounce type (hard/soft)
      - failed recipient
      - error code/text

    Falls back to regex on body for non-standard bounces.
    """
    result = {
        "bounce_type": None,
        "failed_recipient": None,
        "diagnostic": None,
        "in_reply_to": msg.get("In-Reply-To", "").strip("<>"),
        "subject": msg.get("Subject", ""),
    }

    # Look for delivery-status part (RFC 3464)
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "message/delivery-status":
                # Parse standard fields
                payload = part.get_payload()
                if isinstance(payload, list):
                    for sub in payload:
                        if hasattr(sub, "get"):
                            recipient = sub.get("Final-Recipient") or sub.get("Original-Recipient")
                            if recipient:
                                # Format: "rfc822; user@domain"
                                m = re.search(r"[\w.+\-]+@[\w.-]+", recipient)
                                if m:
                                    result["failed_recipient"] = m.group(0)
                            status = sub.get("Status")
                            diag = sub.get("Diagnostic-Code")
                            if status:
                                result["diagnostic"] = f"{status} {diag or ''}".strip()
                                if status.startswith("5."):
                                    result["bounce_type"] = "hard"
                                elif status.startswith("4."):
                                    result["bounce_type"] = "soft"

    # Fallback: regex on body
    if not result["bounce_type"] or not result["failed_recipient"]:
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    try:
                        body = part.get_payload(decode=True).decode("utf-8", errors="replace")
                        break
                    except Exception:
                        pass
        else:
            try:
                body = msg.get_payload(decode=True).decode("utf-8", errors="replace")
            except Exception:
                pass

        # Find failed recipient
        if not result["failed_recipient"]:
            m = re.search(r"(?:failed|rejected|undelivered).*?([\w.+\-]+@[\w.-]+)",
                           body, re.IGNORECASE | re.DOTALL)
            if not m:
                m = re.search(r"(?:to|recipient):\s*<?([\w.+\-]+@[\w.-]+)>?", body, re.IGNORECASE)
            if m:
                result["failed_recipient"] = m.group(1)

        # Determine bounce type
        if not result["bounce_type"]:
            if any(re.search(p, body, re.IGNORECASE) for p in HARD_BOUNCE_PATTERNS):
                result["bounce_type"] = "hard"
            elif any(re.search(p, body, re.IGNORECASE) for p in SOFT_BOUNCE_PATTERNS):
                result["bounce_type"] = "soft"

        if not result["diagnostic"]:
            result["diagnostic"] = body[:300]

    return result if result["failed_recipient"] else None


def check_inbox(account: EmailAccount, since_hours: int = 3) -> dict:
    """
    Check IMAP inbox for replies and bounces.
    Returns {"replies": [...], "bounces": [...]}.
    """
    out = {"replies": [], "bounces": []}
    if not account.imap_host:
        return out

    try:
        mail = imaplib.IMAP4_SSL(account.imap_host, account.imap_port or 993)
        mail.login(account.smtp_username, account.smtp_password)
        mail.select("INBOX")

        since_date = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).strftime("%d-%b-%Y")
        _, msg_ids = mail.search(None, f'(SINCE "{since_date}")')

        for msg_id in msg_ids[0].split():
            try:
                _, msg_data = mail.fetch(msg_id, "(RFC822)")
                raw = msg_data[0][1]
                msg = email.message_from_bytes(raw)

                from_name, from_addr = parseaddr(msg.get("From", ""))
                in_reply_to = msg.get("In-Reply-To", "").strip("<>")
                references = msg.get("References", "")
                subject = msg.get("Subject", "")
                content_type = msg.get_content_type()

                # ── BOUNCE DETECTION ──
                is_bounce = (
                    is_bounce_sender(from_addr)
                    or content_type == "multipart/report"
                    or "delivery status" in subject.lower()
                    or "undeliverable" in subject.lower()
                    or "delivery failure" in subject.lower()
                )

                if is_bounce:
                    parsed = parse_bounce(msg)
                    if parsed:
                        out["bounces"].append(parsed)
                    continue

                # ── REPLY DETECTION (threading) ──
                if in_reply_to or references or subject.lower().startswith("re:"):
                    ref_ids = []
                    if in_reply_to:
                        ref_ids.append(in_reply_to)
                    if references:
                        ref_ids.extend(re.findall(r"<([^>]+)>", references))

                    # Extract full body (text + html)
                    body_text = ""
                    body_html = ""
                    if msg.is_multipart():
                        for part in msg.walk():
                            ctype = part.get_content_type()
                            if ctype == "text/plain" and not body_text:
                                try:
                                    body_text = part.get_payload(decode=True).decode("utf-8", errors="replace")
                                except Exception:
                                    pass
                            elif ctype == "text/html" and not body_html:
                                try:
                                    body_html = part.get_payload(decode=True).decode("utf-8", errors="replace")
                                except Exception:
                                    pass
                    else:
                        try:
                            decoded = msg.get_payload(decode=True).decode("utf-8", errors="replace")
                            if "<html" in decoded.lower() or "<body" in decoded.lower():
                                body_html = decoded
                            else:
                                body_text = decoded
                        except Exception:
                            pass

                    # Parse received date
                    received_at = utcnow()
                    try:
                        from email.utils import parsedate_to_datetime
                        d = parsedate_to_datetime(msg.get("Date", ""))
                        if d:
                            received_at = d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d
                    except Exception:
                        pass

                    out["replies"].append({
                        "from": from_addr,
                        "from_name": from_name,
                        "to": account.email,
                        "subject": subject,
                        "message_id": (msg.get("Message-ID", "") or "").strip("<>"),
                        "in_reply_to": in_reply_to,
                        "references": ref_ids,
                        "body_text": body_text.strip(),
                        "body_html": body_html.strip(),
                        "received_at": received_at,
                        "date": msg.get("Date", ""),
                    })
            except Exception as e:
                logger.debug(f"Error parsing message {msg_id}: {e}")

        mail.logout()
    except Exception as e:
        logger.error(f"IMAP error for {account.email}: {e}")

    return out


def match_reply_to_log(db, reply: dict) -> EmailLog | None:
    """Find the EmailLog this reply is responding to via Message-ID threading."""
    # Try In-Reply-To first
    candidates = [reply.get("in_reply_to")] + (reply.get("references") or [])
    candidates = [c for c in candidates if c]

    for ref in candidates:
        # Match flexibly: stored Message-IDs include angle brackets
        log = db.query(EmailLog).filter(
            (EmailLog.message_id == f"<{ref}>") | (EmailLog.message_id == ref)
        ).first()
        if log:
            return log

    # Fallback: most recent sent email to this address
    return (
        db.query(EmailLog)
        .filter(EmailLog.to_email == reply["from"].lower(), EmailLog.status == "sent")
        .order_by(EmailLog.sent_at.desc())
        .first()
    )


async def run():
    init_db()
    db = SessionLocal()
    try:
        accounts = db.query(EmailAccount).filter(EmailAccount.is_active == True).all()
        logger.info(f"Checking {len(accounts)} inboxes...")

        total_replies = 0
        total_bounces = 0
        hot_leads = []

        for account in accounts:
            tracker = TrackingManager(db, account.workspace_id)
            inbox_data = check_inbox(account, since_hours=3)
            replies = inbox_data["replies"]
            bounces = inbox_data["bounces"]
            logger.info(f"  {account.email}: {len(replies)} replies, {len(bounces)} bounces")

            # ── Process replies ──
            for reply in replies:
                log = match_reply_to_log(db, reply)
                if not log:
                    continue

                # Avoid duplicate by message_id
                msg_id = reply.get("message_id") or ""
                if msg_id:
                    existing = db.query(Reply).filter(
                        Reply.workspace_id == log.workspace_id,
                        Reply.message_id == msg_id,
                    ).first()
                    if existing:
                        continue

                # Save full reply for unibox
                snippet = (reply.get("body_text") or
                           re.sub(r"<[^>]+>", "", reply.get("body_html") or ""))
                snippet = " ".join(snippet.split())[:200]

                rep = Reply(
                    workspace_id=log.workspace_id,
                    account_id=log.account_id,
                    email_log_id=log.id,
                    lead_id=log.lead_id,
                    campaign_id=log.campaign_id,
                    from_email=reply["from"].lower(),
                    from_name=reply.get("from_name") or "",
                    to_email=reply.get("to") or log.from_email,
                    subject=reply["subject"],
                    body_text=reply.get("body_text", ""),
                    body_html=reply.get("body_html", ""),
                    snippet=snippet,
                    message_id=msg_id,
                    in_reply_to=reply.get("in_reply_to") or "",
                    refs=" ".join(reply.get("references") or []),
                    received_at=reply.get("received_at"),
                    is_read=False,
                )
                db.add(rep)

                if not log.replied:
                    tracker.record_reply(message_id=log.message_id, lead_email=reply["from"])
                    total_replies += 1

                # Slack alert + webhook on every new real reply
                try:
                    from src.core.integrations import slack_alert, fire_webhook
                    slack_alert(
                        f"New reply from {reply['from']}",
                        level="info",
                        details={
                            "Workspace": log.workspace_id,
                            "Subject": reply["subject"][:80],
                            "Preview": snippet[:140],
                        },
                    )
                    fire_webhook(db, log.workspace_id, "email.reply.received", {
                        "from": reply["from"],
                        "subject": reply["subject"],
                        "snippet": snippet,
                        "campaign_id": log.campaign_id,
                        "tracking_id": log.tracking_id,
                    })
                except Exception:
                    pass

                hot_leads.append({
                    "workspace_id": log.workspace_id,
                    "email": reply["from"],
                    "subject": reply["subject"],
                    "preview": snippet[:150],
                })

            db.commit()

            # ── Process bounces ──
            for bounce in bounces:
                if not bounce.get("failed_recipient"):
                    continue
                tracker.record_bounce(
                    to_email=bounce["failed_recipient"],
                    bounce_type=bounce.get("bounce_type") or "hard",
                    error=bounce.get("diagnostic", "")[:200],
                )
                total_bounces += 1

        summary = {
            "status": "completed",
            "accounts_checked": len(accounts),
            "replies_processed": total_replies,
            "bounces_processed": total_bounces,
            "hot_leads": hot_leads,
        }

        logger.info(f"Done: {total_replies} replies, {total_bounces} bounces")
        print(json.dumps(summary, indent=2))
        return summary

    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(run())
