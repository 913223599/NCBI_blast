# -*- coding: utf-8 -*-
"""NGCS 组装阶段遥测解析与防误命中 Banner 回归测试。"""

from __future__ import annotations

from src.assembly.steps.assembler import AssemblerStep, _match_ngcs_progress


def test_short_read_banner_lines_do_not_jump_progress() -> None:
    banner_lines = [
        "  Assembly Mode  : ISOLATE",
        "  CPU Allocation : 16 threads",
        "  K-mer Tiers    : 21,31,55,77,99,119",
        "  QC Preprocess  : Enabled (fastp)",
        "  Error Correct  : Enabled (SPAdes BayesHammer)",
        "  Purge Identity : 0.92 | Min Contig: 500 bp",
        "[NGCS QC] Input PE 1: F:/NGCS_Work/tasks/a/input_r1.fq.gz",
    ]
    for line in banner_lines:
        assert _match_ngcs_progress(line, is_hybrid=False, is_long_read=False) is None


def test_short_read_native_stages_progress_monotonically() -> None:
    lines = [
        "[Phase 00a] Executing Fastp Quality Control & Adapter Trimming...",
        "[Phase 00a] Fastp QC completed.",
        "[Phase 00b] Dispatching to Native C++20 v2 Compact Bidirected Unitig Engine...",
        "[Stage] Loading reads into memory pool...",
        "[Stage] K-mer tier 1/6 (k=21) start...",
        "[Stage] K-mer tier 3/6 (k=55) done: unitigs=120 circular=0 time=4.2s",
        "[Stage] K-mer tier 6/6 (k=119) start...",
        "[Stage] Read path mapping (ReadPathStore) start...",
        "[Stage] Dead-end local gap bridging...",
        "[Stage] Multi-bubble haplotype phasing...",
        "[Stage] Repeat resolution (ExSpander)...",
        "[Stage] Circularization & cross-tier rescue...",
        "[Phase 03] Purged 5 short noise fragments (<500 bp). Retained 30 core unitigs/scaffolds.",
        "  [NGCS SR NATIVE V2 SUCCESS] Total Time: 120.0 s | Contigs: 30",
    ]
    pcts = []
    for line in lines:
        matched = _match_ngcs_progress(line, is_hybrid=False, is_long_read=False)
        assert matched is not None, f"未匹配到阶段行: {line}"
        pcts.append(matched[0])
    assert pcts == sorted(pcts)
    assert pcts[0] == 5
    assert pcts[1] == 15
    assert 20 <= pcts[4] < pcts[6] <= 64
    assert pcts[-1] == 98


def test_progress_handler_deduplicates_non_advancing_updates() -> None:
    from pathlib import Path
    from src.assembly.core.base import PipelineContext

    ctx = PipelineContext("T_SYNC", Path("."), {})
    step = AssemblerStep(ctx)
    progress_events = []
    log_events = []
    step.on_progress = lambda p, d: progress_events.append((p, d))
    step.on_log = lambda line: log_events.append(line)

    handler = step._make_progress_handler(
        initial_progress=5.0,
        is_hybrid=False,
        is_long_read=False,
    )
    handler("[Phase 00a] Executing Fastp Quality Control & Adapter Trimming...")
    handler("[NGCS QC] Starting Fastp Quality Control (Threads: 16)...")
    handler("[Phase 00a] Fastp QC completed.")
    handler("[Phase 00a] Fastp QC completed.")
    handler("[Stage] K-mer tier 1/6 (k=21) start...")

    assert len(log_events) == 5
    # 重复或未前进的同文案更新不应重复派发
    assert progress_events[0][0] == 5.0
    assert any(p == 15 for p, _ in progress_events)
    assert progress_events[-1][0] > 15
    assert sum(1 for p, _ in progress_events if p == 15) == 1


def test_find_wsl_or_native_bin_uses_replace_errors_and_no_window(monkeypatch) -> None:
    import subprocess
    from src.assembly.phage import postprocess

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="/usr/bin/hmmsearch\n", stderr="")

    monkeypatch.setattr(postprocess.shutil, "which", lambda _name: None)
    monkeypatch.setattr(postprocess.os, "name", "nt")
    monkeypatch.setattr(postprocess.subprocess, "run", fake_run)

    res = postprocess._find_wsl_or_native_bin("hmmsearch")
    assert res == "wsl:/usr/bin/hmmsearch"
    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"
    assert "creationflags" in captured


def test_assembler_step_does_not_emit_100_before_manager_finalizes() -> None:
    """AssemblerStep 收尾时进度不得直接报 100/'组装完成'，应留给 manager 落库终态后广播。"""
    import inspect
    from src.assembly.steps.assembler import AssemblerStep as StepCls

    src = inspect.getsource(StepCls.execute)
    assert 'on_progress(100, "组装完成")' not in src


def test_persistent_queue_snapshot_excludes_terminal_current_task(monkeypatch) -> None:
    """当 DB 已将 current_task_id 标记为终态时，队列快照不得再以 running 态对外暴露。"""
    from src.backend.utils import persistent_queue as pq_mod

    q = pq_mod.PersistentAssemblyQueue()
    prev_current = q._current_task_id
    prev_queue = list(q._queue or [])
    try:
        q._current_task_id = "ASM_DONE_1"
        if q._queue is not None:
            q._queue.clear()
        monkeypatch.setattr(pq_mod.assembly_db, "get_incomplete_tasks", lambda: [])
        monkeypatch.setattr(
            pq_mod.assembly_db,
            "get_task",
            lambda tid: {"id": tid, "name": "1_asm", "status": "completed", "progress": 100.0, "last_step": "COMPLETED"},
        )
        snap = q.get_queue_snapshot()
        assert snap["running_task"] is None
        assert snap["running_tasks"] == []
        assert snap["current_task_id"] is None
    finally:
        q._current_task_id = prev_current
        if q._queue is not None:
            q._queue[:] = prev_queue

