# 配型谱信息密度重构、无裂解统计口径修复与在线双工作表同步留档

## 1. 背景与问题诊断

1. **无裂解能力噬菌体被统计为“裂解/被裂解”**：
   - `MatchingStore.get_lysis_link_summary()` 原先直接按 `phage_sample_id` / `host_strain_id` 对 `phage_host_assays` 全部记录计数，未过滤 `lysis_score == 0`（点滴等级 `-` 且无正 `EOP`）的阴性测定，导致只做了阴性测试的菌株仍显示「被裂解 N」。
   - `sync_pipeline._SPOT_GRADE_SCORES` 存在旧映射偏差（`+++=3, ++=2, +=1`），与 `matching_analytics.SPOT_GRADE_TO_SCORE`（`CL=4, +++=4, ++=3, +=2, ±=1, -=0`）不一致。
2. **配型谱二维矩阵视觉卡片过大、信息密度过低**：
   - `MatchingMatrixGrid.vue` 表格设置了 `width: 100%`，列头 `min-width: 96px`、单元格高 `44px`、内边距偏大，在 10+ 宿主菌与多株噬菌体下需频繁横向/纵向滚动且单屏可见矩阵面积过小；`0` 分单元格对比度过重。
3. **配型谱缺乏在线表格建表、推送与双向拉取闭环**：
   - 远端尚无配型在线表格模板与初始化能力，同步链路在 `matching_assays` 场景缺少 `噬菌体编号/宿主菌编号/点滴等级/复孔序号` 等列对齐、去重接管及远端删行同步机制。

## 2. 方案设计与核心改造

### 2.1 无裂解能力统计口径统一（前后端全链路）
- 后端 [matching_store.py](../../../src/backend/services/biobank/matching_store.py)：
  - 新增纯函数 `is_assay_lytic(lysis_score, eop, spot_grade)`：仅当 `lysis_score > 0` 或 `eop > 0`（或无分值时 `spot_grade` 推导评分 `> 0`）才判定具备裂解能力。
  - `get_lysis_link_summary()` 改为按 `(phage_id, host_key)` 最新测定归并并仅统计 `is_assay_lytic == True` 的配对；`list_lysis_links()` 保留无裂解记录以便在弹窗编辑或解除，同时新增 `is_lytic`、`positive_as_phage_count`、`positive_as_host_count` 等字段。
- 后端 [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py)：`_SPOT_GRADE_SCORES` 统一复用 `matching_analytics.SPOT_GRADE_TO_SCORE`。
- 前端 [lysisGrading.ts](../../../src/web-next/src/utils/lysisGrading.ts)、[StrainListTable.vue](../../../src/web-next/src/components/strain/list/StrainListTable.vue)、[SampleDetailDialog.vue](../../../src/web-next/src/components/strain/SampleDetailDialog.vue)、[LysisLinkDialog.vue](../../../src/web-next/src/components/strain/LysisLinkDialog.vue)：
  - 台账计数为 `0` 时渲染浅灰 `empty` 样式；详情页区分「裂解 / 无裂解」和「被裂解 / 不被裂解」并附注无裂解测定条数；弹窗内对 `0` 分测定标注「无裂解（不计入裂解数）」。

### 2.2 配型矩阵高密度展示重构
- 重构 [MatchingMatrixGrid.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue)：
  - 取消 `width: 100%` 强行撑宽，改用 `width: max-content`；补齐粘性表头与首列冻结；
  - 新增「极简 / 紧凑（默认）/ 舒适」三档密度切换器，持久化至 `localStorage` (`biobank_matching_matrix_density`)；
  - `OD` / `H` 微标改为右上角绝对定位胶囊避免撑高单元格，弱化 `0` 分单元格边界与灰度。

### 2.3 双工作表配型在线表格与双向同步闭环
- 新建 [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py)：
  - 定义双工作表结构：`配型明细`（17 列长表主同步表，含示例参考行）与 `配型矩阵`（二维 `噬菌体 × 宿主菌` 直观总览表）。
  - 提供 `build_matching_workbook_xlsx_bytes()`（延迟导入 `openpyxl`，支持含现有数据或空模板下载）与 `push_matching_to_remote()`（支持腾讯文档 `TencentDocsSheetDBSession` 初始化空默认表、扩列、清理多余尾行/旧列、写双表、冻结窗格、回读校验与同步指纹回写）。
- 完善拉取同步闭环：
  - [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py) 扩展 `_ASSAY_LONG_ALIASES`（支持 `噬菌体编号`、`宿主菌名称`、`点滴等级`、`复孔序号`、`所属面板` 等），跳过 `示例` 行，拉取时自动按 `sample_code -> accession -> name` 绑定台账实体并接管既有关联，同时支持远端删行精准清理（带 0 行防误清空保护）。
  - [sync_scheduler.py](../../../src/backend/services/biobank/sync_scheduler.py) 支持按 `mapping_profile` 回退解析 `配型明细`、`layout_mode` 与 `panel_id`。
  - [biobank_connectors.py](../../../src/backend/routes/biobank_connectors.py) 新增 `GET /api/biobank/matching/online-template/download` 与 `POST /api/biobank/connectors/{connector_id}/push-matching`，并在同步后同时广播 `strains` 与 `biobank_matching`。
- 前端入口整合：
  - 新建 [MatchingOnlineSyncBar.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingOnlineSyncBar.vue) 并接入 [MatchingModule.vue](../../../src/web-next/src/views/Strain/modules/matching/MatchingModule.vue) 顶栏，支持导出 `.xlsx` 一键在腾讯文档建表、跳转预填新建配型连接器、一键推送双工作表与拉取同步；
  - [ConnectorsModule.vue](../../../src/web-next/src/views/Strain/modules/connectors/ConnectorsModule.vue) 支持路由参数预填与连接器卡片一键推送。

## 3. 验收结果

- **后端静态检查**：`ruff check`、`ruff check --select C901 <= 25` 全部通过；`pyright` 0 errors, 0 warnings。
- **后端定向单元测试**：
  - `pytest tests/test_biobank_lysis_links.py tests/test_biobank_matching_and_archive.py tests/test_biobank_matching_online_sync.py tests/test_biobank_connectors_and_plugins.py tests/test_biobank_online_sync_and_scheduler.py tests/test_tencent_docs_sheet_db.py -q`：**69 passed**。
- **前端静态、单元测试与构建**：
  - `npx eslint ...`：0 errors；
  - `npx vitest run src/views/Strain/__tests__/matchingModule.test.ts src/views/Strain/__tests__/connectorsModule.test.ts src/components/strain/__tests__/lysisLinkDialog.test.ts`：**3 test files passed (30 tests)**；
  - `npm run build` (`vue-tsc -b && vite build`)：构建成功。
