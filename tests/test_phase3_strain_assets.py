# -*- coding: utf-8 -*-
"""Phase 3 Wave 3A: 噬菌体样本资产库后端升级与序列库兼容修复离线测试套件。"""
from __future__ import annotations

import ast
import io
import sqlite3
import sys
import urllib.error
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


class _FakeHttpResponse:
    """模拟 safe_urlopen 返回的可上下文关闭响应对象。"""

    def __init__(self, body: str, status: int = 200) -> None:
        self._buf = io.BytesIO(body.encode("utf-8"))
        self.status = status
        self.headers: Dict[str, str] = {"Content-Type": "text/plain; charset=utf-8"}

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._buf.close()


def _create_isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.backend import sequence_db, strain_db
    from src.backend.routes import strains as strains_route

    strain_mgr = strain_db.StrainDBManager(db_path=str(tmp_path / "strain.db"))
    seq_mgr = sequence_db.SequenceDBManager(db_path=str(tmp_path / "sequences.db"))

    monkeypatch.setattr(strain_db, "get_strain_db_manager", lambda: strain_mgr)
    monkeypatch.setattr(sequence_db, "get_sequence_db_manager", lambda: seq_mgr)
    strains_route.invalidate_cache()

    app = FastAPI()
    app.include_router(strains_route.router)
    client = TestClient(app)
    return client, strain_mgr, seq_mgr


