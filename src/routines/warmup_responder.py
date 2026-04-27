"""
Claude Routine: Warmup Responder (RECIPIENT-side)
Schedule: every 30 min (offset from warmup_sender)

For every account flagged as `is_warmup_recipient=True` (typically Gmail/Outlook
accounts you control), this routine:
  1. Connects via IMAP
  2. Looks in Spam/Junk for warmup messages from your sender accounts → moves to Inbox
  3. Marks them important / starred (engagement signal)
  4. Marks as Read after a small delay (read signal)
  5. Replies to a portion of them with natural-feeling text (reply signal = strongest)

This is what builds REAL reputation with Gmail/Yahoo/Outlook — they only count
positive signals (move-to-inbox, mark-important, reply, mark-read) from real
inboxes.
"""
import asyncio
import email
import imaplib
import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import aiosmtplib
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid
from src.core.database import SessionLocal, init_db
from src.core.models import EmailAccount, EmailLog, utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("routine.warmup_responder")


# Folders to scan for warmup mail in Spam/Junk
SPAM_FOLDERS = [
    "[Gmail]/Spam",
    "Spam",
    "Junk",
    "Junk Email",
    "INBOX.Spam",
    "INBOX.Junk",
]


REPLY_TEMPLATES = [
    "Thanks for the update!",
    "Got it, sounds good.",
    "Noted, appreciate it.",
    "Sounds good — let's keep moving.",
    "Thanks, looks good on my end.",
    "Got it — will review and circle back.",
    "Appreciate the heads up.",
    "Thanks, makes sense.",
    "Got it, no concerns from me.",
    "Sounds good, thanks for sending.",
    "Cool, appreciate it.",
    "Noted — will respond shortly.",
    "Looks fine. Thanks.",
    "Yes, all good here.",
    "Got it, will look into it.",
]


def is_warmup_subject(subject: str, sender: str, sender_domains: set) -> bool:
    """Detect a warmup email by sender domain or subject marker."""
    if not subject:
        return False
    if "[warmup]" in subject.lower():
        return True
    # If sender domain matches one of our sending domains, it's likely a warmup
    if "@" in sender:
        return sender.split("@", 1)[1].lower() in sender_domains
    return False


