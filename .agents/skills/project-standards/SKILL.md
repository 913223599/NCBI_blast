---
name: project-standards
description: >-
  NCBI Bio-Station 项目专属开发规范、分层架构红线、前后端契约与全栈质量门禁操作手册。
  在编写或重构代码、审查静态错误、补齐单元测试或准备提交前启用本技能。
---

# NCBI Bio-Station 项目开发与质量门禁指南

在动手修改代码、排查静态报错或提交验证前，按本手册核对项目专属硬约束并执行对应校验命令。详细测试断言条目与常见踩坑见 [references/quality-gates-and-pitfalls.md](./references/quality-gates-and-pitfalls.md)。

## 1. 后端分层与安全契约

1. **单向依赖红线**（由 `tests/test_core_layer_and_task_db.py` 强制检验）：
   - `src/core/` 不得导入 `src/backend/`。
   - `src/backend/routes/` 保持薄路由，不得导入 `src.backend.api_server`。
2. **网络与解压守卫**（由 `tests/test_static_safety_guards.py` 强制检验）：
   - 外部 HTTP 请求统一经过 [http_guard.py](../../../src/core/http_guard.py)（`validate_http_url` / `safe_urlopen` / `build_safe_request`）。
   - 压缩包解压统一经过 [archive_guard.py](../../../src/utils/archive_guard.py)（禁用裸 `.extractall()`）。
3. **子进程与任务队列**：
   - 调用 `subprocess` 启用 `text=True` 时必须显式传入 `encoding="utf-8"`。
   - 新增/修改异步任务 DB 须继承 `BaseTaskDB` 并支持 `reset_interrupted_tasks()` 重启僵尸自愈、取消排队与暂停/恢复。
4. **静态与离线兼容**：
   - Ruff 控制圈复杂度 `C901 <= 25`；可选重型包（`playwright`、`openpyxl`、`torch`、`pyrodigal`、`scipy`、`pandas`）采用函数内延迟导入。
   - 每次修改后端后，确保 `pyrightconfig.ci.json` 与 `pyrightconfig.json` 均为 `0 errors`。

## 2. 前端 (`src/web-next`) 与桌面端 (`electron-shell`) 契约

1. **模板与交互无障碍（`test_repo_hygiene.py` + `phase3UiAndA11y.test.ts`）**：
   - 所有非表单提交 `<button>` 必须显式声明 `type="button"`。
   - 原生 `<dialog>` 禁止重复添加 `role="dialog"` 或 `aria-modal` 属性。
   - 禁用浏览器原生 `alert` / `confirm` / `prompt`，统一使用 `useConfirmDialog()` 或站内 Toast 通知。
   - 键盘回车提交必须经 `shouldSubmitOnEnter(event)`（`src/utils/ime.ts`）过滤输入法组字态（IME）。
2. **TS/JS 与构建兼容性**：
   - 禁止在生产代码中使用 `any` 断言、裸 `console.*`（改用 `createLogger()`）与原生 `Object.groupBy` / `Map.groupBy`（保障 Node 20 兼容）。
   - 修改 `zh_CN` 或 `en_US` 多语言 JSON 时保持两端键名 1:1 完全对称。
   - 同步保持 `three` 与 `@types/three` 主次版本匹配，禁止在 `electron-shell/main.js` 出现旧名 `NCBI BLAST Pro`。

## 3. 验证门禁执行顺序

### 日常修改快速门禁（推荐开发阶段使用）

```powershell
# 1. 后端代码风格与双配置类型检查
ruff check src tests
.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json
.\.venv\Scripts\pyright.exe -p pyrightconfig.json

# 2. 仓库卫生 + 安全守卫 + 分层 + 目标单测
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"
.\.venv\Scripts\python.exe -m pytest tests/test_repo_hygiene.py tests/test_static_safety_guards.py tests/test_core_layer_and_task_db.py -q

# 3. 前端 Electron Lint + ESLint + Vitest + Vue TypeScript 全量构建
Push-Location "src\web-next"
npm run lint:electron; npm run lint; npm run test -- --run; npm run build
Pop-Location
```

### 发布或提交前全栈一键门禁

```powershell
npm run verify
```
