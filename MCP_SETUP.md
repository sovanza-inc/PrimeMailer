# PrimeMailer MCP Server - Setup

PrimeMailer ships with an MCP (Model Context Protocol) server so Claude can directly manage your email pipeline through tool calls. You can ask Claude things like:

- *"Create a workspace called 'Acme Marketing' for B2B outreach"*
- *"Import these leads into the Acme workspace"*
- *"Build a 3-step drip campaign for SaaS CTOs"*
- *"Run all active campaigns now and report stats"*
- *"How many people opened the Q1 outreach in the Acme workspace?"*

## Available Tools (22 total)

**Workspaces**: `list_workspaces`, `create_workspace`, `delete_workspace`
**Accounts**: `list_accounts`, `add_account`, `get_account_stats`
**Leads**: `list_leads`, `count_leads`, `import_leads_csv`, `score_all_leads`
**Suppressions**: `add_suppression`, `list_suppressions`
**Campaigns**: `list_campaigns`, `get_campaign_stats`, `create_campaign`, `add_campaign_step`, `activate_campaign`, `pause_campaign`, `run_campaign_now`
**Send**: `send_email`
**Analytics**: `get_analytics`, `get_email_logs`

## Two Connection Methods

### Method 1: Local stdio (Claude Code on your machine)

```bash
claude mcp add primemailer --transport stdio \
  -- /www/wwwroot/primemailer/venv/bin/python -m src.mcp_server.server
```

This is best when running Claude Code on the same machine as PrimeMailer.

### Method 2: Remote HTTP (Claude Desktop, claude.ai, or another machine)

The HTTP MCP endpoint is exposed at `https://primemailer.sovanza.net/mcp` (or `http://92.113.26.68:8088/mcp`).

In Claude Code:

```bash
claude mcp add primemailer --transport http \
  --url http://92.113.26.68:8088/mcp \
  --header "X-MCP-Token: YOUR_MCP_TOKEN"
```

Or in Claude Desktop / claude.ai → Settings → Connectors → Add Custom Connector.

The token is set on the server in `/www/wwwroot/primemailer/.env` as `PRIMEMAILER_MCP_TOKEN`.

## After Connecting

In Claude Code, run `/mcp` to confirm `primemailer` is connected and see available tools. Then just ask Claude what you want to do — it'll use the tools automatically.

## Example Workflow

```
You: "Create a workspace called 'Sariea Demo' with green color, then add my Gmail account
      youremail@gmail.com to it (host smtp.gmail.com, app password 'xxxx-yyyy-zzzz')."

Claude: [calls create_workspace, then add_account]

You:    "Now import these 50 leads from this CSV..."

Claude: [calls import_leads_csv]

You:    "Build a 3-step drip targeting them with the subject pattern 'Hi {{first_name}},
         quick question about {{company}}'. Activate it and run now."

Claude: [calls create_campaign, add_campaign_step x3, activate_campaign, run_campaign_now]
```
