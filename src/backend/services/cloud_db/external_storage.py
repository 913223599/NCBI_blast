# -*- coding: utf-8 -*-
"""
跨主机共享大基因组（WGS / >2 MiB）与附件的外置存储客户端（T09 强校验闭环）。

职责边界：
- 统一解析与校验共享 URI：nas://、smb://、biobank://（本地/挂载共享目录）与 s3://、r2://、oss://、cos://（对象存储）；
- 严格校验本地共享路径防目录穿越与符号链接逃逸（Path.resolve() + is_relative_to）；
- 分块流式计算 SHA-256（默认 1 MiB chunk），严禁整文件读入内存；
- 下载先写 .part 临时文件并同步计算 SHA-256，校验不匹配立即删除临时文件且不覆盖目标，校验一致才原子 os.replace 落盘；
- boto3 仅在函数内部延迟导入，缺失依赖或凭证时返回结构化降级错误。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_LOCAL_SHARE_ROOT = _PROJECT_ROOT / "storage" / "cloud_db" / "shared_objects"
DEFAULT_CHUNK_SIZE = 1024 * 1024

_LOCAL_SHARE_SCHEMES: frozenset[str] = frozenset({"nas", "smb", "biobank"})
_OBJECT_STORAGE_SCHEMES: frozenset[str] = frozenset({"s3", "r2", "oss", "cos"})
_ALLOWED_SCHEMES: frozenset[str] = _LOCAL_SHARE_SCHEMES | _OBJECT_STORAGE_SCHEMES

_BUCKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_DRIVE_OR_ABS_RE = re.compile(r"^(?:[A-Za-z]:[/\\]|\\\\|/)")


class StorageUriError(ValueError):
    """共享存储 URI 格式非法或包含不允许的协议/字符。"""


class StoragePathTraversalError(ValueError):
    """本地共享路径发生目录穿越或符号链接逃逸根目录。"""


class StorageIntegrityError(ValueError):
    """外置文件流式传输 SHA-256 摘要校验失败（T09）。"""

    def __init__(self, message: str, *, expected_sha256: str, actual_sha256: str) -> None:
        super().__init__(message)
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256


@dataclass(frozen=True)
class ParsedStorageUri:
    """解析后的统一共享存储 URI 结构。"""

    scheme: str
    bucket: str
    key: str
    normalized_uri: str
    is_local_share: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scheme": self.scheme,
            "bucket": self.bucket,
            "key": self.key,
            "normalized_uri": self.normalized_uri,
            "is_local_share": self.is_local_share,
        }

    def __getitem__(self, item: str) -> Any:
        return self.to_dict()[item]

    def get(self, item: str, default: Any = None) -> Any:
        return self.to_dict().get(item, default)


def parse_storage_uri(uri: str) -> ParsedStorageUri:
    """解析并严格校验共享存储 URI，拦截本地盘符、UNC 路径与路径穿越。"""
    cleaned = str(uri or "").strip()
    if not cleaned:
        raise StorageUriError("存储 URI 不能为空")
    if "\x00" in cleaned or any(ord(ch) < 32 for ch in cleaned):
        raise StorageUriError("存储 URI 包含非法控制字符")
    if _DRIVE_OR_ABS_RE.match(cleaned):
        raise StorageUriError(f"禁止使用本地盘符或绝对路径作为存储 URI: {cleaned!r}")
    if "://" not in cleaned:
        raise StorageUriError(f"存储 URI 缺少协议头: {cleaned!r}")

    scheme_raw, remainder = cleaned.split("://", 1)
    scheme = scheme_raw.strip().lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise StorageUriError(f"不支持的存储协议 {scheme!r}，仅允许 {sorted(_ALLOWED_SCHEMES)}")
    if "\\" in remainder:
        raise StorageUriError(f"存储 URI 禁止包含反斜杠: {cleaned!r}")
    if "/" not in remainder:
        raise StorageUriError(f"存储 URI 缺少对象键路径: {cleaned!r}")

    bucket, raw_key = remainder.split("/", 1)
    bucket = bucket.strip()
    if not _BUCKET_RE.match(bucket) or bucket in (".", "..") or ".." in bucket:
        raise StorageUriError(f"存储 bucket 名称非法: {bucket!r}")

    normalized_key = raw_key.lstrip("/")
    if not normalized_key:
        raise StorageUriError(f"存储对象键不能为空: {cleaned!r}")
    segments = normalized_key.split("/")
    for seg in segments:
        if not seg or seg in (".", "..") or ":" in seg:
            raise StorageUriError(f"存储对象键包含非法路径段 {seg!r}: {cleaned!r}")

    clean_key = "/".join(segments)
    return ParsedStorageUri(
        scheme=scheme,
        bucket=bucket,
        key=clean_key,
        normalized_uri=f"{scheme}://{bucket}/{clean_key}",
        is_local_share=scheme in _LOCAL_SHARE_SCHEMES,
    )


def compute_file_sha256(
    file_path: Union[str, Path],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> Tuple[str, int]:
    """流式分块计算文件 SHA-256 十六进制摘要与字节大小，严禁整文件读入内存。"""
    eff_chunk = int(chunk_size)
    if eff_chunk <= 0:
        raise ValueError(f"chunk_size 必须为正整数，当前为 {chunk_size!r}")

    target = Path(file_path)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"待校验文件不存在或不是常规文件: {target}")

    hasher = hashlib.sha256()
    total_bytes = 0
    with target.open("rb") as handle:
        while True:
            chunk = handle.read(eff_chunk)
            if not chunk:
                break
            hasher.update(chunk)
            total_bytes += len(chunk)
    return hasher.hexdigest(), total_bytes


def _resolve_local_share_path(parsed: ParsedStorageUri, local_share_root: Path) -> Path:
    base_dir = local_share_root.resolve()
    candidate = base_dir / parsed.bucket
    for segment in parsed.key.split("/"):
        candidate = candidate / segment
    resolved = candidate.resolve()
    if resolved == base_dir or not resolved.is_relative_to(base_dir):
        raise StoragePathTraversalError(
            f"共享路径越界逃逸根目录: {parsed.normalized_uri} -> {resolved}"
        )
    return resolved


class _HashingFileWriter:
    """流式写入代理：边落盘临时文件边增量计算 SHA-256。"""

    def __init__(self, handle: Any) -> None:
        self._handle = handle
        self._hasher = hashlib.sha256()
        self.total_bytes = 0

    def write(self, data: Union[bytes, bytearray, memoryview]) -> int:
        raw = bytes(data) if isinstance(data, memoryview) else data
        self._hasher.update(raw)
        written = self._handle.write(raw)
        self.total_bytes += len(raw)
        return int(written) if isinstance(written, int) else len(raw)

    def hexdigest(self) -> str:
        return self._hasher.hexdigest()


def _copy_stream_with_hash(
    src_handle: Any,
    dst_handle: Any,
    *,
    chunk_size: int,
) -> Tuple[str, int]:
    hasher = hashlib.sha256()
    total_bytes = 0
    while True:
        chunk = src_handle.read(chunk_size)
        if not chunk:
            break
        dst_handle.write(chunk)
        hasher.update(chunk)
        total_bytes += len(chunk)
    return hasher.hexdigest(), total_bytes


def _make_part_path(target_path: Path) -> Path:
    return target_path.parent / f".{target_path.name}.{uuid.uuid4().hex[:8]}.part"


def _error_result(error_code: str, error: str, **extra: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "success": False,
        "ok": False,
        "error_code": error_code,
        "error": error,
    }
    payload.update(extra)
    return payload


def _extract_s3_config(raw_config: Optional[Dict[str, Any]]) -> Dict[str, str]:
    cfg = raw_config if isinstance(raw_config, dict) else {}
    endpoint_url = str(
        cfg.get("endpoint_url")
        or os.environ.get("CLOUD_DB_S3_ENDPOINT", "")
    ).strip()
    region_name = str(
        cfg.get("region_name")
        or os.environ.get("CLOUD_DB_S3_REGION", "auto")
    ).strip() or "auto"
    access_key = str(
        cfg.get("access_key_id")
        or cfg.get("aws_access_key_id")
        or os.environ.get("CLOUD_DB_S3_ACCESS_KEY_ID", "")
        or os.environ.get("AWS_ACCESS_KEY_ID", "")
    ).strip()
    secret_key = str(
        cfg.get("secret_access_key")
        or cfg.get("aws_secret_access_key")
        or os.environ.get("CLOUD_DB_S3_SECRET_ACCESS_KEY", "")
        or os.environ.get("AWS_SECRET_ACCESS_KEY", "")
    ).strip()
    return {
        "endpoint_url": endpoint_url,
        "region_name": region_name,
        "access_key_id": access_key,
        "secret_access_key": secret_key,
    }


def _upload_stream_to_s3(
    client: Any,
    src_path: Path,
    bucket: str,
    key: str,
    sha256_hex: str,
) -> None:
    if callable(getattr(client, "upload_fileobj", None)):
        with src_path.open("rb") as handle:
            try:
                client.upload_fileobj(
                    handle,
                    bucket,
                    key,
                    ExtraArgs={"Metadata": {"sha256": sha256_hex}},
                )
            except TypeError:
                handle.seek(0)
                client.upload_fileobj(handle, bucket, key)
        return
    if callable(getattr(client, "put_object", None)):
        with src_path.open("rb") as handle:
            client.put_object(Bucket=bucket, Key=key, Body=handle, Metadata={"sha256": sha256_hex})
        return
    raise AttributeError("S3 客户端未实现 upload_fileobj 或 put_object 方法")


def _download_stream_from_s3(
    client: Any,
    bucket: str,
    key: str,
    part_handle: Any,
    *,
    chunk_size: int,
) -> Tuple[str, int]:
    if callable(getattr(client, "download_fileobj", None)):
        writer = _HashingFileWriter(part_handle)
        client.download_fileobj(bucket, key, writer)
        return writer.hexdigest(), writer.total_bytes
    if callable(getattr(client, "get_object", None)):
        resp = client.get_object(Bucket=bucket, Key=key)
        body = resp["Body"] if isinstance(resp, dict) else getattr(resp, "Body", None)
        if body is None or not callable(getattr(body, "read", None)):
            raise ValueError("S3 get_object 返回体缺少可流式读取的 Body")
        return _copy_stream_with_hash(body, part_handle, chunk_size=chunk_size)
    raise AttributeError("S3 客户端未实现 download_fileobj 或 get_object 方法")


class ExternalStorageClient:
    """支持本地挂载共享目录与 S3 兼容对象存储的流式外置文件客户端。"""

    def __init__(
        self,
        *,
        local_share_root: Optional[Union[str, Path]] = None,
        s3_config: Optional[Dict[str, Any]] = None,
        s3_client: Optional[Any] = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
    ) -> None:
        self._local_share_root = (
            Path(local_share_root) if local_share_root is not None else DEFAULT_LOCAL_SHARE_ROOT
        )
        self._s3_config = dict(s3_config) if isinstance(s3_config, dict) else {}
        self._s3_client = s3_client
        eff_chunk = int(chunk_size)
        if eff_chunk <= 0:
            raise ValueError(f"chunk_size 必须为正整数，当前为 {chunk_size!r}")
        self._chunk_size = eff_chunk

    def _acquire_s3_client(self) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        if self._s3_client is not None:
            return self._s3_client, None

        cfg = _extract_s3_config(self._s3_config)
        if not cfg["access_key_id"] or not cfg["secret_access_key"]:
            return None, _error_result(
                "storage_config_missing",
                "未配置对象存储访问凭证（access_key_id / secret_access_key）",
            )

        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            return None, _error_result(
                "boto3_missing",
                f"缺少可选依赖 boto3，无法访问对象存储: {exc}",
            )

        kwargs: Dict[str, Any] = {
            "aws_access_key_id": cfg["access_key_id"],
            "aws_secret_access_key": cfg["secret_access_key"],
            "region_name": cfg["region_name"],
        }
        if cfg["endpoint_url"]:
            kwargs["endpoint_url"] = cfg["endpoint_url"]
        return boto3.client("s3", **kwargs), None

    def _upload_to_local_share(
        self,
        src_path: Path,
        parsed: ParsedStorageUri,
        expected_sha256: str,
    ) -> Dict[str, Any]:
        target_path = _resolve_local_share_path(parsed, self._local_share_root)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = _make_part_path(target_path)
        try:
            with src_path.open("rb") as src_f, part_path.open("wb") as dst_f:
                actual_sha, total_bytes = _copy_stream_with_hash(
                    src_f,
                    dst_f,
                    chunk_size=self._chunk_size,
                )
            if expected_sha256 and actual_sha != expected_sha256:
                part_path.unlink(missing_ok=True)
                return _error_result(
                    "sha256_mismatch",
                    f"上传源文件 SHA-256 与预期不一致: expected={expected_sha256}, actual={actual_sha}",
                    expected_sha256=expected_sha256,
                    actual_sha256=actual_sha,
                )
            os.replace(part_path, target_path)
            return {
                "success": True,
                "ok": True,
                "storage_uri": parsed.normalized_uri,
                "sha256": actual_sha,
                "size_bytes": total_bytes,
                "backend": parsed.scheme,
                "resolved_path": str(target_path),
            }
        except Exception:
            part_path.unlink(missing_ok=True)
            raise

    def upload_artifact(
        self,
        local_path: Union[str, Path],
        storage_uri: str,
        *,
        expected_sha256: str = "",
    ) -> Dict[str, Any]:
        """流式上传本地大基因组或附件至共享目录或 S3 兼容存储。"""
        parsed = parse_storage_uri(storage_uri)
        src_path = Path(local_path)
        if not src_path.exists() or not src_path.is_file():
            return _error_result("source_not_found", f"待上传文件不存在: {src_path}")

        expected_norm = str(expected_sha256 or "").strip().lower()
        if parsed.is_local_share:
            return self._upload_to_local_share(src_path, parsed, expected_norm)

        client, err = self._acquire_s3_client()
        if err is not None:
            return err

        sha_hex, total_bytes = compute_file_sha256(src_path, chunk_size=self._chunk_size)
        if expected_norm and sha_hex != expected_norm:
            return _error_result(
                "sha256_mismatch",
                f"上传源文件 SHA-256 与预期不一致: expected={expected_norm}, actual={sha_hex}",
                expected_sha256=expected_norm,
                actual_sha256=sha_hex,
            )

        try:
            _upload_stream_to_s3(client, src_path, parsed.bucket, parsed.key, sha_hex)
        except Exception as exc:
            logger.warning("对象存储上传失败 (%s): %s", parsed.normalized_uri, exc)
            return _error_result(
                "storage_upload_failed",
                f"对象存储上传失败: {exc}",
                storage_uri=parsed.normalized_uri,
            )

        return {
            "success": True,
            "ok": True,
            "storage_uri": parsed.normalized_uri,
            "sha256": sha_hex,
            "size_bytes": total_bytes,
            "backend": parsed.scheme,
        }

    def download_and_verify_artifact(
        self,
        storage_uri: str,
        dest_path: Union[str, Path],
        *,
        expected_sha256: str = "",
        raise_on_mismatch: bool = False,
    ) -> Dict[str, Any]:
        """流式下载至 .part 临时文件并校验 SHA-256，校验通过后才原子落盘（T09）。"""
        parsed = parse_storage_uri(storage_uri)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        expected_norm = str(expected_sha256 or "").strip().lower()

        if parsed.is_local_share:
            src_share_path = _resolve_local_share_path(parsed, self._local_share_root)
            if not src_share_path.exists() or not src_share_path.is_file():
                return _error_result(
                    "remote_not_found",
                    f"共享存储对象不存在: {parsed.normalized_uri}",
                    storage_uri=parsed.normalized_uri,
                )
            s3_client = None
        else:
            src_share_path = None
            s3_client, err = self._acquire_s3_client()
            if err is not None:
                return err

        part_path = _make_part_path(dest)
        try:
            with part_path.open("wb") as part_handle:
                if src_share_path is not None:
                    with src_share_path.open("rb") as src_handle:
                        actual_sha, total_bytes = _copy_stream_with_hash(
                            src_handle,
                            part_handle,
                            chunk_size=self._chunk_size,
                        )
                else:
                    actual_sha, total_bytes = _download_stream_from_s3(
                        s3_client,
                        parsed.bucket,
                        parsed.key,
                        part_handle,
                        chunk_size=self._chunk_size,
                    )
        except Exception as exc:
            part_path.unlink(missing_ok=True)
            logger.warning("外置存储下载失败 (%s): %s", parsed.normalized_uri, exc)
            return _error_result(
                "storage_download_failed",
                f"外置存储下载失败: {exc}",
                storage_uri=parsed.normalized_uri,
            )

        if expected_norm and actual_sha != expected_norm:
            part_path.unlink(missing_ok=True)
            msg = (
                f"下载文件 SHA-256 校验失败，已清理临时文件并拒绝落盘: "
                f"expected={expected_norm}, actual={actual_sha}"
            )
            if raise_on_mismatch:
                raise StorageIntegrityError(
                    msg,
                    expected_sha256=expected_norm,
                    actual_sha256=actual_sha,
                )
            return _error_result(
                "sha256_mismatch",
                msg,
                storage_uri=parsed.normalized_uri,
                expected_sha256=expected_norm,
                actual_sha256=actual_sha,
            )

        os.replace(part_path, dest)
        return {
            "success": True,
            "ok": True,
            "storage_uri": parsed.normalized_uri,
            "dest_path": str(dest),
            "sha256": actual_sha,
            "size_bytes": total_bytes,
            "backend": parsed.scheme,
            "verified": bool(expected_norm),
        }


def upload_artifact(
    local_path: Union[str, Path],
    storage_uri: str,
    *,
    client: Optional[ExternalStorageClient] = None,
    local_share_root: Optional[Union[str, Path]] = None,
    s3_config: Optional[Dict[str, Any]] = None,
    s3_client: Optional[Any] = None,
    expected_sha256: str = "",
) -> Dict[str, Any]:
    """便捷封装：流式上传外置基因组或附件并返回摘要元数据。"""
    eff_client = client or ExternalStorageClient(
        local_share_root=local_share_root,
        s3_config=s3_config,
        s3_client=s3_client,
    )
    return eff_client.upload_artifact(local_path, storage_uri, expected_sha256=expected_sha256)


def download_and_verify_artifact(
    storage_uri: str,
    dest_path: Union[str, Path],
    *,
    expected_sha256: str = "",
    client: Optional[ExternalStorageClient] = None,
    local_share_root: Optional[Union[str, Path]] = None,
    s3_config: Optional[Dict[str, Any]] = None,
    s3_client: Optional[Any] = None,
    raise_on_mismatch: bool = False,
) -> Dict[str, Any]:
    """便捷封装：流式下载外置文件并在 SHA-256 强校验通过后原子落盘（T09）。"""
    eff_client = client or ExternalStorageClient(
        local_share_root=local_share_root,
        s3_config=s3_config,
        s3_client=s3_client,
    )
    return eff_client.download_and_verify_artifact(
        storage_uri,
        dest_path,
        expected_sha256=expected_sha256,
        raise_on_mismatch=raise_on_mismatch,
    )


__all__ = [
    "DEFAULT_CHUNK_SIZE",
    "DEFAULT_LOCAL_SHARE_ROOT",
    "ExternalStorageClient",
    "ParsedStorageUri",
    "StorageIntegrityError",
    "StoragePathTraversalError",
    "StorageUriError",
    "compute_file_sha256",
    "download_and_verify_artifact",
    "parse_storage_uri",
    "upload_artifact",
]
