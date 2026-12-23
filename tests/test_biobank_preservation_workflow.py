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
    # 是否验证/是否测序在未录入时默认留空，不能被预填成“是”
    assert allocated[0]["is_verified"] == ""
    assert allocated[0]["is_sequenced"] == ""
    assert row0[13] == ""
    assert row0[14] == ""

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
                "country": "山东省青岛市",
                "source": "生工16S订单分离",
                "host": "养殖水体",
                "passage": "P1",
                "sequence": "ATCGATCGATCGATCG",
            },
            {
                "source_module": "blast",
                "original_code": "BLAST-2",
                "species_cn": "肠道沙门氏菌",
                "species_latin": "Salmonella enterica",
                "source_flag": "B",
                "country": "北京市海淀区",
                "source": "标准购买",
                "host": "参考菌株",
                "passage": "P1",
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
    assert meta17.get("isSequenced", "") == ""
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
                    "country": "福建省厦门市",
                    "source": "海水养殖",
                    "host": "凡纳滨对虾",
                    "passage": "P1",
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
                "passage": "P1",
            },
            {
                "species_cn": "奇异变形杆菌",
                "species_latin": "Proteus mirabilis",
                "country": "辽宁省东营市",
                "source": "平板",
                "host": "平板菌落",
                "original_code": "LY-20",
                "passage": "P1",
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
    assert r2["host"] == "平板菌落"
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


def _make_grid_positions(rows: int = 10, cols: int = 10, occupied_map: Dict[str, str] | None = None) -> List[Dict[str, Any]]:
    occupied_lookup = occupied_map or {}
    positions: List[Dict[str, Any]] = []
    seq = 1
    for r in range(rows):
        for c in range(1, cols + 1):
            label = f"{seq:02d}" if seq < 100 else str(seq)
            sample_id = occupied_lookup.get(label)
            positions.append(
                {
                    "row": r,
                    "col": c,
                    "label": label,
                    "occupied": bool(sample_id),
                    **({"sampleId": sample_id} if sample_id else {}),
                }
            )
            seq += 1
    return positions


def _mark_legacy_occupied(
    positions: List[Dict[str, Any]], labels: set[str]
) -> List[Dict[str, Any]]:
    """将指定孔位标记为无 sampleId 的历史手工占用（不被记录校准清理）。"""
    for pos in positions:
        if pos["label"] in labels:
            pos["occupied"] = True
            pos.pop("sampleId", None)
    return positions


def _seed_test_freezer(db_path: Path, freezer_id: str = "frz_1") -> None:
    shelves = [
        {
            "id": "shf_1",
            "name": "L1",
            "cabinets": [
                {
                    "id": "cab_hjbv",
                    "name": "HJBV",
                    "drawers": [
                        {
                            "id": "drw_1",
                            "name": "D1",
                            "boxes": [
                                {
                                    "id": "pbox_hjbv_aa",
                                    "name": "HJBV-AA",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _mark_legacy_occupied(
                                        _make_grid_positions(), {"01", "02", "03"}
                                    ),
                                },
                                {
                                    "id": "pbox_empty_1",
                                    "name": "AB",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _make_grid_positions(),
                                },
                            ],
                        }
                    ],
                },
                {
                    "id": "cab_legacy",
                    "name": "F1-L1-R2",
                    "drawers": [
                        {
                            "id": "drw_2",
                            "name": "D1",
                            "boxes": [
                                {
                                    "id": "pbox_leg_1",
                                    "name": "AA",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _make_grid_positions(),
                                },
                                {
                                    "id": "pbox_leg_2",
                                    "name": "AB",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _make_grid_positions(),
                                },
                            ],
                        }
                    ],
                },
            ],
        }
    ]
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO freezers (id, name, model, location, structure, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                freezer_id,
                "F1 超低温冰箱",
                "MDF-86",
                "Lab-A",
                json.dumps(shelves, ensure_ascii=False),
                "2026-12-01T00:00:00Z",
                "2026-12-01T00:00:00Z",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_freezer_binding_slot_parsing_and_plan_matching_conflicts(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.freezer_binding import (
        extract_logical_box_code,
        normalize_slot_label,
        parse_tube_slot_labels,
    )
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    assert normalize_slot_label("1") == "01"
    assert normalize_slot_label("10") == "10"
    assert normalize_slot_label("100") == "100"
    assert normalize_slot_label(" a1 ") == "A1"

    assert parse_tube_slot_labels("HJBV-AA-01~03") == ["01", "02", "03"]
    assert parse_tube_slot_labels("98~100") == ["98", "99", "100"]
    assert parse_tube_slot_labels("01,02,03") == ["01", "02", "03"]
    assert parse_tube_slot_labels("HJBV-AA-01,02,03") == ["01", "02", "03"]
    assert parse_tube_slot_labels("HJBV-AA-05") == ["05"]
    assert parse_tube_slot_labels("HJBV-AA-A1") == ["A1"]
    assert parse_tube_slot_labels("HJBV-AA-01~03", {"tubeSlots": ["7", "8", "9"]}) == ["07", "08", "09"]

    assert extract_logical_box_code("HJBV-AA-01~03") == "HJBV-AA"
    assert extract_logical_box_code("HJBV-AA-A1") == "HJBV-AA"
    assert extract_logical_box_code("05", box_id="smbs-ab") == "SMBS-AB"
    assert extract_logical_box_code("HJBV-AA-01~03", metadata={"boxCode": "custom-zz"}) == "CUSTOM-ZZ"
    assert extract_logical_box_code("HJBV-AA-01~03", "HJBV-AA", {"genusCode": "HJBV", "boxCode": "AA"}) == "HJBV-AA"

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path)

    # 制造空缺：HJBV0001 在库中，但物理盒 HJBV-AA 01~03 已被占用；
    # 如果直接写入 HJBV0002 (04~06) 则命中 exact_box，如果给 HJBV0034 (HJBV-AB-01~03) 则命中 rack_auto_slot
    conn = sqlite3.connect(db_path)
    for serial in range(1, 34):
        if serial == 2:
            continue
        start = ((serial - 1) % 33) * 3 + 1
        pos = f"HJBV-AA-{start:02d}~{start + 2:02d}"
        conn.execute(
            "INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus, code_serial) "
            "VALUES (?, ?, ?, 'Bacteria', 'HJBV-AA', ?, ?, 'HJBV', ?)",
            (f"r_{serial}", f"HJBV{serial:04d}", "Vibrio", pos, f"HJBV{serial:04d}", serial),
        )
    conn.commit()
    conn.close()

    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=SequenceDBManager(tmp_path / "seq.db"))

    # 1) exact_box + pending_placement（已申领属新增盒默认不占空位）+ logical_only
    plan = svc.plan_preservation(
        [
            {"species_cn": "副溶血弧菌", "species_latin": "Vibrio parahaemolyticus"},  # HJBV0002 -> HJBV-AA-04~06 (exact_box)
            {"species_cn": "副溶血弧菌", "species_latin": "Vibrio parahaemolyticus"},  # HJBV0034 -> HJBV-AB-01~03 (pending_placement)
            {"species_cn": "肠道沙门氏菌", "species_latin": "Salmonella enterica"},  # SMBS0001 -> SMBS-AA-01~03 (logical_only)
        ],
        refresh_remote=False,
        physical_bindings={"SMBS-AA": {"mode": "logical_only"}},
    )
    assert len(plan["freezer_options"]) == 1
    by_box = {b["logical_box_code"]: b for b in plan["box_bindings"]}
    assert by_box["HJBV-AA"]["match_mode"] == "exact_box"
    assert by_box["HJBV-AA"]["physical_box_id"] == "pbox_hjbv_aa"
    assert by_box["HJBV-AA"]["physical_conflict"] is False
    assert by_box["HJBV-AA"]["tube_count"] == 3

    assert by_box["HJBV-AB"]["match_mode"] == "pending_placement"
    assert by_box["HJBV-AB"]["freezer_id"] is None
    assert by_box["HJBV-AB"]["physical_box_id"] is None
    assert by_box["HJBV-AB"]["will_rename_box"] is False
    assert by_box["HJBV-AB"]["physical_conflict"] is False

    assert by_box["SMBS-AA"]["match_mode"] == "logical_only"
    assert by_box["SMBS-AA"]["freezer_id"] is None
    assert plan["items"][2]["physical_binding"]["match_mode"] == "logical_only"

    # 1b) 手工显式选择冻存架 (mode="rack") 仍可正常命中架内空物理盒
    manual_plan = svc.plan_preservation(
        [
            {"species_cn": "副溶血弧菌", "species_latin": "Vibrio parahaemolyticus"},  # HJBV0002 -> exact_box
            {"species_cn": "副溶血弧菌", "species_latin": "Vibrio parahaemolyticus"},  # HJBV0034 -> manual_rack
        ],
        refresh_remote=False,
        physical_bindings={
            "HJBV-AB": {
                "mode": "rack",
                "freezer_id": "frz_1",
                "shelf_id": "shf_1",
                "cabinet_id": "cab_hjbv",
            }
        },
    )
    manual_by_box = {b["logical_box_code"]: b for b in manual_plan["box_bindings"]}
    assert manual_by_box["HJBV-AB"]["match_mode"] == "manual_rack"
    assert manual_by_box["HJBV-AB"]["physical_box_id"] == "pbox_empty_1"
    assert manual_by_box["HJBV-AB"]["will_rename_box"] is True
    assert manual_by_box["HJBV-AB"]["target_box_name"] == "HJBV-AB"
    assert manual_by_box["HJBV-AB"]["physical_conflict"] is False

    # 2) 已占用物理孔位冲突拦截：将 HJBV0002 强行绑定到已有 01~03 占用的 pbox_hjbv_aa 但手工指定占满 01~03 的条目
    conflict_plan = svc.plan_preservation(
        [{"species_cn": "副溶血弧菌", "species_latin": "Vibrio parahaemolyticus"}],
        refresh_remote=False,
        physical_bindings={
            "HJBV-AA": {
                "mode": "box",
                "freezer_id": "frz_1",
                "physical_box_id": "pbox_hjbv_aa",
            }
        },
    )
    # 先人工改造成落在 01~03 占用位上再提交，校验拦截
    bad_item = dict(conflict_plan["items"][0])
    bad_item["position"] = "HJBV-AA-01~03"
    bad_item["original_code"] = "CONFLICT-01"
    bad_item["country"] = "山东省青岛市"
    bad_item["source"] = "水样"
    bad_item["host"] = "海参"
    bad_item["passage"] = "P1"
    with pytest.raises(ValueError, match="冲突"):
        svc.commit_preservation(
            {
                "source_module": "manual",
                "sync_to_remote": False,
                "items": [bad_item],
                "physical_bindings": {
                    "HJBV-AA": {"mode": "box", "freezer_id": "frz_1", "physical_box_id": "pbox_hjbv_aa"}
                },
            }
        )


def test_preservation_commit_joint_freezer_persistence_and_tour_stops(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path)

    # 先占满 HJBV 1..33，使得下一个算号直接落入 HJBV-AB（显式指定 rack 仍可绑定到 pbox_empty_1）
    conn = sqlite3.connect(db_path)
    for serial in range(1, 34):
        start = ((serial - 1) % 33) * 3 + 1
        conn.execute(
            "INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus, code_serial) "
            "VALUES (?, ?, ?, 'Bacteria', 'HJBV-AA', ?, ?, 'HJBV', ?)",
            (f"r_{serial}", f"HJBV{serial:04d}", "Vibrio", f"HJBV-AA-{start:02d}~{start + 2:02d}", f"HJBV{serial:04d}", serial),
        )
    conn.commit()
    conn.close()

    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=SequenceDBManager(tmp_path / "seq.db"))

    manual_bindings = {
        "HJBV-AB": {
            "mode": "rack",
            "freezer_id": "frz_1",
            "shelf_id": "shf_1",
            "cabinet_id": "cab_hjbv",
        },
        "SMBS-AA": {"mode": "logical_only"},
    }
    plan = svc.plan_preservation(
        [
            {
                "original_code": "JOINT-01",
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "山东省青岛市",
                "source": "海水",
                "host": "对虾",
                "passage": "P1",
            },
            {
                "original_code": "JOINT-02",
                "species_cn": "肠道沙门氏菌",
                "species_latin": "Salmonella enterica",
                "country": "浙江省舟山市",
                "source": "养殖池",
                "host": "鱼苗",
                "passage": "P1",
            },
        ],
        refresh_remote=False,
        physical_bindings=manual_bindings,
    )
    commit_res = svc.commit_preservation(
        {
            "source_module": "manual",
            "sync_to_remote": False,
            "items": plan["items"],
            "physical_bindings": manual_bindings,
        }
    )

    stops = commit_res["physical_tour_stops"]
    assert len(stops) == 1
    assert stops[0]["freezer_id"] == "frz_1"
    assert stops[0]["box_id"] == "pbox_empty_1"
    assert stops[0]["box_name"] == "HJBV-AB"
    assert stops[0]["slots"] == ["01", "02", "03"]
    assert len(stops[0]["items"]) == 1
    assert stops[0]["items"][0]["sample_code"] == "HJBV0034"

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    rec_hjbv = sql.execute("SELECT * FROM records WHERE sample_code='HJBV0034'").fetchone()
    assert rec_hjbv is not None
    assert rec_hjbv["freezer_id"] == "frz_1"
    assert rec_hjbv["shelf_id"] == "shf_1"
    assert rec_hjbv["cabinet_id"] == "cab_hjbv"
    assert rec_hjbv["drawer_id"] == "drw_1"
    assert rec_hjbv["box_id"] == "pbox_empty_1"
    assert rec_hjbv["position"] == "HJBV-AB-01~03"
    meta_hjbv = json.loads(rec_hjbv["metadata"])
    assert meta_hjbv["physicalBoxId"] == "pbox_empty_1"
    assert meta_hjbv["tubeSlots"] == ["01", "02", "03"]
    assert meta_hjbv["boxCode"] == "HJBV-AB"

    # logical_only 记录保持 freezer_id=None 且 box_id=SMBS-AA
    rec_smbs = sql.execute("SELECT * FROM records WHERE sample_code='SMBS0001'").fetchone()
    assert rec_smbs is not None
    assert rec_smbs["freezer_id"] is None
    assert rec_smbs["box_id"] == "SMBS-AA"

    frz_row = sql.execute("SELECT structure FROM freezers WHERE id='frz_1'").fetchone()
    shelves = json.loads(frz_row["structure"])
    target_box = shelves[0]["cabinets"][0]["drawers"][0]["boxes"][1]
    assert target_box["name"] == "HJBV-AB"
    slot_map = {p["label"]: p for p in target_box["positions"]}
    for slot_lbl in ("01", "02", "03"):
        assert slot_map[slot_lbl]["occupied"] is True
        assert slot_map[slot_lbl]["sampleId"] == rec_hjbv["id"]
    assert slot_map["04"]["occupied"] is False
    sql.close()


