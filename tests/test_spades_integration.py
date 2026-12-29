# -*- coding: utf-8 -*-
"""
SPAdes v4.3.0 规范整合与跟踪升级离线单元测试。

覆盖范围：
1. SpadesRuntimeManager: 版本号解析与 SemVer 比较、平台资产选择、安全下载与 tar 原子安装、路径穿越拦截；
2. SpadesRunner: 命令参数构建、模式与互斥守卫、--frugal 版本门控、v4.3.0 退出码诊断、进度解析与产物规范化；
3. AssemblerStep 引擎路由：params.engine == "spades" 调度、纯长读拦截；
4. Settings / Assembly 后端接口：SPAdes 状态/检查/进度与拼接引擎列表契约。
"""
from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any, Dict
from unittest.mock import AsyncMock, patch

import pytest

pytestmark = pytest.mark.offline


def _make_fake_spades_tar(tar_path: Path, version: str = "4.3.0", *, evil_member: bool = False) -> Path:
    root_name = f"SPAdes-{version}-Linux"
    with tarfile.open(tar_path, "w:gz") as tf:
        if evil_member:
            info = tarfile.TarInfo("../evil.txt")
            data = b"pwn"
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
            return tar_path

        script_bytes = f"#!/usr/bin/env python3\nprint('SPAdes genome assembler v{version}')\n".encode("utf-8")
        info = tarfile.TarInfo(f"{root_name}/bin/spades.py")
        info.size = len(script_bytes)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(script_bytes))

        core_bytes = b"\x7fELFmock-spades-core"
        core_info = tarfile.TarInfo(f"{root_name}/bin/spades-core")
        core_info.size = len(core_bytes)
        core_info.mode = 0o755
        tf.addfile(core_info, io.BytesIO(core_bytes))
    return tar_path


def test_parse_version_and_semver_comparison() -> None:
    from src.assembly.spades.manager import compare_versions, parse_spades_version_text

    assert parse_spades_version_text("SPAdes genome assembler v4.3.0") == "4.3.0"
    assert parse_spades_version_text("SPAdes v3.99.9 [build 2024]") == "3.99.9"
    assert parse_spades_version_text("v4.3.1-beta1") == "4.3.1"
    assert parse_spades_version_text("no version here") == ""

    assert compare_versions("4.3.0", "3.99.9") > 0
    assert compare_versions("4.3.0", "4.3.0") == 0
    assert compare_versions("4.2.0", "4.3.0") < 0
    assert compare_versions("4.10.0", "4.3.0") > 0


def test_select_release_asset_by_platform() -> None:
    from src.assembly.spades.manager import select_spades_release_asset

    assets = [
        {"name": "SPAdes-4.3.0-Darwin-arm64.tar.gz", "size": 63_000_000, "browser_download_url": "https://example.org/darwin-arm64.tar.gz"},
        {"name": "SPAdes-4.3.0-Darwin-x86_64.tar.gz", "size": 65_000_000, "browser_download_url": "https://example.org/darwin-x64.tar.gz"},
        {"name": "SPAdes-4.3.0-Linux.tar.gz", "size": 187_000_000, "browser_download_url": "https://example.org/linux.tar.gz"},
        {"name": "SPAdes-4.3.0.tar.gz", "size": 17_000_000, "browser_download_url": "https://example.org/src.tar.gz"},
    ]

    win_asset = select_spades_release_asset(assets, system_name="Windows", machine="AMD64")
    assert win_asset is not None and win_asset["name"] == "SPAdes-4.3.0-Linux.tar.gz"

    lin_asset = select_spades_release_asset(assets, system_name="Linux", machine="x86_64")
    assert lin_asset is not None and lin_asset["name"] == "SPAdes-4.3.0-Linux.tar.gz"

    mac_arm = select_spades_release_asset(assets, system_name="Darwin", machine="arm64")
    assert mac_arm is not None and mac_arm["name"] == "SPAdes-4.3.0-Darwin-arm64.tar.gz"

    mac_x64 = select_spades_release_asset(assets, system_name="Darwin", machine="x86_64")
    assert mac_x64 is not None and mac_x64["name"] == "SPAdes-4.3.0-Darwin-x86_64.tar.gz"


