# 项目文档总索引 (`docs/INDEX.md`)

本索引用于快速检索 `docs/` 目录下经过分类归档的设计规范、升级计划、研发留档、故障排错与历史记录文档（共收录全部 120 份文档，含发布清单与 119 份分类子文档）。

## 目录结构

```text
docs/
├── INDEX.md                      # 全局文档总索引
├── RELEASE_CHECKLIST.md          # 版本发布前自检清单
├── specs/                        # 长期规范、工程结构基线与深度审计
├── plans/                        # 阶段性系统重构与功能升级计划
├── records/                      # 功能研发、算法流水线与工程治理留档
│   ├── biobank/                  # 菌毒种库、配型谱与在线文档插件留档
│   ├── phage_and_bio/            # 噬菌体平台、结构预测与生信流水线留档
│   └── engineering/              # 代码质量治理、工程化与说明文档留档
├── troubleshooting/              # 专题故障诊断、Bug 修复与远端环境排错
└── archive/                      # 历史阶段记录归档
```

---

## 0. 发布与全局入口

- [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md) — 跨端打包与版本发布前检查清单

## 1. 长期规范与架构基线 (`specs/`)

- [specs/ai_gateway_spec.md](specs/ai_gateway_spec.md) — 统一 AI 网关与多智能体 DAG 编排规范（分层契约、隔离执行器与防重发语义）
- [specs/biobank_strain_coding_and_layout_spec.md](specs/biobank_strain_coding_and_layout_spec.md) — 实验室菌株库 4 位属码公式、来源标识、冻存盒号与人工排布规范
- [specs/biobank_matching_experiment_plate_spec.md](specs/biobank_matching_experiment_plate_spec.md) — 配型谱「实验-板-点位」录入模型、方皿/圆皿布局算法与整板读数提交规范
- [specs/cloud_database_schema_and_indexes.md](specs/cloud_database_schema_and_indexes.md) — TiDB Cloud 单集群双库（`biobank`：细菌/病毒）表结构、同步协议 v2.1 与验收门禁规范
- [specs/detection_report_pipeline_spec.md](specs/detection_report_pipeline_spec.md) — 16S 检测报告流水线数据契约、模板脱敏、11 项门禁与三通道 AI 架构规范
- [specs/frontend_component_library_spec.md](specs/frontend_component_library_spec.md) — 前端内部基础组件库 (BioUI) 四层体系、公共组件注册清单、防溢出与无障碍准入规范
- [specs/project_structure.md](specs/project_structure.md) — 工程全目录结构与模块职责基线快照
- [specs/category_terms_deep_audit_report.md](specs/category_terms_deep_audit_report.md) — 全数据库功能分类术语深度审计报告

## 2. 升级与重构实施计划 (`plans/`)

- [plans/biobank_matching_upgrade_plan.md](plans/biobank_matching_upgrade_plan.md) — 菌毒种库 6 卡片重构、配型谱与在线文档插件体系实施计划
- [plans/matching_plate_phase2_plan.md](plans/matching_plate_phase2_plan.md) — 配型谱「实验-板-点位」阶段 2/3 实施计划（工作单、点位编辑、矩阵按实验过滤）
- [plans/matching_storage_and_sync_refactor_plan.md](plans/matching_storage_and_sync_refactor_plan.md) — 配型谱数据存储分层与在线文档矩阵主导同步重构计划（方案 1）
- [plans/phage_platform_upgrade_plan.md](plans/phage_platform_upgrade_plan.md) — 噬菌体研究能力补齐、架构消重与交互重做 5 阶段实施计划
- [plans/phage_structure_optimization_plan.md](plans/phage_structure_optimization_plan.md) — 噬菌体结构与尾型预测优化阶段计划

## 3. 功能研发与治理留档 (`records/`)

### 3.1 菌毒种库与配型谱 (`records/biobank/`)

