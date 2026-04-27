# Setting Up Claude Routines for PrimeEmails

## Option 1: Via Claude Code CLI

Run these commands in Claude Code to set up your automated pipeline:

```
/schedule daily "Run PrimeEmails daily sender" at 9:00 AM
```

When Claude asks for details, tell it:
- Repository: your PrimeEmails repo
- Command: `python src/routines/daily_sender.py`
- Setup: `pip install -r requirements.txt && cp .env.example .env`

Repeat for each routine:

```
/schedule every 2 hours "Check for email replies" 
→ python src/routines/reply_monitor.py

/schedule daily at 6:00 PM "Generate analytics report"
→ python src/routines/analytics_report.py

/schedule daily at 7:00 AM "Clean up bounced emails"
→ python src/routines/bounce_cleanup.py

/schedule daily at 8:00 AM "Monitor account health"
→ python src/routines/warmup_monitor.py
```

## Option 2: Via Web UI (claude.ai/code/routines)

1. Go to Routines page
2. Click "New Routine"
3. Configure:
   - **Name**: PrimeEmails Daily Sender
   - **Trigger**: Schedule → Daily at 9:00 AM
   - **Repository**: Select your PrimeEmails repo
   - **Prompt**: "Run `python src/routines/daily_sender.py` and report the results"
   - **Setup script**: `pip install -r requirements.txt`
   - **Environment variables**: Copy from your .env file

## Option 3: API Trigger (for external integrations)

After creating a routine with API trigger, you get a webhook URL:

```bash
# Trigger campaign run from your CRM or monitoring system
curl -X POST https://api.claude.ai/routines/YOUR_ROUTINE_ID/trigger \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{"context": "Run daily sender for campaign XYZ"}'
```

## Recommended Schedule

| Time  | Routine          | Purpose                          |
|-------|------------------|----------------------------------|
| 7 AM  | bounce-cleanup   | Clean suppression list           |
| 8 AM  | warmup-monitor   | Check account health             |
| 9 AM  | daily-sender     | Send campaign emails             |
| 11 AM | reply-monitor    | Check for replies (1st)          |
| 1 PM  | reply-monitor    | Check for replies (2nd)          |
| 3 PM  | reply-monitor    | Check for replies (3rd)          |
| 5 PM  | reply-monitor    | Check for replies (4th)          |
| 6 PM  | analytics        | Daily performance report         |

## Connecting MCP Integrations

If you have Slack, Linear, or Notion connected as MCP connectors, your routines can:
- Post daily reports to a Slack channel
- Create Linear tickets for hot leads
- Update a Notion CRM database
- Alert you on Slack when someone replies

Just mention these actions in the routine prompt, and Claude will use your connected integrations.
