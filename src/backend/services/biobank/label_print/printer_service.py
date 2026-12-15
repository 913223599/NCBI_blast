# -*- coding: utf-8 -*-
"""
Windows 原生打印假脱机通信模块：纯标准库 ctypes 调用 winspool.drv 下发 RAW ZPL。

避免引入 pywin32 第三方强绑定，非 Windows 环境或未连接设备时自动降级返回虚拟仿真打印机。
"""
from __future__ import annotations

import ctypes
import importlib.util
import logging
import sys
from ctypes import wintypes
from typing import Any, Dict, List, Optional

from .dll_loader import get_datamatrix_encoder

logger = logging.getLogger(__name__)

_PRINTER_ENUM_LOCAL = 0x00000002
_PRINTER_ENUM_CONNECTIONS = 0x00000004
_VIRTUAL_PRINTER_NAME = "仿真测试虚拟打印机"


class _PrinterInfo1W(ctypes.Structure):
    _fields_ = (
        ("Flags", wintypes.DWORD),
        ("pDescription", wintypes.LPWSTR),
        ("pName", wintypes.LPWSTR),
        ("pComment", wintypes.LPWSTR),
    )


class _DocInfo1W(ctypes.Structure):
    _fields_ = (
        ("pDocName", wintypes.LPWSTR),
        ("pOutputFile", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
    )


def _get_win_last_error() -> int:
    fn: Any = getattr(ctypes, "get_last_error", None)
    if callable(fn):
        code = fn()
        if isinstance(code, int):
            return code
    return 0


def _load_winspool() -> Optional[Any]:
    if sys.platform != "win32":
        return None
    win_dll_cls = getattr(ctypes, "WinDLL", None)
    if win_dll_cls is None:
        return None
    try:
        winspool = win_dll_cls("winspool.drv", use_last_error=True)
        winspool.EnumPrintersW.argtypes = [
            wintypes.DWORD,
            wintypes.LPWSTR,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_ubyte),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
        ]
        winspool.EnumPrintersW.restype = wintypes.BOOL

        winspool.GetDefaultPrinterW.argtypes = [
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        winspool.GetDefaultPrinterW.restype = wintypes.BOOL

        winspool.OpenPrinterW.argtypes = [
            wintypes.LPWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
        ]
        winspool.OpenPrinterW.restype = wintypes.BOOL

        winspool.StartDocPrinterW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DocInfo1W),
        ]
        winspool.StartDocPrinterW.restype = wintypes.DWORD

        winspool.StartPagePrinter.argtypes = [ctypes.c_void_p]
        winspool.StartPagePrinter.restype = wintypes.BOOL

        winspool.WritePrinter.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        winspool.WritePrinter.restype = wintypes.BOOL

        winspool.EndPagePrinter.argtypes = [ctypes.c_void_p]
        winspool.EndPagePrinter.restype = wintypes.BOOL

        winspool.EndDocPrinter.argtypes = [ctypes.c_void_p]
        winspool.EndDocPrinter.restype = wintypes.BOOL

        winspool.ClosePrinter.argtypes = [ctypes.c_void_p]
        winspool.ClosePrinter.restype = wintypes.BOOL
        return winspool
    except Exception as exc:
        logger.warning("加载 winspool.drv 失败，将降级为虚拟仿真模式: %s", exc)
        return None


def _get_default_printer_name(winspool: Any) -> str:
    buf_len = wintypes.DWORD(0)
    winspool.GetDefaultPrinterW(None, ctypes.byref(buf_len))
    if buf_len.value <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(buf_len.value)
    if winspool.GetDefaultPrinterW(buf, ctypes.byref(buf_len)):
        return str(buf.value or "")
    return ""


def _enum_windows_printers(winspool: Any) -> List[Dict[str, Any]]:
    flags = _PRINTER_ENUM_LOCAL | _PRINTER_ENUM_CONNECTIONS
    needed = wintypes.DWORD(0)
    returned = wintypes.DWORD(0)
    winspool.EnumPrintersW(flags, None, 1, None, 0, ctypes.byref(needed), ctypes.byref(returned))
    if needed.value <= 0:
        return []

    raw_buf = (ctypes.c_ubyte * needed.value)()
    ok = winspool.EnumPrintersW(
        flags,
        None,
        1,
        raw_buf,
        needed.value,
        ctypes.byref(needed),
        ctypes.byref(returned),
    )
    if not ok or returned.value <= 0:
        return []

    default_name = _get_default_printer_name(winspool)
    array_ptr = ctypes.cast(raw_buf, ctypes.POINTER(_PrinterInfo1W))
    printers: List[Dict[str, Any]] = []
    for idx in range(int(returned.value)):
        info = array_ptr[idx]
        name = str(info.pName or "").strip()
        if not name:
            continue
        desc = str(info.pDescription or info.pComment or "").strip()
        upper_name = name.upper()
        is_zebra = any(k in upper_name for k in ("ZEBRA", "GT820", "GT800", "ZDESIGNER", "ZPL"))
        printers.append(
            {
                "name": name,
                "description": desc,
                "is_default": name == default_name,
                "is_zebra": is_zebra,
                "is_virtual": False,
            }
        )
    printers.sort(key=lambda item: (not item["is_zebra"], not item["is_default"], item["name"]))
    return printers


