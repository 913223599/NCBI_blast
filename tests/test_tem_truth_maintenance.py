# -*- coding: utf-8 -*-
"""TEM 真值表校验、数据获取与增量维护离线回归测试。"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.offline


def _write_tsv(path: Path, rows: list[dict[str, str]]) -> None:
    headers = [
        "suite",
        "name",
        "accession",
        "morphotype",
        "tem_nm",
        "tem_range",
        "state",
        "includes_baseplate",
        "method",
        "doi",
        "verification_status",
        "notes",
    ]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, delimiter="\t")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _sample_row(**overrides: str) -> dict[str, str]:
    base = {
        "suite": "suite_t24",
        "name": "DemoPhage",
        "accession": "NC_999999",
        "morphotype": "Myoviridae-like",
        "tem_nm": "140.0",
        "tem_range": "140",
        "state": "extended",
        "includes_baseplate": "no",
        "method": "TEM",
        "doi": "10.1128/JVI.00001-24",
        "verification_status": "verified",
        "notes": "Demo verified row",
    }
    base.update(overrides)
    return base


def test_validate_tem_truth_tsv_catches_duplicates_bad_doi_and_suite_e_overlap(tmp_path: Path) -> None:
    """validate_tem_truth_tsv 必须识别重复 accession、非法 DOI 及与 Suite E 重叠。"""
    from scripts.maintain_tem_truth_dataset import validate_tem_truth_tsv

    manifest_path = tmp_path / "suite_e_manifest.json"
    manifest_path.write_text(
        json.dumps({"entries": [{"acc": "NC_OVERLAP"}]}),
        encoding="utf-8",
    )

    good_rows = [
        _sample_row(suite="suite_b", accession=f"NC_B{i}") for i in range(30)
    ] + [
        _sample_row(suite="suite_d", accession=f"NC_D{i}") for i in range(22)
    ]
    tsv_path = tmp_path / "tem_truth.tsv"
    _write_tsv(tsv_path, good_rows)
    ok_res = validate_tem_truth_tsv(tsv_path, manifest_path)
    assert ok_res["valid"] is True
    assert ok_res["verified_count"] == 52

    bad_rows = list(good_rows) + [
        _sample_row(accession="NC_B0"),
        _sample_row(accession="NC_BAD_DOI", doi="not-a-doi"),
        _sample_row(accession="NC_OVERLAP"),
    ]
    _write_tsv(tsv_path, bad_rows)
    bad_res = validate_tem_truth_tsv(tsv_path, manifest_path)
    assert bad_res["valid"] is False
    joined_err = "\n".join(bad_res["errors"])
    assert "NC_B0" in joined_err
    assert "NC_BAD_DOI" in joined_err
    assert "NC_OVERLAP" in joined_err


def test_fetch_tem_truth_genomes_downloads_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fetch_tem_truth_genomes 支持断点跳过与 NCBI FASTA 原子落盘及 manifest 更新。"""
    from scripts import maintain_tem_truth_dataset as mod

    tsv_path = tmp_path / "tem_truth.tsv"
    _write_tsv(
        tsv_path,
        [
            _sample_row(accession="NC_001001", name="PhageA", verification_status="verified"),
            _sample_row(accession="NC_001002", name="PhageB", verification_status="unverified", doi="10.1000/test"),
        ],
    )
    out_dir = tmp_path / "genomes"
    out_dir.mkdir()
    existing_fa = out_dir / "NC_001001.fasta"
    existing_fa.write_text(">NC_001001\n" + ("ATGC" * 1500) + "\n", encoding="utf-8")

    # 覆盖场景：一个已缓存跳过，一个强制待下载
    _write_tsv(
        tsv_path,
        [
            _sample_row(accession="NC_001001", name="PhageA", verification_status="verified"),
            _sample_row(accession="NC_001003", name="PhageC", verification_status="verified"),
        ],
    )

    calls: list[str] = []

    def fake_safe_urlopen(req: Any, **_kwargs: Any) -> io.BytesIO:
        url = getattr(req, "full_url", str(req))
        calls.append(url)
        fasta_body = ">NC_001003.1 Demo\n" + ("ACGT" * 1600) + "\n"
        return io.BytesIO(fasta_body.encode("utf-8"))

    monkeypatch.setattr(mod, "safe_urlopen", fake_safe_urlopen)
    res = mod.fetch_tem_truth_genomes(tsv_path, out_dir, verified_only=True, sleep_sec=0.0)
    assert res["skipped"] == 1
    assert res["downloaded"] == 1
    assert res["failed"] == []
    assert len(calls) == 1
    assert (out_dir / "NC_001003.fasta").is_file()
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["genomes"]) == 2
