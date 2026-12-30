# -*- coding: utf-8 -*-
"""
基因组共线性分析强类型数据模型定义 (Pydantic v2)。
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

SyntenySourceKind = Literal["assembly", "annotation", "biobank", "file"]
SyntenyAlignMode = Literal["auto", "blastn", "tblastx", "protein", "hybrid"]
SyntenyComparisonScope = Literal["adjacent", "reference", "all_vs_all"]
SyntenyBlockEvent = Literal["collinear", "inversion", "translocation"]
SyntenyStrand = Literal["+", "-"]


class SyntenyGenomeSource(BaseModel):
    """单个待比对基因组的数据源描述。"""

    source_kind: SyntenySourceKind
    source_id: str = ""
    label: str = ""
    file_path: Optional[str] = None
    prefer_standardized: bool = True
    sample_id: Optional[str] = None
    sample_type: Optional[str] = None


class SyntenyRunRequest(BaseModel):
    """共线性分析提交参数契约。"""

    task_name: Optional[str] = None
    genomes: List[SyntenyGenomeSource] = Field(default_factory=list, min_length=2, max_length=20)
    reference_index: int = Field(default=0, ge=0)
    align_mode: SyntenyAlignMode = "auto"
    comparison_scope: SyntenyComparisonScope = "adjacent"
    auto_orient_and_order: bool = True
    auto_circular_shift: bool = True
    primary_only: bool = True
    predict_orf_if_missing: bool = False
    include_ani_matrix: bool = True
    min_identity: float = Field(default=70.0, ge=15.0, le=100.0)
    min_alignment_length: int = Field(default=300, ge=30, le=100000)
    min_block_length: int = Field(default=500, ge=50, le=500000)
    evalue: float = Field(default=1e-5, gt=0.0, le=10.0)
    max_gap_bp: int = Field(default=0, ge=0, le=200000)
    min_island_length: int = Field(default=1000, ge=100, le=500000)
    async_mode: bool = False


class SyntenyRenameRequest(BaseModel):
    """共线性历史任务重命名请求。"""

    task_name: str = Field(..., min_length=1, max_length=120)


class SyntenyExtractRegionRequest(BaseModel):
    """从分析结果中按坐标提取 DNA 片段的请求。"""

    genome_id: str
    contig_id: Optional[str] = None
    start: int = Field(..., ge=1)
    end: int = Field(..., ge=1)
    use_reordered: bool = True


class ContigSegment(BaseModel):
    """单个 Contig 在共线性轨道上的物理边界与重排定向状态。"""

    contig_id: str
    original_index: int = 0
    display_order: int = 0
    length: int = 0
    gc_percent: float = 0.0
    depth: float = 0.0
    is_circular: bool = False
    offset_start: int = 0
    offset_end: int = 0
    orientation: SyntenyStrand = "+"
    flipped: bool = False
    unplaced: bool = False
    circular_shift_bp: int = 0
    ref_anchor_start: Optional[int] = None
    ref_anchor_end: Optional[int] = None


class SyntenyFeature(BaseModel):
    """基因组特征条目（支持原始注释或原位 ORF 预测，坐标随 Contig 重排同步变换）。"""

    locus_tag: str = ""
    contig_id: str = ""
    start: int
    end: int
    contig_start: int = 1
    contig_end: int = 1
    strand: SyntenyStrand = "+"
    feature_type: str = "CDS"
    product: str = "hypothetical protein"
    category: str = ""
    predicted: bool = False


class SyntenyGenomeTrack(BaseModel):
    """单条基因组的标准化轨道元信息（不内联大段原始 DNA 防止结果 JSON 膨胀）。"""

    genome_id: str
    label: str
    source_kind: SyntenySourceKind
    source_id: str = ""
    sample_id: Optional[str] = None
    sample_type: Optional[str] = None
    source_path: str = ""
    total_length: int = 0
    contig_count: int = 0
    n50: int = 0
    gc_percent: float = 0.0
    has_annotation: bool = False
    orf_predicted: bool = False
    is_reference: bool = False
    contigs: List[ContigSegment] = Field(default_factory=list)
    features: List[SyntenyFeature] = Field(default_factory=list)


class SyntenyAlignmentHit(BaseModel):
    """过滤后的局部比对 HSP 命中记录（坐标均为重排后 1-based 全局与 Contig 坐标）。"""

    hit_id: str
    query_genome_id: str
    target_genome_id: str
    query_contig: str
    target_contig: str
    q_start: int
    q_end: int
    t_start: int
    t_end: int
    q_contig_start: int
    q_contig_end: int
    t_contig_start: int
    t_contig_end: int
    strand: SyntenyStrand = "+"
    identity: float
    align_length: int
    evalue: float = 0.0
    bitscore: float = 0.0
    align_type: Literal["nucleotide", "translated", "protein"] = "nucleotide"


class SyntenyBlock(BaseModel):
    """经链化合并的宏观共线性区块，带结构变异分类。"""

    block_id: str
    query_genome_id: str
    target_genome_id: str
    query_contig: str
    target_contig: str
    q_start: int
    q_end: int
    t_start: int
    t_end: int
    strand: SyntenyStrand = "+"
    event_type: SyntenyBlockEvent = "collinear"
    identity: float
    length_bp: int
    hit_count: int = 1
    is_adjacent_pair: bool = True


class SyntenyUnalignedIsland(BaseModel):
    """特异插入或缺失区段（未比对连续区间）。"""

    island_id: str
    genome_id: str
    partner_genome_id: str
    contig_id: str
    start: int
    end: int
    length_bp: int
    island_kind: Literal["unique_insertion", "missing_in_query"] = "unique_insertion"
    gc_percent: float = 0.0
    feature_count: int = 0
    feature_products: List[str] = Field(default_factory=list)


class SyntenyPairMetrics(BaseModel):
    """单对基因组之间的共线性与相似度量化统计。"""

    genome_a: str
    genome_b: str
    is_adjacent: bool = True
    block_count: int = 0
    collinear_count: int = 0
    inversion_count: int = 0
    translocation_count: int = 0
    aligned_bp_a: int = 0
    aligned_bp_b: int = 0
    coverage_a_pct: float = 0.0
    coverage_b_pct: float = 0.0
    inversion_bp: int = 0
    inversion_pct: float = 0.0
    mean_identity: float = 0.0
    ani: Optional[float] = None
    af: Optional[float] = None
    taxonomy_call: str = ""


class SyntenySummary(BaseModel):
    """任务级共线性汇总指标。"""

    genome_count: int = 0
    pair_count: int = 0
    align_mode_used: str = "blastn"
    engine_used: str = "blastn"
    total_blocks: int = 0
    collinear_blocks: int = 0
    inversion_blocks: int = 0
    translocation_blocks: int = 0
    island_count: int = 0
    mean_coverage_pct: float = 0.0
    mean_identity: float = 0.0
    reordered_contigs_count: int = 0
    flipped_contigs_count: int = 0
    circular_shifted_contigs_count: int = 0
    primary_only: bool = True
    filtered_repeat_blocks_count: int = 0
    duration_seconds: float = 0.0


class SyntenyResult(BaseModel):
    """完整持久化共线性分析结果对象。"""

    task_id: str
    task_name: str
    created_at: str
    reference_genome_id: str
    align_mode: SyntenyAlignMode = "auto"
    comparison_scope: SyntenyComparisonScope = "adjacent"
    summary: SyntenySummary = Field(default_factory=SyntenySummary)
    genomes: List[SyntenyGenomeTrack] = Field(default_factory=list)
    pair_metrics: List[SyntenyPairMetrics] = Field(default_factory=list)
    blocks: List[SyntenyBlock] = Field(default_factory=list)
    hits: List[SyntenyAlignmentHit] = Field(default_factory=list)
    islands: List[SyntenyUnalignedIsland] = Field(default_factory=list)
    ani_matrix: Dict[str, Dict[str, Optional[float]]] = Field(default_factory=dict)
    af_matrix: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    suggested_order: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
