# -*- coding: utf-8 -*-
"""
Biobank 新规则批量保藏、空缺优先算号、16S 序列联动、远端写回状态机与路由离线测试。
"""
from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline

_STANDARD_19_HEADERS: List[str] = [
    "编号",
    "标识",
    "种名",
    "保存位置",
    "入库时间",
    "菌株来源",
    "宿主样本",
    "毒力基因",
    "最适培养温度",
    "选择性平板1菌落特征",
    "选择性平板2菌落特征",
    "氧化酶实验",
    "触媒实验",
    "是否验证",
    "是否测序",
    "是否为扩增宿主",
    "原编号（其他来源需填）",
    "能否被裂解",
    "裂解phage编号",
]


def _col_letter(idx: int) -> str:
    res = ""
    num = idx + 1
    while num > 0:
        num, rem = divmod(num - 1, 26)
        res = chr(65 + rem) + res
    return res


def _build_minimal_xlsx(path: Path, sheets: List[Tuple[str, List[List[Any]]]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    content_types_overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ]
    workbook_sheets = []
    workbook_rels = []

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="application/vnd.openxmlformats-officedocument.spreadsheetml.relationships" Target="xl/workbook.xml"/>'
            "</Relationships>".replace(
                "spreadsheetml.relationships",
                "officeDocument/2006/relationships/officeDocument",
            ),
        )
        for s_idx, (title, rows) in enumerate(sheets, start=1):
            content_types_overrides.append(
                f'<Override PartName="/xl/worksheets/sheet{s_idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            workbook_sheets.append(
                f'<sheet name="{escape(title)}" sheetId="{s_idx}" r:id="rId{s_idx}"/>'
            )
            workbook_rels.append(
                f'<Relationship Id="rId{s_idx}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{s_idx}.xml"/>'
            )
            row_xml_parts: List[str] = []
            for r_idx, row in enumerate(rows, start=1):
                cells_xml: List[str] = []
                for c_idx, val in enumerate(row):
                    if val is None or val == "":
                        continue
                    ref = f"{_col_letter(c_idx)}{r_idx}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        cells_xml.append(f'<c r="{ref}"><v>{val}</v></c>')
                    else:
                        cells_xml.append(
                            f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>'
                        )
                row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')
            zf.writestr(
                f"xl/worksheets/sheet{s_idx}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>',
            )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'{"".join(content_types_overrides)}</Types>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{"".join(workbook_rels)}</Relationships>',
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{"".join(workbook_sheets)}</sheets></workbook>',
        )
    return path


def _sample_workbook_sheets() -> List[Tuple[str, List[List[Any]]]]:
    return [
        ("编码汇总", [["属码", "中文属名"], ["HJBV", "弧菌属"]]),
        (
            "HJBV",
            [
                _STANDARD_19_HEADERS,
                ["示例：HJBV0000", "-", "Vibrio example", "HJBV-AA-00~00"],
                ["HJBV0001", "-", "Vibrio parahaemolyticus", "HJBV-AA-01~03", 46269, "水产养殖"],
            ],
        ),
        (
            "杂菌",
            [
                _STANDARD_19_HEADERS,
                ["ZJ0001", "-", "Unknown sp.", "ZJ-AA-01~03", "2026-09-06", "实验"],
            ],
        ),
    ]


