# -*- coding: utf-8 -*-
"""
设置页存储空间管理维护服务的离线单元测试（TDD）。
全部基于 tmp_path 构造隔离模拟目录，严禁触碰真实工作区数据。
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline


def _write_bytes(path: Path, size: int, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _build_mock_workspace(root: Path) -> Path:
    now = time.time()
    old_ts = now - 40 * 86400
    recent_ts = now - 2 * 86400

    # 安全缓存与临时文件
    _write_bytes(root / "results" / "cache" / "checkv" / "c1.tmp", 1024, old_ts)
    _write_bytes(root / "results" / "extracted" / "up_1" / "seq.fa", 512, recent_ts)
    _write_bytes(root / "results" / "staged_uploads" / "up_2" / "reads.fq", 2048, old_ts)
    _write_bytes(root / "results" / "phylo" / "cache" / "align.tmp", 1536, old_ts)
    _write_bytes(root / "results" / "phylo" / "ref_cache" / "ref.fa", 512, recent_ts)
    _write_bytes(root / "results" / "phylo" / "workspace" / "w.tmp", 256, recent_ts)
    _write_bytes(root / "results" / "diversity_checkpoints" / "ckpt.json", 128, old_ts)
    _write_bytes(root / "results" / "email_downloads" / "mail.zip", 640, old_ts)
    _write_bytes(root / "results" / "email_sends" / "out.zip", 384, recent_ts)
    _write_bytes(root / "scratch" / "tmp.log", 768, old_ts)

    # 业务分析与结果文件
    _write_bytes(root / "results" / "assembly" / "asm_job_1" / "contigs.fasta", 8192, old_ts)
    _write_bytes(root / "results" / "assembly" / "asm_job_2" / "contigs.fasta", 4096, recent_ts)
    _write_bytes(root / "results" / "phylo" / "jobs" / "phylo_job_1" / "tree.nwk", 2048, old_ts)
    _write_bytes(root / "results" / "pan_genomics" / "pan_1" / "matrix.tsv", 1024, recent_ts)
    _write_bytes(root / "results" / "annotations" / "ANNO_1" / "genome.gbk", 3072, old_ts)
    _write_bytes(root / "results" / "blast" / "2026-12-01_run" / "hits.csv", 2048, recent_ts)
    _write_bytes(root / "results" / "figure_studio" / "fig_1" / "plot.svg", 1024, old_ts)
    _write_bytes(root / "results" / "benchmarks" / "bench_1" / "report.json", 512, old_ts)
    _write_bytes(root / "results" / "custom_extra" / "demo.txt", 256, old_ts)
    _write_bytes(root / "archive" / "old_bundle" / "legacy.tar", 4096, old_ts)

    # 受保护数据库、菌毒种库与程序运行环境
    _write_bytes(root / "results" / "annotations_v2.db", 4096, recent_ts)
    _write_bytes(root / "results" / "phylo" / "phylo.db", 2048, recent_ts)
    _write_bytes(root / "results" / "blast" / "blast_meta.db", 2048, recent_ts)
    _write_bytes(root / "storage" / "biobank" / "sample.jpg", 1024, recent_ts)
    _write_bytes(root / "database" / "strain.db", 4096, recent_ts)
    _write_bytes(root / "database" / "registry.json", 512, recent_ts)
    _write_bytes(root / "translations.db", 2048, recent_ts)
    _write_bytes(root / "tools" / "blastn.exe", 4096, old_ts)
    _write_bytes(root / "src" / "app.py", 1024, recent_ts)

    # 可按需管理清理的大型参考生物库、Mash 分片与模型权重
    _write_bytes(root / "database" / "vfdb" / "vfdb.fas", 16384, old_ts)
    _write_bytes(root / "database" / "chunk_01.msh", 12288, old_ts)
    _write_bytes(root / "models" / "phage_structure" / "weights.pt", 8192, old_ts)
    return root


def _measure_tree_exact(root: Path) -> tuple[int, int]:
    total_bytes = 0
    total_files = 0
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            total_bytes += p.stat().st_size
            total_files += 1
    return total_bytes, total_files


def test_scan_overview_classifies_and_protects_core_files(tmp_path: Path):
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    actual_total_bytes, actual_total_files = _measure_tree_exact(root)
    svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})

    overview = svc.get_overview()
    assert overview["disk_total_bytes"] > 0
    assert overview["disk_free_bytes"] >= 0
    assert overview["workspace_used_bytes"] > 0
    assert overview["total_used_bytes"] == actual_total_bytes
    assert overview["total_file_count"] == actual_total_files

    categories = {c["id"]: c for c in overview["categories"]}
    assert categories["results_cache"]["size_bytes"] == 1024
    assert categories["results_assembly"]["size_bytes"] == 12288
    assert categories["results_phylo_jobs"]["size_bytes"] == 2048
    # blast_meta.db 不应计入可清理的 results_blast 中
    assert categories["results_blast"]["size_bytes"] == 2048
    # 未显式声明的 results/custom_extra 应自动落入 results_misc
    assert categories["results_misc"]["size_bytes"] == 256

    # 快捷缓存总额应等于全部 cleanable_safe=True 分类字节之和
    expected_cache_bytes = sum(
        c["size_bytes"] for c in overview["categories"] if c["cleanable"] and c["cleanable_safe"]
    )
    assert overview["cleanable_cache_bytes"] == expected_cache_bytes
    assert expected_cache_bytes == 1024 + 512 + 2048 + (1536 + 512 + 256) + 128 + (640 + 384) + 768

    # 受保护分类与程序运行环境不可删除
    assert categories["biobank_storage"]["cleanable"] is False
    assert categories["biobank_storage"]["size_bytes"] == 1024
    assert categories["app_databases"]["cleanable"] is False
    assert categories["app_databases"]["size_bytes"] == 4096 + 2048 + 2048 + 4096 + 512 + 2048
    assert categories["app_runtime"]["cleanable"] is False
    assert categories["app_runtime"]["size_bytes"] == 4096 + 1024

    # 参考生物库、Mash 分片与模型权重支持按需管理清理
    assert categories["bio_reference_dbs"]["cleanable"] is True
    assert categories["bio_reference_dbs"]["is_reference_db"] is True
    assert categories["bio_reference_dbs"]["size_bytes"] == 16384 + 12288 + 8192


def test_list_category_items_filter_and_sort(tmp_path: Path):
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})

    # 按体积降序排序 assembly
    asm_res = svc.list_category_items("results_assembly", sort_by="size", order="desc")
    assert [item["name"] for item in asm_res["items"]] == ["asm_job_1", "asm_job_2"]

    # 30 天前过滤应只保留 asm_job_1
    old_res = svc.list_category_items("results_assembly", min_age_days=30)
    assert [item["name"] for item in old_res["items"]] == ["asm_job_1"]

    # 最小体积过滤（单位 MB，2KB/1024^2 小于 0.005MB，6KB/1024^2 大于 0.005MB）
    size_res = svc.list_category_items("results_assembly", min_size_mb=0.005)
    assert [item["name"] for item in size_res["items"]] == ["asm_job_1"]

    # 关键词过滤
    q_res = svc.list_category_items("results_assembly", query="job_2")
    assert [item["name"] for item in q_res["items"]] == ["asm_job_2"]

    # blast 分类明细绝不可暴露 blast_meta.db
    blast_res = svc.list_category_items("results_blast")
    assert [item["name"] for item in blast_res["items"]] == ["2026-12-01_run"]


def test_active_task_lock_prevents_deletion(tmp_path: Path):
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    locked_dir = (root / "results" / "assembly" / "asm_job_1").resolve()

    def _active_provider() -> Dict[Path, str]:
        return {locked_dir: "正在执行基因组拼接任务"}

    svc = StorageMaintenanceService(project_root=root, active_paths_provider=_active_provider)

    items_res = svc.list_category_items("results_assembly", sort_by="name", order="asc")
    by_name = {item["name"]: item for item in items_res["items"]}
    assert by_name["asm_job_1"]["locked"] is True
    assert "拼接" in by_name["asm_job_1"]["lock_reason"]
    assert by_name["asm_job_2"]["locked"] is False

    del_res = svc.delete_items(
        ["results/assembly/asm_job_1", "results/assembly/asm_job_2"]
    )
    assert del_res["deleted_count"] == 1
    assert del_res["freed_bytes"] == 4096
    assert (root / "results" / "assembly" / "asm_job_1" / "contigs.fasta").exists()
    assert not (root / "results" / "assembly" / "asm_job_2").exists()
    assert len(del_res["skipped_items"]) == 1
    assert del_res["skipped_items"][0]["rel_path"] == "results/assembly/asm_job_1"


def test_delete_security_guards_block_traversal_roots_and_protected(tmp_path: Path):
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    outside_file = tmp_path.parent / "outside_secret.txt"
    outside_file.write_text("do_not_touch", encoding="utf-8")

    svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})

    malicious_paths = [
        "",
        "../outside_secret.txt",
        "results/../../outside_secret.txt",
        str(root / "results" / "assembly" / "asm_job_1"),
        "results",
        "results/assembly",
        "database",
        "models",
        "results/blast/blast_meta.db",
        "results/annotations_v2.db",
        "results/phylo/phylo.db",
        "database/strain.db",
        "database/registry.json",
        "translations.db",
        "tools/blastn.exe",
        "src/app.py",
        "storage/biobank",
        "storage/biobank/sample.jpg",
    ]
    res = svc.delete_items(malicious_paths)
    assert res["deleted_count"] == 0
    assert res["freed_bytes"] == 0
    assert len(res["failed_items"]) + len(res["skipped_items"]) == len(malicious_paths)

    assert outside_file.exists()
    assert (root / "results" / "assembly" / "asm_job_1" / "contigs.fasta").exists()
    assert (root / "results" / "blast" / "blast_meta.db").exists()
    assert (root / "results" / "annotations_v2.db").exists()
    assert (root / "results" / "phylo" / "phylo.db").exists()
    assert (root / "database" / "strain.db").exists()
    assert (root / "database" / "registry.json").exists()
    assert (root / "translations.db").exists()
    assert (root / "tools" / "blastn.exe").exists()
    assert (root / "src" / "app.py").exists()
    assert (root / "storage" / "biobank" / "sample.jpg").exists()


def test_reference_db_items_are_listable_and_cleanable(tmp_path: Path):
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})

    ref_res = svc.list_category_items("bio_reference_dbs", sort_by="size", order="desc")
    names = [item["name"] for item in ref_res["items"]]
    assert names == ["vfdb", "chunk_01.msh", "phage_structure"]
    assert "strain.db" not in names
    assert "registry.json" not in names
    assert all(item["locked"] is False for item in ref_res["items"])

    del_res = svc.delete_items(
        ["database/chunk_01.msh", "database/vfdb", "models/phage_structure"]
    )
    assert del_res["success"] is True
    assert del_res["deleted_count"] == 3
    assert del_res["freed_bytes"] == 16384 + 12288 + 8192
    assert "database" in del_res["db_sync"]["synced_modules"]
    assert not (root / "database" / "chunk_01.msh").exists()
    assert not (root / "database" / "vfdb").exists()
    assert not (root / "models" / "phage_structure").exists()
    assert (root / "database" / "strain.db").exists()
    assert (root / "database" / "registry.json").exists()


def test_delete_items_and_clean_cache_release_space(tmp_path: Path):
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})

    # 验证单选删除 results_misc 与 archive_dir 子项
    del_res = svc.delete_items(["results/custom_extra", "archive/old_bundle"])
    assert del_res["success"] is True
    assert del_res["deleted_count"] == 2
    assert del_res["freed_bytes"] == 256 + 4096
    assert not (root / "results" / "custom_extra").exists()
    assert not (root / "archive" / "old_bundle").exists()

    # 验证一键清理安全缓存：仅清空缓存根目录内部子项，不删根目录，不伤及 phylo.db 与 jobs
    cache_res = svc.clean_safe_cache()
    assert cache_res["success"] is True
    assert cache_res["freed_bytes"] == 1024 + 512 + 2048 + (1536 + 512 + 256) + 128 + (640 + 384) + 768
    assert (root / "results" / "cache").is_dir()
    assert list((root / "results" / "cache").iterdir()) == []
    assert (root / "scratch").is_dir()
    assert list((root / "scratch").iterdir()) == []
    assert (root / "results" / "phylo" / "phylo.db").exists()
    assert (root / "results" / "phylo" / "jobs" / "phylo_job_1" / "tree.nwk").exists()


def test_storage_routes_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.backend.routes import storage as storage_routes
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    mock_svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})
    monkeypatch.setattr(storage_routes, "get_storage_maintenance_service", lambda: mock_svc)

    app = FastAPI()
    app.include_router(storage_routes.router)
    client = TestClient(app)

    overview_resp = client.get("/api/settings/storage/overview")
    assert overview_resp.status_code == 200
    overview_data = overview_resp.json()
    assert overview_data["success"] is True
    assert "categories" in overview_data
    assert "groups" in overview_data

    items_resp = client.get("/api/settings/storage/category/results_assembly/items?sort_by=size&order=desc")
    assert items_resp.status_code == 200
    items_data = items_resp.json()
    assert items_data["success"] is True
    assert len(items_data["items"]) == 2

    del_resp = client.post(
        "/api/settings/storage/delete",
        json={"paths": ["results/assembly/asm_job_2"]},
    )
    assert del_resp.status_code == 200
    del_data = del_resp.json()
    assert del_data["success"] is True
    assert del_data["deleted_count"] == 1
    assert del_data["freed_bytes"] == 4096

    cache_resp = client.post("/api/settings/storage/clean_cache")
    assert cache_resp.status_code == 200
    cache_data = cache_resp.json()
    assert cache_data["success"] is True
    assert cache_data["freed_bytes"] > 0


def _seed_module_databases(root: Path) -> None:
    import sqlite3

    db_dir = root / "database"
    db_dir.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(db_dir / "assembly.db") as conn:
        conn.execute("CREATE TABLE assembly_tasks (id TEXT PRIMARY KEY, name TEXT, status TEXT)")
        conn.execute("INSERT INTO assembly_tasks VALUES ('asm_job_1', 'asm_1', 'completed')")
        conn.execute("INSERT INTO assembly_tasks VALUES ('asm_job_2', 'asm_2', 'completed')")

    with sqlite3.connect(db_dir / "annotation.db") as conn:
        conn.execute("CREATE TABLE annotation_tasks (task_id TEXT PRIMARY KEY, task_name TEXT, status TEXT)")
        conn.execute("INSERT INTO annotation_tasks VALUES ('ANNO_1', 'a1', 'completed')")
        conn.execute("INSERT INTO annotation_tasks VALUES ('ANNO_KEEP', 'a2', 'completed')")

    with sqlite3.connect(db_dir / "pan_genomics.db") as conn:
        conn.execute("CREATE TABLE pan_genomics_tasks (task_id TEXT PRIMARY KEY, task_name TEXT, status TEXT)")
        conn.execute("INSERT INTO pan_genomics_tasks VALUES ('pan_1', 'p1', 'completed')")
        conn.execute("INSERT INTO pan_genomics_tasks VALUES ('pan_keep', 'p2', 'completed')")

    with sqlite3.connect(db_dir / "phage_discovery.db") as conn:
        conn.execute("CREATE TABLE phage_scan_tasks (task_id TEXT PRIMARY KEY, task_name TEXT, status TEXT)")
        conn.execute("INSERT INTO phage_scan_tasks VALUES ('phage_1', 'pd1', 'completed')")
        conn.execute("INSERT INTO phage_scan_tasks VALUES ('phage_keep', 'pd2', 'completed')")

    with sqlite3.connect(db_dir / "phage_structure.db") as conn:
        conn.execute("CREATE TABLE phage_structure_tasks (task_id TEXT PRIMARY KEY, task_name TEXT, status TEXT)")
        conn.execute("INSERT INTO phage_structure_tasks VALUES ('pstruct_1', 'ps1', 'completed')")
        conn.execute("INSERT INTO phage_structure_tasks VALUES ('pstruct_keep', 'ps2', 'completed')")

    phylo_db = root / "results" / "phylo" / "phylo.db"
    phylo_db.parent.mkdir(parents=True, exist_ok=True)
    phylo_db.unlink(missing_ok=True)
    with sqlite3.connect(phylo_db) as conn:
        conn.execute("CREATE TABLE phylo_jobs (job_id TEXT PRIMARY KEY, title TEXT, status TEXT)")
        conn.execute("INSERT INTO phylo_jobs VALUES ('phylo_job_1', 'ph1', 'completed')")
        conn.execute("INSERT INTO phylo_jobs VALUES ('phylo_keep', 'ph2', 'completed')")

    blast_db = root / "results" / "blast" / "blast_meta.db"
    blast_db.parent.mkdir(parents=True, exist_ok=True)
    blast_db.unlink(missing_ok=True)
    with sqlite3.connect(blast_db) as conn:
        conn.execute("CREATE TABLE tasks (task_id TEXT PRIMARY KEY, params TEXT, status TEXT)")
        conn.execute("CREATE TABLE results (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, sequence_id TEXT, data TEXT)")
        conn.execute("INSERT INTO tasks VALUES ('2026-12-01_run', '{}', 'completed')")
        conn.execute("INSERT INTO tasks VALUES ('blast_keep', '{}', 'completed')")
        conn.execute("INSERT INTO results (task_id, sequence_id, data) VALUES ('2026-12-01_run', 'seq1', '{}')")
        conn.execute("INSERT INTO results (task_id, sequence_id, data) VALUES ('blast_keep', 'seq2', '{}')")

    strain_db = db_dir / "strain.db"
    strain_db.unlink(missing_ok=True)
    with sqlite3.connect(strain_db) as conn:
        conn.execute(
            """
            CREATE TABLE sample_analysis_links (
                id TEXT PRIMARY KEY,
                sample_id TEXT NOT NULL,
                module TEXT NOT NULL,
                task_id TEXT NOT NULL,
                result_path TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO sample_analysis_links VALUES ('l1', 'S1', 'assembly', 'asm_job_1', 'results/assembly/asm_job_1/contigs.fasta')"
        )
        conn.execute(
            "INSERT INTO sample_analysis_links VALUES ('l2', 'S1', 'annotation', 'ANNO_1', ? )",
            (str(root / "results" / "annotations" / "ANNO_1" / "genome.gbk"),),
        )
        conn.execute(
            "INSERT INTO sample_analysis_links VALUES ('l_keep', 'S2', 'assembly', 'asm_job_2', 'results/assembly/asm_job_2/contigs.fasta')"
        )


