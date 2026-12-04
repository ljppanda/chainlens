"""业务库模型与访问入口。

默认 SQLite 便于本地跑通；DATABASE_URL 切到 MySQL 后代码不变。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from ..config import BASE_DIR, get_settings


def utcnow() -> datetime:
    """统一使用 naive UTC，兼容 MySQL DATETIME 与 SQLite。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


_PK = BigInteger().with_variant(Integer, "sqlite")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    source: Mapped[str] = mapped_column(String(255), default="")
    uri: Mapped[str] = mapped_column(String(512), default="")
    industry: Mapped[str] = mapped_column(String(64), default="", index=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    doc_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("documents.id"), index=True)
    ord: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AgentRun(Base):
    """一次问答的完整运行记录：成本、耗时、反馈。

    这张表同时承担三个职责：
    - 会话历史：按用户查询，前端可直接回放答案；
    - 成本账本：token / 成本 / 缓存命中，用于用量看板；
    - 质量闭环：用户反馈（-1 / 0 / 1）可作为后续评测与重排的样本。
    """

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    username: Mapped[str] = mapped_column(String(64), default="")
    industry: Mapped[str] = mapped_column(String(64), default="")
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text, default="")
    retrieval_mode: Mapped[str] = mapped_column(String(32), default="hybrid")
    status: Mapped[str] = mapped_column(String(32), default="ok", index=True)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    first_token_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_per_second: Mapped[float | None] = mapped_column(Float, nullable=True)
    rounds: Mapped[int] = mapped_column(Integer, default=0)
    citations: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    cached: Mapped[bool] = mapped_column(Boolean, default=False)
    feedback: Mapped[int] = mapped_column(Integer, default=0)  # 1 有用 / -1 无用 / 0 未评价
    feedback_note: Mapped[str] = mapped_column(String(1000), default="")
    sources: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Conversation(Base):
    """一次多轮会话。

    一个会话 = 同一用户围绕同一主题的连续问答；标题在首轮由问题自动生成。
    会话本身不保存 Agent 状态，历史消息在每次追问时按需加载并改写查询。
    """

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    username: Mapped[str] = mapped_column(String(64), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    industry: Mapped[str] = mapped_column(String(64), default="", index=True)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    last_question: Mapped[str] = mapped_column(String(500), default="")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_upto_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ConversationMessage(Base):
    """会话消息：assistant 消息通过 run_id 关联到运行账本。"""

    __tablename__ = "conversation_messages"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("conversations.id", ondelete="CASCADE"),
        index=True,
    )
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text, default="")
    run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EvalCase(Base):
    __tablename__ = "eval_cases"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    question: Mapped[str] = mapped_column(Text)
    gold_answer: Mapped[str] = mapped_column(Text, default="")
    gold_evidence: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("eval_cases.id"), index=True)
    answer: Mapped[str] = mapped_column(Text, default="")
    faithfulness: Mapped[float] = mapped_column(Float, default=0.0)
    relevance: Mapped[float] = mapped_column(Float, default=0.0)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EvalSuiteRun(Base):
    """一次完整评测（一个行业 + 一种检索模式）的汇总记录。

    与按题保存的 EvalRun 不同，这里保存的是门禁所需的全量指标与检查明细，
    用于控制台趋势图与基线对比；metrics / thresholds / gate 均为 JSON 文本，
    兼容 SQLite 与 MySQL。
    """

    __tablename__ = "eval_suite_runs"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    industry: Mapped[str] = mapped_column(String(64), index=True)
    mode: Mapped[str] = mapped_column(String(32), index=True)
    samples: Mapped[int] = mapped_column(Integer, default=0)
    metrics: Mapped[str] = mapped_column(Text, default="{}")
    thresholds: Mapped[str] = mapped_column(Text, default="{}")
    gate: Mapped[str] = mapped_column(Text, default="{}")
    passed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    source: Mapped[str] = mapped_column(String(255), default="")
    notes: Mapped[str] = mapped_column(String(500), default="")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


def _database_url() -> str:
    url = get_settings().database_url
    if url.startswith("sqlite:///./"):
        relative = url[len("sqlite:///./") :]
        return "sqlite:///" + (BASE_DIR / relative).as_posix()
    return url


def _make_engine():
    url = _database_url()
    if url.startswith("sqlite"):
        Path(url.replace("sqlite:///", "")).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True, pool_recycle=1800)


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    # 确保 RBAC 模型注册到同一个 Base.metadata
    from ..auth import models as _auth_models  # noqa: F401

    # 生产环境由 Alembic 管理 schema，避免 create_all 与迁移脚本产生漂移
    if get_settings().environment == "prod":
        return
    Base.metadata.create_all(engine)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def save_document(
    external_id: str,
    title: str,
    source: str,
    uri: str,
    content_hash: str,
    chunks: list[str],
    industry: str = "",
) -> None:
    from sqlalchemy import select

    with session_scope() as session:
        existing = session.scalar(select(Document).where(Document.external_id == external_id))
        if existing:
            return
        document = Document(
            external_id=external_id,
            title=title,
            source=source,
            uri=uri,
            industry=industry,
            content_hash=content_hash,
        )
        session.add(document)
        session.flush()
        session.add_all([Chunk(doc_id=document.id, ord=index, text=text) for index, text in enumerate(chunks)])
