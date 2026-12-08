"""多轮会话 API：会话列表、详情、重命名与删除。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from ..auth.deps import can_view_all, require_permissions
from ..auth.models import User
from ..auth.service import log_audit
from ..industry import current_industry
from ..store.conversations import (
    create_conversation,
    delete_conversation,
    get_conversation,
    list_conversations,
    rename_conversation,
)

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


class CreateConversationRequest(BaseModel):
    title: str = Field(default="", max_length=200)


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)


@router.get("")
def conversations(
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    all_users: bool = Query(False, alias="all"),
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    return list_conversations(
        user.id,
        include_all=bool(all_users and can_view_all(user)),
        industry=current_industry(),
        limit=limit,
        offset=offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create(
    payload: CreateConversationRequest,
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    data = create_conversation(
        user.id,
        user.username,
        current_industry(),
        title=payload.title,
    )
    log_audit(user.id, user.username, "conversation.create", "conversation", str(data["id"]))
    return data


@router.get("/{conversation_id}")
def detail(
    conversation_id: int,
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    data = get_conversation(
        conversation_id,
        user.id,
        include_all=can_view_all(user),
        industry=current_industry(),
    )
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    return data


@router.patch("/{conversation_id}")
def rename(
    conversation_id: int,
    payload: RenameConversationRequest,
    user: User = Depends(require_permissions("chat:ask")),
) -> dict:
    data = rename_conversation(
        conversation_id,
        user.id,
        payload.title,
        include_all=can_view_all(user),
        industry=current_industry(),
    )
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    log_audit(user.id, user.username, "conversation.rename", "conversation", str(conversation_id))
    return data


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove(
    conversation_id: int,
    user: User = Depends(require_permissions("chat:ask")),
) -> Response:
    if not delete_conversation(
        conversation_id,
        user.id,
        include_all=can_view_all(user),
        industry=current_industry(),
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    log_audit(user.id, user.username, "conversation.delete", "conversation", str(conversation_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
