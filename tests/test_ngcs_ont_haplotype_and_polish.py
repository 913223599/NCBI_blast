# -*- coding: utf-8 -*-
"""Wave 5C 离线单元测试：ONT 长读长分层抽样、亚株分离、双链堆叠校准与 Medaka 降级。"""

import io
import random
from typing import List, Tuple
from unittest.mock import patch

import numpy as np
import pytest

from src.assembly.ngcs.consensus.hierarchical_polisher import (
    HierarchicalPolisher,
    _calibrate_homopolymers_from_sam_stream,
)
from src.assembly.ngcs.consensus.post_processor import AssemblyPostProcessor
from src.assembly.ngcs.graph.bidirected import DirectedStringGraphAssembler
from src.assembly.ngcs.pipeline import (
    NGCSAssembler,
    _adaptive_initial_max_dv,
    _estimate_median_phred_q,
    _stratified_length_sample,
)
from src.assembly.ngcs.spectral.scaffolder import SpectralScaffolder

pytestmark = pytest.mark.offline


def _rand_seq(length: int, seed: int) -> str:
    rng = random.Random(seed)
    return "".join(rng.choices("ACGT", k=length))


def test_stratified_length_sample_preserves_short_buckets():
    records: list[tuple[str, str, str]] = (
        [(f"long_{i}", "A" * 20000, "I" * 20000) for i in range(40)]
        + [(f"mid_{i}", "C" * 8000, "I" * 8000) for i in range(40)]
        + [(f"short_{i}", "G" * 3000, "I" * 3000) for i in range(40)]
    )
    picked = _stratified_length_sample(records, limit=30)
    assert len(picked) == 30
    ids = [r[0] for r in picked]
    assert any(rid.startswith("long_") for rid in ids)
    assert any(rid.startswith("mid_") for rid in ids)
    assert any(rid.startswith("short_") for rid in ids)
    # 确定性检查
    assert [r[0] for r in _stratified_length_sample(records, limit=30)] == ids


def test_adaptive_max_dv_from_phred_q(tmp_path):
    fq = tmp_path / "q18.fq"
    fq.write_text(
        "".join(f"@r{i}\n{'A' * 100}\n+\n{'3' * 100}\n" for i in range(20)),  # ASCII 51 -> Q18
        encoding="utf-8",
    )
    q_med = _estimate_median_phred_q(str(fq))
    assert q_med is not None and 17.5 <= q_med <= 18.5
    # 淘汰名义 Phred Q 硬查表，全测序化学统一返回宽松 Pass 1 采样窗口 0.22
    assert _adaptive_initial_max_dv(q_med, is_meta=True) == pytest.approx(0.22)
    assert _adaptive_initial_max_dv(30.0, is_meta=True) == pytest.approx(0.22)
    assert _adaptive_initial_max_dv(9.0, is_meta=False) == pytest.approx(0.22)
    assert _adaptive_initial_max_dv(None, is_meta=True) == pytest.approx(0.22)


