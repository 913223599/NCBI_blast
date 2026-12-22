# -*- coding: utf-8 -*-
"""
泛基因组与多样本比较分析数据模型与类型定义 (PanGenomics Types)
"""
from typing import Dict, List, Any, Optional
from pydantic import BaseModel, Field


class SampleInputItem(BaseModel):
    """待分析样本输入定义"""
    sample_id: str
    sample_name: str
    source_type: str = "task"  # 'task' | 'external_file'
    task_id: Optional[str] = None
    file_path: Optional[str] = None
    file_type: Optional[str] = None  # 'gbk' | 'faa' | 'fasta'


class PanGenomicsRunRequest(BaseModel):
    """泛基因组分析请求参数"""
    samples: List[SampleInputItem]
    identity_threshold: float = Field(default=0.5, description="正交聚类相似度阈值 (0.3 ~ 0.95)")
    coverage_threshold: float = Field(default=0.5, description="正交聚类覆盖度阈值 (0.3 ~ 0.9)")
    threads: Optional[int] = Field(default=None, ge=1, le=64, description="并行计算线程数")
    task_name: Optional[str] = Field(default=None, description="可选分析任务名称")
    async_mode: bool = Field(default=False, description="是否异步入队后立即返回 task_id")


class PanGenomicsRenameRequest(BaseModel):
    """重命名泛基因组分析任务请求"""
    task_name: str = Field(..., min_length=1, max_length=120, description="新的分析任务名称")


class OrthologGeneItem(BaseModel):
    """正交家族中的单基因信息"""
    sample_id: str
    sample_name: str
    gene_id: str
    locus_tag: str
    product: str
    category: str
    length_aa: int
    strand: str
    start: int
    end: int
    source_engine: Optional[str] = None


class OrthologGroup(BaseModel):
    """正交同源基因家族 (Orthologous Group)"""
    group_id: str
    representative_product: str
    category: str
    sample_count: int
    total_genes: int
    cluster_type: str  # 'Core' (全共有) | 'Accessory' (部分共有) | 'Unique' (单个特有)
    samples_present: List[str]
    genes: List[OrthologGeneItem]
    presence_map: Optional[Dict[str, Optional[Dict[str, Any]]]] = Field(default_factory=dict, description="按样本 ID 映射的具体基因或 null")


class LifestyleItem(BaseModel):
    """单个样本的生活史与治疗生物安全判定结果"""
    sample_id: str
    sample_name: str
    lifestyle: str  # 'Lytic' (烈性) | 'Temperate' (温和型) | 'Uncertain' (疑似温和/待核查) | 'Unknown' (未知)
    confidence: float
    is_safe_for_therapy: bool
    integrase_count: int
    repressor_count: int
    transposase_count: int = 0
    plasmid_marker_count: int = 0
    amr_count: int = 0
    vf_count: int = 0
    safety_status: str = "safe"  # 'safe' | 'caution' | 'risk'
    risk_reasons: List[str] = Field(default_factory=list)
    markers: List[Dict[str, Any]]
    explanation: str


class TailProteinItem(BaseModel):
    """尾部受体识别蛋白"""
    sample_id: str
    sample_name: str
    gene_id: str
    locus_tag: str
    product: str
    tail_type: str  # 'Tail Fiber' | 'Tail Spike' | 'RBP' | 'Major Tail' | 'Tape Measure'
    category: str = "Tail & Host Interaction"
    length_aa: int
    sequence: str


class LysisProteinItem(BaseModel):
    """裂解系统蛋白 (含基因组物理坐标与链方向)"""
    sample_id: str
    sample_name: str
    gene_id: str
    locus_tag: str
    product: str
    lysis_role: str  # 'Endolysin' | 'Holin' | 'Spanin' | 'Antiholin'
    category: str = "Lysis"
    length_aa: int
    start: int = 0
    end: int = 0
    strand: str = "+"
    sequence: str


class PanGenomicsSummary(BaseModel):
    """泛基因组分析宏观统计与 Heaps Law 开闭判定"""
    total_samples: int
    total_genes: int
    total_clusters: int
    core_clusters_count: int
    accessory_clusters_count: int
    unique_clusters_count: int
    core_genes_count: int
    accessory_genes_count: int
    unique_genes_count: int
    heaps_law: Optional[Dict[str, Any]] = None  # { alpha, gamma, is_open, dilution_curve: [{n, pan_count, core_count}] }


class PanGenomicsResult(BaseModel):
    """泛基因组与比较分析完整结果"""
    task_id: str
    created_at: str
    summary: PanGenomicsSummary
    sample_names: Dict[str, str]  # sample_id -> sample_name
    
    # 0. 全基因组 ANI 亲缘矩阵与层次聚类树 (国际标准 OrthoANI / OrthoAAI)
    ani_matrix: Dict[str, Dict[str, Optional[float]]]
    af_matrix: Optional[Dict[str, Dict[str, float]]] = None
    ani_taxonomy_matrix: Optional[Dict[str, Dict[str, str]]] = None
    ani_metric_type: Optional[str] = "OrthoANI (DNA 1020bp RBH)"
    ani_clustering: Optional[Dict[str, Any]] = None
    
    # 1. 泛基因组聚类与存在/缺失大表
    clusters: List[OrthologGroup]
    heaps_law: Optional[Dict[str, Any]] = None
    
    # 2. 宿主识别与尾部模块 (含层次聚类与鸡尾酒配方)
    tail_proteins: List[TailProteinItem]
    tail_identity_matrix: Dict[str, Dict[str, Optional[float]]]
    tail_clustering: Optional[Dict[str, Any]] = None
    host_range_prediction: Dict[str, Any]
    
    # 3. 宿主攻防与生活史安全性
    lifestyles: List[LifestyleItem]
    arms_race_matrix: Dict[str, Dict[str, Any]]  # sample_id -> { acr_count, amr_count, vf_count, acr_list, amr_list, vf_list }
    
    # 4. 裂解系统 (含各样本真实物理构型与层次聚类)
    lysis_proteins: List[LysisProteinItem]
    lysis_identity_matrix: Dict[str, Dict[str, Optional[float]]]
    lysis_clustering: Optional[Dict[str, Any]] = None
    
    # 5. 代谢重塑与 tRNA
    amg_genes: List[Dict[str, Any]]
    trna_profiles: Dict[str, List[Dict[str, Any]]]  # sample_id -> [tRNA items]
    amg_pathway_distributions: Optional[Dict[str, Dict[str, int]]] = None
    
    # 6. 功能分类分布统计
    category_distributions: Dict[str, Dict[str, int]]  # sample_id -> { category: count }

    # 7. 规则综合评估报告
    scientific_synthesis_report: Dict[str, Any]
