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

    # LLM（任意 OpenAI 兼容服务）
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.1

    # Embedding（建议 bge-m3）
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_api_key: str = ""
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024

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

    ontology_path: str = "ontology/industry.ttl"
    seed_path: str = "data/seed/entities.json"

    cache_threshold: float = 0.92

    # ---------- 认证与权限 ----------
    jwt_secret: str = "dev-only-change-me-0123456789abcdef"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    refresh_token_days: int = 7
    allow_registration: bool = True
    admin_username: str = "admin"
    admin_password: str = "admin12345"
    password_min_length: int = 8


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()