- [records/biobank/biobank_matching_upgrade_record.md](records/biobank/biobank_matching_upgrade_record.md) — 菌毒种库 6 卡片重构、配型谱、在线文档插件及腾讯文档扫码直连留档
- [records/biobank/remote_sheet_db_capability_record.md](records/biobank/remote_sheet_db_capability_record.md) — 远程共享表格读写全链路复核与“在线数据库”能力实测记录
- [records/biobank/label_print_integration.md](records/biobank/label_print_integration.md) — 斑马 GT820 标签打印系统整合与菌毒种库入库全链路打通记录
- [records/biobank/strain_phage_split_ledger_and_intake.md](records/biobank/strain_phage_split_ledger_and_intake.md) — 菌株/噬菌体分离式台账及入库、标签打印全链路适配记录
- [records/biobank/lysis_links_and_preservation_polish_record.md](records/biobank/lysis_links_and_preservation_polish_record.md) — 保藏一致性加固（孔位校准/批次限 5/效价科学计数/遮罩）与噬菌体-菌株双向裂解关联留档
- [records/biobank/remote_sync_reliability_and_3d_highlight_record.md](records/biobank/remote_sync_reliability_and_3d_highlight_record.md) — 冻存管 3D 橙色定位高亮、远程共享表格读写提速与防半写入回滚及远端删改同步修复留档
- [records/biobank/freezer3d_performance_and_relocate_fix_record.md](records/biobank/freezer3d_performance_and_relocate_fix_record.md) — 3D 冰箱渲染分级开关与低配机挪盒越用越卡根因修复记录
- [records/biobank/matching_density_lysis_fix_and_online_sync.md](records/biobank/matching_density_lysis_fix_and_online_sync.md) — 配型谱信息密度重构、无裂解统计口径修复与在线双工作表同步留档
- [records/biobank/phage_preservation_fields_and_sequencing_fix.md](records/biobank/phage_preservation_fields_and_sequencing_fix.md) — 噬菌体入库字段缺失（地址来源等）与「是否测序」默认填“是”问题修复记录
- [records/biobank/sangon_and_blast_original_code_column.md](records/biobank/sangon_and_blast_original_code_column.md) — 生工 16S 与常规 BLAST 结果表新增「原始编号」列（导出前编辑/批量粘贴与入库直拉）研发留档
- [records/biobank/phage_host_param_propagation_fix.md](records/biobank/phage_host_param_propagation_fix.md) — 噬菌体保藏最适宿主/初始宿主参数传递、行内保存与远端写回防污染修复记录
- [records/biobank/matching_experiment_plate_record.md](records/biobank/matching_experiment_plate_record.md) — 配型谱「实验-板-点位」录入模型阶段 1（实验设计、整板读数、作废语义）研发留档
- [records/biobank/remote_login_qr_record.md](records/biobank/remote_login_qr_record.md) — 局域网远程扫码登录：headless 截取二维码回传页面展示（共享会话）留档
- [records/biobank/matching_perf_and_host_matrix_labels_record.md](records/biobank/matching_perf_and_host_matrix_labels_record.md) — 配型谱性能优化、内嵌双进化树、表型相似度推测、板读数升级、双语帮助中心与 BLAST/属码体验修复留档（v2.7.38 – v2.7.67）
- [records/biobank/matching_storage_and_sync_refactor_record.md](records/biobank/matching_storage_and_sync_refactor_record.md) — 配型谱分层物化存储（画像/曲线拆表、稀疏矩阵、布局去重、持久主键锚定）与在线文档矩阵主导双向同步重构留档
- [records/biobank/sentinel_panel_and_prediction_record.md](records/biobank/sentinel_panel_and_prediction_record.md) — 反向筛选代表组合、冷启动选盘与跨批空白格预测留档
- [records/biobank/rbp_defense_fusion_record.md](records/biobank/rbp_defense_fusion_record.md) — RBP 尾丝蛋白同源比对、宿主防御/抗防御对抗融合预测与零点板新测序噬菌体宿主谱预判研发留档
- [records/biobank/phage_storage_titer_and_host_origin_fix.md](records/biobank/phage_storage_titer_and_host_origin_fix.md) — 噬菌体入库效价独立列（19 列）、TiDB 云库增量迁移及宿主来源串填修复留档
- [records/biobank/new_box_manual_relocate_queue.md](records/biobank/new_box_manual_relocate_queue.md) — 申领后新增冻存盒进入挪盒整理待手动分配与角标提示留档
- [records/biobank/matching_best_effect_full_coverage.md](records/biobank/matching_best_effect_full_coverage.md) — 配型谱「最佳效果全覆盖 (≥2分)」鸡尾酒推荐方案留档
- [records/biobank/catalog_ux_and_preservation_perf_record.md](records/biobank/catalog_ux_and_preservation_perf_record.md) — 台账交互优化、关联弹窗修复、旧入库弹窗移除与保藏算号性能修复记录
- [records/biobank/matching_matrix_axis_search_and_selection_record.md](records/biobank/matching_matrix_axis_search_and_selection_record.md) — 配型谱二维矩阵行/列搜索、双轴勾选、批量筛选弹窗与仅展示已勾选子矩阵留档（v2.7.186）
- [records/biobank/tencent_docs_three_way_sync_conflict_guard_record.md](records/biobank/tencent_docs_three_way_sync_conflict_guard_record.md) — 腾讯文档双向同步三方基线冲突守卫、智能合并与防异常覆盖交互闭环留档（v2.7.187）

