"""
PrimeMailer MCP Server
─────────────────────────────────────────────────────────────
Exposes PrimeMailer's full pipeline as MCP tools so Claude can:
  • Manage workspaces (multi-tenant)
  • Add email accounts, import leads, build campaigns
  • Run campaigns and check stats
  • Read analytics

Two transports supported:
  • stdio (default) - for Claude Desktop or `claude mcp add`
  • http (set MCP_TRANSPORT=http) - for remote access via HTTPS

Connects to the PrimeMailer FastAPI HTTP API.
"""
import asyncio
import json
import os
import sys
from typing import Any

import httpx
from mcp.server import Server, NotificationOptions
from mcp.server.models import InitializationOptions
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
import mcp.server.stdio
import mcp.types as types


# ── Config ──

PRIMEMAILER_API = os.getenv("PRIMEMAILER_API_URL", "http://127.0.0.1:8003")
DEFAULT_TIMEOUT = 30.0


# ── HTTP Helper ──

async def api_call(
    method: str, path: str,
    workspace_id: str | None = None,
    json_data: dict | None = None,
    params: dict | None = None,
) -> Any:
    headers = {}
    if workspace_id:
        headers["X-Workspace-ID"] = workspace_id
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        resp = await client.request(
            method, f"{PRIMEMAILER_API}{path}",
            headers=headers, json=json_data, params=params,
        )
        resp.raise_for_status()
        return resp.json()


# ── Server ──

server = Server("primemailer")


# ── Tool Definitions ──

