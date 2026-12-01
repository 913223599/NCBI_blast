# NCBI Bio-Station | 生物序列与基因组分析工作站

当前版本：**v2.5.0**（版本单一事实源见 [version.json](version.json)）

NCBI Bio-Station 是一套面向微生物学与基因组学实验室的跨平台本地生物计算工作站。系统采用 **Electron 35 桌面容器 + Vue 3.5 / TypeScript / Vite 7 前端 + FastAPI / Uvicorn 异步后端 + 本地 / WSL2 生信与推理栈** 分层架构，覆盖序列比对、基因组拼接、结构与功能注释、前噬菌体边界发现、噬菌体结构与尾型预测、泛基因组分析、科研绘图导出、菌毒种保藏与配型管理及实验室自动化流水线。

---

## 1. 核心业务功能矩阵

### 1.1 BLAST 序列比对与 16S 扩增子多样性
- **本地 BLAST+ 多核并行**：原生驱动 `blastn`、`blastp`、`blastx`、`tblastn`、`tblastx`，支持留核调度、AI 中文翻译与结果导出。
- **16S 扩增子混样多样性分析**：支持生工三代 16S 压缩包与 FASTQ 读长输入，内置 rrnDB v5.10 拷贝数校正、物种译名转换与 Excel 报告导出。
- **比对结果联动保藏**：单株 BLAST 结果支持勾选菌株直接送入新规则批量保藏工作台。
- **数据库管理**：支持在「设置 -> 本地数据库」一键部署/更新参考库，并支持 `makeblastdb` 自定义 FASTA 建库。

### 1.2 NGCS 基因组拼接组装流水线 (`src/assembly`)
- **多平台自动路由**：自动识别 Illumina/MGI 短读长双端测序数据、Nanopore/PacBio 长读长数据及混合测序数据。
- **上游质控与评估**：集成 Fastp 质控清洗、NGCS 组装、QUAST 指标评估（N50/L50/环状拓扑）与 Contigs 加权测序深度解析。
- **持久化串行队列与控制**：通过持久化串行队列避免并发争抢资源，支持队列位次查看、取消排队、挂起与恢复队列派发，以及运行中任务终止。

### 1.3 组装后分析工作台 (`src/analysis` & `src/phage_discovery`)
- **Sanger 测序峰图分析与突变检测**：解析 AB1 荧光峰图、识别 SNV/InDel 移码重叠峰并支持双单倍型解卷积。
- **全基因组结构与功能注释**：集成 Prokka、Pharokka、Phold、Prodigal 与 CDD/RPS-BLAST 级联补齐，输出标准 GFF3/GBK。
- **前噬菌体边界发现 (Stage 1.2 / Unified V4)**：结合 DNA 序列模型、200bp SubBinRefiner 边界精修与可选蛋白门控验证，实现宿主基因组前噬菌体分割与分片断点推理。
- **噬菌体结构与尾部形态预测 (`phage_structure`)**：融合尾鞘 TSP、MTP、TAP、TTPA/B、Virfam 连接器模块与 TMP 卷尺蛋白定量解析，区分肌尾/长尾/短尾/非有尾噬菌体。
- **多样本泛基因组比较分析 (`pan_genomics`)**：同源基因聚类、核心/附属/特异基因组统计、鸡尾酒去冗余与溶源安全性评估。
- **基因组双模式可视化**：自研 SVG 环形/线性基因组浏览器与 `Figure Studio` 出图引擎。

### 1.4 系统发育与科研绘图工坊 (`src/phylo` & `src/figure_studio`)
- **系统发育树构建与多环出图**：支持 8 步噬菌体分类流程与通用构树（MAFFT、Muscle、FastTree、IQ-TREE、VIRIDIC ANI），支持 iTOL 交付包与矢量 PDF/SVG/PNG 导出。
- **6 类噬菌体常用科研图型**：VIRIDIC 双向热图、单株全基因组功能圈图与多轨图、比较基因组共线性丝带图、核苷酸多样性 (Pi) 滑窗热点图、蛋白共享网络与华夫格图、双树联动宿主谱与特异性矩阵，并集成 BibTeX 学术引文库导出。

