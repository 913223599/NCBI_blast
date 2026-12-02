# -*- coding: utf-8 -*-
"""
高保真光栅化模块：针对 203 DPI (8 dots/mm) 标签打印机调优的超清晰渲染引擎。

支持：
- 微软雅黑 / 黑体 / 宋体 / Arial 系统字体及跨平台回退；
- 文本左右居中对齐、反白黑底圆角胶囊；
- 直线 / 矩形（直角、圆角、填充、虚线）/ 圆形（空心、虚线、填充）；
- Code 128 / Code 39 条形码、QR 二维码及 1-dot 连续无级缩放 DataMatrix (ECC 200)；
- 多核并行渲染 `batch_rasterize_parallel`（遵循保留 CPU 核心规范并自动小批量回退）。
"""
from __future__ import annotations

import io
import logging
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from .dll_loader import get_datamatrix_encoder
from src.core.resource_guard import get_safe_cpu_budget

if TYPE_CHECKING:
    from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)

_WIN_FONTS_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
_LINUX_FONT_FALLBACKS = (
    Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
)

FONT_MAP: Dict[str, Path] = {
    "msyh": _WIN_FONTS_DIR / "msyh.ttc",
    "msyhbd": _WIN_FONTS_DIR / "msyhbd.ttc",
    "simhei": _WIN_FONTS_DIR / "simhei.ttf",
    "simsun": _WIN_FONTS_DIR / "simsun.ttc",
    "arial": _WIN_FONTS_DIR / "arial.ttf",
    "arialbd": _WIN_FONTS_DIR / "arialbd.ttf",
    "tahoma": _WIN_FONTS_DIR / "tahoma.ttf",
}


def get_available_font(
    font_family: str = "msyh",
    size: int = 14,
    bold: bool = False,
) -> Any:
    """加载指定字体，默认优先微软雅黑，缺省依次回退系统与跨平台字体。"""
    from PIL import ImageFont

    safe_size = max(6, int(size))
    family = str(font_family or "msyh").lower()
    if bold and family == "msyh":
        target_path = FONT_MAP.get("msyhbd")
    elif bold and family == "arial":
        target_path = FONT_MAP.get("arialbd")
    else:
        target_path = FONT_MAP.get(family)

    candidates: List[Path] = []
    if target_path is not None:
        candidates.append(target_path)
    for key in ("msyh", "simhei", "simsun", "arial"):
        p = FONT_MAP.get(key)
        if p is not None and p not in candidates:
            candidates.append(p)
    candidates.extend(_LINUX_FONT_FALLBACKS)

    for font_path in candidates:
        if not font_path.exists():
            continue
        try:
            return ImageFont.truetype(str(font_path), size=safe_size, index=0)
        except Exception as exc:
            logger.debug("加载字体失败 (%s): %s", font_path, exc)

    return ImageFont.load_default()


_BIN_LUT: List[int] = [0 if i < 128 else 255 for i in range(256)]


def image_to_zpl_gfa(image: "Image.Image") -> str:
    """将 PIL 单色位图 (1-bit) 转换为 ZPL ^GFA 图形指令。"""
    if image.mode != "1":
        mono_img = image.convert("L").point(_BIN_LUT, mode="1")
    else:
        mono_img = image

    width, height = mono_img.size
    bytes_per_row = (width + 7) // 8
    total_bytes = bytes_per_row * height
    pixels = mono_img.load()
    if pixels is None:
        return f"^GFA,{total_bytes},{total_bytes},{bytes_per_row},{'00' * total_bytes}"

    hex_lines: List[str] = []
    for y in range(height):
        row_bits = 0
        row_hex: List[str] = []
        bit_count = 0
        for x in range(width):
            is_black = pixels[x, y] == 0
            row_bits = (row_bits << 1) | (1 if is_black else 0)
            bit_count += 1
            if bit_count == 8:
                row_hex.append(f"{row_bits:02X}")
                row_bits = 0
                bit_count = 0
        if bit_count > 0:
            row_bits = row_bits << (8 - bit_count)
            row_hex.append(f"{row_bits:02X}")
        hex_lines.append("".join(row_hex))

    return f"^GFA,{total_bytes},{total_bytes},{bytes_per_row},{''.join(hex_lines)}"


def _generate_qr_image(content: str, box_size: int = 3, border: int = 0) -> Optional["Image.Image"]:
    """生成清晰单色 QR Code PIL 图片。"""
    if not content:
        return None
    try:
        import qrcode
        import qrcode.constants as qr_constants
    except ImportError:
        logger.warning("qrcode 库未安装，无法光栅化 QR 二维码")
        return None

    try:
        qr = qrcode.QRCode(
            version=1,
            error_correction=qr_constants.ERROR_CORRECT_M,
            box_size=max(1, int(box_size)),
            border=max(0, int(border)),
        )
        qr.add_data(content)
        qr.make(fit=True)
        made = qr.make_image(fill_color="black", back_color="white")
        inner = made.get_image() if hasattr(made, "get_image") else made
        return inner.convert("1")  # type: ignore[union-attr]
    except Exception as exc:
        logger.warning("生成 QR 图片失败: %s", exc)
        return None


