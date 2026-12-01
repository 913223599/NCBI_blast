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

## 2. 前端 (`src/web-next`) 与 Electron 契约
- **模板与 A11y（`phase3UiAndA11y.test.ts` + `test_repo_hygiene.py`）**：非提交 `<button>` 显式 `type="button"`；原生 `<dialog>` 禁加 `role="dialog"` 或 `aria-modal`；禁原生 `alert`/`confirm`/`prompt`，统一用 `useConfirmDialog()`；回车提交须经 `shouldSubmitOnEnter(event)`（`src/utils/ime.ts`）过滤 IME 组字态。
- **TS/JS 与兼容性**：生产代码禁 `any`、裸 `console.*`（改用 `createLogger()`）及原生 `Object.groupBy` / `Map.groupBy`（兼容 Node 20）。
- **多语言与版本匹配**：`zh_CN` / `en_US` JSON 键名 1:1 对称；`three` 与 `@types/three` 主次版本一致；`electron-shell/main.js` 禁现旧名 `NCBI BLAST Pro`。

## 3. 校验命令
```powershell
# 日常快速门禁
ruff check src tests
.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json
.\.venv\Scripts\pyright.exe -p pyrightconfig.json
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"
.\.venv\Scripts\python.exe -m pytest tests/test_repo_hygiene.py tests/test_static_safety_guards.py tests/test_core_layer_and_task_db.py -q
Push-Location "src\web-next"; npm run lint:electron; npm run lint; npm run test -- --run; npm run build; Pop-Location

# 全栈一键门禁
npm run verify
```
