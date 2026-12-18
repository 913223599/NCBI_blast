# -*- coding: utf-8 -*-
"""
PhageScope 2.1 统一 SQLite 元数据索引与旧版向后兼容查询服务。

职责边界：
1. 将 PhageScope 6 大高质量数据源（RefSeq / Genbank / PhagesDB / EMBL / DDBJ / TemPhD）的
   蛋白注释表、50 列 ICTV MSL41 噬菌体元数据、AMR/VF/Acr 安全标记、vOTU 物种簇与
   PhaRBP 受体结合蛋白清单原子化编入单一 `phagescope_meta.sqlite`；
2. 对旧版本升级而来的本地目录（仅 3 库、9 列旧表、无 SQLite / vOTU / PhaRBP）提供
   透明降级读取，确保软件不失效；
3. 提供统一的健康与升级状态检测，驱动界面给出直白的增量补齐提示。
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger("core.bio_services.phagescope_index")

PHAGESCOPE_RELEASE = "2.1"
PHAGESCOPE_SCHEMA_VERSION = 2
PHAGESCOPE_SQLITE_NAME = "phagescope_meta.sqlite"

CORE_DATASETS: Tuple[str, ...] = ("RefSeq", "Genbank", "PhagesDB", "EMBL", "DDBJ", "TemPhD")
LEGACY_DATASETS: Tuple[str, ...] = ("RefSeq", "Genbank", "PhagesDB")

_SQLITE_BATCH_SIZE = 500
_UNANNOTATED_TOKENS = frozenset({
    "",
    "-",
    "na",
    "n/a",
    "none",
    "unknown",
    "unknown function",
    "unknown protein",
    "hypothetical",
    "hypothetical protein",
    "conserved hypothetical protein",
    "uncharacterized protein",
    "putative protein",
    "phage protein",
    "bacteriophage protein",
})


def _is_unannotated_product(product: Optional[str]) -> bool:
    """判断蛋白功能描述是否为无实质意义的假定/未知占位词。"""
    text = (product or "").strip().lower()
    if text in _UNANNOTATED_TOKENS:
        return True
    return text.startswith("hypothetical protein") or text.startswith("uncharacterized protein")


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        text = str(val).strip()
        return int(float(text)) if text else default
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        text = str(val).strip()
        return float(text) if text else default
    except (TypeError, ValueError):
        return default


def _first_present(row: Dict[str, Any], keys: Sequence[str]) -> str:
    """按候选列名顺序提取首个非空值（兼容不同数据集大小写列名差异）。"""
    for key in keys:
        raw = row.get(key)
        if raw is not None:
            text = str(raw).strip()
            if text:
                return text
    return ""


def _chunked(items: Sequence[str], size: int = _SQLITE_BATCH_SIZE) -> Iterable[Sequence[str]]:
    for idx in range(0, len(items), size):
        yield items[idx : idx + size]


def _detect_tsv_has_ictv(phage_meta_dir: Path) -> bool:
    """检查本地噬菌体元数据 TSV 是否已包含 ICTV MSL41 扩展列。"""
    if not phage_meta_dir.exists():
        return False
    for tsv_path in sorted(phage_meta_dir.glob("*.tsv")):
        try:
            with open(tsv_path, "r", encoding="utf-8", errors="ignore") as fh:
                header = fh.readline().strip().split("\t")
            if "ictv_id" in header and "species" in header:
                return True
        except OSError:
            continue
    return False


def _detect_local_datasets(phagescope_dir: Path) -> List[str]:
    """根据本地蛋白元数据或归档文件探测已具备的核心数据集。"""
    prot_meta_dir = phagescope_dir / "metadata" / "annotated_protein"
    present: List[str] = []
    for ds in CORE_DATASETS:
        low = ds.lower()
        has_meta = (prot_meta_dir / f"{low}_phage_annotated_protein_meta_data.tsv").exists()
        has_tar = (phagescope_dir / f"{ds}.tar.gz").exists()
        if has_meta or has_tar:
            present.append(ds)
    return present


def _init_sqlite_schema(conn: sqlite3.Connection) -> None:
    """创建 PhageScope 2.1 统一元数据表结构。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS proteins (
            protein_id TEXT PRIMARY KEY,
            phage_id TEXT NOT NULL DEFAULT '',
            product TEXT NOT NULL,
            classification TEXT NOT NULL DEFAULT 'general',
            gene_name TEXT NOT NULL DEFAULT '',
            phage_source TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS phages (
            phage_id TEXT PRIMARY KEY,
            phage_source TEXT NOT NULL DEFAULT '',
            length INTEGER NOT NULL DEFAULT 0,
            gc_content REAL NOT NULL DEFAULT 0.0,
            taxonomy TEXT NOT NULL DEFAULT '',
            completeness TEXT NOT NULL DEFAULT '',
            host TEXT NOT NULL DEFAULT '',
            lifestyle TEXT NOT NULL DEFAULT '',
            cluster TEXT NOT NULL DEFAULT '',
            subcluster TEXT NOT NULL DEFAULT '',
            ictv_id TEXT NOT NULL DEFAULT '',
            taxnode_id TEXT NOT NULL DEFAULT '',
            taxonomy_rank TEXT NOT NULL DEFAULT '',
            taxonomy_status TEXT NOT NULL DEFAULT '',
            realm TEXT NOT NULL DEFAULT '',
            kingdom TEXT NOT NULL DEFAULT '',
            phylum TEXT NOT NULL DEFAULT '',
            class_name TEXT NOT NULL DEFAULT '',
            order_name TEXT NOT NULL DEFAULT '',
            family TEXT NOT NULL DEFAULT '',
            subfamily TEXT NOT NULL DEFAULT '',
            genus TEXT NOT NULL DEFAULT '',
            species TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS safety_markers (
            marker_type TEXT NOT NULL,
            protein_id TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (marker_type, protein_id)
        );

        CREATE TABLE IF NOT EXISTS votu_members (
            accession TEXT PRIMARY KEY,
            votu_id TEXT NOT NULL,
            phage_id TEXT NOT NULL DEFAULT '',
            dataset TEXT NOT NULL DEFAULT '',
            length INTEGER NOT NULL DEFAULT 0,
            checkv_quality TEXT NOT NULL DEFAULT '',
            votu_size INTEGER NOT NULL DEFAULT 1,
            is_representative INTEGER NOT NULL DEFAULT 0,
            subcluster TEXT NOT NULL DEFAULT '',
            cluster TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS rbp_manifest (
            asset_id TEXT PRIMARY KEY,
            file_name TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            source_accession TEXT NOT NULL DEFAULT '',
            method TEXT NOT NULL DEFAULT '',
            seq_md5 TEXT NOT NULL DEFAULT '',
            seq_len INTEGER NOT NULL DEFAULT 0,
            plddt_mean REAL NOT NULL DEFAULT 0.0,
            chain_id TEXT NOT NULL DEFAULT '',
            mapped_protein_count INTEGER NOT NULL DEFAULT 0,
            in_phagescope TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS rbp_proteins (
            protein_id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL,
            seq_md5 TEXT NOT NULL,
            seq_len INTEGER NOT NULL DEFAULT 0,
            plddt_mean REAL NOT NULL DEFAULT 0.0,
            source TEXT NOT NULL DEFAULT 'PhaRP',
            method TEXT NOT NULL DEFAULT ''
        );
        """
    )


def _create_sqlite_indexes(conn: sqlite3.Connection) -> None:
    """在批量导入完成后统一构建二级索引以加快导入速度。"""
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_proteins_phage_id ON proteins(phage_id);
        CREATE INDEX IF NOT EXISTS idx_phages_host ON phages(host);
        CREATE INDEX IF NOT EXISTS idx_phages_genus ON phages(genus);
        CREATE INDEX IF NOT EXISTS idx_phages_family ON phages(family);
        CREATE INDEX IF NOT EXISTS idx_phages_species ON phages(species);
        CREATE INDEX IF NOT EXISTS idx_phages_lifestyle ON phages(lifestyle);
        CREATE INDEX IF NOT EXISTS idx_safety_protein_id ON safety_markers(protein_id);
        CREATE INDEX IF NOT EXISTS idx_votu_id ON votu_members(votu_id);
        CREATE INDEX IF NOT EXISTS idx_rbp_seq_md5 ON rbp_manifest(seq_md5);
        CREATE INDEX IF NOT EXISTS idx_rbp_proteins_asset ON rbp_proteins(asset_id);
        """
    )


def _ingest_proteins(conn: sqlite3.Connection, meta_dir: Path) -> Tuple[int, int]:
    """流式导入所有 annotated_protein/*.tsv 至 proteins 表，返回 (总扫描行, 有效注释入库行)。"""
    prot_dir = meta_dir / "annotated_protein"
    if not prot_dir.exists():
        return 0, 0
    raw_rows = 0
    inserted = 0
    batch: List[Tuple[str, str, str, str, str, str]] = []
    # 按核心高质量优先级顺序入库，INSERT OR IGNORE 确保 RefSeq/GenBank 优先保留
    ordered_files = _ordered_tsv_files(prot_dir)
    for tsv_path in ordered_files:
        with open(tsv_path, "r", encoding="utf-8", errors="ignore") as fh:
            reader = csv.DictReader(fh, delimiter="\t")
            for row in reader:
                raw_rows += 1
                pid = _first_present(row, ("Protein_ID", "Protein_id", "protein_id"))
                if not pid:
                    continue
                prod = _first_present(row, ("Product", "product"))
                if _is_unannotated_product(prod):
                    continue
                batch.append((
                    pid,
                    _first_present(row, ("Phage_ID", "phage_id")),
                    prod,
                    _first_present(row, ("Protein_classification", "classification")) or "general",
                    _first_present(row, ("Gene_name", "gene_name")),
                    _first_present(row, ("Phage_source", "Protein_source")),
                ))
                if len(batch) >= 20000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO proteins "
                        "(protein_id, phage_id, product, classification, gene_name, phage_source) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        batch,
                    )
                    inserted += len(batch)
                    batch.clear()
    if batch:
        conn.executemany(
            "INSERT OR IGNORE INTO proteins "
            "(protein_id, phage_id, product, classification, gene_name, phage_source) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            batch,
        )
        inserted += len(batch)
    actual_count = int(conn.execute("SELECT COUNT(*) FROM proteins").fetchone()[0])
    return raw_rows, actual_count


def _ingest_phages(conn: sqlite3.Connection, meta_dir: Path) -> Tuple[int, bool]:
    """流式导入所有 phage/*.tsv（兼容 9 列旧表与 50 列 ICTV MSL41 新表）。"""
    phage_dir = meta_dir / "phage"
    if not phage_dir.exists():
        return 0, False
    has_ictv = False
    batch: List[Tuple[Any, ...]] = []
    for tsv_path in _ordered_tsv_files(phage_dir):
        with open(tsv_path, "r", encoding="utf-8", errors="ignore") as fh:
            reader = csv.DictReader(fh, delimiter="\t")
            fieldnames = set(reader.fieldnames or [])
            if "ictv_id" in fieldnames and "species" in fieldnames:
                has_ictv = True
            for row in reader:
                pid = _first_present(row, ("Phage_ID", "phage_id"))
                if not pid:
                    continue
                batch.append((
                    pid,
                    _first_present(row, ("Phage_source",)),
                    _safe_int(row.get("Length")),
                    _safe_float(row.get("GC_content")),
                    _first_present(row, ("Taxonomy",)),
                    _first_present(row, ("Completeness",)),
                    _first_present(row, ("Host",)),
                    _first_present(row, ("Lifestyle",)),
                    _first_present(row, ("Cluster",)),
                    _first_present(row, ("Subcluster",)),
                    _first_present(row, ("ictv_id",)),
                    _first_present(row, ("taxnode_id",)),
                    _first_present(row, ("taxonomy_rank",)),
                    _first_present(row, ("taxonomy_status",)),
                    _first_present(row, ("realm",)),
                    _first_present(row, ("kingdom",)),
                    _first_present(row, ("phylum",)),
                    _first_present(row, ("class",)),
                    _first_present(row, ("order",)),
                    _first_present(row, ("family",)),
                    _first_present(row, ("subfamily",)),
                    _first_present(row, ("genus",)),
                    _first_present(row, ("species",)),
                ))
                if len(batch) >= 10000:
                    _flush_phage_batch(conn, batch)
                    batch.clear()
    if batch:
        _flush_phage_batch(conn, batch)
    actual_count = int(conn.execute("SELECT COUNT(*) FROM phages").fetchone()[0])
    return actual_count, has_ictv


def _flush_phage_batch(conn: sqlite3.Connection, batch: List[Tuple[Any, ...]]) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO phages ("
        "phage_id, phage_source, length, gc_content, taxonomy, completeness, host, lifestyle, "
        "cluster, subcluster, ictv_id, taxnode_id, taxonomy_rank, taxonomy_status, "
        "realm, kingdom, phylum, class_name, order_name, family, subfamily, genus, species"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        batch,
    )


def _ingest_safety(conn: sqlite3.Connection, meta_dir: Path) -> Dict[str, int]:
    """流式导入 AMR / VF / Acr 安全元数据至 safety_markers 表。"""
    specs = (
        ("amr", meta_dir / "amr", ("Protein_id", "Protein_ID"), ("Aligned_Protein_in_CARD", "ARO_Name", "Product")),
        ("vf", meta_dir / "virulent_factor", ("Protein_id", "Protein_ID"), ("Aligned_Protein_in_VFDB", "VF_Name", "Product")),
        ("acr", meta_dir / "anti_crispr", ("Protein_ID", "Protein_id"), ("Source", "Classification", "Acr_family")),
    )
    counts: Dict[str, int] = {"amr": 0, "vf": 0, "acr": 0}
    for marker_type, sub_dir, id_cols, desc_cols in specs:
        if not sub_dir.exists():
            continue
        batch: List[Tuple[str, str, str]] = []
        for tsv_path in sorted(sub_dir.glob("*.tsv")):
            with open(tsv_path, "r", encoding="utf-8", errors="ignore") as fh:
                reader = csv.DictReader(fh, delimiter="\t")
                for row in reader:
                    pid = _first_present(row, id_cols)
                    if not pid:
                        continue
                    detail = _first_present(row, desc_cols)
                    batch.append((marker_type, pid, detail))
                    if len(batch) >= 20000:
                        conn.executemany(
                            "INSERT OR IGNORE INTO safety_markers (marker_type, protein_id, detail) VALUES (?, ?, ?)",
                            batch,
                        )
                        batch.clear()
        if batch:
            conn.executemany(
                "INSERT OR IGNORE INTO safety_markers (marker_type, protein_id, detail) VALUES (?, ?, ?)",
                batch,
            )
        counts[marker_type] = int(
            conn.execute("SELECT COUNT(*) FROM safety_markers WHERE marker_type = ?", (marker_type,)).fetchone()[0]
        )
    return counts


def _ingest_votu(conn: sqlite3.Connection, meta_dir: Path) -> int:
    """流式导入 phagescope_votu_members.tsv.gz（或解压后的 .tsv）。"""
    votu_dir = meta_dir / "votu"
    gz_path = votu_dir / "phagescope_votu_members.tsv.gz"
    tsv_path = votu_dir / "phagescope_votu_members.tsv"
    if gz_path.exists():
        opener = lambda: gzip.open(gz_path, "rt", encoding="utf-8", errors="ignore")  # noqa: E731
    elif tsv_path.exists():
        opener = lambda: open(tsv_path, "r", encoding="utf-8", errors="ignore")  # noqa: E731
    else:
        return 0

    batch: List[Tuple[Any, ...]] = []
    with opener() as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        for row in reader:
            acc = _first_present(row, ("accession", "Phage_ID"))
            votu_id = _first_present(row, ("votu_id",))
            if not acc or not votu_id:
                continue
            is_rep = 1 if _first_present(row, ("is_representative",)).lower() in {"yes", "true", "1"} else 0
            batch.append((
                acc,
                votu_id,
                _first_present(row, ("phage_id",)),
                _first_present(row, ("dataset",)),
                _safe_int(row.get("length")),
                _first_present(row, ("checkv_quality",)),
                _safe_int(row.get("votu_size"), default=1),
                is_rep,
                _first_present(row, ("subcluster",)),
                _first_present(row, ("cluster",)),
            ))
            if len(batch) >= 25000:
                conn.executemany(
                    "INSERT OR REPLACE INTO votu_members ("
                    "accession, votu_id, phage_id, dataset, length, checkv_quality, "
                    "votu_size, is_representative, subcluster, cluster"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    batch,
                )
                batch.clear()
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO votu_members ("
            "accession, votu_id, phage_id, dataset, length, checkv_quality, "
            "votu_size, is_representative, subcluster, cluster"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            batch,
        )
    return int(conn.execute("SELECT COUNT(*) FROM votu_members").fetchone()[0])


def _ingest_rbp(conn: sqlite3.Connection, meta_dir: Path) -> int:
    """流式导入 PhaRBP 结构清单（phagescope_pharp_structures_MANIFEST.tsv）。"""
    rbp_path = meta_dir / "rbp" / "phagescope_pharp_structures_MANIFEST.tsv"
    if not rbp_path.exists():
        return 0
    batch: List[Tuple[Any, ...]] = []
    with open(rbp_path, "r", encoding="utf-8", errors="ignore") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        for row in reader:
            asset_id = _first_present(row, ("asset_id", "file_name"))
            if not asset_id:
                continue
            batch.append((
                asset_id,
                _first_present(row, ("file_name",)),
                _first_present(row, ("source",)),
                _first_present(row, ("source_accession",)),
                _first_present(row, ("method",)),
                _first_present(row, ("seq_md5",)).lower(),
                _safe_int(row.get("seq_len")),
                _safe_float(row.get("plddt_mean")),
                _first_present(row, ("chain_id",)),
                _safe_int(row.get("mapped_protein_count")),
                _first_present(row, ("in_phagescope",)),
            ))
            if len(batch) >= 15000:
                conn.executemany(
                    "INSERT OR REPLACE INTO rbp_manifest ("
                    "asset_id, file_name, source, source_accession, method, seq_md5, "
                    "seq_len, plddt_mean, chain_id, mapped_protein_count, in_phagescope"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    batch,
                )
                batch.clear()
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO rbp_manifest ("
            "asset_id, file_name, source, source_accession, method, seq_md5, "
            "seq_len, plddt_mean, chain_id, mapped_protein_count, in_phagescope"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            batch,
        )
    return int(conn.execute("SELECT COUNT(*) FROM rbp_manifest").fetchone()[0])


def _backfill_rbp_proteins(conn: sqlite3.Connection, phagescope_dir: Path) -> int:
    """
    通过氨基酸序列 MD5 指纹，将 `rbp_manifest` 回标到本地蛋白 FASTA，建立 `protein_id -> PhaRBP` 映射。

    这样新测序噬菌体跑 BLASTP 比对参考蛋白时（容许序列突变），只要命中已回标的参考蛋白，
    即可零额外比对耗时地识别候选受体结合蛋白（RBP）。
    """
    faa_path = phagescope_dir / "protein_fasta" / "phagescope_proteins.faa"
    if not faa_path.exists() or faa_path.stat().st_size == 0:
        return 0

    # 同一 seq_md5 若有多条预测结构，保留 pLDDT 最高的代表条目
    md5_map: Dict[str, Tuple[str, int, float, str, str]] = {}
    rows = conn.execute(
        "SELECT seq_md5, asset_id, seq_len, plddt_mean, source, method "
        "FROM rbp_manifest WHERE seq_md5 != '' ORDER BY plddt_mean DESC"
    ).fetchall()
    for seq_md5, asset_id, seq_len, plddt_mean, source, method in rows:
        key = str(seq_md5).lower()
        if key not in md5_map:
            md5_map[key] = (str(asset_id), int(seq_len or 0), float(plddt_mean or 0.0), str(source or "PhaRP"), str(method or ""))

    if not md5_map:
        return 0

    batch: List[Tuple[str, str, str, int, float, str, str]] = []
    cur_id: Optional[str] = None
    seq_chunks: List[str] = []
    seen_md5_for_faa: Set[str] = set()
    rbp_faa_path = phagescope_dir / "protein_fasta" / "phagescope_rbp.faa"
    rbp_faa_tmp = rbp_faa_path.with_suffix(".faa.tmp")
    rbp_faa_path.parent.mkdir(parents=True, exist_ok=True)

    with open(rbp_faa_tmp, "w", encoding="utf-8", newline="\n") as rbp_out:
        def _flush_seq(pid: Optional[str], chunks: List[str]) -> None:
            if not pid or not chunks:
                return
            cleaned = "".join(chunks).upper().rstrip("*")
            if not cleaned:
                return
            digest = hashlib.md5(cleaned.encode("utf-8")).hexdigest()
            hit = md5_map.get(digest)
            if hit is not None:
                asset_id, seq_len, plddt_mean, source, method = hit
                batch.append((pid, asset_id, digest, seq_len or len(cleaned), plddt_mean, source, method))
                # 按 seq_md5 去重写出唯一代表序列，供微型 phagescope_rbp BLASTP 专库使用（~6 MB）
                if digest not in seen_md5_for_faa:
                    seen_md5_for_faa.add(digest)
                    rbp_out.write(f">{pid} {asset_id} plddt={plddt_mean:.2f}\n{cleaned}\n")

        with open(faa_path, "r", encoding="utf-8", errors="ignore") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith(">"):
                    _flush_seq(cur_id, seq_chunks)
                    if len(batch) >= 10000:
                        conn.executemany(
                            "INSERT OR REPLACE INTO rbp_proteins "
                            "(protein_id, asset_id, seq_md5, seq_len, plddt_mean, source, method) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            batch,
                        )
                        batch.clear()
                    header = line[1:].strip()
                    cur_id = header.split()[0] if header else None
                    seq_chunks = []
                elif cur_id is not None:
                    seq_chunks.append(line)
        _flush_seq(cur_id, seq_chunks)

    if seen_md5_for_faa:
        os.replace(rbp_faa_tmp, rbp_faa_path)
    elif rbp_faa_tmp.exists():
        rbp_faa_tmp.unlink(missing_ok=True)

    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO rbp_proteins "
            "(protein_id, asset_id, seq_md5, seq_len, plddt_mean, source, method) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            batch,
        )
    return int(conn.execute("SELECT COUNT(*) FROM rbp_proteins").fetchone()[0])


def _ordered_tsv_files(directory: Path) -> List[Path]:
    """按权威数据集优先级排列目录下的 TSV 文件（RefSeq 最高，其次 GenBank / PhagesDB / EMBL / DDBJ / TemPhD）。"""
    priority = {ds.lower(): idx for idx, ds in enumerate(CORE_DATASETS)}

    def _sort_key(path: Path) -> Tuple[int, str]:
        name = path.name.lower()
        for prefix, rank in priority.items():
            if name.startswith(prefix):
                return (rank, name)
        return (len(priority), name)

    return sorted(directory.glob("*.tsv"), key=_sort_key)


def build_phagescope_sqlite_index(
    phagescope_dir: Path,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    原子化构建 `phagescope_meta.sqlite` 索引文件。

    全程先写入同目录 `.tmp` 文件，建索引并提交完成后再 `os.replace` 替换正式库，
    保证构建中断时不会破坏用户原有数据库。
    """
    base = Path(phagescope_dir)
    meta_dir = base / "metadata"
    final_db = base / PHAGESCOPE_SQLITE_NAME
    tmp_db = base / f"{PHAGESCOPE_SQLITE_NAME}.tmp"
    if tmp_db.exists():
        tmp_db.unlink()

    def _emit(msg: str) -> None:
        logger.info(msg)
        if progress_cb is not None:
            progress_cb(msg)

    conn = sqlite3.connect(str(tmp_db))
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-65536")
        _init_sqlite_schema(conn)

        _emit("正在导入 PhageScope 注释蛋白元数据至 SQLite...")
        raw_protein_rows, annotated_protein_rows = _ingest_proteins(conn, meta_dir)

        _emit("正在导入噬菌体 ICTV 分类与宿主元数据...")
        phage_rows, has_ictv = _ingest_phages(conn, meta_dir)

        _emit("正在导入 AMR / VF / Anti-CRISPR 安全审计索引...")
        safety_counts = _ingest_safety(conn, meta_dir)

        _emit("正在导入 vOTU 物种簇映射表...")
        votu_rows = _ingest_votu(conn, meta_dir)

        _emit("正在导入 PhaRBP 受体结合蛋白清单...")
        rbp_rows = _ingest_rbp(conn, meta_dir)

        _emit("正在通过序列 MD5 回标参考蛋白 PhaRBP 标签...")
        rbp_protein_rows = _backfill_rbp_proteins(conn, base)

        _emit("正在构建 SQLite 二级查询索引...")
        _create_sqlite_indexes(conn)

        datasets_present = _detect_local_datasets(base)
        built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta_rows = {
            "schema_version": str(PHAGESCOPE_SCHEMA_VERSION),
            "release": PHAGESCOPE_RELEASE if (has_ictv or votu_rows > 0 or rbp_rows > 0) else "1.0",
            "datasets_json": json.dumps(datasets_present, ensure_ascii=False),
            "built_at": built_at,
            "raw_protein_rows": str(raw_protein_rows),
            "annotated_protein_rows": str(annotated_protein_rows),
            "phage_rows": str(phage_rows),
            "has_ictv_taxonomy": "1" if has_ictv else "0",
            "amr_rows": str(safety_counts["amr"]),
            "vf_rows": str(safety_counts["vf"]),
            "acr_rows": str(safety_counts["acr"]),
            "votu_rows": str(votu_rows),
            "rbp_rows": str(rbp_rows),
            "rbp_protein_rows": str(rbp_protein_rows),
        }
        conn.executemany(
            "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
            list(meta_rows.items()),
        )
        conn.commit()
    except Exception:
        conn.close()
        if tmp_db.exists():
            try:
                tmp_db.unlink()
            except OSError:
                pass
        raise
    else:
        conn.close()

    os.replace(tmp_db, final_db)
    summary = {
        "sqlite_path": str(final_db),
        "schema_version": PHAGESCOPE_SCHEMA_VERSION,
        "release": meta_rows["release"],
        "datasets": datasets_present,
        "raw_protein_rows": raw_protein_rows,
        "annotated_protein_rows": annotated_protein_rows,
        "phage_rows": phage_rows,
        "has_ictv_taxonomy": has_ictv,
        "amr_rows": safety_counts["amr"],
        "vf_rows": safety_counts["vf"],
        "acr_rows": safety_counts["acr"],
        "votu_rows": votu_rows,
        "rbp_rows": rbp_rows,
        "rbp_protein_rows": rbp_protein_rows,
        "built_at": built_at,
    }
    _emit(
        f"PhageScope SQLite 索引构建完成: 有效蛋白 {annotated_protein_rows:,} 条, "
        f"噬菌体 {phage_rows:,} 条, vOTU {votu_rows:,} 条, PhaRBP {rbp_rows:,} 条 (回标参考蛋白 {rbp_protein_rows:,} 条)"
    )
    return summary


def _read_sqlite_meta(sqlite_path: Path) -> Optional[Dict[str, str]]:
    if not sqlite_path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True, timeout=5.0)
        try:
            rows = conn.execute("SELECT key, value FROM schema_meta").fetchall()
            return {str(k): str(v) for k, v in rows}
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("读取 PhageScope SQLite 元信息失败，将降级读取 TSV: %s", exc)
        return None


def inspect_phagescope_status(phagescope_dir: Path) -> Dict[str, Any]:
    """
    检查本地 PhageScope 数据库完整性、版本与旧库迁移状态。

    老用户升级后若仅有旧版 BLAST 索引与 3 库 TSV，返回 `installed=True`（保持可用）且
    `needs_upgrade=True`，同时提供面向用户的简明中文补全建议。
    """
    base = Path(phagescope_dir)
    blast_ready = base.exists() and any(base.glob("phagescope_proteins.p*"))
    sqlite_path = base / PHAGESCOPE_SQLITE_NAME
    sqlite_meta = _read_sqlite_meta(sqlite_path)
    sqlite_ver = _safe_int(sqlite_meta.get("schema_version")) if sqlite_meta else 0
    sqlite_ready = bool(sqlite_meta and sqlite_ver >= PHAGESCOPE_SCHEMA_VERSION)

    datasets_present = _detect_local_datasets(base)
    missing_datasets = [ds for ds in CORE_DATASETS if ds not in datasets_present]

    has_ictv = (
        sqlite_meta.get("has_ictv_taxonomy") == "1"
        if sqlite_ready and sqlite_meta
        else _detect_tsv_has_ictv(base / "metadata" / "phage")
    )
    has_votu = (
        _safe_int(sqlite_meta.get("votu_rows")) > 0
        if sqlite_ready and sqlite_meta
        else (base / "metadata" / "votu" / "phagescope_votu_members.tsv.gz").exists()
        or (base / "metadata" / "votu" / "phagescope_votu_members.tsv").exists()
    )
    has_rbp = (
        _safe_int(sqlite_meta.get("rbp_rows")) > 0
        if sqlite_ready and sqlite_meta
        else (base / "metadata" / "rbp" / "phagescope_pharp_structures_MANIFEST.tsv").exists()
    )

    missing_components: List[str] = []
    if not sqlite_ready:
        missing_components.append("高速 SQLite 元数据索引")
    if not has_ictv:
        missing_components.append("ICTV MSL41 完整分类表")
    if missing_datasets:
        missing_components.append(f"新增参考库（{'/'.join(missing_datasets)}）")
    if not has_votu:
        missing_components.append("vOTU 物种簇映射")
    if not has_rbp:
        missing_components.append("PhaRBP 受体结合蛋白清单")

    needs_upgrade = bool(blast_ready and missing_components)
    if not blast_ready:
        display_version = f"v{PHAGESCOPE_RELEASE}"
        upgrade_hint = ""
    elif needs_upgrade:
        display_version = f"旧版兼容（{len(datasets_present)}/6库）"
        upgrade_hint = (
            f"检测到本地仍为旧版数据结构，当前已自动兼容运行；缺少：{'、'.join(missing_components)}。"
            "建议点击「增量升级」自动补全缺失文件并重建高速索引（已有参考包不会重复下载）。"
        )
    else:
        display_version = f"v{PHAGESCOPE_RELEASE}（{len(datasets_present)}库+高速索引）"
        upgrade_hint = ""

    return {
        "installed": blast_ready,
        "needs_upgrade": needs_upgrade,
        "upgrade_hint": upgrade_hint,
        "missing_components": missing_components,
        "display_version": display_version,
        "release": PHAGESCOPE_RELEASE if not needs_upgrade and blast_ready else (sqlite_meta.get("release", "1.0") if sqlite_meta else "1.0"),
        "schema_version": str(sqlite_ver) if sqlite_ready else "legacy_tsv",
        "sqlite_ready": sqlite_ready,
        "datasets_present": datasets_present,
        "missing_datasets": missing_datasets,
        "has_ictv_taxonomy": has_ictv,
        "has_votu": has_votu,
        "has_rbp": has_rbp,
        "annotated_protein_rows": _safe_int(sqlite_meta.get("annotated_protein_rows")) if sqlite_meta else 0,
        "phage_rows": _safe_int(sqlite_meta.get("phage_rows")) if sqlite_meta else 0,
        "amr_rows": _safe_int(sqlite_meta.get("amr_rows")) if sqlite_meta else 0,
        "vf_rows": _safe_int(sqlite_meta.get("vf_rows")) if sqlite_meta else 0,
        "acr_rows": _safe_int(sqlite_meta.get("acr_rows")) if sqlite_meta else 0,
        "votu_rows": _safe_int(sqlite_meta.get("votu_rows")) if sqlite_meta else 0,
        "rbp_rows": _safe_int(sqlite_meta.get("rbp_rows")) if sqlite_meta else 0,
        "rbp_protein_rows": _safe_int(sqlite_meta.get("rbp_protein_rows")) if sqlite_meta else 0,
    }


class PhageScopeIndex:
    """
    PhageScope 统一只读查询门面：SQLite 毫秒级索引优先，缺失时透明降级至本地 TSV。
    """

    def __init__(self, phagescope_dir: Path):
        self.phagescope_dir = Path(phagescope_dir)
        self.meta_dir = self.phagescope_dir / "metadata"
        self.sqlite_path = self.phagescope_dir / PHAGESCOPE_SQLITE_NAME
        self.last_backend: str = "none"

    def has_sqlite(self) -> bool:
        """检查本地 PhageScope SQLite 索引文件是否存在且 schema 版本有效。"""
        conn = self._open_readonly_sqlite()
        if conn is None:
            return False
        conn.close()
        return True

    def _open_readonly_sqlite(self) -> Optional[sqlite3.Connection]:
        if not self.sqlite_path.exists():
            return None
        try:
            conn = sqlite3.connect(f"file:{self.sqlite_path}?mode=ro", uri=True, timeout=5.0)
            row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            if not row or _safe_int(row[0]) < PHAGESCOPE_SCHEMA_VERSION:
                conn.close()
                return None
            return conn
        except sqlite3.Error as exc:
            logger.warning("打开 PhageScope SQLite 失败，降级使用 TSV: %s", exc)
            return None

    def lookup_proteins(self, target_ids: Set[str]) -> Dict[str, Dict[str, Optional[str]]]:
        """按蛋白 ID 集合批量查询功能注释（SQLite 优先，无索引时降级流式扫描全部 TSV）。"""
        clean_ids = sorted({str(pid).strip() for pid in target_ids if pid and str(pid).strip()})
        if not clean_ids:
            return {}

        conn = self._open_readonly_sqlite()
        if conn is not None:
            try:
                results: Dict[str, Dict[str, Optional[str]]] = {}
                for batch in _chunked(clean_ids):
                    placeholders = ",".join("?" for _ in batch)
                    rows = conn.execute(
                        f"SELECT protein_id, phage_id, product, classification, gene_name, phage_source "
                        f"FROM proteins WHERE protein_id IN ({placeholders})",
                        batch,
                    ).fetchall()
                    for pid, phage_id, prod, cls_name, gene, source in rows:
                        results[str(pid)] = {
                            "phage_id": str(phage_id) if phage_id else None,
                            "product": str(prod),
                            "category": str(cls_name or "general"),
                            "gene": str(gene) if gene else None,
                            "phage_source": str(source) if source else None,
                        }
                self.last_backend = "sqlite"
                return results
            except sqlite3.Error as exc:
                logger.warning("SQLite 查询蛋白元数据异常，降级扫描 TSV: %s", exc)
            finally:
                conn.close()

        self.last_backend = "tsv_fallback"
        return self._lookup_proteins_tsv(set(clean_ids))

    def _lookup_proteins_tsv(self, target_ids: Set[str]) -> Dict[str, Dict[str, Optional[str]]]:
        prot_dir = self.meta_dir / "annotated_protein"
        if not prot_dir.exists():
            return {}
        results: Dict[str, Dict[str, Optional[str]]] = {}
        for tsv_path in _ordered_tsv_files(prot_dir):
            try:
                with open(tsv_path, "r", encoding="utf-8", errors="ignore") as fh:
                    reader = csv.DictReader(fh, delimiter="\t")
                    for row in reader:
                        pid = _first_present(row, ("Protein_ID", "Protein_id", "protein_id"))
                        if pid and pid in target_ids and pid not in results:
                            prod = _first_present(row, ("Product", "product"))
                            if not _is_unannotated_product(prod):
                                results[pid] = {
                                    "product": prod,
                                    "category": _first_present(row, ("Protein_classification",)) or "general",
                                    "gene": _first_present(row, ("Gene_name",)) or None,
                                    "phage_source": _first_present(row, ("Phage_source", "Protein_source")) or None,
                                }
                                if len(results) == len(target_ids):
                                    return results
            except OSError as exc:
                logger.warning("降级读取蛋白元数据表失败 (%s): %s", tsv_path, exc)
        return results

    def lookup_safety_for_ids(self, target_ids: Set[str]) -> Dict[str, Dict[str, str]]:
        """按命中蛋白 ID 集合查询 AMR / VF / Acr 安全标记（SQLite 毫秒级，无索引时回退 TSV）。"""
        out: Dict[str, Dict[str, str]] = {"amr": {}, "vf": {}, "acr": {}}
        clean_ids = sorted({str(pid).strip() for pid in target_ids if pid and str(pid).strip()})
        if not clean_ids:
            return out

        conn = self._open_readonly_sqlite()
        if conn is not None:
            try:
                for batch in _chunked(clean_ids):
                    placeholders = ",".join("?" for _ in batch)
                    rows = conn.execute(
                        f"SELECT marker_type, protein_id, detail FROM safety_markers "
                        f"WHERE protein_id IN ({placeholders})",
                        batch,
                    ).fetchall()
                    for mtype, pid, detail in rows:
                        if mtype in out:
                            out[mtype][str(pid)] = str(detail)
                self.last_backend = "sqlite"
                return out
            except sqlite3.Error as exc:
                logger.warning("SQLite 查询安全审计表异常，降级扫描 TSV: %s", exc)
            finally:
                conn.close()

        self.last_backend = "tsv_fallback"
        id_set = set(clean_ids)
        specs = (
            ("amr", self.meta_dir / "amr", ("Protein_id", "Protein_ID"), ("Aligned_Protein_in_CARD", "ARO_Name")),
            ("vf", self.meta_dir / "virulent_factor", ("Protein_id", "Protein_ID"), ("Aligned_Protein_in_VFDB", "VF_Name")),
            ("acr", self.meta_dir / "anti_crispr", ("Protein_ID", "Protein_id"), ("Source", "Classification")),
        )
        for mtype, sub_dir, id_cols, desc_cols in specs:
            if not sub_dir.exists():
                continue
            for tsv_path in sorted(sub_dir.glob("*.tsv")):
                try:
                    with open(tsv_path, "r", encoding="utf-8", errors="ignore") as fh:
                        for row in csv.DictReader(fh, delimiter="\t"):
                            pid = _first_present(row, id_cols)
                            if pid and pid in id_set and pid not in out[mtype]:
                                out[mtype][pid] = _first_present(row, desc_cols)
                except OSError as exc:
                    logger.warning("降级读取安全元数据表失败 (%s): %s", tsv_path, exc)
        return out

    def lookup_phages(self, phage_ids: Set[str]) -> Dict[str, Dict[str, Any]]:
        """查询噬菌体基础信息与 ICTV MSL41 完整分类（兼容旧版 9 列 TSV 降级）。"""
        clean_ids = sorted({str(pid).strip() for pid in phage_ids if pid and str(pid).strip()})
        if not clean_ids:
            return {}

        conn = self._open_readonly_sqlite()
        if conn is not None:
            try:
                cols = (
                    "phage_id, phage_source, length, gc_content, taxonomy, completeness, host, lifestyle, "
                    "cluster, subcluster, ictv_id, taxnode_id, taxonomy_rank, taxonomy_status, "
                    "realm, kingdom, phylum, class_name, order_name, family, subfamily, genus, species"
                )
                keys = [c.strip() for c in cols.split(",")]
                results: Dict[str, Dict[str, Any]] = {}
                for batch in _chunked(clean_ids):
                    placeholders = ",".join("?" for _ in batch)
                    rows = conn.execute(
                        f"SELECT {cols} FROM phages WHERE phage_id IN ({placeholders})",
                        batch,
                    ).fetchall()
                    for r in rows:
                        record = dict(zip(keys, r))
                        results[str(record["phage_id"])] = record

                # 对未精确命中的无版本号 accession (如 NC_049953)，补查常见版本号后缀 (.1/.2/.3)
                missing_versionless = [pid for pid in clean_ids if pid not in results and "." not in pid]
                if missing_versionless:
                    cand_to_orig: Dict[str, str] = {}
                    for orig in missing_versionless:
                        for ver in (".1", ".2", ".3"):
                            cand_to_orig[f"{orig}{ver}"] = orig
                    for batch in _chunked(sorted(cand_to_orig.keys())):
                        placeholders = ",".join("?" for _ in batch)
                        rows = conn.execute(
                            f"SELECT {cols} FROM phages WHERE phage_id IN ({placeholders})",
                            batch,
                        ).fetchall()
                        for r in rows:
                            record = dict(zip(keys, r))
                            orig_key = cand_to_orig.get(str(record["phage_id"]))
                            if orig_key and orig_key not in results:
                                results[orig_key] = record
                self.last_backend = "sqlite"
                return results
            except sqlite3.Error as exc:
                logger.warning("SQLite 查询噬菌体元数据异常，降级扫描 TSV: %s", exc)
            finally:
                conn.close()

        self.last_backend = "tsv_fallback"
        return self._lookup_phages_tsv(set(clean_ids))

    def _lookup_phages_tsv(self, phage_ids: Set[str]) -> Dict[str, Dict[str, Any]]:
        phage_dir = self.meta_dir / "phage"
        if not phage_dir.exists():
            return {}
        results: Dict[str, Dict[str, Any]] = {}
        for tsv_path in _ordered_tsv_files(phage_dir):
            try:
                with open(tsv_path, "r", encoding="utf-8", errors="ignore") as fh:
                    for row in csv.DictReader(fh, delimiter="\t"):
                        pid = _first_present(row, ("Phage_ID", "phage_id"))
                        if pid and pid in phage_ids and pid not in results:
                            results[pid] = {
                                "phage_id": pid,
                                "phage_source": _first_present(row, ("Phage_source",)),
                                "length": _safe_int(row.get("Length")),
                                "gc_content": _safe_float(row.get("GC_content")),
                                "taxonomy": _first_present(row, ("Taxonomy",)),
                                "completeness": _first_present(row, ("Completeness",)),
                                "host": _first_present(row, ("Host",)),
                                "lifestyle": _first_present(row, ("Lifestyle",)),
                                "cluster": _first_present(row, ("Cluster",)),
                                "subcluster": _first_present(row, ("Subcluster",)),
                                "ictv_id": _first_present(row, ("ictv_id",)),
                                "taxnode_id": _first_present(row, ("taxnode_id",)),
                                "taxonomy_rank": _first_present(row, ("taxonomy_rank",)),
                                "taxonomy_status": _first_present(row, ("taxonomy_status",)),
                                "realm": _first_present(row, ("realm",)),
                                "kingdom": _first_present(row, ("kingdom",)),
                                "phylum": _first_present(row, ("phylum",)),
                                "class_name": _first_present(row, ("class",)),
                                "order_name": _first_present(row, ("order",)),
                                "family": _first_present(row, ("family",)),
                                "subfamily": _first_present(row, ("subfamily",)),
                                "genus": _first_present(row, ("genus",)),
                                "species": _first_present(row, ("species",)),
                            }
                            if len(results) == len(phage_ids):
                                return results
            except OSError as exc:
                logger.warning("降级读取噬菌体元数据表失败 (%s): %s", tsv_path, exc)
        return results

    def lookup_votu(self, accessions: Set[str]) -> Dict[str, Dict[str, Any]]:
        """按基因组 accession 批量查询所属 MIUViG vOTU 物种簇（旧库无此表时安全返回空字典）。"""
        clean_ids = sorted({str(a).strip() for a in accessions if a and str(a).strip()})
        if not clean_ids:
            return {}
        conn = self._open_readonly_sqlite()
        if conn is None:
            return {}
        try:
            results: Dict[str, Dict[str, Any]] = {}
            for batch in _chunked(clean_ids):
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT accession, votu_id, phage_id, dataset, length, checkv_quality, "
                    f"votu_size, is_representative, subcluster, cluster "
                    f"FROM votu_members WHERE accession IN ({placeholders})",
                    batch,
                ).fetchall()
                for acc, votu_id, pid, ds, length, qual, sz, is_rep, subc, clus in rows:
                    results[str(acc)] = {
                        "accession": str(acc),
                        "votu_id": str(votu_id),
                        "phage_id": str(pid),
                        "dataset": str(ds),
                        "length": int(length),
                        "checkv_quality": str(qual),
                        "votu_size": int(sz),
                        "is_representative": bool(is_rep),
                        "subcluster": str(subc),
                        "cluster": str(clus),
                    }

            missing_versionless = [acc for acc in clean_ids if acc not in results and "." not in acc]
            if missing_versionless:
                cand_to_orig: Dict[str, str] = {}
                for orig in missing_versionless:
                    for ver in (".1", ".2", ".3"):
                        cand_to_orig[f"{orig}{ver}"] = orig
                for batch in _chunked(sorted(cand_to_orig.keys())):
                    placeholders = ",".join("?" for _ in batch)
                    rows = conn.execute(
                        f"SELECT accession, votu_id, phage_id, dataset, length, checkv_quality, "
                        f"votu_size, is_representative, subcluster, cluster "
                        f"FROM votu_members WHERE accession IN ({placeholders})",
                        batch,
                    ).fetchall()
                    for acc, votu_id, pid, ds, length, qual, sz, is_rep, subc, clus in rows:
                        orig_key = cand_to_orig.get(str(acc))
                        if orig_key and orig_key not in results:
                            results[orig_key] = {
                                "accession": str(acc),
                                "votu_id": str(votu_id),
                                "phage_id": str(pid),
                                "dataset": str(ds),
                                "length": int(length),
                                "checkv_quality": str(qual),
                                "votu_size": int(sz),
                                "is_representative": bool(is_rep),
                                "subcluster": str(subc),
                                "cluster": str(clus),
                            }
            self.last_backend = "sqlite"
            return results
        except sqlite3.Error as exc:
            logger.warning("查询 vOTU 映射失败: %s", exc)
            return {}
        finally:
            conn.close()

    def lookup_protein_phage_ids(self, protein_ids: Set[str]) -> Dict[str, str]:
        """批量将参考蛋白 ID 映射到所属参考噬菌体 ID（含 TemPhD 命名兜底）。"""
        clean_ids = sorted({str(pid).strip() for pid in protein_ids if pid and str(pid).strip()})
        if not clean_ids:
            return {}
        mapping: Dict[str, str] = {}
        conn = self._open_readonly_sqlite()
        if conn is not None:
            try:
                for batch in _chunked(clean_ids):
                    placeholders = ",".join("?" for _ in batch)
                    rows = conn.execute(
                        f"SELECT protein_id, phage_id FROM proteins "
                        f"WHERE protein_id IN ({placeholders}) AND phage_id != ''",
                        batch,
                    ).fetchall()
                    for pid, phid in rows:
                        mapping[str(pid)] = str(phid)
            except sqlite3.Error as exc:
                logger.debug("查询参考蛋白所属噬菌体 ID 失败: %s", exc)
            finally:
                conn.close()
        # 对未收录于 annotated_protein 的 TemPhD 蛋白 (TemPhD_cluster_<N>_<ORF>) 兜底解析噬菌体 ID
        temphd_re = re.compile(r"^(TemPhD_cluster_\d+)_\d+$")
        for pid in clean_ids:
            if pid not in mapping:
                m = temphd_re.match(pid)
                if m:
                    mapping[pid] = m.group(1)
        return mapping

    def count_phage_annotated_proteins(self, phage_ids: Set[str]) -> Dict[str, int]:
        """按 phage_id 批量统计 proteins 表中的已注释参考蛋白总数（走 idx_proteins_phage_id 毫秒级索引）。"""
        clean_ids = sorted({str(pid).strip() for pid in phage_ids if pid and str(pid).strip()})
        if not clean_ids:
            return {}
        conn = self._open_readonly_sqlite()
        if conn is None:
            return {}
        try:
            counts: Dict[str, int] = {}
            for batch in _chunked(clean_ids):
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT phage_id, COUNT(*) FROM proteins "
                    f"WHERE phage_id IN ({placeholders}) GROUP BY phage_id",
                    batch,
                ).fetchall()
                for phid, cnt in rows:
                    counts[str(phid)] = int(cnt or 0)
            return counts
        except sqlite3.Error as exc:
            logger.debug("统计参考噬菌体已注释蛋白总数失败: %s", exc)
            return {}
        finally:
            conn.close()

    def infer_closest_phages(
        self,
        hits_by_query: Mapping[str, Mapping[str, Any]],
        *,
        total_cds: int = 0,
        top_k: int = 3,
    ) -> List[Dict[str, Any]]:
        """
        基于注释阶段 BLASTP 命中，零额外比对耗时聚合 Top-K 近缘参考噬菌体，
        并联合补齐 50 列 ICTV MSL41 分类、参考宿主、生活史与 MIUViG vOTU 物种簇信息。
        """
        if not hits_by_query:
            return []

        all_tids: Set[str] = set()
        for hit in hits_by_query.values():
            raw_alt = hit.get("alt_hits")
            cands: List[Mapping[str, Any]] = raw_alt if isinstance(raw_alt, list) else [hit]
            for c in cands:
                tid = str(c.get("target_id") or "").strip()
                if tid:
                    all_tids.add(tid)
        if not all_tids:
            return []

        prot_to_phage = self.lookup_protein_phage_ids(all_tids)
        if not prot_to_phage:
            return []

        # 每个 (phage_id, qid) 仅保留最高一致性，避免单基因多片段重复计入共享 CDS 数
        phage_cds_ident: Dict[str, Dict[str, float]] = {}
        for qid, hit in hits_by_query.items():
            raw_alt = hit.get("alt_hits")
            cands_q: List[Mapping[str, Any]] = raw_alt if isinstance(raw_alt, list) else [hit]
            for c in cands_q:
                tid = str(c.get("target_id") or "").strip()
                phid = prot_to_phage.get(tid)
                if not phid:
                    continue
                ident_val = _safe_float(c.get("identity"), 0.0)
                bucket = phage_cds_ident.setdefault(phid, {})
                if qid not in bucket or ident_val > bucket[qid]:
                    bucket[qid] = ident_val

        if not phage_cds_ident:
            return []

        # 按共享蛋白数 × 均值一致性（即 sum(identities)，类似蛋白层面 AF*AAI）降序排序，
        # 既兼顾共享基因覆盖度，也避免低一致性远缘蛋白压过高一致性近亲株
        ranked = sorted(
            phage_cds_ident.items(),
            key=lambda kv: (sum(kv[1].values()), len(kv[1])),
            reverse=True,
        )[: max(1, int(top_k))]

        top_phage_ids = {phid for phid, _ in ranked}
        phage_meta_map = self.lookup_phages(top_phage_ids)
        votu_map = self.lookup_votu(top_phage_ids)
        ref_prot_counts = self.count_phage_annotated_proteins(top_phage_ids)
        denom = max(1, int(total_cds) if total_cds > 0 else len(hits_by_query))

        out: List[Dict[str, Any]] = []
        for phid, cds_scores in ranked:
            shared = len(cds_scores)
            mean_id = round(sum(cds_scores.values()) / max(1, shared), 2)
            shared_pct = round(min(100.0, (shared / denom) * 100.0), 1)
            ref_annotated_cds = int(ref_prot_counts.get(phid) or 0)
            ref_shared_pct = (
                round(min(100.0, (shared / ref_annotated_cds) * 100.0), 1)
                if ref_annotated_cds > 0
                else shared_pct
            )
            # 方案 A 相关性分档：均值一致性 >= 60% 且参考已注释蛋白覆盖 >= 25% 视为近缘参考，否则标为远缘弱同源线索
            match_tier = "close" if (mean_id >= 60.0 and ref_shared_pct >= 25.0) else "distant"
            pmeta = phage_meta_map.get(phid) or {}
            vmeta = votu_map.get(phid) or {}
            out.append(
                {
                    "phage_id": phid,
                    "shared_cds": shared,
                    "total_cds": denom,
                    "shared_pct": shared_pct,
                    "ref_annotated_cds": ref_annotated_cds,
                    "ref_shared_pct": ref_shared_pct,
                    "match_tier": match_tier,
                    "mean_identity": mean_id,
                    "phage_source": pmeta.get("phage_source", ""),
                    "length": int(pmeta.get("length") or 0),
                    "taxonomy": pmeta.get("taxonomy", ""),
                    "ictv_id": pmeta.get("ictv_id", ""),
                    "realm": pmeta.get("realm", ""),
                    "family": pmeta.get("family", ""),
                    "subfamily": pmeta.get("subfamily", ""),
                    "genus": pmeta.get("genus", ""),
                    "species": pmeta.get("species", ""),
                    "host": pmeta.get("host", ""),
                    "lifestyle": pmeta.get("lifestyle", ""),
                    "completeness": pmeta.get("completeness", ""),
                    "votu_id": vmeta.get("votu_id", ""),
                    "votu_size": int(vmeta.get("votu_size") or 0),
                    "is_representative": bool(vmeta.get("is_representative", False)),
                }
            )
        return out

    def enrich_blast_hit(self, hit: Dict[str, Any]) -> Dict[str, Any]:
        """为常规 BLAST 命中条目补充噬菌体 ICTV 分类、参考宿主与 vOTU 信息（非噬菌体命中原样透传）。"""
        if not isinstance(hit, dict):
            return hit
        raw_acc = str(
            hit.get("acc") or hit.get("accession") or hit.get("subject_id") or hit.get("sseqid") or ""
        ).strip()
        if not raw_acc:
            return hit
        # 提取类似 ref|NC_049953.1| 中的标准 accession
        acc = raw_acc.split("|")[1] if "|" in raw_acc and len(raw_acc.split("|")) >= 2 else raw_acc
        acc = acc.strip()
        if not acc:
            return hit

        pmeta = self.lookup_phages({acc}).get(acc)
        vmeta = self.lookup_votu({acc}).get(acc)
        if not pmeta and not vmeta:
            return hit

        enriched = dict(hit)
        if pmeta:
            enriched["phagescope_ictv"] = {
                "ictv_id": pmeta.get("ictv_id", ""),
                "taxonomy": pmeta.get("taxonomy", ""),
                "family": pmeta.get("family", ""),
                "subfamily": pmeta.get("subfamily", ""),
                "genus": pmeta.get("genus", ""),
                "species": pmeta.get("species", ""),
            }
            if pmeta.get("host"):
                enriched["phagescope_host"] = pmeta["host"]
            if pmeta.get("lifestyle"):
                enriched["phagescope_lifestyle"] = pmeta["lifestyle"]
        if vmeta:
            enriched["phagescope_votu"] = {
                "votu_id": vmeta.get("votu_id", ""),
                "votu_size": vmeta.get("votu_size", 0),
                "is_representative": vmeta.get("is_representative", False),
            }
        return enriched

    def lookup_rbp_by_protein_ids(self, target_ids: Set[str]) -> Dict[str, Dict[str, Any]]:
        """按参考蛋白 ID 批量查询已通过 MD5 回标的 PhaRBP 标签（旧库无此表时安全返回空字典）。"""
        clean_ids = sorted({str(pid).strip() for pid in target_ids if pid and str(pid).strip()})
        if not clean_ids:
            return {}
        conn = self._open_readonly_sqlite()
        if conn is None:
            return {}
        try:
            results: Dict[str, Dict[str, Any]] = {}
            for batch in _chunked(clean_ids):
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT protein_id, asset_id, seq_md5, seq_len, plddt_mean, source, method "
                    f"FROM rbp_proteins WHERE protein_id IN ({placeholders})",
                    batch,
                ).fetchall()
                for pid, asset_id, seq_md5, seq_len, plddt_mean, source, method in rows:
                    results[str(pid)] = {
                        "target_id": str(pid),
                        "asset_id": str(asset_id),
                        "seq_md5": str(seq_md5),
                        "seq_len": int(seq_len or 0),
                        "plddt_mean": float(plddt_mean or 0.0),
                        "source": str(source or "PhaRP"),
                        "method": str(method or ""),
                    }
            self.last_backend = "sqlite"
            return results
        except sqlite3.Error as exc:
            logger.debug("查询 PhaRBP 参考蛋白映射跳过（可能为旧版索引结构）: %s", exc)
            return {}
        finally:
            conn.close()

    def lookup_rbp_by_sequence(self, amino_acid_seq: str) -> List[Dict[str, Any]]:
        """按蛋白氨基酸序列 MD5 精确检索 PhaRBP 受体结合蛋白清单（旧库无此表时安全返回空列表）。"""
        cleaned = "".join((amino_acid_seq or "").split()).upper().rstrip("*")
        if not cleaned:
            return []
        seq_md5 = hashlib.md5(cleaned.encode("utf-8")).hexdigest()
        conn = self._open_readonly_sqlite()
        if conn is None:
            return []
        try:
            rows = conn.execute(
                "SELECT asset_id, file_name, source, source_accession, method, seq_md5, "
                "seq_len, plddt_mean, chain_id, mapped_protein_count, in_phagescope "
                "FROM rbp_manifest WHERE seq_md5 = ?",
                (seq_md5,),
            ).fetchall()
            self.last_backend = "sqlite"
            return [
                {
                    "asset_id": str(r[0]),
                    "file_name": str(r[1]),
                    "source": str(r[2]),
                    "source_accession": str(r[3]),
                    "method": str(r[4]),
                    "seq_md5": str(r[5]),
                    "seq_len": int(r[6]),
                    "plddt_mean": float(r[7]),
                    "chain_id": str(r[8]),
                    "mapped_protein_count": int(r[9]),
                    "in_phagescope": str(r[10]),
                }
                for r in rows
            ]
        except sqlite3.Error as exc:
            logger.warning("查询 PhaRBP 清单失败: %s", exc)
            return []
        finally:
            conn.close()
