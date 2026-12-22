# -*- coding: utf-8 -*-
"""验证启动检查、DependencyManager 与 setup_assembly_env.sh 对 CheckV 工具链的完整检测与提示。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import List

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKV_CHAIN = ("checkv", "prodigal-gv", "hmmsearch", "diamond")


def test_inspect_wsl_probes_full_checkv_toolchain(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.utils import bio_tools_healer as bth

    probed_cmds: List[str] = []

    def _fake_run(cmd: List[str], **_kwargs: object) -> SimpleNamespace:
        if cmd[:3] == ["wsl", "-l", "-q"]:
            return SimpleNamespace(returncode=0, stdout="Ubuntu\n".encode("utf-16-le"), stderr=b"")
        shell_cmd = cmd[-1]
        probed_cmds.append(shell_cmd)
        lines = [f"{name}=1" for name in (*CHECKV_CHAIN, "mafft", "fastp")]
        return SimpleNamespace(returncode=0, stdout="\n".join(lines) + "\n", stderr="")

    monkeypatch.setattr(bth.shutil, "which", lambda name: "C:/Windows/System32/wsl.exe" if name == "wsl" else None)
    monkeypatch.setattr(bth.subprocess, "run", _fake_run)

    cap = bth.inspect_wsl_and_gpu_capabilities()
    assert cap["wsl_available"] is True
    assert len(probed_cmds) == 1
    for tool in CHECKV_CHAIN:
        assert f"which {tool}" in probed_cmds[0]
        assert cap["wsl_tools"].get(tool) is True


def test_format_wsl_capability_notices_reports_missing_tools_and_checkv_impact() -> None:
    from src.utils.bio_tools_healer import format_wsl_capability_notices

    # 全部就绪时无提示
    assert format_wsl_capability_notices({t: True for t in (*CHECKV_CHAIN, "fastp")}) == []

    # 缺失 CheckV 工具链子集时明确列出缺失项、影响与补齐命令
    notices = format_wsl_capability_notices(
        {
            "fastp": True,
            "hmmsearch": True,
            "checkv": False,
            "prodigal-gv": False,
            "diamond": False,
        }
    )
    joined = "\n".join(notices)
    assert "checkv" in joined
    assert "prodigal-gv" in joined
    assert "diamond" in joined
    assert "setup_assembly_env.sh" in joined
    assert "CheckV" in joined

    # 仅缺非 CheckV 工具时不误报 CheckV 质控跳过
    other_notices = format_wsl_capability_notices({t: True for t in CHECKV_CHAIN} | {"racon": False})
    other_joined = "\n".join(other_notices)
    assert "racon" in other_joined
    assert "CheckV" not in other_joined


def test_dependency_manager_and_setup_script_cover_checkv_toolchain() -> None:
    from src.assembly.env.dependency_manager import DependencyManager

    dm = DependencyManager()
    for tool in CHECKV_CHAIN:
        assert tool in dm.tools

    setup_sh = REPO_ROOT / "scripts" / "setup_assembly_env.sh"
    raw = setup_sh.read_bytes()
    assert b"\r\n" not in raw, "setup_assembly_env.sh 必须保持 LF 行尾"
    text = raw.decode("utf-8")
    assert "diamond-aligner" in text
    assert "prodigal-gv" in text
    tools_line = next(
        (line for line in text.splitlines() if line.startswith("TOOLS=(")),
        "",
    )
    assert tools_line
    for tool in CHECKV_CHAIN:
        assert tool in tools_line