TOOLS: list[types.Tool] = [
    # Workspaces
    types.Tool(
        name="list_workspaces",
        description="List all workspaces (separate businesses/brands) in PrimeMailer.",
        inputSchema={"type": "object", "properties": {}},
    ),
    types.Tool(
        name="create_workspace",
        description="Create a new workspace (a separate business/brand silo with its own accounts, leads, campaigns).",
        inputSchema={
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string", "description": "Workspace display name (e.g. 'Acme Corp Marketing')"},
                "description": {"type": "string"},
                "timezone": {"type": "string", "default": "UTC"},
                "color": {"type": "string", "description": "Hex color for UI accent", "default": "#4f8cff"},
            },
        },
    ),
    types.Tool(
        name="delete_workspace",
        description="Permanently delete a workspace and ALL its data (accounts, leads, campaigns, logs).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),
    types.Tool(
        name="update_workspace",
        description="Update workspace settings: company name/address (CAN-SPAM footer), tracking domain, custom unsubscribe footer, per-domain rate limit.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "name": {"type": "string"},
                "description": {"type": "string"},
                "color": {"type": "string"},
                "company_name": {"type": "string", "description": "Appears in unsubscribe footer"},
                "company_address": {"type": "string", "description": "Physical address required by CAN-SPAM"},
                "tracking_domain": {"type": "string", "description": "e.g. track.acmecorp.com - CNAME to primemailer.sovanza.net"},
                "unsubscribe_footer_html": {"type": "string", "description": "Custom HTML footer; supports {{unsubscribe_link}}, {{company_name}}, {{company_address}}"},
                "domain_send_limit_per_hour": {"type": "integer", "description": "Max emails/hour to single recipient domain"},
                "enable_open_tracking": {"type": "boolean", "description": "Off improves inbox placement during warmup"},
                "enable_click_tracking": {"type": "boolean", "description": "Off improves inbox placement (highest spam-trigger weight). Most cold-email pros leave off."},
                "plain_text_only": {"type": "boolean", "description": "Send single text/plain MIME — strongest deliverability lever during warmup. HTML in campaign bodies auto-stripped on send."},
            },
        },
    ),

    # Email Accounts
    types.Tool(
        name="list_accounts",
        description="List email sending accounts in a workspace, with daily quotas and remaining capacity.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),
    types.Tool(
        name="add_account",
        description="Add an SMTP email account to a workspace for sending campaigns.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "email", "display_name", "smtp_host", "smtp_username", "smtp_password"],
            "properties": {
                "workspace_id": {"type": "string"},
                "email": {"type": "string"},
                "display_name": {"type": "string"},
                "provider": {"type": "string", "enum": ["google", "microsoft", "other"], "default": "google"},
                "smtp_host": {"type": "string"},
                "smtp_port": {"type": "integer", "default": 587},
                "smtp_username": {"type": "string"},
                "smtp_password": {"type": "string", "description": "App password for Gmail/M365"},
                "imap_host": {"type": "string"},
                "imap_port": {"type": "integer", "default": 993},
                "daily_limit": {"type": "integer", "default": 400},
                "hourly_limit": {"type": "integer", "default": 50},
                "is_warmup_recipient": {"type": "boolean", "default": False, "description": "If true, this account is used as a Gmail/Outlook warmup destination only (NOT for outbound campaign sends). System will auto-move warmup mail from spam to inbox + reply."},
            },
        },
    ),
    types.Tool(
        name="get_account_stats",
        description="Get daily sending stats and remaining capacity for a workspace's accounts.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),

    # Leads
    types.Tool(
        name="list_leads",
        description="List leads in a workspace, optionally filtered by status.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "status": {"type": "string", "enum": ["new", "contacted", "replied", "interested", "not_interested", "bounced", "unsubscribed"]},
                "limit": {"type": "integer", "default": 100},
                "offset": {"type": "integer", "default": 0},
            },
        },
    ),
    types.Tool(
        name="count_leads",
        description="Count leads in a workspace by status.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "status": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="import_leads_csv",
        description="Import leads from a CSV string into a workspace. CSV must have an 'email' column; optional: first_name, last_name, company, title, industry, website, phone, linkedin, location.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "csv_content"],
            "properties": {
                "workspace_id": {"type": "string"},
                "csv_content": {"type": "string", "description": "Full CSV text content"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Tags to apply to imported leads"},
            },
        },
    ),
    types.Tool(
        name="score_all_leads",
        description="Re-score all leads in a workspace based on engagement (opens, clicks, replies).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),

    # Suppressions
    types.Tool(
        name="add_suppression",
        description="Add an email to a workspace's suppression list (won't be emailed).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "email"],
            "properties": {
                "workspace_id": {"type": "string"},
                "email": {"type": "string"},
                "reason": {"type": "string", "enum": ["bounce", "unsubscribe", "complaint", "manual"], "default": "manual"},
            },
        },
    ),
    types.Tool(
        name="list_suppressions",
        description="List suppressed emails in a workspace.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "limit": {"type": "integer", "default": 100},
            },
        },
    ),

    # Campaigns
    types.Tool(
        name="list_campaigns",
        description="List campaigns in a workspace, optionally filtered by status.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "status": {"type": "string", "enum": ["draft", "active", "paused", "completed", "archived"]},
            },
        },
    ),
    types.Tool(
        name="get_campaign_stats",
        description="Get detailed stats for a single campaign (sent, opens, clicks, replies, per-step breakdown).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "campaign_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="create_campaign",
        description="Create a new email campaign in a workspace. Use add_campaign_step afterwards to add the email sequence.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "name"],
            "properties": {
                "workspace_id": {"type": "string"},
                "name": {"type": "string"},
                "description": {"type": "string"},
                "campaign_type": {"type": "string", "enum": ["outbound", "follow_up", "nurture", "re_engagement"], "default": "outbound"},
                "target_tags": {"type": "array", "items": {"type": "string"}},
                "target_statuses": {"type": "array", "items": {"type": "string"}, "default": ["new"]},
                "sending_window_start": {"type": "string", "default": "09:00", "description": "HH:MM"},
                "sending_window_end": {"type": "string", "default": "17:00"},
            },
        },
    ),
    types.Tool(
        name="add_campaign_step",
        description="Add an email step (subject + body) to a campaign sequence. Step 1 sends immediately; later steps wait delay_days then check send_if condition.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "campaign_id", "subject", "body_html"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
                "subject": {"type": "string", "description": "Subject line - supports {{first_name}}, {{company}}, {{title}} etc."},
                "body_html": {"type": "string", "description": "HTML body - supports same Jinja2 variables"},
                "body_text": {"type": "string", "description": "Plain text fallback"},
                "delay_days": {"type": "integer", "default": 0, "description": "Days to wait after previous step"},
                "delay_hours": {"type": "integer", "default": 0},
                "send_if": {
                    "type": "string",
                    "enum": ["always", "no_reply", "no_open", "opened", "clicked"],
                    "default": "always",
                    "description": "Condition: only send this step if previous step matches",
                },
            },
        },
    ),
    types.Tool(
        name="activate_campaign",
        description="Activate a campaign so it starts sending on its next scheduled run.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "campaign_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="pause_campaign",
        description="Pause a campaign (stops sending until resumed).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "campaign_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="run_campaign_now",
        description="Run a campaign immediately - sends all eligible step emails right now.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "campaign_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
            },
        },
    ),

    # Direct send
    types.Tool(
        name="send_email",
        description="Send a single email immediately using the workspace's accounts (rotated automatically).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "to_email", "subject", "body_html"],
            "properties": {
                "workspace_id": {"type": "string"},
                "to_email": {"type": "string"},
                "subject": {"type": "string"},
                "body_html": {"type": "string"},
                "body_text": {"type": "string"},
            },
        },
    ),

    # Analytics
    types.Tool(
        name="get_analytics",
        description="Get full pipeline analytics for a workspace (sends, opens, clicks, replies, daily capacity, lead pipeline).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),
    types.Tool(
        name="get_email_logs",
        description="Get recent email send logs in a workspace with status, opens, clicks, replies.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
                "status": {"type": "string", "enum": ["sent", "failed", "bounced", "queued"]},
                "limit": {"type": "integer", "default": 50},
            },
        },
    ),

    # Email preview
    types.Tool(
        name="preview_email",
        description="Render an email exactly as it will appear when sent: spintax expanded, footer injected, with deliverability warnings. Uses sample lead data unless lead_id is provided.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "subject", "body_html"],
            "properties": {
                "workspace_id": {"type": "string"},
                "subject": {"type": "string"},
                "body_html": {"type": "string"},
                "body_text": {"type": "string"},
                "lead_id": {"type": "string", "description": "Optional - render with real lead data"},
            },
        },
    ),

    # AI personalization
    types.Tool(
        name="ai_generate_opener",
        description="Generate a 1-2 sentence personalized email opener for a specific lead using Claude. Requires ANTHROPIC_API_KEY env var.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "lead_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "lead_id": {"type": "string"},
                "context": {"type": "string", "description": "Campaign context"},
            },
        },
    ),
    types.Tool(
        name="ai_rewrite_for_lead",
        description="Rewrite an email body to be hyper-personalized for one lead using Claude.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "lead_id", "template_html"],
            "properties": {
                "workspace_id": {"type": "string"},
                "lead_id": {"type": "string"},
                "template_html": {"type": "string"},
                "context": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="ai_subject_lines",
        description="Generate N subject line variants for a given email body, optionally tailored to a lead.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "body_html"],
            "properties": {
                "workspace_id": {"type": "string"},
                "body_html": {"type": "string"},
                "lead_id": {"type": "string"},
                "count": {"type": "integer", "default": 5},
            },
        },
    ),

    # Campaign duplication
    types.Tool(
        name="duplicate_campaign",
        description="Clone a campaign (and all its steps) into a new draft campaign in the same workspace.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "campaign_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
                "new_name": {"type": "string"},
            },
        },
    ),

    # Bulk lead ops
    types.Tool(
        name="bulk_delete_leads",
        description="Delete multiple leads at once.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "lead_ids"],
            "properties": {
                "workspace_id": {"type": "string"},
                "lead_ids": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),
    types.Tool(
        name="bulk_set_lead_status",
        description="Update status on multiple leads at once.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "lead_ids", "status"],
            "properties": {
                "workspace_id": {"type": "string"},
                "lead_ids": {"type": "array", "items": {"type": "string"}},
                "status": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="bulk_tag_leads",
        description="Add tags to multiple leads at once.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "lead_ids", "tags"],
            "properties": {
                "workspace_id": {"type": "string"},
                "lead_ids": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),

    # API Keys
    types.Tool(
        name="create_api_key",
        description="Generate a new API key for external integrations (workspace-scoped).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "name"],
            "properties": {
                "workspace_id": {"type": "string"},
                "name": {"type": "string", "description": "Human-readable label"},
            },
        },
    ),
    types.Tool(
        name="list_api_keys",
        description="List API keys in a workspace.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),

    # Segments
    types.Tool(
        name="create_segment",
        description="Create a saved lead filter (dynamic segment). Rules are like [{\"field\":\"industry\",\"op\":\"eq\",\"value\":\"SaaS\"}]. Ops: eq, ne, in, contains, starts_with, is_set, is_empty.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "name", "rules"],
            "properties": {
                "workspace_id": {"type": "string"},
                "name": {"type": "string"},
                "rules": {"type": "array", "items": {"type": "object"}},
            },
        },
    ),
    types.Tool(
        name="evaluate_segment",
        description="Run a saved segment and return matching leads.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "segment_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "segment_id": {"type": "string"},
                "limit": {"type": "integer", "default": 100},
            },
        },
    ),

    # A/B winner
    types.Tool(
        name="get_ab_winner",
        description="Analyze A/B test variant performance for a campaign step and return the winner ranking.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "campaign_id", "step_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "campaign_id": {"type": "string"},
                "step_id": {"type": "string"},
                "min_sends": {"type": "integer", "default": 50},
            },
        },
    ),

    # Email validation
    types.Tool(
        name="validate_leads",
        description="Run SMTP-level mailbox validation on unverified leads in a workspace. Auto-suppresses invalid emails. Returns counts of valid/invalid/risky/unknown. Slow — ~2.5 min per 100 leads.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "limit": {"type": "integer", "default": 500, "description": "Max leads to validate this run (use a large number to validate all)"},
            },
        },
    ),
    types.Tool(
        name="get_validation_stats",
        description="Get email validation status counts for a workspace (valid / invalid / risky / unknown / unverified).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),

    # Inbox / Unibox
    types.Tool(
        name="list_inbox",
        description="List replies received in the workspace's unified inbox.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "status": {"type": "string", "enum": ["all", "unread", "read", "archived", "starred"], "default": "unread"},
                "lead_id": {"type": "string"},
                "campaign_id": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
            },
        },
    ),
    types.Tool(
        name="get_reply",
        description="Get full content of a single reply (subject, body, lead context, original email).",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "reply_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "reply_id": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="send_reply",
        description="Send a threaded reply via the same account that received the original message. Updates In-Reply-To/References headers automatically.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "reply_id", "body_html"],
            "properties": {
                "workspace_id": {"type": "string"},
                "reply_id": {"type": "string"},
                "body_html": {"type": "string"},
                "body_text": {"type": "string"},
                "subject": {"type": "string", "description": "Optional - defaults to 'Re: <orig>'"},
            },
        },
    ),
    types.Tool(
        name="mark_reply_read",
        description="Mark a reply as read or unread.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "reply_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "reply_id": {"type": "string"},
                "is_read": {"type": "boolean", "default": True},
            },
        },
    ),
    types.Tool(
        name="archive_reply",
        description="Archive or unarchive a reply.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id", "reply_id"],
            "properties": {
                "workspace_id": {"type": "string"},
                "reply_id": {"type": "string"},
                "archived": {"type": "boolean", "default": True},
            },
        },
    ),
    types.Tool(
        name="get_inbox_stats",
        description="Get inbox counts: total, unread, starred, archived.",
        inputSchema={
            "type": "object",
            "required": ["workspace_id"],
            "properties": {"workspace_id": {"type": "string"}},
        },
    ),

    # GDPR
    types.Tool(
        name="gdpr_export_lead",
        description="Export ALL data we have on a single email address (for GDPR data subject access requests).",
        inputSchema={
            "type": "object", "required": ["email"],
            "properties": {"email": {"type": "string"}},
        },
    ),
    types.Tool(
        name="gdpr_delete_lead",
        description="DELETE all data for an email and add to permanent suppression (right-to-erasure).",
        inputSchema={
            "type": "object", "required": ["email"],
            "properties": {"email": {"type": "string"}},
        },
    ),
]


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return TOOLS


