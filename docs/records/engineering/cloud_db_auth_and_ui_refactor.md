# 云端用户服务集群、默认待机账户密码登录与四标签云数据库设置页重构留档

## 1. 迭代定位与基线关系

- **前置基线**：本地提交 `31f4bce`（`v2.7.18`）已完成 Phase 2C 双向自愈、实时写钩子、防抖调度、外置存储强校验与腾讯文档稳定身份对账后端闭环。
- **本次版本**：`v2.7.19`（聚焦云端用户服务集群槽位、账户密码登录系统默认待机落地，以及云数据库设置页 4-Tab 模块化重构）。
- **核心边界约束**：账户密码登录开关 `auth_enabled` 默认保持 `False`（未启用待机状态），不拦截现有任何业务接口与实验室免登录工作流；待前端/运维在用户服务集群完成建表与首任管理员初始化后，再由管理端按需显式开启。

---

## 2. 后端扩展：用户服务集群（`auth` 槽位）与默认待机登录认证

### 2.1 三槽位配置与隔离表结构注册

- [cloud_db_config_service.py](../../../src/backend/services/cloud_db_config_service.py)：
  - `PROFILE_ORDER` 扩展为 `("viral", "bacterial", "auth")`，新增 `"auth"` 槽位（显示名「用户服务云数据库」，建议库名 `biobank_auth`，默认 TiDB Cloud 端口 `4000`），密码沿用本地 `.cloud_db_secrets.json` 隔离存储。
- [schema_registry.py](../../../src/backend/services/cloud_db/schema_registry.py)：
  - 新增 `AUTH_SCHEMA_VERSION = "20261208_auth_v1"` 与 `AUTH_TABLES`（共 4 张表，全部 `sync_enabled=False`，不进入业务双库 `SYNC_TABLE_REGISTRY`）：
    1. `schema_migrations`：用户服务库结构迁移基线；
    2. `auth_users`：账户信息、`role`（`admin`/`member`/`viewer`）、`password_hash`、`password_salt`、`is_active`、连续错密计数 `failed_attempts` 与锁定截止时间 `locked_until`；
    3. `auth_sessions`：登录会话台账（仅落库令牌 `token_sha256`、`expires_at`、`revoked_at`）；
    4. `auth_audit_logs`：管理员初始化、登录成功/失败/锁定、登出、改密与启停操作审计日志；
  - 保留业务双库既有 `SCHEMA_CHECKSUM` 不变，新增 `AUTH_SCHEMA_CHECKSUM` 与 `get_schema_meta(profile_id)` 隔离版本校验。
- [migrator.py](../../../src/backend/services/cloud_db/migrator.py) 与 [__init__.py](../../../src/backend/services/cloud_db/__init__.py)：
  - `inspect_schema`、`apply_migrations` 与 `_record_migration_if_needed` 按 `get_schema_meta(pid)` 路由各自表结构与 checksum；`_run_explain_checks` 支持 `auth_users (uk_au_username)` 与 `auth_sessions (uk_as_token_sha256)` 索引探查。

### 2.2 默认待机认证服务与 10 条薄路由

- [outbox_store.py](../../../src/backend/services/cloud_db/outbox_store.py)：在本地 `cloud_sync_state` 新增 `get_auth_enabled`（默认 `False`）与 `set_auth_enabled`。
- [auth_service.py](../../../src/backend/services/cloud_db/auth_service.py)：
  - 密码安全：纯标准库 `hashlib.scrypt`（`n=16384, r=8, p=1, dklen=32`）+ 16 字节随机盐 + `hmac.compare_digest` 恒定时间比对；会话令牌 `secrets.token_urlsafe(32)` 仅向调用方返回一次，数据库仅存 `SHA-256` 摘要；
  - 防护机制：连续 5 次密码错误自动锁定 15 分钟（`account_locked`）；禁止停用最后一个活跃管理员；停用账户与修改密码自动吊销旧会话；
  - 状态优雅降级：未配置或离线时 `get_auth_status` 返回 `auth_enabled=False` 与就绪探测标志，不抛未捕获异常；登录成功支持可选同步 `operator_name` 联动操作员审计。
- [auth.py](../../../src/backend/routes/auth.py) 与 [api_server.py](../../../src/backend/api_server.py)：
  - 注册 10 条薄路由（`/api/auth/status`、`/api/auth/toggle`、`/api/auth/bootstrap_admin`、`/api/auth/login`、`/api/auth/logout`、`/api/auth/me`、`/api/auth/change_password`、`/api/auth/users` GET/POST、`/api/auth/users/{user_id}/active`），统一经 `run_in_threadpool` 执行，未引入全局业务路由拦截中间件。
- [test_cloud_db_auth.py](../../../tests/test_cloud_db_auth.py) & [test_cloud_db_config.py](../../../tests/test_cloud_db_config.py)：离线 Fake TiDB 桩覆盖 3 槽位配置、4 表迁移、加密校密、锁号、防误停最后管理员、会话生命周期与 FastAPI 路由契约。

---

## 3. 前端重构：4-Tab 云数据库设置页与双语对齐

参考 Modern Web Guidance 的无障碍标签页（Tabs）与登录/注册表单（Autofill Sign-in / Sign-up）最佳实践，将原先 1199 行的单文件设置页解耦为薄壳容器与 4 个子标签模块：