def process_recipient(recipient: EmailAccount, sender_domains: set) -> dict:
    """Run the recipient-side warmup actions for one Gmail/Outlook account."""
    stats = {"moved_from_spam": 0, "marked_read": 0, "starred": 0, "replied": 0, "errors": []}

    if not recipient.imap_host:
        stats["errors"].append("no IMAP host configured")
        return stats

    try:
        mail = imaplib.IMAP4_SSL(recipient.imap_host, recipient.imap_port or 993)
        mail.login(recipient.smtp_username, recipient.smtp_password)
    except Exception as e:
        stats["errors"].append(f"login failed: {str(e)[:120]}")
        return stats

    # ── 1. Move warmup messages OUT of spam ──
    moved_msg_ids = []  # (folder, msg_id, subject, from)
    for folder in SPAM_FOLDERS:
        try:
            ok, _ = mail.select(folder)
            if ok != "OK":
                continue
            # Search recent messages
            since_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%d-%b-%Y")
            _, ids = mail.search(None, f'(SINCE "{since_date}")')
            for msg_id in ids[0].split()[:30]:  # cap per run
                try:
                    _, data = mail.fetch(msg_id, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM)])")
                    raw = data[0][1].decode("utf-8", errors="replace")
                    subj = ""
                    frm = ""
                    for line in raw.split("\r\n"):
                        if line.lower().startswith("subject:"):
                            subj = line[8:].strip()
                        elif line.lower().startswith("from:"):
                            _, frm = parseaddr(line[5:].strip())
                    if not is_warmup_subject(subj, frm, sender_domains):
                        continue

                    # Copy to INBOX, then delete from Spam (Gmail's "move")
                    mail.copy(msg_id, "INBOX")
                    mail.store(msg_id, "+FLAGS", "\\Deleted")
                    moved_msg_ids.append((folder, msg_id, subj, frm))
                    stats["moved_from_spam"] += 1
                except Exception:
                    continue
            mail.expunge()
        except Exception:
            continue

    # ── 2. Process messages now in INBOX (mark read, star, reply to some) ──
    try:
        mail.select("INBOX")
        since_date = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%d-%b-%Y")
        _, ids = mail.search(None, f'(UNSEEN SINCE "{since_date}")')
        warmup_in_inbox = []
        for msg_id in ids[0].split()[:50]:
            try:
                _, data = mail.fetch(msg_id, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM MESSAGE-ID)])")
                raw = data[0][1].decode("utf-8", errors="replace")
                subj = ""
                frm = ""
                msgid = ""
                for line in raw.split("\r\n"):
                    if line.lower().startswith("subject:"):
                        subj = line[8:].strip()
                    elif line.lower().startswith("from:"):
                        _, frm = parseaddr(line[5:].strip())
                    elif line.lower().startswith("message-id:"):
                        msgid = line[11:].strip()
                if not is_warmup_subject(subj, frm, sender_domains):
                    continue
                warmup_in_inbox.append((msg_id, subj, frm, msgid))
            except Exception:
                continue

        # ── 3. Star + mark read ──
        for msg_id, subj, frm, msgid in warmup_in_inbox:
            try:
                # Flag as important/starred (works on Gmail and most providers)
                mail.store(msg_id, "+FLAGS", "\\Flagged")
                stats["starred"] += 1
            except Exception:
                pass
            try:
                mail.store(msg_id, "+FLAGS", "\\Seen")
                stats["marked_read"] += 1
            except Exception:
                pass

        mail.logout()

        # ── 4. Reply to ~30% of them (separate SMTP connection) ──
        to_reply = [m for m in warmup_in_inbox if random.random() < 0.30]
        for msg_id, subj, frm, msgid in to_reply:
            if not frm:
                continue
            try:
                reply_subject = subj if subj.lower().startswith("re:") else f"Re: {subj}"
                reply_body = random.choice(REPLY_TEMPLATES)
                msg = MIMEText(reply_body, "plain", "utf-8")
                msg["From"] = formataddr((recipient.display_name, recipient.email))
                msg["To"] = frm
                msg["Subject"] = reply_subject
                msg["Message-ID"] = make_msgid(domain=recipient.email.split("@")[1])
                if msgid:
                    msg["In-Reply-To"] = msgid
                    msg["References"] = msgid

                async def _send():
                    await aiosmtplib.send(
                        msg,
                        hostname=recipient.smtp_host, port=recipient.smtp_port,
                        username=recipient.smtp_username, password=recipient.smtp_password,
                        start_tls=True, timeout=30,
                    )
                asyncio.run(_send())
                stats["replied"] += 1
                time.sleep(random.uniform(2, 5))  # human-like pacing
            except Exception as e:
                stats["errors"].append(f"reply failed: {str(e)[:100]}")
    except Exception as e:
        stats["errors"].append(f"inbox processing: {str(e)[:120]}")

    return stats


def run():
    init_db()
    db = SessionLocal()
    try:
        recipients = (
            db.query(EmailAccount)
            .filter(EmailAccount.is_warmup_recipient == True, EmailAccount.is_active == True)
            .all()
        )
        if not recipients:
            logger.info("No warmup recipient accounts configured")
            print(json.dumps({"status": "no_recipients", "processed": 0}))
            return {"status": "no_recipients", "processed": 0}

        # All sender domains in this workspace cluster (used to identify warmup mail)
        sender_domains = {
            a.email.split("@")[1].lower()
            for a in db.query(EmailAccount).filter(EmailAccount.is_warmup_recipient == False).all()
        }

        logger.info(f"Processing {len(recipients)} warmup recipient accounts")
        results = []
        totals = {"moved_from_spam": 0, "marked_read": 0, "starred": 0, "replied": 0}
        for r in recipients:
            stats = process_recipient(r, sender_domains)
            results.append({"recipient": r.email, "stats": stats})
            for k in totals:
                totals[k] += stats[k]
            logger.info(f"  {r.email}: moved={stats['moved_from_spam']} read={stats['marked_read']} starred={stats['starred']} replied={stats['replied']}")

        summary = {"status": "completed", "totals": totals, "details": results}
        print(json.dumps(summary, indent=2))
        return summary
    finally:
        db.close()


if __name__ == "__main__":
    run()
