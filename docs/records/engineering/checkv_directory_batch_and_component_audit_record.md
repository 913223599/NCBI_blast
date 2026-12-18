# CheckV 含空格路径修复、前噬菌体目录批量扫描与前端通用组件治理留档（v2.7.106）

## 1. 背景与目标
1. **CheckV 评估静默失败修复**：当项目或本地数据库目录包含空格（如 `F:\NCBI blast\database\checkv_db\checkv-db-v1.5`）时，WSL 内 CheckV 的 `checkv.utility.run_hmmsearch` 以未加引号的 `shell=True` 拼接命令行导致 80 个 `hmmsearch` 子任务全部失败；同时前噬菌体结果页未展示 `summary.checkv` 的失败/跳过原因，造成界面静默无结果。
2. **前噬菌体目录递归批量导入**：支持直接选择或拖入本地目录，递归发现所有子目录内的 FASTA / GenBank（含 `.gz`）基因组文件并批量排入异步扫描队列。
3. **前端通用组件复用审计与清理**：清理 0 引用僵尸组件与冗余转发壳，抽离跨端文件解析/上传与通用目录选择组件，将单页强耦合组件从 `components/common/` 归位至所属业务目录。

---

## 2. 核心变更

### 2.1 CheckV 无空格软链接与结果页状态透出
- **后端**：
  - `src/core/bio_services/checkv_service.py` 与 `src/phage_discovery/teachers/checkv_teacher.py`：在 WSL 临时目录 `{stage}` 下通过 `ln -s <db_wsl> {stage}/db` 建立无空格符号链接，传 `-d {stage}/db` 给 `checkv end_to_end`，并通过 `trap 'rm -rf {stage}' EXIT` 自动清理，零复制开销且彻底规避路径空格问题。
- **前端**：
  - `src/web-next/src/views/Analysis/modules/phage_discovery/components/PhageDiscoveryResults.vue`：顶部标题区新增 CheckV 质量摘要徽章（成功展示质量等级与完整度%，失败/跳过显示告警态）；未产出有效结果时在顶部下方展示失败/跳过原因横幅。

### 2.2 前噬菌体目录（含子目录）递归批量扫描
- **后端**：
  - 新增 `src/analysis/phage_finder/directory_scanner.py`（`scan_directory_genome_files`），支持递归/非递归扫描 `.fasta`/`.fa`/`.fna`/`.fsa`/`.gbk`/`.gb`/`.gbff`/`.genbank` 及对应 `.gz` 压缩文件，自动跳过隐藏目录、自然排序、限制单次扫描上限，并为跨子目录重名文件自动拼接父目录前缀防任务重名。
  - 更新 `src/analysis/phage_finder/types.py`、`manager.py`、`exporter.py`、`__init__.py` 与 `src/backend/routes/phage_discovery.py`，新增 `POST /api/analysis/phage_discovery/scan-directory` 与 `POST /api/analysis/phage_discovery/run-batch`（提前校验模型/蛋白门控依赖，逐条入队并隔离单文件异常）。
- **前端**：
  - `src/web-next/src/components/bio/UnifiedBioInput.vue`：扩展可选 `showDirectoryMode` 与 `#directory-panel` 插槽（默认关闭，对其他模块零影响）。
  - `src/web-next/src/bridge/domains/analysis.ts`、`usePhageDiscoverySetup.ts`、`PhageDiscoverySetup.vue`、`usePhageDiscovery.ts`、`PhageDiscoveryModule.vue`：接入目录扫描与一键批量入队，支持批量任务前缀与逐文件勾选过滤。

### 2.3 前端通用组件治理与抽象复用
- **清理 0 引用僵尸组件与兼容壳**：
  - 删除无业务引用的 `src/web-next/src/components/ui/`（`BaseButton` / `BaseCard` / `BaseInput` / `BaseSelect`）与 `src/web-next/src/components/strain/StrainToolbar.vue`，同步更新 `appIconsAndPlaceholders.test.ts`。
  - `StructureSetup.vue` 改为直连 `components/bio/ContigSelector.vue`，删除旧兼容转发壳 `views/Analysis/modules/annotation/components/ContigSelector.vue`。
- **抽离跨端公共能力**：
  - 新增 `src/web-next/src/composables/useLocalFileTransfer.ts`，统一 Electron 原生路径提取、对话框调用与浏览器单/批量 HTTP 上传；在 `UniversalUpload.vue`、`UnifiedBioInput.vue`、`useStructureSetup.ts` 三处复用，消除重复实现。
  - 新增通用组件 `src/web-next/src/components/bio/BatchDirectoryPicker.vue`（纯 props/emits），由前噬菌体设置页复用并可供注释、尾型预测、泛基因组后续直接接入。
- **伪通用组件按域归位**：
  - `BatchSampleSelector.vue` 从 `components/common/` 下沉至 `views/Analysis/modules/pan_genomics/components/`。
  - `TranslateSplicer.vue` 从 `components/common/` 下沉至 `components/blast/`。

---

## 3. 验证记录
- **后端**：
  - `ruff check`（改动模块及测试）：0 错误。
  - `pyright`（`pyrightconfig.json` 与 `pyrightconfig.ci.json`）：0 错误。
  - `pytest`：`tests/test_phase1_checkv_integrations.py`、`tests/test_phage_discovery_directory_batch.py`、`tests/test_core_layer_and_task_db.py`、`tests/test_static_safety_guards.py`、`tests/test_repo_hygiene.py` 全部通过。
  - **WSL CheckV 端到端实测**：对 `BC02_contigs7_PhageScan` 提取序列 `Phage_001|contig_7:7601-59303`（51,703 bp）实际运行 `run_checkv_quality`，耗时 `29.59s`，成功输出 `Medium-quality`（`completeness: 85.19%`，`viral_genes: 28`，`host_genes: 0`，`contamination: 0.0%`）。
- **前端**：
  - `vitest`：新增 `useLocalFileTransfer.test.ts`、`phageBatchDirectory.test.ts`，回归 `unifiedBioInput.test.ts`、`phageOverlayAndResults.test.ts`、`phageQueue.test.ts`、`appIconsAndPlaceholders.test.ts` 等全部通过。
  - `npm run lint`（ESLint）0 错误；`npm run build`（`vue-tsc -b && vite build`）编译通过。
