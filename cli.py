"""
PrimeEmails CLI - Quick commands for managing the pipeline.
Usage:
    python cli.py init                    - Initialize database
    python cli.py add-account             - Add an email account interactively
    python cli.py list-accounts           - List all accounts
    python cli.py import-leads <file.csv> - Import leads from CSV
    python cli.py count-leads             - Count leads by status
    python cli.py create-campaign         - Create a campaign interactively
    python cli.py run-campaign <id>       - Execute a campaign
    python cli.py stats                   - Show pipeline stats
    python cli.py run-routine <name>      - Run a routine manually
    python cli.py server                  - Start API server
"""
import asyncio
import json
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.core.database import SessionLocal, init_db
from src.core.models import EmailAccount, Lead, Campaign, Workspace
from src.core.sender import EmailSender
from src.core.leads import LeadManager
from src.core.campaigns import CampaignManager


def get_default_workspace_id(db) -> str:
    """Return the default workspace id, creating one if none exists."""
    ws = db.query(Workspace).filter(Workspace.is_default == True).first()
    if not ws:
        ws = db.query(Workspace).first()
    if not ws:
        ws = Workspace(name="Default", slug="default", is_default=True)
        db.add(ws)
        db.commit()
        db.refresh(ws)
    return ws.id


def cmd_init():
    init_db()
    print("Database initialized successfully.")


def cmd_add_account():
    init_db()
    db = SessionLocal()
    print("\n--- Add Email Account ---")
    email = input("Email address: ").strip()
    display_name = input("Display name: ").strip()
    provider = input("Provider (google/microsoft/other) [google]: ").strip() or "google"

    smtp_defaults = {
        "google": ("smtp.gmail.com", 587),
        "microsoft": ("smtp.office365.com", 587),
    }
    default_host, default_port = smtp_defaults.get(provider, ("", 587))

    smtp_host = input(f"SMTP host [{default_host}]: ").strip() or default_host
    smtp_port = int(input(f"SMTP port [{default_port}]: ").strip() or default_port)
    smtp_username = input(f"SMTP username [{email}]: ").strip() or email
    smtp_password = input("SMTP password/app password: ").strip()

    imap_defaults = {"google": "imap.gmail.com", "microsoft": "outlook.office365.com"}
    imap_host = input(f"IMAP host [{imap_defaults.get(provider, '')}]: ").strip() or imap_defaults.get(provider, "")

    daily_limit = int(input("Daily send limit [400]: ").strip() or 400)
    workspace_id = get_default_workspace_id(db)

    account = EmailAccount(
        workspace_id=workspace_id,
        email=email, display_name=display_name,
        smtp_host=smtp_host, smtp_port=smtp_port,
        smtp_username=smtp_username, smtp_password=smtp_password,
        imap_host=imap_host, provider=provider,
        daily_limit=daily_limit,
    )
    db.add(account)
    db.commit()
    print(f"\nAccount added: {email} (limit: {daily_limit}/day) to default workspace")
    db.close()


def cmd_list_accounts():
    init_db()
    db = SessionLocal()
    accounts = db.query(EmailAccount).all()
    if not accounts:
        print("No accounts configured.")
        return

    print(f"\n{'Email':<35} {'Provider':<12} {'Active':<8} {'Limit':<8} {'Sent Today':<12} {'Health':<8}")
    print("-" * 85)
    for a in accounts:
        print(f"{a.email:<35} {a.provider:<12} {'Yes' if a.is_active else 'No':<8} {a.daily_limit:<8} {a.emails_sent_today:<12} {a.warmup_score:.0f}%")

    total_capacity = sum(a.daily_limit for a in accounts if a.is_active)
    print(f"\nTotal daily capacity: {total_capacity} emails/day across {len(accounts)} accounts")
    db.close()


def cmd_import_leads(filepath: str):
    init_db()
    db = SessionLocal()
    tags_input = input("Tags (comma-separated, or press Enter): ").strip()
    tags = [t.strip() for t in tags_input.split(",") if t.strip()] if tags_input else []

    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()

    mgr = LeadManager(db, get_default_workspace_id(db))
    stats = mgr.import_from_csv(content, tags=tags)
    print(f"\nImport results:")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    db.close()


def cmd_count_leads():
    init_db()
    db = SessionLocal()
    from sqlalchemy import func
    counts = db.query(Lead.status, func.count(Lead.id)).group_by(Lead.status).all()
    total = sum(c for _, c in counts)
    print(f"\nLeads by status (total: {total}):")
    for status, count in sorted(counts, key=lambda x: -x[1]):
        print(f"  {status}: {count}")
    db.close()


