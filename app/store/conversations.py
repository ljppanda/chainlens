"""多轮会话存取：会话列表、消息追加与追问上下文。

设计取舍：
- 会话只存消息，不持久化 LangGraph 状态；每次追问按需取最近若干条消息，
  先做一次查询改写，再交给原有 Agent 图，避免图结构与存储耦合；
- 消息与运行账本通过 `run_id` 关联，历史页可以跳回对应会话；
- 所有查询都带 user_id 约束，管理员通过 `include_all` 查看全部。
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select

from .mysql import Conversation, ConversationMessage, session_scope, utcnow

_TITLE_LIMIT = 60
_LAST_QUESTION_LIMIT = 500
_MESSAGE_LIMIT = 200


def _iso(value) -> str:
    return value.isoformat() + "Z" if value else ""


def _title_from_question(question: str) -> str:
    title = re.sub(r"\s+", " ", question or "").strip()
    if len(title) > _TITLE_LIMIT:
        title = title[:_TITLE_LIMIT] + "…"
    return title or "新会话"


def message_to_dict(message: ConversationMessage) -> dict[str, Any]:
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "run_id": message.run_id,
        "created_at": _iso(message.created_at),
    }


def conversation_to_dict(
    conversation: Conversation,
    *,
    messages: list[ConversationMessage] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": conversation.id,
        "user_id": conversation.user_id,
        "username": conversation.username,
        "title": conversation.title,
        "industry": conversation.industry,
        "message_count": conversation.message_count,
        "last_question": conversation.last_question,
        "created_at": _iso(conversation.created_at),
        "updated_at": _iso(conversation.updated_at),
    }
    if messages is not None:
        data["summary"] = conversation.summary or ""
        data["messages"] = [message_to_dict(item) for item in messages]
    return data


def create_conversation(
    user_id: int,
    username: str,
    industry: str,
    *,
    title: str = "",
) -> dict[str, Any]:
    with session_scope() as session:
        conversation = Conversation(
            user_id=user_id,
            username=username,
            industry=industry,
            title=(title or "").strip()[:_TITLE_LIMIT] or "新会话",
        )
        session.add(conversation)
        session.flush()
        return conversation_to_dict(conversation)


def ensure_conversation(
    conversation_id: int | None,
    *,
    user_id: int,
    username: str,
    industry: str,
    question: str,
) -> dict[str, Any] | None:
    """返回可用的会话；传入 id 时校验归属，不存在或越权返回 None。

    未传 id 时自动创建，并以首轮问题作为标题，保证每次问答都能归入会话。
    """
    if conversation_id is None:
        return create_conversation(user_id, username, industry, title=_title_from_question(question))

    with session_scope() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id:
            return None
        if conversation.industry and conversation.industry != industry:
            return None
        return conversation_to_dict(conversation)


def append_message(
    conversation_id: int,
    role: str,
    content: str,
    *,
    run_id: int | None = None,
) -> None:
    with session_scope() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return
        session.add(
            ConversationMessage(
                conversation_id=conversation_id,
                role=role,
                content=content or "",
                run_id=run_id,
            )
        )
        conversation.message_count = (conversation.message_count or 0) + 1
        conversation.updated_at = utcnow()
        if role == "user":
            conversation.last_question = (content or "")[:_LAST_QUESTION_LIMIT]


def get_summary_state(conversation_id: int) -> tuple[str, int | None]:
    """返回会话摘要与已压缩到的消息 id。"""
    with session_scope() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return "", None
        return conversation.summary or "", conversation.summary_upto_id


def save_summary(conversation_id: int, summary: str, upto_id: int) -> None:
    with session_scope() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return
        conversation.summary = summary
        conversation.summary_upto_id = upto_id
        conversation.updated_at = utcnow()


def load_messages_after(
    conversation_id: int,
    after_id: int | None = None,
    *,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """按时间正序加载摘要点之后的消息，供记忆压缩与追问改写使用。"""
    conditions = [ConversationMessage.conversation_id == conversation_id]
    if after_id is not None:
        conditions.append(ConversationMessage.id > after_id)
    with session_scope() as session:
        rows = session.scalars(
            select(ConversationMessage).where(*conditions).order_by(ConversationMessage.id.asc()).limit(limit)
        ).all()
        return [
            {
                "id": row.id,
                "role": row.role,
                "content": row.content,
                "run_id": row.run_id,
            }
            for row in rows
        ]


def list_conversations(
    user_id: int,
    *,
    include_all: bool = False,
    industry: str | None = None,
    limit: int = 30,
    offset: int = 0,
) -> dict[str, Any]:
    conditions = []
    if not include_all:
        conditions.append(Conversation.user_id == user_id)
    if industry:
        conditions.append(Conversation.industry == industry)

    with session_scope() as session:
        total = session.scalar(select(func.count()).select_from(Conversation).where(*conditions)) or 0
        rows = session.scalars(
            select(Conversation)
            .where(*conditions)
            .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
        return {
            "items": [conversation_to_dict(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


def get_conversation(
    conversation_id: int,
    user_id: int,
    *,
    include_all: bool = False,
    industry: str | None = None,
    message_limit: int = _MESSAGE_LIMIT,
) -> dict[str, Any] | None:
    with session_scope() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return None
        if not include_all and conversation.user_id != user_id:
            return None
        if industry and conversation.industry != industry:
            return None
        messages = session.scalars(
            select(ConversationMessage)
            .where(ConversationMessage.conversation_id == conversation_id)
            .order_by(ConversationMessage.id.asc())
            .limit(message_limit)
        ).all()
        return conversation_to_dict(conversation, messages=list(messages))


def rename_conversation(
    conversation_id: int,
    user_id: int,
    title: str,
    *,
    include_all: bool = False,
    industry: str | None = None,
) -> dict[str, Any] | None:
    with session_scope() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return None
        if not include_all and conversation.user_id != user_id:
            return None
        if industry and conversation.industry != industry:
            return None
        conversation.title = title.strip()[:_TITLE_LIMIT]
        conversation.updated_at = utcnow()
        session.flush()
        return conversation_to_dict(conversation)


def delete_conversation(
    conversation_id: int,
    user_id: int,
    *,
    include_all: bool = False,
    industry: str | None = None,
) -> bool:
    with session_scope() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return False
        if not include_all and conversation.user_id != user_id:
            return False
        if industry and conversation.industry != industry:
            return False
        # SQLite 默认不启用外键级联，显式删除消息，MySQL 同样适用
        session.query(ConversationMessage).filter(ConversationMessage.conversation_id == conversation_id).delete(
            synchronize_session=False
        )
        session.delete(conversation)
        return True