### 1.5 菌毒种库 6 大功能与自动化流水线 (`src/backend/services/biobank` & `src/mail_download`)
- **1. 保藏与冰箱拓扑**：管理冰箱、架层、抽屉与冻存盒四级结构，支持槽位占用预览、快速定位与快捷键操作。
- **2. 菌毒种台账与快捷入库**：支持按菌株编号、原始编号、样本类型、采集地区、分离来源、宿主与入库时间多字段检索，提供单条快速录入、Excel/CSV 批量导入与文本/NCBI 登录号快捷入库及多格式导出。
- **3. 菌株-噬菌体配型谱**：支持多面板管理、二维裂解矩阵（点滴/EOP/OD600 曲线）、鸡尾酒覆盖度贪心试算、未建档实体一键补录关联、WGS 就绪矩阵联动及直接发送科研绘图。
- **4. 在线文档与数据插件**：支持腾讯文档扫码直连（个人/企业版）、OpenAPI、飞书多维表格、剪贴板粘贴与本地表格导入；提供向导式差异预览、本地同步快照备份与后台定期查新开关。
- **5. 在库统计与资产看板**：汇总设备容量、样本分类与地域分布、测序就绪率与配型覆盖概况。
- **6. 批量保藏与属码词典联动**：依据实验室 4 位属码公式（结合内置 6.9 万词条生物医学词典与 `pypinyin` 推导）及来源标识（`-`/`B`/`G`/`P`/`T`），执行一株三管、33 株/盒（99 孔留 1 定位孔）与空缺优先排布；支持导出标签打印 JSON、写回腾讯文档共享表并在失败时一键复制标准 19 列 TSV 补录。
- **邮件自动注释与生工 16S 送保藏流水线**：自动拉取邮件 FASTA 附件完成注释与 Word 报告回传；支持生工 16S 订单自动抓取或本地压缩包认领、批量 16S BLAST 比对与物种翻译，并支持勾选菌株一键提取序列送入批量保藏工作台。
- **局域网协同共享 (`lan_share.py`)**：支持同局域网设备免安装访问；关闭共享时由 `LanAccessGuardMiddleware` 拦截一切非本机回环 IP 请求。

---

## 2. 系统技术选型与兼容性基线

| 架构维度 | 采用技术 / 库 | 说明 |
| :--- | :--- | :--- |
| **桌面壳层** | Electron 35 (`sandbox: true`, `contextIsolation: true`) | 窗口管理、异步安全 IPC、CSP 策略、启动预检与 Python Sidecar 守护 |
| **前端框架** | Vue 3.5 + TypeScript 5.9 (`ES2024`) + Vite 7 + Pinia 3 | 路由/重模块 `defineAsyncComponent` 懒加载与按库分包 |
| **设计系统** | 原生 CSS Design Tokens (`global.css`) | 浅色高对比度界面、标准滚动条、原生 `<dialog>` 与无障碍导航 |
| **生信可视化** | 自研 SVG 环形/线性基因组浏览器, `Figure Studio` 出图引擎, Plotly.js, D3.js, Three.js, 自研 Phylo Canvas/SVG | 环状/线性基因组、覆盖度曲线、进化树预览、3D 冰箱 |
| **后端服务** | FastAPI + Uvicorn + WebSockets + SQLite 3 | 异步 REST、`/api/health` 探活、LAN 访问守卫与实时事件广播 |
| **生信与推理引擎** | Biopython, BLAST+, NGCS, Prokka/Pharokka/Phold, MAFFT/IQ-TREE, PyTorch | 混合 CPU 多核留核调度与 GPU 显存红线守卫 (`src/core/resource_guard.py`) |

> **浏览器与运行时兼容基线 (Browser Support Policy)**：桌面主运行环境为 **Electron 35 (Chromium 134+)**；局域网协同模式兼容现代 Firefox / Safari，新 Web API（如原生 Sanitizer `setHTML()`、`<dialog closedby>`、标准滚动条与 IME 组合态检测）均按需保留轻量级回退实现。

---

## 3. 项目目录结构

