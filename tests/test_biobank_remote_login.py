# -*- coding: utf-8 -*-
"""远程扫码登录会话：客户端绑定与接口测试。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _cleanup_session(session_id: str) -> None:
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    with tdb._REMOTE_LOGIN_LOCK:
        tdb._REMOTE_LOGIN_SESSIONS.pop(session_id, None)


def test_remote_login_session_is_bound_to_client(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    connector = tdb.TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    session_id = "login_test_bind"
    now = time.time()
    with tdb._REMOTE_LOGIN_LOCK:
        tdb._REMOTE_LOGIN_SESSIONS[session_id] = {
            "session_id": session_id,
            "connector_id": "conn_1",
            "client_id": "client_a",
            "profile_name": "default",
            "status": "waiting_scan",
            "message": "等待扫码",
            "qr_data_url": "data:image/png;base64,AAAA",
            "created_at": now,
            "expires_at": now + 180,
            "wait_timeout_sec": 180,
            "cancel_requested": False,
            "thread": None,
        }
    try:
        public = connector.get_remote_login_session(session_id, client_id="client_a")
        assert public["qr_data_url"].startswith("data:image/png")
        assert public["shared_session"] is True
        assert "profile_dir" not in public

        with pytest.raises(PermissionError):
            connector.get_remote_login_session(session_id, client_id="client_b")

        cancelled = connector.cancel_remote_login_session(session_id, client_id="client_a")
        assert cancelled["status"] == "cancelled"

        with pytest.raises(LookupError):
            connector.get_remote_login_session("login_missing", client_id="client_a")
    finally:
        _cleanup_session(session_id)


def test_login_session_routes_bind_client_and_return_qr(monkeypatch, tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.backend.routes import biobank_connectors as routes
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    session_id = "login_test_route"

    def fake_start(self, config, *, client_id="", wait_timeout_sec=180):
        now = time.time()
        entry = {
            "session_id": session_id,
            "connector_id": config.get("__connector_id"),
            "client_id": client_id,
            "profile_name": "default",
            "status": "waiting_scan",
            "message": "请扫码",
            "qr_data_url": "data:image/png;base64,BBBB",
            "created_at": now,
            "expires_at": now + 180,
            "wait_timeout_sec": 180,
            "cancel_requested": False,
            "thread": None,
        }
        with tdb._REMOTE_LOGIN_LOCK:
            tdb._REMOTE_LOGIN_SESSIONS[session_id] = entry
        return self._public_login_session(entry)

    class FakePipeline:
        def get_connector(self, connector_id: str):
            return {"id": connector_id, "config": {"doc_url": "https://docs.qq.com/sheet/DTest"}}

    monkeypatch.setattr(tdb.TencentDocsBrowserConnector, "start_remote_login", fake_start)
    monkeypatch.setattr(routes, "_get_sync_pipeline", lambda: FakePipeline())

    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)

    created = client.post(
        "/api/biobank/connectors/conn_1/login-session",
        json={"wait_timeout_sec": 120},
        headers={"X-Client-ID": "client_a"},
    )
    assert created.status_code == 200
    session = created.json()["session"]
    assert session["session_id"] == session_id
    assert session["qr_data_url"].startswith("data:image/png")

    fetched = client.get(
        f"/api/biobank/connectors/conn_1/login-session/{session_id}",
        headers={"X-Client-ID": "client_a"},
    )
    assert fetched.status_code == 200
    assert fetched.json()["session"]["status"] == "waiting_scan"

    forbidden = client.get(
        f"/api/biobank/connectors/conn_1/login-session/{session_id}",
        headers={"X-Client-ID": "client_b"},
    )
    assert forbidden.status_code == 403

    cancelled = client.delete(
        f"/api/biobank/connectors/conn_1/login-session/{session_id}",
        headers={"X-Client-ID": "client_a"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["session"]["status"] == "cancelled"
    _cleanup_session(session_id)

def test_capture_login_qr_returns_data_url_from_element(monkeypatch, tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    class FakeLocator:
        def __init__(self) -> None:
            self.first = self

        def count(self) -> int:
            return 1

        def nth(self, index: int) -> "FakeLocator":
            del index
            return self

        def bounding_box(self) -> dict:
            return {"width": 200, "height": 200}

        def screenshot(self, timeout: int = 0) -> bytes:
            del timeout
            return b"\x89PNG\r\n\x1a\n"

    class FakeFrame:
        def locator(self, selector: str) -> FakeLocator:
            del selector
            return FakeLocator()

    class FakePage:
        frames = [FakeFrame()]

        def screenshot(self, **kwargs):  # pragma: no cover - 不应走到整页兜底
            raise AssertionError("元素截图成功时不应整页截图")

    connector = tdb.TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    monkeypatch.setattr(connector, "_looks_like_qr_image", lambda png: True)
    data_url = connector._capture_login_qr(FakePage())
    assert data_url.startswith("data:image/png;base64,")

def test_remote_login_click_is_bound_and_clamped(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    connector = tdb.TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    session_id = "login_test_click"
    now = time.time()
    with tdb._REMOTE_LOGIN_LOCK:
        tdb._REMOTE_LOGIN_SESSIONS[session_id] = {
            "session_id": session_id,
            "connector_id": "conn_1",
            "client_id": "client_a",
            "profile_name": "default",
            "status": "scanned",
            "message": "请选择账号",
            "qr_data_url": "",
            "page_shot": "data:image/jpeg;base64,AAAA",
            "page_size": {"width": 1280, "height": 720},
            "scanned": True,
            "pending_click": None,
            "created_at": now,
            "expires_at": now + 180,
            "wait_timeout_sec": 180,
            "cancel_requested": False,
            "thread": None,
        }
    try:
        public = connector.queue_remote_login_click(
            session_id, x_ratio=1.5, y_ratio=-0.2, client_id="client_a"
        )
        assert public["status"] == "scanned"
        with tdb._REMOTE_LOGIN_LOCK:
            pending = tdb._REMOTE_LOGIN_SESSIONS[session_id]["pending_click"]
        assert pending == {"x": 0.995, "y": 0.005}

        with pytest.raises(PermissionError):
            connector.queue_remote_login_click(session_id, x_ratio=0.5, y_ratio=0.5, client_id="client_b")
    finally:
        _cleanup_session(session_id)

def test_page_has_scanned_text_detects_wechat_confirmation(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    class FakeBody:
        def inner_text(self, timeout: int = 0) -> str:
            del timeout
            return "扫描成功，请在微信中确认登录"

    class FakeFrame:
        def locator(self, selector: str) -> FakeBody:
            del selector
            return FakeBody()

    class FakePage:
        frames = [FakeFrame()]

    connector = tdb.TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    assert connector._page_has_scanned_text(FakePage()) is True


def test_remote_login_rejects_non_tencent_docs_urls(monkeypatch, tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.backend.routes import biobank_connectors as routes
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    for bad_url in (
        "http://127.0.0.1:8765/",
        "http://localhost:8765/api/settings/frontend-build",
        "http://192.168.1.10/admin",
        "https://evil.example.com/sheet/DExampleSheetId0001",
        "https://docs.qq.com.evil.com/sheet/DExampleSheetId0001",
    ):
        with pytest.raises(ValueError):
            tdb._resolve_target_doc_url({"doc_url": bad_url})

    assert tdb._resolve_target_doc_url(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"}
    ).startswith("https://docs.qq.com/")
    assert tdb._resolve_target_doc_url(
        {"doc_url": "https://saas.docs.qq.com/smartsheet/DExampleSheetId0001"}
    ).startswith("https://saas.docs.qq.com/")

    class FakePipeline:
        def get_connector(self, connector_id: str):
            return {"id": connector_id, "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"}}

    monkeypatch.setattr(routes, "_get_sync_pipeline", lambda: FakePipeline())
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)

    resp = client.post(
        "/api/biobank/connectors/conn_1/login-session",
        json={"doc_url": "http://127.0.0.1:8765/", "wait_timeout_sec": 120},
        headers={"X-Client-ID": "client_a"},
    )
    assert resp.status_code == 400


def test_remote_login_rejects_empty_client_id_and_mismatched_connector(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.backend.routes import biobank_connectors as routes
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    connector = tdb.TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    session_id = "login_test_auth_guard"
    now = time.time()
    with tdb._REMOTE_LOGIN_LOCK:
        tdb._REMOTE_LOGIN_SESSIONS[session_id] = {
            "session_id": session_id,
            "connector_id": "conn_1",
            "client_id": "client_a",
            "profile_name": "default",
            "status": "scanned",
            "message": "请选择账号",
            "qr_data_url": "",
            "page_shot": "data:image/jpeg;base64,AAAA",
            "page_size": {"width": 1280, "height": 720},
            "scanned": True,
            "pending_click": None,
            "created_at": now,
            "expires_at": now + 180,
            "wait_timeout_sec": 180,
            "cancel_requested": False,
            "thread": None,
        }
    try:
        # 省略 client_id 不可绕过归属校验
        with pytest.raises(PermissionError):
            connector.get_remote_login_session(session_id, client_id="", connector_id="conn_1")
        with pytest.raises(PermissionError):
            connector.queue_remote_login_click(session_id, x_ratio=0.5, y_ratio=0.5, client_id="", connector_id="conn_1")
        with pytest.raises(PermissionError):
            connector.cancel_remote_login_session(session_id, client_id="", connector_id="conn_1")

        # 跨连接器访问不可越权
        with pytest.raises(PermissionError):
            connector.get_remote_login_session(session_id, client_id="client_a", connector_id="conn_other")

        app = FastAPI()
        app.include_router(routes.router)
        client = TestClient(app)

        assert client.get(f"/api/biobank/connectors/conn_1/login-session/{session_id}").status_code == 403
        assert (
            client.post(
                f"/api/biobank/connectors/conn_1/login-session/{session_id}/click",
                json={"x_ratio": 0.5, "y_ratio": 0.5},
            ).status_code
            == 403
        )
        assert client.delete(f"/api/biobank/connectors/conn_1/login-session/{session_id}").status_code == 403
        assert (
            client.get(
                f"/api/biobank/connectors/conn_other/login-session/{session_id}",
                headers={"X-Client-ID": "client_a"},
            ).status_code
            == 403
        )
    finally:
        _cleanup_session(session_id)


def test_remote_login_scanned_cancel_purge_and_click_pop(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors import tencent_docs_browser as tdb

    connector = tdb.TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    sid = "login_test_scanned_lifecycle"
    old_ts = time.time() - (tdb._REMOTE_LOGIN_RETENTION_SEC + 60)
    with tdb._REMOTE_LOGIN_LOCK:
        tdb._REMOTE_LOGIN_SESSIONS[sid] = {
            "session_id": sid,
            "connector_id": "conn_1",
            "client_id": "client_a",
            "profile_name": "default",
            "status": "scanned",
            "message": "请选择账号",
            "qr_data_url": "",
            "page_shot": "data:image/jpeg;base64,BBBB",
            "page_size": {"width": 1280, "height": 720},
            "scanned": True,
            "pending_click": {"x": 0.5, "y": 0.5},
            "created_at": old_ts,
            "expires_at": time.time() + 120,
            "wait_timeout_sec": 180,
            "cancel_requested": False,
            "thread": None,
        }
    try:
        # scanned 属于活跃会话，不应被 purge 清理
        connector._purge_remote_login_sessions()
        with tdb._REMOTE_LOGIN_LOCK:
            assert sid in tdb._REMOTE_LOGIN_SESSIONS

        # 原子 pop pending_click，即使点击抛错也不会保留旧点击造成死循环
        popped = connector._pop_remote_pending_click(sid)
        assert popped == {"x": 0.5, "y": 0.5}
        assert connector._pop_remote_pending_click(sid) is None

        # scanned 状态取消应立刻切为 cancelled 并清空 page_shot
        cancelled = connector.cancel_remote_login_session(sid, client_id="client_a", connector_id="conn_1")
        assert cancelled["status"] == "cancelled"
        assert cancelled["page_shot"] == ""
    finally:
        _cleanup_session(sid)


