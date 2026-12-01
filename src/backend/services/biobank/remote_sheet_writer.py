# -*- coding: utf-8 -*-
"""
远程共享表格写回抽象接口与腾讯文档企业版浏览器安全直写器。

核心安全设计：
1. 写前先强制导出最新工作簿，按 `保存位置` 精确对齐底部/中间预铺空行行号；
2. 双重防覆写校核（导出现场判定 + 浏览器激活单元格编辑框内容判空）；
3. 写入后等待自动保存提示，再关闭会话执行二次导出回读校验，确认远端已落盘。
"""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from .connectors.base import SheetMeta, TabularDataset
from .connectors.tencent_docs_browser import (
    TencentDocsBrowserConnector,
    _is_login_gate_url,
    _open_persistent_context,
    _resolve_target_doc_url,
    _safe_close_context,
    _sanitize_profile_name,
)
from .preservation_allocator import build_standard_row_values

logger = logging.getLogger(__name__)


class RemoteWriteResult(BaseModel):
    """远端写回结果契约。"""

    ok: bool
    verified: bool = False
    synced_codes: List[str] = Field(default_factory=list)
    failed_codes: List[str] = Field(default_factory=list)
    message: str = ""
    details: Dict[str, Any] = Field(default_factory=dict)


class RemoteSheetWriter(ABC):
    """远程共享表格写回抽象基类（预留浏览器直写与 OpenAPI V2 多实现）。"""

    @abstractmethod
    def write_strain_items(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        items: List[Dict[str, Any]],
        *,
        verify_after_write: bool = True,
    ) -> RemoteWriteResult:
        """将待保藏菌株记录写回远端共享文档并可选执行回读校验。"""


def _find_header_index(headers: List[str], candidates: Tuple[str, ...]) -> Optional[int]:
    lowered = {str(h).strip().lower(): i for i, h in enumerate(headers)}
    for cand in candidates:
        idx = lowered.get(cand.lower())
        if idx is not None:
            return idx
    return None


def _resolve_sheet_write_targets(
    sheets: List[Tuple[SheetMeta, TabularDataset]],
    items: List[Dict[str, Any]],
) -> Tuple[Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]], List[str]]:
    """
    结合最新导出的多表数据，确定每条菌株应写入的真实 Excel 行号并拦截已被占用的位置。
    返回 `(plan_by_sheet, missing_or_conflict_errors)`。
    """
    sheet_map: Dict[str, TabularDataset] = {meta.title.strip(): ds for meta, ds in sheets}
    plan_by_sheet: Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]] = {}
    errors: List[str] = []
    used_rows_by_sheet: Dict[str, set[int]] = {}

    for item in items:
        sheet_name = str(item.get("sheet_name") or item.get("genus_code") or "杂菌").strip()
        ds = sheet_map.get(sheet_name)
        if ds is None:
            errors.append(
                f"远端文档未找到工作表「{sheet_name}」，请先在在线表格新建该分表后重试或使用复制 TSV 粘贴。"
            )
            continue

        code_idx = _find_header_index(ds.headers, ("编号", "菌株编号", "sample_code"))
        name_idx = _find_header_index(ds.headers, ("种名", "物种", "species", "name"))
        loc_idx = _find_header_index(ds.headers, ("保存位置", "位置", "location"))

        target_pos = str(item.get("position") or "").strip().upper()
        sample_code = str(item.get("sample_code") or "").strip().upper()
        matched_empty_row: Optional[int] = None
        last_filled_excel_row = 2  # Excel 至少有表头(1)和示例行(2)
        already_exists = False
        reserved_rows = used_rows_by_sheet.setdefault(sheet_name, set())

        for row_offset, raw_row in enumerate(ds.rows):
            excel_row = row_offset + 2
            code_val = str(raw_row[code_idx]).strip().upper() if code_idx is not None and code_idx < len(raw_row) else ""
            name_val = str(raw_row[name_idx]).strip() if name_idx is not None and name_idx < len(raw_row) else ""
            loc_val = str(raw_row[loc_idx]).strip().upper() if loc_idx is not None and loc_idx < len(raw_row) else ""

            if code_val == sample_code and sample_code:
                already_exists = True
                break
            if code_val or name_val:
                last_filled_excel_row = excel_row

            if loc_val and loc_val == target_pos and excel_row not in reserved_rows:
                if code_val or name_val:
                    errors.append(
                        f"分表「{sheet_name}」第 {excel_row} 行 ({target_pos}) 已被「{code_val or name_val}」占用，已安全中止防覆写。"
                    )
                    matched_empty_row = -1
                    break
                matched_empty_row = excel_row
                break

        if already_exists:
            errors.append(f"远端分表「{sheet_name}」中已存在编号 {sample_code}，请先刷新查新避免重复。")
            continue
        if matched_empty_row == -1:
            continue

        if matched_empty_row is None:
            candidate_row = max(last_filled_excel_row + 1, int(item.get("target_excel_row") or (last_filled_excel_row + 1)))
            while candidate_row in reserved_rows:
                candidate_row += 1
            matched_empty_row = candidate_row

        reserved_rows.add(matched_empty_row)
        row_values = build_standard_row_values(item, ds.headers if ds.headers else None)
        plan_by_sheet.setdefault(sheet_name, []).append((item, matched_empty_row, row_values))

    return plan_by_sheet, errors


