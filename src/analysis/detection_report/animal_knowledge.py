# -*- coding: utf-8 -*-
"""本机人工病原资料与跨项目宿主标注记忆存储。"""
from __future__ import annotations

import collections
import copy
import hashlib
import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .constants import (
    KNOWLEDGE_KINDS,
    MANUAL_TAG_SOURCES,
    NON_REUSABLE_MEMORY_TAGS,
    is_sequencing_failed,
    norm_text,
    normalize_tag,
    now_iso,
)
from .paths import atomic_write_text, get_storage_root

_STORES: Dict[str, "Store"] = {}
_STORES_LOCK = threading.Lock()
_HUMAN_HOSTS = frozenset({"人", "人类", "患者", "成人", "儿童", "human", "humans", "homo sapiens"})
_LATIN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 ._()\-\']{2,199}$")


def pair_key(latin: str, host: str) -> str:
    """生成病原学名与动物宿主的稳定哈希主键。"""
    return hashlib.sha256((norm_text(latin) + "\0" + norm_text(host)).encode("utf-8")).hexdigest()[:24]


def get_store(path: Optional[Path] = None) -> "Store":
    """获取或创建指定路径的 Store 单例。"""
    target = Path(path) if path is not None else get_storage_root() / "knowledge" / "animal_library.json"
    key = str(target.resolve())
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = Store(target)
            _STORES[key] = store
        return store


