"""知识库同步 CLI：单次增量 / 全量重建，或作为常驻调度器循环执行。

用法：
    # 手动增量同步（扫描行业包 documents/ 与 data/inbox/<industry>/）
    python scripts/refresh_knowledge.py

    # 只查看计划，不调用 LLM
    python scripts/refresh_knowledge.py --dry-run

    # 全量重建：清空当前行业图谱与向量后重新入库
    python scripts/refresh_knowledge.py --mode full

    # 常驻调度：每小时增量、每 24 小时全量
    python scripts/refresh_knowledge.py --loop --interval 3600 --full-every 24

退出码：0 成功 / 1 同步失败 / 2 参数或启动错误。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _print_result(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, default=str), flush=True)
        return
    if result.get("dry_run"):
        planned = result.get("planned") or {}
        print(
            f"[knowledge] 计划：新增 {planned.get('added', 0)}，更新 {planned.get('updated', 0)}，"
            f"跳过 {planned.get('skipped', 0)}，删除 {planned.get('removed', 0)}",
            flush=True,
        )
        return
    print(
        f"[knowledge] #{result.get('id')} {result.get('mode')} {result.get('status')} "
        f"新增 {result.get('documents_added')} 更新 {result.get('documents_updated')} "
        f"跳过 {result.get('documents_skipped')} 删除 {result.get('documents_removed')} "
        f"失败 {result.get('documents_failed')} · {result.get('duration_ms')} ms",
        flush=True,
    )
    if result.get("message"):
        print(f"[knowledge] {result['message']}", flush=True)


def _targets(args) -> list[str | None]:
    """`--all` 时遍历所有已注册行业，否则只处理指定/默认行业。"""
    if getattr(args, "all", False):
        from app.industry import available_industries

        return list(available_industries())
    return [args.industry or None]


def _run_once(mode: str, args, trigger: str):
    from app.ingest.lock import SyncBusy
    from app.ingest.sync import sync_industry

    results: list[dict] = []
    for target in _targets(args):
        try:
            result = sync_industry(
                mode=mode,
                trigger=trigger,
                dry_run=args.dry_run,
                watch_dir=args.watch_dir or None,
                force=args.force,
                industry=target,
            )
        except SyncBusy as exc:
            print(f"[knowledge] {target or 'default'} 跳过：{exc}", file=sys.stderr, flush=True)
            continue
        _print_result(result, args.json)
        results.append(result)

    if not results:
        return None
    return results if getattr(args, "all", False) else results[0]


def _succeeded(result) -> bool:
    if isinstance(result, list):
        return bool(result) and all(_succeeded(item) for item in result)
    if result is None:
        return False
    if result.get("dry_run"):
        return True
    return result.get("status") in {"success", "partial"}


def main() -> int:
    parser = argparse.ArgumentParser(description="知识库定时同步")
    parser.add_argument("--industry", default="", help="覆盖 INDUSTRY")
    parser.add_argument("--all", action="store_true", help="遍历所有已注册行业逐一同步")
    parser.add_argument("--mode", choices=["incremental", "full"], default="incremental")
    parser.add_argument("--watch-dir", default="", help="覆盖外部 watch 根目录（实际扫描 <dir>/<industry>）")
    parser.add_argument("--dry-run", action="store_true", help="只输出计划，不写入")
    parser.add_argument("--force", action="store_true", help="忽略运行中的任务检查")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--loop", action="store_true", help="常驻调度模式")
    parser.add_argument("--interval", type=int, default=0, help="增量间隔秒数，默认取配置")
    parser.add_argument("--full-every", type=float, default=-1, help="每隔多少小时做一次全量重建，0 关闭")
    parser.add_argument("--startup-delay", type=int, default=0, help="常驻模式首次执行前的等待秒数")
    args = parser.parse_args()

    if args.industry and args.all:
        parser.error("--industry 与 --all 不能同时使用")

    if args.industry:
        os.environ["INDUSTRY"] = args.industry

    from app.config import get_settings
    from app.store.mysql import init_db

    settings = get_settings()
    try:
        init_db()
    except Exception as exc:  # pragma: no cover - 外部数据库未就绪
        print(f"[knowledge] 初始化数据库失败：{exc}", file=sys.stderr, flush=True)
        return 2

    if not args.loop:
        try:
            result = _run_once(args.mode, args, trigger="cli")
        except Exception as exc:  # noqa: BLE001 - CLI 需要把失败暴露为退出码
            print(f"[knowledge] 同步失败：{exc}", file=sys.stderr, flush=True)
            return 1
        return 0 if _succeeded(result) else 1

    interval = max(30, args.interval or settings.knowledge_refresh_interval_seconds)
    full_every = args.full_every if args.full_every >= 0 else float(settings.knowledge_full_rebuild_hours)
    next_full = time.monotonic() + full_every * 3600 if full_every else 0
    print(
        f"[knowledge] 调度启动：industry={'ALL' if args.all else settings.industry} interval={interval}s "
        f"full_every={full_every or 'off'}h watch={args.watch_dir or settings.knowledge_watch_dir}",
        flush=True,
    )

    if args.startup_delay > 0:
        time.sleep(args.startup_delay)

    while True:
        started = time.monotonic()
        mode = "full" if next_full and started >= next_full else "incremental"
        try:
            _run_once(mode, args, trigger="schedule")
            if mode == "full":
                next_full = time.monotonic() + full_every * 3600
        except Exception as exc:  # noqa: BLE001 - 常驻进程不能因单次失败退出
            print(f"[knowledge] 本轮同步失败：{exc}", file=sys.stderr, flush=True)
        elapsed = time.monotonic() - started
        time.sleep(max(5.0, interval - elapsed))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("[knowledge] 已停止", flush=True)