### 3.2 噬菌体平台与生信流水线 (`records/phage_and_bio/`)

- [records/phage_and_bio/phage_platform_upgrade_record.md](records/phage_and_bio/phage_platform_upgrade_record.md) — 噬菌体平台升级实施与验收过程留档
- [records/phage_and_bio/phage_structure_prediction_record.md](records/phage_and_bio/phage_structure_prediction_record.md) — 噬菌体结构与尾长定量预测研发详细留档
- [records/phage_and_bio/phage_dataset_pipeline_record.md](records/phage_and_bio/phage_dataset_pipeline_record.md) — 噬菌体基准数据集构建与清洗全流程留档
- [records/phage_and_bio/diversity_qc_optimization_record.md](records/phage_and_bio/diversity_qc_optimization_record.md) — 16S 多样性质控与处理流程优化记录
- [records/phage_and_bio/protein_fasta_search_log.md](records/phage_and_bio/protein_fasta_search_log.md) — 蛋白 FASTA 同源检索功能研发日志
- [records/phage_and_bio/other_tools_workbench_integration_log.md](records/phage_and_bio/other_tools_workbench_integration_log.md) — 自动化邮件与生工 16S 流水线集成日志
- [records/phage_and_bio/detection_report_migration_log.md](records/phage_and_bio/detection_report_migration_log.md) — 16S 检测报告工作台迁移、模板瘦身脱敏与优化留档
- [records/phage_and_bio/figstudio_viridic_item_count_record.md](records/phage_and_bio/figstudio_viridic_item_count_record.md) — 科研绘图工坊 VIRIDIC 出图数据条目数可选与 ANI 精算矩阵上限参数化留档
- [records/phage_and_bio/phylo_tree_prune_record.md](records/phage_and_bio/phylo_tree_prune_record.md) — 交互式进化树条目/支系剔除修剪、树快照撤销与导出联动留档
- [records/phage_and_bio/phold_colon_fix_and_gpu_residency_record.md](records/phage_and_bio/phold_colon_fix_and_gpu_residency_record.md) — Phold 冒号崩溃修复、WSL 常驻 ProstT5 显存复用与跨模块 GPU 租约留档（v2.7.107）
- [records/phage_and_bio/phagescope_v21_index_and_upgrade_record.md](records/phage_and_bio/phagescope_v21_index_and_upgrade_record.md) — PhageScope 2.1 高价值数据整合、SQLite 索引加速、旧版平滑升级与全量表业务联动留档（v2.7.108 – v2.7.111）
- [records/phage_and_bio/rbp_classifier_and_pangenomics_algo_record.md](records/phage_and_bio/rbp_classifier_and_pangenomics_algo_record.md) — RBP 统一判别器精修、泛基因组比较算法审计修复与跨模块联动留档（v2.7.110）
- [records/phage_and_bio/phylo_workbench_refactor_record.md](records/phage_and_bio/phylo_workbench_refactor_record.md) — 系统发育树构建与多环出图模块全栈重构留档（单一样式源、真联动与工作台拆解）
- [records/phage_and_bio/pangenomics_history_record.md](records/phage_and_bio/pangenomics_history_record.md) — 多样本泛基因组比较分析历史记录组件、重命名接口与持久化回看闭环留档
- [records/phage_and_bio/genome_synteny_analysis_record.md](records/phage_and_bio/genome_synteny_analysis_record.md) — 基因组共线性比较分析工作台（多源拼接直连、Contig 参考重排定向、点阵图、结构变异与特异岛）、绘图工坊核酸丝带升级与全模块联动留档
- [records/phage_and_bio/synteny_primary_filter_and_plasmid_shift_fix_record.md](records/phage_and_bio/synteny_primary_filter_and_plasmid_shift_fix_record.md) — 共线性分析 1-对-1 主匹配过滤（消除多拷贝重复假倒位/易位）与多 Contig 环状质粒局部坐标自动起点对齐修复留档（v2.7.190）
- [records/phage_and_bio/gene_abundance_faceted_bar_chart.md](records/phage_and_bio/gene_abundance_faceted_bar_chart.md) — 科研绘图工坊新增「基因类别丰度分面条形图」（GO/PHROGs 多指标与多样本分面、红字高亮及 PDF/SVG/PNG 导出）研发留档

### 3.3 工程治理与通用文档 (`records/engineering/`)

