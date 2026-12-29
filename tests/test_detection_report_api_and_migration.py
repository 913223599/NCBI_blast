# -*- coding: utf-8 -*-
"""检测报告模块：AI 三通道、生工联动与 API 路由离线单测。"""
from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.offline


def test_ai_probe_verify_and_extension_zip(tmp_path) -> None:
    from src.analysis.detection_report import ai_bridge as AB
    from src.analysis.detection_report import ai_probe as AP

    provider = {"id": "deepseek", "name": "DeepSeek", "url": "https://chat.deepseek.com/"}
    job = AP.make_probe(provider, "2026-12-29T10:00:00+08:00")
    assert job["id"].startswith("DRPT-") or job["id"].startswith("QCHI-")

    bad_reply = json.dumps(
        {"task_id": job["id"], "nonce": "wrong", "answer": job["probe_answer"], "ack": "通信回包"}
    )
    ok, msg, _ = AP.verify_reply(bad_reply, job)
    assert ok is False and "随机码" in msg

    good_reply = json.dumps(
        {"task_id": job["id"], "nonce": job["probe_nonce"], "answer": job["probe_answer"], "ack": "清池通信回包"}
    )
    ok, _, ev = AP.verify_reply(good_reply, job)
    assert ok is True and ev is not None

    bridge = AB.ReplyBridge(tmp_path / "ai_bridge.json")
    pair = bridge.pair()
    zip_bytes = bridge.build_extension_zip(api_port=9123, pairing_code=pair["pairing_code"])
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        service_js = zf.read("service.js").decode("utf-8")
        bootstrap_js = zf.read("bootstrap.js").decode("utf-8")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert "9123" in service_js
    assert pair["pairing_code"] in bootstrap_js
    assert any("9123" in hp for hp in manifest["host_permissions"])


def test_ai_llm_client_validates_url_and_parses_structured_reply() -> None:
    from src.analysis.detection_report import ai_llm_client as ALC

    with pytest.raises(ValueError):
        ALC.generate_knowledge_via_llm(
            prompt="hello",
            task_id="QCHI-" + "a" * 24,
            api_key="sk-test",
            model="gpt-4o-mini",
            base_url="file:///etc/passwd",
        )

    mock_json = {
        "schema_version": "QCHI-KNOWLEDGE-1.1",
        "task_id": "QCHI-" + "a" * 24,
        "interpretation": [
            {"topic": "重点检出解读", "text": "本批样本检出维氏气单胞菌相关序列。"},
            {"topic": "常见风险与影响", "text": ""},
            {"topic": "样本情况说明", "text": ""},
        ],
        "limitations": [
            {"topic": "16S 鉴定局限", "text": "16S rRNA序列比对提供候选鉴定线索。"},
            {"topic": "数量与对比说明", "text": ""},
            {"topic": "质控情况说明", "text": ""},
        ],
        "recommendations": [
            {"topic": "建议优先核查", "text": "建议复核候选菌株并核对质控记录。"},
            {"topic": "建议补充检查", "text": ""},
            {"topic": "结果参考提醒", "text": ""},
        ],
        "references": [],
    }
    with patch.object(ALC, "_call_openai_compatible", return_value=json.dumps(mock_json, ensure_ascii=False)):
        res = ALC.generate_knowledge_via_llm(
            prompt="test prompt",
            task_id=mock_json["task_id"],
            api_key="sk-test",
            model="deepseek-chat",
            base_url="https://api.deepseek.com/v1",
        )
    assert res["recognition"]["complete"] is True


def test_sangon_bridge_and_delete_last6_verification(tmp_path) -> None:
    from src.analysis.detection_report.project_store import ProjectStore
    from src.analysis.detection_report.sangon_bridge import import_from_sangon_order

    order_dir = tmp_path / "20261229_order1"
    order_dir.mkdir()
    csv_path = order_dir / "16S鉴定结果.csv"
    csv_path.write_text(
        "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),原始鉴定概率分布(拉丁文),分类/菌株信息,基因/序列库,相似度 (Identity),E值,访问号,详细标题\n"
        "2801-1,q1,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,Aeromonas veronii(100%),Aeromonas,16S,99.80%,0.00E+00,NR_118947.1,desc\n",
        encoding="utf-8-sig",
    )

    store = ProjectStore(tmp_path / "storage")
    project = import_from_sangon_order(order_dir, store=store)
    assert project["source_sangon_order"] == "20261229_order1"
    assert len(project["rows"]) == 1

    pid = project["project_id"]
    with pytest.raises(ValueError, match="末 6 位"):
        store.delete_project(pid, confirm_suffix="000000")
    store.delete_project(pid, confirm_suffix=pid[-6:])
    assert store.list_projects() == []


