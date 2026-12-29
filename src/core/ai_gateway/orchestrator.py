# -*- coding: utf-8 -*-
"""多智能体角色库、有界 DAG 工作流编排与断点续跑引擎。"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from typing import Any, Callable, Dict, List

from .providers import ProviderRegistry, normalize_provider
from .schemas import MAX_PROMPT_CHARS, MAX_RESUMES, NAME_PATTERN, TERMINAL_STATUSES, AgentSpec, ResumeSpec, RunSpec, TaskCreate
from .store import GatewayStore


class GatewayNotFoundError(KeyError):
    """资源不存在（映射 HTTP 404）。"""


class GatewayConflictError(ValueError):
    """状态/幂等冲突（映射 HTTP 409）。"""

    def __init__(self, detail: Any) -> None:
        self.detail = detail
        super().__init__(str(detail))


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def parse_output(text: str, mode: str) -> Any:
    """解析子智能体输出（text 或严格 JSON 对象，拒绝 NaN/Infinity）。"""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("子智能体返回空结果")
    if mode == "text":
        return text
    clean = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\n?```", clean, re.S | re.I)
    if fenced:
        clean = fenced.group(1).strip()

    def _reject_const(_: str) -> Any:
        raise ValueError("JSON 不能含 NaN/Infinity")

    try:
        result = json.loads(clean, parse_constant=_reject_const)
    except (ValueError, RecursionError) as exc:
        if "NaN/Infinity" in str(exc):
            raise
        raise ValueError("子智能体结果不是有效 JSON 对象") from exc
    if not isinstance(result, dict):
        raise ValueError("子智能体必须返回 JSON 对象")
    return result


class GatewayOrchestrator:
    """基于 SQLite 事务与检查点的多智能体有界 DAG 编排器。"""

    def __init__(
        self,
        store: GatewayStore,
        task_factory: Callable[..., TaskCreate],
        providers: ProviderRegistry,
    ) -> None:
        self.store = store
        self.task_factory = task_factory
        self.providers = providers
        with store.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_profiles (
                    id TEXT PRIMARY KEY,
                    spec TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_runs (
                    id TEXT PRIMARY KEY,
                    spec TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result TEXT,
                    output TEXT,
                    error TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    deadline_at REAL NOT NULL,
                    idempotency_key TEXT UNIQUE,
                    recovery_generation INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS agent_steps (
                    run_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    spec TEXT NOT NULL,
                    agent_snapshot TEXT NOT NULL,
                    task_id TEXT UNIQUE,
                    status TEXT NOT NULL,
                    output TEXT,
                    error TEXT,
                    PRIMARY KEY(run_id, id)
                );
                CREATE INDEX IF NOT EXISTS active_runs ON agent_runs(status, created_at);
                CREATE TABLE IF NOT EXISTS agent_step_attempts (
                    run_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    task_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    output TEXT,
                    error TEXT,
                    recorded_at REAL NOT NULL,
                    PRIMARY KEY(run_id, step_id, attempt)
                );
                CREATE TABLE IF NOT EXISTS agent_run_resumptions (
                    run_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(run_id, idempotency_key)
                );
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(agent_runs)")}
            if "recovery_generation" not in cols:
                conn.execute("ALTER TABLE agent_runs ADD COLUMN recovery_generation INTEGER NOT NULL DEFAULT 0")

    def save_agent(self, agent_id: str, spec: AgentSpec, create: bool = False) -> Dict[str, Any]:
        if not re.fullmatch(NAME_PATTERN, agent_id):
            raise ValueError("智能体 ID 无效")
        provider = normalize_provider(spec.provider)
        if not self.providers.is_known(provider):
            raise ValueError("provider 未配置；网页请用 web_* 标识，自定义工作进程请用 worker_* 标识")
        norm_spec = spec.model_copy(update={"provider": provider})
        now = time.time()
        with self.store.connect() as conn:
            existing = conn.execute("SELECT id FROM agent_profiles WHERE id=?", (agent_id,)).fetchone()
            if create and existing is not None:
                raise GatewayConflictError("智能体 ID 已存在，请用 PUT 更新")
            conn.execute(
                "INSERT INTO agent_profiles VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET spec=excluded.spec, updated_at=excluded.updated_at",
                (agent_id, _dump(norm_spec.model_dump(exclude={"id"})), now, now),
            )
        return self.get_agent(agent_id)

    def get_agent(self, agent_id: str) -> Dict[str, Any]:
        with self.store.connect() as conn:
            row = conn.execute("SELECT * FROM agent_profiles WHERE id=?", (agent_id,)).fetchone()
        if row is None:
            raise GatewayNotFoundError("智能体不存在")
        return {"id": row["id"], **json.loads(row["spec"]), "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def list_agents(self) -> List[Dict[str, Any]]:
        with self.store.connect() as conn:
            rows = conn.execute("SELECT * FROM agent_profiles ORDER BY id").fetchall()
        return [
            {"id": r["id"], **json.loads(r["spec"]), "created_at": r["created_at"], "updated_at": r["updated_at"]}
            for r in rows
        ]

    def create_run(self, spec: RunSpec) -> Dict[str, Any]:
        now = time.time()
        run_id = uuid.uuid4().hex
        serialized = _dump(spec.model_dump())
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = (
                conn.execute("SELECT id, spec FROM agent_runs WHERE idempotency_key=?", (spec.idempotency_key,)).fetchone()
                if spec.idempotency_key
                else None
            )
            if existing is not None:
                if existing["spec"] != serialized:
                    raise GatewayConflictError("idempotency_key 已用于其他请求")
                run_id = str(existing["id"])
            else:
                snapshots: Dict[str, str] = {}
                for step in spec.steps:
                    row = conn.execute("SELECT spec FROM agent_profiles WHERE id=?", (step.agent_id,)).fetchone()
                    if row is None:
                        raise ValueError(f"智能体 {step.agent_id} 不存在")
                    snapshots[step.id] = str(row["spec"])
                conn.execute(
                    "INSERT INTO agent_runs(id,spec,status,created_at,updated_at,deadline_at,idempotency_key) "
                    "VALUES(?,?,'queued',?,?,?,?)",
                    (run_id, serialized, now, now, now + spec.timeout_seconds, spec.idempotency_key),
                )
                for step in spec.steps:
                    conn.execute(
                        "INSERT INTO agent_steps(run_id,id,spec,agent_snapshot,status) VALUES(?,?,?,?,'pending')",
                        (run_id, step.id, _dump(step.model_dump()), snapshots[step.id]),
                    )
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> Dict[str, Any]:
        with self.store.connect() as conn:
            row = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise GatewayNotFoundError("工作流不存在")
            steps = conn.execute("SELECT * FROM agent_steps WHERE run_id=?", (run_id,)).fetchall()
            tasks = {
                s["task_id"]: conn.execute("SELECT result, status, error, started_at FROM tasks WHERE id=?", (s["task_id"],)).fetchone()
                for s in steps
                if s["task_id"]
            }
            attempts = conn.execute(
                "SELECT a.*, t.status AS task_status, t.result, t.started_at "
                "FROM agent_step_attempts a LEFT JOIN tasks t ON t.id=a.task_id "
                "WHERE a.run_id=? ORDER BY a.step_id, a.attempt",
                (run_id,),
            ).fetchall()

        spec = json.loads(row["spec"])
        by_id = {s["id"]: s for s in steps}
        result: Dict[str, Any] = {
            k: row[k]
            for k in ("id", "status", "result", "error", "created_at", "updated_at", "deadline_at", "recovery_generation")
        }
        result.update(
            objective=spec["objective"],
            final_step=spec["final_step"],
            output=json.loads(row["output"]) if row["output"] is not None else None,
            steps=[],
            progress={"completed": sum(1 for s in steps if s["status"] == "succeeded"), "total": len(steps)},
        )
        uncertain_steps: List[str] = []
        for step_spec in spec["steps"]:
            step = by_id[step_spec["id"]]
            snap = json.loads(step["agent_snapshot"])
            task = tasks.get(step["task_id"])
            if step["task_id"] and task is None and step["status"] != "succeeded":
                uncertain_steps.append(step["id"])
            history = [
                {
                    "attempt": a["attempt"],
                    "task_id": a["task_id"],
                    "status": a["status"],
                    "task_status": a["task_status"],
                    "result": a["result"],
                    "error": a["error"],
                    "output": json.loads(a["output"]) if a["output"] is not None else None,
                    "archived": True,
                }
                for a in attempts
                if a["step_id"] == step["id"]
            ]
            if task is not None:
                history.append(
                    {
                        "attempt": len(history) + 1,
                        "task_id": step["task_id"],
                        "status": step["status"],
                        "task_status": task["status"],
                        "result": task["result"],
                        "error": step["error"] or task["error"],
                        "output": json.loads(step["output"]) if step["output"] is not None else None,
                        "archived": False,
                    }
                )
                if step["status"] != "succeeded" and task["started_at"] is not None and task["status"] in ("failed", "cancelled"):
                    uncertain_steps.append(step["id"])
            result["steps"].append(
                {
                    **step_spec,
                    "provider": snap["provider"],
                    "status": step["status"],
                    "task_id": step["task_id"],
                    "error": step["error"],
                    "output": json.loads(step["output"]) if step["output"] is not None else None,
                    "task_status": task["status"] if task else None,
                    "result": task["result"] if task else None,
                    "attempts": history,
                }
            )
        result["recovery"] = {
            "can_resume": row["status"] in ("failed", "cancelled"),
            "requires_acknowledgement": uncertain_steps,
            "completed_steps_preserved": [s["id"] for s in steps if s["status"] == "succeeded"],
        }
        return result

    def list_runs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.store.connect() as conn:
            rows = conn.execute(
                "SELECT id, status, created_at, updated_at, error FROM agent_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _collect_results(conn: sqlite3.Connection, run_id: str) -> None:
        steps = conn.execute(
            "SELECT * FROM agent_steps WHERE run_id=? AND status!='succeeded' AND task_id IS NOT NULL",
            (run_id,),
        ).fetchall()
        for step in steps:
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (step["task_id"],)).fetchone()
            if task is None:
                conn.execute(
                    "UPDATE agent_steps SET status='failed', error='子任务记录缺失' WHERE run_id=? AND id=?",
                    (run_id, step["id"]),
                )
            elif task["status"] == "succeeded":
                try:
                    output = parse_output(task["result"], json.loads(step["agent_snapshot"])["output_format"])
                    conn.execute(
                        "UPDATE agent_steps SET status='succeeded', output=?, error=NULL WHERE run_id=? AND id=?",
                        (_dump(output), run_id, step["id"]),
                    )
                except ValueError as exc:
                    conn.execute(
                        "UPDATE agent_steps SET status='failed', error=? WHERE run_id=? AND id=?",
                        (str(exc), run_id, step["id"]),
                    )
            elif task["status"] in ("failed", "cancelled"):
                conn.execute(
                    "UPDATE agent_steps SET status='failed', error=? WHERE run_id=? AND id=?",
                    (task["error"] or "子任务已取消", run_id, step["id"]),
                )

    def _stop(self, conn: sqlite3.Connection, run_id: str, status: str, error: str | None = None) -> None:
        now = time.time()
        self._collect_results(conn, run_id)
        conn.execute(
            "UPDATE tasks SET status='cancelled', updated_at=?, worker_id=NULL, claim_token=NULL, lease_until=NULL "
            "WHERE id IN (SELECT task_id FROM agent_steps WHERE run_id=?) AND status IN ('queued','running')",
            (now, run_id),
        )
        conn.execute(
            "UPDATE agent_steps SET status='cancelled', error=? WHERE run_id=? AND status IN ('pending','running')",
            (error or "工作流已取消", run_id),
        )
        conn.execute(
            "UPDATE agent_runs SET status=?, error=?, updated_at=? WHERE id=? AND status IN ('queued','running')",
            (status, error, now, run_id),
        )

    def cancel(self, run_id: str) -> Dict[str, Any]:
        self.get_run(run_id)
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._stop(conn, run_id, "cancelled")
        return self.get_run(run_id)

    def resume(self, run_id: str, req: ResumeSpec) -> Dict[str, Any]:
        self.get_run(run_id)
        self.store.expire()
        self._tick_run(run_id)
        now = time.time()
        serialized = _dump(req.model_dump())
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute(
                "SELECT request FROM agent_run_resumptions WHERE run_id=? AND idempotency_key=?",
                (run_id, req.idempotency_key),
            ).fetchone()
            if previous is not None:
                if previous["request"] != serialized:
                    raise GatewayConflictError("idempotency_key 已用于其他续跑请求")
            else:
                run = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
                if run["status"] not in ("failed", "cancelled"):
                    raise GatewayConflictError("只有失败或取消的工作流可以续跑；运行中的工作流请继续等待")
                if run["recovery_generation"] >= MAX_RESUMES:
                    raise GatewayConflictError(f"已达到每个工作流 {MAX_RESUMES} 次显式续跑上限")
                self._collect_results(conn, run_id)
                steps = conn.execute("SELECT * FROM agent_steps WHERE run_id=?", (run_id,)).fetchall()
                uncertain: List[str] = []
                for step in steps:
                    if step["status"] == "succeeded" or not step["task_id"]:
                        continue
                    task = conn.execute("SELECT * FROM tasks WHERE id=?", (step["task_id"],)).fetchone()
                    if task is None or (task["started_at"] is not None and task["status"] in ("failed", "cancelled")):
                        uncertain.append(step["id"])
                if uncertain and not req.acknowledge_uncertain:
                    raise GatewayConflictError(
                        {
                            "code": "uncertain_execution",
                            "steps": uncertain,
                            "message": "这些步骤已开始执行，结果可能仍在上游；核对后才可设置 acknowledge_uncertain=true 显式重试",
                        }
                    )
                for step in steps:
                    if step["status"] == "succeeded":
                        continue
                    if step["task_id"]:
                        attempt = (
                            int(
                                conn.execute(
                                    "SELECT COUNT(*) FROM agent_step_attempts WHERE run_id=? AND step_id=?",
                                    (run_id, step["id"]),
                                ).fetchone()[0]
                            )
                            + 1
                        )
                        conn.execute(
                            "INSERT INTO agent_step_attempts VALUES(?,?,?,?,?,?,?,?)",
                            (run_id, step["id"], attempt, step["task_id"], step["status"], step["output"], step["error"], now),
                        )
                    conn.execute(
                        "UPDATE agent_steps SET status='pending', task_id=NULL, output=NULL, error=NULL WHERE run_id=? AND id=?",
                        (run_id, step["id"]),
                    )
                generation = int(run["recovery_generation"]) + 1
                conn.execute(
                    "UPDATE agent_runs SET status='queued', result=NULL, output=NULL, error=NULL, "
                    "updated_at=?, deadline_at=?, recovery_generation=? WHERE id=?",
                    (now, now + req.timeout_seconds, generation, run_id),
                )
                conn.execute(
                    "INSERT INTO agent_run_resumptions VALUES(?,?,?,?,?)",
                    (run_id, req.idempotency_key, serialized, generation, now),
                )
        return self.get_run(run_id)

    @staticmethod
    def _build_prompt(run: Dict[str, Any], step: Dict[str, Any], agent: Dict[str, Any], deps: Dict[str, Any]) -> str:
        fmt_hint = (
            "返回一个有效 JSON 对象；不要返回 Markdown 或额外说明。"
            if agent["output_format"] == "json"
            else "返回完整文本结果。"
        )
        sections = [
            f"你是子智能体 {agent['name']}。\n角色职责：\n{agent['instructions']}",
            f"总目标：\n{run['objective']}",
            f"当前任务：\n{step['task']}",
        ]
        context = run.get("context")
        if context:
            ctx_text = context if isinstance(context, str) else json.dumps(context, ensure_ascii=False, separators=(",", ":"))
            sections.append(f"【任务上下文】\n{ctx_text}")
        if deps:
            for dep_id, dep_val in deps.items():
                dep_text = dep_val if isinstance(dep_val, str) else json.dumps(dep_val, ensure_ascii=False, separators=(",", ":"))
                sections.append(f"【上游步骤 {dep_id} 结果】\n{dep_text}")
        sections.append(f"输出要求：{fmt_hint}")
        return "\n\n".join(sections)

    def tick(self) -> None:
        with self.store.connect() as conn:
            runs = conn.execute(
                "SELECT id FROM agent_runs WHERE status IN ('queued','running') ORDER BY created_at"
            ).fetchall()
        for item in runs:
            self._tick_run(str(item["id"]))

    def _tick_run(self, run_id: str) -> None:
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
            if run is None or run["status"] in TERMINAL_STATUSES:
                return
            if float(run["deadline_at"]) <= time.time():
                self._stop(conn, run_id, "failed", "工作流超过截止时间")
                return
            spec = json.loads(run["spec"])
            self._collect_results(conn, run_id)
            steps = {
                s["id"]: s
                for s in conn.execute("SELECT * FROM agent_steps WHERE run_id=?", (run_id,)).fetchall()
            }
            failure = next((s for s in steps.values() if s["status"] == "failed"), None)
            if failure is not None:
                self._stop(conn, run_id, "failed", f"步骤 {failure['id']} 失败：{failure['error']}")
                return
            if all(s["status"] == "succeeded" for s in steps.values()):
                final_step = steps[spec["final_step"]]
                task = conn.execute("SELECT result FROM tasks WHERE id=?", (final_step["task_id"],)).fetchone()
                conn.execute(
                    "UPDATE agent_runs SET status='succeeded', result=?, output=?, updated_at=? WHERE id=?",
                    (task["result"] if task else "", final_step["output"], time.time(), run_id),
                )
                return

            for step_spec in spec["steps"]:
                step = steps[step_spec["id"]]
                if step["status"] != "pending":
                    continue
                if any(steps[dep]["status"] != "succeeded" for dep in step_spec["depends_on"]):
                    continue
                agent = json.loads(step["agent_snapshot"])
                deps = {dep: json.loads(steps[dep]["output"]) for dep in step_spec["depends_on"]}
                prompt = self._build_prompt(spec, step_spec, agent, deps)
                remaining = float(run["deadline_at"]) - time.time()
                if len(prompt) > MAX_PROMPT_CHARS or remaining < 1:
                    conn.execute(
                        "UPDATE agent_steps SET status='failed', error='上下文超过限制或剩余时间不足' WHERE run_id=? AND id=?",
                        (run_id, step["id"]),
                    )
                    self._stop(conn, run_id, "failed", f"步骤 {step['id']} 上下文超过限制或剩余时间不足")
                    return
                task_spec = self.task_factory(
                    provider=agent["provider"],
                    model=agent["model"],
                    prompt=prompt,
                    timeout_seconds=min(float(agent["timeout_seconds"]), remaining),
                )
                prev = conn.execute(
                    "SELECT task_id FROM agent_step_attempts WHERE run_id=? AND step_id=? ORDER BY attempt DESC LIMIT 1",
                    (run_id, step["id"]),
                ).fetchone()
                task = self.store.create(
                    task_spec,
                    retry_of=str(prev["task_id"]) if prev is not None else None,
                    connection=conn,
                )
                conn.execute(
                    "UPDATE agent_steps SET status='running', task_id=? WHERE run_id=? AND id=?",
                    (task["id"], run_id, step["id"]),
                )
            conn.execute("UPDATE agent_runs SET status='running', updated_at=? WHERE id=?", (time.time(), run_id))
