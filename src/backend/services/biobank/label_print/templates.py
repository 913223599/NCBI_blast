# -*- coding: utf-8 -*-
"""
标签模板管理、动态变量与日期宏插值渲染引擎。

内建模板以 2mL 冷冻管 DM 码模板 (`cryovial_2ml_dm`) 为默认首选，
同时兼容标准单管条码、贝迪 THT-163-499 连体套装、通用资产及序列流水模板。
"""
from __future__ import annotations

import copy
import datetime
import io
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .config import CUSTOM_TEMPLATES_DIR

logger = logging.getLogger(__name__)

_SAFE_TEMPLATE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DATE_MACRO_RE = re.compile(r"\{date(?::([^}]+))?\}")

BUILTIN_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "cryovial_2ml_dm": {
        "id": "cryovial_2ml_dm",
        "name": "2mL 冷冻管模板 (30x15mm · DM 码)",
        "description": "菌毒种库首选 30x15mm 冻存管模板：圆角外框、中文种名、学名、菌株编号、冻存日期、盒位、代数、管序与 DataMatrix 二维码",
        "is_custom": False,
        "media_spec_id": "dual_30x15_g2",
        "fields": [
            {"key": "name", "label": "菌株/样本名称", "default": "大肠杆菌 DH5α"},
            {"key": "latin_name", "label": "学名/描述", "default": "E. coli DH5α"},
            {"key": "passage", "label": "代数", "default": "P1"},
            {"key": "tube_order", "label": "管序", "default": "1/3"},
            {"key": "location", "label": "盒位/位置", "default": "HJBV-AA-01"},
            {"key": "date", "label": "冻存日期", "default": "2026-12-02"},
            {"key": "vial_id", "label": "冻存编号", "default": "HJBV0001"},
            {"key": "original_code", "label": "原始编号", "default": "S-01"},
        ],
        "elements": [
            {"type": "rect", "x": 7, "y": 4, "w": 226, "h": 110, "thickness": 2, "corner_radius": 8, "filled": False, "locked": True},
            {"type": "text", "x": 17, "y": 8, "size": 16, "font_family": "msyh", "bold": True, "align": "left", "rotation": 0, "content": "{name}"},
            {"type": "line", "x": 7, "y": 29, "x2": 233, "y2": 29, "width": 1, "locked": False},
            {"type": "text", "x": 17, "y": 33, "size": 16, "font_family": "arial", "bold": True, "align": "left", "rotation": 0, "content": "{latin_name}"},
            {"type": "text", "x": 17, "y": 53, "size": 16, "font_family": "arial", "bold": True, "align": "left", "rotation": 0, "content": "{vial_id}"},
            {"type": "text", "x": 17, "y": 74, "size": 16, "font_family": "arial", "bold": True, "align": "left", "rotation": 0, "content": "{date}"},
            {"type": "text", "x": 17, "y": 94, "size": 16, "font_family": "simhei", "bold": True, "align": "left", "rotation": 0, "content": "{location}"},
            {"type": "text", "x": 160, "y": 95, "size": 11, "font_family": "arial", "bold": True, "align": "right", "invert": True, "rotation": 0, "content": "{tube_order}"},
            {"type": "datamatrix", "x": 170, "y": 53, "size": 57, "w": 57, "h": 57, "rotation": 0, "content": "{vial_id}"},
            {"type": "text", "x": 227, "y": 10, "size": 16, "font_family": "arial", "bold": True, "align": "right", "rotation": 0, "content": "{passage}"},
        ],
    },
    "phage_cryovial_2ml_dm": {
        "id": "phage_cryovial_2ml_dm",
        "name": "2mL 噬菌体冷冻管模板 (30x15mm · DM 码)",
        "description": "噬菌体专用 30x15mm 冻存管模板：展示噬菌体名称、代数、管序、冻存编号、宿主菌编号、效价/原编号、位置、日期与 DataMatrix 二维码",
        "is_custom": False,
        "media_spec_id": "dual_30x15_g2",
        "fields": [
            {"key": "name", "label": "噬菌体名称", "default": "副溶血弧菌噬菌体"},
            {"key": "vial_id", "label": "噬菌体编号", "default": "HJPV0001"},
            {"key": "host", "label": "宿主菌编号", "default": "HJBV0008"},
            {"key": "titer", "label": "效价 (PFU/mL)", "default": "2e10"},
            {"key": "location", "label": "盒位/位置", "default": "HJPV-AA-01"},
            {"key": "date", "label": "冻存日期", "default": "2026-12-02"},
            {"key": "passage", "label": "代数", "default": "P1"},
            {"key": "tube_order", "label": "管序", "default": "1/3"},
            {"key": "phage_original_code", "label": "噬菌体原编号", "default": "HP001"},
        ],
        "elements": [
            {"type": "rect", "x": 7, "y": 4, "w": 226, "h": 110, "thickness": 2, "corner_radius": 8, "filled": False, "locked": True},
            {"type": "text", "x": 15, "y": 8, "size": 15, "font_family": "msyh", "bold": True, "align": "left", "rotation": 0, "content": "{name}"},
            {"type": "text", "x": 227, "y": 9, "size": 15, "font_family": "arial", "bold": True, "align": "right", "rotation": 0, "content": "{passage}"},
            {"type": "line", "x": 7, "y": 29, "x2": 233, "y2": 29, "width": 1, "locked": False},
            {"type": "text", "x": 15, "y": 33, "size": 14, "font_family": "arial", "bold": True, "align": "left", "rotation": 0, "content": "{vial_id}  {phage_original_code}"},
            {"type": "text", "x": 15, "y": 50, "size": 12, "font_family": "msyh", "bold": True, "align": "left", "rotation": 0, "content": "H:{host}"},
            {"type": "text", "x": 15, "y": 65, "size": 12, "font_family": "arial", "bold": False, "align": "left", "rotation": 0, "content": "T:{titer}"},
            {"type": "text", "x": 15, "y": 80, "size": 12, "font_family": "arial", "bold": False, "align": "left", "rotation": 0, "content": "{date}"},
            {"type": "text", "x": 15, "y": 95, "size": 13, "font_family": "simhei", "bold": True, "align": "left", "rotation": 0, "content": "{location}"},
            {"type": "text", "x": 160, "y": 95, "size": 11, "font_family": "arial", "bold": True, "align": "right", "invert": True, "rotation": 0, "content": "{tube_order}"},
            {"type": "datamatrix", "x": 170, "y": 53, "size": 57, "w": 57, "h": 57, "rotation": 0, "content": "{vial_id}"},
        ],
    },
    "cryovial_tube": {
        "id": "cryovial_tube",
        "name": "生物实验室标准单管冻存标签 (30x15mm · 条码)",
        "description": "30x15mm 经典条码版：代数与位置独立拆分、上半部大字全宽展示、底部近乎等宽 Code128 条码",
        "is_custom": False,
        "media_spec_id": "dual_30x15_g2",
        "fields": [
            {"key": "name", "label": "菌株/样本名称", "default": "大肠杆菌 DH5α"},
            {"key": "latin_name", "label": "学名/描述", "default": "E. coli DH5α"},
            {"key": "passage", "label": "代数", "default": "P1"},
            {"key": "tube_order", "label": "管序", "default": "1/3"},
            {"key": "location", "label": "盒位/位置", "default": "HJBV-AA-01"},
            {"key": "date", "label": "冻存日期", "default": "2026-12-02"},
            {"key": "vial_id", "label": "冻存编号", "default": "HJBV0001"},
        ],
        "elements": [
            {"type": "rect", "x": 2, "y": 2, "w": 236, "h": 116, "thickness": 1, "corner_radius": 2, "filled": False, "locked": True},
            {"type": "text", "x": 8, "y": 6, "size": 16, "font_family": "msyh", "bold": True, "align": "left", "rotation": 0, "content": "{name}"},
            {"type": "line", "x": 4, "y": 26, "x2": 234, "y2": 26, "width": 1, "locked": True},
            {"type": "text", "x": 8, "y": 30, "size": 13, "font_family": "arial", "bold": False, "align": "left", "rotation": 0, "content": "{latin_name}"},
            {"type": "text", "x": 8, "y": 48, "size": 12, "font_family": "msyh", "bold": False, "align": "left", "rotation": 0, "content": "{passage}  |  {location}  |  {date}"},
            {"type": "barcode", "barcode_type": "code128", "x": 8, "y": 66, "h": 46, "content": "{vial_id}", "show_text": True, "rotation": 0},
        ],
    },
    "cryovial_combo": {
        "id": "cryovial_combo",
        "name": "生物冻存管【管身+顶盖贴】连体套装 (贝迪 THT-163-499)",
        "description": "35x13mm 贝迪标准套装：管身底部等宽条码 + 顶盖独立代数位置与微型 DM 码",
        "is_custom": False,
        "media_spec_id": "tht_163_499_dual",
        "fields": [
            {"key": "name", "label": "菌株/样本名称", "default": "大肠杆菌 DH5α"},
            {"key": "latin_name", "label": "学名/描述", "default": "E. coli DH5α"},
            {"key": "passage", "label": "代数", "default": "P1"},
            {"key": "tube_order", "label": "管序", "default": "1/3"},
            {"key": "location", "label": "盒位/位置", "default": "HJBV-AA-01"},
            {"key": "date", "label": "冻存日期", "default": "2026-12-02"},
            {"key": "vial_id", "label": "冻存编号", "default": "HJBV0001"},
        ],
        "elements": [
            {"type": "rect", "x": 2, "y": 2, "w": 180, "h": 100, "thickness": 1, "corner_radius": 2, "filled": False, "locked": True},
            {"type": "text", "x": 6, "y": 5, "size": 14, "font_family": "msyh", "bold": True, "align": "left", "rotation": 0, "content": "{name}"},
            {"type": "line", "x": 4, "y": 22, "x2": 180, "y2": 22, "width": 1, "locked": True},
            {"type": "text", "x": 6, "y": 25, "size": 11, "font_family": "arial", "bold": False, "align": "left", "rotation": 0, "content": "{latin_name}"},
            {"type": "text", "x": 6, "y": 42, "size": 11, "font_family": "msyh", "bold": False, "align": "left", "rotation": 0, "content": "{passage} | {location} | {date}"},
            {"type": "barcode", "barcode_type": "code128", "x": 6, "y": 58, "w": 172, "h": 40, "content": "{vial_id}", "show_text": True, "rotation": 0},
            {"type": "line", "x": 188, "y": 2, "x2": 188, "y2": 102, "width": 1, "dashed": True, "locked": True},
            {"type": "circle", "cx": 235, "cy": 52, "r": 38, "thickness": 1, "dashed": True, "filled": False, "locked": True},
            {"type": "text", "x": 235, "y": 17, "size": 10, "font_family": "arial", "bold": True, "align": "center", "rotation": 0, "content": "{passage} · {location}"},
            {"type": "datamatrix", "x": 218, "y": 35, "size": 34, "rotation": 0, "content": "{vial_id}"},
            {"type": "text", "x": 235, "y": 72, "size": 12, "font_family": "arial", "bold": True, "align": "center", "rotation": 0, "content": "{vial_id}"},
        ],
    },
    "asset_qr": {
        "id": "asset_qr",
        "name": "通用试剂与资产二维码标签",
        "description": "30x15mm 大字版标签：品名、编号、位置/人员与 QR 码",
        "is_custom": False,
        "media_spec_id": "dual_30x15_g2",
        "fields": [
            {"key": "title", "label": "物品名称", "default": "细菌样本管"},
            {"key": "code", "label": "编号", "default": "HJBV0001"},
            {"key": "user", "label": "位置/人员", "default": "HJBV-AA-01"},
            {"key": "date", "label": "日期", "default": "2026-12-02"},
        ],
        "elements": [
            {"type": "rect", "x": 2, "y": 2, "w": 236, "h": 116, "thickness": 1, "corner_radius": 2, "filled": False, "locked": True},
            {"type": "text", "x": 8, "y": 6, "size": 16, "font_family": "msyh", "bold": True, "align": "left", "rotation": 0, "content": "{title}"},
            {"type": "line", "x": 4, "y": 28, "x2": 150, "y2": 28, "width": 1, "locked": True},
            {"type": "text", "x": 8, "y": 34, "size": 14, "font_family": "msyh", "bold": False, "align": "left", "rotation": 0, "content": "编号: {code}"},
            {"type": "text", "x": 8, "y": 58, "size": 14, "font_family": "msyh", "bold": False, "align": "left", "rotation": 0, "content": "位置: {user}"},
            {"type": "text", "x": 8, "y": 86, "size": 14, "font_family": "msyh", "bold": False, "align": "left", "rotation": 0, "content": "日期: {date}"},
            {"type": "qr", "x": 158, "y": 24, "mag": 3, "rotation": 0, "content": "{code}"},
        ],
    },
    "serial_sn": {
        "id": "serial_sn",
        "name": "SN 序列号流水标签",
        "description": "30x15mm 极简设备或冻存批号序列标签，超大字号清晰打印",
        "is_custom": False,
        "media_spec_id": "dual_30x15_g2",
        "fields": [
            {"key": "model", "label": "批次/型号", "default": "BIO-2026"},
            {"key": "sn", "label": "序列编号", "default": "SN202612020001"},
        ],
        "elements": [
            {"type": "rect", "x": 2, "y": 2, "w": 236, "h": 116, "thickness": 1, "corner_radius": 2, "filled": False, "locked": True},
            {"type": "text", "x": 8, "y": 7, "size": 14, "font_family": "msyh", "bold": True, "align": "left", "rotation": 0, "content": "MODEL: {model}"},
            {"type": "line", "x": 4, "y": 26, "x2": 234, "y2": 26, "width": 1, "locked": True},
            {"type": "barcode", "barcode_type": "code128", "x": 8, "y": 32, "h": 46, "content": "{sn}", "show_text": True, "rotation": 0},
            {"type": "text", "x": 120, "y": 92, "size": 16, "font_family": "arial", "bold": True, "align": "center", "rotation": 0, "content": "{sn}"},
        ],
    },
}


