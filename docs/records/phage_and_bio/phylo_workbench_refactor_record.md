# 系统发育树构建与多环出图模块全栈重构留档

## 1. 背景与根因诊断
原「系统发育树构建与多环出图」模块存在以下结构性问题：
1. **样式控制四处重复且存在假联动**：`PhyloWorkbench.vue` 固定钉死「图形样式配置」、`VisualStylePanel.vue` 重复渲染、`PublicationFigurePreview.vue` 通过全局 `sharedPhyloStyle` 再次渲染（且字体/字号/标尺只套在外层 `div` 上对后端出图无效），`PublicationExportCard.vue` 则另起一套局部 `ref` 且在 `VisualStylePanel` 与 `DeliveryQcPanel` 中各嵌一次。
2. **真假标尺遮挡**：`TreeCanvas.ts` 已在画布左下角绘制动态标尺，但 `PhyloWorkbench.vue` 与 `PublicationFigurePreview.vue` 又硬叠了两块静态假标尺，直接压住真标尺。
3. **导航叠罗汉与步骤编号冲突**：「8步流程」「1..4 步」「第 0-1 / 2 / 3-5 / 6-8 步」多套编号并存，历史记录入口重复 3 次，导出入口分散 4 处，英文状态大字（PASS/WARN/FAIL）与底层命令直接裸露。
4. **少样本布局失调**：`TreeLayout.ts` 矩形树将树宽硬编码为 `720px`，4 株小树被拉伸为细扁横杠且支持率压枝。
5. **巨型文件膨胀**：`PhyloWorkbench.vue`（1067 行）、`usePhyloStore.ts`（1029 行）、`PublicationFigurePreview.vue`（926 行）、`PublicationExportCard.vue`（518 行）。

## 2. 本次重构方案与改动明细

