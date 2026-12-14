# 启动部署与环境排查

本节说明桌面端数据目录规则、Windows 一键启动、Python 依赖分级、启动预检报错处理以及浏览器与 WSL2 环境排查方法。

---

## 1. 一键部署与环境核查 (`RUN_DEV_ELECTRON.bat`)

- **入口文件**：项目根目录下的 `RUN_DEV_ELECTRON.bat`。
- **正常启动步骤**：
1. 双击或在终端运行 `RUN_DEV_ELECTRON.bat`。
2. 脚本自动检测并引导 Node.js、Python（推荐 3.13）和 `uv` 工具。
3. 自动创建或修复 `.venv` 虚拟环境（跨设备拷贝后检测到旧解释器 ABI 不一致时自动自愈重建），补齐依赖并检查前端/桌面壳后启动工作站。
- **仅核查不启动 (`--check-only`)**：
1. 在项目根目录运行 `RUN_DEV_ELECTRON.bat --check-only`。
2. 脚本完成环境检测、依赖补齐与打包构建校验后直接退出，不弹出桌面窗口，适合新机验收或排错。

---

## 2. 桌面端本地数据目录与便携版保护

- 桌面安装包与便携版默认将用户业务数据（本地 `strain.db`、`sequences.db`、同步快照、登录会话与配置）存放在系统用户数据目录（而非程序安装目录下），避免覆盖更新或替换便携版目录时丢失实验数据。
- 可在 `设置 -> 存储空间管理` 的「本地数据存储」诊断卡查看当前生效的数据根目录与数据库大小，必要时一键在资源管理器中打开目录备份。

---

## 3. Python 依赖分级与启动预检

工作站将 Python 依赖拆分为两份清单，避免缺少编译器环境阻塞启动：

- **主清单 (`requirements.txt`)**：包含核心启动依赖（`fastapi`、`uvicorn`、`pydantic`、`biopython`、`numpy`、`matplotlib`、`requests` 等）和功能扩展依赖（`pandas`、`openpyxl`、`python-docx`、`playwright`、`pypinyin`、`scipy`、`networkx` 等）。
- **可选清单 (`requirements-optional.txt`)**：包含需本地编译或体积较大的科学计算/机器学习包（`edlib`、`pyrodigal`、`scikit-learn`、`joblib`、`xgboost`、`onnx`、`torch`）。缺失时仅降级对应重型功能，不阻塞主程序启动。
- **启动前预检**：桌面壳拉起后端前会调用 `src/utils/dependency_manifest.py` 做纯标准库快速预检。若提示缺失核心依赖，在项目根目录执行：

```cmd
.venv\Scripts\python.exe src\utils\verify_and_install_deps.py
```

---

## 4. Playwright 无头浏览器与远程扫码修复

腾讯文档扫码直连与生工 16S 网页订单下载依赖浏览器自动化能力：

- **菜单入口**：`设置` -> `系统参数` ->「系统级无头浏览器健康检查与自修复」。
- **操作步骤**：
1. 查看当前浏览器状态（已就绪 / 需修复 / 已禁用）与驱动模式。
2. 保持勾选「启用无头浏览器」与「启用系统浏览器兜底 (Edge / Chrome)」，点击「一键检查与自修复」。
3. **局域网远程扫码**：当其他成员通过局域网访问本机服务且需要扫码登录腾讯文档时，无需回到主机屏幕，直接在网页端点击扫码登录即可实时获取 headless 截取的二维码并完成扫码与企业账号点选。

---

## 5. WSL2 环境排查

NGCS 基因组拼接、Prokka / Pharokka / Phold 注释及部分构树工具运行在 WSL2 Linux 子系统中（推荐 Ubuntu 22.04 LTS）：

- **排查步骤**：
1. 在 Windows PowerShell 中运行 `wsl -l -v`，确认存在状态正常且 VERSION 为 `2` 的 Ubuntu 分发版。
2. 若尚未初始化生信环境，在项目根目录按需执行 `setup_wsl.sh`。
3. 进入 `设置 -> 本地数据库`，核查 Prokka、Pharokka、Phold 等数据库处于「完整就绪」状态。
4. 存放待拼接或待注释的测序文件时，尽量使用纯英文且不含空格的路径，减少跨系统转义风险。
