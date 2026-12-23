# -*- coding: utf-8 -*-
"""
腾讯文档在线表格类数据库操作驱动 (tencent_docs_sheet_db.py)。

定位与安全红线：
1. 依托已扫码登录的 Playwright 持久化会话，直接通过页内 `window.SpreadsheetApp` 的
   `workbook.worksheetManager` 与 `behaviorApi` 执行低延迟、无剪贴板污染的结构化读写与 DDL；
2. 内置强制写保护白名单 `allowed_sheet_names`：若配置了白名单，所有增/改/删操作在进入页面执行前
   严格校验目标工作表名，越界立即抛出 `PermissionError`，彻底防止误触正式业务工作表；
3. `playwright` 仅在进入上下文会话时延迟导入，保证 `pytest -m offline` 与无浏览器环境零报错加载。
"""
from __future__ import annotations

import logging
import secrets
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, Field

from .connectors.tencent_docs_browser import (
    ProfileBusyError,
    TencentDocsBrowserConnector,
    _is_login_gate_url,
    _resolve_target_doc_url,
    _safe_close_context,
    _sanitize_profile_name,
    get_tencent_docs_profile_lock,
)

logger = logging.getLogger(__name__)

_DIRECTION_BEFORE = 2
_DIRECTION_AFTER = 1
_SHEET_TYPE_GRID = 1
_SHEET_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
_DEFAULT_MUTATION_TIMEOUT_MS = 25000
_DEFAULT_READ_SCAN_LIMIT = 10000
_DEFAULT_BATCH_CELL_LIMIT = 200
_TRAILING_EMPTY_STOP_ROWS = 150
_UNSET = object()


class RemoteSheetWriteError(RuntimeError):
    """远端在线表格引擎拒绝写入或同步失败时抛出的业务异常。"""
_NAV_CONTEXT_ERROR_MARKERS = (
    "execution context was destroyed",
    "most likely because of a navigation",
    "cannot find context with specified id",
    "frame was detached",
)


def _is_navigation_context_error(exc: Exception) -> bool:
    """判断异常是否由页面跳转/重定向导致当前执行上下文销毁引起。"""
    msg = str(exc or "").lower()
    return any(marker in msg for marker in _NAV_CONTEXT_ERROR_MARKERS)

_SAVE_ERROR_KEYWORDS = (
    "保存失败",
    "网络断开",
    "离线",
    "无法保存",
    "网络异常",
    "offline",
    "failed",
    "disconnected",
    "retry",
)
_SAVING_KEYWORDS = ("正在保存", "保存中", "同步中", "saving", "syncing")
_SAVED_KEYWORDS = (
    "已保存",
    "saved",
    "just now",
    "刚刚",
    "few seconds",
    "less than a minute",
)


def _classify_save_tip(tip_text: str) -> str:
    lower = str(tip_text or "").strip().lower()
    if not lower:
        return "unknown"
    if any(kw in lower for kw in _SAVE_ERROR_KEYWORDS):
        return "error"
    if any(kw in lower for kw in _SAVING_KEYWORDS):
        return "saving"
    if any(kw in lower for kw in _SAVED_KEYWORDS):
        return "saved"
    return "unknown"


def _wrap_async_js_with_timeout(js: str, timeout_ms: int) -> str:
    """为真实 Playwright 页面异步脚本附加超时保护，防止远端 ACK 丢包导致永久挂起。"""
    stripped = js.lstrip()
    if not stripped.startswith("async"):
        return js
    return (
        "async (__arg) => {"
        f" const __fn = {js};"
        f" const __timeout = new Promise((_, reject) => setTimeout(() => reject(new Error('远端结构化操作超时 ({timeout_ms}ms)')), {int(timeout_ms)}));"
        " return await Promise.race([__fn(__arg), __timeout]);"
        "}"
    )


class CellUpdate(BaseModel):
    """单个单元格更新指令（0-based 坐标）。"""

    row: int = Field(..., ge=0)
    col: int = Field(..., ge=0)
    value: Any = ""


class SheetMutationResult(BaseModel):
    """远端工作表写操作 / DDL 执行结果契约。"""

    ok: bool
    operation: str
    sheet_name: str
    elapsed_ms: float = 0.0
    verified: bool = False
    details: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None


def _generate_unique_sheet_id(existing_ids: List[str]) -> str:
    existing = set(existing_ids)
    for _ in range(32):
        cand = "".join(secrets.choice(_SHEET_ID_ALPHABET) for _ in range(6))
        if cand not in existing:
            return cand
    return f"t{int(time.time()) % 100000:05d}"


