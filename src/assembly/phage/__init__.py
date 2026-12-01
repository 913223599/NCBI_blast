# -*- coding: utf-8 -*-
"""
噬菌体特异基因组组装前置预处理与后置精修工具包 (W4.1)

包含：
1. preprocess: 宿主基因组读段过滤 (dehost_reads) 与超高深度流式同步下采样 (downsample_reads_if_needed)；
2. postprocess: 末端重复探测 (DTR/ITR)、读段跨接环化校验、PhageTerm 风格末端包装推断、TerL/dnaapler 起点标准化旋转导出。
"""
from .postprocess import (
    detect_dtr_itr,
    infer_packaging_strategy,
    locate_terl_start,
    reorient_genome_to_terl,
    run_phage_assembly_postprocess,
    verify_circularity_by_reads,
)
from .preprocess import dehost_reads, downsample_reads_if_needed, run_phage_preprocess

__all__ = [
    "dehost_reads",
    "downsample_reads_if_needed",
    "run_phage_preprocess",
    "detect_dtr_itr",
    "verify_circularity_by_reads",
    "infer_packaging_strategy",
    "locate_terl_start",
    "reorient_genome_to_terl",
    "run_phage_assembly_postprocess",
]
