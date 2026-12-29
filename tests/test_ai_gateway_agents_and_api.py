# -*- coding: utf-8 -*-
"""统一 AI 网关多智能体 DAG 编排、断点续跑与 FastAPI 路由离线单测。"""
from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.offline


def test_dag_validation_json_parse_and_resume(tmp_path: Path) -> None:
    from src.core.ai_gateway.orchestrator import GatewayConflictError, GatewayOrchestrator, parse_output
    from src.core.ai_gateway.providers import ProviderRegistry
    from src.core.ai_gateway.schemas import AgentSpec, ResumeSpec, RunSpec, StepSpec, TaskCreate
    from src.core.ai_gateway.store import GatewayStore

    assert parse_output('```json\n{"a": 1}\n```', "json") == {"a": 1}
    with pytest.raises(ValueError, match="NaN"):
        parse_output('{"a": NaN}', "json")
    with pytest.raises(ValueError, match="JSON 对象"):
        parse_output("[1, 2, 3]", "json")

    # 环检测与孤立节点
    with pytest.raises(ValueError, match="环"):
        RunSpec(
            objective="cycle",
            steps=[
                StepSpec(id="a", agent_id="ag", task="t", depends_on=["b"]),
                StepSpec(id="b", agent_id="ag", task="t", depends_on=["a"]),
            ],
            final_step="a",
        )
    with pytest.raises(ValueError, match="final_step"):
        RunSpec(
            objective="orphan",
            steps=[
                StepSpec(id="a", agent_id="ag", task="t"),
                StepSpec(id="b", agent_id="ag", task="t"),
            ],
            final_step="a",
        )

    store = GatewayStore(tmp_path / "dag.sqlite3")
    reg = ProviderRegistry()
    orch = GatewayOrchestrator(store, lambda **kw: TaskCreate(**kw), reg)

    orch.save_agent("drafter", AgentSpec(name="起草", provider="web_deepseek", instructions="写 JSON", output_format="json"))
    orch.save_agent("reviewer", AgentSpec(name="审校", provider="web_chatgpt", instructions="审校 JSON", output_format="json"))

    run = orch.create_run(
        RunSpec(
            objective="协同报告解读",
            context="样本数据",
            steps=[
                StepSpec(id="draft", agent_id="drafter", task="生成初稿"),
                StepSpec(id="review", agent_id="reviewer", task="复核修订", depends_on=["draft"]),
            ],
            final_step="review",
        )
    )
    orch.tick()

    # 第 1 步被领取并成功完成
    c1 = store.claim("web_deepseek", "w1")
    assert c1 is not None
    assert store.finish_lease(c1["id"], "w1", c1["claim_token"], "complete", '{"draft": "ok"}')
    orch.tick()

    # 第 2 步被领取但模拟崩溃（execution_uncertain）
    c2 = store.claim("web_chatgpt", "w2")
    assert c2 is not None
    store.recover()
    orch.tick()

    failed_run = orch.get_run(run["id"])
    assert failed_run["status"] == "failed"
    assert failed_run["recovery"]["requires_acknowledgement"] == ["review"]
    assert failed_run["recovery"]["completed_steps_preserved"] == ["draft"]

    # 未显式确认应抛出 uncertain_execution 冲突
    with pytest.raises(GatewayConflictError) as exc_info:
        orch.resume(run["id"], ResumeSpec(idempotency_key="r1", acknowledge_uncertain=False))
    assert isinstance(exc_info.value.detail, dict)
    assert exc_info.value.detail["code"] == "uncertain_execution"

    # 显式确认后续跑：保留 draft 检查点，仅重跑 review
    orch.resume(run["id"], ResumeSpec(idempotency_key="r1", acknowledge_uncertain=True))
    orch.tick()
    c2_retry = store.claim("web_chatgpt", "w2")
    assert c2_retry is not None
    assert store.finish_lease(c2_retry["id"], "w2", c2_retry["claim_token"], "complete", '{"final": "verified"}')
    orch.tick()

    done_run = orch.get_run(run["id"])
    assert done_run["status"] == "succeeded"
    assert done_run["output"] == {"final": "verified"}
    assert len(done_run["steps"][1]["attempts"]) == 2