def test_commit_preservation_leaves_new_box_pending_and_manual_move_places_it(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.freezer_box_transfer import commit_move_boxes, preview_move_boxes
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path)

    # 占满 HJBV-AA（留出 serial=2 补空位，再新增一条落入新盒 HJBV-AB）
    conn = sqlite3.connect(db_path)
    for serial in range(1, 34):
        if serial == 2:
            continue
        start = ((serial - 1) % 33) * 3 + 1
        conn.execute(
            "INSERT INTO records (id, name, species, sample_type, freezer_id, shelf_id, cabinet_id, drawer_id, box_id, position, sample_code, code_genus, code_serial) "
            "VALUES (?, ?, ?, 'Bacteria', 'frz_1', 'shf_1', 'cab_hjbv', 'drw_1', 'pbox_hjbv_aa', ?, ?, 'HJBV', ?)",
            (f"r_{serial}", f"HJBV{serial:04d}", "Vibrio", f"HJBV-AA-{start:02d}~{start + 2:02d}", f"HJBV{serial:04d}", serial),
        )
    conn.commit()
    conn.close()

    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=SequenceDBManager(tmp_path / "seq.db"))

    plan = svc.plan_preservation(
        [
            {
                "original_code": "PENDING-01",
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "山东省青岛市",
                "source": "海水",
                "host": "对虾",
                "passage": "P1",
            },
            {
                "original_code": "PENDING-02",
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "山东省青岛市",
                "source": "海水",
                "host": "海参",
                "passage": "P1",
            },
        ],
        refresh_remote=False,
    )
    commit_res = svc.commit_preservation(
        {
            "source_module": "manual",
            "sync_to_remote": False,
            "items": plan["items"],
        }
    )

    # 1) 已有物理盒 HJBV-AA 续填并生成 tour_stop，新盒 HJBV-AB 不自动占用 pbox_empty_1
    stops = commit_res["physical_tour_stops"]
    assert len(stops) == 1
    assert stops[0]["box_id"] == "pbox_hjbv_aa"

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    rec_new = sql.execute("SELECT * FROM records WHERE sample_code='HJBV0034'").fetchone()
    assert rec_new is not None
    assert rec_new["freezer_id"] is None
    assert rec_new["box_id"] == "HJBV-AB"
    meta_new = json.loads(rec_new["metadata"])
    assert meta_new["pendingPhysicalPlacement"] is True
    assert meta_new["tubeSlots"] == ["01", "02", "03"]

    frz_row = sql.execute("SELECT structure FROM freezers WHERE id='frz_1'").fetchone()
    shelves = json.loads(frz_row["structure"])
    empty_slot = shelves[0]["cabinets"][0]["drawers"][0]["boxes"][1]
    assert empty_slot["id"] == "pbox_empty_1"
    assert empty_slot["name"] == "AB"
    assert all(not p["occupied"] for p in empty_slot["positions"])

    # 2) 新增逻辑盒禁止 swap 互换模式
    swap_prev = preview_move_boxes(
        sql,
        [
            {
                "source": {"logical_box_code": "HJBV-AB"},
                "target": {
                    "freezer_id": "frz_1",
                    "shelf_id": "shf_1",
                    "cabinet_id": "cab_hjbv",
                    "drawer_id": "drw_1",
                    "box_id": "pbox_empty_1",
                },
            }
        ],
        mode="swap",
    )
    assert swap_prev["can_commit"] is False
    assert any("互换" in w for w in swap_prev["warnings"])

    # 3) 单独放置 HJBV-AB 至 pbox_empty_1
    place_prev = preview_move_boxes(
        sql,
        [
            {
                "source": {"logical_box_code": "HJBV-AB"},
                "target": {
                    "freezer_id": "frz_1",
                    "shelf_id": "shf_1",
                    "cabinet_id": "cab_hjbv",
                    "drawer_id": "drw_1",
                    "box_id": "pbox_empty_1",
                },
            }
        ],
        mode="move",
    )
    assert place_prev["can_commit"] is True
    assert place_prev["items"][0]["is_unplaced_new"] is True
    assert place_prev["items"][0]["record_count"] == 1
    assert place_prev["items"][0]["tube_count"] == 3

    place_res = commit_move_boxes(
        sql,
        [
            {
                "source": {"logical_box_code": "HJBV-AB"},
                "target": {
                    "freezer_id": "frz_1",
                    "shelf_id": "shf_1",
                    "cabinet_id": "cab_hjbv",
                    "drawer_id": "drw_1",
                    "box_id": "pbox_empty_1",
                },
            }
        ],
        mode="move",
    )
    assert place_res["ok"] is True
    assert place_res["moved_box_count"] == 1
    assert place_res["updated_record_count"] == 1
    assert place_res["physical_tour_stops"][0]["box_id"] == "pbox_empty_1"
    assert place_res["physical_tour_stops"][0]["box_name"] == "HJBV-AB"

    rec_after = sql.execute("SELECT * FROM records WHERE sample_code='HJBV0034'").fetchone()
    assert rec_after["freezer_id"] == "frz_1"
    assert rec_after["box_id"] == "pbox_empty_1"
    meta_after = json.loads(rec_after["metadata"])
    assert meta_after["physicalBoxId"] == "pbox_empty_1"
    assert "pendingPhysicalPlacement" not in meta_after

    frz_after = json.loads(sql.execute("SELECT structure FROM freezers WHERE id='frz_1'").fetchone()["structure"])
    placed_box = frz_after[0]["cabinets"][0]["drawers"][0]["boxes"][1]
    assert placed_box["name"] == "HJBV-AB"
    slot_map = {p["label"]: p for p in placed_box["positions"]}
    for slot_lbl in ("01", "02", "03"):
        assert slot_map[slot_lbl]["occupied"] is True
        assert slot_map[slot_lbl]["sampleId"] == rec_after["id"]
    assert slot_map["04"]["occupied"] is False

    # 4) 同事务链式：把 pbox_empty_1 (HJBV-AB) 挪到 cab_legacy 首个空盒，同时把新盒 HJBV-AC 放进刚腾空的 pbox_empty_1
    legacy_first_box = frz_after[0]["cabinets"][1]["drawers"][0]["boxes"][0]
    sql.execute(
        "INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus, code_serial, metadata) "
        "VALUES ('rec_hjbv_ac', 'HJBV0067', 'Vibrio', 'Bacteria', 'HJBV-AC', 'HJBV-AC-01~03', 'HJBV0067', 'HJBV', 67, "
        "'{\"boxCode\": \"HJBV-AC\", \"tubeSlots\": [\"01\", \"02\", \"03\"], \"pendingPhysicalPlacement\": true}')"
    )
    sql.commit()

    chain_moves = [
        {
            "source": {
                "freezer_id": "frz_1",
                "shelf_id": "shf_1",
                "cabinet_id": "cab_hjbv",
                "drawer_id": "drw_1",
                "box_id": "pbox_empty_1",
            },
            "target": {
                "freezer_id": "frz_1",
                "shelf_id": "shf_1",
                "cabinet_id": "cab_legacy",
                "drawer_id": frz_after[0]["cabinets"][1]["drawers"][0]["id"],
                "box_id": legacy_first_box["id"],
            },
        },
        {
            "source": {"logical_box_code": "HJBV-AC"},
            "target": {
                "freezer_id": "frz_1",
                "shelf_id": "shf_1",
                "cabinet_id": "cab_hjbv",
                "drawer_id": "drw_1",
                "box_id": "pbox_empty_1",
            },
        },
    ]
    chain_prev = preview_move_boxes(sql, chain_moves, mode="move")
    assert chain_prev["can_commit"] is True
    chain_res = commit_move_boxes(sql, chain_moves, mode="move")
    assert chain_res["ok"] is True
    assert chain_res["moved_box_count"] == 2
    rec_ac = sql.execute("SELECT * FROM records WHERE id='rec_hjbv_ac'").fetchone()
    assert rec_ac["freezer_id"] == "frz_1"
    assert rec_ac["box_id"] == "pbox_empty_1"
    assert "pendingPhysicalPlacement" not in json.loads(rec_ac["metadata"])
    sql.close()


