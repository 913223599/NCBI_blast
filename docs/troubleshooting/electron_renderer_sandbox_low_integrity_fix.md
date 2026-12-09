# Electron 35 渲染进程沙盒崩溃（0x80000003）与端口探测误报排查修复记录

日期：2026-12-09

## 1. 故障现象

执行 `RUN_DEV_ELECTRON.bat` 启动开发环境时，Python Sidecar（8765）与 Vite（5173）均就绪，但 Electron 主窗口创建后连续崩溃并白屏超时：

```text
[Electron] 检查端口占用提示: Command failed: powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8765 -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess"
...
[Electron] Vite 探测成功 (HTTP 200) - http://localhost:5173
Renderer process crashed - see https://www.electronjs.org/docs/tutorial/application-debugging for potential debugging information.
[Electron] 加载前端 URL 失败: ERR_FAILED (-2) loading 'http://localhost:5173'
[Electron] ready-to-show 未在 8 秒内触发，强制显示窗口。请检查上方前端加载日志。
```

## 2. 根因定位

1. **主故障：Chromium 沙盒映像加载被 Windows Low Integrity Label 拦截（`0x80000003`）**
   - 经多模式探针复现：`sandbox: true` 下渲染进程立即触发 `render-process-gone`（`reason="crashed"`, `exitCode=-2147483645` / `0x80000003`）；关闭沙盒或修复 `electron\dist` 目录完整性标签后立即恢复 `did-finish-load OK`。
   - 检查 NTFS ACL 发现项目根目录及 `electron-shell\node_modules\electron\dist\` 下 16 个伴随 DLL/资源文件（`ffmpeg.dll`、`libEGL.dll`、`libGLESv2.dll`、`d3dcompiler_47.dll`、`v8_context_snapshot.bin`、`icudtl.dat` 等）与 `electron-shell\preload.js` 仍带有继承的 `Mandatory Label\Low Mandatory Level`。
   - 原 `scripts/repair_integrity.ps1` 默认仅检测 `electron.exe` 单个可执行映像；当 `electron.exe` 此前已单独设为非继承 `Medium` 时，脚本误判全部正常并跳过修复，导致 Chromium 沙盒的 `MITIGATION_IMAGE_LOAD_NO_LOW_LABEL` 策略拒绝加载同目录 Low 标签 DLL 并触发断点崩溃。
2. **次要告警：空闲端口触发 PowerShell 非零退出码**
   - `electron-shell/main.js` 中 `killPortProcess(8765)` 调用 `Get-NetTCPConnection -LocalPort 8765 -ErrorAction SilentlyContinue` 时，若端口空闲，Windows PowerShell 5.1 仍返回退出码 `1`，导致 `execSync` 每次启动均记录 `[WARN] 检查端口占用提示: Command failed`。

## 3. 修复内容

1. **扩展完整性自愈脚本（`scripts/repair_integrity.ps1`）**
   - 将 `electron-shell\node_modules\electron\dist` 及其核心伴随 DLL/快照（`ffmpeg.dll`、`libEGL.dll`、`libGLESv2.dll`、`d3dcompiler_47.dll`、`v8_context_snapshot.bin`、`icudtl.dat`）、`electron-shell\preload.js`、`vendor\ms-playwright` 中 Chromium 运行时目录及项目根目录纳入默认检测范围。
   - 命中任意 Low 标签运行时目录时，对对应运行时目录执行递归 `icacls <dir> /setintegritylevel "(OI)(CI)Medium" /T /C /Q` 并复核无残留。
2. **加固 Electron 主进程诊断与端口清理（`electron-shell/main.js`）**
   - 新增 `render-process-gone` 与 `child-process-gone` 事件监听，记录崩溃 `reason` 与十进制/十六进制退出码（如 `0x80000003`），命中沙盒映像拦截时输出 `scripts/repair_integrity.ps1` 修复指令。
   - 升级 `killPortProcess(port)`：仅筛选 `-State Listen` 连接并在 PowerShell 末尾显式 `exit 0`，附加 `windowsHide: true`，消除空闲端口启动告警。
3. **统一启动批处理标题（`RUN_DEV_ELECTRON.bat`）**
   - 将残留旧标题 `NCBI BLAST Pro` 更新为 `NCBI Bio-Station`。
4. **新增回归测试（`tests/test_startup_self_healing.py`）**
   - 新增 `test_repair_integrity_repairs_low_electron_dist_dlls_even_when_exe_is_medium`（构造 `electron.exe=Medium` 但 `ffmpeg.dll=Low` 的沙盒场景验证自动修复）与 `test_electron_main_logs_renderer_crash_and_handles_idle_port_cleanly`。