def test_gateway_service_extension_zip_and_report_collab_route(tmp_path: Path) -> None:
    from src.backend.services.ai_gateway_service import AiGatewayService

    svc = AiGatewayService(data_dir=tmp_path)
    zip_bytes = svc.build_extension_zip(api_port=9456)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        service_js = zf.read("service.js").decode("utf-8")
        bootstrap_js = zf.read("bootstrap.js").decode("utf-8")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert "page_actions.js" in zf.namelist()
    assert "9456" in service_js
    assert svc.token in bootstrap_js
    assert any("9456" in hp for hp in manifest["host_permissions"])

    async def _scenario() -> None:
        from src.backend.routes.other_tools_modules import detection_report_routes as dr_routes
        from src.backend.services.other_tools.detection_report_schemas import DetectionReportCollabRequest

        await svc.start()
        try:
            with patch.object(dr_routes, "get_storage_root", return_value=tmp_path / "dr"), patch(
                "src.backend.routes.other_tools_modules.detection_report_routes.get_ai_gateway_service",
                return_value=svc,
            ):
                demo = await dr_routes.load_demo_project()
                pid = demo["project"]["project_id"]
                collab = await dr_routes.start_collaborative_review(
                    DetectionReportCollabRequest(
                        project_id=pid,
                        draft_provider="mock",
                        review_provider="mock",
                    )
                )
                assert collab["run_id"]
                assert collab["status"] in ("queued", "running", "succeeded")
        finally:
            await svc.stop()

    asyncio.run(_scenario())


def test_gateway_http_default_reads_config_manager_schema_and_reports_unconfigured(tmp_path: Path) -> None:
    from src.backend.services.ai_gateway_service import AiGatewayService
    from src.core import llm_config as LC

    # 1. 未配置 API Key 时 describe() 应返回 configured=False 且 execute() 抛出清晰中文提示
    with patch.object(LC, "read_main_config", return_value={"api_keys": {"dashscope": ""}, "advanced_settings": {"ai_model": "qwen-plus"}}):
        svc = AiGatewayService(data_dir=tmp_path / "gw1")
        desc = {p["id"]: p for p in svc.providers.describe()}
        assert desc["http_default"]["configured"] is False
        assert desc["http_default"]["default_model"] == "qwen-plus"
        with pytest.raises(ValueError, match="API Key"):
            asyncio.run(svc.providers.execute({"provider": "http_default", "prompt": "hi"}))

    # 2. 动态写入 API Key 与模型后无需重启服务即可生效
    with patch.object(
        LC,
        "read_main_config",
        return_value={"api_keys": {"dashscope": "sk-live-test"}, "advanced_settings": {"ai_model": "deepseek-v4-flash"}},
    ):
        desc_live = {p["id"]: p for p in svc.providers.describe()}
        assert desc_live["http_default"]["configured"] is True
        assert desc_live["http_default"]["default_model"] == "deepseek-v4-flash"