def test_claim_legacy_preview_and_commit_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path)

    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus, code_serial, metadata) "
        "VALUES ('leg_1', 'QDBA0001', 'Aeromonas veronii', 'Bacteria', 'QDBA-AA', 'QDBA-AA-01~03', 'QDBA0001', 'QDBA', 1, "
        "'{\"genusCode\": \"QDBA\", \"boxCode\": \"AA\"}')"
    )
    conn.execute(
        "INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus, code_serial, metadata) "
        "VALUES ('leg_2', 'QDBA0034', 'Aeromonas hydrophila', 'Bacteria', 'QDBA-AB', 'QDBA-AB-01~03', 'QDBA0034', 'QDBA', 34, '{}')"
    )
    conn.commit()
    conn.close()

    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=SequenceDBManager(tmp_path / "seq.db"))
    monkeypatch.setattr(route_mod, "_get_preservation_service", lambda: svc)

    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    r_prev = client.post(
        "/api/biobank/preservation/claim-legacy/preview",
        json={
            "freezer_id": "frz_1",
            "shelf_id": "shf_1",
            "cabinet_id": "cab_legacy",
            "genus_code": "QDBA",
            "rename_cabinet": True,
        },
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["can_commit"] is True
    assert prev["matched_record_count"] == 2
    assert prev["matched_box_count"] == 2
    assert prev["will_rename_cabinet"] is True
    assert prev["target_cabinet_name"] == "QDBA"

    # preview 必须全只读不改库
    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    assert sql.execute("SELECT freezer_id FROM records WHERE id='leg_1'").fetchone()["freezer_id"] is None

    r_commit = client.post(
        "/api/biobank/preservation/claim-legacy/commit",
        json={
            "freezer_id": "frz_1",
            "shelf_id": "shf_1",
            "cabinet_id": "cab_legacy",
            "genus_code": "QDBA",
            "rename_cabinet": True,
        },
    )
    assert r_commit.status_code == 200
    cdata = r_commit.json()
    assert cdata["ok"] is True
    assert cdata["claimed_count"] == 2
    assert cdata["updated_box_count"] == 2
    assert len(cdata["physical_tour_stops"]) == 2

    leg1 = sql.execute("SELECT * FROM records WHERE id='leg_1'").fetchone()
    leg2 = sql.execute("SELECT * FROM records WHERE id='leg_2'").fetchone()
    assert leg1["freezer_id"] == "frz_1"
    assert leg1["cabinet_id"] == "cab_legacy"
    assert leg1["box_id"] == "pbox_leg_1"
    assert leg2["box_id"] == "pbox_leg_2"
    meta1 = json.loads(leg1["metadata"])
    assert meta1["boxCode"] == "QDBA-AA"
    assert meta1["physicalBoxId"] == "pbox_leg_1"
    assert meta1["tubeSlots"] == ["01", "02", "03"]

    shelves = json.loads(sql.execute("SELECT structure FROM freezers WHERE id='frz_1'").fetchone()["structure"])
    leg_cab = shelves[0]["cabinets"][1]
    assert leg_cab["name"] == "QDBA"
    box1 = leg_cab["drawers"][0]["boxes"][0]
    assert box1["name"] == "QDBA-AA"
    b1_slots = {p["label"]: p for p in box1["positions"]}
    assert b1_slots["01"]["occupied"] is True
    assert b1_slots["01"]["sampleId"] == "leg_1"
    sql.close()


def test_sync_pipeline_preserves_bound_physical_freezer_and_box_id(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path)

    xlsx_path = _build_minimal_xlsx(tmp_path / "sync_keep_box.xlsx", _sample_workbook_sheets())
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    conn_cfg = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "测试菌株总表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )

    # 先在本地预置一条已绑定到物理冰箱盒 pbox_hjbv_aa 的 HJBV0001 记录
    sql = sqlite3.connect(db_path)
    sql.execute(
        """
        INSERT INTO records (
            id, name, species, strain, sample_type, source,
            freezer_id, shelf_id, cabinet_id, drawer_id, box_id, position,
            sample_code, code_source, code_category, code_genus, code_serial,
            metadata, added_at
        )
        VALUES (
            'rec_bound_1', 'HJBV0001', 'Vibrio parahaemolyticus', 'OLD-STRAIN', 'Bacteria', '旧来源',
            'frz_1', 'shf_1', 'cab_hjbv', 'drw_1', 'pbox_hjbv_aa', 'HJBV-AA-01~03',
            'HJBV0001', '-', 'B', 'HJBV', 1,
            ?, '2026-12-01T00:00:00Z'
        )
        """,
        (
            json.dumps(
                {
                    "boxCode": "HJBV-AA",
                    "physicalBoxId": "pbox_hjbv_aa",
                    "tubeSlots": ["01", "02", "03"],
                },
                ensure_ascii=False,
            ),
        ),
    )
    sql.commit()
    sql.close()

    # 运行远端 overwrite_remote 同步，验证远端字段更新但物理 box_id/freezer_id 与 metadata 绑定不被逻辑盒号覆盖
    pipeline.commit_sync(
        conn_cfg["id"],
        sheet_id=ALL_STRAIN_SHEETS_ID,
        target_type="strain_records",
        conflict_strategy="overwrite_remote",
        skip_unchanged_rows=False,
    )

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    rec = sql.execute("SELECT * FROM records WHERE id='rec_bound_1'").fetchone()
    assert rec is not None
    assert rec["source"] == "水产养殖"
    assert rec["freezer_id"] == "frz_1"
    assert rec["shelf_id"] == "shf_1"
    assert rec["cabinet_id"] == "cab_hjbv"
    assert rec["drawer_id"] == "drw_1"
    assert rec["box_id"] == "pbox_hjbv_aa"
    meta = json.loads(rec["metadata"])
    assert meta["physicalBoxId"] == "pbox_hjbv_aa"
    assert meta["tubeSlots"] == ["01", "02", "03"]
    sql.close()


def test_freezer_box_move_swap_chain_and_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path, freezer_id="frz_1")

    # 预置第 2 台冰箱 frz_2 含 1 层 1 架 1 抽屉 2 空盒
    shelves_f2 = [
        {
            "id": "shf_2",
            "name": "第1层",
            "cabinets": [
                {
                    "id": "cab_f2",
                    "name": "F2-L1-R1",
                    "drawers": [
                        {
                            "id": "drw_f2",
                            "name": "抽屉-01",
                            "boxes": [
                                {
                                    "id": "pbox_f2_1",
                                    "name": "AA",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _make_grid_positions(),
                                },
                                {
                                    "id": "pbox_f2_2",
                                    "name": "AB",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _make_grid_positions(),
                                },
                            ],
                        }
                    ],
                }
            ],
        }
    ]
    sql = sqlite3.connect(db_path)
    sql.execute(
        "INSERT INTO freezers (id, name, model, location, structure, created_at, updated_at) "
        "VALUES ('frz_2', 'F2 备用冰箱', 'MDF-86', 'Lab-B', ?, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
        (json.dumps(shelves_f2, ensure_ascii=False),),
    )
    # 写入绑在 frz_1 / pbox_hjbv_aa 的记录 r_move_1
    sql.execute(
        """
        INSERT INTO records (
            id, name, species, sample_type, freezer_id, shelf_id, cabinet_id, drawer_id, box_id,
            position, sample_code, code_genus, code_serial, metadata
        )
        VALUES (
            'r_move_1', 'HJBV0001', 'Vibrio', 'Bacteria',
            'frz_1', 'shf_1', 'cab_hjbv', 'drw_1', 'pbox_hjbv_aa',
            'HJBV-AA-01~03', 'HJBV0001', 'HJBV', 1, ?
        )
        """,
        (json.dumps({"boxCode": "HJBV-AA", "physicalBoxId": "pbox_hjbv_aa", "tubeSlots": ["01", "02", "03"]}),),
    )
    # 同时写入一条目标测试记录 r_swap_1 在 frz_1 / pbox_leg_1 并占用 01~03
    sql.execute(
        """
        INSERT INTO records (
            id, name, species, sample_type, freezer_id, shelf_id, cabinet_id, drawer_id, box_id,
            position, sample_code, code_genus, code_serial, metadata
        )
        VALUES (
            'r_swap_1', 'QDBA0001', 'Aeromonas', 'Bacteria',
            'frz_1', 'shf_1', 'cab_legacy', 'drw_2', 'pbox_leg_1',
            'QDBA-AA-01~03', 'QDBA0001', 'QDBA', 1, ?
        )
        """,
        (json.dumps({"boxCode": "QDBA-AA", "physicalBoxId": "pbox_leg_1", "tubeSlots": ["01", "02", "03"]}),),
    )
    sql.commit()
    # 给 frz_1 pbox_leg_1 structure 也标上占用以便检测冲突
    frz1_shelves = json.loads(sql.execute("SELECT structure FROM freezers WHERE id='frz_1'").fetchone()[0])
    frz1_shelves[0]["cabinets"][1]["drawers"][0]["boxes"][0]["name"] = "QDBA-AA"
    frz1_shelves[0]["cabinets"][1]["drawers"][0]["boxes"][0]["positions"] = _make_grid_positions(
        occupied_map={"01": "r_swap_1", "02": "r_swap_1", "03": "r_swap_1"}
    )
    sql.execute("UPDATE freezers SET structure=? WHERE id='frz_1'", (json.dumps(frz1_shelves, ensure_ascii=False),))
    sql.commit()
    sql.close()

    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=SequenceDBManager(tmp_path / "seq.db"))
    monkeypatch.setattr(route_mod, "_get_preservation_service", lambda: svc)

    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    ref_hjbv = {"freezer_id": "frz_1", "shelf_id": "shf_1", "cabinet_id": "cab_hjbv", "drawer_id": "drw_1", "box_id": "pbox_hjbv_aa"}
    ref_hjbv_empty = {"freezer_id": "frz_1", "shelf_id": "shf_1", "cabinet_id": "cab_hjbv", "drawer_id": "drw_1", "box_id": "pbox_empty_1"}
    ref_qdba = {"freezer_id": "frz_1", "shelf_id": "shf_1", "cabinet_id": "cab_legacy", "drawer_id": "drw_2", "box_id": "pbox_leg_1"}
    ref_f2_1 = {"freezer_id": "frz_2", "shelf_id": "shf_2", "cabinet_id": "cab_f2", "drawer_id": "drw_f2", "box_id": "pbox_f2_1"}
    ref_f2_2 = {"freezer_id": "frz_2", "shelf_id": "shf_2", "cabinet_id": "cab_f2", "drawer_id": "drw_f2", "box_id": "pbox_f2_2"}

    # 1) 同源同目标、目标非空冲突与 can_swap=True 检测
    r_same = client.post(
        "/api/biobank/preservation/boxes/move/preview",
        json={"mode": "move", "moves": [{"source": ref_hjbv, "target": ref_hjbv}]},
    )
    assert r_same.status_code == 200
    assert r_same.json()["can_commit"] is False

    r_conflict = client.post(
        "/api/biobank/preservation/boxes/move/preview",
        json={"mode": "move", "moves": [{"source": ref_hjbv, "target": ref_qdba}]},
    )
    assert r_conflict.status_code == 200
    cjson = r_conflict.json()
    assert cjson["can_commit"] is False
    assert cjson["can_swap"] is True

    # 2) 单盒 swap 互换测试：HJBV-AA 与 QDBA-AA 互换物理槽位，但逻辑 position 保持不变
    r_swap = client.post(
        "/api/biobank/preservation/boxes/move/commit",
        json={"mode": "swap", "moves": [{"source": ref_hjbv, "target": ref_qdba}]},
    )
    assert r_swap.status_code == 200
    sjson = r_swap.json()
    assert sjson["ok"] is True
    assert sjson["mode"] == "swap"
    assert sjson["updated_record_count"] == 2

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    rec_h = sql.execute("SELECT * FROM records WHERE id='r_move_1'").fetchone()
    rec_q = sql.execute("SELECT * FROM records WHERE id='r_swap_1'").fetchone()
    assert rec_h["cabinet_id"] == "cab_legacy"
    assert rec_h["box_id"] == "pbox_leg_1"
    assert rec_h["position"] == "HJBV-AA-01~03"
    assert json.loads(rec_h["metadata"])["boxCode"] == "HJBV-AA"
    assert json.loads(rec_h["metadata"])["physicalBoxId"] == "pbox_leg_1"

    assert rec_q["cabinet_id"] == "cab_hjbv"
    assert rec_q["box_id"] == "pbox_hjbv_aa"
    assert rec_q["position"] == "QDBA-AA-01~03"
    sql.close()

    # 3) 链式 + 跨冰箱批量挪盒：
    #    - 当前位于 ref_qdba 的 HJBV-AA -> ref_hjbv_empty (pbox_empty_1)
    #    - 当前位于 ref_hjbv 的 QDBA-AA -> ref_f2_1 (跨冰箱到 frz_2)
    #    同时测试链式同冰箱移动：再把 pbox_empty_1 (原空槽位不放上面，改为把 ref_qdba 移到 pbox_f2_2 且把 ref_hjbv 移到 ref_qdba 形成链式移位)
    r_chain_prev = client.post(
        "/api/biobank/preservation/boxes/move/preview",
        json={
            "mode": "move",
            "moves": [
                {"source": ref_qdba, "target": ref_f2_2},
                {"source": ref_hjbv, "target": ref_qdba},
            ],
        },
    )
    assert r_chain_prev.status_code == 200
    assert r_chain_prev.json()["can_commit"] is True

    r_chain_commit = client.post(
        "/api/biobank/preservation/boxes/move/commit",
        json={
            "mode": "move",
            "moves": [
                {"source": ref_qdba, "target": ref_f2_2},
                {"source": ref_hjbv, "target": ref_qdba},
            ],
        },
    )
    assert r_chain_commit.status_code == 200
    cc_json = r_chain_commit.json()
    assert cc_json["ok"] is True
    assert cc_json["moved_box_count"] == 2
    assert len(cc_json["physical_tour_stops"]) == 2

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    rec_h2 = sql.execute("SELECT * FROM records WHERE id='r_move_1'").fetchone()
    rec_q2 = sql.execute("SELECT * FROM records WHERE id='r_swap_1'").fetchone()
    # HJBV-AA 移至 frz_2 / pbox_f2_2
    assert rec_h2["freezer_id"] == "frz_2"
    assert rec_h2["box_id"] == "pbox_f2_2"
    assert rec_h2["position"] == "HJBV-AA-01~03"
    # QDBA-AA 移至 frz_1 / pbox_leg_1
    assert rec_q2["freezer_id"] == "frz_1"
    assert rec_q2["box_id"] == "pbox_leg_1"
    assert rec_q2["position"] == "QDBA-AA-01~03"

    # 验证原 pbox_hjbv_aa 已被重置为空盒
    frz1_after = json.loads(sql.execute("SELECT structure FROM freezers WHERE id='frz_1'").fetchone()["structure"])
    frz2_after = json.loads(sql.execute("SELECT structure FROM freezers WHERE id='frz_2'").fetchone()["structure"])
    empty_src_box = frz1_after[0]["cabinets"][0]["drawers"][0]["boxes"][0]
    assert not any(p.get("occupied") for p in empty_src_box["positions"])
    moved_h_box = frz2_after[0]["cabinets"][0]["drawers"][0]["boxes"][1]
    assert moved_h_box["name"] == "HJBV-AA"
    assert any(p.get("occupied") and p.get("sampleId") == "r_move_1" for p in moved_h_box["positions"])
    assert ref_hjbv_empty["box_id"] == "pbox_empty_1"
    assert ref_f2_1["box_id"] == "pbox_f2_1"
    sql.close()

    # 4) 验证 mode="move" 下闭环交叉互换 (pbox_f2_2 <-> pbox_leg_1) 原子成功
    r_cycle_commit = client.post(
        "/api/biobank/preservation/boxes/move/commit",
        json={
            "mode": "move",
            "moves": [
                {"source": ref_f2_2, "target": ref_qdba},
                {"source": ref_qdba, "target": ref_f2_2},
            ],
        },
    )
    assert r_cycle_commit.status_code == 200
    assert r_cycle_commit.json()["ok"] is True

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    assert sql.execute("SELECT box_id FROM records WHERE id='r_move_1'").fetchone()["box_id"] == "pbox_leg_1"
    assert sql.execute("SELECT box_id FROM records WHERE id='r_swap_1'").fetchone()["box_id"] == "pbox_f2_2"
    sql.close()


