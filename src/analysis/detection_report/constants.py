# -*- coding: utf-8 -*-
"""检测报告领域常量、标签枚举、列别名与养殖宿主定义。"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Tuple

SCHEMA_VERSION = 1
KNOWLEDGE_SCHEMA_ID = "QCHI-KNOWLEDGE-1.1"
MAX_IMPORT_FILE_BYTES = 18 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
MAX_SHEET_ROWS = 100_000
MAX_SHEET_COLS = 256
MAX_PHOTOS_PER_PROJECT = 60
MAX_PHOTO_FILE_BYTES = 10 * 1024 * 1024
MAX_PHOTO_TOTAL_BYTES = 16 * 1024 * 1024
MAX_PHOTO_PIXELS = 40_000_000
MAX_PHOTO_DIMENSION = 2000

TAGS: List[str] = [
    "待判断",
    "重点关注",
    "致病相关",
    "条件致病",
    "环境/常驻菌",
    "暂不关注",
    "测序失败",
    "未匹配",
]

LEGACY_TAG_MAP: Dict[str, str] = {
    "致病相关待核实": "致病相关",
    "条件致病待核实": "条件致病",
    "环境相关待核实": "环境/常驻菌",
    "一般环境相关": "环境/常驻菌",
    "本次未见致病证据": "暂不关注",
    "本次不作病原关注": "暂不关注",
    "非致病性已核实（本菌株）": "暂不关注",
    "资料不足待核实": "待判断",
    "近缘种待复核": "待判断",
}

LOW_TAGS = frozenset({"环境/常驻菌", "暂不关注"})

FOCUS_TAGS = frozenset({"重点关注", "致病相关", "条件致病"})
NON_REUSABLE_MEMORY_TAGS = frozenset({"待判断", "未匹配", "测序失败", "非致病性已核实（本菌株）"})
MANUAL_TAG_SOURCES = frozenset({"人工标注", "标注表"})
KNOWLEDGE_KINDS = frozenset(
    {"pathogen", "opportunist", "strain_dependent", "environment", "colonization", "unknown"}
)
PHOTO_KINDS: Dict[str, str] = {
    "receipt": "收样照片",
    "plate": "分离平板照片",
    "other": "其他附图",
}

NO_HIT_RE = re.compile(r"no\s*hits?|未找到匹配|未匹配|测序失败|处理中|sequencing\s*fail", re.I)
SEQ_FAIL_RE = re.compile(r"测序失败|sequencing\s*fail", re.I)
CONTROL_NAME_RE = re.compile(
    r"质控|空白|对照|阴性|阳性|blank|control|negative|positive|(?<![A-Za-z0-9])(?:qc|nc|pc|ck)(?![A-Za-z0-9])",
    re.I,
)
_POSITIVE_CTRL_RE = re.compile(r"阳性|positive|(?<![A-Za-z0-9])pc(?![A-Za-z0-9])", re.I)
_NEGATIVE_CTRL_RE = re.compile(r"阴性|空白|blank|negative|(?<![A-Za-z0-9])(?:nc|ck)(?![A-Za-z0-9])", re.I)
TASK_ID_RE = re.compile(r"QCHI-[a-f0-9]{24}")

COLUMN_ALIASES: Dict[str, List[str]] = {
    "id": ["样本编号", "样品编号", "样本ID", "样品ID", "样本号", "样品号", "原始编号", "Sample ID"],
    "species": ["鉴定物种(中文翻译)", "鉴定物种", "物种中文名"],
    "latin": ["原始鉴定物种(拉丁文)", "拉丁文", "物种拉丁名", "Scientific Name", "sscinames"],
    "distribution": ["鉴定概率分布(中文翻译)", "鉴定概率分布"],
    "identity": ["相似度 (Identity)", "相似度", "Identity", "pident"],
    "evalue": ["E值", "E-value"],
    "accession": ["访问号", "Accession"],
    "title": ["详细标题"],
    "query": [
        "查询序列",
        "查询序列ID",
        "查询ID",
        "Query ID",
        "Query",
        "qseqid",
        "Query Sequence ID",
        "序列编号",
        "序列ID",
        "Sequence ID",
    ],
}

DEFAULT_AI_PLATFORMS: List[Dict[str, str]] = [
    {"id": "deepseek", "name": "DeepSeek", "url": "https://chat.deepseek.com/"},
    {"id": "qianwen", "name": "通义千问", "url": "https://www.qianwen.com/"},
    {"id": "kimi", "name": "Kimi", "url": "https://www.kimi.com/"},
    {"id": "doubao", "name": "豆包", "url": "https://www.doubao.com/"},
    {"id": "yuanbao", "name": "腾讯元宝", "url": "https://yuanbao.tencent.com/"},
    {"id": "gemini", "name": "Gemini", "url": "https://gemini.google.com/"},
    {"id": "chatgpt", "name": "ChatGPT", "url": "https://chatgpt.com/"},
]


def now_iso() -> str:
    """返回东八区 ISO8601 秒级时间戳。"""
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")


def norm_text(value: Any) -> str:
    """空白折叠并转小写，用于学名与宿主匹配。"""
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def normalize_tag(tag: Any) -> str:
    """将历史标签无损归一到当前精简后的 8 个标准标签。"""
    text = str(tag or "").strip()
    if text in TAGS:
        return text
    return LEGACY_TAG_MAP.get(text, "待判断")


def is_control_name(text: Any) -> bool:
    """判定样本组名/编号是否属于质控、空白、阴性或阳性对照。"""
    return bool(CONTROL_NAME_RE.search(str(text or "").strip()))


def infer_control_category(text: Any) -> str:
    """依据名称细化对照材料类型。"""
    raw = str(text or "").strip()
    if _POSITIVE_CTRL_RE.search(raw):
        return "阳性对照"
    if _NEGATIVE_CTRL_RE.search(raw):
        return "阴性对照"
    return "质控对照"


def is_sequencing_failed(row: Dict[str, Any]) -> bool:
    """判定记录是否为测序失败。"""
    combined = f"{row.get('species') or ''} {row.get('latin') or ''}"
    return bool(SEQ_FAIL_RE.search(combined))


def extract_sequencing_fail_reason(row: Dict[str, Any]) -> str:
    """从测序失败行提取具体失败原因说明。"""
    species = str(row.get("species") or "").strip()
    cleaned = re.sub(r"^(?:测序失败|sequencing\s*fail(?:ed)?)\s*[:：\-]?\s*", "", species, flags=re.I).strip()
    return cleaned


def format_sequencing_fail_note(raw_reason: str, is_control: bool = False) -> str:
    """将生工原始失败文本转为客观、专业且不含内部重测话术的报告说明。"""
    if is_control:
        return "质控样本未获得有效可读序列，暂不能作为有效阴性对照"
    text = str(raw_reason or "").strip()
    if re.search(r"浓度(?:偏)?低|模板量|信号弱|无信号", text):
        return "模板浓度偏低，未获得有效测序信号"
    if re.search(r"双峰|套峰|杂峰", text):
        return "测序峰图存在杂峰或套峰，未获得有效可读序列"
    return "未获得有效可读序列"


def prefill_no_hit_row(row: Dict[str, Any], is_control: bool) -> None:
    """对测序失败或未匹配记录自动预填标签与客观说明备注（不覆盖人工备注）。"""
    if is_sequencing_failed(row):
        reason = extract_sequencing_fail_reason(row)
        row["tag"] = "测序失败"
        row["tag_source"] = "auto"
        if not str(row.get("note") or "").strip():
            row["note"] = format_sequencing_fail_note(reason, is_control=is_control)
        return
    if is_no_hit(row):
        row["tag"] = "未匹配"
        row["tag_source"] = "auto"
        if not str(row.get("note") or "").strip():
            row["note"] = "质控未检出匹配序列，符合阴性预期" if is_control else "未比对到库内参考序列"


def is_no_hit(row: Dict[str, Any]) -> bool:
    """判定记录是否未匹配或无有效拉丁名。"""
    latin = str(row.get("latin") or "").strip()
    return not latin or bool(NO_HIT_RE.search(latin))


def group_id_from_sample(sample_id: str) -> str:
    """从样本编号提取默认分组前缀（以 '-' 或 '－' 切分；前导短横如 '-5' 保留完整值）。"""
    text = str(sample_id or "").strip()
    if text.startswith(("-", "－")):
        return text
    return re.split(r"[-－]", text, maxsplit=1)[0].strip() or text


def has_chinese(text: Any) -> bool:
    """判断文本是否包含至少一个汉字。"""
    return bool(re.search(r"[\u3400-\u9fff]", str(text or "")))


def _build_hosts() -> List[Dict[str, Any]]:
    hosts: List[Dict[str, Any]] = []

    def add(name: str, group: str, categories: List[str], *aliases: str) -> None:
        hosts.append(
            {
                "name": name,
                "group": group,
                "categories": list(categories),
                "aliases": [name, *aliases],
            }
        )

    freshwater_fish: List[Tuple[str, List[str]]] = [
        ("鳜鱼", ["鳜", "桂鱼", "Siniperca chuatsi"]),
        ("鲤鱼", ["鲤", "Cyprinus carpio"]),
        ("鲫鱼", ["鲫"]),
        ("草鱼", ["草鱼"]),
        ("大口黑鲈", ["加州鲈", "Micropterus salmoides", "largemouth bass"]),
        ("乌鳢", ["黑鱼", "乌鱼"]),
        ("黄颡鱼", ["黄骨鱼", "黄辣丁", "Pelteobagrus fulvidraco", "Tachysurus fulvidraco"]),
        ("鲶鱼", ["catfish"]),
        ("罗非鱼", ["tilapia"]),
        ("鳗鲡", ["鳗鱼", "eel"]),
        ("日本鳗鲡", ["Anguilla japonica"]),
    ]
    for name, aliases in freshwater_fish:
        add(name, "鱼类", ["淡水水产"], *aliases)

    marine_fish: List[Tuple[str, List[str]]] = [
        ("大菱鲆", ["多宝鱼", "turbot"]),
        ("金头鲷", ["Sparus aurata"]),
        ("石斑鱼", ["grouper"]),
        ("大黄鱼", []),
        ("海水鱼", ["海鱼"]),
    ]
    for name, aliases in marine_fish:
        add(name, "鱼类", ["海水水产"], *aliases)

    for name, aliases in [("鲑鱼", ["三文鱼", "salmon"]), ("鳟鱼", ["trout"]), ("鲈鱼", [])]:
        add(name, "鱼类", ["淡水水产", "海水水产"], *aliases)

    add("虹鳟", "鱼类", ["淡水水产"], "Oncorhynchus mykiss", "rainbow trout")
    add("黄鳝", "鱼类", ["淡水水产"], "鳝鱼", "Monopterus albus", "rice-field eel", "swamp eel")
    add("花鲈", "鱼类", ["海水水产", "淡水水产"], "斑点海鲈", "七星鲈", "Lateolabrax maculatus")
    add("鱼", "鱼类", ["淡水水产", "海水水产"])
    add("南美白对虾", "对虾", ["海水水产", "淡水水产"], "凡纳滨对虾", "白对虾", "Penaeus vannamei", "Litopenaeus vannamei")
    add("斑节对虾", "对虾", ["海水水产"], "草虾", "Penaeus monodon")
    add("对虾", "对虾", ["海水水产"])

    for name in ("鸡", "鸭", "鹅", "火鸡"):
        add(name, name, ["家禽"])
    add("家禽", "家禽", ["家禽"])
    add("猪", "猪", ["家畜"], "仔猪", "母猪", "swine")
    add("牛", "牛", ["家畜"], "奶牛", "肉牛", "cattle")
    add("水牛", "牛", ["家畜"], "buffalo")
    add("绵羊", "羊", ["家畜"], "sheep")
    add("山羊", "羊", ["家畜"], "goat")
    add("羊", "羊", ["家畜"])
    add("家畜", "家畜", ["家畜"])
    add("中华鳖", "龟鳖", ["特种养殖", "淡水水产"], "甲鱼", "鳖", "团鱼", "Pelodiscus sinensis")
    add("龟", "龟鳖", ["特种养殖", "淡水水产"], "乌龟", "巴西龟", "草龟", "龟鳖")
    add("牛蛙", "蛙", ["特种养殖", "淡水水产"], "bullfrog", "Rana catesbeiana", "Lithobates catesbeianus", "Aquarana catesbeiana")
    add("黑斑蛙", "蛙", ["特种养殖", "淡水水产"], "Pelophylax nigromaculatus", "Rana nigromaculata")
    add("蛙", "蛙", ["特种养殖", "淡水水产"])

    extra_fish: List[Tuple[str, List[str], str]] = [
        ("牙鲆", ["Paralichthys olivaceus", "olive flounder"], "海水水产"),
        ("鰤鱼", ["Seriola quinqueradiata", "yellowtail"], "海水水产"),
        ("斜带石斑鱼", ["Epinephelus coioides"], "海水水产"),
        ("欧洲海鲈", ["Dicentrarchus labrax"], "海水水产"),
        ("斑点叉尾鮰", ["Ictalurus punctatus", "channel catfish"], "淡水水产"),
        ("三角鲂", ["Megalobrama terminalis"], "淡水水产"),
    ]
    for name, aliases, cat in extra_fish:
        add(name, "鱼类", [cat], *aliases)

    add("鸽子", "鸽", ["特种养殖", "家禽"], "鸽", "肉鸽", "乳鸽", "pigeon")
    add("鹌鹑", "鹌鹑", ["特种养殖", "家禽"], "日本鹌鹑", "quail", "Coturnix japonica")
    add("美洲鹑", "鹌鹑", ["特种养殖"], "Colinus virginianus", "bobwhite quail")
    return hosts


HOSTS: List[Dict[str, Any]] = _build_hosts()
