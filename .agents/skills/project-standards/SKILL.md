---
name: project-standards
description: >-
  NCBI Bio-Station 项目专属开发规范、分层架构红线、前后端契约与全栈质量门禁操作手册。
  在编写或重构代码、审查静态错误、补齐单元测试或准备提交前启用本技能。
---

# 项目开发规范与质量门禁

详细测试断言条目与踩坑清单见 [quality-gates-and-pitfalls.md](./references/quality-gates-and-pitfalls.md)。

## 1. 后端独有契约
- **分层与安全**：`tests/test_core_layer_and_task_db.py` 校验 `src/core/` 禁导 `src/backend/` 与 `routes/` 禁导 `api_server`；`tests/test_static_safety_guards.py` 校验请求走 [http_guard.py](../../../src/core/http_guard.py)（`validate_http_url` / `safe_urlopen` / `build_safe_request`）及解压走 [archive_guard.py](../../../src/utils/archive_guard.py)。
- **任务队列与编码**：异步任务 DB 须继承 `BaseTaskDB` 并实现 `reset_interrupted_tasks()`；`subprocess` 传 `text=True` 须显式 `encoding="utf-8"`。
- **静态与复杂度**：Ruff 圈复杂度 `C901 <= 25`；`pyrightconfig.ci.json` 与 `pyrightconfig.json` 均须 `0 errors`。
- **依赖与复用**：第三方 Python 导入须同步至 `requirements.txt`（或 `requirements-optional.txt`）与 [dependency_manifest.py](../../../src/utils/dependency_manifest.py)；禁用手写静态字典绕过已有词典服务。
- **可扩展 CSV 兼容**：读取业务 CSV（如 `16S鉴定结果.csv`）须按表头列名映射字段并兼容历史旧列自动补齐，禁硬编码列下标；写回须经同目录临时文件 + `os.replace` 原子写 `utf-8-sig`，重跑流水线时自动保留人工补充列。
- **矢量 SVG 导出统一复用**：Matplotlib 图件导出统一走 [figure_export.py](../../../src/utils/figure_export.py)（`save_matplotlib_figure`），强制 `svg.fonttype="none"` 保留可编辑 `<text>`、`pdf.fonttype=42` 与 PNG 最大尺寸保护，禁止在渲染器内写死 `"svg.fonttype": "path"` 或散落 `fig.savefig()`。
- **禁止调参修复**：算法缺陷与回归须从机制、数据结构或 Bug 根因修复，禁止针对单样本/评测集硬凑魔数、经验倍率或特例分支掩盖问题；自适应门控须基于实测分布统计量（如谱谷、MAD、泊松/二项检验、Lander-Waterman 期望覆盖）推导，并在多分布/跨样本下验证无回归。

## 2. 前端 (`src/web-next`) 与 Electron 契约
- **Design Tokens 三层分层与色板边界**：通用 UI 色彩、圆角、阴影、遮罩毛玻璃与过渡时序统一以 [tokens.css](../../../src/web-next/src/assets/styles/tokens.css) 为单一事实源（Tier 1 基础色板 → Tier 2 表面/文字/边框与 `--tone-*`/`--status-*` 语义令牌 → Tier 3 排版/圆角/多层阴影/遮罩/动效），由 `global.css` 顶部 `@import` 注入；`components/ui/` 与新增/改造的通用组件须 100% 消费语义 Token，禁新增零散硬编码主色/阴影/圆角，**不侵入**科研图表专属色板（Nature/NPG、Okabe-Ito）及生物序列/功能分类着色。原生顶层 `<dialog.bio-dialog>` 入场动效（`@starting-style` + `transition-behavior: allow-discrete`）统一维护在 `global.css` 并兼容 `prefers-reduced-motion`。
- **BioUI 组件库强制复用、存量顺手收敛与缺件确认（`bioUiLibrary.test.ts`）**：编写或改造任何前端界面前，必须先核对 [frontend_component_library_spec.md](../../../docs/specs/frontend_component_library_spec.md) 与 [components/index.ts](../../../src/web-next/src/components/index.ts) 并直接复用四层组件库（`BioDialog` / `BioDrawer` / `BioAlertBanner` / `BioCard` / `BioStatusBadge` / `BioEmptyState` / `BioMetricStrip` / `BioTabs` / `BioPagination`、工作台套装 `AnalysisWorkbenchShell` + `WorkbenchQueueCard` / `WorkbenchProgressCard` / `WorkbenchHistoryList` / `WorkbenchHistoryCard` 及 `SearchableSampleSelect` / `WorkbenchHubLayout` / `OperationOverlay` / `AppIcon` / `CopyAboveButton` / `AsyncModuleLoading` / `AsyncModuleError` 等）；严禁在 `.vue` 或 `.css` 中手写 `modal-backdrop`/`modal-overlay`/`drawer-overlay` 遮罩、伪 `<div role="dialog">`、非白名单常规原生 `<dialog>`、`dr-banner` 类名、重复队列/进度/历史卡片、重复分页条及重复 `@keyframes *spin*`。修改存量业务代码时，如遇到本次改动直接相关的未组件化 UI（自写按钮/输入框/切换栏/空态/徽章）或未 Token 化的硬编码色值与 `z-index`，顺便一并收敛至 BioUI、`wb-*` 基座类与 `tokens.css`（保持在触达范围内，避免无关大改）。若组件库中不存在或尚未开发所需公共组件，编码前必须先向用户说明场景并确认实现策略（入库沉淀、扩展现有组件或页面特例），严禁私自造轮子。
- **模板与 A11y（`phase3UiAndA11y.test.ts` + `test_repo_hygiene.py`）**：非提交 `<button>` 显式 `type="button"`；原生 `<dialog>` 禁加 `role="dialog"` 或 `aria-modal`；禁原生 `alert`/`confirm`/`prompt`，统一用 `useConfirmDialog()`；回车提交须经 `shouldSubmitOnEnter(event)`（`src/utils/ime.ts`）过滤 IME 组字态。
- **TS/JS 与兼容性**：生产代码禁 `any`、裸 `console.*`（改用 `createLogger()`）及原生 `Object.groupBy` / `Map.groupBy`（兼容 Node 20）。
- **多语言与版本匹配**：`zh_CN` / `en_US` JSON 键名 1:1 对称；`three` 与 `@types/three` 主次版本一致；`electron-shell/main.js` 禁现旧名 `NCBI BLAST Pro`。
- **文案去黑话与注释精炼**：界面文案与提示直白准确，禁止暴露研发阶段代号或内部实现黑话，低频维护操作收纳至折叠区并配简短说明；代码注释简明精确、直指意图与约束。
- **可编辑表格交互复用**：批量录入表格复用 `src/utils/tableKeyboardNav.ts`（方向键/回车切格，放行 `<select>` 上下原生选择、文本格内光标移动与 IME/修饰键）及 `src/utils/originalCodePaste.ts`（Excel 多行粘贴与 UTF-8-BOM 导出）。
- **前端 SVG 导出复用**：SVG/PNG 矢量图导出统一复用 `src/utils/svgExport.ts`（保留原生可编辑 `<text>`、补齐 XML 声明与命名空间、防 Canvas 溢出），禁重复手写 `XMLSerializer` + `image/svg+xml` 下载。