def test_commit_preservation_rejects_missing_required_fields(tmp_path: Path) -> None:
    """校验保藏提交无论写入策略如何均强制要求原编号、采集地区、分离来源、宿主样本必填。"""
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=SequenceDBManager(tmp_path / "seq.db"),
    )

    # plan 阶段允许暂空必填项，正常算号分配
    plan = svc.plan_preservation(
        [
            {
                "source_module": "blast",
                "original_code": "",
                "species_cn": "哈维氏弧菌",
                "species_latin": "Vibrio harveyi",
            }
        ],
        refresh_remote=False,
    )
    planned_item = dict(plan["items"][0])
    assert planned_item["sample_code"] == "HJBV0001"

    base_complete = {
        **planned_item,
        "original_code": "RAW-01",
        "country": "山东省青岛市",
        "source": "养殖水体",
        "host": "凡纳滨对虾",
        "passage": "P1",
    }

    for missing_key, cn_label in (
        ("original_code", "原编号"),
        ("country", "采集地区"),
        ("source", "分离来源"),
        ("host", "宿主样本"),
        ("passage", "传代代数"),
    ):
        bad = {**base_complete, missing_key: "   "}
        for mode in ("local_fallback", "remote_first"):
            with pytest.raises(ValueError, match=cn_label):
                svc.commit_preservation(
                    {
                        "source_module": "blast",
                        "write_mode": mode,
                        "sync_to_remote": False,
                        "items": [bad],
                    }
                )

    with sqlite3.connect(str(db_path)) as sql_conn:
        assert sql_conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0

    ok_res = svc.commit_preservation(
        {
            "source_module": "blast",
            "write_mode": "local_fallback",
            "sync_to_remote": False,
            "items": [base_complete],
        }
    )
    assert ok_res["batch"]["total_items"] == 1


def test_claim_legacy_defaults_rename_cabinet_to_false(tmp_path: Path) -> None:
    """验证认领存量菌株接口与服务默认不自动重命名冻存架为属码。"""
    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.services.biobank.freezer_binding import (
        commit_claim_legacy_records,
        preview_claim_legacy_records,
    )
    from src.backend.strain_db import StrainDBManager

    req = route_mod.ClaimLegacyRequest(
        freezer_id="frz_1",
        shelf_id="shf_1",
        cabinet_id="cab_legacy",
        genus_code="QDBA",
    )
    assert req.rename_cabinet is False

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus, code_serial)
        VALUES ('leg_keep_name', 'QDBA0001', 'Aeromonas veronii', 'Bacteria', 'QDBA-AA', 'QDBA-AA-01~03', 'QDBA0001', 'QDBA', 1)
        """
    )
    conn.commit()

    preview = preview_claim_legacy_records(conn, "frz_1", "shf_1", "cab_legacy", genus_code="QDBA")
    assert preview["rename_cabinet"] is False
    assert preview["will_rename_cabinet"] is False
    assert preview["target_cabinet_name"] == "F1-L1-R2"

    commit_claim_legacy_records(conn, "frz_1", "shf_1", "cab_legacy", genus_code="QDBA")
    row = conn.execute("SELECT structure FROM freezers WHERE id='frz_1'").fetchone()
    shelves = json.loads(row["structure"])
    cab = shelves[0]["cabinets"][1]
    assert cab["name"] == "F1-L1-R2"
    conn.close()


def test_claim_legacy_skips_records_without_slots_and_binds_valid_boxes(tmp_path: Path) -> None:
    """混合存在无保存位置记录与合法孔位记录时，跳过无孔位记录不占物理盒并放行其余合法记录认领。"""
    from src.backend.services.biobank.freezer_binding import (
        commit_claim_legacy_records,
        preview_claim_legacy_records,
    )
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    _seed_test_freezer(db_path)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # HJPV 混合场景：2 株无保存位置/孔位 + 2 株已有完整盒号与孔位
    conn.execute(
        """
        INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus, code_serial, metadata)
        VALUES
          ('hjpv_1', 'HJPV0001', '', 'Phage', NULL, NULL, 'HJPV0001', 'HJPV', 1, '{"genusCode": "HJPV"}'),
          ('hjpv_2', 'HJPV0002', '', 'Phage', '', '', 'HJPV0002', 'HJPV', 2, '{"genusCode": "HJPV"}'),
          ('hjpv_31', 'HJPV0031', '', 'Phage', 'HJPV-AA', 'HJPV-AA-91~93', 'HJPV0031', 'HJPV', 31, '{"genusCode": "HJPV", "boxCode": "AA"}'),
          ('hjpv_34', 'HJPV0034', '', 'Phage', 'HJPV-AB', 'HJPV-AB-01~03', 'HJPV0034', 'HJPV', 34, '{"genusCode": "HJPV", "boxCode": "AB"}'),
          ('qdpa_1', 'QDPA0001', '', 'Phage', NULL, NULL, 'QDPA0001', 'QDPA', 1, '{"genusCode": "QDPA"}')
        """
    )
    conn.commit()

    # 1. HJPV 预览：跳过 2 株无孔位，不占用伪盒 "HJPV"，只映射 HJPV-AA 与 HJPV-AB，且 can_commit=True
    preview = preview_claim_legacy_records(conn, "frz_1", "shf_1", "cab_legacy", genus_code="HJPV")
    assert preview["can_commit"] is True
    assert preview["matched_record_count"] == 2
    assert preview["matched_box_count"] == 2
    assert preview["skipped_without_slots_count"] == 2
    assert preview["skipped_sample_codes"] == ["HJPV0001", "HJPV0002"]
    assert [m["logical_box_code"] for m in preview["box_mappings"]] == ["HJPV-AA", "HJPV-AB"]
    assert all(not m["physical_conflict"] for m in preview["box_mappings"])
    assert any("尚未登记保存位置" in w for w in preview["warnings"])

    # 2. HJPV 提交：仅绑定合法的 2 株，无孔位的 2 株维持未绑定
    committed = commit_claim_legacy_records(conn, "frz_1", "shf_1", "cab_legacy", genus_code="HJPV")
    assert committed["ok"] is True
    assert committed["claimed_count"] == 2
    assert committed["updated_box_count"] == 2
    assert committed["skipped_without_slots_count"] == 2
    assert conn.execute("SELECT freezer_id FROM records WHERE id='hjpv_1'").fetchone()["freezer_id"] is None
    assert conn.execute("SELECT freezer_id FROM records WHERE id='hjpv_31'").fetchone()["freezer_id"] == "frz_1"
    assert conn.execute("SELECT freezer_id FROM records WHERE id='hjpv_34'").fetchone()["freezer_id"] == "frz_1"

    # 3. QDPA 全部无孔位：不占用任何物理盒，can_commit=False，给出明确提示
    qdpa_prev = preview_claim_legacy_records(conn, "frz_1", "shf_1", "cab_legacy", genus_code="QDPA")
    assert qdpa_prev["can_commit"] is False
    assert qdpa_prev["matched_record_count"] == 0
    assert qdpa_prev["matched_box_count"] == 0
    assert qdpa_prev["skipped_without_slots_count"] == 1
    assert qdpa_prev["box_mappings"] == []
    assert any("尚未登记保存位置" in w for w in qdpa_prev["warnings"])
    conn.close()


def test_phage_genus_rule_isolation_summary_sync_and_commit(tmp_path: Path) -> None:
    """验证细菌/噬菌体属码隔离、噬菌体编码汇总同步以及保藏入库为 Phage/P。"""
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_allocator import (
        resolve_species_to_genus,
        suggest_genus_code,
    )
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    xlsx_path = _build_minimal_xlsx(
        tmp_path / "phage_inventory.xlsx",
        [
            ("编码汇总", [["名称", "噬菌体"], ["弧菌属", "HJPV"], ["测试噬菌体属", "CSPT"]]),
            ("HJPV", [["编号", "标识", "保存位置", "入库时间", "种名"], ["示例：HJPV0000", "-", "HJPV-AA-01~03", "2026-09-10", "副溶血弧菌噬菌体"]]),
        ],
    )
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "本地噬菌体台账",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=SequenceDBManager(tmp_path / "seq.db"),
    )

    rules = svc.list_genus_rules_with_stats()
    codes = {r["genus_code"] for r in rules}
    assert {"HJBV", "HJPV", "QDBA", "QDPA"}.issubset(codes)

    # 细菌与噬菌体属码必须按类型严格隔离
    bac_match = resolve_species_to_genus("副溶血弧菌", "Vibrio parahaemolyticus", rules, sample_type="Bacteria")
    phage_match = resolve_species_to_genus("副溶血弧菌", "Vibrio parahaemolyticus", rules, sample_type="Phage")
    assert bac_match["genus_code"] == "HJBV"
    assert phage_match["genus_code"] == "HJPV"

    phage_name_match = resolve_species_to_genus("副溶血弧菌噬菌体", "", rules)
    assert phage_name_match["genus_code"] == "HJPV"

    sug_p = suggest_genus_code("测试属", "Testgenus", category="P")
    if not sug_p.get("missing_dependency"):
        assert sug_p["suggested_code"] == "CSPT"

    # 兼容 ['名称', '噬菌体'] 编码汇总同步
    sync_res = svc.sync_genus_rules_from_connector(connector["id"])
    assert any(r["genus_code"] == "CSPT" for r in sync_res["rules"])

    plan = svc.plan_preservation(
        [
            {
                "source_module": "manual",
                "sample_type": "Phage",
                "species_cn": "副溶血弧菌噬菌体",
                "species_latin": "Vibrio parahaemolyticus",
                "original_code": "HP009",
                "country": "湖北省武汉市",
                "source": "养殖水体",
                "host": "HJBV0001",
                "passage": "P1",
                "max_titer": "2e10",
                "optimal_medium": "2XLBS",
                "has_depolymerase_halo": "是",
                "is_base_formula": "否",
            }
        ],
        connector_id=connector["id"],
        refresh_remote=False,
    )
    planned = dict(plan["items"][0])
    assert planned["genus_code"] == "HJPV"
    assert planned["sample_code"] == "HJPV0001"
    assert planned["sample_type"] == "Phage"

    commit_res = svc.commit_preservation(
        {
            "source_module": "manual",
            "connector_id": connector["id"],
            "sync_to_remote": False,
            "items": [planned],
        }
    )
    assert commit_res["batch"]["total_items"] == 1

    with sqlite3.connect(str(db_path)) as sql:
        sql.row_factory = sqlite3.Row
        rec = sql.execute("SELECT * FROM records WHERE sample_code='HJPV0001'").fetchone()
        assert rec is not None
        assert rec["sample_type"] == "Phage"
        assert rec["code_category"] == "P"
        meta = json.loads(rec["metadata"])
        assert meta["maxTiter"] == "2e10"
        assert meta["optimalMedium"] == "2XLBS"
        assert meta["hasDepolymeraseHalo"] == "是"
        assert meta["isBaseFormula"] == "否"


def test_phage_preservation_full_pipeline_routing_wgs_and_remote_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证噬菌体批量保藏全链路：P属码建议、未知属不落ZJ、必填放行、双文档路由、WGS关联及远端更新同步。"""
    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_allocator import (
        resolve_species_to_genus,
        validate_preservation_required_fields,
    )
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    seq_mgr = SequenceDBManager(tmp_path / "sequences.db")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )

    bac_xlsx = _build_minimal_xlsx(tmp_path / "bacteria.xlsx", _sample_workbook_sheets())
    phage_xlsx = _build_minimal_xlsx(
        tmp_path / "phage.xlsx",
        [("HJPV", [["编号", "标识", "保存位置", "入库时间", "种名"], ["示例：HJPV0000", "-", "HJPV-AA-01~03", "2026-10-01", "副溶血弧菌噬菌体"]])],
    )
    bac_conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "腾讯文档-菌株入库表",
            "target_type": "strain_records",
            "config": {"path": str(bac_xlsx)},
        }
    )
    phage_conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "腾讯文档-噬菌体入库表",
            "target_type": "strain_records",
            "config": {"path": str(phage_xlsx)},
        }
    )

    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=seq_mgr,
    )

    # 1. list_genus_rules_with_stats 必须带 category / is_phage，suggest 路由支持 category="P"
    rules = svc.list_genus_rules_with_stats()
    hjpv_rule = next(r for r in rules if r["genus_code"] == "HJPV")
    assert hjpv_rule["category"] == "P"
    assert hjpv_rule["is_phage"] is True

    monkeypatch.setattr(route_mod, "_get_preservation_service", lambda: svc)
    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    sug_resp = client.post(
        "/api/biobank/preservation/genus-rules/suggest",
        json={"genus_cn": "摩根菌属", "genus_latin": "Morganella", "category": "P"},
    )
    assert sug_resp.status_code == 200
    assert sug_resp.json()["suggested_code"] == "MGPM"

    # 2. 噬菌体未知属不得静默落入细菌杂菌 ZJ
    unknown_phage = resolve_species_to_genus("全新未知噬菌体", "Novumvirus novum", rules, sample_type="Phage")
    assert unknown_phage["matched"] is False
    assert unknown_phage["genus_code"] == ""
    assert unknown_phage["sheet_name"] == ""

    # 3. 必填校验：噬菌体须填 phage_original_code + source + optimal_host_code + passage 才可放行
    req_check = validate_preservation_required_fields(
        [
            {
                "sample_type": "Phage",
                "genus_code": "HJPV",
                "sample_code": "HJPV0001",
                "source": "广东湛江养殖海水",
                "passage": "P1",
                "metadata": {
                    "phageOriginalCode": "HP-99",
                    "optimalHostCode": "HJBV0008",
                },
            }
        ]
    )
    assert req_check["ok"] is True

    # 4. 未显式传 connector_id 时，_resolve_strain_connector 应按 sample_type 分流到对应连接器
    resolved_phage_conn = svc._resolve_strain_connector(None, sample_type="Phage")
    resolved_bac_conn = svc._resolve_strain_connector(None, sample_type="Bacteria")
    assert resolved_phage_conn is not None and resolved_phage_conn["id"] == phage_conn["id"]
    assert resolved_bac_conn is not None and resolved_bac_conn["id"] == bac_conn["id"]

    # 5. 提交噬菌体保藏附带序列 -> 应记为 WGS 而非 16S，且 get_batch 输出含 sample_type
    plan = svc.plan_preservation(
        [
            {
                "source_module": "manual",
                "sample_type": "Phage",
                "species_cn": "副溶血弧菌噬菌体",
                "species_latin": "Vibrio parahaemolyticus phage",
                "source": "养殖海水",
                "sequence": "ATGCTAGCTAGCTAGCTAGCTA",
                "phage_original_code": "HP-77",
                "initial_host_code": "HJBV0001",
                "optimal_host_code": "HJBV0008",
                "passage": "P1",
                "max_titer": "3e10",
                "lifestyle": "烈性",
            }
        ],
        connector_id=phage_conn["id"],
        refresh_remote=False,
    )
    committed = svc.commit_preservation(
        {
            "connector_id": phage_conn["id"],
            "source_module": "manual",
            "sync_to_remote": False,
            "items": plan["items"],
        }
    )
    batch_id = committed["batch"]["id"]
    rec_id = committed["items"][0]["record_id"]

    batch_detail = svc.get_batch(batch_id)
    assert batch_detail["items"][0]["sample_type"] == "Phage"

    linked_seqs = seq_mgr.load_sequences_by_sample(rec_id)
    assert len(linked_seqs) == 1
    assert linked_seqs[0]["seqType"] == "WGS"

    with sqlite3.connect(str(db_path)) as sql:
        sql.row_factory = sqlite3.Row
        rec = sql.execute("SELECT * FROM records WHERE id=?", (rec_id,)).fetchone()
        assert rec["strain"] == "HP-77"
        assert rec["host"] == "HJBV0008"

    # 6. 单字段远端更新回写本地：噬菌体专属列须同步至 metadata 与标量列
    svc._apply_remote_field_updates_locally(
        committed["items"][0]["sample_code"],
        {
            "updated_fields": {
                "毒株来源": "广西北海近海",
                "噬菌体原始编号": "HP-77-REV",
                "初始宿主菌编号": "HJBV0002",
                "最适宿主菌编号": "HJBV0012",
                "最适扩增温度": "30",
                "最高扩增效价": "5e11",
                "最适培养基条件": "2XLBS",
                "生活习性": "裂解",
                "是否有解聚环": "是",
                "是否为基础方": "是",
            }
        },
    )
    with sqlite3.connect(str(db_path)) as sql:
        sql.row_factory = sqlite3.Row
        rec2 = sql.execute("SELECT * FROM records WHERE id=?", (rec_id,)).fetchone()
        assert rec2["strain"] == "HP-77-REV"
        assert rec2["host"] == "HJBV0012"
        assert rec2["source"] == "广西北海近海"
        meta2 = json.loads(rec2["metadata"])
        assert meta2["phageOriginalCode"] == "HP-77-REV"
        assert meta2["initialHostCode"] == "HJBV0002"
        assert meta2["optimalHostCode"] == "HJBV0012"
        assert meta2["growthTemp"] == "30"
        assert meta2["maxTiter"] == "5e11"
        assert meta2["optimalMedium"] == "2XLBS"
        assert meta2["lifestyle"] == "裂解"
        assert meta2["hasDepolymeraseHalo"] == "是"
        assert meta2["isBaseFormula"] == "是"


