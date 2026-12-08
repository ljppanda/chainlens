# ChainLens

> Ontology 驱动的产业链多 Agent 情报分析平台。

输入一个自然语言问题，系统自动完成 **查询规划 → 实体链接 → 图谱多跳 → 文档召回 → 多 Agent 分析/评审 → 带引用报告**。

![tests](https://img.shields.io/badge/tests-60%20passed-brightgreen)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![stack](https://img.shields.io/badge/FastAPI-LangGraph%20%7C%20Neo4j%20%7C%20Milvus%20%7C%20MySQL-orange)

![ChainLens 控制台](docs/screenshot.png)

<sub>内置控制台：多轮会话、流式问答与对话记录，无需前端构建步骤</sub>

普通 RAG 只能回答“文档里写了什么”。ChainLens 把 OWL 本体同时用于 **抽取约束、建图校验、查询推理**，因此可以回答“谁供应谁、价格如何传导、影响哪些公司”。

一个典型问题：

> 碳酸锂价格下跌会通过哪些环节影响赣锋锂业和宁德时代？

系统会识别出 `碳酸锂 / 赣锋锂业 / 宁德时代`，从图谱取出 `赣锋锂业 → 容百科技 → 宁德时代` 的传导路径，同时召回文档中关于锂价与成本压力的段落，最后由 Critic 检查“上游利润受压、中下游成本缓解”这一相反方向是否被讲清楚。

## 功能

- **本体约束抽取**：本体编译为 JSON Schema，LLM 只能输出白名单内的实体/关系；写入图库前再做一次 domain / range 与子类闭包校验。
- **混合检索**：实体链接 + 2 跳子图 + 向量召回 + 图感知重排；图库或向量库故障时自动降级，不阻塞问答。
- **LangGraph 多 Agent**：Planner / GraphScout / DocScout / Analyst / Critic / Writer，支持并行检索、critic 循环、条件边与 SSE 逐节点输出；Writer 报告通过 custom stream 按 token 增量推送，前端渐进式渲染。
- **多轮会话**：会话与消息落库；追问先结合最近几轮消息改写为可独立检索的问题，再进入 Agent 图，支持“那它的上游呢？”这类省略式提问。
- **长会话压缩与引用溯源**：旧消息滚动压缩成摘要（摘要点落库，失败自动回退）；报告中的 `[S1]` 可点击追溯到命中文档的标题、片段与相关度。
- **流式可观测性**：记录首 token 延迟（TTFT）与报告生成吞吐，运行账本可回放，用量看板展示 P50 / P95 与每日趋势。
- **评测回归门禁**：每个行业维护 golden set 与阈值基线，评测后可一键对比；质量指标跌破下限、延迟超上限或题目集漂移都会失败，CI 校验基线契约。
- **评测趋势看板**：每次评测的指标、阈值快照与门禁明细落库，控制台查看曲线、基线与失败项，质量变化可追溯。
- **知识库定时同步**：按内容哈希做增量更新（新增 / 更新 / 跳过 / 删除），可选全量重建；独立 scheduler 容器周期执行，Redis 锁与任务账本保证手动与定时触发互斥，控制台可查看状态与历史。
- **内置 Web 控制台**：登录、流式问答、Agent 轨迹、产业链子图、历史回放与用量看板；原生 JS + SVG，无前端构建步骤。
- **运行账本**：每次问答落库，记录用户、行业、检索模式、耗时、首字延迟、生成吞吐、token、成本与用户反馈，支撑成本核算与质量闭环。
- **行业可插拔**：一个行业 = 一套本体 + 种子实体 + 语料 + 评测集；控制台直接切换或从模板新建行业，运行时通过 `X-Industry` 绑定上下文，无需改配置、无需重启。内置锂电、光伏两个包。
- **权限与审计**：User / Role / Permission + JWT access/refresh + PBKDF2 + 审计日志，语义对齐 Django auth。
- **可观测性**：JSON 日志、X-Request-ID 全链路透传、Prometheus 指标、`/healthz` `/readyz` `/metrics`。
- **双后端**：Neo4j / NetworkX、Milvus / Chroma、MySQL / SQLite、Redis / 进程内缓存，本地零依赖即可跑通。
- **工程化交付**：Alembic 迁移、多阶段非 root 镜像、GitHub Actions（lint + test + 评测契约 + image build）。

## 架构

```mermaid
flowchart LR
    Q["自然语言问题"] --> P["Planner<br/>拆解子问题 / 识别实体"]
    P --> G["GraphScout<br/>实体链接 + 2 跳子图"]
    P --> D["DocScout<br/>向量召回 + 图感知重排"]
    G --> A["Analyst<br/>证据对齐与推理"]
    D --> A
    A --> C["Critic<br/>引用与一致性检查"]
    C -->|需要补充证据| P
    C -->|通过| W["Writer<br/>生成带引用报告"]
    W --> R["SSE / JSON 输出"]

    subgraph KB["知识构建"]
        O["OWL + SHACL 本体"] --> X["LLM 受约束抽取"]
        X --> V["domain / range 校验"]
        V --> N[("Neo4j / NetworkX")]
        X --> M[("Milvus / Chroma")]

        F["documents/ + data/inbox"] --> S["增量同步<br/>哈希比对 / 删除清理"]
        S --> X
        T["scheduler<br/>周期调度"] --> S
        S --> J[("knowledge_jobs")]
    end
```

## 技术栈

| 层 | 选型 |
|---|---|
| Agent 编排 | LangGraph |
| 图存储 | Neo4j（生产）/ NetworkX（本地） |
| 向量库 | Milvus（生产）/ Chroma（本地） |
| 业务库 | MySQL（生产）/ SQLite（本地） |
| 缓存与限流 | Redis（生产）/ 进程内实现（本地） |
| 本体 | OWL + SHACL + rdflib |
| LLM / Embedding | DeepSeek / 通义 text-embedding-v3（均为 OpenAI 兼容接口，可替换） |
| API | FastAPI + SSE |
| 控制台 | 原生 JS + SVG（无构建） |
| 认证 | JWT + PBKDF2 + RBAC |
| 迁移与交付 | Alembic + Docker + GitHub Actions |

## 快速开始

### Docker（推荐）

```bash
cp .env.example .env        # Windows: copy .env.example .env
# 填入 LLM_API_KEY / EMBEDDING_API_KEY

docker compose up -d --build
docker compose ps           # mysql/redis/neo4j/milvus/etcd/minio/app/scheduler
```

启动后：

- Web 控制台：<http://localhost:8000/>（`admin / admin12345`）
- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/healthz>、<http://localhost:8000/readyz>
- Prometheus：<http://localhost:8000/metrics>
- Neo4j Browser：<http://localhost:7474>（neo4j / chainlens123）
- MinIO Console：<http://localhost:9001>（minioadmin / minioadmin）

首次启动会自动执行 Alembic 迁移并初始化 RBAC，默认管理员为 `admin / admin12345`（`.env` 可改）。

`scheduler` 容器复用 app 镜像，默认每小时做一次增量同步、每 24 小时做一次全量重建；外部数据放到 `data/inbox/<industry>/*.md` 即可被下一轮同步发现。

导入锂电示例数据（会消耗 embedding token）：

```bash
docker compose exec app python scripts/ingest_seed.py --industry lithium
```

> MySQL 映射在 **3307**，避免与本机 3306 冲突；首次拉镜像约 2GB，Neo4j / Milvus 首次启动需要 30~90 秒。

### 本地轻量模式

默认使用 **NetworkX + Chroma + SQLite + 进程内缓存**，无需 Docker：

```bash
python -m venv .venv
.venv\Scripts\activate           # macOS/Linux: source .venv/bin/activate

pip install -e ".[dev,chroma]"
cp .env.example .env             # 编辑 key
uvicorn app.api.main:app --reload --port 8000
```

> 建议 Python 3.11 / 3.12。未安装 Chroma 或 Milvus 不可用时，系统会自动降级到关键词召回，仍可跑通图检索。

## 使用

```bash
# 登录，获取 access token
TOKEN=$(curl -s -X POST http://localhost:8000/api/auth/login \
  -d "username=admin&password=admin12345" \
  | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")

# 同步问答
curl -X POST http://localhost:8000/api/ask/sync \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"question": "碳酸锂价格下跌会通过哪些环节影响宁德时代和赣锋锂业？"}'

# 流式问答（SSE，按 Agent 节点推送）
curl -N -X POST http://localhost:8000/api/ask \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"question": "从赣锋锂业到特斯拉的产业链路径是什么？"}'

# 图谱子图
curl "http://localhost:8000/api/graph?names=宁德时代,赣锋锂业&hops=2" \
  -H "Authorization: Bearer $TOKEN"
```

## Web 控制台

`http://localhost:8000/` 是随服务一起发布的单页控制台，不需要 Node 或单独构建：

| 视图 | 能力 |
|---|---|
| 智能问答 | 选择混合 / 仅向量 / 仅图谱，SSE 实时展示六个 Agent 节点；Writer 报告逐 token 流式渲染，`[S1]` 可点击定位来源 |
| 多轮会话 | 会话列表、切换与删除；追问自动携带上下文，旧消息超出阈值后滚动压缩为摘要 |
| 产业链子图 | 问答后自动加载命中实体的 2 跳子图，也可手动输入实体与跳数；原生 SVG 力导向布局 |
| 运行历史 | 回放历史问答与引用来源，查看耗时、首字延迟、生成吞吐、token、成本、引用数与缓存命中 |
| 用量账本 | 按日聚合问答次数、token、成本、首字延迟与满意度，展示 TTFT P50 / P95 |
| 评测趋势 | 质量指标随版本变化、基线阈值虚线与门禁 PASS/FAIL，可下钻查看每次检查明细 |
| 知识库 | 文档 / 分块 / 图谱 / 向量规模、最近同步任务；支持查看增量计划、手动增量同步与全量重建（需 `ingest:write`） |
| 行业切换 | 侧边栏下拉即时切换行业，问答、图谱、历史、评测与知识库全部跟随；管理员可从模板新建行业并立即使用（需 `industry:manage`） |

SSE 事件依次为 `start` → 各 Agent 节点更新 → Writer 的 `token` 增量 → `done`（异常时为 `error`），前端据此先展示执行轨迹，再逐段渲染报告。

每次问答都会写入 `agent_runs`：用户、行业、检索模式、耗时、prompt / completion token、成本、引用数、反馈。成本单价通过 `.env` 配置：

```bash
LLM_INPUT_PRICE_PER_MILLION=0.27
LLM_OUTPUT_PRICE_PER_MILLION=1.10
EMBEDDING_PRICE_PER_MILLION=0.07
```

相关接口：

```bash
GET  /api/runs                  # 当前用户历史（管理员可 all=true）
GET  /api/runs/{id}             # 详情
POST /api/runs/{id}/feedback    # rating: 1 / 0 / -1
GET  /api/usage/summary?days=30 # 用量聚合

GET    /api/conversations        # 会话列表
POST   /api/conversations        # 新建会话
GET    /api/conversations/{id}   # 会话详情与消息
PATCH  /api/conversations/{id}   # 重命名
DELETE /api/conversations/{id}   # 删除

GET  /api/evals                  # 评测记录（按行业 / 模式过滤）
GET  /api/evals/trend            # 最近 N 次评测，按时间正序
GET  /api/evals/{id}             # 单次门禁明细

GET  /api/knowledge/status       # 文档 / 图谱 / 向量规模与最近任务
GET  /api/knowledge/jobs         # 同步任务账本
GET  /api/knowledge/jobs/{id}    # 单次任务详情
POST /api/knowledge/refresh      # mode=incremental|full，dry_run 只返回计划

GET  /api/industries             # 当前行业与可切换行业列表
POST /api/industries             # 从模板新建行业（需 industry:manage）
```

所有 `/api/*` 请求都可带 `X-Industry: <name>` 绑定行业上下文；未携带时使用 `INDUSTRY` 配置的默认行业。无效行业直接返回 400，避免静默落到默认行业造成串读。

追问的上下文处理只在进入 Agent 图之前发生：`摘要 + 最近消息 → 查询改写 → 原有多 Agent 拓扑`。短会话只带最近几轮；消息超过阈值后，旧消息被滚动压缩进 `conversations.summary`，压缩失败自动回退为最近消息。这样图结构、检索与评测逻辑保持不变，也避免把会话状态耦合进 LangGraph checkpointer。

运行详情中的 `sources` 是 Writer 实际引用的文档列表（标题 / 片段 / 相关度 / 原文链接），前端据此把 `[S1]` 映射到具体来源。

## 评测

`scripts/evaluate.py` 对同一批问题跑三种检索模式，由 DeepSeek 按 RAGAS 口径打分：

| 数据集 | 模式 | 证据召回 | 实体召回 | 引用有效性 | Faithfulness | Relevance | Correctness | 平均延迟 | P95 |
|---|---|---|---|---|---|---|---|---|---|
| 锂电 8 题 | **混合检索** | 1.000 | 0.543 | **1.000** | **0.875** | **0.925** | **0.900** | **16.4 s** | **22.4 s** |
| 锂电 8 题 | 仅向量 | 1.000 | 0.647 | 1.000 | 0.856 | 0.787 | 0.744 | 17.6 s | 30.5 s |
| 锂电 8 题 | 仅图谱 | 0.000 | 0.585 | 0.000 | 0.763 | 0.850 | 0.787 | 20.3 s | 50.9 s |
| 光伏 4 题 | 混合检索 | 1.000 | 0.688 | 1.000 | 0.912 | 0.912 | 0.887 | 13.1 s | 15.3 s |

结论：

- 混合检索相比纯向量，Correctness 从 **0.744 提升到 0.900**，Relevance 从 **0.787 提升到 0.925**；
- 仅图谱缺少原文出处，引用有效性必然为 0，说明“图负责关系、文档负责事实”缺一不可；
- 混合检索 P95 反而低于纯向量，因为图谱命中后规划更聚焦、重试更少。

复现：

```bash
python scripts/evaluate.py --modes hybrid,vector_only,graph_only
python scripts/evaluate.py --industry photovoltaic --modes hybrid
python scripts/evaluate.py --modes hybrid --no-judge   # 只测检索指标
```

### 回归门禁

每个行业包可维护 `eval_baseline.json`，记录题目集合与指标阈值（质量下限、延迟上限）。评测完成后可直接对比，发生回归时脚本返回非零退出码：

```bash
python scripts/evaluate.py --modes hybrid --gate             # 评测 + 门禁
python scripts/evaluate.py --modes hybrid --gate --persist   # 评测 + 门禁 + 写入趋势
python scripts/eval_gate.py --tolerance 0.02                 # 对最近结果做门禁，允许小幅波动
python scripts/eval_gate.py --persist                        # 门禁并写入趋势
python scripts/eval_gate.py --contract                       # CI：只校验评测集与基线契约
python scripts/eval_gate.py --update-baseline --notes "..."  # 人工确认质量提升后重建基线
```

质量指标取下限、延迟取上限；judge 指标标记为可选，`--strict` 时缺失也判失败。门禁逻辑是纯函数（`app/eval/gate.py`），本地脚本与 CI 共用；CI 不调用 LLM，只校验基线契约，避免评测成本与密钥依赖。

写入趋势的数据保存在 `eval_suite_runs`，控制台「评测趋势」可查看指标曲线、基线虚线与门禁明细；查看需要 `eval:view` 权限（admin / analyst 默认拥有）。

> 样本量较小，数字用于验证链路与消融方向，不代表生产效果；judge 为 LLM 打分，存在波动。

## 行业知识包

```
industries/<industry>/
├─ meta.json          # 行业名称、描述
├─ ontology.ttl       # 类、关系、domain / range
├─ shapes.ttl         # SHACL 约束
├─ entities.json      # 种子实体与关系
├─ documents/*.md     # 语料
├─ golden_set.json    # 评测集
└─ eval_baseline.json # 评测回归基线
```

![行业切换](docs/screenshot-industry.jpg)

控制台侧边栏可即时切换行业；`X-Industry` 请求头会贯穿会话、检索、图谱与向量库，切回旧行业时历史数据仍在。

知识只有两个来源：

1. **种子实体**：人工整理，用于冷启动，保证第一篇文档进来时实体链接可用；
2. **语料**：切块后写入向量库，同时交给 LLM 做本体约束抽取，校验通过后写入图谱。

生产环境接爬虫、公告、研报 PDF 时，最终都调用 `ingest_text()`，下游链路完全复用。

## 知识库同步

新文档或外部落盘文件不会自动进入图谱：同步器以 `<industry>:<pack|inbox>:<相对路径>` 作为稳定来源键，用 SHA-256 内容哈希对比已入库文档，产出新增 / 更新 / 跳过 / 删除计划。

![知识库同步](docs/screenshot-knowledge.jpg)

```bash
# 只查看计划（不调用 LLM、不写库）
python scripts/refresh_knowledge.py --dry-run

# 增量同步：新增与变更文档重新抽取，删除文档同时清理分块与向量
python scripts/refresh_knowledge.py

# 全量重建：清空当前行业图谱与向量后重新入库，并重放种子实体
python scripts/refresh_knowledge.py --mode full

# 常驻调度：每小时增量，每 24 小时全量
python scripts/refresh_knowledge.py --loop --interval 3600 --full-every 24
```

- 扫描范围：`industries/<industry>/documents/` 与 `data/inbox/<industry>/`（可用 `KNOWLEDGE_WATCH_DIR` 覆盖）；
- 历史文档首次同步会按 `uri` 自动认领，内容未变则直接跳过，避免升级后重复调用 LLM；
- 互斥：Redis `SET NX` 分布式锁 + `knowledge_jobs` 中 running 记录兜底，Redis 不可用时退化为进程内锁；
- 账本：每次执行写入 `knowledge_jobs`（模式、触发方、计数、耗时、错误明细），控制台与 CLI 共用；
- 权限：状态查询与手动刷新均需 `ingest:write`，手动触发额外写审计日志。

配置：

```bash
KNOWLEDGE_WATCH_DIR=./data/inbox
KNOWLEDGE_REFRESH_INTERVAL_SECONDS=3600
KNOWLEDGE_FULL_REBUILD_HOURS=24   # 0 表示只做增量
```

`docker compose` 的 `scheduler` 服务按上述周期常驻执行，并带 `--all` 遍历全部已注册行业；调度器不在 Web 进程内启动定时器，避免多 worker 重复触发。

在控制台切换与新建行业：

- 侧边栏行业下拉会为后续所有请求附加 `X-Industry`，会话、运行账本、用量、评测与知识库同步按当前行业过滤；
- 管理员点击下拉旁的「＋」，填写标识 / 名称 / 简介并选择本体模板即可创建；后端只克隆 `ontology.ttl` 与 `shapes.ttl`，新行业从空语料开始；
- 行业注册表就是 `industries/` 目录，Docker 部署已将 `./industries` 挂载到 app 与 scheduler，容器重建不会丢数据；
- scheduler 使用 `--all` 遍历全部行业做增量同步，新行业无需改配置即可自动刷新。

仍可用 CLI 管理：

```bash
# 以光伏为模板新建半导体行业包
python scripts/new_industry.py semiconductor --label "半导体" --from photovoltaic
# 补 entities.json / documents/*.md / golden_set.json 后同步
python scripts/refresh_knowledge.py --industry semiconductor
INDUSTRY=semiconductor python scripts/ask.py "光刻胶环节有哪些公司？"
# 首次评测后建立回归基线
python scripts/evaluate.py --industry semiconductor --modes hybrid
python scripts/eval_gate.py --industry semiconductor --update-baseline
```

隔离方式：

- 图节点主键为 `(name, industry)`，同一套 Neo4j 可并存多个行业；
- 向量集合为 `chainlens_chunks_<namespace>`，互不召回；
- MySQL `documents.industry` 记录文档归属；
- 旧数据用 `python scripts/backfill_industry.py --industry lithium` 补标签。

## 项目结构

```
chainlens/
├─ app/
│  ├─ api/                 # FastAPI、SSE、中间件、运维端点
│  ├─ agents/              # LangGraph 状态图与节点
│  ├─ retrieval/           # 实体链接、混合检索、重排、降级
│  ├─ ingest/              # 抽取 → 校验 → 入图/入向量库
│  ├─ ontology/            # OWL 解析、校验、抽取 schema
│  ├─ store/               # Neo4j/NetworkX、Milvus/Chroma、MySQL、会话、评测、缓存
│  ├─ auth/                # RBAC、JWT、密码与审计
│  ├─ eval/                # 评测门禁与基线契约
│  └─ industry.py          # 行业包解析
├─ industries/
│  ├─ lithium/             # 锂电（默认）
│  └─ photovoltaic/        # 光伏
├─ migrations/             # Alembic
├─ scripts/                # ingest / refresh_knowledge / new_industry / backfill / evaluate / eval_gate / ask
├─ data/inbox/             # 外部数据落盘目录（<industry>/*.md，默认 gitignore）
├─ web/                    # 内置控制台（HTML / CSS / 原生 JS）
├─ tests/                  # 60 个单元测试
├─ Dockerfile
├─ docker-compose.yml
└─ pyproject.toml
```

## 开发

```bash
pytest -q                 # 60 passed
ruff check .
ruff format --check .
```

CI 执行同样的 lint / test、评测基线契约校验，并构建 Docker 镜像。

## 生产说明

- `ENVIRONMENT=prod` 时会校验 `JWT_SECRET`、`ADMIN_PASSWORD` 与注册开关，不安全配置直接拒绝启动；
- 登录/注册按 IP 限流，问答/入库按用户限流；Redis 故障自动退化为进程内计数；
- 审计覆盖登录、注册、改密、入库、问答、角色分配与禁用用户；
- 已知限制：示例数据为演示规模；实体主键仍是 `(name, industry)`，生产建议接股票代码等稳定 ID；当前为单租户模型，控制台为内置轻量实现。

> 示例语料仅用于技术演示，不构成投资建议。
