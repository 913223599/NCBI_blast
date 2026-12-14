# v2.7.25 之后 Git 提交全栈审计与整改留档（v2.7.26 – v2.7.37）

## 1. 背景与审计范围

针对基准提交 `eada474` (`v2.7.25`) 之后合入的 22 个提交（`3acaa5b..f85456d`，共 62 个文件），围绕安全性、桌面持久化边界、数据一致性、云端同步、前后端功能缺陷、文件体量与静态门禁开展全栈审计，并按问题逐项增量修复（每项递增 `0.0.1`，从 `v2.7.26` 演进至 `v2.7.37`）。

## 2. 逐项修复明细

| 版本 | 主题 | 核心改动 |
|---|---|---|
| `v2.7.26` | 远程扫码安全与归属加固 | `_resolve_target_doc_url` 严格限制 `https` 且域名白名单 `docs.qq.com` / `*.docs.qq.com` 防 SSRF 与远程点击劫持；修复 `X-Client-ID` 为空绕过归属校验，并在路由层强制校验 `connector_id` |
| `v2.7.27` | 远程扫码状态机与生命周期修复 | 后端原子取出 `pending_click` 消除点选异常死循环，取消与清理覆盖 `scanned` 状态并清空 `page_shot`；前端 `RemoteLoginQrModal.vue` 刷新与外部关闭前先取消旧会话避免 `profile_lock` 锁死，支持 ESC 关闭；`useConnectorsWorkspace.ts` 兼容 IPv6 `[::1]` |
| `v2.7.28` | 桌面数据目录统一与原子迁移 | `db_paths.py` 扩展统一数据根/DB/storage 解析、临时文件+`os.replace` 原子迁移与 URI 特殊字符转义；接入 `sync_pipeline`、`outbox_store`、`plugin_manager`、`storage_db_sync`、`genomic_bridge`、`storage_archive`、`sequence_db` 与浏览器登录态目录；修复 `lan_share.py` 使 `NCBI_WEB_DIST` 显式优先生效 |
| `v2.7.29` | 配型删板级联与作废一致性 | `delete_panel` 级联删除 `matching_plates`/`matching_plate_wells` 并解绑保留测定的 `plate_id`/`well_label`；`list_assays`/`list_panels`/`get_panel` 与 `sync_pipeline` 统一排除作废板与作废点位；点位改绑噬菌体时解绑旧孔位测定防张冠李戴 |
| `v2.7.30` | 实验板重生成、时间戳与拉取预检一致性 | `set_plate_status` 回写 `read_at`/`spotted_at` 并联动 `matching_panels.status`；`create_plates` 重建未读未锁定板时同步更新 `plate_no`/`host_name`/`host_species` 并清理超出新范围的未读旧板；重名 `host_slug` 改用循环避重；`MatchingOnlineSyncBar.vue` 拉取预检改 `force_refresh: true` 消除 120s 缓存 TOCTOU 并记录异常日志 |
| `v2.7.31` | TiDB 云端同步补齐实验板与点位 | `schema_registry` 新增 `matching_plates`/`matching_plate_wells` 表与 `matching_panels`/`phage_host_assays` 幂等列迁移；打通 `migrator` 自动补列、`push_engine`、`row_mapper`、`local_applier`、`write_hooks` 及 `matching_store`/`sync_pipeline` Outbox 写钩子 |
| `v2.7.32` | 配型分析属码众数推导与含逗号物种名筛选 | 属码提取严格限定标准编号公式并按物种有效标准属码众数归类，不再截取外源自由名称字母；前后端支持 JSON 数组多物种编码，兼容含英文逗号的物种名筛选 |
| `v2.7.33` | 板读数页键盘顺序与状态修复 | `PlateReadingBoard.vue` 正面视图按后端 `well_index` 自定义顺序导航（旋转/镜像继续按视觉序）；未读筛选与下一板切换排除作废板；拆分 `unsavedLabels` 避免已读板按回车重复 POST |
| `v2.7.34` | 板图编辑器与实验设计页交互修复 | `PlateOrderDialog.vue` 修复占位孔预览错位、96 孔上限拦截、删占位孔重排、单板模式隐藏自由摆放与重置顺序保留占位孔；`ExperimentDesignPanel.vue` 三处回车提交接入 `shouldSubmitOnEnter` 过滤 IME、预演扣除占位孔并记录异常日志 |
| `v2.7.35` | 系统设置与子进程无窗加固 | `frontend_build.py` 与 `scripts/check_runtime.py` 补 Windows `CREATE_NO_WINDOW`；`settings.py` 回环校验支持 `::ffff:127.0.0.1` 并防 `X-Forwarded-For` 绕过；`SystemParamsPanel.vue` 远程态禁用重建、补异常通知与非 HTTPS 剪贴板复制降级 |
| `v2.7.36` | 大文件模块化与样式拆分 | 从 `tencent_docs_browser.py` 拆出 `tencent_docs_remote_login.py` 独立子模块；拆出 `PlateReadingBoard.css`、`ExperimentDesignPanel.css`、`PlateOrderDialog.css` 外部 scoped 样式表降低单文件体量 |
| `v2.7.37` | 门禁清零与文档技能同步 | 清零全仓 `pyrightconfig.json` 全部 4 处单测类型报错；修复 `test_other_tools_api.py` 固定邮件日期漂移；修正 `docs/INDEX.md` 分区与 `biobank-domain-workflow` 技能契约并完成本次留档 |

## 3. 验证结论

- Python：`ruff check src tests scripts/check_runtime.py` 0 错误；`pyrightconfig.ci.json` 与全仓 `pyrightconfig.json` 均 0 错误；`test_repo_hygiene.py`、`test_static_safety_guards.py`、`test_core_layer_and_task_db.py`、全部 `test_cloud_db_*.py` 及全部受影响业务测试套件通过。
- 前端与桌面壳：`eslint src`、`lint:electron`、`node --check electron-shell/main.js`、`vue-tsc -b && vite build` 及全部定向 Vitest（含 `vueSfcCompile.test.ts`）通过。
- 版本同步：`node scripts/sync_version.mjs --check` 校验 `version.json` 与 3 份 `package.json` 完全一致。
