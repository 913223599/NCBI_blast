# 生工 16S 与常规 BLAST 结果表新增「原始编号」列研发留档

## 1. 需求背景与痛点

实验室在执行生工 16S 测序自动比对或常规 BLAST 鉴定后，常需将外部样本/原始菌株编号（如 `0105G-1`、`0106G-2`）对应到测序序号（如 `-1`、`-2`）。此前结果表仅有 `查询序列` 等 11 列，导致实验人员必须先导出表格再在 Excel 最左侧手工插列填写原编号，进入「菌毒种批量保藏」工作台后仍需二次重新输入。

## 2. 方案设计与契约变更

### 2.1 后端 12 列 CSV 规范与持久化
- **表头定义 (`src/backend/services/other_tools/schemas.py`)**：
  - 新增 `SANGON_ORIGINAL_CODE_HEADER = "原始编号"` 并置入 `SANGON_CSV_HEADERS` 首位（位于 `查询序列` 前一列，共 12 列）；
  - 新增 `SangonOriginalCodesUpdateRequest` Pydantic 模型。
- **读取兼容与持久化 (`src/backend/services/other_tools/sangon_order_inspector.py`, `sangon_pipeline_runner.py`)**：
  - 新增 `normalize_sangon_csv_table()`：自动兼容历史 11 列 `16S鉴定结果.csv`（无 `原始编号` 列时自动在首列补空列）；
  - 新增 `update_sangon_csv_original_codes()`：采用 UTF-8-BOM (`utf-8-sig`) 临时文件原子替换落盘；
  - 新增 `load_existing_original_codes()` 并改造 `export_sangon_order_csv()`：重新跑 BLAST 导出 CSV 时自动保留之前已填写的原编号；
  - 修复 `inspect_sangon_order_dir()` 改为按表头查找 `"原始鉴定物种(拉丁文)"` 列索引，避免 12 列统计错位。
- **邮件草稿摘要 (`src/backend/services/other_tools/mail_composer.py`)**：
  - `build_sangon_result_draft()` 改为按列名解析行字段（兼容 11 列与 12 列），若填写了 `原始编号` 则在正文预览行优先展示 `原编号 (查询序列)`。
- **薄路由 (`src/backend/routes/other_tools_modules/sangon_16s_routes.py`, `other_tools.py`)**：
  - 新增 `POST /api/other_tools/sangon_16s/order/{order_dir_name}/original_codes`（带订单目录路径穿越校验）。

### 2.2 前端在线编辑、Excel 多行粘贴、导出与入库直拉
- **共享工具 (`src/web-next/src/utils/originalCodePaste.ts`)**：
  - 统一实现 `parseOriginalCodesFromClipboard`（兼容 Excel 多列制表符与 `\r\n` 换行）、`buildCsvWithBom`（UTF-8-BOM + RFC 4180 转义）及回车切换下一行焦点辅助。
- **生工 16S 模块 (`Sangon16SPipelineModule.vue`, `useSangonPipeline.ts`, `sangon16s.css`)**：
  - 表格在「查询序列」前固定渲染「原始编号」输入列（即使后端返回历史 11 列也会在前端补全）；
  - 支持逐行录入（800ms 防抖 / `blur` / 手动保存按钮 / 回车过滤 IME 切下一行）与从 Excel 复制多行直接粘贴批量填充；
  - 新增「导出 CSV」按钮（导出前、`发送结果邮件`、`定位 CSV`、`切换订单` 与 `勾选送去保藏` 前均自动 flush 落盘保存）；
  - `sendCheckedResultsToPreservation()` 直接读取已填写的原始编号放入 `draft.original_code`（未填保持 `''`，不拿查询序列号冒充原编号）；
  - `preservedRowMap` 优先使用已填原始编号匹配本地库回标「已保藏」，未填或未命中再回退 `查询序列`。
- **常规 BLAST 模块 (`BlastResultsTable.vue`, `useBlastResultHandler.ts`, `stores/blast.ts`)**：
  - `BlastHit` 增加 `originalCode?: string`；
  - 结果表「查询序列」前新增「原始编号」输入列，支持单行编辑、多行粘贴及回车跳行；
  - 导出 CSV（首列追加 `原始编号`）与「批量保藏 / 单行入库」直拉 `original_code`（未填保持 `''`）。
- **表格方向键与回车焦点切换 (`src/web-next/src/utils/tableKeyboardNav.ts`, `PreservationWorkbenchModal.vue`, `Sangon16SPipelineModule.vue`, `BlastResultsTable.vue`)**：
  - `Sangon16SPipelineModule.vue` 与 `BlastResultsTable.vue` 支持 `ArrowUp` / `ArrowDown` 在「原始编号」列上下切换填写单元格；
  - `PreservationWorkbenchModal.vue` 明细表支持 `ArrowUp` / `ArrowDown` / `ArrowLeft` / `ArrowRight` 及输入框 `Enter` 向下在全表可编辑 `<input>` / `<select>` 间切换焦点，自动保持 `<select>` 上下原生下拉选择与文本光标未到边界时的格内微调，并自动滚动可视区域。

## 3. 验证清单
- 后端：`tests/test_other_tools_api.py`（含历史 11 列自动补首列、原编号落盘与目录越界防护、12 列命中统计、邮件草稿预览、重跑导出保留原编号）、`tests/test_mail_send.py`、`tests/test_biobank_preservation_workflow.py`、`tests/test_repo_hygiene.py`、`ruff`、`C901` 与 `pyright -p pyrightconfig.ci.json`。
- 前端：`src/web-next/src/utils/__tests__/tableKeyboardNav.test.ts`、`src/web-next/src/views/OtherTools/__tests__/sangonOriginalCodes.test.ts` 与 `src/web-next/src/views/Strain/__tests__/preservationWorkbench.test.ts`、`npm run lint`、`vue-tsc --noEmit`、`npm run build`。
