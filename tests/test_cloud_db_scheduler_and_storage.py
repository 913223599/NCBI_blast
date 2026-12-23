# -*- coding: utf-8 -*-
"""Cloud DB 调度器与共享外置存储离线单元测试（TDD 先行）。"""

from __future__ import annotations

import hashlib
import io
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from src.backend.services.cloud_db import outbox_store

pytestmark = pytest.mark.offline


def _wait_until(predicate: Any, *, timeout_sec: float = 4.0, interval_sec: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval_sec)
    return bool(predicate())


class _FakeS3Client:
    """内存对象存储客户端模拟器，支持 upload_fileobj 与 download_fileobj。"""

    def __init__(self) -> None:
        self.objects: Dict[Tuple[str, str], bytes] = {}
        self.upload_calls: List[Tuple[str, str]] = []
        self.download_calls: List[Tuple[str, str]] = []
        self.tamper_on_download: bool = False

    def upload_fileobj(self, fileobj: Any, bucket: str, key: str, **kwargs: Any) -> None:
        chunks: List[bytes] = []
        while True:
            buf = fileobj.read(65536)
            if not buf:
                break
            chunks.append(buf)
        self.objects[(bucket, key)] = b"".join(chunks)
        self.upload_calls.append((bucket, key))

    def download_fileobj(self, bucket: str, key: str, fileobj: Any, **kwargs: Any) -> None:
        self.download_calls.append((bucket, key))
        if (bucket, key) not in self.objects:
            raise FileNotFoundError(f"object not found: {bucket}/{key}")
        data = self.objects[(bucket, key)]
        if self.tamper_on_download:
            data = b"TAMPERED!" + data[9:]
        stream = io.BytesIO(data)
        while True:
            buf = stream.read(4096)
            if not buf:
                break
            fileobj.write(buf)


# =====================================================================
# 1. sync_scheduler.py 离线测试
# =====================================================================


