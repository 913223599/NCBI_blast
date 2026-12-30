# 科研绘图工坊新增「基因类别丰度分面条形图」实施记录

- **日期**：2026-12-30
- **涉及模块**：`src/figure_studio/`、`src/backend/routes/figure_studio.py`、`src/web-next/src/modules/figure_studio/`、`src/web-next/src/views/FigureStudioView.vue`、`src/web-next/src/router/index.ts`、`src/web-next/src/stores/workflowBus.ts`、`src/resources/locales/{zh_CN,en_US}/`

## 1. 功能与版式设计
1. **分面水平条形图渲染引擎**（`GeneAbundanceRenderer`）：
   - 顶部浅灰分面列标题栏（支持单样本双指标如 `GO Number` / `Gene Number`，或 2–8 株样本横向对比如 `z4-27` / `k13-2` / `3-12`）；
   - 右侧顺时针 90° 竖排浅灰分组条带，按每组真实物理高度自动折行与自适应字号，防止短分组长标题溢出重叠；
   - 左侧条目标签左对齐并配对齐刻度点，支持用户指定关键功能条目红色加粗高亮（如 `antioxidant activity`、`Lysis`）；
   - 柱端精确数值标注 + 字符宽度自适应右侧留白，支持 `free`（各列独立刻度）与 `shared`（所有列统一刻度）两种横轴模式，以及 4 套期刊色板（经典红/绿/蓝分面、`Lancet`、`Okabe-Ito`、黑白灰阶）；
   - 复用 `palette.py` 双字体自动路由与多格式导出（PDF / SVG / PNG）。
2. **多源数据桥接**（`data_bridge.py`）：
   - `parse_gene_abundance_csv`：兼容带分组列（`Group, Term, Col1, Col2...`）与无分组列（`Term, Sample1, Sample2...`）的 CSV / TSV 表格，自动清洗 UTF-8 BOM、千分位逗号并跳过 `合计 / Total` 汇总行；
   - `build_gene_abundance_from_genomes`：复用系统内已完成的 Pharokka/Prokka 注释任务或本地 GBK 文件，支持按 PHROGs 功能大类或具体基因产物聚合，并支持单样本双指标与多样本对比；
   - 内置两套演示预设：`go_distribution`（GO 与基因双列分布）与 `phage_functions`（三株噬菌体 Pharokka 功能分类对比）。
3. **前端接入与工作流联动**：
   - 在科研绘图工坊新增第 8 张工具卡片 `gene_abundance` 与路由 `/studio/gene-abundance`；
   - 在 `workflowBus` 注册 `studio_gene_abundance` 目标，支持接收 `gbk` / `tsv` 产物；
   - 复用 `BioTabs`、`SearchableSampleSelect`、`StudioPreviewStage` 及 `tokens.css` 语义令牌，补齐 `zh_CN` / `en_US` 对称词条。

## 2. 校验结果
- **后端**：`ruff check` 通过、`pyright` 0 errors、`pytest tests/figure_studio/test_gene_abundance_renderer.py tests/test_repo_hygiene.py` 全通过，双预设渲染 PNG 经视觉核验无遮挡/溢出。
- **前端**：`vitest` 定向测试全通过（含新增 `geneAbundanceTool.test.ts` 与 `bioUiLibrary.test.ts` / 路由 / 总线 / 双语回归）、`npm run lint` 通过、`npm run build` (`vue-tsc -b && vite build`) 构建通过。