def test_directed_sg_dv_floor_and_substrain_bubble_guard(tmp_path):
    rng = np.random.default_rng(2026)

    # 样本不足 < 20 返回 (None, None, None)，并回退 self.max_dv
    sg_meta = DirectedStringGraphAssembler(max_dv=0.22, is_metagenome=True, verbose=False)
    assert sg_meta._estimate_dv_error_kernel([0.02] * 10, max_dv=0.25) == (None, None, None)
    assert sg_meta._compute_effective_max_dv(None, None, None) == pytest.approx(0.22)
    assert sg_meta._compute_containment_max_dv(None, None, None) == pytest.approx(0.22)

    # 4 种迥异误差分布外推测试（零调参收敛）
    hifi_samples = np.clip(rng.normal(0.003, 0.002, 2000), 0.0, 0.25).tolist()
    r10_samples = np.clip(rng.normal(0.020, 0.006, 2000), 0.0, 0.25).tolist()
    q18_main = rng.normal(0.065, 0.012, 1600)
    q18_alt = rng.normal(0.160, 0.015, 700)
    q18_bimodal = np.clip(np.concatenate([q18_main, q18_alt]), 0.0, 0.25).tolist()
    r9_samples = np.clip(
        np.concatenate([rng.normal(0.110, 0.022, 1800), rng.uniform(0.14, 0.24, 300)]),
        0.0,
        0.25,
    ).tolist()

    # 1. HiFi (0.003 ± 0.002)
    m_hifi, s_hifi, v_hifi = sg_meta._estimate_dv_error_kernel(hifi_samples, max_dv=0.25)
    assert m_hifi is not None and s_hifi is not None
    assert 0.0 <= m_hifi <= 0.008
    assert 0.003 <= s_hifi <= 0.006
    assert v_hifi is None
    eff_hifi = sg_meta._compute_effective_max_dv(m_hifi, s_hifi, v_hifi)
    cont_hifi = sg_meta._compute_containment_max_dv(m_hifi, s_hifi, v_hifi)
    assert eff_hifi == pytest.approx(min(0.22, m_hifi + 3.5 * s_hifi))
    assert cont_hifi == pytest.approx(min(0.22, m_hifi + 1.5 * s_hifi))
    assert cont_hifi <= 0.014  # 保护低分化亚株不被吞噬

    # 2. R10.4.1 (0.020 ± 0.006)
    m_r10, s_r10, v_r10 = sg_meta._estimate_dv_error_kernel(r10_samples, max_dv=0.25)
    assert m_r10 is not None and s_r10 is not None
    assert 0.014 <= m_r10 <= 0.026
    assert 0.0035 <= s_r10 <= 0.010
    assert v_r10 is None
    sg_iso = DirectedStringGraphAssembler(max_dv=0.22, is_metagenome=False, verbose=False)
    assert sg_iso._compute_effective_max_dv(m_r10, s_r10, v_r10) == pytest.approx(min(0.22, m_r10 + 4.0 * s_r10))
    assert sg_iso._compute_containment_max_dv(m_r10, s_r10, v_r10) == pytest.approx(min(0.22, m_r10 + 3.0 * s_r10))

    # 3. Q18 双峰混合 (0.065 主峰 + 0.16 跨株次峰 -> 必须探测到 dv_valley)
    m_q18, s_q18, v_q18 = sg_meta._estimate_dv_error_kernel(q18_bimodal, max_dv=0.25)
    assert m_q18 is not None and s_q18 is not None and v_q18 is not None
    assert 0.055 <= m_q18 <= 0.075
    assert 0.007 <= s_q18 <= 0.018
    assert 0.095 <= v_q18 <= 0.140
    eff_q18 = sg_meta._compute_effective_max_dv(m_q18, s_q18, v_q18)
    cont_q18 = sg_meta._compute_containment_max_dv(m_q18, s_q18, v_q18)
    assert eff_q18 <= v_q18
    assert cont_q18 <= v_q18
    assert eff_q18 > cont_q18

    # 4. R9 长尾 (0.11 ± 0.022)
    m_r9, s_r9, v_r9 = sg_meta._estimate_dv_error_kernel(r9_samples, max_dv=0.25)
    assert m_r9 is not None and s_r9 is not None
    assert 0.090 <= m_r9 <= 0.130
    assert 0.014 <= s_r9 <= 0.032
    eff_r9 = sg_meta._compute_effective_max_dv(m_r9, s_r9, v_r9)
    assert eff_r9 >= 0.14

    # 气泡单尾 z-检验：HiFi 核 (mu0=0.003, sig=0.003 -> 临界 0.0105) 下，
    # ~1.3% 分化亚株双臂且支持度均 >= 2 时拒绝塌缩
    sg_meta._last_dv_mode = m_hifi
    sg_meta._last_dv_sigma_l = s_hifi
    sg_meta._last_dv_valley = v_hifi
    base = _rand_seq(1200, seed=51)
    arm_a = list(base)
    arm_b = list(base)
    for pos in range(100, 1100, 65):  # 约 16/1200 ~= 1.33% 差异
        arm_b[pos] = "C" if arm_b[pos] != "C" else "G"
    seq_cache = {
        "u": _rand_seq(1200, seed=50),
        "a": "".join(arm_a),
        "b": "".join(arm_b),
        "w": _rand_seq(1200, seed=52),
    }
    out_e = {
        ("u", 0): {
            ("a", 0): {"edge_len": 400, "score": 1000.0, "dv": 0.01, "ovlp_len": 800, "u_en": 1200, "v_en": 800, "support": 4},
            ("b", 0): {"edge_len": 400, "score": 800.0, "dv": 0.01, "ovlp_len": 800, "u_en": 1200, "v_en": 800, "support": 3},
        },
        ("a", 0): {("w", 0): {"edge_len": 400, "score": 1000.0, "dv": 0.01, "ovlp_len": 800, "u_en": 1200, "v_en": 800, "support": 4}},
        ("b", 0): {("w", 0): {"edge_len": 400, "score": 800.0, "dv": 0.01, "ovlp_len": 800, "u_en": 1200, "v_en": 800, "support": 3}},
        ("w", 0): {},
    }
    in_e = {
        ("u", 0): {},
        ("a", 0): {("u", 0): out_e[("u", 0)][("a", 0)]},
        ("b", 0): {("u", 0): out_e[("u", 0)][("b", 0)]},
        ("w", 0): {("a", 0): out_e[("a", 0)][("w", 0)], ("b", 0): out_e[("b", 0)][("w", 0)]},
    }
    assert sg_meta._pop_bubbles(out_e, in_e, is_metagenome=True, seq_cache=seq_cache) == 0
    assert ("a", 0) in out_e[("u", 0)] and ("b", 0) in out_e[("u", 0)]

    # pipeline._curate_and_polish 的 pre_polish_id 随实测误差核自适应缩放
    raw_scaf = [{"id": 1, "name": "u1", "sequence": "ACGT" * 200, "circular": True, "reads": ["r1"]}]
    for label, km, ks, expected_pre in [
        ("hifi", m_hifi, s_hifi, 0.995),
        ("q18", 0.065, 0.012, 0.935),
        ("r9", 0.110, 0.022, 0.890),
    ]:
        asm = NGCSAssembler(mode="metagenome", enable_hierarchical_polish=False, verbose=False)
        captured_ids: List[float] = []

        def _capture_purge(
            contigs: List[Tuple[str, str, bool]],
            min_identity: float = 0.9,
            *,
            _sink: List[float] = captured_ids,
        ) -> List[Tuple[str, str, bool]]:
            _sink.append(min_identity)
            return contigs

        with patch.object(AssemblyPostProcessor, "purge_contained_subsets", side_effect=_capture_purge):
            asm._curate_and_polish(
                raw_scaf,
                used_string_graph=True,
                is_meta=True,
                total_clean_bases=5000,
                polish_fq=str(tmp_path / f"{label}.fq"),
                output_dir=str(tmp_path / f"out_{label}"),
                dv_mode=km,
                dv_sigma_l=ks,
            )
        assert captured_ids and captured_ids[0] == pytest.approx(expected_pre, abs=0.002)

    # isolate 模式使用 1 - (dv_mode + 2 * dv_sigma_l)
    asm_iso = NGCSAssembler(mode="isolate", enable_hierarchical_polish=False, verbose=False)
    iso_ids: List[float] = []

    def _capture_iso(
        contigs: List[Tuple[str, str, bool]],
        min_identity: float = 0.9,
    ) -> List[Tuple[str, str, bool]]:
        iso_ids.append(min_identity)
        return contigs

    with patch.object(AssemblyPostProcessor, "purge_contained_subsets", side_effect=_capture_iso):
        asm_iso._curate_and_polish(
            raw_scaf,
            used_string_graph=True,
            is_meta=False,
            total_clean_bases=5000,
            polish_fq=str(tmp_path / "iso.fq"),
            output_dir=str(tmp_path / "out_iso"),
            dv_mode=0.065,
            dv_sigma_l=0.012,
        )
    assert iso_ids and iso_ids[0] == pytest.approx(1.0 - (0.065 + 2.0 * 0.012), abs=1e-4)


