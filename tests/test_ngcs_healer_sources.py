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
