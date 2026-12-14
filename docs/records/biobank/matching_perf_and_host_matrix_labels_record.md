# 配型谱性能优化、双进化树、表型相似度推测与板读数 H/T 升级留档（v2.7.38 – v2.7.64）

- **日期**：2026-12-14
- **版本范围**：`v2.7.38` – `v2.7.64`（按每项问题递增 `0.0.1`）
- **关联模块**：
  - `src/figure_studio/renderers/host_matrix_renderer.py`
  - `src/web-next/src/views/Strain/modules/matching/composables/useMatchingWorkspace.ts`
  - `src/web-next/src/views/Strain/modules/matching/MatchingModule.vue`
  - `src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue`
  - `src/web-next/src/views/Strain/modules/matching/components/CoverageAndBridgePanel.vue`

---

## 1. 背景与实测问题

在大规模配型谱数据（50 株噬菌体 × 142 株宿主菌、3,621 条实测记录、80+ 株难治菌株）实测中，存在以下 4 项渲染与性能瓶颈：

1. **科研绘图工坊「双树联动宿主谱与特异性矩阵」大矩阵无单元格数值**：`HostMatrixRenderer._draw_dual_tree_heatmap` 硬编码了 `nr <= 16 and nc <= 18` 才绘制格子分值，大矩阵勾选「单元格内显示裂解/抑制分值」后仍为空白；且小数（如 EOP `0.05`）被整型格式化丢精度；稀疏特异性矩阵未响应 `show_values`。
2. **配型工作台首屏全量并发拉取 + 3,621 行明细表全量挂载**：`refreshWorkspaceData()` 首屏即并发拉取 4 个重接口（矩阵、覆盖度、基因组关联、全量明细 JSON），且「实验明细与曲线」Tab 一次性挂载 3,621 行 `<tr>`。
3. **二维配型矩阵大行列全量挂载**：50 × 142 = 7,100 个格（近 3 万 DOM 节点）一次性渲染，切换视角或筛选时交互卡顿。
4. **覆盖度面板信息铺排冗长**：80+ 株难治菌株全部平铺为红药丸刷屏，物种快捷胶囊、推荐组合长宿主列表及测序清单表未做折叠收纳。

---

## 2. 分批次改动清单

### 2.1 `v2.7.38` — 宿主谱热图大矩阵单元格分值与小数精度修复
- 参照 VIRIDIC 双向热图大矩阵数值自适应策略（见 [figstudio_viridic_item_count_record.md](../phage_and_bio/figstudio_viridic_item_count_record.md)），移除 `src/figure_studio/renderers/host_matrix_renderer.py` 中 `nr <= 16 and nc <= 18` 硬限制。
- 放宽大矩阵画布尺寸上限（宽最高 34 英寸、高最高 28 英寸），按单格物理尺寸（pt）动态计算字号与网格线宽，`cell_pt >= 4.5` 即绘制分值。
- 新增 `_format_cell_value`：整数保持紧凑输出，小数（如 EOP `0.05`、`0.125`）保留有效小数位，避免被误格式化为 `0`。
- `_draw_sparse_specificity` 同步响应 `req.show_values`。
- 补充大矩阵（32 × 60）与 EOP 小数渲染回归测试于 `tests/figure_studio/test_figure_studio_renderers.py`。

### 2.2 `v2.7.39` — 配型工作台 Tab 按需懒加载与实验明细表分页渲染
- `useMatchingWorkspace.ts`：引入 `loadedTabs`、`workspaceEpoch` 与分 Tab 加载函数（`loadMatrixTabData`、`loadAssayDetailsOnly`、`loadBridgeTabData`），首屏位于 `matrix` Tab 时不再提前拉取 3,621 行全量明细与覆盖度报告；通过 `watch(activeTab)` 首次切入对应 Tab 时按需拉取并缓存；新增 `assayBadgeCount`、`assaysLoading`、`coverageLoading`。
- `MatchingModule.vue`：明细表默认按 50 条/页分页渲染（可选 50 / 100 / 200 条/页），筛选或切换面板时自动复位第 1 页；为表格行添加 `contain: layout style`；传递组合加载态给覆盖度面板。
- `matchingModule.test.ts` 新增第 9 项回归测试，验证首屏不请求明细/覆盖度、切 Tab 懒加载及 120 条明细按页渲染与翻页边界。