def test_purge_contained_requires_90pct_coverage():
    pp = AssemblyPostProcessor(min_containment_identity=0.992, min_length=500, verbose=False)
    a = _rand_seq(10000, seed=77)
    b_85 = a[1000:4400] + _rand_seq(600, seed=78)  # 3400/4000 = 85%
    kept = pp.purge_contained_subsets([("a", a), ("b", b_85)])
    assert {r[0] for r in kept} == {"a", "b"}


def test_scaffolder_disjoint_mode_prevents_fusion():
    s1 = _rand_seq(3000, seed=91)
    s2 = s1[-600:] + _rand_seq(2400, seed=92)
    sc = SpectralScaffolder(verbose=False)
    res = sc.separate_and_scaffold_contigs([s1, s2], disjoint_mode=True)
    assert len(res) == 2
    assert all(not circ for _seq, circ in res)


def test_polisher_unique_assignment_and_binned_sampling(tmp_path):
    paf_file = tmp_path / "test.paf"
    paf_file.write_text(
        # r1 更匹配 c2（低 dv），不得串扰到 c1
        "r1\t2000\t0\t2000\t+\tc1\t5000\t0\t2000\t1960\t2000\t60\tdv:f:0.02\n"
        "r1\t2000\t0\t2000\t+\tc2\t5000\t0\t2000\t1998\t2000\t60\tdv:f:0.001\n"
        "r2\t2000\t0\t2000\t-\tc1\t5000\t0\t2000\t1995\t2000\t60\tdv:f:0.002\n",
        encoding="utf-8",
    )
    pol = HierarchicalPolisher()
    best = pol._collect_best_paf_hits(str(paf_file), {"c1", "c2"}, use_wsl=False)
    assert best["r1"][1] == "c2"
    assert best["r2"][1] == "c1"

    # 分窗均衡抽样：双链各占一半配额，全覆盖后丢弃多余热点读段
    entries = []
    for i in range(20):
        entries.append(((0.001, -60, -1000, -1000), f"fwd_{i}", 0, 1000, "+", 1000))
        entries.append(((0.001, -60, -1000, -1000), f"rev_{i}", 0, 1000, "-", 1000))
    chosen = HierarchicalPolisher._sample_contig_reads_binned(
        entries, c_len=1000, bin_size=1000, total_cap=4, half_cap=2
    )
    assert sum(1 for r in chosen if r.startswith("fwd_")) == 2
    assert sum(1 for r in chosen if r.startswith("rev_")) == 2