def _generate_datamatrix_image(
    content: str,
    target_size: int = 40,
    rotation: int = 0,
) -> Optional["Image.Image"]:
    """生成高保真单色 DataMatrix (ECC 200) PIL 图像，支持 1-dot 无级连续缩放与旋转。"""
    if not content:
        return None
    dmtx_encode, dmtx_err = get_datamatrix_encoder()
    if dmtx_encode is None:
        logger.warning("DataMatrix 引擎未就绪，跳过 DM 码绘制: %s", dmtx_err)
        return None

    from PIL import Image, ImageOps

    try:
        encoded = dmtx_encode(str(content).encode("utf-8"))
        raw_img = Image.frombytes("RGB", (encoded.width, encoded.height), encoded.pixels).convert("L")
        inv = ImageOps.invert(raw_img)
        bbox = inv.getbbox()
        core = raw_img.crop(bbox) if bbox else raw_img

        safe_target = max(16, int(target_size))
        pad = 2 if safe_target >= 24 else 1
        core_sz = max(12, safe_target - pad * 2)
        resized_core = core.resize((core_sz, core_sz), Image.Resampling.NEAREST)

        canvas = Image.new("L", (safe_target, safe_target), 255)
        offset = (safe_target - core_sz) // 2
        canvas.paste(resized_core, (offset, offset))

        norm_rot = int(rotation) % 360
        if norm_rot == 90:
            canvas = canvas.transpose(Image.Transpose.ROTATE_270)
        elif norm_rot == 180:
            canvas = canvas.transpose(Image.Transpose.ROTATE_180)
        elif norm_rot == 270:
            canvas = canvas.transpose(Image.Transpose.ROTATE_90)
        return canvas.convert("1")
    except Exception as exc:
        logger.warning("生成 DataMatrix 图像失败 (%s): %s", content, exc)
        return None


def _generate_pure_barcode_image(
    content: str,
    height_dots: int = 30,
    barcode_type: str = "code128",
) -> Optional["Image.Image"]:
    """生成清晰单色纯条形码柱体 PIL 图片。"""
    if not content:
        return None
    try:
        import barcode
        from barcode.writer import ImageWriter
    except ImportError:
        logger.warning("python-barcode 库未安装，无法光栅化条形码")
        return None

    from PIL import Image

    kind = "code39" if str(barcode_type or "").lower() == "code39" else "code128"
    try:
        code_cls = barcode.get_barcode_class(kind)
        writer = ImageWriter()
        writer.format = "PNG"
        kwargs = {"add_checksum": False} if kind == "code39" else {}
        bc = code_cls(content, writer=writer, **kwargs)
        buf = io.BytesIO()
        bc.write(
            buf,
            options={
                "write_text": False,
                "module_width": 0.25,
                "module_height": max(4.0, height_dots / 8.0),
                "quiet_zone": 1.0,
            },
        )
        buf.seek(0)
        img = Image.open(buf).convert("L")
        return img.point(_BIN_LUT, mode="1")
    except Exception as exc:
        logger.warning("生成条形码失败 (%s, %s): %s", kind, content, exc)
        return None


def _draw_dashed_segment(
    draw: "ImageDraw.ImageDraw",
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    width: int = 1,
    dash_len: int = 3,
    gap_len: int = 2,
) -> None:
    dx = x2 - x1
    dy = y2 - y1
    dist = (dx * dx + dy * dy) ** 0.5
    if dist <= 0.5:
        return
    ux = dx / dist
    uy = dy / dist
    pos = 0.0
    step = float(max(1, dash_len) + max(1, gap_len))
    while pos < dist:
        seg_end = min(dist, pos + dash_len)
        draw.line(
            [(x1 + ux * pos, y1 + uy * pos), (x1 + ux * seg_end, y1 + uy * seg_end)],
            fill=(0, 0, 0),
            width=max(1, width),
        )
        pos += step