def test_serial_to_box_location_and_genus_resolution() -> None:
    from src.backend.services.biobank.preservation_allocator import (
        resolve_species_to_genus,
        serial_to_box_location,
        suggest_genus_code,
    )
    from src.backend.services.biobank.strain_sheet_normalizer import BUILTIN_GENUS_RULES

    assert serial_to_box_location("HJBV", 1) == {
        "sample_code": "HJBV0001",
        "genus_code": "HJBV",
        "serial_number": 1,
        "box_code": "AA",
        "box_id": "HJBV-AA",
        "slot_range": "01~03",
        "tube_slots": ["01", "02", "03"],
        "position": "HJBV-AA-01~03",
    }
    assert serial_to_box_location("HJBV", 33)["position"] == "HJBV-AA-97~99"
    assert serial_to_box_location("HJBV", 34)["position"] == "HJBV-AB-01~03"
    assert serial_to_box_location("HJBV", 126)["position"] == "HJBV-AD-79~81"
    assert serial_to_box_location("QDBA", 156)["position"] == "QDBA-AE-70~72"
    assert serial_to_box_location("ZJ", 3)["position"] == "ZJ-AA-07~09"
    assert serial_to_box_location("HJBV", 26 * 33 + 1)["box_code"] == "BA"

    rules = [
        {"genus_code": c, "genus_cn": cn, "genus_latin": lat, "sheet_name": sh}
        for c, cn, lat, sh in BUILTIN_GENUS_RULES
    ]
    matched_aer = resolve_species_to_genus("维氏气单胞菌", "Aeromonas veronii", rules)
    assert matched_aer["matched"] is True
    assert matched_aer["genus_code"] == "QDBA"

    matched_cn = resolve_species_to_genus("肠道沙门氏菌", "", rules)
    assert matched_cn["matched"] is True
    assert matched_cn["genus_code"] == "SMBS"

    unknown = resolve_species_to_genus("假交替单胞菌属", "Pseudoalteromonas sp.", rules)
    assert unknown["matched"] is False
    assert unknown["genus_code"] == "ZJ"
    assert unknown["sheet_name"] == "杂菌"
    assert unknown["suggested_rule"]["suggested_code"].startswith("J")

    sug = suggest_genus_code("摩根菌属", "Morganella", {"QDBA", "SMBS"})
    assert sug["suggested_code"] == "MGBM"
    assert sug["conflict"] is False
    assert sug["needs_manual_genus"] is False
    assert sug["missing_dependency"] is None


def test_pypinyin_and_genus_resolver_for_species_and_missing_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    from src.backend.services.biobank.preservation_allocator import (
        _extract_chinese_initials,
        allocate_slots_gap_first,
        build_standard_row_values,
        resolve_species_to_genus,
        suggest_genus_code,
    )
    from src.backend.services.biobank.strain_sheet_normalizer import BUILTIN_GENUS_RULES

    rules = [
        {"genus_code": c, "genus_cn": cn, "genus_latin": lat, "sheet_name": sh}
        for c, cn, lat, sh in BUILTIN_GENUS_RULES
    ]

    assert _extract_chinese_initials("变形菌属") == ["B", "X"]
    assert _extract_chinese_initials("摩根菌属") == ["M", "G"]

    def _mock_resolver(sp_cn: str, sp_latin: str) -> Dict[str, Any]:
        if "奇异变形杆菌" in sp_cn or "Proteus" in sp_latin:
            return {"genus_cn": "变形菌属", "genus_latin": "Proteus"}
        if "肠道沙门氏菌" in sp_cn:
            return {"genus_cn": "沙门氏菌属", "genus_latin": "Salmonella"}
        return {"genus_cn": "", "genus_latin": ""}

    # 1. 通过词典解析出规范属名（奇异变形杆菌 -> 变形菌属 -> BXBP，绝不会取成种加词 QYBP）
    res_proteus = resolve_species_to_genus(
        "奇异变形杆菌",
        "Proteus mirabilis",
        rules,
        genus_resolver=_mock_resolver,
    )
    assert res_proteus["matched"] is False
    assert res_proteus["genus_code"] == "ZJ"
    assert res_proteus["suggested_rule"]["suggested_code"] == "BXBP"
    assert res_proteus["suggested_rule"]["genus_cn"] == "变形菌属"
    assert res_proteus["suggested_rule"]["genus_latin"] == "Proteus"
    assert res_proteus["suggested_rule"]["needs_manual_genus"] is False

    # 2. 仅输入中文种名也能借助词典匹配已有规则（即使无拉丁名且中文名不含“沙门氏菌”完整词也可对齐）
    res_sal = resolve_species_to_genus("肠道沙门氏菌", "", rules, genus_resolver=_mock_resolver)
    assert res_sal["matched"] is True
    assert res_sal["genus_code"] == "SMBS"

    # 3. 词典也未查到规范中文属名时，严禁截取种名凑字母，必须置 needs_manual_genus=True
    res_unknown = resolve_species_to_genus(
        "奇异变形杆菌",
        "Proteus mirabilis",
        rules,
        genus_resolver=None,
    )
    assert res_unknown["matched"] is False
    assert res_unknown["suggested_rule"]["suggested_code"] == ""
    assert res_unknown["suggested_rule"]["needs_manual_genus"] is True
    assert "人工补全中文属名" in res_unknown["suggested_rule"]["formula_note"]

    sug_empty = suggest_genus_code("", "Proteus")
    assert sug_empty["suggested_code"] == ""
    assert sug_empty["needs_manual_genus"] is True

    # 4. 模拟 pypinyin 缺失时，绝不使用残缺手写字典或伪造 X
    real_import = builtins.__import__

    def _no_pypinyin(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "pypinyin":
            raise ImportError("simulated missing pypinyin")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_pypinyin)
    sug_missing_dep = suggest_genus_code("变形菌属", "Proteus")
    assert sug_missing_dep["suggested_code"] == ""
    assert sug_missing_dep["missing_dependency"] == "pypinyin"
    monkeypatch.undo()

    # 5. allocate_slots_gap_first 透传字段 + 19 列双向对称写回
    allocated = allocate_slots_gap_first(
        {},
        [
            {
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "福建省漳州市",
                "source": "对虾",
                "host": "对虾",
                "original_code": "FZ-001",
            },
            {
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "辽宁省东营市",
                "source": "平板",
                "host": "",
                "strain": "LY-002",
            },
        ],
        rules=rules,
        genus_resolver=_mock_resolver,
    )
    assert allocated[0]["country"] == "福建省漳州市"
    assert allocated[0]["host"] == "对虾"
    assert allocated[0]["original_code"] == "FZ-001"
    row0 = build_standard_row_values(allocated[0])
    assert len(row0) == 19
    assert row0[5] == "福建省漳州市"
    assert row0[6] == "对虾"
    assert row0[16] == "FZ-001"

    row1 = build_standard_row_values(allocated[1])
    assert row1[5] == "辽宁省东营市"
    assert row1[6] == "平板"
    assert row1[16] == "LY-002"


