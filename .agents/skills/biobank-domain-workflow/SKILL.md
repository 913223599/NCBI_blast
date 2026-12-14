---
name: biobank-domain-workflow
description: >-
  菌毒种库 8 卡片工作台（含细菌/噬菌体分离台账与标签打印）、菌株-噬菌体配型谱与双向裂解关联、在线文档连接器插件与实验室菌株编码排布研发工作流。
  在修改菌毒种库模块、扩展在线文档连接器、处理菌株入库表同步或配型谱实体关联时启用本技能。
---

# 菌毒种库、配型谱与在线文档工作流

实验室编码公式、冻存盒排布（一株三管/33 株每盒）与表格清洗规则见 [biobank-strain-coding.md](../../rules/biobank-strain-coding.md) 与 [biobank_strain_coding_and_layout_spec.md](../../../docs/specs/biobank_strain_coding_and_layout_spec.md)。本技能定义模块独有契约：

## 1. 领域字段语义与属码解析红线
1. **字段语义对齐**：台账筛选与入库落盘中，`strain` / `original_code`（原始编号）、`sample_type`（前端 `sampleType`，样本类型/基质分类）、`country`（地区/省市行政区划）、`source`（分离来源/非生物基质如平板/水样）、`host`（宿主）须严格分离；无真实序列时不写 `sequence_type='DNA'`。
2. **属码与词典服务**：未知属归入 `ZJ`（杂菌），新属码通过 `pypinyin` 与 `TranslationDataManager.resolve_genus_names()` 推算，缺失属名返回 `needs_manual_genus=True`，禁止截取字母或手写字头字典。
3. **禁推测式默认值**：未实测或未录入的字段（如 `is_sequenced` 是否测序、噬菌体 `lifestyle`、`has_depolymerase_halo`、`is_base_formula`）默认留空 `''`，严禁默认填 `'是'` 或 `'未知'`。
4. **细菌 (B) / 噬菌体 (P) 字段对称**：切换入库模式须显式同步重写 `sample_type`；噬菌体 `country`（地址来源）、`source`（毒株来源）、`growth_temp`（扩增温度）与 `optimal_medium`（培养基）须在批设条、手工追加、明细表、校验器及 `preservation_allocator.py` / `preservation_service.py` 全链路对称。
5. **原始编号直拉契约**：生工 16S / BLAST 结果表仅在用户填写「原始编号」后直拉至 `draft.original_code`，未填保持 `''`，严禁拿查询序列号（如 `-1`）冒充原编号。

## 2. 在线文档连接器契约 (`src/backend/services/biobank/connectors/`)
1. **基类与表单折叠**：继承 `BaseDocConnector`，`fetch_sheet(self, config, secrets, sheet_id=None, **kwargs: Any)` 必须保留 `**kwargs: Any` 以承接透传参数；高阶/OAuth 字段声明 `advanced=True` 由 `ConnectorConfigModal.vue` 自动折叠。
2. **凭据脱敏**：凭据托管于 `BiobankSecretStore`，仅返还 `masked_secrets`；示例与测试固定使用虚构 ID `DExampleSheetId0001`。
3. **腾讯文档扫码直连 (`tencent_docs_browser.py`)**：调用 `inspect_headless_browser(probe_launch=False)` 探测内核（支持系统浏览器回退），仅拉起可见窗口由用户扫码，捕获 `TargetClosedError` 返回 `ok=False, closed_by_user=True`（禁抛 HTTP 500）；120 秒导出字节短缓存，`.xlsx` 采用内存字节流并在 `openpyxl` 遇到非标准 `styles.xml` 时回退内置 XML 解析引擎。

## 3. 前后端对称与联动
- 模型枚举：`matching_assays`（配型谱）与 `strain_records`（菌毒种台账）；物理冰箱 `freezer_id` 保持 `NULL`，不自动规划；保藏预检与提交前须调用 `reconcile_freezer_occupancy()` 以 `records` 校准陈旧孔位占用，历史保藏批次最多保留最近 5 条（`MAX_PRESERVATION_BATCHES = 5` / `PRESERVATION_BATCH_HISTORY_LIMIT = 5`）。
- 双向裂解关联经 `/api/biobank/matching/links*` 端点按 `phage + host` 对去重维护，裂解等级 ⇄ 评分统一复用 `src/web-next/src/utils/lysisGrading.ts`（对齐后端 `SPOT_GRADE_TO_SCORE`），写删后须同时广播 `strains` 与 `biobank_matching`。
- `POST /api/biobank/sync/commit` 后必须调用 `invalidate_cache()` 并广播 WebSocket；跨模块分析结果通过 `recordSampleAnalysisLink()` 幂等回写。
- `+ 快速入库` 按钮仅在 Hub 首页、`storage`、`catalog` 视图展示；同步调度器 `BiobankSyncScheduler` 启动时自动重置僵尸 `checking`/`running` 状态。
- **配型实验-板-点位**：`matching_panels` 即「实验」（`experiment_code/dish_shape/plate_capacity/layout_json/status/operator/assay_date`），`matching_plates`（宿主 × 分段 × 复孔，`plate_no`）与 `matching_plate_wells`（点位绑定，方皿与圆皿均采用行列网格 `A1` 行字母+列号，圆皿等比缩放进圆内）。布局几何只由 `src/web-next/src/utils/plateLayout.ts` 生成、后端仅校验（容量 ≤96、标签唯一、坐标 0..1）；整板读数走 `POST /api/biobank/plates/{plate_id}/readings`（底层复用 `upsert_assays_batch`）按 `(plate_id, well_label)` 覆盖写入 `phage_host_assays`，作废板（`status='void'`）与作废点位（`well_status='void'`）由 `list_assays` 与面板计数默认排除，并同步触发 TiDB Outbox 钩子。

## 4. 专属测试命令
```powershell
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"
.\.venv\Scripts\python.exe -m pytest tests/test_biobank_connectors_and_plugins.py tests/test_biobank_matching_and_archive.py tests/test_biobank_lysis_links.py tests/test_biobank_online_sync_and_scheduler.py tests/test_biobank_preservation_workflow.py tests/test_freezer_occupancy_reconcile.py tests/test_biobank_label_print.py tests/test_biobank_matching_plates.py tests/test_biobank_matching_online_plate_sync.py tests/test_biobank_matching_analytics.py tests/test_biobank_remote_login.py tests/test_repo_hygiene.py -q
Push-Location "src\web-next"; npx vitest run src/views/Strain/__tests__/ src/components/strain/__tests__/ src/components/strain/list/__tests__/ src/components/biobank/__tests__/ src/components/common/__tests__/OperationOverlay.test.ts src/utils/__tests__/titerFormat.test.ts src/utils/__tests__/plateLayout.test.ts src/views/OtherTools/__tests__/sangonOriginalCodes.test.ts; Pop-Location
```