class PrinterService:
    """Windows 打印机枚举与 RAW ZPL 下发服务。"""

    VIRTUAL_PRINTER_NAME = _VIRTUAL_PRINTER_NAME

    @staticmethod
    def get_printers() -> List[Dict[str, Any]]:
        """获取系统中已安装的打印机列表；斑马机型与默认打印机自动置顶。"""
        winspool = _load_winspool()
        if winspool is not None:
            try:
                printers = _enum_windows_printers(winspool)
                if printers:
                    return printers
            except Exception as exc:
                logger.warning("枚举 Windows 打印机列表异常: %s", exc)

        return [
            {
                "name": _VIRTUAL_PRINTER_NAME,
                "description": "离线/仿真模式虚拟打印机（不下发真实硬件）",
                "is_default": True,
                "is_zebra": True,
                "is_virtual": True,
            }
        ]

    @staticmethod
    def send_raw_zpl(
        printer_name: str,
        zpl_data: str | bytes,
        doc_name: str = "Label_Print_Job",
    ) -> Dict[str, Any]:
        """以 RAW 模式向目标打印机下发 UTF-8 ZPL 指令流。"""
        raw_bytes = zpl_data.encode("utf-8") if isinstance(zpl_data, str) else bytes(zpl_data)
        target_name = str(printer_name or "").strip()

        winspool = _load_winspool()
        if (
            winspool is None
            or not target_name
            or target_name == _VIRTUAL_PRINTER_NAME
        ):
            return {
                "success": True,
                "simulated": True,
                "message": "仿真打印模式：已生成 ZPL 指令并模拟发送",
                "bytes_sent": len(raw_bytes),
            }

        h_printer = ctypes.c_void_p()
        opened = False
        doc_started = False
        page_started = False
        try:
            if not winspool.OpenPrinterW(target_name, ctypes.byref(h_printer), None):
                err_code = _get_win_last_error()
                return {
                    "success": False,
                    "simulated": False,
                    "message": f"无法打开打印机「{target_name}」(WinError {err_code})",
                    "bytes_sent": 0,
                }
            opened = True

            doc_info = _DocInfo1W(pDocName=doc_name, pOutputFile=None, pDatatype="RAW")
            job_id = int(winspool.StartDocPrinterW(h_printer, 1, ctypes.byref(doc_info)))
            if job_id <= 0:
                err_code = _get_win_last_error()
                return {
                    "success": False,
                    "simulated": False,
                    "message": f"创建打印任务失败 (WinError {err_code})",
                    "bytes_sent": 0,
                }
            doc_started = True

            if not winspool.StartPagePrinter(h_printer):
                err_code = _get_win_last_error()
                return {
                    "success": False,
                    "simulated": False,
                    "message": f"启动打印页失败 (WinError {err_code})",
                    "bytes_sent": 0,
                }
            page_started = True

            written = wintypes.DWORD(0)
            buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
            if not winspool.WritePrinter(h_printer, buf, len(raw_bytes), ctypes.byref(written)):
                err_code = _get_win_last_error()
                return {
                    "success": False,
                    "simulated": False,
                    "message": f"写入打印数据失败 (WinError {err_code})",
                    "bytes_sent": int(written.value),
                }

            return {
                "success": True,
                "simulated": False,
                "message": f"打印任务发送成功，任务号: {job_id}",
                "job_id": job_id,
                "bytes_sent": int(written.value),
            }
        except Exception as exc:
            logger.exception("向打印机 [%s] 发送 RAW ZPL 失败: %s", target_name, exc)
            return {
                "success": False,
                "simulated": False,
                "message": f"打印机发送失败: {exc}",
                "bytes_sent": 0,
            }
        finally:
            if page_started and h_printer:
                try:
                    winspool.EndPagePrinter(h_printer)
                except Exception as exc:
                    logger.debug("EndPagePrinter 清理失败: %s", exc)
            if doc_started and h_printer:
                try:
                    winspool.EndDocPrinter(h_printer)
                except Exception as exc:
                    logger.debug("EndDocPrinter 清理失败: %s", exc)
            if opened and h_printer:
                try:
                    winspool.ClosePrinter(h_printer)
                except Exception as exc:
                    logger.debug("ClosePrinter 清理失败: %s", exc)

    @staticmethod
    def send_calibration_command(printer_name: str) -> Dict[str, Any]:
        """发送介质传感器校准指令 (^XA~JC^XZ)。"""
        return PrinterService.send_raw_zpl(
            printer_name,
            "^XA~JC^XZ\n",
            doc_name="Calibrate_Printer",
        )

    @staticmethod
    def get_runtime_capabilities() -> Dict[str, Any]:
        """探测标签打印后端运行能力与依赖就绪状态。"""
        encoder, dmtx_err = get_datamatrix_encoder()
        return {
            "platform": sys.platform,
            "winspool_available": _load_winspool() is not None,
            "pil_available": importlib.util.find_spec("PIL") is not None,
            "datamatrix_available": encoder is not None,
            "datamatrix_error": dmtx_err,
            "qrcode_available": importlib.util.find_spec("qrcode") is not None,
            "barcode_available": importlib.util.find_spec("barcode") is not None,
        }