def test_scheduler_debounce_merges_multiple_local_writes(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.sync_scheduler import CloudDbSyncScheduler

    db_path = tmp_path / "strain.db"
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(False, db_path=db_path)
    outbox_store.set_auto_sync_policy(
        {
            "auto_sync_enabled": True,
            "push_debounce_sec": 0.25,
            "pull_min_interval_sec": 60,
            "pull_max_interval_sec": 300,
            "target_mode": "shadow",
        },
        db_path=db_path,
    )

    push_calls: List[str] = []
    pull_calls: List[str] = []

    def fake_push(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        push_calls.append(profile_id)
        return {"success": True, "ok": True, "profile_id": profile_id, "pushed_count": 1}

    def fake_pull(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        pull_calls.append(profile_id)
        return {"success": True, "ok": True, "profile_id": profile_id, "pulled_count": 0, "deleted_count": 0}

    scheduler = CloudDbSyncScheduler(
        push_fn=fake_push,
        pull_fn=fake_pull,
        outbox_db_path=db_path,
        pull_on_start=False,
    )
    try:
        scheduler.start()
        assert scheduler.is_running() is True

        # 模拟人为扩大拉取间隔后，本地写入应立即将拉取间隔重置回 min
        scheduler.set_pull_interval_for_test(240.0)
        for _ in range(4):
            scheduler.notify_local_write("bacterial")
            time.sleep(0.05)

        status_before = scheduler.get_runtime_status()
        assert status_before["current_pull_interval_sec"] == 60.0
        assert "bacterial" in status_before["pending_debounce_targets"]

        assert _wait_until(lambda: len(push_calls) == 1, timeout_sec=3.0)
        # 再等待超过防抖窗口，确认不会重复多推
        time.sleep(0.35)
        assert push_calls == ["bacterial"]
        status_after = scheduler.get_runtime_status()
        assert status_after["pending_debounce_targets"] == []
        assert status_after["last_push_at"] is not None
    finally:
        assert scheduler.stop(timeout_sec=3.0) is True
        assert scheduler.is_running() is False


def test_scheduler_adaptive_backoff_and_reset_on_pull_data(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.sync_scheduler import CloudDbSyncScheduler

    db_path = tmp_path / "strain.db"
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(False, db_path=db_path)
    outbox_store.set_auto_sync_policy(
        {
            "auto_sync_enabled": True,
            "push_debounce_sec": 0.2,
            "pull_min_interval_sec": 60,
            "pull_max_interval_sec": 300,
            "target_mode": "shadow",
        },
        db_path=db_path,
    )

    next_pulled = {"bacterial": 0, "viral": 0}
    events: List[Tuple[str, Dict[str, Any]]] = []

    def fake_pull(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        return {
            "success": True,
            "ok": True,
            "profile_id": profile_id,
            "pulled_count": next_pulled[profile_id],
            "deleted_count": 0,
        }

    def on_event(event_name: str, payload: Dict[str, Any]) -> None:
        events.append((event_name, payload))

    scheduler = CloudDbSyncScheduler(
        pull_fn=fake_pull,
        outbox_db_path=db_path,
        event_notifier=on_event,
        pull_on_start=False,
    )

    # 第一轮双库均为 0 -> 60 -> 120
    res1 = scheduler.trigger_now(direction="pull")
    assert res1["ok"] is True
    assert scheduler.get_runtime_status()["current_pull_interval_sec"] == 120.0

    # 第二轮双库均为 0 -> 120 -> 240
    scheduler.trigger_now(direction="pull")
    assert scheduler.get_runtime_status()["current_pull_interval_sec"] == 240.0

    # 第三轮双库均为 0 -> 240 -> 300（封顶）
    scheduler.trigger_now(direction="pull")
    assert scheduler.get_runtime_status()["current_pull_interval_sec"] == 300.0

    # 第四轮拉入新数据 -> 立即重置回 60 并触发 data_updated 事件
    next_pulled["viral"] = 3
    res4 = scheduler.trigger_now(direction="pull")
    assert res4["total_pulled"] == 3
    assert scheduler.get_runtime_status()["current_pull_interval_sec"] == 60.0
    assert any(name == "data_updated" for name, _ in events)


def test_scheduler_read_only_mode_blocks_push_but_allows_pull(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.sync_scheduler import CloudDbSyncScheduler

    db_path = tmp_path / "strain.db"
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(True, db_path=db_path)
    outbox_store.set_auto_sync_policy(
        {
            "auto_sync_enabled": True,
            "push_debounce_sec": 0.2,
            "pull_min_interval_sec": 60,
            "pull_max_interval_sec": 300,
        },
        db_path=db_path,
    )

    push_calls: List[str] = []
    pull_calls: List[str] = []

    def fake_push(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        push_calls.append(profile_id)
        return {"success": True, "ok": True}

    def fake_pull(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        pull_calls.append(profile_id)
        return {"success": True, "ok": True, "pulled_count": 1, "deleted_count": 0}

    scheduler = CloudDbSyncScheduler(
        push_fn=fake_push,
        pull_fn=fake_pull,
        outbox_db_path=db_path,
        pull_on_start=False,
    )

    res_both = scheduler.trigger_now(direction="both")
    assert push_calls == []
    assert pull_calls == ["bacterial", "viral"]
    assert res_both["push_skipped_reason"] == "read_only_mode"
    assert res_both["ok"] is True

    res_push_only = scheduler.trigger_now(direction="push")
    assert push_calls == []
    assert res_push_only["ok"] is False
    assert res_push_only["error_code"] == "read_only_mode"

    # 后台自动防抖推送在只读模式下同样被阻断
    try:
        scheduler.start()
        scheduler.notify_local_write("bacterial")
        time.sleep(0.35)
        assert push_calls == []
    finally:
        scheduler.stop(timeout_sec=2.0)


def test_scheduler_pause_resume_stop_and_singleton(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.sync_scheduler import (
        CloudDbSyncScheduler,
        get_cloud_db_sync_scheduler,
    )

    db_path = tmp_path / "strain.db"
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(False, db_path=db_path)
    outbox_store.set_auto_sync_policy(
        {
            "auto_sync_enabled": True,
            "push_debounce_sec": 0.2,
            "pull_min_interval_sec": 60,
            "pull_max_interval_sec": 300,
        },
        db_path=db_path,
    )

    push_calls: List[str] = []

    def fake_push(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        push_calls.append(profile_id)
        return {"success": True, "ok": True, "pushed_count": 1}

    scheduler = CloudDbSyncScheduler(
        push_fn=fake_push,
        pull_fn=lambda pid, **kw: {"success": True, "ok": True, "pulled_count": 0},
        outbox_db_path=db_path,
        pull_on_start=False,
    )
    try:
        scheduler.start()
        scheduler.pause()
        assert scheduler.is_paused() is True
        scheduler.notify_local_write("viral")
        time.sleep(0.35)
        assert push_calls == []

        scheduler.resume()
        assert scheduler.is_paused() is False
        assert _wait_until(lambda: push_calls == ["viral"], timeout_sec=3.0)

        status = scheduler.get_runtime_status()
        expected_keys = {
            "running",
            "paused",
            "policy",
            "sync_enabled",
            "read_only_mode",
            "current_pull_interval_sec",
            "last_push_at",
            "last_pull_at",
            "last_reconcile_at",
            "pending_debounce_targets",
            "last_error",
        }
        assert expected_keys.issubset(status.keys())
    finally:
        assert scheduler.stop(timeout_sec=2.0) is True
        assert scheduler.is_running() is False

    s1 = get_cloud_db_sync_scheduler()
    s2 = get_cloud_db_sync_scheduler()
    assert s1 is s2


# =====================================================================
# 2. external_storage.py 离线测试（T09）
# =====================================================================


def test_parse_storage_uri_accepts_allowed_schemes_and_rejects_traversal() -> None:
    from src.backend.services.cloud_db.external_storage import parse_storage_uri

    for scheme in ("nas", "smb", "biobank", "s3", "r2", "oss", "cos"):
        parsed = parse_storage_uri(f"{scheme}://biobank-bucket/wgs/QDBA0153.fasta.gz")
        assert parsed.scheme == scheme
        assert parsed.bucket == "biobank-bucket"
        assert parsed.key == "wgs/QDBA0153.fasta.gz"
        assert parsed.is_local_share is (scheme in ("nas", "smb", "biobank"))

    bad_uris = [
        "",
        "C:\\data\\genome.fasta",
        "D:/data/genome.fasta",
        "file:///etc/passwd",
        "\\\\192.168.1.2\\share\\a.fa",
        "nas://biobank/../../etc/passwd",
        "smb://biobank/../secret/key.txt",
        "biobank://../escape/a.fa",
        "s3://bucket/a\\b\\c.fa",
        "r2://only-bucket",
        "ftp://host/file.fa",
    ]
    for bad in bad_uris:
        with pytest.raises(ValueError):
            parse_storage_uri(bad)


def test_compute_file_sha256_streaming_chunks(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.external_storage import compute_file_sha256

    payload = (b"ATCGATCG0123456789" * 150000)  # > 2.5 MiB
    src = tmp_path / "large_wgs.fasta"
    src.write_bytes(payload)

    digest, size_bytes = compute_file_sha256(src, chunk_size=65536)
    assert size_bytes == len(payload)
    assert digest == hashlib.sha256(payload).hexdigest()


def test_local_share_upload_and_verified_download_t09(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.external_storage import (
        ExternalStorageClient,
        StorageIntegrityError,
    )

    share_root = tmp_path / "shared_objects"
    client = ExternalStorageClient(local_share_root=share_root, chunk_size=4096)

    src_file = tmp_path / "QDBA0153.fasta.gz"
    raw_bytes = b">seq1\n" + (b"ACGT" * 5000)
    src_file.write_bytes(raw_bytes)
    expected_sha = hashlib.sha256(raw_bytes).hexdigest()

    uri = "nas://biobank/wgs/QDBA0153.fasta.gz"
    up_res = client.upload_artifact(src_file, uri)
    assert up_res["ok"] is True
    assert up_res["storage_uri"] == uri
    assert up_res["sha256"] == expected_sha
    assert up_res["size_bytes"] == len(raw_bytes)
    assert up_res["backend"] == "nas"

    dest_file = tmp_path / "downloads" / "QDBA0153.fasta.gz"
    dl_res = client.download_and_verify_artifact(uri, dest_file, expected_sha256=expected_sha)
    assert dl_res["ok"] is True
    assert dl_res["sha256"] == expected_sha
    assert dl_res["verified"] is True
    assert dest_file.read_bytes() == raw_bytes

    # 篡改共享端文件，且目标已存在旧内容：必须拒绝覆盖目标并清理 .part 临时文件
    stored_file = share_root / "biobank" / "wgs" / "QDBA0153.fasta.gz"
    stored_file.write_bytes(b"CORRUPTED_DATA" + raw_bytes[14:])
    dest_file.write_bytes(b"SAFE_ORIGINAL_CONTENT")

    bad_res = client.download_and_verify_artifact(uri, dest_file, expected_sha256=expected_sha)
    assert bad_res["ok"] is False
    assert bad_res["error_code"] == "sha256_mismatch"
    assert dest_file.read_bytes() == b"SAFE_ORIGINAL_CONTENT"
    part_files = list(dest_file.parent.glob("*.part*"))
    assert part_files == []

    # raise_on_mismatch=True 时抛出 StorageIntegrityError，同时清理 .part
    with pytest.raises(StorageIntegrityError):
        client.download_and_verify_artifact(
            uri,
            dest_file,
            expected_sha256=expected_sha,
            raise_on_mismatch=True,
        )
    assert dest_file.read_bytes() == b"SAFE_ORIGINAL_CONTENT"
    assert list(dest_file.parent.glob("*.part*")) == []


def test_local_share_blocks_symlink_escape(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.external_storage import ExternalStorageClient

    share_root = tmp_path / "share_root"
    share_root.mkdir(parents=True, exist_ok=True)
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir(parents=True, exist_ok=True)
    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("top-secret", encoding="utf-8")

    # 构造符号链接尝试逃逸 share_root（Windows 无权限创建 symlink 时跳过此单项）
    bucket_dir = share_root / "biobank"
    bucket_dir.mkdir(parents=True, exist_ok=True)
    link_path = bucket_dir / "escape"
    try:
        os.symlink(outside_dir, link_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前系统权限不支持创建目录符号链接")

    client = ExternalStorageClient(local_share_root=share_root)
    with pytest.raises(ValueError):
        client.download_and_verify_artifact(
            "biobank://biobank/escape/secret.txt",
            tmp_path / "out.txt",
        )


def test_s3_client_upload_download_and_degradation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.services.cloud_db.external_storage import (
        download_and_verify_artifact,
        upload_artifact,
    )

    fake_s3 = _FakeS3Client()
    src = tmp_path / "phage_genome.fasta"
    raw = b">phage1\n" + (b"TTAA" * 3000)
    src.write_bytes(raw)
    sha_hex = hashlib.sha256(raw).hexdigest()

    uri = "r2://biobank-prod/viral/P001.fasta"
    up_res = upload_artifact(src, uri, s3_client=fake_s3)
    assert up_res["ok"] is True
    assert up_res["backend"] == "r2"
    assert up_res["sha256"] == sha_hex
    assert fake_s3.upload_calls == [("biobank-prod", "viral/P001.fasta")]

    dest = tmp_path / "P001_dl.fasta"
    dl_res = download_and_verify_artifact(uri, dest, expected_sha256=sha_hex, s3_client=fake_s3)
    assert dl_res["ok"] is True
    assert dest.read_bytes() == raw

    # S3 服务端返回篡改数据 -> 拒收并保持原文件不被覆盖
    fake_s3.tamper_on_download = True
    dest.write_bytes(b"KEEP_ME")
    bad_dl = download_and_verify_artifact(uri, dest, expected_sha256=sha_hex, s3_client=fake_s3)
    assert bad_dl["ok"] is False
    assert bad_dl["error_code"] == "sha256_mismatch"
    assert dest.read_bytes() == b"KEEP_ME"
    assert list(dest.parent.glob("*.part*")) == []

    # 缺少凭证 -> 返回 storage_config_missing
    no_cfg = upload_artifact(src, uri, s3_config={})
    assert no_cfg["ok"] is False
    assert no_cfg["error_code"] == "storage_config_missing"

    # 有凭证但缺失 boto3 -> 返回 boto3_missing
    monkeypatch.setitem(sys.modules, "boto3", None)
    no_boto = upload_artifact(
        src,
        uri,
        s3_config={
            "endpoint_url": "https://example.invalid",
            "access_key_id": "test-ak",
            "secret_access_key": "test-sk",
        },
    )
    assert no_boto["ok"] is False
    assert no_boto["error_code"] == "boto3_missing"


def test_scheduler_background_auto_pull_backoff_and_sync_disabled(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.sync_scheduler import CloudDbSyncScheduler

    db_path = tmp_path / "strain.db"
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(False, db_path=db_path)
    outbox_store.set_auto_sync_policy(
        {
            "auto_sync_enabled": True,
            "push_debounce_sec": 0.2,
            "pull_min_interval_sec": 60,
            "pull_max_interval_sec": 300,
        },
        db_path=db_path,
    )

    pull_calls: List[str] = []

    def fake_pull(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        pull_calls.append(profile_id)
        return {"success": True, "ok": True, "pulled_count": 0, "deleted_count": 0}

    scheduler = CloudDbSyncScheduler(
        pull_fn=fake_pull,
        outbox_db_path=db_path,
        pull_on_start=True,
    )
    try:
        scheduler.start()
        assert _wait_until(lambda: len(pull_calls) == 2, timeout_sec=3.0)
        # 首轮双库均返回 0 -> 后台自动从 60s 退避为 120s
        assert _wait_until(
            lambda: scheduler.get_runtime_status()["current_pull_interval_sec"] == 120.0,
            timeout_sec=2.0,
        )

        # 关闭同步总开关后，手动触发应明确返回 sync_disabled
        outbox_store.set_sync_enabled(False, db_path=db_path)
        res_disabled = scheduler.trigger_now(direction="both")
        assert res_disabled["ok"] is False
        assert res_disabled["error_code"] == "sync_disabled"
        assert res_disabled["push_skipped_reason"] == "sync_disabled"
        assert res_disabled["pull_skipped_reason"] == "sync_disabled"
    finally:
        assert scheduler.stop(timeout_sec=2.0) is True


def test_scheduler_failed_push_retains_pending_and_reschedules(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.sync_scheduler import CloudDbSyncScheduler

    db_path = tmp_path / "strain.db"
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(False, db_path=db_path)
    outbox_store.set_auto_sync_policy(
        {
            "auto_sync_enabled": True,
            "push_debounce_sec": 0.2,
            "pull_min_interval_sec": 60,
            "pull_max_interval_sec": 300,
        },
        db_path=db_path,
    )
    state = {"fail": True}

    def fake_push(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        if state["fail"]:
            return {"success": False, "ok": False, "error_code": "sync_in_progress"}
        return {"success": True, "ok": True, "pushed_count": 1}

    scheduler = CloudDbSyncScheduler(
        push_fn=fake_push,
        pull_fn=lambda pid, **kw: {"success": True, "ok": True, "pulled_count": 0},
        outbox_db_path=db_path,
        pull_on_start=False,
    )
    res_fail = scheduler.trigger_now(direction="push", profiles=["bacterial"])
    assert res_fail["ok"] is False
    # 失败后必须保留待推送标记，不能 pop 丢弃
    status = scheduler.get_runtime_status()
    assert "bacterial" in status["pending_debounce_targets"]

    state["fail"] = False
    res_ok = scheduler.trigger_now(direction="push", profiles=["bacterial"])
    assert res_ok["ok"] is True
    assert "bacterial" not in scheduler.get_runtime_status()["pending_debounce_targets"]


def test_scheduler_production_pull_broadcasts_strain_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.routes import strains as strains_route
    from src.backend.services.cloud_db.sync_scheduler import CloudDbSyncScheduler

    db_path = tmp_path / "strain.db"
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(False, db_path=db_path)
    outbox_store.set_auto_sync_policy(
        {
            "auto_sync_enabled": True,
            "push_debounce_sec": 0.2,
            "target_mode": "production",
            "pull_min_interval_sec": 60,
            "pull_max_interval_sec": 300,
        },
        db_path=db_path,
    )
    events: List[Tuple[str, Dict[str, Any]]] = []
    invalidated: List[str] = []
    monkeypatch.setattr(
        strains_route,
        "invalidate_cache",
        lambda: invalidated.append("strains"),
    )

    def fake_pull(profile_id: str, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True, "ok": True, "pulled_count": 2, "deleted_count": 0}

    scheduler = CloudDbSyncScheduler(
        pull_fn=fake_pull,
        outbox_db_path=db_path,
        event_notifier=lambda name, payload: events.append((name, payload)),
        pull_on_start=False,
    )
    res = scheduler.trigger_now(direction="pull", profiles=["bacterial", "viral"])
    assert res["ok"] is True
    assert invalidated == ["strains"]
    modules = {
        payload.get("module")
        for name, payload in events
        if name == "data_updated"
    }
    assert {"strains", "biobank_matching"} <= modules


def test_external_storage_get_object_fallback_and_source_checks(tmp_path: Path) -> None:
    from src.backend.services.cloud_db.external_storage import ExternalStorageClient

    class _GetObjectOnlyS3:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        def put_object(self, Bucket: str, Key: str, Body: Any, **kwargs: Any) -> None:
            self.payload = Body.read()

        def get_object(self, Bucket: str, Key: str) -> Dict[str, Any]:
            return {"Body": io.BytesIO(self.payload)}

    raw = b">viral\n" + (b"GGCC" * 2048)
    sha_hex = hashlib.sha256(raw).hexdigest()
    src = tmp_path / "src.fasta"
    src.write_bytes(raw)
    client = ExternalStorageClient(
        local_share_root=tmp_path / "share",
        s3_client=_GetObjectOnlyS3(b""),
        chunk_size=1024,
    )

    # 源文件不存在
    missing = client.upload_artifact(tmp_path / "nonexistent.fa", "nas://biobank/wgs/x.fa")
    assert missing["ok"] is False
    assert missing["error_code"] == "source_not_found"

    # 上传预期摘要不匹配直接拒绝
    bad_up = client.upload_artifact(src, "nas://biobank/wgs/bad.fa", expected_sha256="0" * 64)
    assert bad_up["ok"] is False
    assert bad_up["error_code"] == "sha256_mismatch"

    # S3 put_object + get_object 流式适配闭环
    up = client.upload_artifact(src, "oss://bio/viral/v1.fasta", expected_sha256=sha_hex)
    assert up["ok"] is True
    dest = tmp_path / "v1_out.fasta"
    dl = client.download_and_verify_artifact("oss://bio/viral/v1.fasta", dest, expected_sha256=sha_hex)
    assert dl["ok"] is True
    assert dest.read_bytes() == raw
