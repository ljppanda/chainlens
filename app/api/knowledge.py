"""知识库同步 API：状态概览、任务账本与手动触发。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from ..auth.deps import require_permissions
from ..auth.models import User
from ..auth.service import log_audit
from ..industry import current_industry
from ..ingest.lock import SyncBusy
from ..ingest.sync import knowledge_status, sync_industry
from ..store.knowledge import get_job, list_jobs

router = APIRouter(prefix="/api", tags=["knowledge"])


class RefreshRequest(BaseModel):
    mode: Literal["incremental", "full"] = "incremental"
    dry_run: bool = False
    watch_dir: str | None = Field(default=None, max_length=512)


@router.get("/knowledge/status")
def status_view(user: User = Depends(require_permissions("ingest:write"))) -> dict:
    return knowledge_status()


@router.get("/knowledge/jobs")
def jobs(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(require_permissions("ingest:write")),
) -> dict:
    return list_jobs(industry=current_industry(), limit=limit, offset=offset)


@router.get("/knowledge/jobs/{job_id}")
def job_detail(
    job_id: int,
    user: User = Depends(require_permissions("ingest:write")),
) -> dict:
    data = get_job(job_id)
    if data is None or data.get("industry") != current_industry():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="同步任务不存在")
    return data


@router.post("/knowledge/refresh")
def refresh(
    payload: RefreshRequest,
    user: User = Depends(require_permissions("ingest:write")),
) -> dict:
    try:
        result = sync_industry(
            mode=payload.mode,
            trigger="manual",
            created_by=user.id,
            dry_run=payload.dry_run,
            watch_dir=payload.watch_dir,
        )
    except SyncBusy as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not payload.dry_run:
        log_audit(
            user.id,
            user.username,
            "knowledge.refresh",
            "knowledge",
            f"{payload.mode}:{result.get('id')}",
        )
    return result