def test_preservation_gap_first_allocation_local_commit_and_sequence_link(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    seq_db_path = tmp_path / "sequences.db"
    StrainDBManager(db_path).cleanup()
    seq_mgr = SequenceDBManager(seq_db_path)

    # 制造真实场景的 SMBS 1..16 + 18..20（缺 17 号）与对应预铺位置第 19 行为空
    base_sheets = _sample_workbook_sheets()
    smbs_headers = list(base_sheets[1][1][0])
    smbs_rows: List[List[Any]] = [
        smbs_headers,
        ["示例：SMBS0000", "-", "沙门氏菌示例", "SMBS-AA-00~00"],
    ]
    for k in range(1, 21):
        slot_start = ((k - 1) % 33) * 3 + 1
        pos = f"SMBS-AA-{slot_start:02d}~{slot_start + 2:02d}"
        if k == 17:
            smbs_rows.append(["", "", "", pos])
        else:
            smbs_rows.append([f"SMBS{k:04d}", "G", "肠道沙门氏菌", pos, 46352, "野外分离"])
    xlsx_path = _build_minimal_xlsx(tmp_path / "smbs_gap.xlsx", [*base_sheets, ("SMBS", smbs_rows)])

    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "测试菌株总表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    pipeline.commit_sync(conn["id"], sheet_id=ALL_STRAIN_SHEETS_ID)

    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=seq_mgr)
    rules = svc.list_genus_rules_with_stats()
    smbs_rule = next(r for r in rules if r["genus_code"] == "SMBS")
    assert smbs_rule["max_serial"] == 20
    assert smbs_rule["gap_serials"] == [17]
    assert smbs_rule["next_serial"] == 17
    assert smbs_rule["next_sample_code"] == "SMBS0017"
    assert smbs_rule["next_position"] == "SMBS-AA-49~51"

    plan = svc.plan_preservation(
        [
            {
                "source_module": "sangon_16s",
                "original_code": "SANGON-1",
                "species_cn": "肠道沙门氏菌",
                "species_latin": "Salmonella enterica",
                "source_flag": "-",
                "source": "生工16S订单分离",
                "sequence": "ATCGATCGATCGATCG",
            },
            {
                "source_module": "blast",
                "original_code": "BLAST-2",
                "species_cn": "肠道沙门氏菌",
                "species_latin": "Salmonella enterica",
                "source_flag": "B",
                "source": "标准购买",
            },
        ],
        connector_id=conn["id"],
        refresh_remote=False,
    )
    items = plan["items"]
    assert items[0]["sample_code"] == "SMBS0017"
    assert items[0]["position"] == "SMBS-AA-49~51"
    assert items[0]["is_gap_fill"] is True
    assert items[0]["target_excel_row"] == 19

    assert items[1]["sample_code"] == "SMBS0021"
    assert items[1]["position"] == "SMBS-AA-61~63"
    assert items[1]["is_gap_fill"] is False

    # 本地原子提交（不写回远端，仅验证本地与预留打印载荷）
    res = svc.commit_preservation(
        {
            "connector_id": conn["id"],
            "source_module": "sangon_16s",
            "sync_to_remote": False,
            "items": items,
        }
    )
    batch = res["batch"]
    assert batch["total_items"] == 2
    assert batch["status"] == "local_only"
    assert "SMBS" in res["tsv_by_sheet"]
    assert len(res["label_print_payload"]["jobs"]) == 2
    assert res["label_print_payload"]["jobs"][0]["tube_slots"] == ["49", "50", "51"]

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    rec17 = sql.execute("SELECT * FROM records WHERE sample_code='SMBS0017'").fetchone()
    assert rec17 is not None
    assert rec17["freezer_id"] is None
    assert rec17["box_id"] == "SMBS-AA"
    assert rec17["position"] == "SMBS-AA-49~51"
    assert rec17["sequence_type"] == "DNA"
    rec21 = sql.execute("SELECT * FROM records WHERE sample_code='SMBS0021'").fetchone()
    assert rec21 is not None
    assert rec21["sequence_type"] is None
    meta17 = json.loads(rec17["metadata"])
    assert meta17["isSequenced"] == "是"
    sql.close()

    linked_seqs = seq_mgr.load_sequences_by_sample(rec17["id"])
    assert len(linked_seqs) == 1
    assert linked_seqs[0]["sampleCode"] == "SMBS0017"
    assert linked_seqs[0]["sequence"] == "ATCGATCGATCGATCG"


