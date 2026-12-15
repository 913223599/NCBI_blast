# -*- coding: utf-8 -*-
"""
压缩包安全解压守卫 (ArchiveGuard)

防御 Zip-Slip 与 Tar-Slip 路径穿越漏洞：
- 禁止绝对路径、驱动器前缀、`..` 目录逃逸及指向目标目录之外的符号链接/硬链接；
- 兼容 Python 3.11 与 3.12+（在支持 `filter="data"` 时显式启用标准安全过滤器）。
"""
from __future__ import annotations

import inspect
import os
import stat
import tarfile
import zipfile
from pathlib import Path
from typing import Any, Literal, Optional, Union, cast

TarReadMode = Literal["r", "r:*", "r:", "r:gz", "r:bz2", "r:xz"]
_ALLOWED_TAR_READ_MODES = frozenset({"r", "r:*", "r:", "r:gz", "r:bz2", "r:xz"})
DEFAULT_MAX_ARCHIVE_FILES = 100_000
DEFAULT_MAX_ARCHIVE_BYTES = 16 * 1024 * 1024 * 1024  # 16 GiB（兼容大型生信参考库同时拦截无限炸弹）


def _validate_member_name(name: str, archive_kind: str) -> None:
    if not name or name.startswith(("/", "\\")) or os.path.isabs(name):
        raise ValueError(f"{archive_kind} 成员包含非法绝对路径: {name}")
    if ":" in name or "\x00" in name:
        raise ValueError(f"{archive_kind} 成员包含 Windows 驱动器前缀或 NTFS 备用流字符: {name}")


def _ensure_within_directory(base_dir: Path, target_path: Path, member_name: str) -> Path:
    base_resolved = base_dir.resolve()
    target_resolved = target_path.resolve()
    try:
        target_resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"压缩包成员存在路径穿越风险，已拦截: {member_name}") from exc
    return target_resolved


def safe_extract_zip(
    zip_source: Union[Path, str, zipfile.ZipFile],
    dest_dir: Union[Path, str],
    *,
    max_files: int = DEFAULT_MAX_ARCHIVE_FILES,
    max_total_bytes: Optional[int] = DEFAULT_MAX_ARCHIVE_BYTES,
) -> Path:
    """安全解压 ZIP 文件至目标目录，严防 Zip-Slip、NTFS ADS、恶意符号链接与 Zip Bomb。"""
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    def _extract(zf: zipfile.ZipFile) -> None:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ValueError(f"ZIP 条目数 ({len(infos)}) 超出安全上限 ({max_files})")
        total_uncompressed = 0
        for info in infos:
            name = info.filename
            _validate_member_name(name, "ZIP")
            # 拦截 Unix 符号链接条目（external_attr 高 16 位为 st_mode）
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            if unix_mode and stat.S_ISLNK(unix_mode):
                raise ValueError(f"ZIP 成员包含受限符号链接: {name}")

            total_uncompressed += max(0, int(info.file_size or 0))
            if max_total_bytes is not None and total_uncompressed > max_total_bytes:
                raise ValueError(f"ZIP 解压总大小 ({total_uncompressed}) 超出安全配额 ({max_total_bytes} bytes)")

            target = dest / Path(*Path(name.replace("\\", "/")).parts)
            _ensure_within_directory(dest, target, name)

        for info in infos:
            zf.extract(info, path=dest)

    if isinstance(zip_source, zipfile.ZipFile):
        _extract(zip_source)
    else:
        with zipfile.ZipFile(zip_source, "r") as zf:
            _extract(zf)
    return dest


def safe_extract_tar(
    tar_source: Union[Path, str, tarfile.TarFile],
    dest_dir: Union[Path, str],
    mode: TarReadMode = "r:*",
    *,
    max_files: int = DEFAULT_MAX_ARCHIVE_FILES,
    max_total_bytes: Optional[int] = DEFAULT_MAX_ARCHIVE_BYTES,
) -> Path:
    """安全解压 TAR/TAR.GZ/TAR.BZ2 归档至目标目录，严防 Tar-Slip、设备文件/链接逃逸与 Tar Bomb。"""
    if mode not in _ALLOWED_TAR_READ_MODES:
        raise ValueError(f"不支持的 TAR 只读模式: {mode!r}")
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    def _validate_and_extract(tf: tarfile.TarFile) -> None:
        members = tf.getmembers()
        if len(members) > max_files:
            raise ValueError(f"TAR 条目数 ({len(members)}) 超出安全上限 ({max_files})")
        total_bytes = 0
        for member in members:
            name = member.name
            _validate_member_name(name, "TAR")
            if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                raise ValueError(f"TAR 成员包含非法特殊设备节点: {name}")

            total_bytes += max(0, int(member.size or 0))
            if max_total_bytes is not None and total_bytes > max_total_bytes:
                raise ValueError(f"TAR 解压总大小 ({total_bytes}) 超出安全配额 ({max_total_bytes} bytes)")

            target = dest / name
            _ensure_within_directory(dest, target, name)

            if member.issym() or member.islnk():
                link_target = (target.parent / member.linkname) if member.issym() else (dest / member.linkname)
                _ensure_within_directory(dest, link_target, f"{name} -> {member.linkname}")

        extract_sig = inspect.signature(tf.extractall)
        if "filter" in extract_sig.parameters:
            tf.extractall(path=dest, members=members, filter="data")
        else:
            for member in members:
                if member.issym() or member.islnk():
                    raise ValueError(f"旧版 Python 降级路径拒绝解压符号/硬链接成员: {member.name}")
                tf.extract(member, path=dest)

    if isinstance(tar_source, tarfile.TarFile):
        _validate_and_extract(tar_source)
    else:
        with tarfile.open(tar_source, cast(Any, mode)) as tf:
            _validate_and_extract(tf)
    return dest
