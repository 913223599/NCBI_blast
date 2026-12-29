# 自动化流水线与检测报告迭代修复留档（v2.7.156 – v2.7.159）

日期：2026-12-29

本文档补齐 `v2.7.156` – `v2.7.159` 四次提交的工程留档，涵盖 16S 检测报告工作台增强、生工 16S 跨设备订单明细同步修复、系统 LLM 配置解析统一与网页版 AI 发送回调全链路修复。

## 1. v2.7.156（`0e01212`）：旧项目自愈、实时宿主识别与 6×6 cm 双栏附图裁切

- **旧报告项目加载自愈**：在 `src/analysis/detection_report/project_store.py` 实现 `heal_project_defaults()`，加载历史项目时自动补齐缺省检测方法/数据库说明、归并旧标签、补全质控与测序失败默认字段。
- **Step 1 宿主最长别名实时识别**：`GET /api/other_tools/detection_report/overview` 下发 `hosts` 列表；`StepImportAndMeta.vue` 根据输入宿主名按最长别名实时推导养殖类别并在横幅反馈。
- **复核按钮与提示去黑话**：移除面向用户的内部术语（如「未人工项」），采用操作按钮改为「按病原库自动填充」。
- **附图默认 6.0×6.0 cm 方形与拖动裁切**：
  - `src/analysis/detection_report/photos.py` 新增 `default_square_crop()`、`normalize_crop()`、`normalize_photo_size_cm()` 与 `render_cropped_photo_bytes()`，默认居中最大正方形裁切、`6.0 × 6.0 cm`。
  - `content_tree.py`、`docx_renderer.py`、`html_renderer.py` 支持 `width_cm <= 7.8` 的相邻附图自动双栏并排（DOCX 精确写入 EMU 尺寸与双栏网格）。
  - 新增 `PhotoCropDialog.vue` 支持四边/四角拖动裁切框、框内平移及 `1:1` / `4:3` / `3:4` / 自由比例预设。

## 2. v2.7.157（`7497f2f`）：多选快速确认、生工原始编号与工作台精简

- **工作台交互精简**：双语标题精简为「16S 检测报告工作台」；Step 1 合并重复保存按钮为唯一「保存」；复核页「查看」资料改为原生 `<dialog>` 模态弹窗（避免页面上下跳转）；移除「按首行填充」按钮及 `copyAbove.ts` 中 `planFillDown`。
- **分组多选快速确认与 Shift 连续勾选**：`StepGroupingAndReview.vue` 补齐范围起止确认、全选、反选、清空工具条及三处 Shift 连续勾选联动。
- **打通生工 16S `original_code`**：`src/analysis/detection_report/sangon_bridge.py` 轻量读取订单目录下 `.sangon_order_manifest.json` 映射（严守不导 `src/backend/` 单向依赖），`importer.py` 与 `StepGroupingAndReview.vue` 保留并展示「原始编号」可编辑列。
- **对外报告测序失败脱敏初步实现**：统一对外展示名称，避免暴露原始内部提示。

## 3. v2.7.158（`5b33913`）：保留测序失败记录与客观专业技术文案

- **撤销测序失败自动排除**：按实际检测样本量如实纳入统计与附录 A/C（做了多少写多少）。
- **客观化转写生工内部沟通语**：`constants.py` 中 `format_sequencing_fail_note()` 与 `content_tree.py` 统一将「浓度低」「已测序2次，建议重新送样 重新反应」等内部沟通语转写为「模板浓度偏低，未获得有效测序信号」「测序峰图存在杂峰或套峰，未获得有效可读序列」「未获得有效可读序列」「质控样本未获得有效可读序列，暂不能作为有效阴性对照」等客观技术说明。
- **复杂度治理与历史误排除恢复**：将 `heal_project_defaults()` 拆分为 `_heal_meta` / `_heal_groups` / `_heal_row`（消除 `ruff C901` 告警），并在加载时自动恢复上一版误排除的未确认测序失败分组。

## 4. v2.7.159（`de53c74`）：生工明细同步、附图旋转选样与报告 AI 全链路修复

### 4.1 生工 16S 跨设备缺号明细同步修复
- **根因**：部分跨设备历史订单缺失 `.sangon_mail_index.json` 链接缓存，前端隐藏了同步入口；顶部批量同步未遵循当前勾选订单且邮箱扫描存在 20 条分页截断。
- **修复**：
  - `src/backend/services/other_tools/sangon_mail_scanner.py` 新增 `backfill_sangon_order_links()`，按缺失链接订单号全量扫描通知邮件头（不改 `_enrich_page_mail_bodies()` 日常去重契约），定向提取 `cx_order_id` / `download_url` 并持久化写回 `.sangon_mail_index.json`。
  - `sangon_downloader.py`、`sangon_16s_routes.py`、`sangon_pipeline_runner.py` 传入 `include_missing_url=True` 与 `root_path`，运行前按需自动回填缺失链接；无链接目标记录 `skipped_no_url` 并计入 `skipped_count`，全缺链接时不拉起无头浏览器。
  - `Sangon16SPipelineModule.vue` 顶部「更多与设置」同步按钮严格遵循 `checkedOrderNames`；缺号横幅与行尾菜单中的同步入口移除链接存在性隐藏条件，始终可见。

