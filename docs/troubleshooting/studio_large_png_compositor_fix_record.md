# 科研绘图工坊超大图渲染异常与合成层崩溃修复记录

日期：2026-12-20

## 现象
- 在科研绘图工坊「双树联动宿主谱与特异性矩阵」渲染 65×95 实测矩阵后，页面顶部导航栏、工具栏、左侧栏上半截消失变成浅蓝灰底色，画布上方出现错位白色矩形残块。
- 原图本身标题与左下角 Colorbar 在大矩阵下缩得极小，几乎不可读。

## 根因定位
1. **GPU 纹理超限与合成层瓦片丢弃（主因）**：
   - `save_publication_figure()` 对 PNG 的安全边长上限设为 `11500`，实际生成的 `results/figure_studio/host_matrix_20261220_132823_000096/host_matrix_dual_tree_heatmap.png` 像素尺寸为 **`9684 × 6475 px`（RGBA 解码 239.2 MB）**，超过常见 Electron/Chromium GPU 纹理上限（8192 px）。
   - `StudioPreviewStage.vue` 将 `preview-img` 的 CSS 宽高直接设为原图 `9684 × 6475 px` 并附加 `will-change: transform`，同时底部快照栏 `<img class="snap-thumb">` 再次加载同一张原图（双份解码约 478 MB），且舞台容器无合成层隔离，导致 Chromium GPU 合成器出现 Tile Eviction 与UI 撕裂。
2. **大矩阵排版失衡（次因）**：
   - `host_matrix_renderer.py` 的 `suptitle` 字号写死 `10.6 pt`，在 `34 × 28 in` 大画布上过小且 `top=0.91` 顶部留白过大。
   - 左下角 `ax_cbar` 放在 `gs[2, 1]`（仅占总宽约 `3.8%`），在大矩阵下被压成点状且文字向右溢出。

