# -*- coding: utf-8 -*-
"""TranslationDataManager 数据一致性、缓存污染与 WAL 冷备安全回归测试。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src.utils.translation import translation_data_manager as tdm_mod

pytestmark = pytest.mark.offline


def _make_isolated_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_file = tmp_path / "src" / "utils" / "translation" / "translation_data_manager.py"
    fake_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tdm_mod, "__file__", str(fake_file))
    mgr = tdm_mod.TranslationDataManager()
    return mgr


def test_delete_and_verify_nonexistent_entry_return_false_after_prior_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = _make_isolated_manager(tmp_path, monkeypatch)
    try:
        assert mgr.add_translation("Escherichia coli", "大肠埃希菌", category="species") is True
        # 持久连接已经发生过变更，删除/验证不存在的词条必须返回 False（而非误判 total_changes > 0）
        assert mgr.delete_translation_entry("NonExistentSpecies_XYZ") is False
        assert mgr.verify_translation_entry("NonExistentSpecies_XYZ") is False
        # 存在的词条操作仍返回 True
        assert mgr.verify_translation_entry("Escherichia coli") is True
        assert mgr.delete_translation_entry("Escherichia coli") is True
        # 再次删除已删词条必须返回 False
        assert mgr.delete_translation_entry("Escherichia coli") is False
    finally:
        if hasattr(mgr, "close"):
            mgr.close()
        else:
            mgr._conn.close()


def test_add_translation_empty_chinese_does_not_corrupt_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = _make_isolated_manager(tmp_path, monkeypatch)
    try:
        assert mgr.add_translation("Pseudomonas aeruginosa", "铜绿假单胞菌", category="species") is True
        # 仅更新分类、传空中文时，数据库保留旧译文，内存缓存也不得被清空覆盖
        assert mgr.add_translation("Pseudomonas aeruginosa", "", category="pathogen") is True
        assert mgr.get_translation("Pseudomonas aeruginosa") == "铜绿假单胞菌"
    finally:
        if hasattr(mgr, "close"):
            mgr.close()
        else:
            mgr._conn.close()


def test_prepare_shutdown_checkpoints_wal_and_syncs_complete_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = _make_isolated_manager(tmp_path, monkeypatch)
    try:
        assert mgr.add_translation("Klebsiella pneumoniae", "肺炎克雷伯菌", category="species") is True
        assert mgr.add_translation("Staphylococcus aureus", "金黄色葡萄球菌", category="species") is True
        # 在 WAL 模式下执行关机同步，冷备库必须完整包含刚写入的新词条且通过完整性校验
        mgr.prepare_shutdown()
    finally:
        if hasattr(mgr, "close"):
            mgr.close()
        else:
            mgr._conn.close()

    assert mgr.backup_path.exists()
    # 独立打开冷备库（无伴随 -wal），确认数据已 checkpoint 并安全落盘
    standalone_backup = tmp_path / "standalone_verify.db"
    standalone_backup.write_bytes(mgr.backup_path.read_bytes())
    conn = sqlite3.connect(standalone_backup)
    try:
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        rows = dict(conn.execute("SELECT english, chinese FROM translations").fetchall())
        assert rows.get("Klebsiella pneumoniae") == "肺炎克雷伯菌"
        assert rows.get("Staphylococcus aureus") == "金黄色葡萄球菌"
    finally:
        conn.close()
