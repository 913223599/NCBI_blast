# -*- coding: utf-8 -*-
"""
Phase 0 (W0.4) 高危僵尸孤岛与零引用死代码防回流守护测试。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parents[1]

RETIRED_PATHS: tuple[str, ...] = (
    "src/backend/routes/analysis.py",
    "src/backend/analysis_db.py",
    "src/analysis/manager.py",
    "src/analysis/sequence_utils.py",
    "src/analysis/ncbi_tree_tool.py",
    "src/analysis/comparison",
    "src/analysis/engines",
    "src/analysis/services",
    "src/analysis/parsers",
    "src/analysis/core",
    "src/backend/utils/assembly_queue.py",
    "src/backend/utils/sanger_processor.py",
    "src/assembly/utils/ncbi_downloader.py",
    "src/assembly/NODE",
    "src/web-next/src/views/Analysis/components/AnalysisVariantTable.vue",
)

PRESERVED_PATHS: tuple[str, ...] = (
    "src/utils/phage_dataset/ncbi_downloader.py",
    "src/backend/utils/assembly_report.py",
    "src/backend/utils/assembly_report_export.py",
    "src/backend/utils/assembly_report_template.py",
)

FORBIDDEN_REF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("src.backend.routes.analysis", re.compile(r"\bsrc\.backend\.routes\.analysis\b")),
    ("src.backend.analysis_db", re.compile(r"\bsrc\.backend\.analysis_db\b")),
    ("src.analysis.comparison", re.compile(r"\bsrc\.analysis\.comparison\b")),
    ("src.analysis.services", re.compile(r"\bsrc\.analysis\.services\b")),
    ("src.analysis.engines", re.compile(r"\bsrc\.analysis\.engines\b")),
    ("src.analysis.parsers", re.compile(r"\bsrc\.analysis\.parsers\b")),
    ("src.analysis.core", re.compile(r"\bsrc\.analysis\.core\b")),
    ("src.analysis.ncbi_tree_tool", re.compile(r"\bsrc\.analysis\.ncbi_tree_tool\b")),
    (
        "src.backend.utils.assembly_queue",
        re.compile(r"(?:\bsrc\.backend\.utils\.assembly_queue\b|\.{1,2}utils\.assembly_queue\b)"),
    ),
    ("sanger_processor", re.compile(r"\bsanger_processor\b")),
    ("src.assembly.utils.ncbi_downloader", re.compile(r"\bsrc\.assembly\.utils\.ncbi_downloader\b")),
    ("AnalysisVariantTable", re.compile(r"\bAnalysisVariantTable\b")),
    ("LocalBatchProcessor", re.compile(r"\bLocalBatchProcessor\b")),
    ("fetchAnalysisHistory", re.compile(r"\bfetchAnalysisHistory\b")),
    ("deleteAnalysisHistory", re.compile(r"\bdeleteAnalysisHistory\b")),
    ("fetchAnalysisDetail", re.compile(r"\bfetchAnalysisDetail\b")),
    ("run_comparison_pipeline", re.compile(r"\brun_comparison_pipeline\b")),
    ("get_comparison_history", re.compile(r"\bget_comparison_history\b")),
    ("delete_comparison_task", re.compile(r"\bdelete_comparison_task\b")),
    ("get_comparison_task_results", re.compile(r"\bget_comparison_task_results\b")),
)


def _iter_source_files() -> list[Path]:
    roots = (PROJECT_ROOT / "src", PROJECT_ROOT / "src" / "web-next" / "src")
    exts = {".py", ".ts", ".tsx", ".js", ".jsx", ".vue"}
    skip_dirs = {"node_modules", "dist", "__pycache__", ".git"}
    seen: set[Path] = set()
    files: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if any(part in skip_dirs for part in path.parts):
                continue
            if path.is_file() and path.suffix.lower() in exts and path not in seen:
                seen.add(path)
                files.append(path)
    return sorted(files)


def test_retired_dead_code_paths_removed() -> None:
    remaining = [rel for rel in RETIRED_PATHS if (PROJECT_ROOT / rel).exists()]
    assert not remaining, f"以下已拆除的僵尸路径仍然存在: {remaining}"

    missing_preserved = [rel for rel in PRESERVED_PATHS if not (PROJECT_ROOT / rel).exists()]
    assert not missing_preserved, f"禁止误删的关键文件缺失: {missing_preserved}"


def test_no_residual_references_to_retired_modules() -> None:
    hits: list[str] = []
    for file_path in _iter_source_files():
        rel_path = file_path.relative_to(PROJECT_ROOT).as_posix()
        text = file_path.read_text(encoding="utf-8", errors="replace")
        for label, pattern in FORBIDDEN_REF_PATTERNS:
            for line_no, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    hits.append(f"{rel_path}:{line_no} -> {label}")
    assert not hits, "发现对已拆除僵尸模块的残留引用:\n" + "\n".join(hits)


def test_api_server_excludes_retired_analysis_routes() -> None:
    from src.backend.api_server import app

    route_paths = {getattr(route, "path", "") for route in app.routes}
    forbidden_prefixes = ("/api/analysis/comparison", "/api/analysis/align")
    found = [
        path
        for path in sorted(route_paths)
        if any(path.startswith(prefix) for prefix in forbidden_prefixes)
    ]
    assert not found, f"api_server 仍包含已废弃的旧分析路由: {found}"
