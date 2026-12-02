# 行业知识包：数据来源与换行业指南

这份文档回答两个问题：

1. 图谱和向量库里的内容到底从哪来？
2. 换一个行业，是不是要把系统重构一遍？

结论先说：**代码不用改，需要换的是"行业知识包"里的领域数据（本体 + 种子实体 + 语料 + 评测集）**。
仓库里已经有两个可直接运行的包：`lithium`（锂电）和 `photovoltaic`（光伏）。

---

## 1. 数据从哪来

系统里没有"自动生成的知识"，所有内容只有两个入口，都受本体约束：

```
① 种子实体（人工整理）
   industries/<industry>/entities.json
        │  直接 upsert
        ▼
     Neo4j / NetworkX  ──────────────┐
                                     │
② 语料（人工整理 / 爬虫 / 公告 / 研报）│
   industries/<industry>/documents/*.md
        │                            │
        ├─ chunk（400 字，80 重叠）──→ embedding（通义 text-embedding-v3）──→ Milvus / Chroma
        │                            │
        └─ LLM 受本体约束抽取 ─→ 校验(类型白名单 + domain/range) ─→ Neo4j
                                     │
                                     └─ 元数据写入 MySQL（documents / chunks）
```

### 1.1 种子实体

`industries/lithium/entities.json` 是人工整理的 46 个实体、59 条关系，覆盖：

- 公司：赣锋锂业、天齐锂业、容百科技、宁德时代、比亚迪、特斯拉……
- 材料/产品：碳酸锂、三元正极、磷酸铁锂、隔膜、电解液、动力电池、整车……
- 环节：锂矿、锂盐、正极、负极、电解液、隔膜、电芯、Pack、整车、回收
- 其他：技术路线（磷酸铁锂/三元/固态）、政策、事件、地区

为什么要有这一层：**冷启动**。没有种子实体，第一篇文档进来时实体链接无图可查，多跳检索直接失效。
种子入库后，再把两篇语料交给受约束抽取补充，最终锂电图谱为 119 个节点 / 176 条边。

### 1.2 语料

`industries/lithium/documents/` 下有两篇 markdown：

| 文件 | 作用 |
|---|---|
| `lithium-chain.md` | 正向语料，描述产业链结构、公司关系、价格传导 |
| `industry-distractors.md` | 干扰语料（光伏、半导体等），用来验证检索不会被无关内容带偏 |

入库流程（`app/ingest/pipeline.py`）：

1. `chunk_text` 按 400 字切块、80 字重叠；
2. 调 embedding API 得到向量，写入 Milvus/Chroma，metadata 带 `doc_id / title / source / industry`；
3. 同时把原文交给 LLM 做**受约束抽取**：`Ontology.extraction_schema()` 把本体的类与关系编译成 JSON Schema，模型只能输出白名单内的类型；
4. `validate_extraction` 再校验一次 domain / range 和子类闭包，非法关系直接丢弃并计数；
5. 通过校验的实体关系写入 Neo4j（`MERGE (name, industry)`），元数据写入 MySQL。

所以"知识"= **种子实体 + 语料经本体约束抽取后的结果**，不是模型凭空编的。

### 1.3 生产环境怎么接真实数据

`ingest_text(text, source, title, uri)` 是唯一的入库入口。
把爬虫、公告解析、研报 PDF 转文本后调用它即可，下游链路完全复用：

```
爬虫 / PDF 解析 / 人工录入
        │
        ▼
   ingest_text()  →  抽取 → 校验 → 图 + 向量 + MySQL
```

需要补的是**数据接入层**（调度、去重、增量、失败重试），不是检索和 Agent。

---

## 2. 换行业要不要重构

不需要。行业差异已经被收敛到一个目录：

```
industries/<industry>/
├─ meta.json          # 行业名称，用于抽取提示词与报告
├─ ontology.ttl       # 本体：类、关系、domain/range
├─ shapes.ttl         # SHACL 约束
├─ entities.json      # 种子实体与关系
├─ documents/*.md     # 语料
└─ golden_set.json    # 评测集
```

### 2.1 哪些要换，哪些不用换

| 层面 | 换行业时 | 说明 |
|---|---|---|
| FastAPI / LangGraph / 检索 / 权限 / 可观测性 | **完全不用改** | 与行业无关 |
| 抽取提示词 | 自动适配 | 从 `meta.json` 读 label，如"光伏产业链的知识抽取引擎" |
| 本体 | 多数情况可复用 | 通用供应链词汇（Company / Product / Material / Technology / ChainStage / Policy / Event）已经够用；出现新概念才扩展（如光伏的 `Equipment`） |
| 种子实体 | **必须换/补** | 冷启动需要新行业的公司与环节 |
| 语料 | **必须换** | 否则向量库里还是旧行业内容 |
| 评测集 | **必须换** | 否则指标没有意义 |
| 存储 | 自动隔离 | 图按 `industry` 属性隔离；向量按 `chainlens_chunks_<namespace>` 分集合 |

