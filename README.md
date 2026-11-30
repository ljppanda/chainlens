# ChainLens

> Ontology 驱动的产业链多 Agent 情报分析平台。
> 输入一个自然语言问题，自动完成 **查询规划 → 图多跳检索 → 文档证据召回 → 多 Agent 交叉验证 → 带引用溯源的报告**。

这个项目不是为了"用上某个框架"，而是围绕一个明确的技术命题构建：

> **纯向量 RAG 无法回答多跳产业链问题；本体（Ontology）应该同时约束抽取、建图和查询，而不是停留在文档里。**

---

## 1. 为什么不是普通 RAG

| 普通 RAG | ChainLens |
|---|---|
| 文档切片 → 向量 → 拼接上下文 | 本体约束抽取 → 实体对齐 → 图谱 + 向量双通道 |
| 只能回答"文档里写了什么" | 能回答"谁供应谁、传导路径是什么、影响哪些公司" |
| 关系靠模型自由发挥 | 关系类型由 OWL 本体白名单约束，写入前校验 domain/range |
| 单次检索、单 Agent | Planner / GraphScout / DocScout / Analyst / Critic / Writer 协作 |
| 没有评测 | 图检索消融 + RAGAS + 引用准确率 + 成本/延迟 |

---

## 2. 架构

```
┌────────────────────────── 接入层 ──────────────────────────┐
│ 文档解析(PDF/HTML/Docx) │ 爬虫 │ 结构化导入 │ 人工录入        │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌──────────────────── 知识构建流水线 ────────────────────────┐
│ Ontology(OWL/SHACL)                                        │
│   → LLM 受约束抽取(实体/关系/事件)                          │
│   → 本体校验(类型白名单 + domain/range + 子类闭包)          │
│   → 入图(Neo4j) + 切片入向量库(Chroma/Milvus)               │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌──────────────────── 混合检索层 ────────────────────────────┐
│ 实体链接 │ 图 k-hop 子图 │ 向量召回 │ 图感知重排             │
│ Redis: 语义缓存 / 限流 / 会话                               │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌────────────────── LangGraph 多 Agent 编排 ─────────────────┐
│ Planner ─┬→ GraphScout ─┐                                  │
│          └→ DocScout   ─┴→ Analyst → Critic ─┬→ Writer      │
│                                               └→ Planner(重规划)│
│ checkpointer 支持会话恢复 / 流式输出                         │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌──────────────────── 服务与可观测 ──────────────────────────┐
│ FastAPI + SSE │ MySQL(业务/审计/评测) │ Langfuse │ Grafana   │
└────────────────────────────────────────────────────────────┘
```

---

## 3. 技术栈与职责

| 组件 | 职责 | 备注 |
|---|---|---|
| **LangGraph** | 多 Agent 状态图、并行分支、条件边、checkpoint | 核心编排 |
| **Neo4j** | 实体关系、多跳子图、路径查询 | 本地可用 NetworkX 替代 |
| **Milvus / Chroma** | 文档 chunk 向量、实体向量 | Chroma 本地开发，Milvus 演示/生产 |
| **MySQL** | 文档元数据、审计、评测集、成本账本 | 本地可用 SQLite 替代 |
| **Redis** | 语义缓存、会话、限流 | 留空则用进程内缓存 |
| **OWL / SHACL / rdflib** | 本体定义、抽取约束、schema 校验 | 差异化核心 |
| **bge-m3 + bge-reranker** | 中文 embedding 与重排 | 可选本地部署 |
| **FastAPI + SSE** | 流式 API | 前端可接 Next.js/Vue |
| **JWT + PBKDF2** | 认证与 RBAC | 与 Django auth 同构，不引入重依赖 |

---

## 4. 核心设计

### 4.1 本体的三个用途

