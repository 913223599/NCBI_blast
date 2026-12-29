# -*- coding: utf-8 -*-
"""AI 网页桥接、回包结构化解析、任务队列与浏览器扩展 ZIP 动态打包。"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import io
import json
import re
import secrets
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

from src.core.llm_config import strip_think_tags

from . import ai_probe as AP
from . import knowledge_contract as KC
from .constants import DEFAULT_AI_PLATFORMS, TASK_ID_RE, now_iso
from .paths import atomic_write_text, get_resource_dir, get_storage_root

_FIELDS: Dict[str, List[str]] = {
    "interpretation": ["interpretation", "菌群知识解读", "菌群解释", "结果解读", "知识解读", "检测结果分析"],
    "limitations": ["limitations", "方法学局限", "方法学局限性", "方法局限", "局限性"],
    "recommendations": ["recommendations", "后续核实建议", "后续建议", "核实建议", "建议"],
    "references": ["references", "参考资料", "参考文献", "来源"],
}


def _text_value(value: Any) -> str:
    if isinstance(value, list):
        return "\n".join(_text_value(v) for v in value)
    return value.strip() if isinstance(value, str) else ""


def refs_from(value: Any) -> List[Dict[str, str]]:
    refs: List[Dict[str, str]] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                title = _text_value(item.get("title") or item.get("题名") or item.get("标题"))
                url = _text_value(item.get("url") or item.get("链接"))
                if title and re.match(r"^https?://", url):
                    refs.append({"title": title, "url": url})
            elif isinstance(item, str):
                refs.extend(refs_from(item))
    elif isinstance(value, str):
        for line in value.splitlines():
            m = re.search(r"https?://[^\s<>\"\]\)）]+", line)
            if m:
                url = m.group().rstrip("。，；;,.")
                title = line[: m.start()].strip(" -[]()（）0123456789.、:：")
                refs.append({"title": title or "来源待核对", "url": url})
    seen: set[str] = set()
    return [r for r in refs if not (r["url"] in seen or seen.add(r["url"]))]


def _extract_json_payload(raw: str) -> Optional[Dict[str, Any]]:
    decoder = json.JSONDecoder()
    for match in list(re.finditer(r"\{", raw))[:100]:
        try:
            candidate, _ = decoder.raw_decode(raw[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict):
            for wrapper in ("report", "report_content", "报告内容"):
                if isinstance(candidate.get(wrapper), dict):
                    candidate = candidate[wrapper]
            if any(alias in candidate for aliases in _FIELDS.values() for alias in aliases):
                return candidate
    return None


def _parse_chinese_sections(raw: str) -> Dict[str, Any]:
    current: Optional[str] = None
    sections: Dict[str, List[str]] = {k: [] for k in _FIELDS}
    for line in raw.splitlines():
        clean = line.strip().strip("*# ").strip()
        clean = re.sub(r"^[（(]?[一二三四五六七八九十\d]+[）).、．]\s*", "", clean).strip().strip("*# ").rstrip("：:")
        matched = next(
            (
                k
                for k, aliases in _FIELDS.items()
                if clean in aliases or any(re.fullmatch(r"[\d. ]*" + re.escape(a), clean) for a in aliases)
            ),
            None,
        )
        if matched:
            current = matched
            continue
        if current:
            sections[current].append(line)
    result: Dict[str, Any] = {}
    for key, lines in sections.items():
        val = "\n".join(lines).strip().strip("`")
        result[key] = refs_from(val) if key == "references" else val
    return result


def recognize(
    raw: str,
    expected_contract: Optional[Dict[str, str]] = None,
    task_id: Optional[str] = None,
) -> Dict[str, Any]:
    """解析 AI 原始文本为固定三节九段结构或自由中文分节结构。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("回复为空")
    if len(raw) > 300_000:
        raise ValueError("回复过长，请保留报告所需正文")
    text = strip_think_tags(raw)
    if not text:
        raise ValueError("回复在去除思考过程后为空")
    data = _extract_json_payload(text)
    result: Dict[str, Any] = {k: "" for k in _FIELDS if k != "references"}
    result["references"] = []
    structured = bool(expected_contract or (data is not None and "schema_version" in data))
    structure_errors: List[str] = []

    if structured:
        result, structure_errors = KC.decode_sections(data or {}, expected_contract)
        if task_id and (data or {}).get("task_id") != task_id:
            structure_errors.append("回复任务号与当前报告任务不一致")
        fmt = "固定结构JSON"
    elif data is not None:
        for key, aliases in _FIELDS.items():
            val = next((data[a] for a in aliases if a in data), None)
            result[key] = refs_from(val) if key == "references" else _text_value(val)
        fmt = "JSON"
    else:
        result = _parse_chinese_sections(text)
        fmt = "中文分节" if any(result[k] for k in result if k != "references") else "未识别"

    missing = [key for key in ("interpretation", "limitations", "recommendations") if not result[key]]
    warnings: List[str] = list(structure_errors)
    citation_errors = KC.reference_errors(result) if structured else []
    warnings.extend(citation_errors)
    if missing:
        warnings.append("缺少段落：" + "、".join(_FIELDS[k][1] for k in missing))
    if not result["references"]:
        warnings.append("本回复未列参考资料；可选择不引用并审校正文，或补充真实来源")
    complete = not missing and not structure_errors
    return {
        "format": fmt,
        "content": result,
        "complete": complete,
        "review_ready": complete and not citation_errors,
        "citation_errors": citation_errors,
        "warnings": list(dict.fromkeys(warnings)),
        "template": KC.contract() if structured and complete else None,
        "json_complete": data is not None,
    }


