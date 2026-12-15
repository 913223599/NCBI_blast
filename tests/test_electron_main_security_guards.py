# -*- coding: utf-8 -*-
"""Electron 主进程安全白名单、打包日志路径、CSP 与 Sidecar 进程树清理回归测试。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = PROJECT_ROOT / "electron-shell" / "main.js"
SECURITY_UTILS_JS = PROJECT_ROOT / "electron-shell" / "security_utils.js"


def _run_node_json(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.returncode == 0, f"Node 校验脚本失败: {proc.stderr}\n{proc.stdout}"
    return json.loads(proc.stdout.strip())


def test_electron_security_utils_read_and_open_path_guards(tmp_path: Path) -> None:
    assert SECURITY_UTILS_JS.exists(), "缺少 electron-shell/security_utils.js 安全校验辅助模块"

    sample_dir = tmp_path / "results"
    sample_dir.mkdir(parents=True, exist_ok=True)
    approved_file = tmp_path / "external_approved.fasta"
    approved_file.write_text(">seq1\nATGC\n", encoding="utf-8")
    outside_secret = tmp_path / "outside_unapproved.txt"
    outside_secret.write_text("secret", encoding="utf-8")
    exe_file = sample_dir / "payload.bat"
    exe_file.write_text("@echo off\n", encoding="utf-8")
    data_file = sample_dir / "report.csv"
    data_file.write_text("a,b\n1,2\n", encoding="utf-8")
    project_root_fake = tmp_path / "workspace"
    (project_root_fake / "results").mkdir(parents=True, exist_ok=True)
    ws_result = project_root_fake / "results" / "out.tsv"
    ws_result.write_text("x\ty\n", encoding="utf-8")
    ws_secret = project_root_fake / "config.json"
    ws_secret.write_text("{}", encoding="utf-8")

    payload = {
        "securityUtils": str(SECURITY_UTILS_JS),
        "projectRoot": str(project_root_fake),
        "dataDir": str(sample_dir),
        "approvedFile": str(approved_file),
        "outsideSecret": str(outside_secret),
        "exeFile": str(exe_file),
        "dataFile": str(data_file),
        "wsResult": str(ws_result),
        "wsSecret": str(ws_secret),
        "dirPath": str(sample_dir),
    }

    script = f"""
const cfg = {json.dumps(payload)};
const sec = require(cfg.securityUtils);
const approved = new Set([cfg.approvedFile.toLowerCase()]);
const out = {{
  readOutsideDenied: sec.isSafeReadPath(cfg.outsideSecret, {{ projectRoot: cfg.projectRoot, dataDir: cfg.dataDir, approvedReadPaths: approved }}),
  readApprovedAllowed: sec.isSafeReadPath(cfg.approvedFile, {{ projectRoot: cfg.projectRoot, dataDir: cfg.dataDir, approvedReadPaths: approved }}),
  readWorkspaceResultAllowed: sec.isSafeReadPath(cfg.wsResult, {{ projectRoot: cfg.projectRoot, dataDir: cfg.dataDir, approvedReadPaths: approved }}),
  readWorkspaceSecretDenied: sec.isSafeReadPath(cfg.wsSecret, {{ projectRoot: cfg.projectRoot, dataDir: cfg.dataDir, approvedReadPaths: approved }}),
  openDirAllowed: sec.classifyOpenPathAction(cfg.dirPath),
  openExeBlocked: sec.classifyOpenPathAction(cfg.exeFile),
  openNormalFileSafeAction: sec.classifyOpenPathAction(cfg.dataFile),
  packagedLogNotInAsar: sec.resolveMainLogFile({{
    isPackaged: true,
    dirName: 'C:\\\\Program Files\\\\App\\\\resources\\\\app.asar',
    logsDir: 'C:\\\\Users\\\\demo\\\\AppData\\\\Roaming\\\\App\\\\logs',
    userDataDir: 'C:\\\\Users\\\\demo\\\\AppData\\\\Roaming\\\\App',
  }}),
  devLogInShellDir: sec.resolveMainLogFile({{
    isPackaged: false,
    dirName: 'F:\\\\proj\\\\electron-shell',
    logsDir: '',
    userDataDir: '',
  }}),
}};
console.log(JSON.stringify(out));
"""
    res = _run_node_json(script)
    assert res["readOutsideDenied"] is False
    assert res["readApprovedAllowed"] is True
    assert res["readWorkspaceResultAllowed"] is True
    assert res["readWorkspaceSecretDenied"] is False
    assert res["openDirAllowed"] == "open_dir"
    assert res["openExeBlocked"] == "forbidden"
    assert res["openNormalFileSafeAction"] in ("show_in_folder", "forbidden")
    assert "app.asar" not in res["packagedLogNotInAsar"].lower()
    assert res["packagedLogNotInAsar"].lower().endswith("electron-main.log")
    assert res["devLogInShellDir"].lower().endswith("dev.log")


def test_electron_main_js_hardening_contracts() -> None:
    text = MAIN_JS.read_text(encoding="utf-8")
    # 1. 不得使用 shell execSync('taskkill ...') 拼接命令
    assert "execSync(`taskkill" not in text
    assert "execFileSync('taskkill'" in text or 'execFileSync("taskkill"' in text
    # 2. 生产态 CSP 不得包含 script-src 'unsafe-inline'
    assert '"script-src \'self\' \'unsafe-inline\'"' not in text
    assert "'script-src \\'self\\' \\'unsafe-inline\\''" not in text
    # 3. 打包态日志必须走 resolveMainLogFile，不得写死 path.join(__dirname, 'dev.log')
    assert "resolveMainLogFile" in text
    # 4. clearTencentDocsAuthOnExit 须覆盖 DATA_DIR
    assert "DATA_DIR" in text.split("function clearTencentDocsAuthOnExit")[1].split("function finalizeAppClose")[0]