- **桥接扩展**：
  - [httpClient.ts](../../../src/web-next/src/bridge/httpClient.ts)：为 `apiGet` 补充 `timeoutMs` 与 `headers` 可选参数支持，为 `ApiPostOptions` 补充 `headers` 支持。
  - [cloudDb.ts](../../../src/web-next/src/bridge/domains/cloudDb.ts)：扩展 `CloudDbProfileId = 'viral' | 'bacterial' | 'auth'`，新增 Phase 2B 拉取（含 `cloud_db_pull_progress`）、Phase 2C 策略/调度器/哈希对账/冲突处置/合库预检及全部 Auth 域强类型接口（零 `any`、零 `console.log`）。
- **四标签视图与组合式函数**：
  - [CloudDbPanel.vue](../../../src/web-next/src/components/settings/CloudDbPanel.vue) + [cloudDbPanel.css](../../../src/web-next/src/components/settings/cloudDbPanel.css)：薄壳顶部摘要与无障碍单行 `tablist`（支持 `ArrowLeft`/`ArrowRight`/`Home`/`End` 键盘焦点切换、`::after` `border-block-end` 底部激活条、`hidden` 面板、冲突角标与待机徽章）。
  - Tab 1 [CloudDbConnectionsTab.vue](../../../src/web-next/src/components/settings/cloud_db/CloudDbConnectionsTab.vue) + [useCloudDbConnections.ts](../../../src/web-next/src/components/settings/cloud_db/useCloudDbConnections.ts)：管理细菌/病毒/用户服务 3 槽位配置、`<details>` 高级连接池折叠、连通测试、结构检查与幂等初始化、`sys` 库警示与双库一致性巡检（排除 `auth` 槽位）。
  - Tab 2 [CloudDbSyncTab.vue](../../../src/web-next/src/components/settings/cloud_db/CloudDbSyncTab.vue) + [useCloudDbSync.ts](../../../src/web-next/src/components/settings/cloud_db/useCloudDbSync.ts)：全局同步总开关、一键只读保护开关、操作员 (`updated_by`) 保存、后台防抖与退避调度器状态/控制、推拉实时进度条（250ms 流畅耗时计时）、影子拉取对比、哈希对账自愈与合库预检。
  - Tab 3 [CloudDbConflictsTab.vue](../../../src/web-next/src/components/settings/cloud_db/CloudDbConflictsTab.vue)：Outbox 四态统计、拉取游标表格与未决冲突人工处置（`adopt_cloud` / `force_local` / `dismiss`，禁止不可强覆盖类型误操作）。
  - Tab 4 [CloudDbAuthTab.vue](../../../src/web-next/src/components/settings/cloud_db/CloudDbAuthTab.vue) + [useCloudDbAuth.ts](../../../src/web-next/src/components/settings/cloud_db/useCloudDbAuth.ts)：展示醒目「未启用（待机中）」横幅与集群就绪引导、启用总开关确认、符合 `<form>`/`<label for>`/`autocomplete="username|current-password|new-password"` 与显示密码切换的管理员初始化、试登录、新建用户、改密及用户启停表格。
- **双语与测试**：
  - [zh_CN/shell.json](../../../src/resources/locales/zh_CN/shell.json) 与 [en_US/shell.json](../../../src/resources/locales/en_US/shell.json) 实现 `cloud_db.*` 键 1:1 严格对称。
  - [CloudDbPanel.test.ts](../../../src/web-next/src/components/settings/__tests__/CloudDbPanel.test.ts) 适配 4-Tab 交互并新增 `auth` 第 3 槽位、Phase 2B/2C 控制台、冲突处置与默认待机认证测试。

---

## 4. TiDB Cloud 集群控制台操作实况

- 两次通过 `browser` 子智能体尝试访问 `https://tidbcloud.com/console/clusters` 执行旧错误集群删除与新建 `biobank-auth` 集群均因本机 Chrome 未开启远程调试（缺失 `<Chrome User Data>\DevToolsActivePort`）而即时中止，**未对线上现役业务集群（`gateway01.ap-southeast-1.prod.alicloud.tidbcloud.com`）执行任何远端变更**。
- 待本机 Chrome 开启 `chrome://inspect/#remote-debugging` 并登录 TiDB Cloud Console 后，即可恢复执行两旧错误集群清理与 `biobank-auth` 创建，并在设置页 Tab 1「用户服务云数据库」录入连接与密码。

---

## 5. 质量门禁实测记录

| 门禁检查项 | 执行范围 / 命令 | 实测结果 |
| :--- | :--- | :--- |
| 版本单一事实源 | `node scripts/sync_version.mjs --set 2.7.19` & `--check` | 4 处版本文件均同步为 `2.7.19` |
| 后端代码静态检查 | `ruff check` & `ruff check --select C901 (max=25)` | `All checks passed!` |
| 后端类型检查 | `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json` | `0 errors, 0 warnings, 0 informations` |
| 后端云库与安全守卫单测 | `pytest`（15 份 `test_cloud_db_*.py` + `test_repo_hygiene.py` + `test_static_safety_guards.py`） | `140 passed` |
| 前端 Lint 与类型检查 | `npx eslint ...` & `npx vue-tsc --noEmit` | `0 errors` |
| 前端单元测试与生产构建 | `npx vitest run src/components/settings/__tests__/CloudDbPanel.test.ts` & `npm run build` | `16 passed`，`vite build`（1314 modules）成功 |
