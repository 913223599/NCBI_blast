# -*- coding: utf-8 -*-
"""
腾讯文档浏览器扫码直连连接器 (tencent_docs_browser.py)。

设计目的：
- 解决企业版/个人版腾讯文档无企业管理员审批开放平台 AppID/Secret 的痛点；
- 启动可见 Chromium 窗口，由用户本人微信/企业微信扫码登录后持久化本地浏览器配置目录；
- 绝不绕过或破解验证码/登录门禁；未完成扫码登录时明确提示引导用户扫码。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple
from urllib.parse import urlparse

from src.core.http_guard import validate_http_url
from src.utils.headless_browser_manager import (
    get_cached_browser_report,
    get_launch_options,
    inspect_headless_browser,
    repair_headless_browser,
)

from .base import (
    BaseDocConnector,
    ConfigFieldSchema,
    ConnectionTestResult,
    ConnectorManifest,
    SheetMeta,
    TabularDataset,
)
from .url_parser import parse_online_doc_url

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
DEFAULT_PROFILES_ROOT = _PROJECT_ROOT / "storage" / "biobank" / "browser_profiles" / "tencent_docs"
_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_LOGIN_URL_MARKERS = (
    "/scenario/login",
    "login.html",
    "ptlogin2.qq.com",
    "xui.ptlogin2.qq.com",
    "open.weixin.qq.com",
    "open.work.weixin.qq.com",
    "work.weixin.qq.com",
    "login.work.weixin.qq.com",
    "account.tencent.com",
    "passport.docs.qq.com",
    "qq.com/oauth",
)
_SESSION_COOKIE_NAMES = frozenset(
    {
        "uid",
        "uid_key",
        "DOC_SID",
        "TOK",
        "low_login_enable",
        "t_uid",
        "td_session",
        "p_skey",
        "skey",
        "client_key",
        "docs_sid",
    }
)
_HEADLESS_ONLY_ARGS = frozenset({"--headless", "--headless=new", "--disable-gpu", "--disable-dev-shm-usage"})
DEFAULT_LOGIN_SESSION_TTL_SEC = 8 * 3600

# ─── 远程扫码登录会话（局域网客户端在浏览器里看二维码） ───
_REMOTE_LOGIN_SESSIONS: Dict[str, Dict[str, Any]] = {}
_REMOTE_LOGIN_LOCK = threading.Lock()
_REMOTE_LOGIN_MAX_SESSIONS = 20
_REMOTE_LOGIN_RETENTION_SEC = 900


def _format_ttl_label(ttl_sec: int) -> str:
    if ttl_sec >= 3600 and ttl_sec % 3600 == 0:
        return f"{ttl_sec // 3600} 小时"
    return f"{max(1, ttl_sec // 60)} 分钟"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _resolve_login_ttl_sec(config: Dict[str, Any]) -> int:
    raw = config.get("login_ttl_sec")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_LOGIN_SESSION_TTL_SEC
    try:
        parsed = int(str(raw).strip())
    except ValueError:
        return DEFAULT_LOGIN_SESSION_TTL_SEC
    if parsed <= 0:
        return DEFAULT_LOGIN_SESSION_TTL_SEC
    return min(parsed, DEFAULT_LOGIN_SESSION_TTL_SEC)


def _parse_login_timestamp(state: Dict[str, Any]) -> Optional[float]:
    raw_ts = state.get("login_ts")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        return float(raw_ts)
    raw_iso = str(state.get("last_login_at") or "").strip()
    if raw_iso:
        try:
            dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _export_cache_paths(profile_dir: Path, doc_url: str) -> Tuple[Path, Path]:
    """按文档 URL 哈希生成隔离的导出缓存文件路径，避免多表共享 profile 时互相覆盖。"""
    digest = hashlib.sha256(str(doc_url or "").strip().encode("utf-8")).hexdigest()[:12]
    return (
        profile_dir / f"export_cache_{digest}.xlsx",
        profile_dir / f"export_cache_{digest}_meta.json",
    )


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp.write_bytes(data)
    os.replace(tmp, target)


def _atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def _clear_profile_auth_state(profile_dir: Path) -> None:
    """清理过期会话的本地导出缓存与 Chromium 持久化 Cookie/Storage 认证信息。"""
    file_targets = [
        profile_dir / "export_cache.xlsx",
        profile_dir / "export_cache_meta.json",
        profile_dir / "Default" / "Cookies",
        profile_dir / "Default" / "Cookies-journal",
        profile_dir / "Default" / "Network" / "Cookies",
        profile_dir / "Default" / "Network" / "Cookies-journal",
    ]
    if profile_dir.is_dir():
        file_targets.extend(profile_dir.glob("export_cache*"))
    seen_targets = set()
    for target in file_targets:
        if target in seen_targets:
            continue
        seen_targets.add(target)
        if target.is_file():
            try:
                target.unlink()
            except OSError as exc:
                logger.warning("清理过期认证文件失败 (%s): %s", target, exc)

    dir_targets = [
        profile_dir / "Default" / "Session Storage",
        profile_dir / "Default" / "Local Storage",
        profile_dir / "Default" / "IndexedDB",
        profile_dir / "Default" / "WebStorage",
    ]
    for dtarget in dir_targets:
        if dtarget.is_dir():
            try:
                shutil.rmtree(dtarget)
            except OSError as exc:
                logger.warning("清理过期会话缓存目录失败 (%s): %s", dtarget, exc)


def _sanitize_profile_name(raw_name: Any) -> str:
    text = str(raw_name or "default").strip()
    if not text or not _PROFILE_NAME_RE.match(text):
        return "default"
    return text


def _is_login_gate_url(url: str) -> bool:
    lower = (url or "").lower()
    return any(marker in lower for marker in _LOGIN_URL_MARKERS)


_DOC_PATH_PATTERN = re.compile(r"/(sheet|smartsheet|doc|docs|slide|pdf|form|ppt|presentation)/", re.IGNORECASE)


def _is_document_url(url: str) -> bool:
    """仅把真正的文档页视为登录成功，避免 docs.qq.com 首页/营销页的匿名 Cookie 造成误判。"""
    return bool(_DOC_PATH_PATTERN.search(url or ""))


def _find_visible_locator(page: Any, selectors: Tuple[str, ...]) -> Any:
    for sel in selectors:
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            return loc
    return None


def _wait_first_visible_locator(
    page: Any,
    selectors: Tuple[str, ...],
    *,
    timeout_sec: float = 3.0,
) -> Any:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        found = _find_visible_locator(page, selectors)
        if found is not None:
            return found
        time.sleep(0.15)
    return None


def _wait_spreadsheet_app_ready(page: Any) -> None:
    """等待腾讯文档多表核心引擎 SpreadsheetApp 就绪后再触发展开菜单，兼容慢载大表与 Smartsheet 降级。"""
    if not hasattr(page, "wait_for_function"):
        time.sleep(0.8)
        return
    try:
        page.wait_for_function(
            """() => {
                const app = window.SpreadsheetApp;
                if (!app || !app.workbook) return false;
                const wm = app.workbook.worksheetManager;
                if (!wm || typeof wm.getSheetList !== 'function') return true;
                return (wm.getSheetList() || []).length > 0;
            }""",
            timeout=20000,
        )
        time.sleep(0.5)
    except Exception as app_exc:
        if _is_target_closed_error(app_exc):
            raise
        logger.debug(
            "等待 SpreadsheetApp 初始化超时（可能为智能表或新版视图），继续探测导出菜单: %s",
            app_exc,
        )
        time.sleep(1.2)


def _is_target_closed_error(exc: BaseException) -> bool:
    cls_name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return (
        "targetclosed" in cls_name
        or "has been closed" in msg
        or "target closed" in msg
        or "browser has been closed" in msg
        or "context has been closed" in msg
    )


# 菜单未就绪类阶段：刷新页面重试一次往往能恢复（慢载/半渲染）
_MENU_STAGES = frozenset({"menu_not_found", "submenu_not_opened", "local_xlsx_not_found"})


class ProfileBusyError(RuntimeError):
    """同一持久化浏览器配置目录正被其他线程占用时抛出的显式异常。"""


_PROFILE_LOCKS_GUARD = threading.Lock()
_PROFILE_LOCKS: Dict[str, threading.RLock] = {}


def _profile_lock_key(profile_dir: Path | str) -> str:
    try:
        return str(Path(profile_dir).resolve()).lower()
    except OSError:
        return str(profile_dir).strip().lower()


def get_tencent_docs_profile_lock(profile_dir: Path | str) -> threading.RLock:
    """获取指定浏览器 Profile 目录的进程级可重入互斥锁。"""
    key = _profile_lock_key(profile_dir)
    with _PROFILE_LOCKS_GUARD:
        lock = _PROFILE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PROFILE_LOCKS[key] = lock
        return lock


def is_tencent_docs_profile_busy(profile_dir: Path | str) -> bool:
    """非阻塞探测该 Profile 目录当前是否正被其他线程占用。"""
    lock = get_tencent_docs_profile_lock(profile_dir)
    acquired = lock.acquire(blocking=False)
    if not acquired:
        return True
    lock.release()
    return False


@contextmanager
def tencent_docs_profile_lock(
    profile_dir: Path | str,
    *,
    blocking: bool = True,
    timeout: float = 120.0,
) -> Generator[None, None, None]:
    """统一包裹 Playwright 持久化目录启动入口，避免并发独占锁崩溃。"""
    lock = get_tencent_docs_profile_lock(profile_dir)
    acquired = lock.acquire(blocking=True, timeout=timeout) if blocking else lock.acquire(blocking=False)
    if not acquired:
        raise ProfileBusyError("腾讯文档浏览器会话正忙（可能正在执行保藏写入或扫码），请稍后重试。")
    try:
        yield
    finally:
        lock.release()


def clear_all_tencent_docs_browser_sessions(
    profiles_root: Optional[Path] = None,
    *,
    reason: str = "app_lifecycle",
) -> int:
    """软件启动或关闭时清理全部腾讯文档直连登录缓存、Cookie 与会话状态。"""
    root_dir = Path(profiles_root) if profiles_root is not None else DEFAULT_PROFILES_ROOT
    if not root_dir.is_dir():
        return 0

    cleared_count = 0
    for child in sorted(root_dir.iterdir()):
        if not child.is_dir() or not _PROFILE_NAME_RE.match(child.name):
            continue
        state_file = child / "session_state.json"
        reset_payload: Dict[str, Any] = {
            "logged_in": False,
            "expired": False,
            "profile_name": child.name,
            "profile_dir": str(child),
            "last_login_at": None,
            "login_ts": None,
            "expires_at": None,
            "remaining_sec": 0,
            "ttl_sec": DEFAULT_LOGIN_SESSION_TTL_SEC,
            "last_url": "",
            "cleared_reason": reason,
            "cleared_at": _utc_now_iso(),
            "message": "软件启动或关闭已自动清理登录记录，请重新点击【打开浏览器扫码登录】。",
        }
        try:
            with tencent_docs_profile_lock(child, blocking=True, timeout=3.0):
                _clear_profile_auth_state(child)
                state_file.write_text(
                    json.dumps(reset_payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            cleared_count += 1
        except Exception as exc:
            logger.warning("清理腾讯文档直连会话目录失败 (%s): %s", child, exc)
    return cleared_count


def _safe_close_context(context: Any) -> None:
    if context is None:
        return
    try:
        context.close()
    except Exception as exc:
        if _is_target_closed_error(exc):
            logger.debug("浏览器上下文已处于关闭状态: %s", exc)
        else:
            logger.warning("关闭浏览器上下文出现非致命异常: %s", exc)


def _get_active_page(context: Any, current_page: Any) -> Any:
    pages = list(getattr(context, "pages", []) or [])
    for pg in reversed(pages):
        try:
            if not pg.is_closed():
                return pg
        except Exception as exc:
            logger.debug("检查浏览器标签页存活状态时异常: %s", exc)
    try:
        if current_page is not None and not current_page.is_closed():
            return current_page
    except Exception as exc:
        logger.debug("检查当前页面存活状态时异常: %s", exc)
    return None


def _filter_persistent_launch_kwargs(raw_opts: Dict[str, Any], headless: bool) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {
        "headless": headless,
        "accept_downloads": True,
    }
    if not headless:
        kwargs["viewport"] = {"width": 1280, "height": 840}
    if raw_opts.get("executable_path"):
        kwargs["executable_path"] = raw_opts["executable_path"]
    if raw_opts.get("args"):
        raw_args = [str(arg) for arg in raw_opts["args"]]
        if not headless:
            raw_args = [arg for arg in raw_args if arg not in _HEADLESS_ONLY_ARGS]
        if raw_args:
            kwargs["args"] = raw_args
    timeout_val = raw_opts.get("timeout") or raw_opts.get("timeout_ms")
    if timeout_val:
        kwargs["timeout"] = int(timeout_val)
    return kwargs


def _open_persistent_context(
    playwright_obj: Any,
    profile_dir: Path,
    report: Dict[str, Any],
    raw_opts: Dict[str, Any],
    *,
    headless: bool,
) -> Any:
    launch_kwargs = _filter_persistent_launch_kwargs(raw_opts, headless=headless)
    try:
        return playwright_obj.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            **launch_kwargs,
        )
    except Exception as primary_exc:
        fallback_browser = report.get("system_fallback_browser")
        fallback_path = str(fallback_browser.get("path") or "") if isinstance(fallback_browser, dict) else ""
        if fallback_path and fallback_path != launch_kwargs.get("executable_path"):
            logger.warning("主 Chromium 启动失败，尝试回退系统浏览器 (%s): %s", fallback_path, primary_exc)
            retry_kwargs = dict(launch_kwargs)
            retry_kwargs["executable_path"] = fallback_path
            return playwright_obj.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                **retry_kwargs,
            )
        raise


def _normalize_cell_value(cell: Any) -> Any:
    if cell is None:
        return ""
    if isinstance(cell, (int, float, bool)):
        return cell
    return str(cell).strip()


def _build_sheet_meta_and_dataset(
    sheet_name: str,
    idx: int,
    raw_rows: List[List[Any]],
    source_url: Optional[str],
) -> Tuple[SheetMeta, TabularDataset]:
    """统一构建单个工作表元信息与标准 TabularDataset，供 openpyxl 与 XML 解析路径共用。"""
    resolved_id = sheet_name or f"sheet_{idx + 1}"
    resolved_title = sheet_name or f"Sheet{idx + 1}"
    if not raw_rows:
        meta = SheetMeta(sheet_id=resolved_id, title=resolved_title, row_count=0, col_count=0)
        dataset = TabularDataset(
            headers=[],
            rows=[],
            source_label=f"腾讯文档扫码导出/{meta.title}",
            source_url=source_url,
        )
        return meta, dataset

    max_cols = max(len(r) for r in raw_rows)
    headers = [
        str(raw_rows[0][c]).strip() if c < len(raw_rows[0]) and str(raw_rows[0][c]).strip() else f"Col_{c + 1}"
        for c in range(max_cols)
    ]
    data_rows: List[List[Any]] = []
    for r in raw_rows[1:]:
        padded = list(r) + [""] * max(0, max_cols - len(r))
        data_rows.append(padded[:max_cols])

    meta = SheetMeta(
        sheet_id=resolved_id,
        title=resolved_title,
        row_count=len(data_rows),
        col_count=max_cols,
    )
    dataset = TabularDataset(
        headers=headers,
        rows=data_rows,
        source_label=f"腾讯文档扫码导出/{meta.title}",
        source_url=source_url,
    )
    return meta, dataset


def _excel_col_to_index(col_ref: str) -> int:
    col = "".join(ch for ch in col_ref if ch.isalpha()).upper()
    if not col:
        return 0
    idx = 0
    for ch in col:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _parse_xml_shared_strings(zf: zipfile.ZipFile, ns_main: str) -> List[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    shared: List[str] = []
    for si in root.findall(f"{{{ns_main}}}si"):
        shared.append("".join(t.text or "" for t in si.iter(f"{{{ns_main}}}t")))
    return shared


def _extract_xml_cell_text(c_el: ET.Element, shared: List[str], ns_main: str) -> str:
    ctype = c_el.attrib.get("t", "")
    if ctype == "s":
        v_el = c_el.find(f"{{{ns_main}}}v")
        if v_el is None or v_el.text is None:
            return ""
        sidx = int(v_el.text)
        return shared[sidx].strip() if 0 <= sidx < len(shared) else ""
    if ctype == "inlineStr":
        return "".join(t.text or "" for t in c_el.iter(f"{{{ns_main}}}t")).strip()
    if ctype == "b":
        v_el = c_el.find(f"{{{ns_main}}}v")
        return "TRUE" if (v_el is not None and v_el.text == "1") else "FALSE"
    if ctype == "str":
        v_el = c_el.find(f"{{{ns_main}}}v")
        return v_el.text.strip() if (v_el is not None and v_el.text is not None) else ""
    v_el = c_el.find(f"{{{ns_main}}}v")
    return v_el.text.strip() if (v_el is not None and v_el.text is not None) else ""


def _parse_xml_sheet_rows_indexed(
    xml_bytes: bytes,
    shared: List[str],
    ns_main: str,
) -> Tuple[List[List[Any]], List[int]]:
    """解析单个 XML 工作表非空行并返回 `(rows, 1-based excel row numbers)`。"""
    sroot = ET.fromstring(xml_bytes)
    rows: List[List[Any]] = []
    excel_rows: List[int] = []
    fallback_row_num = 0
    for row_el in sroot.findall(f".//{{{ns_main}}}sheetData/{{{ns_main}}}row"):
        fallback_row_num += 1
        r_attr = (row_el.attrib.get("r") or "").strip()
        try:
            excel_row_num = int(r_attr) if r_attr else fallback_row_num
        except ValueError:
            excel_row_num = fallback_row_num
        row_map: Dict[int, str] = {}
        max_col = -1
        for c_el in row_el.findall(f"{{{ns_main}}}c"):
            ref = c_el.attrib.get("r", "")
            ci = _excel_col_to_index(ref) if ref else (max_col + 1)
            val = _extract_xml_cell_text(c_el, shared, ns_main)
            if val != "":
                row_map[ci] = val
                if ci > max_col:
                    max_col = ci
        if row_map:
            rows.append([row_map.get(i, "") for i in range(max_col + 1)])
            excel_rows.append(excel_row_num)
    return rows, excel_rows


def _parse_xml_sheet_rows(xml_bytes: bytes, shared: List[str], ns_main: str) -> List[List[Any]]:
    rows, _ = _parse_xml_sheet_rows_indexed(xml_bytes, shared, ns_main)
    return rows


def _parse_xlsx_bytes_xml_indexed(
    raw_bytes: bytes,
    source_url: Optional[str] = None,
) -> List[Tuple[SheetMeta, TabularDataset, List[int]]]:
    """纯标准库 XML 解析 .xlsx，返回工作表元信息、数据集与每条 data_row 对应的真实 Excel 行号。"""
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel_doc = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns_rel_pkg = "http://schemas.openxmlformats.org/package/2006/relationships"

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        shared = _parse_xml_shared_strings(zf, ns_main)
        rels: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rroot.findall(f"{{{ns_rel_pkg}}}Relationship"):
                rel_id = rel.attrib.get("Id")
                target = rel.attrib.get("Target")
                if rel_id and target:
                    rels[rel_id] = target

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        results: List[Tuple[SheetMeta, TabularDataset, List[int]]] = []
        for idx, sh in enumerate(wb_root.findall(f".//{{{ns_main}}}sheet")):
            sheet_name = sh.attrib.get("name") or f"Sheet{idx + 1}"
            rid = sh.attrib.get(f"{{{ns_rel_doc}}}id", "")
            target = rels.get(rid, "").lstrip("/")
            if target and not target.startswith("xl/"):
                target = f"xl/{target}"
            if not target or target not in zf.namelist():
                continue
            raw_rows, row_nums = _parse_xml_sheet_rows_indexed(zf.read(target), shared, ns_main)
            meta, ds = _build_sheet_meta_and_dataset(sheet_name, idx, raw_rows, source_url)
            data_row_nums = row_nums[1:] if len(row_nums) > 1 else []
            results.append((meta, ds, data_row_nums))
        return results


def _parse_xlsx_bytes_xml(
    raw_bytes: bytes,
    source_url: Optional[str] = None,
) -> List[Tuple[SheetMeta, TabularDataset]]:
    """纯标准库 XML 解析 .xlsx，兼容腾讯文档非标准 styles.xml 或无 openpyxl 环境。"""
    return [(meta, ds) for meta, ds, _ in _parse_xlsx_bytes_xml_indexed(raw_bytes, source_url=source_url)]


def parse_xlsx_workbook_sheets_indexed(
    xlsx_path: Path,
    source_url: Optional[str] = None,
) -> List[Tuple[SheetMeta, TabularDataset, List[int]]]:
    """解析工作簿并返回每个分表 `data_rows` 对应的真实 1-based Excel 行号列表。"""
    raw_bytes = xlsx_path.read_bytes()
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError:
        logger.info("未安装 openpyxl，启用内置 XML 工作簿解析引擎。")
        return _parse_xlsx_bytes_xml_indexed(raw_bytes, source_url=source_url)

    wb: Any = None
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        results: List[Tuple[SheetMeta, TabularDataset, List[int]]] = []
        for idx, sheet_name in enumerate(wb.sheetnames):
            ws = wb[sheet_name]
            raw_rows: List[List[Any]] = []
            row_nums: List[int] = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                cleaned = [_normalize_cell_value(c) for c in row]
                if any(str(v).strip() != "" for v in cleaned):
                    raw_rows.append(cleaned)
                    row_nums.append(r_idx)
            meta, ds = _build_sheet_meta_and_dataset(sheet_name, idx, raw_rows, source_url)
            data_row_nums = row_nums[1:] if len(row_nums) > 1 else []
            results.append((meta, ds, data_row_nums))
        return results
    except (TypeError, ValueError, KeyError) as exc:
        logger.warning("openpyxl 解析样式或结构异常，已自动回退至内置 XML 工作簿解析: %s", exc)
        return _parse_xlsx_bytes_xml_indexed(raw_bytes, source_url=source_url)
    finally:
        close_fn = getattr(wb, "close", None)
        if callable(close_fn):
            close_fn()


def parse_xlsx_workbook_sheets(
    xlsx_path: Path,
    source_url: Optional[str] = None,
) -> List[Tuple[SheetMeta, TabularDataset]]:
    """优先使用 openpyxl（基于内存字节流，避免占用文件锁），遇到非标准样式表异常或缺失时自动回退至 XML 直解析。"""
    return [(meta, ds) for meta, ds, _ in parse_xlsx_workbook_sheets_indexed(xlsx_path, source_url=source_url)]


def _is_allowed_tencent_docs_host(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    return host == "docs.qq.com" or host.endswith(".docs.qq.com")


def _resolve_target_doc_url(config: Dict[str, Any]) -> str:
    raw_url = str(config.get("doc_url") or "").strip()
    if raw_url:
        validated = validate_http_url(raw_url, allowed_schemes=("https",))
        parsed = urlparse(validated)
        if not _is_allowed_tencent_docs_host(parsed.hostname or ""):
            raise ValueError(
                f"仅允许访问腾讯文档域名（docs.qq.com / *.docs.qq.com），拒绝目标地址: {parsed.hostname or raw_url}"
            )
        return validated
    file_id = str(config.get("file_id") or "").strip()
    if file_id:
        doc_type = "smartsheet" if str(config.get("doc_type") or "").strip() == "smartsheet" else "sheet"
        return f"https://docs.qq.com/{doc_type}/{file_id}"
    return "https://docs.qq.com"


class TencentDocsBrowserConnector(BaseDocConnector):
    """基于本地可见浏览器扫码登录态的腾讯文档直连读取器。"""

    # 文件菜单入口（不同版本类名/可达性不同，按顺序探测）
    _FILE_MENU_SELECTORS: Tuple[str, ...] = (
        ".menu-button-file",
        "[aria-label='file']",
        "[aria-label*='菜单']",
        "[data-testid*='menu']",
        "button:has-text('文件')",
        ".toolbar-menu-button",
    )
    # 「导出为/下载」触发器：优先结构化类名，避免文本子串误命中
    _EXPORT_TRIGGER_STRICT: Tuple[str, ...] = (".mainmenu-submenu-exportAs",)
    _EXPORT_TRIGGER_LOOSE: Tuple[str, ...] = (r"text=/^(导出为|下载为|另存为|导出|下载)$/",)
    # 「本地Excel表格」子项：类名之外兼容不同版本文案
    _LOCAL_XLSX_SELECTORS: Tuple[str, ...] = (
        ".mainmenu-item-export-local",
        r"text=/^本地\s*Excel/",
        r"text=/^Excel\s*(表格|文件|工作簿)/i",
        r"text=/Microsoft\s*Excel/i",
        r"text=/^下载\s*Excel/",
        r"text=/^导出\s*Excel/",
    )

    def __init__(self, profiles_root: Optional[Path] = None) -> None:
        if profiles_root is not None:
            self._profiles_root = Path(profiles_root)
        else:
            from ....db_paths import resolve_storage_subdir

            self._profiles_root = resolve_storage_subdir("biobank", "browser_profiles", "tencent_docs")
        self._last_export_error: Optional[str] = None
        self._last_export_stage: Optional[str] = None
        self._last_export_diag: Dict[str, Any] = {}

    @property
    def manifest(self) -> ConnectorManifest:
        return ConnectorManifest(
            plugin_id="tencent_docs_browser",
            name="腾讯文档扫码直连 (个人/企业版)",
            version="1.0.0",
            description="打开内置浏览器由用户微信/企业微信扫码登录，直接读取个人与企业版腾讯文档（无需管理员审批 OpenAPI）",
            category="online_docs",
            auth_type="none",
            capabilities=["test_connection", "list_sheets", "fetch_sheet", "browser_login"],
            optional_dependencies=["openpyxl"],
            source_kind="builtin",
            config_schema=[
                ConfigFieldSchema(
                    key="doc_url",
                    label="腾讯文档链接",
                    field_type="url",
                    required=True,
                    placeholder="例如 https://docs.qq.com/sheet/DExampleSheetId0001 或企业版表格链接",
                    help_text="直接粘贴企业版 (saas.docs.qq.com) 或个人版 (docs.qq.com) 表格链接即可。",
                ),
                ConfigFieldSchema(
                    key="file_id",
                    label="文档 File ID (自动识别)",
                    field_type="text",
                    required=False,
                    placeholder="粘贴链接后自动提取，一般无需手填",
                ),
                ConfigFieldSchema(
                    key="doc_type",
                    label="文档类型",
                    field_type="select",
                    required=False,
                    default="sheet",
                    options=[
                        {"label": "在线表格 (Sheet)", "value": "sheet"},
                        {"label": "智能表格 (Smartsheet)", "value": "smartsheet"},
                    ],
                ),
                ConfigFieldSchema(
                    key="profile_name",
                    label="浏览器会话档案名",
                    field_type="text",
                    required=False,
                    advanced=True,
                    default="default",
                    help_text="多账号切换时可指定不同会话名，仅允许字母、数字、下划线或短横线。",
                ),
                ConfigFieldSchema(
                    key="export_timeout_sec",
                    label="导出等待超时(秒)",
                    field_type="text",
                    required=False,
                    advanced=True,
                    default="45",
                ),
            ],
        )

    def get_profile_dir(self, profile_name: Any = "default") -> Path:
        safe_name = _sanitize_profile_name(profile_name)
        profile_dir = (self._profiles_root / safe_name).resolve()
        profile_dir.mkdir(parents=True, exist_ok=True)
        return profile_dir

    def _state_file(self, profile_name: Any = "default") -> Path:
        return self.get_profile_dir(profile_name) / "session_state.json"

    def get_login_status(
        self,
        config: Dict[str, Any],
        *,
        allow_purge: bool = True,
    ) -> Dict[str, Any]:
        profile_name = _sanitize_profile_name(config.get("profile_name"))
        profile_dir = self.get_profile_dir(profile_name)
        state_path = self._state_file(profile_name)
        ttl_sec = _resolve_login_ttl_sec(config)
        state: Dict[str, Any] = {
            "logged_in": False,
            "expired": False,
            "profile_name": profile_name,
            "profile_dir": str(profile_dir),
            "last_login_at": None,
            "login_ts": None,
            "expires_at": None,
            "remaining_sec": 0,
            "ttl_sec": ttl_sec,
            "last_url": "",
            "message": "尚未完成扫码登录，请点击【打开浏览器扫码登录】。",
        }
        if state_path.is_file():
            try:
                loaded = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state.update(loaded)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("读取腾讯文档会话状态失败 (%s): %s", state_path, exc)

        if state.get("logged_in"):
            login_ts = _parse_login_timestamp(state)
            now_ts = time.time()
            elapsed = (now_ts - login_ts) if login_ts is not None else float(ttl_sec + 1)
            if login_ts is None or elapsed >= ttl_sec:
                ttl_label = _format_ttl_label(ttl_sec)
                expired_payload: Dict[str, Any] = {
                    "logged_in": False,
                    "expired": True,
                    "profile_name": profile_name,
                    "profile_dir": str(profile_dir),
                    "last_login_at": None,
                    "login_ts": None,
                    "expires_at": None,
                    "remaining_sec": 0,
                    "ttl_sec": ttl_sec,
                    "last_url": str(state.get("last_url") or ""),
                    "message": f"直连账号登录信息已超过 {ttl_label}自动失效，请重新点击【打开浏览器扫码登录】。",
                }
                if allow_purge:
                    with tencent_docs_profile_lock(profile_dir, blocking=True, timeout=15.0):
                        _clear_profile_auth_state(profile_dir)
                        self._save_login_status(profile_name, expired_payload)
                return expired_payload

            remaining = max(0, int(ttl_sec - elapsed))
            state["expired"] = False
            state["ttl_sec"] = ttl_sec
            state["remaining_sec"] = remaining
            state["expires_at"] = _format_utc_iso(login_ts + ttl_sec)
            return state

        state["expired"] = bool(state.get("expired"))
        state["ttl_sec"] = ttl_sec
        state["remaining_sec"] = 0
        state["expires_at"] = None
        return state

    def _save_login_status(self, profile_name: str, payload: Dict[str, Any]) -> None:
        state_path = self._state_file(profile_name)
        _atomic_write_text(state_path, json.dumps(payload, ensure_ascii=False, indent=2))

    def _ensure_browser_ready(self) -> Dict[str, Any]:
        is_patched = (
            getattr(inspect_headless_browser, "__module__", "") != "src.utils.headless_browser_manager"
        )
        if not is_patched:
            cached = get_cached_browser_report(max_age_sec=120.0)
            if cached.get("chromium_complete") or cached.get("system_fallback_browser"):
                return cached
        report = inspect_headless_browser(probe_launch=False)
        if not report.get("chromium_complete") and not report.get("system_fallback_browser"):
            repair_headless_browser()
            report = inspect_headless_browser(probe_launch=False)
        return report

    def _poll_login_completion(
        self,
        context: Any,
        initial_page: Any,
        target_url: str,
        deadline: float,
    ) -> Tuple[bool, str, bool]:
        """轮询浏览器页面与 Cookie 直至确认进入非登录门禁页或窗口关闭。"""
        page = initial_page
        last_url = target_url
        page.goto(target_url, wait_until="domcontentloaded", timeout=60000)

        while time.monotonic() < deadline:
            active_page = _get_active_page(context, page)
            if active_page is None:
                return False, last_url, True
            page = active_page
            last_url = str(getattr(page, "url", "") or last_url)

            cookies = context.cookies(["https://docs.qq.com", "https://saas.docs.qq.com"])
            cookie_names = {str(c.get("name") or "") for c in cookies}
            has_session_cookie = bool(cookie_names & _SESSION_COOKIE_NAMES)
            if not _is_login_gate_url(last_url) and (
                has_session_cookie or "/sheet/" in last_url or "/smartsheet/" in last_url
            ):
                time.sleep(1.5)
                confirm_page = _get_active_page(context, page)
                if confirm_page is None:
                    return False, last_url, True
                last_url = str(getattr(confirm_page, "url", "") or last_url)
                if not _is_login_gate_url(last_url):
                    return True, last_url, False
            time.sleep(1.0)

        return False, last_url, False

    def launch_interactive_login(
        self,
        config: Dict[str, Any],
        wait_timeout_sec: int = 180,
    ) -> Dict[str, Any]:
        """启动可见浏览器等待用户微信/企业微信扫码登录，不绕过任何认证机制。"""
        target_url = _resolve_target_doc_url(config)
        profile_name = _sanitize_profile_name(config.get("profile_name"))
        profile_dir = self.get_profile_dir(profile_name)
        ttl_sec = _resolve_login_ttl_sec(config)
        current_status = self.get_login_status(config)

        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("未检测到 Playwright 运行时环境，无法启动交互式扫码窗口。") from exc

        report = self._ensure_browser_ready()
        raw_opts = get_launch_options(headless_override=False)
        deadline = time.monotonic() + max(15, wait_timeout_sec or 180)

        logged_in = False
        closed_by_user = False
        last_url = target_url
        context: Any = None

        with tencent_docs_profile_lock(profile_dir, blocking=True, timeout=120.0):
            if not current_status.get("logged_in"):
                _clear_profile_auth_state(profile_dir)
            with sync_playwright() as p:
                context = _open_persistent_context(p, profile_dir, report, raw_opts, headless=False)
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    logged_in, last_url, closed_by_user = self._poll_login_completion(
                        context, page, target_url, deadline
                    )
                except Exception as exc:
                    if _is_target_closed_error(exc):
                        closed_by_user = True
                        logger.info("用户提前关闭了腾讯文档扫码浏览器窗口 (%s): %s", profile_name, exc)
                    else:
                        raise
                finally:
                    _safe_close_context(context)

        now_ts = time.time()
        if logged_in:
            message = f"已完成扫码登录并保存本地会话（有效期 {_format_ttl_label(ttl_sec)}），现在可以读取工作表并预览同步。"
        elif closed_by_user:
            message = (
                "扫码浏览器窗口已关闭，尚未检测到登录完成。请重新点击按钮，在弹出窗口中完成微信/企业微信扫码"
                "并进入目标文档页后稍候几秒（系统会自动识别并保存会话，无需手动提前关闭窗口）。"
            )
        else:
            message = "等待扫码超时或页面仍停留在登录认证页，请重新打开窗口完成扫码。"

        status_payload = {
            "logged_in": logged_in,
            "expired": False,
            "closed_by_user": closed_by_user,
            "profile_name": profile_name,
            "profile_dir": str(profile_dir),
            "last_login_at": _format_utc_iso(now_ts) if logged_in else None,
            "login_ts": now_ts if logged_in else None,
            "expires_at": _format_utc_iso(now_ts + ttl_sec) if logged_in else None,
            "remaining_sec": ttl_sec if logged_in else 0,
            "ttl_sec": ttl_sec,
            "last_url": last_url,
            "message": message,
        }
        self._save_login_status(profile_name, status_payload)
        return {"ok": logged_in, **status_payload}

    def start_remote_login(
        self,
        config: Dict[str, Any],
        *,
        client_id: str = "",
        wait_timeout_sec: int = 180,
    ) -> Dict[str, Any]:
        """启动远程扫码会话：headless 打开登录页，后台线程截取二维码供局域网客户端展示。"""
        self._purge_remote_login_sessions()
        target_url = _resolve_target_doc_url(config)
        profile_name = _sanitize_profile_name(config.get("profile_name"))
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
            "expires_at": _format_utc_iso(float(entry.get("expires_at") or now)),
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
                return data_url, {"width": int(viewport.get("width") or 1280), "height": int(viewport.get("height") or 720)}
        except Exception as exc:
            logger.debug("扫码后页面截图失败: %s", exc)
        return "", {"width": int(viewport.get("width") or 1280), "height": int(viewport.get("height") or 720)}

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
                    # 首次登录会先弹「服务协议与隐私政策」，需要点 Agree 才会加载微信二维码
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
                    # 等待微信/企业微信二维码 iframe 加载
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
        entry = _REMOTE_LOGIN_SESSIONS.get(session_id)
        if entry is None:
            return
        profile_name = str(entry.get("profile_name") or "default")
        profile_dir = self.get_profile_dir(profile_name)
        ttl_sec = _resolve_login_ttl_sec(config)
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
            with tencent_docs_profile_lock(profile_dir, blocking=True, timeout=120.0):
                current_status = self.get_login_status(config)
                if not current_status.get("logged_in"):
                    _clear_profile_auth_state(profile_dir)
                with sync_playwright() as p:
                    context = _open_persistent_context(p, profile_dir, report, raw_opts, headless=True)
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
                        active_page = _get_active_page(context, page) or page
                        last_url = str(getattr(active_page, "url", "") or last_url)
                        if not _is_login_gate_url(last_url) and _is_document_url(last_url):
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
                _safe_close_context(context)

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
                    "last_login_at": _format_utc_iso(now_ts),
                    "login_ts": now_ts,
                    "expires_at": _format_utc_iso(now_ts + ttl_sec),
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

    def _read_cached_export(
        self,
        profile_dir: Path,
        doc_url: str,
        ttl_sec: int = 120,
        *,
        ignore_ttl: bool = False,
    ) -> Optional[List[Tuple[SheetMeta, TabularDataset]]]:
        return self._read_cached_export_with_parser(
            profile_dir, doc_url, ttl_sec=ttl_sec, ignore_ttl=ignore_ttl, parser=parse_xlsx_workbook_sheets
        )

    def _read_cached_export_with_parser(
        self,
        profile_dir: Path,
        doc_url: str,
        *,
        ttl_sec: int = 120,
        ignore_ttl: bool = False,
        parser: Any = parse_xlsx_workbook_sheets,
    ) -> Optional[Any]:
        hashed_cache, hashed_meta = _export_cache_paths(profile_dir, doc_url)
        legacy_cache = profile_dir / "export_cache.xlsx"
        legacy_meta = profile_dir / "export_cache_meta.json"
        with tencent_docs_profile_lock(profile_dir, blocking=True, timeout=15.0):
            candidates: List[Tuple[Path, Path]] = []
            if hashed_meta.is_file() and hashed_cache.is_file():
                candidates.append((hashed_cache, hashed_meta))
            if legacy_meta.is_file() and legacy_cache.is_file():
                candidates.append((legacy_cache, legacy_meta))
            for cache_path, meta_path in candidates:
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if not isinstance(meta, dict) or meta.get("doc_url") != doc_url:
                        continue
                    fetched_ts = float(meta.get("fetched_ts") or 0.0)
                    if not ignore_ttl and time.time() - fetched_ts > ttl_sec:
                        continue
                    return parser(cache_path, source_url=doc_url)
                except Exception as exc:
                    logger.debug("读取腾讯文档短缓存失败，将尝试回退或重新导出: %s", exc)
            return None

    def read_cached_export_indexed(
        self,
        config: Dict[str, Any],
        *,
        ignore_ttl: bool = True,
    ) -> List[Tuple[SheetMeta, TabularDataset, List[int]]]:
        """在 Profile 锁保护下按 doc_url 隔离读取最近一次导出工作簿（含 1-based 行号索引）。"""
        try:
            target_url = _resolve_target_doc_url(config)
            normalized_url = str(parse_online_doc_url(target_url)["normalized_url"])
        except Exception:
            return []
        profile_name = _sanitize_profile_name(config.get("profile_name"))
        profile_dir = self.get_profile_dir(profile_name)
        loaded = self._read_cached_export_with_parser(
            profile_dir,
            normalized_url,
            ignore_ttl=ignore_ttl,
            parser=parse_xlsx_workbook_sheets_indexed,
        )
        return list(loaded) if loaded is not None else []

    def _write_cached_export(self, profile_dir: Path, doc_url: str, export_path: Path) -> None:
        cache_path, meta_path = _export_cache_paths(profile_dir, doc_url)
        try:
            _atomic_write_bytes(cache_path, export_path.read_bytes())
            _atomic_write_text(
                meta_path,
                json.dumps({"doc_url": doc_url, "fetched_ts": time.time()}, ensure_ascii=False),
            )
        except OSError as exc:
            logger.warning("写入腾讯文档短缓存失败: %s", exc)

    def invalidate_cached_export(self, config: Dict[str, Any]) -> None:
        """远端写回生效后立即失效对应文档 URL 的导出缓存，防止后续预览误命中陈旧快照。"""
        try:
            target_url = _resolve_target_doc_url(config)
            normalized_url = str(parse_online_doc_url(target_url)["normalized_url"])
        except Exception:
            return
        profile_name = _sanitize_profile_name(config.get("profile_name"))
        profile_dir = self.get_profile_dir(profile_name)
        hashed_cache, hashed_meta = _export_cache_paths(profile_dir, normalized_url)
        legacy_cache = profile_dir / "export_cache.xlsx"
        legacy_meta = profile_dir / "export_cache_meta.json"
        with tencent_docs_profile_lock(profile_dir, blocking=True, timeout=15.0):
            for path in (hashed_cache, hashed_meta):
                if path.is_file():
                    try:
                        path.unlink()
                    except OSError as exc:
                        logger.debug("清理隔离导出缓存失败 (%s): %s", path, exc)
            if legacy_meta.is_file():
                try:
                    meta = json.loads(legacy_meta.read_text(encoding="utf-8"))
                    if isinstance(meta, dict) and meta.get("doc_url") == normalized_url:
                        for lp in (legacy_cache, legacy_meta):
                            if lp.is_file():
                                lp.unlink()
                except (OSError, json.JSONDecodeError) as exc:
                    logger.debug("清理旧导出缓存失败: %s", exc)

    def _export_sheets_with_browser(
        self,
        config: Dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> List[Tuple[SheetMeta, TabularDataset]]:
        status = self.get_login_status(config)
        if not status.get("logged_in"):
            raise PermissionError(
                str(
                    status.get("message")
                    or "尚未完成腾讯文档浏览器扫码登录，请先点击【打开浏览器扫码登录】完成微信/企业微信认证。"
                )
            )

        target_url = _resolve_target_doc_url(config)
        parsed_info = parse_online_doc_url(target_url)
        normalized_url = str(parsed_info["normalized_url"])
        profile_name = _sanitize_profile_name(config.get("profile_name"))
        profile_dir = self.get_profile_dir(profile_name)

        if not force_refresh:
            cached = self._read_cached_export(profile_dir, normalized_url)
            if cached is not None:
                return cached

        timeout_sec = max(15, int(str(config.get("export_timeout_sec") or "45").strip() or "45"))
        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("未检测到 Playwright 运行时环境，无法读取腾讯文档页面。") from exc

        report = self._ensure_browser_ready()
        raw_opts = get_launch_options(headless_override=True)

        with tencent_docs_profile_lock(profile_dir, blocking=True, timeout=120.0):
            with sync_playwright() as p:
                context = _open_persistent_context(p, profile_dir, report, raw_opts, headless=True)
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_sec * 1000)
                    try:
                        page.wait_for_selector(".menu-button-file", timeout=15000)
                    except Exception as wait_exc:
                        if _is_target_closed_error(wait_exc):
                            raise
                        logger.debug("等待菜单按钮超时，尝试容错探测菜单: %s", wait_exc)
                        time.sleep(0.5)

                    if _is_login_gate_url(page.url):
                        self._save_login_status(
                            profile_name,
                            {
                                "logged_in": False,
                                "profile_name": profile_name,
                                "profile_dir": str(profile_dir),
                                "last_login_at": None,
                                "last_url": page.url,
                                "message": "腾讯文档登录态已失效，请重新点击【打开浏览器扫码登录】。",
                            },
                        )
                        raise PermissionError("腾讯文档会话已过期或需要权限验证，请重新扫码登录。")

                    _wait_spreadsheet_app_ready(page)

                    self._last_export_error = None
                    self._last_export_stage = None
                    self._last_export_diag = {}
                    with tempfile.TemporaryDirectory() as tmp_dir:
                        export_path = self._try_trigger_xlsx_export(page, Path(tmp_dir), timeout_sec)
                        if export_path is not None and export_path.is_file():
                            self._write_cached_export(profile_dir, normalized_url, export_path)
                            return parse_xlsx_workbook_sheets(export_path, source_url=normalized_url)

                    detail_err = self._last_export_error
                    stage = self._last_export_stage or ""
                    menu_texts = [str(t) for t in (self._last_export_diag or {}).get("menu_texts") or []]
                    logger.warning(
                        "导出腾讯文档工作簿未完成 (url=%s, stage=%s, err=%s, menu=%s)",
                        normalized_url,
                        stage or None,
                        detail_err,
                        " | ".join(menu_texts[:12])[:800],
                    )
                    debug_dir = self._capture_export_diagnostics(page, profile_dir, target_url, normalized_url)
                    if detail_err:
                        raise RuntimeError(
                            f"导出远端 Excel 表格失败（{detail_err}）。"
                            "请检查网络连通性后重试，或使用【从剪贴板快速粘贴同步】。"
                        )
                    stage_hint = f" [阶段: {stage}]" if stage else ""
                    stage_reason = {
                        "menu_not_found": "未找到文档工具栏的『文件』菜单（页面可能仍在加载，或被权限/验证提示遮挡）",
                        "submenu_not_opened": "已打开『文件』菜单，但未找到『导出为/下载』入口（该账号可能只有查看权限，或文档处于只读/预览状态）",
                        "local_xlsx_not_found": "已打开『导出为』菜单，但未找到『本地Excel表格』子项（页面菜单结构可能已更新）",
                    }.get(stage, "当前文档页面未暴露标准 Excel 导出菜单")
                    debug_hint = f"，诊断快照: {debug_dir}" if debug_dir else ""
                    raise RuntimeError(
                        f"{stage_reason}{stage_hint}{debug_hint}。"
                        "请在已打开的浏览器中全选复制表格数据后，使用【从剪贴板快速粘贴同步】。"
                    )
                finally:
                    _safe_close_context(context)

    def _ensure_submenu_visible(
        self,
        page: Any,
        trigger_loc: Any,
        target_selectors: Tuple[str, ...],
        *,
        use_hover: bool = False,
        attempts: int = 4,
    ) -> Any:
        """点击或悬停菜单触发器并轮询确认目标子菜单项实际渲染可见，防延迟弹出后被重复点击误关。"""
        for attempt_idx in range(attempts):
            already_visible = _find_visible_locator(page, target_selectors)
            if already_visible is not None:
                return already_visible
            try:
                if use_hover:
                    trigger_loc.hover(timeout=3000)
                else:
                    trigger_loc.click(timeout=3000)
            except Exception as exc:
                if _is_target_closed_error(exc):
                    raise
                logger.debug("触发菜单交互重试图层: %s", exc)
            deadline = time.monotonic() + 1.6
            while time.monotonic() < deadline:
                found = _find_visible_locator(page, target_selectors)
                if found is not None:
                    return found
                time.sleep(0.15)
            if attempt_idx < attempts - 1:
                time.sleep(0.3)
        return None

    def _try_trigger_xlsx_export(
        self,
        page: Any,
        download_dir: Path,
        timeout_sec: int,
    ) -> Optional[Path]:
        """尝试通过页面菜单触发官方导出 .xlsx。

        菜单结构在不同企业版/灰度版本间存在差异，因此：
        1. 逐层探测（文件菜单 → 导出为/下载 → 本地Excel表格），严格类名优先、文本兜底；
        2. 菜单阶段失败时刷新页面重试一次，覆盖慢载与半渲染；
        3. 记录可见菜单文本与失败阶段，供上层落盘诊断。
        """
        self._last_export_error = None
        self._last_export_stage = None
        self._last_export_diag = {}

        for attempt_idx in range(2):
            try:
                export_path = self._attempt_menu_xlsx_export(page, download_dir, timeout_sec)
            except Exception as exc:
                if _is_target_closed_error(exc):
                    raise
                self._last_export_error = str(exc)
                logger.info("页面触发 Excel 导出未完成: %s", exc)
                export_path = None
            if export_path is not None:
                return export_path
            if attempt_idx > 0 or self._last_export_error:
                break
            if self._last_export_stage not in _MENU_STAGES:
                break
            if not self._reload_page_for_export(page, timeout_sec):
                break
            logger.info("导出菜单未就绪(%s)，已刷新页面并重试一次", self._last_export_stage)
        return None

    def _attempt_menu_xlsx_export(
        self,
        page: Any,
        download_dir: Path,
        timeout_sec: int,
    ) -> Optional[Path]:
        """单轮菜单点击导出流程；失败时写入精确阶段与菜单快照，不抛异常。"""
        diag: Dict[str, Any] = {
            "file_menu": False,
            "export_trigger": None,
            "local_item": False,
            "menu_texts": [],
        }
        self._last_export_diag = diag

        file_menu = _wait_first_visible_locator(page, self._FILE_MENU_SELECTORS, timeout_sec=3.0)
        if file_menu is None:
            self._last_export_stage = "menu_not_found"
            diag["menu_texts"] = self._collect_visible_menu_texts(page)
            return None
        diag["file_menu"] = True

        export_trigger, trigger_kind = self._open_export_trigger(page, file_menu)
        diag["export_trigger"] = trigger_kind
        if export_trigger is None:
            self._last_export_stage = "submenu_not_opened"
            diag["menu_texts"] = self._collect_visible_menu_texts(page)
            return None

        local_xlsx_loc = self._ensure_submenu_visible(
            page, export_trigger, self._LOCAL_XLSX_SELECTORS, use_hover=True, attempts=4
        )
        if local_xlsx_loc is None:
            self._last_export_stage = "local_xlsx_not_found"
            diag["menu_texts"] = self._collect_visible_menu_texts(page)
            return None
        diag["local_item"] = True

        with page.expect_download(timeout=timeout_sec * 1000) as dl_info:
            local_xlsx_loc.click(timeout=5000)
        dl = dl_info.value
        out_file = download_dir / (dl.suggested_filename or "tencent_export.xlsx")
        dl.save_as(str(out_file))
        return out_file

    def _open_export_trigger(self, page: Any, file_menu: Any) -> Tuple[Any, Optional[str]]:
        """展开文件菜单并定位「导出为/下载」触发器，返回 (locator, strict|loose|None)。"""
        trigger = self._ensure_submenu_visible(
            page, file_menu, self._EXPORT_TRIGGER_STRICT, use_hover=False, attempts=4
        )
        if trigger is not None:
            return trigger, "strict"

        for sel in self._FILE_MENU_SELECTORS[1:]:
            try:
                loc = page.locator(sel).first
                if loc.count() == 0 or not loc.is_visible():
                    continue
            except Exception as exc:
                if _is_target_closed_error(exc):
                    raise
                continue
            trigger = self._ensure_submenu_visible(
                page, loc, self._EXPORT_TRIGGER_STRICT, use_hover=False, attempts=2
            )
            if trigger is not None:
                return trigger, "strict"

        if not self._is_menu_overlay_visible(page):
            try:
                file_menu.click(timeout=2000)
            except Exception as exc:
                if _is_target_closed_error(exc):
                    raise
                logger.debug("重新展开文件菜单失败: %s", exc)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            found = _find_visible_locator(page, self._EXPORT_TRIGGER_LOOSE)
            if found is not None:
                return found, "loose"
            time.sleep(0.15)
        return None, None

    def _is_menu_overlay_visible(self, page: Any) -> bool:
        """判断文件菜单浮层是否已展开，避免重复点击把菜单关掉。"""
        try:
            loc = page.locator("[class*='mainmenu']")
            total = min(int(loc.count()), 12)
        except Exception:
            return False
        for idx in range(total):
            try:
                if loc.nth(idx).is_visible():
                    return True
            except Exception as exc:
                logger.debug("探测菜单浮层可见性失败: %s", exc)
                continue
        return False

    def _collect_visible_menu_texts(self, page: Any, limit: int = 40) -> List[str]:
        """采集当前可见菜单/浮层文本，失败时随日志与诊断文件一并留痕。"""
        evaluate = getattr(page, "evaluate", None)
        if not callable(evaluate):
            return []
        script = """() => {
            const out = [];
            const nodes = document.querySelectorAll(
                '[class*="mainmenu"], [class*="menu-"], [role="menu"], [role="menuitem"], [class*="dropdown"], [class*="popover"]'
            );
            for (const el of nodes) {
                const rect = el.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) continue;
                const text = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                if (!text || text.length > 200) continue;
                if (!out.includes(text)) out.push(text);
                if (out.length >= 40) break;
            }
            return out;
        }"""
        try:
            raw = evaluate(script)
        except Exception as exc:
            logger.debug("采集菜单文本失败: %s", exc)
            return []
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw][:limit]

    def _reload_page_for_export(self, page: Any, timeout_sec: int) -> bool:
        """刷新文档页面并等待表格引擎就绪，用于覆盖慢载/半渲染导致的菜单缺失。"""
        reload_fn = getattr(page, "reload", None)
        if not callable(reload_fn):
            return False
        try:
            reload_fn(wait_until="domcontentloaded", timeout=timeout_sec * 1000)
            _wait_spreadsheet_app_ready(page)
            time.sleep(0.4)
            return True
        except Exception as exc:
            if _is_target_closed_error(exc):
                raise
            logger.debug("刷新页面后重试导出失败: %s", exc)
            return False

    def _capture_export_diagnostics(
        self,
        page: Any,
        profile_dir: Path,
        doc_url: str,
        normalized_url: str,
    ) -> Optional[Path]:
        """导出失败时保存截图与菜单快照，便于在目标机器上定位真实页面状态。"""
        try:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            debug_root = Path(profile_dir) / "export_debug"
            out_dir = debug_root / f"fail_{stamp}"
            out_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "doc_url": doc_url,
                "normalized_url": normalized_url,
                "page_url": str(getattr(page, "url", "")),
                "stage": self._last_export_stage,
                "error": self._last_export_error,
                "diagnostics": self._last_export_diag,
            }
            (out_dir / "diagnostics.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            shot = getattr(page, "screenshot", None)
            if callable(shot):
                try:
                    shot(path=str(out_dir / "page.png"), full_page=False)
                except Exception as exc:
                    logger.debug("保存导出失败截图失败: %s", exc)
            self._prune_export_debug(debug_root, keep=5)
            return out_dir
        except Exception as exc:
            logger.debug("保存导出诊断信息失败: %s", exc)
            return None

    @staticmethod
    def _prune_export_debug(root: Path, keep: int = 5) -> None:
        try:
            snapshots = sorted(
                (item for item in root.iterdir() if item.is_dir() and item.name.startswith("fail_")),
                key=lambda item: item.name,
            )
        except Exception:
            return
        for stale in snapshots[:-keep]:
            shutil.rmtree(stale, ignore_errors=True)

    def test_connection(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
    ) -> ConnectionTestResult:
        del secrets
        try:
            target_url = _resolve_target_doc_url(config)
        except ValueError as exc:
            return ConnectionTestResult(ok=False, message=f"链接格式错误: {exc}")

        status = self.get_login_status(config)
        if not status.get("logged_in"):
            return ConnectionTestResult(
                ok=False,
                message=str(status.get("message") or "尚未完成扫码登录"),
                details={
                    "needs_browser_login": True,
                    "doc_url": target_url,
                    "profile_dir": status.get("profile_dir"),
                },
            )
        return ConnectionTestResult(
            ok=True,
            message=f"本地扫码会话有效（档案: {status.get('profile_name')}），目标链接已就绪。",
            details={"needs_browser_login": False, "doc_url": target_url, **status},
        )

    def list_sheets(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        **kwargs: Any,
    ) -> List[SheetMeta]:
        del secrets
        from ..strain_sheet_normalizer import (
            ALL_MATCHING_SHEETS_ID,
            ALL_STRAIN_SHEETS_ID,
            is_matching_detail_sheet,
            is_strain_inventory_sheet,
        )

        force_refresh = bool(kwargs.get("force_refresh", False))
        sheets = self._export_sheets_with_browser(config, force_refresh=force_refresh)
        metas = [meta for meta, _ in sheets]
        matching_sheets = [meta for meta, ds in sheets if is_matching_detail_sheet(meta.title, ds.headers)]
        strain_sheets = [meta for meta, ds in sheets if is_strain_inventory_sheet(meta.title, ds.headers)]
        aggregates: List[SheetMeta] = []
        if len(sheets) > 1 and matching_sheets:
            aggregates.append(
                SheetMeta(
                    sheet_id=ALL_MATCHING_SHEETS_ID,
                    title=f"全部分属配型明细合并 (自动跳过矩阵页，共 {len(matching_sheets)} 表)",
                    row_count=sum(m.row_count for m in matching_sheets),
                    col_count=max((m.col_count for m in matching_sheets), default=0),
                )
            )
        if len(sheets) > 1 and strain_sheets:
            aggregates.append(
                SheetMeta(
                    sheet_id=ALL_STRAIN_SHEETS_ID,
                    title=f"全部菌株分表合并 (自动跳过编码汇总，共 {len(strain_sheets)} 表)",
                    row_count=sum(m.row_count for m in strain_sheets),
                    col_count=max((m.col_count for m in strain_sheets), default=0),
                )
            )
        if aggregates:
            return [*aggregates, *metas]
        return metas

    def fetch_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        sheet_id: Optional[str] = None,
        **kwargs: Any,
    ) -> TabularDataset:
        del secrets
        from ..strain_sheet_normalizer import (
            ALL_MATCHING_SHEETS_ID,
            ALL_STRAIN_SHEETS_ID,
            is_matching_detail_sheet,
            merge_matching_workbook_sheets,
            merge_strain_workbook_sheets,
        )

        force_refresh = bool(kwargs.get("force_refresh", False))
        sheets = self._export_sheets_with_browser(config, force_refresh=force_refresh)
        if not sheets:
            raise ValueError("未从导出的工作簿中解析到任何有效工作表。")
        if sheet_id == ALL_MATCHING_SHEETS_ID:
            target_url = _resolve_target_doc_url(config)
            normalized_url = str(parse_online_doc_url(target_url)["normalized_url"])
            return merge_matching_workbook_sheets(sheets, source_url=normalized_url)
        if sheet_id == ALL_STRAIN_SHEETS_ID:
            target_url = _resolve_target_doc_url(config)
            normalized_url = str(parse_online_doc_url(target_url)["normalized_url"])
            return merge_strain_workbook_sheets(sheets, source_url=normalized_url)
        if sheet_id and sheet_id != "default":
            for meta, ds in sheets:
                if meta.sheet_id == sheet_id or meta.title == sheet_id:
                    return ds
            if sheet_id == "配型明细" and any(
                is_matching_detail_sheet(meta.title, ds.headers) for meta, ds in sheets
            ):
                target_url = _resolve_target_doc_url(config)
                normalized_url = str(parse_online_doc_url(target_url)["normalized_url"])
                return merge_matching_workbook_sheets(sheets, source_url=normalized_url)
        return sheets[0][1]
