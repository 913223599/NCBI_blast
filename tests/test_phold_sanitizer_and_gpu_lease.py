# -*- coding: utf-8 -*-
"""
Phold 专用 GBK 清洗、跨队列 GPU 显存租约、常驻 Worker 生命周期与队列保活离线测试
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import List
from unittest.mock import MagicMock

import pytest
from Bio import SeqIO
from Bio.Seq import Seq
from Bio.SeqFeature import ExactPosition, FeatureLocation, SeqFeature
from Bio.SeqRecord import SeqRecord

from src.analysis.annotation.types import FeatureItem

pytestmark = pytest.mark.offline


def _write_dirty_prophage_gbk(path: Path) -> None:
    seq_a = Seq("ATG" + "GCT" * 60 + "TAA" + "ATG" + "AAA" * 60 + "TAG")
    rec_a = SeqRecord(
        seq_a,
        id="Phage_001|contig",
        name="Phage_001|contig",
        description="Phage_001|contig_4:1-60826 annotated by NCBI Blast Workbench",
        annotations={"molecule_type": "DNA", "data_file_division": "BCT"},
    )
    # 已注释蛋白（带 phrog 但无 ID，模拟历史触发 Phold 样式崩溃的数据）
    rec_a.features.append(
        SeqFeature(
            FeatureLocation(ExactPosition(0), ExactPosition(186), strand=1),
            type="CDS",
            qualifiers={
                "locus_tag": ["ANNO_0001"],
                "protein_id": ["ANNO_0001_prot"],
                "product": ["major capsid protein"],
                "phrog": ["49"],
                "translation": ["M" + "A" * 60],
            },
        )
    )
    # 未注释假定蛋白（带冒号/管道符）
    rec_a.features.append(
        SeqFeature(
            FeatureLocation(ExactPosition(186), ExactPosition(372), strand=1),
            type="CDS",
            qualifiers={
                "locus_tag": ["ANNO_0002"],
                "protein_id": ["Phage_001|contig_4:1-60826_prot_2"],
                "product": ["hypothetical protein"],
                "phrog": ["No_PHROG"],
                "translation": ["M" + "K" * 60],
            },
        )
    )

    rec_b = SeqRecord(
        seq_a,
        id="Phage_001|contig",
        name="Phage_001|contig",
        description="Phage_001|contig_5:100-50000 annotated by NCBI Blast Workbench",
        annotations={"molecule_type": "DNA", "data_file_division": "BCT"},
    )
    rec_b.features.append(
        SeqFeature(
            FeatureLocation(ExactPosition(186), ExactPosition(372), strand=1),
            type="CDS",
            qualifiers={
                "locus_tag": ["ANNO_0003"],
                "protein_id": ["ANNO_0003_prot"],
                "product": ["unknown function"],
                "translation": ["M" + "K" * 60],
            },
        )
    )
    SeqIO.write([rec_a, rec_b], path, "genbank")


def test_prepare_phold_input_gbk_removes_colons_pipes_and_filters_known_proteins(tmp_path: Path) -> None:
    from src.analysis.annotation.engines.phold_sanitizer import prepare_phold_input_gbk

    src_gbk = tmp_path / "dirty_input.gbk"
    out_gbk = tmp_path / "clean_phold.gbk"
    _write_dirty_prophage_gbk(src_gbk)

    features: List[FeatureItem] = [
        FeatureItem(
            id="ANNO_0001",
            locus_tag="ANNO_0001",
            contig_id="Phage_001|contig_4:1-60826",
            feature_type="CDS",
            start=1,
            end=186,
            strand="+",
            length_bp=186,
            product="major capsid protein",
            translation="M" + "A" * 60,
        ),
        FeatureItem(
            id="ANNO_0002",
            locus_tag="ANNO_0002",
            contig_id="Phage_001|contig_4:1-60826",
            feature_type="CDS",
            start=187,
            end=372,
            strand="+",
            length_bp=186,
            product="hypothetical protein",
            translation="M" + "K" * 60,
        ),
        FeatureItem(
            id="ANNO_0003",
            locus_tag="ANNO_0003",
            contig_id="Phage_001|contig_5:100-50000",
            feature_type="CDS",
            start=187,
            end=372,
            strand="+",
            length_bp=186,
            product="unknown function",
            translation="M" + "K" * 60,
        ),
    ]

    kept_cds, safe_to_orig = prepare_phold_input_gbk(
        src_gbk,
        features,
        out_gbk,
        only_unannotated=True,
    )

    assert kept_cds == 2
    assert len(safe_to_orig) == 2
    assert set(safe_to_orig.keys()) == {"C0001", "C0002"}
    assert safe_to_orig["C0001"] == "Phage_001|contig_4:1-60826"
    assert safe_to_orig["C0002"] == "Phage_001|contig_5:100-50000"

    raw_text = out_gbk.read_text(encoding="utf-8")
    for line in raw_text.splitlines():
        if line.startswith(("LOCUS", "DEFINITION", "ACCESSION", "VERSION")):
            assert ":" not in line, f"清洗后 GBK 头仍含冒号: {line}"
            assert "|" not in line, f"清洗后 GBK 头仍含管道符: {line}"

    parsed = list(SeqIO.parse(out_gbk, "genbank"))
    assert len(parsed) == 2
    assert parsed[0].id == "C0001"
    assert parsed[1].id == "C0002"
    cds_a = [f for f in parsed[0].features if f.type == "CDS"]
    assert len(cds_a) == 1
    assert "phrog" not in cds_a[0].qualifiers
    assert "protein_id" in cds_a[0].qualifiers
    pid = cds_a[0].qualifiers["protein_id"][0]
    assert ":" not in pid and "|" not in pid and len(pid) < 50


def test_gpu_lease_mutual_exclusion_and_release() -> None:
    from src.core.bio_runtime import gpu_lease

    gpu_lease.release_all_gpu_owners()
    events: List[str] = []

    gpu_lease.register_gpu_owner("annotation_phold", lambda: events.append("release_phold"))
    gpu_lease.register_gpu_owner("phage_discovery", lambda: events.append("release_phage"))

    gpu_lease.acquire_gpu_owner("annotation_phold")
    assert gpu_lease.get_active_gpu_owner() == "annotation_phold"
    assert events == []

    # 切到前噬菌体扫描时应自动释放 Phold 常驻显存
    gpu_lease.acquire_gpu_owner("phage_discovery")
    assert gpu_lease.get_active_gpu_owner() == "phage_discovery"
    assert events == ["release_phold"]

    # 再次获取自身不触发误释放
    gpu_lease.acquire_gpu_owner("phage_discovery")
    assert events == ["release_phold"]

    # 显式释放当前占用者
    gpu_lease.release_gpu_owner("phage_discovery")
    assert gpu_lease.get_active_gpu_owner() is None
    assert events == ["release_phold", "release_phage"]


def test_annotation_queue_keeps_phold_warm_while_queued_and_releases_when_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.analysis.annotation.queue import AnnotationQueue

    q = AnnotationQueue()
    release_calls: List[str] = []
    monkeypatch.setattr(
        "src.analysis.annotation.queue.release_phold_gpu_worker",
        lambda reason="": release_calls.append(reason),
    )

    # 模拟队列中仍有待执行任务：单个任务结束后不释放常驻显存
    q._queue = [{"task_id": "NEXT_01"}]
    q._paused = False
    asyncio.run(q._after_dispatch("DONE_01"))
    assert release_calls == []

    # 模拟队列已清空：最后一个任务结束后立刻释放常驻显存
    q._queue = []
    asyncio.run(q._after_dispatch("NEXT_01"))
    assert len(release_calls) == 1
    assert "empty" in release_calls[0]

    # 暂停队列时也应主动释放常驻显存
    q._queue = [{"task_id": "PAUSED_01"}]
    monkeypatch.setattr(q, "_schedule_broadcast", MagicMock())
    q.pause()
    assert len(release_calls) == 2
    assert "paused" in release_calls[1]
    q.resume()
    q._queue = []


def test_annotation_queue_keepalive_predicate_states() -> None:
    from src.analysis.annotation.queue import AnnotationQueue

    q = AnnotationQueue()
    old_queue = q._queue
    old_current = q._current_task_id
    old_paused = q._paused
    try:
        q._queue = []
        q._current_task_id = None
        q._paused = False
        assert q.is_active_for_gpu_keepalive() is False

        q._current_task_id = "ANNO_RUNNING"
        assert q.is_active_for_gpu_keepalive() is True

        q._current_task_id = None
        q._queue = [{"task_id": "ANNO_WAITING"}]
        assert q.is_active_for_gpu_keepalive() is True

        q._paused = True
        assert q.is_active_for_gpu_keepalive() is False
    finally:
        q._queue = old_queue
        q._current_task_id = old_current
        q._paused = old_paused


def _make_fake_resident_worker_script(path: Path) -> Path:
    """构造可跨平台直接由本机 Python 运行的轻量级常驻 Worker 桩脚本，模拟 stdin/stdout JSONL 与空闲超时。"""
    script = """\