def test_delete_syncs_all_module_databases_and_strain_links(tmp_path: Path):
    import sqlite3
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    _write_bytes(root / "results" / "phage_discovery" / "phage_1" / "report.tsv", 512)
    _write_bytes(root / "results" / "phage_structure" / "pstruct_1" / "pred.json", 512)
    _seed_module_databases(root)

    svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})
    del_res = svc.delete_items(
        [
            "results/assembly/asm_job_1",
            "results/annotations/ANNO_1",
            "results/pan_genomics/pan_1",
            "results/phage_discovery/phage_1",
            "results/phage_structure/pstruct_1",
            "results/phylo/jobs/phylo_job_1",
            "results/blast/2026-12-01_run",
        ]
    )

    assert del_res["success"] is True
    assert del_res["deleted_count"] == 7
    assert "db_sync" in del_res
    sync_info = del_res["db_sync"]
    assert sync_info["db_records_cleaned"] >= 7
    assert sync_info["links_cleaned"] == 2
    assert set(sync_info["synced_modules"]) >= {
        "assembly",
        "annotation",
        "pan_genomics",
        "phage_discovery",
        "phage_structure",
        "phylo",
        "blast",
    }

    checks = [
        ("database/assembly.db", "SELECT id FROM assembly_tasks", {"asm_job_2"}),
        ("database/annotation.db", "SELECT task_id FROM annotation_tasks", {"ANNO_KEEP"}),
        ("database/pan_genomics.db", "SELECT task_id FROM pan_genomics_tasks", {"pan_keep"}),
        ("database/phage_discovery.db", "SELECT task_id FROM phage_scan_tasks", {"phage_keep"}),
        ("database/phage_structure.db", "SELECT task_id FROM phage_structure_tasks", {"pstruct_keep"}),
        ("results/phylo/phylo.db", "SELECT job_id FROM phylo_jobs", {"phylo_keep"}),
        ("results/blast/blast_meta.db", "SELECT task_id FROM tasks", {"blast_keep"}),
        ("results/blast/blast_meta.db", "SELECT task_id FROM results", {"blast_keep"}),
        ("database/strain.db", "SELECT id FROM sample_analysis_links", {"l_keep"}),
    ]
    for rel_db, sql, expected in checks:
        with sqlite3.connect(root / rel_db) as conn:
            rows = {str(r[0]) for r in conn.execute(sql).fetchall()}
            assert rows == expected, f"{rel_db} 同步后残留不匹配: {rows} != {expected}"