### 2.3 `v2.7.40` — 二维配型矩阵大行列按需视窗分片渲染
- `MatchingMatrixGrid.vue`：当显示行数 > 30 或显示列数 > 40 时启用按需视窗分页栏（默认 30 行 × 40 列，支持 30/60/全部行、40/80/全部列以及一键「展开全部单元格 / 恢复按需窗口」），同时兼容标准视角与转置视角，单元格 `edit-cell` 始终回传全局真实行列索引；小矩阵（<= 30 行且 <= 40 列）不显示多余分页栏。
- 新增 `src/web-next/src/views/Strain/__tests__/matchingMatrixGrid.test.ts` 验证小矩阵零干扰与 45 × 95 大矩阵分片、翻页、转置及全展开。

### 2.4 `v2.7.41` — 覆盖度面板难治菌株分组收纳与长列表整理
- `CoverageAndBridgePanel.vue`：
  - **难治菌株警告清单**：超过 6 株时默认按物种分组（`Map` 分组、按株数降序）折叠收纳，展示物种计数与前 3 株预览，点击分组按需展开单组标签，并内置关键词过滤（命中自动展开）与「全部展开 / 全部收起」；不超过 6 株时默认展开。
  - **物种快捷胶囊**：超过 8 个种属时默认展示前 8 个（已选种属优先保留），提供「展开其余 N 个种属 / 收起」切换。
  - **推荐噬菌体组合**：单步新增覆盖超过 8 株宿主时默认截断预览并提供「展开全部 (N) / 收起」。
  - **测序清单双表**：超过 30 株时默认按需渲染前 30 行并可展开全部，同时固定表头与 360px 滚动视口。
- 新增 `src/web-next/src/views/Strain/__tests__/coverageAndBridgePanel.test.ts` 验证上述 4 类收纳与按需展开交互。

### 2.5 `v2.7.42` — 种属筛选计数归零修复与已选种属范围过滤
- `hostSpeciesGroups.ts`：修复 `buildSpeciesGroups` 在未传 `counts` 时提前将 `labels` 以 `0` 记入 `seen` 导致 `fallback.total_hosts` 被跳过的缺陷，恢复属/种真实宿主计数。
- `SpeciesGenusFilter.vue`：已选种属时汇总括号显示已选物种实际宿主数。
- `CoverageAndBridgePanel.vue`：已选属/种时，「按宿主种属切换试算」仅展示筛选范围内的种属胶囊（过滤无关物种），保留「重置为全部种属」快捷按钮，并修复「展开其余 0 个种属」按钮误显缺陷。

### 2.6 `v2.7.43` — 难治菌株警告清单多列紧凑网格与 KPI 副文案补齐
- `CoverageAndBridgePanel.vue`：难治菌株物种分组由单列通栏改为自适应多列网格（`repeat(auto-fill, minmax(230px, 1fr))`），折叠态大幅减少整行留白；点击单组展开时通过 `grid-column: 1 / -1` 跨整行展示明细；补齐「宿主总数」与「难治菌株数」KPI 卡片的底部范围/占比说明。

### 2.7 `v2.7.44` — 覆盖度页宿主菌测序清单联动种属筛选
- `CoverageAndBridgePanel.vue`：下方「测序状态与下游分析 → 宿主菌测序清单」联动上方已选种属范围过滤，同步更新测序宿主计数并在标题旁展示当前种属筛选徽标。

### 2.8 `v2.7.45` — 种属筛选下拉面板右对齐展开与 Escape 自动收起
- `SpeciesGenusFilter.vue`：新增 `align?: 'left' | 'right'` 支持与 `Escape` 快捷键关闭；覆盖度页右上角筛选器采用 `align="right"` 贴合顶栏，避免向左压住 KPI 卡片。

### 2.9 `v2.7.46` — 宿主谱热图新增「仅标注非零/阳性分值」开关
- `src/figure_studio/models.py`、`host_matrix_renderer.py`、`HostMatrixTool.vue` 及中英文词典：新增 `hide_zero_values` 参数与前端勾选开关（默认勾选，隐藏稀疏大矩阵中的 0 值文本、仅清晰标注阳性分值），并补充回归测试。

### 2.10 `v2.7.47` — 二维配型矩阵支持一键即时计算并交互展示双进化树
- 新增 `src/web-next/src/utils/newickTree.ts`（轻量 Newick 解析与直角矩形进化树布局）与 `MatchingDualTreePanel.vue`（双栏交互式 SVG 系统发育树、搜索高亮与 `.nwk` 导出）。
- `useMatchingWorkspace.ts` 新增 `setDualClustering`（单次请求同步行+列 UPGMA 聚类）；`MatchingMatrixGrid.vue` 新增「双进化树 (UPGMA)」一键按钮、可收起双树预览区及点击叶节点联动切换矩阵按需视窗页并高亮目标行/列。

