# -*- coding: utf-8 -*-
"""
NCBI Bio-Station 公共生信运行时底座 (src.core.bio_runtime)

下沉至 core 层的无状态生信运行时原语，供 analysis / phylo / phage_discovery / backend
统一复用，严禁依赖任何上层业务包。
"""
from __future__ import annotations

from . import gpu_lease
from .blast_runner import prepare_short_db_target, run_blast_cli
from .process_control import (
    CancellationToken,
    TaskCancelledError,
    build_wsl_setsid_exec,
    create_wsl_pgid_tempfile,
    kill_windows_process_tree,
    kill_wsl_process_group,
    run_cancellable_subprocess,
)
from .category_classifier import (
    CATEGORY_RULES,
    EXPLICIT_NOTE_CATEGORY_MAP,
    GENERIC_HYPOTHETICAL_PATTERNS,
    UNANNOTATED_PATTERNS,
    clean_product_text,
    infer_category,
    is_generic_hypothetical,
    is_unannotated,
)
from .ictv_thresholds import (
    ICTV_GENUS_AMBIGUOUS_MARGIN,
    ICTV_GENUS_ANI_THRESHOLD,
    ICTV_MOSAIC_ALIGNED_ANI,
    ICTV_MOSAIC_MIN_AF,
    ICTV_SPECIES_ANI_THRESHOLD,
    ORTHO_AAI_GENUS_AF,
    ORTHO_AAI_GENUS_THRESHOLD,
    ORTHO_AAI_SPECIES_AF,
    ORTHO_ANI_GENUS_AF,
    ORTHO_ANI_SPECIES_AF,
    classify_ictv_threshold,
    classify_ortho_pair,
)
from .phold_adapter import (
    HOST_ADVERSARIAL_SOURCES,
    build_phold_proteins_compare_cmd,
    build_phold_proteins_predict_cmd,
    check_phold_db_ready,
    classify_phold_source_type,
    parse_phold_predictions_text,
    parse_phold_predictions_tsv,
    release_gpu_memory,
)
from .phrog_catalog import (
    CorePhrogCatalog,
    clear_core_phrog_catalog_cache,
    get_core_phrog_catalog,
    normalize_phrog_key,
)
from .upgma import (
    GPU_TREE_MIN_FREE_VRAM_MB,
    GPU_TREE_MIN_TAXA,
    should_use_cuda_for_upgma,
    upgma_cluster_from_distance,
    upgma_cluster_from_similarity,
)
from .wsl_paths import (
    DEFAULT_PROJECT_ROOT,
    WSL_PROJECT_LINK_PATH,
    WSL_SCRATCH_BASE,
    build_wsl_scratch_dir,
    reset_wsl_distro_cache,
    to_wsl_path,
    wsl_get_best_distro,
    wsl_is_available,
)

__all__ = [
    "CATEGORY_RULES",
    "CancellationToken",
    "CorePhrogCatalog",
    "DEFAULT_PROJECT_ROOT",
    "EXPLICIT_NOTE_CATEGORY_MAP",
    "GENERIC_HYPOTHETICAL_PATTERNS",
    "GPU_TREE_MIN_FREE_VRAM_MB",
    "GPU_TREE_MIN_TAXA",
    "HOST_ADVERSARIAL_SOURCES",
    "ICTV_GENUS_AMBIGUOUS_MARGIN",
    "ICTV_GENUS_ANI_THRESHOLD",
    "ICTV_MOSAIC_ALIGNED_ANI",
    "ICTV_MOSAIC_MIN_AF",
    "ICTV_SPECIES_ANI_THRESHOLD",
    "ORTHO_AAI_GENUS_AF",
    "ORTHO_AAI_GENUS_THRESHOLD",
    "ORTHO_AAI_SPECIES_AF",
    "ORTHO_ANI_GENUS_AF",
    "ORTHO_ANI_SPECIES_AF",
    "TaskCancelledError",
    "UNANNOTATED_PATTERNS",
    "WSL_PROJECT_LINK_PATH",
    "WSL_SCRATCH_BASE",
    "build_phold_proteins_compare_cmd",
    "build_phold_proteins_predict_cmd",
    "build_wsl_scratch_dir",
    "build_wsl_setsid_exec",
    "check_phold_db_ready",
    "classify_ictv_threshold",
    "classify_ortho_pair",
    "classify_phold_source_type",
    "clean_product_text",
    "clear_core_phrog_catalog_cache",
    "create_wsl_pgid_tempfile",
    "get_core_phrog_catalog",
    "gpu_lease",
    "infer_category",
    "is_generic_hypothetical",
    "is_unannotated",
    "kill_windows_process_tree",
    "kill_wsl_process_group",
    "normalize_phrog_key",
    "parse_phold_predictions_text",
    "parse_phold_predictions_tsv",
    "prepare_short_db_target",
    "release_gpu_memory",
    "reset_wsl_distro_cache",
    "run_blast_cli",
    "run_cancellable_subprocess",
    "should_use_cuda_for_upgma",
    "to_wsl_path",
    "upgma_cluster_from_distance",
    "upgma_cluster_from_similarity",
    "wsl_get_best_distro",
    "wsl_is_available",
]