## 修复改动
- [src/figure_studio/models.py](file:///f:/NCBI%20blast/src/figure_studio/models.py)：`StudioFigureFile` 新增可选字段 `width`、`height`（兼容历史 `meta.json`）。
- [src/figure_studio/data_bridge.py](file:///f:/NCBI%20blast/src/figure_studio/data_bridge.py)：
  - `build_figure_files_and_save_meta()` 延迟导入 `Pillow` 读取 PNG 原图真实宽高写入元数据。
  - 新增 `render_preview_png_bytes()` 使用 `Image.Resampling.LANCZOS` 按 `max_dim` 等比降采样并缓存至同级 `_previews/` 目录（原图保持无损，下载不受影响）。
- [src/backend/routes/figure_studio.py](file:///f:/NCBI%20blast/src/backend/routes/figure_studio.py)：`GET /api/figure-studio/files/{render_id}/{filename}` 新增可选参数 `max_dim`（64–4096）。
- [src/figure_studio/palette.py](file:///f:/NCBI%20blast/src/figure_studio/palette.py)：将 PNG 导出最大边长上限由 `11500` 收紧至 `7200`（严格低于常见 8192 GPU 纹理上限；PDF/SVG 矢量格式不受影响）。
- [src/figure_studio/renderers/host_matrix_renderer.py](file:///f:/NCBI%20blast/src/figure_studio/renderers/host_matrix_renderer.py)：标题字号按画布宽度自适应（`11.0–28.0 pt`）并收紧顶部留白；左下角 Colorbar 改为独立 `fig.add_axes(...)` 与底部聚类树垂直分离，字号随画布自适应，并使用 `_format_cell_value` 显示色阶端值。
- [src/web-next/src/modules/phylo/core/FigurePreviewHelper.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/phylo/core/FigurePreviewHelper.ts)：`FigureUrlOptions` 增加可选 `maxDim`，`buildFigureUrlQuery()` 输出 `max_dim`。
- [src/web-next/src/modules/figure_studio/types/studio.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/figure_studio/types/studio.ts)：`StudioFigureFile` 增加可选 `width`/`height`。
- [src/web-next/src/modules/figure_studio/components/StudioPreviewStage.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/figure_studio/components/StudioPreviewStage.vue)：主预览图请求 `maxDim: 2400`、对比视图请求 `maxDim: 1600`、缩略图请求 `maxDim: 160`（下载按钮保留原图 URL）；状态栏优先显示原图真实尺寸；移除 `will-change: transform` 并在 `.studio-stage-wrap` 与 `.preview-stage` 上添加 `isolation: isolate; contain: layout paint;`。

## 验证结果
- 后端：
  - `pytest tests/figure_studio/test_figure_studio_renderers.py -q` → `13 passed, 1 warning in 14.77s`
  - `ruff check` 与 `pyright`（针对本次改动 5 个后端文件）→ 均 `0 errors`
  - 65×95 实测：导出 PNG 收敛为 `6890 × 6015 px`（≤7200）；`max_dim=2400` 预览为 `2400 × 2095 px`（`551.3 KB`，解码约 `19.2 MB RGBA`）。
- 前端（`src/web-next`）：
  - `npm run lint` → `0 errors`
  - `npx vitest run src/modules/figure_studio/ src/modules/phylo/` → `5 passed (5)` / `24 passed (24)`
  - `npm run build`（含 `vue-tsc -b` 与 `vite build`）→ 通过（`built in 18.36s`）

## 补充修复：预制色板切换未生效（同日排查）
- **根因**：`host_matrix_renderer.py`、`viridic_renderer.py`、`diversity_renderer.py` 均将 `palette` 简化为二元判断（仅 `monochrome` 与默认），导致 `nature` / `lancet` / `okabe_ito` 输出完全相同；`genome_map_renderer.py` 则完全未读取 `req.palette`；前端 `DiversityWindowTool.vue` 下拉也缺少 `lancet` 与 `okabe_ito`。
- **改动**：
  - [src/figure_studio/palette.py](file:///f:/NCBI%20blast/src/figure_studio/palette.py)：新增统一连续色板解析器 `get_continuous_colormap(palette_name, variant)`（覆盖 `host` / `viridic_sim` / `viridic_tri` / `diversity` 四类×四套色板）与 `resolve_phrog_color(category, palette_name)`。
  - 接入 [host_matrix_renderer.py](file:///f:/NCBI%20blast/src/figure_studio/renderers/host_matrix_renderer.py)、[viridic_renderer.py](file:///f:/NCBI%20blast/src/figure_studio/renderers/viridic_renderer.py)、[diversity_renderer.py](file:///f:/NCBI%20blast/src/figure_studio/renderers/diversity_renderer.py)、[genome_map_renderer.py](file:///f:/NCBI%20blast/src/figure_studio/renderers/genome_map_renderer.py)（含 GC / GC Skew 与 PHROGs 功能色标映射）。
  - [DiversityWindowTool.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/figure_studio/components/DiversityWindowTool.vue)：补齐 `lancet` 与 `okabe_ito` 选项。
  - [test_figure_studio_renderers.py](file:///f:/NCBI%20blast/tests/figure_studio/test_figure_studio_renderers.py)：新增 `test_all_continuous_palettes_produce_distinct_colors` 校验 4 套色板端到端输出差异。
- **验证**：
  - 后端：`pytest tests/figure_studio/test_figure_studio_renderers.py -q` → `14 passed, 1 warning in 16.64s`；`ruff check` 与 `pyright` 均 `0 errors`。
  - 前端：`npm run lint` → `0 errors`；`npm run build` → 通过（`built in 18.35s`）。

## 补充修复：宿主谱矩阵方向提示、动态聚类文案与一键转置
- **根因**：样本库/配型谱导出的实测 CSV 为 `噬菌体行 × 宿主列`，但 `studio.host.*` 文案写死为「宿主菌株行 / 噬菌体列」，导致用户观察到勾选与实际聚类轴相反。
- **改动**：
  - 新增纯工具 [matrixCsv.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/figure_studio/utils/matrixCsv.ts)：实现 CSV/TSV 解析与序列化、`summarizeMatrixOrientation()`（优先按 `HJPV`/`HJBV`/物种词识别方向，回退表头角标）及无损 `transposeMatrixCsv()`。
  - 更新 [zh_CN/studio_tools.json](file:///f:/NCBI%20blast/src/resources/locales/zh_CN/studio_tools.json) 与 [en_US/studio_tools.json](file:///f:/NCBI%20blast/src/resources/locales/en_US/studio_tools.json)：对称更新并新增方向提示、动态聚类选项和转置文案。
  - 更新 [HostMatrixTool.vue](file:///f:/NCBI%20blast/src/web-next/src/modules/figure_studio/components/HostMatrixTool.vue)：展示当前识别的行列方向（如 `当前：65 噬菌体行 × 95 宿主列`），聚类复选框随方向动态标注「左侧聚类树 / 底部聚类树」；新增「行列转置」按钮，转置时同步互换 `clusterRows`/`clusterCols` 并暂存/恢复 `colGroups`。
  - 新增单测 [hostMatrixTranspose.test.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/figure_studio/__tests__/hostMatrixTranspose.test.ts)。
- **验证**：
  - 后端：`pytest tests/test_repo_hygiene.py -q` → `18 passed in 9.60s`（双语键 1:1 对称）。
  - 前端：`npm run lint` → `0 errors`；`npx vitest run src/modules/figure_studio/ src/views/__tests__/phase8I18nWaves.test.ts` → `4 passed (4)` / `10 passed (10)`；`npm run build` → 通过（`built in 18.23s`）。