```text
NCBI blast/
├── database/                    # 本地参考数据库 (16S, taxonomy, pharokka/phold 等)
├── docs/                        # 工程设计、排错记录与架构索引 (见 docs/INDEX.md)
├── electron-shell/              # Electron 35 桌面主进程与预加载脚本 (main.js / preload.js)
├── resources/                   # 静态资源与内置帮助手册
│   └── help/                    # 覆盖核心模块的 13 篇 Markdown 帮助文档
├── scripts/                     # 运行时引导、环境检查、版本同步与运维脚本
├── src/                         # 核心源代码
│   ├── analysis/                # 基因组下游分析引擎
│   │   ├── annotation/          # Prokka / Pharokka / Phold / CDD 注释流水线
│   │   ├── pan_genomics/        # 泛基因组聚类与鸡尾酒去冗余
│   │   ├── phage_finder/        # 前噬菌体工作台调度与模型发现
│   │   ├── phage_structure/     # 噬菌体结构与尾部形态预测
│   │   └── protein_search/      # 蛋白 FASTA 同源检索
│   ├── assembly/                # NGCS 基因组拼接组装与 WSL2 环境桥接
│   ├── backend/                 # FastAPI 后端服务 (routes/, services/, utils/, api_server.py, lan_share.py)
│   │   └── services/            # 领域服务层 (含 biobank/ 配型保藏与同步, other_tools/ 生工与邮件流水线)
│   ├── blast/                   # 本地 BLAST+ 并发调度与库管理
│   ├── core/                    # 系统核心守护 (resource_guard, http_guard 等)
│   ├── figure_studio/           # Figure Studio 多图型渲染引擎
│   ├── mail_download/           # 自动化邮件收发与注释回传流水线
│   ├── phage_discovery/         # 前噬菌体模型与边界精修推理栈
│   ├── phylo/                   # 系统发育树引擎 (MSA, ANI, Marker, Tree, 渲染)
│   ├── resources/               # 国际化词典 (zh_CN / en_US) 与算法引文库 (citations.json)
│   ├── utils/                   # 通用工具集 (dependency_manifest, verify_and_install_deps, help_manager 等)
│   ├── web-next/                # Vue 3.5 + TypeScript + Vite 7 前端工程
│   └── workbench/               # 生信工具路径配置与运行模型
├── tests/                       # Pytest 自动化测试与仓库卫生/安全守护测试
├── LICENSE                      # MIT 开源许可证
├── pyrightconfig.json           # Python 类型检查配置
├── requirements.txt             # Python 核心启动与功能扩展依赖
├── requirements-optional.txt    # Python 分级可选重型/ML 与编译依赖
├── RUN_DEV_ELECTRON.bat         # Windows 桌面端自愈与一键启动脚本
└── version.json                 # 全局语义化版本单一事实源
```

---

## 4. 快速上手与开发测试

### 4.1 环境要求
- **操作系统**：Windows 10 / Windows 11 (64 位)
- **Node.js**：18.0 及以上（推荐 20+）
- **Python**：3.10 至 3.13（64 位，推荐 3.13）
- **WSL2 (可选，推荐)**：Ubuntu 22.04 LTS，用于运行 Linux 生信组装、注释与构树工具链。

### 4.2 启动桌面工作站与依赖分级自愈
```cmd
:: 一键自愈运行环境（自动引导 Node.js/Python/uv、创建 .venv、补齐依赖）并启动桌面工作站
RUN_DEV_ELECTRON.bat

:: 仅执行环境核查与依赖补齐，不拉起界面窗口
RUN_DEV_ELECTRON.bat --check-only
```

- **依赖分级机制**：
  - `requirements.txt`：声明核心启动包（`fastapi`、`uvicorn`、`biopython`、`numpy`、`matplotlib` 等）及功能扩展包（`pandas`、`openpyxl`、`python-docx`、`playwright`、`pypinyin`、`scipy`、`networkx` 等），由 `src/utils/verify_and_install_deps.py` 自动补齐。
  - `requirements-optional.txt`：声明重型 ML 与需本地 C++ 编译的扩展包（`edlib`、`pyrodigal`、`scikit-learn`、`joblib`、`xgboost`、`onnx`、`torch`），缺失时不阻塞程序启动，按需手动安装。
  - 桌面壳启动前通过 `src/utils/dependency_manifest.py` 执行纯标准库毫秒级预检，核心依赖缺失时给出精确安装与修复命令。

### 4.3 分体式开发与测试验证
```cmd
:: 启动 FastAPI 后端服务 (默认端口 8765，支持 /api/health 探活)
call .venv\Scripts\activate.bat
python -m src.backend.api_server

:: 运行后端安全、卫生与核心回归测试
pytest tests/test_security_and_lan_guard.py tests/test_repo_hygiene.py tests/test_resource_guard_and_hygiene_p2.py -q

:: 前端开发、单测与生产编译
cd src\web-next
npm run dev
npm run test -- --run
npm run build
```

---

## 5. 工程规范与安全约束
1. **禁用 Emoji 表情**：源码、国际化词典、运行日志与文档全面禁用 Emoji，由 `tests/test_repo_hygiene.py` 自动守护。
2. **消除硬编码绝对路径**：全系统采用相对路径与动态环境探测，禁止个人盘符硬编码。
3. **强制 UTF-8 编码**：禁用 GBK/CP936 编码，由 AST 测试持续守护全 `src/` 目录。
4. **硬件红线保护**：统一经由 `src/core/resource_guard.py` 预留 CPU 核心并管理 CUDA 显存释放；批量推理执行分片落盘与断点保护。
5. **网络安全隔离**：FastAPI 保持 `0.0.0.0` 动态支持 LAN Share，但关闭共享时经 `LanAccessGuardMiddleware` 拦截一切非回环 IP；静态路由与帮助文档均强制执行路径穿越校验；Electron 主进程启用 `sandbox: true`、CSP 与 IPC 来源/协议白名单。

---

## 6. 开源许可证
本项目基于 [MIT 许可证](LICENSE) 开源。所集成生信算法的标准化引用信息统一维护于 `src/resources/citations.json`。
