# 设置页云端数据库配置与只读连通性检测研发记录

## 1. 范围与设计边界

- **功能目标**：在「设置」页面新增「云端数据库」独立配置面板，集中管理细菌（`bacterial`）与病毒（`viral`）两个云托管数据库连接槽位（支持 TiDB Cloud Serverless 与标准 MySQL 8.0/MariaDB）、连接池与超时参数配置、密钥隔离保存以及只读连通性诊断。
- **范围边界**：本次仅覆盖数据库连接配置、凭据安全存储与只读探活，暂不设计云库业务表结构与数据同步逻辑；所有默认连接字段保持留空，绝不硬编码真实集群主机、账号或密码。

## 2. 安全隔离与依赖同步

- **密钥隔离**：密码与 `config.json` 严格分离，明文凭据集中存储于 `<PROJECT_ROOT>/storage/cloud_db/.cloud_db_secrets.json`（原子替换写入，非 Windows 设 `0600` 权限）；已加入 [`.gitignore`](../../../.gitignore) 与 [`electron-shell/main.js`](../../../electron-shell/main.js) `SENSITIVE_BASENAMES` 读取黑名单；对外接口与前端仅返回 `has_password` 与 `password_masked` 脱敏串。
- **依赖同步**：在 [`requirements.txt`](../../../requirements.txt) 与 [`src/utils/dependency_manifest.py`](../../../src/utils/dependency_manifest.py)（`FEATURE_MODULE_MAP`）同步登记 `PyMySQL`、`cryptography` 与 `certifi`；`pymysql` 采用函数内延迟导入，在依赖缺失时优雅降级返回 `error_code="driver_missing"`。

## 3. 后端服务与薄路由

- [`src/backend/services/cloud_db_config_service.py`](../../../src/backend/services/cloud_db_config_service.py)：
  - `CloudDbSecretStore`：复用 `mask_secret` 实现线程安全密码存取与脱敏；
  - `CloudDbConfigService`：预置 `viral`（推荐库 `biobank_viral`）与 `bacterial`（推荐库 `biobank_bacterial`）槽位；支持留空密码保存保留旧密钥、参数边界裁剪（超时/连接池/重试次数）以及只读连通性探活（DNS 解析与 `198.18.0.0/15` / 回环 Fake-IP 识别、TLS 校验模式、`SELECT VERSION(), CURRENT_USER(), DATABASE()`、`Ssl_version`/`Ssl_cipher`、`wait_timeout` 与独立计时的 `SELECT 1`，并在选用 `sys` 库时附带非阻塞建议提醒）。
- [`src/backend/routes/settings.py`](../../../src/backend/routes/settings.py)：新增 `GET /api/settings/cloud_databases`、`POST /api/settings/cloud_databases/{profile_id}`、`POST /api/settings/cloud_databases/{profile_id}/test`、`DELETE /api/settings/cloud_databases/{profile_id}/secret` 四个薄路由并接入 `data_updated` 广播。

## 4. 双语词条、桥接与前端界面

- **双语词条**：在 [`src/resources/locales/zh_CN/shell.json`](../../../src/resources/locales/zh_CN/shell.json) 与 [`src/resources/locales/en_US/shell.json`](../../../src/resources/locales/en_US/shell.json) 补齐对称的 `settings.panel.cloud_db` 及 `cloud_db.*` 词条。
- **桥接与组合式逻辑**：新增 [`src/web-next/src/bridge/domains/cloudDb.ts`](../../../src/web-next/src/bridge/domains/cloudDb.ts) 并混入 [`src/web-next/src/bridge/electron-bridge.ts`](../../../src/web-next/src/bridge/electron-bridge.ts)；逻辑下沉至 [`src/web-next/src/components/settings/useCloudDbPanel.ts`](../../../src/web-next/src/components/settings/useCloudDbPanel.ts)。
- **界面与集成**：新增 [`src/web-next/src/components/settings/CloudDbPanel.vue`](../../../src/web-next/src/components/settings/CloudDbPanel.vue) 与 [`cloudDbPanel.css`](../../../src/web-next/src/components/settings/cloudDbPanel.css)，挂载至 [`src/web-next/src/views/SettingsView.vue`](../../../src/web-next/src/views/SettingsView.vue) 侧边栏「本地数据库」之后；所有非提交按钮明确 `type="button"`，清空密钥走 `useConfirmDialog()` 确认。

## 5. 测试补齐与全栈验证

- **新增测试**：[`tests/test_cloud_db_config.py`](../../../tests/test_cloud_db_config.py)（6 项用例覆盖默认空配置、密码隔离与保留、边界校验、Mock 测通与 `sys` 提醒、缺驱动降级与 FastAPI 路由）及 [`CloudDbPanel.test.ts`](../../../src/web-next/src/components/settings/__tests__/CloudDbPanel.test.ts)（2 项用例覆盖卡片渲染、空态提醒、脱敏徽章、保存保留密码、测通诊断回显与确认清空密码）。
- **验证结果**：
  - 后端：`ruff check`、`C901 <= 25`、`npx pyright`（`0 errors, 0 warnings, 0 informations`）通过；`pytest tests/test_cloud_db_config.py tests/test_repo_hygiene.py tests/test_static_safety_guards.py tests/test_core_layer_and_task_db.py -q`（`40 passed in 18.41s`）通过；`verify_and_install_deps.py --preflight-json` 返回 `ok=true, missing_core=[], missing_feature=[]`。
  - Electron 与前端：`node --check electron-shell/main.js`、`npm --prefix src/web-next run lint:electron`、`eslint` 通过；`vitest run CloudDbPanel.test.ts DatabasePanel.test.ts`（`2 passed (2)`，共计 `4 passed`）通过；`npm run build`（`vue-tsc -b && vite build`，耗时 `20.31s`）构建成功。
