# 16S 检测报告流水线技术规范

## 1. 模块定位与分层
- **后端领域引擎**：`src/analysis/detection_report/`（不依赖 `src/backend/`）。
- **后端薄路由**：`src/backend/routes/other_tools_modules/detection_report_routes.py`，统一挂载于 `/api/other_tools/detection_report/*`。
- **请求模型**：`src/backend/services/other_tools/detection_report_schemas.py`。
- **前端工作台**：`src/web-next/src/views/OtherTools/modules/DetectionReportPipelineModule.vue`，入口为「自动化流水线」第 3 张卡片（路由 `/automation/detection-report`）。
- **桌面协作窗口**：`electron-shell/ai_helper_window.js`（Electron 35 内置 `BrowserWindow`，按平台共享持久会话 `persist:ai-gateway-web_<platform>`，未知自定义平台回退 `persist:detection-ai-helper`，替代原 C# WebView2 宿主机）。

## 2. 静态资产与模板脱敏规范
- 随包只读资产位于 `src/resources/detection_report/`（由 `electron-builder.config.js` 的 `../src/resources -> src/resources` 自动打包）：
  - `report_template.docx`：已移除 3 张废弃旧图片（18.64 MB 瘦身至 25.8 KB），页眉与页脚分别参数化为 `{{ORG_HEADER}}` 与 `{{FOOTER_COPYRIGHT}}`，运行时读取 `detection_report_config.json`（默认兜底 `detection_report_config.default.json`）动态注入。
  - `template_inventory.json`：记录瘦身脱敏后的模板成员 SHA-256。
  - `knowledge_template.json`、`knowledge_prompt.md`：`QCHI-KNOWLEDGE-1.1` 三节九段写作契约。
  - `evidence/library.json`（`QCHI-PATHOGEN-2.4`）、CSV 与说明文档。
  - `demo.json`、`示例原始数据.csv`（`.gitignore` 已放行 `!/src/resources/detection_report/**/*.csv`）。
  - `browser_extension/` 与 `driver.js`：浏览器扩展 ZIP 动态写入当前 FastAPI 端口与本机配对码。
- 本地运行数据落盘于 `storage/detection_report/`（环境变量 `BIOSTATION_DATA_DIR` 优先），不入 Git：
  - `projects/<project_id>.json`（项目元数据与记录，按 `project_id` 细粒度 `RLock` 保护）
  - `photos/<project_id>/<photo_id>.jpg`（附图独立二进制存储，避免项目 JSON 内联 Base64 膨胀；元数据以 `group_ids` + `record_ids` 双字段关联样本组，兼容无 16S 记录的平板未见菌落生长样本组；默认居中裁切 `6.0 × 6.0 cm` 方形，`width_cm <= 7.8` 相邻自动双栏并排；支持 `POST /photos/rotate` 按 90°/-90°/180°/270° 物理旋转并同步旋转裁切框）
  - `knowledge/animal_library.json`（人工维护病原资料与跨项目宿主标注记忆）
  - `config/ai_bridge.json`（扩展配对码、任务队列与收件箱）

## 3. 核心业务契约与 11 项审核确认稿门禁
导出正式确认稿（`final=true`）前必须全部通过：
1. 已采用的菌种资料适用性未变更；
2. 存在至少 1 条纳入报告记录，或至少 1 个纳入报告的无菌落生长样本组（`culture_result="no_growth"`，不伪造 16S 测序记录）；
3. 全部样本分组已确认且无「待分类」组；
4. 纳入范围内全部记录已完成人工复核；
5. 知识段落已通过审校且与当前数据指纹 `fingerprint(project)` 一致；
6. 已采用最新回复初稿（桥接通道无更新替代稿）；
7. 知识正文符合三节九段格式（每节至少一段实质内容，单段 <= 180 字，无 Markdown/URL/套话/重复段）；
8. 参考资料符合模式要求（不引用模式须清空引用；引用模式 1-4 条须完成出处与论述支持双勾选）；
9. 已填写审核人；
10. 空白对照存在匹配记录或测序失败时，已填写质控复核意见并勾选确认；
11. 纳入范围内全部菌种与菌属中文名均已核对（无待补充占位）。

## 4. 四通道 AI 解读架构（默认网页版优先）
1. **Electron 内置专用 AI 窗口（默认主通道）**：`ai_channel` 默认为 `electron_window`，按平台复用 `persist:ai-gateway-web_<platform>` 会话分区（与协同执行器共享登录态），通过 `driver.js` + SPA 就绪等待 + CDP `Input.insertText` 投递提示词，支持 `ack` 核对、按 `extracted.task_id === taskId` 严格防串台与弹窗登录续跑，内置随机加法 + `nonce` 通信探针（30 分钟有效）与空闲 10 分钟自动回收。
2. **Chrome/Edge 扩展 + 手动粘贴解析**：动态导出绑定当前服务端口与配对码的 Manifest V3 扩展 ZIP（错误读取 `j.detail || j.error`），或直接粘贴回复 JSON / 中文分节文本解析（`recognize()` 自动剥离 `<think>` 标签）。
3. **Bio-Station LLM API 直连**：统一经 `src/core/llm_config.py` 读取 `config.json`（`api_keys.dashscope` 与 `advanced_settings.ai_model`，兼容旧顶层字段与环境变量兜底）；缺 `openai` SDK 时自动回退 `httpx`，经 `src/core/http_guard.py:validate_http_url` 校验并在线程池执行 `/ai/llm-generate`；`/overview` 下发脱敏 `llm_status`。
4. **统一 AI 网关异步协同**：通过 `POST /ai/gateway-generate`（快速入队）与 `GET /ai/gateway-task/{task_id}`（异步查询）以及协同审校 DAG 端点（`web_deepseek` + `web_qianwen` 默认组合）执行多模型起草与审校。
- 安全边界：样本附图绝不进入 AI 提示词；外部链接须通过 HTTPS 安全校验。

## 5. 依赖与离线兼容
- `requirements.txt` 与 `src/utils/dependency_manifest.py` 新增 `xlrd>=2.0.1` 用于 `.xls` 兼容读取；`openpyxl`、`xlrd`、`PIL`、`lxml`、`openai` 均在函数内延迟导入，保障 `pytest -m offline` 独立通过。
- CSV/TSV 导入强制 UTF-8，非 UTF-8 文件返回明确转码提示；禁用 GBK/GB18030 解码。
