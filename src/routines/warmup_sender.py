"""
Claude Routine: Inbox Warmup Sender
Schedule: Every hour (rate-controlled internally)
Trigger: Cron schedule

Sends benign warmup emails BETWEEN your sending accounts so they:
  • Build sending reputation gradually
  • Receive replies (mutual auto-reply between accounts)
  • Get marked "not spam" automatically (via IMAP move from spam → inbox)

Strategy:
  1. Pick a random pair of active accounts (sender, receiver) in same workspace
  2. Send a natural-sounding warmup email
  3. Optionally have receiver auto-reply (next iteration picks it up)
  4. Receiver moves the email from spam to inbox if found there
  5. Gradually ramp up volume over days based on warmup_score

Daily ramp:
  Day 1-3: 2 warmup emails per account/day
  Day 4-7: 5 per day
  Day 8-14: 10 per day
  Day 15+: 20 per day (if warmup_score > 80)
"""
import asyncio
import imaplib
import json
import logging
import os
import random
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.core.database import SessionLocal, init_db
from src.core.models import EmailAccount, EmailLog, Workspace, utcnow
from src.core.sender import EmailSender
from src.core.deliverability import expand_spintax

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.warmup_sender")


WARMUP_SUBJECTS = [
    "{Quick|Brief|Short} {note|update|message} on {our chat|the project|last week}",
    "{Following up|Circling back|Thanks again} {about|on|regarding} {yesterday|our call|last week}",
    "Re: {next steps|the proposal|our discussion}",
    "{Hey|Hi|Hello} — {one|quick|small} {question|thought|note}",
    "Notes from {today|yesterday|last week}",
]

WARMUP_BODIES = [
    """<p>{Hey|Hi|Hello},</p>
<p>{Just wanted to|Wanted to|Thought I'd} {follow up|circle back|drop a quick note} on {what we discussed|the project timeline|the items from last week}.</p>
<p>{Let me know|Feel free to ping me|Reach out anytime} if {anything's unclear|you need anything|there are questions}.</p>
<p>{Talk soon|Cheers|Best},<br>The team</p>""",

    """<p>{Hi|Hey|Hello} there,</p>
<p>{Sharing|Sending over|Just wanted to share} a {quick|brief|short} {note|update} on {recent progress|what we've been working on|the current status}.</p>
<p>{Things are moving along|Making solid progress|All on track}. Will {follow up|update you|circle back} {soon|next week|in a few days}.</p>
<p>{Best|Cheers|Thanks},<br>Operations</p>""",

    """<p>{Hi|Hey|Greetings},</p>
<p>{Wanted to confirm|Quick confirmation|Just a heads up} that {everything is on track|we're all set|the plan is in place} for {the upcoming milestone|next week|the project}.</p>
<p>{Thanks|Appreciate it|Cheers}!<br>—Team</p>""",
]


def warmup_quota(account: EmailAccount) -> int:
    """How many warmup emails should this account send today?"""
    age_days = 0
    started = account.warmup_started_at or account.created_at
    if started:
        # Make both timezone-aware for subtraction
        now = utcnow()
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age_days = (now - started).days
    if age_days < 3:
        base = 2
    elif age_days < 7:
        base = 5
    elif age_days < 14:
        base = 10
    else:
        base = 20

    # Scale by warmup score (0-100)
    score = account.warmup_score or 100
    return max(1, int(base * (score / 100)))


def how_many_sent_today(db, account_id: str) -> int:
    """Count warmup emails sent from this account today."""
    since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return (
        db.query(EmailLog)
        .filter(
            EmailLog.account_id == account_id,
            EmailLog.created_at >= since,
            EmailLog.subject.like("%[warmup]%"),
            EmailLog.status == "sent",
        )
        .count()
    )


