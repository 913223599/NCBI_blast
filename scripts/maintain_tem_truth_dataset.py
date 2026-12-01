# -*- coding: utf-8 -*-
"""
TEM 电镜尾长标准真值表 (tem_truth.tsv) 校验、文献检索与 NCBI 序列获取维护工具。

职责（T2.3 / T2.4 / T3.1 数据获取与维护专项轨道）：
1. validate_tem_truth_tsv: 严格校验格式、DOI、无重复、以及与冻结盲测集 Suite E 的零重叠；
2. fetch_tem_truth_genomes: 从 NCBI Entrez E-utilities 拉取真值表对应的完整基因组 FASTA 并生成 SHA256 清单（支持断点续传）；
3. search_europepmc_tem_candidates / fetch_europepmc_fulltext_xml / search_ncbi_nuccore: 辅助从公开文献与 NCBI 核查并扩充带 DOI 的 TEM 数据。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.http_guard import build_safe_request, safe_urlopen  # noqa: E402

DEFAULT_TSV_PATH = PROJECT_ROOT / "tests" / "fixtures" / "phage_structure" / "tem_truth.tsv"
DEFAULT_SUITE_E_MANIFEST = PROJECT_ROOT / "tests" / "fixtures" / "phage_structure" / "suite_e_manifest.json"
DEFAULT_GENOME_OUT_DIR = PROJECT_ROOT / "data" / "validation" / "tem_truth_genomes"

TEM_TRUTH_HEADERS: tuple[str, ...] = (
    "suite",
    "name",
    "accession",
    "morphotype",
    "tem_nm",
    "tem_range",
    "state",
    "includes_baseplate",
    "method",
    "doi",
    "verification_status",
    "notes",
)
VALID_MORPHOTYPES = frozenset({"Myoviridae-like", "Siphoviridae-like", "Podoviridae-like", "Non-tailed"})
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_HEADERS = {
    "User-Agent": "NCBI-Bio-Station/2.1 (TEM-Truth-Maintainer)",
    "Accept": "application/json, text/plain, application/xml, */*",
}


def _strip_acc_version(acc: str) -> str:
    return acc.strip().split(".")[0].upper()


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, target)


def validate_tem_truth_tsv(
    tsv_path: Path = DEFAULT_TSV_PATH,
    suite_e_manifest_path: Path = DEFAULT_SUITE_E_MANIFEST,
) -> Dict[str, Any]:
    """校验 TEM 真值表规范、DOI 合法性、基线行不变性与 Suite E 零交集约束。"""
    errors: List[str] = []
    if not tsv_path.is_file():
        return {
            "valid": False,
            "total_rows": 0,
            "verified_count": 0,
            "unverified_count": 0,
            "suite_counts": {},
            "by_morphotype": {},
            "verified_by_morphotype": {},
            "errors": [f"未找到真值表文件: {tsv_path}"],
            "unverified_rows": [],
        }

    suite_e_accs: set[str] = set()
    if suite_e_manifest_path.is_file():
        try:
            manifest_data = json.loads(suite_e_manifest_path.read_text(encoding="utf-8"))
            for item in manifest_data.get("entries", []):
                acc = str(item.get("acc") or "").strip()
                if acc:
                    suite_e_accs.add(_strip_acc_version(acc))
        except Exception as exc:
            errors.append(f"读取 Suite E manifest 失败: {exc}")
    else:
        errors.append(f"缺失 Suite E 冻结清单: {suite_e_manifest_path}")

    with tsv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        actual_headers = tuple(reader.fieldnames or ())
        if actual_headers != TEM_TRUTH_HEADERS:
            errors.append(f"表头不匹配: 期望 {TEM_TRUTH_HEADERS}, 实际 {actual_headers}")
            return {
                "valid": False,
                "total_rows": 0,
                "verified_count": 0,
                "unverified_count": 0,
                "suite_counts": {},
                "by_morphotype": {},
                "verified_by_morphotype": {},
                "errors": errors,
                "unverified_rows": [],
            }
        rows = list(reader)

    seen_accs: set[str] = set()
    suite_counts: Counter[str] = Counter()
    morph_counts: Counter[str] = Counter()
    verified_morph_counts: Counter[str] = Counter()
    verified_count = 0
    unverified_rows: List[Dict[str, str]] = []

    for idx, row in enumerate(rows, start=2):
        suite = (row.get("suite") or "").strip()
        name = (row.get("name") or "").strip()
        acc = (row.get("accession") or "").strip()
        morph = (row.get("morphotype") or "").strip()
        status = (row.get("verification_status") or "").strip()
        state = (row.get("state") or "").strip()
        doi = (row.get("doi") or "").strip()

        suite_counts[suite] += 1
        morph_counts[morph] += 1

        if not acc:
            errors.append(f"第 {idx} 行 ({name}) 缺失 accession")
            continue
        acc_norm = _strip_acc_version(acc)
        if acc_norm in seen_accs:
            errors.append(f"第 {idx} 行 accession 重复: {acc}")
        seen_accs.add(acc_norm)

        if acc_norm in suite_e_accs:
            errors.append(f"第 {idx} 行 accession 与冻结盲测集 Suite E 重叠: {acc}")

        if morph not in VALID_MORPHOTYPES:
            errors.append(f"第 {idx} 行 ({acc}) morphotype 非法: {morph}")

        try:
            tem_val = float(row.get("tem_nm") or 0)
            if tem_val <= 0:
                errors.append(f"第 {idx} 行 ({acc}) tem_nm 必须大于 0: {tem_val}")
        except ValueError:
            errors.append(f"第 {idx} 行 ({acc}) tem_nm 非法数字: {row.get('tem_nm')}")

        if status == "verified":
            verified_count += 1
            verified_morph_counts[morph] += 1
            if state != "extended":
                errors.append(f"第 {idx} 行 ({acc}) verified 记录 state 必须为 extended: {state}")
            if not _DOI_RE.match(doi):
                errors.append(f"第 {idx} 行 ({acc}) verified 记录 DOI 格式非法: {doi!r}")
        else:
            unverified_rows.append({"name": name, "accession": acc, "suite": suite, "notes": (row.get("notes") or "").strip()})

    if suite_counts.get("suite_b", 0) != 30:
        errors.append(f"基线 suite_b 数量必须保持 30，当前为 {suite_counts.get('suite_b', 0)}")
    if suite_counts.get("suite_d", 0) != 22:
        errors.append(f"基线 suite_d 数量必须保持 22，当前为 {suite_counts.get('suite_d', 0)}")

    return {
        "valid": len(errors) == 0,
        "total_rows": len(rows),
        "verified_count": verified_count,
        "unverified_count": len(rows) - verified_count,
        "suite_counts": dict(suite_counts),
        "by_morphotype": dict(morph_counts),
        "verified_by_morphotype": dict(verified_morph_counts),
        "errors": errors,
        "unverified_rows": unverified_rows,
    }


def _parse_fasta_bp_len(fasta_text: str) -> int:
    return sum(
        len(line.strip())
        for line in fasta_text.splitlines()
        if line.strip() and not line.startswith(">")
    )


def fetch_tem_truth_genomes(
    tsv_path: Path = DEFAULT_TSV_PATH,
    out_dir: Path = DEFAULT_GENOME_OUT_DIR,
    *,
    verified_only: bool = True,
    limit: int = 0,
    sleep_sec: float = 0.4,
) -> Dict[str, Any]:
    """从 NCBI Entrez 拉取真值表对应噬菌体基因组 FASTA 并更新 SHA256 清单。"""
    if not tsv_path.is_file():
        raise FileNotFoundError(f"未找到真值表文件: {tsv_path}")

    out_dir.mkdir(parents=True, exist_ok=True)
    with tsv_path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))

    targets = [
        r for r in rows
        if (not verified_only or (r.get("verification_status") or "").strip() == "verified")
    ]
    if limit > 0:
        targets = targets[:limit]

    downloaded = 0
    skipped = 0
    failed: List[Dict[str, str]] = []
    manifest_entries: List[Dict[str, Any]] = []

    for row in targets:
        acc = (row.get("accession") or "").strip()
        name = (row.get("name") or "").strip()
        if not acc:
            continue
        dest_fa = out_dir / f"{acc}.fasta"

        if dest_fa.is_file() and dest_fa.stat().st_size >= 5000:
            raw_text = dest_fa.read_text(encoding="utf-8", errors="ignore")
            bp_len = _parse_fasta_bp_len(raw_text)
            if raw_text.lstrip().startswith(">") and bp_len >= 5000:
                skipped += 1
                manifest_entries.append({
                    "accession": acc,
                    "name": name,
                    "morphotype": (row.get("morphotype") or "").strip(),
                    "bp_length": bp_len,
                    "sha256": hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
                    "file": dest_fa.name,
                })
                continue

        params = urllib.parse.urlencode({
            "db": "nuccore",
            "id": acc,
            "rettype": "fasta",
            "retmode": "text",
        })
        url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?{params}"
        try:
            req = build_safe_request(url, headers=_HEADERS)
            with safe_urlopen(req, timeout=30.0) as resp:
                fasta_text = resp.read().decode("utf-8", errors="replace")
            bp_len = _parse_fasta_bp_len(fasta_text)
            if not fasta_text.lstrip().startswith(">") or bp_len < 5000:
                failed.append({"accession": acc, "name": name, "reason": f"返回序列无效或过短 ({bp_len} bp)"})
                continue
            _atomic_write_text(dest_fa, fasta_text)
            downloaded += 1
            manifest_entries.append({
                "accession": acc,
                "name": name,
                "morphotype": (row.get("morphotype") or "").strip(),
                "bp_length": bp_len,
                "sha256": hashlib.sha256(fasta_text.encode("utf-8")).hexdigest(),
                "file": dest_fa.name,
            })
        except Exception as exc:
            failed.append({"accession": acc, "name": name, "reason": str(exc)})
        if sleep_sec > 0:
            time.sleep(sleep_sec)

    manifest_path = out_dir / "manifest.json"
    _atomic_write_text(
        manifest_path,
        json.dumps(
            {
                "source_tsv": str(tsv_path),
                "total_ready": len(manifest_entries),
                "genomes": manifest_entries,
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return {
        "downloaded": downloaded,
        "skipped": skipped,
        "failed": failed,
        "total_ready": len(manifest_entries),
        "manifest_path": str(manifest_path),
    }


def search_europepmc_tem_candidates(query: str, page_size: int = 25) -> List[Dict[str, Any]]:
    """查询 Europe PMC 开放获取全文文献，返回带 DOI/PMCID 的候选记录。"""
    params = urllib.parse.urlencode({
        "query": query,
        "resultType": "core",
        "format": "json",
        "pageSize": page_size,
    })
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{params}"
    req = build_safe_request(url, headers=_HEADERS)
    with safe_urlopen(req, timeout=25.0) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    results = data.get("resultList", {}).get("result", [])
    return [
        {
            "pmcid": item.get("pmcid") or "",
            "doi": item.get("doi") or "",
            "title": item.get("title") or "",
            "journal": item.get("journalTitle") or "",
            "year": item.get("pubYear") or "",
            "abstract": item.get("abstractText") or "",
        }
        for item in results
    ]


def fetch_europepmc_fulltext_xml(pmcid: str) -> str:
    """获取 Europe PMC 开放获取文章的完整 XML 文本用于人工/半自动核对。"""
    clean_id = pmcid.strip().upper()
    if not clean_id.startswith("PMC"):
        raise ValueError(f"非法的 PMCID: {pmcid!r}")
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{clean_id}/fullTextXML"
    req = build_safe_request(url, headers=_HEADERS)
    with safe_urlopen(req, timeout=30.0) as resp:
        return resp.read().decode("utf-8", errors="replace")


def search_ncbi_nuccore(term: str, retmax: int = 10) -> List[Dict[str, Any]]:
    """检索 NCBI nuccore 数据库返回精确 Accession 与序列长度元数据。"""
    esearch_params = urllib.parse.urlencode({"db": "nuccore", "term": term, "retmode": "json", "retmax": retmax})
    esearch_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?{esearch_params}"
    req = build_safe_request(esearch_url, headers=_HEADERS)
    with safe_urlopen(req, timeout=20.0) as resp:
        id_list = json.loads(resp.read().decode("utf-8", errors="replace")).get("esearchresult", {}).get("idlist", [])
    if not id_list:
        return []
    sum_params = urllib.parse.urlencode({"db": "nuccore", "id": ",".join(id_list), "retmode": "json"})
    sum_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?{sum_params}"
    req_sum = build_safe_request(sum_url, headers=_HEADERS)
    with safe_urlopen(req_sum, timeout=20.0) as resp:
        result_map = json.loads(resp.read().decode("utf-8", errors="replace")).get("result", {})
    out: List[Dict[str, Any]] = []
    for uid in id_list:
        item = result_map.get(uid)
        if isinstance(item, dict):
            out.append({
                "uid": uid,
                "accession": item.get("accessionversion") or item.get("caption") or "",
                "title": item.get("title") or "",
                "slen": int(item.get("slen") or 0),
                "completeness": item.get("completeness") or "",
            })
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="TEM 标准真值数据集校验与获取工具")
    parser.add_argument("--tsv", type=Path, default=DEFAULT_TSV_PATH, help="tem_truth.tsv 路径")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_SUITE_E_MANIFEST, help="Suite E 清单路径")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_GENOME_OUT_DIR, help="FASTA 缓存目录")
    parser.add_argument("--validate", action="store_true", help="校验 TSV 完整性和约束")
    parser.add_argument("--audit", action="store_true", help="打印 verified 计数与待核实清单")
    parser.add_argument("--fetch", action="store_true", help="从 NCBI 拉取 verified 样本 FASTA")
    parser.add_argument("--limit", type=int, default=0, help="拉取条数上限 (0 为全量)")
    args = parser.parse_args()

    if not (args.validate or args.audit or args.fetch):
        args.validate = True
        args.audit = True

    if args.validate or args.audit:
        report = validate_tem_truth_tsv(args.tsv, args.manifest)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not report["valid"]:
            return 1

    if args.fetch:
        fetch_res = fetch_tem_truth_genomes(args.tsv, args.out_dir, verified_only=True, limit=args.limit)
        print(json.dumps(fetch_res, ensure_ascii=False, indent=2))
        if fetch_res["failed"]:
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
