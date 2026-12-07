# -*- coding: utf-8 -*-
"""TiDB Cloud 单集群双库逻辑备份归档与一致性巡检 CLI 运维脚本。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.backend.services.cloud_db.backup_and_audit import (  # noqa: E402
    export_databases_snapshot,
    run_consistency_audit,
    verify_backup_archive,
)
from src.backend.services.cloud_db_config_service import CloudDbConfigService  # noqa: E402


def _ensure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            reconfig(encoding="utf-8", errors="replace")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="NCBI Bio-Station 云端双库纯 Python 逻辑备份归档、校验与一致性巡检工具"
    )
    parser.add_argument(
        "--profile",
        default="bacterial",
        choices=("bacterial", "viral"),
        help="连接配置槽位（默认: bacterial）",
    )
    parser.add_argument(
        "--mode",
        default="backup",
        choices=("backup", "audit", "verify"),
        help="运行模式: backup（备份归档）| audit（一致性巡检）| verify（校验归档）",
    )
    parser.add_argument(
        "--output-dir",
        default="storage/cloud_db/backups",
        help="备份输出相对或绝对目录（默认: storage/cloud_db/backups）",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=30,
        help="备份保留天数（默认: 30）",
    )
    parser.add_argument(
        "--bacterial-db",
        default="biobank_bacterial",
        help="细菌库名（默认: biobank_bacterial）",
    )
    parser.add_argument(
        "--viral-db",
        default="biobank_viral",
        help="病毒/噬菌体库名（默认: biobank_viral）",
    )
    parser.add_argument(
        "--archive",
        default="",
        help="待校验的 .sql.gz 归档文件路径（--mode verify 时必填）",
    )
    parser.add_argument(
        "--config-path",
        default="",
        help="可选：指定独立 config.json 路径",
    )
    parser.add_argument(
        "--secret-store-path",
        default="",
        help="可选：指定独立 .cloud_db_secrets.json 路径",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 格式输出结果",
    )
    return parser


def _build_config_service(args: argparse.Namespace) -> Optional[CloudDbConfigService]:
    cfg = str(args.config_path or "").strip()
    sec = str(args.secret_store_path or "").strip()
    if not cfg and not sec:
        return None
    return CloudDbConfigService(
        config_path=cfg if cfg else None,
        secret_store_path=sec if sec else None,
    )


def _format_human_summary(mode: str, result: Dict[str, Any]) -> str:
    if not result.get("ok"):
        return (
            f"[FAILED] mode={mode} error_code={result.get('error_code', 'unknown')} "
            f"error={result.get('error', '')}"
        )
    if mode == "backup":
        return (
            f"[OK] backup archive={result.get('archive_path')} "
            f"sha256={result.get('sha256')} total_rows={result.get('total_rows', 0)}"
        )
    if mode == "verify":
        return (
            f"[OK] verify archive={result.get('archive_path')} "
            f"sha256={result.get('sha256')} size_bytes={result.get('size_bytes', 0)}"
        )
    status = "PASSED" if result.get("passed") else "FAILED"
    return (
        f"[{status}] audit total_issues={result.get('total_issues', 0)} "
        f"bacterial_db={result.get('bacterial_db')} viral_db={result.get('viral_db')}"
    )


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_utf8_streams()
    parser = _build_parser()
    args = parser.parse_args(argv)

    config_service = _build_config_service(args)
    exit_code = 0

    if args.mode == "verify":
        archive_arg = str(args.archive or "").strip()
        if not archive_arg:
            result: Dict[str, Any] = {
                "success": False,
                "ok": False,
                "error_code": "invalid_arguments",
                "error": "--mode verify 必须提供 --archive 参数",
            }
        else:
            result = verify_backup_archive(archive_arg)
        exit_code = 0 if result.get("ok") else 1
    elif args.mode == "audit":
        result = run_consistency_audit(
            profile_id=args.profile,
            bacterial_db=args.bacterial_db,
            viral_db=args.viral_db,
            config_service=config_service,
        )
        exit_code = 0 if (result.get("ok") and result.get("passed")) else 1
    else:
        result = export_databases_snapshot(
            profile_id=args.profile,
            output_dir=args.output_dir,
            databases=(args.bacterial_db, args.viral_db),
            retention_days=args.retention_days,
            config_service=config_service,
        )
        exit_code = 0 if result.get("ok") else 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_human_summary(args.mode, result))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
