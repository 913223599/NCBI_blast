# -*- coding: utf-8 -*-
"""
生工 16S 订单样本明细清单 (.sangon_order_manifest.json) 与本地序号缺口推断服务。

职责：
1. 原子读写订单目录下的真实样本明细清单（来自生工官网订单详情页）；
2. 按表格行文本与禁用态解析送测总数、成功数、失败样本及原因、处理中数量；
3. 在未同步真实明细时，基于本地文件名或 CSV 查询序列中的 -序号 推断缺口（仅标疑似缺号）。
"""
import json
import logging
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

logger = logging.getLogger(__name__)

SANGON_ORDER_MANIFEST_NAME = ".sangon_order_manifest.json"
MANIFEST_STATUS_LABELS = ("测序失败", "处理中")

_FILE_SAMPLE_NO_RE = re.compile(r"_-(\d+)(?:\.\d+)?(?:\.(?:ab1|abi|fasta|fa|fas|fna|seq|csv))?$", re.IGNORECASE)
_QUERY_SAMPLE_NO_RE = re.compile(r"^-(\d+)$")
_CELL_SAMPLE_NO_RE = re.compile(r"(?:^|[^\d])(-(\d+))(?:[^\d]|$)")
_BARCODE_RE = re.compile(r"^\d{10,20}$")

_FAILED_KEYWORDS = (
    "失败",
    "中止",
    "终止",
    "无信号",
    "双峰",
    "套峰",
    "未通过",
    "异常",
    "不合格",
    "取消",
    "退单",
    "无结果",
    "没结果",
    "信号弱",
    "杂峰",
)
_PENDING_KEYWORDS = (
    "重测",
    "补测",
    "待测",
    "测序中",
    "处理中",
    "排队",
    "未上传",
    "进行中",
    "等待",
    "生成中",
)
_SUCCEEDED_KEYWORDS = (
    "已完成",
    "已上传",
    "测序成功",
    "成功",
    "正常",
    "已出结果",
    "可下载",
)


def manifest_path_for(order_dir: Path) -> Path:
    return Path(order_dir) / SANGON_ORDER_MANIFEST_NAME


def _extract_sample_int(raw: str) -> Optional[int]:
    text = str(raw or "").strip()
    if not text:
        return None
    m_q = _QUERY_SAMPLE_NO_RE.match(text)
    if m_q:
        val = int(m_q.group(1))
        return val if val > 0 else None
    m_f = _FILE_SAMPLE_NO_RE.search(text)
    if m_f:
        val = int(m_f.group(1))
        return val if val > 0 else None
    return None


def _extract_row_sample_no(cells: Sequence[str], fallback_index: int) -> str:
    for cell in cells:
        txt = str(cell or "").strip()
        if not txt or _BARCODE_RE.match(txt):
            continue
        m_q = _QUERY_SAMPLE_NO_RE.match(txt)
        if m_q:
            return f"-{int(m_q.group(1))}"
        m_cell = _CELL_SAMPLE_NO_RE.search(txt)
        if m_cell:
            return f"-{int(m_cell.group(2))}"
    if cells:
        first = str(cells[0] or "").strip()
        if first.isdigit() and int(first) > 0:
            return f"-{int(first)}"
    return f"-{fallback_index}"


def _extract_row_barcode(cells: Sequence[str]) -> str:
    for cell in cells:
        txt = str(cell or "").strip()
        if _BARCODE_RE.match(txt):
            return txt
    return ""


