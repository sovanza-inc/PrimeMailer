# PrimeMailer

Multi-tenant cold email pipeline. Runs your own warmed-up SMTP accounts at scale with deliverability built in.

## Features

- **Multi-workspace** — separate businesses/brands with isolated accounts, leads, campaigns, suppressions
- **Smart account rotation** — automatic per-account daily/hourly limits, even distribution, warmup-aware
- **Multi-step campaigns** — drip sequences, conditional sends (no_reply / opened / clicked), A/B variants
- **Deliverability**
  - List-Unsubscribe (RFC 8058) headers for Gmail/Yahoo bulk-sender compliance
  - Auto-injected unsubscribe footer with CAN-SPAM company name + address
  - Spintax `{a|b|c}` for varying every send
  - Per-recipient-domain rate limiting (e.g., max N/hour to gmail.com)
  - Custom tracking domains per workspace
  - Pre-send email validation (syntax + MX + role/disposable filtering)
- **Tracking** — open pixel, click redirect, reply detection via Message-ID threading, RFC 3464 bounce DSN parsing
- **Unified inbox** — all replies across all accounts in one Gmail-style 3-pane view, with quick reply
- **AI personalization** — Claude-generated openers, body rewrites, subject line variants
- **Inbox warmup** — auto-sends test emails between workspace accounts, recovers from spam folder
- **Routines** — cron-scheduled daily sender, reply monitor, bounce cleanup, warmup, analytics, DB backup
- **MCP server** — 40+ tools for Claude to manage everything via natural language
- **Slack alerts + webhooks** — system alerts and per-workspace event webhooks (open/reply/bounce)
- **API keys** — `pmk_*` keys for external integrations
- **GDPR** — export and right-to-erasure endpoints

## Stack

Python 3.12 · FastAPI · SQLAlchemy · SQLite · aiosmtplib · MCP Python SDK · vanilla JS frontend (no build step)

## Project Structure

```
src/
  core/           — models, sender, leads, campaigns, tracking, deliverability, auth
  api/            — FastAPI routes
  routines/       — cron-scheduled scripts (daily_sender, reply_monitor, etc.)
  mcp_server/    — MCP tool server (stdio + HTTP)
  templates/      — email templates (Jinja2)
frontend/         — index.html, login.html, static/css, static/js
data/             — SQLite database
scripts/          — backup_db.sh
```

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env       # fill in API_SECRET_KEY etc.
python cli.py init         # initialize database (creates default workspace + admin user)
python cli.py server       # http://localhost:8000
```

Default login: `admin` / `change-me` (override via `ADMIN_DEFAULT_PASSWORD` env var).

## Routines

| Routine | Default schedule | Purpose |
|---------|-----------------|---------|
| `daily_sender`  | 9 AM       | Run all active campaigns across all workspaces |
| `reply_monitor` | every 2h   | IMAP scan for replies + bounces, populate inbox |
| `bounce_cleanup`| 7 AM       | Suppress hard bounces from email logs |
| `warmup_monitor`| 8 AM       | Adjust account daily limits based on health score |
| `warmup_sender` | every 30m  | Send warmup mail between workspace accounts |
| `analytics_report`| 6 PM     | Generate per-workspace performance report |
| `backup_db.sh`  | 4 AM       | Gzip SQLite backup, 14-day retention |

See `setup_routines.md` for cron scheduling on the server.

## MCP

PrimeMailer exposes 40+ tools via MCP. See `MCP_SETUP.md` for connecting from Claude Code or claude.ai.

## License

Proprietary.
