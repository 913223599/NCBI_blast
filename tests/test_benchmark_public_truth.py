# -*- coding: utf-8 -*-
"""公开权威真实真值评测脚本离线单元测试。"""
from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import benchmark_public_truth as bpt


@pytest.mark.offline
def test_dataset_manifest_and_url_whitelist() -> None:
    assert set(bpt.PUBLIC_TRUTH_DATASETS.keys()) == {
        "ecoli_k12_pe100",
        "bpertussis_tohama_gc68",
        "zymo_mock_pe150",
    }
    for ds in bpt.PUBLIC_TRUTH_DATASETS.values():
        bpt.validate_download_url(ds.r1_url)
        bpt.validate_download_url(ds.r2_url)
        bpt.validate_download_url(ds.ref_url)

    # ENA 允许 HTTP 降级
    assert bpt.validate_download_url("http://ftp.sra.ebi.ac.uk/vol1/fastq/a_1.fastq.gz").startswith("http://")
    # 非 ENA 主机强制 HTTPS
    with pytest.raises(ValueError):
        bpt.validate_download_url("http://ftp.ncbi.nlm.nih.gov/insecure.fna.gz")
    with pytest.raises(ValueError):
        bpt.validate_download_url("http://s3.amazonaws.com/insecure.zip")
    # 非白名单主机与非法协议拦截
    with pytest.raises(ValueError):
        bpt.validate_download_url("https://evil.example.com/reads.fq.gz")
    with pytest.raises(ValueError):
        bpt.validate_download_url("file:///etc/passwd")


@pytest.mark.offline
def test_parse_quast_report_tsv_and_markdown(tmp_path: Path) -> None:
    tsv = tmp_path / "report.tsv"
    tsv.write_text(
        "\n".join([
            "Assembly\tngcs",
            "# contigs\t42",
            "Largest contig\t1234567",
            "Total length\t4641000",
            "N50\t450000",
            "NGA50\t440000",
            "Genome fraction (%)\t99.85",
            "Duplication ratio\t1.002",
            "# misassemblies\t0",
            "# local misassemblies\t1",
            "# mismatches per 100 kbp\t1.25",
            "# indels per 100 kbp\t0.15",
            "# N's per 100 kbp\t0.00",
        ]),
        encoding="utf-8",
    )
    parsed = bpt.parse_quast_report_tsv(tsv)
    assert parsed["contigs_ge500"] == 42
    assert parsed["n50"] == 450000
    assert parsed["nga50"] == 440000
    assert parsed["genome_fraction_pct"] == 99.85
    assert parsed["misassemblies"] == 0

    md = bpt.render_markdown_summary([
        {
            "dataset": "ecoli_k12_pe100",
            "engine": "ngcs",
            "status": "OK",
            "wall_s": 12.3,
            "max_rss_mb": 512.0,
            "fasta_stats": {"circular_contigs": 1},
            "quast": parsed,
        }
    ])
    assert "| ecoli_k12_pe100 | ngcs | OK | 12.3 | 512.0 | 42 |" in md
    assert "| 1 |" in md


@pytest.mark.offline
def test_extract_zymo_reference_zip_safe_and_splits_eukaryotes(tmp_path: Path) -> None:
    good_zip = tmp_path / "zymo.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("Zymo/Genomes/Bacillus_subtilis.fasta", ">chr1\nACGTACGT\n")
        zf.writestr("Zymo/Genomes/Saccharomyces_cerevisiae.fasta", ">yeast1\nGGGGCCCC\n")
        zf.writestr("Zymo/Genomes/Cryptococcus_neoformans.fasta", ">yeast2\nATATATAT\n")
        zf.writestr("Zymo/16S/Bacillus_16S.fasta", ">rrn\nTTTT\n")
        zf.writestr("__MACOSX/._junk.fasta", ">bad\nAAAA\n")

    ref_out = tmp_path / "ref.fasta"
    merged, excluded = bpt.extract_zymo_reference_zip(good_zip, ref_out, tmp_path / "ext")
    assert merged == ["Bacillus_subtilis.fasta"]
    assert excluded == ["Cryptococcus_neoformans.fasta", "Saccharomyces_cerevisiae.fasta"]
    text = ref_out.read_text(encoding="utf-8")
    assert "Bacillus_subtilis__chr1" in text
    assert "yeast1" not in text
    assert "yeast2" not in text
    assert "rrn" not in text

    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../escape.fasta", ">bad\nACGT\n")
    with pytest.raises(ValueError):
        bpt.extract_zymo_reference_zip(slip_zip, tmp_path / "ref2.fasta", tmp_path / "ext2")


@pytest.mark.offline
def test_download_file_range_resume_and_md5_guard(tmp_path: Path) -> None:
    payload = b"\x1f\x8b" + (b"ACGT" * 600)
    expected_md5 = hashlib.md5(payload).hexdigest()
    dest = tmp_path / "reads_1.fastq.gz"
    part = tmp_path / "reads_1.fastq.gz.part"
    part.write_bytes(payload[:1000])
    requested_ranges: list[tuple[int, int]] = []

    def _fake_fetch(_url: str, start: int, end: int, *, timeout: int) -> bytes:
        del timeout
        requested_ranges.append((start, end))
        return payload[start : end + 1]

    with (
        patch("scripts.benchmark_public_truth._probe_remote_range", return_value=(len(payload), True)),
        patch("scripts.benchmark_public_truth._fetch_range_chunk", side_effect=_fake_fetch),
    ):
        out = bpt._download_file(
            "http://ftp.sra.ebi.ac.uk/vol1/fastq/test/reads_1.fastq.gz",
            dest,
            expected_md5=expected_md5,
            chunk_bytes=512,
        )

    assert out == dest
    assert dest.read_bytes() == payload
    assert requested_ranges[0][0] == 1000
    assert not part.exists()

    bad_dest = tmp_path / "bad_1.fastq.gz"
    bad_part = tmp_path / "bad_1.fastq.gz.part"
    with (
        patch("scripts.benchmark_public_truth._probe_remote_range", return_value=(len(payload), True)),
        patch("scripts.benchmark_public_truth._fetch_range_chunk", side_effect=_fake_fetch),
        pytest.raises(RuntimeError, match="md5_mismatch"),
    ):
        bpt._download_file(
            "http://ftp.sra.ebi.ac.uk/vol1/fastq/test/bad_1.fastq.gz",
            bad_dest,
            expected_md5="0" * 32,
            chunk_bytes=1024,
        )
    assert not bad_dest.exists()
    assert not bad_part.exists()
