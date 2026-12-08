# 进化树条目剔除/修剪研发记录

## 1. 需求背景

噬菌体分类鉴定工作台的「交互式拓扑树」此前只支持定根、折叠、着色与导出，无法在不重新建树的前提下
剔除个别菌株或某个支系。用户在审阅与图件导出阶段经常需要去掉重复株、非目标宿主或游离外群，
以获得更紧凑的发表级树图。

本次在节点右键菜单中新增“剔除该条目 / 剔除该支系”能力，并保证：

- 剔除结果写入任务记录，后续 Newick / iTOL / 出版图件导出均基于修剪后的树；
- 剔除前自动保留树快照，可在工具栏一键「撤销修剪」还原；
- 后端不可用时降级为前端本地修剪（仅影响当前交互视图与画布导出）。

## 2. 后端改动

| 文件 | 改动 |
| --- | --- |
| `src/phylo/pipeline/postprocess.py` | 新增 `prune_leaves(newick, leaf_names)`：按叶名剔除节点，折叠退化单子内部节点并把枝长累加到唯一子节点；返回实际剔除叶名与新 Newick；剔除全部叶节点时抛出 `ValueError` |
| `src/phylo/pipeline/executor.py` | 新增 `prune_saved_job(job_id, leaf_names, restore=False)`：首次修剪前把原树写入任务目录 `final_tree.full.nwk` 快照；修剪后重写 `final_tree.nwk`、重算拓扑指标、累计 `artifacts.pruned_leaf_names`，并清理已过期的 `publication_figures` / `itol_exports`；`restore=True` 从快照还原并清理快照 |
| `src/backend/routes/phylo.py` | 新增 `POST /api/phylo/jobs/{job_id}/prune`（`PruneJobRequest{leaf_names, restore}`），复用 `InvalidInputError/ValueError → 400` 的统一错误语义 |

约束与保护：

- 修剪后叶节点少于 2 个时拒绝操作（400），避免生成不可用树；
- 指定叶名在当前树中不存在时返回 400，不产生任何副作用；
- 快照文件位于任务目录，不进入数据库 schema，旧任务不受影响。

## 3. 前端改动

- `src/web-next/src/modules/phylo/core/TreeModel.ts`
  - 新增 `leafNamesUnder()` / `allLeafNames()` / `pruneLeaves()`：与后端相同的折叠规则，保证前后端修剪结果一致；
  - 不允许一次剔除全部叶节点（保持原树不变）。
- `src/web-next/src/modules/phylo/stores/usePhyloStore.ts`
  - 新增 `pruneNode()`：优先调用后端并重新载入修剪后的树；失败时本地修剪并提示“未写入任务记录”；
  - 新增 `restorePrunedTree()`：优先后端快照还原，失败时回退到前端加载时的原始树；
  - 新增 `prunedLeafNames` / `prunedCount` / `hasPrunedLeaves` 状态，随任务 `artifacts.pruned_leaf_names` 同步。
- `src/web-next/src/modules/phylo/components/TreeViewport.vue`
  - 节点右键菜单新增「剔除该条目」/「剔除该支系（N 个条目）」，经 `useConfirmDialog()` 二次确认；
  - 工具栏新增「撤销修剪 (N)」按钮；
  - 交互画布导出 SVG/PNG 与 Newick 导出自动基于修剪后的树。
- `src/web-next/src/modules/phylo/api/phyloApi.ts`
  - 新增 `pruneJob(jobId, leafNames, restore?)`。

## 4. 验证

- `ruff check` 与 `pyright`（主配置 + routes CI 配置）：0 errors；
- `pytest tests/test_phage_workflow_postprocess.py tests/phylo/test_publication_and_itol_client.py`：12 passed，
  覆盖叶节点删除、单子节点折叠枝长、引号标签、未知叶名、全删拒绝、快照写入/还原与过期图件清理；
- `vitest run src/modules/phylo/core/__tests__/phyloCore.test.ts`：10 passed（新增叶/支系修剪用例）；
- `vitest run phase3WorkbenchPolish / phase0UxBugs`：11 passed；
- `npm run lint`、`npm run build`：通过（Windows 临时目录被占用时需将 TEMP 指向工作区内可写目录）。

## 5. 使用说明

1. 在「交互式拓扑树」中右键目标叶节点 →「剔除该条目」；右键内部节点 →「剔除该支系（N 个条目）」；
2. 确认后树立即更新，任务记录同步写入；工具栏出现「撤销修剪 (N)」，点击可还原到本次修剪前的完整树；
3. 修剪会使历史出版图件与 iTOL 导出失效（提示重新生成），请重新点击「生成图件 / 从 iTOL 拉取出图」；
4. 若后端不可用，前端会降级为本地修剪，仅影响当前交互视图与 SVG/PNG/Newick 导出，不写入任务记录。
