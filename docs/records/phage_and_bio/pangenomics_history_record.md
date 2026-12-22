# 多样本泛基因组比较分析历史记录组件研发留档

## 1. 背景与目标

`PanGenomicsModule`（多样本泛基因组比较分析工作区）后端已具备 SQLite 任务持久化（`database/pan_genomics.db`）、磁盘结果落盘（`results/pan_genomics/<task_id>/result.json`）、有界 LRU 缓存回读及 `/history`、`/{task_id}/result`、`/{task_id}/cancel`、`DELETE /{task_id}` 等端点，但前端仅支持当次运行后即时展示，缺乏历史记录列表、命名管理与随时回看入口。本次为该分析工作台补齐完整的历史记录侧栏组件与持久化回看闭环。

## 2. 主要改动

### 2.1 后端命名与重命名能力
- `src/analysis/pan_genomics/types.py`：新增 `PanGenomicsRenameRequest`，约束 `task_name` 长度为 1–120 字符。
- `src/analysis/pan_genomics/db.py`：新增 `PanGenomicsDB.rename_task(task_id, task_name)` 更新名称与 `updated_at`。
- `src/analysis/pan_genomics/manager.py`：
  - 新增 `_build_default_task_name(samples)`，未填分析名称时按样本自动生成可读名称（2 株：`A vs B`；3 株及以上：`A、B 等 N 株`）。
  - 新增 `rename_task(task_id, task_name)`，执行空白与长度校验后更新数据库并返回最新状态。
- `src/backend/routes/pan_genomics.py`：新增 `POST /analysis/pan_genomics/{task_id}/rename` 路由（薄路由，非法名称返回 400，不存在返回 404）。

### 2.2 前端类型与 Bridge 扩展
- `src/web-next/src/views/Analysis/modules/pan_genomics/types.ts`：补齐 `PanGenomicsTaskStatus`、`PanGenomicsSummary`、`PanGenomicsTaskSampleParam`、`PanGenomicsTaskParams`、`PanGenomicsHistoryItem`，并为 `PanGenomicsAnalysisResult` 增加可选 `created_at` 与 `summary`。
- `src/web-next/src/bridge/domains/analysis.ts`：新增 `get_pan_genomics_history`、`get_pan_genomics_status`、`cancel_pan_genomics_task`、`delete_pan_genomics_task`、`rename_pan_genomics_task`，并对 `get_pan_genomics_result` 增加 `encodeURIComponent` 与完整返回类型。

### 2.3 前端历史记录组件与工作区集成
- 新增 `src/web-next/src/views/Analysis/modules/pan_genomics/composables/usePanGenomicsHistory.ts`：
  - 统一管理历史拉取、按需回读结果（通过递增请求序号 `resultRequestSeq` 避免快速切换竞态）、重命名（经 `useConfirmDialog().prompt`）、删除（经 `useConfirmDialog().confirm`）、取消及 WebSocket 实时状态同步。
  - 侧栏折叠状态持久化于 `localStorage`（`pan_genomics_history_collapsed`）。
  - 通过 `../../../../../bridge` 导入并在调用新增方法前做函数存在性判断，兼容已有局部 mock 测试。
- 新增 `src/web-next/src/views/Analysis/modules/pan_genomics/components/PanGenomicsHistoryPanel.vue` 与 `panGenomicsHistoryPanel.css`：
  - 复用 `annotation/utils/historySorting.ts` 的 `formatDisplayTime` 与 `sortAnnotationTasks`。
  - 支持搜索（名称/样本/ID）、状态筛选（全部/已完成）、时间排序切换（默认最新优先）、状态徽章、样本预览、核心/附属/特有统计胶囊及运行中迷你进度条。
  - 主查阅按钮与底部操作栏（载入配置/重命名/取消/删除）分离为兄弟节点，避免按钮嵌套，并为所有操作提供可区分的 `aria-label` 与 `:focus-visible` 焦点环。
