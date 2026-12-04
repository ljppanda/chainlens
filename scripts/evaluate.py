"""离线评测脚本：证据召回、实体召回、引用有效性、LLM-as-judge、延迟。

用法：
    # 只跑完整链路（默认 8 题）
    python scripts/evaluate.py

    # 三组消融：混合检索 / 仅向量 / 仅图谱
    python scripts/evaluate.py --modes hybrid,vector_only,graph_only

    # 关闭 critic 的消融
    python scripts/evaluate.py --modes hybrid --no-critic

    # 只测检索指标，不调用 judge（更快、不花 token）
    python scripts/evaluate.py --no-judge

结果按行业写入 data/eval/results/<industry>/<mode>.json，并汇总到
data/eval/reports/ 下的 markdown 报告（已被 .gitignore 忽略）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RESULTS_ROOT = ROOT / "data" / "eval" / "results"
REPORT_ROOT = ROOT / "data" / "eval" / "reports"

JUDGE_SYSTEM = """你是严格的 RAG 评测员。根据【问题】【参考答案】【模型报告】【证据】，给出三个 0~1 的分数：
- faithfulness：报告中的每个事实是否都能在给定证据中找到支撑。出现证据之外的具体数字、交易、结论要扣分；标注 [S1] 但证据里没有对应内容的也要扣分。
- relevance：是否正面、完整地回答了问题。
- correctness：与参考答案的关键事实是否一致，方向性错误要显著扣分。
只输出 JSON：{"faithfulness": 0.0, "relevance": 0.0, "correctness": 0.0, "reason": "一句话说明"}"""

_PUNCT = re.compile(r"[^\w\u4e00-\u9fff]+")


def normalize(text: str) -> str:
    return _PUNCT.sub("", text).lower()


def _sentence_ratio(evidence: str, doc_text: str) -> float:
    target = normalize(evidence)
    if not target:
        return 0.0
    best = 0.0
    for sentence in re.split(r"[。；！？\n]", doc_text):
        candidate = normalize(sentence)
        if len(candidate) < 4:
            continue
        best = max(best, SequenceMatcher(None, target, candidate).ratio())
        if best >= 0.98:
            break
    return best


def evidence_recall(gold_evidence: list[str], docs: list[dict[str, Any]]) -> tuple[float, list[str]]:
    if not gold_evidence:
        return 0.0, []
    texts = [item.get("text", "") for item in docs]
    matched: list[str] = []
    for evidence in gold_evidence:
        target = normalize(evidence)
        hit = any(target and target in normalize(text) for text in texts)
        if not hit:
            hit = any(_sentence_ratio(evidence, text) >= 0.82 for text in texts)
        if hit:
            matched.append(evidence)
    return len(matched) / len(gold_evidence), matched


def context_precision(gold_evidence: list[str], docs: list[dict[str, Any]]) -> float:
    """召回文档中真正包含标准证据的比例。"""
    if not docs:
        return 0.0
    relevant = 0
    for doc in docs:
        text = doc.get("text", "")
        normalized = normalize(text)
        if any(normalize(item) in normalized for item in gold_evidence if normalize(item)):
            relevant += 1
            continue
        if any(_sentence_ratio(item, text) >= 0.82 for item in gold_evidence):
            relevant += 1
    return relevant / len(docs)


def answer_entity_coverage(gold_entities: list[str], report: str) -> float:
    """报告正文覆盖了多少标准实体，用于衡量多跳链条是否被完整讲出来。"""
    if not gold_entities:
        return 0.0
    normalized = normalize(report)
    hits = sum(1 for entity in gold_entities if normalize(entity) and normalize(entity) in normalized)
    return hits / len(gold_entities)


def entity_recall(gold_entities: list[str], seeds: list[str]) -> float:
    if not gold_entities:
        return 0.0
    normalized_seeds = [normalize(name) for name in seeds]
    hits = 0
    for entity in gold_entities:
        target = normalize(entity)
        if any(target and (target in seed or seed in target) for seed in normalized_seeds):
            hits += 1
    return hits / len(gold_entities)


def citation_validity(report: str, doc_count: int) -> float:
    from app.agents.graph import extract_citations

    citations = extract_citations(report)
    if not citations:
        return 0.0
    valid = 0
    for citation in citations:
        index = int(re.search(r"\d+", citation).group(0))
        if 1 <= index <= doc_count:
            valid += 1
    return valid / len(citations)


def build_evidence(result: dict[str, Any], limit: int = 5000) -> str:
    docs = result.get("doc_evidence", [])
    blocks = []
    for index, doc in enumerate(docs[:8], start=1):
        metadata = doc.get("metadata", {})
        blocks.append(f"[S{index}] {metadata.get('title', '未知来源')}\n{doc.get('text', '')}")
    graph = result.get("graph_evidence", [])
    edges: list[str] = []
    for context in graph:
        for edge in context.get("edges", []):
            edges.append(
                f"- {edge['head']} --{edge['relation']}--> {edge['tail']}（置信度 {edge.get('confidence', 0):.2f}）"
            )
    text = "\n\n".join(blocks)
    if edges:
        text += "\n\n【图谱关系】\n" + "\n".join(edges[:60])
    return text[:limit]


def judge(case: dict[str, Any], report: str, evidence: str) -> dict[str, Any]:
    from app.llm import get_llm

    user = f"""【问题】{case["question"]}
