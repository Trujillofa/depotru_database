"""Platform API v1 — tools, assistant, health.

Mounted alongside legacy ``/analyze`` routes in ``api.py``.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Dict, List, Optional, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from depotru_kernel.auth import Audience, ToolScope, audience_may_use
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


def require_bi_internal(
    audience: Audience = Depends(require_scoped_api_key),
) -> Audience:
    """BI report/NL routes require ``BI_INTERNAL`` (bi/admin/service/agent)."""
    if not audience_may_use(audience, ToolScope.BI_INTERNAL):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="BI endpoints require an audience with bi_internal scope",
        )
    return audience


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


# ---------------------------------------------------------------------------
# BI surface for DT Inbox (admin desk → sales BFF key)
# ---------------------------------------------------------------------------


class BiAskBody(BaseModel):
    question: str
    row_limit: int = Field(default=100, ge=1)

    @field_validator("row_limit")
    @classmethod
    def _validate_row_limit(cls, value: int) -> int:
        from business_analyzer.core.row_limits import (
            RowLimitConfigurationError,
            bff_max_row_limit,
        )

        try:
            maximum = bff_max_row_limit()
        except RowLimitConfigurationError as exc:
            raise ValueError(str(exc)) from exc
        if value > maximum:
            raise ValueError(f"row_limit no puede superar {maximum} filas.")
        return value


class BiManagerBody(BaseModel):
    year: Optional[int] = None
    month: Optional[int] = None
    format: str = "html"
    branch: Optional[str] = None
    question: Optional[str] = None
    background: bool = False


class BiKpiBody(BaseModel):
    iso_year: int
    iso_week: int
    background: bool = False


class BiRotacionBody(BaseModel):
    as_of_date: str
    top_n: int = 50
    demand_mode: str = "warehouse"
    format: str = "html"
    background: bool = False


class BiCarteraBody(BaseModel):
    as_of_date: str
    top_n: int = 25
    dso_days: int = 30
    format: str = "html"
    background: bool = False


class BiInvoiceBody(BaseModel):
    invoices: Any
    document_code: Optional[str] = None
    format: str = "html"
    background: bool = False


class BiBrandBody(BaseModel):
    brand: str
    year: Optional[int] = None
    as_of: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    format: str = "html"
    background: bool = False


def _verified_actor(request: Request) -> str:
    """Trust only a server-signed actor. Ignore unsigned identity headers."""
    from business_analyzer.ai.bi_actor import verify_actor

    secret = os.getenv("BI_ACTOR_SECRET", "")
    try:
        return cast(
            str,
            verify_actor(
                request.headers.get("x-bi-actor-id") or "",
                request.headers.get("x-bi-actor-exp") or "",
                request.headers.get("x-bi-actor-mac") or "",
                secret,
            ),
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Identidad de informe no verificada",
        )


def _optional_actor(request: Request) -> str | None:
    if not request.headers.get("x-bi-actor-mac"):
        return None
    return _verified_actor(request)


def _jobs_enabled() -> None:
    if os.getenv("BI_JOBS_ENABLED") != "1":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Los informes en segundo plano están desactivados.",
        )


def _remember_files(owner: str | None, result: dict) -> dict:
    from business_analyzer.ai.bi_jobs import filenames_in, get_job_runner

    names = filenames_in(result)
    if owner and names:
        from business_analyzer.ai.bi_artifacts import assign_owner

        artifact_id = result.get("artifact_id")
        if isinstance(artifact_id, str) and artifact_id.strip():
            if not assign_owner(artifact_id, owner):
                withheld = dict(result)
                withheld.pop("download_url", None)
                withheld.pop("artifact_id", None)
                withheld.pop("filename", None)
                return withheld
        for name in names:
            get_job_runner().store.grant_file(name, owner)
        return result
    result = dict(result)
    result.pop("download_url", None)
    result.pop("filename", None)
    return result


def _enqueue(request: Request, audience: Audience, kind: str, fn: Callable[..., Any]):
    from business_analyzer.ai.bi_jobs import get_job_runner

    _jobs_enabled()
    owner = _verified_actor(request)
    job = get_job_runner().submit(kind, owner, fn)
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={"audience": audience.value, "job": job.public()},
    )


@router.get("/bi/health")
def bi_health(audience: Audience = Depends(require_bi_internal)):
    """Process and optional SELECT 1. Does not call a model."""
    from business_analyzer.ai.bi_health import collect_health

    return {"audience": audience.value, **collect_health()}


@router.get("/bi/jobs/{job_id}")
def bi_job_status(
    job_id: str,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai.bi_jobs import get_job_runner

    job = get_job_runner().store.get(job_id, _verified_actor(request))
    if job is None:
        raise HTTPException(status_code=404, detail="Informe no encontrado")
    return {"audience": audience.value, "job": job.public()}


@router.delete("/bi/jobs/{job_id}")
def bi_job_cancel(
    job_id: str,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai.bi_jobs import get_job_runner

    cancelled = get_job_runner().store.cancel(job_id, _verified_actor(request))
    if not cancelled:
        raise HTTPException(status_code=404, detail="Informe no encontrado")
    return {"audience": audience.value, "status": "cancelled"}


class BiTransportBody(BaseModel):
    year: Optional[int] = None
    month: Optional[int] = None
    format: str = "html"


@router.get("/bi/reports/recommended")
def bi_recommended_reports(audience: Audience = Depends(require_bi_internal)):
    from business_analyzer.ai import bi_api

    return {"audience": audience.value, "reports": bi_api.list_recommended_reports()}


@router.post("/bi/reports/manager")
def bi_manager_report(
    body: BiManagerBody,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    def _run(progress):
        progress(25, "Generando informe")
        return bi_api.run_manager_report(
            year=body.year,
            month=body.month,
            fmt=body.format,
            branch=body.branch,
            question=body.question,
        )

    if body.background:
        return _enqueue(request, audience, "manager", _run)
    result = _remember_files(_optional_actor(request), _run(lambda *_args: None))
    return {"audience": audience.value, "result": result}


@router.post("/bi/reports/kpi")
def bi_kpi_board(
    body: BiKpiBody,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    def _run(progress):
        progress(25, "Generando KPI")
        return bi_api.run_kpi_board(iso_year=body.iso_year, iso_week=body.iso_week)

    if body.background:
        return _enqueue(request, audience, "kpi", _run)
    result = _remember_files(_optional_actor(request), _run(lambda *_args: None))
    return {"audience": audience.value, "result": result}


@router.post("/bi/reports/rotacion")
def bi_rotacion(
    body: BiRotacionBody,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    def _run(progress):
        progress(25, "Generando rotación")
        return bi_api.run_rotacion(
            as_of_date=body.as_of_date,
            top_n=body.top_n,
            demand_mode=body.demand_mode,
            fmt=body.format,
        )

    if body.background:
        return _enqueue(request, audience, "rotacion", _run)
    result = _remember_files(_optional_actor(request), _run(lambda *_args: None))
    return {"audience": audience.value, "result": result}


@router.post("/bi/reports/cartera")
def bi_cartera(
    body: BiCarteraBody,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    def _run(progress):
        progress(25, "Generando cartera")
        return bi_api.run_cartera(
            as_of_date=body.as_of_date,
            top_n=body.top_n,
            dso_days=body.dso_days,
            fmt=body.format,
        )

    if body.background:
        return _enqueue(request, audience, "cartera", _run)
    result = _remember_files(_optional_actor(request), _run(lambda *_args: None))
    return {"audience": audience.value, "result": result}


@router.post("/bi/reports/invoice")
def bi_invoice(
    body: BiInvoiceBody,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    def _run(progress):
        progress(25, "Generando facturas")
        return bi_api.run_invoice_summary(
            invoices=body.invoices,
            document_code=body.document_code,
            fmt=body.format,
        )

    if body.background:
        return _enqueue(request, audience, "invoice", _run)
    result = _remember_files(_optional_actor(request), _run(lambda *_args: None))
    return {"audience": audience.value, "result": result}


@router.post("/bi/reports/brand")
def bi_brand(
    body: BiBrandBody,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    def _run(progress):
        progress(25, "Generando marca")
        return bi_api.run_brand_report(
            brand=body.brand,
            year=body.year,
            as_of=body.as_of,
            start_date=body.start_date,
            end_date=body.end_date,
            fmt=body.format,
        )

    if body.background:
        return _enqueue(request, audience, "brand", _run)
    result = _remember_files(_optional_actor(request), _run(lambda *_args: None))
    return {"audience": audience.value, "result": result}


@router.post("/bi/reports/transport")
def bi_transport_cost(
    body: BiTransportBody,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    result = _remember_files(
        _optional_actor(request),
        bi_api.run_transport_cost_report(
            year=body.year,
            month=body.month,
            fmt=body.format,
        ),
    )
    return {"audience": audience.value, "result": result}


@router.post("/bi/ask")
def bi_ask(
    body: BiAskBody,
    audience: Audience = Depends(require_bi_internal),
):
    from business_analyzer.ai import bi_api

    return {
        "audience": audience.value,
        "result": bi_api.ask_nl(body.question, row_limit=body.row_limit),
    }


@router.get("/bi/reports/files/{filename}")
def bi_report_file(
    filename: str,
    request: Request,
    audience: Audience = Depends(require_bi_internal),
):
    """Serve a generated report only to the actor who created it."""
    from business_analyzer.ai.bi_jobs import get_job_runner

    del audience  # gated by require_bi_internal
    owner = _verified_actor(request)
    if not get_job_runner().store.file_allowed(filename, owner):
        raise HTTPException(status_code=404, detail="Informe no encontrado")
    try:
        from business_analyzer.ai.bi_artifacts import resolve_for_owner

        target = resolve_for_owner(filename, owner)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Informe no encontrado")
    except PermissionError:
        raise HTTPException(status_code=403, detail="Ruta de informe no permitida")

    media = "application/octet-stream"
    lower = target.name.lower()
    if lower.endswith(".html") or lower.endswith(".htm"):
        media = "text/html; charset=utf-8"
    elif lower.endswith(".pdf"):
        media = "application/pdf"
    elif lower.endswith(".md") or lower.endswith(".markdown"):
        media = "text/markdown; charset=utf-8"
    elif lower.endswith(".json"):
        media = "application/json"

    from business_analyzer.ai.bi_artifacts import friendly_name

    return FileResponse(
        path=str(target),
        media_type=media,
        filename=friendly_name(filename),
        content_disposition_type="inline",
    )