1. **约束抽取**：`Ontology.extraction_schema()` 把类与关系编译成 JSON Schema，模型只能输出白名单类型。
2. **约束建图**：`validate_relation()` 校验 domain / range，并支持 `rdfs:subClassOf` 传递闭包（`Material ⊑ Product`）。
3. **约束查询与推理**：关系类型白名单防止 Cypher 注入式乱查；`upstreamOf` 声明为传递关系，可做多跳推导。

### 4.2 多 Agent 拓扑

```
START → planner ─┬→ graph_scout ─┐
                 └→ doc_scout   ─┴→ analyst → critic ─┬→ writer → END
                                                      └→ planner（最多 2 轮）
```

- 两个检索分支**并行**，状态用 `operator.add` reducer 合并；
- `critic` 输出结构化阻断信号，证据不足时回到 `planner` 重写子问题；
- 每轮 `planner` 会带上上一轮 critique，避免原地打转；
- `MemorySaver` 支持同 `thread_id` 续跑，后续可替换为 Redis checkpointer。

### 4.3 混合检索

- **实体链接**：先在图谱中做名称匹配，未命中再用 LLM 抽取并回图确认；
- **图检索**：从种子实体 BFS 2 跳，返回节点 + 边 + 证据句；
- **向量检索**：bge-m3 召回文档 chunk；
- **图感知重排**：提到图谱实体的文档加权，缓解语义漂移；
- **降级策略**：向量库为空或 embedding 不可用时，回退到内置语料关键词召回，保证 demo 可跑。

---

## 5. 目录结构

```
chainlens/
├─ app/
│  ├─ config.py              # 环境变量与路径
│  ├─ llm.py                 # OpenAI 兼容 chat / embedding
│  ├─ auth/                  # RBAC：用户/角色/权限/审计 + JWT
│  ├─ ontology/loader.py     # OWL 解析、校验、抽取 schema
│  ├─ store/
│  │  ├─ graph.py            # GraphStore: NetworkX / Neo4j
│  │  ├─ vector.py           # VectorStore: Chroma / Milvus
│  │  ├─ cache.py            # 语义缓存: Redis / 内存
│  │  └─ mysql.py            # SQLAlchemy 模型（SQLite/MySQL）
│  ├─ ingest/pipeline.py     # 抽取 → 校验 → 入图/入向量库
│  ├─ retrieval/hybrid.py    # 实体链接 + 图 + 向量 + 重排
│  ├─ agents/
│  │  ├─ state.py            # AgentState
│  │  └─ graph.py            # LangGraph 编排与节点
│  └─ api/main.py            # FastAPI + SSE
├─ ontology/
│  ├─ industry.ttl           # OWL 本体
│  └─ shapes.ttl             # SHACL 约束
├─ data/seed/                # 种子实体、示例语料
├─ scripts/                  # init.sql、语料导入
├─ docs/roadmap.md           # 6 周实施与评测计划
└─ docker-compose.yml        # MySQL/Redis/Neo4j/Milvus
```

---

## 6. 快速开始

### 6.1 轻量模式（无需 Docker）

适合先把链路跑通。默认使用 **NetworkX + Chroma + SQLite + 进程内缓存**。

```bash
cd chainlens
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
# source .venv/bin/activate

pip install -e ".[vector]"
cp .env.example .env    # Windows: copy .env.example .env
# 编辑 .env，填入 LLM_API_KEY 与 EMBEDDING_API_KEY
```

启动：

```bash
uvicorn app.api.main:app --reload --port 8000
```

打开 <http://localhost:8000/docs>。

导入示例语料（可选，会消耗 embedding token）：

```bash
python scripts/ingest_seed.py
```

> Python 建议 3.11 / 3.12；3.13+ 部分向量库依赖可能尚未适配。
> 若未安装 `chromadb` 或 Milvus 不可用，系统会自动降级为内存向量库（日志会提示），仍可跑通图检索与关键词降级。

### 6.2 完整模式（Docker）

```bash
docker compose up -d
docker compose ps        # 6 个服务都应为 healthy
```

