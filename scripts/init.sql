-- ChainLens 业务库（MySQL 8.x）
-- 说明：应用启动时 SQLAlchemy 也会 create_all；此脚本供 docker-compose 首次初始化使用。

CREATE DATABASE IF NOT EXISTS chainlens DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE chainlens;

CREATE TABLE IF NOT EXISTS documents (
    id            BIGINT       NOT NULL AUTO_INCREMENT,
    external_id   VARCHAR(64)  NOT NULL,
    title         VARCHAR(255) NOT NULL DEFAULT '',
    source        VARCHAR(255) NOT NULL DEFAULT '',
    uri           VARCHAR(512) NOT NULL DEFAULT '',
    content_hash  VARCHAR(64)  NOT NULL DEFAULT '',
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_documents_external_id (external_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS chunks (
    id          BIGINT   NOT NULL AUTO_INCREMENT,
    doc_id      BIGINT   NOT NULL,
    ord         INT      NOT NULL DEFAULT 0,
    text        MEDIUMTEXT NOT NULL,
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_chunks_doc_id (doc_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS agent_runs (
    id          BIGINT   NOT NULL AUTO_INCREMENT,
    thread_id   VARCHAR(64)  NOT NULL DEFAULT '',
    question    TEXT     NOT NULL,
    answer      MEDIUMTEXT,
    latency_ms  INT      NOT NULL DEFAULT 0,
    tokens      INT      NOT NULL DEFAULT 0,
    cost        DECIMAL(10, 6) NOT NULL DEFAULT 0,
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_agent_runs_thread (thread_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS eval_cases (
    id             BIGINT   NOT NULL AUTO_INCREMENT,
    question       TEXT     NOT NULL,
    gold_answer    TEXT,
    gold_evidence  TEXT,
    tags           VARCHAR(255) NOT NULL DEFAULT '',
    created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS eval_runs (
    id           BIGINT   NOT NULL AUTO_INCREMENT,
    case_id      BIGINT   NOT NULL,
    answer       MEDIUMTEXT,
    faithfulness FLOAT    NOT NULL DEFAULT 0,
    relevance    FLOAT    NOT NULL DEFAULT 0,
    passed       TINYINT(1) NOT NULL DEFAULT 0,
    created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_eval_runs_case (case_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
