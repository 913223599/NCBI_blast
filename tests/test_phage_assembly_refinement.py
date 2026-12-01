# -*- coding: utf-8 -*-
"""W4.1 噬菌体特异组装前/后处理全链路离线回归测试。"""
from __future__ import annotations

import asyncio
import gzip
from pathlib import Path
import random
from typing import Any, List, Tuple

from fastapi.testclient import TestClient
import pytest

pytestmark = pytest.mark.offline


def _rand_dna(length: int, seed: int) -> str:
    rng = random.Random(seed)
    return "".join(rng.choice("ACGT") for _ in range(length))


def _rev_comp(seq: str) -> str:
    return seq.translate(str.maketrans("ACGTacgt", "TGCAtgca"))[::-1]


def _write_fastq(path: Path, records: List[Tuple[str, str]], gzipped: bool = False) -> None:
    lines: List[str] = []
    for rid, seq in records:
        qual = "I" * len(seq)
        lines.append(f"@{rid}\n{seq}\n+\n{qual}\n")
    content = "".join(lines)
    if gzipped:
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write(content)
    else:
        path.write_text(content, encoding="utf-8")


def _read_fastq_ids(path: Path) -> List[str]:
    ids: List[str] = []
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        for idx, line in enumerate(fh):
            if idx % 4 == 0:
                ids.append(line.strip().lstrip("@").split()[0])
    return ids


def test_dehost_reads_kmer_removes_host_pairs_preserves_phage_pairs(tmp_path: Path) -> None:
    """去宿主过滤应成对剔除宿主双端读段并完整保留噬菌体读段。"""
    from src.assembly.phage.preprocess import dehost_reads

    host_seq = _rand_dna(12000, seed=101)
    phage_seq = _rand_dna(14000, seed=202)
    host_fa = tmp_path / "host.fasta"
    host_fa.write_text(f">host_chr\n{host_seq}\n", encoding="utf-8")

    r1_recs: List[Tuple[str, str]] = []
    r2_recs: List[Tuple[str, str]] = []
    for i in range(40):
        pos = (i * 200) % 10000
        r1_recs.append((f"phage_{i}/1", phage_seq[pos : pos + 150]))
        r2_recs.append((f"phage_{i}/2", _rev_comp(phage_seq[pos + 180 : pos + 330])))
    for j in range(20):
        pos = (j * 250) % 9000
        r1_recs.append((f"host_{j}/1", host_seq[pos : pos + 150]))
        # R2 刻意混入部分未命中但成对的宿主端，检验 PE 严格成对删除
        r2_recs.append((f"host_{j}/2", _rand_dna(150, seed=3000 + j)))

    r1_path = tmp_path / "reads_1.fq.gz"
    r2_path = tmp_path / "reads_2.fq.gz"
    _write_fastq(r1_path, r1_recs, gzipped=True)
    _write_fastq(r2_path, r2_recs, gzipped=True)

    res = dehost_reads(
        r1=r1_path,
        r2=r2_path,
        long_reads=None,
        host_fasta=host_fa,
        out_dir=tmp_path / "dehost_out",
        prefer_minimap2=False,
    )
    assert res["enabled"] is True
    assert res["method"] == "kmer_builtin"
    assert res["input_reads"] == 60
    assert res["host_removed_reads"] == 20
    assert res["retained_reads"] == 40

    out_r1_ids = [x.split("/")[0] for x in _read_fastq_ids(Path(res["r1"]))]
    out_r2_ids = [x.split("/")[0] for x in _read_fastq_ids(Path(res["r2"]))]
    assert out_r1_ids == out_r2_ids
    assert len(out_r1_ids) == 40
    assert all(x.startswith("phage_") for x in out_r1_ids)


def test_downsample_reads_above_300x_preserves_pair_sync_and_skips_low_depth(tmp_path: Path) -> None:
    """超过 300x 阈值时应同步双端下采样至目标深度，未超阈值则零拷贝透传。"""
    from src.assembly.phage.preprocess import downsample_reads_if_needed

    low_r1 = tmp_path / "low_1.fq"
    low_r2 = tmp_path / "low_2.fq"
    # 50 pairs * 300 bp = 15,000 bp on 50,000 bp -> 0.3x (不触发)
    _write_fastq(low_r1, [(f"l_{i}", "A" * 150) for i in range(50)])
    _write_fastq(low_r2, [(f"l_{i}", "T" * 150) for i in range(50)])
    res_low = downsample_reads_if_needed(
        low_r1, low_r2, None, tmp_path / "ds_low", target_depth=300.0, estimated_genome_bp=50_000
    )
    assert res_low["triggered"] is False
    assert res_low["r1"] == str(low_r1)

    high_r1 = tmp_path / "high_1.fq"
    high_r2 = tmp_path / "high_2.fq"
    # 100 pairs * 300 bp = 30,000 bp, 若按 estimated_genome_bp=50 -> 600x > 300x
    _write_fastq(high_r1, [(f"h_{i}", "A" * 150) for i in range(100)])
    _write_fastq(high_r2, [(f"h_{i}", "T" * 150) for i in range(100)])
    res_high = downsample_reads_if_needed(
        high_r1,
        high_r2,
        None,
        tmp_path / "ds_high",
        target_depth=300.0,
        estimated_genome_bp=50,
        seed=7,
    )
    assert res_high["triggered"] is True
    assert res_high["estimated_depth_before"] == pytest.approx(600.0, abs=1.0)
    assert 35 <= res_high["output_reads"] <= 65
    ids_1 = _read_fastq_ids(Path(res_high["r1"]))
    ids_2 = _read_fastq_ids(Path(res_high["r2"]))
    assert ids_1 == ids_2


