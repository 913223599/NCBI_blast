# -*- coding: utf-8 -*-
"""批次 3 P0 回归测试：离线延迟导入（scipy/pandas/openpyxl/torch）、注释查询只读守卫、Pi 魔数清理与流式分片接入。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _import_with_blocked_modules(blocked: list[str], target_expr: str) -> subprocess.CompletedProcess:
    code = f"""
import builtins, sys
BLOCKED = set({blocked!r})
_orig_import = builtins.__import__
def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    top = name.split('.')[0]
    if top in BLOCKED:
        raise ModuleNotFoundError(f"Blocked optional dependency: {{name}}")
    return _orig_import(name, globals, locals, fromlist, level)
builtins.__import__ = _guarded_import
{target_expr}
print("IMPORT_OK")
"""
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def test_figure_studio_renderers_importable_without_scipy() -> None:
    proc = _import_with_blocked_modules(
        ["scipy"],
        "import src.figure_studio.renderers.host_matrix_renderer as h; "
        "import src.figure_studio.renderers.viridic_renderer as v; "
        "import src.backend.routes.figure_studio as r",
    )
    assert proc.returncode == 0, f"缺 scipy 导入失败:\n{proc.stderr}"
    assert "IMPORT_OK" in proc.stdout


def test_diversity_excel_exporter_importable_without_pandas_openpyxl() -> None:
    proc = _import_with_blocked_modules(
        ["pandas", "openpyxl"],
        "import src.backend.services.diversity_excel_exporter as exp",
    )
    assert proc.returncode == 0, f"缺 pandas/openpyxl 导入失败:\n{proc.stderr}"
    assert "IMPORT_OK" in proc.stdout


def test_phage_modules_importable_without_torch() -> None:
    proc = _import_with_blocked_modules(
        ["torch"],
        "from src.phage_discovery.data.functional_partitions import FUNCTIONAL_PARTITION_NAMES, NUM_FUNC_PARTITIONS; "
        "assert NUM_FUNC_PARTITIONS == len(FUNCTIONAL_PARTITION_NAMES); "
        "from src.analysis.phage_structure.ai_morphotype_model import MORPH_CLASSES, encode_fine_role_targets; "
        "assert len(MORPH_CLASSES) == 4",
    )
    assert proc.returncode == 0, f"缺 torch 导入失败:\n{proc.stderr}"
    assert "IMPORT_OK" in proc.stdout


def test_annotation_get_task_result_does_not_overwrite_non_completed_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.analysis.annotation import manager as ann_mgr_mod

    task_id = "ANNO_RUNNING_GUARD"
    work_dir = tmp_path / task_id
    work_dir.mkdir(parents=True)
    (work_dir / "features.json").write_text(
        json.dumps([{"feature_type": "CDS", "product": "tail fiber protein", "category": "Tail"}]),
        encoding="utf-8",
    )

    mark_calls: list[str] = []

    class FakeDB:
        def get_task(self, tid: str):
            return {
                "task_id": tid,
                "status": "running",
                "summary": {"total_cds": 1},
                "files": {},
            }

        def mark_completed(self, **kwargs):
            mark_calls.append(kwargs["task_id"])

    monkeypatch.setattr(ann_mgr_mod, "annotation_db", FakeDB())

    mgr = object.__new__(ann_mgr_mod.AnnotationManager)
    mgr.results_dir = tmp_path

    res = mgr.get_task_result(task_id)
    assert res is not None
    assert res["status"] == "running"
    assert mark_calls == [], "只读查询不得将非 completed 任务静默回写为 completed"


def test_diversity_renderer_unaligned_pi_returns_nan_when_no_hit() -> None:
    from src.figure_studio.renderers.diversity_renderer import _compute_window_pi_unaligned

    ref_seq = "A" * 120
    other_seq = "C" * 120  # 完全无 k-mer 命中
    _, pi_vals = _compute_window_pi_unaligned(ref_seq, [other_seq], win=40, step=40)
    assert len(pi_vals) > 0
    assert np.all(np.isnan(pi_vals)), f"无同源命中时应返回 NaN 缺测标记，而非伪造魔数: {pi_vals}"


def test_phage_finder_streaming_threshold_helper() -> None:
    from src.analysis.phage_finder.manager import STREAMING_BP_THRESHOLD, should_use_streaming_scan

    assert STREAMING_BP_THRESHOLD == 10_000_000
    assert should_use_streaming_scan(total_bp=5_000_000, has_source_fasta=True) is False
    assert should_use_streaming_scan(total_bp=12_000_000, has_source_fasta=True) is True
    assert should_use_streaming_scan(total_bp=12_000_000, has_source_fasta=False) is False
