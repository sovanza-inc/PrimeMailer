"""
Deliverability utilities:
  • Spintax processor: {Hi|Hey|Hello} → random pick
  • Auto unsubscribe footer injection
  • Email syntax + MX validation (with stub for external providers)
  • Per-domain rate limiting
"""
import logging
import os
import random
import re
import socket
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("prime_emails.deliverability")

# ─────────────────────────────────────────────────────────────
# 1. Spintax: {a|b|c} → pick one randomly
# ─────────────────────────────────────────────────────────────

_SPINTAX_RE = re.compile(r"\{([^{}]+)\}")


def expand_spintax(text: str, max_iterations: int = 10) -> str:
    """
    Expand {option1|option2|option3} into a randomly picked option.
    Supports nesting (innermost expanded first).
    Skips {{jinja}} template variables (double braces).
    """
    if not text or "|" not in text:
        return text

    # Protect Jinja2 variables {{...}} by temporarily replacing
    placeholders = {}
    def _protect(m):
        key = f"\x00JINJA{len(placeholders)}\x00"
        placeholders[key] = m.group(0)
        return key
    protected = re.sub(r"\{\{[^}]*\}\}", _protect, text)

    for _ in range(max_iterations):
        new = _SPINTAX_RE.sub(
            lambda m: random.choice(m.group(1).split("|")),
            protected,
        )
        if new == protected:
            break
        protected = new

    # Restore Jinja2 placeholders
    for key, value in placeholders.items():
        protected = protected.replace(key, value)
    return protected


# ─────────────────────────────────────────────────────────────
# 2. Auto unsubscribe footer
# ─────────────────────────────────────────────────────────────

DEFAULT_FOOTER_HTML = """
<table style="margin-top:30px;border-top:1px solid #e5e5e5;padding-top:14px;width:100%;font-family:Arial,sans-serif">
  <tr><td style="font-size:11px;color:#999;line-height:1.5">
    {{company_name}}{% if company_address %} · {{company_address}}{% endif %}<br>
    Don't want to hear from us? <a href="{{unsubscribe_link}}" style="color:#999;text-decoration:underline">Unsubscribe</a>
  </td></tr>
</table>
"""


def needs_unsubscribe_footer(html: str) -> bool:
    """Check if HTML body already has an unsubscribe mechanism."""
    if not html:
        return True
    h = html.lower()
    return ("unsubscribe" not in h) and ("{{unsubscribe_link}}" not in html)


def build_footer(
    unsubscribe_link: str,
    company_name: str = "",
    company_address: str = "",
    custom_footer_html: Optional[str] = None,
) -> str:
    """Build the footer HTML with unsubscribe link substituted."""
    template = custom_footer_html or DEFAULT_FOOTER_HTML
    # Simple variable substitution (avoid full Jinja2 here for performance)
    addr_block = ""
    template = template.replace("{{unsubscribe_link}}", unsubscribe_link)
    template = template.replace("{{company_name}}", company_name or "")
    if company_address:
        # naive {% if company_address %}...{% endif %} support
        template = re.sub(
            r"\{%\s*if\s+company_address\s*%\}(.*?)\{%\s*endif\s*%\}",
            lambda m: m.group(1).replace("{{company_address}}", company_address),
            template, flags=re.DOTALL,
        )
    else:
        template = re.sub(
            r"\{%\s*if\s+company_address\s*%\}.*?\{%\s*endif\s*%\}",
            "", template, flags=re.DOTALL,
        )
    template = template.replace("{{company_address}}", company_address or "")
    return template


def inject_footer_if_missing(
    html: str,
    unsubscribe_link: str,
    company_name: str = "",
    company_address: str = "",
    custom_footer_html: Optional[str] = None,
) -> str:
    """
    Replace {{unsubscribe_link}} placeholder if present, else append a footer.
    Always ensures the email has an unsubscribe link.
    """
    if not html:
        html = ""

    if "{{unsubscribe_link}}" in html:
        return html.replace("{{unsubscribe_link}}", unsubscribe_link)

    if "unsubscribe" in html.lower():
        # User has their own unsubscribe link — don't add another
        return html

    footer = build_footer(unsubscribe_link, company_name, company_address, custom_footer_html)

    # Insert before closing </body> if present, else append
    if "</body>" in html.lower():
        return re.sub(r"</body>", footer + "</body>", html, count=1, flags=re.IGNORECASE)
    return html + footer


# ─────────────────────────────────────────────────────────────
# 3. Email validation (syntax + MX + external stub)
# ─────────────────────────────────────────────────────────────

EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")


# ─────────────────────────────────────────────────────────────
# HTML → Plain text conversion (for plain-text-only mode)
# ─────────────────────────────────────────────────────────────

def html_to_text(html: str) -> str:
    """Convert HTML email body to clean plain text.

    Preserves paragraph breaks and converts links to 'text (url)' format.
    """
    if not html:
        return ""
    import html as _h

    text = html
    # Block elements → newlines
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p\s*>\s*<p[^>]*>", "\n\n", text, flags=re.I)
    text = re.sub(r"<p[^>]*>", "", text, flags=re.I)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"</li\s*>\s*<li[^>]*>", "\n• ", text, flags=re.I)
    text = re.sub(r"<li[^>]*>", "• ", text, flags=re.I)
    text = re.sub(r"</li\s*>", "\n", text, flags=re.I)
    text = re.sub(r"</?(ul|ol|div|table|tr|td|h[1-6])[^>]*>", "\n", text, flags=re.I)

    # Links: <a href="X">Y</a> → "Y (X)" or just X if Y == X or empty
    def _link(m):
        href = m.group(1).strip()
        inner = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if not inner or inner == href:
            return href
        return f"{inner} ({href})"
    text = re.sub(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', _link, text, flags=re.I | re.DOTALL)

    # Strip remaining tags
    text = re.sub(r"<[^>]+>", "", text)
    # Decode entities
    text = _h.unescape(text)
    # Collapse whitespace
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
ROLE_PREFIXES = {
    "admin", "info", "support", "sales", "noreply", "no-reply", "contact",
    "hello", "hi", "team", "office", "help", "service", "billing", "abuse",
    "postmaster", "webmaster", "marketing", "newsletter",
}
DISPOSABLE_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "10minutemail.com",
    "tempmail.com", "throwaway.email", "trashmail.com", "yopmail.com",
}


