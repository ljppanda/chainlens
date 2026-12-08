"""运行账本 API：历史、详情、反馈与用量看板。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from ..auth.deps import can_view_all, require_permissions
from ..auth.models import User
from ..auth.service import log_audit
from ..industry import current_industry
from ..store.runs import get_run, list_runs, set_feedback, usage_summary

router = APIRouter(prefix="/api", tags=["runs"])


class FeedbackRequest(BaseModel):
    rating: int = Field(ge=-1, le=1, description="1 有用 / -1 无用 / 0 取消评价")
    note: str = Field(default="", max_length=1000)


@router.get("/runs")
def runs(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    run_status: str | None = Query(None, alias="status"),
    all_users: bool = Query(False, alias="all"),
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    include_all = bool(all_users and can_view_all(user))
    return list_runs(
        user.id,
        include_all=include_all,
        limit=limit,
        offset=offset,
        status=run_status,
        industry=current_industry(),
    )


@router.get("/runs/{run_id}")
def run_detail(
    run_id: int,
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    data = get_run(
        run_id,
        user.id,
        include_all=can_view_all(user),
        industry=current_industry(),
    )
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行记录不存在")
    return data


@router.post("/runs/{run_id}/feedback")
def submit_feedback(
    run_id: int,
    payload: FeedbackRequest,
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    data = set_feedback(
        run_id,
        user.id,
        rating=payload.rating,
        note=payload.note,
        include_all=can_view_all(user),
        industry=current_industry(),
    )
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行记录不存在")
    log_audit(user.id, user.username, "chat.feedback", "run", f"{run_id}:{payload.rating}")
    return data


@router.get("/usage/summary")
def usage(
    days: int = Query(30, ge=1, le=365),
    all_users: bool = Query(False, alias="all"),
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    include_all = bool(all_users and can_view_all(user))
    return usage_summary(
        user.id,
        include_all=include_all,
        days=days,
        industry=current_industry(),
    )
