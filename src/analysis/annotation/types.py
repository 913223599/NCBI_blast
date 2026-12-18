# -*- coding: utf-8 -*-
"""
功能注释数据模型定义
"""
from typing import Any, List, Dict, Optional
from pydantic import BaseModel, Field


class ContigMetaItem(BaseModel):
    """单条 Contig/Scaffold 序列元数据"""
    id: str
    description: str = ""
    length_bp: int
    gc_content: float
    selected: bool = True


class FastaInspectRequest(BaseModel):
    """FASTA 快速预检查请求"""
    fasta_path: Optional[str] = None
    fasta_content: Optional[str] = None


class FastaInspectResponse(BaseModel):
    """FASTA 快速预检查响应"""
    success: bool = True
    num_contigs: int = 0
    total_length: int = 0
    gc_content: float = 0.0
    contigs: List[ContigMetaItem] = []


class AnnotationRunRequest(BaseModel):
    """注释任务运行请求参数"""
    task_name: Optional[str] = Field(default="Annotation_Task", description="任务名称")
    sample_type: str = Field(default="BACTERIA", description="样本类型: BACTERIA, PHAGE, VIRUS, GENERAL")
    engine: str = Field(default="auto", description="主注释引擎: auto, prokka, pharokka, prodigal, builtin, phold")
    fasta_path: Optional[str] = Field(default=None, description="服务器本地 FASTA 文件路径")
    fasta_content: Optional[str] = Field(default=None, description="直接提交的 FASTA 序列文本")
    prefix: Optional[str] = Field(default="ANNO", description="基因位点前缀 (Locus Tag Prefix)")
    genetic_code: int = Field(default=11, description="翻译遗传密码子代号 (标准=1, 细菌/古菌/质粒=11, 支原体=4)")
    min_contig_len: int = Field(default=200, description="过滤序列的最小长度阈值 (bp)")
    threads: Optional[int] = Field(default=None, description="并行线程数 (默认自适应保留核心)")
    selected_contigs: Optional[List[str]] = Field(default=None, description="选定需要分析的 Contig ID 列表，留空表示全部分析")
    enable_waterfall: bool = Field(default=True, description="是否启用多引擎流式级联互补")
    enable_homology: bool = Field(default=True, description="是否启用权威同源打捞")
    enable_phold: bool = Field(default=True, description="是否启用 3D 空间结构感知增强")
    enable_safety_audit: bool = Field(default=True, description="是否启用生物安全性审计")
    enable_checkv: bool = Field(default=True, description="是否对噬菌体/病毒样本启用 CheckV 质量与污染评估")
    enable_defense_scan: bool = Field(default=True, description="是否启用本地 DefenseFinder/dbAPIS 抗防御与宿主免疫扫描")
    auto_select_genetic_code: bool = Field(default=False, description="是否自动评估 11/4/15 遗传密码子表")
    enable_dnaapler: bool = Field(default=False, description="Pharokka 模式下是否启用 dnaapler 重排环状起点")


class FeatureItem(BaseModel):
    """单个基因组特征条目"""
    id: str
    locus_tag: str
    feature_type: str  # CDS, tRNA, rRNA, tmRNA, CRISPR, misc_feature
    contig_id: Optional[str] = None  # 所属 Contig/Scaffold 序列标识
    start: int
    end: int
    strand: str  # "+" or "-"
    length_bp: int
    gene_name: Optional[str] = None
    product: str = "hypothetical protein"
    protein_id: Optional[str] = None
    protein_length_aa: Optional[int] = None
    molecular_weight_kda: Optional[float] = None
    translation: Optional[str] = None
    nucleotide_seq: Optional[str] = None
    ec_number: Optional[str] = None
    cog: Optional[str] = None
    category: Optional[str] = None  # 功能分类大类: 结构蛋白, 复制与修饰, 包装, 裂解, 代谢, 假定蛋白等
    phrog: Optional[str] = None  # PHROG 噬菌体同源群编号 (如 "19")
    function: Optional[str] = None  # 原生标准功能分类 (如 "DNA, RNA and nucleotide metabolism")
    score: Optional[str] = None  # 预测得分
    inference: Optional[str] = None  # 推断依据/算法来源
    transl_table: Optional[str] = None  # 翻译密码子代号
    extra_qualifiers: Dict[str, List[str]] = Field(default_factory=dict)  # 其他保留的原生 GenBank qualifier
    source_engine: Optional[str] = None  # 首次提供/更新该特征的引擎
    evidence_sources: List[str] = Field(default_factory=list)  # 证据链来源列表
    is_rbp: bool = False  # 是否经 PhaRBP 参考库同源匹配判定为候选受体结合蛋白
    rbp_info: Optional[Dict[str, Any]] = None  # PhaRBP 同源匹配明细 (target_id/asset_id/identity/evalue/plddt_mean)
    notes: Optional[str] = None


