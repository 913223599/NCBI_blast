# 统一 AI 网关与多智能体 DAG 编排规范

本文档定义平台级统一 AI 网关（`src/core/ai_gateway/` 与 `/api/ai-gateway/*`）的分层职责、接口契约、执行安全红线及桌面端隔离执行器协议。

## 1. 架构定位与单向依赖

统一 AI 网关由原独立项目 `F:\通用AI接口` 迁移重构而来，用于承接跨模块异步 AI 调用、多平台网页自动执行及有界 DAG 多模型协同审校。

- **核心层**（`src/core/ai_gateway/`）：零上层包依赖（禁止导入 `src.backend`、`src.analysis`、`src.utils`），仅包含：
  - `schemas.py`：任务、租约、角色、DAG 运行与断点续跑 Pydantic 契约。
  - `providers.py`：HTTP OpenAI 兼容通道与 7 个网页平台声明式注册表；外部 HTTP 请求统一经过 `src.core.http_guard.validate_http_url` 校验，`httpx` 在函数内延迟导入。
  - `store.py`：SQLite WAL 持久化队列、跨平台 `InstanceLock`、幂等键冲突保护、租约状态机及 `next_deadline()` 动态唤醒计算。
  - `orchestrator.py`：角色库管理、最多 32 步有界 DAG 校验（环检测/孤立节点检测/严格 JSON 解析禁 `NaN`）、检查点续跑及 `uncertain_execution` 显式确认门禁。
  - `scheduler.py`：`asyncio.Event` 驱动的事件调度器（无忙等空转），按 `next_deadline()` 休眠，最多 4 并发执行本地/HTTP 任务。
- **服务层**（`src/backend/services/ai_gateway_service.py`）：托管单例生命周期、经 `src/core/llm_config.py` 动态解析系统设置（`api_keys.dashscope` 与 `advanced_settings.ai_model`）驱动 `http_default` 通道（修改后立即生效无需重启）、管理 `providers.local.json` 与配对令牌，以及动态打包绑定当前端口的扩展 ZIP。
- **路由层**（`src/backend/routes/ai_gateway.py`）：提供 `/api/ai-gateway/*` 薄路由，Worker 租约端点支持 `Authorization: Bearer <token>` 与 `X-Gateway-Token` 双头校验。
- **桌面端执行器**（`electron-shell/ai_helper_window.js`）：`AiGatewayWorkerPool` 为 7 个网页平台各自分配独立 `persist:ai-gateway-<provider>` 会话分区与独立 `BrowserWindow`，替代原独立 C# `Host.cs` + WebView2 运行时。

## 2. 支持的执行通道

1. **HTTP API 通道**：`http_default`（经 `src/core/llm_config.py` 动态读取 `config.json` 的 `api_keys.dashscope` 与 `advanced_settings.ai_model`）及通过 `POST /api/ai-gateway/providers/http` 动态注册的 `http_*` 兼容端点。
2. **7 个网页平台隔离执行器**：`web_chatgpt`、`web_gemini`、`web_deepseek`、`web_qianwen`（`LEGACY_NAMES` 兼容 `qwen`/`web_qwen`）、`web_kimi`、`web_doubao`、`web_yuanbao`。
3. **测试通道**：`mock`（仅离线单测与流程验证使用）。

## 3. 崩溃安全与防重发语义

- **任务标记与 SPA 就绪**：执行器通过 `buildWirePrompt()` 为提示词自动前置 `AIGW-<task_id>` 标记，发送前执行 SPA 就绪等待（最多 25 秒），遇到需登录或人机验证时弹窗等待人工处理（最长 90 秒）后自动继续；每轮轮询按需重注 `page_actions.js` 并维持 15 秒心跳保活。
- **Write-Ahead Journal**：桌面端执行器在派发 CDP 发送点击或 Enter 按键前，必须先将 `{ taskId, claimToken, prompt, wirePrompt, marker, phase: "sending" }` 写入 `userData/ai_gateway_journals/<provider>/journal.local.json`。
- **只观测不重发**：进程重启或任务异常恢复时，若发现同一任务已处于 `sending` 状态，直接进入只读观测循环，禁止重复提交提示词。
- **显式确认续跑**：服务启动或恢复时标记为 `execution_uncertain` 的中断步骤，在调用 `/runs/{run_id}/resume` 或检测报告 `/ai/collaborative-review/{run_id}/resume` 时必须传入 `acknowledge_uncertain: true`，否则返回 HTTP 409 (`uncertain_execution`)。
- **禁止绕过校验**：遇到 `LOGIN_REQUIRED`、`CAPTCHA` 或 `RATE_LIMIT` 时立即暂停当前平台并弹窗提示人工处理，绝不自动绕过验证。

## 4. 核心 API 契约

- `GET /api/ai-gateway/health`：返回调度器健康状态。
- `GET /api/ai-gateway/providers` / `POST /api/ai-gateway/providers/http`：查询与注册通道。
- `POST /api/ai-gateway/tasks` / `GET /api/ai-gateway/tasks/{task_id}` / `wait` / `cancel` / `retry`：异步任务全生命周期。
- `POST /api/ai-gateway/bridge/token` / `claim` / `tasks/{task_id}/heartbeat` / `complete` / `fail`：Worker 租约接口。
- `POST /api/ai-gateway/agents` / `PUT /api/ai-gateway/agents/{agent_id}` / `invoke`：智能体角色定义与单步调用。
- `POST /api/ai-gateway/runs` / `GET /api/ai-gateway/runs/{run_id}` / `wait` / `cancel` / `resume`：有界 DAG 编排与断点续跑。
- `GET /api/ai-gateway/extension.zip`：动态生成绑定当前本地端口与配对令牌的浏览器扩展压缩包。
- 检测报告接入端点：
  - `POST /api/other_tools/detection_report/ai/gateway-generate`（快速入队返回，最多等待 0.5 秒让瞬时通道直接完成）
  - `GET /api/other_tools/detection_report/ai/gateway-task/{task_id}`（异步查询网关任务状态并解析三节九段）
  - `POST /api/other_tools/detection_report/ai/collaborative-review`
  - `GET /api/other_tools/detection_report/ai/collaborative-review/{run_id}`（查询前自动触发 `store.expire()` 与 `orchestrator.tick()` 推进收敛）
  - `POST /api/other_tools/detection_report/ai/collaborative-review/{run_id}/cancel`（立即取消运行中的协同审校）
  - `POST /api/other_tools/detection_report/ai/collaborative-review/{run_id}/resume`

## 5. 静态资产与安全排除

- 迁入资产位于 `src/resources/ai_gateway/`（含 `page_actions.js` 与 `browser_extension/` 9 个文件）。
- 严禁迁入或提交：`qa/` 调试截图与 Cookie、`runtime/` 编译产物、`.venv/`、`data/`、运行期生成的 `bridge_token.json`、`providers.local.json`、`gateway.sqlite3` 及 `ai_gateway_journals/`。