### 2.11 `v2.7.48` — 配型面板说明与默认方法/指标全链路展示及行内编辑
- `useMatchingWorkspace.ts` 新增 `updateActivePanelDescription`，切换面板时同步面板默认指标，发送 Figure Studio 工作流总线时附带 `panelDescription`。
- `MatchingModule.vue` 选中具体面板时在顶栏展示测定方法、默认指标与面板说明，并支持行内编辑保存（含 IME 回车守卫）；`HostMatrixTool.vue` 接收工作流工件时一并展示面板说明。

### 2.12 `v2.7.49` — 双进化树直嵌配型数据表行列精准对齐
- `newickTree.ts` 新增 `pruneNewickToLeaves`（标准诱导子树剪枝，保持原拓扑与累计分枝长）与 `layoutAlignedTree`（按数据表实测每行/每列中心坐标精准对齐绘制左侧行树与顶部列树）。
- `MatchingMatrixGrid.vue` 移除上方独立树卡片（删除 `MatchingDualTreePanel.vue`），将行进化树直接嵌于表格最左侧 `rowspan` 吸顶列、列进化树直接嵌于表头列上方，并兼容按需视窗分页、全展开与行列转置自动互换。

### 2.13 `v2.7.50` — 内嵌双进化树样式美化与零距离梳状叶茎
- 去除树区灰色表头框与硬边框分割，采用柔和蓝灰圆角线型与绝对定位 SVG（消除反向撑高偏移）；为 `layoutAlignedTree` 增加最小叶茎留白，避免大量零距离宿主压扁粘连。

### 2.14 `v2.7.51` — 推荐噬菌体组合算法修复
- `matching_analytics.py`：复孔先按有效指标分别求均值再判阳性（防止单孔假阳与 `min_lysis_score=0` 全阳漏洞）；贪心结束后增加冗余子集回剪；平局按本步新增覆盖宿主平均裂解分排序；输出同效平替株、入选株谱型相近提示与跨属合并提示，前端推荐表同步呈现。

### 2.15 `v2.7.52` – `v2.7.53` — 湿实验表型相似度与尾丝/受体一致性推测
- 新增后端引擎 `src/backend/services/biobank/matching_similarity.py` 与路由 `GET /api/biobank/matching/similarity`：仅在共同测试靶标上计算谱重合率（Jaccard）与强度一致率（余弦），默认相似度阈值 `90%`（50%–100% 可调），通过 UPGMA 切树分组防止链式假簇，自动排除全阴性与低阳性样本，并区分宿主跨种共享敏感谱。
- 新增前端 `PhenotypeSimilarityPanel.vue` 作为「覆盖度与基因组关联」页按需加载二级切页，支持噬菌体/宿主双视角切换、阈值调节、相似分组多列卡片（含一键送泛基因组/进化树验证）与高相似配对检索表。

### 2.16 `v2.7.54` — 表型相似推测面板去冗余与高密度重构
- `PhenotypeSimilarityPanel.vue`：移除卡片与明细表重复提示文案列；顶栏压缩为单行控件+单行摘要；纯同种分组在组头单次标物种（仅跨种成员各自标物种）；共同靶标默认折叠前 4 株可展开；改为「按分组为主（组内配对按需展开）+ 全部配对切换」，配对表新增差异列（仅A / 仅B）。

### 2.17 `v2.7.55` — 板读数 `H`/`T` 标记与读板时点全链路存储及腾讯文档/TiDB 双端同步
- `matching_store.py` & `matching_plates.py`：`get_plate_assay_index` 改为返回完整测定字段；`submit_readings` 将 `has_halo`、`is_turbid`、`read_timepoint` 结构化合并入 `condition_json`（不伪造 `halo_diameter_mm`，阴性自动清理 `H`/`T`，未传 `notes` 或数值字段时保留库内原值）。
- `matching_analytics.py`：`cell_meta` 补齐透出 `has_halo`、`is_turbid`、`plaque_diameter_mm`、`halo_diameter_mm`、`has_od_curve`。
- `matching_sheet_sync.py` & `sync_pipeline.py`：在腾讯文档明细表末尾新增独立两列 `表型标记`（第 18 列，`H` / `T` / `H,T`）与 `读板时点`（第 19 列），绝不污染第 16 列 `备注`；拉取端支持独立列双向解析与旧版 17 列无损兼容（保留本地 `condition_json`）；同步补齐 `sync_pipeline` 普通更新与插入的 TiDB Outbox 写钩子与 `emit_after_commit`。