def _col_index_to_a1(col_idx: int) -> str:
    n = int(col_idx) + 1
    chars: List[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _cell_to_a1(row: int, col: int) -> str:
    return f"{_col_index_to_a1(col)}{int(row) + 1}"


def _normalize_cell_write_value(value: Any) -> Any:
    """将清空单元格的空字符串规范化为 None (JS null)，避免引擎拒收空串。"""
    return None if value == "" else value


def _format_single_cell_write_error(sheet_name: str, update: CellUpdate, raw_error: str) -> str:
    """将单格写入失败（含腾讯文档数字错误码）整理为带表名与 A1 坐标的诊断提示。"""
    a1 = _cell_to_a1(update.row, update.col)
    preview = repr(update.value)
    if len(preview) > 40:
        preview = preview[:37] + "..."
    return (
        f"远端工作表「{sheet_name}」单元格 {a1} 写入被拒绝"
        f"（值={preview}，原始错误: {raw_error}）；"
        "请检查该工作表是否存在保护锁定、合并单元格冲突或当前扫码账号编辑权限受限。"
    )


def _extract_cell_raw_and_formatted(cell_data: Any) -> Tuple[Any, str]:
    if cell_data is None:
        return None, ""
    if not isinstance(cell_data, dict):
        return cell_data, str(cell_data)
    raw_val = cell_data.get("value")
    if isinstance(raw_val, dict) and "formulaResult" in raw_val:
        fres = raw_val.get("formulaResult") or {}
        if isinstance(fres, dict) and fres.get("value") is not None:
            raw_val = fres.get("value")
    fmt_obj = cell_data.get("formattedValue")
    if isinstance(fmt_obj, dict):
        fmt_val = str(fmt_obj.get("value") if fmt_obj.get("value") is not None else "")
    elif fmt_obj is not None:
        fmt_val = str(fmt_obj)
    elif raw_val is not None:
        fmt_val = str(raw_val)
    else:
        fmt_val = ""
    return raw_val, fmt_val


class TencentDocsSheetDBSession:
    """将腾讯文档远程工作簿封装为类数据库操作会话。"""

    def __init__(
        self,
        config: Dict[str, Any],
        *,
        allowed_sheet_names: Optional[Set[str]] = None,
        browser_connector: Optional[TencentDocsBrowserConnector] = None,
        headless: bool = True,
        timeout_sec: int = 45,
        page: Any = None,
    ) -> None:
        self.config = dict(config or {})
        self.allowed_sheet_names: Optional[Set[str]] = (
            {str(name).strip() for name in allowed_sheet_names if str(name).strip()}
            if allowed_sheet_names is not None
            else None
        )
        self.connector = browser_connector or TencentDocsBrowserConnector()
        self.headless = headless
        self.timeout_sec = max(15, int(timeout_sec or 45))
        self._injected_page = page
        self._playwright_cm: Any = None
        self._context: Any = None
        self._page: Any = page
        self._profile_lock: Any = None
        self._pre_mutation_tip: Optional[str] = None
        self._mutation_dispatched_at: Optional[float] = None
        self._net_monitor_attached: bool = False
        self._inflight_requests: int = 0
        self._last_net_activity_ts: float = 0.0
        self._last_ws_activity_ts: float = 0.0
        self._ws_frames_sent: int = 0
        self._lazy_load_incomplete_sheets: Set[str] = set()

    def _attach_network_monitors(self, page: Any) -> None:
        """监听 Playwright HTTP 与 WebSocket 帧活动，避免在企业版 OT 后台写盘未完成前提前关停浏览器。"""
        if page is None or not callable(getattr(page, "on", None)):
            return
        if getattr(self, "_net_monitor_attached", False):
            return
        self._net_monitor_attached = True

        def _on_request(_req: Any) -> None:
            self._inflight_requests = max(0, int(getattr(self, "_inflight_requests", 0))) + 1
            self._last_net_activity_ts = time.monotonic()

        def _on_request_done(_req: Any) -> None:
            self._inflight_requests = max(0, int(getattr(self, "_inflight_requests", 0)) - 1)
            self._last_net_activity_ts = time.monotonic()

        def _on_ws_frame_sent(_payload: Any = None) -> None:
            self._ws_frames_sent = int(getattr(self, "_ws_frames_sent", 0)) + 1
            self._last_ws_activity_ts = time.monotonic()

        def _on_ws_frame_recv(_payload: Any = None) -> None:
            self._last_ws_activity_ts = time.monotonic()

        def _on_websocket(ws: Any) -> None:
            self._last_ws_activity_ts = time.monotonic()
            if callable(getattr(ws, "on", None)):
                try:
                    ws.on("framesent", _on_ws_frame_sent)
                    ws.on("framereceived", _on_ws_frame_recv)
                except Exception as exc:
                    logger.debug("挂接 WebSocket 帧监听器忽略异常: %s", exc)

        try:
            page.on("request", _on_request)
            page.on("requestfinished", _on_request_done)
            page.on("requestfailed", _on_request_done)
            page.on("websocket", _on_websocket)
        except Exception as exc:
            logger.debug("挂接页面网络监控器忽略异常: %s", exc)

    def __enter__(self) -> "TencentDocsSheetDBSession":
        if self._page is not None:
            return self

        status = self.connector.get_login_status(self.config)
        if not status.get("logged_in"):
            raise PermissionError("尚未完成腾讯文档扫码登录或会话已失效，请先完成浏览器扫码登录。")

        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(f"缺少 Playwright 运行时: {exc}") from exc

        from src.utils.headless_browser_manager import get_launch_options
        from .connectors.tencent_docs_browser import _open_persistent_context

        target_url = _resolve_target_doc_url(self.config)
        profile_name = _sanitize_profile_name(self.config.get("profile_name"))
        profile_dir = self.connector.get_profile_dir(profile_name)
        report = self.connector._ensure_browser_ready()
        raw_opts = get_launch_options(headless_override=self.headless)

        profile_lock = get_tencent_docs_profile_lock(profile_dir)
        if not profile_lock.acquire(blocking=True, timeout=120.0):
            raise ProfileBusyError("腾讯文档浏览器会话正忙，无法打开结构化编辑会话。")
        self._profile_lock = profile_lock

        try:
            self._playwright_cm = sync_playwright()
            pw = self._playwright_cm.__enter__()
            self._context = _open_persistent_context(
                pw, profile_dir, report, raw_opts, headless=self.headless
            )
            page = self._context.pages[0] if self._context.pages else self._context.new_page()
            if hasattr(page, "set_default_timeout"):
                page.set_default_timeout(20000)
            self._attach_network_monitors(page)
            page.goto(target_url, wait_until="domcontentloaded", timeout=self.timeout_sec * 1000)
            ready_timeout_ms = max(35000, int(self.timeout_sec * 1000))
            self._wait_spreadsheet_app_ready_on_enter(page, ready_timeout_ms)
            time.sleep(0.2)
            if _is_login_gate_url(page.url):
                raise PermissionError("腾讯文档会话已失效，需要重新扫码登录。")
            self._page = page
            return self
        except Exception:
            self.close()
            raise

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.close()
        return False

    def close(self) -> None:
        try:
            try:
                if self._injected_page is None and self._context is not None:
                    _safe_close_context(self._context)
            finally:
                self._context = None
                if self._injected_page is None:
                    self._page = None
                if self._playwright_cm is not None:
                    try:
                        self._playwright_cm.__exit__(None, None, None)
                    except Exception as exc:
                        logger.debug("退出 Playwright 上下文清理忽略: %s", exc)
                    self._playwright_cm = None
        finally:
            if self._profile_lock is not None:
                try:
                    self._profile_lock.release()
                finally:
                    self._profile_lock = None

    def _wait_page_dom_quietly(self, page: Any, timeout_ms: int = 10000) -> None:
        wait_load = getattr(page, "wait_for_load_state", None)
        if callable(wait_load):
            try:
                wait_load("domcontentloaded", timeout=timeout_ms)
            except Exception as exc:
                logger.debug("等待页面 DOM 加载完成忽略异常: %s", exc)

    def _eval_readonly(
        self,
        page: Any,
        js: str,
        arg: Any = _UNSET,
        *,
        attempts: int = 4,
    ) -> Any:
        max_tries = max(1, int(attempts))
        for attempt in range(max_tries):
            try:
                if arg is _UNSET:
                    return page.evaluate(js)
                return page.evaluate(js, arg)
            except Exception as exc:
                if attempt + 1 >= max_tries or not _is_navigation_context_error(exc):
                    raise
                logger.warning(
                    "腾讯文档只读求值遇到页面导航上下文重建，等待稳定后重试 (%d/%d, url=%s): %s",
                    attempt + 1,
                    max_tries - 1,
                    getattr(page, "url", ""),
                    exc,
                )
                self._wait_page_dom_quietly(page)
                if self._injected_page is None:
                    self._wait_spreadsheet_app_ready_on_enter(page, 15000)
                time.sleep(0.4)
        raise RuntimeError("只读页面求值重试超限。")

    def _wait_spreadsheet_app_ready_on_enter(self, page: Any, ready_timeout_ms: int) -> None:
        deadline = time.monotonic() + max(5.0, float(ready_timeout_ms) / 1000.0)
        wait_js = """() => {
            const href = String(window.location?.href || '').toLowerCase();
            if (href.includes('passport') || href.includes('accounts.qq.com') || href.includes('/login')) {
                return true;
            }
            const app = window.SpreadsheetApp;
            if (!app || !app.workbook) return false;
            const wm = app.workbook.worksheetManager;
            if (wm && typeof wm.getSheetList === 'function' && (wm.getSheetList() || []).length === 0) {
                return false;
            }
            const readonlyMode = Boolean(app.workbook.isReadOnly && app.workbook.isReadOnly());
            return Boolean(app.behaviorApi || readonlyMode);
        }"""
        while True:
            rem_ms = max(2000, int((deadline - time.monotonic()) * 1000))
            try:
                page.wait_for_function(wait_js, timeout=rem_ms)
                return
            except Exception as exc:
                if not _is_navigation_context_error(exc) or time.monotonic() >= deadline:
                    raise
                logger.warning("腾讯文档进页等待期发生导航重定向，等待新上下文就绪后继续: %s", exc)
                self._wait_page_dom_quietly(page)
                time.sleep(0.3)

    def _ensure_behavior_api_ready(
        self,
        page: Any,
        required_api: str,
        *,
        timeout_sec: float = 12.0,
    ) -> None:
        """在执行写操作前确认 `SpreadsheetApp.behaviorApi.<required_api>` 已就绪并区分只读权限。"""
        probe_js = """({requiredApi}) => {
            const __probeBehaviorApi = true;
            const app = window.SpreadsheetApp;
            const bapi = app?.behaviorApi;
            const keys = bapi && typeof bapi === 'object' ? Object.keys(bapi) : [];
            const ready = Boolean(__probeBehaviorApi && bapi && bapi[requiredApi]);
            return {
                ready,
                has_app: Boolean(app),
                has_workbook: Boolean(app?.workbook),
                has_behavior_api: Boolean(bapi),
                behavior_keys: keys,
                url: String(window.location?.href || ''),
            };
        }"""
        deadline = time.monotonic() + max(0.5, float(timeout_sec))
        last_snap: Dict[str, Any] = {}
        while time.monotonic() < deadline:
            try:
                snap = page.evaluate(probe_js, {"requiredApi": required_api})
                if isinstance(snap, dict):
                    last_snap = snap
                    if snap.get("ready"):
                        return
            except Exception as exc:
                if not _is_navigation_context_error(exc):
                    raise
                self._wait_page_dom_quietly(page)
            time.sleep(0.3)

        url_now = str(last_snap.get("url") or getattr(page, "url", "") or "")
        logger.warning(
            "腾讯文档编辑接口 (%s) 未就绪: url=%s, snap=%s",
            required_api,
            url_now,
            last_snap,
        )
        if _is_login_gate_url(url_now):
            raise PermissionError("腾讯文档会话已失效，需要重新扫码登录。")
        if last_snap.get("has_workbook") or last_snap.get("readonly_hint"):
            raise PermissionError(
                f"腾讯文档编辑接口 ({required_api}) 未就绪，当前扫码账号可能仅有只读查看权限"
                "（请确认该账号拥有表格编辑权限后重试）。"
            )
        raise RuntimeError(f"腾讯文档编辑引擎 ({required_api}) 初始化超时，请稍后重试。")

    def _require_page(self) -> Any:
        if self._page is None:
            raise RuntimeError("TencentDocsSheetDBSession 尚未打开，请使用 with 上下文进入会话。")
        return self._page

    def _assert_sheet_writable(self, sheet_name: str) -> None:
        normalized = str(sheet_name or "").strip()
        if not normalized:
            raise ValueError("工作表名称不能为空。")
        if self.allowed_sheet_names is not None and normalized not in self.allowed_sheet_names:
            raise PermissionError(
                f"写保护白名单拦截: 工作表「{normalized}」不在允许写入列表内 ({sorted(self.allowed_sheet_names)})。"
            )

    def _get_sheet_meta(self, sheet_name: str) -> Dict[str, Any]:
        for item in self.list_sheets_live():
            if item["title"] == sheet_name:
                return item
        raise KeyError(f"远端未找到工作表「{sheet_name}」")

    def list_sheets_live(self) -> List[Dict[str, Any]]:
        page = self._require_page()
        js = """() => {
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            if (!wm) return [];
            const list = wm.getSheetList ? wm.getSheetList() : [];
            return list.map((sh, idx) => ({
                sheet_id: sh.getSheetId ? String(sh.getSheetId()) : '',
                title: sh.getSheetName ? String(sh.getSheetName()) : '',
                index: sh.getIndex ? Number(sh.getIndex()) : idx,
                row_count: sh.getRowCount ? Number(sh.getRowCount()) : 0,
                col_count: sh.getColCount ? Number(sh.getColCount()) : 0,
                sheet_type: sh.getSheetType ? Number(sh.getSheetType()) : 1,
                hidden: sh.getSheetState ? sh.getSheetState() !== 0 && String(sh.getSheetState()).toLowerCase() !== 'visible' : false,
            }));
        }"""
        raw = self._eval_readonly(page, js)
        return list(raw or [])

    def _run_mutation(
        self,
        operation: str,
        sheet_name: str,
        js: str,
        arg: Dict[str, Any],
        *,
        extra_guard_sheets: Optional[List[str]] = None,
        timeout_ms: int = _DEFAULT_MUTATION_TIMEOUT_MS,
        required_api: Optional[str] = None,
    ) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        for extra_name in extra_guard_sheets or []:
            self._assert_sheet_writable(extra_name)

        page = self._require_page()
        if self._injected_page is None and required_api:
            self._ensure_behavior_api_ready(page, required_api, timeout_sec=12.0)
        eval_js = _wrap_async_js_with_timeout(js, timeout_ms) if self._injected_page is None else js
        t0 = time.perf_counter()
        max_nav_tries = 3
        for attempt in range(max_nav_tries):
            try:
                res = page.evaluate(eval_js, arg)
                self._mutation_dispatched_at = time.monotonic()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if isinstance(res, dict) and res.get("ok") is False:
                    return SheetMutationResult(
                        ok=False,
                        operation=operation,
                        sheet_name=sheet_name,
                        elapsed_ms=round(elapsed_ms, 2),
                        error=str(res.get("error") or "远端执行返回失败"),
                        details=dict(res),
                    )
                details = dict(res) if isinstance(res, dict) else {"raw": res}
                return SheetMutationResult(
                    ok=True,
                    operation=operation,
                    sheet_name=sheet_name,
                    elapsed_ms=round(elapsed_ms, 2),
                    verified=True,
                    details=details,
                )
            except Exception as exc:
                if _is_navigation_context_error(exc) and attempt + 1 < max_nav_tries:
                    logger.warning(
                        "腾讯文档写操作 %s (%s) 遇到页面导航上下文重建，等待恢复后重试 (%d/%d): %s",
                        operation,
                        sheet_name,
                        attempt + 1,
                        max_nav_tries - 1,
                        exc,
                    )
                    self._wait_page_dom_quietly(page)
                    if self._injected_page is None:
                        self._wait_spreadsheet_app_ready_on_enter(page, 15000)
                        if required_api:
                            self._ensure_behavior_api_ready(page, required_api, timeout_sec=12.0)
                        time.sleep(0.35)
                    continue
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return SheetMutationResult(
                    ok=False,
                    operation=operation,
                    sheet_name=sheet_name,
                    elapsed_ms=round(elapsed_ms, 2),
                    error=str(exc),
                )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return SheetMutationResult(
            ok=False,
            operation=operation,
            sheet_name=sheet_name,
            elapsed_ms=round(elapsed_ms, 2),
            error="远端写操作因页面上下文重建重试超限",
        )

    # ─── 工作表级 DDL (Create / Rename / Copy / Delete / Color) ────────

    def create_sheet(
        self,
        sheet_name: str,
        *,
        row_count: int = 100,
        col_count: int = 26,
        sheet_index: Optional[int] = None,
    ) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        existing = self.list_sheets_live()
        if any(s["title"] == sheet_name for s in existing):
            return SheetMutationResult(
                ok=False,
                operation="create_sheet",
                sheet_name=sheet_name,
                error=f"已存在同名工作表「{sheet_name}」",
            )

        new_sheet_id = _generate_unique_sheet_id([s["sheet_id"] for s in existing])
        target_index = len(existing) if sheet_index is None else max(0, int(sheet_index))
        js = """async ({sheetId, sheetIndex, sheetName, sheetType, rowCount, colCount}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.sheetApi;
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            if (!api || !wm) return {ok: false, error: 'SpreadsheetApp 未就绪'};
            await api.insertSheet({sheetId, sheetIndex, sheetName, sheetType, rowCount, colCount});
            const created = wm.getSheetBySheetName(sheetName);
            return {
                ok: Boolean(created),
                sheet_id: created ? String(created.getSheetId()) : sheetId,
                index: created ? Number(created.getIndex()) : sheetIndex,
            };
        }"""
        return self._run_mutation(
            "create_sheet",
            sheet_name,
            js,
            {
                "sheetId": new_sheet_id,
                "sheetIndex": target_index,
                "sheetName": sheet_name,
                "sheetType": _SHEET_TYPE_GRID,
                "rowCount": int(row_count),
                "colCount": int(col_count),
            },
            required_api="sheetApi",
        )

    def rename_sheet(self, old_name: str, new_name: str) -> SheetMutationResult:
        self._assert_sheet_writable(old_name)
        self._assert_sheet_writable(new_name)
        meta = self._get_sheet_meta(old_name)
        js = """async ({sheetId, newName}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.sheetApi;
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            await api.renameSheet({sheetId, sheetName: newName});
            const sh = wm.getSheetBySheetId(sheetId);
            return {ok: Boolean(sh && sh.getSheetName() === newName), sheet_id: sheetId, sheet_name: sh?.getSheetName?.() || ''};
        }"""
        return self._run_mutation(
            "rename_sheet",
            new_name,
            js,
            {"sheetId": meta["sheet_id"], "newName": new_name},
            extra_guard_sheets=[old_name],
            required_api="sheetApi",
        )

    def copy_sheet(self, source_name: str, new_name: str) -> SheetMutationResult:
        self._assert_sheet_writable(new_name)
        meta = self._get_sheet_meta(source_name)
        self.ensure_sheet_loaded(source_name, activate=True)
        existing_ids = [s["sheet_id"] for s in self.list_sheets_live()]
        new_sheet_id = _generate_unique_sheet_id(existing_ids)
        js = """async ({sheetId, newSheetId, newSheetName}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.sheetApi;
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            await api.copySheet({sheetId, newSheetId, newSheetName});
            const sh = wm.getSheetBySheetName(newSheetName);
            return {ok: Boolean(sh), new_sheet_id: sh ? String(sh.getSheetId()) : newSheetId};
        }"""
        return self._run_mutation(
            "copy_sheet",
            new_name,
            js,
            {"sheetId": meta["sheet_id"], "newSheetId": new_sheet_id, "newSheetName": new_name},
            required_api="sheetApi",
        )

    def delete_sheet(self, sheet_name: str) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, sheetIndex, sheetName}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.sheetApi;
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            await api.deleteSheet({sheetId, sheetIndex});
            const stillExists = Boolean(wm.getSheetBySheetId(sheetId) || wm.getSheetBySheetName(sheetName));
            return {ok: !stillExists, deleted_sheet_id: sheetId};
        }"""
        return self._run_mutation(
            "delete_sheet",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "sheetIndex": meta["index"], "sheetName": sheet_name},
            required_api="sheetApi",
        )

    def set_tab_color(self, sheet_name: str, rgb_hex: str) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, rgbHex}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.sheetApi;
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            await api.setSheetTabColor({sheetId, tabColor: rgbHex ? {rgb: rgbHex} : null});
            const sh = wm.getSheetBySheetId(sheetId);
            return {ok: true, tab_color: sh?.getTabColor?.() || null};
        }"""
        return self._run_mutation(
            "set_tab_color",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "rgbHex": rgb_hex},
            required_api="sheetApi",
        )

    # ─── 实时直读 (Read) & 懒加载页签激活 ────────────────────────────────

    def _query_sheet_init_state(self, page: Any, sheet_name: str) -> Dict[str, Any]:
        state = self._eval_readonly(
            page,
            """({sheetName}) => {
                const wb = window.SpreadsheetApp?.workbook;
                const wm = wb?.worksheetManager;
                const sh = wm?.getSheetBySheetName?.(sheetName);
                if (!sh) return {found: false};
                return {
                    found: true,
                    sheet_id: String(sh.getSheetId()),
                    is_active: wb?.activeSheetId === sh.getSheetId(),
                    initialized: sh.getIsInitialized ? Boolean(sh.getIsInitialized()) : true,
                };
            }""",
            {"sheetName": sheet_name},
        )
        return dict(state) if isinstance(state, dict) else {"found": False}

    def _is_sheet_ready(self, page: Any, sheet_name: str, want_active: bool) -> bool:
        return bool(
            self._eval_readonly(
                page,
                """({sheetName, wantActive}) => {
                    const wb = window.SpreadsheetApp?.workbook;
                    const wm = wb?.worksheetManager;
                    const sh = wm?.getSheetBySheetName?.(sheetName);
                    if (!sh) return false;
                    const inited = sh.getIsInitialized ? Boolean(sh.getIsInitialized()) : true;
                    const activeOk = !wantActive || wb?.activeSheetId === sh.getSheetId();
                    return inited && activeOk;
                }""",
                {"sheetName": sheet_name, "wantActive": want_active},
            )
        )

    def _wait_sheet_ready(
        self,
        page: Any,
        sheet_name: str,
        *,
        activate: bool,
        deadline: float,
    ) -> bool:
        while time.monotonic() < deadline:
            if self._is_sheet_ready(page, sheet_name, activate):
                return True
            time.sleep(0.15)
        return False

    def _try_click_tab_bar(self, page: Any, sheet_name: str) -> bool:
        try:
            return bool(
                page.evaluate(
                    """({sheetName}) => {
                        const items = Array.from(document.querySelectorAll('.tab-bar-item-title'));
                        const target = items.find(el => (el.innerText || el.textContent || '').trim() === sheetName);
                        if (!target) return false;
                        target.scrollIntoView({block: 'nearest', inline: 'center'});
                        target.click();
                        return true;
                    }""",
                    {"sheetName": sheet_name},
                )
            )
        except Exception as exc:
            logger.debug("点击底栏工作表标签失败 (%s): %s", sheet_name, exc)
            return False

    def _try_activate_sheet_via_js(self, page: Any, sheet_id: str) -> bool:
        if not sheet_id:
            return False
        try:
            return bool(
                page.evaluate(
                    """async ({sheetId}) => {
                        const app = window.SpreadsheetApp;
                        const sheetApi = app?.behaviorApi?.sheetApi;
                        const wb = app?.workbook;
                        const wm = wb?.worksheetManager;
                        if (sheetApi && typeof sheetApi.setActiveSheet === 'function') {
                            try {
                                await sheetApi.setActiveSheet({sheetId});
                                return true;
                            } catch (_errObj) {
                                try {
                                    await sheetApi.setActiveSheet(sheetId);
                                    return true;
                                } catch (_errId) {
                                    // 回退到 workbook / worksheetManager 接口
                                }
                            }
                        }
                        if (wb && typeof wb.setActiveSheetId === 'function') {
                            try {
                                await wb.setActiveSheetId(sheetId);
                                return true;
                            } catch (_errWb) {
                                // 继续尝试 worksheetManager
                            }
                        }
                        if (wm && typeof wm.setActiveSheet === 'function') {
                            try {
                                await wm.setActiveSheet(sheetId);
                                return true;
                            } catch (_errWm) {
                                return false;
                            }
                        }
                        return false;
                    }""",
                    {"sheetId": sheet_id},
                )
            )
        except Exception as exc:
            logger.debug("页内 JS 切换工作表失败 (sheet_id=%s): %s", sheet_id, exc)
            return False

    def _try_activate_sheet_via_menu(self, page: Any, sheet_name: str) -> bool:
        try:
            opened = bool(
                page.evaluate(
                    """() => {
                        const btnSelector = '.sheet-list-btn, .all-sheets-btn, [class*="sheet-menu"], [data-testid*="sheet-list"]';
                        const candidates = Array.from(document.querySelectorAll(btnSelector));
                        const btn = candidates.find(el => {
                            const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
                            return rect && rect.width > 0 && rect.height > 0;
                        }) || candidates[0];
                        if (!btn) return false;
                        btn.click();
                        return true;
                    }"""
                )
            )
        except Exception as exc:
            logger.debug("展开工作表目录按钮失败 (%s): %s", sheet_name, exc)
            return False
        if not opened:
            return False

        menu_deadline = time.monotonic() + 1.5
        while time.monotonic() < menu_deadline:
            try:
                clicked = bool(
                    page.evaluate(
                        """({sheetName}) => {
                            const menuSelector = [
                                '[role="menuitem"]',
                                '[role="option"]',
                                '[class*="sheet-list"] li',
                                '[class*="sheet-menu"] li',
                                '[class*="sheet-list"] [class*="item"]',
                                '[class*="sheet-menu"] [class*="item"]',
                                '[class*="menu-item"]',
                                '[class*="sheet-item"]',
                                '[class*="dropdown"] li',
                                '.dui-menu-item',
                            ].join(', ');
                            const items = Array.from(document.querySelectorAll(menuSelector));
                            const matched = items.filter(el => {
                                if (el.classList && el.classList.contains('tab-bar-item-title')) return false;
                                const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
                                if (!rect || rect.width <= 0 || rect.height <= 0) return false;
                                return (el.innerText || el.textContent || '').trim() === sheetName;
                            });
                            if (!matched.length) return false;
                            const target = matched[matched.length - 1];
                            target.scrollIntoView({block: 'nearest', inline: 'nearest'});
                            target.click();
                            return true;
                        }""",
                        {"sheetName": sheet_name},
                    )
                )
            except Exception as exc:
                logger.debug("点击工作表目录菜单项失败 (%s): %s", sheet_name, exc)
                return False
            if clicked:
                return True
            time.sleep(0.15)
        return False

    def _probe_sheet_row_signature(self, page: Any, sheet_name: str) -> Tuple[int, int, int]:
        """探测工作表核心列已水合的非空行签名：(非空行数, 末个非空行号, 首行有效列数)。"""
        js = """({sheetName}) => {
            const __probeSignature = true;
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            const sh = wm?.getSheetBySheetName?.(sheetName);
            if (!sh || !__probeSignature) return {found: false};
            const actualRows = Number(sh.getRowCount() || 0);
            const scanRows = Math.min(actualRows, 2000);
            const scanCols = Math.min(Number(sh.getColCount() || 0), 8);
            let nonEmptyRows = 0;
            let lastRow = -1;
            let headerCols = 0;
            for (let r = 0; r < scanRows; r++) {
                let rowHit = false;
                for (let c = 0; c < scanCols; c++) {
                    const cell = sh.getCellDataAtPosition(r, c);
                    const rv = cell && cell.value !== undefined && cell.value !== null ? cell.value : '';
                    const fv = cell && cell.formattedValue;
                    const fvStr = (fv && typeof fv === 'object') ? (fv.value ?? '') : (fv ?? '');
                    if (rv !== '' || String(fvStr).trim() !== '') {
                        rowHit = true;
                        if (r === 0) headerCols += 1;
                    }
                }
                if (rowHit) {
                    nonEmptyRows += 1;
                    lastRow = r;
                }
            }
            return {found: true, non_empty_rows: nonEmptyRows, last_row: lastRow, header_cols: headerCols};
        }"""
        res = self._eval_readonly(page, js, {"sheetName": sheet_name})
        if not isinstance(res, dict) or not res.get("found"):
            return (0, -1, 0)
        raw_last_row = res.get("last_row")
        last_row = -1 if raw_last_row is None else int(raw_last_row)
        return (
            int(res.get("non_empty_rows") or 0),
            last_row,
            int(res.get("header_cols") or 0),
        )

    def _wait_sheet_data_stable(
        self,
        page: Any,
        sheet_name: str,
        *,
        timeout_sec: float = 4.0,
    ) -> None:
        """等待懒加载页签的数据模型完成异步水合，避免刚切页时只读到前几行而误判末行。"""
        start = time.monotonic()
        deadline = start + max(0.5, float(timeout_sec))
        prev_sig: Optional[Tuple[int, int, int]] = None
        same_count = 0
        while time.monotonic() < deadline:
            sig = self._probe_sheet_row_signature(page, sheet_name)
            if sig == prev_sig:
                same_count += 1
            else:
                same_count = 0
                prev_sig = sig
            # 有实数据（>1行，即超出仅表头）且连续两次探测签名稳定，或持续空表超过 1 秒则放行
            if same_count >= 1 and (sig[0] > 1 or (time.monotonic() - start) >= 1.0):
                return
            time.sleep(0.25)

    def ensure_sheet_loaded(self, sheet_name: str, *, activate: bool = False, timeout_sec: float = 10.0) -> bool:
        """确保指定工作表已触发前端懒加载初始化；`activate=True` 时同时切换为当前视图激活页签。"""
        page = self._require_page()
        state = self._query_sheet_init_state(page, sheet_name)
        if not state.get("found"):
            raise KeyError(f"远端未找到工作表「{sheet_name}」")
        if state.get("initialized") and (not activate or state.get("is_active")):
            return True

        was_uninitialized = not state.get("initialized")
        deadline = time.monotonic() + max(0.5, float(timeout_sec))
        ready = False
        if self._try_click_tab_bar(page, sheet_name):
            ready = self._wait_sheet_ready(page, sheet_name, activate=activate, deadline=deadline)
        else:
            # 回退 (a): 页内 JS 直接调用 sheetApi / workbook / worksheetManager 切换目标 sheet_id
            sheet_id = str(state.get("sheet_id") or "")
            if self._try_activate_sheet_via_js(page, sheet_id):
                js_deadline = min(deadline, time.monotonic() + min(2.0, float(timeout_sec) * 0.3))
                ready = self._wait_sheet_ready(page, sheet_name, activate=activate, deadline=js_deadline)

            # 回退 (b): 点击底栏/左下角工作表目录按钮并精确点击目标工作表菜单项
            if not ready and self._try_activate_sheet_via_menu(page, sheet_name):
                ready = self._wait_sheet_ready(page, sheet_name, activate=activate, deadline=deadline)

        if ready and was_uninitialized and self._injected_page is None:
            remaining = max(1.0, deadline - time.monotonic())
            self._wait_sheet_data_stable(page, sheet_name, timeout_sec=min(4.0, remaining))
        return ready

    def read_cell_live(self, sheet_name: str, row: int, col: int) -> Dict[str, Any]:
        if not self.ensure_sheet_loaded(sheet_name, activate=False):
            raise RuntimeError(f"工作表「{sheet_name}」未能完成前端懒加载初始化，已中止读写以防误判空表。")
        page = self._require_page()
        js = """({sheetName, row, col}) => {
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            const sh = wm?.getSheetBySheetName?.(sheetName);
            if (!sh) return {found: false};
            const data = sh.getCellDataAtPosition(row, col);
            return {found: true, data: data || null};
        }"""
        res = self._eval_readonly(page, js, {"sheetName": sheet_name, "row": int(row), "col": int(col)})
        if not res or not res.get("found"):
            raise KeyError(f"远端未找到工作表「{sheet_name}」")
        raw_val, fmt_val = _extract_cell_raw_and_formatted(res.get("data"))
        display_val = fmt_val[1:] if fmt_val.startswith("'") else fmt_val
        return {
            "row": int(row),
            "col": int(col),
            "raw": raw_val,
            "formatted": fmt_val,
            "display": display_val,
        }

    def read_cells_batch_live(
        self,
        sheet_name: str,
        coords: Sequence[Tuple[int, int]],
    ) -> Dict[Tuple[int, int], Dict[str, Any]]:
        """批量读取同工作表多个指定坐标的实时显示值，消除 N+1 跨进程 CDP 往返。"""
        unique_coords = list(dict.fromkeys((int(r), int(c)) for r, c in coords))
        if not unique_coords:
            return {}
        if self._injected_page is not None:
            return {
                (r, c): self.read_cell_live(sheet_name, r, c)
                for r, c in unique_coords
            }
        if not self.ensure_sheet_loaded(sheet_name, activate=False):
            raise RuntimeError(f"工作表「{sheet_name}」未能完成前端懒加载初始化，已中止读写以防误判空表。")
        page = self._require_page()
        js = """({sheetName, coords}) => {
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            const sh = wm?.getSheetBySheetName?.(sheetName);
            if (!sh) return {found: false};
            const items = coords.map(([r, c]) => ({
                row: r,
                col: c,
                data: sh.getCellDataAtPosition(r, c) || null,
            }));
            return {found: true, items};
        }"""
        res = self._eval_readonly(
            page,
            js,
            {"sheetName": sheet_name, "coords": [[r, c] for r, c in unique_coords]},
        )
        if not res or not res.get("found"):
            raise KeyError(f"远端未找到工作表「{sheet_name}」")
        result_map: Dict[Tuple[int, int], Dict[str, Any]] = {}
        for item in list(res.get("items") or []):
            r = int(item.get("row", 0))
            c = int(item.get("col", 0))
            raw_val, fmt_val = _extract_cell_raw_and_formatted(item.get("data"))
            display_val = fmt_val[1:] if fmt_val.startswith("'") else fmt_val
            result_map[(r, c)] = {
                "row": r,
                "col": c,
                "raw": raw_val,
                "formatted": fmt_val,
                "display": display_val,
            }
        return result_map

    def wait_cell_formula_value(
        self,
        sheet_name: str,
        row: int,
        col: int,
        *,
        expected: Optional[str] = None,
        timeout_sec: float = 8.0,
    ) -> Dict[str, Any]:
        """轮询等待官方前端公式引擎 `formulaCalcService` 回填单元格计算结果。"""
        deadline = time.monotonic() + max(0.5, float(timeout_sec))
        latest = self.read_cell_live(sheet_name, row, col)
        while time.monotonic() < deadline:
            fmt = str(latest.get("display") or latest.get("formatted") or "").strip()
            is_unsettled_formula = not fmt or "formulaCalcData" in fmt
            if not is_unsettled_formula:
                if expected is None or fmt == str(expected).strip():
                    return {**latest, "settled": True}
            time.sleep(0.3)
            latest = self.read_cell_live(sheet_name, row, col)
        fmt = str(latest.get("display") or latest.get("formatted") or "").strip()
        settled = bool(fmt) and "formulaCalcData" not in fmt and (expected is None or fmt == str(expected).strip())
        return {**latest, "settled": settled}

    def _probe_unloaded_wide_cols(
        self,
        page: Any,
        sheet_name: str,
        probe_cols: Sequence[int],
    ) -> List[int]:
        if not probe_cols:
            return []
        res = self._eval_readonly(
            page,
            """({sheetName, probeCols}) => {
                /* needs_wide_load */
                const sh = window.SpreadsheetApp?.workbook?.worksheetManager?.getSheetBySheetName?.(sheetName);
                if (!sh) return [];
                const sampleRows = [0, 1, 2, 5, 10];
                const missing = [];
                for (const col of probeCols) {
                    let hasAny = false;
                    for (const row of sampleRows) {
                        if (sh.getCellDataAtPosition(row, col) != null) {
                            hasAny = true;
                            break;
                        }
                    }
                    if (!hasAny) {
                        missing.push(col);
                    }
                }
                return missing;
            }""",
            {"sheetName": sheet_name, "probeCols": [int(c) for c in probe_cols]},
        )
        return [int(c) for c in res] if isinstance(res, list) else []

    def _jump_to_cell_for_lazy_load(
        self,
        page: Any,
        sheet_name: str,
        row_idx: int,
        col_idx: int,
    ) -> bool:
        """通过名称框或页内视图滚动接口跳转至目标行列以触发懒加载分片（支持企业版多形态 DOM 兜底）。"""
        a1_ref = f"{_col_index_to_a1(max(0, int(col_idx)))}{max(1, int(row_idx) + 1)}"
        selectors = (
            "input.bar-label",
            "[class*='bar-label'] input",
            "[class*='name-box'] input",
            "[data-testid*='name-box'] input",
            "input[aria-label*='名称']",
        )
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                loc.click(timeout=2500)
                loc.fill(a1_ref)
                loc.press("Enter")
                return True
            except Exception as exc:
                logger.debug("候选名称框 %s 跳转未命中 (%s): %s", selector, a1_ref, exc)
                continue

        # 名称框均不可用时，降级调用 SpreadsheetApp 视图滚动 / 选区接口唤醒懒加载分片
        try:
            scrolled = self._eval_readonly(
                page,
                """({sheetName, row, col}) => {
                    /* __scrollToLazyCell */
                    const app = window.SpreadsheetApp;
                    const wm = app?.workbook?.worksheetManager;
                    const sh = wm?.getSheetBySheetName?.(sheetName);
                    if (!sh) return false;
                    const sheetId = String(sh.getSheetId());
                    let moved = false;
                    try {
                        if (typeof sh.scrollTo === 'function') {
                            sh.scrollTo(row, col);
                            moved = true;
                        }
                    } catch (_e1) {}
                    try {
                        const view = app?.view;
                        if (view && typeof view.scrollToCell === 'function') {
                            view.scrollToCell(row, col);
                            moved = true;
                        } else if (view && typeof view.scrollTo === 'function') {
                            view.scrollTo({rowIndex: row, colIndex: col, sheetId});
                            moved = true;
                        }
                    } catch (_e2) {}
                    try {
                        const selApi = app?.behaviorApi?.selectionApi;
                        if (selApi && typeof selApi.select === 'function') {
                            selApi.select({sheetId, rowIndex: row, colIndex: col});
                            moved = true;
                        }
                    } catch (_e3) {}
                    return moved;
                }""",
                {"sheetName": sheet_name, "row": max(0, int(row_idx)), "col": max(0, int(col_idx))},
            )
            if scrolled:
                return True
        except Exception as exc:
            logger.warning("懒加载跳转降级脚本失败 (%s %s): %s", sheet_name, a1_ref, exc)
            return False

        logger.warning("腾讯文档工作表「%s」无法定位名称框或滚动接口跳转至 %s，分片可能未完全加载。", sheet_name, a1_ref)
        return False

    def _ensure_wide_columns_loaded(
        self,
        page: Any,
        sheet_name: str,
        *,
        actual_cols: int,
        max_cols: int,
    ) -> bool:
        """腾讯文档宽表按横向分片懒加载；探测并唤醒超出 32 列视口的未加载分片。"""
        target_cols = min(int(actual_cols), int(max_cols))
        if target_cols <= 32:
            return False
        probe_cols = list(range(32, target_cols, 32))
        missing_cols = self._probe_unloaded_wide_cols(page, sheet_name, probe_cols)
        if not missing_cols:
            return False

        self.ensure_sheet_loaded(sheet_name, activate=True)
        tried_chunks: set[int] = set()
        attempts = 0
        max_attempts = max(len(probe_cols) + 1, 8)
        while missing_cols and attempts < max_attempts:
            chunk_start = (
                missing_cols[-1]
                if attempts == 0 and missing_cols[-1] not in tried_chunks
                else next((c for c in missing_cols if c not in tried_chunks), None)
            )
            if chunk_start is None:
                break
            tried_chunks.add(chunk_start)
            attempts += 1
            jump_col = chunk_start if attempts == 1 else min(target_cols - 1, chunk_start + 15)
            if not self._jump_to_cell_for_lazy_load(page, sheet_name, 0, jump_col):
                incomplete_set = getattr(self, "_lazy_load_incomplete_sheets", None)
                if isinstance(incomplete_set, set):
                    incomplete_set.add(sheet_name)
                break
            deadline = time.monotonic() + (1.6 if attempts == 1 else 0.9)
            while time.monotonic() < deadline:
                if chunk_start not in self._probe_unloaded_wide_cols(page, sheet_name, [chunk_start]):
                    break
                time.sleep(0.15)
            missing_cols = [c for c in self._probe_unloaded_wide_cols(page, sheet_name, probe_cols) if c not in tried_chunks]
        return True

    def _probe_unloaded_tall_rows(
        self,
        page: Any,
        sheet_name: str,
        probe_rows: Sequence[int],
    ) -> List[int]:
        if not probe_rows:
            return []
        res = self._eval_readonly(
            page,
            """({sheetName, probeRows}) => {
                /* needs_tall_load */
                const sh = window.SpreadsheetApp?.workbook?.worksheetManager?.getSheetBySheetName?.(sheetName);
                if (!sh) return [];
                const sampleCols = [0, 1, 2, 3, 4];
                const missing = [];
                for (const row of probeRows) {
                    let hasAny = false;
                    for (const col of sampleCols) {
                        if (sh.getCellDataAtPosition(row, col) != null) {
                            hasAny = true;
                            break;
                        }
                    }
                    if (!hasAny) {
                        missing.push(row);
                    }
                }
                return missing;
            }""",
            {"sheetName": sheet_name, "probeRows": [int(r) for r in probe_rows]},
        )
        return [int(r) for r in res] if isinstance(res, list) else []

    def _ensure_tall_rows_loaded(
        self,
        page: Any,
        sheet_name: str,
        *,
        actual_rows: int,
        max_rows: Optional[int],
    ) -> bool:
        """腾讯文档长表按纵向 256 行分片懒加载；探测并唤醒超出首屏 256 行的真实数据分片。"""
        scan_cap = _DEFAULT_READ_SCAN_LIMIT if max_rows is None else max(0, int(max_rows))
        target_rows = min(int(actual_rows), scan_cap)
        if target_rows <= 256:
            return False
        probe_rows = list(range(256, target_rows, 256))
        missing_rows = self._probe_unloaded_tall_rows(page, sheet_name, probe_rows)
        if not missing_rows:
            return False

        self.ensure_sheet_loaded(sheet_name, activate=True)
        tried: set[int] = set()
        empty_streak = 0
        for row_idx in probe_rows:
            if row_idx not in missing_rows or row_idx in tried:
                empty_streak = 0
                continue
            tried.add(row_idx)
            jump_row = min(target_rows - 1, row_idx + 170)
            if not self._jump_to_cell_for_lazy_load(page, sheet_name, jump_row, 0):
                incomplete_set = getattr(self, "_lazy_load_incomplete_sheets", None)
                if isinstance(incomplete_set, set):
                    incomplete_set.add(sheet_name)
                break
            loaded = False
            deadline = time.monotonic() + (1.5 if len(tried) == 1 else 0.9)
            while time.monotonic() < deadline:
                if row_idx not in self._probe_unloaded_tall_rows(page, sheet_name, [row_idx]):
                    loaded = True
                    break
                time.sleep(0.15)
            # 容忍局部空段，仅在连续 3 个分片(768行)唤醒后均全空时判定数据已彻底结束
            if not loaded:
                empty_streak += 1
                if empty_streak >= 3:
                    break
            else:
                empty_streak = 0
            missing_rows = [r for r in self._probe_unloaded_tall_rows(page, sheet_name, probe_rows) if r not in tried]
            if not missing_rows:
                break
        return True

    def read_sheet_live(
        self,
        sheet_name: str,
        *,
        max_rows: Optional[int] = None,
        max_cols: int = 40,
        wait_stable: bool = False,
    ) -> Dict[str, Any]:
        if not self.ensure_sheet_loaded(sheet_name, activate=False):
            raise RuntimeError(f"工作表「{sheet_name}」未能完成前端懒加载初始化，已中止读写以防误判空表。")
        page = self._require_page()
        if wait_stable and self._injected_page is None:
            self._wait_sheet_data_stable(page, sheet_name, timeout_sec=4.0)
        if self._injected_page is None:
            incomplete_set = getattr(self, "_lazy_load_incomplete_sheets", None)
            if isinstance(incomplete_set, set):
                incomplete_set.discard(sheet_name)
            meta = self._get_sheet_meta(sheet_name)
            actual_rows = int(meta.get("row_count") or 0)
            actual_cols = int(meta.get("col_count") or 0)
            if int(max_cols) > 32 and actual_cols > 32:
                self._ensure_wide_columns_loaded(
                    page,
                    sheet_name,
                    actual_cols=actual_cols,
                    max_cols=int(max_cols),
                )
            if actual_rows > 256:
                self._ensure_tall_rows_loaded(
                    page,
                    sheet_name,
                    actual_rows=actual_rows,
                    max_rows=max_rows,
                )
        js = """({sheetName, maxRows, maxCols, defaultLimit, emptyStopRows}) => {
            const wm = window.SpreadsheetApp?.workbook?.worksheetManager;
            const sh = wm?.getSheetBySheetName?.(sheetName);
            if (!sh) return {found: false};
            const actualRows = Number(sh.getRowCount() || 0);
            const scanLimit = (maxRows === null || maxRows === undefined) ? defaultLimit : Math.max(0, Number(maxRows));
            const scanRows = Math.min(actualRows, scanLimit);
            const totalC = Math.min(Number(sh.getColCount() || 0), maxCols);
            const rawGrid = [];
            const fmtGrid = [];
            let maxNonEmptyRow = -1;
            let maxNonEmptyCol = -1;
            let maxUsedCol = -1;
            let consecutiveEmptyRows = 0;
            let earlyStopped = false;
            for (let r = 0; r < scanRows; r++) {
                const rawRow = [];
                const fmtRow = [];
                let rowHasVal = false;
                for (let c = 0; c < totalC; c++) {
                    const cell = sh.getCellDataAtPosition(r, c);
                    if (r === 0 && cell && typeof cell === 'object' && c > maxUsedCol) {
                        maxUsedCol = c;
                    }
                    let rv = cell && cell.value !== undefined && cell.value !== null ? cell.value : '';
                    if (rv && typeof rv === 'object' && 'formulaResult' in rv) {
                        const fr = rv.formulaResult || {};
                        rv = fr.value !== undefined && fr.value !== null ? fr.value : '';
                    }
                    const fvObj = cell ? cell.formattedValue : undefined;
                    let fv = '';
                    if (fvObj && typeof fvObj === 'object' && fvObj.value !== undefined && fvObj.value !== null) {
                        fv = String(fvObj.value);
                    } else if (fvObj !== undefined && fvObj !== null && typeof fvObj !== 'object') {
                        fv = String(fvObj);
                    } else if (rv !== '') {
                        fv = String(rv);
                    }
                    if (
                        fv.length >= 2 &&
                        fv[0] === "'" &&
                        (fv[1] === '+' || fv[1] === '-' || fv[1] === '=') &&
                        String(rv) === fv
                    ) {
                        fv = fv.slice(1);
                    }
                    rawRow.push(rv);
                    fmtRow.push(fv);
                    if (rv !== '' || fv !== '') {
                        rowHasVal = true;
                        if (c > maxNonEmptyCol) maxNonEmptyCol = c;
                    }
                }
                rawGrid.push(rawRow);
                fmtGrid.push(fmtRow);
                if (rowHasVal) {
                    maxNonEmptyRow = r;
                    consecutiveEmptyRows = 0;
                } else {
                    consecutiveEmptyRows += 1;
                    if (maxNonEmptyRow >= 0 && consecutiveEmptyRows >= emptyStopRows) {
                        earlyStopped = true;
                        break;
                    }
                }
            }
            const trimmedRaw = maxNonEmptyRow < 0 ? [] : rawGrid.slice(0, maxNonEmptyRow + 1).map(r => r.slice(0, maxNonEmptyCol + 1));
            const trimmedFmt = maxNonEmptyRow < 0 ? [] : fmtGrid.slice(0, maxNonEmptyRow + 1).map(r => r.slice(0, maxNonEmptyCol + 1));
            return {
                found: true,
                sheet_id: String(sh.getSheetId()),
                row_count: actualRows,
                col_count: Number(sh.getColCount() || 0),
                scan_rows: scanRows,
                early_stopped: earlyStopped,
                truncated: (!earlyStopped) && (actualRows > scanRows),
                used_cols: Math.max(maxNonEmptyCol + 1, maxUsedCol + 1),
                raw_grid: trimmedRaw,
                formatted_grid: trimmedFmt,
            };
        }"""
        res = self._eval_readonly(
            page,
            js,
            {
                "sheetName": sheet_name,
                "maxRows": int(max_rows) if max_rows is not None else None,
                "maxCols": int(max_cols),
                "defaultLimit": _DEFAULT_READ_SCAN_LIMIT,
                "emptyStopRows": _TRAILING_EMPTY_STOP_ROWS,
            },
        )
        if not res or not res.get("found"):
            raise KeyError(f"远端未找到工作表「{sheet_name}」")
        actual_rows = int(res.get("row_count") or 0)
        raw_grid = list(res.get("raw_grid") or [])
        if "truncated" in res:
            truncated = bool(res.get("truncated"))
        else:
            scan_limit = _DEFAULT_READ_SCAN_LIMIT if max_rows is None else max(0, int(max_rows))
            truncated = bool(actual_rows > scan_limit and len(raw_grid) >= scan_limit)
        if not truncated and sheet_name in getattr(self, "_lazy_load_incomplete_sheets", ()):
            truncated = True
        raw_fmt_grid = list(res.get("formatted_grid") or [])
        fmt_grid = [
            [
                self._strip_display_formula_quote(
                    raw_grid[r_i][c_i] if r_i < len(raw_grid) and c_i < len(raw_grid[r_i]) else None,
                    cell_val,
                )
                for c_i, cell_val in enumerate(fmt_row)
            ]
            for r_i, fmt_row in enumerate(raw_fmt_grid)
        ]
        headers = [str(c) for c in fmt_grid[0]] if fmt_grid else []
        return {
            "sheet_id": str(res.get("sheet_id") or ""),
            "sheet_name": sheet_name,
            "sheet_row_count": actual_rows,
            "sheet_col_count": int(res.get("col_count") or 0),
            "non_empty_rows": len(raw_grid),
            "non_empty_cols": len(headers),
            "used_cols": max(len(headers), int(res.get("used_cols") or 0)),
            "truncated": truncated,
            "headers": headers,
            "raw_grid": raw_grid,
            "formatted_grid": fmt_grid,
        }

    @staticmethod
    def _strip_display_formula_quote(raw_val: Any, fmt_val: Any) -> Any:
        """统一剥离公式前缀纯文本转义用前导单引号（仅当 raw/fmt 一致时），与 read_cell_live 语义对齐。"""
        if not isinstance(fmt_val, str):
            return fmt_val
        if len(fmt_val) >= 2 and fmt_val[0] == "'" and fmt_val[1] in ("+", "-", "="):
            raw_text = "" if raw_val is None else str(raw_val)
            if raw_text == fmt_val or raw_text == "":
                return fmt_val[1:]
        return fmt_val

    # ─── 单元格 & 行记录级 CRUD ────────────────────────────────────────

    def _dispatch_range_values(
        self,
        sheet_name: str,
        sheet_id: str,
        chunk: Sequence[CellUpdate],
    ) -> SheetMutationResult:
        payload_items = [
            {
                "rowIndex": u.row,
                "colIndex": u.col,
                "userEnterValue": _normalize_cell_write_value(u.value),
            }
            for u in chunk
        ]
        js = """async ({sheetId, rangeValues}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.cellApi;
            await api.setRangeValue({sheetId, rangeValues});
            return {ok: true, updated_cells: rangeValues.length};
        }"""
        return self._run_mutation(
            "batch_set_cells",
            sheet_name,
            js,
            {"sheetId": sheet_id, "rangeValues": payload_items},
            required_api="cellApi",
        )

    @staticmethod
    def _build_formula_prefixed_text_chunk(chunk: Sequence[CellUpdate]) -> Optional[List[CellUpdate]]:
        """对以 + / - / = 开头的字符串统一附加前导单引号按纯文本重写，消除逐格二分雪崩。"""
        has_formula_prefix = False
        rewritten: List[CellUpdate] = []
        for item in chunk:
            val = item.value
            if isinstance(val, str) and val and val[0] in ("+", "-", "="):
                has_formula_prefix = True
                rewritten.append(CellUpdate(row=item.row, col=item.col, value=f"'{val}"))
            else:
                rewritten.append(item)
        return rewritten if has_formula_prefix else None

    def _write_cell_chunk_adaptive(
        self,
        sheet_name: str,
        sheet_id: str,
        chunk: Sequence[CellUpdate],
        *,
        activated_once: bool = False,
        quoted_retried: bool = False,
    ) -> SheetMutationResult:
        """下发单元格分片；遇远端引擎异常（公式符拦截/大包拒绝）先整批转义纯文本重试，必要时二分拆批降级。"""
        res = self._dispatch_range_values(sheet_name, sheet_id, chunk)
        if res.ok:
            return res

        # JS 侧显式返回 {ok: false, error: ...} 属于确定性业务/断网失败，快速返回以保障上层事务回滚
        if res.details.get("ok") is False:
            return res

        # 真实页面首次失败时先激活目标页签并短暂退避重试，兼容非活跃页签或瞬态协同限流
        if not activated_once and self._injected_page is None:
            logger.warning(
                "腾讯文档写入工作表「%s」批次(%d格)失败，尝试激活页签并重试: %s",
                sheet_name,
                len(chunk),
                res.error,
            )
            try:
                self.ensure_sheet_loaded(sheet_name, activate=True)
            except Exception as act_exc:
                logger.debug("激活工作表「%s」失败忽略: %s", sheet_name, act_exc)
            time.sleep(0.25)
            retry_res = self._dispatch_range_values(sheet_name, sheet_id, chunk)
            if retry_res.ok or retry_res.details.get("ok") is False:
                return retry_res
            res = retry_res

        if len(chunk) > 1 and not quoted_retried:
            quoted_chunk = self._build_formula_prefixed_text_chunk(chunk)
            if quoted_chunk is not None:
                quoted_res = self._dispatch_range_values(sheet_name, sheet_id, quoted_chunk)
                if quoted_res.ok:
                    return SheetMutationResult(
                        ok=True,
                        operation="batch_set_cells",
                        sheet_name=sheet_name,
                        elapsed_ms=round(quoted_res.elapsed_ms, 2),
                        verified=True,
                        details={"updated_cells": len(chunk), "quoted_formula_prefix": True},
                    )
                if quoted_res.details.get("ok") is False:
                    return quoted_res
                quoted_retried = True

        if len(chunk) > 1:
            mid = len(chunk) // 2
            logger.warning(
                "腾讯文档写入工作表「%s」批次(%d格)被拒绝，自动对半拆批(%d + %d)重试: %s",
                sheet_name,
                len(chunk),
                mid,
                len(chunk) - mid,
                res.error,
            )
            left = self._write_cell_chunk_adaptive(
                sheet_name,
                sheet_id,
                chunk[:mid],
                activated_once=True,
                quoted_retried=False,
            )
            if not left.ok:
                return left
            if self._injected_page is None:
                time.sleep(0.06)
            right = self._write_cell_chunk_adaptive(
                sheet_name,
                sheet_id,
                chunk[mid:],
                activated_once=True,
                quoted_retried=False,
            )
            if not right.ok:
                return right
            return SheetMutationResult(
                ok=True,
                operation="batch_set_cells",
                sheet_name=sheet_name,
                elapsed_ms=round(left.elapsed_ms + right.elapsed_ms, 2),
                verified=True,
                details={"updated_cells": len(chunk), "split_recovered": True},
            )

        only = chunk[0]
        # 若字符串以公式前缀符号（+ / - / =）开头被表格引擎拒绝，加前导单引号按纯文本回退写入
        if (
            isinstance(only.value, str)
            and only.value
            and only.value[0] in ("+", "-", "=")
        ):
            text_update = CellUpdate(row=only.row, col=only.col, value=f"'{only.value}")
            quoted_res = self._dispatch_range_values(sheet_name, sheet_id, [text_update])
            if quoted_res.ok:
                return quoted_res

        raw_err = str(res.error or "远端拒绝写入")
        return SheetMutationResult(
            ok=False,
            operation="batch_set_cells",
            sheet_name=sheet_name,
            elapsed_ms=round(res.elapsed_ms, 2),
            error=_format_single_cell_write_error(sheet_name, only, raw_err),
            details={
                "failed_cell": _cell_to_a1(only.row, only.col),
                "row": only.row,
                "col": only.col,
                "raw_error": raw_err,
            },
        )

    def _prepare_sheet_for_write(self, sheet_name: str) -> None:
        self._assert_sheet_writable(sheet_name)
        if self._injected_page is None:
            self.ensure_sheet_loaded(sheet_name, activate=True)

    def batch_set_cells(self, sheet_name: str, updates: List[CellUpdate]) -> SheetMutationResult:
        self._prepare_sheet_for_write(sheet_name)
        if not updates:
            return SheetMutationResult(ok=True, operation="batch_set_cells", sheet_name=sheet_name, verified=True)
        meta = self._get_sheet_meta(sheet_name)
        row_count = int(meta.get("row_count") or 0)
        col_count = int(meta.get("col_count") or 0)
        max_target_row = max(int(u.row) for u in updates)
        max_target_col = max(int(u.col) for u in updates)
        if row_count > 0 and max_target_row >= row_count:
            expand_res = self.insert_rows(
                sheet_name,
                row_count - 1,
                max_target_row - row_count + 50,
                direction="after",
            )
            if not expand_res.ok:
                return SheetMutationResult(
                    ok=False,
                    operation="batch_set_cells",
                    sheet_name=sheet_name,
                    error=f"自动扩行失败: {expand_res.error}",
                    details={"expand_result": expand_res.model_dump()},
                )
        if col_count > 0 and max_target_col >= col_count:
            expand_col_res = self.insert_cols(
                sheet_name,
                col_count - 1,
                max_target_col - col_count + 8,
                position="after",
            )
            if not expand_col_res.ok:
                return SheetMutationResult(
                    ok=False,
                    operation="batch_set_cells",
                    sheet_name=sheet_name,
                    error=f"自动扩列失败: {expand_col_res.error}",
                    details={"expand_col_result": expand_col_res.model_dump()},
                )

        sheet_id = str(meta["sheet_id"])
        total_elapsed = 0.0
        split_recovered = False
        for start in range(0, len(updates), _DEFAULT_BATCH_CELL_LIMIT):
            chunk = updates[start : start + _DEFAULT_BATCH_CELL_LIMIT]
            chunk_res = self._write_cell_chunk_adaptive(sheet_name, sheet_id, chunk)
            total_elapsed += chunk_res.elapsed_ms
            if not chunk_res.ok:
                return chunk_res
            if chunk_res.details.get("split_recovered"):
                split_recovered = True
            if self._injected_page is None and start + _DEFAULT_BATCH_CELL_LIMIT < len(updates):
                time.sleep(0.08)

        return SheetMutationResult(
            ok=True,
            operation="batch_set_cells",
            sheet_name=sheet_name,
            elapsed_ms=round(total_elapsed, 2),
            verified=True,
            details={"updated_cells": len(updates), "split_recovered": split_recovered},
        )

    def set_cell(self, sheet_name: str, row: int, col: int, value: Any) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, rowIndex, colIndex, userEnterValue}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.cellApi;
            await api.setSingleValue({sheetId, rowIndex, colIndex, userEnterValue});
            return {ok: true, row: rowIndex, col: colIndex};
        }"""
        res = self._run_mutation(
            "set_cell",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "rowIndex": int(row), "colIndex": int(col), "userEnterValue": value},
            required_api="cellApi",
        )
        if res.ok:
            return res
        # 若 setSingleValue 要求快照参数，平滑回退到 setRangeValue 单格
        fallback = self.batch_set_cells(sheet_name, [CellUpdate(row=row, col=col, value=value)])
        fallback.operation = "set_cell"
        fallback.details["fallback_from_single"] = res.error
        return fallback

    def set_cell_via_editor(self, sheet_name: str, row: int, col: int, text: str) -> SheetMutationResult:
        """通过界面名称框定位 + 富文本公式栏输入，触发腾讯文档公式解析与前导零文本转换。"""
        self._assert_sheet_writable(sheet_name)
        t0 = time.perf_counter()
        try:
            self.ensure_sheet_loaded(sheet_name, activate=True)
            page = self._require_page()
            a1_ref = _cell_to_a1(row, col)
            name_box = page.locator("input.bar-label").first
            name_box.click(timeout=5000)
            name_box.fill(a1_ref)
            name_box.press("Enter")
            time.sleep(0.25)

            editor = page.locator("#alloy-simple-text-editor").first
            editor.click(timeout=5000)
            page.keyboard.press("Control+a")
            page.keyboard.press("Backspace")
            if text:
                page.keyboard.type(text, delay=5)
            page.keyboard.press("Enter")
            time.sleep(0.55)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            cell_read = self.read_cell_live(sheet_name, row, col)
            return SheetMutationResult(
                ok=True,
                operation="set_cell_via_editor",
                sheet_name=sheet_name,
                elapsed_ms=round(elapsed_ms, 2),
                verified=True,
                details={"a1_ref": a1_ref, "readback": cell_read},
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return SheetMutationResult(
                ok=False,
                operation="set_cell_via_editor",
                sheet_name=sheet_name,
                elapsed_ms=round(elapsed_ms, 2),
                error=str(exc),
            )

    def clear_range(
        self,
        sheet_name: str,
        start_row: int,
        end_row: int,
        start_col: int,
        end_col: int,
    ) -> SheetMutationResult:
        self._prepare_sheet_for_write(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        total_cells = max(0, (int(end_row) - int(start_row) + 1) * (int(end_col) - int(start_col) + 1))
        js = """async ({sheetId, startRow, endRow, startCol, endCol, largeFallbackChunk}) => {
            const app = window.SpreadsheetApp;
            const api = app?.behaviorApi?.cellApi;
            const ranges = app?.view?.getSelectionRanges?.() || [];
            const GridRangeCtor = ranges[0]?.constructor;
            if (GridRangeCtor) {
                const gr = new GridRangeCtor(sheetId, startRow, endRow, startCol, endCol);
                await api.clearContent({gridRanges: [gr]});
                return {ok: true, method: 'clearContent'};
            }
            if (largeFallbackChunk) {
                return {ok: true, needs_chunked_clear: true};
            }
            const rangeValues = [];
            for (let r = startRow; r <= endRow; r++) {
                for (let c = startCol; c <= endCol; c++) {
                    rangeValues.push({rowIndex: r, colIndex: c, userEnterValue: null});
                }
            }
            await api.setRangeValue({sheetId, rangeValues});
            return {ok: true, method: 'setRangeValue_null', cleared_cells: rangeValues.length};
        }"""
        res = self._run_mutation(
            "clear_range",
            sheet_name,
            js,
            {
                "sheetId": meta["sheet_id"],
                "startRow": int(start_row),
                "endRow": int(end_row),
                "startCol": int(start_col),
                "endCol": int(end_col),
                "largeFallbackChunk": total_cells > _DEFAULT_BATCH_CELL_LIMIT,
            },
            required_api="cellApi",
        )
        if res.ok and res.details.get("needs_chunked_clear"):
            clear_updates = [
                CellUpdate(row=r, col=c, value="")
                for r in range(int(start_row), int(end_row) + 1)
                for c in range(int(start_col), int(end_col) + 1)
            ]
            chunked_res = self.batch_set_cells(sheet_name, clear_updates)
            chunked_res.operation = "clear_range"
            chunked_res.details["method"] = "chunked_batch_null"
            return chunked_res
        return res

    def append_rows(self, sheet_name: str, rows: List[List[Any]]) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        if not rows:
            return SheetMutationResult(ok=True, operation="append_rows", sheet_name=sheet_name, verified=True)
        live = self.read_sheet_live(sheet_name)
        start_row = int(live["non_empty_rows"])
        updates: List[CellUpdate] = []
        for r_offset, row_vals in enumerate(rows):
            for c_idx, val in enumerate(row_vals):
                updates.append(CellUpdate(row=start_row + r_offset, col=c_idx, value=val))
        res = self.batch_set_cells(sheet_name, updates)
        res.operation = "append_rows"
        res.details["start_row"] = start_row
        res.details["appended_rows"] = len(rows)
        return res

    def query_rows(
        self,
        sheet_name: str,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        live = self.read_sheet_live(sheet_name)
        fmt_grid = live["formatted_grid"]
        if len(fmt_grid) <= 1:
            return []
        headers = [str(h).strip() or f"Col_{i + 1}" for i, h in enumerate(fmt_grid[0])]
        results: List[Dict[str, Any]] = []
        for r_idx, row_vals in enumerate(fmt_grid[1:], start=1):
            if not any(str(v).strip() != "" for v in row_vals):
                continue
            record: Dict[str, Any] = {"_row_index": r_idx}
            for c_idx, col_name in enumerate(headers):
                record[col_name] = row_vals[c_idx] if c_idx < len(row_vals) else ""
            if where:
                matched = all(str(record.get(k, "")).strip() == str(v).strip() for k, v in where.items())
                if not matched:
                    continue
            results.append(record)
        return results

    def update_row_by_key(
        self,
        sheet_name: str,
        key_col_name: str,
        key_value: Any,
        updates: Dict[str, Any],
    ) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        live = self.read_sheet_live(sheet_name)
        headers = [str(h).strip() for h in live["headers"]]
        if key_col_name not in headers:
            return SheetMutationResult(
                ok=False,
                operation="update_row_by_key",
                sheet_name=sheet_name,
                error=f"未找到主键列「{key_col_name}」",
            )
        key_col_idx = headers.index(key_col_name)
        key_text = str(key_value).strip()
        fmt_grid = list(live.get("formatted_grid") or [])
        target_row_idx: Optional[int] = None
        for r_idx, row_vals in enumerate(fmt_grid[1:], start=1):
            cell_txt = str(row_vals[key_col_idx]).strip() if key_col_idx < len(row_vals) else ""
            if cell_txt == key_text:
                target_row_idx = r_idx
                break
        if target_row_idx is None:
            return SheetMutationResult(
                ok=False,
                operation="update_row_by_key",
                sheet_name=sheet_name,
                error=f"未找到 {key_col_name}={key_value} 的匹配行",
            )
        cell_updates: List[CellUpdate] = []
        for col_name, new_val in updates.items():
            if col_name not in headers:
                return SheetMutationResult(
                    ok=False,
                    operation="update_row_by_key",
                    sheet_name=sheet_name,
                    error=f"更新列「{col_name}」不存在",
                )
            cell_updates.append(CellUpdate(row=target_row_idx, col=headers.index(col_name), value=new_val))
        res = self.batch_set_cells(sheet_name, cell_updates)
        res.operation = "update_row_by_key"
        res.details["row_index"] = target_row_idx
        res.details["updated_columns"] = list(updates.keys())
        return res

    def delete_row_by_key(
        self,
        sheet_name: str,
        key_col_name: str,
        key_value: Any,
    ) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        matched_rows = self.query_rows(sheet_name, where={key_col_name: key_value})
        if not matched_rows:
            return SheetMutationResult(
                ok=False,
                operation="delete_row_by_key",
                sheet_name=sheet_name,
                error=f"未找到 {key_col_name}={key_value} 的匹配行",
            )
        target_row_idx = int(matched_rows[0]["_row_index"])
        res = self.delete_rows(sheet_name, target_row_idx, count=1)
        res.operation = "delete_row_by_key"
        res.details["deleted_row_index"] = target_row_idx
        return res

    # ─── 行/列结构 DDL 与布局能力 ──────────────────────────────────────

    def insert_rows(
        self,
        sheet_name: str,
        row_index: int,
        count: int = 1,
        *,
        position: str = "before",
        direction: Optional[str] = None,
    ) -> SheetMutationResult:
        self._prepare_sheet_for_write(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        effective_pos = direction if direction is not None else position
        direction_code = _DIRECTION_AFTER if effective_pos == "after" else _DIRECTION_BEFORE
        js = """async ({sheetId, direction, index, count}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.dimensionApi;
            await api.insertRows({sheetId, direction, dimensionDataList: [{index, count}]});
            return {ok: true, index, count, direction};
        }"""
        return self._run_mutation(
            "insert_rows",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "direction": direction_code, "index": int(row_index), "count": int(count)},
            required_api="dimensionApi",
        )

    def delete_rows(self, sheet_name: str, row_index: int, count: int = 1) -> SheetMutationResult:
        self._prepare_sheet_for_write(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, index, count}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.dimensionApi;
            await api.deleteRows({sheetId, dimensionDataList: [{index, count}]});
            return {ok: true, index, count};
        }"""
        return self._run_mutation(
            "delete_rows",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "index": int(row_index), "count": int(count)},
            required_api="dimensionApi",
        )

    def insert_cols(
        self,
        sheet_name: str,
        col_index: int,
        count: int = 1,
        *,
        position: str = "before",
    ) -> SheetMutationResult:
        self._prepare_sheet_for_write(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        direction = _DIRECTION_AFTER if position == "after" else _DIRECTION_BEFORE
        js = """async ({sheetId, direction, index, count}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.dimensionApi;
            await api.insertCols({sheetId, direction, dimensionDataList: [{index, count}]});
            return {ok: true, index, count, direction};
        }"""
        return self._run_mutation(
            "insert_cols",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "direction": direction, "index": int(col_index), "count": int(count)},
            required_api="dimensionApi",
        )

    def delete_cols(self, sheet_name: str, col_index: int, count: int = 1) -> SheetMutationResult:
        self._prepare_sheet_for_write(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, index, count}) => {
            const api = window.SpreadsheetApp?.behaviorApi?.dimensionApi;
            await api.deleteCols({sheetId, dimensionDataList: [{index, count}]});
            return {ok: true, index, count};
        }"""
        return self._run_mutation(
            "delete_cols",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "index": int(col_index), "count": int(count)},
            required_api="dimensionApi",
        )

    def set_freeze(self, sheet_name: str, row_count: int = 1, col_count: int = 0) -> SheetMutationResult:
        self._prepare_sheet_for_write(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, rowCount, colCount}) => {
            const app = window.SpreadsheetApp;
            const dimApi = app?.behaviorApi?.dimensionApi;
            const wm = app?.workbook?.worksheetManager;
            const sh = wm?.getSheetBySheetId?.(sheetId);
            if (dimApi && typeof dimApi.setFreeze === 'function') {
                await dimApi.setFreeze({
                    sheetId,
                    freezeInfo: {rowCount, colCount},
                    rowCount,
                    colCount,
                });
            }
            return {
                ok: true,
                frozen_rows: sh?.getFrozenRowCount ? Number(sh.getFrozenRowCount()) : null,
                frozen_cols: sh?.getFrozenColCount ? Number(sh.getFrozenColCount()) : null,
            };
        }"""
        return self._run_mutation(
            "set_freeze",
            sheet_name,
            js,
            {"sheetId": meta["sheet_id"], "rowCount": int(row_count), "colCount": int(col_count)},
            required_api="dimensionApi",
        )

    def merge_cells(
        self,
        sheet_name: str,
        start_row: int,
        end_row: int,
        start_col: int,
        end_col: int,
    ) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, startRow, endRow, startCol, endCol}) => {
            const app = window.SpreadsheetApp;
            const ranges = app?.view?.getSelectionRanges?.() || [];
            const GridRangeCtor = ranges[0]?.constructor;
            if (!GridRangeCtor) return {ok: false, error: '未获取到 GridRange 构造函数'};
            const gr = new GridRangeCtor(sheetId, startRow, endRow, startCol, endCol);
            await app.behaviorApi.mergeApi.mergeCells({
                sheetId,
                mergeRangesInfos: [{gridRange: gr}],
                keepValue: true,
            });
            return {ok: true};
        }"""
        return self._run_mutation(
            "merge_cells",
            sheet_name,
            js,
            {
                "sheetId": meta["sheet_id"],
                "startRow": int(start_row),
                "endRow": int(end_row),
                "startCol": int(start_col),
                "endCol": int(end_col),
            },
            required_api="mergeApi",
        )

    def unmerge_cells(
        self,
        sheet_name: str,
        start_row: int,
        end_row: int,
        start_col: int,
        end_col: int,
    ) -> SheetMutationResult:
        self._assert_sheet_writable(sheet_name)
        meta = self._get_sheet_meta(sheet_name)
        js = """async ({sheetId, startRow, endRow, startCol, endCol}) => {
            const app = window.SpreadsheetApp;
            const ranges = app?.view?.getSelectionRanges?.() || [];
            const GridRangeCtor = ranges[0]?.constructor;
            if (!GridRangeCtor) return {ok: false, error: '未获取到 GridRange 构造函数'};
            const gr = new GridRangeCtor(sheetId, startRow, endRow, startCol, endCol);
            await app.behaviorApi.mergeApi.unmergeCells({
                sheetId,
                gridRanges: [gr],
            });
            return {ok: true};
        }"""
        return self._run_mutation(
            "unmerge_cells",
            sheet_name,
            js,
            {
                "sheetId": meta["sheet_id"],
                "startRow": int(start_row),
                "endRow": int(end_row),
                "startCol": int(start_col),
                "endCol": int(end_col),
            },
            required_api="mergeApi",
        )

    def undo(self) -> Dict[str, Any]:
        page = self._require_page()
        if self._injected_page is None:
            self._ensure_behavior_api_ready(page, "undoRedoApi", timeout_sec=6.0)
        return dict(
            page.evaluate(
                """async () => {
                    const api = window.SpreadsheetApp?.behaviorApi?.undoRedoApi;
                    const can = api?.canUndo ? Boolean(api.canUndo()) : false;
                    if (!can) return {ok: false, can_undo: false};
                    await api.undo();
                    return {ok: true, can_undo: can};
                }"""
            )
            or {}
        )

    def redo(self) -> Dict[str, Any]:
        page = self._require_page()
        if self._injected_page is None:
            self._ensure_behavior_api_ready(page, "undoRedoApi", timeout_sec=6.0)
        return dict(
            page.evaluate(
                """async () => {
                    const api = window.SpreadsheetApp?.behaviorApi?.undoRedoApi;
                    const can = api?.canRedo ? Boolean(api.canRedo()) : false;
                    if (!can) return {ok: false, can_redo: false};
                    await api.redo();
                    return {ok: true, can_redo: can};
                }"""
            )
            or {}
        )

    def _read_status_tip_fast(self, page: Any) -> str:
        """非阻塞毫秒级读取保存状态条文本，兼容旧版 #status-tips-content 与企业版多态保存状态选择器。"""
        if self._injected_page is None:
            try:
                raw = page.evaluate(
                    """() => {
                        const selectors = [
                            '#status-tips-content',
                            '[class*="status-tip"]',
                            '[class*="save-status"]',
                            '[class*="sync-status"]',
                            '[class*="doc-status"]',
                            '[data-testid*="save-status"]',
                            '[data-testid*="status"]',
                        ];
                        for (const sel of selectors) {
                            const els = document.querySelectorAll(sel);
                            for (const el of els) {
                                const txt = (el.innerText || el.textContent || '').trim();
                                if (txt) return txt;
                            }
                        }
                        const ariaEls = document.querySelectorAll('[aria-label*="保存"], [title*="保存"]');
                        for (const el of ariaEls) {
                            const cand = (el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
                            if (cand && cand.length <= 40 && /(正在保存|保存中|已保存|保存失败|离线|网络)/.test(cand)) {
                                return cand;
                            }
                        }
                        return '';
                    }"""
                )
                return str(raw or "").strip()
            except Exception as exc:
                if "closed" in str(exc).lower():
                    raise
                return ""
        try:
            tip_loc = page.locator("#status-tips-content").first
            if tip_loc.count() > 0:
                return str(tip_loc.inner_text() or "").strip()
        except Exception as exc:
            logger.debug("读取测试桩保存提示失败: %s", exc)
        return ""

    def _probe_beforeunload_dirty(self, page: Any) -> bool:
        """只读探测页面是否挂载了返回未保存拦截提示的 onbeforeunload 状态。"""
        try:
            dirty = page.evaluate(
                """() => {
                    /* __probeDirtyBeforeUnload */
                    if (typeof window.onbeforeunload !== 'function') return false;
                    try {
                        const ev = new Event('beforeunload', {cancelable: true});
                        const ret = window.onbeforeunload(ev);
                        return Boolean((typeof ret === 'string' && ret.length > 0) || ev.defaultPrevented);
                    } catch (_err) {
                        return false;
                    }
                }"""
            )
            return bool(dirty)
        except Exception:
            return False

    def _is_network_and_ws_settled(self, now: float, *, min_ws_quiet_sec: float = 2.0, min_net_quiet_sec: float = 1.5) -> bool:
        """确认页面监控器捕获的 HTTP 保存请求已清空且 WebSocket 双向 OT 帧静默足够时间。"""
        if not getattr(self, "_net_monitor_attached", False):
            return True
        if int(getattr(self, "_inflight_requests", 0)) > 0:
            return False
        last_ws = float(getattr(self, "_last_ws_activity_ts", 0.0) or 0.0)
        if last_ws > 0.0 and (now - last_ws) < min_ws_quiet_sec:
            return False
        last_net = float(getattr(self, "_last_net_activity_ts", 0.0) or 0.0)
        if last_net > 0.0 and (now - last_net) < min_net_quiet_sec:
            return False
        return True

    def mark_pre_mutation_state(self) -> None:
        """写入前记录当前页面保存提示文本，防止 wait_until_saved 被旧 '已保存' 文案误导。"""
        if self._page is None:
            return
        self._pre_mutation_tip = self._read_status_tip_fast(self._page)
        self._mutation_dispatched_at = time.monotonic()

    def wait_until_saved(self, timeout_sec: float = 12.0) -> Dict[str, Any]:
        page = self._require_page()
        if self._injected_page is not None:
            last_tip = self._read_status_tip_fast(page)
            kind = _classify_save_tip(last_tip)
            return {
                "saved": kind == "saved",
                "network_error": kind == "error",
                "status_text": last_tip,
            }

        has_net_monitor = bool(getattr(self, "_net_monitor_attached", False))
        base_settle_wait = 2.5 if has_net_monitor else 1.2
        deadline = time.monotonic() + max(0.5, float(timeout_sec))
        last_tip = ""
        saw_saving = False
        while time.monotonic() < deadline:
            now = time.monotonic()
            last_tip = self._read_status_tip_fast(page)
            kind = _classify_save_tip(last_tip)
            if kind == "error":
                return {
                    "saved": False,
                    "network_error": True,
                    "status_text": last_tip,
                }
            if kind == "saving":
                saw_saving = True
                time.sleep(0.25)
                continue
            settle_min_at = (self._mutation_dispatched_at or now) + base_settle_wait
            if kind == "saved":
                tip_changed = (
                    self._pre_mutation_tip is not None and last_tip != self._pre_mutation_tip
                )
                ready_by_tip = bool(saw_saving or tip_changed or now >= settle_min_at)
                if ready_by_tip:
                    dirty = (
                        self._probe_beforeunload_dirty(page)
                        if has_net_monitor
                        else False
                    )
                    network_settled = (
                        not has_net_monitor
                        or self._is_network_and_ws_settled(
                            now,
                            min_ws_quiet_sec=0.8,
                            min_net_quiet_sec=0.6,
                        )
                    )
                    if not dirty and network_settled:
                        return {
                            "saved": True,
                            "transitioned": bool(saw_saving or tip_changed),
                            "status_text": last_tip,
                        }
                    # 企业版协作页面可能持续存在心跳/光标 WebSocket 流量，
                    # 或 beforeunload 标记延迟清理；状态条已明确显示已保存时，
                    # 给网络与脏标记留出短暂回落窗口后按状态文本确认。
                    grace_deadline = settle_min_at + 4.0
                    if not dirty and now >= grace_deadline:
                        logger.warning(
                            "保存状态已显示已保存但网络未静默，按状态文本确认: status=%s, dirty=%s",
                            last_tip,
                            dirty,
                        )
                        return {
                            "saved": True,
                            "transitioned": bool(saw_saving or tip_changed),
                            "status_text": last_tip,
                            "status_authoritative": True,
                        }
            elif not last_tip and now >= settle_min_at:
                dirty_pending = has_net_monitor and self._probe_beforeunload_dirty(page)
                net_settled = self._is_network_and_ws_settled(now, min_ws_quiet_sec=2.0, min_net_quiet_sec=1.5)
                if not dirty_pending and net_settled:
                    wait_load = getattr(page, "wait_for_load_state", None)
                    if callable(wait_load):
                        try:
                            wait_load("networkidle", timeout=8000)
                        except Exception as exc:
                            logger.debug("等待保存期网络静默忽略异常: %s", exc)
                    return {
                        "saved": True,
                        "transitioned": False,
                        "status_text": "",
                        "network_settled": True,
                    }
            time.sleep(0.25)
        final_now = time.monotonic()
        last_ws = float(getattr(self, "_last_ws_activity_ts", 0.0) or 0.0)
        last_net = float(getattr(self, "_last_net_activity_ts", 0.0) or 0.0)
        return {
            "saved": False,
            "network_error": False,
            "status_text": last_tip or "等待远端协同保存静默超时",
            "beforeunload_dirty": (
                self._probe_beforeunload_dirty(page) if has_net_monitor else False
            ),
            "inflight_requests": int(getattr(self, "_inflight_requests", 0) or 0),
            "ws_idle_sec": round(final_now - last_ws, 2) if last_ws > 0.0 else None,
            "net_idle_sec": round(final_now - last_net, 2) if last_net > 0.0 else None,
        }

    def reload_for_server_verification(self, timeout_ms: int = 35000) -> bool:
        """重新加载页面以丢弃未落盘的本地内存模型，确保后续读回校验真正反映远端服务端持久化状态。"""
        if self._injected_page is not None:
            return True
        page = self._require_page()
        reload_fn = getattr(page, "reload", None)
        if not callable(reload_fn):
            return True
        if self._probe_beforeunload_dirty(page):
            logger.warning("重载前探测到页面存在未保存标记，拦截重载以防丢弃待同步修改。")
            return False

        dialog_triggered = False

        def _on_dialog(dialog: Any) -> None:
            nonlocal dialog_triggered
            dialog_triggered = True
            try:
                dismiss = getattr(dialog, "dismiss", None)
                if callable(dismiss):
                    dismiss()
            except Exception as exc:
                logger.debug("关闭未保存离开弹窗忽略异常: %s", exc)

        has_events = callable(getattr(page, "on", None)) and callable(getattr(page, "remove_listener", None))
        if has_events:
            page.on("dialog", _on_dialog)
        try:
            reload_fn(wait_until="domcontentloaded", timeout=timeout_ms)
            if dialog_triggered:
                logger.warning("重载远端文档时触发浏览器未保存离开提示，判定服务端尚未收齐全部更改。")
                return False
            self._wait_spreadsheet_app_ready_on_enter(page, timeout_ms)
            time.sleep(0.4)
            if _is_login_gate_url(str(getattr(page, "url", "") or "")):
                logger.warning("重载校验时跳转到登录门禁页，无法确认落盘状态。")
                return False
            return True
        except Exception as exc:
            logger.warning("重载腾讯文档页面进行服务端落盘核验失败: %s", exc)
            return False
        finally:
            if has_events:
                try:
                    page.remove_listener("dialog", _on_dialog)
                except Exception as exc:
                    logger.debug("移除弹窗监听器忽略异常: %s", exc)
