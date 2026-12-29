# -*- coding: utf-8 -*-
"""真实 AI 网页通信探针：随机加法题 + 任务号 + 随机码校验。"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from typing import Any, Dict, Optional, Tuple


def make_probe(provider: Dict[str, Any], created: str) -> Dict[str, Any]:
    a = 10 + secrets.randbelow(70)
    b = 10 + secrets.randbelow(70)
    tid = "QCHI-" + secrets.token_hex(12)
    nonce = secrets.token_hex(12)
    prompt = (
        f"这是检测报告工作台的通信测试，不含任何检测数据。请计算{a}+{b}的整数结果。"
        f'只回复一个JSON对象，字段task_id的值为"{tid}"，nonce的值为"{nonce}"，'
        'answer为计算得到的整数，ack为"清池通信回包"。不要复述问题，不要添加解释或其他字段。'
    )
    return {
        "id": tid,
        "project_id": None,
        "provider_id": provider["id"],
        "provider_name": provider["name"],
        "kind": "probe",
        "status": "queued",
        "basis": "",
        "created": created,
        "prompt": prompt,
        "url": provider["url"],
        "probe_nonce": nonce,
        "probe_answer": a + b,
    }


def verify_reply(text: str, job: Dict[str, Any]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    decoder = json.JSONDecoder()
    parsed: Optional[Dict[str, Any]] = None
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict) and value.get("task_id") == job["id"]:
            parsed = value
            break

    if parsed is None:
        return False, "未收到带本次任务号的 JSON 回包", None
    if parsed.get("nonce") != job["probe_nonce"]:
        return False, "回包随机码不匹配，不能使用旧回复", None
    answer = parsed.get("answer")
    if isinstance(answer, bool) or not isinstance(answer, int) or answer != job["probe_answer"]:
        return False, "测试计算结果不正确", None
    if parsed.get("ack") != "清池通信回包":
        return False, "回包确认字段不匹配", None

    evidence = {
        "task_id": job["id"],
        "nonce": parsed["nonce"],
        "answer": answer,
        "ack": parsed["ack"],
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }
    return True, "实际发送、接收及随机码和计算结果校验通过", evidence
