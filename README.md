# NCBI Bio-Station | 生物序列与基因组分析工作站

当前版本：**v2.7.164**（版本单一事实源见 [version.json](version.json)）

NCBI Bio-Station 是面向微生物学与基因组学实验室的本地优先桌面生物计算工作站。系统采用 **Electron 35 桌面容器 + Vue 3.5 / TypeScript / Vite 7 前端 + FastAPI / Uvicorn 异步后端 + 内置 C++20 NGCS 拼接内核 + 本地 / WSL2 生信与推理栈** 分层架构，覆盖序列比对、全模态基因组拼接、结构与功能注释、前噬菌体发现、噬菌体结构预测、泛基因组比较、系统发育与科研绘图、菌毒种保藏与配型管理、自动化流水线与 16S 检测报告生成、统一 AI 网关及云端数据库双向同步。

---

## 1. 核心业务功能矩阵

### 1.1 BLAST 序列比对与 16S 扩增子多样性 (`src/blast` & `src/backend/services`)
- **本地 BLAST+ 多核并行**：原生驱动 `blastn`、`blastp`、`blastx`、`tblastn`、`tblastx`，支持留核调度、AI 中文翻译、结果缓存与导出。
- **16S 扩增子混样多样性分析**：支持生工三代 16S 压缩包与 FASTQ 读长输入，内置 rrnDB v5.10 拷贝数校正、物种译名转换与 Excel 报告导出。
- **原始编号与保藏直连**：BLAST 与生工 16S 结果表支持「原始编号」列行内编辑、Excel 多行粘贴与 UTF-8-BOM 导出，单株勾选可直接送入批量保藏工作台。
- **本地参考数据库管理**：支持在「设置 -> 本地数据库」一键部署与更新 16S、Taxonomy、CheckV、ICTV VMR、PhageScope v2.1（SQLite 索引加速）、Pharokka/Phold 等参考库，支持 `makeblastdb` 自定义 FASTA 建库。

### 1.2 内置 NGCS 全模态基因组拼接流水线 (`src/assembly`)
- **多平台自动路由**：内置全模态拼接核心 (`src/assembly/ngcs/`)，自动识别并路由二代短读长（Illumina/MGI）、三代长读长（Nanopore/PacBio）、二三代混合及宏基因组/噬菌体数据，不依赖外置仓库。
- **C++20 高性能短读长引擎 (`src/assembly/ngcs/native/`)**：采用 2-bit 紧凑读池、双向固锚纠错、PE 重叠合并、双向 de Bruijn 图、局部读段图死端桥接、单倍型气泡解相、exSPAnder 路径展开、环化支架与多轮抛光；支持 `npm run build:ngcs` 跨机编译与启动时源码指纹/ABI 自动探活重建，无编译环境时平滑回退纯 Python 实现。
- **上游质控与质量评估**：集成 Fastp 质控清洗、QUAST 指标评估（N50/L50/环状拓扑）、CheckV 完整度代表片段与逐条明细，以及 Contigs 加权测序深度解析。
- **持久化串行队列**：通过 SQLite 串行队列避免并发争抢资源，支持队列位次查看、取消排队、挂起/恢复派发、运行中任务终止及启动自动重置中断任务。