## 3. 分层定向验证规范（提交前必读）

原则：**日常提交与推送 Git 仅针对本次改动涉及及可能影响的模组执行验证，不对未涉及模组做全量回归，避免重复耗时。**

### 必选轻量基线（每次提交通用）
```powershell
git ls-files config.json mail_config.json .idea   # 须无输出
node scripts/sync_version.mjs --check             # 若改版本号先用 --set / --bump 同步
```

### Git 提交说明规范
- 每次 `git commit` 除标题行（建议含版本号）外，必须在提交说明正文中按步骤或功能模块分条写明具体改动内容、受影响模块及核心行为变化，禁止只写单行泛泛标题。
- 推荐使用 UTF-8 文件配合 `git commit -F <msg-file>` 或多段 `-m` 提交，确保提交记录清晰可追溯且无 Emoji。

### 按改动影响面定向校验对照表
先通过 `git diff --name-only` 确认本次变更范围，按命中的类别组合执行对应项（未命中类别跳过）：

1. **仅前端模组 (`src/web-next/`)** — 跳过 Python `ruff`/`pyright`/`pytest`：
   ```powershell
   Push-Location "src\web-next"
   npx vitest run <本次改动关联的 *.test.ts>
   npm run lint
   npm run build
   Pop-Location
   ```
2. **仅 Electron 桌面壳 (`electron-shell/`)** — 跳过无关 Python 测试：
   ```powershell
   node --check electron-shell/<修改的脚本>.js
   npm --prefix src/web-next run lint:electron
   # 若改动了 preload.js 或 IPC 桥接契约，追加运行受影响的前端测试与 vue-tsc -b
   ```
3. **仅后端业务模组 (`src/backend/`、`src/analysis/`、`src/assembly/`、`src/phylo/`)** — 跳过前端 ESLint/Vitest/构建及无关测试套件：
   ```powershell
   ruff check <改动目录或文件>
   # 仅改动 src/backend/{routes,services} 用 pyrightconfig.ci.json；涉及 src/core、analysis、assembly、phylo 等用 pyrightconfig.json
   .\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json
   $env:PYTHONPATH="."; $env:PYTHONUTF8="1"
   .\.venv\Scripts\python.exe -m pytest <对应模块的 tests/test_*.py> -q
   # 如改动 HTTP 请求、压缩解压、core/routes 导入边界或依赖清单，追加对应守卫单测：
   # tests/test_repo_hygiene.py tests/test_static_safety_guards.py tests/test_core_layer_and_task_db.py
   ```
4. **仅文档、规范或多语言词条 (`docs/`、`.agents/`、`src/resources/locales/`)** — 跳过前后端构建与无关测试：
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/test_repo_hygiene.py -q
   ```
5. **公共底座重构或正式打包发版前**（改动 `src/core/`、`src/backend/api_server.py`、全局构建脚本/依赖清单，或准备发布桌面端安装包）：
   ```powershell
   .\.venv\Scripts\python.exe src\utils\verify_and_install_deps.py --preflight-json
   npm run verify   # 无外网环境改用 scripts/verify_all.ps1 -SkipLegacyScan
   ```
