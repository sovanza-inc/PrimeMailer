"""
FastAPI REST API for the full sales pipeline.
"""
import asyncio
import os
from datetime import datetime
from typing import Optional

from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Query, Request, Header
from fastapi.responses import RedirectResponse, Response, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from src.core.database import get_db, init_db
from src.core.models import EmailAccount, Lead, Campaign, CampaignStep, Workspace, User, utcnow
from src.core.sender import EmailSender
from src.core.leads import LeadManager
from src.core.campaigns import CampaignManager
from src.core.tracking import TrackingManager
from src.core.auth import (
    SESSION_COOKIE_NAME, SESSION_MAX_AGE,
    authenticate, create_session_token, ensure_admin_user,
    get_current_user, hash_password,
)


def get_workspace_id(
    request: Request,
    x_workspace_id: Optional[str] = Header(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> str:
    # API key requests are pinned to the key's workspace
    api_key_ws = getattr(request.state, "api_key_workspace_id", None)
    if api_key_ws:
        return api_key_ws
    """Resolve the active workspace ID from header, or fall back to default workspace."""
    if x_workspace_id:
        ws = db.query(Workspace).filter(Workspace.id == x_workspace_id).first()
        if ws:
            return ws.id
    default = db.query(Workspace).filter(Workspace.is_default == True).first()
    if not default:
        default = db.query(Workspace).first()
    if not default:
        raise HTTPException(500, "No workspace exists. Initialize the database.")
    return default.id

from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(_app):
    init_db()
    # Ensure admin user exists (env-driven)
    from src.core.database import SessionLocal
    db = SessionLocal()
    try:
        admin_pw = os.getenv("ADMIN_DEFAULT_PASSWORD", "change-me")
        ensure_admin_user(db, "admin", default_password=admin_pw)
    finally:
        db.close()

    try:
        from src.mcp_server.server import session_manager
        async with session_manager.run():
            yield
    except ImportError:
        yield


app = FastAPI(
    title="PrimeEmails", version="1.0.0",
    description="Sales Email Pipeline & Campaign Engine",
    lifespan=lifespan,
)

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR / "static")), name="static")


@app.api_route("/mcp", methods=["GET", "POST", "DELETE"], include_in_schema=False)
async def mcp_endpoint(request: Request):
    """MCP HTTP endpoint - Claude connects here to manage PrimeMailer."""
    import os as _os
    token_env = _os.getenv("PRIMEMAILER_MCP_TOKEN", "")
    if token_env:
        provided = (
            request.headers.get("x-mcp-token")
            or request.headers.get("authorization", "").replace("Bearer ", "")
        )
        if provided != token_env:
            raise HTTPException(401, "Invalid MCP token")
    from src.mcp_server.server import session_manager
    return await session_manager.handle_request(request.scope, request.receive, request._send)


# ──────────────────────────────────────────────
# Schemas
# ──────────────────────────────────────────────

class AccountCreate(BaseModel):
    email: str
    display_name: str
    smtp_host: str
    smtp_port: int = 587
    smtp_username: str
    smtp_password: str
    imap_host: Optional[str] = None
    imap_port: int = 993
    provider: str = "google"
    daily_limit: int = 400
    hourly_limit: int = 50
    is_warmup_recipient: bool = False  # if True: only used as warmup destination, not for outbound

class AccountUpdate(BaseModel):
    display_name: Optional[str] = None
    is_active: Optional[bool] = None
    daily_limit: Optional[int] = None
    hourly_limit: Optional[int] = None
    is_warmup_recipient: Optional[bool] = None
    warmup_enabled: Optional[bool] = None

class CampaignCreate(BaseModel):
    name: str
    description: Optional[str] = None
    campaign_type: str = "outbound"
    target_tags: list[str] = []
    target_statuses: list[str] = ["new"]
    sending_window_start: str = "09:00"
    sending_window_end: str = "17:00"
    sending_days: list[int] = [0, 1, 2, 3, 4]
    timezone: str = "UTC"
    account_ids: list[str] = []

class StepCreate(BaseModel):
    subject: str
    body_html: str
    body_text: Optional[str] = None
    delay_days: int = 0
    delay_hours: int = 0
    send_if: str = "always"
    ab_variants: Optional[list[dict]] = None

class SendOneRequest(BaseModel):
    to_email: str
    subject: str
    body_html: str
    body_text: Optional[str] = None

class LeadUpdate(BaseModel):
    status: Optional[str] = None
    tags: Optional[list[str]] = None
    score: Optional[int] = None

class SuppressionCreate(BaseModel):
    email: str
    reason: str = "manual"

class WorkspaceCreate(BaseModel):
    name: str
    slug: Optional[str] = None
    description: Optional[str] = None
    timezone: str = "UTC"
    color: str = "#4f8cff"
    company_name: Optional[str] = None
    company_address: Optional[str] = None
    tracking_domain: Optional[str] = None
    domain_send_limit_per_hour: int = 20

class WorkspaceUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    timezone: Optional[str] = None
    color: Optional[str] = None
    is_active: Optional[bool] = None
    company_name: Optional[str] = None
    company_address: Optional[str] = None
    tracking_domain: Optional[str] = None
    unsubscribe_footer_html: Optional[str] = None
    domain_send_limit_per_hour: Optional[int] = None
    enable_open_tracking: Optional[bool] = None
    enable_click_tracking: Optional[bool] = None
    plain_text_only: Optional[bool] = None
    webhook_url: Optional[str] = None
    webhook_secret: Optional[str] = None
    calendar_link: Optional[str] = None


# ──────────────────────────────────────────────
# Authentication
# ──────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str

class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@app.post("/api/auth/login", tags=["Auth"])
def login(data: LoginRequest, db: Session = Depends(get_db)):
    user = authenticate(db, data.username.strip(), data.password)
    if not user:
        raise HTTPException(401, "Invalid username or password")
    token = create_session_token(user.id)
    response = Response(content='{"status":"ok"}', media_type="application/json")
    response.set_cookie(
        SESSION_COOKIE_NAME, token,
        httponly=True, samesite="lax",
        max_age=SESSION_MAX_AGE, path="/",
    )
    return response


@app.post("/api/auth/logout", tags=["Auth"])
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


