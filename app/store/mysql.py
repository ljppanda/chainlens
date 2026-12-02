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
    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(_PK, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text, default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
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


def save_agent_run(thread_id: str, question: str, answer: str, latency_ms: int) -> None:
    with session_scope() as session:
        session.add(
            AgentRun(
                thread_id=thread_id,
                question=question,
                answer=answer,
                latency_ms=latency_ms,
            )
        )
