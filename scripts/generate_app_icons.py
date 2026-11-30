# -*- coding: utf-8 -*-
"""生成 NCBI Bio-Station 桌面端与安装包品牌图标资产（PNG 与多分辨率 ICO）。

设计语言与前端 favicon.svg / logo.svg 同源：
- 圆角深海科研蓝青渐变底板
- 发光正六边形噬菌体衣壳轮廓
- 内部 DNA 双螺旋正弦双链与碱基梯级
- 极简噬菌体尾鞘与三叉尾丝几何符号
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter

CANVAS_SIZE = 1024
ICO_SIZES: Tuple[Tuple[int, int], ...] = (
    (16, 16),
    (24, 24),
    (32, 32),
    (48, 48),
    (64, 64),
    (128, 128),
    (256, 256),
)


def _lerp_color(
    c1: Tuple[int, int, int],
    c2: Tuple[int, int, int],
    t: float,
) -> Tuple[int, int, int]:
    clamped = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * clamped)),
        int(round(c1[1] + (c2[1] - c1[1]) * clamped)),
        int(round(c1[2] + (c2[2] - c1[2]) * clamped)),
    )


def _three_stop_gradient(t: float) -> Tuple[int, int, int, int]:
    """三段科研渐变：深靛蓝(#0f172a) -> Cobalt 蓝(#1d4ed8) -> 生物青(#0d9488)。"""
    c_start = (15, 23, 42)
    c_mid = (29, 78, 216)
    c_end = (13, 148, 136)
    if t <= 0.55:
        rgb = _lerp_color(c_start, c_mid, t / 0.55)
    else:
        rgb = _lerp_color(c_mid, c_end, (t - 0.55) / 0.45)
    return (rgb[0], rgb[1], rgb[2], 255)


def _build_rounded_gradient_plate(size: int) -> Image.Image:
    """生成带微妙左上高光与细腻边框的圆角正方形渐变底板。"""
    margin = int(size * 0.05)
    radius = int(size * 0.21)

    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = grad.load()
    if px is None:
        raise RuntimeError("无法分配像素缓冲区绘制图标渐变底板")

    denom = max(1.0, float(2 * (size - 1)))
    for y in range(size):
        for x in range(size):
            t = (x * 0.85 + y * 1.15) / denom
            px[x, y] = _three_stop_gradient(t)

    # 仅保留圆角矩形裁切区域
    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=radius,
        fill=255,
    )
    plate = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    plate.paste(grad, (0, 0), mask)

    # 右下深度暗角与左上微弱高光环，提升桌面图标立体感
    sheen = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sheen_draw = ImageDraw.Draw(sheen)
    sheen_draw.ellipse(
        [int(size * 0.08), int(size * 0.04), int(size * 0.72), int(size * 0.62)],
        fill=(147, 197, 253, 38),
    )
    sheen = sheen.filter(ImageFilter.GaussianBlur(radius=size * 0.08))
    sheen_masked = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sheen_masked.paste(sheen, (0, 0), mask)
    plate = Image.alpha_composite(plate, sheen_masked)

    border_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    border_draw = ImageDraw.Draw(border_layer)
    border_draw.rounded_rectangle(
        [margin + 2, margin + 2, size - margin - 2, size - margin - 2],
        radius=radius - 2,
        outline=(191, 219, 254, 72),
        width=max(3, size // 128),
    )
    return Image.alpha_composite(plate, border_layer)


def _draw_thick_polyline(
    draw: ImageDraw.ImageDraw,
    points: list[Tuple[float, float]],
    color: Tuple[int, int, int, int],
    width: int,
) -> None:
    if len(points) < 2:
        return
    draw.line(points, fill=color, width=width, joint="curve")
    r = max(1, width // 2)
    for x, y in points:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=color)


def render_brand_icon(size: int = CANVAS_SIZE) -> Image.Image:
    """绘制 1024x1024 RGBA 高精品牌应用图标。"""
    canvas = _build_rounded_gradient_plate(size)
    glow_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    fg_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow_layer)
    fg_draw = ImageDraw.Draw(fg_layer)

    cx = size * 0.50
    head_cy = size * 0.39
    head_r = size * 0.245

    # 1. 六边形噬菌体衣壳顶点（尖顶朝上）
    hex_pts: list[Tuple[float, float]] = []
    for k in range(6):
        ang = math.radians(-90 + k * 60)
        hex_pts.append((cx + head_r * math.cos(ang), head_cy + head_r * math.sin(ang)))
    hex_closed = [*hex_pts, hex_pts[0]]

    # 衣壳柔和光晕 + 内半透明填充
    hex_inner_fill = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(hex_inner_fill).polygon(hex_pts, fill=(15, 23, 42, 72))
    canvas = Image.alpha_composite(canvas, hex_inner_fill)

    stroke_outer = max(6, int(size * 0.032))
    _draw_thick_polyline(glow_draw, hex_closed, (96, 165, 250, 150), stroke_outer + int(size * 0.014))
    _draw_thick_polyline(fg_draw, hex_closed, (240, 249, 255, 248), stroke_outer)

    # 2. 六边形内部 DNA 双螺旋结构
    helix_top = head_cy - head_r * 0.54
    helix_bot = head_cy + head_r * 0.54
    amp = size * 0.078
    steps = 44
    strand_a: list[Tuple[float, float]] = []
    strand_b: list[Tuple[float, float]] = []
    for i in range(steps + 1):
        frac = i / steps
        y = helix_top + (helix_bot - helix_top) * frac
        phase = frac * math.pi * 2.0 - math.pi * 0.5
        dx = amp * math.sin(phase)
        strand_a.append((cx + dx, y))
        strand_b.append((cx - dx, y))

    # 碱基配对横杠
    rung_w = max(3, int(size * 0.015))
    for frac in (0.20, 0.40, 0.60, 0.80):
        y = helix_top + (helix_bot - helix_top) * frac
        phase = frac * math.pi * 2.0 - math.pi * 0.5
        dx = amp * math.sin(phase) * 0.88
        col = (103, 232, 249, 225) if frac < 0.5 else (110, 231, 183, 225)
        _draw_thick_polyline(fg_draw, [(cx - dx, y), (cx + dx, y)], col, rung_w)

    strand_w = max(4, int(size * 0.022))
    _draw_thick_polyline(glow_draw, strand_a, (56, 189, 248, 130), strand_w + 8)
    _draw_thick_polyline(glow_draw, strand_b, (52, 211, 153, 130), strand_w + 8)
    _draw_thick_polyline(fg_draw, strand_a, (125, 211, 252, 255), strand_w)
    _draw_thick_polyline(fg_draw, strand_b, (52, 211, 153, 255), strand_w)

    # 3. 噬菌体尾鞘、基板与对称尾丝
    neck_y = hex_pts[3][1]
    base_y = size * 0.775
    sheath_w = max(5, int(size * 0.030))
    _draw_thick_polyline(glow_draw, [(cx, neck_y), (cx, base_y)], (110, 231, 183, 150), sheath_w + 10)
    _draw_thick_polyline(fg_draw, [(cx, neck_y), (cx, base_y)], (240, 253, 250, 248), sheath_w)

    # 尾鞘环形横纹与基板
    ring_w = max(4, int(size * 0.016))
    for ry in (size * 0.68, size * 0.725):
        _draw_thick_polyline(
            fg_draw,
            [(cx - size * 0.044, ry), (cx + size * 0.044, ry)],
            (167, 243, 208, 240),
            ring_w,
        )

    # 对称四分支生物尾丝
    leg_w = max(4, int(size * 0.024))
    tail_legs = [
        [(cx - size * 0.02, base_y), (cx - size * 0.145, size * 0.795), (cx - size * 0.215, size * 0.875)],
        [(cx + size * 0.02, base_y), (cx + size * 0.145, size * 0.795), (cx + size * 0.215, size * 0.875)],
        [(cx - size * 0.012, base_y + 4), (cx - size * 0.078, size * 0.84), (cx - size * 0.105, size * 0.895)],
        [(cx + size * 0.012, base_y + 4), (cx + size * 0.078, size * 0.84), (cx + size * 0.105, size * 0.895)],
    ]
    for pts in tail_legs:
        _draw_thick_polyline(glow_draw, pts, (45, 212, 191, 125), leg_w + 8)
        _draw_thick_polyline(fg_draw, pts, (153, 246, 228, 250), leg_w)

    # 节点能量亮珠装饰
    node_r = max(3, int(size * 0.022))
    for nx, ny, ncol in (
        (hex_pts[0][0], hex_pts[0][1], (186, 230, 253, 255)),
        (cx, base_y, (167, 243, 208, 255)),
    ):
        fg_draw.ellipse([nx - node_r, ny - node_r, nx + node_r, ny + node_r], fill=ncol)

    glow_blurred = glow_layer.filter(ImageFilter.GaussianBlur(radius=size * 0.018))
    combined = Image.alpha_composite(canvas, glow_blurred)
    combined = Image.alpha_composite(combined, fg_layer)

    # 用底板透明度再次严格裁剪外边缘溢出光晕
    alpha = canvas.getchannel("A")
    final_alpha = ImageChops.multiply(combined.getchannel("A"), alpha)
    combined.putalpha(final_alpha)
    return combined


def generate_assets(repo_root: Path | None = None) -> Tuple[Path, Path]:
    """生成 electron-shell/assets/icon.png (512x512) 与 icon.ico (7 分辨率)。"""
    root = repo_root or Path(__file__).resolve().parents[1]
    assets_dir = root / "electron-shell" / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    master = render_brand_icon(CANVAS_SIZE)
    png_path = assets_dir / "icon.png"
    ico_path = assets_dir / "icon.ico"

    png_512 = master.resize((512, 512), Image.Resampling.LANCZOS)
    png_512.save(png_path, format="PNG")
    master.save(ico_path, format="ICO", sizes=list(ICO_SIZES))
    return png_path, ico_path


def main() -> None:
    png_path, ico_path = generate_assets()
    print(f"[OK] Generated PNG icon: {png_path}")
    print(f"[OK] Generated ICO icon: {ico_path}")


if __name__ == "__main__":
    main()
