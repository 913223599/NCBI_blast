# -*- coding: utf-8 -*-
"""本地存储诊断测试：确认默认数据库路径锚定项目根目录，并统计带板溯源读数。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def test_default_db_paths_are_absolute_project_paths() -> None:
    from src.backend.services.biobank import matching_store
    from src.backend import strain_db

    assert matching_store.DEFAULT_DB_PATH.is_absolute()
    assert strain_db.DEFAULT_DB_PATH.is_absolute()
    assert matching_store.DEFAULT_DB_PATH.name == "strain.db"
    assert strain_db.DEFAULT_DB_PATH.parent.name == "database"


def test_storage_info_reports_plate_linked_assays(monkeypatch, tmp_path: Path) -> None:
    from src.backend.services import storage_info
    from src.backend.services.biobank.matching_store import MatchingStore
    import src.backend.strain_db as strain_db_module

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "存储诊断实验"})
    store.upsert_assays_batch(
        [
            {
                "panel_id": panel["id"],
                "plate_id": "plate_test_1",
                "well_label": "A1",
                "phage_sample_id": "rec_phage_1",
                "phage_name": "SMPS0001",
                "host_name": "SMBS0001",
                "spot_grade": "++",
                "lysis_score": 3,
            }
        ],
        default_panel_id=panel["id"],
    )

    monkeypatch.setattr(
        strain_db_module,
        "get_strain_db_manager",
        lambda: SimpleNamespace(db_path=db_path),
    )

    info = storage_info.get_local_storage_info()
    assert info["success"] is True
    assert info["db_exists"] is True
    assert info["panels"] == 1
    assert info["assays_total"] == 1
    assert info["assays_with_plate"] == 1
    assert info["last_assay_updated_at"]


def test_storage_info_route(monkeypatch, tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.backend.routes import settings as settings_route
    import src.backend.strain_db as strain_db_module

    db_path = tmp_path / "strain.db"
    from src.backend.services.biobank.matching_store import MatchingStore

    MatchingStore(db_path=db_path)
    monkeypatch.setattr(
        strain_db_module,
        "get_strain_db_manager",
        lambda: SimpleNamespace(db_path=db_path),
    )

    app = FastAPI()
    app.include_router(settings_route.router)
    client = TestClient(app)
    res = client.get("/api/settings/storage-info")
    assert res.status_code == 200
    payload = res.json()
    assert payload["success"] is True
    assert payload["db_path"].endswith("strain.db")

def test_resolve_default_db_path_prefers_env_and_migrates_legacy(monkeypatch, tmp_path: Path) -> None:
    from src.backend import db_paths

    app_root = tmp_path / "app"
    legacy = app_root / "database" / "strain.db"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy-db")

    monkeypatch.setattr(db_paths, "PROJECT_ROOT", app_root)
    data_dir = tmp_path / "user-data"
    monkeypatch.setenv("BIOSTATION_DATA_DIR", str(data_dir))

    target = db_paths.resolve_default_db_path()
    assert target == (data_dir / "database" / "strain.db").resolve()
    assert target.exists()
    assert target.read_bytes() == b"legacy-db"

    # 已有用户库时不再用旧库覆盖
    target.write_bytes(b"user-db")
    assert db_paths.resolve_default_db_path().read_bytes() == b"user-db"

    monkeypatch.delenv("BIOSTATION_DATA_DIR", raising=False)
    monkeypatch.delenv("NCBI_DATA_DIR", raising=False)
    assert db_paths.resolve_default_db_path() == legacy


def test_all_biobank_and_cloud_services_follow_biostation_data_dir(monkeypatch, tmp_path: Path) -> None:
    from src.backend import db_paths
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.genomic_bridge import BiobankGenomicBridge
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.storage_archive import BiobankArchiveService
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.cloud_db import outbox_store
    from src.backend.strain_db import StrainDBManager

    app_root = tmp_path / "app"
    (app_root / "database").mkdir(parents=True)
    monkeypatch.setattr(db_paths, "PROJECT_ROOT", app_root)
    data_dir = (tmp_path / "user-data").resolve()
    monkeypatch.setenv("BIOSTATION_DATA_DIR", str(data_dir))

    expected_strain_db = data_dir / "database" / "strain.db"
    expected_seq_db = data_dir / "database" / "sequences.db"

    assert StrainDBManager().db_path == expected_strain_db
    assert MatchingStore().db_path == expected_strain_db
    assert BiobankSyncPipeline().db_path == expected_strain_db
    assert ConnectorPluginManager().db_path == expected_strain_db
    assert BiobankArchiveService().db_path == expected_strain_db
    assert BiobankGenomicBridge().strain_db_path == expected_strain_db
    assert BiobankGenomicBridge().seq_db_path == expected_seq_db
    assert SequenceDBManager().db_path == expected_seq_db
    assert outbox_store._resolve_db_path(None) == expected_strain_db
    assert str(TencentDocsBrowserConnector()._profiles_root).startswith(str(data_dir))


def test_storage_info_handles_special_chars_in_path(monkeypatch, tmp_path: Path) -> None:
    from src.backend.services import storage_info
    from src.backend.services.biobank.matching_store import MatchingStore
    import src.backend.strain_db as strain_db_module

    weird_dir = tmp_path / "lab #1 %20 data"
    weird_dir.mkdir(parents=True)
    db_path = weird_dir / "strain.db"
    MatchingStore(db_path=db_path)

    monkeypatch.setattr(
        strain_db_module,
        "get_strain_db_manager",
        lambda: SimpleNamespace(db_path=db_path),
    )

    info = storage_info.get_local_storage_info()
    assert info["success"] is True
    assert info["db_exists"] is True