def test_polisher_phred_weighted_snp_and_short_indel():
    ref = list(_rand_seq(700, seed=123))
    # 确保 SNP 位点 250 周围无同聚物
    ref[248:253] = list("ACGTA")
    ref_s = "".join(ref)
    target_base = "G" if ref_s[250] != "G" else "T"
    alt_read = ref_s[:250] + target_base + ref_s[251:]
    cigar_alt = f"250=1X{len(ref_s) - 251}="
    cigar_ref = f"{len(ref_s)}="
    qual = "I" * len(ref_s)  # Q40
    sam_rows = []
    for i in range(4):
        sam_rows.append(f"rf{i}\t0\tctg\t1\t60\t{cigar_alt}\t*\t0\t0\t{alt_read}\t{qual}\n")
        sam_rows.append(f"rr{i}\t16\tctg\t1\t60\t{cigar_alt}\t*\t0\t0\t{alt_read}\t{qual}\n")
    # 加 2 条低质量 ref 噪声读段不应推翻高 Q 共识
    low_q = "#" * len(ref_s)  # Q2
    sam_rows.append(f"nf0\t0\tctg\t1\t60\t{cigar_ref}\t*\t0\t0\t{ref_s}\t{low_q}\n")
    sam_rows.append(f"nr0\t16\tctg\t1\t60\t{cigar_ref}\t*\t0\t0\t{ref_s}\t{low_q}\n")

    cal, n_fixed = _calibrate_homopolymers_from_sam_stream(
        ref_s, io.StringIO("".join(sam_rows)),
        min_hp_len=2, enable_snp=True, enable_short_indel=True,
    )
    assert n_fixed >= 1
    assert cal[250] == target_base