def _resolve_date_macro(match: re.Match[str], now: datetime.datetime) -> str:
    param = (match.group(1) or "").strip()
    target = now
    fmt = "YYYY-MM-DD"
    if param:
        if param.startswith("+") and param.endswith("d") and param[1:-1].isdigit():
            target = now + datetime.timedelta(days=int(param[1:-1]))
        elif param.startswith("+") and param.endswith("y") and param[1:-1].isdigit():
            years = int(param[1:-1])
            try:
                target = now.replace(year=now.year + years)
            except ValueError:
                target = now + datetime.timedelta(days=365 * years)
        else:
            fmt = param

    if fmt == "YYYYMMDD":
        return target.strftime("%Y%m%d")
    if fmt == "YYYY/MM/DD":
        return target.strftime("%Y/%m/%d")
    if fmt == "HH:mm:ss":
        return target.strftime("%H:%M:%S")
    if fmt == "YYYY-MM-DD HH:mm":
        return target.strftime("%Y-%m-%d %H:%M")
    return target.strftime("%Y-%m-%d")


_KNOWN_OPTIONAL_PLACEHOLDERS = (
    "name",
    "latin_name",
    "subtitle",
    "vial_id",
    "code",
    "sn",
    "location",
    "passage",
    "tube_order",
    "original_code",
    "phage_original_code",
    "host",
    "initial_host",
    "optimal_host",
    "titer",
    "storage_medium",
    "lifestyle",
    "sample_type",
    "title",
    "user",
    "model",
    "sample_code",
    "box_code",
    "source_flag",
)


