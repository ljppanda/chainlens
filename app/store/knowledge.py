"""知识库同步任务账本：开始、结束、列表与最近状态查询。

任务记录由调度器与手动触发共用；写入失败不应改变同步结论，
因此调用方负责捕获异常，这里只保持薄封装。
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from .mysql import KnowledgeJob, session_scope, utcnow

COUNT_FIELDS = (
    "documents_added",
    "documents_updated",
    "documents_skipped",
    "documents_removed",
    "documents_failed",
    "chunks_added",
    "entities_added",
    "relations_added",
)


def _iso(value) -> str:
    return value.isoformat() + "Z" if value else ""


def _dump_detail(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True)


def _load_detail(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def job_to_dict(job: KnowledgeJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "industry": job.industry,
        "mode": job.mode,
        "trigger": job.trigger,
        "status": job.status,
        **{field: int(getattr(job, field) or 0) for field in COUNT_FIELDS},
        "duration_ms": int(job.duration_ms or 0),
        "message": job.message,
        "detail": _load_detail(job.detail),
        "created_by": job.created_by,
        "started_at": _iso(job.started_at),
        "finished_at": _iso(job.finished_at),
    }


def start_job(
    *,
    industry: str,
    mode: str,
    trigger: str = "manual",
    created_by: int | None = None,
    message: str = "",
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with session_scope() as session:
        job = KnowledgeJob(
            industry=industry.strip().lower(),
            mode=mode,
            trigger=trigger,
            status="running",
            message=message[:500],
            detail=_dump_detail(detail),
            created_by=created_by,
        )
        session.add(job)
        session.flush()
        return job_to_dict(job)


def update_job(job_id: int, **fields: Any) -> dict[str, Any] | None:
    detail = fields.pop("detail", None)
    with session_scope() as session:
        job = session.get(KnowledgeJob, job_id)
        if job is None:
            return None
        for key, value in fields.items():
            if key in COUNT_FIELDS or key == "duration_ms":
                setattr(job, key, int(value or 0))
            elif key == "message":
                setattr(job, key, str(value or "")[:500])
            elif key in {"status", "mode", "trigger"}:
                setattr(job, key, str(value or ""))
            elif key == "finished_at":
                job.finished_at = value
        if detail is not None:
            job.detail = _dump_detail(detail)
        return job_to_dict(job)


def finish_job(
    job_id: int,
    *,
    status: str,
    message: str = "",
    detail: dict[str, Any] | None = None,
    **counts: Any,
) -> dict[str, Any] | None:
    return update_job(
        job_id,
        status=status,
        message=message,
        detail=detail,
        finished_at=utcnow(),
        **counts,
    )


def list_jobs(
    *,
    industry: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    conditions = []
    if industry:
        conditions.append(KnowledgeJob.industry == industry.strip().lower())
    with session_scope() as session:
        total = session.scalar(select(func.count()).select_from(KnowledgeJob).where(*conditions)) or 0
        rows = session.scalars(
            select(KnowledgeJob).where(*conditions).order_by(KnowledgeJob.id.desc()).limit(limit).offset(offset)
        ).all()
        return {
            "items": [job_to_dict(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


def get_job(job_id: int) -> dict[str, Any] | None:
    with session_scope() as session:
        job = session.get(KnowledgeJob, job_id)
        return job_to_dict(job) if job else None


def last_job(industry: str) -> dict[str, Any] | None:
    with session_scope() as session:
        job = session.scalar(
            select(KnowledgeJob)
            .where(KnowledgeJob.industry == industry.strip().lower())
            .order_by(KnowledgeJob.id.desc())
            .limit(1)
        )
        return job_to_dict(job) if job else None


def running_job(industry: str, max_age_minutes: int = 120) -> dict[str, Any] | None:
    """返回仍在运行且未超时的任务，用于多进程下避免重复同步。"""
    cutoff = utcnow() - timedelta(minutes=max_age_minutes)
    with session_scope() as session:
        job = session.scalar(
            select(KnowledgeJob)
            .where(
                KnowledgeJob.industry == industry.strip().lower(),
                KnowledgeJob.status == "running",
                KnowledgeJob.started_at >= cutoff,
            )
            .order_by(KnowledgeJob.id.desc())
            .limit(1)
        )
        return job_to_dict(job) if job else None
