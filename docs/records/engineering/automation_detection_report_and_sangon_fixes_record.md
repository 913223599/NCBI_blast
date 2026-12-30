# 自动化流水线与检测报告迭代修复留档（v2.7.156 – v2.7.163）

日期：2026-12-29

本文档记录 `v2.7.156` – `v2.7.163` 的工程迭代与排错留档，涵盖 16S 检测报告工作台增强、生工 16S 跨设备订单明细同步修复、系统 LLM 配置解析统一、网页版 AI 发送回调全链路修复、提示词书面语重构与防口语化静态校验、多模型协同审校异常修复及无菌落生长样本组与附图全链路优化。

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

## 6. v2.7.161：报告提示词简明书面语校准与多模型协同审校异常修复

### 6.1 提示词与审校角色指令文风校准
- **背景**：此前提示词中「说人话」「口语化」等措辞导致大模型输出「没跑通」「打折扣」「还得」「看吃料」「重测质控」等过于口语化或内部沟通化的句子，不符合正式对外检测报告文风。
- **改动**：
  - `src/resources/detection_report/knowledge_prompt.md` 与 `knowledge_template.json`（升级至 `1.6`）：保留 `QCHI-KNOWLEDGE-1.1` 顶层 6 键与 9 个固定 `topic` 名称与顺序；明确采用简明、客观、精确的中文检测报告书面语，同时禁用冗长 AI 套话、口语化聊天腔及内部重测话术（统一使用「未获得有效可读序列」「暂不能作为有效阴性对照」），补充三段式语气对照示例。
  - `src/backend/routes/other_tools_modules/detection_report_routes.py`：同步修订多模型协同审校 `dr_drafter` 与 `dr_reviewer` 的角色指令，移除「口语化」引导。

### 6.2 多模型协同审校超字截断、千问弹窗与任务卡死修复
- **根因**：
  1. `GatewayOrchestrator._build_prompt()` 将整段上下文与上游结果再次 `json.dumps` 包裹，产生大量 `\"` 与 `\\n` 双重转义膨胀；叠加 `knowledge_contract.py` 的 `indent=2` 缩进，导致千问输入框触达 `10000/10000` 上限被截断后拒绝点击发送。
  2. `page_actions.js` 中千问 `selectReasoning` 写死查找已下线的 `Qwen3.7-Max`，点开模型下拉框后无法关闭而残留挡屏。
  3. Electron `AiGatewayWorkerPool` 关闭窗口或停止执行器时未主动上报 `/fail` 释放租约，且 `GET /ai/collaborative-review/{run_id}` 未触发 `store.expire()` + `orchestrator.tick()`，导致任务长期卡死在 `running` 并无限轮询。
- **改动**：
  - `src/analysis/detection_report/knowledge_contract.py`：`build_prompt()` 嵌入本批 JSON 改为紧凑格式 `separators=(",", ":")`。
  - `src/core/ai_gateway/orchestrator.py`：`_build_prompt()` 改为分节纯文本拼接 `【任务上下文】` 与 `【上游步骤 <id> 结果】`，消除双重转义与字符膨胀。
  - `src/resources/ai_gateway/page_actions.js` 及 `browser_extension/page_actions.js`：千问 `selectReasoning` 直接沿用当前已选模型，不再展开下拉框寻找旧型号；`prepare()` 检出输入框超字截断时返回明确中文错误 `PROMPT_TOO_LONG`。
  - `electron-shell/ai_helper_window.js`：新增 `_abortActiveTask()` 在 `win.on('closed')` 与 `stopWorker()` 时主动向网关上报 `/fail` 释放租约；仅在 DeepSeek 上执行 `selectReasoning`；遇 `PROMPT_TOO_LONG` 立即中止。
  - `src/backend/routes/other_tools_modules/detection_report_routes.py`：`GET /ai/collaborative-review/{run_id}` 先执行 `store.expire()` + `orchestrator.tick()`；新增 `POST /ai/collaborative-review/{run_id}/cancel`。
  - 前端 `detectionReportApi.ts`、`useDetectionReport.ts`、`detectionReportTypes.ts`、`StepAiKnowledgeReview.vue`、`DetectionReportPipelineModule.vue`：接入取消任务接口与「取消任务」按钮；运行步骤对应 `web_*` 执行器已停止时展示停机警告；`cancelled` 状态同样支持「从断点续跑」。