import json
import sys
import threading
import queue

MARKER = "__PHOLD_WORKER_JSON__:"
idle_sec = float(sys.argv[1])
q: queue.Queue = queue.Queue()

def _reader():
    for line in sys.stdin:
        q.put(line)
    q.put(None)

threading.Thread(target=_reader, daemon=True).start()

def emit(obj):
    sys.stdout.write(MARKER + json.dumps(obj) + "\\n")
    sys.stdout.flush()

emit({"event": "ready", "device": "MockGPU", "use_cpu": False, "load_sec": 0.01})
ping_count = 0

while True:
    try:
        line = q.get(timeout=idle_sec)
    except queue.Empty:
        sys.stderr.write(f"[phold_worker] idle timeout reached ({idle_sec}s)\\n")
        sys.stderr.flush()
        break
    if line is None:
        break
    raw = line.strip()
    if not raw:
        continue
    req = json.loads(raw)
    cmd = req.get("cmd")
    if cmd == "ping":
        ping_count += 1
        emit({"ok": True, "event": "pong", "ping_count": ping_count})
    elif cmd == "shutdown":
        emit({"ok": True, "event": "bye"})
        break
    elif cmd == "predict":
        emit({"ok": True, "elapsed_sec": 0.01, "ping_count": ping_count})
