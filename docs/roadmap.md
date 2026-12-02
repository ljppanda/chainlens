# ChainLens 实施路线图

## 已完成（v0.3）

### 核心链路

- [x] OWL 本体 + SHACL 约束 + 受约束抽取（实体/关系白名单、domain/range 校验）
- [x] 图/向量双通道混合检索（实体链接、2 跳子图、图感知重排、降级回退）
- [x] LangGraph 六 Agent 编排（并行检索、critic 循环、SSE 逐节点推送）
- [x] 双后端抽象：NetworkX/Neo4j、Chroma/Milvus、内存/Redis、SQLite/MySQL
- [x] 行业知识包：本体 + 种子实体 + 语料 + 评测集四件套，`INDUSTRY` 一键切换，内置锂电 / 光伏两套，代码零改动
- [x] 多行业隔离：图节点 `(name, industry)`、向量集合 `chainlens_chunks_<namespace>`、`documents.industry` 列

### 工程与安全

- [x] RBAC：User / Role / Permission、JWT access + refresh、接口级鉴权、审计日志
- [x] 密码策略（PBKDF2-SHA256、弱口令黑名单、改密接口、禁用用户立即生效）
- [x] 限流：登录/注册按 IP，问答/入库按用户，Redis 固定窗口 + 内存降级
- [x] 结构化 JSON 日志、X-Request-ID 全链路透传、敏感字段脱敏
- [x] Prometheus 指标（HTTP / LLM / 限流 / 检索降级）与 `/metrics`
- [x] 存活 `/healthz`、就绪 `/readyz`、安全响应头、生产配置校验
- [x] Alembic 数据库迁移（初始版本 + 镜像启动自动升级）
- [x] Dockerfile（多阶段、非 root、健康检查）+ compose 一键起 7 个服务
- [x] GitHub Actions：ruff + pytest + docker build
- [x] 27 个单元测试 + 全栈冒烟测试 + 真实 HTTP 验证

### 评测

- [x] 8 题 golden set（1-hop / multi-hop / 3-hop / policy / competition）
- [x] 评测脚本：证据召回、上下文精确率、实体召回、答案实体覆盖、引用有效性、LLM-as-judge、延迟
- [x] 消融实验：混合检索 / 仅向量 / 仅图谱
- [x] 结果表与逐题明细（`docs/eval_report.md`）
- [x] 光伏行业包独立评测集（4 题）与按行业输出报告（`docs/eval_report_photovoltaic.md`）

## 下一步

### P0（演示前必须）

- [ ] 前端：Next.js 对话界面 + AntV G6 图谱 + 引用跳转原文
- [ ] 演示视频与录屏脚本（一个多跳问题的完整链路）

### P1（提升可信度）

- [ ] golden set 扩到 30~50 题，加入人工复核
- [ ] 引入 bge-reranker 做交叉编码重排，对比图感知重排
- [ ] 成本账本：按请求记录 token / 金额，接入 `/metrics`
- [ ] 审计日志归档与保留策略

### P2（生产化）

- [ ] 多租户 / 组织隔离与行级数据权限
- [ ] JWT 吊销（token version / 黑名单）
- [ ] Redis Checkpointer 支持跨实例会话恢复
- [ ] OpenTelemetry 链路追踪，接入 Tempo/Jaeger
- [ ] K8s Helm Chart 与 HPA

## 风险与对策

| 风险 | 对策 |
|---|---|
| 数据抓取不稳定 | 种子数据 + 手动导入兜底，演示不依赖实时爬虫 |
| 本体设计过度 | 先 8 个类、10 个关系，跑通再扩展 |
| Agent 循环失控 | 最大轮次 + 条件边 + 请求超时 |
| 成本过高 | 语义缓存、证据截断、抽取用便宜模型 |
| 图库成摆设 | 用 3-hop 路径题验证图谱不可替代性 |
| 评测样本过小 | 明确标注为演示规模，持续扩充并做人工复核 |
