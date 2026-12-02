# 运维手册（Runbook）

## 1. 部署拓扑

```
            ┌────────────┐
  客户端 ───▶│  Nginx/LB  │───▶ app (uvicorn, N 实例)
            └────────────┘         │
                                   ├─ MySQL      业务库 / 审计 / 评测
                                   ├─ Neo4j      实体关系图
                                   ├─ Milvus     文档向量
                                   └─ Redis      语义缓存 / 限流
```

- 应用无状态，可水平扩展；会话与限流状态在 Redis，因此多实例必须共享同一个 Redis。
- 向量库与图库为有状态服务，扩容与备份按各自的运维规范执行。

## 2. 启动与迁移

```bash
# 首次部署（空库）
alembic upgrade head
uvicorn app.api.main:app --host 0.0.0.0 --port 8000

# 已有库（历史版本由 create_all 创建）
alembic stamp head
```

Docker 镜像的入口命令已经包含 `alembic upgrade head`，无需手工执行。

## 3. 行业切换与知识包

```bash
# 查看当前行业
curl http://localhost:8000/health   # 返回 industry.name / label

# 新增行业骨架 → 补本体/实体/语料 → 入库
python scripts/new_industry.py semiconductor --label "半导体"
python scripts/ingest_seed.py --industry semiconductor
```

- 切换行业只改 `.env` 的 `INDUSTRY`（必要时加 `INDUSTRY_NAMESPACE`），重启 app 生效；
- 图按 `(name, industry)` 存储，向量按 `chainlens_chunks_<namespace>` 分集合，互不影响；
- 历史数据（无 `industry` 属性）用 `python scripts/backfill_industry.py --industry lithium` 打标；
- 详细数据来源与成本边界见 [`industry-packs.md`](industry-packs.md)。

## 4. 数据库变更流程

1. 修改 `app/store/mysql.py` 或 `app/auth/models.py`；
2. `alembic revision --autogenerate -m "描述"`；
3. 人工 review 生成的脚本（尤其是删列、改类型）；
4. 在测试库执行 `alembic upgrade head`，跑 `pytest`；
5. 合并后由发布流程执行升级。回滚使用 `alembic downgrade -1`。

## 5. 健康检查与监控

| 端点 | 用途 | 说明 |
|---|---|---|
| `/healthz` | 存活探针 | 仅检查进程 |
| `/readyz` | 就绪探针 | 数据库为关键依赖，图/向量/缓存失败只标记 degraded |
| `/metrics` | Prometheus 抓取 | HTTP、LLM、限流、降级指标 |

关键指标与建议告警：

- `chainlens_http_requests_total{status="5xx"}` 5 分钟增长率 > 1%；
- `chainlens_http_request_duration_seconds` P95 > 30s；
- `chainlens_llm_requests_total{status="error"}` 连续 3 分钟 > 0；
- `chainlens_rate_limit_blocked_total` 突增（可能是攻击或配额不足）；
- `chainlens_retrieval_degraded_total` > 0（图库/向量库异常）。

## 6. 故障处理

| 现象 | 排查 | 处置 |
|---|---|---|
| `/readyz` 503 | MySQL 连接、账号权限、连接池耗尽 | 恢复数据库；应用会自动重连 |
| 回答缺少图谱关系 | `chainlens_retrieval_degraded_total`、Neo4j 日志 | 图库恢复后自动回到混合检索，无需重启 |
| 召回为空 | Milvus 健康、collection 是否存在、embedding key 是否有效 | 重新执行 `scripts/ingest_seed.py` |
| 大量 429 | 查看限流指标与来源 IP | 调整 `RATE_LIMIT_*`，或在网关层加白名单 |
| 启动失败且提示不安全配置 | `ENVIRONMENT=prod` 校验 | 替换 JWT_SECRET / ADMIN_PASSWORD / 关闭注册 |

## 7. 备份与恢复

```bash
# MySQL
docker exec chainlens-mysql mysqldump -uroot -proot123 chainlens > backup.sql

# Neo4j（社区版需停机或使用 dump）
docker exec chainlens-neo4j neo4j-admin database dump neo4j --to-path=/data/backup

# Milvus：备份 MinIO 数据卷 + etcd 元数据
docker run --rm -v chainlens_milvus-data:/data -v "$PWD:/backup" alpine \
  tar czf /backup/milvus-data.tgz -C /data .
```

恢复后执行 `alembic current` 确认 schema 版本，再启动应用。

## 8. 容量与性能

- LLM 调用是主要延迟来源（单次问答 4 次模型调用），优先做语义缓存与并发限流；
- 图谱 2 跳子图默认上限 30 个节点，避免超级节点导致上下文爆炸；
- Milvus 使用 `Strong` 一致性保证写后即查，数据量上来后可改为 `Bounded` 并接受秒级延迟；
- 单进程内存向量库仅用于本地开发，生产必须使用 Milvus / Chroma 服务端模式。
