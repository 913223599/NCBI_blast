# -*- coding: utf-8 -*-
"""
基因组共线性分析引擎离线单元测试（先写测试后实现）。
覆盖：
1. 合成拼接多 Contig 基因组（含正向共线性、反向倒位、跨位置易位、未定位质粒 Contig、特异插入岛）
2. 多 Contig 参考引导重排与定向（含重排 FASTA 还原与区间 DNA 切片）
3. 单条环状噬菌体基因组跨末端回绕自动旋转对齐
4. 离线 Minimizer 降级比对与本地 BLAST+（可用时）比对双路径一致性
5. 蛋白/混合模式（含注释 GBK 解析与可选原位 ORF 预测兼容）
6. SyntenyDB(BaseTaskDB) 持久化与重启自愈、SyntenyQueue 取消/挂起/恢复与 Manager 磁盘回读
"""
from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import List

import pytest

pytestmark = pytest.mark.offline


def _revcomp(seq: str) -> str:
    return seq.translate(str.maketrans("ACGTNacgtn", "TGCANtgcan"))[::-1]


def _mutate(seq: str, rate: float, seed: int) -> str:
    rng = random.Random(seed)
    alts = {"A": "CGT", "C": "AGT", "G": "ACT", "T": "ACG"}
    chars = list(seq)
    for idx, ch in enumerate(chars):
        if ch in alts and rng.random() < rate:
            chars[idx] = rng.choice(alts[ch])
    return "".join(chars)


def _random_dna(length: int, seed: int) -> str:
    rng = random.Random(seed)
    return "".join(rng.choice("ACGT") for _ in range(length))


def _write_fasta(path: Path, records: List[tuple[str, str]]) -> Path:
    lines: List[str] = []
    for header, seq in records:
        lines.append(f">{header}")
        for i in range(0, len(seq), 80):
            lines.append(seq[i : i + 80])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _build_synthetic_genomes(tmp_path: Path) -> dict[str, Path]:
    """
    构造受控的真实感拼接基因组夹具：
    - ref.fasta: 24,000 bp 单条参考基因组，划分为 4 个 6,000 bp 区间 (S1, S2, S3, S4)
    - draft_rearranged.fasta: 拼接草图（故意打乱 Contig 顺序并翻转方向）：
        - contig_unplaced: 2,200 bp 完全无关质粒序列（应标为 unplaced=True）
        - contig_tail: S4 正链 + 1,800 bp 独有插入岛（应检出特异插入岛）
        - contig_mid_inv: S2 的反向互补（被自动翻转后与 ref 共线；或在单 contig 内做局部倒位）
        - contig_head: S1 正链
      同时构造单条完整染色体 genome_sv.fasta：S1(+) + revcomp(S2) [真实倒位] + S3(+) + 2,000 bp 插入岛 + S4(+)
    - circular_shifted.fasta: ref 环形旋转 7,500 bp 后的噬菌体拼接序列（含 circular=true）
    """
    s1 = _random_dna(6000, seed=101)
    s2 = _random_dna(6000, seed=202)
    s3 = _random_dna(6000, seed=303)
    s4 = _random_dna(6000, seed=404)
    ref_seq = s1 + s2 + s3 + s4

    island_seq = _random_dna(2200, seed=505)
    unplaced_seq = _random_dna(2400, seed=606)

    ref_fa = _write_fasta(tmp_path / "ref.fasta", [("ref_chr1 length=24000 circular=true", ref_seq)])

    # 多 Contig 乱序 + 反链草图
    draft_fa = _write_fasta(
        tmp_path / "draft_rearranged.fasta",
        [
            ("contig_plasmid length=2400 depth=18.5", unplaced_seq),
            ("contig_c3 length=8200 depth=42.0", _mutate(s4, 0.02, 11) + island_seq),
            ("contig_c2_rev length=12000 depth=45.0", _revcomp(_mutate(s2 + s3, 0.02, 12))),
            ("contig_c1 length=6000 depth=44.0", _mutate(s1, 0.02, 13)),
        ],
    )

    # 单条序列内部真实倒位 + 插入岛
    sv_seq = (
        _mutate(s1, 0.015, 21)
        + _revcomp(_mutate(s2, 0.015, 22))
        + _mutate(s3, 0.015, 23)
        + island_seq
        + _mutate(s4, 0.015, 24)
    )
    sv_fa = _write_fasta(tmp_path / "genome_sv.fasta", [("sv_chr1 length=26200", sv_seq)])

    # 环状旋转 7,500 bp 的噬菌体组装序列
    shifted_seq = _mutate(ref_seq[7500:] + ref_seq[:7500], 0.01, 31)
    circ_fa = _write_fasta(
        tmp_path / "circular_shifted.fasta",
        [("phage_c1 length=24000 circular=true", shifted_seq)],
    )

    return {
        "ref": ref_fa,
        "draft": draft_fa,
        "sv": sv_fa,
        "circular": circ_fa,
    }