- [records/engineering/engineering_optimization_record.md](records/engineering/engineering_optimization_record.md) — 全仓库工程化优化改造记录
- [records/engineering/code_quality_governance_p2_record.md](records/engineering/code_quality_governance_p2_record.md) — 代码质量 P2 级治理与结构收口留档
- [records/engineering/readme_update_record.md](records/engineering/readme_update_record.md) — 根目录 README.md 与 AGENTS.md 重构同步留档
- [records/engineering/storage_maintenance_panel.md](records/engineering/storage_maintenance_panel.md) — 设置页存储空间管理维护功能研发记录
- [records/engineering/cloud_db_settings_config.md](records/engineering/cloud_db_settings_config.md) — 设置页云端数据库配置与只读连通性检测研发记录
- [records/engineering/cloud_db_phase1_migrator.md](records/engineering/cloud_db_phase1_migrator.md) — TiDB Cloud 单集群双库 Phase 1 幂等迁移器、逻辑备份与一致性巡检研发记录
- [records/engineering/cloud_db_phase2a_shadow_push.md](records/engineering/cloud_db_phase2a_shadow_push.md) — TiDB Cloud 单集群双库 Phase 2A 单向影子推送与巡检缺表引导研发记录
- [records/engineering/cloud_db_phase2b_pull_engine.md](records/engineering/cloud_db_phase2b_pull_engine.md) — TiDB Cloud 单集群双库 Phase 2B 云->本地只读拉取、无损落库与影子验证研发记录
- [records/engineering/cloud_db_phase2c_and_realtime_sync.md](records/engineering/cloud_db_phase2c_and_realtime_sync.md) — TiDB Cloud Phase 2C 双向自愈、业务实时写钩子与 Phase 3A/3B 对账研发记录
- [records/engineering/cloud_db_auth_and_ui_refactor.md](records/engineering/cloud_db_auth_and_ui_refactor.md) — 云端用户服务集群、默认待机账户密码登录与四标签云数据库设置页重构留档
- [records/engineering/repo_hygiene_and_git_tracking_cleanup.md](records/engineering/repo_hygiene_and_git_tracking_cleanup.md) — 仓库遗留失效文件清理与 Git 跟踪纠偏记录
- [records/engineering/cloud_db_auth_cluster_and_registration_verification.md](records/engineering/cloud_db_auth_cluster_and_registration_verification.md) — TiDB Cloud 用户服务集群部署与用户注册使用验证服务留档
- [records/engineering/frontend_build_settings_record.md](records/engineering/frontend_build_settings_record.md) — 系统设置新增「前端构建更新」：LAN 静态目录解析、本机重建前端与日志回显留档
- [records/engineering/desktop_data_dir_record.md](records/engineering/desktop_data_dir_record.md) — 桌面端数据目录迁到用户数据区（修复便携版重启丢数据）与「本地数据存储」诊断卡留档
- [records/engineering/post_v2_7_25_audit_and_fixes_record.md](records/engineering/post_v2_7_25_audit_and_fixes_record.md) — v2.7.25 之后 22 个提交全栈安全、数据一致性、云同步与规范整改留档（v2.7.26 – v2.7.37）
- [records/engineering/local_db_recognition_and_tidb_perf_record.md](records/engineering/local_db_recognition_and_tidb_perf_record.md) — 本地数据库（CheckV/ICTV VMR）识别修复与 TiDB 云数据库读写提速留档（v2.7.68 – v2.7.71）
- [records/engineering/sync_consistency_and_outbox_audit_fixes.md](records/engineering/sync_consistency_and_outbox_audit_fixes.md) — 菌毒种库在线同步与 TiDB Outbox 一致性异常修复留档（v2.7.72 – v2.7.84）
- [records/engineering/checkv_directory_batch_and_component_audit_record.md](records/engineering/checkv_directory_batch_and_component_audit_record.md) — CheckV 含空格路径软链接修复、前噬菌体目录递归批量扫描与前端通用组件复用治理留档（v2.7.106）
- [records/engineering/db_backup_and_restore_implementation.md](records/engineering/db_backup_and_restore_implementation.md) — 统一本地数据库导出备份与恢复功能实现记录（单/多库、目录包与 .biobak.zip、自动留底回滚与设置面板）
- [records/engineering/ngcs_builtin_migration_record.md](records/engineering/ngcs_builtin_migration_record.md) — NGCS 拼接引擎内置化迁移与验收记录（三大引擎迁入、C++20 本地构建、规范收口与端到端 QUAST 验收）
- [records/engineering/ngcs_realdata_optimization_report.md](records/engineering/ngcs_realdata_optimization_report.md) — NGCS 真实测序数据瓶颈重构与 8 样本验证报告（超高深度频谱修复、O(N) 图简化、内存减半、高 k/迭代 PE 重构与合成回归）
- [records/engineering/ngcs_v3_accuracy_phasing_report.md](records/engineering/ngcs_v3_accuracy_phasing_report.md) — NGCS v3 精度、分离度与解相重构验证报告（Wave 4A/4B/4C：全读段路径池、多气泡解相、exSPAnder、宽桶谱峰修复、26 套单测与 7 真实样本验收）
- [records/engineering/ngcs_v4_wave5_report.md](records/engineering/ngcs_v4_wave5_report.md) — NGCS v4 全线拼接算法升级与验收报告（Wave 5A–5F：读段纠错/PE合并/`uint512_kmer`/GFA v1/ONT 双链校准/Polypolish-lite/去调参统计重构/`aer_1` 解剖与通用图算法修复，43 套单测与多样本实测验收）
- [records/engineering/ngcs_v4_wave6_sr_report.md](records/engineering/ngcs_v4_wave6_sr_report.md) — NGCS v4 短读长核心引擎 7 项优先优化与实测验收报告（Wave 6：Mate-Pair 自适应插入分布/16 postings、`ContigPolisher` 双链加固与短 Indel、EC 双错/系统错与 1-bp Indel 合并、全局整数拷贝数流、`build_from_unitigs` `uint512_kmer` 修复、动态 `k=127/141`、可选 `--scaffold-gaps` 与 `--polypolish`，50 套单测与 8 样本实测验收）
- [records/engineering/ngcs_v4_wave7_full_report.md](records/engineering/ngcs_v4_wave7_full_report.md) — NGCS v4 全线根因修复、内存瘦身与跨模态验收报告（Wave 7：根治 `67M` 槽位预分配/2-bit 读池瘦身、`EC` Bloom+SoA+XOR、`PeOverlapMerger` LLR、`ContigPolisher` LCP/LCS 1–10 bp Indel、`GraphSeedIndex` step=1、`resolve_tandem_self_loops` ML 串联展开、`PolypolishLite` 提速与自举悖论修复、SE/Hybrid/ONT 正确性修复，52 套单测与全模态实测验收）
- [records/engineering/ngcs_v4_wave8a_sr_perf_and_subgraph_report.md](records/engineering/ngcs_v4_wave8a_sr_perf_and_subgraph_report.md) — NGCS v4 短读长性能反超、复合重复图论与统计检验升级报告（Wave 8A：根治 2-bit N 二分查找、64 分片并行 `GraphSeedIndex`、`ReadPathStore` 增量重映射、2-节点串联环与有界复合重复子图 ML 展开、`InsertDist` 二次积分条件二项检验、全基因组支架重复掩蔽修复与并行读池 I/O，58 套单测与 8 样本 12 线程实测验收）
- [records/engineering/ngcs_v4_wave8bc_and_wave9_full_report.md](records/engineering/ngcs_v4_wave8bc_and_wave9_full_report.md) — NGCS v4 Wave 8B+8C+9 全模态算法升级、实测验收与根因修复报告（`uint192_kmer`/EC 鸽巢跳过/真实 4 样本全部 `<100s`、合并伪长读假缩并贝叶斯回退、`HaplotypeBubblePhaser` 严格边界、`PolypolishLite` C++20 管道提速 44%、Hybrid 自适应双路与小质粒补救、噬菌体 `-c` 5' 峰修复与 ITR 保护，65 套 C++ 单测与全模态 12 线程验收）
- [records/engineering/ngcs_v4_wave10_full_audit_and_upgrade_report.md](records/engineering/ngcs_v4_wave10_full_audit_and_upgrade_report.md) — NGCS v4 Wave 10 全模态拼接算法深度审查、根因修复与实测报告（无损双视图 `ReadPathStore`、`max_dsum_cap = max_frag_cap + ol` 量纲修复、IIA 成对判别与共享目标距离 LLR、死端半锚定配对、多拷贝内部弦分类与短重叠接缝双向对称复核、`PolypolishLite` 环垫片单轮收敛提速 50.3%、Hybrid 右锚裁切与自适应策略升级，70 套 C++ 单测与 12 线程 0 误拼验收）
- [records/engineering/ngcs_v4_wave11_full_modal_upgrade_report.md](records/engineering/ngcs_v4_wave11_full_modal_upgrade_report.md) — NGCS v4 Wave 11 全模态拼接算法升级、实测消融与验收报告（泊松尾门控、`PolypolishLite` 第 2 轮局部增量加速 6.6x 与参考保护/缺失分母修复、Hybrid 主比对/Kirchhoff/深度兼容桥接与低-k 融合、ONT/噬菌体环化与发卡修复、传递边 `dv` 守卫噪声分布门控消融修正，76 套 C++ 单测与 12 线程全模态验收）
- [records/engineering/ngcs_v4_wave12_shortread_architecture_report.md](records/engineering/ngcs_v4_wave12_shortread_architecture_report.md) — NGCS v4 Wave 12 短读长引擎架构升级与实测验收报告（`p05` 自适应跳阶与 `k=77`/窗口守卫、低质量 1–2 bp Indel 纠错一步融入 2-bit 读池、Minimizer `m=11` 实测淘汰、真·层间死端局部延伸与 Stage 3 末端重组装闭环、整数拷贝数容量 MCMF 匹配、宏基因组双轨共识与 `strain_variants.gfa`，83 套 C++ 单测与 13 组 12 线程验收）
- [records/engineering/ngcs_wave13_modularization_and_public_truth_benchmark_report.md](records/engineering/ngcs_wave13_modularization_and_public_truth_benchmark_report.md) — NGCS Wave 13 模块化拆解、废弃原型清理、`--meta-consensus` 全链路打通与公开权威真实真值基准首次实测报告（三大 C++20 文件拆解、单模块增量 `5.49s`、83/83 绿灯、`ecoli_k12_pe100` 12 线程三家对比与 3 个弱覆盖机制缺陷确诊）
- [records/engineering/ngcs_wave14_low_coverage_rootcause_fix_report.md](records/engineering/ngcs_wave14_low_coverage_rootcause_fix_report.md) — NGCS Wave 14 弱覆盖机制根因修复与跨分布验证报告（泊松左尾单拷贝保护、mercy 低峰护栏、高 `k` 门控与物理深度换算、GFA 解剖根治 5,270 个短 TIP，87/87 绿灯，`ecoli_k12_pe100` N50 `4,675->24,121`、`GF 94.45%->97.98%`、`Mis 3->1`、`MM 5.15->1.56`）
- [records/engineering/ngcs_wave15_anchor_ec_and_spanning_bridge_report.md](records/engineering/ngcs_wave15_anchor_ec_and_spanning_bridge_report.md) — NGCS Wave 15 双向固锚纠错、跨死端读段直桥与高深度接缝防嵌合升级验证报告（Anchor-Walk EC、跨越读段/全局唯一重叠死端闭合、双侧嵌合桥清理、高深度接缝支持门控，94/94 绿灯，`ecoli_k12_pe100` 14.76s/222 contigs/N50 35.3k–37.5k/GF 98.029% 及高深度细菌/噬菌体全面净优）
- [records/engineering/ngcs_wave16_local_read_graph_and_polisher_report.md](records/engineering/ngcs_wave16_local_read_graph_and_polisher_report.md) — NGCS Wave 16 局部读段图桥接、零双重计数合并池与抛光/超级气泡升级验收报告（2-hop 会师死端桥接、`zero_dup_merged` 与 `resolvable_branches` 动态高 `k` 门控、`clip_tips` 重复锚点守卫、高 Q 原值恢复与全集多轮 `ContigPolisher`、`PeOverlapMerger` 高质相位保护与 `hh_mm>=2` 拒绝、`pop_superbubbles` 泊松左尾非单拷贝捷径判定，100/100 绿灯，`ecoli_k12_pe100` 197 contigs/N50 40.7k/MM 2.26 及高深度 4 样本回归通过）
- [records/engineering/ai_gateway_migration_and_sangon_fix_record.md](records/engineering/ai_gateway_migration_and_sangon_fix_record.md) — 统一 AI 网关迁移（替代独立 C# WebView2 桥接）与生工 16S 向检测报告流转 400 修复研发留档
- [records/engineering/automation_detection_report_and_sangon_fixes_record.md](records/engineering/automation_detection_report_and_sangon_fixes_record.md) — 自动化流水线与检测报告迭代修复留档（旧项目自愈、6×6 cm 裁切旋转选样、生工明细同步、网页版/LLM AI 全链路、协同审校修复、无菌落样本联动、提示词反口语化重构及页脚/附录分页/审核人居中/物流与样本状态迁移）
- [records/engineering/spades_v4_3_integration_and_updater_record.md](records/engineering/spades_v4_3_integration_and_updater_record.md) — SPAdes v4.3.0 拼接引擎全栈整合（NGCS/SPAdes 引擎切换、`--frugal` 等 4.3 参数、WSL 沙盒与产物规范化）与软件更新跟踪升级研发留档
- [records/engineering/ngcs_wave17_vntr_contracted_graph_and_brush_report.md](records/engineering/ngcs_wave17_vntr_contracted_graph_and_brush_report.md) — NGCS Wave 17 串联自环连通性解耦、收缩图含短环复合重复与封闭单进单出含环集群最大似然解离、环体喉道多拷贝判定、M/D/∞ 高 k 净收益门控及短毛刺阻塞根治验收报告（105/105 C++ 单测绿灯，`aer_1` 桌面端质控与原始版严格 0-N 均达 `N50 986.2k` / `max 1.82M` 反超 SPAdes 含 N 支架，`aer_6` `N50 263.8k->335.8k`，`ecoli_k12_pe100` `Contigs 197->187` / `NGA50 40.2k->44.5k`）
- [records/engineering/ngcs_wave18_low_cov_1x_graph_and_ec_report.md](records/engineering/ngcs_wave18_low_cov_1x_graph_and_ec_report.md) — NGCS Wave 18 低深度首阶 `k=21` 泊松门控保留 `1x` 全图与拓扑净化、图引导低深度读段纠错（含折叠多拷贝重复屏蔽、三窗口唯一位点校验与质量感知合并池同步刷新）、多端口含短环复合重复 1-圈有界重访与低峰单跳分叉接缝保护验收报告（108/108 C++ 单测绿灯，`ecoli_k12_pe100` 严格 0-N 达 `Contigs 187->134` / `N50 45.9k->63.9k` / `NGA50 44.5k->62.5k` / `GF 98.024%` / `Mis=1`，5 份高深度真实样本 100% 零回退）
- [records/engineering/ngcs_wave19_exspander_and_phasing_deadend_closure_report.md](records/engineering/ngcs_wave19_exspander_and_phasing_deadend_closure_report.md) — NGCS Wave 19 合并长读段 L1 节点倒排索引、2-节点串联环对称 `m=0` 与防坍塌守卫、无环复合重复部分端口解耦与克隆节点原始边界 `sub3`/`subN` 继承、及 PE 锁死链特异失相容错死端 5'-优先 Pileup 共识闭合验收报告（113/113 C++ 单测绿灯，`ecoli_k12_pe100` 严格 0-N 达 `Contigs 134->115` / `N50 63.9k->106.7k` / `NGA50 62.5k->95.4k` / `GF 98.024%` / `Mis=1` 全面反超 SPAdes v4.3.0，高深度 5 份真实样本 100% 零回退且 `aer_1` 重复解离升至 `38/53`）
- [records/engineering/ngcs_wave20_paralog_vntr_and_exspander_anchor_report.md](records/engineering/ngcs_wave20_paralog_vntr_and_exspander_anchor_report.md) — NGCS Wave 20 低拷贝真旁系重复 SNP 气泡保护、纯菌单拷贝封闭二臂结构 Indel/VNTR 质量守恒主峰收敛、无环复合重复长单拷贝同向环臂端口解离、及 ExSpander 禁用无锚定 `sub3(REPEAT, REPEAT, c)` 与上游重复节点投票污染修复验收报告（117/117 C++ 单测绿灯，严格 0-N 下 `1_asm` `46->40` contigs 全通 `NODE_7`/`NODE_26`、`43_asm` `43->41` contigs 且主干跃升 `1.75 Mb` / 全通 323 kb VNTR 主峰、`5_asm` `44->43` 零回退、`ecoli_k12_pe100` 保持 `Mis=1` 且 `MM 2.29->2.00` / `Unaligned 507->0`、`B. pertussis` 与噬菌体 0 误拼 0 错配）
- [records/engineering/frontend_component_library_refactor_record.md](records/engineering/frontend_component_library_refactor_record.md) — 前端基础组件库 (BioUI) 四层体系建设与全站队列/进度/历史侧栏/KPI/Tabs/原生弹窗全局复用重构留档

