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


def test_manifest_original_codes_persist_and_survive_resync():
    """验证失败样本原编号可持久化到 manifest，并在重新同步明细与调用接口时保留。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import src.backend.routes.other_tools as ot_routes
    from src.backend.services.other_tools.sangon_order_manifest import (
        load_manifest_original_codes,
        merge_manifest_original_codes,
        summarize_order_sample_manifest,
        update_manifest_original_codes,
    )

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "sangon"
        order_dir = root / "20261224_2140641796"
        res_dir = order_dir / "BLAST结果"
        res_dir.mkdir(parents=True)
        (res_dir / "16S鉴定结果.csv").write_text(
            "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),"
            "原始鉴定概率分布(拉丁文),分类/菌株信息,基因/序列库,相似度 (Identity),E值,访问号,详细标题\n"
            ",-1,维氏气单胞菌,-,Aeromonas veronii,-,,,99.9%,0.0,NR_1,t\n",
            encoding="utf-8-sig",
        )
        manifest = parse_order_sample_rows(
            "2140641796",
            [
                {"cells": ["1", "31426110500251", "-1", "已完成", ""], "disabled": False},
                {"cells": ["2", "31426110500255", "-5", "测序失败 浓度低", ""], "disabled": True},
            ],
        )
        save_order_manifest(order_dir, manifest)

        updated = update_manifest_original_codes(order_dir, {"-1": "A001", "-5": "A005"})
        assert updated == 2
        assert load_manifest_original_codes(order_dir) == {"-1": "A001", "-5": "A005"}

        summary = summarize_order_sample_manifest(
            order_dir, retrieved_identifiers=["-1"], fallback_succeeded_count=1
        )
        assert summary["failed_samples"][0]["sample_no"] == "-5"
        assert summary["failed_samples"][0]["original_code"] == "A005"

        # 模拟重新同步明细时保留既有原编号
        fresh_manifest = parse_order_sample_rows(
            "2140641796",
            [
                {"cells": ["1", "31426110500251", "-1", "已完成", ""], "disabled": False},
                {"cells": ["2", "31426110500255", "-5", "测序失败 浓度低", ""], "disabled": True},
            ],
        )
        merged = merge_manifest_original_codes(fresh_manifest, load_manifest_original_codes(order_dir))
        assert [s.get("original_code") for s in merged["samples"]] == ["A001", "A005"]

        # 验证 POST /original_codes 与 GET /results 同时覆盖 CSV 与失败样本
        app = FastAPI()
        app.include_router(ot_routes.router)
        client = TestClient(app)
        r_save = client.post(
            f"/other_tools/sangon_16s/order/{order_dir.name}/original_codes",
            json={"sangon_root": str(root), "original_codes": {"-1": "B001", "-5": "B005"}},
        )
        assert r_save.status_code == 200
        assert r_save.json()["updated_count"] == 2

        r_res = client.get(
            f"/other_tools/sangon_16s/order/{order_dir.name}/results",
            params={"sangon_root": str(root)},
        )
        assert r_res.status_code == 200
        data = r_res.json()
        assert data["rows"][0]["原始编号"] == "B001"
        assert data["sample_manifest_source"] == "order_page"
        assert data["failed_samples"][0]["sample_no"] == "-5"
        assert data["failed_samples"][0]["original_code"] == "B005"


def test_export_and_merge_csv_include_failed_rows_without_skewing_stats():
    """验证自动化导出 CSV 与补齐合并均写入失败行（按序且保留原编号），且不污染命中统计。"""
    import csv

    from src.backend.services.other_tools.mail_composer import build_sangon_result_draft
    from src.backend.services.other_tools.sangon_order_inspector import (
        export_sangon_order_csv,
        merge_manifest_failed_rows_into_csv,
    )
    from src.mail_download.config import MailConfig

    with tempfile.TemporaryDirectory() as tmp:
        fake_root = Path(tmp)
        order_dir = fake_root / "20261224_2140641796"
        out_dir = order_dir / "BLAST结果"
        task_id = f"{order_dir.name}_16s"
        reports_dir = fake_root / "results" / "blast" / task_id / "reports"
        reports_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)

        # 构造 2 条 BLAST 报告：-1 命中、-6 未命中
        csv_header = (
            "Query,Title,Accession,E-value,Identity,Align_Len,Mismatch,Gap,BitScore,"
            "Species,Genus,Strain,Gene_Source,Seq_Type\n"
        )
        (reports_dir / "31426110500251_-1_1.csv").write_text(
            csv_header
            + "1,Aeromonas veronii 16S,NR_118947.1,0.0,99.9,1400,1,0,2500,"
            "Aeromonas veronii,Aeromonas,strain ATCC,16S,rRNA\n",
            encoding="utf-8-sig",
        )
        (reports_dir / "31426110500256_-6_1.csv").write_text(csv_header, encoding="utf-8-sig")

        # 同步真实 manifest：含失败样本 -5（带原编号）与处理中样本 -9
        manifest = parse_order_sample_rows(
            "2140641796",
            [
                {"cells": ["1", "31426110500251", "-1", "已完成", ""], "disabled": False},
                {"cells": ["2", "31426110500255", "-5", "测序失败 浓度低", ""], "disabled": True},
                {"cells": ["3", "31426110500256", "-6", "已完成", ""], "disabled": False},
                {"cells": ["4", "31426110500259", "-9", "重测中", ""], "disabled": True},
            ],
        )
        manifest["samples"][1]["original_code"] = "S005"
        save_order_manifest(order_dir, manifest)

        # 1. 自动导出 16S鉴定结果.csv
        stats = export_sangon_order_csv(
            task_id,
            out_dir,
            project_root=fake_root,
            translator_factory=lambda: type(
                "T",
                (),
                {"translate_batch": lambda self, sp, category="species": {s: "维氏气单胞菌" for s in sp}},
            )(),
        )
        assert stats["total"] == 2
        assert stats["with_hits"] == 1
        assert stats["no_hits"] == 1

        csv_path = out_dir / "16S鉴定结果.csv"
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        assert [r["查询序列"] for r in rows] == ["-1", "-5", "-6", "-9"]
        assert rows[1]["原始编号"] == "S005"
        assert rows[1]["原始鉴定物种(拉丁文)"] == "测序失败"
        assert "浓度低" in rows[1]["鉴定物种(中文翻译)"]
        assert rows[3]["原始鉴定物种(拉丁文)"] == "处理中"

        # 2. inspect_sangon_order_dir 与邮件草稿均不把失败/处理中行误算为命中
        inspected = inspect_sangon_order_dir(order_dir, project_root=fake_root)
        assert inspected["total_samples"] == 2
        assert inspected["with_hits"] == 1
        assert inspected["no_hits"] == 1

        draft = build_sangon_result_draft(order_dir.name, csv_path, MailConfig(account="u@qq.com"))
        assert draft["total_samples"] == 2
        assert draft["with_hits"] == 1
        assert draft["no_hits"] == 1
        assert "生工测序失败/处理中：2" in draft["body"]

        # 3. 历史 CSV 缺失失败行时，merge_manifest_failed_rows_into_csv 自动补齐并保持既有原编号
        csv_path.write_text(
            "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),"
            "原始鉴定概率分布(拉丁文),分类/菌株信息,基因/序列库,相似度 (Identity),E值,访问号,详细标题\n"
            "S001,-1,维氏气单胞菌,-,Aeromonas veronii,-,,,99.9%,0.0,NR_1,t\n"
            "S006,-6,,-,未找到匹配项 (No Hits),-,,,0.0%,-,-,\n",
            encoding="utf-8-sig",
        )
        added = merge_manifest_failed_rows_into_csv(csv_path, order_dir)
        assert added == 2
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            merged_rows = list(csv.DictReader(f))
        assert [r["查询序列"] for r in merged_rows] == ["-1", "-5", "-6", "-9"]
        assert merged_rows[0]["原始编号"] == "S001"
        assert merged_rows[1]["原始编号"] == "S005"
        assert merged_rows[2]["原始编号"] == "S006"


def test_backfill_order_links_and_sync_selected_orders_beyond_20(monkeypatch):
    """验证勾选超 20 条/缺链接订单不被静默丢弃，且同步前自动从邮箱全量回填订单链接。"""
    from email.message import EmailMessage

    import src.backend.services.other_tools.sangon_pipeline_runner as runner
    from src.backend.services.other_tools.sangon_downloader import (
        collect_manifest_sync_targets,
        sync_sangon_order_manifests,
    )
    from src.backend.services.other_tools.sangon_mail_scanner import (
        SangonMailIndex,
        backfill_sangon_order_links,
    )
    from src.mail_download.config import MailConfig

    def _make_raw_mail(order_no: str, cx_id: str) -> bytes:
        msg = EmailMessage()
        msg["From"] = "info1@sangon.com"
        msg["Subject"] = f"测序结果通知 {order_no}"
        msg["Date"] = "Mon, 29 Dec 2026 10:00:00 +0800"
        msg["Message-ID"] = f"<{order_no}@sangon.com>"
        msg.set_content(
            f'<a href="http://store.sangon.com/cxOrderDetail?cxOrderDetail.cxOrderID={cx_id}">dl</a>',
            subtype="html",
        )
        return msg.as_bytes()

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "sangon"
        root.mkdir(parents=True)
        idx = SangonMailIndex(root)
        all_dirs: list[str] = []
        all_mails: dict[str, bytes] = {}
        for i in range(1, 26):
            ono = f"21406000{i:02d}"
            dname = f"20261201_{ono}"
            (root / dname).mkdir()
            all_dirs.append(dname)
            if i <= 20:
                idx.record(
                    order_no=ono,
                    message_id=f"<{ono}@sangon.com>",
                    dir_name=dname,
                    subject=f"测序结果通知 {ono}",
                    date_text="",
                    cx_order_id=f"CX{i:02d}",
                    download_url=f"http://store.sangon.com/cxOrderDetail?cxOrderDetail.cxOrderID=CX{i:02d}",
                )
            elif i <= 24:
                # 21..24 在邮箱中存在，但本地索引缺失链接
                all_mails[str(i)] = _make_raw_mail(ono, f"CX{i:02d}")
            # 第 25 个在邮箱中也找不到，应明确记入 skipped_count
        idx.save()

        # 1. collect_manifest_sync_targets(include_missing_url=True) 按传入顺序完整保留 21..25
        selected = all_dirs[20:]
        targets = collect_manifest_sync_targets(
            root,
            order_names=selected,
            ignored_orders=[],
            include_missing_url=True,
        )
        assert [t["dir_name"] for t in targets] == selected
        assert all(not t["download_url"] for t in targets)

        # 2. backfill_sangon_order_links 全量扫描邮件头并定向补齐 21..24，持久化到索引
        class _FakeImap:
            def select(self, _box="INBOX"):
                return ("OK", [b"1"])

            def search(self, _charset, *_criteria):
                return ("OK", [" ".join(all_mails.keys()).encode("ascii")])

            def fetch(self, msg_set, spec):
                s = msg_set.decode() if isinstance(msg_set, bytes) else str(msg_set)
                spec_str = spec.decode() if isinstance(spec, bytes) else str(spec)
                ids: list[str] = []
                for token in s.replace(",", " ").split():
                    if ":" in token:
                        a, b = token.split(":")
                        ids.extend(str(n) for n in range(int(a), int(b) + 1))
                    elif token.isdigit():
                        ids.append(token)
                items = []
                for k in ids:
                    if k not in all_mails:
                        continue
                    raw = all_mails[k]
                    if "HEADER.FIELDS" in spec_str:
                        msg_obj = __import__("email").message_from_bytes(raw)
                        hdr = (
                            f"From: {msg_obj.get('From', '')}\r\n"
                            f"Subject: {msg_obj.get('Subject', '')}\r\n"
                            f"Date: {msg_obj.get('Date', '')}\r\n"
                            f"Message-ID: {msg_obj.get('Message-ID', '')}\r\n\r\n"
                        ).encode("utf-8")
                        items.append((f"{k} (UID {k})".encode("ascii"), hdr))
                    else:
                        items.append((f"{k} (UID {k})".encode("ascii"), raw))
                return ("OK", items)

            def logout(self):
                return ("OK", [b"bye"])

        cfg = MailConfig(account="u@qq.com", auth_code_env="TEST_BACKFILL_AUTH")
        monkeypatch.setenv("TEST_BACKFILL_AUTH", "dummy-auth")
        filled = backfill_sangon_order_links(
            root,
            cfg,
            [t["order_no"] for t in targets],
            conn_factory=_FakeImap,
        )
        assert set(filled.keys()) == {"2140600021", "2140600022", "2140600023", "2140600024"}
        assert "2140600025" not in filled

        idx_reloaded = SangonMailIndex(root)
        assert idx_reloaded.get_order("2140600023")["cx_order_id"] == "CX23"

        # 3. run_sangon_sync_manifests_bg 自动回填并同步，25 明确计入 skipped_count，不静默丢弃
        synced_seen: list[str] = []

        class _FakeSession:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def fetch_order_manifest(self, target, log_cb=None):
                synced_seen.append(target["order_no"])
                return {
                    "order_no": target["order_no"],
                    "dir_name": target["dir_name"],
                    "status": "synced",
                    "submitted_total": 1,
                    "succeeded_count": 1,
                    "failed_count": 0,
                    "pending_count": 0,
                    "message": "ok",
                }

        # 重置 21..24 本地 targets 为无链接以验证 bg 内部自动回填
        fresh_targets = [
            {
                "order_no": t["order_no"],
                "dir_name": t["dir_name"],
                "order_path": t["order_path"],
                "cx_order_id": "",
                "download_url": "",
            }
            for t in targets
        ]
        # 验证 sync_sangon_order_manifests 直接跳过无链接目标且不空启浏览器
        no_url_only = sync_sangon_order_manifests(
            [fresh_targets[-1]],
            account="tester",
            password="secret",
            session_factory=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应启动浏览器")),
        )
        assert no_url_only["skipped_count"] == 1
        assert no_url_only["items"][0]["status"] == "skipped_no_url"

        logs: list[str] = []

        class _FakeOt:
            MAIL_CONFIG_PATH = root / "mail_config.json"
            PROJECT_ROOT = root
            CONFIG_JSON_PATH = root / "config.json"
            _sangon_pipeline_lock = __import__("threading").Lock()
            _sangon_pipeline_state = {
                "running": True,
                "current_order": None,
                "current_stage": "syncing_manifests",
                "progress": 0,
                "finished_at": None,
                "summary": {},
            }

            @staticmethod
            def load_config(*args, **kwargs):
                return cfg

            @staticmethod
            def inspect_headless_browser(**kwargs):
                return {"ready": True}

            @staticmethod
            def _append_sangon_log(msg, level="info"):
                logs.append(str(msg))

        monkeypatch.setattr(
            runner,
            "backfill_sangon_order_links",
            lambda r_dir, c, nos: filled,
        )
        monkeypatch.setattr(
            runner,
            "sync_sangon_order_manifests",
            lambda tgts, **kw: sync_sangon_order_manifests(tgts, session_factory=_FakeSession, **kw),
        )
        runner.run_sangon_sync_manifests_bg(
            _FakeOt(),
            fresh_targets,
            account="tester",
            password="secret",
            root_path=root,
        )
        assert synced_seen == ["2140600021", "2140600022", "2140600023", "2140600024"]
        assert _FakeOt._sangon_pipeline_state["summary"] == {
            "total": 5,
            "processed": 4,
            "skipped_missing": 1,
            "failed": 0,
        }

