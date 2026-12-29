# -*- coding: utf-8 -*-
"""样本附图独立文件存储、EXIF 校正、JPEG 压缩与旧内联 Base64 兼容读取。"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
import math
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .constants import (
    MAX_PHOTO_DIMENSION,
    MAX_PHOTO_FILE_BYTES,
    MAX_PHOTO_PIXELS,
    MAX_PHOTO_TOTAL_BYTES,
    MAX_PHOTOS_PER_PROJECT,
    PHOTO_KINDS,
)
from .paths import atomic_write_bytes, get_storage_root

logger = logging.getLogger(__name__)

DEFAULT_PHOTO_WIDTH_CM = 6.0
DEFAULT_PHOTO_HEIGHT_CM = 6.0
MIN_PHOTO_CM = 2.0
MAX_PHOTO_CM = 15.0
TWO_COLUMN_MAX_WIDTH_CM = 7.8
MIN_CROP_FRACTION = 0.05


def default_square_crop(width: int, height: int) -> Dict[str, float]:
    """按原图宽高计算居中最大正方形归一化裁切框。"""
    w_px = max(1, int(width))
    h_px = max(1, int(height))
    side = min(w_px, h_px)
    cw = side / w_px
    ch = side / h_px
    cx = (1.0 - cw) / 2.0
    cy = (1.0 - ch) / 2.0
    return {
        "x": round(cx, 4),
        "y": round(cy, 4),
        "w": round(cw, 4),
        "h": round(ch, 4),
    }


def _to_finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}须为数字")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{label}数值无效")
    return val


def normalize_crop(crop: Any, width: int, height: int) -> Dict[str, float]:
    """校验归一化裁切矩形（缺省时返回居中最大正方形）。"""
    if crop is None:
        return default_square_crop(width, height)
    if not isinstance(crop, dict):
        raise ValueError("裁切区域格式无效")
    x = _to_finite_float(crop.get("x"), "裁切起点 X")
    y = _to_finite_float(crop.get("y"), "裁切起点 Y")
    w = _to_finite_float(crop.get("w"), "裁切宽度")
    h = _to_finite_float(crop.get("h"), "裁切高度")
    if (
        x < -0.001
        or y < -0.001
        or w < MIN_CROP_FRACTION
        or h < MIN_CROP_FRACTION
        or x + w > 1.001
        or y + h > 1.001
    ):
        raise ValueError("裁切区域超出图片范围或过小（宽高至少 5%）")
    x = max(0.0, min(1.0 - MIN_CROP_FRACTION, x))
    y = max(0.0, min(1.0 - MIN_CROP_FRACTION, y))
    w = max(MIN_CROP_FRACTION, min(1.0 - x, w))
    h = max(MIN_CROP_FRACTION, min(1.0 - y, h))
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}


def normalize_photo_size_cm(photo: Dict[str, Any]) -> tuple[float, float]:
    """返回附图导出尺寸（厘米），缺省为默认 6.0 × 6.0 cm。"""
    raw_w = photo.get("width_cm")
    raw_h = photo.get("height_cm")
    w_cm = DEFAULT_PHOTO_WIDTH_CM if raw_w is None else _to_finite_float(raw_w, "附图宽度(cm)")
    h_cm = DEFAULT_PHOTO_HEIGHT_CM if raw_h is None else _to_finite_float(raw_h, "附图高度(cm)")
    if not (MIN_PHOTO_CM <= w_cm <= MAX_PHOTO_CM) or not (MIN_PHOTO_CM <= h_cm <= MAX_PHOTO_CM):
        raise ValueError(f"附图尺寸须在 {MIN_PHOTO_CM:.1f} 至 {MAX_PHOTO_CM:.1f} cm 之间")
    return round(w_cm, 2), round(h_cm, 2)


def _short_text(value: Any, limit: int, label: str) -> str:
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label}格式不正确或过长")
    return value.strip()


def photo_file_path(
    project_id: str,
    photo_id: str,
    storage_root: Optional[Path] = None,
) -> Path:
    """返回独立落盘附图的物理路径（带 ID 严格正则防路径穿越）。"""
    if not re.fullmatch(r"[a-f0-9]{32}", project_id):
        raise ValueError("无效项目编号")
    if not re.fullmatch(r"[a-f0-9]{32}", photo_id):
        raise ValueError("无效附图编号")
    root = Path(storage_root) if storage_root is not None else get_storage_root()
    return root / "photos" / project_id / f"{photo_id}.jpg"


def compress_to_jpeg(raw: bytes) -> tuple[bytes, int, int]:
    """校验静态图片格式、执行 EXIF 旋转并等比压缩为 JPEG。"""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if not raw or len(raw) > MAX_PHOTO_FILE_BYTES:
        raise ValueError("单张图片请控制在 10MB 以内")
    try:
        with Image.open(io.BytesIO(raw)) as source:
            if source.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError("请上传 JPG、PNG 或 WebP 静态图片")
            if source.width * source.height > MAX_PHOTO_PIXELS or getattr(source, "n_frames", 1) > 1:
                raise ValueError("请使用不超过 4000 万像素的静态图片")
            source.load()
            im = ImageOps.exif_transpose(source).convert("RGBA")
            im.thumbnail((MAX_PHOTO_DIMENSION, MAX_PHOTO_DIMENSION))
            canvas = Image.new("RGB", im.size, "white")
            canvas.paste(im, mask=im.getchannel("A"))
            out = io.BytesIO()
            canvas.save(out, format="JPEG", quality=88, optimize=True)
            return out.getvalue(), canvas.width, canvas.height
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取这张图片，请重新另存为 JPG 或 PNG") from exc


def add_photo_bytes(
    project: Dict[str, Any],
    raw: bytes,
    filename: str,
    sample_ids: List[str],
    kind: str = "receipt",
    caption: str = "",
    storage_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """接收二进制图片并独立落盘，项目 JSON 中仅保存轻量元数据。"""
    photos = project.setdefault("photos", [])
    if len(photos) >= MAX_PHOTOS_PER_PROJECT:
        raise ValueError(f"每个项目最多保存 {MAX_PHOTOS_PER_PROJECT} 张附图")
    clean_name = re.split(r"[/\\]", _short_text(filename, 200, "图片文件名"))[-1] or "样本附图.jpg"
    clean_caption = _short_text(caption, 300, "图注")
    if kind not in PHOTO_KINDS:
        raise ValueError("无效的图片类型")
    if not isinstance(sample_ids, list) or any(not isinstance(x, str) or x not in project["groups"] for x in sample_ids):
        raise ValueError("附图关联的样本不存在，请重新选择")
    clean_group_ids = list(dict.fromkeys(sample_ids))

    jpeg_bytes, width, height = compress_to_jpeg(raw)
    current_total = sum(int(x.get("size_bytes") or len(str(x.get("data") or ""))) for x in photos)
    if current_total + len(jpeg_bytes) > MAX_PHOTO_TOTAL_BYTES:
        raise ValueError("本项目附图总量超过 16MB，请减少图片数量")

    photo_id = uuid.uuid4().hex
    target = photo_file_path(project["project_id"], photo_id, storage_root=storage_root)
    atomic_write_bytes(target, jpeg_bytes)

    photo: Dict[str, Any] = {
        "id": photo_id,
        "filename": clean_name,
        "mime": "image/jpeg",
        "size_bytes": len(jpeg_bytes),
        "width": width,
        "height": height,
        "sha256": hashlib.sha256(jpeg_bytes).hexdigest(),
        "group_ids": clean_group_ids,
        "record_ids": [r["id"] for r in project["rows"] if r["group"] in clean_group_ids],
        "kind": kind,
        "caption": clean_caption,
        "included": True,
        "crop": default_square_crop(width, height),
        "width_cm": DEFAULT_PHOTO_WIDTH_CM,
        "height_cm": DEFAULT_PHOTO_HEIGHT_CM,
    }
    photos.append(photo)
    return photo


def add_photo(
    project: Dict[str, Any],
    payload: Dict[str, Any],
    storage_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """兼容 Base64 payload 入口并独立落盘。"""
    try:
        raw = base64.b64decode(payload.get("data", ""), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("图片数据无效") from exc
    return add_photo_bytes(
        project=project,
        raw=raw,
        filename=str(payload.get("name", "")),
        sample_ids=list(payload.get("sample_ids") or []),
        kind=str(payload.get("kind", "receipt")),
        caption=str(payload.get("caption", "")),
        storage_root=storage_root,
    )


def read_photo_bytes(
    project_id: str,
    photo: Dict[str, Any],
    storage_root: Optional[Path] = None,
) -> bytes:
    """读取附图二进制字节；优先读独立文件，兼容旧内联 Base64。"""
    inline = photo.get("data")
    if isinstance(inline, str) and inline:
        return base64.b64decode(inline)
    path = photo_file_path(project_id, str(photo["id"]), storage_root=storage_root)
    if not path.is_file():
        raise ValueError(f"附图文件丢失：{photo.get('filename', photo['id'])}")
    return path.read_bytes()


def render_cropped_photo_bytes(
    project_id: str,
    photo: Dict[str, Any],
    storage_root: Optional[Path] = None,
) -> bytes:
    """按附图的归一化裁切框生成导出/预览用 JPEG 字节（缺省居中最大正方形）。"""
    from PIL import Image

    raw = read_photo_bytes(project_id, photo, storage_root=storage_root)
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        rgb = im.convert("RGB")
        crop = normalize_crop(photo.get("crop"), rgb.width, rgb.height)
        left = max(0, min(rgb.width - 1, int(round(crop["x"] * rgb.width))))
        top = max(0, min(rgb.height - 1, int(round(crop["y"] * rgb.height))))
        right = max(left + 1, min(rgb.width, int(round((crop["x"] + crop["w"]) * rgb.width))))
        bottom = max(top + 1, min(rgb.height, int(round((crop["y"] + crop["h"]) * rgb.height))))
        if left == 0 and top == 0 and right == rgb.width and bottom == rgb.height:
            return raw
        cropped = rgb.crop((left, top, right, bottom))
        out = io.BytesIO()
        cropped.save(out, format="JPEG", quality=90, optimize=True)
        return out.getvalue()


def _rotate_crop(crop: Dict[str, float], norm_angle: int) -> Dict[str, float]:
    """按顺时针角度同步旋转归一化裁切框。"""
    x, y, w, h = crop["x"], crop["y"], crop["w"], crop["h"]
    if norm_angle == 90:
        return {"x": 1.0 - (y + h), "y": x, "w": h, "h": w}
    if norm_angle == 270:
        return {"x": y, "y": 1.0 - (x + w), "w": h, "h": w}
    if norm_angle == 180:
        return {"x": 1.0 - (x + w), "y": 1.0 - (y + h), "w": w, "h": h}
    return dict(crop)


def rotate_photo(
    project: Dict[str, Any],
    photo_id: str,
    angle: int,
    storage_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """将指定附图按顺时针 90° / 180° / 270°（含 -90°）无损方向旋转并同步更新裁切框。"""
    from PIL import Image

    if isinstance(angle, bool) or not isinstance(angle, int):
        raise ValueError("旋转角度须为整数（90、-90、180 或 270）")
    norm_angle = angle % 360
    if norm_angle not in (90, 180, 270):
        raise ValueError("仅支持 90°、-90°、180° 或 270° 旋转角度")

    photo = next((p for p in project.get("photos", []) if p.get("id") == photo_id), None)
    if photo is None:
        raise ValueError("附图不存在")

    raw = read_photo_bytes(project["project_id"], photo, storage_root=storage_root)
    transpose_map = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        rgb = im.convert("RGB")
        rotated = rgb.transpose(transpose_map[norm_angle])
        out = io.BytesIO()
        rotated.save(out, format="JPEG", quality=90, optimize=True)
        new_bytes = out.getvalue()
        new_w, new_h = rotated.width, rotated.height

    other_total = sum(
        int(x.get("size_bytes") or len(str(x.get("data") or "")))
        for x in project.get("photos", [])
        if x.get("id") != photo_id
    )
    if other_total + len(new_bytes) > MAX_PHOTO_TOTAL_BYTES:
        raise ValueError("本项目附图总量超过 16MB，请减少图片数量")

    if isinstance(photo.get("data"), str) and photo.get("data"):
        photo["data"] = base64.b64encode(new_bytes).decode("ascii")
    else:
        target = photo_file_path(project["project_id"], photo_id, storage_root=storage_root)
        atomic_write_bytes(target, new_bytes)

    old_w = int(photo.get("width") or 1)
    old_h = int(photo.get("height") or 1)
    old_crop = normalize_crop(photo.get("crop"), old_w, old_h)
    photo["width"] = new_w
    photo["height"] = new_h
    photo["size_bytes"] = len(new_bytes)
    photo["sha256"] = hashlib.sha256(new_bytes).hexdigest()
    photo["crop"] = normalize_crop(_rotate_crop(old_crop, norm_angle), new_w, new_h)
    return photo


def delete_photo(
    project: Dict[str, Any],
    photo_id: str,
    storage_root: Optional[Path] = None,
) -> bool:
    """从项目移除附图并清理对应磁盘文件。"""
    photos = project.get("photos") or []
    remaining = [p for p in photos if p.get("id") != photo_id]
    if len(remaining) == len(photos):
        return False
    project["photos"] = remaining
    try:
        target = photo_file_path(project["project_id"], photo_id, storage_root=storage_root)
        if target.is_file():
            target.unlink()
    except (OSError, ValueError) as exc:
        logger.warning("删除附图文件失败 (%s): %s", photo_id, exc)
    return True


def validate_photos(project: Dict[str, Any], storage_root: Optional[Path] = None) -> None:
    """校验项目全部附图元数据、关联记录有效性及文件完整性。"""
    photos = project.get("photos", [])
    if not isinstance(photos, list) or len(photos) > MAX_PHOTOS_PER_PROJECT:
        raise ValueError("项目附图格式或数量无效")
    seen: set[str] = set()
    valid_rows = {r["id"] for r in project["rows"]}
    valid_groups = set(project["groups"])
    total = 0
    for photo in photos:
        if not isinstance(photo, dict):
            raise ValueError("附图条目格式无效")
        pid = str(photo.get("id") or "")
        if not re.fullmatch(r"[a-f0-9]{32}", pid) or pid in seen:
            raise ValueError("附图编号无效或重复")
        seen.add(pid)
        _short_text(photo.get("filename", ""), 200, "图片文件名")
        _short_text(photo.get("caption", ""), 300, "图注")
        if photo.get("kind") not in PHOTO_KINDS or not isinstance(photo.get("included"), bool) or photo.get("mime") != "image/jpeg":
            raise ValueError("附图类型或报告范围无效")
        ids = photo.get("record_ids")
        if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids) or len(set(ids)) != len(ids) or set(ids) - valid_rows:
            raise ValueError("附图的样本关联已失效")
        gids = photo.get("group_ids")
        if gids is not None and (
            not isinstance(gids, list)
            or any(not isinstance(x, str) for x in gids)
            or len(set(gids)) != len(gids)
            or set(gids) - valid_groups
        ):
            raise ValueError("附图的样本关联已失效")
        raw = read_photo_bytes(project["project_id"], photo, storage_root=storage_root)
        total += len(raw)
        if total > MAX_PHOTO_TOTAL_BYTES:
            raise ValueError("项目附图总量超过 16MB")
        if hashlib.sha256(raw).hexdigest() != photo.get("sha256"):
            raise ValueError("附图内容校验失败")
        if photo.get("crop") is not None:
            normalize_crop(photo.get("crop"), int(photo.get("width") or 1), int(photo.get("height") or 1))
        if photo.get("width_cm") is not None or photo.get("height_cm") is not None:
            normalize_photo_size_cm(photo)


def sample_ids(project: Dict[str, Any], photo: Dict[str, Any]) -> List[str]:
    gids = photo.get("group_ids")
    if isinstance(gids, list):
        return [gid for gid in dict.fromkeys(gids) if gid in project["groups"]]
    records = set(photo.get("record_ids") or [])
    return list(dict.fromkeys(r["group"] for r in project["rows"] if r["id"] in records and r["group"] in project["groups"]))


def sample_name(project: Dict[str, Any], gid: str) -> str:
    grp = project["groups"][gid]
    name = str(grp.get("name") or (grp["category"] if grp["category"] != "待分类" else ""))
    return f"{gid}（{name}）" if name else gid


def report_photos(project: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        x
        for x in project.get("photos", [])
        if x.get("included", True) and all(project["groups"][gid]["scope"] != "exclude" for gid in sample_ids(project, x))
    ]


def caption_text(project: Dict[str, Any], photo: Dict[str, Any], number: int) -> str:
    ids = sample_ids(project, photo)
    target = "、".join(sample_name(project, gid) for gid in ids) if ids else "本批整体样本"
    suffix = f"：{photo['caption']}" if photo.get("caption") else ""
    return f"图{number} {target} {PHOTO_KINDS[photo['kind']]}{suffix}"