def test_failed_physical_delete_does_not_delete_db_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import sqlite3
    from src.backend.services import storage_maintenance as sm_mod
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    _seed_module_databases(root)

    def _boom(_resolved: Path) -> None:
        raise PermissionError("文件正被占用")

    monkeypatch.setattr(sm_mod, "_delete_resolved_entry", _boom)

    svc = StorageMaintenanceService(project_root=root, active_paths_provider=lambda: {})
    del_res = svc.delete_items(["results/assembly/asm_job_1"])

    assert del_res["success"] is False
    assert del_res["deleted_count"] == 0
    assert len(del_res["failed_items"]) == 1
    assert (root / "results" / "assembly" / "asm_job_1" / "contigs.fasta").exists()

    with sqlite3.connect(root / "database" / "assembly.db") as conn:
        ids = {str(r[0]) for r in conn.execute("SELECT id FROM assembly_tasks").fetchall()}
        assert "asm_job_1" in ids


def test_blast_active_task_lock_blocks_deletion(tmp_path: Path):
    import sqlite3
    from src.backend.services.storage_maintenance import StorageMaintenanceService

    root = _build_mock_workspace(tmp_path)
    blast_db = root / "results" / "blast" / "blast_meta.db"
    blast_db.parent.mkdir(parents=True, exist_ok=True)
    blast_db.unlink(missing_ok=True)
    with sqlite3.connect(blast_db) as conn:
        conn.execute("CREATE TABLE tasks (task_id TEXT PRIMARY KEY, params TEXT, status TEXT)")
        conn.execute("INSERT INTO tasks VALUES ('2026-12-01_run', '{}', 'running')")

    # 不注入 active_paths_provider，验证真实读取 tmp_path 下的 blast_meta.db 锁
    svc = StorageMaintenanceService(project_root=root)
    items_res = svc.list_category_items("results_blast")
    assert len(items_res["items"]) == 1
    assert items_res["items"][0]["locked"] is True
    assert "BLAST" in items_res["items"][0]["lock_reason"]

    del_res = svc.delete_items(["results/blast/2026-12-01_run"])
    assert del_res["deleted_count"] == 0
    assert len(del_res["skipped_items"]) == 1
    assert (root / "results" / "blast" / "2026-12-01_run" / "hits.csv").exists()
    with sqlite3.connect(blast_db) as conn:
        ids = [r[0] for r in conn.execute("SELECT task_id FROM tasks").fetchall()]
        assert ids == ["2026-12-01_run"]