def _classify_row_status(
    row_text: str,
    *,
    disabled: bool,
) -> tuple[str, str, str]:
    """根据行文本和 checkbox 禁用态返回 (status, status_text, reason)。"""
    status_text = ""
    reason = ""
    low_tokens = [tok.strip() for tok in row_text.split("|") if tok.strip()]

    matched_fail = ""
    matched_pending = ""
    matched_ok = ""

    for tok in low_tokens:
        if not matched_fail and any(kw in tok for kw in _FAILED_KEYWORDS):
            matched_fail = tok
        elif not matched_pending and any(kw in tok for kw in _PENDING_KEYWORDS):
            matched_pending = tok
        elif not matched_ok and any(kw in tok for kw in _SUCCEEDED_KEYWORDS):
            matched_ok = tok

    if matched_fail:
        status_text = matched_fail
        reason = _pick_reason_token(low_tokens, matched_fail)
        return "failed", status_text, reason
    if matched_pending:
        status_text = matched_pending
        reason = _pick_reason_token(low_tokens, matched_pending)
        return "pending", status_text, reason
    if matched_ok and not disabled:
        return "succeeded", matched_ok, ""
    if disabled:
        return "pending", matched_ok or "不可下载", ""
    return "succeeded", matched_ok or "可下载", ""


def _pick_reason_token(tokens: Sequence[str], primary_status: str) -> str:
    for tok in tokens:
        if tok == primary_status or tok.isdigit() or _BARCODE_RE.match(tok):
            continue
        if _QUERY_SAMPLE_NO_RE.match(tok) or _CELL_SAMPLE_NO_RE.search(tok):
            continue
        if any(kw in tok for kw in ("失败", "无信号", "双峰", "套峰", "中止", "杂峰", "信号弱", "异常", "未通过", "退单")):
            return tok
    return ""


def parse_order_sample_rows(
    order_no: str,
    raw_rows: Sequence[Dict[str, Any]],
    *,
    synced_at: Optional[str] = None,
) -> Dict[str, Any]:
    """将从生工订单详情页提取的表格行归一化为样本明细 manifest 结构。"""
    samples: List[Dict[str, str]] = []
    succeeded = 0
    failed = 0
    pending = 0

    for idx, raw in enumerate(raw_rows, start=1):
        cells = [str(c or "").strip() for c in (raw.get("cells") or []) if str(c or "").strip()]
        if not cells:
            continue
        disabled = bool(raw.get("disabled", False))
        explicit_status = str(raw.get("status_text") or "").strip()
        explicit_reason = str(raw.get("reason") or "").strip()
        explicit_no = str(raw.get("sample_no") or "").strip()
        explicit_barcode = str(raw.get("barcode") or "").strip()

        sample_no = explicit_no or _extract_row_sample_no(cells, idx)
        barcode = explicit_barcode or _extract_row_barcode(cells)
        joined = " | ".join([c for c in (explicit_status, explicit_reason, *cells) if c])
        status, status_text, inferred_reason = _classify_row_status(joined, disabled=disabled)
        reason = explicit_reason or inferred_reason

        if status == "succeeded":
            succeeded += 1
        elif status == "failed":
            failed += 1
        else:
            pending += 1

        samples.append(
            {
                "sample_no": sample_no,
                "barcode": barcode,
                "status": status,
                "status_text": status_text,
                "reason": reason,
            }
        )

    samples.sort(key=_sample_item_sort_key)
    return {
        "version": 1,
        "source": "order_page",
        "order_no": str(order_no or "").strip(),
        "synced_at": synced_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "submitted_total": len(samples),
        "succeeded_count": succeeded,
        "failed_count": failed,
        "pending_count": pending,
        "samples": samples,
    }


def _sample_item_sort_key(item: Dict[str, str]) -> tuple[int, int, str]:
    no = _extract_sample_int(item.get("sample_no", ""))
    if no is not None:
        return (0, no, item.get("sample_no", ""))
    return (1, 0, item.get("sample_no", ""))


def sort_sangon_query_key(query_title: str) -> tuple[int, int, str]:
    """按查询序列 -<序号> 数字升序排序，无数字序号的排在末尾保持字典序。"""
    text = str(query_title or "").strip()
    no = _extract_sample_int(text)
    if no is not None:
        return (0, no, text)
    return (1, 0, text)