> - MySQL 映射在 **3307**，避免与本机 3306 冲突；
> - MinIO 官方镜像已下架，compose 使用社区镜像 `pgsty/minio`；
> - 首次拉镜像约 2GB，Neo4j 首次启动需要 20~40 秒。

在 `.env` 中切换到完整栈（仓库里的 `.env` 已按此配置，只差 LLM key）：

```env
GRAPH_BACKEND=neo4j
VECTOR_BACKEND=milvus
REDIS_URL=redis://localhost:6379/0
DATABASE_URL=mysql+pymysql://chainlens:chainlens123@localhost:3307/chainlens?charset=utf8mb4
```

启动应用后跑一遍全栈冒烟测试：

```bash
python scripts/smoke_test.py
# MySQL OK / Redis OK / Neo4j OK / Milvus OK / RBAC OK
```

Neo4j Browser：<http://localhost:7474>（neo4j / chainlens123）
MinIO Console：<http://localhost:9001>（minioadmin / minioadmin）

> 若 `docker` 命令不在 PATH：Docker Desktop 默认安装在
> `%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin`，重启终端或手动加入 PATH。

---

## 7. API 示例

```bash
# 健康检查
curl http://localhost:8000/health

# 登录（表单），拿到 access token
TOKEN=$(curl -s -X POST http://localhost:8000/api/auth/login \
  -d "username=admin&password=admin12345" \
  | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")

# 注册普通用户（默认 viewer）
curl -X POST http://localhost:8000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username":"alice","password":"pass12345"}'

# 同步问答（需要 chat:ask）
curl -X POST http://localhost:8000/api/ask/sync \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"question": "碳酸锂价格下跌会通过哪些环节影响宁德时代和赣锋锂业？"}'

# 流式问答（SSE，按 Agent 节点推送）
curl -N -X POST http://localhost:8000/api/ask \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"question": "赣锋锂业在产业链中的位置和主要风险是什么？"}'

# 知识入库（需要 ingest:write，viewer 会 403）
curl -X POST http://localhost:8000/api/ingest \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"title":"某公司公告","source":"manual","text":"……至少 20 字……"}'

# 图谱子图（需要 graph:read）
curl "http://localhost:8000/api/graph?names=宁德时代,赣锋锂业&hops=2" \
  -H "Authorization: Bearer $TOKEN"
```

> Swagger 页面右上角 **Authorize** 可以直接用账号密码登录，后续接口自动带 token。

---

## 8. 权限架构（RBAC）

权限层按 Django `auth` 的语义实现：用户—角色—权限三级模型，超级用户绕过检查，所有敏感操作写审计日志。

```
User ──< user_roles >── Role ──< role_permissions >── Permission
  │
  └── AuditLog（登录、失败登录、注册、入库、问答、管理操作）
```

### 8.1 角色与权限

| 角色 | 权限 |
|---|---|
| `admin` | 全部权限（同时是 superuser） |
| `analyst` | `chat:ask`、`graph:read`、`ingest:write` |
| `viewer` | `chat:ask`、`graph:read`（注册后的默认角色） |

| 权限码 | 说明 | 保护的接口 |
|---|---|---|
| `chat:ask` | 发起问答 | `/api/ask`、`/api/ask/sync` |
| `graph:read` | 查看图谱 | `/api/graph`、`/api/entities` |
| `ingest:write` | 知识入库 | `/api/ingest` |
| `admin:user` | 用户与角色管理 | `/api/admin/users`、`/api/admin/roles` |
| `admin:audit` | 查看审计 | `/api/admin/audit` |

### 8.2 实现要点

- **密码哈希**：PBKDF2-SHA256，60 万次迭代，格式与 Django 一致（`pbkdf2_sha256$iterations$salt$hash`），仅用标准库；
- **JWT**：access token 60 分钟、refresh token 7 天，HS256；
- **依赖注入**：`Depends(require_permissions("ingest:write"))`，superuser 直接放行；
- **初始化**：应用启动时 `bootstrap_rbac()` 幂等创建权限、角色和默认管理员；
- **默认管理员**：由 `ADMIN_USERNAME` / `ADMIN_PASSWORD` 控制（默认 `admin` / `admin12345`，仅首次创建）；
- **审计**：登录成功/失败、注册、入库、问答、角色分配、禁用用户均落 `audit_logs`。

