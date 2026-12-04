"""长会话记忆压缩：把较早的对话滚动压缩成摘要，控制追问改写的上下文预算。

设计取舍：
- 只压缩摘要点之后、最近若干条消息之前的「旧消息」，最近几轮始终保留原文，
  保证指代改写能拿到最新语境；
- 摘要点记录在 conversations.summary_upto_id，压缩失败时保持原状，下一轮重试；
- 压缩只在消息数超过阈值时发生，正常短会话不会产生额外 LLM 调用。
"""

from __future__ import annotations

from typing import Any

from ..store.conversations import (
    get_summary_state,
    load_messages_after,
    save_summary,
)

RECENT_MESSAGES = 6
SUMMARY_TRIGGER = 10
MIN_SUMMARY_CHUNK = 4
MAX_SUMMARY_CHARS = 800
MAX_MESSAGE_CHARS = 600

SUMMARY_SYSTEM = """你是产业链情报系统的多轮对话记忆压缩器。
把较早的对话压缩成一段供后续追问使用的摘要，要求：
1. 保留用户关注的公司、环节、指标、结论与关键数据；
2. 保留尚未解决的问题、限定条件和口径；
3. 与已有摘要合并，去掉重复内容；
4. 不超过 300 字，只输出摘要正文，不要解释。"""


def _format_messages(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for message in messages:
        role = "用户" if message.get("role") == "user" else "助手"
        content = str(message.get("content", ""))[:MAX_MESSAGE_CHARS].strip()
        if content:
            lines.append(f"{role}：{content}")
    return "\n".join(lines)


def summarize_history(
    previous_summary: str,
    messages: list[dict[str, Any]],
    llm: Any,
) -> str:
    """把已有摘要与新增旧消息合并成新摘要，异常时由调用方回退。"""
    formatted = _format_messages(messages)
    if not formatted:
        return previous_summary

    prompt = f"【已有摘要】\n{previous_summary or '无'}\n\n【新增对话】\n{formatted}\n\n【更新后的摘要】"
    summary = llm.chat(SUMMARY_SYSTEM, prompt, temperature=0.2)
    summary = (summary or "").strip()
    if not summary:
        return previous_summary
    return summary[:MAX_SUMMARY_CHARS]


def build_conversation_context(conversation_id: int, llm: Any) -> dict[str, Any]:
    """返回追问改写所需的摘要与最近消息。

    当摘要点之后的消息超过阈值时，先压缩掉较早的部分，只保留最近几轮原文。
    压缩失败不阻断问答，退化为仅使用最近消息。
    """
    summary, upto_id = get_summary_state(conversation_id)
    pending = load_messages_after(conversation_id, upto_id, limit=200)

    if len(pending) > SUMMARY_TRIGGER:
        chunk = pending[: len(pending) - RECENT_MESSAGES]
        if len(chunk) >= MIN_SUMMARY_CHUNK:
            try:
                summary = summarize_history(summary, chunk, llm)
                save_summary(conversation_id, summary, int(chunk[-1]["id"]))
                pending = pending[len(chunk) :]
            except Exception:  # noqa: BLE001 - 压缩是增强能力，失败不能阻断问答
                pass

    history = [{"role": item["role"], "content": item["content"]} for item in pending[-RECENT_MESSAGES:]]
    return {"summary": summary, "history": history}