### 2.2 已有两个包验证了这一点

光伏包只做了三件事：

1. 复制本体，新增 `Equipment`（设备）类和 `usesEquipment` 关系；
2. 写 `entities.json`（61 个实体、106 条关系）和 1 篇语料；
3. 写 4 题评测集。

**没有改一行 Python 代码**，`INDUSTRY=photovoltaic` 即可问答，且图谱里能正确使用
`produces / supplies / partOfStage / usesEquipment / affects` 等关系。

### 2.3 换行业的标准步骤

```bash
# 1) 生成骨架（默认复制 lithium 的本体）
python scripts/new_industry.py semiconductor --label "半导体"

# 2) 编辑本体（按需增删类/关系）
#    industries/semiconductor/ontology.ttl

# 3) 补种子实体与语料
#    industries/semiconductor/entities.json
#    industries/semiconductor/documents/*.md

# 4) 入库（自动建集合、自动打 industry 标签）
python scripts/ingest_seed.py --industry semiconductor

# 5) 问答与评测
INDUSTRY=semiconductor python scripts/ask.py "光刻胶环节有哪些公司？"
INDUSTRY=semiconductor python scripts/evaluate.py --modes hybrid
```

Docker 部署只需在 `.env` 里设置：

```env
INDUSTRY=photovoltaic
# 可选：同一套库里做隔离，留空则等于 INDUSTRY
INDUSTRY_NAMESPACE=photovoltaic
```

### 2.4 多行业共存

- **Neo4j**：节点主键是 `(name, industry)`，同一家公司在两个行业里是两条独立节点；
- **Milvus/Chroma**：集合名 `chainlens_chunks_<namespace>`，互不召回；
- **MySQL**：`documents.industry` 记录归属，便于审计与清理；
- 一次请求只读取当前 `INDUSTRY` 的数据，不会串味。

`INDUSTRY=photovoltaic` 时实测：光伏图谱 68 节点 / 121 边，锂电 119 节点 / 176 边；
光伏侧查询"赣锋锂业"返回空，说明隔离生效。

也支持**物理隔离**：一个行业一套 MySQL/Neo4j/Milvus，通过不同 `INDUSTRY_NAMESPACE`
或独立部署实现，适合数据敏感或规模较大的场景。

---

## 3. 迁移与兼容

旧版本（v0.3 之前）数据没有 `industry` 属性，升级后执行一次：

```bash
python scripts/backfill_industry.py --industry lithium
```

- NetworkX 模式按 `<namespace>` 分文件（`.data/graph_<namespace>.pkl`），无需迁移；
- MySQL 由 Alembic 自动补 `documents.industry` 列（`alembic upgrade head`）；
- 向量库需要重新入库一次（集合名变了）：`python scripts/ingest_seed.py --industry lithium`。

---

## 4. 成本与边界

**换行业的主要成本是数据，不是代码。**

| 工作 | 量级（一个行业） | 能否自动化 |
|---|---|---|
| 本体设计/扩展 | 1~3 天 | 半自动：LLM 起草 + 人工 review |
| 种子实体（50~100 个 + 关系） | 2~5 天 | 半自动：公告/研报抽取 + 人工校对 |
| 语料（20~100 篇） | 持续积累 | 可爬虫，但需清洗与去重 |
| 评测集（20~50 题 + 证据句） | 2~3 天 | 人工为主，必须人工复核 |
| 代码改动 | **0** | — |

**系统不会替你做的三件事**：

1. **实体对齐**：同名不同实体（如"中环"指 TCL 中环还是中环股份）仍需规则或人工确认；
2. **关系对错**：本体只能保证"类型合法"，不能保证"事实正确"，需要证据句 + 人工抽检；
3. **schema 设计**：哪些概念建类、哪些建属性，决定了检索质量，属于领域建模工作。

当前实现里，实体主键是 `(name, industry)`，跨类型同名实体仍会合并；生产建议引入稳定实体 ID
（如股票代码、统一社会信用代码）做对齐。这一点写在 README 的"已知限制"里。

---

## 5. 合规提示

示例语料为公开信息改写，仅用于技术演示。接入真实数据时：

- 遵守目标站点的 robots 协议与版权要求；
- 研报、付费数据需有授权；
- 报告中保留来源引用（`[S1]`），便于审计与追溯。