def auto_clean_spam(account: EmailAccount):
    """Look in this account's Spam/Junk folder for warmup emails and move them to Inbox."""
    if not account.imap_host:
        return 0

    moved = 0
    try:
        mail = imaplib.IMAP4_SSL(account.imap_host, account.imap_port or 993)
        mail.login(account.smtp_username, account.smtp_password)

        # Try common spam folder names
        for folder in ["[Gmail]/Spam", "Spam", "Junk", "Junk Email", "INBOX.Spam"]:
            try:
                result, _ = mail.select(folder)
                if result != "OK":
                    continue
                # Search for warmup subjects (last 24h)
                _, ids = mail.search(None, '(SUBJECT "[warmup]")')
                for msg_id in ids[0].split()[:20]:  # cap at 20 per run
                    try:
                        mail.copy(msg_id, "INBOX")
                        mail.store(msg_id, "+FLAGS", "\\Deleted")
                        moved += 1
                    except Exception:
                        pass
                mail.expunge()
            except Exception:
                continue

        mail.logout()
    except Exception as e:
        logger.debug(f"Spam-cleanup error for {account.email}: {e}")
    return moved


async def run():
    init_db()
    db = SessionLocal()
    try:
        workspaces = db.query(Workspace).filter(Workspace.is_active == True).all()
        total_sent = 0
        total_recovered = 0
        details = []

        for ws in workspaces:
            # Sender accounts (not flagged as recipients)
            senders = (
                db.query(EmailAccount)
                .filter(
                    EmailAccount.workspace_id == ws.id,
                    EmailAccount.is_active == True,
                    EmailAccount.is_warmup_recipient == False,
                    EmailAccount.warmup_enabled == True,
                )
                .all()
            )
            # All accounts that can receive (other senders + dedicated recipients)
            recipients_internal = senders[:]  # Titan-to-Titan still happens
            recipients_external = (
                db.query(EmailAccount)
                .filter(
                    EmailAccount.workspace_id == ws.id,
                    EmailAccount.is_active == True,
                    EmailAccount.is_warmup_recipient == True,
                )
                .all()
            )
            all_recipients = recipients_internal + recipients_external

            if len(senders) == 0 or len(all_recipients) < 2:
                logger.info(f"  {ws.name}: not enough accounts, skipping warmup")
                continue

            sender_engine = EmailSender(db, ws.id)

            for sender_acc in senders:
                quota = warmup_quota(sender_acc)
                sent_today = how_many_sent_today(db, sender_acc.id)
                remaining = quota - sent_today
                if remaining <= 0:
                    continue

                # Prefer EXTERNAL recipients (Gmail/Outlook = real reputation building)
                # Fall back to internal if no external configured
                pool = recipients_external if recipients_external else recipients_internal
                pool = [a for a in pool if a.id != sender_acc.id]
                if not pool:
                    continue
                receiver = random.choice(pool)

                subject = "[warmup] " + expand_spintax(random.choice(WARMUP_SUBJECTS))
                body = expand_spintax(random.choice(WARMUP_BODIES))

                log = await sender_engine.send_one(
                    to_email=receiver.email,
                    subject=subject,
                    body_html=body,
                    skip_validation=True,
                    skip_footer=True,
                )
                if log.status == "sent":
                    total_sent += 1
                    details.append({
                        "workspace": ws.name,
                        "from": sender_acc.email,
                        "to": receiver.email,
                        "to_type": "external" if receiver.is_warmup_recipient else "internal",
                    })

                # Mark warmup_started_at if not set
                if not sender_acc.warmup_started_at:
                    sender_acc.warmup_started_at = utcnow()
                    db.commit()

                # Internal accounts: still recover from spam folder via IMAP
                if not receiver.is_warmup_recipient:
                    total_recovered += auto_clean_spam(receiver)

        summary = {
            "status": "completed",
            "warmup_emails_sent": total_sent,
            "spam_recoveries_internal": total_recovered,
            "details": details,
        }
        logger.info(f"Warmup: {total_sent} sent, {total_recovered} internal-recovered")
        print(json.dumps(summary, indent=2))
        return summary
    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(run())
