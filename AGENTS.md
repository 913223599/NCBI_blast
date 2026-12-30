# NCBI Bio-Station 项目架构与契约

## 1. 核心目录与版本事实源
- **后端 (`src/`)**：FastAPI `src/backend/api_server.py`、核心 `src/core/`（含统一 AI 网关 `ai_gateway/`）、分析 `src/analysis/`（含 16S 检测报告 `detection_report/`）、组装 `src/assembly/`（含内置 NGCS 与 `ngcs/native/` C++20 核心）、系统发育 `src/phylo/`、科研绘图 `src/figure_studio/`、前噬菌体推理 `src/phage_discovery/`、远端运维 `src/ops/`。
- **前端 (`src/web-next/`)**：Vue 3 + TS + Pinia + Router，桥接 `src/web-next/src/bridge/`，产物 `src/web-next/dist/`。
- **桌面壳 (`electron-shell/`)**：`main.js`、`preload.js`、`ai_helper_window.js`、`security_utils.js`、`dev-runner.js`、`electron-builder.config.js`。
- **版本事实源**：[version.json](version.json)，通过 [scripts/sync_version.mjs](scripts/sync_version.mjs) 同步包清单与兜底常量。

## 2. 项目硬约束
1. **单向依赖**：`src/core/` 禁导 `src/backend/`；`src/backend/routes/` 保持薄路由，禁导 `src.backend.api_server`。
2. **安全守卫**：外部 HTTP 请求经 [src/core/http_guard.py](src/core/http_guard.py)；归档解压经 [src/utils/archive_guard.py](src/utils/archive_guard.py)。
3. **离线 CI 兼容**：`playwright`、`openpyxl`、`xlrd`、`lxml`、`PIL`、`openai`、`torch`、`pyrodigal`、`scipy`、`pandas` 函数内延迟导入并提供降级路径，保证 `pytest -m offline` 独立通过。
4. **依赖同步**：新增 Python 第三方库须同步至 `requirements.txt`（或 `requirements-optional.txt`）及 [src/utils/dependency_manifest.py](src/utils/dependency_manifest.py)。
5. **敏感数据**：禁将 `config.json`、`mail_config.json`、`detection_report_config.json`、`sangon_16s_config.json`、`.mail_auth`、`.sangon_auth`、AI 网关运行期凭据/日志、真实云库或企业文档 URL/File ID 及个人邮箱写入示例、测试或提交历史。
6. **按影响面定向验证**：日常开发提交与推送 Git 仅针对本次改动及直接关联模组执行静态检查、定向单测与对应端构建，不对未涉及模组执行全量回归（详见 [project-standards](.agents/skills/project-standards/SKILL.md)）；仅在改动公共底座（`src/core/`、全局配置/依赖）或正式打包发版前执行全量 `npm run verify`。
7. **文案去黑话与注释精炼**：界面文案、按钮与提示面向用户直白表达，禁止暴露阶段代号（如 Phase 2A）或工程黑话（如 shadow、Dry-Run、L0 水位），低频维护工具收纳至折叠区并配一句话说明；代码注释简明精确，直指意图与边界约束。
8. **Git 提交分步留痕**：每次 `git commit` 须在提交说明正文按功能模块或执行步骤分条写明具体改动内容（含行为变化与关键影响面），禁止仅写单行泛泛标题。
9. **禁止调参修复**：修复算法或模型缺陷须从机制、数据结构或 Bug 根因入手，严禁针对单一样本或评测集反复试凑硬编码魔数/经验倍率来掩盖回退；确需自适应门控时，须由实测分布统计量（如谱谷、MAD、泊松/二项检验或 Lander-Waterman 覆盖率）推导，并完成跨分布验证与留档。
10. **前端组件库强制复用、Design Tokens、缺件先确认与顺手收敛**：开发或改造前端界面前，必须先核对 [frontend_component_library_spec.md](docs/specs/frontend_component_library_spec.md) 与 [src/web-next/src/components/index.ts](src/web-next/src/components/index.ts)（BioUI 四层组件库）并直接复用已有组件与 [tokens.css](src/web-next/src/assets/styles/tokens.css) 三层 Design Tokens（Tier 1 基础色板 → Tier 2 语义 UI/Tone/Status → Tier 3 排版/圆角/阴影/遮罩毛玻璃/过渡时序）；通用 UI 样式优先消费 CSS Token（不侵入科研图表专属色板，如 Nature/NPG、Okabe-Ito），严禁手写模态遮罩（`modal-backdrop`/`modal-overlay`）、侧边抽屉遮罩（`drawer-overlay`）、伪 `<div role="dialog">`、重复队列/进度/历史卡片、重复状态徽章/空态/KPI/Tabs/告警横幅、重复 `@keyframes *spin*` 或 `dr-banner` 类名。**修改存量模块时，若同一区域存在未组件化（如自写按钮/输入框/空态/切换栏/提示条）或未 Token 化的相关部分，顺手一并调整至 BioUI 与语义 Token（仅限本次触达范围，不扩散重构无关模块）。**当所需通用 UI 组件在组件库中不存在或尚未开发时，实施前须先向用户说明使用场景与候选方案（抽象新组件入库、扩展现有组件或单页特例）并获得确认，禁止私自重复造轮子。

## 3. `docs/` 目录规范
- 根目录仅留 [docs/INDEX.md](docs/INDEX.md) 与 [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md)（`docs/INDEX.md` 与 `docs/archive/label_display_mode_fix_report.md` 不可移动）；新文档归入 `specs/`、`plans/`、`records/{biobank,phage_and_bio,engineering}/`、`troubleshooting/`、`archive/` 并更新索引。

## 4. 工作区 Skills 与核心规范路由
- **开发规范与门禁**：[project-standards](.agents/skills/project-standards/SKILL.md)
- **版本与桌面打包**：[release-and-versioning](.agents/skills/release-and-versioning/SKILL.md)
- **菌毒种库与连接器**：[biobank-domain-workflow](.agents/skills/biobank-domain-workflow/SKILL.md)
- **云端数据库与用户集群**：[cloud-db-tidb-workflow](.agents/skills/cloud-db-tidb-workflow/SKILL.md)
- **核心架构规范**：[前端基础组件库规范](docs/specs/frontend_component_library_spec.md) | [统一 AI 网关规范](docs/specs/ai_gateway_spec.md) | [16S 检测报告流水线规范](docs/specs/detection_report_pipeline_spec.md) | [文档总索引](docs/INDEX.md)