def test_preservation_remote_writer_state_machine_retry_and_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.routes import other_tools
    from src.backend.routes.other_tools_modules import sangon_16s_routes
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    class _StubWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.should_fail = True
            self.calls: int = 0

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            items: List[Dict[str, Any]],
            *,
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, verify_after_write
            self.calls += 1
            codes = [str(it["sample_code"]) for it in items]
            if self.should_fail:
                return RemoteWriteResult(
                    ok=False,
                    verified=False,
                    synced_codes=[],
                    failed_codes=codes,
                    message="目标单元格已被占用，安全中止防覆写",
                )
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=codes,
                failed_codes=[],
                message="远端写入并通过二次导出回读校验",
            )

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    stub_writer = _StubWriter()
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=SequenceDBManager(tmp_path / "sequences.db"),
        remote_writer=stub_writer,
    )

    xlsx_path = _build_minimal_xlsx(tmp_path / "base.xlsx", _sample_workbook_sheets())
    conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "本地模拟远端",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )

    monkeypatch.setattr(route_mod, "_get_preservation_service", lambda: svc)
    app = FastAPI()
    app.include_router(route_mod.router)
    app.include_router(other_tools.router, prefix="/api")
    client = TestClient(app)

    # 1. 新建自定义属码
    r_rule = client.post(
        "/api/biobank/preservation/genus-rules",
        json={"genus_code": "MGBM", "genus_cn": "摩根菌属", "genus_latin": "Morganella"},
    )
    assert r_rule.status_code == 200
    assert any(r["genus_code"] == "MGBM" for r in client.get("/api/biobank/preservation/genus-rules").json()["rules"])

    # 2. 预检算号
    r_plan = client.post(
        "/api/biobank/preservation/plan",
        json={
            "connector_id": conn["id"],
            "refresh_remote": False,
            "items": [
                {
                    "source_module": "blast",
                    "original_code": "M-01",
                    "species_cn": "摩根菌",
                    "species_latin": "Morganella morganii",
                }
            ],
        },
    )
    assert r_plan.status_code == 200
    planned = r_plan.json()["items"]
    assert planned[0]["sample_code"] == "MGBM0001"
    assert planned[0]["position"] == "MGBM-AA-01~03"

    # 3. 首次提交 -> 模拟远端失败降级，本地数据完整保留，tsv_by_sheet 就绪
    r_commit = client.post(
        "/api/biobank/preservation/commit",
        json={
            "connector_id": conn["id"],
            "source_module": "blast",
            "sync_to_remote": True,
            "items": planned,
        },
    )
    assert r_commit.status_code == 200
    commit_data = r_commit.json()
    batch_id = commit_data["batch"]["id"]
    assert commit_data["batch"]["status"] == "remote_failed"
    assert "MGBM" in commit_data["tsv_by_sheet"]
    assert "MGBM0001" in commit_data["tsv_by_sheet"]["MGBM"]

    # 4. 恢复写回并调用重试接口 -> remote_synced
    stub_writer.should_fail = False
    r_retry = client.post(f"/api/biobank/preservation/batches/{batch_id}/retry-remote")
    assert r_retry.status_code == 200
    assert r_retry.json()["batch"]["status"] == "remote_synced"

    # 5. 查询打印载荷
    r_print = client.get(f"/api/biobank/preservation/batches/{batch_id}/print-payload")
    assert r_print.status_code == 200
    assert r_print.json()["jobs"][0]["sample_code"] == "MGBM0001"

    # 6. 生工 16S *.1.fasta 序列提取端点测试
    order_root = tmp_path / "sangon_root"
    raw_dir = order_root / "20261201_9999" / "原始数据"
    raw_dir.mkdir(parents=True)
    (raw_dir / "Sample_-1_(16S).1.fasta").write_text(">Sample_-1\nACTGACTG\nGGCCAATT\n", encoding="utf-8")

    class _FakeOt:
        @staticmethod
        def _sangon_root_or_default(_val: Any = None) -> Path:
            return order_root

    assert hasattr(other_tools, "extract_sangon_order_sequences")
    monkeypatch.setattr(sangon_16s_routes, "_ot", lambda: _FakeOt())
    r_seq = client.post(
        "/api/other_tools/sangon_16s/extract-sequences",
        json={"order_dir_name": "20261201_9999", "query_titles": ["-1", "-2"]},
    )
    assert r_seq.status_code == 200
    assert r_seq.json()["sequences"]["-1"] == "ACTGACTGGGCCAATT"
    assert r_seq.json()["sequences"]["-2"] == ""


