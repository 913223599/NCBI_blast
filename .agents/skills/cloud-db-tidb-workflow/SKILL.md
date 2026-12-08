---
name: cloud-db-tidb-workflow
description: >-
  TiDB Cloud 单集群双库（bacterial/viral）与独立用户服务集群（auth）架构契约、Outbox 事务同步、Dry-Run 语义及默认待机账户登录工作流。
  在修改云端数据库、Outbox 写钩子、双向对账、账户鉴权或云库设置页时启用本技能。
---

# 云端数据库与用户集群工作流

完整表结构与同步协议基线见 [cloud_database_schema_and_indexes.md](../../../docs/specs/cloud_database_schema_and_indexes.md)。

## 1. 三槽位隔离与安全红线
1. **三槽位独立连接**：`bacterial`（细菌业务）、`viral`（噬菌体业务）与 `auth`（用户服务）严格分槽分池；连接测试、迁移与推送须强制开启 TLS 并仅返脱敏凭据。
2. **隐私安全**：严禁将真实集群 Host、端口、账号或密码写入代码、示例配置或单元测试。

## 2. Outbox 同步、Dry-Run 与 Auth 契约
1. **事务写钩子与幂等**：业务端增删改须经事务写钩子入队 Outbox；推送、拉取与双向对账须保证幂等去重与冲突可审计。
2. **Dry-Run 语义**：影子预演仅生成并展示变更计划，严禁消费、清理或覆写 Outbox `pending` 状态。
3. **Auth 默认待机**：完成全链路验收前默认 `auth_enabled=False`（不拦截本地桌面使用）；启用后统一经 `scrypt` 摘要校验及 `src/backend/routes/auth.py` 薄路由接入，禁留旁路。

## 3. 专属定向验证命令
```powershell
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"
.\.venv\Scripts\python.exe -m pytest tests/test_cloud_db_*.py -m offline -q
Push-Location "src\web-next"; npx vitest run src/components/settings/__tests__/CloudDbPanel.test.ts; Pop-Location
```