class TencentDocsBrowserWriter(RemoteSheetWriter):
    """基于已认证可见/无头 Playwright 持久化会话的腾讯文档企业版直写器。"""

    def __init__(self, browser_connector: Optional[TencentDocsBrowserConnector] = None) -> None:
        self.connector = browser_connector or TencentDocsBrowserConnector()

    def _switch_sheet_tab(self, page: Any, sheet_name: str) -> bool:
        tabs = page.locator(".tab-bar-item-title")
        count = tabs.count()
        for idx in range(count):
            loc = tabs.nth(idx)
            text = str(loc.inner_text() or "").strip()
            if text == sheet_name:
                loc.scroll_into_view_if_needed(timeout=5000)
                loc.click(timeout=5000)
                time.sleep(0.8)
                return True
        return False

    def _navigate_cell(self, page: Any, cell_ref: str) -> None:
        name_box = page.locator("input.bar-label").first
        name_box.click(timeout=5000)
        name_box.fill(cell_ref)
        name_box.press("Enter")
        time.sleep(0.3)

    def _read_active_cell_text(self, page: Any) -> str:
        editor = page.locator("#alloy-simple-text-editor").first
        if editor.count() == 0:
            return ""
        return str(editor.inner_text() or "").strip()

    def _write_row_into_sheet(self, page: Any, excel_row: int, values: List[str]) -> None:
        self._navigate_cell(page, f"A{excel_row}")
        existing_text = self._read_active_cell_text(page)
        if existing_text:
            raise RuntimeError(f"第 {excel_row} 行首格已存在内容 ({existing_text[:30]})，已中止防覆写。")

        tsv_line = "\t".join(v.replace("\t", " ").replace("\r", " ").replace("\n", " ") for v in values)
        pasted = False
        try:
            page.evaluate(
                "async (txt) => { await navigator.clipboard.writeText(txt); }",
                tsv_line,
            )
            page.keyboard.press("Control+v")
            time.sleep(0.6)
            after_a = self._read_active_cell_text(page)
            if after_a and values and after_a == values[0]:
                pasted = True
        except Exception as exc:
            logger.debug("剪贴板直贴写入未生效，将改用单元格逐格输入: %s", exc)

        if not pasted:
            self._navigate_cell(page, f"A{excel_row}")
            for col_i, val in enumerate(values):
                if col_i > 0:
                    page.keyboard.press("Tab")
                    time.sleep(0.08)
                if val:
                    page.keyboard.type(val, delay=5)
                    time.sleep(0.05)
            page.keyboard.press("Enter")
            time.sleep(0.4)

    def _wait_for_saved_tip(self, page: Any, timeout_sec: float = 10.0) -> None:
        deadline = time.monotonic() + timeout_sec
        tip_loc = page.locator("#status-tips-content").first
        while time.monotonic() < deadline:
            if tip_loc.count() > 0:
                txt = str(tip_loc.inner_text() or "").strip().lower()
                if any(kw in txt for kw in ("已保存", "saved", "just now", "刚刚", "few seconds")):
                    return
            time.sleep(0.5)

    def write_strain_items(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        items: List[Dict[str, Any]],
        *,
        verify_after_write: bool = True,
    ) -> RemoteWriteResult:
        del secrets
        if not items:
            return RemoteWriteResult(ok=True, verified=True, message="没有需要写回远端的记录。")

        status = self.connector.get_login_status(config)
        if not status.get("logged_in"):
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message="尚未完成腾讯文档扫码登录或会话已失效，请重新扫码后再试（可使用一键复制 TSV 兜底）。",
            )

        try:
            pre_sheets = self.connector._export_sheets_with_browser(config, force_refresh=True)
        except Exception as exc:
            logger.error("写前拉取远端工作簿失败: %s", exc)
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message=f"写前拉取远端工作簿失败: {exc}",
            )

        plan_by_sheet, plan_errors = _resolve_sheet_write_targets(pre_sheets, items)
        if plan_errors:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message="; ".join(plan_errors[:3]),
                details={"errors": plan_errors},
            )

        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-untyped]
        except ImportError as exc:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message=f"缺少 Playwright 运行时: {exc}",
            )

        from src.utils.headless_browser_manager import get_launch_options

        target_url = _resolve_target_doc_url(config)
        profile_name = _sanitize_profile_name(config.get("profile_name"))
        profile_dir = self.connector.get_profile_dir(profile_name)
        report = self.connector._ensure_browser_ready()
        raw_opts = get_launch_options(headless_override=True)

        attempted_codes: List[str] = []
        try:
            with sync_playwright() as p:
                context = _open_persistent_context(p, profile_dir, report, raw_opts, headless=True)
                try:
                    try:
                        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=target_url)
                    except Exception as perm_exc:
                        logger.debug("授予剪贴板权限忽略异常: %s", perm_exc)

                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_selector(".menu-button-file", timeout=15000)
                    time.sleep(1.8)

                    if _is_login_gate_url(page.url):
                        return RemoteWriteResult(
                            ok=False,
                            failed_codes=[str(it.get("sample_code") or "") for it in items],
                            message="腾讯文档登录会话已失效，请重新打开浏览器扫码登录。",
                        )

                    for sheet_name, entries in plan_by_sheet.items():
                        if not self._switch_sheet_tab(page, sheet_name):
                            raise RuntimeError(f"未能切换到远端工作表页签「{sheet_name}」")
                        for item, excel_row, row_values in entries:
                            self._write_row_into_sheet(page, excel_row, row_values)
                            attempted_codes.append(str(item.get("sample_code") or ""))

                    self._wait_for_saved_tip(page, timeout_sec=10.0)
                    time.sleep(1.5)
                finally:
                    _safe_close_context(context)
        except Exception as exc:
            logger.error("腾讯文档浏览器写入过程中断: %s", exc)
            all_codes = [str(it.get("sample_code") or "") for it in items]
            return RemoteWriteResult(
                ok=False,
                failed_codes=all_codes,
                message=f"浏览器写回未完成: {exc}",
            )

        if not verify_after_write:
            return RemoteWriteResult(
                ok=True,
                verified=False,
                synced_codes=attempted_codes,
                message=f"已向远端写入 {len(attempted_codes)} 条菌株记录。",
            )

        try:
            post_sheets = self.connector._export_sheets_with_browser(config, force_refresh=True)
        except Exception as exc:
            return RemoteWriteResult(
                ok=False,
                verified=False,
                failed_codes=attempted_codes,
                message=f"已发送写入指令但二次导出校验失败: {exc}",
            )

        remote_codes: set[str] = set()
        for _meta, ds in post_sheets:
            c_idx = _find_header_index(ds.headers, ("编号", "菌株编号", "sample_code"))
            if c_idx is None:
                continue
            for r in ds.rows:
                if c_idx < len(r) and r[c_idx]:
                    remote_codes.add(str(r[c_idx]).strip().upper())

        synced = [c for c in attempted_codes if c.upper() in remote_codes]
        failed = [c for c in attempted_codes if c.upper() not in remote_codes]
        ok = len(failed) == 0
        msg = (
            f"已写入并通过二次导出回读确认 {len(synced)} 条记录。"
            if ok
            else f"部分记录未在远端二次校验中检出 ({', '.join(failed)})，请点重试或复制 TSV 补充。"
        )
        return RemoteWriteResult(
            ok=ok,
            verified=ok,
            synced_codes=synced,
            failed_codes=failed,
            message=msg,
        )
