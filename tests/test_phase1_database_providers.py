# -*- coding: utf-8 -*-
"""
Phase 1 W1.4 生物数据库管理器补齐与 fetch_phagescope.py 安全重构离线单元测试。
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch

import pytest

from src.workbench.models.tool_config import ToolConfig

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EMOJI_PATTERN = re.compile(
    r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E0-\U0001F1FF]"
)


def _patch_db_roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db_root = tmp_path / "database"
    legacy_root = db_root / "database"
    db_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ToolConfig, "DATABASE_ROOT", db_root)
    monkeypatch.setattr(ToolConfig, "LEGACY_DATABASE_ROOT", legacy_root)
    return db_root


def test_create_database_provider_routes_new_databases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backend.utils.bio_db.providers import (
        CheckVDatabase,
        InpharedDatabase,
        IctvVmrDatabase,
        PtfPfamDatabase,
        create_database_provider,
    )

    _patch_db_roots(monkeypatch, tmp_path)

    inphared = create_database_provider(
        "inphared",
        {"name": "INPHARED", "url": "local_script_only", "local_folder": "inphared"},
    )
    checkv = create_database_provider(
        "checkv",
        {"name": "CheckV DB", "url": "local_script_only", "local_folder": "checkv_db"},
    )
    ictv_vmr = create_database_provider(
        "ictv_vmr",
        {"name": "ICTV VMR", "url": "local_script_only", "local_folder": "ictv_vmr"},
    )
    ptf_pfam = create_database_provider(
        "ptf_pfam",
        {"name": "PTF Pfam", "url": "local_script_only", "local_folder": "phage_tail_finder"},
    )

    assert isinstance(inphared, InpharedDatabase)
    assert isinstance(checkv, CheckVDatabase)
    assert isinstance(ictv_vmr, IctvVmrDatabase)
    assert isinstance(ptf_pfam, PtfPfamDatabase)


def test_inphared_database_detects_pharokka_and_standalone_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backend.utils.bio_db.providers import BioDatabase, InpharedDatabase

    db_root = _patch_db_roots(monkeypatch, tmp_path)
    BioDatabase.clear_dir_info_cache()

    provider = InpharedDatabase(
        "inphared",
        {
            "name": "INPHARED",
            "url": "local_script_only",
            "version": "Unknown",
            "local_folder": "inphared",
            "category": "噬菌体注释与分析",
        },
    )
    assert provider.get_status()["installed"] is False

    # 1. 仅存在于 pharokka_db 目录中时应自动探测并解析版本 "9Aug2025"
    pharokka_dir = db_root / "pharokka_db"
    pharokka_dir.mkdir(parents=True, exist_ok=True)
    (pharokka_dir / "9Aug2025_data.tsv").write_text("acc\tdesc\n", encoding="utf-8")
    (pharokka_dir / "9Aug2025_genomes.fa.msh").write_bytes(b"mash-stub")

    status_pharokka = provider.get_status()
    assert status_pharokka["installed"] is True
    assert status_pharokka["version"] == "9Aug2025"
    assert Path(status_pharokka["path"]) == pharokka_dir

    # 2. 独立 inphared 目录存在配对文件时优先命中独立目录
    standalone_dir = db_root / "inphared"
    standalone_dir.mkdir(parents=True, exist_ok=True)
    (standalone_dir / "9Aug2025_data.tsv").write_text("acc\tdesc\n", encoding="utf-8")
    (standalone_dir / "9Aug2025_genomes.fa.msh").write_bytes(b"mash-stub")

    status_standalone = provider.get_status()
    assert status_standalone["installed"] is True
    assert status_standalone["version"] == "9Aug2025"
    assert Path(status_standalone["path"]) == standalone_dir

    # 3. local_script_only 模式调用 update_database 应给出明确中文指导
    ok = asyncio.run(provider.update_database())
    assert ok is False
    assert provider.last_error
    assert "local_script_only" in provider.last_error or "手动" in provider.last_error


def test_checkv_database_status_and_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backend.utils.bio_db.providers import BioDatabase, CheckVDatabase

    db_root = _patch_db_roots(monkeypatch, tmp_path)
    monkeypatch.delenv("CHECKV_DB", raising=False)
    BioDatabase.clear_dir_info_cache()

    provider = CheckVDatabase(
        "checkv",
        {
            "name": "CheckV DB",
            "url": "local_script_only",
            "version": "v1.5",
            "local_folder": "checkv_db",
        },
    )
    assert provider.get_status()["installed"] is False

    hmm_dir = db_root / "checkv_db" / "checkv-db-v1.5" / "hmm_db"
    hmm_dir.mkdir(parents=True, exist_ok=True)
    (hmm_dir / "checkv_hmms.tsv").write_text("hmm\n", encoding="utf-8")

    status = provider.get_status()
    assert status["installed"] is True
    assert Path(status["path"]).name == "checkv-db-v1.5"

    # 未配置远程 URL 时应返回 False 并写入明确指导
    assert asyncio.run(provider.update_database()) is False
    assert provider.last_error

    # 配置远程 URL 时应调用 _download_and_extract_tar 安全拉取解压
    remote_provider = CheckVDatabase(
        "checkv",
        {
            "name": "CheckV DB",
            "url": "https://example.org/checkv-db-v1.5.tar.gz",
            "version": "v1.5",
            "local_folder": "checkv_db",
        },
    )
    with (
        patch.object(
            remote_provider,
            "_download_and_extract_tar",
            new=AsyncMock(return_value=db_root / "checkv_db" / "checkv_db.tar.gz"),
        ) as mock_dl,
        patch.object(remote_provider, "_update_registry_version"),
    ):
        assert asyncio.run(remote_provider.update_database()) is True
        mock_dl.assert_awaited_once()


def test_ptf_pfam_database_status_and_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backend.utils.bio_db.providers import BioDatabase, PtfPfamDatabase

    db_root = _patch_db_roots(monkeypatch, tmp_path)
    BioDatabase.clear_dir_info_cache()

    provider = PtfPfamDatabase(
        "ptf_pfam",
        {
            "name": "PTF Pfam",
            "url": "local_script_only",
            "version": "v1.0",
            "local_folder": "phage_tail_finder",
        },
    )
    assert provider.get_status()["installed"] is False

    ptf_file = db_root / "phage_tail_finder" / "ptf_pfams.h3m"
    ptf_file.parent.mkdir(parents=True, exist_ok=True)
    ptf_file.write_bytes(b"hmm-binary")

    status = provider.get_status()
    assert status["installed"] is True
    assert Path(status["path"]) == db_root / "phage_tail_finder"

    fake_script = tmp_path / "scripts" / "build_ptf_pfam_db.py"
    fake_script.parent.mkdir(parents=True, exist_ok=True)
    fake_script.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(ToolConfig, "PROJECT_ROOT", tmp_path)

    with (
        patch(
            "src.backend.utils.bio_db.providers.run_subprocess_with_progress",
            new=AsyncMock(return_value=(0, "EXTRACTED=10/10")),
        ) as mock_run,
        patch.object(provider, "_update_registry_version"),
    ):
        assert asyncio.run(provider.update_database()) is True
        assert mock_run.await_args is not None
        cmd = mock_run.await_args.args[0]
        assert cmd[0] == sys.executable
        assert Path(cmd[1]) == fake_script


def test_ictv_vmr_database_status_and_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backend.utils.bio_db.providers import BioDatabase, IctvVmrDatabase

    db_root = _patch_db_roots(monkeypatch, tmp_path)
    BioDatabase.clear_dir_info_cache()

    provider = IctvVmrDatabase(
        "ictv_vmr",
        {
            "name": "ICTV VMR",
            "url": "local_script_only",
            "version": "MSL39",
            "local_folder": "ictv_vmr",
        },
    )
    assert provider.get_status()["installed"] is False

    vmr_dir = db_root / "ictv_vmr"
    xlsx_path = vmr_dir / "VMR_MSL39.xlsx"
    xlsx_path.write_bytes(b"xlsx-stub")
    assert provider.get_status()["installed"] is True

    xlsx_path.unlink()
    assert provider.get_status()["installed"] is False

    tsv_path = vmr_dir / "vmr.tsv"
    tsv_path.write_text("Taxon\tRealm\n", encoding="utf-8")
    assert provider.get_status()["installed"] is True

    monkeypatch.setattr(
        provider,
        "_download_remote_payload",
        AsyncMock(side_effect=RuntimeError("ICTV VMR 离线环境不可达 (local_script_only)")),
    )
    assert asyncio.run(provider.update_database()) is False
    assert provider.last_error
    assert "local_script_only" in provider.last_error or "ICTV" in provider.last_error


def test_cdd_pfam_database_builds_rps_index_with_makeprofiledb(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backend.utils.bio_db.providers import BioDatabase, CddPfamDatabase

    db_root = _patch_db_roots(monkeypatch, tmp_path)
    BioDatabase.clear_dir_info_cache()

    provider = CddPfamDatabase(
        "cdd_pfam",
        {
            "name": "NCBI CDD / Pfam-A",
            "url": "https://example.org/cdd.tar.gz",
            "version": "v3.21",
            "local_folder": "cdd_pfam",
        },
    )

    # 解压出 .smp 但缺失 .rps/.pal 时：get_status 应为未就绪，update_database 应触发 makeprofiledb
    async def _fake_extract(
        _urls: List[str],
        _archive_name: str,
        _progress_cb: Any,
        _cancel_event: Any,
        **_kwargs: Any,
    ) -> Path:
        cdd_dir = db_root / "cdd_pfam"
        (cdd_dir / "cd00001.smp").write_text("PssmWithParameters ::= {}\n", encoding="utf-8")
        (cdd_dir / "pfam00001.smp").write_text("PssmWithParameters ::= {}\n", encoding="utf-8")
        return cdd_dir / "cdd.tar.gz"

    assert provider.get_status()["installed"] is False

    with (
        patch.object(provider, "_download_and_extract_tar", side_effect=_fake_extract),
        patch(
            "src.backend.utils.bio_db.providers.resolve_makeprofiledb",
            return_value="mock_makeprofiledb",
        ) as mock_resolve,
        patch(
            "src.backend.utils.bio_db.providers.run_subprocess_with_progress",
            new=AsyncMock(return_value=(0, "ok")),
        ) as mock_run,
        patch.object(provider, "_update_registry_version"),
    ):
        ok = asyncio.run(provider.update_database())

    assert ok is True
    pn_file = db_root / "cdd_pfam" / "cdd_pfam.pn"
    assert pn_file.is_file()
    pn_lines = [line.strip() for line in pn_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert pn_lines == ["cd00001.smp", "pfam00001.smp"]
    mock_resolve.assert_called_once()
    assert mock_run.await_args is not None
    cmd_args = mock_run.await_args.args[0]
    assert cmd_args[0] == "mock_makeprofiledb"
    assert "-in" in cmd_args and "cdd_pfam.pn" in cmd_args
    assert "-out" in cmd_args and "cdd_pfam" in cmd_args
    assert "-dbtype" in cmd_args and "rps" in cmd_args

    # 当 makeprofiledb 返回非零状态码时，应捕获异常并返回 False，同时写入 last_error
    with (
        patch.object(provider, "_download_and_extract_tar", side_effect=_fake_extract),
        patch("src.backend.utils.bio_db.providers.resolve_makeprofiledb", return_value="mock_makeprofiledb"),
        patch(
            "src.backend.utils.bio_db.providers.run_subprocess_with_progress",
            new=AsyncMock(return_value=(2, "makeprofiledb fatal error")),
        ),
    ):
        ok_fail = asyncio.run(provider.update_database())

    assert ok_fail is False
    assert provider.last_error and "makeprofiledb" in provider.last_error

    # 若生成 .rps 索引，则 get_status 应返回 installed=True
    (db_root / "cdd_pfam" / "cdd_pfam.00.rps").write_bytes(b"rps-index")
    assert provider.get_status()["installed"] is True


def test_resolve_makeprofiledb_resolution(tmp_path: Path) -> None:
    from src.backend.utils.bio_db.subprocess_runner import resolve_makeprofiledb

    fake_bin = tmp_path / "makeprofiledb.exe"
    fake_bin.write_text("stub", encoding="utf-8")

    with patch.object(ToolConfig, "resolve_bio_tool", return_value=fake_bin) as mock_tool:
        resolved = resolve_makeprofiledb()
        mock_tool.assert_called_once_with("makeprofiledb")
        assert Path(resolved).exists()
        assert Path(resolved).resolve() == fake_bin.resolve()

    with (
        patch.object(ToolConfig, "resolve_bio_tool", return_value=None),
        patch("src.backend.utils.bio_db.subprocess_runner.shutil.which", return_value=str(fake_bin)),
    ):
        resolved_which = resolve_makeprofiledb()
        assert Path(resolved_which).exists()
        assert Path(resolved_which).resolve() == fake_bin.resolve()

    with (
        patch.object(ToolConfig, "resolve_bio_tool", return_value=None),
        patch("src.backend.utils.bio_db.subprocess_runner.shutil.which", return_value=None),
    ):
        assert resolve_makeprofiledb() == "makeprofiledb"


def test_default_registry_and_bio_db_manager_exports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backend.utils import bio_db_manager as bdm
    from src.core.bio_db_markers import DEFAULT_DATABASE_REGISTRY

    for key in ("inphared", "checkv", "ictv_vmr", "ptf_pfam"):
        assert key in DEFAULT_DATABASE_REGISTRY, f"DEFAULT_DATABASE_REGISTRY 缺少条目: {key}"
        entry = DEFAULT_DATABASE_REGISTRY[key]
        assert entry.get("name")
        assert entry.get("local_folder")
        assert entry.get("category")
        assert not EMOJI_PATTERN.search(json.dumps(entry, ensure_ascii=False))

    # 即使在无本地 database/registry.json 的干净克隆环境中，也应能读取全部默认库条目
    _patch_db_roots(monkeypatch, tmp_path / "empty_checkout")
    merged = ToolConfig.get_remote_registry()
    for key in ("inphared", "checkv", "ictv_vmr", "ptf_pfam", "pharokka", "defense_finder"):
        assert key in merged

    for cls_name in ("InpharedDatabase", "CheckVDatabase", "IctvVmrDatabase", "PtfPfamDatabase"):
        assert hasattr(bdm, cls_name), f"bio_db_manager 未导出 {cls_name}"
        assert cls_name in bdm.__all__


def test_registry_json_valid_utf8_and_has_new_entries() -> None:
    registry_path = PROJECT_ROOT / "database" / "registry.json"
    if not registry_path.is_file():
        pytest.skip("database/registry.json 为 .gitignore 忽略目录，在干净 CI 环境跳过本地文件直读检查")
    raw = registry_path.read_text(encoding="utf-8")
    assert not EMOJI_PATTERN.search(raw), "database/registry.json 中不得包含 Emoji"

    payload: Dict[str, Any] = json.loads(raw)
    remotes = payload.get("remotes", {})
    for key in ("inphared", "checkv", "ictv_vmr", "ptf_pfam"):
        assert key in remotes, f"registry.json 缺少条目: {key}"
        entry = remotes[key]
        assert entry.get("name")
        assert entry.get("local_folder")
        assert entry.get("category")
        assert "url" in entry


def test_fetch_phagescope_ast_safety_and_no_emoji() -> None:
    script_path = PROJECT_ROOT / "database" / "fetch_phagescope.py"
    if not script_path.is_file():
        pytest.skip("database/fetch_phagescope.py 位于 .gitignore 忽略目录，在干净 CI 环境跳过")
    source = script_path.read_text(encoding="utf-8")
    assert not EMOJI_PATTERN.search(source), "database/fetch_phagescope.py 中不得包含 Emoji"

    tree = ast.parse(source)
    violations: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "create_subprocess_shell":
                violations.append(f"line {node.lineno}: create_subprocess_shell")
            elif isinstance(func, ast.Name) and func.id == "create_subprocess_shell":
                violations.append(f"line {node.lineno}: create_subprocess_shell")
            for kw in node.keywords:
                if kw.arg in {"shell", "is_shell"} and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    violations.append(f"line {node.lineno}: {kw.arg}=True")

    assert not violations, "fetch_phagescope.py 存在不安全 shell 调用:\n" + "\n".join(violations)


def test_fetch_phagescope_url_guard_and_exec_command(tmp_path: Path) -> None:
    import importlib

    script_path = PROJECT_ROOT / "database" / "fetch_phagescope.py"
    if not script_path.is_file():
        pytest.skip("database/fetch_phagescope.py 位于 .gitignore 忽略目录，在干净 CI 环境跳过")
    import database.fetch_phagescope as fp

    importlib.reload(fp)
    updater = fp.PhageScopeUpdater()

    with pytest.raises(ValueError, match="不允许的 URL 协议"):
        updater.download_file("file:///etc/passwd", tmp_path / "out.gz")

    fake_bin = tmp_path / "makeblastdb.exe"
    fake_bin.write_text("stub", encoding="utf-8")
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    fake_faa = tmp_path / "phagescope_all.faa"
    fake_faa.write_text(">P1\nMKLLVAGSTAL\n", encoding="utf-8")
    with patch.object(ToolConfig, "resolve_bio_tool", return_value=fake_bin):
        cmd, cwd = updater._build_makeblastdb_command(staging_dir, in_fasta=fake_faa)
        assert Path(cmd[0]).resolve() == fake_bin.resolve()
        assert "-dbtype" in cmd and "prot" in cmd
        assert cwd is not None

    with (
        patch.object(ToolConfig, "resolve_bio_tool", return_value=None),
        patch.object(fp.WSLManager, "is_available", return_value=True),
        patch.object(fp.WSLManager, "get_best_distro", return_value="Debian"),
        patch.object(fp.WSLManager, "ensure_project_link"),
    ):
        cmd_wsl, cwd_wsl = updater._build_makeblastdb_command(staging_dir, in_fasta=fake_faa)
        assert cmd_wsl[:4] == ["wsl", "-d", "Debian", "makeblastdb"]
        assert cwd_wsl is None

    fake_proc = AsyncMock()
    fake_proc.communicate = AsyncMock(return_value=(b"", b""))
    fake_proc.returncode = 0

    async def _fake_exec(*cmd: str, cwd: str | None = None, **kwargs: Any) -> AsyncMock:
        if cwd:
            Path(cwd, f"{updater.db_name}.pin").write_bytes(b"idx")
        return fake_proc

    updater.db_dir = tmp_path / "db"
    updater.db_dir.mkdir(parents=True, exist_ok=True)
    updater.target_fasta = fake_faa
    with (
        patch.object(ToolConfig, "resolve_bio_tool", return_value=fake_bin),
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec) as mock_exec,
    ):
        assert asyncio.run(updater.build_blastdb()) is True
        mock_exec.assert_called_once()
        assert (updater.db_dir / f"{updater.db_name}.pin").is_file()