def test_polisher_medaka_unavailable_silent_skip():
    pol = HierarchicalPolisher(enable_medaka=True)
    with patch("src.assembly.ngcs.consensus.hierarchical_polisher.resolve_tool_runner", return_value=(None, False)):
        seq = _rand_seq(600, seed=55)
        assert pol._run_medaka_if_available(seq, "reads.fq", "/tmp/x", 2, None, "c1") == seq


def test_polisher_hp_mask_does_not_block_2bp_hp_snp():
    """Wave 9: min_hp_len=2 不得屏蔽 2-bp 同聚物 (AA->AG) 处的真实 SNP 校准。"""
    ref = list(_rand_seq(700, seed=321))
    ref[248:254] = list("GCAATG")  # pos 250..251 为 2-bp AA 同聚物
    ref_s = "".join(ref)
    alt_read = ref_s[:250] + "G" + ref_s[251:]
    cigar_alt = f"250=1X{len(ref_s) - 251}="
    qual = "I" * len(ref_s)
    sam_rows = []
    for i in range(5):
        sam_rows.append(f"f{i}\t0\tctg\t1\t60\t{cigar_alt}\t*\t0\t0\t{alt_read}\t{qual}\n")
        sam_rows.append(f"r{i}\t16\tctg\t1\t60\t{cigar_alt}\t*\t0\t0\t{alt_read}\t{qual}\n")
    cal, n_fixed = _calibrate_homopolymers_from_sam_stream(
        ref_s, io.StringIO("".join(sam_rows)),
        min_hp_len=2, enable_snp=True, enable_short_indel=True,
    )
    assert n_fixed >= 1
    assert cal[250] == "G"


def test_polisher_left_aligns_strand_shifted_indel():
    """Wave 9: 正负链坐标相差 1 bp 的等价短 Indel 经最左对齐后必须成功交集修复。"""
    ref = list(_rand_seq(700, seed=444))
    ref[248:256] = list("CGATATGC")  # 250..253 为 ATAT，插入 AT 存在多个等价坐标
    ref_s = "".join(ref)
    alt_seq = ref_s[:250] + "AT" + ref_s[250:]
    qual = "I" * len(alt_seq)
    sam_rows = []
    for i in range(5):
        # 正链报在 pos 250（250=2I450=），负链错位 2 bp 报在 pos 252（252=2I448=）
        sam_rows.append(f"if{i}\t0\tctg\t1\t60\t250=2I450=\t*\t0\t0\t{alt_seq}\t{qual}\n")
        sam_rows.append(f"ir{i}\t16\tctg\t1\t60\t252=2I448=\t*\t0\t0\t{alt_seq}\t{qual}\n")
    cal, n_fixed = _calibrate_homopolymers_from_sam_stream(
        ref_s, io.StringIO("".join(sam_rows)),
        min_hp_len=2, enable_snp=True, enable_short_indel=True,
    )
    assert n_fixed >= 1
    assert len(cal) == len(alt_seq)


def test_filter_local_homopolymer_does_not_drop_long_read():
    """Wave 9: 10 kb 正常长读中夹带一处 35 bp 单聚物不得被整条丢弃。"""
    from src.assembly.ngcs.graph.filter import clean_read_sequence_with_reason

    long_read = _rand_seq(5000, seed=77) + ("A" * 35) + _rand_seq(5000, seed=88)
    cleaned, reason = clean_read_sequence_with_reason(long_read)
    assert cleaned is not None and len(cleaned) >= 9900, f"unexpected drop: {reason}"