def interpolate_label_text(raw_text: Any, data: Optional[Dict[str, Any]]) -> str:
    """将模板占位符 ({key}) 与动态日期/宏占位符替换为最终文本；空或缺失已知字段消隐。"""
    if raw_text is None:
        return ""
    text = str(raw_text)
    if not text:
        return ""
    item = data or {}

    for key, val in item.items():
        text = text.replace(f"{{{key}}}", "" if val is None else str(val))

    if "{inspector}" in text:
        text = text.replace("{inspector}", str(item.get("inspector") or "QC-01"))
    if "{batch}" in text:
        text = text.replace("{batch}", str(item.get("batch") or "B2026-A"))

    if "{date" in text:
        now = datetime.datetime.now()
        text = _DATE_MACRO_RE.sub(lambda m: _resolve_date_macro(m, now), text)

    for opt_key in _KNOWN_OPTIONAL_PLACEHOLDERS:
        placeholder = f"{{{opt_key}}}"
        if placeholder in text:
            text = text.replace(placeholder, "")
    return text


def _validate_template_id(template_id: str) -> str:
    cleaned = str(template_id or "").strip()
    if not _SAFE_TEMPLATE_ID_RE.match(cleaned):
        raise ValueError(f"非法模板 ID: {template_id!r}，仅允许字母、数字、下划线和短横线")
    return cleaned