def test_preservation_batch_history_keeps_only_latest_five(tmp_path: Path) -> None:
    """历史保藏批次最多保留最近 5 条，更早批次连同明细被覆盖删除。"""
    from src.backend.services.biobank.preservation_service import (
        MAX_PRESERVATION_BATCHES,
        PreservationService,
    )
    from src.backend.strain_db import StrainDBManager

    assert MAX_PRESERVATION_BATCHES == 5
    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    svc = PreservationService(db_path=db_path)

    conn = svc._connect()
    try:
        for idx in range(8):
            batch_id = f"pres_test{idx:02d}"
            created = f"2026-12-{idx + 1:02d}T00:00:00+00:00"
            conn.execute(
                """
                INSERT INTO preservation_batches (
                    id, connector_id, source_module, status, total_items,
                    synced_items, failed_items, print_status, remote_error,
                    tsv_by_sheet_json, created_at, updated_at
                ) VALUES (?, NULL, 'manual', 'local_only', 1, 0, 0, 'pending', NULL, '{}', ?, ?)
                """,
                (batch_id, created, created),
            )
            conn.execute(
                """
                INSERT INTO preservation_batch_items (
                    id, batch_id, record_id, sample_code, genus_code, sheet_name,
                    serial_number, box_id, position, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, 'TEST', 'TEST', 1, 'TEST-AA', 'TEST-AA-01~03', ?, ?)
                """,
                (f"pbi_{idx}", batch_id, f"TEST{idx:04d}", created, created),
            )
        conn.commit()
    finally:
        conn.close()

    # 存量 8 条在读取历史时收敛为最近 5 条，更早批次被覆盖删除
    batches = svc.list_batches()
    assert len(batches) == MAX_PRESERVATION_BATCHES
    assert [b["id"] for b in batches] == [
        "pres_test07",
        "pres_test06",
        "pres_test05",
        "pres_test04",
        "pres_test03",
    ]

    with sqlite3.connect(db_path) as sql:
        assert sql.execute("SELECT COUNT(*) FROM preservation_batches").fetchone()[0] == 5
        assert sql.execute("SELECT COUNT(*) FROM preservation_batch_items").fetchone()[0] == 5
        stale = sql.execute(
            "SELECT COUNT(*) FROM preservation_batch_items WHERE batch_id IN (?, ?, ?)",
            ("pres_test00", "pres_test01", "pres_test02"),
        ).fetchone()[0]
        assert stale == 0

    # 再插入一条新批次后，最旧一条（pres_test03）同样被覆盖
    conn = svc._connect()
    try:
        created = "2026-12-09T00:00:00+00:00"
        conn.execute(
            """
            INSERT INTO preservation_batches (
                id, connector_id, source_module, status, total_items,
                synced_items, failed_items, print_status, remote_error,
                tsv_by_sheet_json, created_at, updated_at
            ) VALUES ('pres_test08', NULL, 'manual', 'local_only', 1, 0, 0, 'pending', NULL, '{}', ?, ?)
            """,
            (created, created),
        )
        assert svc._prune_preservation_batches_with_conn(conn) == 1
        conn.commit()
    finally:
        conn.close()

    ids = [b["id"] for b in svc.list_batches()]
    assert ids == ["pres_test08", "pres_test07", "pres_test06", "pres_test05", "pres_test04"]


def test_custom_tube_count_allocation_validation_commit_and_label_payload(tmp_path: Path) -> None:
    """验证统一/单独自定义保种管数（1~12管）的算号排布、跨盒不拆管、格式校验与标签管数展开全链路。"""
    import sqlite3

    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.preservation_allocator import (
        allocate_slots_gap_first,
        build_label_print_payload,
        validate_preservation_row_format,
    )
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.strain_db import StrainDBManager

    allocated = allocate_slots_gap_first(
        {},
        [
            {"species_cn": "副溶血弧菌", "tube_count": 1},
            {"species_cn": "副溶血弧菌", "tube_count": 2},
            {"species_cn": "副溶血弧菌", "tube_count": 4},
        ],
    )
    assert [it["sample_code"] for it in allocated] == ["HJBV0001", "HJBV0002", "HJBV0003"]
    assert allocated[0]["tube_slots"] == ["01"]
    assert allocated[0]["position"] == "HJBV-AA-01"
    assert allocated[0]["tube_count"] == 1
    assert allocated[1]["tube_slots"] == ["02", "03"]
    assert allocated[1]["position"] == "HJBV-AA-02~03"
    assert allocated[2]["tube_slots"] == ["04", "05", "06", "07"]
    assert allocated[2]["position"] == "HJBV-AA-04~07"

    # 跨盒不拆管：AA 盒仅剩 99~100 两孔时，申请 4 管应自动顺延至 AB 盒 01~04
    allocated_wrap = allocate_slots_gap_first(
        {k: set(range(1, 34)) for k in ("HJBV",)},
        [{"species_cn": "副溶血弧菌", "tube_count": 4}],
        existing_occupied_slots_by_genus={"HJBV": {0: set(range(1, 99))}},
    )
    assert allocated_wrap[0]["position"] == "HJBV-AB-01~04"
    assert allocated_wrap[0]["tube_slots"] == ["01", "02", "03", "04"]

    # 自定义管数校验应接受单孔与 4 管区间，而未传 allow_custom_layout 时 2 孔违规仍应拦下
    assert validate_preservation_row_format(allocated[0])["ok"] is True
    assert validate_preservation_row_format(allocated[1])["ok"] is True
    assert validate_preservation_row_format(allocated[2])["ok"] is True
    assert (
        validate_preservation_row_format(
            {"sample_code": "HJBV0009", "genus_code": "HJBV", "species_cn": "弧菌", "position": "HJBV-AA-01~02", "storage_date": "2026-12-07"}
        )["ok"]
        is False
    )

    # 全链路 plan -> commit -> build_label_print_payload 保持 1 管 / 2 管 / 4 管
    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    svc = PreservationService(db_path=db_path, sequence_db=SequenceDBManager(tmp_path / "seq.db"))
    plan = svc.plan_preservation(
        [
            {"source_module": "manual", "original_code": "O-1", "species_cn": "副溶血弧菌", "country": "青岛", "source": "海水", "host": "对虾", "passage": "P1", "tube_count": 1},
            {"source_module": "manual", "original_code": "O-2", "species_cn": "副溶血弧菌", "country": "青岛", "source": "海水", "host": "对虾", "passage": "P1", "tube_count": 2},
            {"source_module": "manual", "original_code": "O-3", "species_cn": "副溶血弧菌", "country": "青岛", "source": "海水", "host": "对虾", "passage": "P1", "tube_count": 4},
        ],
        refresh_remote=False,
    )
    assert [it["position"] for it in plan["items"]] == ["HJBV-AA-01", "HJBV-AA-02~03", "HJBV-AA-04~07"]
    assert plan["box_bindings"][0]["tube_count"] == 7

    commit_res = svc.commit_preservation(
        {
            "source_module": "manual",
            "sync_to_remote": False,
            "write_mode": "local_fallback",
            "items": plan["items"],
        }
    )
    assert commit_res["ok"] is True
    payload = commit_res["label_print_payload"]
    assert [job["tube_count"] for job in payload["jobs"]] == [1, 2, 4]
    assert [job["tube_slots"] for job in payload["jobs"]] == [["01"], ["02", "03"], ["04", "05", "06", "07"]]

    reloaded_payload = build_label_print_payload(commit_res["batch"], commit_res["items"])
    assert [job["tube_count"] for job in reloaded_payload["jobs"]] == [1, 2, 4]

    # 下一轮默认 3 管继续保藏，不得与前面已占 01~07 冲突
    plan2 = svc.plan_preservation(
        [{"source_module": "manual", "original_code": "O-4", "species_cn": "副溶血弧菌", "country": "青岛", "source": "海水", "host": "对虾"}],
        refresh_remote=False,
    )
    assert plan2["items"][0]["sample_code"] == "HJBV0004"
    assert plan2["items"][0]["position"] == "HJBV-AA-08~10"
    with sqlite3.connect(db_path) as sql:
        meta_row = sql.execute("SELECT metadata FROM records WHERE sample_code = 'HJBV0002'").fetchone()
        assert '"tubeCount": 2' in str(meta_row[0])