def test_detect_dtr_itr_and_circularity_verification_and_dtr_trim(tmp_path: Path) -> None:
    """应识别 80bp DTR 并通过跨断点真实读段核验环化闭环。"""
    from src.assembly.phage.postprocess import detect_dtr_itr, verify_circularity_by_reads

    core = _rand_dna(4000, seed=555)
    dtr = core[:80]
    contig_with_dtr = core + dtr

    dtr_info = detect_dtr_itr(contig_with_dtr)
    assert dtr_info["has_dtr"] is True
    assert dtr_info["dtr_len"] == 80

    # 构造跨越核心环化断点的 6 条直接读段 + 若干正常内部读段
    reads_1: List[Tuple[str, str]] = []
    reads_2: List[Tuple[str, str]] = []
    for i in range(6):
        left_part = core[-75 - i :]
        right_part = core[: 75 - i]
        junc_read = (left_part + right_part)[:150]
        reads_1.append((f"span_{i}/1", junc_read))
        reads_2.append((f"span_{i}/2", _rev_comp(core[120 + i : 270 + i])))
    r1_p = tmp_path / "c1.fq"
    r2_p = tmp_path / "c2.fq"
    _write_fastq(r1_p, reads_1)
    _write_fastq(r2_p, reads_2)

    circ = verify_circularity_by_reads(
        contig_with_dtr,
        r1_p,
        r2_p,
        None,
        dtr_len=dtr_info["dtr_len"],
        prefer_minimap2=False,
    )
    assert circ["verified_circular"] is True
    assert circ["spanning_reads"] >= 3
    assert circ["dtr_trimmed_bp"] == 80
    assert circ["core_length_bp"] == 4000


