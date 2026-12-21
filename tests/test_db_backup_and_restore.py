# -*- coding: utf-8 -*-
"""
统一本地数据库导出备份与恢复功能单元测试（离线隔离）。
覆盖：
1. 目录枚举（核心业务库 / 分析任务库 / 生信参考库）；
2. SQLite WAL 一致性备份与单库精准恢复（目录包 + .biobak.zip）；
3. 完整性篡改拦截、Zip-Slip 路径穿越拦截、递归目标目录拦截、非回环访问拦截；
4. annotation.db / phage_structure.db 跨机绝对路径重写与 translations.db 热重载；
5. 生信参考库多线程流式导出、必检标记与快速指纹校验、registry.json 合并、取消与异常回滚。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import zipfile
from pathlib import Path
from typing import List
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.backend.services.db_backup import (
    BackupCancelledError,
    DbBackupManager,
    build_db_catalog,
    inspect_backup_source,
)
from src.backend.services.db_backup.reference_ops import (
    export_reference_entry,
    restore_reference_entry,
)
from src.backend.services.db_backup.sqlite_ops import (
    export_sqlite_entry,
    restore_sqlite_entry,
    rewrite_sqlite_abs_paths,
)

pytestmark = pytest.mark.offline


def _init_wal_strain_db(db_path: Path, rows: List[tuple[str, str]]) -> sqlite3.Connection:
    """创建 WAL 模式且刻意保留未 checkpoint 事务的 strain.db，返回打开的写连接。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, name TEXT NOT NULL)"
    )
    conn.execute("DELETE FROM records")
    conn.executemany("INSERT INTO records(id, name) VALUES (?, ?)", rows)
    conn.commit()
    return conn


def _init_simple_db(db_path: Path, table: str, rows: List[tuple[str, str]]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, val TEXT)")
        conn.execute(f"DELETE FROM {table}")
        conn.executemany(f"INSERT INTO {table}(id, val) VALUES (?, ?)", rows)
        conn.commit()
    finally:
        conn.close()


