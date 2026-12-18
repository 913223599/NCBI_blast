# -*- coding: utf-8 -*-
"""
PhageScope 2.1 高质量参考蛋白库增量同步、流式去重建库与 SQLite 索引构建脚本。

默认同步范围（精选高价值数据，总下载量约 1.4 GiB，已有同字节文件自动跳过）：
- 6 大权威分离株/前噬菌体库：RefSeq、Genbank、PhagesDB、EMBL、DDBJ、TemPhD
  - 注释蛋白序列包 (.tar.gz) -> 流式去重合并并构建 BLAST+ 蛋白索引
  - 蛋白功能注释元数据 (Annotated_protein_meta_data_v2)
  - 50 列 ICTV MSL41 噬菌体元数据 (Phage_meta_data)
  - AMR / VF / Anti-CRISPR 安全审计元数据
- 轻量增强数据：
  - vOTU 物种簇映射表 (phagescope_votu_members.tsv.gz + summary.json)
  - PhaRBP 受体结合蛋白清单 (phagescope_pharp_structures_MANIFEST.tsv)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import requests

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.assembly.env.wsl_manager import WSLManager  # noqa: E402
from src.core.bio_services.phagescope_index import (  # noqa: E402
    CORE_DATASETS,
    build_phagescope_sqlite_index,
)
from src.core.compat import get_short_path_name  # noqa: E402
from src.core.download.downloader import (  # noqa: E402
    DownloadConfig,
    format_download_progress,
    stream_download_with_mirrors,
)
from src.core.http_guard import validate_http_url  # noqa: E402
from src.workbench.models.tool_config import ToolConfig  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("PhageScopeUpdater")

API_BASE = "https://phageapi.deepomics.org"
DB_DIR = BASE_DIR / "phagescope"

# 标准分离株 5 库（不含 1.2 GiB 的 TemPhD）与全量 6 库（含 TemPhD）
STANDARD_DATASETS: Tuple[str, ...] = ("RefSeq", "Genbank", "PhagesDB", "EMBL", "DDBJ")

# PhageScope 2.1 实测存在 AMR / VF 表的数据集白名单（避免对无记录数据集发无意义报错）
_AMR_DATASETS = frozenset({"RefSeq", "Genbank", "TemPhD"})
_VF_DATASETS = frozenset({"RefSeq", "Genbank", "EMBL", "DDBJ", "TemPhD"})


@dataclass(frozen=True)
class SyncAsset:
    """单个待同步的 PhageScope 2.1 远端文件描述。"""

    label: str
    url: str
    rel_path: str
    optional: bool = False


def build_sync_manifest(datasets: Sequence[str] = CORE_DATASETS) -> List[SyncAsset]:
    """
    按给定数据集列表生成 PhageScope 2.1 官方直链同步清单。

    将轻量高价值元数据（ICTV 分类、安全表、vOTU、PhaRBP、EMBL/DDBJ）排在前面，
    超大包（TemPhD 与大型蛋白元数据）排在后面，确保中断重跑也能优先落盘核心表。
    """
    light_assets: List[SyncAsset] = [
        SyncAsset(
            label="vOTU 汇总统计",
            url=f"{API_BASE}/fasta/phage_sequence/votu/phagescope_votu_summary.json",
            rel_path="metadata/votu/phagescope_votu_summary.json",
            optional=True,
        ),
        SyncAsset(
            label="PhaRBP 受体结合蛋白清单",
            url=f"{API_BASE}/fasta/phage_sequence/structures/phagescope_pharp_structures_MANIFEST.tsv",
            rel_path="metadata/rbp/phagescope_pharp_structures_MANIFEST.tsv",
        ),
        SyncAsset(
            label="vOTU 物种簇映射表",
            url=f"{API_BASE}/fasta/phage_sequence/votu/phagescope_votu_members.tsv.gz",
            rel_path="metadata/votu/phagescope_votu_members.tsv.gz",
        ),
    ]
    heavy_assets: List[SyncAsset] = []

    for ds in datasets:
        low = ds.lower()
        light_assets.append(
            SyncAsset(
                label=f"{ds} 噬菌体 ICTV 元数据",
                url=f"{API_BASE}/files/Download/Phage_meta_data/{low}_phage_meta_data.tsv",
                rel_path=f"metadata/phage/{low}_phage_meta_data.tsv",
            )
        )
        light_assets.append(
            SyncAsset(
                label=f"{ds} Anti-CRISPR 元数据",
                url=f"{API_BASE}/files/Download/AntiCRISPR_protein_meta_data_v2/{low}_phage_anticrispr_protein_meta_data.tsv",
                rel_path=f"metadata/anti_crispr/{low}_phage_anticrispr_protein_meta_data.tsv",
                optional=True,
            )
        )
        if ds in _AMR_DATASETS:
            light_assets.append(
                SyncAsset(
                    label=f"{ds} AMR 元数据",
                    url=f"{API_BASE}/files/Download/Antimicrobial_resistance_gene_meta_data_v2/{ds}_antimicrobial_resistance_gene_data.tsv",
                    rel_path=f"metadata/amr/{ds}_antimicrobial_resistance_gene_data.tsv",
                    optional=True,
                )
            )
        if ds in _VF_DATASETS:
            light_assets.append(
                SyncAsset(
                    label=f"{ds} 毒力因子元数据",
                    url=f"{API_BASE}/files/Download/Virulent_factor_meta_data_v2/{ds}_virulent_factor_data.tsv",
                    rel_path=f"metadata/virulent_factor/{ds}_virulent_factor_data.tsv",
                    optional=True,
                )
            )

        prot_tar = SyncAsset(
            label=f"{ds} 蛋白序列包",
            url=f"{API_BASE}/fasta/phage_sequence/proteins/{ds}.tar.gz",
            rel_path=f"{ds}.tar.gz",
        )
        prot_meta = SyncAsset(
            label=f"{ds} 注释蛋白元数据",
            url=f"{API_BASE}/files/Download/Annotated_protein_meta_data_v2/{low}_phage_annotated_protein_meta_data.tsv",
            rel_path=f"metadata/annotated_protein/{low}_phage_annotated_protein_meta_data.tsv",
        )
        if ds in ("EMBL", "DDBJ"):
            light_assets.extend([prot_tar, prot_meta])
        else:
            heavy_assets.extend([prot_tar, prot_meta])

    return light_assets + heavy_assets


def _validate_tar_member_safe(member: tarfile.TarInfo) -> None:
    """校验 tar 成员名称与类型，严格防御 Tar-Slip 路径穿越与链接逃逸。"""
    name = member.name or ""
    if not name or name.startswith(("/", "\\")) or os.path.isabs(name):
        raise ValueError(f"TAR 成员包含非法绝对路径: {name}")
    if ":" in name or "\x00" in name:
        raise ValueError(f"TAR 成员包含非法字符或驱动器前缀: {name}")
    parts = Path(name.replace("\\", "/")).parts
    if ".." in parts:
        raise ValueError(f"TAR 成员存在路径穿越风险: {name}")
    if member.issym() or member.islnk() or member.isdev() or member.ischr() or member.isblk() or member.isfifo():
        raise ValueError(f"TAR 成员包含受限链接或设备文件: {name}")


def _parse_fasta_records(raw_text: str) -> Iterable[Tuple[str, str]]:
    """从单个 FASTA 文本块中解析 (protein_id, 完整记录文本) 序列。"""
    cur_id: Optional[str] = None
    cur_lines: List[str] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            if cur_id is not None and len(cur_lines) > 1:
                yield cur_id, "\n".join(cur_lines) + "\n"
            header = line[1:].strip()
            cur_id = header.split()[0] if header else ""
            cur_lines = [line]
        elif cur_id is not None:
            cur_lines.append(line)
    if cur_id is not None and len(cur_lines) > 1:
        yield cur_id, "\n".join(cur_lines) + "\n"


def stream_merge_protein_tarballs(
    tar_paths: Sequence[Path],
    output_fasta: Path,
) -> Tuple[int, int]:
    """
    安全流式读取多个 PhageScope 蛋白 `.tar.gz`，按 Protein_ID 跨库去重合并写入单一 FASTA。

    不解压零散小文件到磁盘，避免百万级小文件拖慢 NTFS，并彻底拦截路径穿越归档。
    返回 (写入蛋白总数, 去重跳过条数)。
    """
    output_fasta.parent.mkdir(parents=True, exist_ok=True)
    tmp_fasta = output_fasta.with_suffix(output_fasta.suffix + ".tmp")
    seen_ids: Set[str] = set()
    written = 0
    deduped = 0

    try:
        with open(tmp_fasta, "w", encoding="utf-8", newline="\n") as out_fh:
            for tar_path in tar_paths:
                if not tar_path.exists():
                    logger.warning("跳过缺失的蛋白压缩包: %s", tar_path)
                    continue
                logger.info("流式读取蛋白包: %s", tar_path.name)
                file_written = 0
                with tarfile.open(tar_path, "r:gz") as tf:
                    for member in tf:
                        _validate_tar_member_safe(member)
                        if not member.isfile():
                            continue
                        extracted = tf.extractfile(member)
                        if extracted is None:
                            continue
                        raw_text = extracted.read().decode("utf-8", errors="ignore")
                        for pid, block in _parse_fasta_records(raw_text):
                            if not pid:
                                continue
                            if pid in seen_ids:
                                deduped += 1
                                continue
                            seen_ids.add(pid)
                            out_fh.write(block)
                            written += 1
                            file_written += 1
                logger.info("已合并 %s: 新增 %d 条唯一蛋白 (累计 %d 条)", tar_path.name, file_written, written)
        os.replace(tmp_fasta, output_fasta)
    except Exception:
        if tmp_fasta.exists():
            try:
                tmp_fasta.unlink()
            except OSError:
                pass
        raise

    return written, deduped


class PhageScopeUpdater:
    """PhageScope 2.1 增量同步、BLAST 索引重建与 SQLite 元数据构建器。"""

    def __init__(
        self,
        db_dir: Optional[Path] = None,
        datasets: Sequence[str] = CORE_DATASETS,
        force_download: bool = False,
        num_threads: int = 12,
    ) -> None:
        self.db_dir = Path(db_dir) if db_dir is not None else DB_DIR
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.datasets = tuple(datasets)
        self.force_download = force_download
        self.num_threads = max(1, int(num_threads))
        self.target_fasta = self.db_dir / "protein_fasta" / "phagescope_proteins.faa"
        self.db_name = "phagescope_proteins"
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "NCBI-Bio-Station/PhageScopeUpdater-2.1"})

    def _probe_remote(self, url: str) -> Tuple[int, Optional[int], str]:
        """探测远端响应码、Content-Length 与 Content-Type。"""
        safe_url = validate_http_url(url)
        resp = self.session.head(safe_url, allow_redirects=True, timeout=20)
        ct = (resp.headers.get("Content-Type") or "").lower()
        cl = resp.headers.get("Content-Length")
        size = int(cl) if (cl and cl.isdigit()) else None
        return resp.status_code, size, ct

    def should_skip_download(self, url: str, dest: Path) -> bool:
        """若本地已有同名文件且字节数与远端 Content-Length 完全一致，则跳过重复下载。"""
        if self.force_download or not dest.exists() or dest.stat().st_size == 0:
            return False
        try:
            code, size, ct = self._probe_remote(url)
            if code != 200 or "text/html" in ct:
                return False
            if size is not None:
                return dest.stat().st_size == size
        except Exception as exc:
            logger.debug("校验远端文件大小失败，将按需重试下载 (%s): %s", url, exc)
        return False

    def download_file(self, url: str, dest: Path, *, optional: bool = False) -> bool:
        """
        使用多线程 Range 分片与磁盘断点续传拉取文件，严格拦截 SPA HTML 回退页。

        由于 phageapi.deepomics.org 对单连接存在带宽限制（~10 KB/s），默认对 >=2 MB 的文件
        启用多连接 Range 并发分片拉取（实测线性加速 8~12 倍），并保留 `.part` 断点。
        """
        safe_url = validate_http_url(url)
        dest.parent.mkdir(parents=True, exist_ok=True)

        # 前置检查 404 与 HTML 回退页（兼容单测 mock session.get）
        try:
            code, remote_size, ct = self._probe_remote(safe_url)
            if code == 404 and optional:
                logger.info("远端无该可选文件 (404)，已跳过: %s", safe_url)
                return False
            if "text/html" in ct:
                raise RuntimeError(f"远端返回 HTML 页面而非数据文件（链接可能已变更）: {safe_url}")
        except RuntimeError:
            raise
        except Exception:
            remote_size = None

        # 大文件 (>=2 MB) 直接委托项目内置的多线程分片 + 断点续传下载器
        if remote_size is not None and remote_size >= 2 * 1024 * 1024 and self.num_threads > 1:
            last_log = [0.0]

            def _on_progress(downloaded: int, total: int, speed_bps: float) -> None:
                now = time.monotonic()
                if now - last_log[0] >= 5.0 or (total > 0 and downloaded >= total):
                    pct = (downloaded / total * 100.0) if total > 0 else 0.0
                    logger.info(
                        "下载进度 [%s]: %.1f%% %s",
                        dest.name,
                        pct,
                        format_download_progress(downloaded, total, speed_bps),
                    )
                    last_log[0] = now

            try:
                stream_download_with_mirrors(
                    [safe_url],
                    dest,
                    progress_cb=_on_progress,
                    config=DownloadConfig(
                        connect_timeout=20.0,
                        read_timeout=45.0,
                        max_retries=5,
                        num_threads=self.num_threads,
                        min_parallel_size=2 * 1024 * 1024,
                        log_label=dest.name,
                    ),
                )
                with open(dest, "rb") as check_fh:
                    head_bytes = check_fh.read(128).lstrip().lower()
                if head_bytes.startswith((b"<!doctype html", b"<html")):
                    dest.unlink(missing_ok=True)
                    raise RuntimeError(f"下载内容为 HTML 页面而非数据文件（链接可能已变更）: {safe_url}")
                return True
            except Exception as exc:
                if optional:
                    logger.warning("可选大文件下载失败，已跳过 (%s): %s", dest.name, exc)
                    return False
                raise

        # 轻量文件走单连接流式校验下载
        part_file = dest.with_suffix(dest.suffix + ".part")
        for attempt in range(1, 4):
            try:
                with self.session.get(safe_url, stream=True, timeout=(20, 60)) as resp:
                    if resp.status_code == 404 and optional:
                        logger.info("远端无该可选文件 (404)，已跳过: %s", safe_url)
                        return False
                    resp.raise_for_status()
                    ct_get = (resp.headers.get("Content-Type") or "").lower()
                    if "text/html" in ct_get:
                        raise RuntimeError(f"远端返回 HTML 页面而非数据文件（链接可能已变更）: {safe_url}")
                    resp.raw.decode_content = False
                    total_length = int(resp.headers.get("Content-Length", 0) or 0)
                    downloaded = 0
                    with open(part_file, "wb") as fh:
                        while True:
                            chunk = resp.raw.read(131072)
                            if not chunk:
                                break
                            fh.write(chunk)
                            downloaded += len(chunk)
                    if total_length > 0 and downloaded != total_length:
                        raise IOError(f"文件下载不完整: 预期 {total_length} B, 实收 {downloaded} B")
                os.replace(part_file, dest)
                return True
            except RuntimeError:
                if part_file.exists():
                    part_file.unlink(missing_ok=True)
                raise
            except Exception as exc:
                if part_file.exists():
                    part_file.unlink(missing_ok=True)
                if attempt >= 3:
                    if optional:
                        logger.warning("可选文件下载失败，已跳过 (%s): %s", dest.name, exc)
                        return False
                    logger.error("下载文件失败 (%s): %s", dest.name, exc)
                    raise
                logger.warning("下载重试 (%d/3) %s: %s", attempt, dest.name, exc)
        return False

    def sync_all_assets(self) -> Dict[str, int]:
        """按增量清单同步全部 2.1 数据文件，返回下载/跳过统计。"""
        manifest = build_sync_manifest(self.datasets)
        stats = {"total": len(manifest), "downloaded": 0, "skipped": 0, "optional_missing": 0}
        for idx, asset in enumerate(manifest, start=1):
            dest = self.db_dir / asset.rel_path
            if self.should_skip_download(asset.url, dest):
                stats["skipped"] += 1
                logger.info("[%d/%d] 字节一致跳过: %s", idx, len(manifest), asset.label)
                continue
            logger.info("[%d/%d] 正在同步: %s -> %s", idx, len(manifest), asset.label, asset.rel_path)
            ok = self.download_file(asset.url, dest, optional=asset.optional)
            if ok:
                stats["downloaded"] += 1
            else:
                stats["optional_missing"] += 1
        return stats

    def _build_makeblastdb_command(
        self,
        staging_dir: Path,
        *,
        in_fasta: Optional[Path] = None,
        db_name: Optional[str] = None,
        title: str = "PhageScope 2.1 Curated Proteins",
    ) -> Tuple[List[str], Optional[str]]:
        """
        优先构造本机 makeblastdb 参数列表，缺失时回退 WSL 安全参数列表。

        BLAST+ v5 的 .pjs/.pdb 内部会记录 `-out` 前缀名，因此必须在独立临时子目录中使用
        最终正式库名建库，成功后整批移回正式目录，禁止改前缀重命名。
        """
        target_in = in_fasta or self.target_fasta
        target_name = db_name or self.db_name
        native_bin = ToolConfig.resolve_bio_tool("makeblastdb")
        if native_bin is not None:
            rel_in = os.path.relpath(target_in.resolve(), staging_dir.resolve())
            cmd = [
                get_short_path_name(str(native_bin)),
                "-in",
                rel_in,
                "-dbtype",
                "prot",
                "-title",
                title,
                "-out",
                target_name,
            ]
            return cmd, get_short_path_name(str(staging_dir.resolve()))

        if not WSLManager.is_available():
            raise RuntimeError("未找到本机 makeblastdb 且当前环境无可用 WSL 分发版")

        distro = WSLManager.get_best_distro()
        WSLManager.ensure_project_link()
        wsl_fasta = WSLManager.to_wsl_path(str(target_in))
        wsl_out = WSLManager.to_wsl_path(str(staging_dir / target_name))
        cmd = [
            "wsl",
            "-d",
            distro,
            "makeblastdb",
            "-in",
            wsl_fasta,
            "-dbtype",
            "prot",
            "-title",
            title,
            "-out",
            wsl_out,
        ]
        return cmd, None

    async def _build_single_blastdb(
        self,
        in_fasta: Path,
        db_name: str,
        title: str,
        staging_folder_name: str,
    ) -> bool:
        """在独立临时子目录用正式库名构建 BLAST+ v5 索引，成功后再整批移回正式目录。"""
        staging_dir = self.db_dir / staging_folder_name
        if staging_dir.exists():
            for leftover in staging_dir.glob("*"):
                if leftover.is_file():
                    leftover.unlink(missing_ok=True)
        staging_dir.mkdir(parents=True, exist_ok=True)

        logger.info("开始构建 BLAST 蛋白索引: %s", db_name)
        cmd, cwd = self._build_makeblastdb_command(staging_dir, in_fasta=in_fasta, db_name=db_name, title=title)
        logger.info("执行建库命令: %s", " ".join(cmd))
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd)
        await proc.communicate()

        if proc.returncode != 0:
            for leftover in staging_dir.glob("*"):
                if leftover.is_file():
                    leftover.unlink(missing_ok=True)
            try:
                staging_dir.rmdir()
            except OSError:
                pass
            logger.error("BLAST 索引 %s 构建失败，退出码: %s（原索引未受影响）", db_name, proc.returncode)
            return False

        staged_files = list(staging_dir.glob(f"{db_name}.*"))
        if not staged_files:
            logger.error("makeblastdb 返回 0 但未找到生成的索引文件: %s", db_name)
            return False

        new_names = {f.name for f in staged_files}
        for old_file in self.db_dir.glob(f"{db_name}.*"):
            if old_file.name not in new_names:
                old_file.unlink(missing_ok=True)
        for staged in staged_files:
            os.replace(staged, self.db_dir / staged.name)
        try:
            staging_dir.rmdir()
        except OSError:
            pass

        logger.info("BLAST 蛋白索引 %s 原子切换完成 (%d 个索引文件)", db_name, len(staged_files))
        return True

    async def build_blastdb(self) -> bool:
        """构建主蛋白库 `phagescope_proteins` BLAST+ v5 索引。"""
        return await self._build_single_blastdb(
            self.target_fasta,
            self.db_name,
            "PhageScope 2.1 Curated Proteins",
            "_staging_blastdb",
        )

    async def build_rbp_blastdb(self) -> bool:
        """构建去重 PhaRBP 候选蛋白微型专库 `phagescope_rbp`（仅 ~10 MB，用于抗突变高精度 RBP 检出）。"""
        rbp_faa = self.db_dir / "protein_fasta" / "phagescope_rbp.faa"
        if not rbp_faa.exists() or rbp_faa.stat().st_size == 0:
            logger.info("未生成 phagescope_rbp.faa，跳过 PhaRBP 微型专库构建")
            return True
        return await self._build_single_blastdb(
            rbp_faa,
            "phagescope_rbp",
            "PhageScope 2.1 PhaRBP Curated Receptors",
            "_staging_rbp_blastdb",
        )

    def _cleanup_broken_legacy_entry(self) -> None:
        """安全清理历史残留的悬空目录项 database/phagescope/phagescope（兼容 WinError 1920）。"""
        legacy_broken = self.db_dir / "phagescope"
        if not os.path.lexists(legacy_broken):
            return
        try:
            target_ok = legacy_broken.exists()
        except OSError:
            target_ok = False
        if not target_ok:
            try:
                legacy_broken.unlink()
                logger.info("已清理失效的残留符号链接: %s", legacy_broken)
            except OSError as exc:
                logger.debug("清理悬空残留项跳过 (%s): %s", legacy_broken, exc)

    async def run(
        self,
        *,
        rebuild_index_only: bool = False,
        skip_blastdb: bool = False,
        offline_build: bool = False,
    ) -> bool:
        self._cleanup_broken_legacy_entry()

        if rebuild_index_only:
            logger.info("仅执行本地 SQLite 元数据索引重建...")
            build_phagescope_sqlite_index(self.db_dir)
            if not skip_blastdb:
                await self.build_rbp_blastdb()
            return True

        if offline_build:
            logger.info("已启用离线建库模式，跳过远端下载，直接使用本地归档与元数据构建索引...")
        else:
            stats = self.sync_all_assets()
            logger.info(
                "资产同步完成: 总计 %d 项, 新下载 %d 项, 跳过未变更 %d 项, 无记录可选跳过 %d 项",
                stats["total"],
                stats["downloaded"],
                stats["skipped"],
                stats["optional_missing"],
            )

        tar_paths = [self.db_dir / f"{ds}.tar.gz" for ds in self.datasets]
        written, deduped = stream_merge_protein_tarballs(tar_paths, self.target_fasta)
        logger.info("蛋白 FASTA 流式合并完成: 唯一蛋白 %d 条 (去重跳过 %d 条)", written, deduped)
        if written == 0:
            logger.error("合并后的蛋白 FASTA 为空，中止建库")
            return False

        if not skip_blastdb:
            ok = await self.build_blastdb()
            if not ok:
                return False

        build_phagescope_sqlite_index(self.db_dir)
        if not skip_blastdb:
            await self.build_rbp_blastdb()
        return True


def _parse_cli_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PhageScope 2.1 高质量库增量同步与建库工具")
    parser.add_argument(
        "--profile",
        choices=("full", "standard"),
        default="full",
        help="同步档位：full=全部6库(含TemPhD，约1.4GB)；standard=5分离株库+ICTV+vOTU+PhaRBP(约243MB)",
    )
    parser.add_argument(
        "--datasets",
        default="",
        help="显式指定逗号分隔的数据集名称列表（设置后覆盖 --profile）",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=12,
        help="大文件多线程 Range 并发分片数（默认 12，应对远端单连接限速）",
    )
    parser.add_argument(
        "--rebuild-index-only",
        action="store_true",
        help="不联网下载，仅根据本地现有元数据重建 SQLite 高速索引",
    )
    parser.add_argument(
        "--offline-build",
        action="store_true",
        help="跳过联网下载，直接使用本地已有压缩包与元数据完成蛋白合并、BLAST 建库与 SQLite 索引",
    )
    parser.add_argument(
        "--skip-blastdb",
        action="store_true",
        help="跳过 makeblastdb 步骤（仅同步与重建 SQLite 索引）",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略本地已有同字节文件校验，强制重新下载",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    cli_args = _parse_cli_args()
    if cli_args.datasets.strip():
        selected = tuple(s.strip() for s in cli_args.datasets.split(",") if s.strip())
    else:
        selected = STANDARD_DATASETS if cli_args.profile == "standard" else CORE_DATASETS
    updater = PhageScopeUpdater(
        datasets=selected,
        force_download=cli_args.force,
        num_threads=cli_args.threads,
    )
    success = asyncio.run(
        updater.run(
            rebuild_index_only=cli_args.rebuild_index_only,
            skip_blastdb=cli_args.skip_blastdb,
            offline_build=cli_args.offline_build,
        )
    )
    sys.exit(0 if success else 1)
