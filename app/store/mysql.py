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
    # 稳定来源键（行业:来源:相对路径）。external_id 随内容变化，source_key 不随内容变化，
    # 定时同步据此判断新增 / 更新 / 删除；历史数据为空，首次同步时按 uri 自动认领。
    source_key: Mapped[str | None] = mapped_column(String(512), unique=True, index=True, nullable=True)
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


class KnowledgeJob(Base):
    """知识库同步任务账本：增量或全量刷新的一次执行记录。

    调度器与手动触发共用同一张表，控制台据此展示最近同步状态；
    detail 存 JSON 文本（错误列表、来源目录、跳过原因等），不参与查询条件。
    """

    __tablename__ = "knowledge_jobs"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    industry: Mapped[str] = mapped_column(String(64), index=True)
    mode: Mapped[str] = mapped_column(String(16), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)
    documents_added: Mapped[int] = mapped_column(Integer, default=0)
    documents_updated: Mapped[int] = mapped_column(Integer, default=0)
    documents_skipped: Mapped[int] = mapped_column(Integer, default=0)
    documents_removed: Mapped[int] = mapped_column(Integer, default=0)
    documents_failed: Mapped[int] = mapped_column(Integer, default=0)
    chunks_added: Mapped[int] = mapped_column(Integer, default=0)
    entities_added: Mapped[int] = mapped_column(Integer, default=0)
    relations_added: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(String(500), default="")
    detail: Mapped[str] = mapped_column(Text, default="{}")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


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
    source_key: str = "",
) -> None:
    """写入文档与分块；带 source_key 时按来源键更新，支持知识同步。

    - source_key 为空：保持旧行为，external_id 已存在则跳过（手动入库幂等）；
    - source_key 非空：同一来源重复写入会更新元数据并替换分块，供增量同步使用。
    """
    from sqlalchemy import delete, select

    with session_scope() as session:
        existing = None
        if source_key:
            existing = session.scalar(select(Document).where(Document.source_key == source_key))
            if existing is None:
                existing = session.scalar(select(Document).where(Document.external_id == external_id))
        else:
            existing = session.scalar(select(Document).where(Document.external_id == external_id))

        if existing is not None:
            if not source_key:
                return
            existing.external_id = external_id
            existing.source_key = source_key
            existing.title = title
            existing.source = source
            existing.uri = uri
            existing.industry = industry
            existing.content_hash = content_hash
            session.execute(delete(Chunk).where(Chunk.doc_id == existing.id))
            session.add_all([Chunk(doc_id=existing.id, ord=index, text=text) for index, text in enumerate(chunks)])
            return

        document = Document(
            external_id=external_id,
            source_key=source_key or None,
            title=title,
            source=source,
            uri=uri,
            industry=industry,
            content_hash=content_hash,
        )
        session.add(document)
        session.flush()
        session.add_all([Chunk(doc_id=document.id, ord=index, text=text) for index, text in enumerate(chunks)])


def list_documents(industry: str) -> list[dict]:
    """列出行业下的文档及其分块数，供同步计划比较来源与内容哈希。"""
    from sqlalchemy import func, select

    with session_scope() as session:
        rows = session.execute(
            select(
                Document.id,
                Document.external_id,
                Document.source_key,
                Document.title,
                Document.source,
                Document.uri,
                Document.content_hash,
                func.count(Chunk.id),
            )
            .outerjoin(Chunk, Chunk.doc_id == Document.id)
            .where(Document.industry == industry)
            .group_by(Document.id)
            .order_by(Document.id)
        ).all()
        return [
            {
                "id": row[0],
                "external_id": row[1],
                "source_key": row[2] or "",
                "title": row[3],
                "source": row[4],
                "uri": row[5],
                "content_hash": row[6],
                "chunks": int(row[7] or 0),
            }
            for row in rows
        ]


def document_stats(industry: str) -> dict[str, int]:
    from sqlalchemy import func, select

    with session_scope() as session:
        documents = session.scalar(select(func.count()).select_from(Document).where(Document.industry == industry)) or 0
        chunks = (
            session.scalar(
                select(func.count())
                .select_from(Chunk)
                .join(Document, Document.id == Chunk.doc_id)
                .where(Document.industry == industry)
            )
            or 0
        )
    return {"documents": int(documents), "chunks": int(chunks)}


def adopt_document_source(
    source_key: str,
    industry: str,
    uri: str,
    content_hash: str = "",
) -> dict | None:
    """为历史文档补 source_key：按 uri 精确匹配，返回认领后的文档信息。

    升级前写入的文档没有 source_key，首次同步时需要认领，避免被当成新文件重复入库。
    若历史内容哈希与当前文件一致，同时升级为新的内容哈希，后续直接走跳过分支。
    """
    from sqlalchemy import select

    with session_scope() as session:
        document = session.scalar(
            select(Document).where(
                Document.industry == industry,
                Document.source_key.is_(None),
                Document.uri == uri,
            )
        )
        if document is None:
            return None
        document.source_key = source_key
        if content_hash:
            document.content_hash = content_hash
        return {"id": document.id, "external_id": document.external_id, "content_hash": document.content_hash}


def delete_document_by_source(source_key: str, industry: str) -> dict | None:
    """删除文档及其分块，返回被删除文档的向量标识所需信息。"""
    from sqlalchemy import delete, select

    with session_scope() as session:
        document = session.scalar(
            select(Document).where(Document.source_key == source_key, Document.industry == industry)
        )
        if document is None:
            return None
        payload = {"id": document.id, "external_id": document.external_id}
        session.execute(delete(Chunk).where(Chunk.doc_id == document.id))
        session.delete(document)
        return payload


def delete_industry_documents(industry: str) -> int:
    """全量重建前清空行业文档与分块，返回删除的文档数。"""
    from sqlalchemy import delete, select

    with session_scope() as session:
        doc_ids = session.scalars(select(Document.id).where(Document.industry == industry)).all()
        if doc_ids:
            session.execute(delete(Chunk).where(Chunk.doc_id.in_(doc_ids)))
            session.execute(delete(Document).where(Document.id.in_(doc_ids)))
        return len(doc_ids)
