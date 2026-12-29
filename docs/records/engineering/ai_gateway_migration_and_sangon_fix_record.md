# 统一 AI 网关迁移与生工 16S 流转修复留档

日期：2026-12-29

## 1. 任务背景

1. **生工 16S -> 检测报告流转 400 修复**：用户点击「发送到检测报告」时，`POST /api/other_tools/detection_report/import/from-sangon` 返回 HTTP 400（提示订单目录尚未生成 `16S鉴定结果.csv`）。
2. **迁移优化 `F:\通用AI接口`**：原独立检测报告项目关联使用了 `F:\通用AI接口`（第二代通用 AI 任务网关、有界 DAG 编排器与多平台网页执行器）。需完整迁入 NCBI Bio-Station 并升格为平台级公共服务，源目录全程只读不改动。

## 2. 问题根因与修复内容

### 2.1 生工 16S -> 检测报告 400 修复
- **根因**：生工 16S 导出路径位于订单子目录 `BLAST结果/16S鉴定结果.csv` 而非订单根目录；且导出 CSV 含 `测序失败` 行（拉丁文列为 `测序失败`，相似度列为 `-`），前导短横样本号（如 `-5`）存在被误截断风险。
- **改动**：
  - `src/analysis/detection_report/sangon_bridge.py`：按 `BLAST结果/16S鉴定结果.csv` -> `16S鉴定结果.csv` -> `BLAST结果/*鉴定结果*.csv` -> `*鉴定结果*.csv` 顺序解析。
  - `src/analysis/detection_report/constants.py`：扩展 `NO_HIT_RE` 匹配 `测序失败|处理中|sequencing\s*fail`；修复 `group_id_from_sample` 对前导短横样本号的保留逻辑。
  - `src/analysis/detection_report/flags_and_summary.py`：`compute_flags` 同步核查 `species` 与 `latin` 字段中的 `测序失败`。
  - `src/backend/routes/other_tools_modules/detection_report_routes.py`：对 `order_name` 增加路径穿越防护。
  - `src/web-next/src/views/OtherTools/modules/sangon_16s/useSangonPipeline.ts`：流转导入前先 `await flushOriginalCodesSave(true)`。
- **测试**：`tests/test_detection_report_api_and_migration.py` 新增 `test_sangon_bridge_reads_blast_subdir_and_sequencing_failed_rows`。

### 2.2 `F:\通用AI接口` 迁移重构
- **静态资源提取**：从 `browser_bridge/` 提取并脱敏改造 10 个文件至 `src/resources/ai_gateway/`（移除写死端口 `8765`，统一走 `/api/ai-gateway/bridge/*` 与双令牌头）。
- **零上层依赖核心层**：新增 `src/core/ai_gateway/`（`__init__.py`、`schemas.py`、`providers.py`、`store.py`、`orchestrator.py`、`scheduler.py`），外部 HTTP 校验经 `src.core.http_guard`，事件唤醒替代 200ms 忙等轮询。
- **服务端挂载**：新增 `src/backend/services/ai_gateway_service.py` 与 `src/backend/routes/ai_gateway.py`；在 `src/backend/api_server.py` 挂载路由并接入启动/关闭/崩溃自愈钩子。修复 `ai_gateway_service.py` 中 `PROJECT_ROOT` 层级错误（`parents[2]` -> `parents[3]`）。
- **检测报告协同接入**：在 `detection_report_schemas.py` 与 `detection_report_routes.py` 新增 `/ai/gateway-generate`、`/ai/collaborative-review`、`GET /ai/collaborative-review/{run_id}` 与 `POST /ai/collaborative-review/{run_id}/resume`。
- **Electron 35 多平台隔离执行器池**：在 `electron-shell/ai_helper_window.js` 新增 `AiGatewayWorkerPool`（每平台独立 `persist:ai-gateway-<provider>` 与 Write-Ahead Journal），更新 `main.js`、`preload.js` 与 `src/web-next/src/types/electron.d.ts`。
- **前端界面升级**：更新 `detectionReportTypes.ts`、`detectionReportApi.ts`、`useDetectionReport.ts`、`StepAiKnowledgeReview.vue`、`DetectionReportPipelineModule.vue`，接入 7 平台执行器控制、新版扩展 ZIP 下载以及多模型协同撰写与审校 DAG 面板（含不确定状态显式确认续跑）。
- **帮助与索引同步**：更新中英文 `resources/help/automation_pipelines.md`、`docs/specs/ai_gateway_spec.md` 与 `docs/INDEX.md`。

