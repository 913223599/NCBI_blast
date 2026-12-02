# -*- coding: utf-8 -*-
"""
ZPL II 指令生成与排版组装模块：支持原生矢量指令与高保真 ^GFA 光栅化输出。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .config import DEFAULT_LABEL_PRINT_CONFIG, LabelSpec
from .rasterizer import image_to_zpl_gfa, render_single_label_image


class ZplBuilder:
    """ZPL II 指令构建器。"""

    def __init__(self, spec: Optional[LabelSpec] = None) -> None:
        self.spec = spec or DEFAULT_LABEL_PRINT_CONFIG.label_spec

    def build_header(self) -> str:
        """生成 ZPL 标签头部配置指令。"""
        cmds = [
            "^XA",
            f"^PW{self.spec.total_width_dots}",
            f"^LL{self.spec.single_height_dots}",
            f"^PR{self.spec.speed}",
            f"~SD{self.spec.darkness:02d}",
            "^PON",
        ]
        return "\n".join(cmds)

    def build_footer(self) -> str:
        """生成 ZPL 标签结束指令。"""
        return "^XZ\n"

    def element_to_native_zpl(self, el: Dict[str, Any], origin_x: int, origin_y: int) -> str:
        """将通用标签元素转换为原生 ZPL 矢量指令。"""
        if bool(el.get("hidden", False)):
            return ""
        el_type = str(el.get("type", "text")).lower()
        x = origin_x + int(el.get("x", 0)) + self.spec.offset_x_dots
        y = origin_y + int(el.get("y", 0)) + self.spec.offset_y_dots

        if el_type == "text":
            content = str(el.get("content", ""))
            h = int(el.get("h") or el.get("size") or 20)
            w = int(el.get("w") or max(12, int(round(h * 0.9))))
            font = str(el.get("font", "0"))
            return f"^FO{x},{y}^A{font}N,{h},{w}^FD{content}^FS"

        if el_type == "barcode":
            code = str(el.get("content", ""))
            bar_height = int(el.get("h", 45))
            module_width = int(el.get("module_width", 2))
            show_text = "Y" if el.get("show_text", True) else "N"
            return f"^FO{x},{y}^BY{module_width},3,{bar_height}^BCN,{bar_height},{show_text},N,N^FD{code}^FS"

        if el_type == "qr":
            content = str(el.get("content", ""))
            mag = int(el.get("mag", 3))
            return f"^FO{x},{y}^BQN,2,{mag}^FDLA,{content}^FS"

        if el_type in ("datamatrix", "dm"):
            content = str(el.get("content", ""))
            size = int(el.get("size") or el.get("w") or el.get("h") or 36)
            mod_h = max(2, min(10, size // 16))
            rot = int(el.get("rotation", 0)) % 360
            orientation = {90: "R", 180: "I", 270: "B"}.get(rot, "N")
            return f"^FO{x},{y}^BX{orientation},{mod_h},200^FD{content}^FS"

        if el_type == "line":
            x2 = int(el.get("x2", int(el.get("x", 0)) + int(el.get("w", 200))))
            y2 = int(el.get("y2", int(el.get("y", 0))))
            line_w = max(1, abs(x2 - int(el.get("x", 0))) or int(el.get("w", 200)))
            line_h = max(1, abs(y2 - int(el.get("y", 0))) or int(el.get("width") or el.get("h") or 2))
            return f"^FO{x},{y}^GB{line_w},{line_h},{line_h}^FS"

        if el_type == "circle":
            r = max(1, int(el.get("r", 38)))
            cx = int(el.get("cx", int(el.get("x", 0)) + r))
            cy = int(el.get("cy", int(el.get("y", 0)) + r))
            thickness = max(1, int(el.get("thickness") or el.get("width") or 1))
            circle_x = origin_x + (cx - r) + self.spec.offset_x_dots
            circle_y = origin_y + (cy - r) + self.spec.offset_y_dots
            return f"^FO{circle_x},{circle_y}^GC{r * 2},{thickness},B^FS"

        if el_type == "rect":
            w = max(1, int(el.get("w", 220)))
            h = max(1, int(el.get("h", 110)))
            thickness = max(1, int(el.get("thickness") or el.get("width") or 1))
            corner_radius = max(0, int(el.get("corner_radius") or el.get("radius") or el.get("rounding") or 0))
            filled = bool(el.get("filled", False))

            min_dim = min(w, h)
            if corner_radius <= 0 or min_dim <= 0:
                zpl_rounding = 0
            else:
                ratio = min(1.0, corner_radius / (min_dim / 2.0))
                zpl_rounding = max(1, min(8, int(round(ratio * 8))))

            box_thickness = max(thickness, min_dim) if filled else thickness
            return f"^FO{x},{y}^GB{w},{h},{box_thickness},B,{zpl_rounding}^FS"

        return ""

    def build_dual_column_native(
        self,
        left_elements: Optional[Sequence[Dict[str, Any]]],
        right_elements: Optional[Sequence[Dict[str, Any]]],
    ) -> str:
        """生成一行双列的原生 ZPL 指令。"""
        lines = [self.build_header()]

        if left_elements:
            for el in left_elements:
                cmd = self.element_to_native_zpl(el, origin_x=0, origin_y=0)
                if cmd:
                    lines.append(cmd)

        if right_elements and self.spec.columns > 1:
            col2_x = self.spec.col2_x_offset_dots
            for el in right_elements:
                cmd = self.element_to_native_zpl(el, origin_x=col2_x, origin_y=0)
                if cmd:
                    lines.append(cmd)

        lines.append(self.build_footer())
        return "\n".join(lines)

    def build_dual_column_raster(
        self,
        left_elements: Optional[Sequence[Dict[str, Any]]],
        right_elements: Optional[Sequence[Dict[str, Any]]],
    ) -> str:
        """生成一行双列的高保真 ^GFA 光栅化 ZPL 指令（支持中文、任意字体与 DM 码）。"""
        lines = [self.build_header()]
        w = self.spec.single_width_dots
        h = self.spec.single_height_dots

        if left_elements:
            left_img = render_single_label_image(w, h, left_elements)
            gfa_left = image_to_zpl_gfa(left_img)
            lines.append(f"^FO{self.spec.offset_x_dots},{self.spec.offset_y_dots}{gfa_left}^FS")

        if right_elements and self.spec.columns > 1:
            right_img = render_single_label_image(w, h, right_elements)
            gfa_right = image_to_zpl_gfa(right_img)
            x_right = self.spec.col2_x_offset_dots + self.spec.offset_x_dots
            lines.append(f"^FO{x_right},{self.spec.offset_y_dots}{gfa_right}^FS")

        lines.append(self.build_footer())
        return "\n".join(lines)

    def build_test_pattern_zpl(self) -> str:
        """生成耗材校准与出纸偏位测试标尺标签。"""
        w = self.spec.single_width_dots
        h = self.spec.single_height_dots

        left_elems: List[Dict[str, Any]] = [
            {"type": "rect", "x": 2, "y": 2, "w": w - 4, "h": h - 4, "thickness": 2},
            {"type": "text", "x": 10, "y": 10, "size": 16, "content": f"左列 {self.spec.single_width_mm:g}x{self.spec.single_height_mm:g}mm"},
            {"type": "text", "x": 10, "y": 36, "size": 13, "content": "Zebra GT820 203DPI"},
            {"type": "text", "x": 10, "y": 58, "size": 12, "content": f"X:{self.spec.offset_x_dots}, Y:{self.spec.offset_y_dots} 间距:{self.spec.col_gap_mm:g}mm"},
            {"type": "line", "x": 10, "y": 80, "x2": w - 10, "y2": 80, "width": 1},
            {"type": "text", "x": 10, "y": 90, "size": 14, "content": "SN: L-TEST-001"},
        ]

        right_elems: Optional[List[Dict[str, Any]]] = None
        if self.spec.columns > 1:
            right_elems = [
                {"type": "rect", "x": 2, "y": 2, "w": w - 4, "h": h - 4, "thickness": 2},
                {"type": "text", "x": 10, "y": 10, "size": 16, "content": f"右列 {self.spec.single_width_mm:g}x{self.spec.single_height_mm:g}mm"},
                {"type": "text", "x": 10, "y": 36, "size": 13, "content": "Zebra GT820 203DPI"},
                {"type": "text", "x": 10, "y": 58, "size": 12, "content": f"X:{self.spec.col2_x_offset_dots}, Y:{self.spec.offset_y_dots} 间距:{self.spec.col_gap_mm:g}mm"},
                {"type": "line", "x": 10, "y": 80, "x2": w - 10, "y2": 80, "width": 1},
                {"type": "text", "x": 10, "y": 90, "size": 14, "content": "SN: R-TEST-002"},
            ]

        return self.build_dual_column_raster(left_elems, right_elems)