### 1.3 组装后分析工作台 (`src/analysis` & `src/phage_discovery`)
工作台集成 6 大分析模块及蛋白检索能力：
- **Sanger 测序峰图分析与突变检测**：解析 AB1 荧光峰图、识别 SNV/InDel 移码重叠峰并支持双单倍型解卷积。
- **全基因组结构与功能注释**：集成 Prokka、Pharokka、Phold、Prodigal 与 CDD/RPS-BLAST 级联补齐，输出标准 GFF3/GBK；支持 Phold WSL 常驻 ProstT5 显存复用与跨模块 GPU 租约调度。
- **前噬菌体与噬菌体发现**：支持单文件与目录递归批量扫描，结合 DNA 序列模型、200 bp 边界精修与可选蛋白门控验证，实现宿主基因组前噬菌体分片断点推理。
- **噬菌体结构与尾部形态预测 (`phage_structure`)**：融合尾鞘 TSP、MTP、TAP、TTPA/B、Virfam 连接器、TMP 卷尺蛋白定量解析与 RBP 受体结合蛋白统一判别器，区分肌尾/长尾/短尾/非有尾噬菌体。
- **多样本泛基因组比较分析 (`pan_genomics`)**：同源基因聚类、核心/附属/特异基因组统计、鸡尾酒去冗余、溶源安全性评估，支持持久化分析历史回看与重命名。
- **基因组序列图谱可视化**：集成自研 SVG 环形/线性基因组浏览器、CGView、IGV.js 与 3Dmol 蛋白结构查看。
- **蛋白 FASTA 同源检索 (`protein_search`)**：支持蛋白序列同源比对并与本地 PhageScope v2.1 注释库联动。

### 1.4 系统发育与科研绘图工坊 (`src/phylo` & `src/figure_studio`)
- **系统发育树构建与多环出图**：支持 8 步噬菌体分类流程、多查询跨属联合建树与通用构树（MAFFT、Muscle、FastTree、IQ-TREE、VIRIDIC ANI）；支持交互式条目/支系修剪、树快照撤销、iTOL 交付包与矢量 PDF/SVG/PNG 导出。
- **6 类常用科研图型**：VIRIDIC 双向相似性与 ANI 热图（出图条目数与精算上限可配）、单株全基因组功能圈图与多轨图、比较基因组共线性丝带图、核苷酸多样性 (Pi) 滑窗热点图、蛋白共享网络与华夫格图、双树联动宿主谱与特异性矩阵；内置 24 项标准生信算法引文库 (`src/resources/citations.json`) 并支持 BibTeX 导出。

### 1.5 菌毒种库 8 卡片工作台 (`src/backend/services/biobank`)
1. **冰箱与冻存盒位**：冰箱/架层/抽屉/冻存盒四级拓扑管理、孔位占用自动校准、Three.js 3D 冰箱可视化（分级渲染与冻存管 3D 定位高亮）及申领后新增冻存盒待挪盒整理队列。
2. **菌株台账与入库** / 3. **噬菌体台账与入库**：细菌与噬菌体分离式台账及独立入库流（噬菌体 19 列含独立效价、初始/最适宿主与地址来源），支持多维检索、Excel/CSV 导入导出、文本/NCBI 登录号快捷入库及噬菌体-菌株双向裂解关联。
4. **菌株-噬菌体配型谱**：支持「实验-板-点位」录入模型（方皿/圆皿网格布局、整板读数与作废语义）、分层物化存储与稀疏矩阵、内嵌双进化树、最佳效果全覆盖（>=2 分）鸡尾酒推荐、反向筛选代表组合与冷启动选盘，以及融合 RBP 尾丝蛋白同源与宿主防御/抗防御系统的零点板新噬菌体宿主谱预测。
5. **在线文档与数据插件**：基于插件架构支持腾讯文档扫码直连（含局域网远程扫码回传）与双向核验写回、OpenAPI、飞书多维表格、剪贴板粘贴与本地表格导入；提供差异预览、语义回读校验、本地快照留底与后台定期查新调度。
6. **在库统计**：汇总设备容量、样本分类与地域分布、测序就绪率与配型覆盖概况。
7. **属码与保藏规则**：依据实验室 4 位属码公式（内置生物医学词典与 `pypinyin` 推导）及来源标识（`-`/`B`/`G`/`P`/`T`），执行一株三管、33 株/盒（99 孔留 1 定位孔）与空缺优先排布。
8. **标签打印与模板工坊**：内置条码、QR 码与 DataMatrix 二维码生成及斑马 GT820 标签模板编辑，直连批量保藏与台账快速出签。