def test_sangon_bridge_reads_blast_subdir_and_sequencing_failed_rows(tmp_path) -> None:
    from src.analysis.detection_report.project_store import ProjectStore
    from src.analysis.detection_report.sangon_bridge import import_from_sangon_order

    order_dir = tmp_path / "20261224_2140642333"
    blast_dir = order_dir / "BLAST结果"
    blast_dir.mkdir(parents=True)
    csv_path = blast_dir / "16S鉴定结果.csv"
    rows = [
        "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),原始鉴定概率分布(拉丁文),分类/菌株信息,基因/序列库,相似度 (Identity),E值,访问号,详细标题",
        ",-1,地衣芽孢杆菌,地衣芽孢杆菌(100%),Bacillus licheniformis,Bacillus licheniformis(100%),Bacillus,16S,99.50%,0.00E+00,NR_1,t1",
        ",-2,皮特不动杆菌,皮特不动杆菌(100%),Acinetobacter pittii,Acinetobacter pittii(100%),Acinetobacter,16S,99.20%,0.00E+00,NR_2,t2",
        ",-3,粪肠球菌,粪肠球菌(100%),Enterococcus faecium,Enterococcus faecium(100%),Enterococcus,16S,99.10%,0.00E+00,NR_3,t3",
        ",-4,乳酸乳球菌,乳酸乳球菌(100%),Lactococcus lactis,Lactococcus lactis(100%),Lactococcus,16S,99.30%,0.00E+00,NR_4,t4",
        ",-5,测序失败 浓度低,-,测序失败,-,,,-,-,-,",
        ",-6,肺炎克雷伯菌,肺炎克雷伯菌(100%),Klebsiella pneumoniae,Klebsiella pneumoniae(100%),Klebsiella,16S,99.60%,0.00E+00,NR_6,t6",
        ",-7,测序失败 已测序2次，建议重新送样 重新反应,-,测序失败,-,,,-,-,-,",
        ",-8,测序失败 浓度低,-,测序失败,-,,,-,-,-,",
    ]
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8-sig")
    # 写入 .sangon_order_manifest.json 模拟生工页面已保存的原始编号映射
    (order_dir / ".sangon_order_manifest.json").write_text(
        json.dumps(
            {
                "samples": [
                    {"sample_no": "-1", "original_code": "YB-01"},
                    {"sample_no": "-8", "original_code": "质控"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    store = ProjectStore(tmp_path / "storage")
    project = import_from_sangon_order(order_dir, store=store)
    assert project["source_sangon_order"] == "20261224_2140642333"
    assert len(project["rows"]) == 8
    by_id = {r["id"]: r for r in project["rows"]}
    assert by_id["-1"]["original_code"] == "YB-01"
    assert by_id["-1"]["query"] == "-1"
    assert by_id["-2"]["original_code"] == ""
    assert by_id["-8"]["original_code"] == "质控"
    failed_rows = [r for r in project["rows"] if r["id"] in ("-5", "-7", "-8")]
    assert len(failed_rows) == 3
    for fr in failed_rows:
        assert fr["identity"] is None
        assert fr["flags"] == ["测序失败", "未匹配"]


def test_detection_report_routes_overview_and_demo(tmp_path) -> None:
    from src.backend.routes.other_tools_modules import detection_report_routes as routes

    with patch.object(routes, "get_storage_root", return_value=tmp_path):
        overview = asyncio.run(routes.get_overview())
        assert "projects" in overview
        assert "config" in overview
        demo = asyncio.run(routes.load_demo_project())
        assert demo["project"]["rows"]
        assert Path(tmp_path / "projects" / f"{demo['project']['project_id']}.json").is_file()


def test_llm_config_reads_biostation_config_manager_schema(tmp_path, monkeypatch) -> None:
    import sys
    import types

    from src.analysis.detection_report import ai_bridge as AB
    from src.analysis.detection_report import ai_llm_client as ALC
    from src.core import llm_config as LC

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "api_keys": {"dashscope": "sk-dashscope-from-cfg"},
                "advanced_settings": {"ai_model": "deepseek-v4-flash"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BIOSTATION_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    # 1. 读取 Bio-Station 标准 config.json 结构（api_keys.dashscope + advanced_settings.ai_model）
    resolved = LC.resolve_system_llm_config(config_path=cfg_path)
    assert resolved["api_key"] == "sk-dashscope-from-cfg"
    assert resolved["model"] == "deepseek-v4-flash"
    assert resolved["base_url"] == LC.DEFAULT_LLM_BASE_URL
    assert resolved["configured"] is True
    assert resolved["key_source"] == "api_keys.dashscope"

    # 2. 报告级配置可覆盖 model 与 base_url
    resolved_override = LC.resolve_system_llm_config(
        config_path=cfg_path,
        extra_cfg={"llm_model": "qwen-max", "llm_base_url": "https://api.example.com/v1"},
    )
    assert resolved_override["model"] == "qwen-max"
    assert resolved_override["base_url"] == "https://api.example.com/v1"

    # 3. 环境变量兜底
    empty_cfg = tmp_path / "empty_config.json"
    empty_cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-from-env")
    resolved_env = LC.resolve_system_llm_config(config_path=empty_cfg)
    assert resolved_env["api_key"] == "sk-from-env"
    assert resolved_env["key_source"] == "env.DASHSCOPE_API_KEY"

    # 4. get_llm_status 不得泄露 api_key
    with patch.object(LC, "read_main_config", return_value={"api_keys": {"dashscope": "sk-secret-value"}, "advanced_settings": {"ai_model": "qwen-plus"}}):
        status = ALC.get_llm_status()
    assert status["configured"] is True
    assert "api_key" not in status
    assert "sk-secret-value" not in json.dumps(status)

    # 5. strip_think_tags 与 ai_bridge.recognize 剥离推理模型思考段（含干扰花括号）
    raw_with_think = (
        '<think>先分析一下 {"noise": 1} 再输出</think>\n'
        + json.dumps(
            {
                "schema_version": "QCHI-KNOWLEDGE-1.1",
                "task_id": "QCHI-" + "b" * 24,
                "interpretation": [
                    {"topic": "重点检出解读", "text": "检出维氏气单胞菌相关序列。"},
                    {"topic": "常见风险与影响", "text": ""},
                    {"topic": "样本情况说明", "text": ""},
                ],
                "limitations": [
                    {"topic": "16S 鉴定局限", "text": "仅作候选线索。"},
                    {"topic": "数量与对比说明", "text": ""},
                    {"topic": "质控情况说明", "text": ""},
                ],
                "recommendations": [
                    {"topic": "建议优先核查", "text": "建议复核样本。"},
                    {"topic": "建议补充检查", "text": ""},
                    {"topic": "结果参考提醒", "text": ""},
                ],
                "references": [],
            },
            ensure_ascii=False,
        )
    )
    assert LC.strip_think_tags("<think>abc</think>hello") == "hello"
    rec = AB.recognize(raw_with_think, task_id="QCHI-" + "b" * 24)
    assert rec["complete"] is True
    assert "维氏气单胞菌" in rec["content"]["interpretation"]

    # 6. 错误格式化：401 / 欠费 / 404
    err_401 = LC.format_llm_http_error(401, '{"error":{"message":"Incorrect API key"}}', "qwen-plus")
    assert "API Key" in err_401
    err_arr = LC.format_llm_http_error(400, '{"error":{"message":"Arrearage overdue-payment"}}', "qwen-plus")
    assert "欠费" in err_arr
    err_404 = LC.format_llm_http_error(404, '{"error":{"message":"model_not_found"}}', "bad-model")
    assert "bad-model" in err_404

    # 7. 缺少 openai SDK 时走 httpx 兼容回退，且错误转为清晰中文 ValueError
    class _FakeResp:
        def __init__(self, status_code: int, text: str, data: dict) -> None:
            self.status_code = status_code
            self.text = text
            self._data = data

        def json(self) -> dict:
            return self._data

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, headers=None, json=None):
            return _FakeResp(401, '{"error":{"message":"invalid key"}}', {})

    fake_httpx = types.SimpleNamespace(
        Client=_FakeClient,
        TimeoutException=TimeoutError,
        HTTPError=OSError,
    )
    with patch.dict(sys.modules, {"openai": None, "httpx": fake_httpx}):
        with pytest.raises(ValueError, match="API Key"):
            ALC._call_openai_compatible("test", "sk-bad", "qwen-plus", "https://dashscope.aliyuncs.com/compatible-mode/v1")


def test_default_ai_channel_is_electron_window_and_extension_reads_detail(tmp_path, monkeypatch) -> None:
    from src.analysis.detection_report import paths as P

    monkeypatch.setenv("BIOSTATION_DATA_DIR", str(tmp_path))
    cfg = P.load_report_config()
    assert cfg["ai_channel"] == "electron_window"

    ext_bg = Path("src/resources/detection_report/browser_extension/background.js").read_text(encoding="utf-8")
    assert "j.detail||j.error" in ext_bg or "j.detail || j.error" in ext_bg