### 8.3 认证接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/register` | 注册，默认 `viewer` |
| POST | `/api/auth/login` | 表单登录，返回 access + refresh |
| POST | `/api/auth/refresh` | 刷新 access token |
| GET | `/api/auth/me` | 当前用户、角色、权限 |
| GET | `/api/admin/users` | 用户列表 |
| POST | `/api/admin/users/{id}/roles` | 分配角色 |
| PATCH | `/api/admin/users/{id}` | 启用/禁用 |
| GET/POST | `/api/admin/roles` | 角色列表 / 新建角色 |
| GET | `/api/admin/permissions` | 权限列表 |
| GET | `/api/admin/audit` | 审计日志 |

### 8.4 为什么没有直接换 Django

核心链路是 **SSE 长连接 + 异步 Agent 编排**，FastAPI 更贴合；Django 的优势主要在自带 Admin 与 ORM。这里保留了 Django 的权限语义与密码格式，后续如果需要现成后台，可以加一个共享 MySQL 的 Django IAM 服务，不影响 Agent 主链路。

> 生产部署务必修改 `JWT_SECRET`、`ADMIN_PASSWORD`，并关闭 `ALLOW_REGISTRATION`。

## 9. 评测计划

| 维度 | 指标 | 做法 |
|---|---|---|
| 检索 | Recall@5 / MRR | 50 题 golden set，标注证据 chunk |
| 生成 | Faithfulness / 引用准确率 | RAGAS + 人工抽检 |
| 消融 | 纯向量 vs +图 vs +critic | 固定问题集对比 |
| 系统 | P95 延迟 / 单次成本 / 缓存命中率 | 埋点 + 压测 |

起点评测集见 [`data/eval/golden_set.json`](data/eval/golden_set.json)（8 题，覆盖 1~3 跳、事件、政策、竞争）。

详见 [`docs/roadmap.md`](docs/roadmap.md)。

---

## 10. 简历写法（跑完评测后替换数字）

- 设计 **Ontology 驱动**的知识构建流水线，用 OWL/SHACL 约束 LLM 抽取，非法关系产出从 X% 降至 Y%，实体链接准确率 Z%。
- 基于 **LangGraph** 实现 6 个 Agent 的协作编排，支持并行检索、生成-批判循环与断点恢复，端到端任务成功率提升 X%。
- 构建 **图 + 向量** 双通道混合检索与图感知重排，多跳问题 Recall@5 从 X 提升至 Y，P95 延迟降低 Z%。
- 设计 **JWT + RBAC** 权限体系，用户/角色/权限三级模型 + 接口级鉴权 + 审计日志，支持 5 类权限点与 3 种内置角色。
- 引入 Redis **语义缓存**，重复问题 token 成本下降 X%，缓存命中率 Y%。

---

## 11. 已知限制

- 语义缓存为线性扫描实现，生产应换 RediSearch KNN 或向量库缓存集合；
- 引用编号 `[S1]` 按单轮证据重排，跨轮次可能需要稳定 ID；
- 实体对齐目前是"名称精确匹配 + LLM 兜底"，尚未做 embedding 聚类与同义词表；
- NetworkX 模式为单进程内存 + pickle 持久化，多 worker 下需切 Neo4j；
- 实体主键目前是 `name`，跨类型同名实体会被合并；生产建议改为 `(type, name)` 复合键或稳定实体 ID；
- RBAC 目前是单租户模型，未做组织/租户隔离与细粒度数据权限；
- 默认管理员与 JWT 密钥必须在部署前替换；
- 示例语料仅用于技术演示，不构成投资建议。
