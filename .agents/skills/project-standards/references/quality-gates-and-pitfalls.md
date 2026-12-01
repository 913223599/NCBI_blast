# 全栈质量门禁明细与高频避坑指南

本文档补充说明 `project-standards` 技能所依赖的自动化门禁规则与本项目实测踩坑经验。

## 1. `tests/test_repo_hygiene.py` 核心守护条目

1. **零 Emoji 检查**：覆盖 `src/resources/locales`、`src/web-next/src`、`electron-shell`、`docs`（含子目录）及根目录 `README.md` 与主要脚本；注意连带排查 Markdown 与工具输出粘贴内容中的对号等 Unicode 装饰符号（如 `\u2713`）。
2. **个人路径硬编码检查**：禁止出现个人用户名/绝对盘符路径字面量。
3. **必备文档结构校验**：`LICENSE`、[docs/INDEX.md](../../../../docs/INDEX.md) 与 [docs/archive/label_display_mode_fix_report.md](../../../../docs/archive/label_display_mode_fix_report.md) 路径必须存在。
4. **版本号与词典对称性**：`version.json` 必须与 3 份 `package.json` 同步；4 处运行时文件禁止硬编码旧版本号；`zh_CN` 与 `en_US` 翻译键全量对称。
5. **僵尸目录与大二进制防回流**：禁止已清理模块回流或通过 Git 跟踪 `.exe`/`.dll`/`.so` 与 `tools/docs/` 等目录。
6. **Vue / Node 20 语法守卫**：检查所有 Vue `<button>` 的 `type` 属性及 `Object.groupBy` / `Map.groupBy` 禁令。

## 2. Pyright 双配置说明与 Windows 避坑

- **配置分工**：
  - [pyrightconfig.ci.json](../../../../pyrightconfig.ci.json)：CI 门禁焦点（`src/backend/routes`、`src/backend/services`）。
  - [pyrightconfig.json](../../../../pyrightconfig.json)：全仓库 Standard 类型检查。其中 `executionEnvironments` 的 `extraPaths` 必须相对项目根使用 `"."`（切勿写 `".."`，否则会导致 `src.*` 全量导入解析警告）。
- **Windows 子进程与文件锁避坑**：
  - 读取外部导入或生成的 `.xlsx` 文件时，优先将 `Path.read_bytes()` 读入内存构造 `io.BytesIO` 传给 `openpyxl`，避免 Windows 报错 `WinError 32` 锁住临时文件。
  - 在 `ruff check` 测试时，如 `tools/` 下包含未跟踪的本地 Conda 环境目录，应明确目标路径（如 `ruff check src tests`），避免误扫第三方虚拟环境引发 `.ruff.toml` 读取异常。
