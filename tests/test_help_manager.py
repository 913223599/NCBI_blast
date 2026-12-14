# -*- coding: utf-8 -*-
"""帮助中心双语文档管理器与路由单元测试。"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

project_root = Path(__file__).resolve().parents[1]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def test_help_structure_and_bilingual_symmetry() -> None:
    from src.utils.help_manager import HelpManager

    mgr = HelpManager()
    zh_groups = mgr.get_help_structure(lang="zh_CN")
    en_groups = mgr.get_help_structure(lang="en_US")

    assert len(zh_groups) == 4
    assert len(en_groups) == 4

    zh_ids = [t["id"] for g in zh_groups for t in g["topics"]]
    en_ids = [t["id"] for g in en_groups for t in g["topics"]]
    assert len(zh_ids) == 14
    assert zh_ids == en_ids
    assert "cloud_database_and_sync" in zh_ids

    # 英文目录分组与主题标题不得残留中文
    for g in en_groups:
        assert not _CJK_RE.search(g["category"]), f"英文分类含中文: {g['category']}"
        for topic in g["topics"]:
            assert not _CJK_RE.search(topic["title"]), f"英文标题含中文: {topic['title']}"


def test_help_content_completeness_and_english_quality() -> None:
    from src.utils.help_manager import HelpManager

    mgr = HelpManager()
    topic_ids = [t["id"] for g in mgr.get_help_structure(lang="zh_CN") for t in g["topics"]]

    for tid in topic_ids:
        zh_md = mgr.get_help_content(tid, lang="zh_CN")
        en_md = mgr.get_help_content(tid, lang="en_US")
        assert zh_md.startswith("# "), f"中文文档缺少一级标题: {tid}"
        assert en_md.startswith("# "), f"英文文档缺少一级标题: {tid}"
        assert len(zh_md) >= 500, f"中文文档内容过短: {tid}"
        assert len(en_md) >= 500, f"英文文档内容过短: {tid}"
        # 英文正文允许极少量示例中文属名/表名，但总体不得为未翻译中文
        cjk_count = len(_CJK_RE.findall(en_md))
        assert cjk_count <= 20, f"英文文档 {tid} 含过多中文字符 ({cjk_count})"

    # 核查核心新功能在对应主题中均已涵盖
    matching_zh = mgr.get_help_content("strain_matching_and_sync", lang="zh_CN")
    matching_en = mgr.get_help_content("strain_matching_and_sync", lang="en_US")
    for kw in ("实验设计", "板读数", "H", "T", "UPGMA", "相似度", "读板时点"):
        assert kw in matching_zh
    for kw in ("Plate Reading", "Halo", "Turbid", "UPGMA", "Similarity"):
        assert kw in matching_en

    cloud_zh = mgr.get_help_content("cloud_database_and_sync", lang="zh_CN")
    cloud_en = mgr.get_help_content("cloud_database_and_sync", lang="en_US")
    assert "TiDB" in cloud_zh and "Outbox" in cloud_zh
    assert "TiDB" in cloud_en and "Outbox" in cloud_en


def test_help_security_blocks_traversal_in_both_languages() -> None:
    from src.utils.help_manager import HelpManager

    mgr = HelpManager()
    assert "非法" in mgr.get_help_content("../secret", lang="zh_CN")
    assert "Invalid" in mgr.get_help_content("../secret", lang="en_US")
    assert "未找到" in mgr.get_help_content("nonexistent_topic_xyz", lang="zh_CN")
    assert "not found" in mgr.get_help_content("nonexistent_topic_xyz", lang="en_US").lower()
