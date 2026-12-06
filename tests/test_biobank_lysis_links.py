# -*- coding: utf-8 -*-
"""菌毒种库噬菌体 ⇄ 菌株裂解双向关联：持久化、去重、编辑、解除与接口验证。"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _seed_records(db_path: Path) -> None:
    from src.backend.strain_db import StrainDBManager

    mgr = StrainDBManager(db_path=db_path)
    mgr.save_records_batch(
        [
            {
                "id": "rec_phage_t4",
                "name": "T4 Phage",
                "sampleCode": "PHG-T4",
                "sampleType": "Phage",
                "species": "Escherichia phage T4",
            },
            {
                "id": "rec_phage_p1",
                "name": "P1 Phage",
                "sampleCode": "PHG-P1",
                "sampleType": "Phage",
                "species": "Escherichia phage P1",
            },
            {
                "id": "rec_host_k12",
                "name": "E. coli K12",
                "sampleCode": "BAC-K12",
                "sampleType": "Bacteria",
                "species": "Escherichia coli",
                "strain": "K12",
            },
            {
                "id": "rec_host_b",
                "name": "E. coli B",
                "sampleCode": "BAC-B",
                "sampleType": "Bacteria",
                "species": "Escherichia coli",
                "strain": "B",
            },
        ]
    )
    mgr.cleanup()


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tuple[TestClient, Any]:
    from src.backend import strain_db
    from src.backend.routes import biobank_matching as biobank_route

    mgr = strain_db.StrainDBManager(db_path=str(tmp_path / "strain.db"))
    monkeypatch.setattr(strain_db, "get_strain_db_manager", lambda: mgr)

    app = FastAPI()
    app.include_router(biobank_route.router)
    return TestClient(app), mgr


def test_lysis_links_are_bidirectional_and_deduplicated(tmp_path: Path) -> None:
    """同一 phage+host 对重复登记应更新而非新增，且双向均可查询。"""
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    _seed_records(db_path)
    store = MatchingStore(db_path=db_path)

    first = store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [
                {"record_id": "rec_host_k12", "lysis_score": 3, "eop": 0.85, "notes": "clear plaques"},
                {"record_id": "rec_host_b", "lysis_score": 1},
            ],
        }
    )
    assert first["created_count"] == 2
    assert first["updated_count"] == 0
    assert first["skipped_count"] == 0

    again = store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [
                {"record_id": "rec_host_k12", "lysis_score": 2, "eop": 0.42, "notes": "updated"},
            ],
        }
    )
    assert again["created_count"] == 0
    assert again["updated_count"] == 1
    assert again["items"][0]["id"] == first["items"][0]["id"]
    assert len(store.list_assays(phage_sample_id="rec_phage_t4", host_strain_id="rec_host_k12")) == 1

    phage_view = store.list_lysis_links("rec_phage_t4")
    assert phage_view["count"] == 2
    assert phage_view["as_host"] == []
    partners = {item["partner_id"]: item for item in phage_view["as_phage"]}
    assert set(partners) == {"rec_host_k12", "rec_host_b"}
    assert partners["rec_host_k12"]["partner_name"] == "E. coli K12"
    assert partners["rec_host_k12"]["partner_sample_code"] == "BAC-K12"
    assert partners["rec_host_k12"]["partner_species"] == "Escherichia coli"
    assert partners["rec_host_k12"]["lysis_score"] == 2
    assert partners["rec_host_k12"]["eop"] == pytest.approx(0.42)
    assert partners["rec_host_k12"]["notes"] == "updated"

    host_view = store.list_lysis_links("rec_host_k12")
    assert host_view["as_phage"] == []
    assert len(host_view["as_host"]) == 1
    host_link = host_view["as_host"][0]
    assert host_link["partner_id"] == "rec_phage_t4"
    assert host_link["partner_name"] == "T4 Phage"
    assert host_link["partner_type"] == "phage"


def test_save_lysis_links_from_strain_anchor_and_skip_invalid(tmp_path: Path) -> None:
    """从菌株发起登记时自动反转为 phage→host，并跳过自身/未知/重复目标。"""
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    _seed_records(db_path)
    store = MatchingStore(db_path=db_path)

    result = store.save_lysis_links(
        {
            "anchor_type": "strain",
            "anchor_record_id": "rec_host_b",
            "targets": [
                {"record_id": "rec_phage_p1", "lysis_score": 3, "eop": 0.5},
                {"record_id": "rec_host_b"},
                {"record_id": "rec_phage_p1"},
                {"record_id": "missing_record"},
            ],
        }
    )
    assert result["created_count"] == 1
    assert result["updated_count"] == 0
    assert result["skipped_count"] == 3
    reasons = {item["reason"] for item in result["skipped"]}
    assert "发起方与目标不能相同" in reasons
    assert "同一批次重复目标" in reasons
    assert "目标记录不存在" in reasons

    stored = store.list_assays(phage_sample_id="rec_phage_p1", host_strain_id="rec_host_b")
    assert len(stored) == 1
    assert stored[0]["host_name"] == "E. coli B"
    assert stored[0]["source_type"] == "manual_link"

    host_view = store.list_lysis_links("rec_host_b")
    assert len(host_view["as_host"]) == 1
    assert host_view["as_host"][0]["partner_id"] == "rec_phage_p1"

    with pytest.raises(ValueError):
        store.save_lysis_links({"anchor_type": "unknown", "anchor_record_id": "rec_host_b", "targets": []})
    with pytest.raises(ValueError):
        store.save_lysis_links({"anchor_type": "phage", "anchor_record_id": "missing", "targets": []})


def test_lysis_link_summary_and_delete(tmp_path: Path) -> None:
    """汇总计数供列表展示，解除关联后双方视图与汇总同步收敛。"""
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    _seed_records(db_path)
    store = MatchingStore(db_path=db_path)

    store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [{"record_id": "rec_host_k12"}, {"record_id": "rec_host_b"}],
        }
    )
    store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_p1",
            "targets": [{"record_id": "rec_host_b"}],
        }
    )

    summary = store.get_lysis_link_summary()
    assert summary["as_phage"]["rec_phage_t4"] == 2
    assert summary["as_phage"]["rec_phage_p1"] == 1
    assert summary["as_host"]["rec_host_b"] == 2
    assert summary["total_links"] == 3

    link = store.list_lysis_links("rec_host_k12")["as_host"][0]
    assert link["partner_id"] == "rec_phage_t4"
    assert store.delete_lysis_link(link["assay_id"]) is True
    assert store.delete_lysis_link("missing_assay") is False

    after = store.list_lysis_links("rec_host_k12")
    assert after["count"] == 0
    remaining_summary = store.get_lysis_link_summary()
    assert remaining_summary["as_host"].get("rec_host_k12") is None
    assert remaining_summary["as_phage"]["rec_phage_t4"] == 1
    assert remaining_summary["as_phage"]["rec_phage_p1"] == 1


def test_lysis_link_routes_list_save_edit_and_unlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FastAPI 薄路由：查询、批量登记、编辑回显、汇总与解除。"""
    _seed_records(tmp_path / "strain.db")
    client, _mgr = _make_app(tmp_path, monkeypatch)

    empty = client.get("/api/biobank/matching/links", params={"record_id": "rec_phage_t4"})
    assert empty.status_code == 200
    assert empty.json()["count"] == 0

    saved = client.post(
        "/api/biobank/matching/links/batch",
        json={
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [{"record_id": "rec_host_k12", "lysis_score": 3, "eop": 0.9}],
        },
    )
    assert saved.status_code == 200
    payload = saved.json()
    assert payload["success"] is True
    assert payload["created_count"] == 1
    assay_id = payload["items"][0]["id"]

    listed = client.get("/api/biobank/matching/links", params={"record_id": "rec_host_k12"})
    assert listed.status_code == 200
    body = listed.json()
    assert body["as_host"][0]["partner_id"] == "rec_phage_t4"
    assert body["as_host"][0]["assay_id"] == assay_id

    edited = client.post(
        "/api/biobank/matching/links/batch",
        json={
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [{"record_id": "rec_host_k12", "lysis_score": 1, "notes": "weak lysis"}],
        },
    )
    assert edited.status_code == 200
    assert edited.json()["updated_count"] == 1

    summary = client.get("/api/biobank/matching/links/summary")
    assert summary.status_code == 200
    assert summary.json()["as_phage"]["rec_phage_t4"] == 1

    deleted = client.delete(f"/api/biobank/matching/links/{assay_id}")
    assert deleted.status_code == 200
    assert deleted.json()["success"] is True
    assert client.get("/api/biobank/matching/links", params={"record_id": "rec_phage_t4"}).json()["count"] == 0

    missing = client.get("/api/biobank/matching/links", params={"record_id": "  "})
    assert missing.status_code in (400, 422)


