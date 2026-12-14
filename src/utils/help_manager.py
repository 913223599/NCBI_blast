# -*- coding: utf-8 -*-
"""
帮助文档管理器
负责按语言（简体中文 / English）管理、校验并安全加载应用程序帮助文档。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

logger = logging.getLogger(__name__)
_VALID_TOPIC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

HelpLang = Literal["zh", "en"]

# 帮助目录单一事实源：(分组中文, 分组英文, [(主题ID, 中文标题, 英文标题), ...])
_HELP_CATALOG: Tuple[Tuple[str, str, Tuple[Tuple[str, str, str], ...]], ...] = (
    (
        "入门与环境",
        "Getting Started & Environment",
        (
            ("quick_start", "快速入门", "Quick Start"),
            ("startup_and_troubleshooting", "启动部署与环境排查", "Startup, Deployment & Troubleshooting"),
        ),
    ),
    (
        "序列、组装与深度分析",
        "Sequence, Assembly & Analysis",
        (
            ("local_blast", "本地 BLAST 与 16S 多样性", "Local BLAST & 16S Diversity"),
            ("genome_assembly", "NGCS 基因组拼接组装", "NGCS Genome Assembly"),
            ("analysis_workbench", "组装后分析工作台", "Post-Assembly Analysis Workbench"),
            ("figure_studio", "系统发育与科研绘图工坊", "Phylogenetics & Figure Studio"),
        ),
    ),
    (
        "菌毒种库与实验室自动化",
        "Biobank & Lab Automation",
        (
            ("strain_bank", "菌毒种库与冻存管理", "Biobank & Cryo Storage"),
            ("strain_preservation_and_coding", "批量保藏、属码规则与标签打印", "Batch Preservation, Coding & Labels"),
            ("strain_matching_and_sync", "配型谱、板读数与在线表格同步", "Phage-Host Matching & Sheet Sync"),
            ("automation_pipelines", "邮件注释与生工 16S 流水线", "Mail Annotation & Sangon 16S Pipelines"),
        ),
    ),
    (
        "数据、云同步与系统设置",
        "Data, Cloud Sync & Settings",
        (
            ("database_manager", "本地数据库部署与建库", "Local Database Deployment & Indexing"),
            ("cloud_database_and_sync", "云端数据库与多端同步", "Cloud Database & Multi-Device Sync"),
            ("history", "分析历史与任务中心", "Analysis History & Task Center"),
            ("settings", "系统设置、存储维护与更新", "Settings, Storage & Updates"),
        ),
    ),
)


def normalize_help_lang(lang: Optional[str]) -> HelpLang:
    """将语言标识归一化为 'zh' 或 'en'。"""
    cleaned = (lang or "").strip().lower()
    if cleaned.startswith("en"):
        return "en"
    return "zh"


class HelpManager:
    """帮助文档管理器单例类。"""

    _instance: Optional["HelpManager"] = None
    _initialized: bool = False

    def __new__(cls) -> "HelpManager":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self.project_root = Path(__file__).resolve().parent.parent.parent
        self.help_dir = self.project_root / "resources" / "help"
        self.en_help_dir = self.help_dir / "en"
        self._ensure_help_dir()
        self._initialized = True

    def _ensure_help_dir(self) -> None:
        """确保帮助目录存在。"""
        if not self.help_dir.exists():
            try:
                self.help_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                logger.error("无法创建帮助目录: %s", exc)

    def get_help_topics(self, lang: Optional[str] = None) -> List[str]:
        """获取指定语言下所有可用的帮助主题 ID 列表（英文缺项自动兜底中文）。"""
        norm_lang = normalize_help_lang(lang)
        topics: set[str] = set()
        if self.help_dir.exists():
            for file in self.help_dir.glob("*.md"):
                topics.add(file.stem)
        if norm_lang == "en" and self.en_help_dir.exists():
            for file in self.en_help_dir.glob("*.md"):
                topics.add(file.stem)
        return sorted(topics)

    def get_help_structure(self, lang: Optional[str] = None) -> List[Dict[str, Any]]:
        """获取按语言本地化的帮助文档分类结构。"""
        norm_lang = normalize_help_lang(lang)
        available = set(self.get_help_topics(norm_lang))
        filtered: List[Dict[str, Any]] = []
        for cat_zh, cat_en, entries in _HELP_CATALOG:
            valid_topics = [
                {
                    "id": tid,
                    "title": title_en if norm_lang == "en" else title_zh,
                }
                for tid, title_zh, title_en in entries
                if tid in available
            ]
            if valid_topics:
                filtered.append(
                    {
                        "category": cat_en if norm_lang == "en" else cat_zh,
                        "topics": valid_topics,
                    }
                )
        return filtered

    def _resolve_topic_file(self, topic_id: str, norm_lang: HelpLang) -> Optional[Path]:
        help_root = self.help_dir.resolve()
        candidates: List[Path] = []
        if norm_lang == "en":
            en_root = self.en_help_dir.resolve()
            en_path = (en_root / f"{topic_id}.md").resolve()
            if en_path.is_relative_to(en_root):
                candidates.append(en_path)
        zh_path = (help_root / f"{topic_id}.md").resolve()
        if zh_path.is_relative_to(help_root):
            candidates.append(zh_path)

        for cand in candidates:
            if cand.exists() and cand.is_file():
                return cand
        return None

    def get_help_content(self, topic_id: str, lang: Optional[str] = None) -> str:
        """获取指定主题与语言的 Markdown 帮助内容，含严格路径穿越拦截。"""
        norm_lang = normalize_help_lang(lang)
        if not isinstance(topic_id, str) or not _VALID_TOPIC_ID_RE.match(topic_id):
            logger.warning("拒绝非法帮助主题标识请求: %r", topic_id)
            return (
                "# Error\n\nInvalid help topic identifier."
                if norm_lang == "en"
                else "# 错误\n\n非法的帮助主题标识。"
            )

        file_path = self._resolve_topic_file(topic_id, norm_lang)
        if file_path is None:
            logger.warning("帮助文件未找到: topic=%s lang=%s", topic_id, norm_lang)
            return (
                f"# Error\n\nHelp topic '{topic_id}' not found."
                if norm_lang == "en"
                else f"# 错误\n\n未找到主题 '{topic_id}' 的帮助文档。"
            )

        try:
            return file_path.read_text(encoding="utf-8")
        except Exception as exc:
            logger.error("读取帮助文件失败 (%s): %s", file_path, exc)
            return (
                f"# Error\n\nFailed to load help document: {exc}"
                if norm_lang == "en"
                else f"# 错误\n\n读取帮助文件时发生错误: {exc}"
            )


def get_help_manager() -> HelpManager:
    return HelpManager()
