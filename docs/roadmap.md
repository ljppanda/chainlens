# ChainLens 实施路线图

## 已完成（v0.2）

- [x] Docker 全栈：MySQL(3307) / Redis / Neo4j / Milvus，6 容器 healthy
- [x] RBAC：User / Role / Permission、JWT、接口级鉴权、审计日志
- [x] OWL 本体 + 受约束抽取 + 图/向量混合检索
- [x] LangGraph 多 Agent 编排 + SSE 流式
- [x] 8 个单元测试 + 全栈冒烟测试（`scripts/smoke_test.py`）

## 目标

用 6 周（业余时间）完成一个可演示、可评测、可讲清楚技术取舍的产业链多 Agent 分析系统。

## 第 1 周：本体 + 数据 + 图谱 MVP

- [ ] 确认行业范围（默认锂电，可换半导体/AI 算力）
- [ ] 完善 `ontology/industry.ttl`：类、关系、约束、传递关系
- [ ] 准备 100~200 篇公开文档（新闻/公告/研报摘要）
- [ ] 跑通 `ingest_text`：抽取 → 校验 → 入图
- [ ] Neo4j Browser 里能展示 3 跳子图

**验收**：图谱节点 ≥ 300、边 ≥ 800；非法关系被丢弃且有统计。

## 第 2 周：混合检索 + 单 Agent baseline + 评测集

- [ ] 向量库入库（bge-m3 + Chroma/Milvus）
- [ ] 实现 `hybrid_retrieve`：实体链接、2 跳子图、向量召回、图感知重排
- [ ] 建 50 题 golden set，标注标准答案与证据
- [ ] 实现 Recall@5 / MRR / 引用准确率脚本

**验收**：产出"纯向量 vs 图 vs 混合"三组对比数字。

## 第 3 周：LangGraph 多 Agent 编排

- [ ] Supervisor + Planner / GraphScout / DocScout / Analyst / Critic / Writer
- [ ] 并行 fan-out 与状态 reducer
- [ ] 生成-批判循环（最多 2 轮）+ 条件边
- [ ] SSE 流式输出
- [ ] thread_id + checkpoint 会话恢复

**验收**：同一 thread 中断后可续跑；SSE 能逐节点推送。

## 第 4 周：前端 + 可视化 + 溯源

- [ ] Next.js / Vue 对话界面，流式渲染各 Agent 阶段
- [ ] AntV G6 图谱可视化，点击实体联动证据
- [ ] 引用 [S1] 可跳转到原文片段
- [ ] 图谱与文档双栏对照

**验收**：3 分钟演示视频可完整讲完一个多跳问题。

## 第 5 周：评测 + 性能 + 成本

- [ ] RAGAS：faithfulness / answer relevancy / context recall
- [ ] 消融实验：去图、去 critic、去并行
- [ ] Redis 语义缓存命中率与成本对比
- [ ] 延迟拆解（检索 / LLM / 重排），P95

**验收**：README 有一张结果表，数字可复现。

## 第 6 周：工程化与包装

- [ ] docker-compose 一键起 MySQL/Redis/Neo4j/Milvus
- [ ] Langfuse 链路追踪截图
- [ ] README、架构图、演示视频
- [ ] 简历 bullet 与面试问答准备

## 风险与对策

| 风险 | 对策 |
|---|---|
| 数据抓取不稳定 | 种子数据 + 手动导入兜底，演示不依赖实时爬虫 |
| 本体设计过度 | 先 8 个类、10 个关系，跑通再扩展 |
| Agent 循环失控 | 最大轮次 + 条件边 + 超时 |
| 成本过高 | 抽取用便宜模型、答案缓存、证据截断 |
| 图库成摆设 | 强制准备 5 个"向量答不对、图能答对"的 case |
