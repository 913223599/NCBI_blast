# -*- coding: utf-8 -*-
"""
NGCS 内置化迁移与核心算法回归测试套件（离线 CI 兼容）。

覆盖范围：
1. 内置 CLI/原生内核路径解析优先级与 PYTHONPATH 注入；
2. edlib_compat 缺失 C 扩展时使用真实 Biopython 回退，禁止假返回 0 距离；
3. 9 项 P0/P1 核心正确性回归：
   - 高 GC/AT 真实序列防误删与极端滑移假象收敛
   - 4,500 bp 带 3% 误差重叠准确返回 EXTEND
   - 低覆盖幽灵片段隔离与宏基因组低丰度分子保护
   - fastp_qc 任务隔离临时目录与无共享固定软链
   - SpectralScaffolder 第 4 分支返回 'HEAD'
   - pipeline_hybrid 3-unitig 闭环拼接与 5'+3' 双向延伸
   - NGCSSrAssembler 缺失原生内核时平滑回退纯 Python 引擎
   - 同聚物双链一致证据校准（无支持位点不改）
   - pipeline / bidirected 安全导入且无未迁入模块引用
"""
from __future__ import annotations

import ast
import random
from pathlib import Path
from typing import Dict, List, Tuple
from unittest.mock import MagicMock, patch

import pytest

from src.assembly.ngcs.consensus.hierarchical_polisher import _calibrate_homopolymers_from_sam_stream
from src.assembly.ngcs.consensus.post_processor import AssemblyPostProcessor
from src.assembly.ngcs.qc.fastp_qc import FastpQCFilter
from src.assembly.ngcs.spectral.backbone import check_overlap_fast, reverse_complement
from src.assembly.ngcs.spectral.scaffolder import SpectralScaffolder
from src.assembly.ngcs.utils.edlib_compat import _PairwiseAlignerFallback
from src.assembly.steps.assembler import AssemblerStep
from src.assembly.utils import path_resolver

pytestmark = pytest.mark.offline


def _make_seq(length: int, seed: int, weights: Tuple[float, float, float, float] = (0.25, 0.25, 0.25, 0.25)) -> str:
    rng = random.Random(seed)
    return "".join(rng.choices(["A", "C", "G", "T"], weights=weights, k=length))


def _mutate_seq(seq: str, error_rate: float, seed: int) -> str:
    rng = random.Random(seed)
    alt = {"A": "CGT", "C": "AGT", "G": "ACT", "T": "ACG"}
    chars = list(seq)
    for idx in range(len(chars)):
        if rng.random() < error_rate:
            chars[idx] = rng.choice(alt[chars[idx]])
    return "".join(chars)


