"""FastAPI 服务层：SSE 流式输出、同步问答、知识入库与图谱查询。"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..agents.graph import get_agent
from ..ingest.pipeline import bootstrap, ingest_text
from ..llm import get_llm
from ..retrieval.hybrid import link_entities
from ..store.cache import get_cache
from ..store.graph import get_graph_store
from ..store.vector import get_vector_store


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        result = bootstrap()
        app.state.bootstrap = result
    except Exception as exc:  # pragma: no cover - 外部依赖不可用时不阻塞启动
        app.state.bootstrap = {"error": str(exc)}
    yield


app = FastAPI(
    title="ChainLens API",
    description="Ontology 驱动的产业链多 Agent 情报分析平台",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AskRequest(BaseModel):
    question: str = Field(min_length=2)
    thread_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])


class IngestRequest(BaseModel):
    text: str = Field(min_length=20)
    source: str = "manual"
    title: str = ""
    uri: str = ""


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "bootstrap": getattr(app.state, "bootstrap", None),
        "graph": get_graph_store().stats(),
        "vector": {
            "backend": get_vector_store().backend,
            "count": get_vector_store().count(),
        },
        "cache": get_cache().backend,
    }


@app.get("/api/entities")
def entities(q: str) -> dict:
    return {"question": q, "entities": link_entities(q)}


@app.get("/api/graph")
def graph(names: str = "", hops: int = 2) -> dict:
    name_list = [name.strip() for name in names.split(",") if name.strip()]
    return get_graph_store().search(name_list, hops=hops)


@app.post("/api/ingest")
def ingest(request: IngestRequest) -> dict:
    return ingest_text(
        request.text,
        source=request.source,
        title=request.title,
        uri=request.uri,
    )


@app.post("/api/ask/sync")
def ask_sync(request: AskRequest) -> dict:
    started = time.perf_counter()
    cache = get_cache()
    llm = get_llm()

    query_vector: list[float] | None = None
    try:
        query_vector = llm.embed_one(request.question)
    except Exception:
        query_vector = None

    if query_vector is not None:
        cached = cache.get(query_vector)
        if cached:
            return {
                "thread_id": request.thread_id,
                "answer": cached,
                "cached": True,
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }

    result = get_agent().invoke(
        {"question": request.question},
        config={"configurable": {"thread_id": request.thread_id}},
    )
    answer = result.get("final_report", "")

    if query_vector is not None and answer:
        cache.set(query_vector, answer)

    return {
        "thread_id": request.thread_id,
        "answer": answer,
        "cached": False,
        "rounds": result.get("rounds", 0),
        "seed_entities": result.get("seed_entities", []),
        "plan": result.get("plan", []),
        "critique": result.get("critique", ""),
        "latency_ms": int((time.perf_counter() - started) * 1000),
    }


@app.post("/api/ask")
async def ask(request: AskRequest) -> StreamingResponse:
    agent = get_agent()
    config = {"configurable": {"thread_id": request.thread_id}}

    async def event_stream():
        started = time.perf_counter()
        yield f"event: start\ndata: {json.dumps({'thread_id': request.thread_id}, ensure_ascii=False)}\n\n"
        try:
            async for chunk in agent.astream(
                {"question": request.question},
                config=config,
                stream_mode="updates",
            ):
                for node, update in chunk.items():
                    payload = {"node": node, "update": update}
                    yield f"event: {node}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
            elapsed = int((time.perf_counter() - started) * 1000)
            yield f"event: done\ndata: {json.dumps({'latency_ms': elapsed}, ensure_ascii=False)}\n\n"
        except Exception as exc:  # pragma: no cover - 运行时保护
            yield f"event: error\ndata: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