def test_lysis_links_clear_fields_grade_score_sync_and_role_guards(tmp_path: Path) -> None:
    """编辑关联可清空 EOP/备注、仅改等级重算分值不残留冲突等级，且拦截同角色配对。"""
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    _seed_records(db_path)
    store = MatchingStore(db_path=db_path)

    # 1. 初次登记含 eop / notes / spot_grade=++ (分值 3)
    store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [
                {"record_id": "rec_host_k12", "spot_grade": "++", "eop": 0.85, "notes": "初始备注"},
            ],
        }
    )

    # 2. 仅更新 spot_grade="CL" 且显式传 None 清空 eop/notes -> lysis_score 应同步为 4 且旧值清空
    store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [
                {"record_id": "rec_host_k12", "spot_grade": "CL", "eop": None, "notes": "   "},
            ],
        }
    )
    links = store.list_lysis_links("rec_phage_t4")["as_phage"]
    assert len(links) == 1
    assert links[0]["spot_grade"] == "CL"
    assert links[0]["lysis_score"] == 4
    assert links[0]["eop"] is None
    assert links[0]["notes"] is None

    # 3. 仅更新 lysis_score=1 不传 spot_grade -> 冲突旧等级 CL 应清空为 None
    store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [
                {"record_id": "rec_host_k12", "lysis_score": 1},
            ],
        }
    )
    updated_links = store.list_lysis_links("rec_phage_t4")["as_phage"]
    assert updated_links[0]["lysis_score"] == 1
    assert updated_links[0]["spot_grade"] is None

    # 4. 发起方样本类型与方向冲突时抛 ValueError；同角色目标应被跳过不写入
    with pytest.raises(ValueError, match="样本类型"):
        store.save_lysis_links(
            {
                "anchor_type": "phage",
                "anchor_record_id": "rec_host_k12",
                "targets": [{"record_id": "rec_host_b"}],
            }
        )

    mixed = store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "rec_phage_t4",
            "targets": [{"record_id": "rec_phage_p1", "spot_grade": "++"}],
        }
    )
    assert mixed["created_count"] == 0
    assert mixed["skipped_count"] == 1
    assert "样本类型" in mixed["skipped"][0]["reason"]
