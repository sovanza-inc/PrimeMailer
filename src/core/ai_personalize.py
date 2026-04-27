"""
AI personalization using the Anthropic Claude API.

Generates personalized opening lines (or full emails) for each lead based on
their company, title, industry, website, and any custom fields.

Set ANTHROPIC_API_KEY in .env to enable.
"""
import logging
import os
from typing import Optional

import httpx

from sqlalchemy.orm import Session
from src.core.models import Lead

logger = logging.getLogger("prime_emails.ai")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001")
ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"


class AIPersonalizer:
    """Generate personalized email content using Claude."""

    def __init__(self, model: str = None):
        self.api_key = ANTHROPIC_API_KEY
        self.model = model or DEFAULT_MODEL
        self.enabled = bool(self.api_key)

    async def _call_claude(self, system: str, user: str, max_tokens: int = 400) -> str:
        if not self.enabled:
            return ""
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                ANTHROPIC_API_URL,
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": self.model,
                    "max_tokens": max_tokens,
                    "system": system,
                    "messages": [{"role": "user", "content": user}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data["content"][0]["text"].strip()

    async def generate_opener(self, lead: Lead, context: str = "") -> dict:
        """
        Generate a 1-2 sentence personalized opener for a lead.
        Returns {"opener": str, "tokens": int}.
        """
        if not self.enabled:
            return {"opener": "", "error": "ANTHROPIC_API_KEY not configured"}

        lead_info = self._lead_summary(lead)

        system = (
            "You write hyper-personalized cold email openers. "
            "1-2 sentences max. Conversational, specific to the prospect, not generic. "
            "No pleasantries like 'Hope you're well'. Reference something concrete about their role or company. "
            "Return ONLY the opener text — no greeting, no signature, no quotes."
        )
        user = f"""Lead profile:
{lead_info}

Campaign context: {context or 'B2B cold outreach'}

Generate a 1-2 sentence personalized opener that immediately demonstrates relevance to this specific person."""

        try:
            opener = await self._call_claude(system, user, max_tokens=200)
            return {"opener": opener, "model": self.model}
        except Exception as e:
            logger.error(f"AI opener generation failed: {e}")
            return {"opener": "", "error": str(e)}

    async def rewrite_for_lead(self, template_html: str, lead: Lead, context: str = "") -> dict:
        """
        Rewrite a template body to be hyper-personalized for one specific lead,
        keeping the structure/CTA intact but injecting personalization.
        """
        if not self.enabled:
            return {"body_html": template_html, "error": "ANTHROPIC_API_KEY not configured"}

        lead_info = self._lead_summary(lead)

        system = (
            "You rewrite cold email bodies to be hyper-personalized for a specific recipient. "
            "Keep the same structure, length, and call-to-action as the template. "
            "Replace any generic statements with specific, relevant references to this lead's role, company, or industry. "
            "Keep all template variables ({{...}}) intact if you see them. "
            "Output ONLY the rewritten HTML body — no commentary, no markdown."
        )
        user = f"""Recipient profile:
{lead_info}

Campaign context: {context or 'B2B cold outreach'}

Original template body:
---
{template_html}
---

Rewrite this body to be specific and relevant to this recipient. Keep the same length and structure."""

        try:
            new_body = await self._call_claude(system, user, max_tokens=1500)
            return {"body_html": new_body, "model": self.model}
        except Exception as e:
            logger.error(f"AI rewrite failed: {e}")
            return {"body_html": template_html, "error": str(e)}

    async def suggest_subject_lines(self, body_html: str, lead: Lead | None = None, count: int = 5) -> list[str]:
        """Generate a list of subject line variants."""
        if not self.enabled:
            return []

        lead_ctx = self._lead_summary(lead) if lead else "Generic B2B cold email"

        system = (
            "You write subject lines for cold B2B emails. "
            "Each subject MUST be under 50 chars, lowercase preferred, conversational, no clickbait. "
            "Curiosity-driving. No emojis. No 'RE:'. No spam triggers (FREE, !!!, $$$). "
            "Output ONLY a numbered list of subjects, one per line."
        )
        user = f"""Lead: {lead_ctx}

Email body:
---
{body_html[:1500]}
---

Generate {count} subject line variants that would maximize open rate."""

        try:
            text = await self._call_claude(system, user, max_tokens=400)
            import re
            subjects = []
            for line in text.split("\n"):
                line = line.strip()
                m = re.match(r"^\d+[.)]\s*(.+)", line)
                if m:
                    subjects.append(m.group(1).strip().strip('"\''))
            return subjects[:count]
        except Exception as e:
            logger.error(f"Subject suggestion failed: {e}")
            return []

    @staticmethod
    def _lead_summary(lead: Lead | None) -> str:
        if not lead:
            return "Unknown lead"
        parts = []
        if lead.first_name or lead.last_name:
            parts.append(f"Name: {(lead.first_name or '') + ' ' + (lead.last_name or '')}".strip())
        if lead.title:
            parts.append(f"Title: {lead.title}")
        if lead.company:
            parts.append(f"Company: {lead.company}")
        if lead.industry:
            parts.append(f"Industry: {lead.industry}")
        if lead.website:
            parts.append(f"Website: {lead.website}")
        if lead.location:
            parts.append(f"Location: {lead.location}")
        if lead.custom_fields:
            for k, v in lead.custom_fields.items():
                parts.append(f"{k}: {v}")
        return "\n".join(parts) if parts else f"Email: {lead.email}"
