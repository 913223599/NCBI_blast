# 全栈质量门禁明细与避坑清单

## 1. `tests/test_repo_hygiene.py` 自动化守卫
1. **零 Emoji**：扫描 `src/resources/locales`、`src/web-next/src`、`electron-shell`、`docs`、`README.md` 及主要脚本，含 `\u2713` 等装饰符。
2. **隐私路径与必备文档**：禁出现个人用户名/绝对盘符路径；`LICENSE`、[docs/INDEX.md](../../../../docs/INDEX.md) 与 [docs/archive/label_display_mode_fix_report.md](../../../../docs/archive/label_display_mode_fix_report.md) 必须存在。
3. **版本与词典对称**：`version.json` 须与 3 份 `package.json` 同步，4 处运行时文件禁硬编码旧版本；`zh_CN` / `en_US` 键全量对称。
4. **防回流与语法**：禁已清理模块或 `tools/docs/`、`.exe`/`.dll`/`.so` 入库；校验 Vue `<button type>` 及 `Object.groupBy` / `Map.groupBy` 禁令。
5. **AST 依赖对齐**：扫描 `src/**/*.py` 与受跟踪 `scripts/**/*.py` 第三方导入，须声明于 `requirements.txt` 或 `requirements-optional.txt`；`requirements.txt` 除 `uv` 外全部包须登记于 `src/utils/dependency_manifest.py`。

## 2. Pyright 双配置与 Windows 避坑
- **配置分工**：[pyrightconfig.ci.json](../../../../pyrightconfig.ci.json) 聚焦 `src/backend/{routes,services}`；[pyrightconfig.json](../../../../pyrightconfig.json) 覆盖全仓，`executionEnvironments[0].extraPaths` 须含 `"."`（如 `[".", "./vendor/ete4"]`），不可设为 `".."` 否则触发 `src.*` 导入误报。
- **`.xlsx` 文件锁**：读取外部导出表格优先用 `Path.read_bytes()` 构造 `io.BytesIO` 传入 `openpyxl`，避免 Windows `WinError 32`。
- **Ruff 扫描作用域**：`tools/` 含未跟踪 Conda 环境时须指定 `ruff check src tests`，防读取第三方环境配置文件出错。
- **KeepAlive + 原生 `<dialog>`**：离屏态调用 `showModal()` 会抛 `InvalidStateError`，须经 `safeShowModal()` 检查 `dialog.isConnected`。
- **Vitest 焦点断言**：校验 `document.activeElement` 须 `mount(..., { attachTo: document.body })` 并在用例结束 `wrapper.unmount()`。
- **Windows `.venv` 缺 `ruff.exe`**：当 `.\.venv\Scripts\python.exe -m ruff` 报 `FileNotFoundError` 时，改用系统 `python -m ruff` 执行静态与 `C901` 校验。
