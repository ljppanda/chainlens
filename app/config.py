"""全局配置：所有外部依赖都通过环境变量切换，方便本地轻量模式与完整部署模式共存。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "ChainLens"
    environment: str = "dev"  # dev | staging | prod
    log_level: str = "INFO"
    cors_origins: str = "*"  # 逗号分隔；生产应显式配置

    # 限流（Redis 不可用时自动退化为进程内计数）
    rate_limit_enabled: bool = True
    rate_limit_ask_per_minute: int = 20
    rate_limit_login_per_minute: int = 10
    rate_limit_register_per_hour: int = 10

    metrics_enabled: bool = True

    # ---------- 行业知识包 ----------
    # 一个行业 = 一套本体 + 种子实体 + 语料 + 评测集（industries/<industry>/）。
    # 这里只是默认行业；请求头 X-Industry 可在运行时切换，图与向量库按 namespace 隔离。
    industry: str = "lithium"
    industry_namespace: str = ""  # 显式设置则所有行业共用该命名空间（测试/共享库）

    # LLM（任意 OpenAI 兼容服务）
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.1
    # 成本账本单价（美元 / 百万 token），按实际服务商价格配置；默认 0 表示只统计 token
    llm_input_price_per_million: float = 0.0
    llm_output_price_per_million: float = 0.0

    # Embedding（建议 bge-m3）
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_api_key: str = ""
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    embedding_price_per_million: float = 0.0

    # 图存储：networkx | neo4j
    graph_backend: str = "networkx"
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "chainlens123"

    # 向量存储：chroma | milvus
    vector_backend: str = "chroma"
    chroma_dir: str = "./.data/chroma"
    milvus_uri: str = "http://localhost:19530"
    milvus_collection: str = "chainlens_chunks"

    # Redis 留空则使用进程内缓存
    redis_url: str = ""

    # 业务库：默认 sqlite，生产切 MySQL
    database_url: str = "sqlite:///./.data/chainlens.db"

    ontology_path: str = "industries/lithium/ontology.ttl"
    seed_path: str = "industries/lithium/entities.json"

    cache_threshold: float = 0.92

    # ---------- 知识库定时同步 ----------
    # 扫描行业包 documents/ 与 watch 目录（<watch_dir>/<industry>/*.md），
    # 按内容哈希做增量更新；watch 目录可挂载外部数据落盘目录。
    knowledge_watch_dir: str = "./data/inbox"
    knowledge_refresh_interval_seconds: int = 3600
    knowledge_full_rebuild_hours: int = 24  # 0 表示只做增量，不自动全量重建

    # ---------- 认证与权限 ----------
    jwt_secret: str = "dev-only-change-me-0123456789abcdef"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    refresh_token_days: int = 7
    allow_registration: bool = True
    admin_username: str = "admin"
    admin_password: str = "admin12345"
    password_min_length: int = 8

    def namespace_for(self, industry: str) -> str:
        """指定行业的图/向量库命名空间，只保留 ASCII 字母、数字与 -_。

        Milvus/Chroma 的集合名与 Neo4j 属性值不接受中文等字符，因此统一归一化；
        例如 Photovoltaic 与 photovoltaic 会落到同一个命名空间。
        `INDUSTRY_NAMESPACE` 显式设置时优先使用，用于测试或所有行业共享一套库。
        """
        value = (self.industry_namespace or industry or "default").strip().lower()
        cleaned = "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "-" for ch in value)
        cleaned = "-".join(part for part in cleaned.split("-") if part)
        return cleaned or "default"

    @property
    def namespace(self) -> str:
        return self.namespace_for(self.industry)

    def vector_collection_for(self, namespace: str) -> str:
        """不同行业使用不同 collection，避免跨行业检索串味。"""
        return f"{self.milvus_collection}_{namespace}"

    @property
    def vector_collection(self) -> str:
        return self.vector_collection_for(self.namespace)


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()
