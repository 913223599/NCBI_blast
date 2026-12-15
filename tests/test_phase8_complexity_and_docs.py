"""批次 8：C901 临界函数拆解回归测试与脚本规范文档核验。"""

from __future__ import annotations

import ast
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _calc_mccabe(node: ast.AST) -> int:
    """近似 McCabe 圈复杂度计算，用于防回归。"""
    complexity = 1
    for child in ast.walk(node):
        if isinstance(
            child,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.ExceptHandler,
                ast.With,
                ast.AsyncWith,
                ast.IfExp,
                ast.comprehension,
            ),
        ):
            complexity += 1
        elif isinstance(child, ast.BoolOp):
            complexity += len(child.values) - 1
    return complexity


def _get_func_complexity(rel_path: str, func_name: str) -> int:
    src = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            return _calc_mccabe(node)
    raise AssertionError(f"未在 {rel_path} 找到函数 {func_name}")


@pytest.mark.parametrize(
    "rel_path,func_name",
    [
        ("src/assembly/utils/contig_depth.py", "_estimate_depths_kmer"),
        ("src/backend/utils/git_updater.py", "pull_remote_update"),
        ("src/blast/executor.py", "execute_blast_search"),
        ("src/figure_studio/renderers/viridic_renderer.py", "_plot_newick_on_axis"),
        ("src/phage_discovery/data/functional_partitions.py", "build_window_and_orf_functional_targets"),
        ("src/phage_discovery/student/v4_arch.py", "build_distilled_student_v4"),
        ("src/phylo/engines/ani/viridic_ani.py", "compute_matrix_from_fastas"),
    ],
)
def test_refactored_functions_complexity_below_threshold(rel_path: str, func_name: str):
    """7 个原 C901=25 临界函数拆解后圈复杂度均须显著低于 20。"""
    cc = _get_func_complexity(rel_path, func_name)
    assert cc <= 18, f"{rel_path}:{func_name} 圈复杂度仍偏高: {cc}"


def test_estimate_depths_kmer_behavior(tmp_path: Path):
    from src.assembly.utils.contig_depth import _estimate_depths_kmer

    seq_a = "ACGTACGTACGTACGTACGTA" * 4  # 84 bp
    seq_b = "TGCATGCATGCATGCATGCAT" * 4  # 84 bp
    r1 = tmp_path / "reads_R1.fastq"
    # seq_a 出现 6 次，seq_b 出现 2 次
    lines: list[str] = []
    for idx in range(6):
        lines.extend([f"@a{idx}", seq_a, "+", "I" * len(seq_a)])
    for idx in range(2):
        lines.extend([f"@b{idx}", seq_b, "+", "I" * len(seq_b)])
    r1.write_text("\n".join(lines) + "\n", encoding="utf-8")

    depths, method = _estimate_depths_kmer([("contig_a", seq_a), ("contig_b", seq_b)], r1, None, None)
    assert method == "kmer_estimated"
    assert depths["contig_a"] > depths["contig_b"] > 0.0


def test_git_updater_pull_handles_non_repo_and_conflicts(tmp_path: Path):
    from src.backend.utils import git_updater

    with patch.object(git_updater, "get_git_info", return_value={"is_git_repo": False, "error": "not repo"}):
        res = git_updater.pull_remote_update(project_root=tmp_path)
    assert res["success"] is False
    assert "not repo" in res["message"]

    with patch.object(
        git_updater,
        "get_git_info",
        return_value={
            "is_git_repo": True,
            "branch": "main",
            "has_conflicts": True,
            "conflict_files": ["a.py"],
            "in_progress_op": "rebase",
        },
    ):
        res2 = git_updater.pull_remote_update(project_root=tmp_path, resolve_conflicts=False)
    assert res2["success"] is False
    assert res2["has_conflicts"] is True
    assert res2["conflict_files"] == ["a.py"]