def _draw_text_element(draw: "ImageDraw.ImageDraw", el: Dict[str, Any]) -> None:
    text = str(el.get("content", ""))
    if not text:
        return
    x = int(el.get("x", 0))
    y = int(el.get("y", 0))
    size = int(el.get("size", 13))
    font_family = str(el.get("font_family", "msyh"))
    bold = bool(el.get("bold", False))
    align = str(el.get("align", "left")).lower()
    invert = bool(el.get("invert", False))

    font = get_available_font(font_family=font_family, size=size, bold=bold)
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = max(0, bbox[2] - bbox[0])

    draw_x = x
    if align == "center":
        draw_x = int(round(x - text_w / 2))
    elif align == "right":
        draw_x = int(round(x - text_w))

    if invert:
        pad_x = 4
        pad_y = 2
        box = [(draw_x - pad_x, y - pad_y), (draw_x + text_w + pad_x, y + size + pad_y)]
        draw.rounded_rectangle(box, radius=2, fill=(0, 0, 0))
        draw.text((draw_x, y), text, fill=(255, 255, 255), font=font)
        return

    draw.text((draw_x, y), text, fill=(0, 0, 0), font=font)


def _draw_line_element(draw: "ImageDraw.ImageDraw", el: Dict[str, Any]) -> None:
    x = int(el.get("x", 0))
    y = int(el.get("y", 0))
    x2 = int(el.get("x2", x + int(el.get("w", 100))))
    y2 = int(el.get("y2", y))
    width = max(1, int(el.get("width") or el.get("thickness") or 1))
    if bool(el.get("dashed", False)):
        _draw_dashed_segment(draw, x, y, x2, y2, width=width)
    else:
        draw.line([(x, y), (x2, y2)], fill=(0, 0, 0), width=width)