class TemplateManager:
    """标签模板集中管理器：支持内置模板与自定义模板 JSON 持久化。"""

    @classmethod
    def _resolve_custom_dir(cls, custom_dir: Optional[Path] = None) -> Path:
        target = custom_dir or CUSTOM_TEMPLATES_DIR
        target.mkdir(parents=True, exist_ok=True)
        return target

    @classmethod
    def get_all_templates(cls, custom_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
        templates: List[Dict[str, Any]] = [copy.deepcopy(t) for t in BUILTIN_TEMPLATES.values()]
        target_dir = cls._resolve_custom_dir(custom_dir)

        for json_file in sorted(target_dir.glob("*.json")):
            try:
                tpl_data = json.loads(json_file.read_text(encoding="utf-8"))
                if not isinstance(tpl_data, dict):
                    continue
                tpl_id = str(tpl_data.get("id") or json_file.stem)
                if tpl_id in BUILTIN_TEMPLATES:
                    continue
                tpl_data["id"] = tpl_id
                tpl_data["is_custom"] = True
                templates.append(tpl_data)
            except Exception as exc:
                logger.warning("读取自定义标签模板失败 (%s): %s", json_file.name, exc)
        return templates

    @classmethod
    def get_template(
        cls,
        template_id: str,
        custom_dir: Optional[Path] = None,
    ) -> Optional[Dict[str, Any]]:
        if template_id in BUILTIN_TEMPLATES:
            return copy.deepcopy(BUILTIN_TEMPLATES[template_id])
        try:
            safe_id = _validate_template_id(template_id)
        except ValueError:
            return None

        custom_file = cls._resolve_custom_dir(custom_dir) / f"{safe_id}.json"
        if not custom_file.is_file():
            return None
        try:
            data = json.loads(custom_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["is_custom"] = True
                data["id"] = str(data.get("id") or safe_id)
                return data
        except Exception as exc:
            logger.warning("解析自定义标签模板失败 (%s): %s", safe_id, exc)
        return None

    @classmethod
    def save_custom_template(
        cls,
        template_data: Dict[str, Any],
        custom_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        payload = copy.deepcopy(template_data)
        raw_id = str(payload.get("id") or "").strip()
        if not raw_id or raw_id in BUILTIN_TEMPLATES:
            tpl_id = f"tpl_custom_{int(time.time() * 1000)}"
        else:
            tpl_id = _validate_template_id(raw_id)

        payload["id"] = tpl_id
        payload["is_custom"] = True
        payload["updated_at"] = time.time()
        if not isinstance(payload.get("fields"), list):
            payload["fields"] = []
        if not isinstance(payload.get("elements"), list):
            payload["elements"] = []

        file_path = cls._resolve_custom_dir(custom_dir) / f"{tpl_id}.json"
        file_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    @classmethod
    def delete_custom_template(
        cls,
        template_id: str,
        custom_dir: Optional[Path] = None,
    ) -> bool:
        if template_id in BUILTIN_TEMPLATES:
            return False
        safe_id = _validate_template_id(template_id)
        custom_file = cls._resolve_custom_dir(custom_dir) / f"{safe_id}.json"
        if custom_file.is_file():
            custom_file.unlink()
            return True
        return False

    @classmethod
    def generate_sample_excel_bytes(
        cls,
        template_id: str,
        custom_dir: Optional[Path] = None,
    ) -> bytes:
        """根据模板字段动态生成标准 Excel 导入示例样表字节流。"""
        from openpyxl import Workbook

        tpl = cls.get_template(template_id, custom_dir=custom_dir) or BUILTIN_TEMPLATES["cryovial_2ml_dm"]
        fields = tpl.get("fields", [])
        headers = [str(field.get("key") or "") for field in fields if str(field.get("key") or "")]
        today = datetime.date.today().isoformat()
        sample_rows: List[Dict[str, str]] = []

        for idx in range(1, 6):
            row: Dict[str, str] = {}
            for field in fields:
                key = str(field.get("key") or "")
                if not key:
                    continue
                default_val = str(field.get("default") or "")
                if key == "vial_id":
                    row[key] = f"HJBV{idx:04d}"
                elif key == "passage":
                    row[key] = f"P{idx}"
                elif key == "tube_order":
                    row[key] = f"{idx}/5"
                elif key == "location":
                    row[key] = f"HJBV-AA-{idx:02d}"
                elif key == "date":
                    row[key] = today
                elif key == "code":
                    row[key] = f"ZC-2026-{idx:03d}"
                elif key == "sn":
                    row[key] = f"SN20261202{idx:04d}"
                else:
                    row[key] = default_val
            sample_rows.append(row)

        wb = Workbook()
        ws = wb.active
        if ws is None:
            raise RuntimeError("创建 Excel 工作表失败")
        ws.title = "标签数据导入"
        ws.append(headers)
        for row in sample_rows:
            ws.append([row.get(key, "") for key in headers])

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()


def render_template_elements(
    template_id: str,
    data: Dict[str, Any],
    custom_elements: Optional[Sequence[Dict[str, Any]]] = None,
    custom_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """根据模板或自定义元素定义渲染变量插值后的最终元素列表。"""
    if custom_elements is not None:
        elements_def = list(custom_elements)
    else:
        tpl = TemplateManager.get_template(template_id, custom_dir=custom_dir) or BUILTIN_TEMPLATES["cryovial_2ml_dm"]
        elements_def = list(tpl.get("elements", []))

    rendered: List[Dict[str, Any]] = []
    for item in elements_def:
        if bool(item.get("hidden", False)):
            continue
        el_copy = dict(item)
        if "content" in el_copy and isinstance(el_copy["content"], str):
            el_copy["content"] = interpolate_label_text(el_copy["content"], data)
        rendered.append(el_copy)
    return rendered
