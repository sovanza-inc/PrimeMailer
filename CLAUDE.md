# PrimeEmails - Sales Email Pipeline

## Overview
Cold email outreach system designed for 10K emails/day across 25 warmed-up accounts (400/account/day).

## Architecture
- **Backend**: Python + FastAPI + SQLAlchemy + SQLite
- **Sending**: aiosmtplib with async sending, smart account rotation, rate limiting
- **Tracking**: Open pixel, click redirect, reply detection via IMAP, bounce handling
- **Automation**: Claude routine scripts in `src/routines/`

## Project Structure
```
src/
  core/          - Business logic (models, sender, leads, campaigns, tracking)
  api/           - FastAPI REST endpoints
  routines/      - Claude routine automation scripts
  templates/     - Email templates (Jinja2)
data/            - SQLite database
logs/            - Application logs
```

## Key Commands
```bash
python cli.py init              # Initialize database
python cli.py add-account       # Add SMTP account
python cli.py import-leads X.csv # Import lead list
python cli.py create-campaign   # Create drip campaign
python cli.py stats             # Pipeline dashboard
python cli.py server            # Start API server
python cli.py run-routine <name> # Run a routine manually
```

## Claude Routines
| Routine | Schedule | Purpose |
|---------|----------|---------|
| daily-sender | 9 AM daily | Execute all active campaigns |
| reply-monitor | Every 2 hours | Check IMAP for replies, update leads |
| analytics | 6 PM daily | Generate performance report |
| bounce-cleanup | 7 AM daily | Suppress bounced emails |
| warmup-monitor | 8 AM daily | Monitor account health, adjust limits |

## API Endpoints
- `POST /api/accounts` - Add email account
- `GET /api/accounts/stats` - Sending capacity
- `POST /api/leads/import` - CSV upload
- `POST /api/campaigns` - Create campaign
- `POST /api/campaigns/{id}/run` - Execute campaign
- `GET /api/analytics/overview` - Full dashboard
- `GET /track/open/{id}` - Pixel tracking
- `GET /track/click/{id}` - Click tracking

## Template Variables
Use Jinja2 in email templates: `{{first_name}}`, `{{company}}`, `{{title}}`, `{{industry}}`, etc.
