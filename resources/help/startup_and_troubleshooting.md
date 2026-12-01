# 启动部署与环境排查

本节说明工作站的 Windows 一键启动、Python 依赖分级、启动预检报错处理以及浏览器与 WSL2 环境排查方法。

---

## 1. 一键部署与环境核查 (`RUN_DEV_ELECTRON.bat`)

- **菜单 / 文件入口**：项目根目录下的 `RUN_DEV_ELECTRON.bat`。
- **正常启动步骤**：
1. 双击或在终端运行 `RUN_DEV_ELECTRON.bat`。
2. 脚本自动检测并引导 Node.js、Python（推荐 3.13）和 `uv` 工具。
3. 自动创建或修复 `.venv` 虚拟环境，使用国内镜像源校验并补齐依赖，检查前端与桌面壳包后启动工作站。
- **仅核查不启动 (`--check-only`)**：
1. 在项目根目录打开终端，执行 `RUN_DEV_ELECTRON.bat --check-only`。
2. 脚本完成全部运行环境检查、依赖补齐与打包构建校验后直接退出，不弹出桌面窗口，适合新机装机验收或排错。

---

## 2. Python 依赖分级说明

工作站将 Python 依赖拆分为两份清单，避免纯电脑或缺少编译器环境卡死启动：

- **主清单 (`requirements.txt`)**：包含核心启动依赖（`fastapi`、`uvicorn`、`pydantic`、`biopython`、`numpy`、`matplotlib`、`requests` 等）和功能扩展依赖（`pandas`、`openpyxl`、`python-docx`、`playwright`、`pypinyin`、`scipy`、`networkx` 等）。由启动脚本自动安装并保障完整功能。
- **可选清单 (`requirements-optional.txt`)**：包含需要本地编译或体积较大的重型科学计算/机器学习包，包括 `edlib`、`pyrodigal`、`scikit-learn`、`joblib`、`xgboost`、`onnx`、`torch`。缺失这些可选包时，启动脚本仅记录提示，不会阻塞工作站启动。
- **按需补装可选包**：如确需本地运行相关重型计算，先激活 `.venv`，再使用 `pip install -r requirements-optional.txt` 安装；Windows 安装 `edlib` 前需先安装 Microsoft C++ Build Tools。

---

## 3. 启动前预检与缺失报错处理

桌面壳在拉起计算服务前，会调用 `src/utils/dependency_manifest.py` 执行纯标准库快速预检，不加载重型库即可检查环境完整性：

- **缺失核心启动模块**：桌面端会弹出明确报错框，列出缺失包名以及对应的终端安装命令与修复脚本命令。处理方式是在项目根目录终端运行：

```cmd
.venv\Scripts\python.exe src\utils\verify_and_install_deps.py
```

- **缺失功能扩展模块**：工作站可正常进入界面，顶栏会提示受影响的扩展功能处于降级状态。运行一次 `RUN_DEV_ELECTRON.bat --check-only` 即可自动补齐。

---

## 4. 设置内 Playwright 无头浏览器修复

生工 16S 官网订单自动下载与腾讯文档扫码直连依赖浏览器自动化能力：

- **菜单入口**：左侧 `设置` -> `系统参数` -> 页面下方的「系统级无头浏览器健康检查与自修复」面板。
- **操作步骤**：
1. 查看当前浏览器状态徽标（已就绪 / 需修复 / 已禁用）与驱动模式。
2. 建议保持勾选「启用无头浏览器」与「启用系统浏览器兜底 (Edge / Chrome)」。
3. 点击「一键检查与自修复」按钮，系统会自动核查 Playwright 驱动与内置 Chromium，或自动切换到本机 Edge / Chrome 浏览器。
- **输出结果**：状态变为「已就绪」后，即可正常使用腾讯文档扫码直连与生工 16S 网页下载。

---

## 5. WSL2 环境排查

NGCS 基因组拼接、Prokka / Pharokka / Phold 注释以及部分构树工具运行在 WSL2 Linux 子系统中（推荐 Ubuntu 22.04 LTS）：

- **常见现象**：提交拼接或注释任务后提示找不到 WSL2 分发版、工具命令不存在或路径访问失败。
- **排查步骤**：
1. 在 Windows PowerShell 中执行 `wsl -l -v`，确认存在状态正常且 VERSION 为 `2` 的 Ubuntu 分发版。
2. 若尚未配置生信环境，在项目根目录按需执行 WSL2 初始化脚本 `setup_wsl.sh`。
3. 进入工作站 `设置` -> `本地数据库`，确认 Prokka、Pharokka、Phold 等所需数据库处于「完整就绪」状态。
4. 存放待拼接或待注释的测序文件时，尽量使用纯英文且不含空格的文件夹路径，减少跨系统路径转义风险。