def test_isolate_bubble_pop_guards_non_homologous_arm_and_cycle_head_trim():
    """Wave 10: isolate 模式气泡消解须校验序列同源性保护结构变异臂，且纯环末边跨起点时须同步裁切首块。"""
    sg_iso = DirectedStringGraphAssembler(max_dv=0.10, is_metagenome=False, verbose=False)
    seq_a = _rand_seq(2400, seed=1001)
    seq_b = _rand_seq(2350, seed=1002)  # 完全不相关的非同源插入/结构重排臂，但长度相近
    seq_cache = {
        "u": _rand_seq(2000, seed=1000),
        "a": seq_a,
        "b": seq_b,
        "w": _rand_seq(2000, seed=1003),
    }
    out_e = {
        ("u", 0): {
            ("a", 0): {"edge_len": 1200, "score": 1600.0, "dv": 0.01, "ovlp_len": 800, "u_en": 2000, "v_en": 800, "support": 5},
            ("b", 0): {"edge_len": 1150, "score": 1400.0, "dv": 0.01, "ovlp_len": 800, "u_en": 2000, "v_en": 800, "support": 4},
        },
        ("a", 0): {("w", 0): {"edge_len": 1200, "score": 1600.0, "dv": 0.01, "ovlp_len": 800, "u_en": 2400, "v_en": 800, "support": 5}},
        ("b", 0): {("w", 0): {"edge_len": 1150, "score": 1400.0, "dv": 0.01, "ovlp_len": 800, "u_en": 2350, "v_en": 800, "support": 4}},
        ("w", 0): {},
    }
    in_e = {
        ("u", 0): {},
        ("a", 0): {("u", 0): out_e[("u", 0)][("a", 0)]},
        ("b", 0): {("u", 0): out_e[("u", 0)][("b", 0)]},
        ("w", 0): {("a", 0): out_e[("a", 0)][("w", 0)], ("b", 0): out_e[("b", 0)][("w", 0)]},
    }
    assert sg_iso._pop_bubbles(out_e, in_e, is_metagenome=False, seq_cache=seq_cache) == 0
    assert ("b", 0) in out_e[("u", 0)]

    # 纯环闭合末边 (idx == len - 1, next_idx == 0) 跨过短读段产生 shift > 0 时，必须同步修剪 chunks[0] 头部防止多出 shift bp 伪串联
    ring = _rand_seq(3000, seed=2002)
    cyc_cache = {
        "r0": ring[2500:] + ring[:1500],  # 2000 bp: ring[2500..3000) + ring[0..1500)
        "r1": ring[800:2900],             # 2100 bp: ring[800..2900)
        "r2": ring[2000:] + ring[:400],   # 1400 bp: ring[2000..3000) + ring[0..400)
    }
    nodes_p = [("r0", 0), ("r1", 0), ("r2", 0)]
    edges_p = [
        {"u_en": 2000, "v_en": 700},   # r0[1300:2000] == r1[0:700] (ends at ring[1500])
        {"u_en": 2100, "v_en": 900},   # r1[1200:2100] == r2[0:900] (ends at ring[2900])
        {"u_en": 700, "v_en": 200},    # close_edge r2[500:700] == r0[0:200] (ends at ring[2700] -> shift=200 on last hop!)
    ]
    spelled = sg_iso._spell_unitig_sequence(nodes_p, edges_p, True, cyc_cache)
    assert len(spelled) == len(ring)
    assert ring in (spelled + spelled)