def test_preservation_passage_roundtrip_to_records_and_label_payload(tmp_path: Path) -> None:
    """验证批量保藏传代代数必填拦截及 P1/2 -> P1/P2 落盘到 records 与标签打印完整闭环。"""
    import json
    import sqlite3

    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.label_print.biobank_adapter import (
        preservation_payload_to_label_records,
    )
    from src.backend.services.biobank.preservation_allocator import validate_preservation_required_fields
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    svc = PreservationService(db_path=db_path, sequence_db=SequenceDBManager(tmp_path / "seq.db"))

    # 1. 空传代代数与 P0/0 均应被必填校验与 commit 拦截
    for bad_passage in ("", "   ", "0", "P0", "p0"):
        bad_plan = svc.plan_preservation(
            [
                {
                    "source_module": "manual",
                    "original_code": "PASS-EMPTY",
                    "species_cn": "副溶血弧菌",
                    "species_latin": "Vibrio parahaemolyticus",
                    "country": "青岛",
                    "source": "海水",
                    "host": "对虾",
                    "passage": bad_passage,
                }
            ],
            refresh_remote=False,
        )
        assert bad_plan["items"][0].get("passage") == ""
        req_check = validate_preservation_required_fields(bad_plan["items"])
        assert req_check["ok"] is False
        assert any("传代代数" in msg for msg in req_check["errors"])
        with pytest.raises(ValueError, match="传代代数"):
            svc.commit_preservation(
                {
                    "source_module": "manual",
                    "sync_to_remote": False,
                    "write_mode": "local_fallback",
                    "items": bad_plan["items"],
                }
            )

    # 2. 正向填写 P1 / 2 -> 规范化为 P1 / P2 完整落盘与生成标签载荷
    drafts = [
        {
            "source_module": "manual",
            "original_code": "PASS-1",
            "species_cn": "副溶血弧菌",
            "species_latin": "Vibrio parahaemolyticus",
            "country": "青岛",
            "source": "海水",
            "host": "对虾",
            "passage": "P1",
        },
        {
            "source_module": "manual",
            "original_code": "PASS-2",
            "species_cn": "副溶血弧菌",
            "species_latin": "Vibrio parahaemolyticus",
            "country": "青岛",
            "source": "海水",
            "host": "对虾",
            "passage": "2",
        },
    ]

    plan = svc.plan_preservation(drafts, refresh_remote=False)
    assert plan["format_validation"]["ok"] is True
    assert [it.get("passage") for it in plan["items"]] == ["P1", "P2"]

    commit_res = svc.commit_preservation(
        {
            "source_module": "manual",
            "sync_to_remote": False,
            "write_mode": "local_fallback",
            "items": plan["items"],
        }
    )
    assert commit_res["ok"] is True

    with sqlite3.connect(db_path) as sql:
        sql.row_factory = sqlite3.Row
        rows = sql.execute(
            "SELECT sample_code, code_passage, metadata FROM records "
            "WHERE sample_code IN ('HJBV0001', 'HJBV0002') ORDER BY sample_code ASC"
        ).fetchall()
    assert len(rows) == 2
    assert [r["code_passage"] for r in rows] == [1, 2]
    metas = [json.loads(r["metadata"] or "{}") for r in rows]
    assert [m.get("passageNumber") for m in metas] == ["P1", "P2"]

    jobs = commit_res["label_print_payload"]["jobs"]
    assert [job.get("passage") for job in jobs] == ["P1", "P2"]

    batch_id = commit_res["batch"]["id"]
    batch_detail = svc.get_batch(batch_id)
    assert [it.get("passage") for it in batch_detail["items"]] == ["P1", "P2"]

    reprint_payload = svc.get_batch_print_payload(batch_id)
    assert [job.get("passage") for job in reprint_payload["jobs"]] == ["P1", "P2"]

    label_records = preservation_payload_to_label_records(reprint_payload, expand_tubes=False)
    assert [rec.get("passage") for rec in label_records] == ["P1", "P2"]


def test_preservation_backfill_passage_for_legacy_batches_and_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证过往历史保藏批次与存量库存记录按缺失/按株/批量补填传代代数并同步更新路由闭环。"""
    import json
    import sqlite3

    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    svc = PreservationService(db_path=db_path, sequence_db=SequenceDBManager(tmp_path / "seq.db"))

    # 先正常保藏 2 株（HJBV0001 / HJBV0002），再手工模拟历史遗留（清空代数）
    plan = svc.plan_preservation(
        [
            {
                "source_module": "manual",
                "original_code": "LEG-1",
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "青岛",
                "source": "海水",
                "host": "对虾",
                "passage": "P1",
            },
            {
                "source_module": "manual",
                "original_code": "LEG-2",
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "青岛",
                "source": "海水",
                "host": "对虾",
                "passage": "P4",
            },
        ],
        refresh_remote=False,
    )
    commit_res = svc.commit_preservation(
        {"source_module": "manual", "sync_to_remote": False, "write_mode": "local_fallback", "items": plan["items"]}
    )
    batch_id = commit_res["batch"]["id"]

    # 模拟过往未录代数的旧批次：清空 HJBV0001 代数，保留 HJBV0002 的 P4；并插入第 3 条孤立旧台账记录 HJBV0099
    with sqlite3.connect(db_path) as sql:
        sql.row_factory = sqlite3.Row
        r1 = sql.execute("SELECT metadata FROM records WHERE sample_code='HJBV0001'").fetchone()
        m1 = json.loads(r1["metadata"] or "{}")
        m1.pop("passageNumber", None)
        sql.execute(
            "UPDATE records SET code_passage = NULL, metadata = ? WHERE sample_code='HJBV0001'",
            (json.dumps(m1, ensure_ascii=False),),
        )
        pbi1 = sql.execute("SELECT metadata_json FROM preservation_batch_items WHERE sample_code='HJBV0001'").fetchone()
        pm1 = json.loads(pbi1["metadata_json"] or "{}")
        pm1.pop("passageNumber", None)
        sql.execute(
            "UPDATE preservation_batch_items SET metadata_json = ? WHERE sample_code='HJBV0001'",
            (json.dumps(pm1, ensure_ascii=False),),
        )
        sql.execute(
            "INSERT INTO records (id, name, species, sample_type, sample_code, code_genus, code_serial, metadata) "
            "VALUES ('legacy_solo_1', 'HJBV0099', '副溶血弧菌', 'Bacteria', 'HJBV0099', 'HJBV', 99, '{}')"
        )
        sql.commit()

    batches = svc.list_batches()
    assert batches[0]["id"] == batch_id
    assert batches[0]["missing_passage_count"] == 1

    # 1. only_missing=True 只补 HJBV0001 为 P1，保留 HJBV0002 原有的 P4
    res1 = svc.update_batch_passage(batch_id, passage="1", only_missing=True)
    assert res1["ok"] is True
    assert res1["updated_items"] == 1
    assert res1["updated_records"] == 1
    assert [j["passage"] for j in res1["label_print_payload"]["jobs"]] == ["P1", "P4"]
    assert svc.list_batches()[0]["missing_passage_count"] == 0

    with sqlite3.connect(db_path) as sql:
        sql.row_factory = sqlite3.Row
        rec1 = sql.execute("SELECT code_passage, metadata FROM records WHERE sample_code='HJBV0001'").fetchone()
        rec2 = sql.execute("SELECT code_passage, metadata FROM records WHERE sample_code='HJBV0002'").fetchone()
        assert rec1["code_passage"] == 1
        assert json.loads(rec1["metadata"])["passageNumber"] == "P1"
        assert rec2["code_passage"] == 4
        assert json.loads(rec2["metadata"])["passageNumber"] == "P4"

    # 2. 按株 item_passages 精准覆写并通过 FastAPI 路由校验
    monkeypatch.setattr(route_mod, "_get_preservation_service", lambda: svc)
    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    r_batch = client.post(
        f"/api/biobank/preservation/batches/{batch_id}/passage",
        json={"item_passages": {"HJBV0001": "P3"}},
    )
    assert r_batch.status_code == 200
    assert [j["passage"] for j in r_batch.json()["label_print_payload"]["jobs"]] == ["P3", "P4"]

    # 3. scope='all_missing' 补填过往所有缺失代数的台账记录（仅补 legacy_solo_1 为 P2，不覆写 P3/P4）
    r_all = client.post(
        "/api/biobank/preservation/records/backfill-passage",
        json={"passage": "P2", "only_missing": True, "scope": "all_missing"},
    )
    assert r_all.status_code == 200
    assert r_all.json()["updated_records"] == 1

    with sqlite3.connect(db_path) as sql:
        sql.row_factory = sqlite3.Row
        solo = sql.execute("SELECT code_passage, metadata FROM records WHERE id='legacy_solo_1'").fetchone()
        assert solo["code_passage"] == 2
        assert json.loads(solo["metadata"])["passageNumber"] == "P2"
        rec1_after = sql.execute("SELECT code_passage FROM records WHERE sample_code='HJBV0001'").fetchone()
        assert rec1_after["code_passage"] == 3


def test_preservation_backfill_label_info_batch_and_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证通用标签遗漏信息（代数/种名/学名/日期/原编号/宿主/效价）的检测、补填、写回与打印载荷联动。"""
    import json
    import sqlite3

    from src.backend.routes import biobank_preservation as route_mod
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.label_print.biobank_adapter import strain_records_to_label_records
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    svc = PreservationService(db_path=db_path, sequence_db=SequenceDBManager(tmp_path / "seq.db"))

    plan = svc.plan_preservation(
        [
            {
                "source_module": "manual",
                "sample_type": "Bacteria",
                "original_code": "BAC-01",
                "species_cn": "副溶血弧菌",
                "species_latin": "Vibrio parahaemolyticus",
                "country": "青岛",
                "source": "海水",
                "host": "对虾",
                "passage": "P1",
                "storage_date": "2026-12-01",
            },
            {
                "source_module": "manual",
                "sample_type": "Phage",
                "phage_original_code": "PHG-01",
                "original_code": "PHG-01",
                "species_cn": "副溶血弧菌噬菌体",
                "species_latin": "",
                "genus_code": "HJPV",
                "source": "海水",
                "optimal_host_code": "HJBV0009",
                "host": "HJBV0009",
                "max_titer": "1e9",
                "passage": "P1",
                "storage_date": "2026-12-01",
            },
        ],
        refresh_remote=False,
    )
    commit_res = svc.commit_preservation(
        {"source_module": "manual", "sync_to_remote": False, "write_mode": "local_fallback", "items": plan["items"]}
    )
    batch_id = commit_res["batch"]["id"]

    # 模拟遗漏关键标签字段的历史批次：细菌缺学名与代数，噬菌体缺效价与代数
    with sqlite3.connect(db_path) as sql:
        sql.row_factory = sqlite3.Row
        r_bac = sql.execute("SELECT metadata FROM records WHERE sample_code='HJBV0001'").fetchone()
        m_bac = json.loads(r_bac["metadata"] or "{}")
        m_bac.pop("passageNumber", None)
        m_bac.pop("speciesLatin", None)
        sql.execute(
            "UPDATE records SET code_passage = NULL, species = '副溶血弧菌', metadata = ? WHERE sample_code='HJBV0001'",
            (json.dumps(m_bac, ensure_ascii=False),),
        )
        p_bac = sql.execute("SELECT metadata_json FROM preservation_batch_items WHERE sample_code='HJBV0001'").fetchone()
        pm_bac = json.loads(p_bac["metadata_json"] or "{}")
        pm_bac.pop("passageNumber", None)
        sql.execute(
            "UPDATE preservation_batch_items SET species_latin = '', metadata_json = ? WHERE sample_code='HJBV0001'",
            (json.dumps(pm_bac, ensure_ascii=False),),
        )

        r_phg = sql.execute("SELECT metadata FROM records WHERE sample_code='HJPV0001'").fetchone()
        m_phg = json.loads(r_phg["metadata"] or "{}")
        m_phg.pop("passageNumber", None)
        m_phg.pop("maxTiter", None)
        sql.execute(
            "UPDATE records SET code_passage = NULL, metadata = ? WHERE sample_code='HJPV0001'",
            (json.dumps(m_phg, ensure_ascii=False),),
        )
        p_phg = sql.execute("SELECT metadata_json FROM preservation_batch_items WHERE sample_code='HJPV0001'").fetchone()
        pm_phg = json.loads(p_phg["metadata_json"] or "{}")
        pm_phg.pop("passageNumber", None)
        pm_phg.pop("maxTiter", None)
        sql.execute(
            "UPDATE preservation_batch_items SET metadata_json = ? WHERE sample_code='HJPV0001'",
            (json.dumps(pm_phg, ensure_ascii=False),),
        )
        sql.execute(
            "INSERT INTO records (id, name, species, sample_type, sample_code, code_genus, code_serial, collection_date, metadata) "
            "VALUES ('legacy_lbl_1', 'HJBV0088', '溶藻弧菌', 'Bacteria', 'HJBV0088', 'HJBV', 88, '2026-11-20', '{\"storageDate\": \"2026-11-20\"}')"
        )
        sql.commit()

    batches = svc.list_batches()
    assert batches[0]["missing_info_count"] == 2
    assert set(["代数", "学名", "效价"]).issubset(set(batches[0]["missing_fields_summary"]))

    monkeypatch.setattr(route_mod, "_get_preservation_service", lambda: svc)
    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    r_info = client.post(
        f"/api/biobank/preservation/batches/{batch_id}/label-info",
        json={
            "fields": {"passage": "P1", "storage_date": "2026-12-08"},
            "only_missing": True,
            "item_updates": {
                "HJBV0001": {"species_latin": "Vibrio parahaemolyticus"},
                "HJPV0001": {"max_titer": "2e10", "host": "HJBV0001"},
            },
        },
    )
    assert r_info.status_code == 200
    payload_jobs = r_info.json()["label_print_payload"]["jobs"]
    assert payload_jobs[0]["passage"] == "P1"
    assert payload_jobs[0]["species_latin"] == "Vibrio parahaemolyticus"
    assert payload_jobs[0]["storage_date"] == "2026-12-01"
    assert payload_jobs[1]["passage"] == "P1"
    assert payload_jobs[1]["max_titer"] == "2e10"
    assert payload_jobs[1]["host"] == "HJBV0001"

    assert svc.list_batches()[0]["missing_info_count"] == 0
    assert svc.list_batches()[0]["missing_fields_summary"] == []

    with sqlite3.connect(db_path) as sql:
        sql.row_factory = sqlite3.Row
        bac_row = sql.execute("SELECT * FROM records WHERE sample_code='HJBV0001'").fetchone()
        phg_row = sql.execute("SELECT * FROM records WHERE sample_code='HJPV0001'").fetchone()
        assert bac_row["code_passage"] == 1
        bac_meta = json.loads(bac_row["metadata"])
        assert bac_meta["passageNumber"] == "P1"
        assert bac_meta["speciesLatin"] == "Vibrio parahaemolyticus"
        assert json.loads(phg_row["metadata"])["maxTiter"] == "2e10"

        adapted = strain_records_to_label_records([dict(bac_row)], expand_tubes=False)
        assert adapted[0]["latin_name"] == "Vibrio parahaemolyticus"
        assert adapted[0]["passage"] == "P1"

    # 测试按选定记录及全库缺失回填接口（only_missing=True 不覆写已有 collection_date='2026-11-20'）
    r_sel = client.post(
        "/api/biobank/preservation/records/backfill-label-info",
        json={
            "scope": "selected",
            "sample_codes": ["HJBV0088"],
            "fields": {"species_latin": "Vibrio alginolyticus", "storage_date": "2026-12-08"},
            "only_missing": True,
        },
    )
    assert r_sel.status_code == 200
    assert r_sel.json()["updated_records"] == 1

    r_all = client.post(
        "/api/biobank/preservation/records/backfill-label-info",
        json={
            "scope": "all_missing",
            "fields": {"passage": "P2"},
            "only_missing": True,
        },
    )
    assert r_all.status_code == 200
    assert r_all.json()["updated_records"] == 1

    with sqlite3.connect(db_path) as sql:
        sql.row_factory = sqlite3.Row
        leg = sql.execute("SELECT * FROM records WHERE id='legacy_lbl_1'").fetchone()
        assert leg["collection_date"] == "2026-11-20"
        assert leg["code_passage"] == 2
        leg_meta = json.loads(leg["metadata"])
        assert leg_meta["speciesLatin"] == "Vibrio alginolyticus"
        assert leg_meta["passageNumber"] == "P2"