## 4. 专题排错与修复记录 (`troubleshooting/`)

- [troubleshooting/annotation_connection_fix_report.md](troubleshooting/annotation_connection_fix_report.md) — 注释流程数据库路径与引擎调度断联诊断修复报告
- [troubleshooting/annotation_cancel_immediate_fix.md](troubleshooting/annotation_cancel_immediate_fix.md) — 基因组注释任务中途停止/取消无法立即终止根因分析与全链路修复记录（v2.7.189）
- [troubleshooting/annotation_hypothetical_category_fix.md](troubleshooting/annotation_hypothetical_category_fix.md) — 注释假定蛋白分类补齐修复记录
- [troubleshooting/ci_ruff_and_electron_dev_runner_fix_record.md](troubleshooting/ci_ruff_and_electron_dev_runner_fix_record.md) — CI Ruff 规则与 Electron dev-runner 启动修复记录
- [troubleshooting/cross_device_sync_and_venv_abi_fix_record.md](troubleshooting/cross_device_sync_and_venv_abi_fix_record.md) — 跨设备启动 .venv ABI 自愈、WSL 误报及腾讯文档懒加载重扫修复记录
- [troubleshooting/git_updater_conflict_recovery_fix_record.md](troubleshooting/git_updater_conflict_recovery_fix_record.md) — Git 自动更新冲突恢复机制修复记录
- [troubleshooting/ngcs_path_py311_and_config_fix_record.md](troubleshooting/ngcs_path_py311_and_config_fix_record.md) — NGCS Python 3.11 路径解析与配置兼容修复记录
- [troubleshooting/phage_structure_cross_device_bugfix_record.md](troubleshooting/phage_structure_cross_device_bugfix_record.md) — 噬菌体结构跨设备路径与显卡降级修复记录
- [troubleshooting/phold_gpu_and_radmin_duplex_bypass_record.md](troubleshooting/phold_gpu_and_radmin_duplex_bypass_record.md) — Phold GPU 加速与 Radmin 双工旁路排错记录
- [troubleshooting/phold_gpu_local_and_remote_fix_record.md](troubleshooting/phold_gpu_local_and_remote_fix_record.md) — Phold 本地与远端 GPU 环境诊断修复记录
- [troubleshooting/phylo_delete_500_and_cors_fix_record.md](troubleshooting/phylo_delete_500_and_cors_fix_record.md) — 系统发育树删除 500 异常与 CORS 跨域修复记录
- [troubleshooting/radmin_clash_bypass_and_ptf_sync_record.md](troubleshooting/radmin_clash_bypass_and_ptf_sync_record.md) — 代理规则旁路与 PhageTailFinder 同步记录
- [troubleshooting/remote_annotation_and_inphared_fix_record.md](troubleshooting/remote_annotation_and_inphared_fix_record.md) — 远端注释调度与 INPHARED 库兼容修复记录
- [troubleshooting/remote_executor_and_workspace_inspector_record.md](troubleshooting/remote_executor_and_workspace_inspector_record.md) — 远端执行器与工作区检查器排错记录
- [troubleshooting/remote_log_diagnostics_and_fixes_record.md](troubleshooting/remote_log_diagnostics_and_fixes_record.md) — 远端运行日志诊断与批量修复记录
- [troubleshooting/system_monitor_metrics_fix_record.md](troubleshooting/system_monitor_metrics_fix_record.md) — 系统硬件监控指标采集修复记录
- [troubleshooting/electron_renderer_sandbox_low_integrity_fix.md](troubleshooting/electron_renderer_sandbox_low_integrity_fix.md) — Electron 35 渲染进程沙盒崩溃（0x80000003）与端口探测误报排查修复记录
- [troubleshooting/matching_tencent_docs_sync_fix_record.md](troubleshooting/matching_tencent_docs_sync_fix_record.md) — 腾讯文档配型谱推送核验、拉取截断与双机差异诊断修复记录
- [troubleshooting/studio_large_png_compositor_fix_record.md](troubleshooting/studio_large_png_compositor_fix_record.md) — 科研绘图工坊超大图渲染异常与合成层崩溃修复记录
- [troubleshooting/ci_114_regression_fixes_record.md](troubleshooting/ci_114_regression_fixes_record.md) — CI #114 前后端回归测试失败排查与修复记录
- [troubleshooting/assembly_duration_display_fix_record.md](troubleshooting/assembly_duration_display_fix_record.md) — 基因组拼接耗时显示异常（仅显示“完成”）全链路排查、历史自愈与格式化修复记录（v2.7.166）
- [troubleshooting/spades_glibcxx_compat_and_probe_fix_record.md](troubleshooting/spades_glibcxx_compat_and_probe_fix_record.md) — 远程主机 SPAdes v4.3.0 `GLIBCXX_3.4.31` 缺失报错根因分析、独立 GCC 运行库自包含补齐与探针/诊断修复记录（v2.7.168）

## 5. 历史专项归档 (`archive/`)

- [archive/label_display_mode_fix_report.md](archive/label_display_mode_fix_report.md) — 图谱标签显示模式修复归档报告
- [archive/node_studio_records/implementation_plan.md](archive/node_studio_records/implementation_plan.md) — Bio-Node Studio 节点工作坊实施计划（归档）
- [archive/node_studio_records/task.md](archive/node_studio_records/task.md) — Bio-Node Studio 任务清单（归档）
- [archive/node_studio_records/walkthrough.md](archive/node_studio_records/walkthrough.md) — Bio-Node Studio 阶段走查记录（归档）
