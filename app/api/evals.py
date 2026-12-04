"""评测趋势 API：列表、趋势序列与单次门禁明细。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..auth.deps import require_permissions
from ..auth.models import User
from ..industry import get_industry_pack
from ..store.evals import eval_trend, get_eval_run, list_eval_runs

router = APIRouter(prefix="/api", tags=["evals"])


def _industry(value: str | None) -> str:
    return (value or get_industry_pack().name).strip().lower()


@router.get("/evals/trend")
def trend(
    industry: str | None = Query(None, max_length=64),
    mode: str | None = Query("hybrid", max_length=32),
    limit: int = Query(30, ge=1, le=100),
    user: User = Depends(require_permissions("eval:view")),
) -> dict:
    return eval_trend(industry=_industry(industry), mode=mode, limit=limit)


@router.get("/evals")
def evals(
    industry: str | None = Query(None, max_length=64),
    mode: str | None = Query(None, max_length=32),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(require_permissions("eval:view")),
) -> dict:
    return list_eval_runs(industry=_industry(industry), mode=mode, limit=limit, offset=offset)


@router.get("/evals/{eval_id}")
def eval_detail(
    eval_id: int,
    user: User = Depends(require_permissions("eval:view")),
) -> dict:
    data = get_eval_run(eval_id)
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="评测记录不存在")
    return data