def cmd_create_campaign():
    init_db()
    db = SessionLocal()
    mgr = CampaignManager(db, get_default_workspace_id(db))

    print("\n--- Create Campaign ---")
    name = input("Campaign name: ").strip()
    desc = input("Description: ").strip()
    tags_input = input("Target lead tags (comma-separated, or Enter for all): ").strip()
    target_tags = [t.strip() for t in tags_input.split(",") if t.strip()] if tags_input else []

    campaign = mgr.create_campaign(
        name=name, description=desc,
        target_tags=target_tags, target_statuses=["new"],
    )

    # Add steps
    step_num = 1
    while True:
        print(f"\n--- Step {step_num} ---")
        subject = input("Subject line (or 'done' to finish): ").strip()
        if subject.lower() == "done":
            break

        body = input("Body HTML (paste or type): ").strip()
        delay_days = int(input(f"Delay after previous step (days) [{'0' if step_num == 1 else '3'}]: ").strip() or (0 if step_num == 1 else 3))
        send_if = "always" if step_num == 1 else (input("Send if (always/no_reply/no_open/opened/clicked) [no_reply]: ").strip() or "no_reply")

        mgr.add_step(
            campaign.id,
            subject=subject, body_html=body,
            delay_days=delay_days, send_if=send_if,
        )
        print(f"Step {step_num} added.")
        step_num += 1

    print(f"\nCampaign '{name}' created with {step_num - 1} steps. ID: {campaign.id}")
    activate = input("Activate now? (y/n) [n]: ").strip().lower()
    if activate == "y":
        mgr.update_campaign_status(campaign.id, "active")
        print("Campaign activated!")
    db.close()


def cmd_run_campaign(campaign_id: str):
    init_db()
    db = SessionLocal()
    mgr = CampaignManager(db, get_default_workspace_id(db))
    results = asyncio.run(mgr.run_campaign(campaign_id))
    print(json.dumps(results, indent=2))
    db.close()


def cmd_stats():
    init_db()
    db = SessionLocal()
    sender = EmailSender(db, get_default_workspace_id(db))
    stats = sender.get_daily_stats()

    print(f"\n=== PrimeEmails Dashboard ===")
    print(f"Sent today:       {stats['total_sent_today']}")
    print(f"Remaining:        {stats['remaining']}")
    print(f"Total capacity:   {stats['total_capacity']}")
    print(f"Active accounts:  {stats['accounts_active']}")
    print(f"At limit:         {stats['accounts_at_limit']}")

    from src.core.tracking import TrackingManager
    tracker = TrackingManager(db, get_default_workspace_id(db))
    tracking = tracker.get_tracking_summary(24)
    print(f"\n--- Last 24h Events ---")
    for k, v in tracking.items():
        print(f"  {k}: {v}")
    db.close()


def cmd_run_routine(name: str):
    routines = {
        "daily-sender": "src.routines.daily_sender",
        "reply-monitor": "src.routines.reply_monitor",
        "analytics": "src.routines.analytics_report",
        "bounce-cleanup": "src.routines.bounce_cleanup",
        "warmup-monitor": "src.routines.warmup_monitor",
    }
    if name not in routines:
        print(f"Unknown routine: {name}")
        print(f"Available: {', '.join(routines.keys())}")
        return

    import importlib
    mod = importlib.import_module(routines[name])
    if asyncio.iscoroutinefunction(mod.run):
        asyncio.run(mod.run())
    else:
        mod.run()


def cmd_server():
    from main import main
    main()


if __name__ == "__main__":
    commands = {
        "init": lambda: cmd_init(),
        "add-account": lambda: cmd_add_account(),
        "list-accounts": lambda: cmd_list_accounts(),
        "import-leads": lambda: cmd_import_leads(sys.argv[2]),
        "count-leads": lambda: cmd_count_leads(),
        "create-campaign": lambda: cmd_create_campaign(),
        "run-campaign": lambda: cmd_run_campaign(sys.argv[2]),
        "stats": lambda: cmd_stats(),
        "run-routine": lambda: cmd_run_routine(sys.argv[2]),
        "server": lambda: cmd_server(),
    }

    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        print(__doc__)
        sys.exit(1)

    commands[sys.argv[1]]()
