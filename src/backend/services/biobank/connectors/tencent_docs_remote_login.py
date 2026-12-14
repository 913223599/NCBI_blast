# -*- coding: utf-8 -*-
"""腾讯文档局域网远程扫码登录会话与页面远程点选子模块。

从 `tencent_docs_browser.py` 拆分以降低单文件体量与复杂度：
- 管理按客户端与连接器隔离的远程扫码会话；
- 驱动 headless Chromium 截取微信二维码与已扫码后的账号选择页截图；
- 原子消费前端回传的相对坐标远程点击指令。
"""
from __future__ import annotations

import base64
import io
import logging
import threading
import time
import uuid
from typing import Any, Dict, Optional

from src.utils.headless_browser_manager import get_launch_options

logger = logging.getLogger(__name__)

_REMOTE_LOGIN_SESSIONS: Dict[str, Dict[str, Any]] = {}
_REMOTE_LOGIN_LOCK = threading.Lock()
_REMOTE_LOGIN_MAX_SESSIONS = 20
_REMOTE_LOGIN_RETENTION_SEC = 900


class TencentDocsRemoteLoginMixin:
    """远程扫码登录能力混入类，由 TencentDocsBrowserConnector 继承。"""

    def get_profile_dir(self, profile_name: str) -> Any:  # pragma: no cover - 由宿主类实现
        raise NotImplementedError

    def get_login_status(self, config: Dict[str, Any]) -> Dict[str, Any]:  # pragma: no cover
        raise NotImplementedError

    def _ensure_browser_ready(self) -> Any:  # pragma: no cover
        raise NotImplementedError

    def _save_login_status(self, profile_name: str, payload: Dict[str, Any]) -> None:  # pragma: no cover
        raise NotImplementedError

    def start_remote_login(
        self,
        config: Dict[str, Any],
        *,
        client_id: str = "",
        wait_timeout_sec: int = 180,
    ) -> Dict[str, Any]:
        """启动远程扫码会话：headless 打开登录页，后台线程截取二维码供局域网客户端展示。"""
        from . import tencent_docs_browser as _tdb

        self._purge_remote_login_sessions()
        target_url = _tdb._resolve_target_doc_url(config)
        profile_name = _tdb._sanitize_profile_name(config.get("profile_name"))
        timeout_sec = max(60, min(600, int(wait_timeout_sec or 180)))
        session_id = f"login_{uuid.uuid4().hex[:12]}"
        now = time.time()
        entry: Dict[str, Any] = {
            "session_id": session_id,
            "connector_id": str(config.get("__connector_id") or ""),
            "client_id": str(client_id or ""),
            "profile_name": profile_name,
            "status": "starting",
            "message": "正在打开腾讯文档登录页并获取二维码…",
            "qr_data_url": "",
            "page_shot": "",
            "page_size": None,
            "scanned": False,
            "pending_click": None,
            "created_at": now,
            "expires_at": now + timeout_sec,
            "wait_timeout_sec": timeout_sec,
            "cancel_requested": False,
            "thread": None,
        }
        with _REMOTE_LOGIN_LOCK:
            if len(_REMOTE_LOGIN_SESSIONS) >= _REMOTE_LOGIN_MAX_SESSIONS:
                oldest = min(_REMOTE_LOGIN_SESSIONS.items(), key=lambda item: item[1]["created_at"])[0]
                evicted = _REMOTE_LOGIN_SESSIONS.pop(oldest, None)
                if evicted is not None:
                    evicted["cancel_requested"] = True
            _REMOTE_LOGIN_SESSIONS[session_id] = entry
        thread = threading.Thread(
            target=self._run_remote_login,
            args=(session_id, dict(config), target_url, timeout_sec),
            daemon=True,
            name=f"tencent-login-{session_id}",
        )
        entry["thread"] = thread
        thread.start()
        return self._public_login_session(entry)

    def _purge_remote_login_sessions(self) -> None:
        now = time.time()
        with _REMOTE_LOGIN_LOCK:
            stale = [
                sid
                for sid, item in _REMOTE_LOGIN_SESSIONS.items()
                if now - float(item.get("created_at") or 0) > _REMOTE_LOGIN_RETENTION_SEC
                and item.get("status") not in {"starting", "waiting_scan", "scanned"}
            ]
            for sid in stale:
                _REMOTE_LOGIN_SESSIONS.pop(sid, None)

    @staticmethod
    def _pop_remote_pending_click(session_id: str) -> Optional[Dict[str, float]]:
        """在锁内原子取出并清空待执行点击，避免异常时死循环重试或覆盖新点击。"""
        with _REMOTE_LOGIN_LOCK:
            current = _REMOTE_LOGIN_SESSIONS.get(session_id)
            if current is None:
                return None
            pending = current.get("pending_click")
            if pending is not None:
                current["pending_click"] = None
            return dict(pending) if isinstance(pending, dict) else None

    @staticmethod
    def _public_login_session(entry: Dict[str, Any]) -> Dict[str, Any]:
        from . import tencent_docs_browser as _tdb

        now = time.time()
        remaining = max(0, int(float(entry.get("expires_at") or 0) - now))
        return {
            "ok": True,
            "session_id": entry.get("session_id"),
            "status": entry.get("status"),
            "message": entry.get("message") or "",
            "qr_data_url": entry.get("qr_data_url") or "",
            "page_shot": entry.get("page_shot") or "",
            "page_size": entry.get("page_size"),
            "scanned": bool(entry.get("scanned")),
            "remaining_sec": remaining,
            "expires_at": _tdb._format_utc_iso(float(entry.get("expires_at") or now)),
            "profile_name": entry.get("profile_name"),
            "shared_session": True,
        }

    @staticmethod
    def _assert_remote_session_access(
        entry: Dict[str, Any],
        *,
        client_id: str = "",
        connector_id: str = "",
    ) -> None:
        owner_client = str(entry.get("client_id") or "").strip()
        req_client = str(client_id or "").strip()
        if owner_client and req_client != owner_client:
            raise PermissionError("该扫码会话属于其他客户端，请重新发起")
        owner_conn = str(entry.get("connector_id") or "").strip()
        req_conn = str(connector_id or "").strip()
        if owner_conn and req_conn and req_conn != owner_conn:
            raise PermissionError("该扫码会话不属于当前连接器")

    def get_remote_login_session(
        self,
        session_id: str,
        *,
        client_id: str = "",
        connector_id: str = "",
    ) -> Dict[str, Any]:
        with _REMOTE_LOGIN_LOCK:
            entry = _REMOTE_LOGIN_SESSIONS.get(session_id)
        if entry is None:
            raise LookupError("扫码会话不存在或已过期，请重新发起")
        self._assert_remote_session_access(entry, client_id=client_id, connector_id=connector_id)
        return self._public_login_session(entry)

    def cancel_remote_login_session(
        self,
        session_id: str,
        *,
        client_id: str = "",
        connector_id: str = "",
    ) -> Dict[str, Any]:
        with _REMOTE_LOGIN_LOCK:
            entry = _REMOTE_LOGIN_SESSIONS.get(session_id)
            if entry is None:
                raise LookupError("扫码会话不存在或已过期")
            self._assert_remote_session_access(entry, client_id=client_id, connector_id=connector_id)
            entry["cancel_requested"] = True
            entry["pending_click"] = None
            if entry.get("status") in {"starting", "waiting_scan", "scanned"}:
                entry["status"] = "cancelled"
                entry["message"] = "已取消扫码登录"
                entry["qr_data_url"] = ""
                entry["page_shot"] = ""
        return self._public_login_session(entry)

    def queue_remote_login_click(
        self,
        session_id: str,
        *,
        x_ratio: float,
        y_ratio: float,
        client_id: str = "",
        connector_id: str = "",
    ) -> Dict[str, Any]:
        """已扫码后的页面（账号/企业选择、二次确认）允许远程按坐标点选。"""
        with _REMOTE_LOGIN_LOCK:
            entry = _REMOTE_LOGIN_SESSIONS.get(session_id)
            if entry is None:
                raise LookupError("扫码会话不存在或已过期")
            self._assert_remote_session_access(entry, client_id=client_id, connector_id=connector_id)
            if entry.get("status") in {"success", "expired", "cancelled", "error"}:
                raise ValueError("当前扫码会话已结束")
            entry["pending_click"] = {
                "x": min(0.995, max(0.005, float(x_ratio))),
                "y": min(0.995, max(0.005, float(y_ratio))),
            }
            entry["message"] = "已收到点选，正在执行…"
        return self._public_login_session(entry)

    @staticmethod
    def _page_has_scanned_text(page: Any) -> bool:
        markers = (
            "扫描成功",
            "已扫描",
            "请在微信中确认",
            "请在手机上确认",
            "Scan successful",
            "Scanned",
            "已扫码",
        )
        try:
            frames = list(page.frames)
        except Exception:
            frames = []
        for frame in frames:
            try:
                text = frame.locator("body").inner_text(timeout=1200)
            except Exception as exc:
                logger.debug("读取登录页文本失败: %s", exc)
                continue
            if any(marker in text for marker in markers):
                return True
        return False

    def _capture_page_shot(self, page: Any) -> tuple[str, Dict[str, int]]:
        try:
            viewport = page.viewport_size or {"width": 1280, "height": 720}
        except Exception:
            viewport = {"width": 1280, "height": 720}
        try:
            png = page.screenshot(timeout=6000, type="jpeg", quality=70)
            if png:
                data_url = "data:image/jpeg;base64," + base64.b64encode(png).decode("ascii")
                return data_url, {
                    "width": int(viewport.get("width") or 1280),
                    "height": int(viewport.get("height") or 720),
                }
        except Exception as exc:
            logger.debug("扫码后页面截图失败: %s", exc)
        return "", {
            "width": int(viewport.get("width") or 1280),
            "height": int(viewport.get("height") or 720),
        }

    def _try_enter_login_qr(self, page: Any) -> None:
        """腾讯文档登录落地页默认只显示「Log in now」，点一下后才会在 iframe 里加载微信二维码。"""
        selectors = (
            "button:has-text('Log in now')",
            "button:has-text('立即登录')",
            "button:has-text('登录')",
            ".compliance-login-btn",
            "[class*='compliance-login-btn']",
            "[class*='login-btn']",
        )
        try:
            page.wait_for_selector("button:has-text('Log in now')", timeout=8000)
        except Exception as exc:
            logger.debug("等待登录按钮失败: %s", exc)
        try:
            frames = list(page.frames)
        except Exception:
            frames = []
        for frame in frames:
            for selector in selectors:
                try:
                    locator = frame.locator(selector).first
                    if locator.count() == 0:
                        continue
                    locator.click(timeout=5000, force=True)
                    try:
                        page.wait_for_timeout(1200)
                        for agree_selector in (
                            "button:has-text('Agree')",
                            "button:has-text('同意')",
                            "button:has-text('同意并继续')",
                            "[class*='agree'] button",
                        ):
                            agree = page.locator(agree_selector).first
                            if agree.count() > 0 and agree.is_visible():
                                agree.click(timeout=4000, force=True)
                                page.wait_for_timeout(1200)
                                break
                    except Exception as exc:
                        logger.debug("确认登录协议失败: %s", exc)
                    try:
                        page.wait_for_timeout(3500)
                        for child in page.frames:
                            if "open.weixin.qq.com" in child.url or "open.work.weixin.qq.com" in child.url:
                                child.wait_for_load_state("domcontentloaded", timeout=8000)
                                break
                    except Exception as exc:
                        logger.debug("等待二维码 iframe 加载失败: %s", exc)
                    return
                except Exception as exc:
                    logger.debug("尝试点击登录入口失败 (%s): %s", selector, exc)
                    continue

    @staticmethod
    def _looks_like_qr_image(png: bytes) -> bool:
        """粗判截图是否像二维码：尺寸足够且黑白像素占比合理；纯白占位图会被剔除。"""
        if not png or len(png) < 300:
            return False
        try:
            from PIL import Image
        except ImportError:
            return len(png) > 2000
        try:
            with Image.open(io.BytesIO(png)) as image:
                if image.width < 80 or image.height < 80:
                    return False
                gray = image.convert("L")
                histogram = gray.histogram()
                total = max(1, image.width * image.height)
                dark = sum(histogram[:100])
                bright = sum(histogram[200:])
                return dark / total > 0.02 and bright / total > 0.02
        except Exception:
            return False

    def _capture_login_qr(self, page: Any) -> str:
        """尝试从登录页（含 iframe）截取二维码，失败时退回整页截图。"""
        selectors = (
            ".qrcode",
            "img.qrcode",
            ".qrcode img",
            "[class*='qrcode'] img",
            "[class*='qr-code'] img",
            "[class*='qr_code'] img",
            "#qrcode img",
            "#qrcode",
            "#qr img",
            "canvas",
            "img[src*='qrcode']",
            "img[src*='qr']",
            "img[src^='data:image']",
        )
        try:
            frames = list(page.frames)
        except Exception:
            frames = []
        for frame in frames:
            for selector in selectors:
                try:
                    locator = frame.locator(selector)
                    total = locator.count()
                except Exception as exc:
                    logger.debug("定位二维码元素失败 (%s): %s", selector, exc)
                    continue
                for item_index in range(min(total, 8)):
                    try:
                        item = locator.nth(item_index)
                        box = item.bounding_box()
                        if not box or box.get("width", 0) < 80 or box.get("height", 0) < 80:
                            continue
                        png = item.screenshot(timeout=4000)
                        if png and self._looks_like_qr_image(png):
                            return "data:image/png;base64," + base64.b64encode(png).decode("ascii")
                    except Exception as exc:
                        logger.debug("二维码元素截图失败 (%s/%s): %s", selector, item_index, exc)
                        continue
        try:
            png = page.screenshot(timeout=6000, type="jpeg", quality=80)
            if png and self._looks_like_qr_image(png):
                return "data:image/jpeg;base64," + base64.b64encode(png).decode("ascii")
        except Exception as exc:
            logger.debug("登录页整页截图失败: %s", exc)
        return ""

    def _run_remote_login(
        self,
        session_id: str,
        config: Dict[str, Any],
        target_url: str,
        wait_timeout_sec: int,
    ) -> None:
        from . import tencent_docs_browser as _tdb

        entry = _REMOTE_LOGIN_SESSIONS.get(session_id)
        if entry is None:
            return
        profile_name = str(entry.get("profile_name") or "default")
        profile_dir = self.get_profile_dir(profile_name)
        ttl_sec = _tdb._resolve_login_ttl_sec(config)
        deadline = time.monotonic() + wait_timeout_sec

        def update(**fields: Any) -> None:
            with _REMOTE_LOGIN_LOCK:
                current = _REMOTE_LOGIN_SESSIONS.get(session_id)
                if current is not None:
                    current.update(fields)

        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-untyped]
        except ImportError:
            update(status="error", message="未检测到 Playwright 运行时环境，无法启动扫码登录")
            return

        report = self._ensure_browser_ready()
        raw_opts = get_launch_options(headless_override=True)
        context: Any = None
        logged_in = False
        last_url = target_url
        try:
            with _tdb.tencent_docs_profile_lock(profile_dir, blocking=True, timeout=120.0):
                current_status = self.get_login_status(config)
                if not current_status.get("logged_in"):
                    _tdb._clear_profile_auth_state(profile_dir)
                with sync_playwright() as p:
                    context = _tdb._open_persistent_context(p, profile_dir, report, raw_opts, headless=True)
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
                    self._try_enter_login_qr(page)
                    last_enter_attempt = time.monotonic()
                    last_qr = ""
                    last_shot_at = 0.0
                    qr_lost_count = 0
                    scanned_mode = False
                    while time.monotonic() < deadline:
                        with _REMOTE_LOGIN_LOCK:
                            current = _REMOTE_LOGIN_SESSIONS.get(session_id)
                            if current is None or current.get("cancel_requested"):
                                break
                        pending_click = self._pop_remote_pending_click(session_id)
                        active_page = _tdb._get_active_page(context, page) or page
                        last_url = str(getattr(active_page, "url", "") or last_url)
                        if not _tdb._is_login_gate_url(last_url) and _tdb._is_document_url(last_url):
                            logged_in = True
                            break
                        if pending_click:
                            try:
                                viewport = active_page.viewport_size or {"width": 1280, "height": 720}
                                active_page.mouse.click(
                                    float(pending_click["x"]) * int(viewport.get("width") or 1280),
                                    float(pending_click["y"]) * int(viewport.get("height") or 720),
                                )
                                update(message="已点选，等待页面响应…")
                            except Exception as exc:
                                logger.debug("执行远程点选失败: %s", exc)
                                update(message="页面点选执行失败，请重试点选")
                            time.sleep(1.2)
                            continue
                        if not scanned_mode and self._page_has_scanned_text(active_page):
                            scanned_mode = True
                            update(
                                scanned=True,
                                status="scanned",
                                qr_data_url="",
                                message="已扫码，请在页面上点选要登录的账号/企业",
                            )
                        if scanned_mode:
                            if time.monotonic() - last_shot_at > 2:
                                shot, page_size = self._capture_page_shot(active_page)
                                last_shot_at = time.monotonic()
                                update(
                                    page_shot=shot,
                                    page_size=page_size,
                                    scanned=True,
                                    status="scanned",
                                    message="已扫码：请在页面上点选要登录的账号/企业，或点击「进入」按钮",
                                )
                            time.sleep(1.0)
                            continue
                        qr = self._capture_login_qr(active_page)
                        if qr and qr != last_qr:
                            last_qr = qr
                            qr_lost_count = 0
                            update(
                                qr_data_url=qr,
                                status="waiting_scan",
                                message="请用微信/企业微信扫描二维码；登录成功后本弹窗会自动关闭",
                            )
                        elif not qr:
                            if last_qr:
                                qr_lost_count += 1
                            if last_qr and qr_lost_count >= 3:
                                scanned_mode = True
                                shot, page_size = self._capture_page_shot(active_page)
                                last_shot_at = time.monotonic()
                                update(
                                    scanned=True,
                                    status="scanned",
                                    qr_data_url="",
                                    page_shot=shot,
                                    page_size=page_size,
                                    message="已扫码：请在页面上点选要登录的账号/企业，或点击「进入」按钮",
                                )
                            else:
                                has_wx_frame = any(
                                    "open.weixin.qq.com" in child.url or "open.work.weixin.qq.com" in child.url
                                    for child in active_page.frames
                                )
                                if not has_wx_frame and time.monotonic() - last_enter_attempt > 6:
                                    self._try_enter_login_qr(active_page)
                                    last_enter_attempt = time.monotonic()
                                if not last_qr:
                                    update(
                                        status="waiting_scan",
                                        message="未识别到二维码，请点击「刷新二维码」重试",
                                    )
                        time.sleep(1.5)
        except Exception as exc:
            logger.warning("远程扫码登录会话异常 (%s): %s", session_id, exc)
            update(status="error", message=f"扫码登录失败：{exc}")
            return
        finally:
            if context is not None:
                _tdb._safe_close_context(context)

        if logged_in:
            now_ts = time.time()
            update(
                status="success",
                qr_data_url="",
                page_shot="",
                message="扫码登录成功。注意：这是服务器共享会话，局域网所有用户共用该腾讯文档登录态。",
            )
            self._save_login_status(
                profile_name,
                {
                    "logged_in": True,
                    "expired": False,
                    "closed_by_user": False,
                    "profile_name": profile_name,
                    "profile_dir": str(profile_dir),
                    "last_login_at": _tdb._format_utc_iso(now_ts),
                    "login_ts": now_ts,
                    "expires_at": _tdb._format_utc_iso(now_ts + ttl_sec),
                    "remaining_sec": ttl_sec,
                    "ttl_sec": ttl_sec,
                    "last_url": last_url,
                    "message": "扫码登录成功（服务器共享会话）",
                },
            )
        else:
            with _REMOTE_LOGIN_LOCK:
                current = _REMOTE_LOGIN_SESSIONS.get(session_id)
                cancelled = bool(current and current.get("cancel_requested"))
                if current is not None and current.get("status") not in {"error", "cancelled"}:
                    current["status"] = "cancelled" if cancelled else "expired"
                    current["message"] = (
                        "已取消扫码登录"
                        if cancelled
                        else "等待扫码超时，请点击「刷新二维码」重新发起"
                    )
                    current["qr_data_url"] = ""
                    current["page_shot"] = ""
                    current["pending_click"] = None
