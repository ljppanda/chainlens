"""评测回归门禁：对比最新评测结果与行业基线，发生回归时返回非零退出码。

用法：
    # 用最近一次 hybrid 评测结果做门禁
    python scripts/eval_gate.py

    # 指定结果与基线，允许 0.02 的采样波动
    python scripts/eval_gate.py --results data/eval/results/lithium/hybrid.json --tolerance 0.02

    # 只校验 golden set 与基线是否自洽（CI 用，不调用 LLM）
    python scripts/eval_gate.py --contract

    # 人工确认质量提升后，用当前结果重建基线
    python scripts/eval_gate.py --update-baseline --notes "0.9.0 检索重排优化"

退出码：0 通过 / 1 回归 / 2 配置或文件错误。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RESULTS_ROOT = ROOT / "data" / "eval" / "results"


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _fail(message: str) -> int:
    print(f"[eval-gate] {message}", file=sys.stderr)
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="评测回归门禁")
    parser.add_argument("--results", default="", help="评测结果 JSON，默认取最近一次 hybrid 结果")
    parser.add_argument("--baseline", default="", help="基线 JSON，默认读取行业包的 eval_baseline.json")
    parser.add_argument("--mode", default="", help="默认结果使用的检索模式，缺省取基线 mode")
    parser.add_argument("--golden", default="", help="评测集 JSON，默认读取行业包的 golden_set.json")
    parser.add_argument("--industry", default="", help="覆盖 INDUSTRY")
    parser.add_argument("--tolerance", type=float, default=0.0, help="允许的指标波动，默认 0")
    parser.add_argument("--strict", action="store_true", help="可选指标缺失也判失败")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--persist", action="store_true", help="把本次门禁结果写入评测趋势库")
    parser.add_argument("--contract", action="store_true", help="只校验评测集与基线契约，不比较结果")
    parser.add_argument("--update-baseline", action="store_true", help="用当前结果重建基线")
    parser.add_argument("--margin", type=float, default=0.02, help="重建基线时质量指标的下调幅度")
    parser.add_argument("--latency-margin", type=float, default=0.3, help="重建基线时延迟上限的放宽比例")
    parser.add_argument("--notes", default="", help="写入基线的说明")
    args = parser.parse_args()

    if args.industry:
        os.environ["INDUSTRY"] = args.industry

    from app.eval.gate import build_baseline, check_gate, format_gate, validate_baseline
    from app.industry import get_industry_pack

    pack = get_industry_pack()
    industry = pack.name
    baseline_path = Path(args.baseline) if args.baseline else (pack.baseline_path or pack.root / "eval_baseline.json")
    golden_path = Path(args.golden) if args.golden else pack.golden_path

    if not golden_path or not golden_path.exists():
        return _fail(f"评测集不存在：{golden_path}")

    try:
        golden = _load_json(golden_path)
    except (OSError, ValueError) as exc:
        return _fail(f"读取评测集失败：{exc}")

    if args.contract:
        if not baseline_path.exists():
            return _fail(f"基线不存在：{baseline_path}")
        try:
            baseline = _load_json(baseline_path)
        except (OSError, ValueError) as exc:
            return _fail(f"读取基线失败：{exc}")
        errors = validate_baseline(baseline, golden, industry)
        if errors:
            print(f"[eval-gate] 契约校验失败（{industry}）：", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            return 2
        print(
            f"[eval-gate] 契约校验通过：{industry}，{len(golden)} 题，{len(baseline.get('thresholds') or {})} 项阈值",
            flush=True,
        )
        return 0

    if baseline_path.exists():
        try:
            baseline = _load_json(baseline_path)
        except (OSError, ValueError) as exc:
            return _fail(f"读取基线失败：{exc}")
        if not args.update_baseline:
            errors = validate_baseline(baseline, golden, industry)
            if errors:
                for error in errors:
                    print(f"[eval-gate] 基线契约错误：{error}", file=sys.stderr)
                return 2
    elif args.update_baseline:
        baseline = {}
    else:
        return _fail(f"基线不存在：{baseline_path}")

    mode = args.mode or baseline.get("mode", "hybrid")
    results_path = Path(args.results) if args.results else RESULTS_ROOT / industry / f"{mode}.json"
    if not results_path.exists():
        return _fail(f"评测结果不存在：{results_path}，请先运行 scripts/evaluate.py")

    try:
        results = _load_json(results_path)
    except (OSError, ValueError) as exc:
        return _fail(f"读取评测结果失败：{exc}")

    if args.update_baseline:
        new_baseline = build_baseline(
            results.get("summary", {}),
            results.get("records", []),
            industry=industry,
            mode=mode,
            margin=args.margin,
            latency_margin=args.latency_margin,
            source=results_path.relative_to(ROOT).as_posix()
            if results_path.is_relative_to(ROOT)
            else str(results_path),
            notes=args.notes,
        )
        new_errors = validate_baseline(new_baseline, golden, industry)
        if new_errors:
            return _fail("生成的新基线不自洽：" + "；".join(new_errors))
        _write_json(baseline_path, new_baseline)
        print(f"[eval-gate] 基线已更新 -> {baseline_path}", flush=True)
        return 0

    result = check_gate(
        results.get("summary", {}),
        results.get("records", []),
        baseline,
        tolerance=args.tolerance,
        strict=args.strict,
    )
    if args.persist:
        try:
            from app.store.evals import save_eval_run

            source = (
                results_path.relative_to(ROOT).as_posix() if results_path.is_relative_to(ROOT) else str(results_path)
            )
            saved = save_eval_run(
                industry=industry,
                mode=result.get("mode") or mode,
                samples=int(results.get("summary", {}).get("samples") or 0),
                metrics=results.get("summary", {}),
                thresholds=baseline.get("thresholds", {}),
                gate=result,
                passed=bool(result.get("passed")),
                source=source,
                notes=args.notes,
            )
            print(f"[eval-gate] 已写入评测趋势 #{saved['id']}", flush=True)
        except Exception as exc:  # noqa: BLE001 - 趋势入库失败不应改变门禁结论
            print(f"[eval-gate] 写入评测趋势失败（不影响门禁）：{exc}", file=sys.stderr)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_gate(result), flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
