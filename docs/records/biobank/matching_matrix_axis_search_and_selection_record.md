# 配型谱二维矩阵行/列搜索、双轴勾选与仅展示已勾选留档（v2.7.186）

## 1. 背景与目标

在「菌株-噬菌体配型谱 · 二维配型矩阵」面对数十至上百条噬菌体与宿主菌组合时，原有视图仅支持噬菌体（行）复选，缺少宿主菌（列）勾选、行/列检索以及聚焦查看已选子矩阵的能力。本次改造在保持原大矩阵按需视窗、单元格全局索引编辑与内嵌 UPGMA 双进化树对齐的基础上，补齐行/列搜索、双轴勾选与「仅展示已勾选」闭环。

## 2. 核心实现

1. **纯函数过滤与勾选引擎 (`src/web-next/src/views/Strain/modules/matching/utils/matrixFilter.ts`)**：
   - `parseMatrixSearchTokens` / `matchesMatrixSearch` / `filterMatrixAxisIndices`：支持模糊编号/名称、宿主物种名、逗号/空白多词 OR 匹配及编号区间（`HJPV0001-HJPV0010`、`HJPV0001-10`、`KP-101~KP-105`），避免将 `KP-101` / `KP-Refractory` 等含连字符编号误判为区间，并校验同属前缀防止跨属误命中。
   - `resolveVisibleMatrixIndices`：输出真实全局原始索引，确保单元格编辑 (`edit-cell`) 与内嵌进化树叶数剪枝零错位；在开启「仅展示已勾选」时按双轴勾选取交集、单轴勾选保留另一轴全部匹配项、无勾选或与搜索词无交集时返回明确空态原因。
   - `mergeAxisSelection`：对搜索匹配集切换勾选/取消，不误伤搜索范围外的既有勾选项。
2. **行/列筛选工具条与批量筛选弹窗 (`src/web-next/src/views/Strain/modules/matching/components/MatrixAxisFilterBar.vue`)**：
   - 内联提供行与列独立搜索框（`Esc` 清空）、`勾选匹配 / 取消匹配`、已选计数与单项清空芯片、`仅展示已勾选`（`aria-pressed`）切换及 `重置筛选`。
   - 复用 `BioDialog` 与 `StrainPhageRangePicker` 提供批量筛选弹窗，支持属/种筛选、编号区间与拖拽框选，并可一键「应用并仅展示已勾选」。
3. **二维矩阵双轴勾选与工作台联动 (`MatchingMatrixGrid.vue` / `useMatchingWorkspace.ts` / `MatchingModule.vue`)**：
   - 标准与转置视角均提供行头/列头双轴勾选（`<label>` 包裹编号扩大点击目标）、已选高亮及左上角当前显示行全选/半选态（`indeterminate`）；转置时搜索词与已选状态自动随实体角色同步，切换面板自动重置筛选态。
   - 筛选无结果时复用 `BioEmptyState` 引导恢复；触达区域样式收敛至 `tokens.css` 语义令牌。
   - `useMatchingWorkspace` 补齐 `setSelectedPhageIds`、`setSelectedHostIds` 与 `toggleSelectAllHosts`，工作台顶栏同步透传宿主菌勾选态及 `SendToMenu` 流转入口。

## 3. 验证记录

- 纯函数与组件单测：`matrixFilter.test.ts`（5 项）、`matchingMatrixGrid.test.ts`（9 项）、`matchingModule.test.ts`（13 项），连同 `Strain/__tests__/`、`bioUiLibrary.test.ts`、`phase3UiAndA11y.test.ts` 共 18 个测试文件 159 项用例全部通过。
- 静态检查与构建：`npm run lint`（0 错误）、`npm run build`（`vue-tsc -b` + Vite 构建通过）、`node scripts/sync_version.mjs --check` 及 `tests/test_repo_hygiene.py` 通过。

## 4. 搜索误匹配根因修复记录

- **问题根因**：
  1. `matchesMatrixSearch` 将隐藏的数据库随机主键 `item.id`（形如 `rec_<12位hex>`）纳入子串匹配，导致输入任意两位数字（如 `16`、`05`）都会随机撞中约 4.2% 主键含对应字符的无关菌株/噬菌体（如 `HJPV0026`、`HJPV0034`、`HJBV0038` 等）。
  2. 对纯数字搜索词直接做 `label.includes(token)`，会把四位补零编号中的前导零与十位数字拼凑误命中（如搜 `05` 误命中 `HJBV0050`~`HJBV0059`、搜 `16` 误命中 `HJPV0160`）。
- **修复内容**：
  - 在 [rangePicker.ts](../../../src/web-next/src/views/Strain/modules/matching/utils/rangePicker.ts) 抽取 `matchesVisibleTextToken`，纯数字搜索词仅按独立数字段去前导零后数值精确相等匹配，非纯数字词保持严格按顺序的连续子串匹配，同步用于 `filterPickerRecords` 与 `matchesMatrixSearch`。
  - 在 [matrixFilter.ts](../../../src/web-next/src/views/Strain/modules/matching/utils/matrixFilter.ts) 移除对隐藏 `item.id` 的子串检索，仅检索界面可见的编号/名称与物种名；同步支持纯数字序号区间（如 `2-5`、`01~02`）。
  - 在 [matrixFilter.test.ts](../../../src/web-next/src/views/Strain/__tests__/matrixFilter.test.ts) 新增回归用例，覆盖随机 `rec_` 主键不误命中、纯数字不因补零错位误命中以及带前缀渐进搜索与纯数字区间匹配。