def test_preservation_is_sequenced_no_default_yes_and_phage_origin_fields(tmp_path: Path) -> None:
    """校验未显式录入是否测序时不再默认填是，且噬菌体地址来源与毒株来源均可正常保藏写回。"""
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_allocator import (
        STANDARD_PHAGE_PRESERVATION_HEADERS,
        allocate_slots_gap_first,
        build_standard_row_values,
        validate_preservation_required_fields,
    )
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    seq_db_path = tmp_path / "sequences.db"
    StrainDBManager(db_path).cleanup()
    seq_mgr = SequenceDBManager(seq_db_path)

    xlsx_path = _build_minimal_xlsx(
        tmp_path / "phage_origin.xlsx",
        [
            ("编码汇总", [["名称", "噬菌体"], ["弧菌属", "HJPV"]]),
            ("HJPV", [list(STANDARD_PHAGE_PRESERVATION_HEADERS)]),
        ],
    )
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    phage_conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "测试噬菌体入库表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    pipeline.commit_sync(phage_conn["id"], sheet_id=ALL_STRAIN_SHEETS_ID)

    # 1. 携带序列但未指定 is_sequenced 时，不得自动填“是”
    alloc_items = allocate_slots_gap_first(
        {},
        [
            {
                "sample_type": "Phage",
                "genus_code": "HJPV",
                "species_cn": "副溶血弧菌噬菌体",
                "phage_original_code": "HP-101",
                "original_code": "HP-101",
                "country": "湖北省武汉市",
                "optimal_host_code": "HJBV0001",
                "host": "HJBV0001",
                "passage": "P1",
                "sequence": "ATGCTAGCTAGCTAGCTAGCTA",
            },
            {
                "sample_type": "Phage",
                "genus_code": "HJPV",
                "species_cn": "副溶血弧菌噬菌体",
                "phage_original_code": "HP-102",
                "original_code": "HP-102",
                "country": "广东省湛江市",
                "source": "养殖水体",
                "optimal_host_code": "HJBV0002",
                "host": "HJBV0002",
                "passage": "P2",
                "is_sequenced": "否",
            },
        ],
    )
    assert alloc_items[0]["is_sequenced"] == ""
    assert alloc_items[1]["is_sequenced"] == "否"

    req_res = validate_preservation_required_fields(alloc_items)
    assert req_res["ok"] is True

    seq_col_idx = STANDARD_PHAGE_PRESERVATION_HEADERS.index("是否测序")
    origin_col_idx = STANDARD_PHAGE_PRESERVATION_HEADERS.index("毒株来源")
    row_vals_0 = build_standard_row_values(alloc_items[0], STANDARD_PHAGE_PRESERVATION_HEADERS)
    row_vals_1 = build_standard_row_values(alloc_items[1], STANDARD_PHAGE_PRESERVATION_HEADERS)
    assert row_vals_0[seq_col_idx] == ""
    assert row_vals_0[origin_col_idx] == "湖北省武汉市"
    assert row_vals_1[seq_col_idx] == "否"
    assert row_vals_1[origin_col_idx] == "广东省湛江市 / 养殖水体"

    # 2. 本地保藏提交应保留 country、source、组合 rawOrigin 且不自动写 isSequenced='是'
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=seq_mgr)
    plan = svc.plan_preservation(
        alloc_items,
        connector_id=phage_conn["id"],
        refresh_remote=False,
    )
    committed = svc.commit_preservation(
        {
            "connector_id": phage_conn["id"],
            "source_module": "manual",
            "sync_to_remote": False,
            "items": plan["items"],
        }
    )
    assert committed["ok"] is True
    tsv_lines = committed["tsv_by_sheet"]["HJPV"].splitlines()
    assert tsv_lines[0].split("\t")[seq_col_idx] == ""
    assert tsv_lines[0].split("\t")[origin_col_idx] == "湖北省武汉市"
    assert tsv_lines[1].split("\t")[origin_col_idx] == "广东省湛江市 / 养殖水体"

    with sqlite3.connect(str(db_path)) as sql:
        sql.row_factory = sqlite3.Row
        r0 = sql.execute(
            "SELECT country, source, metadata FROM records WHERE sample_code=?",
            (committed["items"][0]["sample_code"],),
        ).fetchone()
        r1 = sql.execute(
            "SELECT country, source, metadata FROM records WHERE sample_code=?",
            (committed["items"][1]["sample_code"],),
        ).fetchone()
        assert r0["country"] == "湖北省武汉市"
        meta0 = json.loads(r0["metadata"])
        assert meta0.get("isSequenced", "") == ""
        assert meta0["rawOrigin"] == "湖北省武汉市"
        assert r1["country"] == "广东省湛江市"
        assert r1["source"] == "养殖水体"
        meta1 = json.loads(r1["metadata"])
        assert meta1["isSequenced"] == "否"
        assert meta1["rawOrigin"] == "广东省湛江市 / 养殖水体"

    # 3. 未归属属码时抛出清晰业务错误而非底层坐标异常
    with pytest.raises(ValueError, match="属码"):
        svc.commit_preservation(
            {
                "connector_id": phage_conn["id"],
                "source_module": "manual",
                "sync_to_remote": False,
                "items": [
                    {
                        "sample_type": "Phage",
                        "genus_code": "",
                        "serial_number": 0,
                        "species_cn": "未匹配噬菌体",
                        "phage_original_code": "HP-ERR",
                        "country": "湖北省武汉市",
                        "optimal_host_code": "HJBV0001",
                        "passage": "P1",
                    }
                ],
            }
        )


