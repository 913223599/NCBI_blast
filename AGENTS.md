# NCBI Bio-Station 项目架构与协作契约

本项目是融合生信流水线、样本资产库与桌面客户端的多层工程。本文件仅定义项目特有的硬约束与工作区技能索引（全局编码准则已在用户级规则生效）。

## 1. 工程技术栈与核心目录

- **Python Sidecar 后端 (`src/`)**：FastAPI (`src/backend/api_server.py`)、领域核心与持久化底座 (`src/core/`)、注释/泛基因组/结构预测 (`src/analysis/`)、基因组组装 (`src/assembly/`)、系统发育分析 (`src/phylo/`)。
- **Vue 3 前端 (`src/web-next/`)**：TypeScript + Vite + Pinia + Vue Router，桥接封装位于 `src/web-next/src/bridge/`，静态打包输出至 `src/web-next/dist/`。
- **Electron 35 桌面壳 (`electron-shell/`)**：`main.js`、`preload.js`、`dev-runner.js`、`electron-builder.config.js`。
- **版本单一事实源**：根目录 [version.json](version.json)，通过 [scripts/sync_version.mjs](scripts/sync_version.mjs) 同步全部清单。

## 2. 架构与安全硬约束（门禁自动拦截）

1. **单向依赖红线**：`src/core/` 严禁导入 `src/backend/`；`src/backend/routes/` 保持薄路由并严禁反向导入 `src.backend.api_server`。
2. **远程与归档安全**：所有外部 HTTP/HTTPS 请求必须经由 [src/core/http_guard.py](src/core/http_guard.py)；所有 ZIP/TAR 解压必须经由 [src/utils/archive_guard.py](src/utils/archive_guard.py)（严禁裸 `extractall()`）。
3. **离线 CI 兼容**：重型可选库（`playwright`、`openpyxl`、`torch`、`pyrodigal`、`scipy`、`pandas`）须在函数内部延迟导入并提供可运行降级路径，确保 `pytest -m offline` 无额外包也能独立运行。
4. **隐私与敏感数据**：禁止将 `config.json`、`mail_config.json`、真实企业文档 URL/File ID 或个人邮箱写入示例、测试或提交历史。

## 3. `docs/` 文档分类与索引规范

- 根目录仅保留 [docs/INDEX.md](docs/INDEX.md) 与 [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md)（测试强校验 `docs/INDEX.md` 与 `docs/archive/label_display_mode_fix_report.md` 不可移动）。
- 新增文档按职责归入：`docs/specs/`（长期规范）、`docs/plans/`（实施计划）、`docs/records/<domain>/`（`biobank/`、`phage_and_bio/`、`engineering/` 留档）、`docs/troubleshooting/`（专题排错）、`docs/archive/`（历史归档），并同步更新 [docs/INDEX.md](docs/INDEX.md)。

## 4. 工作区核心 Skills 路由

按当前任务类型启用对应工作区 Skill（位于 `.agents/skills/`）：

- **编写/重构代码、查修静态错误、执行前后端验证**：启用 [project-standards](.agents/skills/project-standards/SKILL.md)
- **修改版本号、执行提交前核查或桌面端打包发布**：启用 [release-and-versioning](.agents/skills/release-and-versioning/SKILL.md)
- **菌毒种库、配型谱、在线文档插件或菌株编码排布**：启用 [biobank-domain-workflow](.agents/skills/biobank-domain-workflow/SKILL.md)
