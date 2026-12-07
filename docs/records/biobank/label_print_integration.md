# 斑马 GT820 标签打印系统整合与入库全链路打通记录

本文档记录将独立斑马标签打印系统整合进 NCBI Bio-Station 菌毒种库工作台、移除冗余 Web 服务与二进制大文件，并与保藏入库、台账及样本详情全链路打通的设计与实现细节。

## 1. 迁移范围与精简清理
- **核心引擎迁移**：保留并重构 203 DPI (8 dots/mm) 物理点阵规格 (`LabelSpec`)、双列/单列/多份重复调度 (`LayoutEngine`)、高保真光栅化渲染 (`^GFA`)、ZPL II 指令构建 (`ZplBuilder`)、自增流水与表格导入解析 (`BatchProcessor`) 及分片断点持久化 (`CheckpointManager`)。
- **渲染前后端对齐补强**：在后端光栅化模块补齐 `hidden` 图层跳过、文本左右居中对齐、`invert` 反白胶囊、`dashed` 虚线、圆形 (`circle`) 与 Code39 支持，与前端 4x Retina Canvas 渲染器保持一致。
- **非必要组件移除**：
  - 不迁入独立 FastAPI 服务入口、独立启动脚本及端口抢占管理模块；
  - 不迁入旧版原生 HTML/CSS/JS 前端，改为 Vue 3 + TypeScript 原生组件与工坊页签；
  - 严格剔除外部打印机驱动安装包及本地预编译 DLL 二进制文件，杜绝大体积二进制污染版本库。

## 2. 后端模块化架构 (`src/backend/services/biobank/label_print/`)
- `config.py`：相对路径管理运行态缓存目录 (`data/label_print/{templates,checkpoints}`)，与 `.gitignore` 对齐。
- `dll_loader.py`：在 Python 3.12+/3.13 移除标准库 `distutils` 的背景下，通过 `importlib.util.find_spec` 安全探测并注入轻量 `LooseVersion` 垫片以修复 `pylibdmtx` 运行时加载，同时按需挂载 Windows DLL 搜索路径。
- `printer_service.py`：放弃强绑定 `pywin32`，采用纯标准库 `ctypes` 显式声明 64 位安全 `argtypes`/`restype` 调用 Windows `winspool.drv` 下发 RAW ZPL 字节流；非 Windows 或无物理打印机时自动降级为仿真虚拟打印机。
- `templates.py`：以 `cryovial_2ml_dm`（30x15mm，圆角外框 + 中文种名 + 学名 + 编号 + 日期 + 盒位 + 代数 + 管序 + 57x57 DataMatrix）为默认内置首选，同时内置 `phage_cryovial_2ml_dm`、`cryovial_tube`、`cryovial_combo`（贝迪 THT-163-499 连体套装）、`asset_qr`、`serial_sn`，严格正则拦截自定义模板路径穿越。
- `biobank_adapter.py`：实现 `ZebraLabelPrinterAdapter` 协议接入，完成 `biobank.label_print.v1` 保藏载荷与 `records` 台账行的统一映射，支持按一株三管孔位 (`tube_slots`) 自动展开为 3 张独立管标签。
- `service.py` & `src/backend/routes/biobank_label_print.py`：提供 `/api/biobank/label-print/*` 薄路由接口；当携带 `preservation_batch_id` 打印成功时自动调用 `PreservationService.mark_batch_printed()` 回写批次及明细的 `print_status='printed'`，并广播 `data_updated` 事件。

## 3. 前端工程与全链路入库打通
- **渲染与数据引擎** (`src/web-next/src/views/Strain/modules/labelPrint/engine/`)：纯 TypeScript 重构 `mediaSpecs.ts`、`barcodeEncoder.ts`、`canvasRenderer.ts` 与 `recordMapper.ts`。
- **全局快捷打印确认弹窗** (`LabelPrintQuickModal.vue`)：支持一株三管展开切换、耗材/模板/打印机切换、双列/镜像/仅单列及逐个/逐份重复调度、4x 高清双列分页预览与实时 XY 偏移/浓度/速度校准。
- **菌毒种库全链路入口**：
  1. **批量保藏成功结果区与历史保藏批次**：可直接一键打印标签并实时刷新批次打印状态；
  2. **快速入库 / 孔位入库弹窗** (`SampleEntryDialog.vue`)：新增「入库后立即打印标签」勾选开关；
  3. **菌毒种台账工具栏** (`StrainListToolbar.vue` / `StrainListContainer.vue`)：支持多选样本批量打印；
  4. **样本详情弹窗** (`SampleDetailDialog.vue`)：支持单样本一键补打；
  5. **菌毒种管理第 7 工作台卡片** (`/strain/label-print` -> `LabelPrintModule.vue`)：集成可视化标签画布设计器（拖拽/方向键 1-dot 与 5-dot 微调/图层管理/变量池/自定义模板保存）与 4 类数据来源面板。

