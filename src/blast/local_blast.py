"""
本地BLAST工具模块
使用本地数据库进行BLAST搜索，大幅提高查询速度
"""

import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from ..core.resource_guard import get_total_logical_cores

from Bio.Blast import NCBIXML
from ..workbench.models.tool_config import ToolConfig
from ..core.compat import get_short_path_name

logger = logging.getLogger(__name__)


def compute_local_blast_resource_plan(
    cpu_count: int | None = None,
    requested_threads: int | None = None,
) -> tuple[int, int]:
    """
    计算本地 BLAST 的 (最大并发子进程数, 单进程线程数)。
    严格遵守系统核心保留规则（Rule 8），确保 max_concurrent * threads <= cpu_cnt - reserved。
    """
    cpu_cnt = max(1, cpu_count if cpu_count is not None else get_total_logical_cores())
    if cpu_cnt >= 12:
        reserved = 4
    elif cpu_cnt >= 4:
        reserved = 2
    else:
        reserved = max(0, cpu_cnt - 1)

    budget = max(1, cpu_cnt - reserved)
    max_concurrent = 2 if budget >= 6 else 1
    per_proc_max = max(1, budget // max_concurrent)

    if requested_threads is not None and requested_threads > 0:
        threads_per_proc = max(1, min(requested_threads, per_proc_max))
    else:
        threads_per_proc = min(12, per_proc_max)

    return max_concurrent, threads_per_proc


# 全局并发控制：按当前主机核数限制并发 blastn/blastp 进程数，预留核心防止主机和桌面 UI 卡顿
_LOCAL_BLAST_MAX_CONCURRENT, _ = compute_local_blast_resource_plan()
_local_blast_semaphore = threading.Semaphore(_LOCAL_BLAST_MAX_CONCURRENT)

class LocalBlastExecutor:
    """
    本地BLAST执行器
    使用本地数据库进行BLAST搜索
    """

    def __init__(self, database_path="database/nt", program="blastn"):
        self.database_path = database_path
        self.program = program
        try:
            resolved = ToolConfig.resolve_bio_tool(program)
            self.blast_bin = str(resolved) if resolved else str(ToolConfig.get_tool_path(program))
        except Exception:
            self.blast_bin = program

    def check_blast_installation(self):
        """
        检查BLAST是否已安装
        使用 shutil.which 提供更健壮的跨平台检查
        """
        return shutil.which(self.blast_bin) is not None

    def download_database(self, db_name="nt", output_dir="database"):
        """下载BLAST数据库提示"""
        print(f"请手动下载数据库 {db_name} 到 {output_dir} 目录:")
        print("方法一：使用NCBI提供的工具")
        print(f"  update_blastdb.pl --decompress {db_name}")
        print("方法二：从NCBI网站下载")
        print("  https://ftp.ncbi.nih.gov/blast/db/")

    def execute_local_blast(self, sequence_file, output_file, max_hits=50, program=None, num_threads=None):
        """执行本地BLAST搜索，支持 blastn/blastp 等多种程序并开启多核并行加速"""
        # 允许每次调用时覆盖程序类型
        active_program = program or self.program
        active_bin = active_program
        try:
            resolved = ToolConfig.resolve_bio_tool(active_program)
            if resolved:
                active_bin = str(resolved)
            else:
                active_bin = str(ToolConfig.get_tool_path(active_program))
        except Exception:
            active_bin = active_program

        if not shutil.which(active_bin):
            raise FileNotFoundError(f"未找到BLAST可执行文件: {active_bin}")

        if not Path(sequence_file).exists():
             raise FileNotFoundError(f"序列文件不存在: {sequence_file}")

        # 核心优化：使用短路径解决 Windows 空格与内存映射问题
        bin_path = get_short_path_name(active_bin)
        
        # 将输入输出文件转为绝对路径后取短路径
        abs_in = str(Path(sequence_file).resolve())
        abs_out = str(Path(output_file).resolve())
        
        # 确定数据库目录并作为工作目录
        db_full_path = Path(self.database_path).resolve()
        db_dir = str(db_full_path.parent)
        db_name = db_full_path.name
        
        short_db_dir = get_short_path_name(db_dir)
        short_in = get_short_path_name(abs_in)
        short_out = get_short_path_name(abs_out)

        # 动态计算多核并行线程数与并发预算，始终保留核心防止主机和桌面 UI 卡死（规则7、规则8）
        max_concurrent, num_threads = compute_local_blast_resource_plan(
            requested_threads=num_threads
        )

        # 构建 BLAST 参数列表 (直接传 argv 列表避免 shell=True 注入风险)
        blast_cmd = [
            str(bin_path),
            "-query", str(short_in),
            "-db", str(db_name),
            "-out", str(short_out),
            "-outfmt", "5",
            "-max_target_seqs", str(max_hits),
            "-evalue", "10.0",
            "-num_threads", str(num_threads),
        ]

        # 核酸单样本鉴定优先启用 megablast 超高速算法 (提速 5~10x)
        prog_str = str(active_program).lower()
        if "blastn" in prog_str or "megablast" in prog_str:
            blast_cmd.extend(["-task", "megablast"])

        cmd_preview = " ".join(blast_cmd)

        # 优化 OpenMP 调度策略并使用常规优先级 + 无弹窗标志，避免重负载下桌面交互掉帧
        env = os.environ.copy()
        env["OMP_DYNAMIC"] = "FALSE"
        env["OMP_WAIT_POLICY"] = "PASSIVE"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

        try:
            logger.info(
                "[LocalBLAST] 执行本地多核比对 (并发上限: %s, 线程: %s, CWD: %s): %s",
                max_concurrent,
                num_threads,
                short_db_dir,
                cmd_preview,
            )

            with _local_blast_semaphore:
                proc = subprocess.Popen(
                    blast_cmd,
                    cwd=short_db_dir,
                    shell=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    creationflags=creationflags,
                )
                try:
                    _stdout, stderr = proc.communicate(timeout=3600)
                except subprocess.TimeoutExpired as exc:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3)
                    except Exception:
                        proc.kill()
                    raise RuntimeError("本地 BLAST 执行超时 (3600s) 已终止子进程") from exc
                if proc.returncode != 0:
                    raise subprocess.CalledProcessError(proc.returncode, blast_cmd, output=_stdout, stderr=stderr)
            
            if not Path(output_file).exists():
                raise RuntimeError(f"BLAST执行看似成功但未生成输出文件: {output_file}")
                
            return output_file

        except subprocess.CalledProcessError as e:
            error_msg = f"本地BLAST执行失败 (Exit code {e.returncode}):\n{e.stderr}"
            raise RuntimeError(error_msg) from e

    def parse_result(self, result_file):
        """
        解析BLAST结果
        修复了使用 next() 可能导致的 StopIteration 错误
        """
        try:
            with open(result_file, 'r', encoding='utf-8') as result_handle:
                # NCBIXML.parse 返回的是迭代器，转换为列表以安全访问
                blast_records = list(NCBIXML.parse(result_handle))

                if not blast_records:
                    logger.warning("BLAST 结果文件 %s 中未发现比对记录", result_file)
                    return None

                # 目前逻辑只处理单条序列的搜索结果
                return blast_records[0]
        except Exception as e:
            raise RuntimeError(f"解析BLAST结果失败: {e}") from e

    def display_result_summary(self, blast_record, top_hits=5):
        """显示结果摘要"""
        if not blast_record:
            print("没有可显示的BLAST记录。")
            return

        print(f"\n找到 {len(blast_record.alignments)} 个比对结果")
        print(f"\n前{top_hits}个最佳比对:")
        print("=" * 80)

        for i, alignment in enumerate(blast_record.alignments[:top_hits]):
            print(f"匹配 {i+1}:")
            print(f"标题: {alignment.title}")
            print(f"长度: {alignment.length}")

            if alignment.hsps:
                hsp = alignment.hsps[0] # 只显示最好的HSP
                print(f"E值: {hsp.expect}")
                print(f"得分: {hsp.score}")
                print(f"比对长度: {hsp.align_length}")
                if hsp.align_length > 0:
                    print(f"相似度: {hsp.identities / hsp.align_length * 100:.2f}%")
                print(f"缺口: {hsp.gaps}")

            print("=" * 80)


def main():
    executor = LocalBlastExecutor()
    if executor.check_blast_installation():
         print("[OK] BLAST+ 已正确安装")
    else:
         print("[FAIL] 未检测到 BLAST+")

if __name__ == "__main__":
    main()