def is_manifest_status_row(latin_val: str) -> bool:
    """判断 CSV 行是否为来自生工原始明细的测序失败/处理中占位行。"""
    return str(latin_val or "").strip() in MANIFEST_STATUS_LABELS


def build_manifest_failed_csv_row(
    sample: Dict[str, Any],
    headers: Sequence[str],
    *,
    original_code: str = "",
) -> Dict[str, str]:
    """将 manifest 中的失败/处理中样本格式化为与前端表格一致的 CSV 行字典。"""
    status = str(sample.get("status") or "failed").strip()
    status_label = "处理中" if status == "pending" else "测序失败"
    detail_text = str(sample.get("reason") or sample.get("status_text") or status_label).strip()
    sno = str(sample.get("sample_no") or "").strip()
    ocode = str(original_code or sample.get("original_code") or "").strip()
    row: Dict[str, str] = {}
    for h in headers:
        col = str(h or "").strip()
        if col == "原始编号":
            row[col] = ocode
        elif col == "查询序列":
            row[col] = sno
        elif col == "鉴定物种(中文翻译)":
            row[col] = detail_text
        elif col == "原始鉴定物种(拉丁文)":
            row[col] = status_label
        elif col in ("分类/菌株信息", "基因/序列库", "详细标题"):
            row[col] = ""
        else:
            row[col] = "-"
    return row