### 1.6 自动化流水线与统一 AI 网关 (`src/backend/services/other_tools`, `src/analysis/detection_report`, `src/core/ai_gateway`)
- **自动化流水线（3 张工作台卡片）**：
  1. **邮件自动注释与回传**：自动拉取邮件 FASTA 附件完成全基因组注释并生成带标准引文的 Word 报告回传。
  2. **生工 16S 自动化 BLAST 流水线**：自动抓取订单或本地压缩包认领、批量 16S BLAST 与物种翻译、同步失败/缺号/处理中样本明细与原始编号列，并支持一键送入批量保藏或检测报告工作台。
  3. **16S 检测报告工作台 (`src/analysis/detection_report`)**：覆盖生工/表格导入、样本分组（含平板无菌落生长样本组）、病原知识库协同、6×6 cm 附图居中裁切旋转与双栏排版、11 项正式确认稿审核门禁及脱敏参数化 Word 模板渲染。
- **统一 AI 网关与多智能体协同 (`src/core/ai_gateway` & `electron-shell/ai_helper_window.js`)**：
  - 集成四通道 AI 能力：Electron 内置隔离网页执行器（支持 7 个主流网页平台独立会话分区与写前日志防重发）、动态生成的 Chrome/Edge 浏览器扩展与手动解析、OpenAI/DashScope 兼容 HTTP 接口，以及有界（最多 32 步）多模型协同审校 DAG 编排。

### 1.7 云端数据库、备份恢复与系统运维 (`src/backend/services/cloud_db`, `db_backup`, `lan_share.py`)
- **TiDB Cloud 单集群双库与独立用户服务**：`bacterial`（细菌）、`viral`（噬菌体）与 `auth`（独立用户集群，默认待机不拦截本地桌面使用）三槽位 TLS 隔离；通过事务写钩子入队 Outbox，支持幂等推拉、双向对账自愈与逻辑备份巡检。
- **统一本地数据库备份与恢复**：支持单/多库导出为目录包或 `.biobak.zip` 压缩包，恢复前自动留底并在异常时回滚；桌面端数据目录托管至用户数据区（`BIOSTATION_DATA_DIR`），避免便携版升级丢失数据。
- **系统设置（9 大面板）**：AI & 翻译、本地数据库、云端数据库、备份与恢复、存储空间维护、系统参数（含局域网协同共享与本机前端构建更新）、界面显示、词典管理与软件更新（支持 Git 更新冲突恢复）。
- **局域网协同共享 (`lan_share.py`)**：支持同局域网终端免安装访问；关闭共享时由 `LanAccessGuardMiddleware` 拦截一切非本机回环 IP 请求。

---

## 2. 系统技术选型与兼容性基线

| 架构维度 | 采用技术 / 库 | 说明 |
| :--- | :--- | :--- |
| **桌面壳层** | Electron 35 (`sandbox: true`, `contextIsolation: true`) | 窗口与 AI 隔离执行器 (`ai_helper_window.js`)、安全 IPC、CSP、启动预检与 Python Sidecar 守护 |
| **前端框架** | Vue 3.5 + TypeScript 5.9 + Vite 7 + Pinia 3 + Vue Router 4 | 按工作流阶段划分路由、`defineAsyncComponent` 懒加载与按库分包 |
| **设计系统** | 原生 CSS Design Tokens (`global.css`) | 浅色高对比度界面、原生 `<dialog>`、键盘表格导航与 IME 输入过滤 |
| **生信与 3D 可视化** | 自研 SVG 基因组浏览器、`Figure Studio`、CGView、IGV.js、3Dmol、Plotly.js、D3.js、Three.js、自研 Phylo Canvas/SVG | 环状/线性基因组、蛋白 3D 结构、覆盖度曲线、进化树交互修剪、3D 冰箱 |
| **后端与数据存储** | FastAPI + Uvicorn + WebSockets + SQLite 3 (WAL) + TiDB Cloud (`PyMySQL` + TLS) | 异步 REST、`/api/health` 探活、LAN 访问守卫、Outbox 双向同步与事件广播 |
| **生信与推理引擎** | Biopython、BLAST+、内置 NGCS (Python + C++20)、Prokka/Pharokka/Phold、CheckV、MAFFT/IQ-TREE、PyTorch | 多核留核调度与 GPU 显存租约/红线守卫 (`src/core/resource_guard.py`) |