def test_post_processor_linear_80kb_not_wrapped_and_rrna_not_foldback():
    """Wave 10: >=80 kb 线性 contig 不得伪造 T+T 环面去重，且含反向 rRNA 操纵子的正常染色体不得被发卡腰斩。"""
    from src.assembly.ngcs.spectral.backbone import reverse_complement

    pp = AssemblyPostProcessor(min_containment_identity=0.98, min_length=1000, platform="ont", verbose=False)
    lin_90k = _rand_seq(90000, seed=3001)
    # 构造跨越线性首尾两端的 6 kb 真实桥接片段（仅当线性被错误当成环 T+T 时才会被吞掉）
    bridge_6k = lin_90k[-3000:] + lin_90k[:3000]
    kept = pp.purge_contained_subsets([("lin90k", lin_90k, False), ("bridge6k", bridge_6k, False)])
    kept_names = {r[0] for r in kept}
    assert "bridge6k" in kept_names

    # 构造 70 kb 正常单倍体染色体，包含一对相距 25 kb 的 5.2 kb 反向互补 rRNA 拷贝（4+ 个探针落在同一对称轴）
    rrna = _rand_seq(5200, seed=3002)
    normal_chr = (
        _rand_seq(12000, seed=3003)
        + rrna
        + _rand_seq(25000, seed=3004)
        + reverse_complement(rrna)
        + _rand_seq(22600, seed=3005)
    )
    disjointed = pp.disjoint_hairpins([("chr1", normal_chr, False)])
    assert len(disjointed) == 1 and disjointed[0][0] == "chr1" and len(disjointed[0][1]) == len(normal_chr)


def test_circular_seam_homopolymer_calibration():
    """Wave 10: 环状 contig 的 Pileup-Cal 须提供环面悬垂缓冲并还原跨 0|L 接缝的同聚物与 SNP 校准。"""
    from types import SimpleNamespace

    ring_base = list(_rand_seq(3600, seed=4004))
    # 在环起点 pos 0..4 放置 5-bp AAAAA 草图错误，真实应为 4-bp AAAA（1-bp 删除正好贴在 pos 0）
    ring_base[:7] = list("AAAAACG")
    ring_base[-4:] = list("TGCA")
    draft_ring = "".join(ring_base)

    pol = HierarchicalPolisher(passes=1)
    captured_refs: List[str] = []

    def _fake_write_text(content: str, target_path: str, is_wsl: bool) -> None:
        del target_path, is_wsl
        lines = [ln.strip() for ln in content.splitlines() if ln.strip() and not ln.startswith(">")]
        captured_refs.append("".join(lines))

    def _fake_popen(cmd, **kwargs):
        del cmd, kwargs
        ext_ref = captured_refs[-1]
        # 环状扩展旋转后，原 pos 0 接缝现在位于内部偏移 rot_off 处，模拟 6f+6r 读段在此处删掉 1 个 A
        seam_idx = ext_ref.find("TGCA" + "AAAAACG")
        assert seam_idx >= 500, "circular Pileup-Cal did not rotate/pad 0|L seam into safe interior!"
        a_pos = seam_idx + 4  # 'A' run start
        win_s = a_pos - 60
        read_seq = ext_ref[win_s:a_pos] + "AAAACG" + ext_ref[a_pos + 7 : a_pos + 140]
        cigar = f"60=1D{len(read_seq) - 60}="
        qual = "I" * len(read_seq)
        rows = []
        for i in range(6):
            rows.append(f"cf{i}\t0\tctg\t{win_s + 1}\t60\t{cigar}\t*\t0\t0\t{read_seq}\t{qual}\n")
            rows.append(f"cr{i}\t16\tctg\t{win_s + 1}\t60\t{cigar}\t*\t0\t0\t{read_seq}\t{qual}\n")
        return SimpleNamespace(stdout=io.StringIO("".join(rows)), wait=lambda: 0)

    with patch("src.assembly.ngcs.consensus.hierarchical_polisher._write_text_to_target", side_effect=_fake_write_text), \
         patch("src.assembly.ngcs.consensus.hierarchical_polisher.popen_process", side_effect=_fake_popen):
        cal_seq, n_fix = pol._calibrate_homopolymers_with_reads(
            draft_ring, "reads.fq", "/tmp/slot", ["minimap2"], False, 2, "ctg", is_circular=True
        )
    assert n_fix >= 1
    assert len(cal_seq) == len(draft_ring) - 1


