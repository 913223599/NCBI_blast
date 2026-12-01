---
name: biobank-domain-workflow
description: >-
  菌毒种库 6 卡片工作台、菌株-噬菌体配型谱、在线文档连接器插件与实验室菌株编码排布研发工作流。
  在修改菌毒种库模块、扩展在线文档连接器、处理菌株入库表同步或配型谱实体关联时启用本技能。
---

# 菌毒种库、配型谱与在线文档工作流规范

开发与调整菌毒种库及配型谱域代码时，必须严格遵循领域数据契约、脱敏准则与实验室编码排布规则。

## 1. 实验室菌株编码与冻存排布规则

完整属码对照表与表头定义见 [docs/specs/biobank_strain_coding_and_layout_spec.md](../../../docs/specs/biobank_strain_coding_and_layout_spec.md)，同步自动挂载规则位于 [biobank-strain-coding.md](../../rules/biobank-strain-coding.md)：

1. **当前只读红线**：除非用户明确要求，否则保持既有菌株库表结构与本地数据库数据不变，不自动修改库存数据。
2. **4 位属码公式**：`[中文属名前两字拼音首字母(2位)] + B + [拉丁属名首字母(1位)]`（如 `HJBV` 弧菌属、`QDBA` 气单胞菌属、`RQBL` 乳球菌属）；`杂菌` 固定简码 `ZJ`。
3. **编号与来源标识**：`<属码><4位流水号>`；第 2 列 `标识` 为 `-`（自采默认）、`B`（购买/标准）、`G`（赠送）、`P`（产品分离）、`T`（特殊/原始保菌管）。
4. **盒号与一株三管制**：保存位置格式 `<前缀>-<2位盒号>-<起孔~止孔>`（如 `HJBV-AA-01~03`），两位字母为**冻存盒编号（盒号）**；每株占 3 孔、每盒 33 株（01~99）；**实际冰箱物理位置为人工摆放，系统暂不规划物理冰箱坐标**。
5. **表格同步清洗约定**：`编码汇总` 仅为规则总表，不作为明细导入；解析分表时跳过第 2 行 `示例：` 行与尾部仅含 `保存位置` 的空白预留行，并将 Excel 序列天数转为 `YYYY-MM-DD`。

## 2. 在线文档连接器与插件架构契约

1. **基类与 Schema 约定 (`src/backend/services/biobank/connectors/`)**：
   - 全部连接器须继承 `BaseDocConnector`，且 `fetch_sheet(self, config, secrets, sheet_id=None, **kwargs: Any)` 必须保留 `**kwargs: Any` 以承接同步流水线透传参数。
   - 非必填/开发者/OAuth 端点字段声明 `advanced=True`，前端 `ConnectorConfigModal.vue` 会自动折叠收起。
2. **认证、密钥隔离与防泄露**：
   - 所有敏感凭据统一托管于 `BiobankSecretStore`，接口与前端状态仅允许返还脱敏掩码（`masked_secrets`）。
   - **禁止将真实企业文档 URL 或真实文档 File ID 写入代码示例、占位符、单元测试或留档文档**，统一使用脱敏虚构 ID（如 `DExampleSheetId0001`）。
3. **腾讯文档扫码直连 (`tencent_docs_browser.py`)**：
   - 仅启动可见浏览器由用户本人微信/企业微信扫码（不绕过认证或验证码）；捕获 `TargetClosedError` 等窗口关闭异常并返回可读中文提示，严禁抛出 HTTP 500。
   - 启动前先调用 `inspect_headless_browser(probe_launch=False)` 探测可用内核，支持系统浏览器回退，120 秒本地导出短缓存；`.xlsx` 解析采用内存字节流并在 `openpyxl` 遇到非标准 `styles.xml` 异常时自动回退内置标准库 XML 解析引擎。

## 3. 配型谱与前后端对称契约

- 目标模型枚举严格对称：`matching_assays`（配型谱）与 `strain_records`（菌毒种台账）。
- 同步写库提交（`POST /api/biobank/sync/commit`）后必须调用 `invalidate_cache()` 并触发 WebSocket 数据刷新广播；跨模块送往 `PanGenomicsModule` / `PhyloWorkbench` 的分析结果经 `recordSampleAnalysisLink()` 幂等回写。
- 子工作台页面仅在 Hub 首页、`storage`、`catalog` 视图展示右上角 `+ 快速入库` 按钮。

## 4. 专属测试验证命令

```powershell
# 后端连接器、配型谱、归档与卫生测试
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"
.\.venv\Scripts\python.exe -m pytest tests/test_biobank_connectors_and_plugins.py tests/test_biobank_matching_and_archive.py tests/test_repo_hygiene.py -q

# 前端菌毒种库 / 配型谱 / 连接器单测
Push-Location "src\web-next"
npx vitest run src/views/Strain/__tests__/
Pop-Location
```