> **运行时兼容基线**：桌面主运行环境为 **Electron 35 (Chromium 134+)**；局域网协同模式兼容现代 Firefox / Safari，前端生产代码兼容 Node 20 运行与构建环境。

---

## 3. 项目目录结构

```text
NCBI blast/
├── database/                    # 本地参考数据库 (16S, taxonomy, CheckV, PhageScope, Pharokka/Phold 等)
├── docs/                        # 设计规范、计划、研发留档、排错记录与发布清单 (见 docs/INDEX.md)
├── electron-shell/              # Electron 35 桌面主进程、预加载、AI 执行器与打包配置
├── resources/                   # 静态资源与内置帮助手册
│   └── help/                    # 覆盖核心模块的 14 篇 Markdown 帮助文档
├── scripts/                     # 环境引导、NGCS 编译、版本同步、云库备份与全栈验收脚本
├── src/                         # 核心源代码
│   ├── analysis/                # 下游分析引擎 (annotation, detection_report, pan_genomics, phage_finder, phage_structure, protein_search)
│   ├── assembly/                # 内置 NGCS 全模态引擎 (含 ngcs/native/ C++20 源码) 与 WSL2 桥接
│   ├── backend/                 # FastAPI 后端服务 (api_server.py, lan_share.py, routes/, services/)
│   │   └── services/            # 领域服务层 (biobank/, cloud_db/, db_backup/, other_tools/ 等)
│   ├── blast/                   # 本地 BLAST+ 并发调度与库管理
│   ├── core/                    # 公共底座 (ai_gateway/, bio_runtime/, download/, resource_guard, http_guard, llm_config, task_db 等)
│   ├── figure_studio/           # Figure Studio 多图型渲染引擎
│   ├── mail_download/           # 自动化邮件收发与注释回传流水线
│   ├── ops/                     # 远端执行器与运维能力 (remote_executor/)
│   ├── phage_discovery/         # 前噬菌体模型与边界精修推理栈
│   ├── phylo/                   # 系统发育树引擎 (MSA, ANI, Marker, Tree, 渲染与交付)
│   ├── resources/               # 国际化词典 (zh_CN / en_US)、引文库 (citations.json)、AI 网关与检测报告静态资产
│   ├── utils/                   # 通用工具集 (dependency_manifest, archive_guard, verify_and_install_deps, bio_tools_healer 等)
│   ├── web-next/                # Vue 3.5 + TypeScript + Vite 7 前端工程
│   └── workbench/               # 生信工具路径配置与运行模型
├── tests/                       # Pytest 离线/集成测试与仓库卫生、分层及安全守护测试
├── AGENTS.md                    # 仓库核心架构契约、硬约束与工作区技能路由
├── LICENSE                      # MIT 开源许可证
├── package.json                 # 根级脚本入口 (前端开发/构建、NGCS 编译、版本同步、全栈校验)
├── pyrightconfig.json           # Python 全量类型检查配置 (CI 精简配置见 pyrightconfig.ci.json)
├── requirements.txt             # Python 核心启动与功能扩展依赖
├── requirements-optional.txt    # Python 分级可选重型/ML、对象存储与本地编译依赖
├── ruff.toml                    # Python Ruff 静态规则配置
├── RUN_DEV_ELECTRON.bat         # Windows 桌面端自愈与一键启动脚本
└── version.json                 # 全局语义化版本单一事实源
```

---

## 4. 快速上手、构建与测试

