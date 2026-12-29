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