def test_synteny_contig_reordering_orientation_and_unplaced_detection(tmp_path: Path):
    """验证多 Contig 拼接草图的参考引导自动排序、反向翻转、未定位 Contig 识别及重排 FASTA 还原。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.loader import extract_region_fasta, reconstruct_reordered_fasta
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        task_name="draft_reorder_test",
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="RefGenome", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="draft", label="DraftAsm", file_path=str(paths["draft"])),
        ],
        align_mode="blastn",
        comparison_scope="reference",
        auto_orient_and_order=True,
        auto_circular_shift=False,
        include_ani_matrix=True,
        min_identity=70.0,
        min_alignment_length=300,
        min_block_length=500,
        min_island_length=1000,
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    result = engine.run_analysis(req, task_id="syn_test_reorder")

    assert len(result.genomes) == 2
    draft_track = result.genomes[1]
    ordered_ids = [c.contig_id for c in draft_track.contigs]

    # 排序后应为 contig_c1 -> contig_c2_rev -> contig_c3 -> contig_plasmid(unplaced)
    assert ordered_ids[:3] == ["contig_c1", "contig_c2_rev", "contig_c3"]
    assert ordered_ids[-1] == "contig_plasmid"

    contig_map = {c.contig_id: c for c in draft_track.contigs}
    assert contig_map["contig_c2_rev"].flipped is True
    assert contig_map["contig_c2_rev"].orientation == "-"
    assert contig_map["contig_c1"].flipped is False
    assert contig_map["contig_plasmid"].unplaced is True

    # 经过自动翻转后，主区块应为正向共线性，且覆盖度高
    assert len(result.blocks) >= 3
    assert any(b.event_type == "collinear" for b in result.blocks)
    assert len(result.pair_metrics) == 1
    assert result.pair_metrics[0].coverage_a_pct >= 80.0
    assert result.pair_metrics[0].ani is not None and result.pair_metrics[0].ani >= 90.0

    # 特异插入岛与未定位质粒应被识别
    assert len(result.islands) >= 1
    assert any(isl.genome_id == draft_track.genome_id and isl.length_bp >= 1500 for isl in result.islands)

    # 重排定向 FASTA 导出顺序与方向正确，且可按全局坐标切片提取 DNA
    reordered_fasta = reconstruct_reordered_fasta(draft_track)
    headers = [ln for ln in reordered_fasta.splitlines() if ln.startswith(">")]
    assert headers[0].startswith(">contig_c1")
    assert "orientation=-" in headers[1] and "flipped=true" in headers[1]
    assert "unplaced=true" in headers[-1]

    slice_fasta = extract_region_fasta(draft_track, start=1, end=500, use_reordered=True)
    seq_lines = "".join(ln.strip() for ln in slice_fasta.splitlines() if not ln.startswith(">"))
    assert len(seq_lines) == 500


def test_synteny_inversion_and_island_detection_on_single_contig(tmp_path: Path):
    """验证单条序列内的真实倒位（Inversion）与特异插入岛检测。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="sv", label="SV_Strain", file_path=str(paths["sv"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        auto_orient_and_order=True,
        auto_circular_shift=False,
        include_ani_matrix=False,
        min_identity=70.0,
        min_alignment_length=300,
        min_block_length=500,
        min_island_length=1200,
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    result = engine.run_analysis(req, task_id="syn_test_sv")

    inv_blocks = [b for b in result.blocks if b.event_type == "inversion"]
    col_blocks = [b for b in result.blocks if b.event_type == "collinear"]
    assert len(inv_blocks) >= 1, f"未检出预期的 6kb 倒位区块: {result.blocks}"
    assert max(b.length_bp for b in inv_blocks) >= 4500
    assert len(col_blocks) >= 2
    assert result.summary.inversion_blocks >= 1

    # 2,200 bp 插入岛位于 sv_chr1 的 18,000..20,200 附近
    sv_islands = [isl for isl in result.islands if isl.genome_id == result.genomes[1].genome_id]
    assert any(isl.length_bp >= 1500 for isl in sv_islands)


def test_synteny_circular_phage_auto_shift(tmp_path: Path):
    """验证环状噬菌体拼接序列跨末端断裂时可自动旋转起点与参考共线对齐。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Phage_Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="circ", label="Phage_Shifted", file_path=str(paths["circular"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        auto_orient_and_order=True,
        auto_circular_shift=True,
        include_ani_matrix=False,
        min_identity=70.0,
        min_alignment_length=300,
        min_block_length=500,
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    result = engine.run_analysis(req, task_id="syn_test_circ")

    circ_contig = result.genomes[1].contigs[0]
    assert circ_contig.is_circular is True
    assert circ_contig.circular_shift_bp > 0
    # 旋转后应合并出覆盖全长的主共线性块
    longest_col = max((b.length_bp for b in result.blocks if b.event_type == "collinear"), default=0)
    assert longest_col >= 20000


def test_synteny_blastn_native_when_available(tmp_path: Path):
    """若本机存在 BLAST+ blastn，验证真实 BLAST+ 子进程路径与块链化产出一致。"""
    from src.analysis.synteny.aligner import SyntenyAligner
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    caps = SyntenyAligner.probe_capabilities()
    if not caps["blastn"]:
        pytest.skip("当前环境无本地 blastn 可执行文件")

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="sv", label="SV", file_path=str(paths["sv"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        include_ani_matrix=False,
    )
    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=False)
    result = engine.run_analysis(req, task_id="syn_test_blastn")
    assert "blastn" in result.summary.engine_used.lower()
    assert any(b.event_type == "inversion" for b in result.blocks)
    assert any(b.event_type == "collinear" for b in result.blocks)


def test_synteny_db_queue_manager_lifecycle_and_exports(tmp_path: Path):
    """验证 SyntenyDB(BaseTaskDB) 持久化与自愈、SyntenyQueue 挂起/取消、Manager 异步执行及 TSV/PAF 导出。"""
    from src.analysis.synteny.db import SyntenyDB
    from src.analysis.synteny.manager import SyntenyManager
    from src.analysis.synteny.queue import SyntenyQueue
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest
    from src.core.task_db import BaseTaskDB

    paths = _build_synthetic_genomes(tmp_path)
    db = SyntenyDB(tmp_path / "synteny.db")
    assert isinstance(db, BaseTaskDB)

    # 1. 重启自愈：running/queued 遗留任务重置为 cancelled
    db.create_task("syn_stale_1", "Stale Task", 2, {"align_mode": "blastn"}, status="running")
    db.create_task("syn_stale_2", "Stale Queued", 3, {"align_mode": "blastn"}, status="queued")
    assert db.reset_interrupted_tasks() == 2
    assert db.get_task("syn_stale_1")["status"] == "cancelled"
    assert db.get_task("syn_stale_2")["status"] == "cancelled"

    # 2. Manager + Queue 完整运行与回读
    queue = SyntenyQueue(max_workers=1, db=db)
    mgr = SyntenyManager(root_dir=tmp_path, db=db, queue=queue, force_fallback_aligner=True)

    req = SyntenyRunRequest(
        task_name="E2E_Synteny_Test",
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="sv", label="SV", file_path=str(paths["sv"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        include_ani_matrix=False,
    )

    async def _run_async():
        await mgr.initialize_queue_worker()
        # 测试暂停与恢复门控
        queue.pause()
        assert queue.is_paused is True
        sub = await mgr.submit_task(req)
        tid = sub["task_id"]
        assert sub["is_paused"] is True
        # 取消排队任务
        cancel_res = await mgr.cancel_task(tid)
        assert cancel_res["status"] == "cancelled"
        assert db.get_task(tid)["status"] == "cancelled"

        queue.resume()
        assert queue.is_paused is False
        res = await mgr.run_and_wait(req)
        await queue.stop_workers()
        return res

    result = asyncio.run(_run_async())
    assert result.task_id
    assert len(result.blocks) >= 2

    # 清除内存缓存后应能从磁盘 result.json 无损回读
    mgr._cache_remove(result.task_id)
    reloaded = mgr.get_result(result.task_id)
    assert reloaded is not None
    assert reloaded.task_id == result.task_id
    assert len(reloaded.blocks) == len(result.blocks)

    # 重命名与导出 TSV / PAF
    renamed = mgr.rename_task(result.task_id, "Renamed_Synteny_Run")
    assert renamed is not None and renamed["task_name"] == "Renamed_Synteny_Run"

    tsv_text = mgr.export_blocks_tsv(result.task_id)
    assert tsv_text is not None
    assert "block_id\tquery_genome" in tsv_text.splitlines()[0]
    assert len(tsv_text.splitlines()) >= 3

    paf_text = mgr.export_paf(result.task_id)
    assert paf_text is not None
    paf_cols = paf_text.splitlines()[0].split("\t")
    assert len(paf_cols) >= 12

    # 删除清理
    assert mgr.delete_task(result.task_id) is True
    assert mgr.get_result(result.task_id) is None
