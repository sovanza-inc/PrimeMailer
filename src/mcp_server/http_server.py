"""
PrimeMailer MCP Server - HTTP Transport
─────────────────────────────────────────────────────────────
Exposes the same tools as server.py but over Streamable HTTP,
so Claude (claude.ai connectors / claude code mcp) can connect
remotely without needing local installation.

Mount this on the same FastAPI app or run standalone:
    uvicorn src.mcp_server.http_server:app --port 8004

Auth via header: X-MCP-Token: <PRIMEMAILER_MCP_TOKEN env var>
"""
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
from mcp.server import Server, NotificationOptions
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.models import InitializationOptions

from src.mcp_server.server import server, TOOLS  # reuse the same Server + tools


MCP_TOKEN = os.getenv("PRIMEMAILER_MCP_TOKEN", "")


session_manager = StreamableHTTPSessionManager(
    app=server,
    event_store=None,
    json_response=True,
    stateless=True,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with session_manager.run():
        yield


app = FastAPI(title="PrimeMailer MCP", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok", "service": "primemailer-mcp"}


@app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
async def mcp_endpoint(request: Request):
    if MCP_TOKEN:
        token = request.headers.get("x-mcp-token") or request.headers.get("authorization", "").replace("Bearer ", "")
        if token != MCP_TOKEN:
            raise HTTPException(401, "Invalid MCP token")
    return await session_manager.handle_request(request.scope, request.receive, request._send)
