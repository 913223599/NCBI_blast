# -*- coding: utf-8 -*-
"""
运行时自检自愈回归测试：
1. WSL 发行版探测过滤帮助文本与非 0 退出码；
2. TaxonomyProvider 在 vendor/ete4 ABI 不兼容时降级且单次日志去重；
3. RUN_DEV_ELECTRON.bat 校验并重建与 PYTHON_EXE ABI 不匹配的 .venv。
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

pytestmark = pytest.mark.offline


def test_wsl_capability_probe_rejects_help_text_and_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.utils import bio_tools_healer as bth

    help_text_zh = (
        "版权所有(c) Microsoft Corporation。保留所有权利。\r\n"
        "用法: wsl.exe [Argument]\r\n"
        "选项:\r\n"
        "    --install <Options>\r\n"
        "        安装适用于 Linux 的 Windows 子系统功能。\r\n"
        "    --list, -l [Options]\r\n"
    ).encode("utf-16-le")

    def _fake_which(cmd: str) -> str | None:
        return "C:\\Windows\\System32\\wsl.exe" if cmd == "wsl" else None

    calls: List[List[str]] = []

    def _fake_run_help(cmd: List[str], **_kwargs: Any) -> SimpleNamespace:
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout=help_text_zh)

    monkeypatch.setattr(bth.shutil, "which", _fake_which)
    monkeypatch.setattr(bth.subprocess, "run", _fake_run_help)
    cap_err = bth.inspect_wsl_and_gpu_capabilities()
    assert cap_err["wsl_available"] is False
    assert cap_err["wsl_distros"] == []
    assert len(calls) == 1

    # 即使 returncode=0，帮助文本残留也不应被识别为发行版名称
    monkeypatch.setattr(
        bth.subprocess,
        "run",
        lambda cmd, **_kw: SimpleNamespace(returncode=0, stdout=help_text_zh),
    )
    cap_rc0_help = bth.inspect_wsl_and_gpu_capabilities()
    assert cap_rc0_help["wsl_available"] is False
    assert cap_rc0_help["wsl_distros"] == []

    # 真实已安装发行版返回 0 且仅包含 Ubuntu
    def _fake_run_ubuntu(cmd: List[str], **_kwargs: Any) -> SimpleNamespace:
        if cmd[:3] == ["wsl", "-l", "-q"]:
            return SimpleNamespace(returncode=0, stdout="Ubuntu\r\n".encode("utf-16-le"))
        return SimpleNamespace(returncode=0, stdout="mafft=1\nfastp=0\n")

    monkeypatch.setattr(bth.subprocess, "run", _fake_run_ubuntu)
    cap_ok = bth.inspect_wsl_and_gpu_capabilities()
    assert cap_ok["wsl_available"] is True
    assert cap_ok["wsl_distros"] == ["Ubuntu"]
    assert cap_ok["wsl_tools"].get("mafft") is True


def test_taxonomy_provider_logs_once_when_ete4_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from src.utils.taxonomy_provider import TaxonomyProvider

    # 创建隔离实例（绕过全局单例状态）
    inst = object.__new__(TaxonomyProvider)
    import threading

    inst._local = threading.local()
    inst._is_building = False
    inst._build_progress = ""
    inst._status_code = "idle"
    inst._cancel_event = threading.Event()
    inst._ete4_unavailable_reason = None

    db_file = tmp_path / "taxa.sqlite"
    db_file.write_bytes(b"sqlite")
    monkeypatch.setattr(TaxonomyProvider, "db_path", property(lambda _self: str(db_file)))

    def _raise_abi() -> None:
        raise RuntimeError(
            "vendor/ete4 缺少当前解释器 (cp314) 可加载的预编译扩展，分类学/进化树功能不可用"
        )

    monkeypatch.setattr(inst, "_ensure_ete4_path", _raise_abi)

    with caplog.at_level(logging.WARNING, logger="src.utils.taxonomy_provider"):
        for sp in ("Aeromonas", "Aeromonas veronii", "Citrobacter", "Klebsiella"):
            assert inst.get_lineage_details(sp) == []

    warn_or_err = [
        rec for rec in caplog.records if rec.levelno >= logging.WARNING
    ]
    assert len(warn_or_err) == 1
    assert "cp314" in warn_or_err[0].message


def test_run_dev_electron_bat_recreates_incompatible_py314_venv() -> None:
    bat_path = Path(__file__).resolve().parents[1] / "RUN_DEV_ELECTRON.bat"
    text = bat_path.read_text(encoding="utf-8")
    assert "3, 14" in text or "sys.version_info < (3, 14)" in text
    assert "rmdir /s /q .venv" in text


def test_bio_tools_healer_uses_create_no_window_flag_when_available() -> None:
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        healer_path = Path(__file__).resolve().parents[1] / "src" / "utils" / "bio_tools_healer.py"
        text = healer_path.read_text(encoding="utf-8")
        assert "CREATE_NO_WINDOW" in text


def test_optional_dependencies_install_retries_per_package_when_batch_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.utils import verify_and_install_deps as vid
    from src.utils import headless_browser_manager as hb_mgr

    (tmp_path / "src" / "utils").mkdir(parents=True)
    req_file = tmp_path / "requirements.txt"
    req_file.write_text("fastapi\n", encoding="utf-8")
    opt_file = tmp_path / "requirements-optional.txt"
    opt_file.write_text("edlib\ntorch\nscikit-learn\n", encoding="utf-8")

    monkeypatch.setattr(vid.Path, "resolve", lambda self: tmp_path / "src" / "utils" / "verify_and_install_deps.py")
    monkeypatch.setattr(vid, "heal_directories", lambda _root: None)
    monkeypatch.setattr(vid, "heal_configurations", lambda _root: None)
    monkeypatch.setattr(vid, "heal_auxiliary_binaries", lambda _root: None)
    monkeypatch.setattr(vid, "detect_blast_installation", lambda _root: None)
    monkeypatch.setattr(vid, "configure_pip_mirror", lambda: None)
    monkeypatch.setattr(vid, "read_requirement_specs", lambda p: ["edlib", "torch", "scikit-learn"] if "optional" in str(p) else ["fastapi"])
    monkeypatch.setattr(vid, "check_missing_modules", lambda mapping: [] if "fastapi" in mapping else ["edlib", "torch"])
    monkeypatch.setattr(hb_mgr, "repair_headless_browser", lambda **kw: {"ready": True, "mode": "playwright_chromium"})

    install_kwargs: List[dict[str, Any]] = []

    def _fake_install(root: Path, specs: list, label: str, **kwargs: Any) -> list:
        del root, specs, label
        install_kwargs.append(dict(kwargs))
        return ["edlib"]

    monkeypatch.setattr(vid, "install_packages", _fake_install)
    rc = vid.main([])
    assert rc == 0
    assert len(install_kwargs) == 1
    assert install_kwargs[0].get("retry_each") is True