- **验证**：Electron/网页脚本 `node --check`、后端 `ruff` + `pyright`（0 errors）+ 离线单测（23 passed）、前端 `vitest`（12 passed）+ `eslint`（0 errors）+ `vue-tsc -b && vite build` 均通过。

## 7. v2.7.162：无菌落生长样本组全链路支持与附图卡片优化

- **背景**：部分送检样本平板分离培养未见菌落生长、未进行 16S 测序，但留有平板照片；此前附图仅通过 `record_ids` 关联 16S 记录，导致此类样本既无法在附图页归属到对应样本组，也未在报告表 1 / 表 3.1 / 表 3.2 / 摘要 / AI 解读中体现；此外微信保存的 `.jfif` 超长文件名会撑爆卡片排版。
- **后端改动**：
  - `src/analysis/detection_report/grouping.py`：新增 `add_no_growth_groups()` 与 `remove_manual_group()`，以 `culture_result="no_growth"`、`manual_group=True` 补录无菌落样本组（严禁伪造 16S `rows`），默认排在质控组之前，且在 `plan_groups`/`apply_groups` 重命名合并其他组时自动保留并同步刷新附图 `group_ids`。
  - `src/analysis/detection_report/photos.py` 与 `detection_report_routes.py` / `detection_report_schemas.py`：为附图新增向后兼容字段 `group_ids`，`sample_ids()` 优先读 `group_ids`（旧项目回退 `record_ids`），新增 `POST /groups/add-no-growth` 与 `POST /groups/remove`。
  - `src/analysis/detection_report/project_store.py`、`content_tree.py`、`flags_and_summary.py`、`src/resources/detection_report/knowledge_prompt.md`：`compute_stats` 将无菌落组计入 `sample_groups` 并输出 `no_growth_groups`；放行全批无菌落样本的发布门禁；报告摘要、范围说明、表 1、表 3.1、表 3.2、附录 C 与 AI 提示词完整体现「平板分离培养未见菌落生长，未进行 16S 测序」并约束 AI 区分培养未见菌落与测序未获有效序列。
- **前端改动**：
  - `StepGroupingAndReview.vue` 与 `StepPhotoManager.vue`：双入口新增批量补录无菌落样本（支持逗号/顿号/空格一次填多个，回车过滤 IME），支持编辑培养说明、删除空手工组，胶囊带「无菌落」标识并优先读取 `photo.group_ids`。
  - `StepPhotoManager.vue` 与 `detectionReport.css`：文件选择器放行 `.jfif`，卡片文件名改为单行省略号截断并悬停显示完整名称。
- **验证**：后端 `ruff` + `pyright`（0 errors）+ 4 份检测报告离线测试（31 passed）；前端 `vitest`（13 passed）+ `eslint`（0 errors）+ `vue-tsc -b && vite build` 通过。

## 8. v2.7.163：检测报告提示词反口语化重构、上下文脱敏与静态口语校验

- **根因诊断**：
  1. 原 `knowledge_prompt.md`、`knowledge_template.json` 与协同审校角色指令中直接枚举十余个口语词及整段口语反例，触发大模型的负向举例反诱导效应（将生成语域锚定至日常对话分布）；
  2. `pathogen_kb.py:context()` 与 `project_store.py:build_ai_prompt()` 将无匹配/测序失败记录以 `"测序失败"` 传入上下文 JSON，且 `ai_llm_client.py` 系统提示未设定正式检测报告角色；
  3. 后置静态校验 `knowledge_contract.py` 未覆盖内部返工措辞拦截与口语化表达预警。