## 4. 样本代数 (`passage`) 与保存支序 (`tube_order`) 字段解耦与布局优化
- **语义分离与不伪造原则**：
  - 将模板右上角 `{passage}` 的语义与默认演示值统一还给样本代数（标签名 `代数`，默认示例 `P1`，右对齐 `x=227`）；在 `biobank_adapter.py` 与 `recordMapper.ts` 中新增对称的代数规范化函数（如 `1 -> P1`、`p2 -> P2`、`0` 或缺失置为空串不伪造）。
  - 新增独立字段 `{tube_order}`（标签名 `管序`，示例 `1/3`、`2/3`、`3/3`，未展开多管如 `3支`），并在 `build_label_print_payload` 补充透传真实代数字段 `passage`。
- **DM 码正上方紧凑胶囊布局**：
  - 在 `cryovial_2ml_dm` 与 `phage_cryovial_2ml_dm` 主模板中将 `{tube_order}` 挪至 DataMatrix 二维码正上方空白区域，采用黑底白字圆角胶囊（`x=223, y=35, size=11, align="right", invert=True`），并与右上角 `{passage}` 及下方 DM 码右边缘三点一线对齐；同时将两套 30x15mm 模板整体左移 5 dots（外框 `x=7, w=226`，左右边距各 7 dots 对称居中），避免整体偏右及与左侧文本碰撞。
  - 前端 `canvasRenderer.ts` 对齐后端 `rasterizer.py`：在插值结果为空时跳过空文本及空反白胶囊绘制；并在 `LabelDataSourcePanel.vue` 与 `LabelPrintQuickModal.vue` 将明细列表拆分为独立的「代数」与「管序」两列。

## 5. 保藏管数自定义、传代代数编辑与词典拉丁名补全迭代
- **标签模板管序移至 DM 码左下角对齐位置行**：
  - 在 `cryovial_2ml_dm` 与 `phage_cryovial_2ml_dm` 模板中将 `{tube_order}` 移至 DataMatrix 二维码左下角空白区域（`x=160, y=95, size=11, align="right", invert=True`），与左侧 `{location}`（`y=94`/`95`）同行高对齐；调整噬菌体左侧多行纵向间距，释放右上方空间展示拉丁学名与编号信息。
- **词典驱动标签拉丁名自动补全**：
  - 在 `biobank_adapter.py` 与 `service.py` 接入 `TranslationDataManager.reverse_lookup` 批量查询通道，新增 `POST /api/biobank/label-print/resolve-latin-names` 接口，按精确匹配与属名核心词缀优先级为仅含中文种名的记录自动补全 `latin_name`（无静态硬编码兜底字典）。
  - 在 `biobankLabelPrint.ts`、`LabelPrintQuickModal.vue` 与 `useLabelPrintWorkbench.ts` 对接该接口，加载或导入无拉丁名中文物种记录时自动查询补全并即时重绘标签预览。
- **样本详情编辑态补齐「传代代数」**：
  - 在 `BaseMetadataForm.vue` 增加 `传代代数`（`passageNumber`，单位 `代`）输入框；在 `useSampleDetail.ts` 的 `toggleEditMode()` 自动回填 `codePassage`/`passage`，并在 `handleSave()` 中规范化写回 `metadata.passageNumber` 及即时同步详情只读视图。
- **批量保藏工作台一键清空与保种管数（1~12 管）自定义**：
  - 后端 `preservation_allocator.py`、`preservation_service.py` 与 `remote_sheet_writer.py` 支持 `tube_count`（范围 `1..12`，默认 `3`），实现同一冻存盒内按实际剩余空位紧凑分配且不跨盒拆株、格式校验自适应 `custom_tube_layout`、落盘回写 `tubeSlots`/`tubeCount` 及按实配支数生成标签打印载荷。
  - 前端 `usePreservationWorkbench.ts` 与 `PreservationWorkbenchModal.vue` 增加顶栏「一键清空」（带二次确认）、批量公共栏统一 `保种管数` 与逐行单独 `保种管数` 微调重算、兼容自定义孔位的前端格式校验，并动态展示批次总管数。
- **影响面全栈验证结果**：
  - 后端：`ruff check`、复杂度检查 `C901 <= 25`、`npx pyright`（0 errors, 0 warnings）及 `.\.venv\Scripts\python.exe -m pytest tests/test_biobank_label_print.py tests/test_biobank_preservation_workflow.py tests/test_tencent_docs_sheet_db.py -q`（57 passed）全部通过。
  - 前端：`eslint`、`npx vitest run`（3 个测试套件共 41 项用例全部通过）及 `npm run build`（`vue-tsc -b && vite build`）均通过。

