"""追问改写：把依赖上下文的追问补全为可独立检索的问题。

多轮对话里「那它的上游呢？」无法直接做实体链接。这里在进入 Agent 图之前，
用一次轻量 LLM 调用结合最近几轮消息改写问题，图与检索逻辑完全不变。
改写失败时回退到原问题，保证可用性。
"""

from __future__ import annotations

from typing import Any

CONTEXTUALIZE_SYSTEM = """你是产业链情报系统的多轮对话查询改写器。
根据对话历史（可能附带更早对话的摘要），把用户的最新问题改写成一个不依赖上下文、可独立检索的完整问题。

规则：
1. 补全代词与省略：把「它 / 这家公司 / 那上游呢」替换成历史或摘要中明确的公司、环节或指标；
2. 保留专有名词原文，不要引入历史中不存在的新实体；
3. 不要回答问题，不要解释，只输出改写后的一句话；
4. 如果最新问题本身已经完整，原样输出。"""

_MAX_HISTORY_MESSAGES = 6
_MAX_MESSAGE_CHARS = 600
_MAX_QUESTION_CHARS = 400


def _format_history(history: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for message in history[-_MAX_HISTORY_MESSAGES:]:
        role = "用户" if message.get("role") == "user" else "助手"
        content = str(message.get("content", ""))[:_MAX_MESSAGE_CHARS].strip()
        if content:
            lines.append(f"{role}：{content}")
    return "\n".join(lines)


def contextualize_question(
    question: str,
    history: list[dict[str, Any]],
    llm: Any,
    *,
    summary: str = "",
) -> str:
    """结合摘要与历史改写追问；没有上下文或改写异常时返回原问题。"""
    formatted = _format_history(history)
    if not summary and not formatted:
        return question

    parts: list[str] = []
    if summary:
        parts.append(f"【历史摘要】\n{summary}")
    if formatted:
        parts.append(f"对话历史：\n{formatted}")
    parts.append(f"最新问题：{question}\n\n改写结果：")
    prompt = "\n\n".join(parts)
    try:
        rewritten = llm.chat(CONTEXTUALIZE_SYSTEM, prompt, temperature=0.0)
    except Exception:  # noqa: BLE001 - 改写是增强能力，失败不应阻断问答
        return question

    rewritten = (rewritten or "").strip().strip('"').strip("“”").splitlines()[0].strip()
    if not rewritten or len(rewritten) > _MAX_QUESTION_CHARS:
        return question
    return rewritten
