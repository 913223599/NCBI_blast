# -*- coding: utf-8 -*-
"""系统设置「前端构建更新」服务测试（离线，不真实执行 npm）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


class _FakeProc:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_frontend_build_status_reads_asset_hash(monkeypatch, tmp_path: Path) -> None:
    from src.backend.services import frontend_build as fb

    web_dir = tmp_path / "src" / "web-next"
    web_dir.mkdir(parents=True)
    (web_dir / "package.json").write_text("{}", encoding="utf-8")
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text(
        '<script type="module" src="assets/index-ABC123.js"></script>', encoding="utf-8"
    )

    monkeypatch.setattr(fb, "WEB_DIR", web_dir)
    monkeypatch.setattr(fb, "_find_npm", lambda: "npm")
    monkeypatch.setattr(fb, "_resolve_dist_dir", lambda: dist_dir)

    status = fb.get_frontend_build_status()
    assert status["build_available"] is True
    assert status["asset_hash"] == "assets/index-ABC123.js"
    assert status["dist_dir"] == str(dist_dir)
    assert status["index_mtime"]


def test_rebuild_frontend_success_and_failure(monkeypatch, tmp_path: Path) -> None:
    from src.backend.services import frontend_build as fb

    web_dir = tmp_path / "src" / "web-next"
    web_dir.mkdir(parents=True)
    (web_dir / "package.json").write_text("{}", encoding="utf-8")
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("assets/index-NEW999.js", encoding="utf-8")

    monkeypatch.setattr(fb, "WEB_DIR", web_dir)
    monkeypatch.setattr(fb, "_find_npm", lambda: "npm")
    monkeypatch.setattr(fb, "_resolve_dist_dir", lambda: dist_dir)

    captured_kwargs: dict = {}

    def _fake_run(*args, **kwargs):
        del args
        captured_kwargs.update(kwargs)
        return _FakeProc(0, "vite build done", "")

    monkeypatch.setattr(fb.subprocess, "run", _fake_run)
    result = fb.rebuild_frontend()
    assert result["success"] is True
    assert result["asset_hash"] == "assets/index-NEW999.js"
    assert "vite build done" in result["log"]
    if sys.platform == "win32":
        assert captured_kwargs.get("creationflags") == getattr(fb.subprocess, "CREATE_NO_WINDOW", 0)

    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: _FakeProc(2, "", "type error"))
    failed = fb.rebuild_frontend()
    assert failed["success"] is False
    assert failed["returncode"] == 2
    assert "构建失败" in failed["error"]


def test_rebuild_frontend_unavailable_without_npm_or_source(monkeypatch) -> None:
    from src.backend.services import frontend_build as fb

    monkeypatch.setattr(fb, "_find_npm", lambda: None)
    no_npm = fb.rebuild_frontend()
    assert no_npm["success"] is False
    assert "npm" in no_npm["error"]

    monkeypatch.setattr(fb, "_find_npm", lambda: "npm")
    monkeypatch.setattr(fb, "WEB_DIR", Path("Z:/definitely-missing-web-dir"))
    no_source = fb.rebuild_frontend()
    assert no_source["success"] is False
    assert "前端源码" in no_source["error"]

def test_frontend_build_route_requires_loopback() -> None:
    """构建触发接口只允许本机调用；测试客户端（非回环）应被拒绝。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.backend.routes import settings as settings_route

    app = FastAPI()
    app.include_router(settings_route.router)
    client = TestClient(app)

    status_res = client.get("/api/settings/frontend-build")
    assert status_res.status_code == 200
    assert "build_available" in status_res.json()

    blocked = client.post("/api/settings/frontend-build")
    assert blocked.status_code == 403