- **改动**：
  - `src/resources/detection_report/knowledge_prompt.md` 与 `knowledge_template.json`（升级至 `1.7`）：移除全部口语反例整句与口语词黑名单，提示词全文统一为正式科技检测报告书面语，改用 3 条涵盖检出解读、局限质控与后续建议的书面语正向句式示范，明确锁定第三方检测机构正式书面报告体与第三人称陈述句。
  - `src/analysis/detection_report/ai_llm_client.py`：新增并导出正式书面语角色 `SYSTEM_PROMPT`。
  - `src/backend/routes/other_tools_modules/detection_report_routes.py`：同步净化多模型协同审校 `dr_drafter` / `dr_reviewer` 角色指令。
  - `src/analysis/detection_report/pathogen_kb.py` 与 `project_store.py`：`context()` 跳过无匹配/测序失败记录，`advice()` 优先级改写为「核查测序峰图与原始记录」，`build_ai_prompt()` 中质控无效序列脱敏为「未获得有效可读序列」。
  - `src/analysis/detection_report/knowledge_contract.py`：`text_errors()` 新增拦截内部返工/自贬措辞（`重新送样`、`重新反应`、`重测质控`、`测序失败`、`已测序N次`）；`quality_warnings()` 新增口语化表达静态告警。
- **验证**：后端 `ruff` + `pyright`（0 errors）+ 检测报告及网关离线单测（35 passed）；历史旧口语文本与最新上下文脱敏均完成离线核验。

## 9. v2.7.185：检测报告页脚空行清理、附录分页、审核人居中与物流/样本状态迁移

- **背景**：导出的 Word/HTML 检测报告存在三项版式缺陷（页脚模板残留历史空段落致权限文案与报告编号间多出一行空白、附录 A 紧接正文末节未新起一页、正文末审核人与报告状态左对齐紧贴声明段落），同时原项目中的物流信息、样本状态（收样状态）与报告日期填写项未迁移至前端元信息表单。
- **改动**：
  - **页脚去空行紧凑居中**：清理 `src/resources/detection_report/report_template.docx` 中 `word/footer1.xml` 的残留空 `<w:p>`；`src/analysis/detection_report/docx_renderer.py` 的 `_rewrite_footer()` 自动过滤非页码空白段落，并统一对版权文案段与报告编号页码段设置居中对齐、0 段后距及宋体 9pt；`src/analysis/detection_report/html_renderer.py` 将 `.report-footer p` 调整为 `margin:0`。
  - **附录强制另起新页**：`src/analysis/detection_report/content_tree.py` 将 `附录A 比对结果明细` 的角色调整为 `h1break`（Word 自动写入 `<w:pageBreakBefore/>`），`html_renderer.py` 为 `.h1break` 补充屏幕预览虚线分页与 `@media print` 下的 `break-before:page;page-break-before:always`。
  - **正文末审核人与报告状态空一行后同行居中**：`content_tree.py` 将声明末「审核人 / 报告状态」行改为 `role="end"`；`docx_renderer.py` 为 `end` 角色补齐段前距 `320 twips`（空一行）与 10.5pt 五号宋体居中样式；`html_renderer.py` 补齐 `.end` 居中及顶部留白样式。
  - **物流信息、样本状态与报告日期完整迁移**：`StepImportAndMeta.vue` 补齐 `logistics`（物流信息）、`received`（样本状态 / 收样状态）与 `report_date`（报告日期）表单控件，并在 `detectionReport.css` 中将 `.dr-grid-3` 升级为 `repeat(3, minmax(0, 1fr))` 配合 `.dr-field-span-2` 及窄屏单列降级防溢出；`project_store.py` 补齐 `report_date` 日期校验、`logistics`/`received` 长度校验、历史项目缺键自愈与非空透传至 AI 上下文；`content_tree.py` 对物流与收样状态先去空白再渲染。
- **验证**：后端 `ruff` + `pyright`（0 errors）+ 4 份检测报告离线单测与仓库卫生检查（51 passed）；前端 `vitest`（`detectionReportPipeline.test.ts` + `bioUiLibrary.test.ts` + `phase3UiAndA11y.test.ts`）+ `eslint`（0 errors）+ `vue-tsc -b && vite build` 通过。