@app.get("/api/auth/me", tags=["Auth"])
def me(current_user: User = Depends(get_current_user)):
    return {
        "id": current_user.id,
        "username": current_user.username,
        "email": current_user.email,
        "name": current_user.name,
        "role": current_user.role,
        "last_login_at": str(current_user.last_login_at) if current_user.last_login_at else None,
    }


@app.post("/api/auth/change-password", tags=["Auth"])
def change_password(
    data: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from src.core.auth import verify_password
    if not verify_password(data.current_password, current_user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    if len(data.new_password) < 6:
        raise HTTPException(400, "New password must be at least 6 characters")
    current_user.password_hash = hash_password(data.new_password)
    db.commit()
    return {"status": "ok"}


# ──────────────────────────────────────────────
# Workspaces (multi-tenant)
# ──────────────────────────────────────────────

def _slugify(name: str) -> str:
    import re
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "workspace"


@app.get("/api/workspaces", tags=["Workspaces"])
def list_workspaces(db: Session = Depends(get_db)):
    workspaces = db.query(Workspace).order_by(Workspace.created_at).all()
    return [
        {
            "id": w.id, "name": w.name, "slug": w.slug,
            "description": w.description, "timezone": w.timezone,
            "color": w.color, "is_default": w.is_default, "is_active": w.is_active,
            "company_name": w.company_name, "company_address": w.company_address,
            "tracking_domain": w.tracking_domain,
            "unsubscribe_footer_html": w.unsubscribe_footer_html,
            "domain_send_limit_per_hour": w.domain_send_limit_per_hour,
            "enable_open_tracking": w.enable_open_tracking,
            "enable_click_tracking": w.enable_click_tracking,
            "plain_text_only": w.plain_text_only,
            "webhook_url": w.webhook_url,
            "calendar_link": w.calendar_link,
            "created_at": str(w.created_at),
        }
        for w in workspaces
    ]


@app.get("/api/workspaces/{workspace_id}", tags=["Workspaces"])
def get_workspace(workspace_id: str, db: Session = Depends(get_db)):
    w = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    if not w:
        raise HTTPException(404, "Workspace not found")
    return {
        "id": w.id, "name": w.name, "slug": w.slug,
        "description": w.description, "timezone": w.timezone,
        "color": w.color, "is_default": w.is_default, "is_active": w.is_active,
        "company_name": w.company_name, "company_address": w.company_address,
        "tracking_domain": w.tracking_domain,
        "unsubscribe_footer_html": w.unsubscribe_footer_html,
        "domain_send_limit_per_hour": w.domain_send_limit_per_hour,
        "enable_open_tracking": w.enable_open_tracking,
        "enable_click_tracking": w.enable_click_tracking,
        "plain_text_only": w.plain_text_only,
        "webhook_url": w.webhook_url,
        "webhook_secret": w.webhook_secret,
        "calendar_link": w.calendar_link,
        "created_at": str(w.created_at),
    }


@app.post("/api/workspaces", tags=["Workspaces"])
def create_workspace(data: WorkspaceCreate, db: Session = Depends(get_db)):
    slug = data.slug or _slugify(data.name)
    # Ensure unique slug
    base = slug
    n = 1
    while db.query(Workspace).filter(Workspace.slug == slug).first():
        n += 1
        slug = f"{base}-{n}"
    ws = Workspace(
        name=data.name, slug=slug,
        description=data.description, timezone=data.timezone, color=data.color,
    )
    db.add(ws)
    db.commit()
    db.refresh(ws)
    return {"id": ws.id, "name": ws.name, "slug": ws.slug, "status": "created"}


@app.patch("/api/workspaces/{workspace_id}", tags=["Workspaces"])
def update_workspace(workspace_id: str, data: WorkspaceUpdate, db: Session = Depends(get_db)):
    ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    if not ws:
        raise HTTPException(404, "Workspace not found")
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(ws, k, v)
    db.commit()
    return {"id": ws.id, "status": "updated"}


@app.delete("/api/workspaces/{workspace_id}", tags=["Workspaces"])
def delete_workspace(workspace_id: str, db: Session = Depends(get_db)):
    ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    if not ws:
        raise HTTPException(404, "Workspace not found")
    if ws.is_default:
        raise HTTPException(400, "Cannot delete the default workspace")
    # Cascade: delete dependent records
    db.query(EmailAccount).filter(EmailAccount.workspace_id == workspace_id).delete()
    db.query(Lead).filter(Lead.workspace_id == workspace_id).delete()
    from src.core.models import Suppression as Sup, EmailLog as ELog
    db.query(Sup).filter(Sup.workspace_id == workspace_id).delete()
    db.query(ELog).filter(ELog.workspace_id == workspace_id).delete()
    # Campaigns and steps cascade through campaign_id
    campaign_ids = [c.id for c in db.query(Campaign).filter(Campaign.workspace_id == workspace_id).all()]
    if campaign_ids:
        db.query(CampaignStep).filter(CampaignStep.campaign_id.in_(campaign_ids)).delete(synchronize_session=False)
        db.query(Campaign).filter(Campaign.workspace_id == workspace_id).delete()
    db.delete(ws)
    db.commit()
    return {"id": workspace_id, "status": "deleted"}


# ──────────────────────────────────────────────
# Email Accounts (workspace-scoped)
# ──────────────────────────────────────────────

@app.post("/api/accounts", tags=["Accounts"])
def create_account(
    data: AccountCreate,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    account = EmailAccount(workspace_id=workspace_id, **data.model_dump())
    db.add(account)
    db.commit()
    db.refresh(account)
    return {"id": account.id, "email": account.email, "status": "created"}


@app.get("/api/accounts", tags=["Accounts"])
def list_accounts(db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id)):
    accounts = db.query(EmailAccount).filter(EmailAccount.workspace_id == workspace_id).all()
    return [
        {
            "id": a.id, "email": a.email, "display_name": a.display_name,
            "provider": a.provider, "is_active": a.is_active,
            "daily_limit": a.daily_limit, "sent_today": a.emails_sent_today,
            "remaining": a.daily_limit - a.emails_sent_today,
            "warmup_score": a.warmup_score,
            "warmup_started_at": str(a.warmup_started_at) if a.warmup_started_at else None,
            "warmup_enabled": a.warmup_enabled,
            "is_warmup_recipient": a.is_warmup_recipient,
        }
        for a in accounts
    ]


@app.patch("/api/accounts/{account_id}", tags=["Accounts"])
def update_account(
    account_id: str, data: AccountUpdate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    account = db.query(EmailAccount).filter(
        EmailAccount.id == account_id,
        EmailAccount.workspace_id == workspace_id,
    ).first()
    if not account:
        raise HTTPException(404, "Account not found")
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(account, k, v)
    db.commit()
    return {"id": account.id, "status": "updated"}


@app.get("/api/accounts/stats", tags=["Accounts"])
def account_stats(db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id)):
    sender = EmailSender(db, workspace_id)
    return sender.get_daily_stats()


# ──────────────────────────────────────────────
# Leads (workspace-scoped)
# ──────────────────────────────────────────────

@app.post("/api/leads/import", tags=["Leads"])
async def import_leads(
    file: UploadFile = File(...),
    tags: str = Query("", description="Comma-separated tags"),
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    content = (await file.read()).decode("utf-8")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    mgr = LeadManager(db, workspace_id)
    stats = mgr.import_from_csv(content, tags=tag_list)
    return stats


@app.get("/api/leads", tags=["Leads"])
def list_leads(
    status: Optional[str] = None,
    limit: int = 100, offset: int = 0,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = LeadManager(db, workspace_id)
    leads = mgr.get_leads(status=status, limit=limit, offset=offset)
    return [
        {
            "id": l.id, "email": l.email, "first_name": l.first_name,
            "last_name": l.last_name, "company": l.company, "title": l.title,
            "status": l.status, "score": l.score, "tags": l.tags,
        }
        for l in leads
    ]


@app.get("/api/leads/count", tags=["Leads"])
def count_leads(
    status: Optional[str] = None,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = LeadManager(db, workspace_id)
    return {"count": mgr.count_leads(status=status)}


@app.patch("/api/leads/{lead_id}", tags=["Leads"])
def update_lead(
    lead_id: str, data: LeadUpdate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    lead = db.query(Lead).filter(
        Lead.id == lead_id, Lead.workspace_id == workspace_id,
    ).first()
    if not lead:
        raise HTTPException(404, "Lead not found")
    if data.status:
        lead.status = data.status
    if data.tags is not None:
        lead.tags = list(set((lead.tags or []) + data.tags))
    if data.score is not None:
        lead.score = data.score
    db.commit()
    return {"id": lead.id, "status": "updated"}


@app.post("/api/leads/score-all", tags=["Leads"])
def score_all_leads(db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id)):
    mgr = LeadManager(db, workspace_id)
    return {"scored": mgr.score_all_leads()}


@app.post("/api/leads/validate-batch", tags=["Leads"])
async def validate_leads_batch(
    limit: int = 500,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    """Run SMTP-level mailbox validation on unverified leads in this workspace."""
    from src.routines.validate_leads import run as run_validation
    summary = await run_validation(workspace_id=workspace_id, limit=limit)
    return summary


@app.get("/api/leads/validation-stats", tags=["Leads"])
def validation_stats(
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from sqlalchemy import func
    rows = (
        db.query(Lead.validation_status, func.count(Lead.id))
        .filter(Lead.workspace_id == workspace_id)
        .group_by(Lead.validation_status)
        .all()
    )
    out = {"valid": 0, "invalid": 0, "risky": 0, "unknown": 0, "unverified": 0}
    for status, count in rows:
        if status is None:
            out["unverified"] = count
        elif status in out:
            out[status] = count
    out["total"] = sum(out.values())
    return out


# ──────────────────────────────────────────────
# Suppressions (workspace-scoped)
# ──────────────────────────────────────────────

@app.post("/api/suppressions", tags=["Suppressions"])
def add_suppression(
    data: SuppressionCreate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = LeadManager(db, workspace_id)
    mgr.add_suppression(data.email, data.reason)
    return {"email": data.email, "status": "suppressed"}


@app.get("/api/suppressions", tags=["Suppressions"])
def list_suppressions(
    limit: int = 100,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = LeadManager(db, workspace_id)
    items = mgr.get_suppressions(limit=limit)
    return [{"email": s.email, "reason": s.reason, "created_at": str(s.created_at)} for s in items]


# ──────────────────────────────────────────────
# Campaigns (workspace-scoped)
# ──────────────────────────────────────────────

@app.post("/api/campaigns", tags=["Campaigns"])
def create_campaign(
    data: CampaignCreate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = CampaignManager(db, workspace_id)
    campaign = mgr.create_campaign(**data.model_dump())
    return {"id": campaign.id, "name": campaign.name, "status": "created"}


@app.get("/api/campaigns", tags=["Campaigns"])
def list_campaigns(
    status: Optional[str] = None,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = CampaignManager(db, workspace_id)
    return [
        {
            "id": c.id, "name": c.name, "status": c.status,
            "type": c.campaign_type, "total_sent": c.total_sent,
            "created_at": str(c.created_at),
        }
        for c in mgr.list_campaigns(status=status)
    ]


@app.get("/api/campaigns/{campaign_id}", tags=["Campaigns"])
def get_campaign(
    campaign_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    return CampaignManager(db, workspace_id).get_campaign_stats(campaign_id)


@app.get("/api/campaigns/{campaign_id}/full", tags=["Campaigns"])
def get_campaign_full(
    campaign_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    """Full campaign details including step bodies and per-step stats."""
    from src.core.models import EmailLog
    mgr = CampaignManager(db, workspace_id)
    c = mgr.get_campaign(campaign_id)
    if not c:
        raise HTTPException(404, "Campaign not found")

    logs = db.query(EmailLog).filter(EmailLog.campaign_id == campaign_id).all()
    sent = [l for l in logs if l.status == "sent"]

    def step_stats(step_id):
        s = [l for l in sent if l.campaign_step_id == step_id]
        n = len(s)
        return {
            "sent": n,
            "opened": sum(1 for l in s if l.opened),
            "clicked": sum(1 for l in s if l.clicked),
            "replied": sum(1 for l in s if l.replied),
            "open_rate": round(sum(1 for l in s if l.opened) / n * 100, 1) if n else 0,
            "reply_rate": round(sum(1 for l in s if l.replied) / n * 100, 1) if n else 0,
        }

    return {
        "id": c.id, "name": c.name, "description": c.description,
        "status": c.status, "campaign_type": c.campaign_type,
        "target_tags": c.target_tags or [], "target_statuses": c.target_statuses or [],
        "sending_window_start": c.sending_window_start,
        "sending_window_end": c.sending_window_end,
        "sending_days": c.sending_days or [],
        "timezone": c.timezone,
        "total_sent": c.total_sent,
        "created_at": str(c.created_at),
        "updated_at": str(c.updated_at) if c.updated_at else None,
        "steps": [
            {
                "id": s.id, "step_order": s.step_order,
                "subject": s.subject, "body_html": s.body_html,
                "body_text": s.body_text,
                "delay_days": s.delay_days, "delay_hours": s.delay_hours,
                "send_if": s.send_if,
                "ab_variants": s.ab_variants,
                "stats": step_stats(s.id),
            }
            for s in c.steps
        ],
        "stats": {
            "total_sent": len(sent),
            "opened": sum(1 for l in sent if l.opened),
            "clicked": sum(1 for l in sent if l.clicked),
            "replied": sum(1 for l in sent if l.replied),
            "bounced": sum(1 for l in logs if l.status == "bounced"),
            "failed": sum(1 for l in logs if l.status == "failed"),
            "open_rate": round(sum(1 for l in sent if l.opened) / len(sent) * 100, 1) if sent else 0,
            "click_rate": round(sum(1 for l in sent if l.clicked) / len(sent) * 100, 1) if sent else 0,
            "reply_rate": round(sum(1 for l in sent if l.replied) / len(sent) * 100, 1) if sent else 0,
        },
    }


class CampaignUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    target_tags: Optional[list[str]] = None
    target_statuses: Optional[list[str]] = None
    sending_window_start: Optional[str] = None
    sending_window_end: Optional[str] = None
    sending_days: Optional[list[int]] = None
    timezone: Optional[str] = None


@app.patch("/api/campaigns/{campaign_id}", tags=["Campaigns"])
def update_campaign(
    campaign_id: str, data: CampaignUpdate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = CampaignManager(db, workspace_id)
    c = mgr.get_campaign(campaign_id)
    if not c:
        raise HTTPException(404, "Campaign not found")
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(c, k, v)
    db.commit()
    return {"id": campaign_id, "status": "updated"}


class StepUpdate(BaseModel):
    subject: Optional[str] = None
    body_html: Optional[str] = None
    body_text: Optional[str] = None
    delay_days: Optional[int] = None
    delay_hours: Optional[int] = None
    send_if: Optional[str] = None


@app.patch("/api/campaigns/{campaign_id}/steps/{step_id}", tags=["Campaigns"])
def update_campaign_step(
    campaign_id: str, step_id: str, data: StepUpdate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = CampaignManager(db, workspace_id)
    c = mgr.get_campaign(campaign_id)
    if not c:
        raise HTTPException(404, "Campaign not found")
    step = next((s for s in c.steps if s.id == step_id), None)
    if not step:
        raise HTTPException(404, "Step not found")
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(step, k, v)
    db.commit()
    return {"id": step_id, "status": "updated"}


@app.delete("/api/campaigns/{campaign_id}/steps/{step_id}", tags=["Campaigns"])
def delete_campaign_step(
    campaign_id: str, step_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    mgr = CampaignManager(db, workspace_id)
    c = mgr.get_campaign(campaign_id)
    if not c:
        raise HTTPException(404, "Campaign not found")
    step = next((s for s in c.steps if s.id == step_id), None)
    if not step:
        raise HTTPException(404, "Step not found")
    db.delete(step)
    db.commit()
    return {"id": step_id, "status": "deleted"}


@app.get("/api/campaigns/{campaign_id}/target-leads", tags=["Campaigns"])
def campaign_target_leads(
    campaign_id: str, limit: int = 100,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    """Leads matching this campaign's targeting tags + statuses."""
    mgr = CampaignManager(db, workspace_id)
    c = mgr.get_campaign(campaign_id)
    if not c:
        raise HTTPException(404, "Campaign not found")
    leads = LeadManager(db, workspace_id).get_leads_for_campaign(
        campaign_id=campaign_id,
        target_tags=c.target_tags,
        target_statuses=c.target_statuses or ["new"],
        exclude_contacted_in_campaign=False,
        limit=limit,
    )
    total = LeadManager(db, workspace_id).get_leads_for_campaign(
        campaign_id=campaign_id,
        target_tags=c.target_tags,
        target_statuses=c.target_statuses or ["new"],
        exclude_contacted_in_campaign=False,
        limit=10000,
    )
    return {
        "total": len(total),
        "leads": [
            {
                "id": l.id, "email": l.email,
                "first_name": l.first_name, "last_name": l.last_name,
                "company": l.company, "title": l.title,
                "status": l.status, "score": l.score,
            }
            for l in leads
        ],
    }


@app.post("/api/campaigns/{campaign_id}/steps", tags=["Campaigns"])
def add_campaign_step(
    campaign_id: str, data: StepCreate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    step = CampaignManager(db, workspace_id).add_step(campaign_id, **data.model_dump())
    return {"id": step.id, "step_order": step.step_order, "status": "created"}


@app.post("/api/campaigns/{campaign_id}/activate", tags=["Campaigns"])
def activate_campaign(
    campaign_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    campaign = CampaignManager(db, workspace_id).update_campaign_status(campaign_id, "active")
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    return {"id": campaign.id, "status": campaign.status}


@app.post("/api/campaigns/{campaign_id}/pause", tags=["Campaigns"])
def pause_campaign(
    campaign_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    campaign = CampaignManager(db, workspace_id).update_campaign_status(campaign_id, "paused")
    return {"id": campaign.id, "status": campaign.status}


@app.post("/api/campaigns/{campaign_id}/run", tags=["Campaigns"])
async def run_campaign(
    campaign_id: str, force: bool = False,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    """Run a campaign. By default honors sending window; pass ?force=true to override."""
    results = await CampaignManager(db, workspace_id).run_campaign(campaign_id, force=force)
    return {"campaign_id": campaign_id, "force": force, "results": results}


@app.post("/api/campaigns/{campaign_id}/steps/{step_id}/run", tags=["Campaigns"])
async def run_campaign_step(
    campaign_id: str, step_id: str, max_sends: int = 500, force: bool = False,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    return await CampaignManager(db, workspace_id).execute_campaign_step(
        campaign_id, step_id, max_sends, force=force,
    )


# ──────────────────────────────────────────────
# Direct Send
# ──────────────────────────────────────────────

@app.post("/api/send", tags=["Send"])
async def send_email(
    data: SendOneRequest,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    sender = EmailSender(db, workspace_id)
    log = await sender.send_one(
        to_email=data.to_email, subject=data.subject,
        body_html=data.body_html, body_text=data.body_text,
    )
    return {"id": log.id, "status": log.status, "from": log.from_email}


# ──────────────────────────────────────────────
# Tracking Endpoints (pixel, click redirect, unsubscribe)
# ──────────────────────────────────────────────

# 1x1 transparent GIF
PIXEL_GIF = bytes([
    0x47, 0x49, 0x46, 0x38, 0x39, 0x61, 0x01, 0x00, 0x01, 0x00,
    0x80, 0x00, 0x00, 0xff, 0xff, 0xff, 0x00, 0x00, 0x00, 0x21,
    0xf9, 0x04, 0x01, 0x00, 0x00, 0x00, 0x00, 0x2c, 0x00, 0x00,
    0x00, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x02, 0x02, 0x44,
    0x01, 0x00, 0x3b,
])


@app.get("/track/open/{tracking_id}", tags=["Tracking"])
def track_open(tracking_id: str, request: Request, db: Session = Depends(get_db)):
    tracker = TrackingManager(db)
    tracker.record_open(
        tracking_id,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return Response(content=PIXEL_GIF, media_type="image/gif")


@app.get("/track/click/{tracking_id}", tags=["Tracking"])
def track_click(tracking_id: str, url: str, request: Request, db: Session = Depends(get_db)):
    tracker = TrackingManager(db)
    original_url = tracker.record_click(
        tracking_id,
        url=url,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    if original_url:
        return RedirectResponse(original_url)
    raise HTTPException(404, "Link not found")


@app.get("/unsubscribe/{tracking_id}", response_class=HTMLResponse, tags=["Tracking"])
def unsubscribe(tracking_id: str, db: Session = Depends(get_db)):
    tracker = TrackingManager(db)
    success = tracker.record_unsubscribe(tracking_id=tracking_id)

    if success:
        bg, fg = "#dcfce7", "#16a34a"
        icon = '<polyline points="20 6 9 17 4 12"/>'
        heading = "You have been unsubscribed"
        msg = "You will not receive any further emails from us. We are sorry to see you go."
    else:
        bg, fg = "#fef3c7", "#d97706"
        icon = '<circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>'
        heading = "Already unsubscribed"
        msg = "This email address is already on our suppression list."

    page = (
        '<!DOCTYPE html><html lang="en"><head>'
        '<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Unsubscribed</title><style>'
        'body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;'
        'background:#f5f7fa;display:flex;align-items:center;justify-content:center;'
        'min-height:100vh;margin:0;padding:24px}'
        '.card{background:white;border-radius:14px;padding:48px 36px;max-width:460px;width:100%;'
        'box-shadow:0 10px 40px rgba(0,0,0,0.08);text-align:center}'
        f'.icon{{width:64px;height:64px;border-radius:50%;background:{bg};color:{fg};'
        'display:inline-flex;align-items:center;justify-content:center;margin-bottom:18px}'
        'h1{font-size:22px;color:#111;margin:0 0 8px}'
        'p{color:#555;line-height:1.6;margin:0 0 6px;font-size:14px}'
        '.small{font-size:12px;color:#999;margin-top:18px}'
        '</style></head><body><div class="card">'
        f'<div class="icon"><svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">{icon}</svg></div>'
        f'<h1>{heading}</h1>'
        f'<p>{msg}</p>'
        '<p class="small">If this was a mistake, reply to one of our previous emails and we will restore you.</p>'
        '</div></body></html>'
    )
    return HTMLResponse(content=page)


# ──────────────────────────────────────────────
# Analytics / Dashboard
# ──────────────────────────────────────────────

@app.get("/api/analytics/overview", tags=["Analytics"])
def analytics_overview(
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    """Full pipeline overview, scoped to current workspace."""
    from src.core.models import EmailLog, Lead, Suppression, EmailAccount
    from sqlalchemy import func

    total_leads = db.query(func.count(Lead.id)).filter(Lead.workspace_id == workspace_id).scalar()
    leads_by_status = dict(
        db.query(Lead.status, func.count(Lead.id))
        .filter(Lead.workspace_id == workspace_id)
        .group_by(Lead.status).all()
    )

    base = db.query(func.count(EmailLog.id)).filter(EmailLog.workspace_id == workspace_id)
    total_sent = base.filter(EmailLog.status == "sent").scalar()
    total_opened = base.filter(EmailLog.opened == True).scalar()
    total_clicked = base.filter(EmailLog.clicked == True).scalar()
    total_replied = base.filter(EmailLog.replied == True).scalar()
    total_bounced = base.filter(EmailLog.status == "bounced").scalar()
    total_suppressed = (
        db.query(func.count(Suppression.id))
        .filter(Suppression.workspace_id == workspace_id)
        .scalar()
    )

    sender = EmailSender(db, workspace_id)
    daily_stats = sender.get_daily_stats()

    tracker = TrackingManager(db, workspace_id)
    tracking_24h = tracker.get_tracking_summary(24)

    return {
        "leads": {"total": total_leads, "by_status": leads_by_status},
        "emails": {
            "total_sent": total_sent,
            "opened": total_opened,
            "clicked": total_clicked,
            "replied": total_replied,
            "bounced": total_bounced,
            "open_rate": round(total_opened / total_sent * 100, 1) if total_sent else 0,
            "click_rate": round(total_clicked / total_sent * 100, 1) if total_sent else 0,
            "reply_rate": round(total_replied / total_sent * 100, 1) if total_sent else 0,
        },
        "suppressions": total_suppressed,
        "today": daily_stats,
        "last_24h_events": tracking_24h,
    }


@app.get("/api/analytics/email-logs", tags=["Analytics"])
def email_logs(
    campaign_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import EmailLog
    q = db.query(EmailLog).filter(EmailLog.workspace_id == workspace_id)
    if campaign_id:
        q = q.filter(EmailLog.campaign_id == campaign_id)
    if status:
        q = q.filter(EmailLog.status == status)
    logs = q.order_by(EmailLog.created_at.desc()).offset(offset).limit(limit).all()
    return [
        {
            "id": l.id, "to": l.to_email, "from": l.from_email,
            "subject": l.subject, "status": l.status,
            "opened": l.opened, "clicked": l.clicked, "replied": l.replied,
            "sent_at": str(l.sent_at) if l.sent_at else None,
            "error": l.error_message,
        }
        for l in logs
    ]


# ──────────────────────────────────────────────
# Health
# ──────────────────────────────────────────────

@app.get("/health", tags=["System"])
def health():
    return {"status": "ok", "service": "PrimeEmails", "version": "1.0.0"}


# ──────────────────────────────────────────────
# Unibox (Replies)
# ──────────────────────────────────────────────

class ReplyComposeRequest(BaseModel):
    body_html: str
    body_text: Optional[str] = None
    subject: Optional[str] = None  # default: "Re: <orig subject>"


@app.get("/api/inbox", tags=["Inbox"])
def list_inbox(
    status: str = Query("all", description="all | unread | read | archived | starred"),
    account_id: Optional[str] = None,
    campaign_id: Optional[str] = None,
    lead_id: Optional[str] = None,
    limit: int = 50, offset: int = 0,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Reply
    q = db.query(Reply).filter(Reply.workspace_id == workspace_id)
    if status == "unread":
        q = q.filter(Reply.is_read == False, Reply.is_archived == False)
    elif status == "read":
        q = q.filter(Reply.is_read == True, Reply.is_archived == False)
    elif status == "archived":
        q = q.filter(Reply.is_archived == True)
    elif status == "starred":
        q = q.filter(Reply.is_starred == True)
    elif status == "all":
        q = q.filter(Reply.is_archived == False)

    if account_id: q = q.filter(Reply.account_id == account_id)
    if campaign_id: q = q.filter(Reply.campaign_id == campaign_id)
    if lead_id: q = q.filter(Reply.lead_id == lead_id)

    replies = q.order_by(Reply.received_at.desc().nullslast()).offset(offset).limit(limit).all()

    return [
        {
            "id": r.id,
            "from_email": r.from_email,
            "from_name": r.from_name,
            "to_email": r.to_email,
            "subject": r.subject,
            "snippet": r.snippet,
            "is_read": r.is_read,
            "is_archived": r.is_archived,
            "is_starred": r.is_starred,
            "lead_id": r.lead_id,
            "campaign_id": r.campaign_id,
            "ai_classification": r.ai_classification,
            "received_at": str(r.received_at) if r.received_at else None,
        }
        for r in replies
    ]


@app.post("/api/inbox/{reply_id}/regenerate-draft", tags=["Inbox"])
async def regenerate_ai_draft(
    reply_id: str,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    """Re-run AI classification + drafting on a reply."""
    from src.core.models import Reply
    from src.routines.ai_reply_handler import classify_and_draft
    r = db.query(Reply).filter(Reply.id == reply_id, Reply.workspace_id == workspace_id).first()
    if not r:
        raise HTTPException(404)
    lead = db.query(Lead).filter(Lead.id == r.lead_id).first() if r.lead_id else None
    from src.core.models import EmailLog
    original = db.query(EmailLog).filter(EmailLog.id == r.email_log_id).first() if r.email_log_id else None
    result = await classify_and_draft(r, lead, original)
    r.ai_classification = result["classification"]
    r.ai_action = result["action"]
    r.ai_draft_subject = result["draft_subject"]
    r.ai_draft_body_html = result["draft_body"]
    r.ai_drafted_at = utcnow()
    db.commit()
    return result


@app.get("/api/inbox/stats", tags=["Inbox"])
def inbox_stats(
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Reply
    from sqlalchemy import func
    base = db.query(func.count(Reply.id)).filter(Reply.workspace_id == workspace_id)
    return {
        "total": base.filter(Reply.is_archived == False).scalar(),
        "unread": base.filter(Reply.is_read == False, Reply.is_archived == False).scalar(),
        "starred": base.filter(Reply.is_starred == True).scalar(),
        "archived": base.filter(Reply.is_archived == True).scalar(),
    }


@app.get("/api/inbox/{reply_id}", tags=["Inbox"])
def get_reply(
    reply_id: str,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Reply, Lead, Campaign, EmailLog
    r = db.query(Reply).filter(
        Reply.id == reply_id, Reply.workspace_id == workspace_id,
    ).first()
    if not r:
        raise HTTPException(404, "Reply not found")

    lead = db.query(Lead).filter(Lead.id == r.lead_id).first() if r.lead_id else None
    campaign = db.query(Campaign).filter(Campaign.id == r.campaign_id).first() if r.campaign_id else None
    original = db.query(EmailLog).filter(EmailLog.id == r.email_log_id).first() if r.email_log_id else None

    return {
        "id": r.id,
        "from_email": r.from_email,
        "from_name": r.from_name,
        "to_email": r.to_email,
        "subject": r.subject,
        "body_text": r.body_text,
        "body_html": r.body_html,
        "snippet": r.snippet,
        "message_id": r.message_id,
        "in_reply_to": r.in_reply_to,
        "is_read": r.is_read, "is_archived": r.is_archived, "is_starred": r.is_starred,
        "ai_classification": r.ai_classification,
        "ai_action": r.ai_action,
        "ai_draft_subject": r.ai_draft_subject,
        "ai_draft_body_html": r.ai_draft_body_html,
        "ai_drafted_at": str(r.ai_drafted_at) if r.ai_drafted_at else None,
        "ai_draft_sent": r.ai_draft_sent,
        "received_at": str(r.received_at) if r.received_at else None,
        "lead": {
            "id": lead.id, "first_name": lead.first_name, "last_name": lead.last_name,
            "company": lead.company, "title": lead.title, "status": lead.status,
            "tags": lead.tags, "score": lead.score,
        } if lead else None,
        "campaign": {"id": campaign.id, "name": campaign.name} if campaign else None,
        "original_email": {
            "subject": original.subject, "sent_at": str(original.sent_at) if original.sent_at else None,
            "tracking_id": original.tracking_id,
        } if original else None,
    }


@app.post("/api/inbox/{reply_id}/mark-read", tags=["Inbox"])
def mark_reply_read(
    reply_id: str,
    is_read: bool = True,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Reply
    r = db.query(Reply).filter(Reply.id == reply_id, Reply.workspace_id == workspace_id).first()
    if not r: raise HTTPException(404)
    r.is_read = is_read
    db.commit()
    return {"id": reply_id, "is_read": r.is_read}


@app.post("/api/inbox/{reply_id}/star", tags=["Inbox"])
def star_reply(
    reply_id: str,
    starred: bool = True,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Reply
    r = db.query(Reply).filter(Reply.id == reply_id, Reply.workspace_id == workspace_id).first()
    if not r: raise HTTPException(404)
    r.is_starred = starred
    db.commit()
    return {"id": reply_id, "is_starred": r.is_starred}


@app.post("/api/inbox/{reply_id}/archive", tags=["Inbox"])
def archive_reply(
    reply_id: str,
    archived: bool = True,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Reply
    r = db.query(Reply).filter(Reply.id == reply_id, Reply.workspace_id == workspace_id).first()
    if not r: raise HTTPException(404)
    r.is_archived = archived
    db.commit()
    return {"id": reply_id, "is_archived": r.is_archived}


@app.post("/api/inbox/{reply_id}/reply", tags=["Inbox"])
async def send_reply(
    reply_id: str,
    data: ReplyComposeRequest,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    """Reply to a received message via the same account that received it (threaded)."""
    from src.core.models import Reply, EmailAccount
    import aiosmtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formataddr, make_msgid

    r = db.query(Reply).filter(Reply.id == reply_id, Reply.workspace_id == workspace_id).first()
    if not r:
        raise HTTPException(404, "Reply not found")

    account = db.query(EmailAccount).filter(EmailAccount.id == r.account_id).first()
    if not account or not account.is_active:
        raise HTTPException(400, "The receiving account is unavailable")

    subject = data.subject or (
        r.subject if r.subject.lower().startswith("re:") else f"Re: {r.subject}"
    )

    msg = MIMEMultipart("alternative")
    msg["From"] = formataddr((account.display_name, account.email))
    msg["To"] = r.from_email
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=account.email.split("@")[1])
    if r.message_id:
        msg["In-Reply-To"] = f"<{r.message_id}>"
        existing_refs = (r.refs or "").strip()
        msg["References"] = f"{existing_refs} <{r.message_id}>".strip()
    if data.body_text:
        msg.attach(MIMEText(data.body_text, "plain", "utf-8"))
    msg.attach(MIMEText(data.body_html, "html", "utf-8"))

    try:
        await aiosmtplib.send(
            msg,
            hostname=account.smtp_host, port=account.smtp_port,
            username=account.smtp_username, password=account.smtp_password,
            start_tls=True, timeout=30,
        )
    except Exception as e:
        raise HTTPException(500, f"SMTP send failed: {str(e)[:200]}")

    # Mark the original reply as read
    r.is_read = True
    db.commit()
    return {"status": "sent", "to": r.from_email, "subject": subject, "from": account.email}


# ──────────────────────────────────────────────
# Email Preview
# ──────────────────────────────────────────────

class PreviewRequest(BaseModel):
    subject: str
    body_html: str
    body_text: Optional[str] = None
    lead_id: Optional[str] = None  # use real lead, else sample data


@app.post("/api/preview", tags=["Preview"])
def preview_email(
    data: PreviewRequest,
    db: Session = Depends(get_db),
    workspace_id: str = Depends(get_workspace_id),
):
    """Render an email exactly as it will be sent (spintax, footer, headers, warnings)."""
    from src.core.preview import render_preview
    return render_preview(
        db, workspace_id, data.subject, data.body_html,
        data.body_text, data.lead_id,
    )


# ──────────────────────────────────────────────
# AI Personalization
# ──────────────────────────────────────────────

class AIOpenerRequest(BaseModel):
    lead_id: str
    context: Optional[str] = ""

class AIRewriteRequest(BaseModel):
    template_html: str
    lead_id: str
    context: Optional[str] = ""

class AISubjectsRequest(BaseModel):
    body_html: str
    lead_id: Optional[str] = None
    count: int = 5


@app.post("/api/ai/opener", tags=["AI"])
async def ai_opener(
    data: AIOpenerRequest,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.ai_personalize import AIPersonalizer
    lead = db.query(Lead).filter(Lead.id == data.lead_id, Lead.workspace_id == workspace_id).first()
    if not lead:
        raise HTTPException(404, "Lead not found")
    return await AIPersonalizer().generate_opener(lead, context=data.context)


@app.post("/api/ai/rewrite", tags=["AI"])
async def ai_rewrite(
    data: AIRewriteRequest,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.ai_personalize import AIPersonalizer
    lead = db.query(Lead).filter(Lead.id == data.lead_id, Lead.workspace_id == workspace_id).first()
    if not lead:
        raise HTTPException(404, "Lead not found")
    return await AIPersonalizer().rewrite_for_lead(data.template_html, lead, context=data.context)


@app.post("/api/ai/subjects", tags=["AI"])
async def ai_subjects(
    data: AISubjectsRequest,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.ai_personalize import AIPersonalizer
    lead = None
    if data.lead_id:
        lead = db.query(Lead).filter(Lead.id == data.lead_id, Lead.workspace_id == workspace_id).first()
    subjects = await AIPersonalizer().suggest_subject_lines(data.body_html, lead, count=data.count)
    return {"subjects": subjects}


# ──────────────────────────────────────────────
# Campaign Duplication
# ──────────────────────────────────────────────

@app.post("/api/campaigns/{campaign_id}/duplicate", tags=["Campaigns"])
def duplicate_campaign(
    campaign_id: str, new_name: Optional[str] = None,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    clone = CampaignManager(db, workspace_id).duplicate_campaign(campaign_id, new_name)
    if not clone:
        raise HTTPException(404, "Campaign not found")
    return {"id": clone.id, "name": clone.name, "status": "duplicated"}


# ──────────────────────────────────────────────
# Bulk Lead Ops
# ──────────────────────────────────────────────

class BulkIds(BaseModel):
    lead_ids: list[str]

class BulkStatus(BaseModel):
    lead_ids: list[str]
    status: str

class BulkTags(BaseModel):
    lead_ids: list[str]
    tags: list[str]

class BulkMove(BaseModel):
    lead_ids: list[str]
    target_workspace_id: str


@app.post("/api/leads/bulk/delete", tags=["Leads"])
def bulk_delete_leads(
    data: BulkIds,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    return {"deleted": LeadManager(db, workspace_id).bulk_delete(data.lead_ids)}


@app.post("/api/leads/bulk/status", tags=["Leads"])
def bulk_set_status(
    data: BulkStatus,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    return {"updated": LeadManager(db, workspace_id).bulk_set_status(data.lead_ids, data.status)}


@app.post("/api/leads/bulk/tag", tags=["Leads"])
def bulk_add_tags(
    data: BulkTags,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    LeadManager(db, workspace_id).tag_leads(data.lead_ids, data.tags)
    return {"updated": len(data.lead_ids)}


@app.post("/api/leads/bulk/untag", tags=["Leads"])
def bulk_remove_tags(
    data: BulkTags,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    return {"updated": LeadManager(db, workspace_id).bulk_remove_tags(data.lead_ids, data.tags)}


@app.post("/api/leads/bulk/move", tags=["Leads"])
def bulk_move_leads(
    data: BulkMove,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    return {"moved": LeadManager(db, workspace_id).bulk_move_to_workspace(data.lead_ids, data.target_workspace_id)}


# ──────────────────────────────────────────────
# API Keys
# ──────────────────────────────────────────────

class APIKeyCreate(BaseModel):
    name: str


@app.post("/api/keys", tags=["API Keys"])
def create_api_key(
    data: APIKeyCreate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.integrations import generate_api_key
    from src.core.models import APIKey
    raw, h, preview = generate_api_key()
    key = APIKey(workspace_id=workspace_id, name=data.name, key_hash=h, key_preview=preview)
    db.add(key)
    db.commit()
    db.refresh(key)
    return {
        "id": key.id, "name": key.name, "key": raw,
        "preview": preview,
        "warning": "Save this key now — it will not be shown again.",
    }


@app.get("/api/keys", tags=["API Keys"])
def list_api_keys(
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import APIKey
    keys = db.query(APIKey).filter(APIKey.workspace_id == workspace_id).order_by(APIKey.created_at.desc()).all()
    return [
        {"id": k.id, "name": k.name, "preview": k.key_preview,
         "revoked": k.revoked,
         "last_used_at": str(k.last_used_at) if k.last_used_at else None,
         "created_at": str(k.created_at)}
        for k in keys
    ]


@app.delete("/api/keys/{key_id}", tags=["API Keys"])
def revoke_api_key(
    key_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import APIKey
    key = db.query(APIKey).filter(APIKey.id == key_id, APIKey.workspace_id == workspace_id).first()
    if not key:
        raise HTTPException(404, "Key not found")
    key.revoked = True
    db.commit()
    return {"id": key_id, "status": "revoked"}


# ──────────────────────────────────────────────
# Segments (dynamic lead filters)
# ──────────────────────────────────────────────

class SegmentCreate(BaseModel):
    name: str
    rules: list[dict]


@app.post("/api/segments", tags=["Segments"])
def create_segment(
    data: SegmentCreate,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Segment
    s = Segment(workspace_id=workspace_id, name=data.name, rules=data.rules)
    db.add(s); db.commit(); db.refresh(s)
    return {"id": s.id, "name": s.name}


@app.get("/api/segments", tags=["Segments"])
def list_segments(
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Segment
    return [
        {"id": s.id, "name": s.name, "rules": s.rules, "created_at": str(s.created_at)}
        for s in db.query(Segment).filter(Segment.workspace_id == workspace_id).all()
    ]


@app.get("/api/segments/{segment_id}/leads", tags=["Segments"])
def evaluate_segment_endpoint(
    segment_id: str, limit: int = 100,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.integrations import evaluate_segment
    leads = evaluate_segment(db, segment_id)[:limit]
    return [
        {"id": l.id, "email": l.email, "first_name": l.first_name,
         "company": l.company, "status": l.status}
        for l in leads
    ]


@app.delete("/api/segments/{segment_id}", tags=["Segments"])
def delete_segment(
    segment_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.models import Segment
    db.query(Segment).filter(
        Segment.id == segment_id, Segment.workspace_id == workspace_id,
    ).delete()
    db.commit()
    return {"id": segment_id, "status": "deleted"}


# ──────────────────────────────────────────────
# A/B Test Winner
# ──────────────────────────────────────────────

@app.get("/api/campaigns/{campaign_id}/steps/{step_id}/ab-winner", tags=["Campaigns"])
def ab_winner(
    campaign_id: str, step_id: str, min_sends: int = 50,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.integrations import pick_ab_winner
    return pick_ab_winner(db, step_id, min_sends)


# ──────────────────────────────────────────────
# Lead Enrichment (stub)
# ──────────────────────────────────────────────

@app.post("/api/leads/{lead_id}/enrich", tags=["Leads"])
def enrich_lead_endpoint(
    lead_id: str,
    db: Session = Depends(get_db), workspace_id: str = Depends(get_workspace_id),
):
    from src.core.integrations import enrich_lead
    return enrich_lead(db, lead_id)


# ──────────────────────────────────────────────
# GDPR Export / Delete
# ──────────────────────────────────────────────

@app.get("/api/gdpr/export", tags=["GDPR"])
def gdpr_export(email: str, db: Session = Depends(get_db)):
    """Export ALL data for a single email address."""
    from src.core.integrations import export_lead_data
    return export_lead_data(db, email)


@app.post("/api/gdpr/delete", tags=["GDPR"])
def gdpr_delete(email: str, db: Session = Depends(get_db)):
    """Delete ALL data for a single email and add to permanent suppression."""
    from src.core.integrations import delete_lead_data
    return delete_lead_data(db, email)


# ──────────────────────────────────────────────
# Frontend (serve dashboard)
# ──────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def serve_dashboard(request: Request):
    """Serve dashboard if logged in, else redirect to /login."""
    from src.core.auth import verify_session_token
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not verify_session_token(cookie):
        return RedirectResponse(url="/login", status_code=302)
    index_path = FRONTEND_DIR / "index.html"
    return HTMLResponse(content=index_path.read_text(encoding="utf-8"))


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
def serve_login():
    login_path = FRONTEND_DIR / "login.html"
    return HTMLResponse(content=login_path.read_text(encoding="utf-8"))