def test_infer_packaging_strategies_cos_pac_dtr_headful_unknown(tmp_path: Path) -> None:
    """覆盖 DTR / cos / pac / headful / unknown 五种 PhageTerm 风格末端包装推断。"""
    from src.assembly.phage.postprocess import infer_packaging_strategy

    core = _rand_dna(5000, seed=777)

    # 1. cos: 正负链在 pos=600 与 pos=608 (10bp 内) 形成尖锐起始峰
    cos_r1: List[Tuple[str, str]] = []
    cos_r2: List[Tuple[str, str]] = []
    for i in range(25):
        cos_r1.append((f"cos_f_{i}", core[600 : 600 + 120]))
        cos_r2.append((f"cos_r_{i}", _rev_comp(core[490 : 610])))
    for pos in range(50, 4800, 120):
        cos_r1.append((f"bg_{pos}", core[pos : pos + 120]))
        cos_r2.append((f"bg_r_{pos}", _rev_comp(core[pos : pos + 120])))
    r1_cos = tmp_path / "cos_1.fq"
    r2_cos = tmp_path / "cos_2.fq"
    _write_fastq(r1_cos, cos_r1)
    _write_fastq(r2_cos, cos_r2)
    res_cos = infer_packaging_strategy(
        core,
        r1_cos,
        r2_cos,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_cos["strategy"] == "cos"

    # 2. pac: 仅正链在 pos=800 出现尖峰，负链无尖峰
    pac_r1: List[Tuple[str, str]] = [(f"pac_f_{i}", core[800 : 800 + 120]) for i in range(24)]
    pac_r2: List[Tuple[str, str]] = []
    for pos in range(50, 4800, 90):
        pac_r1.append((f"pbg_f_{pos}", core[pos : pos + 120]))
        pac_r2.append((f"pbg_r_{pos}", _rev_comp(core[pos : pos + 120])))
    r1_pac = tmp_path / "pac_1.fq"
    r2_pac = tmp_path / "pac_2.fq"
    _write_fastq(r1_pac, pac_r1)
    _write_fastq(r2_pac, pac_r2)
    res_pac = infer_packaging_strategy(
        core,
        r1_pac,
        r2_pac,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_pac["strategy"] == "pac"

    # 3. headful: 均匀分布且已确认环化
    hf_r1: List[Tuple[str, str]] = []
    hf_r2: List[Tuple[str, str]] = []
    for pos in range(100, 4700, 80):
        hf_r1.append((f"hf_f_{pos}", core[pos : pos + 120]))
        hf_r2.append((f"hf_r_{pos}", _rev_comp(core[pos : pos + 120])))
    r1_hf = tmp_path / "hf_1.fq"
    r2_hf = tmp_path / "hf_2.fq"
    _write_fastq(r1_hf, hf_r1)
    _write_fastq(r2_hf, hf_r2)
    res_hf = infer_packaging_strategy(
        core,
        r1_hf,
        r2_hf,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_hf["strategy"] == "headful"

    # 4. DTR: 显著末端重复
    res_dtr = infer_packaging_strategy(
        core,
        None,
        None,
        None,
        dtr_info={"has_dtr": True, "dtr_len": 120, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_dtr["strategy"] == "DTR"

    # 5. unknown: 无读段且无 DTR
    res_unk = infer_packaging_strategy(
        core,
        None,
        None,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": False},
        prefer_minimap2=False,
    )
    assert res_unk["strategy"] == "unknown"


def test_reorient_genome_to_terl_plus_and_minus_strand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """应正确裁剪 DTR 并按正链或负链反向互补将 TerL 旋转至基因起点 1。"""
    from src.assembly.phage import postprocess

    prefix = "ATCGATCGATCG" * 20  # 240 bp
    terl_marker = "ATGAAATTTGGGCCCAAATTTGGG" + ("GCATGCATGCAT" * 40)  # 504 bp
    suffix = "TTTTCCCCAAAAGGGG" * 20  # 320 bp
    dtr = prefix[:40]
    raw_seq = prefix + terl_marker + suffix + dtr

    in_fa = tmp_path / "raw.fasta"
    out_fa_plus = tmp_path / "std_plus.fasta"
    in_fa.write_text(f">contig_1 circular=true\n{raw_seq}\n", encoding="utf-8")

    monkeypatch.setattr(
        postprocess,
        "locate_terl_start",
        lambda seq, **_kw: {"start": len(prefix), "end": len(prefix) + len(terl_marker), "strand": "+", "method": "mock_hmm"},
    )
    reor_plus = postprocess.reorient_genome_to_terl(
        in_fa,
        out_fa_plus,
        circular_flags={"contig_1": True},
        dtr_lengths={"contig_1": 40},
        prefer_dnaapler=False,
    )
    assert reor_plus["rotated_contigs"] == 1
    std_plus_lines = [line.strip() for line in out_fa_plus.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith(">")]
    std_plus_seq = "".join(std_plus_lines)
    assert len(std_plus_seq) == len(prefix) + len(terl_marker) + len(suffix)
    assert std_plus_seq.startswith(terl_marker)

    # 负链 TerL：构造尾部反向互补 TerL
    core_minus = prefix + _rev_comp(terl_marker) + suffix
    in_minus_fa = tmp_path / "raw_minus.fasta"
    out_minus_fa = tmp_path / "std_minus.fasta"
    in_minus_fa.write_text(f">contig_m circular=true\n{core_minus}\n", encoding="utf-8")
    monkeypatch.setattr(
        postprocess,
        "locate_terl_start",
        lambda seq, **_kw: {"start": len(prefix), "end": len(prefix) + len(terl_marker), "strand": "-", "method": "mock_hmm"},
    )
    reor_minus = postprocess.reorient_genome_to_terl(
        in_minus_fa,
        out_minus_fa,
        circular_flags={"contig_m": True},
        dtr_lengths={"contig_m": 0},
        prefer_dnaapler=False,
    )
    assert reor_minus["rotated_contigs"] == 1
    std_minus_lines = [line.strip() for line in out_minus_fa.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith(">")]
    std_minus_seq = "".join(std_minus_lines)
    assert len(std_minus_seq) == len(core_minus)
    assert std_minus_seq.startswith(terl_marker)


def test_assembly_manager_and_routes_phage_refinement_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AssemblyManager 应贯通噬菌体前置去宿主/下采样与后置精修，且 /result 与 /standardized 路由正常返回。"""
    from src.assembly import manager as mgr_mod
    from src.assembly.phage import postprocess
    from src.backend import api_server
    from src.core.assembly_db import AssemblyDB, assembly_db
    from src.core.assembly_storage import AssemblyStorage

    asm_db_file = tmp_path / "asm.db"
    monkeypatch.setattr(AssemblyDB, "DB_PATH", asm_db_file)
    monkeypatch.setattr(assembly_db, "DB_PATH", asm_db_file)
    assembly_db._init_db()
    monkeypatch.setattr(AssemblyStorage, "BASE_DIR", tmp_path / "results" / "assembly")

    host_seq = _rand_dna(6000, seed=81)
    phage_core = _rand_dna(4000, seed=82)
    dtr = phage_core[:60]
    host_fa = tmp_path / "ecoli_host.fasta"
    host_fa.write_text(f">host1\n{host_seq}\n", encoding="utf-8")

    r1_recs = [(f"p_{i}/1", phage_core[(i * 150) % 3500 : ((i * 150) % 3500) + 120]) for i in range(25)]
    r2_recs = [(f"p_{i}/2", _rev_comp(phage_core[(i * 150) % 3500 : ((i * 150) % 3500) + 120])) for i in range(25)]
    # 跨断点读段
    for k in range(5):
        junc = (phage_core[-60 - k :] + phage_core[: 60 - k])[:120]
        r1_recs.append((f"j_{k}/1", junc))
        r2_recs.append((f"j_{k}/2", _rev_comp(phage_core[100 + k : 220 + k])))
    # 宿主混入读段
    for h in range(10):
        r1_recs.append((f"h_{h}/1", host_seq[h * 200 : h * 200 + 120]))
        r2_recs.append((f"h_{h}/2", _rev_comp(host_seq[h * 200 : h * 200 + 120])))

    r1_p = tmp_path / "sample_R1.fq"
    r2_p = tmp_path / "sample_R2.fq"
    _write_fastq(r1_p, r1_recs)
    _write_fastq(r2_p, r2_recs)

    async def fake_execute(self_step: Any) -> bool:
        out_dir = self_step.get_working_dir() / "assembly_run"
        out_dir.mkdir(parents=True, exist_ok=True)
        fa = out_dir / "assembly.fasta"
        fa.write_text(f">phage_1 circular=true\n{phage_core + dtr}\n", encoding="utf-8")
        self_step.context.update("assembly_fasta", fa)
        self_step.context.update(
            "assembly_stats",
            {
                "total_length": len(phage_core) + len(dtr),
                "contigs": 1,
                "n50": len(phage_core) + len(dtr),
                "gc_percent": 50.0,
                "avg_depth": 50.0,
                "max_contig_length": len(phage_core) + len(dtr),
                "is_circular": True,
            },
        )
        return True

    monkeypatch.setattr(mgr_mod.AssemblerStep, "execute", fake_execute)
    monkeypatch.setattr(
        mgr_mod,
        "run_checkv_quality",
        lambda *_a, **_kw: type("CV", (), {"available": False, "primary": None})(),
    )
    monkeypatch.setattr(
        postprocess,
        "locate_terl_start",
        lambda seq, **_kw: {"start": 300, "end": 1200, "strand": "+", "method": "mock_terl"},
    )

    mgr = mgr_mod.AssemblyManager(tmp_path)
    mgr.results_base = tmp_path / "results" / "assembly"
    res = asyncio.run(
        mgr.run_pipeline(
            task_id="PHAGE_W41_01",
            sample_type="PHAGE",
            r1_input=str(r1_p),
            r2_input=str(r2_p),
            config={
                "name": "W41_Demo",
                "tech": "ILLUMINA",
                "params": {
                    "enable_host_filter": True,
                    "host_fasta": str(host_fa),
                    "enable_depth_downsample": True,
                    "target_depth": 300.0,
                    "estimated_genome_bp": 4000,
                    "enable_phage_postprocess": True,
                    "prefer_minimap2": False,
                    "prefer_dnaapler": False,
                },
            },
        )
    )
    assert res["status"] == "success"
    task_dir = mgr.results_base / "PHAGE_W41_01"
    assert (task_dir / "phage_preprocess_report.json").is_file()
    assert (task_dir / "phage_assembly_report.json").is_file()
    assert (task_dir / "assembly_phage_standardized.fasta").is_file()

    client = TestClient(api_server.app)
    r_res = client.get("/api/assembly/result/PHAGE_W41_01")
    assert r_res.status_code == 200
    body = r_res.json()
    assert body["standardized_fasta_exists"] is True
    assert body["phage_refinement"]["preprocess"]["host_filter"]["host_removed_reads"] == 10
    assert body["phage_refinement"]["postprocess"]["packaging"]["strategy"] == "DTR"
    assert body["phage_refinement"]["postprocess"]["circularity"]["verified_circular"] is True
    assert body["phage_refinement"]["postprocess"]["reorientation"]["rotated_contigs"] == 1

    r_dl = client.get("/api/assembly/download/PHAGE_W41_01/standardized")
    assert r_dl.status_code == 200
    assert r_dl.text.startswith(">phage_1")