def save_order_manifest(order_dir: Path, manifest: Dict[str, Any]) -> Path:
    """将订单样本明细原子写入 <order_dir>/.sangon_order_manifest.json（UTF-8）。"""
    target = manifest_path_for(order_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".sangon_manifest_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(payload)
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return target


def load_order_manifest(order_dir: Path) -> Optional[Dict[str, Any]]:
    """读取订单目录下已同步的真实样本明细，不存在或损坏时返回 None。"""
    target = manifest_path_for(order_dir)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        samples = raw.get("samples")
        if not isinstance(samples, list):
            return None
        if int(raw.get("submitted_total") or 0) <= 0 and len(samples) == 0:
            return None
        return raw
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        logger.warning("读取生工订单样本明细失败 (%s): %s", target, exc)
        return None


def infer_missing_sample_nos(identifiers: Iterable[str]) -> Dict[str, Any]:
    """根据本地文件名或查询序列号中的 -序号 推断 1..max 区间缺口（不含末尾未知失败）。"""
    nums: set[int] = set()
    for ident in identifiers:
        val = _extract_sample_int(ident)
        if val is not None:
            nums.add(val)
    if not nums:
        return {"present_count": 0, "min_no": 0, "max_no": 0, "missing_sample_nos": []}
    max_no = max(nums)
    min_no = min(nums)
    missing = [f"-{i}" for i in range(1, max_no + 1) if i not in nums]
    return {
        "present_count": len(nums),
        "min_no": min_no,
        "max_no": max_no,
        "missing_sample_nos": missing,
    }


def load_manifest_original_codes(order_dir: Path) -> Dict[str, str]:
    """从订单 manifest 读取非空的 {sample_no: original_code} 映射，便于重新同步时保留。"""
    manifest = load_order_manifest(order_dir)
    if manifest is None:
        return {}
    mapping: Dict[str, str] = {}
    for sample in manifest.get("samples") or []:
        if not isinstance(sample, dict):
            continue
        sno = str(sample.get("sample_no") or "").strip()
        ocode = str(sample.get("original_code") or "").strip()
        if sno and ocode:
            mapping[sno] = ocode
    return mapping


def merge_manifest_original_codes(
    manifest: Dict[str, Any],
    original_codes: Dict[str, str],
) -> Dict[str, Any]:
    """将既有的 {sample_no: original_code} 合并回新抓取的 manifest（不覆盖已有新值）。"""
    clean_map = {
        str(k or "").strip(): str(v or "").strip()
        for k, v in (original_codes or {}).items()
        if str(k or "").strip() and str(v or "").strip()
    }
    if not clean_map:
        return manifest
    for sample in manifest.get("samples") or []:
        if not isinstance(sample, dict):
            continue
        sno = str(sample.get("sample_no") or "").strip()
        if sno and not str(sample.get("original_code") or "").strip() and sno in clean_map:
            sample["original_code"] = clean_map[sno]
    return manifest


def update_manifest_original_codes(
    order_dir: Path,
    original_codes: Dict[str, str],
) -> int:
    """将用户编辑的原始编号持久化到订单 manifest 对应样本记录中。"""
    manifest = load_order_manifest(order_dir)
    if manifest is None:
        return 0
    clean_updates = {
        str(k or "").strip(): str(v or "").strip()
        for k, v in (original_codes or {}).items()
        if str(k or "").strip()
    }
    if not clean_updates:
        return 0
    updated = 0
    for sample in manifest.get("samples") or []:
        if not isinstance(sample, dict):
            continue
        sno = str(sample.get("sample_no") or "").strip()
        if sno and sno in clean_updates:
            new_val = clean_updates[sno]
            if str(sample.get("original_code") or "") != new_val:
                sample["original_code"] = new_val
                updated += 1
    if updated > 0:
        save_order_manifest(order_dir, manifest)
    return updated


def summarize_order_sample_manifest(
    order_dir: Path,
    *,
    retrieved_identifiers: Iterable[str],
    fallback_succeeded_count: int,
) -> Dict[str, Any]:
    """聚合订单展示所需的真实失败统计或本地疑似缺号统计字段。"""
    manifest = load_order_manifest(order_dir)
    if manifest is not None:
        raw_samples = [s for s in (manifest.get("samples") or []) if isinstance(s, dict)]
        failed_samples = [
            {
                "sample_no": str(s.get("sample_no") or ""),
                "status": str(s.get("status") or "failed"),
                "status_text": str(s.get("status_text") or ""),
                "reason": str(s.get("reason") or ""),
                "original_code": str(s.get("original_code") or ""),
            }
            for s in raw_samples
            if str(s.get("status") or "") in ("failed", "pending")
        ]
        submitted_total = int(manifest.get("submitted_total") or len(raw_samples))
        raw_succeeded = manifest.get("succeeded_count")
        succeeded_count = (
            int(raw_succeeded)
            if isinstance(raw_succeeded, (int, str)) and str(raw_succeeded).strip()
            else sum(1 for s in raw_samples if str(s.get("status") or "") == "succeeded")
        )
        raw_failed = manifest.get("failed_count")
        failed_count = (
            int(raw_failed)
            if isinstance(raw_failed, (int, str)) and str(raw_failed).strip()
            else sum(1 for s in raw_samples if str(s.get("status") or "") == "failed")
        )
        raw_pending = manifest.get("pending_count")
        pending_count = (
            int(raw_pending)
            if isinstance(raw_pending, (int, str)) and str(raw_pending).strip()
            else sum(1 for s in raw_samples if str(s.get("status") or "") == "pending")
        )
        return {
            "sample_manifest_source": "order_page",
            "manifest_synced_at": str(manifest.get("synced_at") or ""),
            "submitted_total": submitted_total,
            "succeeded_count": succeeded_count,
            "failed_count": failed_count,
            "pending_count": pending_count,
            "missing_count": 0,
            "failed_samples": failed_samples,
            "missing_sample_nos": [],
            "expected_sample_span": 0,
        }

    inferred = infer_missing_sample_nos(retrieved_identifiers)
    missing_nos: List[str] = list(inferred["missing_sample_nos"])
    return {
        "sample_manifest_source": "inferred_gap" if missing_nos else "none",
        "manifest_synced_at": "",
        "submitted_total": 0,
        "succeeded_count": fallback_succeeded_count,
        "failed_count": 0,
        "pending_count": 0,
        "missing_count": len(missing_nos),
        "failed_samples": [],
        "missing_sample_nos": missing_nos,
        "expected_sample_span": int(inferred["max_no"]),
    }