# ── Tool Handlers ──

@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    try:
        result = await dispatch(name, arguments)
        return [types.TextContent(type="text", text=json.dumps(result, indent=2, default=str))]
    except httpx.HTTPStatusError as e:
        try:
            err = e.response.json()
            msg = err.get("detail", str(e))
        except Exception:
            msg = str(e)
        return [types.TextContent(type="text", text=f"Error: {msg}")]
    except Exception as e:
        return [types.TextContent(type="text", text=f"Error: {e}")]


async def dispatch(name: str, args: dict) -> Any:
    """Map MCP tool name → API call."""
    ws = args.get("workspace_id")

    # ── Workspaces ──
    if name == "list_workspaces":
        return await api_call("GET", "/api/workspaces")
    if name == "create_workspace":
        return await api_call("POST", "/api/workspaces", json_data={
            k: args[k] for k in ("name", "description", "timezone", "color") if k in args
        })
    if name == "delete_workspace":
        return await api_call("DELETE", f"/api/workspaces/{args['workspace_id']}")

    # ── Accounts ──
    if name == "list_accounts":
        return await api_call("GET", "/api/accounts", workspace_id=ws)
    if name == "add_account":
        body = {k: v for k, v in args.items() if k != "workspace_id"}
        return await api_call("POST", "/api/accounts", workspace_id=ws, json_data=body)
    if name == "get_account_stats":
        return await api_call("GET", "/api/accounts/stats", workspace_id=ws)

    # ── Leads ──
    if name == "list_leads":
        params = {k: args[k] for k in ("status", "limit", "offset") if k in args}
        return await api_call("GET", "/api/leads", workspace_id=ws, params=params)
    if name == "count_leads":
        params = {"status": args["status"]} if "status" in args else None
        return await api_call("GET", "/api/leads/count", workspace_id=ws, params=params)
    if name == "import_leads_csv":
        # Multipart upload - use a simple POST emulation via our own endpoint
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
            files = {"file": ("leads.csv", args["csv_content"], "text/csv")}
            params = {}
            if args.get("tags"):
                params["tags"] = ",".join(args["tags"])
            headers = {"X-Workspace-ID": ws}
            resp = await client.post(
                f"{PRIMEMAILER_API}/api/leads/import",
                files=files, params=params, headers=headers,
            )
            resp.raise_for_status()
            return resp.json()
    if name == "score_all_leads":
        return await api_call("POST", "/api/leads/score-all", workspace_id=ws)

    # ── Suppressions ──
    if name == "add_suppression":
        body = {"email": args["email"], "reason": args.get("reason", "manual")}
        return await api_call("POST", "/api/suppressions", workspace_id=ws, json_data=body)
    if name == "list_suppressions":
        params = {"limit": args.get("limit", 100)}
        return await api_call("GET", "/api/suppressions", workspace_id=ws, params=params)

    # ── Campaigns ──
    if name == "list_campaigns":
        params = {"status": args["status"]} if "status" in args else None
        return await api_call("GET", "/api/campaigns", workspace_id=ws, params=params)
    if name == "get_campaign_stats":
        return await api_call("GET", f"/api/campaigns/{args['campaign_id']}", workspace_id=ws)
    if name == "create_campaign":
        body = {k: v for k, v in args.items() if k != "workspace_id"}
        return await api_call("POST", "/api/campaigns", workspace_id=ws, json_data=body)
    if name == "add_campaign_step":
        body = {k: v for k, v in args.items() if k not in ("workspace_id", "campaign_id")}
        return await api_call("POST", f"/api/campaigns/{args['campaign_id']}/steps", workspace_id=ws, json_data=body)
    if name == "activate_campaign":
        return await api_call("POST", f"/api/campaigns/{args['campaign_id']}/activate", workspace_id=ws)
    if name == "pause_campaign":
        return await api_call("POST", f"/api/campaigns/{args['campaign_id']}/pause", workspace_id=ws)
    if name == "run_campaign_now":
        return await api_call("POST", f"/api/campaigns/{args['campaign_id']}/run", workspace_id=ws)

    # ── Direct send ──
    if name == "send_email":
        body = {k: args[k] for k in ("to_email", "subject", "body_html", "body_text") if k in args}
        return await api_call("POST", "/api/send", workspace_id=ws, json_data=body)

    # ── Analytics ──
    if name == "get_analytics":
        return await api_call("GET", "/api/analytics/overview", workspace_id=ws)
    if name == "get_email_logs":
        params = {k: args[k] for k in ("campaign_id", "status", "limit") if k in args}
        return await api_call("GET", "/api/analytics/email-logs", workspace_id=ws, params=params)

    # ── Workspace update ──
    if name == "update_workspace":
        body = {k: v for k, v in args.items() if k != "workspace_id"}
        return await api_call("PATCH", f"/api/workspaces/{ws}", json_data=body)

    # ── Preview ──
    if name == "preview_email":
        body = {k: args[k] for k in ("subject", "body_html", "body_text", "lead_id") if k in args}
        return await api_call("POST", "/api/preview", workspace_id=ws, json_data=body)

    # ── AI ──
    if name == "ai_generate_opener":
        body = {"lead_id": args["lead_id"], "context": args.get("context", "")}
        return await api_call("POST", "/api/ai/opener", workspace_id=ws, json_data=body)
    if name == "ai_rewrite_for_lead":
        body = {k: args[k] for k in ("template_html", "lead_id", "context") if k in args}
        return await api_call("POST", "/api/ai/rewrite", workspace_id=ws, json_data=body)
    if name == "ai_subject_lines":
        body = {k: args[k] for k in ("body_html", "lead_id", "count") if k in args}
        return await api_call("POST", "/api/ai/subjects", workspace_id=ws, json_data=body)

    # ── Campaign duplication ──
    if name == "duplicate_campaign":
        params = {"new_name": args["new_name"]} if "new_name" in args else None
        return await api_call("POST", f"/api/campaigns/{args['campaign_id']}/duplicate",
                              workspace_id=ws, params=params)

    # ── Bulk ops ──
    if name == "bulk_delete_leads":
        return await api_call("POST", "/api/leads/bulk/delete", workspace_id=ws,
                              json_data={"lead_ids": args["lead_ids"]})
    if name == "bulk_set_lead_status":
        return await api_call("POST", "/api/leads/bulk/status", workspace_id=ws,
                              json_data={"lead_ids": args["lead_ids"], "status": args["status"]})
    if name == "bulk_tag_leads":
        return await api_call("POST", "/api/leads/bulk/tag", workspace_id=ws,
                              json_data={"lead_ids": args["lead_ids"], "tags": args["tags"]})

    # ── API keys ──
    if name == "create_api_key":
        return await api_call("POST", "/api/keys", workspace_id=ws,
                              json_data={"name": args["name"]})
    if name == "list_api_keys":
        return await api_call("GET", "/api/keys", workspace_id=ws)

    # ── Segments ──
    if name == "create_segment":
        return await api_call("POST", "/api/segments", workspace_id=ws,
                              json_data={"name": args["name"], "rules": args["rules"]})
    if name == "evaluate_segment":
        params = {"limit": args.get("limit", 100)}
        return await api_call("GET", f"/api/segments/{args['segment_id']}/leads",
                              workspace_id=ws, params=params)

    # ── A/B winner ──
    if name == "get_ab_winner":
        params = {"min_sends": args.get("min_sends", 50)}
        return await api_call("GET", f"/api/campaigns/{args['campaign_id']}/steps/{args['step_id']}/ab-winner",
                              workspace_id=ws, params=params)

    # ── Validation ──
    if name == "validate_leads":
        params = {"limit": args.get("limit", 500)}
        return await api_call("POST", "/api/leads/validate-batch", workspace_id=ws, params=params)
    if name == "get_validation_stats":
        return await api_call("GET", "/api/leads/validation-stats", workspace_id=ws)

    # ── Inbox ──
    if name == "list_inbox":
        params = {k: args[k] for k in ("status", "lead_id", "campaign_id", "limit") if k in args}
        return await api_call("GET", "/api/inbox", workspace_id=ws, params=params)
    if name == "get_reply":
        return await api_call("GET", f"/api/inbox/{args['reply_id']}", workspace_id=ws)
    if name == "send_reply":
        body = {k: args[k] for k in ("body_html", "body_text", "subject") if k in args}
        return await api_call("POST", f"/api/inbox/{args['reply_id']}/reply",
                              workspace_id=ws, json_data=body)
    if name == "mark_reply_read":
        return await api_call("POST", f"/api/inbox/{args['reply_id']}/mark-read",
                              workspace_id=ws, params={"is_read": args.get("is_read", True)})
    if name == "archive_reply":
        return await api_call("POST", f"/api/inbox/{args['reply_id']}/archive",
                              workspace_id=ws, params={"archived": args.get("archived", True)})
    if name == "get_inbox_stats":
        return await api_call("GET", "/api/inbox/stats", workspace_id=ws)

    # ── GDPR ──
    if name == "gdpr_export_lead":
        return await api_call("GET", "/api/gdpr/export", params={"email": args["email"]})
    if name == "gdpr_delete_lead":
        return await api_call("POST", "/api/gdpr/delete", params={"email": args["email"]})

    raise ValueError(f"Unknown tool: {name}")


# ── Entry Points ──

async def run_stdio():
    """Run as stdio MCP server (for Claude Desktop, claude mcp add, etc)."""
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="primemailer",
                server_version="1.0.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


# Shared session manager for HTTP transport (mounted in routes.py)
session_manager = StreamableHTTPSessionManager(
    app=server,
    event_store=None,
    json_response=True,
    stateless=True,
)


def main():
    asyncio.run(run_stdio())


if __name__ == "__main__":
    main()