### 2.1 后端发表级出图真联动（保留构树算法不变）
- [schemas.py](file:///f:/NCBI%20blast/src/phylo/models/schemas.py)：新增 `PublicationFontFamilyType`；在 `PublicationFigureRequest` 补齐向下兼容默认值字段 `font_family`（`sans-serif`/`serif`/`monospace`）、`font_scale`（`0.65..1.6`）、`show_scale_bar`（默认 `True`）。
- [publication_palettes.py](file:///f:/NCBI%20blast/src/phylo/delivery/publication_palettes.py)：新增 serif/monospace 候选字体表与基于 `contextvars.ContextVar` 的渲染字体上下文，`resolve_latin_font` / `pick_font_family` 按上下文自动路由并兼容无参调用。
- [renderer_helpers.py](file:///f:/NCBI%20blast/src/phylo/delivery/renderer_helpers.py)：`_configure_matplotlib_fonts(font_family)` 按字体族配置 Matplotlib `rcParams`。
- [publication_renderer.py](file:///f:/NCBI%20blast/src/phylo/delivery/publication_renderer.py)：`render()` 入口设置并在 `finally` 中恢复字体族上下文。
- [rectangular_layout.py](file:///f:/NCBI%20blast/src/phylo/delivery/rectangular_layout.py) 与 [circular_layout.py](file:///f:/NCBI%20blast/src/phylo/delivery/circular_layout.py)：`label_font` 应用 `font_scale` 限幅缩放；比例尺绘制改为受 `req.show_scale_bar` 控制。

### 2.2 前端核心渲染修复与单一样式事实源
- [phylo.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/types/phylo.ts)：新增 `TreeFontFamily`、`PublicationStyleOptions`，在 `TreeVisualSettings` 中补齐 `fontFamily` 与 `showScaleBar`。
- [TreeLayout.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/core/TreeLayout.ts)：矩形布局按叶节点数动态调整行距与树宽（`<=8` 株行距至少 34px，树宽在 `[240, 720]` 平滑伸缩）。
- [TreeSvgRenderer.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/core/TreeSvgRenderer.ts)：导出 `resolveFontStack()` 替换硬编码字体；支持率文字增加白色描边避让，防止压枝。
- [TreeCanvas.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/core/TreeCanvas.ts) 与 [TreeExportBuilder.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/core/TreeExportBuilder.ts)：仅保留随缩放动态计算的真实标尺并严格受 `showScaleBar` 控制；导出 SVG 同步使用 `resolveFontStack()`。
- Store 模块化拆分：
  - 新增 [phyloStyleState.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/stores/phyloStyleState.ts)：单一样式事实源、`buildPublicationRequest()` 与 `isPublicationStale()` 脏检测。
  - 新增 [phyloJobEvents.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/stores/phyloJobEvents.ts)：事件归约与元数据合并纯函数。
  - 新增 [phyloTreeOps.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/stores/phyloTreeOps.ts)：重定根、修剪与恢复操作。
  - 瘦身 [usePhyloStore.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/stores/usePhyloStore.ts)，保留全部对外导出契约并新增 `renderPublicationWithCurrentStyle()`。

### 2.3 工作台组件拆解与信息架构重做
- 删除旧 `PublicationExportCard.vue`、`useSharedPhyloStyle()` 全局变量、两处静态假标尺与重复样式卡。
- 新增组合式函数：[usePhyloWorkflowBus.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/composables/usePhyloWorkflowBus.ts)、[useStagePanZoom.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/composables/useStagePanZoom.ts)。
- 新增/拆分组件：
  - [PhyloTopBar.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PhyloTopBar.vue)：精简单行顶栏（模式切换 + 4 步进度 + 序列数 + 发送至 + 唯一历史任务入口）。
  - [PhyloHistoryDrawer.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PhyloHistoryDrawer.vue)：右侧滑出抽屉式历史记录（支持 `Esc`/遮罩关闭，打开任务自动跳至审阅）。
  - [VisualStylePanel.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/VisualStylePanel.vue)：唯一样式配置中心。
  - [PublicationExportPanel.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PublicationExportPanel.vue)：继承单一样式源的唯一高清出图与导出中心，底部折叠收纳原始归档与 [ItolIntegrationSection.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/ItolIntegrationSection.vue)。
  - [PhyloReviewSidebar.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PhyloReviewSidebar.vue)：3 个正交分页（样式与布局 / 高清出图 / 质检结论）。
  - [TreeViewport.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/TreeViewport.vue)：显性化快捷定根/还原拓扑与可关闭操作提示，收敛画布导出为「保存当前视图 SVG」。
  - [PublicationFigurePreview.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PublicationFigurePreview.vue)：瘦身并新增 `pub-stale-banner` 样式/拓扑变更提示栏与一键按当前样式重渲染。
  - [DeliveryQcPanel.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/DeliveryQcPanel.vue)：状态中文化（通过/警告/未通过），命令行折叠收纳，移除重复导出卡。
  - 清理 `PhageAniPanel.vue`、`ReferenceCurationPanel.vue`、`PipelineConfigPanel.vue` 中冲突步骤编号；`HistoryPanel.vue` 补充 `opened-job` 事件。
  - 瘦身 [PhyloWorkbench.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PhyloWorkbench.vue) 为薄外壳编排并保留 KeepAlive 行为。

## 3. 验证结果（定向门禁）
- **后端**：
  - `ruff check`：全部通过（0 错误）。
  - `pyright`：0 errors, 0 warnings, 0 informations。
  - `pytest tests/phylo/test_publication_journal_style.py`：15 passed。
  - `pytest tests/phylo/test_publication_journal_style.py tests/phylo/test_publication_and_itol_client.py tests/phylo/test_phylo_api.py`：25 passed，1 个既有无关失败 `test_rmtree_readonly_compatible_with_python311_onerror`（mock 函数签名仅收 `onerror` 而当前运行环境为 Python 3.13，本次未改动 `archive_store.py`）。
- **前端**（`src/web-next`）：
  - `npm run lint`：通过（0 错误）。
  - `npx vue-tsc --noEmit`：通过（0 错误）。
  - `npx vitest run src/modules/phylo/ src/views/__tests__/phase0UxBugs.test.ts src/views/__tests__/phase3WorkbenchPolish.test.ts src/router/__tests__/phase3RoutingAndNav.test.ts`：6 个测试文件，34 passed。
  - `npm run build`：通过（`built in 20.57s`）。

## 4. 追补修复：绘图工坊直跳发育树、面包屑重复与全屏双栏空间利用率
- **仪表盘路由修复**：[DashboardView.vue](file:///f:/NCBI%20blast/src/web-next/src/views/DashboardView.vue) 将快捷入口统一更新为正式路由（`科研绘图工坊` 由旧路径 `/tree` 改为 `/studio`，不再绕过菜单页直跳 `/comparative/phylo`；同步更新 `/sequence/blast`、`/genome/assembly`、`/automation`）。
- **面包屑去重**：[AppHeader.vue](file:///f:/NCBI%20blast/src/web-next/src/components/layout/AppHeader.vue) 当 `stageLabel === displayPageTitle` 时隐藏重复阶段段，修复 `/studio` 下出现 `首页 / 科研绘图工坊 / 科研绘图工坊`。
- **空间利用率与双滚动条/裁切治理**：
  - [WorkbenchHubLayout.vue](file:///f:/NCBI%20blast/src/web-next/src/components/layout/WorkbenchHubLayout.vue) 新增 `lockWorkspaceHeight`（默认 `false`），收紧 `.hub-header.compact` 与 `.tools-grid` 留白；[FigureStudioView.vue](file:///f:/NCBI%20blast/src/web-next/src/views/FigureStudioView.vue) 启用高度锁定并紧凑化卡片内边距。
  - [PhyloWorkbench.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PhyloWorkbench.vue) 移除第 1~3 步的居中窄卡片 `.centered-step`，全部 4 步统一采用「可折叠左侧工作栏 + 右侧全幅常驻进化树画布」双栏布局；[PhyloTopBar.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PhyloTopBar.vue) 新增侧栏收起/展开按钮并收紧垂直高度；[PhyloReviewSidebar.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/components/PhyloReviewSidebar.vue) 适配外层宽度与 100% 高度。
- **补充测试**：更新 `phase1UiFixes.test.ts`、`phase3RoutingAndNav.test.ts`、`phase3WorkbenchPolish.test.ts` 覆盖 `/studio` 跳转、面包屑去重、全程双栏画布与侧栏折叠。
- **复验结果**（`src/web-next`）：
  - `npm run lint`：通过（0 错误）。
  - `npx vue-tsc --noEmit`：通过（0 错误）。
  - `npx vitest run`（8 个相关测试文件）：8 passed，41 passed。
  - `npm run build`：通过（`built in 34.75s`）。
