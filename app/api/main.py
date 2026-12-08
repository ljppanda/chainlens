"""FastAPI 服务层：认证 / 权限、SSE 流式问答、知识入库与图谱查询。

企业级约定：
- 所有请求生成 / 透传 X-Request-ID，日志与审计可串联；
- 统一结构化日志 + Prometheus 指标 + 安全响应头；
- 关键接口按用户 / IP 限流；
- 图库或向量库故障时降级，不阻断整体问答；
- /healthz 存活探针、/readyz 就绪探针、/metrics 指标端点。
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from ..agents.contextualize import contextualize_question
from ..agents.graph import build_citations, get_agent
from ..agents.memory import build_conversation_context
from ..auth.deps import get_current_user, require_permissions
from ..auth.models import User
from ..auth.router import admin_router
from ..auth.router import router as auth_router
from ..auth.service import bootstrap_rbac, log_audit, user_to_dict
from ..config import get_settings
from ..industry import (
    current_industry,
    get_industry_pack,
    industry_catalog,
    industry_exists,
    reset_current_industry,
    set_current_industry,
)
from ..ingest.pipeline import bootstrap, ingest_text
from ..llm import get_llm, usage_scope
from ..metrics import METRICS
from ..observability import (
    configure_logging,
    current_request_id,
    get_logger,
    request_id_var,
)
from ..ratelimit import user_rate_limit
from ..retrieval.hybrid import link_entities
from ..store.cache import get_cache
from ..store.conversations import append_message, ensure_conversation
from ..store.graph import get_graph_store
from ..store.mysql import engine
from ..store.runs import save_run
from ..store.vector import get_vector_store
from .conversations import router as conversations_router
from .evals import router as evals_router
from .industries import router as industries_router
from .knowledge import router as knowledge_router
from .runs import router as runs_router

settings = get_settings()
logger = get_logger("chainlens.api")


def validate_settings() -> None:
    """生产环境启动前的安全校验：不安全配置直接拒绝启动。"""
    if settings.environment != "prod":
        if settings.jwt_secret.startswith("dev-only") or len(settings.jwt_secret) < 32:
            logger.warning("当前使用的是开发用 JWT_SECRET，生产部署前必须替换")
        return

    problems: list[str] = []
    if settings.jwt_secret.startswith("dev-only") or len(settings.jwt_secret) < 32:
        problems.append("JWT_SECRET 仍为开发值或长度不足 32")
    if settings.admin_password == "admin12345":
        problems.append("ADMIN_PASSWORD 仍为默认值")
    if settings.allow_registration:
        problems.append("生产环境应关闭 ALLOW_REGISTRATION 或改为邀请制")
    if problems:
        raise RuntimeError("不安全的配置，拒绝启动：" + "；".join(problems))
    if settings.cors_origins.strip() == "*":
        logger.warning("生产环境 CORS 仍为 *，建议显式配置允许的来源")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(settings.log_level)
    validate_settings()
    try:
        result = bootstrap()
        rbac = bootstrap_rbac()
        app.state.bootstrap = {**result, "rbac": rbac}
    except Exception as exc:  # pragma: no cover - 外部依赖不可用时不阻塞启动
        app.state.bootstrap = {"error": str(exc)}
        logger.error("启动初始化失败，服务以降级模式运行", extra={"extra_fields": {"error": str(exc)}})
    logger.info(
        "service started",
        extra={
            "extra_fields": {
                "version": app.version,
                "environment": settings.environment,
                "graph_backend": settings.graph_backend,
                "vector_backend": settings.vector_backend,
            }
        },
    )
    yield
    logger.info("service stopped")


app = FastAPI(
    title="ChainLens API",
    description="Ontology 驱动的产业链多 Agent 情报分析平台（RBAC + 可观测性 + 限流）",
    version="0.12.0",
    lifespan=lifespan,
)


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """请求 ID、访问日志、指标与安全响应头。"""

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        except Exception:
            duration = time.perf_counter() - started
            route = request.scope.get("route")
            path = getattr(route, "path", request.url.path)
            METRICS.inc(
                "chainlens_http_requests_total",
                {"method": request.method, "route": path, "status": "500"},
            )
            METRICS.observe(
                "chainlens_http_request_duration_seconds",
                duration,
                {"method": request.method, "route": path},
            )
            logger.exception(
                "unhandled error",
                extra={"extra_fields": {"method": request.method, "path": request.url.path}},
            )
            request_id_var.reset(token)
            raise

        duration = time.perf_counter() - started
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        METRICS.inc(
            "chainlens_http_requests_total",
            {"method": request.method, "route": path, "status": str(status_code)},
        )
        METRICS.observe(
            "chainlens_http_request_duration_seconds",
            duration,
            {"method": request.method, "route": path},
        )
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if settings.environment == "prod":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        logger.info(
            "http_request",
            extra={
                "extra_fields": {
                    "method": request.method,
                    "path": request.url.path,
                    "status": status_code,
                    "duration_ms": round(duration * 1000, 2),
                }
            },
        )
        request_id_var.reset(token)
        return response


class IndustryMiddleware(BaseHTTPMiddleware):
    """把请求头 `X-Industry` 解析为运行时上下文，切换行业无需重启。

    只对 `/api/*` 生效；行业不存在时直接返回 400，避免落到默认行业造成串读。
    """

    async def dispatch(self, request: Request, call_next):
        raw = request.headers.get("X-Industry", "").strip()
        token = None
        if raw and request.url.path.startswith("/api/"):
            if not industry_exists(raw):
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={"detail": f"未知行业：{raw}"},
                )
            token = set_current_industry(raw)
        try:
            return await call_next(request)
        finally:
            if token is not None:
                reset_current_industry(token)


app.add_middleware(IndustryMiddleware)
app.add_middleware(ObservabilityMiddleware)
_cors_origins = [item.strip() for item in settings.cors_origins.split(",") if item.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    # 通配符来源与 credentials 不能同时开启，浏览器会拒绝
    allow_credentials=_cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(runs_router)
app.include_router(conversations_router)
app.include_router(evals_router)
app.include_router(industries_router)
app.include_router(knowledge_router)

# 内置 Web 控制台：静态资源与单页入口，无需额外前端构建
WEB_DIR = Path(__file__).resolve().parents[2] / "web"


class RevalidatingStaticFiles(StaticFiles):
    """静态资源始终走协商缓存，避免发布后浏览器长期沿用旧控制台。

    只设置 no-cache（允许缓存但每次带 ETag 校验），命中时返回 304，
    既保证更新即时生效，又避免重复传输。
    """

    async def get_response(self, path: str, scope: Any):  # type: ignore[override]
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


if WEB_DIR.is_dir():
    app.mount("/assets", RevalidatingStaticFiles(directory=WEB_DIR), name="assets")

    @app.get("/", include_in_schema=False)
    def console() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


def _persist_run(**fields: Any) -> int | None:
    """运行记录写入失败不应影响问答主流程。"""
    try:
        return save_run(**fields)
    except Exception:  # noqa: BLE001
        logger.exception("运行记录写入失败")
        return None


class AskRequest(BaseModel):
    question: str = Field(min_length=2)
    thread_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    conversation_id: int | None = None
    retrieval_mode: Literal["hybrid", "vector_only", "graph_only"] = "hybrid"
    use_critic: bool = True


class IngestRequest(BaseModel):
    text: str = Field(min_length=20)
    source: str = "manual"
    title: str = ""
    uri: str = ""


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "request_id": current_request_id()},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": exc.errors(), "request_id": current_request_id()},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled exception", extra={"extra_fields": {"path": request.url.path}})
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "服务器内部错误", "request_id": current_request_id()},
    )


@app.get("/healthz", tags=["ops"])
def healthz() -> dict[str, Any]:
    """存活探针：只反映进程是否可用。"""
    return {"status": "ok", "version": app.version, "request_id": current_request_id()}


@app.get("/readyz", tags=["ops"])
def readyz() -> JSONResponse:
    """就绪探针：检查关键依赖，数据库不可用则返回 503。"""
    checks: dict[str, Any] = {}

    def run(name: str, func, critical: bool) -> None:
        started = time.perf_counter()
        try:
            detail = func()
            checks[name] = {
                "ok": True,
                "critical": critical,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "detail": detail,
            }
        except Exception as exc:  # noqa: BLE001
            checks[name] = {
                "ok": False,
                "critical": critical,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": str(exc),
            }

    from sqlalchemy import text

    def ping_database() -> str:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return "ok"

    run("database", ping_database, critical=True)
    run("graph", lambda: get_graph_store().stats()["nodes"], critical=False)
    run("vector", lambda: get_vector_store().count(), critical=False)
    run("cache", lambda: get_cache().backend, critical=False)

    ready = all(item["ok"] for item in checks.values() if item["critical"])
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "degraded",
            "industry": current_industry(),
            "checks": checks,
        },
    )


@app.get("/health", tags=["ops"])
def health() -> dict[str, Any]:
    def safe(func, fallback):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001
            return {**fallback, "error": str(exc)}

    pack = get_industry_pack()
    return {
        "status": "ok",
        "version": app.version,
        "environment": settings.environment,
        "auth": "enabled",
        "industry": {
            "name": pack.name,
            "label": pack.label,
            "legacy_layout": pack.legacy,
            "ontology": pack.ontology_path.name,
        },
        "bootstrap": getattr(app.state, "bootstrap", None),
        "graph": safe(lambda: get_graph_store().stats(), {"backend": settings.graph_backend}),
        "vector": safe(
            lambda: {
                "backend": get_vector_store().backend,
                "count": get_vector_store().count(),
            },
            {"backend": settings.vector_backend},
        ),
        "cache": safe(lambda: get_cache().backend, "unknown"),
    }


@app.get("/metrics", tags=["ops"], response_class=PlainTextResponse)
def metrics() -> PlainTextResponse:
    if not settings.metrics_enabled:
        return PlainTextResponse("metrics disabled\n", status_code=404)
    return PlainTextResponse(METRICS.render(), media_type="text/plain; version=0.0.4")


@app.get("/api/meta")
def meta(user: User = Depends(get_current_user)) -> dict:
    """控制台启动信息：当前行业、可选行业、模型与后端，避免前端硬编码。"""
    pack = get_industry_pack()
    user_data = user_to_dict(user)
    return {
        "version": app.version,
        "industry": {"name": pack.name, "label": pack.label},
        "industries": industry_catalog(),
        "can_manage_industry": "industry:manage" in user_data["permissions"],
        "model": settings.llm_model,
        "embedding_model": settings.embedding_model,
        "backends": {"graph": settings.graph_backend, "vector": settings.vector_backend},
        "allow_registration": settings.allow_registration,
        "user": user_to_dict(user),
    }


@app.get("/api/entities")
def entities(
    q: str,
    _: User = Depends(require_permissions("graph:read")),
) -> dict:
    return {"question": q, "entities": link_entities(q)}


@app.get("/api/graph")
def graph(
    names: str = "",
    hops: int = 2,
    _: User = Depends(require_permissions("graph:read")),
) -> dict:
    name_list = [name.strip() for name in names.split(",") if name.strip()]
    return get_graph_store().search(name_list, hops=max(1, min(hops, 3)))


@app.post("/api/ingest")
def ingest(
    payload: IngestRequest,
    request: Request,
    user: User = Depends(require_permissions("ingest:write")),
    _: None = Depends(user_rate_limit("ingest", 10, 60)),
) -> dict:
    result = ingest_text(
        payload.text,
        source=payload.source,
        title=payload.title,
        uri=payload.uri,
    )
    log_audit(
        user.id,
        user.username,
        "knowledge.ingest",
        "document",
        f"{payload.title or payload.source} chunks={result.get('chunks')}",
        _client_ip(request),
    )
    return result


@app.post("/api/ask/sync")
def ask_sync(
    payload: AskRequest,
    request: Request,
    user: User = Depends(require_permissions("chat:ask")),
    _: None = Depends(user_rate_limit("ask", settings.rate_limit_ask_per_minute, 60)),
) -> dict:
    started = time.perf_counter()
    cache = get_cache()
    llm = get_llm()
    thread_id = payload.thread_id
    industry = get_industry_pack().name
    conversation = ensure_conversation(
        payload.conversation_id,
        user_id=user.id,
        username=user.username,
        industry=industry,
        question=payload.question,
    )
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    conversation_id = conversation["id"]
    common = {
        "thread_id": thread_id,
        "conversation_id": conversation_id,
        "request_id": current_request_id(),
        "user_id": user.id,
        "username": user.username,
        "industry": industry,
        "question": payload.question,
    }

    with usage_scope() as usage:
        context = build_conversation_context(conversation_id, llm)
        rewritten = contextualize_question(
            payload.question,
            context["history"],
            llm,
            summary=context["summary"],
        )
        append_message(conversation_id, "user", payload.question)

        query_vector: list[float] | None = None
        try:
            query_vector = llm.embed_one(rewritten)
        except Exception:
            query_vector = None

        if query_vector is not None:
            cached = cache.get(query_vector, namespace=industry)
            if cached:
                elapsed = int((time.perf_counter() - started) * 1000)
                run_id = _persist_run(
                    **common,
                    answer=cached,
                    retrieval_mode=payload.retrieval_mode,
                    status="ok",
                    latency_ms=elapsed,
                    tokens=usage.total_tokens,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    cost=usage.cost,
                    cached=True,
                )
                append_message(conversation_id, "assistant", cached, run_id=run_id)
                log_audit(
                    user.id,
                    user.username,
                    "chat.ask",
                    "question",
                    f"cache_hit:{payload.question[:120]}",
                    _client_ip(request),
                )
                return {
                    "thread_id": thread_id,
                    "conversation_id": conversation_id,
                    "run_id": run_id,
                    "answer": cached,
                    "rewritten_question": rewritten,
                    "cached": True,
                    "latency_ms": elapsed,
                    "tokens": usage.total_tokens,
                    "cost": round(usage.cost, 6),
                }

        try:
            result = get_agent().invoke(
                {
                    "question": rewritten,
                    "retrieval_mode": payload.retrieval_mode,
                    "use_critic": payload.use_critic,
                },
                config={"configurable": {"thread_id": thread_id}},
            )
        except Exception as exc:
            error_run_id = _persist_run(
                **common,
                answer="",
                status="error",
                latency_ms=int((time.perf_counter() - started) * 1000),
                tokens=usage.total_tokens,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cost=usage.cost,
                error=str(exc)[:1000],
            )
            append_message(
                conversation_id,
                "assistant",
                f"本次运行失败：{str(exc)[:300]}",
                run_id=error_run_id,
            )
            raise

        answer = result.get("final_report", "")
        sources = build_citations(answer, result.get("doc_evidence", []))
        if query_vector is not None and answer:
            cache.set(query_vector, answer, namespace=industry)

        elapsed = int((time.perf_counter() - started) * 1000)
        run_id = _persist_run(
            **common,
            answer=answer,
            retrieval_mode=payload.retrieval_mode,
            status="ok",
            latency_ms=elapsed,
            rounds=result.get("rounds", 0),
            citations=len(sources),
            sources=json.dumps(sources, ensure_ascii=False),
            tokens=usage.total_tokens,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cost=usage.cost,
            cached=False,
        )
        append_message(conversation_id, "assistant", answer, run_id=run_id)

        log_audit(user.id, user.username, "chat.ask", "question", payload.question[:120], _client_ip(request))
        return {
            "thread_id": thread_id,
            "conversation_id": conversation_id,
            "run_id": run_id,
            "industry": get_industry_pack().name,
            "answer": answer,
            "rewritten_question": rewritten,
            "cached": False,
            "rounds": result.get("rounds", 0),
            "citations": len(sources),
            "sources": sources,
            "seed_entities": result.get("seed_entities", []),
            "plan": result.get("plan", []),
            "critique": result.get("critique", ""),
            "degraded": result.get("degraded", []),
            "latency_ms": elapsed,
            "tokens": usage.total_tokens,
            "cost": round(usage.cost, 6),
        }


@app.post("/api/ask")
async def ask(
    payload: AskRequest,
    request: Request,
    user: User = Depends(require_permissions("chat:ask")),
    _: None = Depends(user_rate_limit("ask", settings.rate_limit_ask_per_minute, 60)),
) -> StreamingResponse:
    agent = get_agent()
    llm = get_llm()
    industry = get_industry_pack().name
    config = {"configurable": {"thread_id": payload.thread_id}}
    user_id, username, ip = user.id, user.username, _client_ip(request)
    request_id = current_request_id()
    conversation = ensure_conversation(
        payload.conversation_id,
        user_id=user_id,
        username=username,
        industry=industry,
        question=payload.question,
    )
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    conversation_id = conversation["id"]
    common = {
        "thread_id": payload.thread_id,
        "conversation_id": conversation_id,
        "request_id": request_id,
        "user_id": user_id,
        "username": username,
        "industry": industry,
        "question": payload.question,
    }

    async def event_stream():
        started = time.perf_counter()
        first_token_ms: int | None = None
        start_payload = {
            "thread_id": payload.thread_id,
            "conversation_id": conversation_id,
            "request_id": request_id,
        }
        yield f"event: start\ndata: {json.dumps(start_payload, ensure_ascii=False)}\n\n"
        with usage_scope() as usage:
            try:
                context = build_conversation_context(conversation_id, llm)
                rewritten = contextualize_question(
                    payload.question,
                    context["history"],
                    llm,
                    summary=context["summary"],
                )
                append_message(conversation_id, "user", payload.question)
                async for mode, chunk in agent.astream(
                    {
                        "question": rewritten,
                        "retrieval_mode": payload.retrieval_mode,
                        "use_critic": payload.use_critic,
                    },
                    config=config,
                    stream_mode=["updates", "custom"],
                ):
                    if mode == "custom":
                        # Writer 节点的 token 增量，前端据此渐进式渲染报告
                        if isinstance(chunk, dict) and chunk.get("type") == "token":
                            if first_token_ms is None:
                                first_token_ms = int((time.perf_counter() - started) * 1000)
                            yield f"event: token\ndata: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                        continue
                    for node, update in chunk.items():
                        body = {"node": node, "update": update}
                        yield f"event: {node}\ndata: {json.dumps(body, ensure_ascii=False, default=str)}\n\n"
                elapsed = int((time.perf_counter() - started) * 1000)
                state = agent.get_state(config)
                values = state.values if state else {}
                answer = values.get("final_report", "")
                sources = build_citations(answer, values.get("doc_evidence", []))
                report_tokens = int(values.get("report_tokens", 0) or 0)
                tokens_per_second = None
                if first_token_ms is not None and report_tokens > 0:
                    generation_seconds = max((elapsed - first_token_ms) / 1000, 0.001)
                    tokens_per_second = round(report_tokens / generation_seconds, 1)
                run_id = _persist_run(
                    **common,
                    answer=answer,
                    retrieval_mode=values.get("retrieval_mode", "hybrid"),
                    status="ok",
                    latency_ms=elapsed,
                    first_token_ms=first_token_ms,
                    tokens_per_second=tokens_per_second,
                    rounds=values.get("rounds", 0),
                    citations=len(sources),
                    sources=json.dumps(sources, ensure_ascii=False),
                    tokens=usage.total_tokens,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    cost=usage.cost,
                )
                append_message(conversation_id, "assistant", answer, run_id=run_id)
                log_audit(user_id, username, "chat.ask_stream", "question", payload.question[:120], ip)
                done_payload = {
                    "latency_ms": elapsed,
                    "run_id": run_id,
                    "conversation_id": conversation_id,
                    "rewritten_question": rewritten,
                    "first_token_ms": first_token_ms,
                    "tokens_per_second": tokens_per_second,
                    "rounds": values.get("rounds", 0),
                    "citations": len(sources),
                    "sources": sources,
                    "tokens": usage.total_tokens,
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "cost": round(usage.cost, 6),
                    "cached": False,
                }
                yield f"event: done\ndata: {json.dumps(done_payload, ensure_ascii=False)}\n\n"
            except Exception as exc:  # pragma: no cover - 运行时保护
                elapsed = int((time.perf_counter() - started) * 1000)
                error_run_id = _persist_run(
                    **common,
                    answer="",
                    status="error",
                    latency_ms=elapsed,
                    tokens=usage.total_tokens,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    cost=usage.cost,
                    error=str(exc)[:1000],
                )
                append_message(
                    conversation_id,
                    "assistant",
                    f"本次运行失败：{str(exc)[:300]}",
                    run_id=error_run_id,
                )
                logger.exception("SSE 问答失败", extra={"extra_fields": {"thread_id": payload.thread_id}})
                yield f"event: error\ndata: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"

    async def industry_event_stream():
        # SSE 在中间件退出后才迭代，必须在生成器内部重新绑定行业上下文
        token = set_current_industry(industry)
        try:
            async for item in event_stream():
                yield item
        finally:
            reset_current_industry(token)

    return StreamingResponse(
        industry_event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
