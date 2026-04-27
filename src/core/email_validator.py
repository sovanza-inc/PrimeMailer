"""
Email mailbox validator.

Two layers:
  1. SMTP-level RCPT TO check — connects to recipient's MX, attempts a verify
     handshake, gets accept/reject without ever sending mail. Free.
  2. Provider stub for NeverBounce / ZeroBounce / MillionVerifier — set
     VALIDATION_PROVIDER + VALIDATION_API_KEY env vars to use paid services.

Returns one of: valid · invalid · risky (catch-all) · unknown.
"""
import asyncio
import logging
import os
import random
import smtplib
import socket
import string
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("prime_emails.validator")

VERIFY_FROM = os.getenv("VERIFY_FROM_ADDRESS", "verify@primeedits.online")
SMTP_TIMEOUT = int(os.getenv("VALIDATOR_TIMEOUT_SEC", "8"))
MAX_CONCURRENT = int(os.getenv("VALIDATOR_CONCURRENCY", "20"))


# Cache (domain → catch_all bool, MX host)
_domain_cache: dict[str, dict] = {}


def _random_local() -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=20))


def _resolve_mx(domain: str) -> Optional[str]:
    """Return the highest-priority MX hostname for the domain."""
    try:
        import dns.resolver
        resolver = dns.resolver.Resolver()
        resolver.lifetime = SMTP_TIMEOUT
        resolver.timeout = SMTP_TIMEOUT
        answers = sorted(resolver.resolve(domain, "MX"), key=lambda r: r.preference)
        if answers:
            return str(answers[0].exchange).rstrip(".")
    except Exception:
        pass
    # Fallback: try the domain itself
    try:
        socket.setdefaulttimeout(SMTP_TIMEOUT)
        socket.gethostbyname(domain)
        return domain
    except Exception:
        return None


def _smtp_check(mx_host: str, email: str, sender_from: str = VERIFY_FROM) -> tuple[str, str]:
    """Sync SMTP RCPT TO check. Returns (status, reason).

    status: valid | invalid | unknown
    """
    try:
        with smtplib.SMTP(mx_host, 25, timeout=SMTP_TIMEOUT) as smtp:
            smtp.ehlo("verify.local")
            try:
                smtp.starttls()
                smtp.ehlo("verify.local")
            except Exception:
                pass  # not all MXs offer STARTTLS on 25
            code, _ = smtp.mail(sender_from)
            if code >= 400:
                return "unknown", f"mail_from_rejected_{code}"
            code, msg = smtp.rcpt(email)
            try:
                smtp.quit()
            except Exception:
                pass
            if 200 <= code < 300:
                return "valid", "ok"
            elif 400 <= code < 500:
                return "unknown", f"temp_{code}_{msg.decode(errors='replace')[:60] if msg else ''}"
            elif 500 <= code < 600:
                return "invalid", f"rejected_{code}_{msg.decode(errors='replace')[:60] if msg else ''}"
            return "unknown", f"unexpected_{code}"
    except smtplib.SMTPServerDisconnected:
        return "unknown", "server_disconnected"
    except smtplib.SMTPConnectError as e:
        return "unknown", f"connect_error_{str(e)[:60]}"
    except (socket.timeout, socket.gaierror, OSError) as e:
        return "unknown", f"network_{str(e)[:60]}"
    except Exception as e:
        return "unknown", f"error_{str(e)[:60]}"


def _is_catch_all(mx_host: str, domain: str) -> bool:
    """Test if domain accepts ANY mailbox (catch-all)."""
    fake = f"{_random_local()}_no_real_user@{domain}"
    status, _ = _smtp_check(mx_host, fake)
    return status == "valid"


def validate_email_full(email: str) -> dict:
    """Full validation pipeline for one email.

    Returns: {status, reason, mx_host, is_catch_all, checked_at}
    """
    email = (email or "").strip().lower()
    if "@" not in email:
        return {"status": "invalid", "reason": "no_at_sign"}

    domain = email.split("@", 1)[1]

    # Cache lookup for MX + catch-all
    cached = _domain_cache.get(domain)
    if cached:
        mx_host = cached["mx_host"]
        is_catch_all = cached["catch_all"]
    else:
        mx_host = _resolve_mx(domain)
        if not mx_host:
            _domain_cache[domain] = {"mx_host": None, "catch_all": False}
            return {"status": "invalid", "reason": "no_mx", "domain": domain}
        is_catch_all = _is_catch_all(mx_host, domain)
        _domain_cache[domain] = {"mx_host": mx_host, "catch_all": is_catch_all}

    # If catch-all: domain accepts everything → can't really verify
    if is_catch_all:
        return {
            "status": "risky", "reason": "catch_all_domain",
            "mx_host": mx_host, "is_catch_all": True,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    # Real RCPT TO check for this specific mailbox
    status, reason = _smtp_check(mx_host, email)
    return {
        "status": status, "reason": reason,
        "mx_host": mx_host, "is_catch_all": False,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


async def validate_batch(emails: list[str], concurrency: int = MAX_CONCURRENT) -> dict[str, dict]:
    """Validate a batch of emails in parallel. Returns {email: result}."""
    loop = asyncio.get_event_loop()
    results: dict[str, dict] = {}
    sem = asyncio.Semaphore(concurrency)

    async def _check(em):
        async with sem:
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    res = await loop.run_in_executor(pool, validate_email_full, em)
                results[em] = res
            except Exception as e:
                results[em] = {"status": "unknown", "reason": str(e)[:120]}

    tasks = [_check(e) for e in emails]
    await asyncio.gather(*tasks)
    return results


# ─────────────────────────────────────────────────────────────
# Optional: paid provider integration
# ─────────────────────────────────────────────────────────────

def validate_external(email: str) -> Optional[dict]:
    """Validate via paid service if VALIDATION_PROVIDER configured.
    Currently a stub — returns None (use SMTP check). Implement provider calls here.
    """
    provider = os.getenv("VALIDATION_PROVIDER", "").lower()
    api_key = os.getenv("VALIDATION_API_KEY", "")
    if not provider or not api_key:
        return None
    # Future: integrate neverbounce / zerobounce / millionverifier
    return None
