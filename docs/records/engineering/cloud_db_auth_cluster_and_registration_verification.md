# TiDB Cloud 用户服务集群部署与用户注册使用验证服务留档

日期：2026-12-09

## 1. 远端 TiDB Cloud `biobank-auth` 集群部署与验收

1. 通过 TiDB Cloud Serverless REST API（Digest Auth）在既有项目与区域（`alicloud-ap-southeast-1`，月度限额 `0`）新建独立用户服务集群 `biobank-auth`（`clusterId=10337962415415866273`，TiDB `v8.5.3-serverless`），状态已就绪（`ACTIVE`）。
2. 在集群中创建独立业务库 `biobank_auth`（`utf8mb4_unicode_ci`），并将连接参数与随机高强度密码通过 `CloudDbConfigService` 分别保存至本地 `config.json` 与 `storage/cloud_db/.cloud_db_secrets.json`（TLS `verify_identity` 实测连通）。
3. 执行幂等迁移 `apply_migrations("auth")`（版本 `20261209_auth_v2`）并经 `inspect_schema("auth")` 复核：
   - 5 张用户服务表全部就绪：`schema_migrations`、`auth_users`、`auth_sessions`、`auth_invite_codes`、`auth_audit_logs`；
   - 3 项核心索引 `EXPLAIN` 探查全部命中：`auth_users (uk_au_username)`、`auth_sessions (uk_as_token_sha256)`、`auth_invite_codes (uk_aic_code_sha256)`；
   - `auth_enabled` 默认保持 `False`（待机状态），待管理员初始化首位管理员后在设置页显式开启。

## 2. 后端：注册、邀请码验证与审计查询服务

- **Schema 扩展（`src/backend/services/cloud_db/schema_registry.py`、`migrator.py`）**：
  - 升级 `AUTH_SCHEMA_VERSION = "20261209_auth_v2"`，新增 `auth_invite_codes` 表（仅持久化邀请码标准化后的 `SHA-256` 摘要 `code_sha256` 与脱敏前缀 `code_prefix`），不改变业务双库（`bacterial`/`viral`）Schema 版本与校验和。
- **独立服务模块（`src/backend/services/cloud_db/auth_registration_service.py`）**：
  - `create_invite_code` / `list_invite_codes` / `revoke_invite_code`：签发高熵 `BIO-XXXX-XXXX-XXXX` 邀请码（明文仅签发时返回一次）、查询脱敏台账与立即吊销。
  - `register_user`：支持双路径用户自助注册与使用验证：
    1. 携带有效邀请码：原子递增 `used_count`（防并发超发），即时创建 `is_active=1` 账号并签发会话令牌完成验证；
    2. 不带邀请码：创建 `is_active=0` 待审账号（`pending_approval=True`），未通过管理员启用前登录返回 `account_disabled`，管理员在设置页启用后即可登录使用。
  - `list_audit_logs`：查询近期注册、邀请码签发/吊销、登录验证与锁号审计日志。
- **薄路由扩展（`src/backend/routes/auth.py`）**：
  - 新增 5 条薄路由：`POST /api/auth/register`、`GET /api/auth/invites`、`POST /api/auth/invites`、`POST /api/auth/invites/{invite_id}/revoke`、`GET /api/auth/audit_logs`。

## 3. 前端：应用入口使用验证门禁与邀请码/审计管理

- **桥接与状态（`src/web-next/src/bridge/domains/cloudDb.ts`、`src/web-next/src/stores/auth.ts`）**：
  - 新增注册、邀请码与审计日志强类型桥接；新增 Pinia `useAuthStore`，应用启动时非阻塞探测 `/api/auth/status` 并校验本地已存令牌 `/api/auth/me`；仅在 `authEnabled && adminInitialized && !authenticated` 时激活门禁，防止未初始化管理员时自锁。
- **应用级门禁与顶部身份胶囊（`src/web-next/src/components/auth/AuthGateOverlay.vue`、`App.vue`、`AppHeader.vue`）**：
  - 提供登录验证与新用户注册双标签门禁（支持邀请码即时激活及无码提交审批提示），登录通过后在顶栏展示当前已验证用户与一键退出入口。
- **设置页管理面板（`CloudDbAuthInvitesSection.vue`、`useCloudDbAuth.ts`、`CloudDbAuthTab.vue`、`CloudDbPanel.vue`）**：
  - 新增邀请码签发（一次性明文展示与一键复制）、脱敏列表吊销及近期认证审计日志表；同步更新中英文双语词条（`zh_CN/shell.json`、`en_US/shell.json`）1:1 对称。