class Store:
    """线程安全的本地病原关联库与宿主标注记忆 JSON 存储。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.lock = threading.RLock()
        self._signature: Optional[tuple[int, int]] = None
        self._cached: Optional[Dict[str, Any]] = None

    def read(self) -> Dict[str, Any]:
        with self.lock:
            sig = (self.path.stat().st_mtime_ns, self.path.stat().st_size) if self.path.exists() else None
            if self._cached is None or sig != self._signature:
                if sig is not None:
                    self._cached = json.loads(self.path.read_text(encoding="utf-8"))
                else:
                    self._cached = {"schema": 1, "revision": "", "records": {}, "memories": {}, "audit": []}
                self._signature = sig
            assert self._cached is not None
            return self._cached

    def write(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            data["revision"] = uuid.uuid4().hex
            data["updated"] = now_iso()
            data["audit"] = list(data.get("audit", []))[-300:]
            atomic_write_text(self.path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            self._signature = None
            self._cached = None
            return self.read()

    def snapshot(self) -> Dict[str, Any]:
        return copy.deepcopy(self.read())

    def record(self, latin: str, host: str) -> Optional[Dict[str, Any]]:
        rec = self.read().get("records", {}).get(pair_key(latin, host))
        return rec if isinstance(rec, dict) and rec.get("active") else None

    def memory(self, latin: str, host: str) -> Optional[Dict[str, Any]]:
        item = self.read().get("memories", {}).get(pair_key(latin, host))
        if not isinstance(item, dict) or not item.get("active", True):
            return None
        if item.get("tag") in NON_REUSABLE_MEMORY_TAGS:
            return None
        return item

    @staticmethod
    def _validate_text(value: Any, limit: int, label: str, required: bool = False) -> str:
        if not isinstance(value, str) or len(value) > limit or "\x00" in value:
            raise ValueError(f"{label}格式无效或过长")
        cleaned = value.strip()
        if required and not cleaned:
            raise ValueError(f"请填写{label}")
        return cleaned

    def upsert(
        self,
        obj: Dict[str, Any],
        categories: Sequence[str],
        canonical_host: str,
    ) -> Dict[str, Any]:
        with self.lock:
            data = self.snapshot()
            fields = [
                ("latin", 200, "病原学名", True),
                ("host", 100, "动物宿主", True),
                ("chinese_name", 100, "病原中文名", False),
                ("impact", 3000, "可能影响", False),
                ("symptoms", 2000, "症状关键词", False),
                ("source_title", 500, "来源或观察依据", False),
                ("source_url", 1500, "来源链接", False),
                ("note", 3000, "适用限制与备注", False),
            ]
            rec: Dict[str, Any] = {
                key: self._validate_text(obj.get(key, ""), limit, label, req)
                for key, limit, label, req in fields
            }
            if not _LATIN_RE.fullmatch(rec["latin"]):
                raise ValueError("请填写有效拉丁文学名")
            if norm_text(rec["host"]) in _HUMAN_HOSTS:
                raise ValueError("本资料库仅维护动物宿主关联")
            if obj.get("category") not in categories or obj.get("kind") not in KNOWLEDGE_KINDS:
                raise ValueError("请选择养殖类别与关联类型")
            if rec["source_url"] and not re.match(r"^https?://[^\s]+$", rec["source_url"]):
                raise ValueError("来源链接应以 http 或 https 开头")

            rec["host"] = canonical_host or rec["host"]
            key = pair_key(rec["latin"], rec["host"])
            original_id = obj.get("id")
            old = data["records"].get(original_id or key)
            if original_id and (not old or original_id != key):
                raise ValueError("编辑时不能改变病原和宿主；请新增关联")
            if not original_id and old and old.get("active"):
                raise ValueError("该病原与宿主已存在，请编辑已有记录")

            evidence_type = obj.get("evidence_type")
            if evidence_type not in ("文献整理", "现场观察", "经验记录"):
                evidence_type = "经验记录"
            rec.update(
                id=key,
                category=obj["category"],
                kind=obj["kind"],
                evidence_type=evidence_type,
                active=obj.get("active", True) is True,
                created=(old or {}).get("created") or now_iso(),
                updated=now_iso(),
                version=uuid.uuid4().hex,
            )
            data["records"][key] = rec
            data["audit"].append({"time": now_iso(), "action": "维护病原宿主资料", "id": key})
            self.write(data)
            return rec

    def archive_record(self, record_id: str) -> None:
        with self.lock:
            data = self.snapshot()
            if record_id not in data["records"]:
                raise ValueError("本地关联不存在")
            data["records"][record_id].update(active=False, updated=now_iso(), version=uuid.uuid4().hex)
            data["audit"].append({"time": now_iso(), "action": "停用本地关联", "id": record_id})
            self.write(data)

    def update_memory(self, memory_id: str, tag: str, active: bool, tags: Sequence[str]) -> None:
        with self.lock:
            data = self.snapshot()
            if memory_id not in data["memories"] or tag not in tags:
                raise ValueError("历史标注不存在或标签无效")
            data["memories"][memory_id].update(
                tag=tag,
                active=active is True,
                updated=now_iso(),
                manual_default=True,
            )
            data["audit"].append({"time": now_iso(), "action": "维护历史默认标注", "id": memory_id})
            self.write(data)

    def remember(
        self,
        project: Dict[str, Any],
        host: str,
        old: Optional[Dict[str, Any]] = None,
        seed: bool = False,
    ) -> int:
        if not host or norm_text(host) in ("未知", "未填写", "待填写", "unknown"):
            return 0
        grouped: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        old_rows = {r["id"]: r for r in (old or {}).get("rows", [])}
        for row in project["rows"]:
            if project["groups"][row["group"]]["scope"] != "include" or not row.get("included", True):
                continue
            if row.get("tag_source") not in MANUAL_TAG_SOURCES or row.get("tag") in ("待判断", "未匹配", "测序失败"):
                continue
            if is_sequencing_failed(row) or re.search(r"no\s*hits?|未匹配|未找到匹配", str(row.get("latin", "")), re.I):
                continue
            if seed:
                if not row.get("reviewed"):
                    continue
            elif (
                row.get("tag") == old_rows.get(row["id"], {}).get("tag")
                and old_rows.get(row["id"], {}).get("tag_source") in MANUAL_TAG_SOURCES
            ):
                continue
            grouped[norm_text(row["latin"])].append(row)

        if not grouped:
            return 0

        with self.lock:
            data = self.snapshot()
            count = 0
            project_key = project.get("restored_from", {}).get("id") or project["project_id"]
            for latin, rows in grouped.items():
                mem_id = pair_key(latin, host)
                memory = data["memories"].get(mem_id)
                if memory and project_key in memory.get("observations", {}):
                    continue
                tag = self._choose_memory_tag(project, latin, rows, seed)
                if not memory:
                    memory = {
                        "id": mem_id,
                        "latin": rows[0]["latin"].strip(),
                        "host": host,
                        "created": now_iso(),
                        "observations": {},
                        "active": True,
                    }
                tag_counts = dict(collections.Counter(r["tag"] for r in rows))
                memory["observations"][project_key] = {
                    "tag": tag,
                    "time": project.get("modified") or now_iso(),
                    "distribution": tag_counts,
                }
                memory.update(tag=tag, updated=now_iso(), source_project=project_key, manual_default=False)
                data["memories"][mem_id] = memory
                count += 1
            if count:
                data["audit"].append({"time": now_iso(), "action": "保存宿主标注记忆", "count": count})
                self.write(data)
            return count

    @staticmethod
    def _choose_memory_tag(
        project: Dict[str, Any],
        latin: str,
        rows: List[Dict[str, Any]],
        seed: bool,
    ) -> str:
        anchor_id = project.get("tag_sync_done", {}).get(latin, {}).get("row_id")
        chosen = next((r for r in rows if r["id"] == anchor_id), None)
        if chosen:
            return str(chosen["tag"])
        tags = collections.Counter(r["tag"] for r in rows)
        if len(tags) > 1 and seed:
            ranking = tags.most_common()
            if len(ranking) == 1 or ranking[0][1] > ranking[1][1]:
                return str(ranking[0][0])
            return "待判断"
        return str(rows[0]["tag"])

    def apply_memory(
        self,
        project: Dict[str, Any],
        host: str,
        old_host: str = "",
        old: Optional[Dict[str, Any]] = None,
    ) -> int:
        count = 0
        switching = old is not None and norm_text(host) != norm_text(old_host)
        for row in project["rows"]:
            if project["groups"][row["group"]]["scope"] != "include" or not row.get("included", True):
                continue
            if row.get("tag_source") in MANUAL_TAG_SOURCES:
                continue
            if row.get("reviewed") and not (switching and row.get("tag_source") == "历史记忆"):
                continue
            memory = self.memory(row.get("latin", ""), host)
            if memory:
                mem_tag = normalize_tag(memory["tag"])
                if (
                    row.get("tag_source") != "历史记忆"
                    or row.get("tag_memory", {}).get("id") != memory["id"]
                    or row.get("tag") != mem_tag
                ):
                    row.update(
                        tag=mem_tag,
                        tag_source="历史记忆",
                        tag_memory={
                            "id": memory["id"],
                            "host": memory["host"],
                            "tag": mem_tag,
                            "updated": memory["updated"],
                        },
                        reviewed=False,
                    )
                    row.pop("tag_advice", None)
                    count += 1
            elif not memory and switching and row.get("tag_source") == "历史记忆":
                row.update(tag="待判断", tag_source="auto", reviewed=False)
                row.pop("tag_memory", None)
        return count

    def merge_external(self, external_data: Dict[str, Any]) -> Dict[str, int]:
        """无损合并旧目录的本地病原记录与宿主记忆（不覆盖已有较新记录）。"""
        with self.lock:
            current = self.snapshot()
            rec_added = 0
            mem_added = 0
            for key, rec in (external_data.get("records") or {}).items():
                if not isinstance(rec, dict):
                    continue
                if key not in current["records"]:
                    current["records"][key] = rec
                    rec_added += 1
            for key, mem in (external_data.get("memories") or {}).items():
                if not isinstance(mem, dict):
                    continue
                if key not in current["memories"]:
                    current["memories"][key] = mem
                    mem_added += 1
            if rec_added or mem_added:
                current["audit"].append(
                    {
                        "time": now_iso(),
                        "action": "合并旧目录病原资料与标注记忆",
                        "records": rec_added,
                        "memories": mem_added,
                    }
                )
                self.write(current)
            return {"records_merged": rec_added, "memories_merged": mem_added}
