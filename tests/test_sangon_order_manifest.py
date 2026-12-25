# -*- coding: utf-8 -*-
"""
生工 16S 订单样本明细清单 (.sangon_order_manifest.json) 与本地序号缺口推断测试。
"""
import json
import tempfile
from pathlib import Path

import pytest

from src.backend.services.other_tools.sangon_order_inspector import inspect_sangon_order_dir
from src.backend.services.other_tools.sangon_order_manifest import (
    infer_missing_sample_nos,
    load_order_manifest,
    parse_order_sample_rows,
    save_order_manifest,
)

pytestmark = pytest.mark.offline


def test_infer_missing_sample_nos_from_ab1_and_fasta():
    """基于本地文件名序号推断 1..max 缺口，不伪造末尾失败样本。"""
    sample_names = [
        "31426110500251_-3.1.ab1",
        "31426110500257_-9.1.ab1",
        "31426110500258_-10.1.ab1",
    ]
    res = infer_missing_sample_nos(sample_names)
    assert res["present_count"] == 3
    assert res["max_no"] == 10
    assert res["missing_sample_nos"] == ["-1", "-2", "-4", "-5", "-6", "-7", "-8"]

    # 完整连号时无缺口
    full = infer_missing_sample_nos(
        ["31426110500259_-1.1.fasta", "31426110500260_-2.1.fasta", "31426110500261_-3.1.fasta"]
    )
    assert full["missing_sample_nos"] == []
    assert full["max_no"] == 3

    # 无可识别序号时安全返回空
    empty = infer_missing_sample_nos(["unnumbered_sample.fasta"])
    assert empty["missing_sample_nos"] == []
    assert empty["max_no"] == 0


def test_parse_order_sample_rows_classifies_statuses():
    """按表格行文本与禁用态准确归类成功、失败、处理中状态。"""
    raw_rows = [
        {"cells": ["1", "31426110500249", "0105G-1", "测序失败", "无信号"], "disabled": True, "checked": False},
        {"cells": ["2", "31426110500250", "0105G-2", "反应中止", "套峰严重"], "disabled": True, "checked": False},
        {"cells": ["3", "31426110500251", "0105G-3", "已完成", ""], "disabled": False, "checked": True},
        {"cells": ["4", "31426110500252", "0105G-4", "重测中", ""], "disabled": True, "checked": False},
        {"cells": ["5", "31426110500253", "0105G-5", "已上传结果", ""], "disabled": False, "checked": False},
    ]
    manifest = parse_order_sample_rows("2140619871", raw_rows)
    assert manifest["source"] == "order_page"
    assert manifest["submitted_total"] == 5
    assert manifest["succeeded_count"] == 2
    assert manifest["failed_count"] == 2
    assert manifest["pending_count"] == 1
    assert [s["sample_no"] for s in manifest["samples"] if s["status"] == "failed"] == ["-1", "-2"]
    assert manifest["samples"][0]["reason"] == "无信号"
    assert manifest["samples"][1]["status_text"] == "反应中止"
    assert manifest["samples"][2]["sample_no"] == "-3"
    assert manifest["samples"][2]["status"] == "succeeded"


