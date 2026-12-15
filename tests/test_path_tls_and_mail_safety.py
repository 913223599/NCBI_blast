# -*- coding: utf-8 -*-
"""批次 2 P0 安全回归测试：路径穿越防护、BLAST TLS 证书校验与邮件配置脱敏。"""

from __future__ import annotations

import ssl
import urllib.request
from pathlib import Path

import pytest
from fastapi import HTTPException

from src.blast.database_manager import DatabaseManager
from src.blast.executor import BlastExecutor
from src.core.assembly_storage import AssemblyStorage
from src.mail_download.config import MailConfig, dump_example

pytestmark = pytest.mark.offline


def test_assembly_storage_rejects_path_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = tmp_path / "assembly"
    base.mkdir()
    victim = tmp_path / "victim_dir"
    victim.mkdir()
    monkeypatch.setattr(AssemblyStorage, "BASE_DIR", base)

    for bad_id in ("..", "../victim_dir", "..\\victim_dir", "a/../../victim_dir", "C:\\Windows", "bad\x00id"):
        with pytest.raises(ValueError):
            AssemblyStorage.get_task_dir(bad_id)

    assert victim.exists()


def test_diversity_engine_rejects_path_traversal(tmp_path: Path) -> None:
    from src.backend.services.diversity_engine import DiversityEngine

    results_root = tmp_path / "diversity"
    results_root.mkdir()
    victim = tmp_path / "victim_dir"
    victim.mkdir()
    (victim / "summary_report.json").write_text('{"samples": []}', encoding="utf-8")

    engine = DiversityEngine()
    engine.results_root = results_root

    assert engine.delete_task("../victim_dir") is False
    assert victim.exists(), "路径穿越不得删除 results_root 外部目录"
    assert engine.get_task_results("../victim_dir") is None
    assert engine.get_task_status("../victim_dir")["status"] == "not_found"


def test_blast_database_manager_rejects_path_traversal(tmp_path: Path) -> None:
    db_root = tmp_path / "dbs"
    db_root.mkdir()
    victim_file = tmp_path / "victim.nin"
    victim_file.write_text("do not delete", encoding="utf-8")

    mgr = DatabaseManager(db_root=str(db_root))
    assert mgr.delete_database("../victim") is False
    assert victim_file.exists(), "delete_database 不得删除 db_root 外部文件"

    fasta = tmp_path / "in.fasta"
    fasta.write_text(">s1\nATGC\n", encoding="utf-8")
    mgr.check_makeblastdb_installation = lambda: True  # type: ignore[method-assign]
    ok, msg = mgr.make_blast_db(str(fasta), "nucl", "test", out_name="../evil_db")
    assert ok is False
    assert "非法" in msg or "路径" in msg


def test_blast_manager_delete_task_rejects_traversal(tmp_path: Path) -> None:
    from src.blast.manager import BlastManager

    results_dir = tmp_path / "blast_results"
    results_dir.mkdir()
    victim = tmp_path / "victim_task"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")

    mgr = object.__new__(BlastManager)
    import threading
    import logging

    mgr._lock = threading.RLock()
    mgr.results_dir = results_dir
    mgr.tasks = {}
    mgr.logger = logging.getLogger("test_blast_mgr")

    ok, failed = mgr.delete_task("../victim_task")
    assert ok is False
    assert victim.exists()


def test_blast_routes_block_arbitrary_file_read(tmp_path: Path) -> None:
    import asyncio
    from src.backend.routes import blast as blast_routes

    secret_file = tmp_path / "outside_secret.csv"
    secret_file.write_text("col1,col2\nsecret,1\n", encoding="utf-8")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(blast_routes.get_detailed_results(str(secret_file)))
    assert exc_info.value.status_code in (400, 403)

    vis_resp = asyncio.run(
        blast_routes.get_visualization_data(
            blast_routes.VisDataRequest(xml_path=str(secret_file), query_id=None, sort_mode="evalue")
        )
    )
    assert "error" in vis_resp

    tree_resp = asyncio.run(
        blast_routes.batch_blast_from_tree(
            blast_routes.TreeBatchBlastRequest(source_rel_path="../../config.json", seq_ids=["s1"])
        )
    )
    assert tree_resp.get("status") == "error"


def test_blast_executor_does_not_disable_global_tls_verification() -> None:
    prev_opener = getattr(urllib.request, "_opener", None)
    try:
        urllib.request.install_opener(None)  # type: ignore[arg-type]
        executor = BlastExecutor()
        assert executor.ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert executor.ssl_context.check_hostname is True
        # 不得污染全局 urllib opener
        assert getattr(urllib.request, "_opener", None) is None
    finally:
        urllib.request.install_opener(prev_opener)  # type: ignore[arg-type]


def test_mail_config_and_auto_pipeline_have_no_personal_email_or_placeholder(tmp_path: Path) -> None:
    cfg = MailConfig()
    assert "913223599@qq.com" not in cfg.account
    assert "yssw_service@163.com" not in cfg.smtp_account
    assert "yssw_service@163.com" not in cfg.reply_to

    example_path = dump_example(tmp_path / "mail_config.example.json")
    example_text = example_path.read_text(encoding="utf-8")
    assert "913223599@qq.com" not in example_text
    assert "yssw_service@163.com" not in example_text

    auto_pipeline_text = (Path(__file__).resolve().parents[1] / "src" / "mail_download" / "auto_pipeline.py").read_text(
        encoding="utf-8"
    )
    assert "YSSW-ANNO-2026-XXX（待定）" not in auto_pipeline_text