def _draw_rect_element(draw: "ImageDraw.ImageDraw", el: Dict[str, Any]) -> None:
    x = int(el.get("x", 0))
    y = int(el.get("y", 0))
    w = max(1, int(el.get("w", 10)))
    h = max(1, int(el.get("h", 10)))
    thickness = max(1, int(el.get("thickness") or el.get("width") or 1))
    corner_radius = max(0, int(el.get("corner_radius") or el.get("radius") or el.get("rounding") or 0))
    filled = bool(el.get("filled", False))

    box = [(x, y), (x + w - 1, y + h - 1)]
    outline_color = None if filled else (0, 0, 0)
    fill_color = (0, 0, 0) if filled else None

    if corner_radius > 0:
        max_r = max(1, min(w, h) // 2)
        radius = min(corner_radius, max_r)
        draw.rounded_rectangle(
            box,
            radius=radius,
            outline=outline_color,
            fill=fill_color,
            width=thickness,
        )
    else:
        draw.rectangle(
            box,
            outline=outline_color,
            fill=fill_color,
            width=thickness,
        )


def _draw_circle_element(draw: "ImageDraw.ImageDraw", el: Dict[str, Any]) -> None:
    r = max(1, int(el.get("r", 38)))
    x = int(el.get("x", 0))
    y = int(el.get("y", 0))
    cx = int(el.get("cx", x + r))
    cy = int(el.get("cy", y + r))
    thickness = max(1, int(el.get("thickness") or el.get("width") or 1))
    filled = bool(el.get("filled", False))
    box = [(cx - r, cy - r), (cx + r, cy + r)]

    if filled:
        draw.ellipse(box, fill=(0, 0, 0))
        return
    if bool(el.get("dashed", False)):
        # 离散弧段绘制虚线圆，保证 203 DPI 下连体圆盖框清晰可辨
        for start_deg in range(0, 360, 18):
            draw.arc(box, start=start_deg, end=start_deg + 10, fill=(0, 0, 0), width=thickness)
    else:
        draw.ellipse(box, outline=(0, 0, 0), width=thickness)


def _draw_qr_element(
    img: "Image.Image",
    width_dots: int,
    height_dots: int,
    el: Dict[str, Any],
) -> None:
    from PIL import Image

    x = int(el.get("x", 0))
    y = int(el.get("y", 0))
    content = str(el.get("content", ""))
    mag = int(el.get("mag", 3))
    qr_img = _generate_qr_image(content, box_size=mag, border=0)
    if not qr_img:
        return
    max_qr = max(8, min(width_dots - x - 2, height_dots - y - 2))
    if qr_img.width > max_qr or qr_img.height > max_qr:
        qr_img = qr_img.resize((max_qr, max_qr), Image.Resampling.NEAREST)
    img.paste(qr_img, (x, y))


def _draw_datamatrix_element(
    img: "Image.Image",
    width_dots: int,
    height_dots: int,
    el: Dict[str, Any],
) -> None:
    from PIL import Image

    x = int(el.get("x", 0))
    y = int(el.get("y", 0))
    content = str(el.get("content", ""))
    target_size = int(el.get("size") or el.get("w") or el.get("h") or 40)
    rot = int(el.get("rotation", 0))
    dm_img = _generate_datamatrix_image(content, target_size=target_size, rotation=rot)
    if not dm_img:
        return
    max_w = width_dots - x
    max_h = height_dots - y
    if max_w <= 0 or max_h <= 0:
        return
    if dm_img.width > max_w or dm_img.height > max_h:
        fit_sz = max(12, min(max_w, max_h))
        dm_img = dm_img.resize((fit_sz, fit_sz), Image.Resampling.NEAREST)
    img.paste(dm_img, (x, y))


def _draw_barcode_element(
    img: "Image.Image",
    draw: "ImageDraw.ImageDraw",
    width_dots: int,
    el: Dict[str, Any],
) -> None:
    from PIL import Image

    x = int(el.get("x", 0))
    y = int(el.get("y", 0))
    content = str(el.get("content", ""))
    if not content:
        return
    total_h = max(12, int(el.get("h", 40)))
    show_text = bool(el.get("show_text", True))
    font_sz = int(el.get("font_size") or el.get("size") or 10)
    font_fam = str(el.get("font_family", "arial"))
    barcode_type = str(el.get("barcode_type", "code128"))

    el_w = int(el.get("w", 0))
    if el_w > 0:
        max_allowed_w = el_w
    elif width_dots >= 260 and x < 184:
        max_allowed_w = max(30, 180 - x - 4)
    else:
        max_allowed_w = max(30, width_dots - x - 4)

    text_reserve_h = max(8, font_sz + 3) if show_text else 0
    bar_h = max(10, total_h - text_reserve_h) if show_text else total_h

    bc_img = _generate_pure_barcode_image(content, height_dots=bar_h, barcode_type=barcode_type)
    if bc_img is None:
        return
    target_w = max_allowed_w if el_w > 0 else min(max_allowed_w, bc_img.width)
    bc_resized = bc_img.resize((max(16, target_w), bar_h), Image.Resampling.NEAREST)
    img.paste(bc_resized, (x, y))

    if show_text:
        font = get_available_font(font_fam, font_sz, bold=False)
        bbox = draw.textbbox((0, 0), content, font=font)
        text_w = bbox[2] - bbox[0]
        text_x = x + max(0, (target_w - text_w) // 2)
        text_y = y + bar_h + 2
        draw.text((text_x, text_y), content, font=font, fill=(0, 0, 0))


def render_single_label_image(
    width_dots: int,
    height_dots: int,
    elements: Sequence[Dict[str, Any]],
) -> "Image.Image":
    """在指定点阵画布上渲染单标签元素为 1-bit 单色位图。"""
    from PIL import Image, ImageDraw

    safe_w = max(16, int(width_dots))
    safe_h = max(16, int(height_dots))
    img = Image.new("RGB", (safe_w, safe_h), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)

    for el in elements:
        if bool(el.get("hidden", False)):
            continue
        el_type = str(el.get("type", "text")).lower()
        if el_type == "text":
            _draw_text_element(draw, el)
        elif el_type == "line":
            _draw_line_element(draw, el)
        elif el_type == "rect":
            _draw_rect_element(draw, el)
        elif el_type == "circle":
            _draw_circle_element(draw, el)
        elif el_type == "qr":
            _draw_qr_element(img, safe_w, safe_h, el)
        elif el_type in ("datamatrix", "dm"):
            _draw_datamatrix_element(img, safe_w, safe_h, el)
        elif el_type == "barcode":
            _draw_barcode_element(img, draw, safe_w, el)
        elif el_type == "image":
            raw_img = el.get("image_obj")
            if isinstance(raw_img, Image.Image):
                img.paste(raw_img, (int(el.get("x", 0)), int(el.get("y", 0))))

    return img.convert("L").point(_BIN_LUT, mode="1")


def _parallel_rasterize_task(args: Tuple[int, int, List[Dict[str, Any]]]) -> str:
    w, h, elems = args
    img = render_single_label_image(w, h, elems)
    return image_to_zpl_gfa(img)


def batch_rasterize_parallel(
    label_tasks: Sequence[Tuple[int, int, List[Dict[str, Any]]]],
    max_workers: Optional[int] = None,
) -> List[str]:
    """使用多进程并行池将批量标签光栅化为 ZPL ^GFA（保留 CPU 核心并在异常时回退串行）。"""
    if not label_tasks:
        return []
    cpu_limit = get_safe_cpu_budget()
    workers = min(cpu_limit, max_workers if max_workers is not None else cpu_limit)
    if len(label_tasks) <= 2 or workers <= 1:
        return [_parallel_rasterize_task(task) for task in label_tasks]

    try:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            return list(executor.map(_parallel_rasterize_task, label_tasks))
    except Exception as exc:
        logger.warning("多进程光栅化池异常，已回退串行渲染: %s", exc)
        return [_parallel_rasterize_task(task) for task in label_tasks]
