# -*- coding: utf-8 -*-
"""检测报告模块：AI 三通道、生工联动、旧目录迁移与 API 路由离线单测。"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.offline


def test_ai_probe_verify_and_extension_zip(tmp_path) -> None:
    from src.analysis.detection_report import ai_bridge as AB
    from src.analysis.detection_report import ai_probe as AP

    provider = {"id": "deepseek", "name": "DeepSeek", "url": "https://chat.deepseek.com/"}
    job = AP.make_probe(provider, "2026-12-29T10:00:00+08:00")
    assert job["id"].startswith("DRPT-") or job["id"].startswith("QCHI-")

    bad_reply = json.dumps(
        {"task_id": job["id"], "nonce": "wrong", "answer": job["probe_answer"], "ack": "通信回包"}
    )
    ok, msg, _ = AP.verify_reply(bad_reply, job)
    assert ok is False and "随机码" in msg

    good_reply = json.dumps(
        {"task_id": job["id"], "nonce": job["probe_nonce"], "answer": job["probe_answer"], "ack": "清池通信回包"}
    )
    ok, _, ev = AP.verify_reply(good_reply, job)
    assert ok is True and ev is not None

    bridge = AB.ReplyBridge(tmp_path / "ai_bridge.json")
    pair = bridge.pair()
    zip_bytes = bridge.build_extension_zip(api_port=9123, pairing_code=pair["pairing_code"])
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        service_js = zf.read("service.js").decode("utf-8")
        bootstrap_js = zf.read("bootstrap.js").decode("utf-8")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert "9123" in service_js
    assert pair["pairing_code"] in bootstrap_js
    assert any("9123" in hp for hp in manifest["host_permissions"])


def test_ai_llm_client_validates_url_and_parses_structured_reply() -> None:
    from src.analysis.detection_report import ai_llm_client as ALC

    with pytest.raises(ValueError):
        ALC.generate_knowledge_via_llm(
            prompt="hello",
            task_id="QCHI-" + "a" * 24,
            api_key="sk-test",
            model="gpt-4o-mini",
            base_url="file:///etc/passwd",
        )

    mock_json = {
        "schema_version": "QCHI-KNOWLEDGE-1.1",
        "task_id": "QCHI-" + "a" * 24,
        "interpretation": [
            {"topic": "检出意义", "text": "本批样本检出维氏气单胞菌相关序列。"},
            {"topic": "菌群背景", "text": ""},
            {"topic": "样本关联", "text": ""},
        ],
        "limitations": [
            {"topic": "鉴定分辨率", "text": "16S rRNA序列比对提供候选鉴定线索。"},
            {"topic": "定量与比较边界", "text": ""},
            {"topic": "质控与资料完整性", "text": ""},
        ],
        "recommendations": [
            {"topic": "优先复核", "text": "建议复核候选菌株并核对质控记录。"},
            {"topic": "补充证据", "text": ""},
            {"topic": "结果使用", "text": ""},
        ],
        "references": [],
    }
    with patch.object(ALC, "_call_openai_compatible", return_value=json.dumps(mock_json, ensure_ascii=False)):
        res = ALC.generate_knowledge_via_llm(
            prompt="test prompt",
            task_id=mock_json["task_id"],
            api_key="sk-test",
            model="deepseek-chat",
            base_url="https://api.deepseek.com/v1",
        )
    assert res["recognition"]["complete"] is True


def test_legacy_migrator_copies_readonly_and_externalizes_photos(tmp_path) -> None:
    Image = pytest.importorskip("PIL.Image")
    from src.analysis.detection_report.legacy_migrator import migrate_legacy_directory

    legacy_root = tmp_path / "legacy_src"
    (legacy_root / "报告生成工具" / "data" / "knowledge").mkdir(parents=True)
    (legacy_root / "报告生成工具" / "assets" / "evidence").mkdir(parents=True)

    im = Image.new("RGB", (60, 40), (10, 150, 90))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    jpg_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    legacy_project = {
        "schema": 1,
        "project_id": "c" * 32,
        "created": "2026-10-01T10:00:00+08:00",
        "modified": "2026-10-02T10:00:00+08:00",
        "source_name": "old.csv",
        "source_sha256": "1" * 64,
        "meta": {"title": "旧项目", "species": "牛蛙"},
        "rows": [
            {
                "id": "S1-1",
                "group": "S1",
                "species": "维氏气单胞菌",
                "latin": "Aeromonas veronii",
                "distribution": "维氏气单胞菌(100%)",
                "identity": 99.6,
                "evalue": "0",
                "accession": "NR_1",
                "title": "",
                "query": "q1",
                "raw": {},
                "tag": "重点关注",
                "note": "",
                "reviewed": True,
                "included": True,
                "exclude_reason": "",
                "flags": [],
            }
        ],
        "groups": {
            "S1": {
                "id": "S1",
                "name": "",
                "category": "牛蛙",
                "pond": "A1",
                "phase": "待确认",
                "label": "",
                "scope": "include",
                "confirmed": True,
                "reason": "",
            }
        },
        "photos": [
            {
                "id": "d" * 32,
                "filename": "inline.jpg",
                "mime": "image/jpeg",
                "data": jpg_b64,
                "width": 60,
                "height": 40,
                "sha256": __import__("hashlib").sha256(buf.getvalue()).hexdigest(),
                "record_ids": ["S1-1"],
                "kind": "plate",
                "caption": "旧内联图",
                "included": True,
            }
        ],
        "knowledge": {"reference_mode": "cited", "references": [], "approved": False},
        "audit": [],
    }
    legacy_file = legacy_root / "报告生成工具" / "data" / f"{'c' * 32}.json"
    legacy_file.write_text(json.dumps(legacy_project, ensure_ascii=False), encoding="utf-8")
    (legacy_root / "报告生成工具" / "data" / "knowledge" / "animal_library.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "records": {
                    "r1": {
                        "id": "r1",
                        "latin": "Aeromonas veronii",
                        "host": "牛蛙",
                        "category": "特种养殖",
                        "kind": "pathogen",
                        "active": True,
                    }
                },
                "memories": {
                    "m1": {
                        "id": "m1",
                        "latin": "Aeromonas veronii",
                        "host": "牛蛙",
                        "tag": "重点关注",
                        "active": True,
                    }
                },
                "audit": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_root / "报告生成工具" / "assets" / "evidence" / "paper_demo.xml").write_text("<doc/>", encoding="utf-8")

    target_storage = tmp_path / "new_storage"
    result = migrate_legacy_directory(legacy_root, target_storage=target_storage)
    assert result["projects_migrated"] == 1
    assert result["photos_externalized"] == 1
    assert result["evidence_docs_copied"] == 1
    assert result["records_merged"] == 1
    assert result["memories_merged"] == 1
    # 源目录完好无损
    assert legacy_file.is_file()
    migrated_json = json.loads((target_storage / "projects" / f"{'c' * 32}.json").read_text(encoding="utf-8"))
    assert "data" not in migrated_json["photos"][0]
    assert (target_storage / "photos" / ("c" * 32) / f"{'d' * 32}.jpg").is_file()


def test_sangon_bridge_and_delete_last6_verification(tmp_path) -> None:
    from src.analysis.detection_report.project_store import ProjectStore
    from src.analysis.detection_report.sangon_bridge import import_from_sangon_order

    order_dir = tmp_path / "20261229_order1"
    order_dir.mkdir()
    csv_path = order_dir / "16S鉴定结果.csv"
    csv_path.write_text(
        "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),原始鉴定概率分布(拉丁文),分类/菌株信息,基因/序列库,相似度 (Identity),E值,访问号,详细标题\n"
        "2801-1,q1,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,Aeromonas veronii(100%),Aeromonas,16S,99.80%,0.00E+00,NR_118947.1,desc\n",
        encoding="utf-8-sig",
    )

    store = ProjectStore(tmp_path / "storage")
    project = import_from_sangon_order(order_dir, store=store)
    assert project["source_sangon_order"] == "20261229_order1"
    assert len(project["rows"]) == 1

    pid = project["project_id"]
    with pytest.raises(ValueError, match="末 6 位"):
        store.delete_project(pid, confirm_suffix="000000")
    store.delete_project(pid, confirm_suffix=pid[-6:])
    assert store.list_projects() == []


def test_sangon_bridge_reads_blast_subdir_and_sequencing_failed_rows(tmp_path) -> None:
    from src.analysis.detection_report.project_store import ProjectStore
    from src.analysis.detection_report.sangon_bridge import import_from_sangon_order

    order_dir = tmp_path / "20261224_2140642333"
    blast_dir = order_dir / "BLAST结果"
    blast_dir.mkdir(parents=True)
    csv_path = blast_dir / "16S鉴定结果.csv"
    rows = [
        "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),原始鉴定概率分布(拉丁文),分类/菌株信息,基因/序列库,相似度 (Identity),E值,访问号,详细标题",
        ",-1,地衣芽孢杆菌,地衣芽孢杆菌(100%),Bacillus licheniformis,Bacillus licheniformis(100%),Bacillus,16S,99.50%,0.00E+00,NR_1,t1",
        ",-2,皮特不动杆菌,皮特不动杆菌(100%),Acinetobacter pittii,Acinetobacter pittii(100%),Acinetobacter,16S,99.20%,0.00E+00,NR_2,t2",
        ",-3,粪肠球菌,粪肠球菌(100%),Enterococcus faecium,Enterococcus faecium(100%),Enterococcus,16S,99.10%,0.00E+00,NR_3,t3",
        ",-4,乳酸乳球菌,乳酸乳球菌(100%),Lactococcus lactis,Lactococcus lactis(100%),Lactococcus,16S,99.30%,0.00E+00,NR_4,t4",
        ",-5,测序失败 浓度低,-,测序失败,-,,,-,-,-,",
        ",-6,肺炎克雷伯菌,肺炎克雷伯菌(100%),Klebsiella pneumoniae,Klebsiella pneumoniae(100%),Klebsiella,16S,99.60%,0.00E+00,NR_6,t6",
        ",-7,测序失败 已测序2次，建议重新送样 重新反应,-,测序失败,-,,,-,-,-,",
        ",-8,测序失败 浓度低,-,测序失败,-,,,-,-,-,",
    ]
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8-sig")

    store = ProjectStore(tmp_path / "storage")
    project = import_from_sangon_order(order_dir, store=store)
    assert project["source_sangon_order"] == "20261224_2140642333"
    assert len(project["rows"]) == 8
    failed_rows = [r for r in project["rows"] if r["id"] in ("-5", "-7", "-8")]
    assert len(failed_rows) == 3
    for fr in failed_rows:
        assert fr["identity"] is None
        assert fr["flags"] == ["测序失败", "未匹配"]


def test_detection_report_routes_overview_and_demo(tmp_path) -> None:
    from src.backend.routes.other_tools_modules import detection_report_routes as routes

    with patch.object(routes, "get_storage_root", return_value=tmp_path):
        overview = asyncio.run(routes.get_overview())
        assert "projects" in overview
        assert "config" in overview
        demo = asyncio.run(routes.load_demo_project())
        assert demo["project"]["rows"]
        assert Path(tmp_path / "projects" / f"{demo['project']['project_id']}.json").is_file()
