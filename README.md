# ChainLens

> Ontology 驱动的产业链多 Agent 情报分析平台。
> 输入一个自然语言问题，自动完成 **查询规划 → 图谱多跳检索 → 文档证据召回 → 多 Agent 交叉验证 → 带引用溯源的报告**。

![tests](https://img.shields.io/badge/tests-21%20passed-brightgreen)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![stack](https://img.shields.io/badge/stack-FastAPI%20%7C%20LangGraph%20%7C%20Neo4j%20%7C%20Milvus%20%7C%20MySQL-orange)

项目围绕一个明确的技术命题构建：

> **纯向量 RAG 无法回答多跳产业链问题；本体（Ontology）应该同时约束抽取、建图和查询，而不是停留在文档里。**

---

## 1. 为什么不是普通 RAG

| 普通 RAG | ChainLens |
|---|---|
| 文档切片 → 向量 → 拼接上下文 | 本体约束抽取 → 实体对齐 → 图谱 + 向量双通道 |
| 只能回答"文档里写了什么" | 能回答"谁供应谁、传导路径是什么、影响哪些公司" |
| 关系靠模型自由发挥 | 关系类型由 OWL 本体白名单约束，写入前校验 domain/range |
| 单次检索、单 Agent | Planner / GraphScout / DocScout / Analyst / Critic / Writer 协作 |
| 没有评测 | 三组消融 + 证据召回 + 引用有效性 + LLM-as-judge + 延迟 |

一个典型问题：

> 碳酸锂价格下跌会通过哪些环节影响赣锋锂业和宁德时代？

系统会识别出 `碳酸锂 / 赣锋锂业 / 宁德时代`，从图谱取出 `赣锋锂业 → 容百科技 → 宁德时代` 的传导路径，同时召回文档中关于锂价与成本压力的段落，最后由 Critic 检查"上游利润受压、中下游成本缓解"这一相反方向是否被讲清楚。

---

## 2. 核心能力

| 能力 | 实现 | 可验证方式 |
|---|---|---|
| 本体约束抽取 | `industries/<industry>/ontology.ttl` + `shapes.ttl`，LLM 只能输出白名单类型 | 入库统计 `entities_dropped / relations_dropped` |
| 行业可插拔 | 本体 + 种子实体 + 语料 + 评测集打成行业包，`INDUSTRY` 一键切换 | 内置锂电 / 光伏两个包，代码零改动 |
| 图谱多跳 | Neo4j `MATCH p=(s)-[*1..2]-(t)`，NetworkX BFS 等价实现 | `/api/graph` 返回节点与边 |
| 混合检索 | 实体链接 + 2 跳子图 + 向量召回 + 图感知重排 | 三组消融（见第 6 节） |
| 多 Agent 编排 | LangGraph 状态图：并行检索、critic 循环、条件边 | SSE 逐节点推送 |
| 权限体系 | User / Role / Permission + JWT + 审计 | 27 个单元测试 + 冒烟脚本 |
| 可观测性 | JSON 日志 + X-Request-ID + Prometheus 指标 | `/metrics`、`/readyz` |
| 稳定性 | 限流、图/向量故障降级、生产配置校验 | 降级指标 `chainlens_retrieval_degraded_total` |
| 交付 | Alembic 迁移、多阶段镜像、GitHub Actions | `docker compose up -d --build` |

---

## 3. 架构

```
┌────────────────────────── 接入层 ──────────────────────────┐
│ 文档解析(PDF/HTML/Docx) │ 爬虫 │ 结构化导入 │ 人工录入        │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌──────────────────── 知识构建流水线 ────────────────────────┐
│ Ontology(OWL/SHACL)                                        │
│   → LLM 受约束抽取(实体/关系/事件)                          │
│   → 本体校验(类型白名单 + domain/range + 子类闭包)          │
│   → 入图(Neo4j) + 切片入向量库(Chroma/Milvus) + 落库(MySQL)  │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌──────────────────── 混合检索层 ────────────────────────────┐
│ 实体链接 │ 图 k-hop 子图 │ 向量召回 │ 图感知重排             │
│ Redis：语义缓存 / 分布式限流                                │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌────────────────── LangGraph 多 Agent 编排 ─────────────────┐
│ Planner ─┬→ GraphScout ─┐                                  │
│          └→ DocScout   ─┴→ Analyst → Critic ─┬→ Writer      │
│                                               └→ Planner(重规划)│
│ checkpointer 支持会话恢复 / SSE 逐节点流式输出               │
└───────────────────────────┬────────────────────────────────┘
                            ▼
┌──────────────────── 服务与可观测 ──────────────────────────┐
│ FastAPI │ RBAC │ 限流 │ JSON 日志 │ Prometheus │ 健康探针   │
│ MySQL(业务/审计/评测) │ Alembic 迁移 │ Docker 多阶段镜像      │
└────────────────────────────────────────────────────────────┘
```

---

## 4. 技术栈

| 组件 | 职责 | 备注 |
|---|---|---|
| **LangGraph** | 多 Agent 状态图、并行分支、条件边、checkpoint | 核心编排 |
| **Neo4j** | 实体关系、多跳子图 | 本地可用 NetworkX 替代 |
| **Milvus / Chroma** | 文档 chunk 向量 | Chroma 本地开发，Milvus 演示/生产 |
| **MySQL** | 文档元数据、审计、评测集 | 本地可用 SQLite 替代 |
| **Redis** | 语义缓存、限流 | 留空则用进程内实现 |
| **OWL / SHACL / rdflib** | 本体定义、抽取约束、schema 校验 | 差异化核心 |
| **通义 text-embedding-v3** | 中文 embedding（1024 维） | 任意 OpenAI 兼容服务可替换 |
| **DeepSeek** | 规划、分析、评审、写作 | 任意 OpenAI 兼容服务可替换 |
| **FastAPI + SSE** | 流式 API | 前端可接 Next.js/Vue |
| **JWT + PBKDF2** | 认证与 RBAC | 与 Django auth 同构，不引入重依赖 |
| **Alembic** | 数据库版本化迁移 | 镜像启动自动升级 |
| **Ruff + pytest + GH Actions** | 代码质量与回归 | CI 含镜像构建 |

---

## 5. 关键设计

### 5.1 本体的三个用途

1. **约束抽取**：`Ontology.extraction_schema()` 把类与关系编译成 JSON Schema，模型只能输出白名单类型。
2. **约束建图**：`validate_relation()` 校验 domain / range，并支持 `rdfs:subClassOf` 传递闭包（`Material ⊑ Product`）。
3. **约束查询与推理**：关系类型白名单防止 Cypher 注入式乱查；`upstreamOf` 声明为传递关系，可做多跳推导。

### 5.2 多 Agent 拓扑

```
START → planner ─┬→ graph_scout ─┐
                 └→ doc_scout   ─┴→ analyst → critic ─┬→ writer → END
                                                      └→ planner（最多 2 轮）
```

- 两个检索分支**并行**，状态用 `operator.add` reducer 合并；
- `critic` 输出结构化阻断信号，证据不足时回到 `planner` 重写子问题；
- 每轮 `planner` 会带上上一轮 critique，避免原地打转；
- `planner` 同时使用**图谱名称匹配 + LLM 实体抽取**，避免问题里明确出现的实体被漏掉；
- `MemorySaver` 支持同 `thread_id` 续跑，后续可替换为 Redis checkpointer。

### 5.3 混合检索与降级

- **实体链接**：先在图谱中做名称匹配，未命中再用 LLM 抽取并回图确认；
- **图检索**：从种子实体 BFS 2 跳，返回节点 + 边 + 证据句 + 置信度；
- **向量检索**：text-embedding-v3 召回文档 chunk；
- **图感知重排**：提到图谱实体的文档加权，缓解语义漂移；
- **降级策略**：
  - 向量库为空或 embedding 不可用 → 内置语料关键词召回；
  - 图库连接失败 → 返回空图证据并在响应中标记 `degraded=["graph"]`，问答继续；
  - 所有降级都会打日志并累加 `chainlens_retrieval_degraded_total`。

### 5.4 行业知识包（换行业不重构）

行业差异被收敛到 `industries/<industry>/`：本体、种子实体、语料、评测集四件套。
代码只读包，不写死任何行业。

| 换行业时 | 处理 |
|---|---|
| 抽取、检索、Agent、权限、可观测性 | **零改动** |
| 本体 | 多数可复用通用供应链词汇；出现新概念才扩展（光伏包新增了 `Equipment` / `usesEquipment`） |
| 种子实体、语料、评测集 | 必须换成新行业（数据工作，不是代码工作） |
| 存储隔离 | 图节点主键 `(name, industry)`；向量集合 `chainlens_chunks_<namespace>` |

内置 `lithium` 与 `photovoltaic` 两个包：光伏包只新增了 1 个类、1 个关系、61 个实体、
1 篇语料和 4 题评测集，`INDUSTRY=photovoltaic` 即可问答。
完整说明（数据从哪来、迁移、成本边界）见 [`docs/industry-packs.md`](docs/industry-packs.md)。

### 5.5 权限模型（Django auth 语义）

```
User ──< user_roles >── Role ──< role_permissions >── Permission
  │
  └── AuditLog（登录、失败登录、注册、改密、入库、问答、管理操作）
```

| 角色 | 权限 |
|---|---|
| `admin` | 全部权限（superuser） |
| `analyst` | `chat:ask`、`graph:read`、`ingest:write` |
| `viewer` | `chat:ask`、`graph:read`（注册默认） |

| 权限码 | 保护接口 |
|---|---|
| `chat:ask` | `/api/ask`、`/api/ask/sync` |
| `graph:read` | `/api/graph`、`/api/entities` |
| `ingest:write` | `/api/ingest` |
| `admin:user` | 用户与角色管理 |
| `admin:audit` | 审计日志 |

实现要点：

- 密码：PBKDF2-SHA256，60 万次迭代，格式与 Django 一致（`pbkdf2_sha256$iterations$salt$hash`）；
- 密码策略：长度 ≥ 8、字母数字混合、弱口令黑名单，支持用户自助改密；
- JWT：access 60 分钟 + refresh 7 天，HS256；
- 接口级鉴权：`Depends(require_permissions("ingest:write"))`，superuser 直接放行；
- 初始化：启动时幂等创建权限、角色和默认管理员；
- 审计：登录成功/失败、注册、改密、入库、问答、角色分配、禁用用户全部落库。

### 5.6 可观测性与限流

- 每个请求生成或透传 `X-Request-ID`，日志、审计、错误响应可串联；
- 访问日志为单行 JSON，`password/token/secret/api_key` 自动脱敏；
- Prometheus 指标：
  - `chainlens_http_requests_total` / `..._duration_seconds`
  - `chainlens_llm_requests_total` / `..._duration_seconds` / `chainlens_llm_tokens_total`
  - `chainlens_rate_limit_blocked_total`
  - `chainlens_retrieval_degraded_total`
- 限流：登录/注册按 IP，问答/入库按用户；Redis 固定窗口，Redis 故障自动退化为进程内计数并返回 `429 + Retry-After`。

### 5.7 数据一致性

- **Neo4j**：`MERGE ... ON CREATE SET n.type`，避免重复入库时把种子实体类型覆盖成抽取类型；
- **Milvus**：写入后 `flush` + `consistency_level="Strong"`，保证"写后即查"；
- **MySQL**：审计写入失败不影响主流程，但会记日志；
- **迁移**：schema 由 Alembic 管理，生产启动不执行 `create_all`。

### 5.8 评测方法

`scripts/evaluate.py` 对同一批问题跑三种检索模式，统一用 DeepSeek 打分：

- **混合检索**：图 + 向量 + 重排；
- **仅向量**：关闭实体链接与图检索，等价于普通 RAG；
- **仅图谱**：只给图关系，不给原文。

指标包括证据召回、上下文精确率、实体召回、答案实体覆盖、引用有效性、Faithfulness / Relevance / Correctness、平均与 P95 延迟。

---

## 6. 评测结果

数据：`industries/lithium` 行业包，8 题 golden set（1-hop / multi-hop / 3-hop / 政策 / 竞争），锂电语料 6 个 chunk + 2 个干扰文档，`DeepSeek-chat` judge。

| 模式 | 证据召回 | 实体召回 | 答案实体覆盖 | 引用有效性 | Faithfulness | Relevance | Correctness | 平均延迟 | P95 |
|---|---|---|---|---|---|---|---|---|---|
| **混合检索** | 1.000 | 0.543 | **1.000** | **1.000** | **0.875** | **0.925** | **0.900** | **16.4 s** | **22.4 s** |
| 仅向量 | 1.000 | 0.647 | 0.958 | 1.000 | 0.856 | 0.787 | 0.744 | 17.6 s | 30.5 s |
| 仅图谱 | 0.000 | 0.585 | 0.964 | 0.000 | 0.763 | 0.850 | 0.787 | 20.3 s | 50.9 s |

结论：

- **混合检索相比纯向量，Correctness 提升 15.6 个百分点（0.744 → 0.900），Relevance 提升 13.8 个百分点**，多跳链条被讲全的比例达到 100%；
- 仅图谱缺少原文出处，引用有效性必然为 0，Faithfulness 也最低，说明"图负责关系、文档负责事实"缺一不可；
- 混合检索平均延迟反而略低（P95 低 8.1 s），因为图谱命中后规划更聚焦、重试更少；
- 实体召回由规划器单次 LLM 输出决定，存在采样波动，不作为方法优劣结论。

完整报告与逐题明细见 [`docs/eval_report.md`](docs/eval_report.md)。

行业包切换后的效果也有独立验证：光伏包 4 题 hybrid 评测为
Faithfulness **0.912** / Relevance **0.912** / Correctness **0.887**，平均延迟 13.1 s，
报告见 [`docs/eval_report_photovoltaic.md`](docs/eval_report_photovoltaic.md)。

复现：

```bash
python scripts/evaluate.py --modes hybrid,vector_only,graph_only
# 只测检索指标、不调用 judge：
python scripts/evaluate.py --modes hybrid --no-judge
# 评测另一个行业（结果写到 data/eval/results/<industry>/，报告写到 docs/eval_report_<industry>.md）：
python scripts/evaluate.py --industry photovoltaic --modes hybrid
```

> 样本量较小，数字用于验证链路与消融方向，不代表生产效果。

---

## 7. 快速开始

### 7.1 Docker 一键启动（推荐）

```bash
cp .env.example .env        # Windows: copy .env.example .env
# 填入 LLM_API_KEY / EMBEDDING_API_KEY

docker compose up -d --build
docker compose ps           # mysql/redis/neo4j/milvus/etcd/minio/app 均应为 healthy
```

启动后：

- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/healthz>、<http://localhost:8000/readyz>
- 指标：<http://localhost:8000/metrics>
- Neo4j Browser：<http://localhost:7474>（neo4j / chainlens123）
- MinIO Console：<http://localhost:9001>（minioadmin / minioadmin）

首次启动会自动执行 Alembic 迁移并初始化 RBAC，默认管理员为 `admin / admin12345`（`.env` 可改）。

> - MySQL 映射在 **3307**，避免与本机 3306 冲突；
> - MinIO 官方镜像已下架，compose 使用社区镜像 `pgsty/minio`；
> - 首次拉镜像约 2GB，Neo4j / Milvus 首次启动需要 30~90 秒。

导入示例语料（会消耗 embedding token，默认锂电行业）：

```bash
docker compose exec app python scripts/ingest_seed.py --industry lithium
docker compose exec app python scripts/ingest_seed.py --industry photovoltaic
```

切换行业只需改 `.env` 的 `INDUSTRY` 后重启 app：

```bash
# .env
INDUSTRY=photovoltaic
```

图谱按 `(name, industry)` 隔离，向量集合按 `chainlens_chunks_<namespace>` 隔离，两个行业可在同一套
MySQL / Neo4j / Milvus 中共存。新增行业见 [`docs/industry-packs.md`](docs/industry-packs.md)。

全栈冒烟测试：

```bash
python scripts/smoke_test.py
# MySQL OK / Redis OK / Neo4j OK / Milvus OK / RBAC OK
```

### 7.2 本地轻量模式（无需 Docker）

默认使用 **NetworkX + Chroma + SQLite + 进程内缓存**。

```bash
python -m venv .venv
.venv\Scripts\activate           # macOS/Linux: source .venv/bin/activate

pip install -e ".[dev,chroma]"
cp .env.example .env             # 编辑 key
uvicorn app.api.main:app --reload --port 8000
```

> Python 建议 3.11 / 3.12；3.13+ 部分向量库依赖可能尚未适配。
> 若未安装 `chromadb` 或 Milvus 不可用，系统会自动降级，仍可跑通图检索与关键词降级。

### 7.3 数据库迁移

```bash
alembic upgrade head     # 空库初始化
alembic stamp head       # 已有库（历史版本由 create_all 创建）
alembic revision --autogenerate -m "描述"
```

Docker 镜像入口已包含 `alembic upgrade head`，无需手工执行。

---

## 8. API

```bash
# 登录（表单），拿 access token
TOKEN=$(curl -s -X POST http://localhost:8000/api/auth/login \
  -d "username=admin&password=admin12345" \
  | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")

# 同步问答（需要 chat:ask）
curl -X POST http://localhost:8000/api/ask/sync \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"question": "碳酸锂价格下跌会通过哪些环节影响宁德时代和赣锋锂业？"}'

# 流式问答（SSE，按 Agent 节点推送）
curl -N -X POST http://localhost:8000/api/ask \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"question": "从赣锋锂业到特斯拉的产业链路径是什么？"}'

# 知识入库（需要 ingest:write，viewer 会 403）
curl -X POST http://localhost:8000/api/ingest \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"title":"某公司公告","source":"manual","text":"……至少 20 字……"}'

# 图谱子图（需要 graph:read）
curl "http://localhost:8000/api/graph?names=宁德时代,赣锋锂业&hops=2" \
  -H "Authorization: Bearer $TOKEN"
```

认证与权限接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/register` | 注册，默认 `viewer` |
| POST | `/api/auth/login` | 表单登录，返回 access + refresh |
| POST | `/api/auth/refresh` | 刷新 access token |
| GET | `/api/auth/me` | 当前用户、角色、权限 |
| POST | `/api/auth/password` | 修改密码 |
| GET | `/api/admin/users` | 用户列表 |
| POST | `/api/admin/users/{id}/roles` | 分配角色 |
| PATCH | `/api/admin/users/{id}` | 启用/禁用 |
| GET/POST | `/api/admin/roles` | 角色列表 / 新建角色 |
| GET | `/api/admin/permissions` | 权限列表 |
| GET | `/api/admin/audit` | 审计日志 |

运维接口：`/healthz`（存活）、`/readyz`（就绪）、`/metrics`（Prometheus）。

> Swagger 页面右上角 **Authorize** 可以直接用账号密码登录，后续接口自动带 token。

---

## 9. 工程化

### 9.1 测试

```bash
pytest -q          # 27 passed
```

覆盖：本体校验与行业扩展、行业包隔离、Agent 流程、RBAC（注册/登录/403/refresh/禁用）、密码策略与改密、限流、请求 ID、安全响应头、就绪探针、指标端点、评测指标函数。

### 9.2 CI

`.github/workflows/ci.yml`：

1. `ruff check .` + `ruff format --check .`
2. `pytest -q`
3. `docker build -t chainlens:ci .`

### 9.3 镜像

- 多阶段构建，运行时不含编译工具链；
- 非 root 用户（uid 10001）；
- 内置 `HEALTHCHECK`；
- 启动先 `alembic upgrade head`，再拉起 uvicorn。

### 9.4 安全

- `ENVIRONMENT=prod` 时校验 `JWT_SECRET`、`ADMIN_PASSWORD`、注册开关，不安全直接拒绝启动；
- 安全响应头：`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`，prod 追加 HSTS；
- 详细清单见 [`SECURITY.md`](SECURITY.md)，运维手册见 [`docs/runbook.md`](docs/runbook.md)。

---

## 10. 目录结构

```
chainlens/
├─ app/
│  ├─ config.py              # 环境变量与路径
│  ├─ llm.py                 # OpenAI 兼容 chat / embedding + 指标
│  ├─ observability.py       # JSON 日志、request_id、脱敏
│  ├─ metrics.py             # Prometheus 指标注册表
│  ├─ ratelimit.py           # Redis / 内存限流
│  ├─ auth/                  # RBAC：用户/角色/权限/审计 + JWT
│  ├─ industry.py            # 行业包解析（本体/种子/语料/评测集）
│  ├─ ontology/loader.py     # OWL 解析、校验、抽取 schema
│  ├─ store/
│  │  ├─ graph.py            # GraphStore: NetworkX / Neo4j
│  │  ├─ vector.py           # VectorStore: Chroma / Milvus
│  │  ├─ cache.py            # 语义缓存: Redis / 内存
│  │  └─ mysql.py            # SQLAlchemy 模型（SQLite/MySQL）
│  ├─ ingest/pipeline.py     # 抽取 → 校验 → 入图/入向量库/落库
│  ├─ retrieval/hybrid.py    # 实体链接 + 图 + 向量 + 重排 + 降级
│  ├─ agents/
│  │  ├─ state.py            # AgentState
│  │  └─ graph.py            # LangGraph 编排与节点
│  └─ api/main.py            # FastAPI + SSE + 中间件 + 运维端点
├─ industries/               # 行业知识包：本体 + 种子实体 + 语料 + 评测集
│  ├─ lithium/               # 锂电（默认）
│  └─ photovoltaic/          # 光伏
├─ data/
│  └─ eval/results/          # 按行业存放的评测结果
├─ migrations/               # Alembic
├─ scripts/                  # ingest / new_industry / backfill / evaluate / smoke_test / ask
├─ tests/                    # 27 个单元测试
├─ docs/                     # 评测报告、路线图、运维手册
├─ Dockerfile
├─ docker-compose.yml
└─ .github/workflows/ci.yml
```

---

## 11. 已知限制与路线

- 示例语料规模较小（锂电 119 节点 / 176 边，光伏 68 节点 / 121 边），评测为演示规模，需扩到 30~50 题并人工复核；
- 实体主键目前是 `(name, industry)`，同一行业内跨类型同名实体会被合并，生产建议改为稳定实体 ID（股票代码 / 统一社会信用代码）；
- RBAC 为单租户模型，未做组织隔离与行级数据权限；
- JWT 无状态，暂不支持单 token 吊销；
- 语义缓存为线性扫描演示实现，生产可换 RediSearch KNN；
- 前端（图谱可视化 + 引用跳转）尚未开始。

完整计划见 [`docs/roadmap.md`](docs/roadmap.md)。

---

## 12. 简历写法（数字均已可复现）

> **产业链多 Agent 情报分析平台**（Python / FastAPI / LangGraph / Neo4j / Milvus / MySQL）
>
> - 设计 OWL + SHACL 本体驱动的抽取-建图-检索链路，关系类型白名单 + domain/range 校验，抽取结果 0 条非法关系入库；
> - 将本体、种子实体、语料、评测集抽象为可插拔"行业知识包"，内置锂电 / 光伏两套，`INDUSTRY` 一键切换，图按 `(name, industry)`、向量按集合后缀隔离，新增行业零代码改动；
> - 基于 LangGraph 实现 6 Agent 编排（并行图/文检索、critic 循环、SSE 流式），8 题评测中混合检索相比纯向量 **Correctness 0.744 → 0.900、Relevance 0.787 → 0.925**；
> - 实现 JWT + RBAC 权限体系（5 权限点 / 3 角色 / 审计日志）与 Redis 分布式限流，配套结构化日志、Prometheus 指标和就绪探针；
> - 用 Alembic 管理数据库迁移，交付多阶段非 root 镜像与 GitHub Actions CI（lint + test + image build）。

> 示例语料仅用于技术演示，不构成投资建议。