def test_web_qianwen_alias_and_gateway_task_parse(tmp_path: Path) -> None:
    from src.backend.services.ai_gateway_service import AiGatewayService
    from src.core.ai_gateway.schemas import normalize_provider

    assert normalize_provider("web_qwen") == "web_qianwen"
    assert normalize_provider("qwen") == "web_qianwen"
    assert normalize_provider("qianwen") == "web_qianwen"

    sample_json = json.dumps(
        {
            "schema_version": "QCHI-KNOWLEDGE-1.1",
            "task_id": "",
            "interpretation": [
                {"topic": "重点检出解读", "text": "检出维氏气单胞菌相关序列。"},
                {"topic": "常见风险与影响", "text": ""},
                {"topic": "样本情况说明", "text": ""},
            ],
            "limitations": [
                {"topic": "16S 鉴定局限", "text": "仅提供候选线索。"},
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

    svc = AiGatewayService(data_dir=tmp_path / "gw_web")

    async def _scenario() -> None:
        from src.backend.routes.other_tools_modules import detection_report_routes as dr_routes
        from src.backend.services.other_tools.detection_report_schemas import (
            DetectionReportCollabRequest,
            DetectionReportGatewayGenerateRequest,
        )

        with patch.object(dr_routes, "get_storage_root", return_value=tmp_path / "dr_web"), patch(
            "src.backend.routes.other_tools_modules.detection_report_routes.get_ai_gateway_service",
            return_value=svc,
        ):
            demo = await dr_routes.load_demo_project()
            pid = demo["project"]["project_id"]

            # 单通道网页生成：快速返回 queued，模拟执行器回传后查询可无误解析
            created = await dr_routes.gateway_generate(
                DetectionReportGatewayGenerateRequest(
                    project_id=pid,
                    provider="web_deepseek",
                    timeout_seconds=120,
                )
            )
            task_id = created["task"]["id"]
            assert created["task"]["status"] == "queued"

            claimed = svc.store.claim("web_deepseek", "electron-web_deepseek")
            assert claimed is not None
            assert claimed["id"] == task_id
            assert svc.store.finish_lease(task_id, "electron-web_deepseek", claimed["claim_token"], "complete", sample_json)

            polled = await dr_routes.get_gateway_task(task_id)
            assert polled["task"]["status"] == "succeeded"
            assert polled["parsed"] is not None
            assert polled["parsed"]["complete"] is True

            # 协同审校：完成结果不含 run_id 时同样正确解析为 complete=True
            collab = await dr_routes.start_collaborative_review(
                DetectionReportCollabRequest(
                    project_id=pid,
                    draft_provider="web_deepseek",
                    review_provider="web_qwen",
                )
            )
            run_id = collab["run_id"]
            svc.orchestrator.tick()
            c_draft = svc.store.claim("web_deepseek", "w1")
            assert c_draft is not None
            assert svc.store.finish_lease(c_draft["id"], "w1", c_draft["claim_token"], "complete", sample_json)
            svc.orchestrator.tick()
            c_rev = svc.store.claim("web_qianwen", "w2")
            assert c_rev is not None
            assert svc.store.finish_lease(c_rev["id"], "w2", c_rev["claim_token"], "complete", sample_json)
            svc.orchestrator.tick()

            run_res = await dr_routes.get_collaborative_review(run_id)
            assert run_res["status"] == "succeeded"
            assert run_res["parsed"] is not None
            assert run_res["parsed"]["complete"] is True

    asyncio.run(_scenario())


def test_collab_prompt_no_double_escape_expire_tick_and_cancel(tmp_path: Path) -> None:
    import time

    from src.backend.services.ai_gateway_service import AiGatewayService
    from src.core.ai_gateway.orchestrator import GatewayOrchestrator

    raw_ctx = '样本说明\n{"topic": "重点检出解读", "text": "检出候选菌。"}'
    raw_draft = '{\n  "topic": "重点检出解读",\n  "text": "初稿内容。"\n}'
    built = GatewayOrchestrator._build_prompt(
        run={"objective": "协同审校", "context": raw_ctx},
        step={"task": "审校并输出定稿"},
        agent={"name": "16S 报告审校员", "instructions": "核对事实", "output_format": "text"},
        deps={"draft": raw_draft},
    )
    assert "【任务上下文】" in built
    assert "【上游步骤 draft 结果】" in built
    assert '\\"topic\\"' not in built
    assert "\\n" not in built

    svc = AiGatewayService(data_dir=tmp_path / "gw_exp")

    async def _scenario() -> None:
        from src.backend.routes.other_tools_modules import detection_report_routes as dr_routes
        from src.backend.services.other_tools.detection_report_schemas import DetectionReportCollabRequest

        with patch.object(dr_routes, "get_storage_root", return_value=tmp_path / "dr_exp"), patch(
            "src.backend.routes.other_tools_modules.detection_report_routes.get_ai_gateway_service",
            return_value=svc,
        ):
            demo = await dr_routes.load_demo_project()
            pid = demo["project"]["project_id"]

            # 1. 租约过期后查询协同任务应主动推进为 failed，不再无限停留在 running
            collab = await dr_routes.start_collaborative_review(
                DetectionReportCollabRequest(project_id=pid, draft_provider="web_deepseek", review_provider="web_qianwen")
            )
            run_id = collab["run_id"]
            svc.orchestrator.tick()
            claimed = svc.store.claim("web_deepseek", "w1")
            assert claimed is not None
            with svc.store.connect() as conn:
                conn.execute("UPDATE tasks SET lease_until=? WHERE id=?", (time.time() - 5, claimed["id"]))
            polled = await dr_routes.get_collaborative_review(run_id)
            assert polled["status"] == "failed"

            # 2. 运行中协同任务支持显式取消
            collab2 = await dr_routes.start_collaborative_review(
                DetectionReportCollabRequest(project_id=pid, draft_provider="web_deepseek", review_provider="web_qianwen")
            )
            run_id2 = collab2["run_id"]
            svc.orchestrator.tick()
            cancelled = await dr_routes.cancel_collaborative_review(run_id2)
            assert cancelled["status"] == "cancelled"

    asyncio.run(_scenario())
