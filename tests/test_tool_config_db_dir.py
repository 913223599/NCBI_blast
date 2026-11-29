from pathlib import Path

import pytest

from src.workbench.models.tool_config import ToolConfig

pytestmark = pytest.mark.offline


def _touch_files(root: Path, names: tuple[str, ...]) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stub", encoding="utf-8")


def _patch_roots(monkeypatch, tmp_path: Path) -> tuple[Path, Path]:
    primary = tmp_path / "database"
    legacy = primary / "database"
    monkeypatch.setattr(ToolConfig, "DATABASE_ROOT", primary)
    monkeypatch.setattr(ToolConfig, "LEGACY_DATABASE_ROOT", legacy)
    return primary, legacy


def test_get_db_dir_without_required_files_keeps_primary(tmp_path, monkeypatch) -> None:
    primary, _ = _patch_roots(monkeypatch, tmp_path)
    _touch_files(primary / "pharokka_db", ("all_phrogs.h3m",))

    assert ToolConfig.get_db_dir("pharokka_db") == primary / "pharokka_db"


def test_get_db_dir_falls_back_when_primary_is_incomplete(tmp_path, monkeypatch) -> None:
    primary, legacy = _patch_roots(monkeypatch, tmp_path)
    _touch_files(primary / "pharokka_db", ("all_phrogs.h3m",))
    _touch_files(legacy / "pharokka_db", ("all_phrogs.h3m", "CARD", "vfdb"))

    resolved = ToolConfig.get_db_dir("pharokka_db", required_files=("CARD", "vfdb"))

    assert resolved == legacy / "pharokka_db"


def test_get_db_dir_prefers_complete_primary(tmp_path, monkeypatch) -> None:
    primary, legacy = _patch_roots(monkeypatch, tmp_path)
    _touch_files(primary / "pharokka_db", ("CARD", "vfdb"))
    _touch_files(legacy / "pharokka_db", ("CARD", "vfdb"))

    resolved = ToolConfig.get_db_dir("pharokka_db", required_files=("CARD", "vfdb"))

    assert resolved == primary / "pharokka_db"


def test_get_db_dir_returns_primary_when_all_candidates_incomplete(tmp_path, monkeypatch) -> None:
    primary, legacy = _patch_roots(monkeypatch, tmp_path)
    _touch_files(primary / "pharokka_db", ("all_phrogs.h3m",))
    _touch_files(legacy / "pharokka_db", ("all_phrogs.h3m",))

    resolved = ToolConfig.get_db_dir("pharokka_db", required_files=("CARD",))

    assert resolved == primary / "pharokka_db"