## 6. 批量保藏工作台传代代数（`P1`）录入、落盘与标签透传闭环
- **前端工作台录入与透传**（[biobankPreservation.ts](file:///f:/NCBI%20blast/src/web-next/src/bridge/domains/biobankPreservation.ts)、[types.ts](file:///f:/NCBI%20blast/src/web-next/src/stores/strain/types.ts)、[usePreservationWorkbench.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)、[PreservationWorkbenchModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)）：
  - 在批量公共字段栏、手工追加栏及计划明细表增加 `传代代数`（默认留空，不伪造数值），支持填写统一代数（如 `P1`）一键「应用至全表」及逐行单独编辑。
  - 在算号重算与提交保藏载荷中完整透传每条记录的 `passage` 字段。
- **后端规范化、双端持久化与标签载荷生成**（[preservation_allocator.py](file:///f:/NCBI%20blast/src/backend/services/biobank/preservation_allocator.py)、[preservation_service.py](file:///f:/NCBI%20blast/src/backend/services/biobank/preservation_service.py)）：
  - 新增 `normalize_passage_value()` 与 `_extract_item_passage()`，将 `1`/`p1`/`P1` 统一规整为 `("P1", 1)`，`0` 或空串返回 `("", None)`（非纯数字自定义代数仅保留标签串，不硬写入整数列）。
  - 在 `allocate_slots_gap_first()`、`_prepare_items_for_binding()` 与 `get_batch()` 中透传 `"passage"`；在 `_persist_local_preservation_tx()` 中将整型代数写入 `records.code_passage`，并将非空标签写入 `records.metadata.passageNumber` 与 `preservation_batch_items.metadata_json.passageNumber`，确保实时打印与历史批次补打均可自动填充斑马标签右上角 `{passage}`。
- **本次影响面验证结果**：
  - 后端：`ruff check`、`C901 <= 25`、`npx pyright`（0 errors, 0 warnings）及 `.\.venv\Scripts\python.exe -m pytest tests/test_biobank_preservation_workflow.py tests/test_biobank_label_print.py -q`（`28 passed`）全部通过。
  - 前端：`eslint`（0 errors, 0 warnings）、`npx vitest run src/views/Strain/__tests__/preservationWorkbench.test.ts src/views/Strain/__tests__/labelPrintModule.test.ts`（2 个套件共 `29 passed`）与 `npm run build`（`vue-tsc -b && vite build`）均通过。

## 7. 传代代数升级为必填项及过往项目一键补填与持久化回写
- **批量保藏工作台必填强制约束**：
  - 后端 [preservation_allocator.py](file:///f:/NCBI%20blast/src/backend/services/biobank/preservation_allocator.py)（`validate_preservation_required_fields`）与前端 [usePreservationWorkbench.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)、[PreservationWorkbenchModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue) 同步将「传代代数」列为细菌与噬菌体通用必填项，拒绝空串及 `0`/`P0` 提交并实时标红拦截。
  - 同步校准 [biobank_adapter.py](file:///f:/NCBI%20blast/src/backend/services/biobank/label_print/biobank_adapter.py) 与 [recordMapper.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/labelPrint/engine/recordMapper.ts) 中的 `format_passage_label` / `formatPassageLabel`，确保 `"0"`、`"P0"`、`"p0"` 一律规范为空串。
- **历史批次与过往库内样本补填闭环**：
  - 后端 [preservation_service.py](file:///f:/NCBI%20blast/src/backend/services/biobank/preservation_service.py) 与 [biobank_preservation.py](file:///f:/NCBI%20blast/src/backend/routes/biobank_preservation.py)：在 `list_batches` 中统计并输出每批次的 `missing_passage_count`；新增 `POST /api/biobank/preservation/batches/{batch_id}/passage` 与 `POST /api/biobank/preservation/records/backfill-passage`，支持按单批次、按株映射、`all_batches`（全部历史批次）与 `all_missing`（全部过往缺失代数的台账记录）将代数值（`records.code_passage`、`records.metadata.passageNumber` 与 `preservation_batch_items.metadata_json.passageNumber`）持久化写回本地库且不覆写已有有效代数（`only_missing=True`）。
  - 前端桥接 [biobankPreservation.ts](file:///f:/NCBI%20blast/src/web-next/src/bridge/domains/biobankPreservation.ts) 新增 `updatePreservationBatchPassage` 与 `backfillStrainPassage`。
  - **「历史保藏批次与打印任务」页签**：展示 `缺代数 N 株` 徽标与单批次「补填代数」按钮，并提供「补填全部历史批次缺失项」「补填全部过往库存缺失项」（带二次确认）。
  - **「斑马标签打印确认」弹窗**（[LabelPrintQuickModal.vue](file:///f:/NCBI%20blast/src/components/strain/LabelPrintQuickModal.vue)）：检测到缺失代数时弹出补填条，支持「补填缺失项并保存」「统一设为全部并保存」及明细表行内直接改写单株代数，实时刷新标签右上角 `{passage}` 预览并同步持久化回写本地库。
- **本次影响面全栈验证结果**：
  - 后端：`ruff check`、`C901 <= 25`、`npx pyright`（0 errors, 0 warnings）及 `.\.venv\Scripts\python.exe -m pytest tests/test_biobank_preservation_workflow.py tests/test_biobank_label_print.py tests/test_tencent_docs_sheet_db.py -q`（`67 passed`）全部通过。
  - 前端：`eslint`（0 errors, 0 warnings）、`npx vitest run src/views/Strain/__tests__/preservationWorkbench.test.ts src/views/Strain/__tests__/labelPrintModule.test.ts`（2 个套件共 `31 passed`）及 `npm run build`（`vue-tsc -b && vite build`）均通过。

## 8. 补填代数升级为通用标签遗漏信息补填

- **背景与目标**：在保留 `v2.7.14` 传代代数必填与补填能力基础上，将「补填代数」升级为面向全标签字段的「补填信息」，支持补填任意打印标签所遗漏的核心信息（细菌与通用字段：代数 `passage`、种名 `species_cn`、拉丁学名 `species_latin`、冻存日期 `storage_date`、原编号 `original_code`；噬菌体附加字段：宿主菌 `host`、效价 `max_titer`），并保证双写持久化（`preservation_batch_items` + `records`）与向后兼容，禁止伪造默认值。
- **后端服务与路由改造**：
  - `src/backend/services/biobank/preservation_service.py`：引入 `_LABEL_INFO_FIELD_ALIASES`、`_normalize_label_info_patch`、`_resolve_label_info_patches`、`_inspect_batch_item_missing_label_fields`、`_build_combined_item_patch`（合并统一字段与逐株覆盖为单次写库更新，避免快照覆盖）、`update_batch_label_info` 与 `backfill_records_label_info`；`list_batches` 增补 `missing_info_count` 与 `missing_fields_summary`。
  - `src/backend/routes/biobank_preservation.py`：新增 `BatchLabelInfoUpdateRequest`、`RecordsLabelInfoBackfillRequest` 及接口 `POST /batches/{batch_id}/label-info`、`POST /records/backfill-label-info`，保持原有 `passage` 接口兼容。
  - `src/backend/services/biobank/label_print/biobank_adapter.py`：`strain_records_to_label_records` 增加 `meta.get("speciesCn")` / `meta.get("speciesLatin")` 兜底解析。
- **前端桥接、工作台与快捷打印确认弹窗升级**：
  - `src/web-next/src/bridge/domains/biobankPreservation.ts`：扩展批次与明细类型，新增 `LabelInfoPatchFields` 及 `updatePreservationBatchLabelInfo`、`backfillStrainLabelInfo` 桥接调用。
  - `src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts` 与 `PreservationWorkbenchModal.vue`：Tab 2 顶部「过往项目信息补填」增设冻存日期与代数批量补填；列表「缺代数」升级为「缺信息 / 补填信息」并支持展开内联批次标签信息补填面板（支持批量填充、逐株编辑、保存与保存并打印）。
  - `src/web-next/src/views/Strain/modules/labelPrint/engine/recordMapper.ts` 与 `src/components/strain/LabelPrintQuickModal.vue`：导出 `buildPhageSubtitle` 并联动噬菌体副标题；快捷打印确认弹窗检测缺失标签字段摘要，支持一键补填代数与「逐条补填遗漏信息」表内编辑（样本名称、拉丁学名、原编号、宿主菌、效价、代数、日期），保存后实时重绘双列预览并写回后端数据库。
- **测试补齐与门禁验证**：
  - 新增/更新 `tests/test_biobank_preservation_workflow.py`（`test_preservation_backfill_label_info_batch_and_records`）、`src/web-next/src/views/Strain/__tests__/preservationWorkbench.test.ts`、`src/web-next/src/views/Strain/__tests__/labelPrintModule.test.ts`。
  - 后端门禁：`ruff check` 通过、`ruff check --select C901 --config "lint.mccabe.max-complexity=25"` 通过、`npx pyright`（0 errors, 0 warnings, 0 informations）通过、`.\.venv\Scripts\python.exe -m pytest tests/test_biobank_preservation_workflow.py tests/test_biobank_label_print.py tests/test_tencent_docs_sheet_db.py -q`（`68 passed in 24.83s`）通过。
  - 前端门禁：`eslint` 通过、`npx vitest run src/views/Strain/__tests__/preservationWorkbench.test.ts src/views/Strain/__tests__/labelPrintModule.test.ts`（2 个文件共 `31 passed`）通过、`npm run build`（`vue-tsc -b && vite build`，耗时 `35.04s`）构建成功。