【参考答案】{case["gold_answer"]}
【模型报告】{report[:3000]}
【证据】{evidence}"""
    try:
        data = get_llm().chat_json(JUDGE_SYSTEM, user)
        return {
            "faithfulness": round(float(data.get("faithfulness", 0.0)), 3),
            "relevance": round(float(data.get("relevance", 0.0)), 3),
            "correctness": round(float(data.get("correctness", 0.0)), 3),
            "reason": str(data.get("reason", ""))[:300],
        }
    except Exception as exc:  # noqa: BLE001
        return {"faithfulness": 0.0, "relevance": 0.0, "correctness": 0.0, "reason": f"judge 失败: {exc}"}


def percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(ratio * (len(ordered) - 1))))
    return ordered[index]


def run_mode(
    cases: list[dict[str, Any]],
    retrieval_mode: str,
    use_critic: bool,
    use_judge: bool,
) -> dict[str, Any]:
    from app.agents.graph import run_agent

    label = retrieval_mode if use_critic else f"{retrieval_mode}_nocritic"
    records: list[dict[str, Any]] = []

    for index, case in enumerate(cases, start=1):
        started = time.perf_counter()
        result = run_agent(case["question"], retrieval_mode=retrieval_mode, use_critic=use_critic)
        latency_ms = int((time.perf_counter() - started) * 1000)

        report = result.get("final_report", "")
        docs = result.get("doc_evidence", [])
        seeds = result.get("seed_entities", [])
        recall, matched = evidence_recall(case.get("gold_evidence", []), docs)
        record: dict[str, Any] = {
            "id": case["id"],
            "question": case["question"],
            "latency_ms": latency_ms,
            "evidence_recall": round(recall, 3),
            "context_precision": round(context_precision(case.get("gold_evidence", []), docs), 3),
            "entity_recall": round(entity_recall(case.get("gold_entities", []), seeds), 3),
            "answer_entity_coverage": round(answer_entity_coverage(case.get("gold_entities", []), report), 3),
            "citation_validity": round(citation_validity(report, len(docs)), 3),
            "seed_entities": seeds,
            "matched_evidence": matched,
            "doc_count": len(docs),
            "answer": report,
        }
        if use_judge:
            record["judge"] = judge(case, report, build_evidence(result))
        records.append(record)
        print(
            f"[{label}] {index}/{len(cases)} {case['id']} "
            f"evid={record['evidence_recall']:.2f} ent={record['entity_recall']:.2f} "
            f"cite={record['citation_validity']:.2f} {latency_ms}ms",
            flush=True,
        )

    summary = {
        "mode": label,
        "retrieval_mode": retrieval_mode,
        "use_critic": use_critic,
        "samples": len(records),
        "evidence_recall": round(sum(r["evidence_recall"] for r in records) / max(len(records), 1), 3),
        "context_precision": round(sum(r["context_precision"] for r in records) / max(len(records), 1), 3),
        "entity_recall": round(sum(r["entity_recall"] for r in records) / max(len(records), 1), 3),
        "answer_entity_coverage": round(sum(r["answer_entity_coverage"] for r in records) / max(len(records), 1), 3),
        "citation_validity": round(sum(r["citation_validity"] for r in records) / max(len(records), 1), 3),
        "latency_avg_ms": int(sum(r["latency_ms"] for r in records) / max(len(records), 1)),
        "latency_p95_ms": int(percentile([r["latency_ms"] for r in records], 0.95)),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    if use_judge:
        for key in ("faithfulness", "relevance", "correctness"):
            summary[key] = round(
                sum(r["judge"][key] for r in records) / max(len(records), 1),
                3,
            )
    return {"summary": summary, "records": records}


def build_report(
    results_dir: Path | None = None,
    report_path: Path | None = None,
    industry: str = "",
) -> None:
    results_dir = results_dir or RESULTS_ROOT / "lithium"
    report_path = report_path or REPORT_ROOT / "eval_report.md"
    files = sorted(results_dir.glob("*.json"))
    if not files:
        return
    runs = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    order = {"hybrid": 0, "hybrid_nocritic": 1, "vector_only": 2, "graph_only": 3}
    runs.sort(key=lambda run: order.get(run["summary"]["mode"], 9))
    has_judge = "faithfulness" in runs[0]["summary"]

    lines = [
        "# ChainLens 离线评测报告",
        "",
        f"生成时间：{datetime.now().isoformat(timespec='seconds')}",
    ]
    if industry:
        lines += [f"行业包：`{industry}`", ""]
    lines += [
        "## 指标说明",
        "",
        "- **证据召回**：golden set 中每条标准证据句是否被召回文档覆盖（归一化子串或句级相似度 ≥ 0.82）；",
        "- **上下文精确率**：召回文档中真正包含标准证据的比例，衡量检索是否夹带无关内容；",
        "- **实体召回**：标准实体中有多少出现在规划器识别出的种子实体里；",
        "- **答案实体覆盖**：标准实体中有多少出现在最终报告正文里，衡量多跳链条是否讲全；",
        "- **引用有效性**：报告中 `[Sn]` 引用编号落在实际召回文档范围内的比例；",
        "- **Faithfulness / Relevance / Correctness**：LLM-as-judge（DeepSeek）按 RAGAS 口径打分，0~1；",
        "- **延迟**：单次端到端调用，含规划、检索、分析、评审、写作。",
        "",
        "> `graph_only` 不召回文档，因此证据召回、上下文精确率、引用有效性按定义为 0；",
        "> 该组用于观察“只有图谱关系、没有原文”时的上限。",
        "",
        "## 汇总",
        "",
    ]

    header = "| 模式 | 样本 | 证据召回 | 上下文精确率 | 实体召回 | 答案实体覆盖 | 引用有效性 |"
    divider = "|---|---|---|---|---|---|---|"
    if has_judge:
        header += " Faithfulness | Relevance | Correctness |"
        divider += "---|---|---|"
    header += " 平均延迟 | P95 |"
    divider += "---|---|"
    lines += [header, divider]

    for run in runs:
        summary = run["summary"]
        row = (
            f"| `{summary['mode']}` | {summary['samples']} | {summary['evidence_recall']:.3f} | "
            f"{summary['context_precision']:.3f} | {summary['entity_recall']:.3f} | "
            f"{summary['answer_entity_coverage']:.3f} | {summary['citation_validity']:.3f} |"
        )
        if has_judge:
            row += (
                f" {summary.get('faithfulness', 0):.3f} | {summary.get('relevance', 0):.3f} | "
                f"{summary.get('correctness', 0):.3f} |"
            )
        row += f" {summary['latency_avg_ms']} ms | {summary['latency_p95_ms']} ms |"
        lines.append(row)

    baseline = next((run for run in runs if run["summary"]["mode"] == "hybrid"), None)
    vector_only = next((run for run in runs if run["summary"]["mode"] == "vector_only"), None)
    lines += ["", "## 逐题结果（hybrid）", ""]
    if baseline:
        lines += [
            "| 题目 | 类型 | 证据召回 | 实体召回 | 引用有效性 | Faithfulness | Correctness | 延迟 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for record in baseline["records"]:
            judge_info = record.get("judge", {})
            lines.append(
                f"| {record['id']} | {record['question'][:24]} | {record['evidence_recall']:.2f} | "
                f"{record['entity_recall']:.2f} | {record['citation_validity']:.2f} | "
                f"{judge_info.get('faithfulness', 0):.2f} | {judge_info.get('correctness', 0):.2f} | "
                f"{record['latency_ms']} ms |"
            )

    if baseline and vector_only:
        base = baseline["summary"]
        vector = vector_only["summary"]
        lines += [
            "",
            "## 消融结论",
            "",
            f"- 混合检索 vs 仅向量：Correctness {base.get('correctness', 0) - vector.get('correctness', 0):+.3f}，"
            f"Relevance {base.get('relevance', 0) - vector.get('relevance', 0):+.3f}，"
            f"Faithfulness {base.get('faithfulness', 0) - vector.get('faithfulness', 0):+.3f}；",
            f"- 仅向量相对混合检索的延迟差：平均 {vector['latency_avg_ms'] - base['latency_avg_ms']:+d} ms，"
            f"P95 {vector['latency_p95_ms'] - base['latency_p95_ms']:+d} ms（正数表示仅向量更慢）；",
        ]
        if base.get("answer_entity_coverage") and vector.get("answer_entity_coverage"):
            lines.append(
                f"- 答案实体覆盖：混合 {base['answer_entity_coverage']:.3f} vs 仅向量 "
                f"{vector['answer_entity_coverage']:.3f}（多跳链条完整性）。"
            )
        lines += [
            "- 实体召回由规划器单次 LLM 输出决定，存在采样波动，不宜单独作为方法优劣结论；"
            "本报告以 Correctness / Relevance 作为主指标。",
        ]

    lines += [
        "",
        "> 说明：样本量较小，数字用于验证链路与消融方向，不代表生产效果；judge 为 LLM 打分，存在波动。",
    ]
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--modes", default="hybrid", help="逗号分隔：hybrid,vector_only,graph_only")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题，0 表示全部")
    parser.add_argument("--no-critic", action="store_true", help="关闭 critic 循环")
    parser.add_argument("--no-judge", action="store_true", help="跳过 LLM-as-judge")
    parser.add_argument("--industry", default="", help="覆盖 INDUSTRY（默认读取环境变量或 lithium）")
    parser.add_argument("--golden", default="", help="覆盖评测集路径")
    parser.add_argument("--gate", action="store_true", help="评测完成后与行业基线比较，回归时退出码为 1")
    parser.add_argument("--baseline", default="", help="覆盖基线路径（配合 --gate）")
    parser.add_argument("--tolerance", type=float, default=0.0, help="门禁允许的指标波动")
    parser.add_argument("--strict", action="store_true", help="门禁中可选指标缺失也判失败")
    parser.add_argument("--persist", action="store_true", help="门禁结果写入评测趋势库（需配合 --gate）")
    args = parser.parse_args()

    if args.persist and not args.gate:
        print("[gate] --persist 需要配合 --gate 使用，已忽略", file=sys.stderr, flush=True)

    if args.industry:
        os.environ["INDUSTRY"] = args.industry

    from app.industry import get_industry_pack

    pack = get_industry_pack()
    golden_path = Path(args.golden) if args.golden else (pack.golden_path or ROOT / "data" / "eval" / "golden_set.json")
    results_dir = RESULTS_ROOT / pack.name
    report_path = REPORT_ROOT / f"eval_report_{pack.name}.md"

    cases = json.loads(golden_path.read_text(encoding="utf-8"))
    if args.limit > 0:
        cases = cases[: args.limit]

    results_dir.mkdir(parents=True, exist_ok=True)
    USE_CRITIC = not args.no_critic

    for mode in [item.strip() for item in args.modes.split(",") if item.strip()]:
        run = run_mode(cases, mode, USE_CRITIC, not args.no_judge)
        label = run["summary"]["mode"]
        (results_dir / f"{label}.json").write_text(
            json.dumps(run, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[{label}] summary: {json.dumps(run['summary'], ensure_ascii=False)}", flush=True)

    build_report(results_dir, report_path, industry=pack.name)
    print(f"report -> {report_path.relative_to(ROOT)}", flush=True)

    if args.gate:
        if args.limit > 0:
            print("[gate] 使用 --limit 时题目集不完整，跳过门禁", file=sys.stderr, flush=True)
            return
        from app.eval.gate import check_gate, format_gate, validate_baseline

        baseline_path = Path(args.baseline) if args.baseline else pack.baseline_path
        if not baseline_path or not baseline_path.exists():
            print(f"[gate] 基线不存在：{baseline_path}，跳过门禁", file=sys.stderr, flush=True)
            return
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        errors = validate_baseline(baseline, cases, pack.name)
        if errors:
            for error in errors:
                print(f"[gate] 基线契约错误：{error}", file=sys.stderr, flush=True)
            raise SystemExit(2)
        gate_mode = baseline.get("mode", "hybrid")
        gate_path = results_dir / f"{gate_mode}.json"
        if not gate_path.exists():
            print(f"[gate] 未找到 {gate_mode} 结果，跳过门禁", file=sys.stderr, flush=True)
            return
        run = json.loads(gate_path.read_text(encoding="utf-8"))
        result = check_gate(
            run.get("summary", {}),
            run.get("records", []),
            baseline,
            tolerance=args.tolerance,
            strict=args.strict,
        )
        print(format_gate(result), flush=True)
        if args.persist:
            try:
                from app.store.evals import save_eval_run

                saved = save_eval_run(
                    industry=pack.name,
                    mode=result.get("mode") or gate_mode,
                    samples=int(run.get("summary", {}).get("samples") or 0),
                    metrics=run.get("summary", {}),
                    thresholds=baseline.get("thresholds", {}),
                    gate=result,
                    passed=bool(result.get("passed")),
                    source=gate_path.relative_to(ROOT).as_posix(),
                )
                print(f"[gate] 已写入评测趋势 #{saved['id']}", flush=True)
            except Exception as exc:  # noqa: BLE001 - 趋势入库失败不应改变门禁结论
                print(f"[gate] 写入评测趋势失败（不影响门禁）：{exc}", file=sys.stderr, flush=True)
        if not result["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
