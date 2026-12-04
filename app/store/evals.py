"""评测趋势存储：一次评测一行，保存指标、阈值快照与门禁明细。

设计取舍：
- 指标与门禁明细用 JSON 文本落库，新增指标不需要改表；
- 列表按 id 倒序，趋势接口取最近 N 次后反转为时间正序，便于前端画图；
- 存储层只做读写，不重新判定门禁，判定逻辑仍在 app/eval/gate.py。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select

from .mysql import EvalSuiteRun, session_scope


def _dump(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True)


def _load(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _iso(value) -> str:
    return value.isoformat() + "Z" if value else ""


def eval_run_to_dict(run: EvalSuiteRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "industry": run.industry,
        "mode": run.mode,
        "samples": run.samples,
        "metrics": _load(run.metrics, {}),
        "thresholds": _load(run.thresholds, {}),
        "gate": _load(run.gate, {}),
        "passed": bool(run.passed),
        "source": run.source,
        "notes": run.notes,
        "created_by": run.created_by,
        "created_at": _iso(run.created_at),
    }


def save_eval_run(
    *,
    industry: str,
    mode: str,
    samples: int,
    metrics: dict[str, Any],
    thresholds: dict[str, Any],
    gate: dict[str, Any],
    passed: bool,
    source: str = "",
    notes: str = "",
    created_by: int | None = None,
) -> dict[str, Any]:
    """写入一次评测结果，返回落库后的完整记录。"""
    with session_scope() as session:
        run = EvalSuiteRun(
            industry=(industry or "").strip().lower(),
            mode=(mode or "").strip().lower(),
            samples=int(samples or 0),
            metrics=_dump(metrics),
            thresholds=_dump(thresholds),
            gate=_dump(gate),
            passed=bool(passed),
            source=(source or "")[:255],
            notes=(notes or "")[:500],
            created_by=created_by,
        )
        session.add(run)
        session.flush()
        return eval_run_to_dict(run)


def list_eval_runs(
    *,
    industry: str | None = None,
    mode: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    conditions = []
    if industry:
        conditions.append(EvalSuiteRun.industry == industry.strip().lower())
    if mode:
        conditions.append(EvalSuiteRun.mode == mode.strip().lower())

    with session_scope() as session:
        total = session.scalar(select(func.count()).select_from(EvalSuiteRun).where(*conditions)) or 0
        rows = session.scalars(
            select(EvalSuiteRun).where(*conditions).order_by(EvalSuiteRun.id.desc()).limit(limit).offset(offset)
        ).all()
        return {
            "items": [eval_run_to_dict(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


def get_eval_run(run_id: int) -> dict[str, Any] | None:
    with session_scope() as session:
        run = session.get(EvalSuiteRun, run_id)
        return eval_run_to_dict(run) if run else None


def eval_trend(
    *,
    industry: str,
    mode: str | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """返回最近 N 次评测，按时间正序排列，供趋势图直接消费。"""
    conditions = [EvalSuiteRun.industry == industry.strip().lower()]
    if mode:
        conditions.append(EvalSuiteRun.mode == mode.strip().lower())

    with session_scope() as session:
        rows = session.scalars(
            select(EvalSuiteRun).where(*conditions).order_by(EvalSuiteRun.id.desc()).limit(limit)
        ).all()
        points = [eval_run_to_dict(row) for row in reversed(rows)]
        return {
            "industry": industry.strip().lower(),
            "mode": (mode or "").strip().lower() or None,
            "points": points,
        }