- 改造 `src/web-next/src/views/Analysis/modules/pan_genomics/PanGenomicsModule.vue` 并抽离样式至 `panGenomicsModule.css`：
  - 采用左侧可折叠历史栏 + 右侧工作区双栏布局，窄屏（<= 1080px）自动切为上下排布。
  - 控制卡新增分析名称输入框（`shouldSubmitOnEnter` 过滤 IME）与历史栏展开/收起按钮（`aria-expanded`）。
  - 运行分析携带 `task_name`，完成后自动刷新历史并高亮当前记录；当前查阅历史结果时顶部展示已保存记录元信息条（名称、样本数、阈值、时间、重命名与新建入口）。
  - 支持从历史记录「载入配置」恢复样本列表（含外部文件样本）与聚类阈值。
  - 空态支持一键「打开最近一次结果」。
  - `workflowBus` 从菌株库携带 `sourceModule: 'strain'`、`metadata.linkId` 与 `sourceTaskId` 跳转时自动拉取并展示对应历史结果。

## 3. 测试覆盖
- 后端：`tests/test_phase2_pangenomics_and_phylo_queue.py`
  - 验证 `PanGenomicsDB.rename_task`、默认可读任务命名规则、`POST /{task_id}/rename` 正常/400/404 分支及 `/history` 回显。
- 前端：`src/web-next/src/views/Analysis/modules/pan_genomics/__tests__/panGenomicsHistory.test.ts`
  - 覆盖 9 个场景：挂载渲染、提交自定义名称并刷新高亮、快速切换竞态保护、搜索/筛选/排序、重命名、载入配置（含外部样本）、删除确认与联动清空、侧栏收起/展开与 `aria-expanded`、菌株库 `workflowBus` 自动回读。

## 4. UI 布局修复（v2.7.129）
- 修复 `.ph-list` 纵向 Flex 容器下 `.ph-card` 缺少 `flex: 0 0 auto` 及误设 `overflow: hidden` 导致的卡片垂直压扁裁切问题；为头部、过滤栏、主选择区与操作条补充 `flex-shrink: 0`，时间文本禁止换行，删除按钮 `margin-left: auto` 拉开距离。
- 为 `.pan-workbench-layout` 补充 `padding: 12px 16px 20px;`，收紧控制卡与空态占位卡留白（图标 `48px -> 36px`），确保首屏可见「打开最近一次结果」入口。
- `panGenomicsHistory.test.ts` 新增第 10 项样式防压扁回归断言。

## 5. 验证记录
- **前端定向验证**（Vitest + ESLint + 构建）：
  - `vitest run panGenomicsHistory.test.ts phase3WorkbenchPolish.test.ts phase3UiAndA11y.test.ts`：3 个测试文件 21 项用例全部通过（含 10 项历史记录与样式回归用例）。
  - `npm run lint`：通过（0 error）。
  - `npm run build`（`vue-tsc -b && vite build`）：通过（0 error）。
- **后端定向验证**：
  - `python -m ruff check src/analysis/pan_genomics src/backend/routes/pan_genomics.py tests/test_phase2_pangenomics_and_phylo_queue.py`：通过（`All checks passed!`）。
  - `pyright -p pyrightconfig.ci.json`：通过（`0 errors, 0 warnings, 0 informations`）。
  - `pyright -p pyrightconfig.json`：本次改动文件 0 error；仓库存量其他模块（`src/assembly/ngcs/`、`src/assembly/phage/`、`tests/figure_studio/`、`tests/test_biobank_preservation_workflow.py`）共报告 11 处未涉及本任务的既有类型错误。
  - `pytest tests/test_phase2_pangenomics_and_phylo_queue.py tests/test_repo_hygiene.py -q`：`26 passed`（含新增默认命名、重命名接口测试及零 Emoji / 按钮 `type` / 依赖守卫）。
- **仓库敏感配置检查**：`git ls-files config.json mail_config.json .idea` 无输出。