def test_runtime_manager_install_and_resolve_managed_binary(tmp_path: Path) -> None:
    from src.assembly.spades.manager import SpadesRuntimeManager

    fake_tar = _make_fake_spades_tar(tmp_path / "SPAdes-4.3.0-Linux.tar.gz", version="4.3.0")
    mgr = SpadesRuntimeManager(project_root=tmp_path)

    release_payload = {
        "tag_name": "v4.3.0",
        "name": "SPAdes v4.3.0",
        "published_at": "2026-06-14T10:06:02Z",
        "html_url": "https://github.com/ablab/spades/releases/tag/v4.3.0",
        "body": "- New memory-saving frugal mode: --frugal;\n- Improved RAM consumption.",
        "assets": [
            {
                "name": "SPAdes-4.3.0-Linux.tar.gz",
                "size": fake_tar.stat().st_size,
                "browser_download_url": "https://github.com/ablab/spades/releases/download/v4.3.0/SPAdes-4.3.0-Linux.tar.gz",
            }
        ],
    }

    def _fake_download(url: str, dest: Path, progress_cb: Any = None) -> Path:
        assert url.startswith("https://github.com/ablab/spades/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(fake_tar.read_bytes())
        if progress_cb:
            progress_cb(100.0, "下载完成")
        return dest

    with (
        patch.object(mgr, "_fetch_release_json", return_value=release_payload),
        patch.object(mgr, "_resolve_bioconda_package", return_value=None),
        patch.object(mgr, "_download_archive", side_effect=_fake_download),
        patch.object(mgr, "_probe_executable_version", return_value=(True, "4.3.0", "")),
        patch.object(mgr, "_wsl_available", return_value=True),
        patch("platform.system", return_value="Windows"),
        patch("platform.machine", return_value="AMD64"),
    ):
        res = mgr.install_or_upgrade(target_version="4.3.0")
        assert res["success"] is True, res
        assert res["version"] == "4.3.0"
        assert (tmp_path / "tools" / "runtime" / "spades" / "metadata.json").is_file()

        status = mgr.get_status(probe_version=True)
        assert status["installed"] is True
        assert status["ready"] is True
        assert status["source"] == "managed"
        assert status["version"] == "4.3.0"
        assert status["supports_frugal"] is True


def test_runtime_manager_blocks_tar_slip_archive(tmp_path: Path) -> None:
    from src.assembly.spades.manager import SpadesRuntimeManager

    evil_tar = _make_fake_spades_tar(tmp_path / "evil.tar.gz", evil_member=True)
    mgr = SpadesRuntimeManager(project_root=tmp_path)
    release_payload = {
        "tag_name": "v4.3.0",
        "published_at": "2026-06-14T10:06:02Z",
        "html_url": "https://github.com/ablab/spades/releases/tag/v4.3.0",
        "assets": [
            {
                "name": "SPAdes-4.3.0-Linux.tar.gz",
                "size": evil_tar.stat().st_size,
                "browser_download_url": "https://github.com/ablab/spades/releases/download/v4.3.0/SPAdes-4.3.0-Linux.tar.gz",
            }
        ],
    }

    def _fake_evil_dl(_u: str, d: Path, progress_cb: Any = None) -> Path:
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_bytes(evil_tar.read_bytes())
        return d

    with (
        patch.object(mgr, "_fetch_release_json", return_value=release_payload),
        patch.object(mgr, "_resolve_bioconda_package", return_value=None),
        patch.object(mgr, "_download_archive", side_effect=_fake_evil_dl),
        patch.object(mgr, "_wsl_available", return_value=True),
        patch("platform.system", return_value="Windows"),
        patch("platform.machine", return_value="AMD64"),
    ):
        res = mgr.install_or_upgrade(target_version="4.3.0")
        assert res["success"] is False
        assert "路径穿越" in (res.get("error") or "") or "非法" in (res.get("error") or "")


def test_spades_command_builder_and_option_guards() -> None:
    from src.assembly.spades.runner import build_spades_command, diagnose_spades_exit_code, match_spades_progress

    cmd, warnings = build_spades_command(
        spades_cmd=["/ncbi_blast_link/tools/runtime/spades/releases/4.3.0/bin/spades.py"],
        r1_exec="/tmp/r1.fq.gz",
        r2_exec="/tmp/r2.fq.gz",
        lr_exec=None,
        out_dir_exec="/tmp/spades_out",
        tech="ILLUMINA",
        sample_type="BACTERIA",
        threads=12,
        params={
            "spades_mode": "isolate",
            "spades_frugal": True,
            "spades_k_list": "21,33,55,77",
            "spades_memory_gb": 24,
            "spades_cov_cutoff": "auto",
        },
        spades_version="4.3.0",
    )
    assert "--isolate" in cmd
    assert "--frugal" in cmd
    assert "-k" in cmd and "21,33,55,77" in cmd
    assert "-m" in cmd and "24" in cmd
    assert "--cov-cutoff" in cmd and "auto" in cmd
    assert not warnings

    # 旧版 SPAdes (<4.3.0) 自动忽略 --frugal 并给出提示
    cmd_old, warn_old = build_spades_command(
        spades_cmd=["/usr/bin/spades.py"],
        r1_exec="/tmp/r1.fq.gz",
        r2_exec="/tmp/r2.fq.gz",
        lr_exec=None,
        out_dir_exec="/tmp/spades_out",
        tech="ILLUMINA",
        sample_type="METAGENOME",
        threads=8,
        params={"spades_mode": "meta", "spades_frugal": True, "spades_cov_cutoff": "auto"},
        spades_version="3.99.9",
    )
    assert "--meta" in cmd_old
    assert "--frugal" not in cmd_old
    assert "--cov-cutoff" not in cmd_old
    assert len(warn_old) >= 1

    # 混合模式自动识别 PacBio / Nanopore 参数
    cmd_hyb, _ = build_spades_command(
        spades_cmd=["/bin/spades.py"],
        r1_exec="/tmp/r1.fq.gz",
        r2_exec="/tmp/r2.fq.gz",
        lr_exec="/tmp/sample_hifi.fq.gz",
        out_dir_exec="/tmp/spades_out",
        tech="HYBRID",
        sample_type="BACTERIA",
        threads=8,
        params={"spades_mode": "isolate", "spades_long_read_type": "auto"},
        spades_version="4.3.0",
    )
    assert "--pacbio" in cmd_hyb

    # 非法 k-mer 串应抛错拦截
    with pytest.raises(ValueError, match="K-mer"):
        build_spades_command(
            spades_cmd=["/bin/spades.py"],
            r1_exec="/tmp/r1.fq.gz",
            r2_exec="/tmp/r2.fq.gz",
            lr_exec=None,
            out_dir_exec="/tmp/spades_out",
            tech="ILLUMINA",
            sample_type="BACTERIA",
            threads=4,
            params={"spades_k_list": "21; rm -rf /"},
            spades_version="4.3.0",
        )

    # SPAdes v4.3.0 错误码诊断
    assert "内存" in diagnose_spades_exit_code(68) and "--frugal" in diagnose_spades_exit_code(68)
    assert "格式" in diagnose_spades_exit_code(64)
    assert "参数" in diagnose_spades_exit_code(67)

    # 进度规则单调推进（且参数汇总行 "Repeat resolution is enabled" 不应提前跳至 89%）
    assert match_spades_progress("  Repeat resolution is enabled") is None
    p_ec = match_spades_progress("===== Read error correction started.")
    p_k21 = match_spades_progress("===== K21 started.")
    p_k77 = match_spades_progress("===== K77 started.")
    p_done = match_spades_progress("======= SPAdes pipeline finished.")
    assert p_ec is not None and p_k21 is not None and p_k77 is not None and p_done is not None
    assert p_ec[0] < p_k21[0] < p_k77[0] < p_done[0]


def test_spades_output_normalization_writes_standard_manifest_and_fasta(tmp_path: Path) -> None:
    from src.assembly.spades.runner import finalize_spades_outputs

    spades_dir = tmp_path / "spades_raw"
    spades_dir.mkdir()
    seq_long = "ATGC" * 300  # 1200 bp
    seq_short = "ATGC" * 50  # 200 bp
    (spades_dir / "scaffolds.fasta").write_text(
        f">NODE_1_length_1200_cov_45.2500\n{seq_long}\n>NODE_2_length_200_cov_3.1000\n{seq_short}\n",
        encoding="utf-8",
    )
    (spades_dir / "contigs.fasta").write_text(
        f">NODE_1_length_1200_cov_45.2500\n{seq_long}\n",
        encoding="utf-8",
    )
    (spades_dir / "assembly_graph_with_scaffolds.gfa").write_text("H\tVN:Z:1.0\nS\t1\tATGC\n", encoding="utf-8")

    out_dir = tmp_path / "assembly_run"
    manifest = finalize_spades_outputs(
        spades_out_dir=spades_dir,
        target_out_dir=out_dir,
        min_contig_len=500,
        use_scaffolds=True,
        spades_version="4.3.0",
        spades_mode="isolate",
        spades_frugal=True,
        duration_seconds=12.5,
    )

    assert (out_dir / "assembly.fasta").is_file()
    assert (out_dir / "assembly.gfa").is_file()
    assert (out_dir / "assembly.scaffolds.fasta").is_file()
    assert (out_dir / "assembly.contigs.fasta").is_file()
    assert (out_dir / "assembly_manifest.json").is_file()

    assert manifest["engine"] == "SPAdes"
    assert manifest["assembler_engine"] == "spades"
    assert manifest["engine_version"] == "4.3.0"
    assert manifest["total_contigs"] == 1
    assert manifest["total_length_bp"] == 1200
    assert manifest["n50"] == 1200
    assert manifest["avg_depth"] == pytest.approx(45.2, abs=0.2)
    assert manifest["contigs"][0]["name"] == "NODE_1_length_1200_cov_45.2500"

    saved_manifest = json.loads((out_dir / "assembly_manifest.json").read_text(encoding="utf-8"))
    assert saved_manifest["engine_version"] == "4.3.0"


def test_assembler_step_routes_spades_and_blocks_pure_long_read(tmp_path: Path) -> None:
    import asyncio
    from src.assembly.core.base import PipelineContext
    from src.assembly.steps.assembler import AssemblerStep

    r1 = tmp_path / "sample_ont.fq"
    r1.write_text("@r1\n" + "A" * 2000 + "\n+\n" + "I" * 2000 + "\n", encoding="utf-8")

    ctx = PipelineContext(
        "task_spades_ont_invalid",
        tmp_path,
        {
            "tech": "NANOPORE",
            "sample_type": "BACTERIA",
            "params": {"engine": "spades", "spades_mode": "isolate"},
        },
    )
    ctx.update("r1", r1)

    step = AssemblerStep(ctx)
    ok = asyncio.run(step.execute())
    assert ok is False
    assert step.status == "failed"
    assert "SPAdes" in (step.last_error or "")
    assert "NGCS" in (step.last_error or "")


def test_assembler_step_routes_to_spades_runner_when_engine_is_spades(tmp_path: Path) -> None:
    import asyncio
    from src.assembly.core.base import PipelineContext
    from src.assembly.steps.assembler import AssemblerStep

    r1 = tmp_path / "sample_R1.fq"
    r2 = tmp_path / "sample_R2.fq"
    r1.write_text("@r1/1\n" + "A" * 150 + "\n+\n" + "I" * 150 + "\n", encoding="utf-8")
    r2.write_text("@r1/2\n" + "T" * 150 + "\n+\n" + "I" * 150 + "\n", encoding="utf-8")

    ctx = PipelineContext(
        "task_spades_pe",
        tmp_path,
        {
            "tech": "ILLUMINA",
            "sample_type": "BACTERIA",
            "params": {"engine": "spades", "spades_mode": "isolate", "spades_frugal": True, "enable_qc": False},
        },
    )
    ctx.update("r1", r1)
    ctx.update("r2", r2)
    step = AssemblerStep(ctx)

    async def _fake_run_spades(
        *,
        out_dir: Path,
        safe_work_dir: Path,
        **_kwargs: Any,
    ) -> tuple[bool, str, Dict[str, Any]]:
        out_dir.mkdir(parents=True, exist_ok=True)
        fasta = out_dir / "assembly.fasta"
        fasta.write_text(">NODE_1_length_1000_cov_30.0 length=1000 depth=30.0x gc=50.00% circular=false\n" + "ATGC" * 250 + "\n", encoding="utf-8")
        return True, "", {
            "total_length": 1000,
            "contigs": 1,
            "n50": 1000,
            "max_contig_length": 1000,
            "gc_percent": 50.0,
            "avg_depth": 30.0,
            "is_circular": False,
        }

    with patch("src.assembly.steps.assembler.run_spades_assembly", new=AsyncMock(side_effect=_fake_run_spades)) as mock_sp:
        ok = asyncio.run(step.execute())
        assert ok is True
        assert step.status == "completed"
        mock_sp.assert_awaited_once()
        assert ctx.get("assembly_fasta") is not None


def test_settings_and_assembly_routes_expose_spades_endpoints() -> None:
    from src.backend.routes.assembly import router as asm_router
    from src.backend.routes.settings import router as settings_router

    asm_paths = {getattr(r, "path", "") for r in asm_router.routes}
    settings_paths = {getattr(r, "path", "") for r in settings_router.routes}

    assert "/assembly/engines" in asm_paths
    assert "/api/settings/update/spades/status" in settings_paths
    assert "/api/settings/update/spades/check" in settings_paths
    assert "/api/settings/update/spades/upgrade" in settings_paths
    assert "/api/settings/update/spades/progress" in settings_paths
