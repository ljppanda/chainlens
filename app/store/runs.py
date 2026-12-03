"""运行账本：问答历史、成本聚合与用户反馈。

设计取舍：
- 一次问答只写一行 `agent_runs`，避免为历史/用量/反馈各建一套表；
- 列表接口只返回答案预览，详情接口才返回全文，避免历史页一次拉取大量文本；
- 聚合查询统一用 SQL 完成，SQLite 与 MySQL 都能执行。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import case, func, select

from .mysql import AgentRun, session_scope, utcnow

_ANSWER_PREVIEW = 240


def _iso(value) -> str:
    return value.isoformat() + "Z" if value else ""


def run_to_dict(run: AgentRun, *, include_answer: bool = True) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": run.id,
        "thread_id": run.thread_id,
        "conversation_id": run.conversation_id,
        "request_id": run.request_id,
        "user_id": run.user_id,
        "username": run.username,
        "industry": run.industry,
        "question": run.question,
        "retrieval_mode": run.retrieval_mode,
        "status": run.status,
        "latency_ms": run.latency_ms,
        "rounds": run.rounds,
        "citations": run.citations,
        "prompt_tokens": run.prompt_tokens,
        "completion_tokens": run.completion_tokens,
        "tokens": run.tokens,
        "cost": round(run.cost, 6),
        "cached": run.cached,
        "feedback": run.feedback,
        "feedback_note": run.feedback_note,
        "error": run.error,
        "created_at": _iso(run.created_at),
    }
    if include_answer:
        data["answer"] = run.answer
    else:
        data["answer_preview"] = run.answer[:_ANSWER_PREVIEW]
    return data


def save_run(**fields: Any) -> int:
    """写入一条运行记录，返回主键。"""
    with session_scope() as session:
        run = AgentRun(**fields)
        session.add(run)
        session.flush()
        return run.id


def list_runs(
    user_id: int,
    *,
    include_all: bool = False,
    limit: int = 20,
    offset: int = 0,
    status: str | None = None,
) -> dict[str, Any]:
    with session_scope() as session:
        conditions = []
        if not include_all:
            conditions.append(AgentRun.user_id == user_id)
        if status:
            conditions.append(AgentRun.status == status)

        total = session.scalar(select(func.count()).select_from(AgentRun).where(*conditions)) or 0
        rows = session.scalars(
            select(AgentRun).where(*conditions).order_by(AgentRun.id.desc()).limit(limit).offset(offset)
        ).all()
        return {
            "items": [run_to_dict(row, include_answer=False) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


def get_run(run_id: int, user_id: int, *, include_all: bool = False) -> dict[str, Any] | None:
    with session_scope() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return None
        if not include_all and run.user_id != user_id:
            return None
        return run_to_dict(run)


def set_feedback(
    run_id: int,
    user_id: int,
    *,
    rating: int,
    note: str = "",
    include_all: bool = False,
) -> dict[str, Any] | None:
    with session_scope() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            return None
        if not include_all and run.user_id != user_id:
            return None
        run.feedback = rating
        run.feedback_note = note[:1000]
        session.flush()
        return run_to_dict(run)


def usage_summary(user_id: int, *, include_all: bool = False, days: int = 30) -> dict[str, Any]:
    since = utcnow() - timedelta(days=days)
    conditions = [AgentRun.created_at >= since]
    if not include_all:
        conditions.append(AgentRun.user_id == user_id)

    with session_scope() as session:
        row = session.execute(
            select(
                func.count(AgentRun.id),
                func.coalesce(func.sum(AgentRun.tokens), 0),
                func.coalesce(func.sum(AgentRun.prompt_tokens), 0),
                func.coalesce(func.sum(AgentRun.completion_tokens), 0),
                func.coalesce(func.sum(AgentRun.cost), 0.0),
                func.coalesce(func.avg(AgentRun.latency_ms), 0.0),
                func.coalesce(func.sum(case((AgentRun.cached.is_(True), 1), else_=0)), 0),
                func.coalesce(func.sum(case((AgentRun.feedback == 1, 1), else_=0)), 0),
                func.coalesce(func.sum(case((AgentRun.feedback == -1, 1), else_=0)), 0),
            ).where(*conditions)
        ).one()

        day = func.date(AgentRun.created_at)
        daily_rows = session.execute(
            select(
                day,
                func.count(AgentRun.id),
                func.coalesce(func.sum(AgentRun.tokens), 0),
                func.coalesce(func.sum(AgentRun.cost), 0.0),
            )
            .where(*conditions)
            .group_by(day)
            .order_by(day)
        ).all()

    runs, tokens, prompt_tokens, completion_tokens, cost, avg_latency, cache_hits, positive, negative = row
    return {
        "days": days,
        "runs": int(runs or 0),
        "tokens": int(tokens or 0),
        "prompt_tokens": int(prompt_tokens or 0),
        "completion_tokens": int(completion_tokens or 0),
        "cost": round(float(cost or 0.0), 6),
        "avg_latency_ms": int(avg_latency or 0),
        "cache_hits": int(cache_hits or 0),
        "feedback_positive": int(positive or 0),
        "feedback_negative": int(negative or 0),
        "daily": [
            {
                "date": str(item[0]),
                "runs": int(item[1] or 0),
                "tokens": int(item[2] or 0),
                "cost": round(float(item[3] or 0.0), 6),
            }
            for item in daily_rows
        ],
    }
