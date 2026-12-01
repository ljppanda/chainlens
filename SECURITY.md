# 安全说明

## 支持的版本

| 版本 | 状态 |
|---|---|
| 0.3.x | 维护中 |
| < 0.3 | 不再维护 |

## 报告漏洞

请勿在公开 issue 中披露安全漏洞。请发送邮件到维护者邮箱，或在仓库私有渠道提交，
并附上复现步骤、影响范围与版本号。我们会在 3 个工作日内确认。

## 威胁模型

ChainLens 是单租户、多用户的内部投研系统，主要防护目标：

| 风险 | 现有措施 |
|---|---|
| 未授权访问 | JWT access/refresh 分离、接口级权限点、超级用户绕过语义 |
| 越权操作 | `require_permissions()` 依赖注入，权限点与角色解耦 |
| 口令爆破 | 登录按 IP 限流、PBKDF2-SHA256 60 万次迭代、弱口令黑名单 |
| 注入 | 图谱关系类型白名单 + 参数化 Cypher；ORM 参数化 SQL |
| 审计缺失 | 登录/失败登录/注册/改密/入库/问答/管理操作全部落 `audit_logs` |
| 资源滥用 | 问答按用户、注册按 IP、入库按用户限流（Redis 固定窗口） |
| 信息泄露 | 统一 JSON 日志并对 password/token/secret 字段脱敏；错误响应不回传堆栈 |

## 上线前检查清单

- [ ] `JWT_SECRET` 替换为 ≥ 32 字节随机值（`ENVIRONMENT=prod` 时校验不通过会拒绝启动）
- [ ] `ADMIN_PASSWORD` 改为强口令（默认值在 prod 下会拒绝启动）
- [ ] `ALLOW_REGISTRATION=false`，改用管理员邀请 / 统一身份认证
- [ ] `CORS_ORIGINS` 收窄为可信域名，不使用 `*`
- [ ] 前置 HTTPS / 反向代理，开启 HSTS（prod 下自动下发）
- [ ] MySQL / Neo4j / Redis / Milvus 使用独立账号与强口令，禁止公网暴露
- [ ] 密钥通过 Secret Manager / K8s Secret 注入，不写入镜像与仓库
- [ ] 定期备份 MySQL、Neo4j、Milvus 数据卷，并演练恢复
- [ ] 接入集中日志（Loki/ELK）与指标（Prometheus），配置 5xx、429、延迟告警
- [ ] 依赖漏洞扫描（`pip-audit` / Dependabot）纳入 CI

## 已知限制

- JWT 为无状态令牌，暂不支持单 token 吊销；禁用用户后新请求会被拒绝，但已签发 token 在有效期内仍可校验通过角色缓存。
- 当前为单租户模型，未实现组织隔离与行级数据权限。
- 审计日志未做防篡改（可追加写入对象存储或 WORM 存储增强）。
