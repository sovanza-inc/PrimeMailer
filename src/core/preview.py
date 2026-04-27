"""
Email preview: render template with sample/real lead data.
Returns the final HTML the recipient would see (spintax expanded, footer injected).
"""
from sqlalchemy.orm import Session

from src.core.models import Lead, Workspace
from src.core.deliverability import expand_spintax, inject_footer_if_missing
from src.core.campaigns import TemplateRenderer


SAMPLE_LEAD_DATA = {
    "first_name": "Jane",
    "last_name": "Doe",
    "full_name": "Jane Doe",
    "company": "Acme Corp",
    "title": "VP of Sales",
    "industry": "SaaS",
    "email": "jane@acme.com",
    "website": "https://acme.com",
    "location": "New York",
}


def render_preview(
    db: Session,
    workspace_id: str,
    subject: str,
    body_html: str,
    body_text: str | None = None,
    lead_id: str | None = None,
) -> dict:
    """Render an email exactly as it would appear when sent."""
    workspace = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    if not workspace:
        return {"error": "Workspace not found"}

    # Resolve sample data
    if lead_id:
        lead = db.query(Lead).filter(Lead.id == lead_id, Lead.workspace_id == workspace_id).first()
        if lead:
            sample = type("L", (), {
                "first_name": lead.first_name, "last_name": lead.last_name,
                "company": lead.company, "title": lead.title, "industry": lead.industry,
                "email": lead.email, "website": lead.website, "location": lead.location,
                "custom_fields": lead.custom_fields,
            })
            rendered_subject = TemplateRenderer.render(subject, sample)
            rendered_html = TemplateRenderer.render(body_html, sample)
            rendered_text = TemplateRenderer.render(body_text, sample) if body_text else None
        else:
            return {"error": "Lead not found"}
    else:
        # Use sample lead
        class Sample:
            first_name = SAMPLE_LEAD_DATA["first_name"]
            last_name = SAMPLE_LEAD_DATA["last_name"]
            company = SAMPLE_LEAD_DATA["company"]
            title = SAMPLE_LEAD_DATA["title"]
            industry = SAMPLE_LEAD_DATA["industry"]
            email = SAMPLE_LEAD_DATA["email"]
            website = SAMPLE_LEAD_DATA["website"]
            location = SAMPLE_LEAD_DATA["location"]
            custom_fields = {}
        rendered_subject = TemplateRenderer.render(subject, Sample())
        rendered_html = TemplateRenderer.render(body_html, Sample())
        rendered_text = TemplateRenderer.render(body_text, Sample()) if body_text else None

    # Apply spintax (just like real send)
    final_subject = expand_spintax(rendered_subject)
    final_html = expand_spintax(rendered_html or "")
    final_text = expand_spintax(rendered_text) if rendered_text else None

    # Determine tracking base (fix: lstrip bug previously chopped 't' off 'track')
    if workspace.tracking_domain:
        td = workspace.tracking_domain.rstrip("/")
        for prefix in ("https://", "http://"):
            if td.startswith(prefix):
                td = td[len(prefix):]
                break
        tracking_base = "https://" + td
    else:
        tracking_base = "https://primemailer.sovanza.net"

    # Click-tracking link rewriting — respect workspace toggle
    if workspace.enable_click_tracking is None or workspace.enable_click_tracking:
        import re as _re
        from urllib.parse import quote as _q
        def _wrap(m):
            url = m.group(1)
            if "unsubscribe" in url.lower() or "track/" in url.lower():
                return m.group(0)
            return f'href="{tracking_base}/track/click/PREVIEW?url={_q(url)}"'
        final_html = _re.sub(r'href="([^"]+)"', _wrap, final_html)

    unsub_link = f"{tracking_base}/unsubscribe/PREVIEW"
    company_name = workspace.company_name or workspace.name
    company_addr = workspace.company_address or ""

    final_html = inject_footer_if_missing(
        final_html, unsub_link,
        company_name=company_name, company_address=company_addr,
        custom_footer_html=workspace.unsubscribe_footer_html,
    )

    # Append open-pixel if tracking enabled (preview mirrors real send)
    if workspace.enable_open_tracking is None or workspace.enable_open_tracking:
        final_html += (
            f'<img src="{tracking_base}/track/open/PREVIEW" '
            f'width="1" height="1" alt="" style="display:none;border:0" />'
        )

    return {
        "subject": final_subject,
        "body_html": final_html,
        "body_text": final_text,
        "from": "your@workspace-account.com (will rotate among workspace accounts)",
        "to": SAMPLE_LEAD_DATA["email"] if not lead_id else None,
        "headers": {
            "List-Unsubscribe": f"<{unsub_link}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
        "tracking": {
            "open_tracking_enabled": bool(workspace.enable_open_tracking) if workspace.enable_open_tracking is not None else True,
            "click_tracking_enabled": bool(workspace.enable_click_tracking) if workspace.enable_click_tracking is not None else True,
        },
        "warnings": _check_warnings(final_subject, final_html),
    }


def _check_warnings(subject: str, body_html: str) -> list[str]:
    """Return deliverability warnings about the email content."""
    warnings = []
    body_lower = body_html.lower()

    # Spam-trigger words/phrases
    spam_triggers = [
        ("free !", "free!"), ("click here",), ("100% free",),
        ("act now",), ("urgent",), ("limited time",),
        ("buy now",), ("$$$",), ("guaranteed",), ("no risk",),
    ]
    for trigger_set in spam_triggers:
        if any(t in body_lower or t in subject.lower() for t in trigger_set):
            warnings.append(f"Spam trigger: '{trigger_set[0]}' — consider removing")

    # Subject line length
    if len(subject) > 70:
        warnings.append(f"Subject line is {len(subject)} chars — keep under 60 for mobile preview")
    if len(subject) < 5:
        warnings.append("Subject line very short")

    # Body length
    text_only = body_html
    import re
    text_only = re.sub(r"<[^>]+>", "", text_only)
    word_count = len(text_only.split())
    if word_count > 200:
        warnings.append(f"Body is {word_count} words — cold emails work best under 150")
    if word_count < 20:
        warnings.append("Body very short — may look like spam")

    # Image-only
    if "<img" in body_html and word_count < 30:
        warnings.append("Image-heavy with little text — high spam risk")

    # All caps
    caps_words = [w for w in subject.split() if len(w) > 3 and w.isupper()]
    if caps_words:
        warnings.append(f"All-caps words in subject: {caps_words}")

    # Links
    link_count = body_html.lower().count("href=")
    if link_count > 3:
        warnings.append(f"{link_count} links in body — keep under 3 to avoid spam")

    return warnings
