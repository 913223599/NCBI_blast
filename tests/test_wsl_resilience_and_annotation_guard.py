# -*- coding: utf-8 -*-
"""
WSL 稳定性加固、数据库标记统一口径与注释显式降级守卫测试。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.analysis.annotation.engines.pharokka_engine import PharokkaEngine
from src.analysis.annotation.engines.phold_engine import PholdEngine
from src.analysis.annotation.engines.prodigal_engine import ProdigalEngine
from src.analysis.annotation.engines.prokka_engine import ProkkaEngine
from src.analysis.annotation.pipeline import AnnotationPipeline
from src.analysis.annotation.types import AnnotationRunRequest, FeatureItem
from src.assembly.env.wsl_manager import WSLManager
from src.backend.utils import git_updater
from src.backend.utils.bio_db.providers import PharokkaDatabase, PholdDatabase
from src.core.bio_db_markers import (
    PHAROKKA_DB_MARKERS,
    PHOLD_DB_MARKERS,
    WSL_DB_CACHE_DISABLE_ENV,
    compute_db_marker_fingerprint,
)
from src.workbench.models.tool_config import ToolConfig

pytestmark = pytest.mark.offline


def test_wsl_ensure_ready_retries_caches_and_reports_hang() -> None:
    WSLManager.reset_runtime_cache()

    calls = {"n": 0}

    def _flaky_check(distro=None, timeout=8.0):
        calls["n"] += 1
        if calls["n"] == 1:
            return False, "WSL 发行版 Ubuntu 响应超时（>8s），可能处于 LxssManager 挂起状态，请执行 wsl --shutdown 恢复"
        return True, "Ubuntu"

    with patch.object(WSLManager, "check_wsl_exec_sync", side_effect=_flaky_check):
        ok1, msg1 = asyncio.run(WSLManager.ensure_ready(retries=2, timeout=8.0, cache_ttl=15.0))
        assert ok1 is True
        assert msg1 == "Ubuntu"
        assert calls["n"] == 2

        # 命中缓存，不应重复触发探测
        ok2, msg2 = asyncio.run(WSLManager.ensure_ready(retries=2, timeout=8.0, cache_ttl=15.0))
        assert ok2 is True
        assert msg2 == "Ubuntu"
        assert calls["n"] == 2

    WSLManager.reset_runtime_cache()
    with patch.object(
        WSLManager,
        "check_wsl_exec_sync",
        return_value=(
            False,
            "WSL 发行版 Ubuntu 响应超时（>8s），可能处于 LxssManager 挂起状态，请执行 wsl --shutdown 恢复",
        ),
    ):
        ok_fail, err_fail = asyncio.run(WSLManager.ensure_ready(retries=2, timeout=8.0, force=True))
        assert ok_fail is False
        assert "LxssManager" in err_fail
    WSLManager.reset_runtime_cache()


def test_wsl_compute_thread_budget_aligns_with_vcpu() -> None:
    async def _run_cases() -> None:
        with patch.object(WSLManager, "get_vcpu_count", new=AsyncMock(return_value=8)):
            assert await WSLManager.compute_wsl_thread_budget(14, reserve_vcpus=1) == 7
            assert await WSLManager.compute_wsl_thread_budget(4, reserve_vcpus=1) == 4
        with patch.object(WSLManager, "get_vcpu_count", new=AsyncMock(return_value=2)):
            assert await WSLManager.compute_wsl_thread_budget(8, reserve_vcpus=1) == 2
        with patch.object(WSLManager, "get_vcpu_count", new=AsyncMock(return_value=None)):
            assert await WSLManager.compute_wsl_thread_budget(14, reserve_vcpus=1) == 8

    asyncio.run(_run_cases())


def test_resolve_wsl_db_dir_cache_validation_and_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    win_db = tmp_path / "phold_db"
    win_db.mkdir()
    for m in PHOLD_DB_MARKERS:
        (win_db / m).write_text("ok", encoding="utf-8")
    fp = compute_db_marker_fingerprint(win_db, PHOLD_DB_MARKERS)
    assert len(fp) == 16
    expected_fallback = WSLManager.to_wsl_path(str(win_db))

    async def _run() -> None:
        # 1) ext4 完整且指纹匹配 -> 命中 wsl_ext4_cache
        ok_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=f"FP:{fp}\nSTATUS=OK\n", stderr="")
        with patch.object(WSLManager, "run_wsl_bash_b64", new=AsyncMock(return_value=ok_proc)):
            path, mode = await WSLManager.resolve_wsl_db_dir("phold_db", win_db, required_files=PHOLD_DB_MARKERS)
            assert mode == "wsl_ext4_cache"
            assert path.endswith("/phold_db")

        # 2) 指纹不一致 -> 记录告警并安全回退 drvfs
        stale_proc = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="FP:deadbeef00000000\nSTATUS=OK\n", stderr=""
        )
        with caplog.at_level(logging.WARNING):
            with patch.object(WSLManager, "run_wsl_bash_b64", new=AsyncMock(return_value=stale_proc)):
                path2, mode2 = await WSLManager.resolve_wsl_db_dir("phold_db", win_db, required_files=PHOLD_DB_MARKERS)
                assert mode2 == "drvfs"
                assert path2 == expected_fallback
                assert path2.endswith("/phold_db")
                assert not path2.startswith("/opt/ncbi_db/")
                if os.name == "nt":
                    assert path2.startswith("/mnt/") or path2.startswith("/ncbi_blast_link")
        assert "指纹不一致" in caplog.text

        # 3) 缺少标记文件 -> 回退 drvfs
        miss_proc = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="MISSING:all_phold_structures.index\n", stderr=""
        )
        with patch.object(WSLManager, "run_wsl_bash_b64", new=AsyncMock(return_value=miss_proc)):
            _, mode3 = await WSLManager.resolve_wsl_db_dir("phold_db", win_db, required_files=PHOLD_DB_MARKERS)
            assert mode3 == "drvfs"

        # 4) 显式环境变量禁用缓存 -> 不触发 WSL 探测，直接 drvfs
        monkeypatch.setenv(WSL_DB_CACHE_DISABLE_ENV, "1")
        with patch.object(WSLManager, "run_wsl_bash_b64", new=AsyncMock()) as mock_probe:
            _, mode4 = await WSLManager.resolve_wsl_db_dir("phold_db", win_db, required_files=PHOLD_DB_MARKERS)
            assert mode4 == "drvfs"
            mock_probe.assert_not_called()

    asyncio.run(_run())


def test_wsl_engines_is_available_enforce_which_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 构造完整的 pharokka_db / phold_db 临时目录
    db_root = tmp_path / "database"
    for folder, markers in (("pharokka_db", PHAROKKA_DB_MARKERS), ("phold_db", PHOLD_DB_MARKERS)):
        d = db_root / folder
        d.mkdir(parents=True)
        for m in markers:
            (d / m).write_text("1", encoding="utf-8")

    monkeypatch.setattr(ToolConfig, "DATABASE_ROOT", db_root)
    monkeypatch.setattr(ToolConfig, "LEGACY_DATABASE_ROOT", tmp_path / "database_legacy_none")

    seen_timeouts: list[float | None] = []

    async def _fake_run_command(self, cmd, **kwargs):
        seen_timeouts.append(kwargs.get("timeout"))
        return 0

    async def _run_all() -> None:
        with (
            patch.object(WSLManager, "ensure_ready", new=AsyncMock(return_value=(True, "Ubuntu"))),
            patch("src.assembly.engine.runner.CommandRunner.run_command", new=_fake_run_command),
        ):
            assert await PharokkaEngine().is_available() is True
            assert await PholdEngine().is_available() is True
            assert await ProdigalEngine().is_available() is True
            assert await ProkkaEngine().is_available() is True

    asyncio.run(_run_all())
    assert len(seen_timeouts) == 4
    assert all(t == 15.0 for t in seen_timeouts)


def test_pharokka_and_phold_db_providers_prefer_complete_dir_and_check_markers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_root = tmp_path / "database"
    legacy_root = db_root / "database"

    # 主目录残缺（仅 1 个文件），legacy 目录完整
    incomplete_pharokka = db_root / "pharokka_db"
    incomplete_pharokka.mkdir(parents=True)
    (incomplete_pharokka / "phrogs_profile_db").write_text("partial", encoding="utf-8")

    complete_pharokka = legacy_root / "pharokka_db"
    complete_pharokka.mkdir(parents=True)
    for m in PHAROKKA_DB_MARKERS:
        (complete_pharokka / m).write_text("ok", encoding="utf-8")

    # Phold 主目录仅放半成品，验证 get_status 报告 installed=False 且给出缺失标记
    incomplete_phold = db_root / "phold_db"
    incomplete_phold.mkdir(parents=True)
    (incomplete_phold / "partial_only.txt").write_text("partial", encoding="utf-8")

    monkeypatch.setattr(ToolConfig, "DATABASE_ROOT", db_root)
    monkeypatch.setattr(ToolConfig, "LEGACY_DATABASE_ROOT", legacy_root)

    p_db = PharokkaDatabase("pharokka", {"name": "Pharokka DB", "local_folder": "pharokka_db"})
    assert p_db.base_dir == complete_pharokka
    assert p_db.get_status()["installed"] is True

    phold_db = PholdDatabase("phold", {"name": "Phold DB", "local_folder": "phold_db"})
    phold_status = phold_db.get_status()
    assert phold_status["installed"] is False
    assert phold_status["missing_markers"]


def test_annotation_pipeline_records_explicit_degradation_and_hit_wording(tmp_path: Path) -> None:
    fasta = tmp_path / "sample.fasta"
    fasta.write_text(">contig1\nATGAAATTTCCCGGGAAATAA\n", encoding="utf-8")

    pipeline = AnnotationPipeline(task_id="ANNO_TEST_DEG", work_dir=tmp_path / "work")
    req = AnnotationRunRequest(
        task_name="DegradationTest",
        sample_type="PHAGE",
        engine="auto",
        fasta_path=str(fasta),
        enable_homology=False,
        enable_phold=True,
        enable_safety_audit=False,
    )

    fake_feat = FeatureItem(
        id="ANNO_00001",
        locus_tag="ANNO_00001",
        contig_id="contig1",
        feature_type="CDS",
        start=1,
        end=21,
        strand="+",
        length_bp=21,
        product="hypothetical protein",
        translation="MKFPGK",
        source_engine="Builtin",
    )

    mock_pharokka = MagicMock()
    mock_pharokka.unavailable_reason = "WSL 发行版 Ubuntu 响应超时（>8s），可能处于 LxssManager 挂起状态"
    mock_pharokka.is_available = AsyncMock(return_value=False)

    mock_prodigal = MagicMock()
    mock_prodigal.unavailable_reason = "WSL 发行版 Ubuntu 响应超时（>8s），可能处于 LxssManager 挂起状态"
    mock_prodigal.is_available = AsyncMock(return_value=False)

    mock_phold = MagicMock()
    mock_phold.unavailable_reason = "WSL 发行版 Ubuntu 响应超时（>8s）"
    mock_phold.is_available = AsyncMock(return_value=False)

    mock_gbk = tmp_path / "out.gbk"
    mock_gbk.write_text("LOCUS       contig1                 21 bp    DNA     linear\n//\n", encoding="utf-8")

    mock_builtin = MagicMock()
    mock_builtin.run = AsyncMock(return_value=([fake_feat], {"gbk": str(mock_gbk)}))

    fake_export = (None, [fake_feat], {"gbk": str(mock_gbk)})
    mock_annot_db = SimpleNamespace(
        update_progress=MagicMock(),
        mark_completed=MagicMock(),
        mark_failed=MagicMock(),
        mark_cancelled=MagicMock(),
    )

    with (
        patch("src.analysis.annotation.pipeline.PharokkaEngine", return_value=mock_pharokka),
        patch("src.analysis.annotation.pipeline.ProdigalEngine", return_value=mock_prodigal),
        patch("src.analysis.annotation.pipeline.PholdEngine", return_value=mock_phold),
        patch("src.analysis.annotation.pipeline.BuiltinEngine", return_value=mock_builtin),
        patch("src.analysis.annotation.pipeline.annotation_db", mock_annot_db),
        patch("src.analysis.annotation.pipeline.broadcaster.broadcast_sync"),
        patch("src.analysis.annotation.pipeline.BuiltinAnnotator.export_features_to_files", return_value=fake_export),
    ):
        res = asyncio.run(pipeline.execute(req))

    summary = res["summary"]
    assert summary["actual_primary_engine"] == "builtin"
    assert summary["degraded"] is True
    assert len(summary["degradation_reasons"]) >= 2
    assert any("Builtin" in r for r in summary["degradation_reasons"])

    persisted_summary = json.loads((pipeline.work_dir / "summary.json").read_text(encoding="utf-8"))
    assert persisted_summary["degraded"] is True

    # 验证阶段 2 命中口径明确区分新增数与库命中数
    db_summary = AnnotationPipeline._format_homology_db_summary(
        {"phagescope": {"ready": True, "assigned": 42}, "cdd_pfam": {"ready": True, "added": 2}}
    )
    assert "PhageScope 命中42" in db_summary
    assert "CDD/Pfam 命中2" in db_summary


def test_git_updater_quick_cmd_timeout_increased() -> None:
    assert git_updater._GIT_QUICK_CMD_TIMEOUT >= 15


def test_wslg_gui_compat_warns_only_on_windows10_without_disable(tmp_path: Path) -> None:
    from src.utils.environment_checker import check_wslg_gui_compat

    program_files = tmp_path / "Program Files"
    (program_files / "WSL").mkdir(parents=True)
    wslg_exe = program_files / "WSL" / "wslg.exe"
    wslg_exe.write_text("stub", encoding="utf-8")

    home = tmp_path / "home"
    home.mkdir()

    warning = check_wslg_gui_compat(
        platform_name="nt",
        windows_build=19045,
        program_files=str(program_files),
        user_profile=str(home),
    )
    assert warning is not None
    assert "guiApplications=false" in warning

    (home / ".wslconfig").write_text("[wsl2]\nguiApplications = false\n", encoding="utf-8")
    assert (
        check_wslg_gui_compat(
            platform_name="nt",
            windows_build=19045,
            program_files=str(program_files),
            user_profile=str(home),
        )
        is None
    )

    (home / ".wslconfig").write_text("[wsl2]\n", encoding="utf-8")
    assert (
        check_wslg_gui_compat(
            platform_name="nt",
            windows_build=22631,
            program_files=str(program_files),
            user_profile=str(home),
        )
        is None
    )
    assert (
        check_wslg_gui_compat(
            platform_name="posix",
            windows_build=19045,
            program_files=str(program_files),
            user_profile=str(home),
        )
        is None
    )

    wslg_exe.unlink()
    assert (
        check_wslg_gui_compat(
            platform_name="nt",
            windows_build=19045,
            program_files=str(program_files),
            user_profile=str(home),
        )
        is None
    )
