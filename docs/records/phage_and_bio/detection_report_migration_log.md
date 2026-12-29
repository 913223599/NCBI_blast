# 16S 检测报告工作台迁移与优化留档

## 1. 迁移范围与只读原则
- 源目录：原独立桌面工具「清池 · 检测报告 v0.18.10」（本次迁移全程仅只读参考与提取只读静态资产，未修改或删除源目录任何文件）。
- 目标位置：整合为 NCBI Bio-Station「自动化流水线」第 3 张卡片（路由 `/automation/detection-report`）。

## 2. 主要架构重构与性能优化
1. **模板瘦身与脱敏**：`report_template.docx` 剔除 3 张废弃旧图，体积从 **18.64 MB（18,635,696 B）降至 25.8 KB（25,815 B）**（减少 99.86%）；硬编码企业抬头与版权声明替换为 `{{ORG_HEADER}}` / `{{FOOTER_COPYRIGHT}}` 动态配置注入。
2. **去除 336 MB 外部桌面依赖**：使用 Electron 35 内置 `BrowserWindow`（`electron-shell/ai_helper_window.js`）替代原 C# WinForms + `.NET 4.8` + WebView2 `HelperHost.cs`，保留通信探针与自动回传能力。
3. **拆解单文件大锁架构**：原 `app.py` 高密度单文件 + 全局 `RLock` 拆解为 20 个单一职责 Python 模块（`src/analysis/detection_report/`），改为按 `project_id` 细粒度 `RLock`。
4. **消除 $O(N^2)$ 重复查名**：`taxonomy.py` 引入 `TaxonomyCatalogCache`（按宿主、学名列表、人工覆盖、原始中文与本地库版本签名缓存），并衔接 Bio-Station 离线翻译词典服务。
5. **附图独立落盘**：样本附图由项目 JSON 内联 Base64 改为 `storage/detection_report/photos/<project_id>/<photo_id>.jpg` 独立文件存储，显著降低保存序列化开销；兼容读取旧内联 `data` 字段。
6. **前端工程化重构**：原 17 个无类型全局 JS 与猴子补丁重构为 Vue 3 + TypeScript + 6 个模块化子面板组件，补齐全部 `<button type="button">`、IME 回车拦截、结构化日志与双语词条对称。
7. **流水线闭环联动**：在「生工 16S 比对」结果预览工具栏新增「发送到检测报告」按钮，直接读取 `16S鉴定结果.csv`（原生兼容首列「原始编号」）并创建项目跳转至复核页。

## 3. 安全与合规处理
- 旧目录中的 `browser_profiles/`（真实登录 Cookie）、`runtime/`（便携 Python 与微软安装器）、`config/`（含本机 token/nonce）、`data/`（真实客户项目与宿主记忆）及历史 `归档/` 均**严禁入 Git**。
- 通过工作台顶部「旧目录迁移」弹窗执行只读迁移：自动将旧项目内联附图外置为独立文件、无损合并 `animal_library.json`（含本地记录与宿主标注记忆）并复制 `assets/evidence/` 原始文献核对副本至本地 `storage/detection_report/evidence_docs/`。
- 全仓新增 `.py` 严守 UTF-8 无 BOM 与零 GBK/GB18030；外部 URL 均经 `src/core/http_guard.py` 校验；导出 CSV 对 `= + - @` 前缀转义防公式注入。

## 4. 旧目录弃用前操作指引
1. 启动更新后的 NCBI Bio-Station，进入「自动化流水线 -> 16S 检测报告」。
2. 点击顶部工具栏「旧目录迁移」，选择原独立报告工具根目录并点击「开始迁移」。
3. 核对弹窗显示的迁移统计（项目数、外置附图数、合并病原记录/宿主记忆数、文献副本数）及随机抽查 1 个旧项目的 HTML/Word 预览无误后，再将旧目录归档或弃用。
4. 若需保留机构抬头与页脚声明，点击「报告抬头与设置」填写并保存至本地 `detection_report_config.json`。

## 5. 测试覆盖
- 后端离线单测（20 项）：`tests/test_detection_report_{import_and_groups,kb_and_taxonomy,knowledge_and_export,api_and_migration}.py`（导入/多 Sheet/公式/前导零/重号/ZIP 炸弹/分组冲突、宿主最长别名/本地优先/记忆/缓存、附图外置/质量标记/三节九段/11 项门禁/Word-HTML-CSV 导出、AI 三通道/探针/扩展 ZIP/旧目录迁移/生工联动）。
- 前端 Vitest：`src/web-next/src/views/OtherTools/__tests__/detectionReportPipeline.test.ts`（3 卡片入口、11 项门禁按钮禁用、AI 四通道切换、参考资料双勾选）。