def list_providers(custom_platforms: Optional[List[Dict[str, str]]] = None) -> List[Dict[str, str]]:
    """返回内置 7 大平台与经 HTTPS 校验的自定义平台列表。"""
    providers = [dict(p) for p in DEFAULT_AI_PLATFORMS]
    for item in custom_platforms or []:
        url = str(item.get("url") or "").strip()
        name = str(item.get("name") or "").strip()
        pid = str(item.get("id") or "").strip() or f"custom-{hashlib.sha256(url.encode('utf-8')).hexdigest()[:8]}"
        if name and url.startswith("https://"):
            providers.append({"id": pid, "name": name, "url": url})
    return providers


class ReplyBridge:
    """线程安全的本地 AI 网页扩展/Electron 内置窗口配对与回包队列。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else get_storage_root() / "config" / "ai_bridge.json"
        self.lock = threading.RLock()

    def read(self) -> Dict[str, Any]:
        with self.lock:
            if self.path.is_file():
                return json.loads(self.path.read_text(encoding="utf-8"))
            return {"schema": 1, "token": secrets.token_urlsafe(32), "last_seen": "", "jobs": {}, "inbox": []}

    def write(self, cfg: Dict[str, Any]) -> None:
        with self.lock:
            atomic_write_text(self.path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")

    def pair(self) -> Dict[str, str]:
        with self.lock:
            cfg = self.read()
            self.write(cfg)
            return {"pairing_code": str(cfg["token"])}

    def authenticate(self, token: str) -> None:
        with self.lock:
            if not self.path.is_file() or not isinstance(token, str):
                raise PermissionError("扩展未绑定或绑定码不正确")
            expected = str(self.read()["token"])
            if not hmac.compare_digest(expected, token):
                raise PermissionError("扩展未绑定或绑定码不正确")

    def state(self) -> Dict[str, Any]:
        cfg = self.read()
        return {
            "last_seen": cfg.get("last_seen", ""),
            "paired": bool(cfg.get("last_seen")),
            "pairing_ready": self.path.is_file(),
            "inbox_count": len(cfg.get("inbox", [])),
        }

    def heartbeat(self, token: str) -> Dict[str, Any]:
        with self.lock:
            self.authenticate(token)
            cfg = self.read()
            cfg["last_seen"] = now_iso()
            self.write(cfg)
            return {"ok": True, "time": cfg["last_seen"]}

    @staticmethod
    def latest_task(cfg: Dict[str, Any], project_id: str) -> str:
        for job in reversed(list(cfg.get("jobs", {}).values())):
            if job.get("kind") != "probe" and job.get("project_id") == project_id:
                return str(job["id"])
        return ""

    def item_superseded(self, cfg: Dict[str, Any], item: Dict[str, Any]) -> bool:
        if item.get("superseded_by"):
            return True
        if item.get("project_id") and item.get("task_id") != self.latest_task(cfg, str(item["project_id"])):
            return True
        peers = [
            x
            for x in cfg.get("inbox", [])
            if x.get("task_id") == item.get("task_id")
            and x.get("project_id") == item.get("project_id")
            and x.get("recognition", {}).get("complete")
        ]
        return bool(peers and item.get("recognition", {}).get("complete") and peers[-1]["id"] != item["id"])

    def knowledge_item(self, project: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        data = cfg or self.read()
        k = project.get("knowledge", {})
        if k.get("source_mode") in ("manual", "llm_api"):
            return None
        source_id = k.get("source_item_id")
        if source_id:
            return next((x for x in data.get("inbox", []) if x["id"] == source_id), None)
        return None

    def knowledge_latest(self, project: Dict[str, Any]) -> bool:
        cfg = self.read()
        k = project.get("knowledge", {})
        if k.get("source_mode") in ("manual", "llm_api"):
            return True
        item = self.knowledge_item(project, cfg)
        tid = k.get("source_task_id") or (item or {}).get("task_id")
        if not tid:
            return True
        return tid == self.latest_task(cfg, project["project_id"]) and not (item and self.item_superseded(cfg, item))

    def create_task(
        self,
        project_id: str,
        provider_id: str,
        basis: str,
        prompt: str,
        expected_contract: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        with self.lock:
            cfg = self.read()
            tid = "QCHI-" + secrets.token_hex(12)
            for j in cfg["jobs"].values():
                if j.get("kind") != "probe" and j.get("project_id") == project_id:
                    j.update(status="superseded", superseded_by=tid)
            for item in cfg["inbox"]:
                if item.get("project_id") == project_id:
                    item.update(applied=False, superseded_by=tid)
            job: Dict[str, Any] = {
                "id": tid,
                "project_id": project_id,
                "provider_id": provider_id,
                "basis": basis,
                "created": now_iso(),
                "status": "queued",
            }
            if expected_contract:
                job["template"] = dict(expected_contract)
            cfg["jobs"][tid] = job
            cfg["jobs"] = dict(list(cfg["jobs"].items())[-100:])
            self.write(cfg)
            suffix = f'\n本次报告任务编号：{tid}。将输出JSON中的task_id填写为"{tid}"，用于工作台关联本次回复。'
            return {"task_id": tid, "prompt": prompt + suffix}

    def queue_probe(self, provider: Dict[str, str]) -> Dict[str, Any]:
        with self.lock:
            self.probe_state(provider["id"])
            cfg = self.read()
            for j in cfg["jobs"].values():
                if j.get("provider_id") != provider["id"] or j.get("status") not in ("queued", "sent"):
                    continue
                if j.get("kind") == "probe":
                    return {"task_id": j["id"], "prompt": j["prompt"], "duplicate": True}
                raise ValueError("该平台正在处理报告任务，请完成或取消后再测试通信")
            job = AP.make_probe(provider, now_iso())
            cfg["jobs"][job["id"]] = job
            self.write(cfg)
            return {"task_id": job["id"], "prompt": job["prompt"], "duplicate": False}

    def mark_sent(self, job_id: str) -> Dict[str, Any]:
        with self.lock:
            cfg = self.read()
            job = cfg["jobs"].get(job_id)
            if not job:
                raise ValueError("任务不存在")
            if job.get("status") not in ("queued", "sent"):
                raise ValueError("任务已结束，不能再次发送")
            if job.get("status") == "sent":
                return {"ok": True, "duplicate": True}
            job["status"] = "sent"
            job["sent_at"] = now_iso()
            self.write(cfg)
            return {"ok": True}

    def probe_state(self, provider_id: str) -> Dict[str, Any]:
        with self.lock:
            cfg = self.read()
            jobs = [j for j in cfg["jobs"].values() if j.get("kind") == "probe" and j.get("provider_id") == provider_id]
            if not jobs:
                return {"status": "untested", "available": False, "message": "尚未完成实际发送与回包测试", "checked_at": ""}
            job = jobs[-1]
            age = (
                dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
                - dt.datetime.fromisoformat(job["created"])
            ).total_seconds()
            if job["status"] in ("queued", "sent") and age > 180:
                job.update(
                    status="failed",
                    probe_passed=False,
                    probe_message="180 秒内未收到有效回包，请检查登录、验证码、发送按钮或额度",
                )
                self.write(cfg)
            status = (
                "passed"
                if job.get("probe_passed") and job["status"] == "received"
                else "failed"
                if job["status"] in ("failed", "cancelled")
                else job["status"]
            )
            if status == "passed" and age > 1800:
                status = "expired"
            message = job.get("probe_message") or (
                "已发送测试内容，等待回包" if status == "sent" else "等待网页就绪后发送测试内容"
            )
            if status == "expired":
                message = "上次通信验证已超过 30 分钟，请重新测试"
            return {
                "status": status,
                "available": status == "passed",
                "message": message,
                "checked_at": job.get("validated_at", ""),
                "task_id": job["id"],
            }

    def receive(
        self,
        payload: Dict[str, Any],
        token: str,
        providers: List[Dict[str, str]],
    ) -> Dict[str, Any]:
        with self.lock:
            self.authenticate(token)
            cfg = self.read()
            raw = str(payload.get("text") or "")
            url = str(payload.get("url") or "")
            if not raw.strip() or len(raw) > 300_000:
                raise ValueError("回复内容无效")
            u = urlsplit(url)
            provider = next(
                (p for p in providers if u.scheme == "https" and u.hostname == urlsplit(p["url"]).hostname),
                None,
            )
            if not provider:
                raise ValueError("来源网址不在已配置的 AI 平台中")
            clean_url = urlunsplit((u.scheme, u.netloc, u.path, "", ""))
            given = str(payload.get("task_id") or "")
            ids = TASK_ID_RE.findall(raw)
            tid = given if TASK_ID_RE.fullmatch(given) else (ids[-1] if ids else "")
            job = cfg["jobs"].get(tid)
            if tid and not job:
                return {"ok": True, "discarded": True, "reason": "任务已移除或不存在"}

            if job and job.get("kind") == "probe":
                if job["provider_id"] != provider["id"]:
                    raise ValueError("测试回包平台不匹配")
                passed, msg, evidence = AP.verify_reply(raw, job)
                job.update(
                    status="received" if passed else "failed",
                    probe_passed=passed,
                    probe_message=msg,
                    validated_at=now_iso(),
                    probe_evidence=evidence,
                    conversation_url=clean_url,
                )
                cfg["last_seen"] = now_iso()
                self.write(cfg)
                return {"ok": True, "probe": True, "passed": passed, "message": msg}

            if job and job["provider_id"] != provider["id"]:
                job = None
            if job and (job.get("status") in ("superseded", "cancelled") or self.latest_task(cfg, job["project_id"]) != tid):
                return {"ok": True, "discarded": True, "reason": "已被较新初稿替代"}

            sig = hashlib.sha256(f"{clean_url}\n{tid}\n{raw}".encode("utf-8")).hexdigest()
            if any(x["hash"] == sig for x in cfg["inbox"]):
                cfg["last_seen"] = now_iso()
                self.write(cfg)
                return {"ok": True, "duplicate": True}

            parsed = recognize(raw, job.get("template") if job else None, tid if job and job.get("template") else None)
            item = {
                "id": uuid.uuid4().hex,
                "hash": sig,
                "time": now_iso(),
                "provider": provider["name"],
                "provider_id": provider["id"],
                "url": clean_url,
                "task_id": tid,
                "project_id": job["project_id"] if job else None,
                "basis": job["basis"] if job else None,
                "text": raw,
                "recognition": parsed,
                "applied": False,
            }
            cfg["inbox"].append(item)
            cfg["inbox"] = cfg["inbox"][-100:]
            cfg["last_seen"] = now_iso()
            if job and job.get("status") != "cancelled":
                cfg["jobs"][tid]["status"] = "received"
            self.write(cfg)
            return {"ok": True, "duplicate": False, "recognized": parsed["complete"], "linked": bool(job), "id": item["id"]}

    def inbox(self, project_id: str, basis: str, expected_contract: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        cfg = self.read()
        items: List[Dict[str, Any]] = []
        for src in reversed(cfg.get("inbox", [])):
            if src.get("project_id") not in (None, project_id):
                continue
            item = dict(src)
            item["superseded"] = self.item_superseded(cfg, item)
            item["current"] = not item["superseded"] and item.get("project_id") == project_id and item.get("basis") == basis
            if expected_contract and item.get("recognition", {}).get("template") != expected_contract:
                try:
                    item["recognition"] = recognize(item["text"], expected_contract, item.get("task_id") or None)
                except ValueError:
                    pass
            item["state"] = (
                "已被较新初稿替代"
                if item["superseded"]
                else "已填入待审校"
                if item.get("applied") and item["current"]
                else "当前任务回复"
                if item["current"]
                else "数据已变化"
                if item.get("project_id")
                else "待关联回复"
            )
            items.append(item)
        return {"items": items, "last_seen": cfg.get("last_seen", "")}

    def build_extension_zip(self, api_port: int, pairing_code: Optional[str] = None) -> bytes:
        """动态生成绑定当前本地端口与配对码的 Chrome/Edge 扩展压缩包。"""
        ext_dir = get_resource_dir() / "browser_extension"
        base_url = f"http://127.0.0.1:{int(api_port)}"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(ext_dir.iterdir()):
                if not item.is_file():
                    continue
                if item.name == "service.js":
                    content = f'// 动态生成：指向当前工作台端口\nglobalThis.QINGCHI_BASE_URL="{base_url}";\n'
                elif item.name == "bootstrap.js":
                    payload = json.dumps({"pairingCode": pairing_code}) if pairing_code else "null"
                    content = f"// 动态生成：本机扩展配对参数\nglobalThis.QINGCHI_BOOTSTRAP={payload};\n"
                elif item.name == "manifest.json":
                    manifest = json.loads(item.read_text(encoding="utf-8"))
                    manifest["host_permissions"] = [
                        f"{base_url}/*" if hp.startswith("http://127.0.0.1:") else hp
                        for hp in manifest.get("host_permissions", [])
                    ]
                    content = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
                else:
                    content = item.read_text(encoding="utf-8")
                zf.writestr(item.name, content.encode("utf-8"))
        return buf.getvalue()