### 4.1 环境要求
- **操作系统**：Windows 10 / Windows 11（64 位）
- **Node.js**：20.0 及以上
- **Python**：3.10 至 3.13（64 位，推荐 3.13）
- **WSL2（可选，推荐）**：Ubuntu 22.04 LTS，用于运行 Linux 生信工具链及编译内置 NGCS C++20 核心（需 `g++`、`zlib1g-dev`）。

### 4.2 启动桌面工作站与依赖分级自愈
```cmd
:: 一键自愈运行环境（自动引导 Node.js/Python/uv、创建 .venv、补齐依赖与探活 NGCS）并启动桌面端
RUN_DEV_ELECTRON.bat

:: 仅执行环境核查与依赖补齐，不拉起界面窗口
RUN_DEV_ELECTRON.bat --check-only
```

- **依赖分级机制**：
  - `requirements.txt`：核心启动依赖（`fastapi`、`uvicorn`、`biopython`、`numpy`、`matplotlib` 等）及功能扩展依赖（`pandas`、`openpyxl`、`xlrd`、`python-docx`、`playwright`、`pypinyin`、`PyMySQL`、`qrcode`、`pylibdmtx`、`scipy`、`networkx` 等），由 `src/utils/verify_and_install_deps.py` 自动补齐。
  - `requirements-optional.txt`：可选重型 ML、对象存储与本地 C++ 编译依赖（`edlib`、`pyrodigal`、`scikit-learn`、`joblib`、`xgboost`、`onnx`、`torch`、`boto3`），缺失时不阻塞程序启动，按需安装。
  - 桌面壳启动前经由 `src/utils/dependency_manifest.py` 执行纯标准库毫秒级预检，核心依赖缺失时输出精确修复命令。

### 4.3 开发、编译与质量验证
```powershell
# 启动 FastAPI 后端服务 (默认端口 8765，支持 /api/health 探活)
.\.venv\Scripts\python.exe -m src.backend.api_server

# 构建内置 NGCS C++20 短读长核心 (支持跨机 x86-64-v2 与源码指纹增量编译)
npm run build:ngcs

# 前端开发、单测、Lint 与生产构建
npm run dev
npm run test
npm --prefix src/web-next run lint
npm run build

# 后端离线回归、安全与卫生守护测试
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"
.\.venv\Scripts\python.exe -m pytest -m offline -q

# 校验版本单一事实源一致性与发版前全栈门禁
npm run version:check
npm run verify
```

桌面端 NSIS 安装包与便携版构建步骤见 [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md)。

---

## 5. 工程规范、安全约束与文档导航
1. **禁用 Emoji 表情**：源码、国际化词典、运行日志与文档全面禁用 Emoji，由 `tests/test_repo_hygiene.py` 自动守护。
2. **消除硬编码与强制 UTF-8**：全系统采用相对路径与动态环境探测，禁个人盘符硬编码；全文件与子进程强制 UTF-8，禁用 GBK/CP936。
3. **分层与硬件红线**：`src/core/` 禁导 `src/backend/`，`routes/` 保持薄路由；统一经 `src/core/resource_guard.py` 预留 CPU 核心并管理 CUDA 显存释放。
4. **安全与隐私隔离**：外部 HTTP 请求经 `src/core/http_guard.py`，归档解压经 `src/utils/archive_guard.py`；关闭 LAN 共享时拦截一切非回环访问；Electron 启用 `sandbox: true`、CSP 与 IPC 白名单；私密配置与运行态凭据严禁入 Git。
5. **延伸文档**：仓库开发硬约束见 [AGENTS.md](AGENTS.md)，全部规范、计划、研发留档与故障排错见 [docs/INDEX.md](docs/INDEX.md)。

---

## 6. 开源许可证
本项目基于 [MIT 许可证](LICENSE) 开源。所集成生信算法的标准化引用信息统一维护于 `src/resources/citations.json`。