def test_phage_host_fields_not_polluted_by_stale_host_or_metadata(tmp_path: Path) -> None:
    """回归：噬菌体行内修改最适宿主/初始宿主时，不得被陈旧 host 或 metadata 反向污染，远端与本地均须独立保留。"""
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_allocator import (
        STANDARD_PHAGE_PRESERVATION_HEADERS,
        build_standard_row_values,
    )
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    seq_db_path = tmp_path / "sequences.db"
    StrainDBManager(db_path).cleanup()
    seq_mgr = SequenceDBManager(seq_db_path)

    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=seq_mgr)
    svc.upsert_genus_rule(
        {
            "genus_code": "SMPS",
            "genus_cn": "沙门氏菌噬菌体",
            "genus_latin": "Salmonella phage",
            "sheet_name": "SMPS",
        }
    )
    phage_conn = svc.pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-噬菌体入库表",
            "target_type": "strain_records",
            "enabled": True,
            "config": {"doc_url": "https://docs.qq.com/sheet/example_phage_host"},
        }
    )

    # 1. 预检算号：3 株同批次噬菌体，第 2 株修改最适宿主为 SMBS0018 并清空初始宿主（但旧 host/metadata 残留 SMBS0016），
    #    第 3 株分别指定不同的初始宿主 SMBS0017 与最适宿主 SMBS0019。
    plan = svc.plan_preservation(
        [
            {
                "sample_type": "Phage",
                "genus_code": "SMPS",
                "species_cn": "沙门氏菌噬菌体",
                "phage_original_code": "S16 C 12/2026",
                "country": "未知",
                "host": "SMBS0016",
                "optimal_host_code": "SMBS0016",
                "initial_host_code": "SMBS0016",
                "passage": "P1",
            },
            {
                "sample_type": "Phage",
                "genus_code": "SMPS",
                "species_cn": "沙门氏菌噬菌体",
                "phage_original_code": "S18 AX 12/2026",
                "country": "未知",
                "host": "SMBS0016",
                "optimal_host_code": "SMBS0018",
                "initial_host_code": "",
                "metadata": {
                    "optimalHostCode": "SMBS0016",
                    "initialHostCode": "SMBS0016",
                },
                "passage": "P1",
            },
            {
                "sample_type": "Phage",
                "genus_code": "SMPS",
                "species_cn": "沙门氏菌噬菌体",
                "phage_original_code": "S19 AZ 12/2026",
                "country": "未知",
                "host": "SMBS0016",
                "optimal_host_code": "SMBS0019",
                "initial_host_code": "SMBS0017",
                "metadata": {
                    "optimalHostCode": "SMBS0016",
                    "initialHostCode": "SMBS0016",
                },
                "passage": "P1",
            },
        ],
        connector_id=phage_conn["id"],
        refresh_remote=False,
    )
    items = plan["items"]
    assert len(items) == 3
    assert items[0]["optimal_host_code"] == "SMBS0016"
    assert items[0]["initial_host_code"] == "SMBS0016"
    assert items[0]["host"] == "SMBS0016"

    assert items[1]["optimal_host_code"] == "SMBS0018"
    assert items[1]["initial_host_code"] == ""
    assert items[1]["host"] == "SMBS0018"

    assert items[2]["optimal_host_code"] == "SMBS0019"
    assert items[2]["initial_host_code"] == "SMBS0017"
    assert items[2]["host"] == "SMBS0019"

    # 2. 写表行值构建：验证 H 列（初始宿主菌编号）与 I 列（最适宿主菌编号）严格独立且不受旧值污染
    init_col = STANDARD_PHAGE_PRESERVATION_HEADERS.index("初始宿主菌编号")
    opt_col = STANDARD_PHAGE_PRESERVATION_HEADERS.index("最适宿主菌编号")

    # 即使直接传入带陈旧 host/metadata 的 raw item，build_standard_row_values 也必须以顶层显式修改为准
    stale_row2 = build_standard_row_values(
        {
            **items[1],
            "host": "SMBS0016",
            "optimal_host_code": "SMBS0018",
            "initial_host_code": "",
            "metadata": {"optimalHostCode": "SMBS0016", "initialHostCode": "SMBS0016"},
        },
        STANDARD_PHAGE_PRESERVATION_HEADERS,
    )
    assert stale_row2[opt_col] == "SMBS0018"
    assert stale_row2[init_col] == "SMBS0018"

    row3 = build_standard_row_values(items[2], STANDARD_PHAGE_PRESERVATION_HEADERS)
    assert row3[init_col] == "SMBS0017"
    assert row3[opt_col] == "SMBS0019"

    # 3. 提交保藏：同时拦截远端直写入参并核查本地 SQLite 落盘
    captured_remote_rows: list[tuple[str, str, str]] = []

    class _CapturePhageWriter(RemoteSheetWriter):
        def write_strain_items(self, config, secrets, items, *, verify_after_write=True):
            for it in items:
                vals = build_standard_row_values(it, STANDARD_PHAGE_PRESERVATION_HEADERS)
                captured_remote_rows.append(
                    (str(it.get("sample_code") or ""), vals[init_col], vals[opt_col])
                )
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=[str(it.get("sample_code") or "") for it in items],
                failed_codes=[],
                message="ok",
            )

    svc.remote_writer = _CapturePhageWriter()
    # 故意把 commit 入参第 2 株的 host 与 metadata 保留旧 SMBS0016，模拟脏数据直传
    commit_items = [
        items[0],
        {
            **items[1],
            "host": "SMBS0016",
            "optimal_host_code": "SMBS0018",
            "initial_host_code": "",
            "metadata": {"optimalHostCode": "SMBS0016", "initialHostCode": "SMBS0016"},
        },
        {
            **items[2],
            "host": "SMBS0016",
            "optimal_host_code": "SMBS0019",
            "initial_host_code": "SMBS0017",
            "metadata": {"optimalHostCode": "SMBS0016", "initialHostCode": "SMBS0016"},
        },
    ]
    res = svc.commit_preservation(
        {
            "connector_id": phage_conn["id"],
            "source_module": "manual",
            "sync_to_remote": True,
            "write_mode": "remote_first",
            "items": commit_items,
        }
    )
    assert res["ok"] is True
    assert captured_remote_rows == [
        ("SMPS0001", "SMBS0016", "SMBS0016"),
        ("SMPS0002", "SMBS0018", "SMBS0018"),
        ("SMPS0003", "SMBS0017", "SMBS0019"),
    ]

    with sqlite3.connect(svc.db_path) as conn:
        conn.row_factory = sqlite3.Row
        r2 = conn.execute(
            "SELECT host, metadata FROM records WHERE sample_code = 'SMPS0002'"
        ).fetchone()
        r3 = conn.execute(
            "SELECT host, metadata FROM records WHERE sample_code = 'SMPS0003'"
        ).fetchone()
        assert r2 is not None and r3 is not None
        assert r2["host"] == "SMBS0018"
        m2 = json.loads(r2["metadata"])
        assert m2.get("optimalHostCode") == "SMBS0018"
        assert m2.get("initialHostCode") in (None, "")
        assert r3["host"] == "SMBS0019"
        m3 = json.loads(r3["metadata"])
        assert m3.get("optimalHostCode") == "SMBS0019"
        assert m3.get("initialHostCode") == "SMBS0017"

    # 4. 历史批次补填：支持同时修正最适宿主与初始宿主
    batch_id = res["batch"]["id"]
    upd = svc.update_batch_label_info(
        batch_id,
        only_missing=False,
        item_updates={
            "SMPS0002": {
                "host": "SMBS0020",
                "initial_host_code": "SMBS0018",
            }
        },
    )
    assert upd["ok"] is True
    assert upd["updated_items"] == 1
    with sqlite3.connect(svc.db_path) as conn:
        conn.row_factory = sqlite3.Row
        r2_after = conn.execute(
            "SELECT host, metadata FROM records WHERE sample_code = 'SMPS0002'"
        ).fetchone()
        assert r2_after is not None
        assert r2_after["host"] == "SMBS0020"
        m2_after = json.loads(r2_after["metadata"])
        assert m2_after.get("optimalHostCode") == "SMBS0020"
        assert m2_after.get("initialHostCode") == "SMBS0018"


def test_plan_preservation_caches_xlsx_and_reuses_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """连续调用 plan_preservation(refresh_remote=False) 时应复用 xlsx 解析缓存与属名解析缓存。"""
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank import preservation_service as ps_mod
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    xlsx_path = tmp_path / "cached_strains.xlsx"
    _build_minimal_xlsx(
        xlsx_path,
        [
            ("HJBV", [_STANDARD_19_HEADERS, ["HJBV0001", "-", "溶藻弧菌", "HJBV-AA-01~03", "2026-09-01"]]),
        ],
    )
    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=SequenceDBManager(tmp_path / "seq.db"))
    connector = svc.pipeline.create_connector(
        {
            "name": "本地缓存表",
            "plugin_id": "local_file_sync",
            "target_type": "strain_records",
            "enabled": True,
            "config": {"path": str(xlsx_path)},
        }
    )

    parse_calls = 0
    real_parser = ps_mod.parse_xlsx_workbook_sheets_indexed

    def _counting_parser(path: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal parse_calls
        parse_calls += 1
        return real_parser(path, *args, **kwargs)

    monkeypatch.setattr(ps_mod, "parse_xlsx_workbook_sheets_indexed", _counting_parser)
    # 清理模块缓存，确保本测试从冷启动计数
    ps_mod._clear_preservation_plan_caches()

    drafts: List[Dict[str, Any]] = []
    for i in range(1, 6):
        drafts.append(
            {
                "sample_type": "Bacteria",
                "original_code": f"T-{i}",
                "species_cn": "溶藻弧菌",
                "species_latin": "Vibrio alginolyticus",
                "country": "山东青岛",
                "source": "海水",
                "host": "对虾",
                "passage": "P1",
                "tube_count": 3,
            }
        )
        res = svc.plan_preservation(
            drafts,
            connector_id=connector["id"],
            refresh_remote=False,
        )
        assert len(res["items"]) == i

    # 同一 xlsx 文件未变动时，连续 5 次算号仅应解析 1 次
    assert parse_calls == 1
    assert len({it["sample_code"] for it in res["items"]}) == 5


def test_push_strain_records_to_remote_uses_batch_writer(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    class _BatchCaptureWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.records: List[Dict[str, Any]] = []

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            items: List[Dict[str, Any]],
            *,
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, items, verify_after_write
            return RemoteWriteResult(ok=True, verified=True)

        def update_strain_fields_batch_remote(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            *,
            records: List[Dict[str, Any]],
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, verify_after_write
            self.records = records
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=[str(r["sample_code"]) for r in records],
                message="批量回写成功",
                details={"records": {str(r["sample_code"]): {"excel_row": 2} for r in records}},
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
    xlsx_path = _build_minimal_xlsx(tmp_path / "base.xlsx", _sample_workbook_sheets())
    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "腾讯文档-细菌入库表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    writer = _BatchCaptureWriter()
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=SequenceDBManager(tmp_path / "sequences.db"),
        remote_writer=writer,
    )
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO records (
                id, name, species, strain, sample_type, source, host, country,
                metadata, added_at, sample_code, code_source, code_category,
                code_genus, code_serial, code_passage
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "rec-batch-push",
                "HJBV0001",
                "Vibrio",
                "ORIG-1",
                "Bacteria",
                "seawater",
                "Vibrio host",
                "China",
                json.dumps(
                    {
                        "speciesCn": "弧菌",
                        "storageDate": "2026-12-01",
                        "originalCode": "ORIG-1",
                        "growthTemp": "28",
                        "isVerified": "是",
                    },
                    ensure_ascii=False,
                ),
                "2026-12-01T00:00:00Z",
                "HJBV0001",
                "-",
                "B",
                "HJBV",
                1,
                1,
            ),
        )
        conn.execute(
            """
            INSERT INTO records (
                id, name, species, strain, sample_type, source, host, country,
                metadata, added_at, sample_code, code_source, code_category,
                code_genus, code_serial, code_passage
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "rec-batch-push-phage",
                "HJPV0001",
                "Vibrio phage",
                "HP-1",
                "Phage",
                "seawater",
                "HJBV0001",
                "China",
                json.dumps({"speciesCn": "弧菌噬菌体", "storageDate": "2026-12-01"}, ensure_ascii=False),
                "2026-12-01T00:00:00Z",
                "HJPV0001",
                "-",
                "P",
                "HJPV",
                1,
                1,
            ),
        )
        conn.commit()

    res = svc.push_strain_records_to_remote(
        {"connector_id": connector["id"], "sample_codes": ["HJBV0001", "HJPV0001"]}
    )
    assert res["ok"] is True
    assert res["pushed_count"] == 1
    assert res["skipped_codes"] == ["HJPV0001"]
    assert "已跳过 1 条不属于该连接器的记录" in res["message"]
    assert len(writer.records) == 1
    sent = writer.records[0]
    assert sent["sample_code"] == "HJBV0001"
    assert sent["sheet_name"] == "HJBV"
    assert sent["updates"]["species"] == "弧菌"
    assert sent["updates"]["growthTemp"] == "28"
    assert sent["updates"]["is_verified"] == "是"
    assert sent["updates"]["storage_date"] == "2026-12-01"


def test_push_strain_records_reads_legacy_titer_alias_for_phage(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_allocator import STANDARD_PHAGE_PRESERVATION_HEADERS
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    class _CaptureWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.records: List[Dict[str, Any]] = []

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            items: List[Dict[str, Any]],
            *,
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, items, verify_after_write
            return RemoteWriteResult(ok=True, verified=True)

        def update_strain_fields_batch_remote(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            *,
            records: List[Dict[str, Any]],
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, verify_after_write
            self.records = records
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=[str(r["sample_code"]) for r in records],
                message="批量回写成功",
                details={
                    "changed_count": 1,
                    "unchanged_count": 0,
                    "checked_count": 1,
                    "records": {str(r["sample_code"]): {"excel_row": 2} for r in records},
                },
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
    xlsx_path = _build_minimal_xlsx(
        tmp_path / "phage.xlsx",
        [
            (
                "SMPS",
                [
                    list(STANDARD_PHAGE_PRESERVATION_HEADERS),
                    ["示例：SMPS0000", "-", "SMPS-AA-00~00"],
                ],
            )
        ],
    )
    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "腾讯文档企业版-噬菌体入库表",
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
    )
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO records (
                id, name, species, strain, sample_type, source, host, country,
                metadata, added_at, sample_code, code_source, code_category,
                code_genus, code_serial, code_passage, position
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "rec-phage-titer-alias",
                "SMPS0009",
                "沙门氏菌噬菌体",
                "S16 AZ 12/2026",
                "Phage",
                "未知",
                "SMBS0016",
                "未知",
                json.dumps(
                    {
                        "storageDate": "2026-12-08",
                        "phageOriginalCode": "S16 AZ 12/2026",
                        "optimalHostCode": "SMBS0016",
                        "titer": "60000000000",
                    },
                    ensure_ascii=False,
                ),
                "2026-12-08T00:00:00Z",
                "SMPS0009",
                "-",
                "P",
                "SMPS",
                9,
                1,
                "SMPS-AA-25~27",
            ),
        )
        conn.commit()

    res = svc.push_strain_records_to_remote(
        {"connector_id": connector["id"], "sample_codes": ["SMPS0009"]}
    )
    assert res["ok"] is True
    assert res["pushed_count"] == 1
    assert res["checked_count"] == 1
    assert len(writer.records) == 1
    assert writer.records[0]["updates"]["storageTiter"] == "60000000000"