def test_preservation_country_persistence_retry_suggest_route_and_sync_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    class _CaptureWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.should_fail = True
            self.last_items: List[Dict[str, Any]] = []

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            items: List[Dict[str, Any]],
            *,
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, verify_after_write
            self.last_items = [dict(it) for it in items]
            codes = [str(it["sample_code"]) for it in items]
            if self.should_fail:
                return RemoteWriteResult(
                    ok=False,
                    verified=False,
                    synced_codes=[],
                    failed_codes=codes,
                    message="模拟写回失败",
                )
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=codes,
                failed_codes=[],
                message="ok",
            )

    def _mock_resolver(sp_cn: str, sp_latin: str) -> Dict[str, Any]:
        if "变形" in sp_cn or "Proteus" in sp_latin:
            return {"genus_cn": "变形菌属", "genus_latin": "Proteus"}
        return {"genus_cn": "", "genus_latin": ""}

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    xlsx_path = _build_minimal_xlsx(
        tmp_path / "rules.xlsx",
        [
            ("编码汇总", [["中文属名", "属码"], ["变形菌属", "BXBP"]]),
            ("HJBV", [_STANDARD_19_HEADERS]),
        ],
    )
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "本地模拟表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    writer = _CaptureWriter()
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=SequenceDBManager(tmp_path / "sequences.db"),
        remote_writer=writer,
        genus_resolver=_mock_resolver,
    )

    monkeypatch.setattr(route_mod, "_get_preservation_service", lambda: svc)
    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    # 1. /genus-rules/suggest 通过词典属名解析 + pypinyin 推导
    r_sug = client.post(
        "/api/biobank/preservation/genus-rules/suggest",
        json={"species_cn": "奇异变形杆菌", "species_latin": "Proteus mirabilis"},
    )
    assert r_sug.status_code == 200
    sug_data = r_sug.json()
    assert sug_data["suggested_code"] == "BXBP"
    assert sug_data["genus_cn"] == "变形菌属"
    assert sug_data["genus_latin"] == "Proteus"
    assert sug_data["needs_manual_genus"] is False
    assert sug_data["missing_dependency"] is None

    # 2. 同步编码汇总自动补全 genus_latin
    sync_rules_res = svc.sync_genus_rules_from_connector(conn["id"])
    assert sync_rules_res["added_count"] == 1
    bxbp_rule = next(r for r in sync_rules_res["rules"] if r["genus_code"] == "BXBP")
    assert bxbp_rule["genus_latin"] == "Proteus"

    # 3. 算号 + 落盘 country/source/host/strain + 无序列不写 DNA + sequence_fasta 写 DNA + retry 回放 country
    plan = svc.plan_preservation(
        [
            {
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "福建省漳州市",
                "source": "对虾",
                "host": "对虾",
                "original_code": "FZ-10",
            },
            {
                "species_cn": "奇异变形杆菌",
                "species_latin": "Proteus mirabilis",
                "country": "辽宁省东营市",
                "source": "平板",
                "host": "",
                "original_code": "LY-20",
                "sequence_fasta": ">LY-20\nATCGATCG\nGGCCAA",
            },
        ],
        connector_id=conn["id"],
        refresh_remote=False,
    )
    assert plan["items"][0]["sample_code"] == "HJBV0001"
    assert plan["items"][1]["sample_code"] == "BXBP0001"

    commit_res = svc.commit_preservation(
        {
            "connector_id": conn["id"],
            "source_module": "manual",
            "sync_to_remote": True,
            "items": plan["items"],
        }
    )
    batch_id = commit_res["batch"]["id"]
    assert commit_res["batch"]["status"] == "remote_failed"

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    r1 = sql.execute("SELECT * FROM records WHERE sample_code='HJBV0001'").fetchone()
    r2 = sql.execute("SELECT * FROM records WHERE sample_code='BXBP0001'").fetchone()
    assert r1["country"] == "福建省漳州市"
    assert r1["source"] == "对虾"
    assert r1["host"] == "对虾"
    assert r1["strain"] == "FZ-10"
    assert r1["sequence_type"] is None

    assert r2["country"] == "辽宁省东营市"
    assert r2["source"] == "平板"
    assert r2["host"] is None
    assert r2["strain"] == "LY-20"
    assert r2["sequence"] == "ATCGATCGGGCCAA"
    assert r2["sequence_type"] == "DNA"

    pbi1 = sql.execute("SELECT country, source, host FROM preservation_batch_items WHERE sample_code='HJBV0001'").fetchone()
    assert pbi1["country"] == "福建省漳州市"
    sql.close()

    # retry 回放必须从 preservation_batch_items 完整恢复 country
    writer.should_fail = False
    retry_res = svc.retry_remote_sync(batch_id)
    assert retry_res["batch"]["status"] == "remote_synced"
    assert writer.last_items[0]["country"] == "福建省漳州市"
    assert writer.last_items[1]["country"] == "辽宁省东营市"
