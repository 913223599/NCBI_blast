# PhageScope 2.1 高价值数据整合、SQLite 索引加速与旧版平滑升级留档

## 1. 背景与数据取舍结论

PhageScope 2.1 官网公开下载清单包含 325 个文件（全量 91.86 GiB）。经逐字节比对本机 `database/phagescope/` 现状及项目模块消费关系，采用「高价值精选整合 + 跳过无意义大包」策略：

- **纳入整合与替换**：
  1. **6 大权威分离株/前噬菌体参考库**：`RefSeq`、`Genbank`、`PhagesDB`、`EMBL`、`DDBJ`、`TemPhD`（蛋白 `.tar.gz` 流式去重合并建 BLAST+ 索引；同步新版 `Annotated_protein_meta_data_v2`；同步 50 列 ICTV MSL41 `Phage_meta_data`；同步各库 AMR / VF / Anti-CRISPR 安全表）。
  2. **轻量高价值增强数据**：`vOTU` 物种簇映射表（31.4 MiB，MIUViG 标准 ANI≥95% / qcov≥85%）与 `PhaRBP` 受体结合蛋白清单（13.5 MiB，按氨基酸序列 MD5 关联 55,622 条 RBP 记录）。
- **明确排除**：26.22 GiB 3D 蛋白结构包（与本地 24 GB `database/phold_db/` 重叠且含百万级小文件）、20 个宏基因组碎片库（低信噪比、拖慢 BLASTP）、35.25 GiB Genome FASTA/GFF3 与 3.83 GiB 跨膜/终止子/tRNA/CRISPR 历史坐标表。

## 2. 核心架构变更

### 2.1 统一 SQLite 元数据索引与旧版向后兼容层
- 新增 [src/core/bio_services/phagescope_index.py](../../../src/core/bio_services/phagescope_index.py)：
  - 原子构建 `database/phagescope/phagescope_meta.sqlite`（写入 `.tmp` 后 `os.replace` 切换），统一索引 `proteins`、`phages`（完整兼容旧 9 列与新 50 列 ICTV MSL41）、`safety_markers`（AMR/VF/Acr）、`votu_members`、`rbp_manifest` 与 `schema_meta`。
  - `PhageScopeIndex` 只读查询门面：SQLite 索引优先（自动 500 条分片 `IN` 查询避开变量上限），若老用户升级后本地尚未构建 SQLite，自动透明降级读取全部本地 TSV；缺失 `vOTU` / `PhaRBP` 时安全返回空结果，保证软件绝不失效。
  - `inspect_phagescope_status()` 精确探测旧版目录状态，对仍停留在旧 3 库 / 旧 9 列 / 缺失新组件的环境返回 `installed=True`、`needs_upgrade=True` 与直白中文升级提示。

### 2.2 同步与建库脚本重构
- 重构 [database/fetch_phagescope.py](../../../database/fetch_phagescope.py)：
  - 全部直链迁至 `https://phageapi.deepomics.org` 并经 `validate_http_url()` 校验，新增 SPA HTML 回退页拦截。
  - 复用 `src/core/download/downloader.py` 的多线程 `Range` 并发分片与 `.part` 磁盘断点续传（应对远端单连接约 10 KB/s 限速，8~16 并发实测线性提速），支持 `--profile standard|full`、`--threads`、`--rebuild-index-only`、`--skip-blastdb`。
  - 流式迭代 `.tar.gz` 校验路径穿越（不落地零散单蛋白小文件、不使用裸 `extractall()`），按 `Protein_ID` 跨库去重合并蛋白 FASTA；在独立临时子目录 `_staging_blastdb` 中使用正式库名 `phagescope_proteins` 执行 `makeblastdb`（规避 BLAST+ v5 `.pjs`/`.pdb` 改前缀导致的 `Database memory map file error`）后再整批移回正式目录；支持 `--offline-build` 离线直建模式。
  - 自动清理 Windows 下残留的悬空软链 `database/phagescope/phagescope`（兼容 `WinError 1920`）。

### 2.3 注释、安全审计与数据库管理界面适配
- [src/analysis/annotation/functional_assigner.py](../../../src/analysis/annotation/functional_assigner.py)：切换至 `PhageScopeIndex.lookup_proteins()`（SQLite 优先 + TSV 自动降级），移除旧版写死“105万条”文案。
- [src/analysis/annotation/deep_audit.py](../../../src/analysis/annotation/deep_audit.py)：SQLite 就绪时跳过启动全量 TSV 读入，在 BLASTP 命中后按 `target_ids` 毫秒级精确查询 AMR/VF/Acr，无 SQLite 时保留旧 TSV 回退。
- [src/backend/utils/bio_db/providers.py](../../../src/backend/utils/bio_db/providers.py) 与 [src/core/bio_db_markers.py](../../../src/core/bio_db_markers.py)：`PhageScopeDatabase.get_status()` 透出 `needs_upgrade`、`upgrade_hint`、`missing_components`、`schema_version` 与真实版本标签。
- [src/web-next/src/components/settings/DatabasePanel.vue](../../../src/web-next/src/components/settings/DatabasePanel.vue) 及 `useDatabasePanel.ts` / `databasePanel.css`：老库展示「兼容运行（建议升级）」、琥珀色升级提示条与非危险的「增量升级」确认交互。