def test_blast_executor_online_fallback_params():
    from src.blast.executor import BlastExecutor

    executor = BlastExecutor()
    captured: dict = {}

    def _fake_qblast(**kwargs):
        captured.update(kwargs)
        return io.StringIO("<BlastOutput/>")

    with (
        patch("src.blast.executor.delay_before_request", return_value=None),
        patch("src.blast.executor.NCBIWWW.qblast", side_effect=_fake_qblast),
        patch("src.core.service_registry.get_bio_db_manager", return_value=None),
    ):
        handle = executor.execute_blast_search(
            "ACGTACGTACGTACGTACGT",
            program="blastn",
            database="nt",
            hitlist_size=10,
            gap_open=5,
            gap_extend=2,
            filter=True,
        )
    assert handle.read() == "<BlastOutput/>"
    assert captured["megablast"] == "on"
    assert captured["gapcosts"] == "5 2"
    assert captured["filter"] == "L"
    assert captured["hitlist_size"] == 10


def test_viridic_plot_newick_on_axis_supports_branch_and_topo():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from src.figure_studio.renderers.viridic_renderer import _plot_newick_on_axis

    leaf_a = SimpleNamespace(name="A", is_leaf=True, length=0.2, children=[])
    leaf_b = SimpleNamespace(name="B", is_leaf=True, length=0.4, children=[])
    root_len = SimpleNamespace(name="", is_leaf=False, length=0.0, children=[leaf_a, leaf_b])

    fig, ax = plt.subplots()
    try:
        _plot_newick_on_axis(ax, root_len, ["A", "B"], "#0f766e")
        assert len(ax.lines) >= 3
    finally:
        plt.close(fig)

    leaf_c = SimpleNamespace(name="A", is_leaf=True, length=0.0, children=[])
    leaf_d = SimpleNamespace(name="B", is_leaf=True, length=0.0, children=[])
    root_topo = SimpleNamespace(name="", is_leaf=False, length=0.0, children=[leaf_c, leaf_d])
    fig2, ax2 = plt.subplots()
    try:
        _plot_newick_on_axis(ax2, root_topo, ["A", "B"], "#0f766e")
        assert len(ax2.lines) >= 3
    finally:
        plt.close(fig2)


def test_build_window_and_orf_functional_targets_binding_and_cleaning():
    from src.phage_discovery.data.functional_partitions import (
        NUM_FUNC_PARTITIONS,
        build_window_and_orf_functional_targets,
    )

    fvec0 = np.zeros(NUM_FUNC_PARTITIONS, dtype=np.float32)
    fvec0[0] = 1.0  # 核心结构 P0
    fvec1 = np.zeros(NUM_FUNC_PARTITIONS, dtype=np.float32)
    fvec1[1] = 1.0  # 核心结构 P1

    orf_tokens = np.zeros((1, 4, 8), dtype=np.float32)
    # 槽位 0: [0.1, 0.3], strand +1
    orf_tokens[0, 0, 1] = 1.0
    orf_tokens[0, 0, 6] = 0.1
    orf_tokens[0, 0, 7] = 0.3
    # 槽位 1: [0.4, 0.6], strand +1
    orf_tokens[0, 1, 1] = 1.0
    orf_tokens[0, 1, 6] = 0.4
    orf_tokens[0, 1, 7] = 0.6

    annotated = {
        "c1": [
            (100, 300, 1, {"is_phage_ortholog": True, "is_func_known": True, "func_vec": fvec0}),
            (400, 600, 1, {"is_phage_ortholog": True, "is_func_known": True, "func_vec": fvec1}),
        ]
    }
    out = build_window_and_orf_functional_targets(
        contig_ids=np.array(["c1"]),
        starts=np.array([0]),
        ends=np.array([1000]),
        labels=np.array([0], dtype=np.int8),
        orf_tokens=orf_tokens,
        orf_counts=np.array([2], dtype=np.int32),
        contig_annotated_orfs=annotated,
    )
    assert out["orf_phage_targets"][0, 0] == pytest.approx(1.0)
    assert out["orf_phage_targets"][0, 1] == pytest.approx(1.0)
    # 2 个核心结构模块共现于标为 0 的负样本，应清洗为 -1
    assert int(out["clean_labels"][0]) == -1


def test_scripts_readme_uses_core_resource_guard():
    text = (PROJECT_ROOT / "scripts" / "README.md").read_text(encoding="utf-8")
    assert "src.utils.resource_guard" not in text
    assert "src.core.resource_guard" in text