### 2.18 `v2.7.56` — 前端板读数 `H`/`T` 标记、读板时点、判读口径与矩阵微角标联动
- `biobankMatching.ts` & `MatchingMatrixGrid.vue`：补齐 `has_halo`/`is_turbid`/`read_timepoint` 类型契约；矩阵单元格 `H` 角标同步支持 `has_halo`，新增琥珀色 `T` 微角标与悬停提示。
- `PlateReadingBoard.vue` & `PlateReadingBoard.css`：
  - 键盘流支持 `H`/`T` 快捷键（当前焦点阳性切当前孔，刚打完阳性分自动跳格后紧按 `H`/`T` 自动回溯标给刚打完的阳性孔，不跳格；改回 `-` 自动清空 `H`/`T`）；
  - 鼠标流在 6 颗等级笔刷下方新增互斥标记笔刷 `H 有晕环` / `T 中心混浊`，点位右上角及孔位对照表同步展示微角标；
  - 提交区上方新增板级「读板时点」下拉（`未标注 / 18–24h / 48h 复看`，`localStorage` 记忆上次选择，优先回显板内既有记录）；
  - 更新「判读参照」面板口径（`±` 提示排查自外裂解并稀释复点，新增 `H`/`T` 形态标记说明与挑菌诱导验证提示）。

### 2.19 `v2.7.57` — 清零 Pyrefly 静态空值下标与冗余类型转换告警
- 清理 `test_biobank_matching_plates.py`、`matching_analytics.py`、`matching_sheet_sync.py`、`matching_store.py` 共 35 条 Pyrefly 诊断（2 条空值下标错误 + 33 条冗余类型转换告警）。

### 2.20 `v2.7.58` — 修复配型谱与手动拉取全量更新问题并统一 17/19 列指纹
- `sync_pipeline.py`：新增 `_classify_assay_diff_detailed` 收集真正变动的测定 ID，升级 `_is_assay_row_changed` 核对物种/实体补绑定与 `condition_patch`；`_apply_matching_assays` 补齐 `skip_unchanged_rows` 逻辑，未变化行跳过 `UPDATE` 且不再灌入 TiDB Outbox 队列。
- `biobank_connectors.py`：`SyncCommitRequest` 默认开启 `skip_unchanged_rows=True`，使手动同步与自动定时同步统一按增量执行。
- `strain_sheet_normalizer.py`：`compute_normalized_fingerprint` 剥离空 `condition_patch`，保证旧版 17 列与新版 19 列空表型表的指纹等价，杜绝升级后误触发全量同步或推送假冲突。

### 2.21 `v2.7.59` – `v2.7.60` — 远端配型明细表一次性无损预构造扩展列并精简常驻界面
- `matching_sheet_sync.py`：提供幂等底层迁移工具函数 `ensure_remote_matching_columns`（兼容腾讯文档扫码直连与本地工作簿），自动识别所有配型明细表，按需扩容并仅在第 1 行写入缺失的 `表型标记`、`读板时点` 表头单元格，不碰业务数据行与备注列。
- `v2.7.60`：因该补列为一次性结构平滑演进，移除前台在线同步条的常驻「补齐远端新列」按钮及独立 API 路由，保持工作台界面简洁（后续常规推送也会自动按需扩列与增量同步）。

### 2.22 `v2.7.61` — 板读数键盘流改造为三轮循环录入（0-5 → H → T）与空格短/长按手势
- `PlateReadingBoard.vue` & `PlateReadingBoard.css`：
  - 替换原有单孔混录回溯方式，改为「① 裂解 0-5 → ② 晕环 H → ③ 混浊 T」三轮循环录入，每轮遍历本板全部已指派孔；末孔完成自动回到首位切入下一轮，板上方提供可点击三阶段切换胶囊；
  - `H`/`T` 轮分别支持 `H`/`1` 与 `T`/`1` 标阳、`0` 清除；
  - 空格键三轮统一升级为「短按跳过本孔并前进，长按（450ms）本步全阴并自动推进至下一轮」；
  - `Enter` 改为逐轮跳转（`0-5 → H → T → 保存进下一板`），`Ctrl+Enter` 随时提交；其余鼠标笔刷、读板时点、方向键导航等均完整保留。

### 2.23 `v2.7.62` — 二维配型矩阵聚类树单按钮四态轮换
- `MatchingMatrixGrid.vue`、`MatchingModule.vue`、`useMatchingWorkspace.ts`：将控件栏中「行聚类」「列聚类」「双进化树」3 个控件合并为 1 个「聚类树」轮换按钮（点击按 `关闭 → 双进化树 → 仅行树 → 仅列树 → 关闭` 轮换，单次请求切换），压缩控件栏占用。

