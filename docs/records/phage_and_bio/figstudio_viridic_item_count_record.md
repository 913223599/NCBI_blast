# 科研绘图工坊 VIRIDIC 出图数据条目数可选研发记录

## 1. 需求背景

科研绘图工坊「VIRIDIC 双向相似性与 ANI 矩阵」工具此前直接使用进化树第 1 步固化的
16 条精算矩阵（1 条查询株 + 15 条 Mash 近邻），前端没有任何条数入口。用户既无法在出图时
只保留同种/同属核心株系以提升可读性，也无法在需要时把矩阵扩展到更多近邻。

本次改造把“数据条目数”同时前移到 ANI 精算阶段与出图阶段：

- **出图阶段**：可选择 2..N 个条目出图（N 为数据源矩阵实际条目数），默认使用全部条目；
- **ANI 精算阶段**：第 1 步新增 `ani_matrix_max`（默认 16，含查询株），允许任务产出更大的矩阵，
  出图工具的数据条目上限随之自动扩大。

## 2. 后端改动

| 层 | 文件 | 改动 |
| --- | --- | --- |
| 数据契约 | `src/figure_studio/models.py` | `ViridicRenderRequest` 新增 `max_items`（0 表示全部，范围 0..200） |
| 数据桥接 | `src/figure_studio/data_bridge.py` | 新增 `truncate_viridic_items()`：按“查询株 → 最相近参考株”顺序截取前 N 行/列，同步截断 wgANI、AF 与基因组长度；`/sources` 的进化任务数据源新增 `matrix_label_count` |
| 路由 | `src/backend/routes/figure_studio.py` | 解析数据源后按 `max_items` 截断矩阵，响应 `metadata.item_count` 记录实际条目数；非法条目数（=1）返回 400 |
| 精算流水线 | `src/phylo/models/schemas.py` | `DeliveryScopeConfig` 新增 `ani_matrix_max`（默认 16，范围 2..200） |
| 精算流水线 | `src/phylo/pipeline/phage_workflow.py` | 第 1 步按 `ani_matrix_max - 查询株数` 截取 Mash 近邻；新增 `select_matrix_genomes()` 对最终精算集合做上限保护，且始终保留全部查询株 |

说明：

- 矩阵顺序本身即“查询株 → Mash 近邻”，因此前 N 条截取不会改变相似性排序语义；
- Newick 树不受截断影响：渲染器仅按子集内叶名对齐树序，缺失叶自动补到末尾；
- 常规流程（无本地离线参考目录）下默认值 16 与改造前完全一致；若配置了本地参考目录，
  默认同样收敛为 16 条（查询株 + 本地参考 + Mash 近邻顺序），可通过调大 `ani_matrix_max` 恢复扩展。

## 3. 前端改动

- `src/web-next/src/modules/figure_studio/components/ViridicHeatmapTool.vue`
  - 新增「数据条目数」下拉框：`全部条目（共 N 个）` + `2..N 个条目`；
  - 数据源切换后若目标条目数超出新数据源矩阵规模，自动回退为“全部条目”；
  - 渲染请求透传 `max_items`。
- `src/web-next/src/modules/figure_studio/types/studio.ts`
  - `StudioPhyloSourceItem.matrix_label_count`、`ViridicRenderPayload.max_items`。
- `src/web-next/src/modules/phylo/components/PhageAniPanel.vue`
  - 第 0 步新增「ANI 精算矩阵条目数（含查询株）」数字输入，附“计算量约按平方增长”的提示；
- `src/web-next/src/modules/phylo/{types/phylo.ts,stores/usePhyloStore.ts}`
  - `DeliveryScopeConfig.ani_matrix_max` 及默认值 16，兼容旧任务配置缺失字段。
- `src/resources/locales/{zh_CN,en_US}/studio_tools.json`
  - 新增 `studio.viridic.items_*` 双语词条（中英键 1:1 对称）。

## 4. 验证

- `ruff check`（改动 Python 文件）：通过；
- `pyright -p pyrightconfig.json`（figure_studio / phylo）与 `pyright -p pyrightconfig.ci.json`（routes）：0 errors；
- `pytest tests/figure_studio/test_figure_studio_renderers.py`：通过（含新增条目截断与 `max_items` 路由用例）；
- `pytest tests/phylo/test_phage_ani_and_ref.py::test_ani_matrix_max_caps_precise_matrix_entries`：通过
  （覆盖 `ani_matrix_max=4` 精确截断与默认 16 条）；同文件内 `test_viridic_formula_and_overlap_dedup`、
  `test_macro_family_host_sampling_1000_scale` 为当前机器缺少 makeblastdb / INPHARED 数据库的环境性失败，与本次改动无关；
- `vitest run phase0IntegrityUi / phase8I18nWaves / phase3WorkflowHandoff`：通过（含新增选择器透传用例）；
- `npm run lint`、`npm run build`：通过（构建时因系统临时目录占用，需将 TEMP 指向工作区内可写目录）。

## 5. 使用说明

1. 噬菌体鉴定工作台第 0 步把「ANI 精算矩阵条目数」从 16 调大（如 30）后运行第 1 步，任务产出的矩阵即可包含更多近邻；
2. 科研绘图工坊 →「双向相似性与 ANI 矩阵」→ 选择该任务后，「数据条目数」下拉框上限会与矩阵实际条目数一致；
3. 选择较少条目即可得到更易读的发表级热图，条目顺序固定为“查询株 → 最相近参考株”，聚类重排仍按开关生效。

## 6. 补充：大矩阵数值标注自适应

条目数扩到 18 条以上时，原渲染器用硬阈值 `n <= 28 / n <= 18` 关闭单元格数值标注，导致
40 条矩阵的相似性与覆盖度数值整片消失。现已改为按实际单元格尺寸自适应：

- 移除 `n <= 28`、`n <= 18`、`n <= 24` 等硬性关闭分支，统一按单元格边长（pt）计算字号：
  `num_fsize = clamp(cell_pt * 0.26, 2.6, 7.2)`，左下三层指标使用 `small_fsize`；
- 仅当单元格 `< 8pt` 时放弃相似性数值（约 200 条以上），左下三层指标在单格 `< 5pt` 时隐藏，
  避免极端规模下文字糊成一团；
- 32 条以上时画布随条目数适度放大（每多 1 条增加 0.30 英寸，上限 20 英寸），
  保证 40 条矩阵的数值仍清晰可读；
- 新增回归测试 `test_viridic_value_annotations_scale_to_large_matrices`：在 n=30 下断言
  双三角与树-下三角图仍分别绘制不少于 n² 与 n(n-1)/2 个数值文本。