"""
    path.write_text(script, encoding="utf-8")
    return path


def test_phold_worker_keepalive_prevents_idle_timeout_while_queue_active(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import sys
    import time

    from src.analysis.annotation.engines import phold_worker_client as pwc

    fake_script = _make_fake_resident_worker_script(tmp_path / "fake_worker.py")
    queue_active = {"value": True}

    client = pwc.PholdGpuWorkerClient(
        idle_timeout_sec=0.35,
        keepalive_interval_sec=0.1,
    )
    client.set_keepalive_predicate(lambda: queue_active["value"])

    real_popen = subprocess.Popen

    def _mock_popen(cmd, **kwargs):
        idle_arg = cmd[-1]
        return real_popen([sys.executable, "-u", str(fake_script), str(idle_arg)], **kwargs)

    monkeypatch.setattr(pwc.subprocess, "Popen", _mock_popen)
    monkeypatch.setattr(client, "_resolve_wsl_phold_python", lambda _distro: sys.executable)
    monkeypatch.setattr(pwc, "to_wsl_path", lambda p: str(p))
    monkeypatch.setattr(pwc, "acquire_gpu_owner", lambda _owner: None)

    try:
        ok1, _msg1, reused1 = client.predict(
            distro="Ubuntu",
            wsl_db="/db/phold",
            wsl_input_gbk="/tmp/a.gbk",
            wsl_pred_dir="/tmp/pred1",
            threads=4,
        )
        assert ok1 is True
        assert reused1 is False

        # 睡眠超过 0.35s 的 Worker 空闲超时阈值，验证队列活跃期间 ping 保活阻止了 Worker 退出
        time.sleep(0.65)
        assert client.is_alive() is True

        ok2, _msg2, reused2 = client.predict(
            distro="Ubuntu",
            wsl_db="/db/phold",
            wsl_input_gbk="/tmp/b.gbk",
            wsl_pred_dir="/tmp/pred2",
            threads=4,
        )
        assert ok2 is True
        assert reused2 is True

        # 队列不再活跃时，停止发送 ping，Worker 应在兜底空闲超时后自动退出释放显存
        queue_active["value"] = False
        deadline = time.monotonic() + 1.5
        while client.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert client.is_alive() is False
    finally:
        client.shutdown("test_cleanup")


def test_phold_worker_dead_process_logs_premature_exit_instead_of_config_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging
    import subprocess
    import sys
    import time

    from src.analysis.annotation.engines import phold_worker_client as pwc

    fake_script = _make_fake_resident_worker_script(tmp_path / "fake_worker_dead.py")
    client = pwc.PholdGpuWorkerClient(
        idle_timeout_sec=0.15,
        keepalive_interval_sec=0.05,
    )
    client.set_keepalive_predicate(lambda: False)

    real_popen = subprocess.Popen

    def _mock_popen(cmd, **kwargs):
        idle_arg = cmd[-1]
        return real_popen([sys.executable, "-u", str(fake_script), str(idle_arg)], **kwargs)

    monkeypatch.setattr(pwc.subprocess, "Popen", _mock_popen)
    monkeypatch.setattr(client, "_resolve_wsl_phold_python", lambda _distro: sys.executable)
    monkeypatch.setattr(pwc, "to_wsl_path", lambda p: str(p))
    monkeypatch.setattr(pwc, "acquire_gpu_owner", lambda _owner: None)

    try:
        ok1, _, reused1 = client.predict(
            distro="Ubuntu",
            wsl_db="/db/phold",
            wsl_input_gbk="/tmp/a.gbk",
            wsl_pred_dir="/tmp/pred1",
            threads=4,
        )
        assert ok1 is True and reused1 is False

        # 等待短超时触发 Worker 自然退出
        deadline = time.monotonic() + 1.2
        while client.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert client.is_alive() is False

        caplog.clear()
        with caplog.at_level(logging.INFO, logger="analysis.annotation.engines.phold_worker"):
            ok2, _, reused2 = client.predict(
                distro="Ubuntu",
                wsl_db="/db/phold",
                wsl_input_gbk="/tmp/b.gbk",
                wsl_pred_dir="/tmp/pred2",
                threads=4,
            )

        assert ok2 is True and reused2 is False
        logs_text = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "提前退出" in logs_text
        assert "restart_for_config" not in logs_text
    finally:
        client.shutdown("test_cleanup")