### 2.24 `v2.7.63` — 全面完善中英文双语帮助中心（14 篇中英对称 + 语言热切换）
- `src/utils/help_manager.py`、`src/backend/routes/core.py`、`settingsAndStrain.ts`、`HelpView.vue`：打通 `?lang=` 双语帮助目录与正文拉取（英文优先读 `resources/help/en/*.md`，缺失安全回退中文，保持严格路径穿越守卫），前端监听 `appStore.locale` 实时热切换并保持当前阅读主题。
- 全面更新 `resources/help/*.md` 并新增云端数据库专题 `cloud_database_and_sync.md`（共 14 篇），补全 8 卡片菌毒种库、斑马标签打印、实验板与三轮键盘读数、内嵌轮换进化树、表型相似度推测、TiDB Cloud 双库同步、存储维护与前端构建更新等内容；同步新建 14 篇 1:1 对应的英文版 `resources/help/en/*.md` 及前后端双语单测。

### 2.25 `v2.7.64` — 重构配型板读数与实验明细空任务页面
- `PlateReadingBoard.vue`、`PlateReadingBoard.css`、`MatchingModule.vue`：修复未选面板/无实验板时右侧主卡片因 `width: fit-content` 缩成细长白柱的问题（空态改为全宽铺满）；区分「未选择面板（直接展示已有面板快捷入口 + 前往实验设计 / + 新建面板）」与「当前面板暂无实验板（一键前往实验设计生成板）」两类引导；同时区分实验明细表「筛选无匹配（一键重置筛选）」与「暂无数据」空态。

### 2.26 `v2.7.65` — BLAST 结果表超长查询序列换行与两行截断省略
- `BlastResultsTable.vue`：为查询序列列增设定宽容器 `.query-title-clamp`（`overflow-wrap: anywhere`、`word-break: break-all`、`-webkit-line-clamp: 2`、`text-overflow: ellipsis`），超长无空格文件名先自动换行、超两行省略截断，悬停 `title` 保留完整文件名；同步对 `NCBI` 与「操作」列及按钮添加 `white-space: nowrap` 与横向按钮组，避免右侧操作按钮被挤成竖排。

### 2.27 `v2.7.66` — 修复进入 BLAST 分析页后延迟自动弹出「分析历史」侧栏
- `BlastView.vue`：侧栏初始改为默认收起（`isSidebarOpen = ref(false)`），移除 `refreshTaskList` 异步回调中强行执行 `activeSideTool = 'history'; isSidebarOpen = true` 的历史遗留代码，仅在后台静默加载最新历史任务结果，不再延迟弹出遮挡表格或顶掉用户已选面板；同时收紧 `watch(() => blast.activeTaskId)` 避免内部选中任务触发二次重复拉取。

### 2.28 `v2.7.67` — 属码与保藏规则页分离细菌属码与噬菌体属码
- `GenusRulesPanel.vue`：新增「细菌属码 (B)」与「噬菌体属码 (P)」双标签切换栏（带各自规则计数徽标）与轻量过滤框，严格按分类隔离展示两类属码（优先读后端 `is_phage`/`category`，兜底识别 4 位第 3 位为 `P` 的噬菌体属码，`ZJ` 归细菌），不再混排；顶部公式提示、远程建表文案与「公式推算」按当前标签自动透传 `category: 'B' | 'P'`，保存新属码后自动切至对应分类标签。

---

## 3. 验证记录

- 后端定向单测：`pytest tests/test_biobank_matching_plates.py tests/test_biobank_matching_online_sync.py tests/test_biobank_matching_online_plate_sync.py tests/test_biobank_matching_analytics.py tests/test_cloud_db_outbox_and_mapper.py tests/test_cloud_db_write_hooks_and_allocation.py tests/test_repo_hygiene.py -q` 通过；`ruff` 与 `pyright` 0 错。
- 前端定向单测：`npx vitest run src/components/blast/__tests__/blastResultsTable.test.ts src/views/__tests__/blastViewSidebar.test.ts src/views/Strain/__tests__/genusRulesPanel.test.ts src/views/Strain/__tests__/preservationWorkbench.test.ts src/views/Strain/__tests__/strainHubRouting.test.ts` 全部通过。
- 前端静态检查与构建：`npm run lint`、`vue-tsc -b`、`npm run build` 全部通过。