### 4.2 样本附图物理旋转与卡片级所属样本选择
- `src/analysis/detection_report/photos.py` 新增 `_rotate_crop()` 与 `rotate_photo()`（支持 90 / -90 / 180 / 270 度，Pillow `ROTATE_270` 对应顺时针 90 度），原子覆写 JPEG、重算 `sha256` / `size_bytes` / 宽高并同步旋转归一化裁切框。
- `detection_report_schemas.py` 与 `detection_report_routes.py` 新增 `DetectionReportPhotoRotateRequest` 与 `POST /photos/rotate`。
- 前端 `useDetectionReport.ts` 新增串行批量上传 `handleUploadPhotos()`（防止多选并发写覆盖丢图）与 `handleRotatePhoto()`；`StepPhotoManager.vue` 每张卡片下增加图片类型切换、所属样本胶囊多选（含「本批整体」与「同上」按钮）与左转/右转按钮，缩略图 URL 携带 `sha256` 前缀破缓存；`PhotoCropDialog.vue` 工具栏增加左转/右转 90 度并在打开状态下原地刷新画布。

### 4.3 系统 LLM 配置解析统一与兼容接口修复
- **根因**：Bio-Station 主配置将密钥存放在 `api_keys.dashscope`、模型存放在 `advanced_settings.ai_model`，而检测报告直连与网关此前误读顶层字段导致始终读不到配置。
- **修复**：
  - 新建零上层依赖模块 `src/core/llm_config.py`，统一解析 `api_keys.dashscope`（兼容 `openai` / `deepseek` / `llm`、旧顶层字段及环境变量兜底）与 `advanced_settings.ai_model`，提供 `strip_think_tags()` 剥离 `<think>...</think>` 与 `format_llm_http_error()` 生成中文诊断信息。
  - `ai_llm_client.py` 接入统一解析、新增脱敏 `get_llm_status()`、缺 `openai` SDK 自动回退 `httpx`、推理模型跳过不兼容的 `temperature`；`ai_bridge.py` 的 `recognize()` 解析前先清洗 `<think>` 标签。
  - `src/core/ai_gateway/providers.py` 与 `ai_gateway_service.py` 为 `http_default` 接入动态配置解析器，系统设置改动立即生效无需重启。
  - `/overview` 下发脱敏 `llm_status`；`/ai/llm-generate` 移入 `starlette` 线程池执行避免阻塞事件循环。

### 4.4 网页版 AI 发送与回调全链路修复（对齐原 `HelperHost.cs` / `Host.cs`）
- **根因**：千问 ID 失配（`web_qwen` vs `web_qianwen`）；`AiGatewayWorkerPool` 未拼接 `AIGW-<task_id>` 标记导致轮询传空 `marker`；`loadURL` 后无 SPA 就绪等待与脚本重注；单平台窗口与协同执行器 `partition` 不互通；`extractor.js` 未严格校对 `task_id`；后端长阻塞 55 秒且把外层任务 ID 错传给内层 JSON 校验；扩展 `background.js` 误读 `j.error` 而非 `j.detail`。
- **修复**：
  - `electron-shell/ai_helper_window.js` 统一 `web_qianwen`，新增并导出 `buildWirePrompt()` 与 `resolvePlatformPartition()`（共享 `persist:ai-gateway-web_<platform>` 登录态）；`AiGatewayWorkerPool._executeTask` 补齐首页导航、SPA 就绪等待（最长 25 秒，需登录/验证弹窗等待 90 秒）、清理旧草稿/新开对话、6 轮准备与发送确认（发送前落盘 Write-Ahead Journal）、每轮按需重注 `page_actions.js` 与 15 秒心跳保活；`AiHelperWindowManager.runBackgroundTask` 补齐 SPA 等待、弹窗续跑、6 轮填入确认（Gemini 回退 `Enter`）、`ack` 核对与严格校验 `extracted.task_id === taskId`。
  - `src/core/ai_gateway/schemas.py` 在 `LEGACY_NAMES` 中增加 `qwen` / `web_qwen` → `web_qianwen` 映射。
  - `detection_report_routes.py` 将 `/ai/gateway-generate` 改为快速入队（最多等待 0.5 秒），新增 `GET /ai/gateway-task/{task_id}`，并在网关任务与协同审校解析时取消错误的外层 ID 校验。
  - `paths.py` 与 `detection_report_config.default.json` 默认 `ai_channel` 切回 `electron_window`；扩展 `background.js` 优先读取 `j.detail || j.error`。
  - 前端 `detectionReportApi.ts` 新增 `fetchGatewayTask()`，`useDetectionReport.ts` 新增 `handleElectronOpenLogin()` 与 `ensureGatewayWebWorkersRunning()`（发起网页任务/协同审校前自动启动对应 `web_*` 执行器并轮询回填），`StepAiKnowledgeReview.vue` 网页通道置前、默认 `web_deepseek` 起草 + `web_qianwen` 审校，补齐「打开登录窗口」按钮与 LLM API 状态提示。

## 5. 验证结论（v2.7.159 合并提交前全栈定向门禁）

- 敏感文件追踪检查（`config.json`、`mail_config.json`、`detection_report_config.json`、`.idea`）：无泄露。
- Electron / 扩展脚本 `node --check` 与纯函数断言（`GATEWAY_PLATFORMS.web_qianwen`、`buildWirePrompt`、`resolvePlatformPartition`）：全部通过。
- 后端 `python -m ruff check src tests`：`All checks passed!`。
- 后端 `pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`。
- 后端离线单测（生工 16S、检测报告与统一 AI 网关共 8 个测试文件）：`72 passed in 8.05s`。
- 前端 `vitest run src/views/OtherTools/__tests__/`：`4 passed / 18 passed`；`npm run lint`：0 errors；`npm run build`（`vue-tsc -b && vite build`）：通过。