def validate_syntax(email: str) -> tuple[bool, str]:
    """Local syntax validation. Returns (is_valid, reason)."""
    if not email or "@" not in email:
        return False, "missing_@"
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        return False, "invalid_format"
    local, domain = email.rsplit("@", 1)
    if len(email) > 254 or len(local) > 64:
        return False, "too_long"
    if domain in DISPOSABLE_DOMAINS:
        return False, "disposable"
    return True, "ok"


def is_role_account(email: str) -> bool:
    if not email or "@" not in email:
        return False
    local = email.split("@", 1)[0].lower()
    # Strip plus-aliases
    local = local.split("+", 1)[0]
    return local in ROLE_PREFIXES


_MX_CACHE = {}  # domain -> (has_mx, expires_at)


def has_mx_record(domain: str, timeout: float = 3.0) -> bool:
    """Check if domain has an MX record. Cached for 1h."""
    if not domain:
        return False
    domain = domain.lower()
    now = datetime.now(timezone.utc)

    cached = _MX_CACHE.get(domain)
    if cached and cached[1] > now:
        return cached[0]

    has_mx = False
    try:
        # First try DNS MX lookup via system resolver
        try:
            import dns.resolver  # noqa
            resolver = dns.resolver.Resolver()
            resolver.lifetime = timeout
            resolver.timeout = timeout
            answers = resolver.resolve(domain, "MX")
            has_mx = len(answers) > 0
        except ImportError:
            # Fall back to simple A-record lookup as a basic check
            socket.setdefaulttimeout(timeout)
            socket.gethostbyname(domain)
            has_mx = True
    except Exception as e:
        logger.debug(f"MX lookup failed for {domain}: {e}")
        has_mx = False

    _MX_CACHE[domain] = (has_mx, now + timedelta(hours=1))
    return has_mx


def validate_email(email: str, check_mx: bool = True) -> dict:
    """
    Full local validation: syntax, role account check, MX lookup.
    Returns dict with {valid, reason, is_role, has_mx}.
    """
    ok, reason = validate_syntax(email)
    if not ok:
        return {"valid": False, "reason": reason, "is_role": False, "has_mx": False}

    domain = email.split("@", 1)[1]
    role = is_role_account(email)
    mx = has_mx_record(domain) if check_mx else None

    if check_mx and not mx:
        return {"valid": False, "reason": "no_mx", "is_role": role, "has_mx": False}

    return {"valid": True, "reason": "ok", "is_role": role, "has_mx": mx if mx is not None else True}


# Stub for external email validation providers (NeverBounce, ZeroBounce, MillionVerifier)
def validate_external(email: str) -> dict:
    """
    Stub for external validation provider.
    Configure VALIDATION_PROVIDER + VALIDATION_API_KEY env vars to enable.
    Returns: {valid, reason, provider, raw}.
    """
    provider = os.getenv("VALIDATION_PROVIDER", "").lower()
    api_key = os.getenv("VALIDATION_API_KEY", "")
    if not provider or not api_key:
        return {"valid": True, "reason": "no_provider_configured", "provider": None}

    # Future: integrate with neverbounce, zerobounce, millionverifier
    # For now, return placeholder so the call site can opt-in later
    return {"valid": True, "reason": "external_disabled", "provider": provider}


# ─────────────────────────────────────────────────────────────
# 4. Per-recipient-domain rate limiting
# ─────────────────────────────────────────────────────────────

class DomainRateLimiter:
    """
    Per-recipient-domain rate limiter (e.g. max 20 emails/hour to gmail.com).
    Uses in-memory state — sufficient for single-process. Reset hourly.
    """
    _state: dict[str, dict] = {}  # workspace_id → {domain: [timestamps]}

    @classmethod
    def can_send(cls, workspace_id: str, recipient_email: str, limit_per_hour: int) -> tuple[bool, str]:
        """Check if we're allowed to send to this domain right now."""
        domain = recipient_email.split("@", 1)[1].lower() if "@" in recipient_email else ""
        if not domain:
            return False, "invalid_email"

        ws_state = cls._state.setdefault(workspace_id, {})
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=1)

        # Prune timestamps older than 1 hour
        timestamps = ws_state.setdefault(domain, [])
        ws_state[domain] = [t for t in timestamps if t > cutoff]

        if len(ws_state[domain]) >= limit_per_hour:
            return False, f"domain_limit_reached ({len(ws_state[domain])}/{limit_per_hour} per hour for {domain})"
        return True, "ok"

    @classmethod
    def record_send(cls, workspace_id: str, recipient_email: str):
        domain = recipient_email.split("@", 1)[1].lower() if "@" in recipient_email else ""
        if not domain:
            return
        cls._state.setdefault(workspace_id, {}).setdefault(domain, []).append(
            datetime.now(timezone.utc)
        )

    @classmethod
    def get_stats(cls, workspace_id: str) -> dict:
        ws = cls._state.get(workspace_id, {})
        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        return {
            domain: len([t for t in timestamps if t > cutoff])
            for domain, timestamps in ws.items()
        }