def test_inspect_order_prefers_manifest_over_inferred_gap():
    """已同步真实清单时优先展示真实失败数（含末尾失败）；未同步时回退疑似缺号。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        order_dir = root / "20261106_2140619871"
        raw_dir = order_dir / "原始数据"
        res_dir = order_dir / "BLAST结果"
        raw_dir.mkdir(parents=True)
        res_dir.mkdir(parents=True)

        # 本地仅取回 -1 与 -3
        (raw_dir / "31426110500251_-1.1.ab1").write_bytes(b"ABIF")
        (raw_dir / "31426110500251_-1.1.fasta").write_text(">1\nATGC\n", encoding="utf-8")
        (raw_dir / "31426110500253_-3.1.ab1").write_bytes(b"ABIF")
        (raw_dir / "31426110500253_-3.1.fasta").write_text(">1\nGGCC\n", encoding="utf-8")
        (res_dir / "16S鉴定结果.csv").write_text(
            "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),"
            "原始鉴定概率分布(拉丁文),分类/菌株信息,基因/序列库,相似度 (Identity),E值,访问号,详细标题\n"
            ",-1,维氏气单胞菌,-,Aeromonas veronii,-,,,99.9%,0.0,NR_1,t\n"
            ",-3,大肠埃希菌,-,Escherichia coli,-,,,99.8%,0.0,NR_2,t\n",
            encoding="utf-8-sig",
        )

        # 1. 未同步 manifest 时：基于本地序号推断缺号 -2（不虚构末尾失败）
        info_inferred = inspect_sangon_order_dir(order_dir, project_root=root)
        assert info_inferred["total_samples"] == 2
        assert info_inferred["sample_manifest_source"] == "inferred_gap"
        assert info_inferred["submitted_total"] == 0
        assert info_inferred["failed_count"] == 0
        assert info_inferred["missing_count"] == 1
        assert info_inferred["missing_sample_nos"] == ["-2"]
        assert info_inferred["expected_sample_span"] == 3

        # 2. 保存真实 manifest（含末尾失败样本 -4）后：应优先采用 order_page 来源
        manifest = parse_order_sample_rows(
            "2140619871",
            [
                {"cells": ["1", "31426110500251", "-1", "已完成", ""], "disabled": False},
                {"cells": ["2", "31426110500252", "-2", "测序失败", "峰图杂"], "disabled": True},
                {"cells": ["3", "31426110500253", "-3", "已完成", ""], "disabled": False},
                {"cells": ["4", "31426110500254", "-4", "测序失败", "无信号"], "disabled": True},
            ],
        )
        saved_path = save_order_manifest(order_dir, manifest)
        assert saved_path.exists()
        reloaded = load_order_manifest(order_dir)
        assert reloaded is not None
        assert reloaded["submitted_total"] == 4

        info_synced = inspect_sangon_order_dir(order_dir, project_root=root)
        assert info_synced["total_samples"] == 2
        assert info_synced["sample_manifest_source"] == "order_page"
        assert info_synced["submitted_total"] == 4
        assert info_synced["succeeded_count"] == 2
        assert info_synced["failed_count"] == 2
        assert info_synced["missing_count"] == 0
        assert [x["sample_no"] for x in info_synced["failed_samples"]] == ["-2", "-4"]
        assert info_synced["failed_samples"][1]["reason"] == "无信号"

        # 损坏 manifest 时安全降级回本地推断
        saved_path.write_text("{broken json", encoding="utf-8")
        info_corrupt = inspect_sangon_order_dir(order_dir, project_root=root)
        assert info_corrupt["sample_manifest_source"] == "inferred_gap"
        assert info_corrupt["missing_sample_nos"] == ["-2"]
        assert json.loads(json.dumps(info_corrupt))["missing_count"] == 1


def test_extract_and_sync_manifest_route(monkeypatch):
    """验证页面行提取函数、会话级同步与 /sangon_16s/sync_manifests 路由契约。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import src.backend.routes.other_tools as ot_routes
    import src.backend.routes.other_tools_modules.sangon_16s_routes as sangon_routes
    from src.backend.services.other_tools.sangon_downloader import (
        collect_manifest_sync_targets,
        extract_order_sample_manifest_from_page,
        sync_sangon_order_manifests,
    )
    from src.backend.services.other_tools.sangon_mail_scanner import SangonMailIndex

    class _FakePage:
        def evaluate(self, _script):
            return [
                {"cells": ["1", "31426110500249", "0105G-1", "测序失败", "无信号"], "disabled": True, "checked": False},
                {"cells": ["2", "31426110500250", "0105G-2", "已完成", ""], "disabled": False, "checked": True},
            ]

    extracted = extract_order_sample_manifest_from_page(_FakePage(), "2140619871")
    assert extracted is not None
    assert extracted["submitted_total"] == 2
    assert extracted["failed_count"] == 1
    assert extracted["succeeded_count"] == 1

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "sangon"
        order_dir = root / "20261106_2140619871"
        (order_dir / "原始压缩包").mkdir(parents=True)
        idx = SangonMailIndex(root)
        idx.record(
            order_no="2140619871",
            message_id="",
            dir_name=order_dir.name,
            subject="测序结果",
            date_text="",
            cx_order_id="CX123",
            download_url="http://store.sangon.com/cxOrderDetail?cxOrderDetail.cxOrderID=CX123",
        )
        idx.save()

        targets = collect_manifest_sync_targets(root, ignored_orders=[])
        assert len(targets) == 1
        assert targets[0]["order_no"] == "2140619871"

        class _FakeSession:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def fetch_order_manifest(self, target, log_cb=None):
                save_order_manifest(Path(target["order_path"]), extracted)
                return {
                    "order_no": target["order_no"],
                    "dir_name": target["dir_name"],
                    "status": "synced",
                    "submitted_total": 2,
                    "succeeded_count": 1,
                    "failed_count": 1,
                    "pending_count": 0,
                    "message": "ok",
                }

        sync_res = sync_sangon_order_manifests(
            targets,
            account="tester",
            password="secret",
            session_factory=_FakeSession,
        )
        assert sync_res["synced_count"] == 1
        assert load_order_manifest(order_dir) is not None

        # 验证路由在无账号时返回 400、有账号时启动后台任务
        app = FastAPI()
        app.include_router(ot_routes.router)
        client = TestClient(app)

        monkeypatch.setattr(sangon_routes, "resolve_sangon_credentials", lambda: ("", ""))
        r_no_auth = client.post(
            "/other_tools/sangon_16s/sync_manifests",
            json={"sangon_root": str(root), "order_names": [order_dir.name]},
        )
        assert r_no_auth.status_code == 400

        monkeypatch.setattr(sangon_routes, "resolve_sangon_credentials", lambda: ("tester", "secret"))
        monkeypatch.setattr(sangon_routes, "run_sangon_sync_manifests_bg", lambda *a, **kw: None)
        r_ok = client.post(
            "/other_tools/sangon_16s/sync_manifests",
            json={"sangon_root": str(root), "order_names": [order_dir.name]},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "started"
        # 复位全局 running 状态防止影响后续测试
        with ot_routes._sangon_pipeline_lock:
            ot_routes._sangon_pipeline_state["running"] = False


def test_force_redownload_replaces_existing_zip_and_reextracts():
    """验证缺号订单重走流程时：忽略旧 zip 跳过逻辑、不认领旧 Downloads 包、并重新解压新包。"""
    import zipfile

    from src.backend.services.other_tools.sangon_downloader import (
        _collect_pending_download_targets,
        download_sangon_orders,
    )
    from src.backend.services.other_tools.sangon_mail_scanner import SangonMailIndex
    from src.backend.services.other_tools.sangon_pipeline_runner import _prepare_order_fastas

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "sangon"
        dl = Path(tmp) / "downloads"
        dl.mkdir(parents=True)
        order_dir = root / "20261106_2140619871"
        zip_dir = order_dir / "原始压缩包"
        raw_dir = order_dir / "原始数据"
        zip_dir.mkdir(parents=True)
        raw_dir.mkdir(parents=True)

        # 旧压缩包与旧解压文件
        old_zip = zip_dir / "old_2140619871_测序结果.zip"
        with zipfile.ZipFile(old_zip, "w") as zf:
            zf.writestr("31426110500251_-3.1.fasta", ">1\nAAAA\n")
        (raw_dir / "31426110500251_-3.1.fasta").write_text(">1\nAAAA\n", encoding="utf-8")

        # Downloads 中也放一份同名/同订单旧包，force_redownload 时不得认领
        stale_dl_zip = dl / "stale_2140619871_测序结果.zip"
        with zipfile.ZipFile(stale_dl_zip, "w") as zf:
            zf.writestr("31426110500251_-3.1.fasta", ">1\nCCCC\n")

        idx = SangonMailIndex(root)
        idx.record(
            order_no="2140619871",
            message_id="",
            dir_name=order_dir.name,
            subject="测序结果",
            date_text="",
            cx_order_id="CX123",
            download_url="http://store.sangon.com/cxOrderDetail?cxOrderDetail.cxOrderID=CX123",
        )
        idx.save()

        # 默认模式：已有 zip 会被跳过
        col_normal = _collect_pending_download_targets(root, order_names=[order_dir.name], ignored_orders=[])
        assert col_normal["targets"] == []
        assert col_normal["skipped"][0]["status"] == "skipped_existing"

        # 强制重下模式：进入目标列表
        col_force = _collect_pending_download_targets(
            root, order_names=[order_dir.name], ignored_orders=[], force_redownload=True
        )
        assert len(col_force["targets"]) == 1

        class _FakeRedownloadSession:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def download_order(self, order_meta, *, auto_confirm_fee=True, log_cb=None, force_redownload=False):
                assert force_redownload is True
                new_zip = Path(order_meta["order_path"]) / "原始压缩包" / "new_2140619871_测序结果.zip"
                with zipfile.ZipFile(new_zip, "w") as zf:
                    zf.writestr("31426110500251_-3.1.fasta", ">1\nTTTT\n")
                    zf.writestr("31426110500252_-4.1.fasta", ">1\nGGGG\n")
                # 模拟替换掉旧包
                for ez in list(zip_dir.glob("*.zip")):
                    if ez != new_zip:
                        ez.unlink()
                return {
                    "order_no": order_meta["order_no"],
                    "dir_name": order_meta["dir_name"],
                    "status": "downloaded",
                    "zip_name": new_zip.name,
                    "dest_path": str(new_zip),
                    "message": "ok",
                }

        res = download_sangon_orders(
            root,
            dl,
            order_names=[order_dir.name],
            account="tester",
            password="secret",
            ignored_orders=[],
            force_redownload=True,
            session_factory=_FakeRedownloadSession,
        )
        assert res["claimed_count"] == 0
        assert res["downloaded_count"] == 1
        assert res["processed_dir_names"] == [order_dir.name]

        # 验证 _prepare_order_fastas 在 force_reextract=True 时清空旧文件并解压出新包的 2 条序列
        class _DummyOt:
            @staticmethod
            def _append_sangon_log(msg, level="info"):
                pass

            @staticmethod
            def _sangon_downloads_or_default(d):
                return Path(d) if d else dl

        fastas, _ = _prepare_order_fastas(
            _DummyOt(), root, order_dir, str(dl), force_reextract=True
        )
        assert [p.name for p in fastas] == [
            "31426110500251_-3.1.fasta",
            "31426110500252_-4.1.fasta",
        ]
        assert fastas[0].read_text(encoding="utf-8").strip().endswith("TTTT")
