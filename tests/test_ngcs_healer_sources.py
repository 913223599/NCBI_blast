# -*- coding: utf-8 -*-
"""验证 heal_ngcs_native_engine 动态收集全部 NGCS C++20 源码与头文件进行过期检测。"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Tuple

import pytest

from src.utils import bio_tools_healer as bth


def _make_stub_project(root: Path, files: Tuple[str, ...]) -> Tuple[Path, Path]:
    native_dir = root / "src" / "assembly" / "ngcs" / "native"
    native_dir.mkdir(parents=True, exist_ok=True)
    for fname in files:
        (native_dir / fname).write_text("// src\n", encoding="utf-8")

    scripts_dir = root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / "build_ngcs_native.py").write_text("# stub\n", encoding="utf-8")

    runtime_dir = root / "tools" / "runtime" / "ngcs"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    bin_name = "ngcs_cxx_engine.exe" if os.name == "nt" else "ngcs_cxx_engine"
    return native_dir, runtime_dir / bin_name


def _write_fresh_binary(bin_path: Path, native_dir: Path, offset: float = 10.0) -> float:
    bin_path.write_bytes(b"MZstub" if os.name == "nt" else b"\x7fELFstub")
    latest = max(p.stat().st_mtime for p in native_dir.iterdir() if p.is_file())
    target_ts = latest + offset
    os.utime(bin_path, (target_ts, target_ts))
    return target_ts


def test_heal_ngcs_native_engine_detects_missing_entry(tmp_path: Path) -> None:
    native_dir = tmp_path / "src" / "assembly" / "ngcs" / "native"
    native_dir.mkdir(parents=True)
    (native_dir / "compact_dbg_v2.hpp").write_text("// hpp only\n", encoding="utf-8")

    res = bth.heal_ngcs_native_engine(tmp_path, auto_build=True)
    assert res["present"] is False
    assert res["ready"] is False


@pytest.mark.parametrize(
    "header_name",
    [
        "read_path_index.hpp",
        "path_expander_phasing.hpp",
        "future_custom_phase.hpp",
        "helper.h",
    ],
)
def test_heal_ngcs_native_engine_rebuilds_when_any_header_is_newer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    header_name: str,
) -> None:
    base_files = (
        "ngcs_unitig_engine.cpp",
        "compact_kmer_v2.hpp",
        "compact_dbg_v2.hpp",
        header_name,
    )
    native_dir, bin_path = _make_stub_project(tmp_path, base_files)
    fresh_ts = _write_fresh_binary(bin_path, native_dir, offset=10.0)

    # 仅将目标头文件 mtime 推进至二进制之后
    newer_ts = fresh_ts + 30.0
    os.utime(native_dir / header_name, (newer_ts, newer_ts))

    calls: List[Tuple[List[str], Dict[str, object]]] = []

    def _fake_build(cmd: List[str], **kwargs: object) -> SimpleNamespace:
        calls.append((list(cmd), dict(kwargs)))
        _write_fresh_binary(bin_path, native_dir, offset=20.0)
        return SimpleNamespace(returncode=0, stdout="[BUILD OK]\n", stderr="")

    monkeypatch.setattr(bth.subprocess, "run", _fake_build)
    res = bth.heal_ngcs_native_engine(tmp_path, auto_build=True, timeout=60)

    assert res["present"] is True
    assert res["ready"] is True
    assert len(calls) == 1
    assert calls[0][1].get("timeout") == 60
    assert calls[0][1].get("encoding") == "utf-8"


def test_heal_ngcs_native_engine_ignores_test_cpp_mtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    native_dir, bin_path = _make_stub_project(
        tmp_path,
        (
            "ngcs_unitig_engine.cpp",
            "compact_kmer_v2.hpp",
            "compact_dbg_v2.hpp",
            "read_path_index.hpp",
            "test_unitig_engine.cpp",
        ),
    )
    fresh_ts = _write_fresh_binary(bin_path, native_dir, offset=10.0)

    # 仅更新测试源文件时间戳不应触发重编
    test_newer_ts = fresh_ts + 60.0
    os.utime(native_dir / "test_unitig_engine.cpp", (test_newer_ts, test_newer_ts))

    def _fail_if_called(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("仅更新 test_*.cpp 时不应触发重编")

    monkeypatch.setattr(bth.subprocess, "run", _fail_if_called)
    res = bth.heal_ngcs_native_engine(tmp_path, auto_build=True)
    assert res["present"] is True
    assert res["ready"] is True
    assert res["actions"] == []


def test_heal_ngcs_native_engine_works_without_optional_headers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 兼容仅含已跟踪基础文件的仓库快照（未含后续新增头文件）
    native_dir, bin_path = _make_stub_project(
        tmp_path,
        ("ngcs_unitig_engine.cpp", "compact_dbg_v2.hpp"),
    )
    _write_fresh_binary(bin_path, native_dir, offset=10.0)

    def _fail_if_called(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("产物已是最新时不应触发重编")

    monkeypatch.setattr(bth.subprocess, "run", _fail_if_called)
    res = bth.heal_ngcs_native_engine(tmp_path, auto_build=True)
    assert res["present"] is True
    assert res["ready"] is True


def test_ngcs_sources_fingerprint_normalizes_crlf_and_ignores_mtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import json

    native_dir, bin_path = _make_stub_project(
        tmp_path,
        ("ngcs_unitig_engine.cpp", "compact_dbg_v2.hpp"),
    )
    (native_dir / "compact_dbg_v2.hpp").write_bytes(b"// line1\r\n// line2\r\n")
    fp_crlf = bth.compute_ngcs_sources_fingerprint(bth._collect_ngcs_native_sources(native_dir))
    (native_dir / "compact_dbg_v2.hpp").write_bytes(b"// line1\n// line2\n")
    fp_lf = bth.compute_ngcs_sources_fingerprint(bth._collect_ngcs_native_sources(native_dir))
    assert fp_crlf == fp_lf

    # 指纹匹配时即使二进制 mtime 落后也不触发重编
    _write_fresh_binary(bin_path, native_dir, offset=-60.0)
    bth.ngcs_build_meta_path(bin_path).write_text(
        json.dumps({"source_sha256": fp_lf}), encoding="utf-8"
    )
    res_same = bth.heal_ngcs_native_engine(tmp_path, auto_build=True)
    assert res_same["ready"] is True
    assert res_same["actions"] == []

    # 指纹不匹配时即使二进制 mtime 更新也必须触发重编
    _write_fresh_binary(bin_path, native_dir, offset=60.0)
    (native_dir / "compact_dbg_v2.hpp").write_bytes(b"// changed\n")
    new_fp = bth.compute_ngcs_sources_fingerprint(bth._collect_ngcs_native_sources(native_dir))
    assert new_fp != fp_lf

    calls: List[List[str]] = []

    def _fake_rebuild(cmd: List[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(list(cmd))
        bth.ngcs_build_meta_path(bin_path).write_text(
            json.dumps({"source_sha256": new_fp}), encoding="utf-8"
        )
        return SimpleNamespace(returncode=0, stdout="[BUILD OK]\n", stderr="")

    monkeypatch.setattr(bth.subprocess, "run", _fake_rebuild)
    res_stale = bth.heal_ngcs_native_engine(tmp_path, auto_build=True)
    assert res_stale["ready"] is True
    assert len(calls) == 1
    assert "--force" not in calls[0]


def test_heal_ngcs_native_engine_probe_failure_triggers_force_rebuild(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import json

    native_dir, bin_path = _make_stub_project(
        tmp_path,
        ("ngcs_unitig_engine.cpp", "compact_dbg_v2.hpp"),
    )
    _write_fresh_binary(bin_path, native_dir, offset=10.0)
    fp = bth.compute_ngcs_sources_fingerprint(bth._collect_ngcs_native_sources(native_dir))
    bth.ngcs_build_meta_path(bin_path).write_text(
        json.dumps({"source_sha256": fp}), encoding="utf-8"
    )

    state = {"rebuilt": False}
    build_cmds: List[List[str]] = []

    def _fake_probe(_path: Path, *, require_modern_probe: bool = True, timeout: int = 10) -> Tuple[bool, str]:
        _ = (require_modern_probe, timeout)
        if not state["rebuilt"]:
            return False, "version `GLIBC_2.38' not found"
        return True, ""

    def _fake_run(cmd: List[str], **_kwargs: object) -> SimpleNamespace:
        build_cmds.append(list(cmd))
        state["rebuilt"] = True
        return SimpleNamespace(returncode=0, stdout="[BUILD OK]\n", stderr="")

    monkeypatch.setattr(bth, "probe_ngcs_native_binary", _fake_probe)
    monkeypatch.setattr(bth.subprocess, "run", _fake_run)

    res = bth.heal_ngcs_native_engine(tmp_path, auto_build=True, probe_binary=True)
    assert res["present"] is True
    assert res["ready"] is True
    assert len(build_cmds) == 1
    assert "--force" in build_cmds[0]


def test_build_ngcs_native_resolve_output_spec_win_fallback() -> None:
    from scripts import build_ngcs_native as bnn

    assert bnn._resolve_output_spec(is_windows=True, native_win=False, use_wsl=True, no_static=False) == (
        False,
        "",
        False,
        "lin",
    )
    assert bnn._resolve_output_spec(is_windows=True, native_win=False, use_wsl=False, no_static=False) == (
        True,
        ".exe",
        True,
        "win",
    )
    assert bnn._resolve_output_spec(is_windows=True, native_win=True, use_wsl=False, no_static=True) == (
        True,
        ".exe",
        False,
        "win",
    )
    assert bnn._resolve_output_spec(is_windows=False, native_win=False, use_wsl=False, no_static=False) == (
        False,
        "",
        False,
        "lin",
    )


def test_pipeline_sr_ensure_native_engine_ready_caches_verified_signature(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.assembly.ngcs import pipeline_sr

    fake_bin = tmp_path / "ngcs_cxx_engine"
    fake_bin.write_bytes(b"\x7fELF")
    calls: List[bool] = []

    def _fake_heal(_root: Path, *, auto_build: bool = True, timeout: int = 180, probe_binary: bool = False) -> Dict[str, object]:
        _ = (auto_build, timeout)
        calls.append(probe_binary)
        return {"present": True, "ready": True, "binary_path": str(fake_bin), "actions": ["rebuilt"], "warnings": []}

    logs: List[str] = []
    monkeypatch.delenv("NGCS_NATIVE_BIN", raising=False)
    monkeypatch.delenv("NGCS_DISABLE_AUTO_REBUILD", raising=False)
    monkeypatch.setattr(pipeline_sr, "_NATIVE_ENGINE_VERIFIED_SIG", None)
    monkeypatch.setattr(bth, "heal_ngcs_native_engine", _fake_heal)

    pipeline_sr._ensure_native_engine_ready(logs.append)
    pipeline_sr._ensure_native_engine_ready(logs.append)
    assert calls == [True]
    assert any("rebuilt" in msg for msg in logs)


def test_git_updater_pull_heals_ngcs_without_blocking(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.backend.utils import git_updater

    called: List[bool] = []

    def _fake_run_git(args: List[str], **_kwargs: object) -> SimpleNamespace:
        if args[:2] == ["pull", "--rebase"]:
            return SimpleNamespace(returncode=0, stdout="Already up to date.", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def _boom(_root: Path, *, auto_build: bool = True, timeout: int = 180, probe_binary: bool = False) -> Dict[str, object]:
        _ = (auto_build, timeout)
        called.append(probe_binary)
        raise RuntimeError("simulated compiler failure")

    monkeypatch.setattr(git_updater, "find_git_executable", lambda: "git")
    monkeypatch.setattr(git_updater, "run_git_cmd", _fake_run_git)
    monkeypatch.setattr(
        git_updater,
        "get_git_info",
        lambda _root=None: {
            "is_git_repo": True,
            "branch": "master",
            "commit_hash": "abc1234",
            "has_uncommitted_changes": False,
            "has_conflicts": False,
            "conflict_files": [],
            "in_progress_op": None,
        },
    )
    monkeypatch.setattr(bth, "heal_ngcs_native_engine", _boom)

    resp = git_updater.pull_remote_update(project_root=tmp_path)
    assert resp["success"] is True
    assert called == [True]
    assert any("自动同步 C++20 核心异常" in ln for ln in resp["logs"])


def test_electron_builder_filters_ngcs_runtime_artifacts() -> None:
    cfg_path = Path(__file__).resolve().parent.parent / "electron-shell" / "electron-builder.config.js"
    text = cfg_path.read_text(encoding="utf-8")
    assert "tools/runtime/ngcs" in text
    assert "filter:" in text
    assert "'ngcs_cxx_engine'" in text
    assert "'ngcs_cxx_engine.exe'" in text
    assert "'ngcs_cxx_engine.meta.json'" in text
    assert "test_unitig_engine" not in text