def _write_pe_synthetic(fq1: Path, fq2: Path, genome: str, read_len: int = 120, step: int = 20, insert_size: int = 300) -> None:
    lines1: List[str] = []
    lines2: List[str] = []
    g_len = len(genome)
    idx = 0
    for start in range(0, max(1, g_len - insert_size + 1), step):
        r1 = genome[start : start + read_len]
        r2_fwd = genome[start + insert_size - read_len : start + insert_size]
        if len(r1) < read_len or len(r2_fwd) < read_len:
            continue
        r2 = reverse_complement(r2_fwd)
        q = "I" * read_len
        lines1.append(f"@p{idx}/1\n{r1}\n+\n{q}\n")
        lines2.append(f"@p{idx}/2\n{r2}\n+\n{q}\n")
        idx += 1
    fq1.write_text("".join(lines1), encoding="utf-8")
    fq2.write_text("".join(lines2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 内置路由优先级与环境变量
# ---------------------------------------------------------------------------

def test_builtin_ngcs_cli_routing_and_pythonpath(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NGCS_ROOT", raising=False)
    monkeypatch.delenv("NGCS_CLI_PATH", raising=False)
    monkeypatch.delenv("NGCS_NATIVE_BIN", raising=False)

    with patch.object(path_resolver, "_load_ngcs_config_entries", return_value=([], [])):
        cli_path = path_resolver.resolve_ngcs_cli()
        assert cli_path == path_resolver.BUILTIN_NGCS_CLI.resolve()
        assert path_resolver.is_builtin_ngcs_cli(cli_path) is True

        env = AssemblerStep._build_ngcs_env(cli_path)
        py_path_entries = env["PYTHONPATH"].split(path_resolver.os.pathsep)
        assert Path(py_path_entries[0]).resolve() == path_resolver.PROJECT_ROOT.resolve()


def test_resolve_ngcs_native_binary_priority(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_bin = tmp_path / "custom_ngcs_cxx_engine"
    env_bin.write_text("stub", encoding="utf-8")
    monkeypatch.setenv("NGCS_NATIVE_BIN", str(env_bin))
    assert path_resolver.resolve_ngcs_native_binary("ngcs_cxx_engine") == env_bin.resolve()

    monkeypatch.delenv("NGCS_NATIVE_BIN", raising=False)
    runtime_dir = tmp_path / "runtime_ngcs"
    runtime_dir.mkdir()
    runtime_bin = runtime_dir / "ngcs_cxx_engine"
    runtime_bin.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(path_resolver, "NGCS_NATIVE_RUNTIME_DIR", runtime_dir)
    assert path_resolver.resolve_ngcs_native_binary("ngcs_cxx_engine") == runtime_bin.resolve()


# ---------------------------------------------------------------------------
# 2. edlib_compat 真实回退（禁止假 0 距离）
# ---------------------------------------------------------------------------

def test_edlib_fallback_never_returns_fake_zero_distance() -> None:
    fb = _PairwiseAlignerFallback()
    res = fb.align("ACGTACGT", "TTTTTTTT", mode="NW", task="distance")
    assert res["editDistance"] > 0

    bounded = fb.align("ACGTACGT", "TTTTTTTT", mode="NW", task="distance", k=1)
    assert bounded["editDistance"] == -1


# ---------------------------------------------------------------------------
# 3. 9 项 P0/P1 核心回归
# ---------------------------------------------------------------------------

def test_p0_scrub_preserves_high_gc_and_at_and_shrinks_extreme_homopolymer() -> None:
    high_gc = _make_seq(2000, seed=11, weights=(0.125, 0.375, 0.375, 0.125))
    high_at = _make_seq(2000, seed=22, weights=(0.375, 0.125, 0.125, 0.375))
    # 确保测试序列不含极端 >= 50bp 单碱基均聚物
    assert "G" * 50 not in high_gc and "C" * 50 not in high_gc
    assert AssemblyPostProcessor.scrub_internal_repeat_artifacts(high_gc) == high_gc
    assert AssemblyPostProcessor.scrub_internal_repeat_artifacts(high_at) == high_at

    flank_l = _make_seq(120, seed=33)
    flank_r = _make_seq(120, seed=44)
    artifact = flank_l + ("A" * 60) + flank_r
    cleaned = AssemblyPostProcessor.scrub_internal_repeat_artifacts(artifact)
    assert len(cleaned) < len(artifact)
    assert cleaned == flank_l + ("A" * 5) + flank_r


def test_p0_check_overlap_fast_detects_4500bp_noisy_overlap() -> None:
    prefix_a = _make_seq(1500, seed=101)
    shared = _make_seq(4500, seed=102)
    suffix_b = _make_seq(1200, seed=103)
    tail_buf = prefix_a + shared
    cand_seq = _mutate_seq(shared, error_rate=0.03, seed=104) + suffix_b

    action, is_rc, ext, ovlp, err_rate = check_overlap_fast(tail_buf, cand_seq, min_ovlp=80, max_error=0.22)
    assert action == "EXTEND"
    assert is_rc is False
    assert ovlp >= 4200
    assert err_rate <= 0.08
    assert ext == suffix_b


def test_p0_coverage_filter_isolate_vs_metagenome() -> None:
    seq_main = _make_seq(5000, seed=201)
    seq_ghost = _make_seq(2000, seed=202)
    seq_minor = _make_seq(3000, seed=203)
    contigs = [
        ("main", seq_main, True),
        ("ghost", seq_ghost, False),
        ("low_circ", seq_minor, True),
    ]
    cov_map = {"main": 80.0, "ghost": 2.0, "low_circ": 6.0}

    iso_proc = AssemblyPostProcessor(
        platform="ont", min_coverage_ratio=0.08, min_absolute_coverage=15.0, verbose=False
    )
    iso_kept = iso_proc.purge_low_coverage_artifacts(contigs, coverage_map=cov_map, global_mean_cov=80.0)
    iso_names = {r[0]: r[2] for r in iso_kept}
    assert "main" in iso_names and iso_names["main"] is True
    assert "ghost" not in iso_names
    assert "low_circ" not in iso_names

    # 低丰度 6x 伴生分子在宏基因组配置下必须保留，且绝不标记假闭环
    meta_proc = AssemblyPostProcessor(
        platform="ont", min_coverage_ratio=0.0001, min_absolute_coverage=1.0, verbose=False
    )
    meta_kept = meta_proc.purge_low_coverage_artifacts(contigs, coverage_map=cov_map, global_mean_cov=80.0)
    meta_names = {r[0]: r[2] for r in meta_kept}
    assert "main" in meta_names and meta_names["main"] is True
    assert "low_circ" in meta_names and meta_names["low_circ"] is False


def test_p0_fastp_qc_uses_isolated_temp_dir_and_cleans_up(tmp_path: Path) -> None:
    fq1 = tmp_path / "r1.fastq"
    fq2 = tmp_path / "r2.fastq"
    fq1.write_text("@r1\nACGTACGT\n+\nIIIIIIII\n", encoding="utf-8")
    fq2.write_text("@r2\nACGTACGT\n+\nIIIIIIII\n", encoding="utf-8")
    out_dir = tmp_path / "qc_out"
    captured_cmds: List[List[str]] = []
    created_dirs: List[Path] = []

    def _fake_make_tmp(prefix: str, *, use_wsl: bool) -> str:
        d = tmp_path / f"iso_{prefix}"
        d.mkdir(exist_ok=True)
        created_dirs.append(d)
        return str(d)

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(list(cmd))
        (out_dir / "clean_1.fq.gz").write_bytes(b"ok")
        (out_dir / "clean_2.fq.gz").write_bytes(b"ok")
        (out_dir / "fastp.json").write_text("{}", encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    with (
        patch("src.assembly.ngcs.qc.fastp_qc.resolve_tool_runner", return_value=(["fastp"], False)),
        patch("src.assembly.ngcs.qc.fastp_qc.make_task_temp_dir", side_effect=_fake_make_tmp),
        patch("src.assembly.ngcs.qc.fastp_qc.run_process", side_effect=_fake_run),
    ):
        qc = FastpQCFilter(threads=2, verbose=False)
        res = qc.run(str(fq1), str(fq2), str(out_dir))

    assert res.status == "SUCCESS"
    assert len(captured_cmds) == 1
    cmd_str = " ".join(captured_cmds[0])
    assert "/tmp/ngcs_qc_r1" not in cmd_str
    assert created_dirs and not created_dirs[0].exists()


def test_p0_scaffolder_branch4_returns_head() -> None:
    ovlp = _make_seq(200, seed=301)
    head_b = _make_seq(600, seed=302)
    tail_a = _make_seq(600, seed=303)
    seq_a = ovlp + tail_a
    seq_b = head_b + ovlp
    # 强制使用单探针尺寸 200，保证分支 4（B 的 3' 尾对齐 A 的 5' 头）被命中
    scaffolder = SpectralScaffolder(min_probe_sz=200, max_probe_sz=200, max_error_rate=0.05, verbose=False)
    res = scaffolder.find_bidirectional_overlap(seq_a, seq_b)
    assert res is not None
    direction, is_rc, merged = res
    assert direction == "HEAD"
    assert is_rc is False
    assert merged == head_b + ovlp + tail_a


def test_p1_pipeline_hybrid_three_unitig_cycle_and_bidirectional_extension(tmp_path: Path) -> None:
    from src.assembly.ngcs import pipeline_hybrid

    u1 = _make_seq(3000, seed=401)
    u2 = _make_seq(3000, seed=402)
    u3 = _make_seq(3000, seed=403)
    ov = 60
    # 构造带 60 bp 精确重叠的 3-unitig 环：u1 -> u2 -> u3 -> u1
    u2_ext = u1[-ov:] + u2
    u3_ext = u2_ext[-ov:] + u3
    u1_ext = u3_ext[-ov:] + u1
    fa = tmp_path / "unitigs.fasta"
    fa.write_text(
        f">u1 length={len(u1_ext)} depth=40x\n{u1_ext}\n"
        f">u2 length={len(u2_ext)} depth=40x\n{u2_ext}\n"
        f">u3 length={len(u3_ext)} depth=40x\n{u3_ext}\n",
        encoding="utf-8",
    )
    ont_fq = tmp_path / "ont.fastq"
    ont_fq.write_text("@dummy\nACGT\n+\nIIII\n", encoding="utf-8")
    out_fa = tmp_path / "hybrid.fasta"

    unitig_lengths = {"u1": len(u1_ext), "u2": len(u2_ext), "u3": len(u3_ext)}

    def _mk_bridges(pairs: List[Tuple[str, str]]) -> Dict[str, List[Dict[str, object]]]:
        bridges: Dict[str, List[Dict[str, object]]] = {}
        rid = 0
        for src, dst in pairs:
            for _ in range(4):
                rid += 1
                s_len, d_len = unitig_lengths[src], unitig_lengths[dst]
                bridges[f"r{rid}"] = [
                    {
                        "q_st": 0, "q_en": 1500, "q_len": 3000, "target": src, "strand": "+",
                        "t_len": s_len, "t_st": s_len - 1500, "t_en": s_len,
                        "nmatch": 1450, "aln_len": 1500, "mapq": 60,
                    },
                    {
                        "q_st": 1440, "q_en": 2940, "q_len": 3000, "target": dst, "strand": "+",
                        "t_len": d_len, "t_st": 0, "t_en": 1500,
                        "nmatch": 1450, "aln_len": 1500, "mapq": 60,
                    },
                ]
        return bridges

    mock_stats = {
        k: {"mapped_bases": v * 30, "read_count": 10, "length": v} for k, v in unitig_lengths.items()
    }
    cycle_bridges = _mk_bridges([("u1", "u2"), ("u2", "u3"), ("u3", "u1")])
    with patch.object(pipeline_hybrid, "_map_and_parse_unitig_paf", return_value=(cycle_bridges, mock_stats)):
        res_cyc = pipeline_hybrid.assemble_hybrid_from_unitigs(
            str(fa), str(ont_fq), str(out_fa), threads=2, enable_racon=False, prefer_full_unitigs=False
        )
    assert res_cyc["total_contigs"] == 1
    assert res_cyc["scaffolds"][0]["circular"] is True
    expected_ring_len = len(u1_ext) + len(u2_ext) + len(u3_ext) - 3 * ov
    assert res_cyc["scaffolds"][0]["length"] == expected_ring_len

    # 双向延伸（seed 在中间 u2，5' 连 u1、3' 连 u3，且首尾无环化重叠）
    u1_lin = _make_seq(3000, seed=411)
    u2_lin = u1_lin[-ov:] + _make_seq(3000, seed=412)
    u3_lin = u2_lin[-ov:] + _make_seq(3000, seed=413)
    fa_lin = tmp_path / "unitigs_lin.fasta"
    fa_lin.write_text(
        f">u1 length={len(u1_lin)} depth=40x\n{u1_lin}\n"
        f">u2 length={len(u2_lin)} depth=40x\n{u2_lin}\n"
        f">u3 length={len(u3_lin)} depth=40x\n{u3_lin}\n",
        encoding="utf-8",
    )
    unitig_lengths_lin = {"u1": len(u1_lin), "u2": len(u2_lin), "u3": len(u3_lin)}
    lin_bridges: Dict[str, List[Dict[str, object]]] = {}
    rid_l = 0
    for src, dst in [("u1", "u2"), ("u2", "u3")]:
        for _ in range(4):
            rid_l += 1
            s_len, d_len = unitig_lengths_lin[src], unitig_lengths_lin[dst]
            lin_bridges[f"lr{rid_l}"] = [
                {
                    "q_st": 0, "q_en": 1500, "q_len": 3000, "target": src, "strand": "+",
                    "t_len": s_len, "t_st": s_len - 1500, "t_en": s_len,
                    "nmatch": 1450, "aln_len": 1500, "mapq": 60,
                },
                {
                    "q_st": 1440, "q_en": 2940, "q_len": 3000, "target": dst, "strand": "+",
                    "t_len": d_len, "t_st": 0, "t_en": 1500,
                    "nmatch": 1450, "aln_len": 1500, "mapq": 60,
                },
            ]
    mock_stats_lin = {
        k: {"mapped_bases": v * 30, "read_count": 10, "length": v} for k, v in unitig_lengths_lin.items()
    }
    with patch.object(pipeline_hybrid, "_map_and_parse_unitig_paf", return_value=(lin_bridges, mock_stats_lin)):
        res_lin = pipeline_hybrid.assemble_hybrid_from_unitigs(
            str(fa_lin), str(ont_fq), str(tmp_path / "hybrid_lin.fasta"),
            threads=2, enable_racon=False, prefer_full_unitigs=False,
        )
    assert res_lin["total_contigs"] == 1
    assert res_lin["scaffolds"][0]["circular"] is False
    assert res_lin["scaffolds"][0]["length"] == len(u1_lin) + len(u2_lin) + len(u3_lin) - 2 * ov


def test_p1_pipeline_sr_falls_back_to_python_without_native_binary(tmp_path: Path) -> None:
    from src.assembly.ngcs.pipeline_sr import NGCSSrAssembler

    genome = _make_seq(2400, seed=501)
    fq1 = tmp_path / "pe1.fastq"
    fq2 = tmp_path / "pe2.fastq"
    _write_pe_synthetic(fq1, fq2, genome)
    out_dir = tmp_path / "sr_out"

    with patch("src.assembly.ngcs.pipeline_sr.build_native_engine_cmd", return_value=(None, None, False)):
        asm = NGCSSrAssembler(threads=2, mode="isolate", enable_qc=False, min_contig_len=500, verbose=False)
        manifest = asm.assemble(str(fq1), str(fq2), str(out_dir))

    assert Path(manifest["output_fasta"]).is_file()
    assert (out_dir / "assembly_manifest.json").is_file()
    assert manifest["total_contigs"] >= 1
    assert manifest["total_length_bp"] >= 1500


def test_p1_homopolymer_calibration_requires_evidence_and_preserves_unsupported() -> None:
    left = "ACGTACGTAC"
    mid = "TGACTGACTG"
    right = "CGTACGTACG"
    # 位点 1（AAAAA）将收到双链一致 4A 支持；位点 2（CCCCCC）无任何覆盖读段
    draft = f"{left}AAAAA{mid}CCCCCC{right}"
    sam_lines: List[str] = []
    # 构造 12 条覆盖前段 [0, len(left)+4+len(mid)) 的读段（6 正链 flag=0，6 负链 flag=16）
    q_seq = f"{left}AAAA{mid}"
    cigar = f"{len(left)}M1D{len(mid)}M"
    # 精确 CIGAR 校验：left(10M) + AAAA(4M) + 缺失1A(1D) + mid(10M)
    cigar = f"{len(left) + 4}M1D{len(mid)}M"
    for idx in range(12):
        flag = 0 if idx < 6 else 16
        sam_lines.append(f"r{idx}\t{flag}\tctg1\t1\t60\t{cigar}\t*\t0\t0\t{q_seq}\t*\n")

    calibrated, n_fixed = _calibrate_homopolymers_from_sam_stream(draft, sam_lines)
    assert n_fixed == 1
    assert calibrated == f"{left}AAAA{mid}CCCCCC{right}"


def test_p1_pipeline_and_bidirected_importable_without_removed_modules() -> None:
    import src.assembly.ngcs.graph.bidirected as bidirected_mod
    import src.assembly.ngcs.pipeline as pipeline_mod

    assert hasattr(pipeline_mod, "NGCSAssembler")
    assert hasattr(bidirected_mod, "DirectedStringGraphAssembler")

    ngcs_root = path_resolver.BUILTIN_NGCS_DIR
    removed = {"rle_bayesian_poa", "simd_rle_poa", "homopolymer_corrector", "reconciler"}
    bad_refs: List[str] = []
    for py_file in sorted(ngcs_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if any(mod_name in node.module for mod_name in removed):
                    bad_refs.append(f"{py_file.relative_to(ngcs_root)}:{node.lineno} -> {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if any(mod_name in alias.name for mod_name in removed):
                        bad_refs.append(f"{py_file.relative_to(ngcs_root)}:{node.lineno} -> {alias.name}")
    assert not bad_refs, f"检测到对已剔除模块的残留引用: {bad_refs}"