class AnnotationSummary(BaseModel):
    """注释结果统计摘要"""
    total_length: int = 0
    num_contigs: int = 0
    gc_content: float = 0.0
    cds_count: int = 0
    trna_count: int = 0
    rrna_count: int = 0
    tmrna_count: int = 0
    crispr_count: int = 0
    other_count: int = 0
    total_features: int = 0
    annotated_count: int = 0
    hypothetical_count: int = 0
    rbp_count: int = 0
    coding_density_pct: float = 0.0
    avg_gene_length: float = 0.0
    engine_contributions: Dict[str, int] = Field(default_factory=dict)
    category_distribution: Dict[str, int] = Field(default_factory=dict)
    actual_primary_engine: Optional[str] = None
    genetic_code_used: int = 11
    genetic_code_auto_selected: bool = False
    lifestyle: Optional[str] = None
    lifestyle_confidence: Optional[float] = None
    is_safe_for_therapy: Optional[bool] = None
    safety_status: Optional[str] = None
    checkv_quality: Optional[str] = None
    checkv_completeness: Optional[float] = None
    checkv_contamination: Optional[float] = None
    closest_phages: List[Dict[str, Any]] = Field(default_factory=list)
    degraded: bool = False
    degradation_reasons: List[str] = Field(default_factory=list)
    pipeline_diagnostics: List[Dict[str, Any]] = Field(default_factory=list)


class SafetyHitItem(BaseModel):
    """单个安全命中条目 (AMR/毒力因子/Anti-CRISPR)"""
    cds_id: str
    target_id: str
    identity: float
    evalue: str
    bitscore: float
    align_len: Optional[int] = None
    query_coverage: Optional[float] = None
    subject_coverage: Optional[float] = None
    confidence_tier: Optional[str] = None
    description: Optional[str] = None
    source: Optional[str] = None


class SafetyAuditResult(BaseModel):
    """全套生物安全性审计结果"""
    safety_passed: bool = True
    anti_crispr_status: str = "Not Detected"
    risk_warnings: List[str] = Field(default_factory=list)
    amr_genes: List[SafetyHitItem] = Field(default_factory=list)
    virulent_factors: List[SafetyHitItem] = Field(default_factory=list)
    anti_crispr_genes: List[SafetyHitItem] = Field(default_factory=list)
    anti_defense_systems: List[Dict[str, Any]] = Field(default_factory=list)
    host_defense_hits: List[Dict[str, Any]] = Field(default_factory=list)
    borderline_hits: List[SafetyHitItem] = Field(default_factory=list)
    lifestyle_assessment: Optional[Dict[str, Any]] = None
    defense_scan_status: Optional[str] = None


class AnnotationTaskRecord(BaseModel):
    """注释任务持久化记录"""
    task_id: str
    task_name: str
    sample_type: str
    engine: str
    status: str  # pending, running, completed, failed, cancelled
    progress: int = 0
    current_step: str = ""
    error_msg: Optional[str] = None
    created_at: str
    updated_at: str
    summary: Optional[AnnotationSummary] = None
    files: Dict[str, str] = Field(default_factory=dict)
    safety_audit: Optional[SafetyAuditResult] = None
    checkv_quality: Optional[str] = None