### 2.3 检测报告工作台全界面 UI 精修与样式穿透修复
- **根因**：`DetectionReportPipelineModule.vue` 原先使用 `<style scoped src="./detection_report/detectionReport.css"></style>`，导致 6 个子组件内的 `.dr-*` 样式无法命中，出现按钮黏连、表单挤压、表格无间距与样本组胶囊糊成一串的问题。
- **改动**：
  - 改为直接 `import './detection_report/detectionReport.css'`，为活动步骤添加 `aria-current="step"` 并补充底部「上一步 / 下一步」步进栏。
  - 重构 `detectionReport.css`（全量收口在 `.dr-root` / `.dr-dialog` 命名空间内），对齐 Bio-Station 全局浅色科研设计体系（主色 `#2563eb`、白底卡片 + `12px` 圆角 + `#e2e8f0` 边框），补齐粘性表头、滚动容器、独立按钮/输入框/多选胶囊/分段标签条/双列执行器卡片及原生 `<dialog>` 防滚动穿透样式。
  - 精修 6 个子组件：`ReportProjectBar.vue`（柔和红边危险按钮、原生弹窗 `aria-labelledby`/`closedby="any"` 与分层布局）、`StepImportAndMeta.vue`（拆双卡片、上传图标与键盘可操作性、3 列对齐网格）、`StepGroupingAndReview.vue`（4 格 KPI 概览条、表格 `role="region"` 与紧凑输入、左边框文献详情卡）、`StepPhotoManager.vue`（容量胶囊、独立样本组多选胶囊）、`StepAiKnowledgeReview.vue`（去除内部代号、分段标签条、中文友好通道名、双列隔离执行器卡片网格、卡片化参考资料行）、`StepPreviewAndExport.vue`（双列门禁清单、分组导出栏、折叠式自定义摘要覆盖与首屏大尺寸预览框）。

## 3. 安全排除项

- 未复制 `F:\通用AI接口\qa/`、`runtime/`（C# exe/DLL）、`.venv/`、`data/`、`dist/`。
- 源目录 `F:\检测报告` 与 `F:\通用AI接口` 保持只读未修改。
- 新增 Python 第三方依赖数量：0（全部复用现有 `fastapi`/`uvicorn`/`httpx`/`pydantic`）。

## 4. 验证记录（v2.7.154）

- `node scripts/sync_version.mjs --check`：`version.json` 与 3 份 `package.json` 均为 `2.7.154`，4 处运行时兜底无硬编码。
- `verify_and_install_deps.py --preflight-json`：`ok=true`, `missing_core=[]`, `missing_feature=[]`。
- `python -m ruff check src tests`：`All checks passed!`。
- `pyright -p pyrightconfig.ci.json` 与定向 `pyright`（`src/core/ai_gateway`、AI 网关路由/服务、`src/analysis/detection_report`、`detection_report_routes.py`）：均 `0 errors, 0 warnings, 0 informations`。
- `pytest -m offline -q`：`1014 passed, 1 skipped`；仅 1 条无关存量测试失败（`tests/test_storage_maintenance.py::test_delete_syncs_all_module_databases_and_strain_links`，单独复跑同样报 `no such table: records`），未越界修改。
- Electron 语法检查 + `lint:electron`：0 errors。
- 前端：`vitest run src/views/OtherTools/__tests__/`（`4 passed / 11 passed`）、`npm run lint`（0 errors）、`npm run build`（`vue-tsc -b && vite build` 成功）。
- 敏感文件追踪检查：`git ls-files config.json mail_config.json detection_report_config.json .idea` 无输出。