def _build_mock_workspace(tmp_path: Path) -> tuple[Path, Path]:
    project_root = tmp_path / "workspace"
    data_root = tmp_path / "userdata"
    (project_root / "database").mkdir(parents=True, exist_ok=True)
    (project_root / "results" / "blast").mkdir(parents=True, exist_ok=True)
    (project_root / "results" / "phylo").mkdir(parents=True, exist_ok=True)
    (data_root / "database").mkdir(parents=True, exist_ok=True)
    (data_root / "storage" / "biobank" / "attachments").mkdir(parents=True, exist_ok=True)
    (data_root / "storage" / "biobank" / "snapshots").mkdir(parents=True, exist_ok=True)

    # 核心业务库
    conn = _init_wal_strain_db(
        data_root / "database" / "strain.db",
        [("s1", "B-001"), ("s2", "P-001")],
    )
    conn.close()
    _init_simple_db(data_root / "database" / "sequences.db", "sequences", [("seq1", "ATGC")])
    _init_simple_db(project_root / "translations.db", "translations", [("hello", "你好")])

    # 伴随资产
    (data_root / "storage" / "biobank" / "attachments" / "a.txt").write_text("att-v1", encoding="utf-8")
    (data_root / "storage" / "biobank" / "snapshots" / "snap.json").write_text('{"v":1}', encoding="utf-8")

    # 分析任务库
    for rel, tbl in (
        ("database/annotation.db", "annotation_tasks"),
        ("database/assembly.db", "assembly_tasks"),
        ("database/pan_genomics.db", "pan_genomics_tasks"),
        ("database/phage_discovery.db", "phage_scan_tasks"),
        ("database/phage_structure.db", "phage_structure_tasks"),
        ("database/analysis.db", "analysis_items"),
        ("results/blast/blast_meta.db", "tasks"),
        ("results/annotations_v2.db", "annotations"),
        ("results/phylo/phylo.db", "phylo_jobs"),
    ):
        _init_simple_db(project_root / rel, tbl, [("t1", "ok")])

    # 参考库与 registry.json
    pharokka_dir = project_root / "database" / "pharokka_db"
    pharokka_dir.mkdir(parents=True, exist_ok=True)
    (pharokka_dir / "VERSION_1_8_0").write_text("1.8.0", encoding="utf-8")
    (pharokka_dir / "phrog_annot_v4.tsv").write_text("phrog\tannot\n1\thead\n", encoding="utf-8")
    (pharokka_dir / "__pycache__").mkdir(exist_ok=True)
    (pharokka_dir / "__pycache__" / "junk.pyc").write_bytes(b"junk")

    for sub in ("taxonomy", "kraken_genus_db", "phage_structure", "rrndb"):
        d = project_root / "database" / sub
        d.mkdir(parents=True, exist_ok=True)
        (d / "sample.dat").write_text(f"data-{sub}", encoding="utf-8")

    registry = {
        "remotes": {
            "pharokka": {
                "name": "Pharokka DB",
                "url": "local_script_only",
                "version": "2026-06",
                "local_folder": "pharokka_db",
                "db_type": "dir",
                "category": "功能注释与 AI 预测库",
            }
        }
    }
    (project_root / "database" / "registry.json").write_text(
        json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return project_root, data_root


def test_catalog_enumerates_all_three_groups(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    items = build_db_catalog(project_root=project_root, data_root=data_root, force_refresh=True)
    by_id = {it.db_id: it for it in items}

    for bid in ("strain", "sequences", "translations"):
        assert bid in by_id
        assert by_id[bid].group == "business"
        assert by_id[bid].kind == "sqlite"
        assert by_id[bid].exists is True

    for aid in (
        "annotation",
        "assembly",
        "pan_genomics",
        "phage_discovery",
        "phage_structure",
        "analysis",
        "blast_meta",
        "annotations_v2",
        "phylo",
    ):
        assert aid in by_id
        assert by_id[aid].group == "analysis"
        assert by_id[aid].kind == "sqlite"
        assert by_id[aid].exists is True

    assert by_id["annotation"].has_abs_paths is True
    assert by_id["phage_structure"].has_abs_paths is True
    assert len(by_id["strain"].companion_assets) == 2

    for rid in ("pharokka", "taxonomy", "kraken_genus_db", "phage_structure_ref", "rrndb"):
        assert rid in by_id
        assert by_id[rid].group == "reference"
        assert by_id[rid].kind == "reference"
        assert by_id[rid].exists is True


def test_sqlite_wal_export_and_single_db_restore_directory(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    # 制造尚未 checkpoint 的 WAL 写入
    strain_path = data_root / "database" / "strain.db"
    live_conn = _init_wal_strain_db(strain_path, [("s1", "B-001"), ("s2", "P-001"), ("s3", "WAL-ONLY")])
    assert Path(str(strain_path) + "-wal").exists()

    mgr = DbBackupManager(project_root=project_root, data_root=data_root)
    export_dest = tmp_path / "exports"
    export_dest.mkdir()
    try:
        res = mgr.start_export(
            db_ids=["strain", "sequences"],
            destination_dir=str(export_dest),
            package_mode="directory",
            include_companion_assets=True,
            note="unit-test-wal",
        )
        job = mgr.wait_job(res["job_id"], timeout=20.0)
        assert job["status"] == "success", job
        backup_path = Path(job["output_path"])
        assert (backup_path / "manifest.json").is_file()
        manifest = json.loads((backup_path / "manifest.json").read_text(encoding="utf-8"))
        entries = {e["db_id"]: e for e in manifest["entries"]}
        assert entries["strain"]["integrity"] == "ok"
        assert entries["strain"]["table_counts"]["records"] == 3
        assert len(entries["strain"]["sha256"]) == 64
    finally:
        live_conn.close()

    # 篡改当前 strain.db 和 sequences.db 以及伴随资产，再刻意残留假 -wal/-shm
    _init_wal_strain_db(strain_path, [("s999", "CORRUPTED")]).close()
    Path(str(strain_path) + "-wal").write_bytes(b"stale-wal-garbage")
    Path(str(strain_path) + "-shm").write_bytes(b"stale-shm-garbage")
    seq_path = data_root / "database" / "sequences.db"
    _init_simple_db(seq_path, "sequences", [("seq-new", "GGGG")])
    (data_root / "storage" / "biobank" / "attachments" / "a.txt").write_text("att-modified", encoding="utf-8")

    # 仅预览检查
    preview = mgr.inspect_backup(str(backup_path))
    assert preview["valid"] is True
    assert len(preview["entries"]) == 2
    assert all(e["valid"] for e in preview["entries"])

    # 仅勾选恢复 strain（不选 sequences）
    restore_res = mgr.start_restore(
        source_path=str(backup_path),
        db_ids=["strain"],
        include_companion_assets=True,
        rewrite_abs_paths=False,
    )
    rjob = mgr.wait_job(restore_res["job_id"], timeout=20.0)
    assert rjob["status"] == "success", rjob
    assert rjob["pre_restore_path"]
    assert (Path(rjob["pre_restore_path"]) / "manifest.json").is_file()

    # 核实假 WAL/SHM 已在恢复后立即清除、strain.db 还原成功、伴随资产已还原、sequences.db 未动
    assert not Path(str(strain_path) + "-wal").exists()
    assert not Path(str(strain_path) + "-shm").exists()
    check_conn = sqlite3.connect(strain_path)
    try:
        ids = [r[0] for r in check_conn.execute("SELECT id FROM records ORDER BY id").fetchall()]
        assert ids == ["s1", "s2", "s3"]
        assert check_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check_conn.close()
    assert (data_root / "storage" / "biobank" / "attachments" / "a.txt").read_text(encoding="utf-8") == "att-v1"
    with sqlite3.connect(seq_path) as seq_conn:
        assert seq_conn.execute("SELECT id FROM sequences").fetchall() == [("seq-new",)]

    # 恢复前自动留底快照本身也能被列表发现并再次回滚
    local_list = mgr.list_local_backups()
    assert any(item["is_pre_restore"] for item in local_list)
    rollback_preview = mgr.inspect_backup(rjob["pre_restore_path"])
    assert rollback_preview["valid"] is True


def test_sqlite_export_and_restore_zip_mode(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    mgr = DbBackupManager(project_root=project_root, data_root=data_root)
    export_dest = tmp_path / "zip_out"
    export_dest.mkdir()

    res = mgr.start_export(
        db_ids=["strain"],
        destination_dir=str(export_dest),
        package_mode="zip",
        include_companion_assets=True,
    )
    job = mgr.wait_job(res["job_id"], timeout=20.0)
    assert job["status"] == "success", job
    zip_path = Path(job["output_path"])
    assert zip_path.name.endswith(".biobak.zip")
    assert zip_path.is_file()

    strain_path = data_root / "database" / "strain.db"
    _init_wal_strain_db(strain_path, [("dirty", "dirty")]).close()

    preview = mgr.inspect_backup(str(zip_path))
    assert preview["valid"] is True
    assert preview["package_mode"] == "zip"

    rres = mgr.start_restore(str(zip_path), ["strain"], include_companion_assets=True)
    rjob = mgr.wait_job(rres["job_id"], timeout=20.0)
    assert rjob["status"] == "success", rjob
    with sqlite3.connect(strain_path) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM records ORDER BY id").fetchall()]
        assert ids == ["s1", "s2"]


def test_tampered_backup_and_zip_slip_and_recursive_target_rejected(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    mgr = DbBackupManager(project_root=project_root, data_root=data_root)

    # 1. 禁止导出到源数据库目录自身或其子目录
    with pytest.raises(ValueError, match="源数据库"):
        mgr.start_export(
            db_ids=["pharokka"],
            destination_dir=str(project_root / "database" / "pharokka_db" / "sub"),
            package_mode="directory",
        )

    # 2. 篡改目录包内 .db 导致 SHA-256 不匹配
    export_dest = tmp_path / "tamper_test"
    export_dest.mkdir()
    exp = mgr.wait_job(
        mgr.start_export(["strain"], str(export_dest), "directory", include_companion_assets=False)["job_id"],
        timeout=20.0,
    )
    backup_dir = Path(exp["output_path"])
    db_copy = backup_dir / "sqlite" / "strain" / "strain.db"
    raw = bytearray(db_copy.read_bytes())
    raw[-1] ^= 0xFF
    db_copy.write_bytes(bytes(raw))

    preview = mgr.inspect_backup(str(backup_dir))
    assert preview["valid"] is False
    assert preview["entries"][0]["valid"] is False
    with pytest.raises(ValueError, match="校验"):
        mgr.start_restore(str(backup_dir), ["strain"])

    # 3. 构造含 ../evil.txt 的恶意 ZIP
    evil_zip = tmp_path / "evil.biobak.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "ncbi-bio-station-db-backup", "version": 1, "entries": []}))
        zf.writestr("../evil.txt", "pwned")
    with pytest.raises(ValueError, match="路径"):
        mgr.inspect_backup(str(evil_zip))


def test_abs_path_rewrite_and_translation_hot_reload(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    old_root = r"X:\Legacy\NCBI blast"
    anno_db = project_root / "database" / "annotation.db"
    with sqlite3.connect(anno_db) as conn:
        conn.execute("DROP TABLE annotation_tasks")
        conn.execute(
            "CREATE TABLE annotation_tasks (task_id TEXT PRIMARY KEY, files_json TEXT, checkv_json TEXT, summary_json TEXT)"
        )
        files_payload = {"gbk": f"{old_root}\\results\\annotations\\A1\\A1.gbk"}
        checkv_payload = {"summary_tsv": f"{old_root}/results/annotations/A1/checkv.tsv"}
        conn.execute(
            "INSERT INTO annotation_tasks VALUES (?, ?, ?, ?)",
            ("A1", json.dumps(files_payload), json.dumps(checkv_payload), "{}"),
        )
        conn.commit()

    pstruct_db = project_root / "database" / "phage_structure.db"
    with sqlite3.connect(pstruct_db) as conn:
        conn.execute("DROP TABLE phage_structure_tasks")
        conn.execute(
            "CREATE TABLE phage_structure_tasks (task_id TEXT PRIMARY KEY, files_json TEXT, result_path TEXT)"
        )
        conn.execute(
            "INSERT INTO phage_structure_tasks VALUES (?, ?, ?)",
            ("P1", json.dumps({"json": f"{old_root}\\results\\phage_structure\\P1\\r.json"}), f"{old_root}\\results\\phage_structure\\P1\\r.json"),
        )
        conn.commit()

    new_root = str(project_root.resolve())
    changed_anno = rewrite_sqlite_abs_paths(anno_db, old_root, new_root, "annotation")
    changed_pstruct = rewrite_sqlite_abs_paths(pstruct_db, old_root, new_root, "phage_structure")
    assert changed_anno == 1
    assert changed_pstruct == 1

    with sqlite3.connect(anno_db) as conn:
        files_str, checkv_str = conn.execute("SELECT files_json, checkv_json FROM annotation_tasks").fetchone()
        assert old_root not in files_str
        assert "A1.gbk" in files_str
        assert json.loads(checkv_str)["summary_tsv"].startswith(new_root.replace("\\", "/")) or new_root in json.loads(checkv_str)["summary_tsv"]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # 验证 TranslationDataManager 外部替换热重载
    from src.utils.translation.translation_data_manager import TranslationDataManager

    tdm = TranslationDataManager.__new__(TranslationDataManager)
    tdm.project_root = project_root
    tdm.db_path = project_root / "translations.db"
    tdm.backup_path = project_root / "translations_backup.db"
    tdm._lock = threading.Lock()
    tdm._cache = {"hello": {"chinese": "旧缓存"}}
    tdm._cache_max_size = 100
    tdm._closed = False
    tdm._conn = sqlite3.connect(tdm.db_path, check_same_thread=False)
    tdm._conn.row_factory = sqlite3.Row

    # 模拟外部替换为包含新词条的库
    new_trans = tmp_path / "new_translations.db"
    _init_simple_db(new_trans, "translations", [("phage", "噬菌体")])
    tdm.close()
    shutil.copy2(new_trans, tdm.db_path)
    tdm.reopen_after_external_replace()
    try:
        assert tdm._cache == {}
        row = tdm._conn.execute("SELECT val FROM translations WHERE id = 'phage'").fetchone()
        assert row is not None and row[0] == "噬菌体"
        assert tdm.backup_path.is_file()
    finally:
        tdm.close()


def test_reference_export_restore_rollback_and_cancel(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    catalog_map = {
        it.db_id: it
        for it in build_db_catalog(project_root=project_root, data_root=data_root, force_refresh=True)
    }
    pharokka = catalog_map["pharokka"]
    # 模拟一个新注册库文件验证 registry_meta 合并
    backup_root = tmp_path / "ref_bak"
    backup_root.mkdir()
    entry = export_reference_entry(
        item=pharokka,
        backup_root=backup_root,
        registry_meta={
            "name": "Pharokka DB",
            "version": "2026-06",
            "local_folder": "pharokka_db",
            "db_type": "dir",
            "category": "功能注释与 AI 预测库",
        },
        cancel_event=threading.Event(),
    )
    assert entry["file_count"] == 2  # __pycache__ 已排除
    assert "sample_checksums" in entry

    # 取消导出应抛出 BackupCancelledError
    cancelled_event = threading.Event()
    cancelled_event.set()
    with pytest.raises(BackupCancelledError):
        export_reference_entry(
            item=pharokka,
            backup_root=tmp_path / "ref_bak_cancel",
            registry_meta=None,
            cancel_event=cancelled_event,
        )

    # 模拟新机无 pharokka_db 目录与空 registry.json，恢复后均补齐
    new_proj = tmp_path / "new_machine"
    (new_proj / "database").mkdir(parents=True)
    (new_proj / "database" / "registry.json").write_text('{"remotes": {}}', encoding="utf-8")
    restore_reference_entry(
        entry=entry,
        backup_root=backup_root,
        target_dir=new_proj / "database" / "pharokka_db",
        project_root=new_proj,
        cancel_event=threading.Event(),
        reload_registry_cb=lambda: [],
    )
    assert (new_proj / "database" / "pharokka_db" / "VERSION_1_8_0").is_file()
    reg_after = json.loads((new_proj / "database" / "registry.json").read_text(encoding="utf-8"))
    assert "pharokka" in reg_after["remotes"]

    # 模拟第二次 os.rename（staging_dir -> target_dir）抛错，验证 moved_old=True 时自动回滚旧目录且不篡改 registry.json
    import os as _os

    (new_proj / "database" / "pharokka_db" / "sentinel.txt").write_text("keep-me", encoding="utf-8")
    real_rename = _os.rename
    rename_calls = {"count": 0}

    def _flaky_rename(src: str | Path, dst: str | Path) -> None:
        rename_calls["count"] += 1
        if rename_calls["count"] == 2:
            raise OSError("disk glitch")
        real_rename(src, dst)

    reg_before = (new_proj / "database" / "registry.json").read_text(encoding="utf-8")
    with patch("src.backend.services.db_backup.reference_ops.os.rename", side_effect=_flaky_rename):
        with pytest.raises(OSError, match="disk glitch"):
            restore_reference_entry(
                entry=entry,
                backup_root=backup_root,
                target_dir=new_proj / "database" / "pharokka_db",
                project_root=new_proj,
                cancel_event=threading.Event(),
            )
    assert rename_calls["count"] == 3  # 1: old->rollback, 2: staging->target(fail), 3: rollback->old
    assert (new_proj / "database" / "pharokka_db" / "sentinel.txt").read_text(encoding="utf-8") == "keep-me"
    assert (new_proj / "database" / "registry.json").read_text(encoding="utf-8") == reg_before


def test_sqlite_restore_rolls_back_on_replace_failure(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    catalog_map = {
        it.db_id: it
        for it in build_db_catalog(project_root=project_root, data_root=data_root, force_refresh=True)
    }
    backup_root = tmp_path / "sq_bak"
    backup_root.mkdir()
    entry = export_sqlite_entry(
        item=catalog_map["sequences"],
        backup_root=backup_root,
        include_companion_assets=False,
    )
    seq_path = data_root / "database" / "sequences.db"
    _init_simple_db(seq_path, "sequences", [("orig", "AAAA")])

    pre_dir = tmp_path / "pre_restore"
    with patch("src.backend.services.db_backup.sqlite_ops.os.replace", side_effect=OSError("simulated failure")):
        with pytest.raises(OSError, match="simulated failure"):
            restore_sqlite_entry(
                entry=entry,
                backup_root=backup_root,
                target_path=seq_path,
                pre_restore_dir=pre_dir,
                include_companion_assets=False,
                rewrite_abs_paths=False,
                old_project_root="",
                new_project_root=str(project_root),
            )
    with sqlite3.connect(seq_path) as conn:
        assert conn.execute("SELECT id FROM sequences").fetchall() == [("orig",)]


def test_routes_block_non_loopback_requests(tmp_path: Path) -> None:
    from src.backend.routes.db_backup import router

    app = FastAPI()
    app.include_router(router)

    non_local_client = TestClient(app, client=("192.168.1.99", 54321))
    assert non_local_client.post("/api/db-backup/export", json={"db_ids": ["strain"]}).status_code == 403
    assert non_local_client.post("/api/db-backup/inspect", json={"source_path": str(tmp_path)}).status_code == 403
    assert non_local_client.post("/api/db-backup/restore", json={"source_path": str(tmp_path), "db_ids": ["strain"]}).status_code == 403
    assert non_local_client.post("/api/db-backup/open-dir", json={"target_path": str(tmp_path)}).status_code == 403
    assert non_local_client.post("/api/db-backup/backups/delete", json={"backup_path": str(tmp_path)}).status_code == 403


def test_inspect_backup_source_handles_missing_manifest(tmp_path: Path) -> None:
    empty_dir = tmp_path / "not_a_backup"
    empty_dir.mkdir()
    with pytest.raises(ValueError, match="manifest.json"):
        inspect_backup_source(empty_dir, {})


def test_open_dir_rejects_empty_path() -> None:
    from src.backend.routes.db_backup import router

    app = FastAPI()
    app.include_router(router)
    local_client = TestClient(app, client=("127.0.0.1", 50000))
    assert local_client.post("/api/db-backup/open-dir", json={"target_path": ""}).status_code == 400
    assert local_client.post("/api/db-backup/open-dir", json={"target_path": "   "}).status_code == 400


def test_empty_reference_dir_marked_not_exists(tmp_path: Path) -> None:
    project_root, data_root = _build_mock_workspace(tmp_path)
    empty_ref = project_root / "database" / "inphared"
    empty_ref.mkdir(parents=True, exist_ok=True)
    reg_path = project_root / "database" / "registry.json"
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    reg["remotes"]["inphared"] = {
        "name": "INPHARED",
        "url": "local_script_only",
        "version": "v1",
        "local_folder": "inphared",
        "db_type": "mash",
        "category": "噬菌体注释与分析",
    }
    reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 也验证内置扩展参考库空目录（如 rrndb 清空）同样视为未部署
    for child in (project_root / "database" / "rrndb").iterdir():
        child.unlink()

    items = build_db_catalog(project_root=project_root, data_root=data_root, force_refresh=True)
    by_id = {it.db_id: it for it in items}
    assert by_id["inphared"].exists is False
    assert by_id["inphared"].file_count == 0
    assert by_id["rrndb"].exists is False
    assert by_id["rrndb"].file_count == 0


def test_multi_restore_failure_preserves_pre_restore_path_and_unique_dirs(tmp_path: Path) -> None:
    from datetime import datetime as real_datetime
    from src.backend.services.db_backup import manager as mgr_mod

    project_root, data_root = _build_mock_workspace(tmp_path)
    mgr = DbBackupManager(project_root=project_root, data_root=data_root)
    export_dest = tmp_path / "exports"
    export_dest.mkdir()
    exp_job = mgr.wait_job(
        mgr.start_export(["strain", "sequences"], str(export_dest), "directory", include_companion_assets=False)["job_id"],
        timeout=20.0,
    )
    assert exp_job["status"] == "success"
    backup_path = exp_job["output_path"]

    # 第 1 个库正常恢复并留底，第 2 个库抛出异常
    real_restore_sqlite = mgr_mod.restore_sqlite_entry
    call_count = {"n": 0}

    def _fail_second(**kwargs: object) -> dict[str, object]:
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise RuntimeError("boom second db")
        return real_restore_sqlite(**kwargs)  # type: ignore[arg-type]

    class _FrozenDT:
        @staticmethod
        def now() -> real_datetime:
            return real_datetime(2026, 12, 21, 12, 0, 0)

    with patch.object(mgr_mod, "datetime", _FrozenDT), patch.object(mgr_mod, "restore_sqlite_entry", side_effect=_fail_second):
        r1 = mgr.wait_job(mgr.start_restore(backup_path, ["strain", "sequences"], include_companion_assets=False)["job_id"], timeout=20.0)
    assert r1["status"] == "error"
    assert r1["pre_restore_path"]
    assert (Path(r1["pre_restore_path"]) / "manifest.json").is_file()
    assert "strain" in r1["broadcast_modules"]
    assert "1 个数据库" in r1["message"]

    # 同秒再次恢复应生成独立留底目录，不覆盖前一次
    with patch.object(mgr_mod, "datetime", _FrozenDT):
        r2 = mgr.wait_job(mgr.start_restore(backup_path, ["strain"], include_companion_assets=False)["job_id"], timeout=20.0)
    assert r2["status"] == "success"
    assert r2["pre_restore_path"] != r1["pre_restore_path"]
    assert (Path(r1["pre_restore_path"]) / "manifest.json").is_file()
    assert (Path(r2["pre_restore_path"]) / "manifest.json").is_file()


def test_zip_reference_markers_and_manifest_size_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.services.db_backup import manifest as manifest_mod

    project_root, data_root = _build_mock_workspace(tmp_path)
    mgr = DbBackupManager(project_root=project_root, data_root=data_root)

    # 构造缺失标记文件 VERSION_1_8_0 的参考库压缩包
    bad_zip = tmp_path / "missing_marker.biobak.zip"
    file_list = [{"rel_path": "phrog_annot_v4.tsv", "size": len(b"phrog\tannot\n")}]
    manifest = {
        "format": "ncbi-bio-station-db-backup",
        "version": 1,
        "backup_id": "bak_marker",
        "created_at": "2026-12-21T10:00:00Z",
        "entries": [
            {
                "db_id": "pharokka",
                "name": "Pharokka DB",
                "kind": "reference",
                "group": "reference",
                "payload_rel_path": "reference/pharokka",
                "file_manifest_rel_path": "reference/pharokka.files.json",
                "size_bytes": len(b"phrog\tannot\n"),
                "file_count": 1,
                "markers": ["VERSION_1_8_0"],
            }
        ],
    }
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("reference/pharokka.files.json", json.dumps(file_list))
        zf.writestr("reference/pharokka/phrog_annot_v4.tsv", b"phrog\tannot\n")

    preview = inspect_backup_source(bad_zip, {})
    assert preview["valid"] is False
    assert any("VERSION_1_8_0" in msg for msg in preview["entries"][0]["issues"])

    # 验证 manifest.json 大小限制在 inspect 与 list_local_backups 中均生效
    bak_dir = data_root / "storage" / "db_backups"
    bak_dir.mkdir(parents=True, exist_ok=True)
    oversized_zip = bak_dir / "oversized.biobak.zip"
    with zipfile.ZipFile(oversized_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))

    from src.backend.services.db_backup import manager as mgr_mod

    monkeypatch.setattr(manifest_mod, "MAX_MANIFEST_JSON_BYTES", 32)
    monkeypatch.setattr(mgr_mod, "MAX_MANIFEST_JSON_BYTES", 32)
    with pytest.raises(ValueError, match="manifest.json"):
        inspect_backup_source(oversized_zip, {})
    assert mgr.list_local_backups() == []
