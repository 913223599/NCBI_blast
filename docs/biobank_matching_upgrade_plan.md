# 菌毒种库卡片多功能页重构、配型谱与在线文档插件体系实施计划

> 状态：已完成并通过全仓 CI 门禁验收
> 启动时间：2026-12-01
> 基线版本：`2.2.1`
> 过程留档：[biobank_matching_upgrade_record.md](biobank_matching_upgrade_record.md)

---

## 一、需求目标与架构决策

### 1. 菌毒种库 6 卡片多功能页（`WorkbenchHubLayout.vue` 3x2 网格）
- `/strain`：菌毒种库卡片多功能总览（保持旧路由向后兼容）
- `/strain/storage`：保藏与冰箱拓扑（4 级钻取、拖拽入库、消除双详情弹窗与重复刷新）
- `/strain/catalog`：菌毒种台账与入库（高级筛选表、快速逻辑入库、批量导入、FASTA/NCBI 导入、多格式导出与基因组关联徽章）
- `/strain/matching`：菌株-噬菌体配型谱中心（实验面板、二维交互矩阵、点滴法/EOP/OD600 生长曲线、本地附件归档、覆盖度与最小鸡尾酒组合试算、干湿基因组联动）
- `/strain/connectors`：在线文档与数据插件中心（腾讯文档 OpenAPI OAuth2、剪贴板/本地同步目录、飞书多维表格、按需插件启停/依赖安装/本地 ZIP 与 HTTPS+SHA-256 远程插件扩展、同步 Diff 与本地快照）
- `/strain/analytics`：在库统计与资产看板（冰箱使用率、物种/来源分布、测序覆盖率、配型阳性覆盖概览与传代效价预警）
- `/strain/taxonomy`：编码词典与分类规范（14 位编号字典、来源码、AI 翻译与 NCBI 分类校核、计数器维护）

### 2. 配型谱数据模型与本地资料储存
在保持 `database/strain.db` 既有表结构与 5 个既有索引 100% 兼容的前提下，通过 `src/backend/services/biobank/schema.py` 幂等扩展：
- 扩展 `phage_host_assays`：`panel_id`, `phage_name`, `condition_json`, `replicate_index`, `growth_inhibition_pct`, `auc_ratio`, `od_curve_json`, `source_type`, `source_connector_id`, `external_row_key`, `synced_at`, `is_verified` 及对应索引。
- 新增 `matching_panels`：配型实验批次与条件元数据。
- 新增 `biobank_attachments`：平板/噬斑照片、原始 Excel/PDF 附件索引，文件安全落盘于 `storage/biobank/attachments/<entity_type>/<entity_id>/`，仅存相对路径与 SHA-256。
- 新增 `biobank_connectors` 与 `biobank_sync_runs`：数据源连接器配置、列映射模板与同步审计/本地快照索引（`storage/biobank/snapshots/`）。

### 3. 在线文档连接器与可配置插件架构
- `BaseDocConnector(ABC)` + `ConnectorManifest` 声明式配置 Schema。
- 内置 4 大连接器：`tencent_docs_openapi`、`clipboard_tabular`、`local_file_sync`、`feishu_bitable`。
- 密钥与 Token 隔离存储于 `storage/biobank/.biobank_secrets.json`（纳入 `.gitignore` 与 `electron-shell/main.js` `SENSITIVE_BASENAMES` 拦截），API 仅返回脱敏掩码。
- 插件扩展：内置目录按需启停 + 白名单受控依赖安装 + 本地 `.zip` 包安全解压（`archive_guard.safe_extract_zip`）+ HTTPS 远程插件清单 URL 拉取与强制 SHA-256 校验安装。

---

## 二、分波次实施路线

- **Wave 1（后端底座与路由，2 路并行）**：
  - W1-A：`src/backend/services/biobank/{schema,matching_store,matching_analytics,genomic_bridge,storage_archive}.py` + `src/backend/routes/biobank_matching.py` + `tests/test_biobank_matching_and_archive.py`
  - W1-B：`src/backend/services/biobank/{secret_store,sync_pipeline}.py` + `src/backend/services/biobank/connectors/` + `src/backend/routes/biobank_connectors.py` + `.gitignore`/`electron-shell/main.js` + `tests/test_biobank_connectors_and_plugins.py`
- **Wave 2（前端工作台与双新模块，3 路并行）**：
  - 前置共享契约：桥接域 `biobankMatching.ts` & `biobankConnectors.ts`、`WorkbenchHubCard.vue`、双语词典 `strain.json` & `shell.json`、路由与命令面板。
  - W2-A：`StrainView.vue` 重构 + `storage`/`catalog`/`analytics`/`taxonomy` 子模块 + 清理 10 个零引用孤儿文件。
  - W2-B：`src/web-next/src/views/Strain/modules/matching/` 完整配型谱工作台 + 单测。
  - W2-C：`src/web-next/src/views/Strain/modules/connectors/` 完整在线文档与插件工作台 + 单测。
- **Wave 3（跨模块闭环、留档与全仓 CI 门禁验收）**：
  - 补齐 `Annotation` / `PhageDiscovery` / `PhageStructure` / `PanGenomics` / `Phylo` / `HostMatrixTool` 双向关联与回写；
  - 执行全仓后端 `ruff`、`pyright`、`pytest -m offline` 及 Electron + 前端 `lint:electron`、`lint`、`vitest --run`、`build` 全部门禁并记录验收数字。
