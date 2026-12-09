"""Platform API v1 — tools, assistant, health.

Mounted alongside legacy ``/analyze`` routes in ``api.py``.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from depotru_kernel.auth import Audience
from depotru_tools.latency import get_latency_recorder, make_deadline, snapshot_latency
from depotru_tools.registry import (
    ToolContext,
    ToolNotFoundError,
    ToolPermissionError,
    get_default_registry,
)
from modules.assistant.chat import ChatRequest, run_assistant_turn

router = APIRouter(prefix="/v1", tags=["platform-v1"])

# Aggregate latency/counter snapshots expose internal timings only, so they
# never leave the service for storefront-facing audiences.
_METRICS_AUDIENCES = frozenset({Audience.SERVICE, Audience.ADMIN})


def _parse_audience(raw: Optional[str]) -> Audience:
    if not raw:
        return Audience.SERVICE
    try:
        return Audience(raw.strip().lower())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid audience: {raw}",
        )


def require_scoped_api_key(
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
    x_audience: Optional[str] = Header(None, alias="X-Audience"),
) -> Audience:
    """Auth: optional API_KEY; audience from header (default service).

    When API_KEY is set, header must match. When PLATFORM_API_KEYS is set as
    ``key:audience,key2:audience2``, map key → audience (overrides X-Audience).
    """
    multi = (os.getenv("PLATFORM_API_KEYS") or "").strip()
    if multi:
        mapping: Dict[str, str] = {}
        for part in multi.split(","):
            part = part.strip()
            if not part or ":" not in part:
                continue
            k, aud = part.split(":", 1)
            mapping[k.strip()] = aud.strip()
        if not x_api_key or x_api_key not in mapping:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing API key",
            )
        return _parse_audience(mapping[x_api_key])

    expected = (os.getenv("API_KEY") or "").strip()
    if expected:
        if not x_api_key or x_api_key != expected:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing API key",
            )
    return _parse_audience(x_audience)


class ToolCallBody(BaseModel):
    name: str
    params: Dict[str, Any] = Field(default_factory=dict)


class ToolCallResponse(BaseModel):
    name: str
    result: Any
    audience: str


class AssistantChatBody(BaseModel):
    message: str
    session_id: Optional[str] = None
    locale: str = "es_CO"


class AssistantChatResponse(BaseModel):
    reply: str
    session_id: str
    tools_used: List[str]
    grounded: bool
    mode: str
    guide_id: Optional[str] = None
    product_query: Optional[str] = None


def _request_started(request: Request) -> float:
    """Monotonic instant the ASGI middleware saw this request, else now."""
    started = getattr(request.state, "depotru_request_started", None)
    if isinstance(started, (int, float)):
        return float(started)
    return time.perf_counter()


def _call_tool(name: str, params: Dict[str, Any], ctx: ToolContext) -> Any:
    """Invoke a registry tool, mapping registry failures onto HTTP status codes.

    ``ToolPermissionError`` is not an ``HTTPException``, so an unwrapped call
    surfaces as an opaque 500. Every endpoint that reaches the registry goes
    through here so a scope miss answers 403 instead.
    """
    try:
        return get_default_registry().call(name, params, context=ctx)
    except ToolNotFoundError:
        raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
    except ToolPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.get("/health")
async def v1_health(audience: Audience = Depends(require_scoped_api_key)):
    result = _call_tool("platform.health", {}, ToolContext(audience=audience))
    return {"status": "ok", "audience": audience.value, "detail": result}


@router.get("/tools")
async def list_tools(audience: Audience = Depends(require_scoped_api_key)):
    reg = get_default_registry()
    return {
        "audience": audience.value,
        "tools": reg.list_tools(audience=audience),
    }


@router.get("/metrics/latency")
async def latency_metrics(audience: Audience = Depends(require_scoped_api_key)):
    """Aggregate stage timings/counters (no labels from request content).

    Attribution for BFF-LATENCIA: per-stage quote_search durations, J3
    connect vs query, admission delay, deadlines. Read-only, in-process.
    """
    if audience not in _METRICS_AUDIENCES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Latency metrics require a service or admin key",
        )
    return {"audience": audience.value, **snapshot_latency()}


@router.post("/tools/call", response_model=ToolCallResponse)
def call_tool(
    # Sync on purpose: reg.call runs blocking ERP/J3 queries, and an async
    # def endpoint would execute them on the event loop, serializing every
    # concurrent request behind the slowest tool call (t_ffbf9522).
    request: Request,
    body: ToolCallBody,
    audience: Audience = Depends(require_scoped_api_key),
):
    started = _request_started(request)
    recorder = get_latency_recorder()
    recorder.observe("tools.admission", (time.perf_counter() - started) * 1000.0)
    reg = get_default_registry()
    label = "tool.unknown"
    try:
        reg.get(body.name)
        label = f"tool.{body.name}"
    except ToolNotFoundError:
        pass
    # Per-call budget anchored at request receipt: the inbox client aborts at
    # 8 s, so a handler must stop before that wall clock, not after it.
    ctx = ToolContext(
        audience=audience, deadline=make_deadline(body.name, started_at=started)
    )
    recorder.gauge_inc("tools.active")
    handler_started = time.perf_counter()
    try:
        result = _call_tool(body.name, body.params, ctx)
    finally:
        recorder.gauge_dec("tools.active")
        recorder.observe(label, (time.perf_counter() - handler_started) * 1000.0)
    return ToolCallResponse(name=body.name, result=result, audience=audience.value)


@router.post("/assistant/chat", response_model=AssistantChatResponse)
def assistant_chat(
    # Sync on purpose: run_assistant_turn is blocking (deterministic routing,
    # optional synchronous LLM call, JSONL logging). As an ``async def`` it ran
    # that work on the single event loop, so a chat turn starved concurrent
    # /v1/tools/call requests and pushed them past the client's 8 s budget
    # (BFF-LATENCIA; diagnosis in docs/reference/bff-concurrency-diagnosis.md).
    # A plain ``def`` endpoint is executed by FastAPI in the worker threadpool.
    body: AssistantChatBody,
    audience: Audience = Depends(require_scoped_api_key),
) -> AssistantChatResponse:
    # Clamp elevated keys: if service/admin call chat, allow; public via key map.
    chat_audience = audience
    if audience in (Audience.SERVICE, Audience.ADMIN, Audience.AGENT):
        # Service accounts may simulate public for storefront proxy testing
        chat_audience = Audience.PUBLIC

    resp = run_assistant_turn(
        ChatRequest(
            message=body.message,
            audience=chat_audience,
            session_id=body.session_id,
            locale=body.locale,
        )
    )
    try:
        from modules.assistant.logging import log_assistant_turn

        log_assistant_turn(
            session_id=resp.session_id,
            audience=chat_audience.value,
            locale=body.locale,
            message=body.message,
            reply=resp.reply,
            tools_used=resp.tools_used,
            mode=resp.mode,
            guide_id=resp.guide_id,
            product_query=resp.product_query,
            grounded=resp.grounded,
        )
    except Exception:  # noqa: BLE001 — logging never breaks chat
        pass
    return AssistantChatResponse(
        reply=resp.reply,
        session_id=resp.session_id,
        tools_used=resp.tools_used,
        grounded=resp.grounded,
        mode=resp.mode,
        guide_id=resp.guide_id,
        product_query=resp.product_query,
    )


@router.get("/affinity/contract")
async def affinity_contract(audience: Audience = Depends(require_scoped_api_key)):
    from depotru_integrations.affinity.contract import (
        AFFINITY_CONTRACT_VERSION,
        CROSSSELL_CSV_COLUMNS,
        CROSSSELL_POLICY,
        MANIFEST_SCHEMA,
        RELATED_POLICY,
        related_csv_columns,
    )

    return {
        "contract_version": AFFINITY_CONTRACT_VERSION,
        "related_policy": RELATED_POLICY,
        "crosssell_policy": CROSSSELL_POLICY,
        "related_columns": related_csv_columns(),
        "crosssell_columns": list(CROSSSELL_CSV_COLUMNS),
        "manifest": MANIFEST_SCHEMA,
        "audience": audience.value,
    }
