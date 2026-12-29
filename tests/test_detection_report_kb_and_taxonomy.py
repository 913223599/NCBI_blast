# -*- coding: utf-8 -*-
"""检测报告模块：病原资料库、宿主匹配、本地记忆与物种名缓存离线单测。"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.offline


def _mini_project(species: str, latin_rows: list[tuple[str, str]]) -> dict:
    rows = []
    groups = {}
    for idx, (gid, latin) in enumerate(latin_rows, 1):
        rows.append(
            {
                "id": f"{gid}-{idx}",
                "group": gid,
                "species": "",
                "latin": latin,
                "distribution": f"{latin}(100%)",
                "identity": 99.6,
                "evalue": "0",
                "accession": f"NR_{idx}",
                "title": "",
                "query": f"q{idx}",
                "raw": {},
                "tag": "待判断",
                "tag_source": "auto",
                "note": "",
                "reviewed": False,
                "included": True,
                "exclude_reason": "",
                "flags": [],
            }
        )
        groups[gid] = {
            "id": gid,
            "name": "",
            "category": "鱼体表水",
            "pond": "A1",
            "phase": "待确认",
            "label": "",
            "scope": "include",
            "confirmed": True,
            "reason": "",
        }
    return {
        "schema": 1,
        "project_id": "a" * 32,
        "created": "2026-12-29T10:00:00+08:00",
        "modified": "2026-12-29T10:00:00+08:00",
        "source_name": "test.csv",
        "source_sha256": "0" * 64,
        "meta": {"title": "测试报告", "species": species, "animal_category": ""},
        "rows": rows,
        "groups": groups,
        "knowledge": {"reference_mode": "cited", "references": [], "approved": False},
        "audit": [],
    }


def test_longest_host_alias_and_category_conflict() -> None:
    from src.analysis.detection_report import pathogen_kb as PK

    p_frog = _mini_project("牛蛙", [("S1", "Aeromonas veronii")])
    cat_frog = PK.category(p_frog)
    assert cat_frog["host"] == "牛蛙"
    assert cat_frog["value"] == "特种养殖"
    assert cat_frog["conflict"] is False

    # 牛蛙兼容特种养殖与淡水水产
    p_frog["meta"]["animal_category"] = "淡水水产"
    assert PK.category(p_frog)["conflict"] is False

    # 牛蛙设为家畜应冲突
    p_frog["meta"]["animal_category"] = "家畜"
    assert PK.category(p_frog)["conflict"] is True

    # 甲鱼识别为中华鳖，不能误判为鱼
    p_turtle = _mini_project("甲鱼", [("S1", "Aeromonas hydrophila")])
    assert PK.category(p_turtle)["host"] == "中华鳖"


def test_local_knowledge_priority_and_host_memory(tmp_path) -> None:
    from src.analysis.detection_report import animal_knowledge as AK
    from src.analysis.detection_report import pathogen_kb as PK

    store = AK.Store(tmp_path / "animal_library.json")
    rec = store.upsert(
        {
            "latin": "Aeromonas veronii",
            "host": "牛蛙",
            "chinese_name": "维氏气单胞菌(本地)",
            "category": "特种养殖",
            "kind": "pathogen",
            "evidence_type": "现场观察",
            "impact": "可引起体表出血",
            "note": "本场实测",
        },
        PK.CATEGORIES,
        "牛蛙",
    )
    assert rec["active"] is True

    p = _mini_project("牛蛙", [("S1", "Aeromonas veronii"), ("S2", "Unknownus testus")])
    adv = PK.advice(p, p["rows"][0], store=store)
    assert adv["local_record"] == rec["id"]
    assert "人工维护" in adv["association"]

    # 宿主记忆排除 非致病性已核实（本菌株）/ 待判断 / 未匹配
    p["rows"][0]["tag"] = "重点关注"
    p["rows"][0]["tag_source"] = "人工标注"
    p["rows"][1]["tag"] = "非致病性已核实（本菌株）"
    p["rows"][1]["tag_source"] = "人工标注"
    assert store.remember(p, "牛蛙") == 2
    assert store.memory("Aeromonas veronii", "牛蛙") is not None
    assert store.memory("Unknownus testus", "牛蛙") is None

    # 跨项目自动预填
    p2 = _mini_project("牛蛙", [("S1", "Aeromonas veronii")])
    p2["project_id"] = "b" * 32
    assert store.apply_memory(p2, "牛蛙") == 1
    assert p2["rows"][0]["tag"] == "重点关注"
    assert p2["rows"][0]["tag_source"] == "历史记忆"

    # 归档停用
    store.archive_record(rec["id"])
    assert store.record("Aeromonas veronii", "牛蛙") is None


def test_taxonomy_priority_dictionary_lookup_and_cache(tmp_path) -> None:
    from src.analysis.detection_report import animal_knowledge as AK
    from src.analysis.detection_report import taxonomy as TX

    store = AK.Store(tmp_path / "animal_library.json")
    store.upsert(
        {
            "latin": "Custom bacterium",
            "host": "牛蛙",
            "chinese_name": "本地定制菌",
            "category": "特种养殖",
            "kind": "unknown",
        },
        ["淡水水产", "海水水产", "家禽", "家畜", "特种养殖"],
        "牛蛙",
    )

    p = _mini_project(
        "牛蛙",
        [
            ("S1", "Custom bacterium"),
            ("S2", "Dict species"),
            ("S3", "Aeromonas veronii"),
            ("S4", "Mystery unknownus"),
        ],
    )
    p["rows"][1]["species"] = ""
    p["taxon_names"] = {}

    call_count = 0

    def fake_dict_lookup(latin: str) -> str:
        nonlocal call_count
        call_count += 1
        return "词典查询菌" if latin == "Dict species" else ""

    cache = TX.TaxonomyCatalogCache()
    first = cache.catalog(p, store=store, dict_lookup=fake_dict_lookup)
    second = cache.catalog(p, store=store, dict_lookup=fake_dict_lookup)
    assert first == second
    # 缓存命中：第二次调用不再触发字典查询
    calls_after_first = call_count
    assert calls_after_first >= 1
    cache.catalog(p, store=store, dict_lookup=fake_dict_lookup)
    assert call_count == calls_after_first

    by_latin = {item["latin"]: item for item in first}
    assert by_latin["Custom bacterium"]["display"] == "本地定制菌"
    assert by_latin["Dict species"]["display"] == "词典查询菌"
    assert by_latin["Aeromonas veronii"]["display"] == "维氏气单胞菌"
    assert by_latin["Mystery unknownus"]["pending"] is True

    # 人工覆盖优先级最高
    p["taxon_names"]["Custom bacterium"] = "人工指定菌名"
    updated = cache.catalog(p, store=store, dict_lookup=fake_dict_lookup)
    by_latin_updated = {item["latin"]: item for item in updated}
    assert by_latin_updated["Custom bacterium"]["display"] == "人工指定菌名"


def test_simplified_tags_legacy_mapping_and_kb_alignment(tmp_path) -> None:
    from src.analysis.detection_report import animal_knowledge as AK
    from src.analysis.detection_report import constants as C
    from src.analysis.detection_report import pathogen_kb as PK

    assert C.TAGS == [
        "待判断",
        "重点关注",
        "致病相关",
        "条件致病",
        "环境/常驻菌",
        "暂不关注",
        "测序失败",
        "未匹配",
    ]
    assert C.normalize_tag("致病相关待核实") == "致病相关"
    assert C.normalize_tag("条件致病待核实") == "条件致病"
    assert C.normalize_tag("环境相关待核实") == "环境/常驻菌"
    assert C.normalize_tag("一般环境相关") == "环境/常驻菌"
    assert C.normalize_tag("本次未见致病证据") == "暂不关注"
    assert C.normalize_tag("本次不作病原关注") == "暂不关注"
    assert C.normalize_tag("资料不足待核实") == "待判断"
    assert C.normalize_tag("近缘种待复核") == "待判断"
    assert C.normalize_tag("未知标签") == "待判断"

    # pathogen_kb 全部建议标签严格落在精简后的 TAGS 内
    assert set(PK._SUGGESTED_TAGS.values()) <= set(C.TAGS)

    # 测序失败行应得到专属建议标签与优先级
    p = _mini_project("牛蛙", [("S1", "测序失败")])
    p["rows"][0]["species"] = "测序失败 浓度低"
    p["rows"][0]["flags"] = ["测序失败", "未匹配"]
    adv_fail = PK.advice(p, p["rows"][0])
    assert adv_fail["association"] == "测序失败"
    assert adv_fail["suggested_tag"] == "测序失败"

    # 记忆排除 测序失败 / 待判断 / 未匹配 / 非致病性已核实（本菌株）
    store = AK.Store(tmp_path / "mem.json")
    p_mem = _mini_project("牛蛙", [("S1", "Aeromonas veronii"), ("S2", "测序失败")])
    p_mem["rows"][0]["tag"] = "致病相关"
    p_mem["rows"][0]["tag_source"] = "人工标注"
    p_mem["rows"][1]["tag"] = "测序失败"
    p_mem["rows"][1]["tag_source"] = "人工标注"
    assert store.remember(p_mem, "牛蛙") == 1
    assert store.memory("Aeromonas veronii", "牛蛙") is not None
    assert store.memory("测序失败", "牛蛙") is None