def test_strains_route_strictly_forbids_api_server_import() -> None:
    strains_path = project_root / "src" / "backend" / "routes" / "strains.py"
    tree = ast.parse(strains_path.read_text(encoding="utf-8"), filename=str(strains_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module_name = node.module or ""
            assert "api_server" not in module_name
            for alias in node.names:
                assert alias.name != "api_server"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert "api_server" not in alias.name


def test_strain_db_schema_idempotent_and_indexes(tmp_path: Path) -> None:
    from src.backend.strain_db import StrainDBManager

    db_file = tmp_path / "strain.db"
    mgr = StrainDBManager(db_path=str(db_file))
    # 再次初始化应保持幂等无异常
    mgr._init_db()

    with sqlite3.connect(db_file) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        indexes = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }

    assert {"phage_host_assays", "sample_analysis_links", "sample_batches"}.issubset(tables)
    assert {
        "idx_pha_phage",
        "idx_pha_host",
        "idx_sal_sample",
        "idx_sal_task",
        "idx_sb_sample",
    }.issubset(indexes)
    mgr.cleanup()


def test_strain_db_record_detail_and_lightweight_load(tmp_path: Path) -> None:
    from src.backend.strain_db import StrainDBManager

    mgr = StrainDBManager(db_path=str(tmp_path / "strain.db"))
    assert mgr.save_record(
        {
            "id": "phg_1",
            "name": "Phage_Alpha",
            "species": "Klebsiella phage",
            "sampleType": "phage",
            "sequenceType": "WGS",
            "sequence": "ATGCATGCATGC",
            "sampleCode": "PHG00000000001",
        }
    )

    detail = mgr.get_record_by_id("phg_1")
    assert detail is not None
    assert detail["id"] == "phg_1"
    assert detail["name"] == "Phage_Alpha"
    assert detail["sequence"] == "ATGCATGCATGC"
    assert mgr.get_record_by_id("not_exist") is None

    mgr.upsert_host_assay(
        {
            "phage_sample_id": "phg_1",
            "host_name": "K. pneumoniae ATCC 13883",
            "lysis_score": 4,
        }
    )
    mgr.upsert_analysis_link(
        {
            "sample_id": "phg_1",
            "module": "annotation",
            "task_id": "task_1",
            "task_name": "ORF Annotate",
        }
    )
    mgr.upsert_sample_batch(
        {
            "sample_id": "phg_1",
            "batch_code": "B-2026-01",
            "passage_number": 3,
            "current_titer": 1.2e9,
        }
    )

    loaded = mgr.load_all_data()
    assert "records" in loaded and len(loaded["records"]) == 1
    assert "sequence" not in loaded["records"][0]
    assert "phage_host_assays" not in loaded
    assert "sample_analysis_links" not in loaded
    assert "sample_batches" not in loaded
    mgr.cleanup()


def test_host_assays_crud_and_matrix_aggregation(tmp_path: Path) -> None:
    from src.backend.strain_db import StrainDBManager
    from src.figure_studio.data_bridge import parse_numeric_matrix_csv

    mgr = StrainDBManager(db_path=str(tmp_path / "strain.db"))
    mgr.save_records_batch(
        [
            {"id": "p1", "name": "Phage_A", "sampleType": "phage"},
            {"id": "p2", "name": "Phage_B", "sampleType": "phage"},
        ]
    )

    a1 = mgr.upsert_host_assay(
        {
            "phage_sample_id": "p1",
            "host_name": "Host_K1",
            "host_species": "Klebsiella pneumoniae",
            "lysis_score": 4,
            "eop": 1.0,
        }
    )
    assert a1 is not None and a1["id"]

    # 更新同一条 assay
    a1_updated = mgr.upsert_host_assay(
        {
            "id": a1["id"],
            "phageSampleId": "p1",
            "hostName": "Host_K1",
            "hostSpecies": "Klebsiella pneumoniae",
            "lysisScore": 3,
            "eop": 0.85,
        }
    )
    assert a1_updated is not None
    assert a1_updated["id"] == a1["id"]
    assert a1_updated["lysis_score"] == 3

    a2 = mgr.upsert_host_assay(
        {
            "phage_sample_id": "p1",
            "host_name": "Host_E1",
            "host_species": "Escherichia coli",
            "lysis_score": 1,
            "eop": 0.05,
        }
    )
    a3 = mgr.upsert_host_assay(
        {
            "phage_sample_id": "p2",
            "host_name": "Host_K1",
            "host_species": "Klebsiella pneumoniae",
            "lysis_score": 2,
            "eop": 0.4,
        }
    )
    assert a2 is not None and a3 is not None

    filtered = mgr.list_host_assays(phage_sample_id="p1")
    assert len(filtered) == 2
    by_host = mgr.list_host_assays(host_name="Host_K1")
    assert len(by_host) == 2

    matrix_lysis = mgr.build_host_matrix(metric="lysis_score")
    assert matrix_lysis["assay_count"] == 3
    assert matrix_lysis["row_labels"] == ["Phage_A", "Phage_B"]
    assert set(matrix_lysis["col_labels"]) == {"Host_E1", "Host_K1"}
    assert len(matrix_lysis["col_groups"]) == len(matrix_lysis["col_labels"])
    assert matrix_lysis["matrix_csv"].startswith("Phage,")

    # 生成的 CSV 可被 FigureStudio 矩阵解析器直接解析
    r_lbls, c_lbls, vals, _, _ = parse_numeric_matrix_csv(matrix_lysis["matrix_csv"])
    assert r_lbls == matrix_lysis["row_labels"]
    assert c_lbls == matrix_lysis["col_labels"]
    assert len(vals) == 2 and len(vals[0]) == 2

    matrix_eop = mgr.build_host_matrix(phage_ids=["p1"], metric="eop")
    assert matrix_eop["assay_count"] == 2
    assert matrix_eop["row_labels"] == ["Phage_A"]

    with pytest.raises(ValueError):
        mgr.build_host_matrix(metric="invalid_metric")

    assert mgr.delete_host_assay(a2["id"]) is True
    assert len(mgr.list_host_assays(phage_sample_id="p1")) == 1
    mgr.cleanup()


def test_analysis_links_idempotent_upsert_and_batches_crud(tmp_path: Path) -> None:
    from src.backend.strain_db import StrainDBManager

    mgr = StrainDBManager(db_path=str(tmp_path / "strain.db"))
    l1 = mgr.upsert_analysis_link(
        {
            "sample_id": "smp_1",
            "module": "phage_discovery",
            "task_id": "job_100",
            "task_name": "Prophage Scan",
            "status": "running",
            "summary_json": {"regions": 2},
        }
    )
    assert l1 is not None
    # 相同 (sample_id, module, task_id) 再次写入应幂等更新并保留原 id
    l2 = mgr.upsert_analysis_link(
        {
            "sampleId": "smp_1",
            "module": "phage_discovery",
            "taskId": "job_100",
            "taskName": "Prophage Scan v2",
            "status": "completed",
            "summary_json": {"regions": 4},
        }
    )
    assert l2 is not None
    assert l2["id"] == l1["id"]
    assert l2["status"] == "completed"

    links = mgr.list_analysis_links(sample_id="smp_1", module="phage_discovery")
    assert len(links) == 1
    assert mgr.delete_analysis_link(l1["id"]) is True
    assert mgr.list_analysis_links(sample_id="smp_1") == []

    b1 = mgr.upsert_sample_batch(
        {
            "sample_id": "smp_1",
            "batch_code": "P3-20260101",
            "passage_number": 3,
            "initial_titer": 1.0e10,
            "current_titer": 8.5e9,
            "volume_ul": 500.0,
            "storage_temp": "-80C",
        }
    )
    assert b1 is not None
    batches = mgr.list_sample_batches("smp_1")
    assert len(batches) == 1
    assert batches[0]["batch_code"] == "P3-20260101"
    assert mgr.delete_sample_batch(b1["id"]) is True
    assert mgr.list_sample_batches("smp_1") == []
    mgr.cleanup()


def test_cascade_deletes_prevent_orphan_rows(tmp_path: Path) -> None:
    from src.backend.strain_db import StrainDBManager

    mgr = StrainDBManager(db_path=str(tmp_path / "strain.db"))
    mgr.save_freezer({"id": "frz_1", "name": "Freezer-1", "shelves": []})
    mgr.save_records_batch(
        [
            {"id": "s1", "name": "Phage_1", "freezerId": "frz_1"},
            {"id": "s2", "name": "Phage_2", "freezerId": "frz_1"},
            {"id": "s3", "name": "Host_3", "freezerId": "frz_2"},
        ]
    )

    for sid in ("s1", "s2", "s3"):
        mgr.upsert_host_assay({"phage_sample_id": sid, "host_name": "H1", "lysis_score": 2})
        mgr.upsert_analysis_link({"sample_id": sid, "module": "phylo", "task_id": f"t_{sid}"})
        mgr.upsert_sample_batch({"sample_id": sid, "batch_code": f"B_{sid}"})
    # s3 作为 host_strain_id 被 s2 引用
    mgr.upsert_host_assay(
        {"phage_sample_id": "s2", "host_strain_id": "s3", "host_name": "Host_3", "lysis_score": 4}
    )

    # 批量删除 s1
    assert mgr.delete_records_batch(["s1"]) is True
    assert mgr.list_host_assays(phage_sample_id="s1") == []
    assert mgr.list_analysis_links(sample_id="s1") == []
    assert mgr.list_sample_batches("s1") == []

    # 删除冰箱 frz_1 应级联清理 s2
    assert mgr.delete_freezer("frz_1") is True
    assert mgr.list_host_assays(phage_sample_id="s2") == []
    assert mgr.list_analysis_links(sample_id="s2") == []
    assert mgr.list_sample_batches("s2") == []
    # s3 不在 frz_1，应仍然存在
    assert len(mgr.list_sample_batches("s3")) == 1

    # clear_all 应清理剩余所有记录及子表
    assert mgr.clear_all() is True
    assert mgr.list_host_assays() == []
    assert mgr.list_analysis_links() == []
    assert mgr.list_sample_batches("s3") == []
    mgr.cleanup()


def test_sequence_db_camel_and_snake_case_compatibility(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager

    seq_mgr = SequenceDBManager(db_path=str(tmp_path / "sequences.db"))

    # 前端 camelCase 负载（包含 gcContent 与 createdAt）
    ok_camel = seq_mgr.save_sequence(
        {
            "id": "seq_camel",
            "sampleId": "smp_camel_1",
            "sampleCode": "PHG00000000011",
            "seqType": "WGS",
            "title": "CamelCase Phage Genome",
            "sequence": "GCGCATAT",
            "seqLen": 8,
            "gcContent": 50.0,
            "createdAt": "2026-11-30T10:00:00",
        }
    )
    assert ok_camel is True

    # 后端 snake_case 负载（含 seq_len=0 边界）
    ok_snake = seq_mgr.save_sequence(
        {
            "id": "seq_snake",
            "sample_id": "smp_snake_2",
            "sample_code": "PHG00000000022",
            "seq_type": "16S",
            "title": "SnakeCase Marker",
            "sequence": "",
            "seq_len": 0,
            "gc_content": 0.0,
            "created_at": "2026-11-30T11:00:00",
        }
    )
    assert ok_snake is True

    res_camel = seq_mgr.load_sequences_by_sample("smp_camel_1")
    assert len(res_camel) == 1
    assert res_camel[0]["sampleId"] == "smp_camel_1"
    assert res_camel[0]["sampleCode"] == "PHG00000000011"
    assert res_camel[0]["seqType"] == "WGS"
    assert res_camel[0]["seqLen"] == 8
    assert res_camel[0]["gcContent"] == pytest.approx(50.0)
    assert res_camel[0]["createdAt"] == "2026-11-30T10:00:00"

    res_snake = seq_mgr.load_sequences_by_sample("smp_snake_2")
    assert len(res_snake) == 1
    assert res_snake[0]["sampleId"] == "smp_snake_2"
    assert res_snake[0]["seqLen"] == 0
    assert res_snake[0]["gcContent"] == pytest.approx(0.0)


def test_strains_api_new_endpoints_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, strain_mgr, seq_mgr = _create_isolated_app(tmp_path, monkeypatch)
    try:
        # 1. import_text (FASTA 多条，无物理库位逻辑入库)
        r_imp_txt = client.post(
            "/api/strain/import_text",
            json={
                "text": ">Phage_T7 Enterobacteria phage T7\nATGGCTAGCATG\n>Phage_Lambda Enterobacteria phage lambda\nGGCCTTAAGGCC",
                "sampleType": "phage",
                "seqType": "WGS",
            },
        )
        assert r_imp_txt.status_code == 200
        imp_payload = r_imp_txt.json()
        assert imp_payload["success"] is True
        assert imp_payload["count"] == 2
        first_id = imp_payload["records"][0]["id"]

        # 纯序列无 header 入库
        r_imp_raw = client.post(
            "/api/strain/import_text",
            json={"text": "atgcgtacgt", "name": "Raw_Phage"},
        )
        assert r_imp_raw.status_code == 200
        assert r_imp_raw.json()["count"] == 1

        # 非法文本拦截
        r_imp_bad = client.post("/api/strain/import_text", json={"text": "   "})
        assert r_imp_bad.status_code == 400
        r_imp_script = client.post(
            "/api/strain/import_text",
            json={"text": "<script>alert(1)</script>"},
        )
        assert r_imp_script.status_code == 400

        # 2. assays / matrix / links / batches API
        r_assay = client.post(
            "/api/strain/assays",
            json={
                "phage_sample_id": first_id,
                "host_name": "E. coli BL21",
                "host_species": "Escherichia coli",
                "lysis_score": 4,
                "eop": 0.95,
            },
        )
        assert r_assay.status_code == 200
        assay_id = r_assay.json()["item"]["id"]

        r_assays_list = client.get(f"/api/strain/assays?phage_sample_id={first_id}")
        assert r_assays_list.status_code == 200
        assert r_assays_list.json()["total"] == 1

        r_matrix = client.get(f"/api/strain/assays/matrix?metric=lysis_score&phage_ids={first_id}")
        assert r_matrix.status_code == 200
        assert r_matrix.json()["assay_count"] == 1
        assert "Phage,E. coli BL21" in r_matrix.json()["matrix_csv"]

        r_link = client.post(
            "/api/strain/links",
            json={
                "sample_id": first_id,
                "module": "pan_genomics",
                "task_id": "pg_001",
                "task_name": "Pan Run",
            },
        )
        assert r_link.status_code == 200
        link_id = r_link.json()["item"]["id"]
        assert client.get(f"/api/strain/links?sample_id={first_id}").json()["total"] == 1

        r_batch = client.post(
            "/api/strain/batches",
            json={
                "sample_id": first_id,
                "batch_code": "LOT-01",
                "passage_number": 2,
                "current_titer": 5.0e8,
            },
        )
        assert r_batch.status_code == 200
        batch_id = r_batch.json()["item"]["id"]
        assert client.get(f"/api/strain/batches/{first_id}").json()["total"] == 1

        # 3. record detail 包含序列及关联统计
        r_detail = client.get(f"/api/strain/record/{first_id}")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert detail["id"] == first_id
        assert detail["assay_count"] == 1
        assert detail["batch_count"] == 1
        assert detail["link_count"] == 1
        assert len(detail["sequences"]) == 1
        assert detail["sequences"][0]["sampleId"] == first_id
        assert detail["sequences"][0]["sequence"] == "ATGGCTAGCATG"

        assert client.get("/api/strain/record/missing_id").status_code == 404

        # 删除测试
        assert client.delete(f"/api/strain/assays/{assay_id}").json()["success"] is True
        assert client.delete(f"/api/strain/links/{link_id}").json()["success"] is True
        assert client.delete(f"/api/strain/batches/{batch_id}").json()["success"] is True

        # 4. import_ncbi 严格白名单校验与 mock safe_urlopen
        for bad_acc in ("http://127.0.0.1/secret", "../../etc/passwd", "NC_001416&db=evil", "BAD ACC"):
            r_bad_acc = client.post("/api/strain/import_ncbi", json={"accession": bad_acc})
            assert r_bad_acc.status_code == 400

        with patch(
            "src.core.http_guard.safe_urlopen",
            return_value=_FakeHttpResponse(">NC_001416.1 Enterobacteria phage lambda\nGGGCGGCGACCT\n"),
        ) as mock_open:
            r_ncbi = client.post("/api/strain/import_ncbi", json={"accession": "NC_001416.1"})
            assert r_ncbi.status_code == 200
            assert mock_open.call_count == 1
            ncbi_data = r_ncbi.json()
            assert ncbi_data["success"] is True
            assert ncbi_data["accession"] == "NC_001416.1"
            rec_id = ncbi_data["record"]["id"]
            assert len(seq_mgr.load_sequences_by_sample(rec_id)) == 1

        with patch(
            "src.core.http_guard.safe_urlopen",
            side_effect=TimeoutError("NCBI read timed out"),
        ):
            r_timeout = client.post("/api/strain/import_ncbi", json={"accession": "NC_001416.1"})
            assert r_timeout.status_code == 504

        with patch(
            "src.core.http_guard.safe_urlopen",
            side_effect=urllib.error.URLError("DNS error"),
        ):
            r_net_err = client.post("/api/strain/import_ncbi", json={"accession": "NC_001416.1"})
            assert r_net_err.status_code == 502

        with patch(
            "src.core.http_guard.safe_urlopen",
            return_value=_FakeHttpResponse("Nothing has been found"),
        ):
            r_empty = client.post("/api/strain/import_ncbi", json={"accession": "NC_999999.1"})
            assert r_empty.status_code == 404
    finally:
        strain_mgr.cleanup()