### 2.4 PhaRBP 离线 MD5 提纯与全链路抗突变 RBP 检出（v2.7.109）
- **离线回标与微型专库**：`build_phagescope_sqlite_index()` 流式扫描 `phagescope_proteins.faa` 计算每条蛋白序列 MD5，与 `rbp_manifest` 精准对账，将 **46,572 条参考蛋白**写入 SQLite `rbp_proteins` 表，并按 `seq_md5` 去重导出 **14,287 条唯一代表蛋白**至 `protein_fasta/phagescope_rbp.faa`；`fetch_phagescope.py` 自动用 **0.32 秒**在独立临时子目录构建微型 BLAST+ v5 专库 `phagescope_rbp`（规避 454 万全库近缘拷贝稀释 Top-5 导致的漏检）。
- **注释流水线与前端透出**：
  - `FunctionalAssigner` 在全库 BLASTP（升至 Top-5）后自动对 `phagescope_rbp` 执行亚秒级专属扫描，对新测序噬菌体蛋白容许序列突变；旧库无该索引时静默跳过保持兼容。
  - `FeatureItem` 新增 `is_rbp` / `rbp_info`，`AnnotationSummary` 新增 `rbp_count`；`HomologyEngine` 无论 CDS 此前是否已被 Pharokka 注释均自动挂载 PhaRBP 标记（未注释基因同时补全为 `Putative receptor-binding protein (PhaRBP)`）。
  - 前端 [AnnotationResults.vue](../../../src/web-next/src/views/Analysis/modules/annotation/components/AnnotationResults.vue) 新增 `RBP` 徽章、顶部「候选 RBP (N)」一键筛选按钮及展开行 PhaRBP 证据详情（参考蛋白、相似度、E-value、PhaRBP 编号与 pLDDT）。

## 3. 验证结果

- **后端单测**：`tests/test_phagescope_index_and_upgrade.py`、`tests/test_annotation_pipeline_stages.py`、`tests/test_phase1_annotation_safety_lifestyle.py`、`tests/test_static_safety_guards.py`、`tests/test_core_layer_and_task_db.py`、`tests/test_repo_hygiene.py` 全绿通过。
- **静态与类型检查**：`ruff check` 全通过；`pyrightconfig.json` 与 `pyrightconfig.ci.json` 均 `0 errors`。
- **前端检查与构建**：`DatabasePanel.test.ts`（3/3）、`npm run lint`、`vue-tsc -b && vite build` 全绿通过。
- **本机完整 6 库真机验收结果**：
  - 6 库蛋白流式去重合并：**4,543,740 条唯一蛋白**（995,923,070 氨基酸残基，较旧版 105 万条扩容 **4.3 倍**），其中 `RefSeq` 480,642、`Genbank` 217,128、`PhagesDB` 351,898、`EMBL` 11,095、`DDBJ` 17,391、`TemPhD` 3,465,586；
  - `makeblastdb`（BLAST+ v5）建库耗时 **93.4 秒**，产出 8 个正式索引文件（总索引体积 1.40 GiB）；
  - `phagescope_meta.sqlite` 建库耗时 **31 秒**（体积 **863.75 MB**），入库 **3,286,851 条有效蛋白注释**、**77,745 条 ICTV MSL41 噬菌体元数据**、**1,687 AMR / 22,275 VF / 185,554 Acr 安全标记**、**1,327,916 条 vOTU 映射**与 **55,622 条 PhaRBP 清单**；
  - 实测全表查询耗时：100 条蛋白（50 RefSeq + 50 TemPhD）**0.82 ms**、ICTV MSL41 噬菌体查询 **0.50 ms**、vOTU 查询 **0.44 ms**、安全标记查询 **0.36 ms**；
  - 端到端原生 Windows `blastp`（454 万蛋白库）+ `FunctionalAssigner` SQLite 回填实测 **3.5 秒**一次通过，`inspect_phagescope_status()` 与 `PhageScopeDatabase.get_status()` 均返回 `installed=True`、`needs_upgrade=False`、`version="v2.1（6库+高速索引）"`；
  - 抗突变 PhaRBP 端到端真机实测：对 `NP_040590.1` 人工制造 15 个点突变（相似度 92.19%，直接 MD5 查表为 0 命中），经真实 `HomologyEngine` + `phagescope_rbp` 微型专库扫描，精准检出 `is_rbp=True`、`target_id=NP_040590.1`、`asset_id=PHARP:13712a37...`、`pLDDT=87.38`。