## 5. v2.7.155 检测报告工作台迭代与预览修复留档

- **质控/空白/对照自动识别与联动**：升级 `constants.py` 中 `CONTROL_NAME_RE`（覆盖 `质控`/`空白`/`对照`/`阴性`/`阳性`/`QC`/`NC`/`PC`/`CK`），新增 `is_control_name()` 与 `infer_control_category()`；导入、重命名分组及前端修改名称/材料类型时自动切换为 `control`、`不适用` 及对应对照类别。
- **测序失败与未匹配自动预填**：新增 `is_sequencing_failed()`、`extract_sequencing_fail_reason()` 与 `prefill_no_hit_row()`，按普通样本与质控样本分别预填 `测序失败` / `未匹配` 标签与带原因说明的备注（不覆盖人工备注）。
- **8 标签精简与完整病原资料库迁移协同**：将 `TAGS` 精简为 8 个标准标签，提供 `LEGACY_TAG_MAP` 与 `normalize_tag()` 无损兼容旧数据；补齐 `POST /animal-knowledge/seed` 与 `GET /animal-knowledge/export`；新增 `PathogenLibraryPanel.vue`（内置 138 菌种/79 文献库、本地病原与宿主关联、宿主标注记忆三标签）；复核页接入病原库协同摘要条、建议列、单条/批量采用与「维护该菌宿主资料」直达。
- **通用「同上」组件与多处复用**：新增 `src/web-next/src/utils/copyAbove.ts`（含跳过质控/测序失败行、首行向下填充与撤销快照）与 `src/web-next/src/components/common/CopyAboveButton.vue`，复用至分组表、复核表、收样日期及附图图注。
- **默认实验方法与实际 16S 数据库元数据**：更新 `detection_report_config.default.json`、`paths.py`、`importer.py` 与 `demo.json`；默认检测方法改为细菌分离纯化、16S rRNA 扩增子 PCR 与 Sanger 测序比对说明；新增 `resolve_actual_16s_database_text()` 自动读取本地 `database/16S/ncbi/16S_ribosomal_RNA-nucl-metadata.json` 元数据，并自动升级旧占位配置文案。
- **彻底移除旧目录迁移代码与按钮**：删除 `src/analysis/detection_report/legacy_migrator.py`，清理 `POST /migrate-legacy`、`DetectionReportLegacyMigrateRequest`、前端弹窗/按钮/API/类型及中英文帮助说明。
- **九主题标题与提示词自然化改造及向后兼容**：重写 `knowledge_prompt.md` 与 `knowledge_template.json` 为直白自然的表达（新 9 主题：`重点检出解读`/`常见风险与影响`/`样本情况说明`/`16S 鉴定局限`/`数量与对比说明`/`质控情况说明`/`建议优先核查`/`建议补充检查`/`结果参考提醒`），同步更新 `StepAiKnowledgeReview.vue`；`knowledge_contract.py` 增加 `LEGACY_TOPIC_ALIASES`、`canonical_topic()`、`_topic_prefixes()` 与基于 `mtime_ns` 的缓存刷新，兼容旧项目与旧回包。
- **修复报告预览页无法预览问题**：在 `electron-shell/main.js` 开发态与生产态 CSP 均补齐 `frame-src 'self' blob: http://127.0.0.1:${API_PORT} http://localhost:${API_PORT}`；在 `detectionReportApi.ts` 新增 `fetchPreviewHtml()`，并在 `StepPreviewAndExport.vue` 改用 `fetch(..., { cache: 'no-store' })` + `<iframe :srcdoc="previewHtml" sandbox="allow-same-origin">` 渲染（含防竞态序号、加载态、错误详情与重试按钮）。
