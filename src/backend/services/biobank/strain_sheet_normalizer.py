# -*- coding: utf-8 -*-
"""
在线菌株入库表多表合并、实验室规范清洗、字段映射与确定性内容指纹计算模块。

遵循 `docs/specs/biobank_strain_coding_and_layout_spec.md` 契约：
- 自动跳过 `编码汇总` 等汇总说明页、`示例：` 填写示范行及仅有 `保存位置` 的空白预留孔行；
- 将 Excel 序列号日期与多种分隔符日期归一化为 `YYYY-MM-DD`；
- 拆解菌株编号 (`<属码><4位流水号>`) 与来源标识 (`标识`)，解析保存位置为 `box_id` 与 `position`；
- 绝不自动规划物理冰箱架/层/抽屉坐标；
- 为定时变更检测提供确定性 SHA-256 内容指纹。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .connectors.base import SheetMeta, TabularDataset

NORMALIZER_SCHEMA_VERSION = "v3"

ALL_STRAIN_SHEETS_ID = "__all_strain_sheets__"
ALL_MATCHING_SHEETS_ID = "__all_matching_sheets__"
SOURCE_SHEET_COLUMN = "__source_sheet"

SUMMARY_SHEET_TITLES = frozenset({"编码汇总", "规则说明", "说明", "汇总", "readme", "summary"})

SOURCE_FLAG_LABELS: Dict[str, str] = {
    "-": "自采常规来源",
    "B": "购买/标准菌株",
    "G": "外部赠送",
    "P": "产品分离",
    "T": "特殊/原始保菌管",
}

BUILTIN_GENUS_RULES: Tuple[Tuple[str, str, str, str], ...] = (
    ("BDBA", "不动杆菌属", "Acinetobacter", "BDBA"),
    ("CGBE", "肠杆菌属", "Enterobacter", "CGBE"),
    ("DCBE", "大肠杆菌", "Escherichia", "DCBE"),
    ("HJBV", "弧菌属", "Vibrio", "HJBV"),
    ("JDBP", "假单胞菌属", "Pseudomonas", "JDBP"),
    ("KLBK", "克雷伯菌属", "Klebsiella", "KLBK"),
    ("LQBS", "链球菌属", "Streptococcus", "LQBS"),
    ("NMBC", "柠檬酸杆菌属", "Citrobacter", "NMBC"),
    ("PTBS", "葡萄球菌属", "Staphylococcus", "PTBS"),
    ("QDBA", "气单胞菌属", "Aeromonas", "QDBA"),
    ("SMBS", "沙门氏菌", "Salmonella", "SMBS"),
    ("SSBH", "嗜血杆菌属", "Haemophilus", "SSBH"),
    ("YBBB", "芽孢杆菌属", "Bacillus", "YBBB"),
    ("ZHBS", "志贺氏菌属", "Shigella", "ZHBS"),
    ("LDBP", "邻单胞菌属", "Plesiomonas", "LDBP"),
    ("YLBE", "伊丽莎白菌属", "Elizabethkingia", "YLBE"),
    ("RQBL", "乳球菌属", "Lactococcus", "RQBL"),
    ("XWBS", "希瓦氏菌属", "Shewanella", "XWBS"),
    ("CQBE", "肠球菌属", "Enterococcus", "CQBE"),
    ("ADBE", "爱德华氏菌", "Edwardsiella", "ADBE"),
    ("ZJ", "杂菌", "", "杂菌"),
)

BUILTIN_PHAGE_GENUS_RULES: Tuple[Tuple[str, str, str, str], ...] = (
    ("BDPA", "不动杆菌属", "Acinetobacter", "BDPA"),
    ("CGPE", "肠杆菌属", "Enterobacter", "CGPE"),
    ("DCPE", "大肠杆菌", "Escherichia", "DCPE"),
    ("HJPV", "弧菌属", "Vibrio", "HJPV"),
    ("JDPP", "假单胞菌属", "Pseudomonas", "JDPP"),
    ("KLPK", "克雷伯菌属", "Klebsiella", "KLPK"),
    ("LQPS", "链球菌属", "Streptococcus", "LQPS"),
    ("NMPC", "柠檬酸杆菌属", "Citrobacter", "NMPC"),
    ("PTPS", "葡萄球菌属", "Staphylococcus", "PTPS"),
    ("QDPA", "气单胞菌属", "Aeromonas", "QDPA"),
    ("SMPS", "沙门氏菌", "Salmonella", "SMPS"),
    ("SSPH", "嗜血杆菌属", "Haemophilus", "SSPH"),
    ("YBPB", "芽孢杆菌属", "Bacillus", "YBPB"),
    ("ZHPS", "志贺氏菌属", "Shigella", "ZHPS"),
    ("LDPP", "邻单胞菌属", "Plesiomonas", "LDPP"),
    ("YLPE", "伊丽莎白菌属", "Elizabethkingia", "YLPE"),
    ("RQPL", "乳球菌属", "Lactococcus", "RQPL"),
    ("XWPS", "希瓦氏菌属", "Shewanella", "XWPS"),
    ("CQPE", "肠球菌属", "Enterococcus", "CQPE"),
    ("ADPE", "爱德华氏菌", "Edwardsiella", "ADPE"),
)

KNOWN_GENUS_NAMES: Dict[str, str] = {
    code: cn for code, cn, _latin, _sheet in (*BUILTIN_GENUS_RULES, *BUILTIN_PHAGE_GENUS_RULES)
}

_STRAIN_CORE_ALIASES: Dict[str, Tuple[str, ...]] = {
    "sample_code": ("菌株编号", "编号", "样本编号", "sample_code", "samplecode", "code"),
    "name": ("名称", "样本名称", "菌株名", "噬菌体名称", "name", "sample_name", "strain_name"),
    "species": ("种名", "物种", "species"),
    "strain": ("菌株", "株号", "strain"),
    "sample_type": ("样本类型", "类型", "sample_type", "sampletype", "type"),
    "host": ("host", "宿主样本", "宿主", "最适宿主菌编号", "初始宿主菌编号"),
    "source": ("source", "菌株来源", "毒株来源", "来源"),
    "accession": ("accession", "登录号", "ncbi_accession"),
    "collection_date": ("collection_date", "collectiondate", "入库时间", "采集日期", "日期"),
    "country": ("country", "国家", "地区"),
    "sequence": ("sequence", "序列"),
    "storage_location": ("storage_location", "location", "保存位置", "位置"),
    "source_flag": ("source_flag", "flag", "标识"),
    "original_code": ("original_code", "原编号（其他来源需填）", "原编号(其他来源需填)", "原编号"),
    "source_sheet": (SOURCE_SHEET_COLUMN, "source_sheet", "所属分表", "分表"),
}

_EXTENDED_META_ALIASES: Dict[str, Tuple[str, ...]] = {
    "phageOriginalCode": ("phageoriginalcode", "噬菌体原始编号", "毒株原始编号"),
    "initialHostCode": ("initialhostcode", "初始宿主菌编号", "初始宿主编号"),
    "optimalHostCode": ("optimalhostcode", "最适宿主菌编号", "最适宿主编号"),
    "virulenceGenes": ("virulencegenes", "毒力基因"),
    "growthTemp": ("growthtemp", "最适培养温度", "最适扩增温度", "培养温度"),
    "maxTiter": ("maxtiter", "最高扩增效价", "最高效价"),
    "storageTiter": ("storagetiter", "入库效价", "登记效价", "保藏效价", "stocktiter", "entrytiter"),
    "optimalMedium": ("optimalmedium", "最适培养基条件", "最适培养基"),
    "lifestyle": ("lifestyle", "生活习性"),
    "selectivePlate1": ("selectiveplate1", "选择性平板1菌落特征"),
    "selectivePlate2": ("selectiveplate2", "选择性平板2菌落特征"),
    "oxidaseTest": ("oxidasetest", "氧化酶实验", "氧化酶"),
    "catalaseTest": ("catalasetest", "触媒实验", "触酶实验"),
    "isVerified": ("isverified", "是否验证"),
    "isSequenced": ("issequenced", "是否测序"),
    "isAmplificationHost": ("isamplificationhost", "是否为扩增宿主"),
    "hasDepolymeraseHalo": ("hasdepolymerasehalo", "是否有解聚环", "解聚环"),
    "isBaseFormula": ("isbaseformula", "是否为基础方", "基础方"),
    "canBeLysed": ("canbelysed", "能否被裂解"),
    "lyticPhageIds": ("lyticphageids", "裂解phage编号", "裂解噬菌体编号"),
    "commercialProductLysisTest": ("commercialproductlysistest", "市面产品裂解测试"),
    "notes": ("notes", "note", "remark", "remarks", "备注", "备注说明"),
}

_REMOTE_MANAGED_META_KEYS = frozenset(
    {
        "storageDate",
        "sourceFlag",
        "sourceFlagLabel",
        "genusCode",
        "genusName",
        "sourceSheet",
        "rawLocation",
        "boxCode",
        "slotRange",
        "originalCode",
        "rawOrigin",
        "hostSample",
        "sourceChannel",
        "phageOriginalCode",
        "initialHostCode",
        "optimalHostCode",
        "hostStrain",
        "virulenceGenes",
        "growthTemp",
        "maxTiter",
        "storageTiter",
        "optimalMedium",
        "lifestyle",
        "selectivePlate1",
        "selectivePlate2",
        "oxidaseTest",
        "catalaseTest",
        "isVerified",
        "isSequenced",
        "isAmplificationHost",
        "hasDepolymeraseHalo",
        "isBaseFormula",
        "canBeLysed",
        "lyticPhageIds",
        "commercialProductLysisTest",
        "notes",
    }
)

_SAMPLE_TYPE_MAP: Dict[str, str] = {
    "bacteria": "Bacteria",
    "bacterium": "Bacteria",
    "细菌": "Bacteria",
    "phage": "Phage",
    "bacteriophage": "Phage",
    "噬菌体": "Phage",
    "virus": "Virus",
    "病毒": "Virus",
    "fungi": "Fungi",
    "fungus": "Fungi",
    "真菌": "Fungi",
    "archaea": "Archaea",
    "古菌": "Archaea",
    "plasmid": "Plasmid",
    "质粒": "Plasmid",
    "other": "Other",
    "其他": "Other",
}

_CODE_PATTERN = re.compile(r"^([A-Z]{4}|ZJ)(\d{3,6})$")
_LOC_PATTERN = re.compile(r"^([A-Z0-9]+)-([A-Z]{2})-(\d+(?:~\d+)?)$")
_DATE_SEP_PATTERN = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$")
_EXAMPLE_PREFIXES = ("示例：", "示例:", "example:", "example：")
_PLACEHOLDER_MEANINGLESS = frozenset({"", "-", "无", "/", "\\", "na", "n/a", "none", "null"})

_REGION_SUFFIX_PATTERN = re.compile(r"(?:省|市(?!面|场|售)|区(?!别|分)|县|自治|镇|乡|村)")
_PROVINCE_KEYWORDS: Tuple[str, ...] = (
    "北京",
    "天津",
    "上海",
    "重庆",
    "河北",
    "山西",
    "辽宁",
    "吉林",
    "黑龙江",
    "江苏",
    "浙江",
    "安徽",
    "福建",
    "江西",
    "山东",
    "河南",
    "湖北",
    "湖南",
    "广东",
    "海南",
    "四川",
    "贵州",
    "云南",
    "陕西",
    "甘肃",
    "青海",
    "台湾",
    "内蒙古",
    "广西",
    "西藏",
    "宁夏",
    "新疆",
    "香港",
    "澳门",
)
_EXACT_NON_REGION_CHANNELS = frozenset(
    {
        "原始菌株",
        "疾控分离",
        "标准菌株",
        "野外分离",
        "购买",
        "标准购买",
        "赠送",
        "合作单位赠送",
        "自采",
        "实验",
        "实验室",
    }
)
_NON_REGION_CHANNEL_SUBSTRINGS: Tuple[str, ...] = (
    "疾控分离",
    "野外分离",
    "原始菌株",
    "标准菌株",
    "购买",
)
_NON_HOST_MATRIX_KEYWORDS: Tuple[str, ...] = (
    "平板",
    "保菌管",
    "水样",
    "水体",
    "塘水",
    "土样",
    "土壤",
    "淤泥",
    "泥样",
    "沉积物",
    "饲料",
    "空气",
    "环境",
    "培养基",
)


def _clean_meaningful_text(raw_val: Any) -> str:
    text = "" if raw_val is None else str(raw_val).strip()
    if text.lower() in _PLACEHOLDER_MEANINGLESS:
        return ""
    return text


def _looks_like_region(text: str) -> bool:
    """判定来源文本是否表示地理行政区划/采样地名（排除纯粹来源渠道词）。"""
    cleaned = str(text or "").strip()
    if not cleaned or cleaned in _EXACT_NON_REGION_CHANNELS:
        return False
    has_region_marker = bool(
        _REGION_SUFFIX_PATTERN.search(cleaned)
        or any(prov in cleaned for prov in _PROVINCE_KEYWORDS)
    )
    if any(ch in cleaned for ch in _NON_REGION_CHANNEL_SUBSTRINGS) and not has_region_marker:
        return False
    return has_region_marker


def _looks_like_non_host_matrix(text: str) -> bool:
    """判定宿主样本列是否实为非生物分离基质（如平板、保菌管、水样、土样等）。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return False
    return any(kw in cleaned for kw in _NON_HOST_MATRIX_KEYWORDS)


_TEST_OR_AUX_SHEET_PREFIXES = ("biostation_", "test_", "测试")
_STRAIN_ID_HEADER_KEYS = frozenset({"编号", "菌株编号", "样本编号", "sample_code", "samplecode"})
_STRAIN_BIZ_HEADER_KEYS = frozenset(
    {
        "保存位置",
        "位置",
        "种名",
        "物种",
        "宿主样本",
        "菌株来源",
        "毒株来源",
        "噬菌体原始编号",
        "初始宿主菌编号",
        "最适宿主菌编号",
        "最高扩增效价",
        "入库效价",
        "生活习性",
        "入库时间",
        "标识",
        "storage_location",
    }
)
_PHAGE_SIGNATURE_HEADERS = frozenset(
    {
        "毒株来源",
        "噬菌体原始编号",
        "初始宿主菌编号",
        "最适宿主菌编号",
        "最高扩增效价",
        "入库效价",
        "最适培养基条件",
        "生活习性",
        "是否有解聚环",
        "是否为基础方",
    }
)
_AUTO_FILL_COL_RE = re.compile(r"^col_\d+$", re.IGNORECASE)
_PHAGE_GENUS_CODE_PREFIX_RE = re.compile(r"^[A-Z]{2}P[A-Z]")


def is_summary_sheet_title(title: str) -> bool:
    """判断工作表名是否属于编码汇总或说明页。"""
    return title.strip().lower() in SUMMARY_SHEET_TITLES


def is_matching_summary_sheet_title(title: str) -> bool:
    """判定工作表标题是否为配型谱紧凑汇总视图页（如 `SMBS-汇总`、`配型汇总`）。"""
    clean = str(title or "").strip().lower()
    if not clean:
        return False
    return (
        clean in {"配型汇总", "配型结果汇总", "配型摘要"}
        or clean.endswith("-汇总")
        or clean.endswith("_汇总")
        or clean.endswith("汇总")
    )


def is_matching_matrix_sheet_title(title: str) -> bool:
    """判定工作表标题是否为配型二维矩阵展示页。"""
    clean = str(title or "").strip().lower()
    if not clean:
        return False
    if clean == "配型矩阵" or clean.endswith("-矩阵") or clean.endswith("_矩阵") or clean.endswith("矩阵"):
        return True
    return "matrix" in clean


def is_matching_matrix_grid(title: str, headers: Sequence[str]) -> bool:
    """校验工作表是否满足「噬菌体 x 宿主菌」二维配型矩阵网格结构。"""
    clean_title = str(title or "").strip()
    lower_title = clean_title.lower()
    if not clean_title or is_summary_sheet_title(clean_title) or is_matching_summary_sheet_title(clean_title):
        return False
    if any(lower_title.startswith(prefix) for prefix in _TEST_OR_AUX_SHEET_PREFIXES):
        return False
    if not is_matching_matrix_sheet_title(clean_title):
        return False
    if len(headers) < 2:
        return False
    norm_headers = {str(h or "").strip().lower() for h in headers if str(h or "").strip()}
    if "测定方法" in norm_headers or "点滴等级" in norm_headers or "裂解评分" in norm_headers:
        return False
    return any(str(h or "").strip() for h in headers[1:])


_MATCHING_PHAGE_HEADER_KEYS = frozenset(
    {"噬菌体编号", "噬菌体名称", "噬菌体", "phage_code", "phage_name", "phage"}
)
_MATCHING_HOST_HEADER_KEYS = frozenset(
    {"宿主菌编号", "宿主菌名称", "宿主编号", "宿主名称", "宿主菌", "宿主", "host_code", "host_name", "host"}
)


def is_matching_detail_sheet(title: str, headers: Sequence[str]) -> bool:
    """识别工作簿内属于配型明细长表的工作表，过滤汇总页、二维矩阵页及无关辅助页。"""
    clean_title = str(title or "").strip()
    lower_title = clean_title.lower()
    if not clean_title or is_summary_sheet_title(clean_title) or is_matching_summary_sheet_title(clean_title):
        return False
    if any(lower_title.startswith(prefix) for prefix in _TEST_OR_AUX_SHEET_PREFIXES):
        return False
    if is_matching_matrix_sheet_title(clean_title):
        return False
    if not headers:
        return False
    first_header = str(headers[0] or "").strip()
    if ("\\" in first_header or "／" in first_header) and "宿主" in first_header:
        return False
    normalized_headers = {str(h).strip().lower() for h in headers if str(h).strip()}
    return bool(normalized_headers & _MATCHING_PHAGE_HEADER_KEYS) and bool(
        normalized_headers & _MATCHING_HOST_HEADER_KEYS
    )


def is_strain_inventory_sheet(title: str, headers: List[str]) -> bool:
    """识别工作簿内真正属于菌株入库分表的工作表，过滤编码汇总、自定义 DB 测试页及非菌株辅助页。"""
    clean_title = str(title or "").strip()
    lower_title = clean_title.lower()
    if not clean_title or is_summary_sheet_title(clean_title):
        return False
    if any(lower_title.startswith(prefix) for prefix in _TEST_OR_AUX_SHEET_PREFIXES):
        return False
    if not headers:
        return False
    normalized_headers = {str(h).strip().lower() for h in headers if str(h).strip()}
    if not (normalized_headers & _STRAIN_ID_HEADER_KEYS):
        return False
    return bool(normalized_headers & _STRAIN_BIZ_HEADER_KEYS)


def normalize_excel_date(raw_val: Any) -> Optional[str]:
    """将 Excel 序列天数或 YYYY/M/D 等字符串统一为 YYYY-MM-DD。"""
    if raw_val is None:
        return None
    if isinstance(raw_val, datetime):
        return raw_val.strftime("%Y-%m-%d")

    text = str(raw_val).strip()
    if not text:
        return None

    m = _DATE_SEP_PATTERN.match(text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"

    try:
        num = float(text)
        if 20000 <= num <= 80000 and str(int(round(num))) == text.split(".")[0].lstrip("+"):
            dt = datetime(1899, 12, 30) + timedelta(days=int(round(num)))
            return dt.strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        pass

    return text


def normalize_sample_type(raw_val: Any, *, default: str = "Bacteria") -> str:
    """将样本类型规整为前端 SampleCategory 兼容格式。"""
    text = "" if raw_val is None else str(raw_val).strip()
    if not text:
        return default
    return _SAMPLE_TYPE_MAP.get(text.lower(), text)


def _cell(row: List[Any], idx: Optional[int]) -> str:
    if idx is None or idx < 0 or idx >= len(row):
        return ""
    val = row[idx]
    return "" if val is None else str(val).strip()


def _cell_raw(row: List[Any], idx: Optional[int]) -> Any:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    return row[idx]


def _resolve_col_indices(
    headers: List[str],
    mapping: Optional[Dict[str, Any]],
    aliases: Dict[str, Tuple[str, ...]],
) -> Dict[str, int]:
    header_lower = {h.strip().lower(): idx for idx, h in enumerate(headers) if h.strip()}
    resolved: Dict[str, int] = {}
    user_map = mapping or {}

    for target_key, alias_list in aliases.items():
        if target_key in user_map and user_map[target_key] not in (None, ""):
            mapped = user_map[target_key]
            if isinstance(mapped, int) and 0 <= mapped < len(headers):
                resolved[target_key] = mapped
                continue
            mapped_str = str(mapped).strip().lower()
            if mapped_str in header_lower:
                resolved[target_key] = header_lower[mapped_str]
                continue
        for alias in alias_list:
            alias_low = alias.lower()
            if alias_low in header_lower:
                resolved[target_key] = header_lower[alias_low]
                break
        if target_key == "commercialProductLysisTest" and target_key not in resolved:
            for idx, h in enumerate(headers):
                h_norm = h.strip().lower()
                if h_norm.startswith("市面产品裂解测试") or "产品裂解测试" in h_norm:
                    resolved[target_key] = idx
                    break
    return resolved


def _resolve_col_indices_multi(
    headers: List[str],
    mapping: Optional[Dict[str, Any]],
    aliases: Dict[str, Tuple[str, ...]],
) -> Dict[str, List[int]]:
    """支持合并工作簿同名语义多列（如菌株来源 + 毒株来源）保留全部列下标，逐行取首个非空值。"""
    header_lower_lists: Dict[str, List[int]] = {}
    for idx, h in enumerate(headers):
        key = h.strip().lower()
        if key:
            header_lower_lists.setdefault(key, []).append(idx)

    resolved: Dict[str, List[int]] = {}
    user_map = mapping or {}

    for target_key, alias_list in aliases.items():
        idxs: List[int] = []
        if target_key in user_map and user_map[target_key] not in (None, ""):
            mapped = user_map[target_key]
            if isinstance(mapped, int) and 0 <= mapped < len(headers):
                resolved[target_key] = [mapped]
                continue
            mapped_str = str(mapped).strip().lower()
            if mapped_str in header_lower_lists:
                resolved[target_key] = list(header_lower_lists[mapped_str])
                continue
        for alias in alias_list:
            alias_low = alias.lower()
            for col_i in header_lower_lists.get(alias_low, []):
                if col_i not in idxs:
                    idxs.append(col_i)
        if target_key == "commercialProductLysisTest" and not idxs:
            for idx, h in enumerate(headers):
                h_norm = h.strip().lower()
                if h_norm.startswith("市面产品裂解测试") or "产品裂解测试" in h_norm:
                    idxs.append(idx)
        if idxs:
            resolved[target_key] = idxs
    return resolved


def _first_nonempty_cell(row: List[Any], indices: Optional[List[int]]) -> str:
    if not indices:
        return ""
    for idx in indices:
        val = _cell(row, idx)
        if val:
            return val
    return ""


def _first_nonempty_raw(row: List[Any], indices: Optional[List[int]]) -> Any:
    if not indices:
        return None
    for idx in indices:
        raw_val = _cell_raw(row, idx)
        if raw_val not in (None, ""):
            if isinstance(raw_val, str) and not raw_val.strip():
                continue
            return raw_val
    return None


def _is_example_row(sample_code: str, name: str, species: str) -> bool:
    for val in (sample_code, name, species):
        low = val.strip().lower()
        if any(low.startswith(prefix) for prefix in _EXAMPLE_PREFIXES):
            return True
    return False


def _parse_code_fields(sample_code: str, sample_type: str, source_flag: str) -> Dict[str, Any]:
    upper = sample_code.strip().upper()
    code_genus: Optional[str] = None
    code_serial: Optional[int] = None
    match = _CODE_PATTERN.match(upper)
    if match:
        code_genus = match.group(1)
        code_serial = int(match.group(2))
    elif upper.startswith("ZJ") and upper[2:].isdigit():
        code_genus = "ZJ"
        code_serial = int(upper[2:])

    code_category: Optional[str] = None
    if sample_type == "Bacteria":
        code_category = "B"
    elif sample_type == "Phage":
        code_category = "P"

    return {
        "code_source": source_flag or None,
        "code_category": code_category,
        "code_genus": code_genus,
        "code_serial": code_serial,
    }


def _parse_location_fields(raw_location: str) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
    loc = raw_location.strip()
    if not loc:
        return None, None, {}
    meta: Dict[str, Any] = {"rawLocation": loc}
    match = _LOC_PATTERN.match(loc.upper())
    if not match:
        return None, loc, meta
    prefix, box_code, slot_range = match.group(1), match.group(2), match.group(3)
    meta["boxCode"] = box_code
    meta["slotRange"] = slot_range
    meta["_locationPrefix"] = prefix
    return f"{prefix}-{box_code}", loc, meta


def _has_nonempty_autofill_col(ds: TabularDataset, col_idx: int) -> bool:
    for row in ds.rows:
        if col_idx < len(row) and row[col_idx] is not None and str(row[col_idx]).strip() != "":
            return True
    return False


_BACTERIA_GENUS_CODE_PREFIX_RE = re.compile(r"^[A-Z]{2}B[A-Z]")


def _infer_row_sample_type(
    raw_explicit_type: str,
    *,
    headers_are_phage: bool,
    sample_code: str,
    source_sheet: str,
    species: str,
    row_has_phage_ext: bool = False,
    is_merged_multi_sheet: bool = False,
) -> str:
    if raw_explicit_type:
        return normalize_sample_type(raw_explicit_type, default="Bacteria")
    code_upper = sample_code.strip().upper()
    sheet_upper = source_sheet.strip().upper()
    sp_lower = species.lower()
    if (
        (len(code_upper) >= 4 and bool(_PHAGE_GENUS_CODE_PREFIX_RE.match(code_upper)))
        or (len(sheet_upper) == 4 and bool(_PHAGE_GENUS_CODE_PREFIX_RE.match(sheet_upper)))
        or "噬菌体" in species
        or "phage" in sp_lower
        or row_has_phage_ext
    ):
        return "Phage"
    if (
        (len(code_upper) >= 4 and bool(_BACTERIA_GENUS_CODE_PREFIX_RE.match(code_upper)))
        or code_upper.startswith("ZJ")
        or (len(sheet_upper) == 4 and bool(_BACTERIA_GENUS_CODE_PREFIX_RE.match(sheet_upper)))
        or source_sheet.strip() == "杂菌"
    ):
        return "Bacteria"
    if not is_merged_multi_sheet and headers_are_phage:
        return "Phage"
    return "Bacteria"


def _merge_selected_sheets(
    included_sheets: List[Tuple[SheetMeta, TabularDataset]],
    *,
    source_label: str,
    source_url: Optional[str] = None,
) -> TabularDataset:
    """将已筛出的多张同构工作表合并为带 `__source_sheet` 溯源列的对齐数据集。"""
    merged_headers: List[str] = []
    seen_headers: set[str] = set()

    for _meta, ds in included_sheets:
        for col_idx, raw_header in enumerate(ds.headers):
            h = str(raw_header).strip()
            if not h or h in seen_headers:
                continue
            if _AUTO_FILL_COL_RE.match(h) and not _has_nonempty_autofill_col(ds, col_idx):
                continue
            seen_headers.add(h)
            merged_headers.append(h)

    if SOURCE_SHEET_COLUMN not in seen_headers:
        merged_headers.append(SOURCE_SHEET_COLUMN)

    header_pos = {h: idx for idx, h in enumerate(merged_headers)}
    width = len(merged_headers)
    merged_rows: List[List[Any]] = []
    sheet_col_idx = header_pos[SOURCE_SHEET_COLUMN]

    for meta, ds in included_sheets:
        local_positions = [header_pos.get(str(h).strip()) for h in ds.headers]
        for row in ds.rows:
            out_row: List[Any] = [""] * width
            for src_idx, val in enumerate(row):
                if src_idx >= len(local_positions):
                    break
                dst_idx = local_positions[src_idx]
                if dst_idx is not None:
                    out_row[dst_idx] = "" if val is None else val
            out_row[sheet_col_idx] = meta.title
            merged_rows.append(out_row)

    return TabularDataset(
        headers=merged_headers,
        rows=merged_rows,
        source_label=source_label,
        source_url=source_url,
    )


def merge_matching_workbook_sheets(
    sheets: List[Tuple[SheetMeta, TabularDataset]],
    *,
    source_url: Optional[str] = None,
) -> TabularDataset:
    """将工作簿内全部分属配型明细表合并为单一对齐数据集（自动跳过矩阵页与汇总页）。"""
    included = [
        (meta, ds)
        for meta, ds in sheets
        if is_matching_detail_sheet(meta.title, ds.headers)
    ]
    return _merge_selected_sheets(
        included,
        source_label=f"merged:{len(included)}_matching_sheets",
        source_url=source_url,
    )


def detect_matching_workbook_mode(
    sheets: Sequence[Tuple[SheetMeta, TabularDataset]],
) -> str:
    """识别配型工作簿为新方案「matrix_workbook」还是旧双表「detail_workbook」。"""
    has_matrix = any(is_matching_matrix_grid(meta.title, ds.headers) for meta, ds in sheets)
    has_detail = any(is_matching_detail_sheet(meta.title, ds.headers) for meta, ds in sheets)
    has_matching_summary = any(is_matching_summary_sheet_title(meta.title) for meta, _ds in sheets)
    if has_matrix and (has_matching_summary or not has_detail):
        return "matrix_workbook"
    if has_detail:
        return "detail_workbook"
    if has_matrix:
        return "matrix_workbook"
    return "unknown"


def merge_matching_matrix_workbook_sheets(
    sheets: Sequence[Tuple[SheetMeta, TabularDataset]],
    *,
    source_url: Optional[str] = None,
) -> TabularDataset:
    """采集工作簿内全部有效配型矩阵页，附带多矩阵原始清单供双向矩阵规范化解析。"""
    included = [
        (meta, ds)
        for meta, ds in sheets
        if is_matching_matrix_grid(meta.title, ds.headers)
    ]
    if not included:
        return TabularDataset(
            headers=[],
            rows=[],
            source_label="merged:0_matching_matrices",
            source_url=source_url,
            raw_payload={"matching_pull_kind": "matrix_workbook", "sheets": []},
        )
    first_meta, first_ds = included[0]
    sheet_entries = [
        {
            "title": meta.title,
            "headers": list(ds.headers),
            "rows": [list(r) for r in ds.rows],
        }
        for meta, ds in included
    ]
    return TabularDataset(
        headers=list(first_ds.headers),
        rows=[list(r) for r in first_ds.rows],
        source_label=f"merged:{len(included)}_matching_matrices:{first_meta.title}",
        source_url=source_url,
        raw_payload={"matching_pull_kind": "matrix_workbook", "sheets": sheet_entries},
    )


def extract_matching_workbook_dataset(
    sheets: List[Tuple[SheetMeta, TabularDataset]],
    *,
    source_url: Optional[str] = None,
) -> TabularDataset:
    """按工作簿架构自动择优提取全库拉取数据集：矩阵主导工作簿优先走双向矩阵，否则兼容明细长表。"""
    if detect_matching_workbook_mode(sheets) == "matrix_workbook":
        return merge_matching_matrix_workbook_sheets(sheets, source_url=source_url)
    return merge_matching_workbook_sheets(sheets, source_url=source_url)


def merge_strain_workbook_sheets(
    sheets: List[Tuple[SheetMeta, TabularDataset]],
    *,
    source_url: Optional[str] = None,
) -> TabularDataset:
    """将工作簿内除编码汇总外的全部菌株分表合并为单一对齐数据集（自动剔除纯空 Col_XX 尾列）。"""
    included = [
        (meta, ds)
        for meta, ds in sheets
        if is_strain_inventory_sheet(meta.title, ds.headers)
    ]
    return _merge_selected_sheets(
        included,
        source_label=f"全部菌株分表合并 ({len(included)} 表)",
        source_url=source_url,
    )


def filter_included_sheets(
    sheets: List[Tuple[SheetMeta, TabularDataset]],
    predicate: Callable[[str, List[str]], bool],
) -> List[Tuple[SheetMeta, TabularDataset]]:
    """按给定判定函数筛选有效分表。"""
    return [(meta, ds) for meta, ds in sheets if predicate(meta.title, ds.headers)]


def _extract_origin_and_host_semantics(
    raw_origin: str,
    raw_host_sample: str,
    raw_country_col: str,
    *,
    fallback_host_to_source: bool = True,
) -> Tuple[Optional[str], Optional[str], Optional[str], Dict[str, str]]:
    """
    将远端 `菌株来源` 与 `宿主样本` 精准拆解为 `country` / `source` / `host`，
    同时保留原始值 (`rawOrigin`, `hostSample`, `sourceChannel`) 供审计与双向写回。
    噬菌体行应传 `fallback_host_to_source=False`，防止宿主菌编号污染毒株来源。
    """
    meta_extra: Dict[str, str] = {}
    if raw_origin:
        meta_extra["rawOrigin"] = raw_origin
    if raw_host_sample and fallback_host_to_source:
        meta_extra["hostSample"] = raw_host_sample

    country_val = raw_country_col
    source_channel = ""
    if raw_origin:
        if _looks_like_region(raw_origin):
            if not country_val:
                country_val = raw_origin
        else:
            source_channel = raw_origin
            meta_extra["sourceChannel"] = source_channel

    host_val = ""
    source_parts: List[str] = []
    if source_channel:
        source_parts.append(source_channel)

    if raw_host_sample:
        if _looks_like_non_host_matrix(raw_host_sample):
            host_val = ""
            if raw_host_sample not in source_parts:
                source_parts.append(raw_host_sample)
        else:
            host_val = raw_host_sample
            if fallback_host_to_source and not source_parts:
                source_parts.append(raw_host_sample)

    source_out = " / ".join(source_parts) if source_parts else None
    return country_val or None, source_out, host_val or None, meta_extra


def normalize_strain_rows_detailed(
    dataset: TabularDataset,
    mapping: Optional[Dict[str, Any]] = None,
    *,
    genus_name_map: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """按实验室菌株与噬菌体入库表规范归一化多列字段并输出清洗与校验摘要。"""
    core_idx_multi = _resolve_col_indices_multi(dataset.headers, mapping, _STRAIN_CORE_ALIASES)
    ext_idx_multi = _resolve_col_indices_multi(dataset.headers, mapping, _EXTENDED_META_ALIASES)
    headers_set = {str(h).strip() for h in dataset.headers if str(h).strip()}
    headers_are_phage = bool(headers_set & _PHAGE_SIGNATURE_HEADERS)
    is_merged_multi_sheet = bool(core_idx_multi.get("source_sheet"))
    phage_only_cols = [
        idx
        for idx, h in enumerate(dataset.headers)
        if str(h).strip() in _PHAGE_SIGNATURE_HEADERS
    ]

    merged_genus_names: Dict[str, str] = dict(KNOWN_GENUS_NAMES)
    if genus_name_map:
        for g_code, g_cn in genus_name_map.items():
            clean_code = str(g_code or "").strip().upper()
            clean_cn = str(g_cn or "").strip()
            if clean_code and clean_cn:
                merged_genus_names[clean_code] = clean_cn

    normalized: List[Dict[str, Any]] = []
    skipped_example_rows = 0
    skipped_placeholder_rows = 0
    skipped_blank_rows = 0
    warnings: List[str] = []
    sheet_counts: Dict[str, int] = {}

    for raw_row in dataset.rows:
        sample_code = _first_nonempty_cell(raw_row, core_idx_multi.get("sample_code"))
        name_raw = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("name")))
        if sample_code and name_raw == sample_code:
            name_raw = ""
        species = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("species")))

        if _is_example_row(sample_code, name_raw, species):
            skipped_example_rows += 1
            continue

        if not sample_code and not name_raw and not species:
            skipped_placeholder_rows += 1
            continue

        source_flag = _first_nonempty_cell(raw_row, core_idx_multi.get("source_flag"))
        original_code = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("original_code")))
        explicit_strain = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("strain")))
        raw_origin = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("source")))
        raw_country_col = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("country")))
        accession_val = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("accession")))
        seq_val = _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("sequence")))
        collection_date = normalize_excel_date(_first_nonempty_raw(raw_row, core_idx_multi.get("collection_date")))

        ext_values: Dict[str, str] = {}
        has_meaningful_ext = False
        for meta_key, idx_list in ext_idx_multi.items():
            val = _first_nonempty_cell(raw_row, idx_list)
            if val:
                ext_values[meta_key] = val
                if val.lower() not in _PLACEHOLDER_MEANINGLESS:
                    has_meaningful_ext = True

        phage_original_code = _clean_meaningful_text(ext_values.get("phageOriginalCode"))
        optimal_host_code = _clean_meaningful_text(ext_values.get("optimalHostCode"))
        initial_host_code = _clean_meaningful_text(ext_values.get("initialHostCode"))
        raw_host_sample = (
            optimal_host_code
            or initial_host_code
            or _clean_meaningful_text(_first_nonempty_cell(raw_row, core_idx_multi.get("host")))
        )
        row_has_phage_ext = any(bool(_cell(raw_row, c_idx)) for c_idx in phage_only_cols)

        # 过滤仅有编号 + 保存位置而核心业务字段全空的预留编号空行
        if not name_raw and not species:
            has_core_business = any(
                (
                    collection_date,
                    raw_origin,
                    raw_host_sample,
                    original_code,
                    explicit_strain,
                    phage_original_code,
                    raw_country_col,
                    accession_val,
                    seq_val,
                    _clean_meaningful_text(source_flag),
                    has_meaningful_ext,
                )
            )
            if not has_core_business:
                skipped_blank_rows += 1
                continue

        name = name_raw or sample_code or species
        if not name and not sample_code:
            skipped_placeholder_rows += 1
            continue

        source_sheet = _first_nonempty_cell(raw_row, core_idx_multi.get("source_sheet"))
        strain_val = explicit_strain or phage_original_code or original_code
        sample_type = _infer_row_sample_type(
            _first_nonempty_cell(raw_row, core_idx_multi.get("sample_type")),
            headers_are_phage=headers_are_phage,
            sample_code=sample_code,
            source_sheet=source_sheet,
            species=species,
            row_has_phage_ext=row_has_phage_ext,
            is_merged_multi_sheet=is_merged_multi_sheet,
        )
        storage_location = _first_nonempty_cell(raw_row, core_idx_multi.get("storage_location"))
        box_id, position, loc_meta = _parse_location_fields(storage_location)
        loc_prefix = str(loc_meta.pop("_locationPrefix", "") or "")

        if source_sheet:
            sheet_counts[source_sheet] = sheet_counts.get(source_sheet, 0) + 1
            sheet_upper = source_sheet.strip().upper()
            if (
                len(sheet_upper) == 4
                and sheet_upper.isalpha()
                and loc_prefix
                and loc_prefix != sheet_upper
                and loc_prefix != "ZJ"
                and len(warnings) < 50
            ):
                warnings.append(
                    f"分表 {source_sheet} 中菌株 {sample_code or name} 的保存位置前缀 ({loc_prefix}) 与所属属码不一致 ({storage_location})"
                )

        country_out, source_out, host_out, origin_meta = _extract_origin_and_host_semantics(
            raw_origin,
            raw_host_sample,
            raw_country_col,
            fallback_host_to_source=(sample_type != "Phage"),
        )

        code_fields = _parse_code_fields(sample_code, sample_type, source_flag)
        metadata: Dict[str, Any] = {}
        if collection_date:
            metadata["storageDate"] = collection_date
        if source_flag:
            metadata["sourceFlag"] = source_flag
            flag_label = SOURCE_FLAG_LABELS.get(source_flag.upper() if source_flag != "-" else "-")
            if flag_label:
                metadata["sourceFlagLabel"] = flag_label
        if code_fields["code_genus"]:
            code_genus_upper = str(code_fields["code_genus"]).upper()
            metadata["genusCode"] = code_genus_upper
            genus_name = merged_genus_names.get(code_genus_upper)
            if genus_name:
                metadata["genusName"] = genus_name
        if source_sheet:
            metadata["sourceSheet"] = source_sheet
        if original_code:
            metadata["originalCode"] = original_code
        metadata.update(origin_meta)
        metadata.update(loc_meta)
        metadata.update(ext_values)
        if sample_type == "Phage" and host_out and not metadata.get("hostStrain"):
            metadata["hostStrain"] = host_out

        normalized.append(
            {
                "name": name,
                "sample_code": sample_code or None,
                "species": species or None,
                "strain": strain_val or None,
                "sample_type": sample_type,
                "sequence_type": "DNA" if seq_val else None,
                "host": host_out,
                "source": source_out,
                "accession": accession_val or None,
                "collection_date": collection_date,
                "country": country_out,
                "sequence": seq_val or None,
                "box_id": box_id,
                "position": position,
                "code_source": code_fields["code_source"],
                "code_category": code_fields["code_category"],
                "code_genus": code_fields["code_genus"],
                "code_serial": code_fields["code_serial"],
                "metadata": metadata,
            }
        )

    stats = {
        "skipped_example_rows": skipped_example_rows,
        "skipped_placeholder_rows": skipped_placeholder_rows,
        "skipped_blank_rows": skipped_blank_rows,
        "warnings": warnings,
        "warning_count": len(warnings),
        "sheet_counts": sheet_counts,
    }
    return normalized, stats


def merge_strain_metadata(
    existing_raw: Any,
    remote_meta: Optional[Dict[str, Any]],
    *,
    connector_id: Optional[str] = None,
    sheet_id: Optional[str] = None,
    synced_at: Optional[str] = None,
    missing_from_remote: bool = False,
    baseline_fields: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """合并本地与远端元数据：保留本地自定义键，清理已清空的远端管理键并更新溯源与基线快照。"""
    merged: Dict[str, Any] = {}
    if isinstance(existing_raw, str) and existing_raw.strip():
        try:
            loaded = json.loads(existing_raw)
            if isinstance(loaded, dict):
                merged.update(loaded)
        except json.JSONDecodeError:
            pass
    elif isinstance(existing_raw, dict):
        merged.update(existing_raw)

    raw_prev_rs = merged.get("remoteSync")
    prev_remote_sync: Dict[str, Any] = dict(raw_prev_rs) if isinstance(raw_prev_rs, dict) else {}
    raw_prev_bf = prev_remote_sync.get("baselineFields")
    prev_baseline: Optional[Dict[str, Any]] = dict(raw_prev_bf) if isinstance(raw_prev_bf, dict) else None

    if remote_meta is not None:
        for key in _REMOTE_MANAGED_META_KEYS:
            if key in merged and key not in remote_meta:
                del merged[key]
        for key, val in remote_meta.items():
            if val not in (None, ""):
                merged[key] = val

    if connector_id or synced_at or baseline_fields is not None:
        next_rs: Dict[str, Any] = {
            "connectorId": connector_id or str(prev_remote_sync.get("connectorId") or ""),
            "sheetId": sheet_id or str(prev_remote_sync.get("sheetId") or ""),
            "syncedAt": synced_at or str(prev_remote_sync.get("syncedAt") or ""),
            "missingFromRemote": missing_from_remote,
        }
        if baseline_fields is not None:
            next_rs["baselineFields"] = dict(baseline_fields)
        elif prev_baseline is not None:
            next_rs["baselineFields"] = prev_baseline
        merged["remoteSync"] = next_rs
    return merged


def _comparable_meta_subset(meta: Any) -> Dict[str, Any]:
    if isinstance(meta, str) and meta.strip():
        try:
            loaded = json.loads(meta)
            meta = loaded if isinstance(loaded, dict) else {}
        except json.JSONDecodeError:
            meta = {}
    elif not isinstance(meta, dict):
        meta = {}
    return {
        k: v
        for k, v in meta.items()
        if k in _REMOTE_MANAGED_META_KEYS and v not in (None, "")
    }


def is_strain_record_changed(existing_row: Any, incoming: Dict[str, Any]) -> bool:
    """精确比对本地 records 行与远端归一化行是否存在实际业务字段差异。"""
    scalar_fields = (
        "name",
        "accession",
        "species",
        "strain",
        "sample_type",
        "sequence_type",
        "source",
        "host",
        "collection_date",
        "country",
        "box_id",
        "position",
        "sample_code",
        "code_source",
        "code_category",
        "code_genus",
    )
    row_keys = set(existing_row.keys())
    has_local_seq = bool("sequence" in row_keys and str(existing_row["sequence"] or "").strip())
    has_physical_freezer = bool("freezer_id" in row_keys and str(existing_row["freezer_id"] or "").strip())

    for field in scalar_fields:
        old_val = existing_row[field] if field in row_keys else None
        new_val = incoming.get(field)
        old_norm = "" if old_val is None else str(old_val).strip()
        new_norm = "" if new_val is None else str(new_val).strip()
        if new_norm != old_norm:
            # 远端无序列时保留本地已有 accession 及已绑定序列的 sequence_type
            if field == "accession" and new_norm == "" and old_norm != "":
                continue
            if field == "sequence_type" and new_norm == "" and has_local_seq:
                continue
            # 已放入物理冰箱的菌株本地保留物理 box_id，不与远端逻辑盒号触发假变更
            if field == "box_id" and has_physical_freezer:
                continue
            return True

    old_serial = existing_row["code_serial"] if "code_serial" in existing_row.keys() else None
    new_serial = incoming.get("code_serial")
    if old_serial != new_serial:
        return True

    old_meta = _comparable_meta_subset(
        existing_row["metadata"] if "metadata" in existing_row.keys() else None
    )
    new_meta = _comparable_meta_subset(incoming.get("metadata"))
    if old_meta != new_meta:
        return True

    # 若之前被软标记为失联而远端重新出现，也视为需要同步状态回正
    raw_meta = existing_row["metadata"] if "metadata" in existing_row.keys() else None
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            loaded_meta = json.loads(raw_meta)
            if isinstance(loaded_meta, dict):
                remote_sync = loaded_meta.get("remoteSync")
                if isinstance(remote_sync, dict) and remote_sync.get("missingFromRemote") is True:
                    return True
        except json.JSONDecodeError:
            pass
    return False


_EMPTY_SHELL_IGNORED_META_KEYS = frozenset(
    {
        "genusCode",
        "genusName",
        "sourceSheet",
        "rawLocation",
        "boxCode",
        "slotRange",
        "remoteSync",
    }
)


def _row_val(row: Any, key: str) -> Any:
    if hasattr(row, "get"):
        return row.get(key)
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def is_empty_shell_strain_record(row_dict: Mapping[str, Any]) -> bool:
    """判断一条菌株记录是否仅为无核心业务内容与人工定位的空壳预留行。"""
    if _clean_meaningful_text(_row_val(row_dict, "species")) != "":
        return False

    sample_code_raw = _row_val(row_dict, "sample_code")
    sample_code_clean = "" if sample_code_raw is None else str(sample_code_raw).strip()
    name_raw = _row_val(row_dict, "name")
    name_clean = "" if name_raw is None else str(name_raw).strip()
    if _clean_meaningful_text(name_clean) != "" and name_clean != sample_code_clean:
        return False

    for field in (
        "accession",
        "strain",
        "source",
        "host",
        "collection_date",
        "country",
        "sequence",
        "code_species",
        "code_passage",
    ):
        val = _row_val(row_dict, field)
        if val is not None and str(val).strip() != "":
            return False

    if _clean_meaningful_text(_row_val(row_dict, "code_source")) != "":
        return False

    for loc_field in ("freezer_id", "shelf_id", "cabinet_id", "drawer_id"):
        val = _row_val(row_dict, loc_field)
        if val is not None and str(val).strip() != "":
            return False

    raw_meta = _row_val(row_dict, "metadata")
    meta_dict: Dict[str, Any] = {}
    if isinstance(raw_meta, str):
        stripped_meta = raw_meta.strip()
        if stripped_meta:
            try:
                loaded = json.loads(stripped_meta)
            except json.JSONDecodeError:
                return False
            if not isinstance(loaded, dict):
                return False
            meta_dict = loaded
    elif isinstance(raw_meta, dict):
        meta_dict = dict(raw_meta)
    elif raw_meta is not None:
        return False

    for key, val in meta_dict.items():
        if key in _EMPTY_SHELL_IGNORED_META_KEYS:
            continue
        if key == "sourceFlag":
            flag_str = "" if val is None else str(val).strip()
            if flag_str in {"", "-"}:
                continue
            return False
        if key == "sourceFlagLabel":
            label_str = "" if val is None else str(val).strip()
            if label_str in {"", "自采常规来源"}:
                continue
            return False
        if val is None:
            continue
        if isinstance(val, str) and not val.strip():
            continue
        if isinstance(val, (dict, list, tuple, set)) and len(val) == 0:
            continue
        return False

    return True


def compute_normalized_fingerprint(
    rows: Iterable[Dict[str, Any]],
    *,
    target_type: str = "strain_records",
) -> str:
    """对归一化数据集生成顺序无关的确定性 SHA-256 指纹。"""
    canonical_rows: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item.pop("synced_at", None)
        meta = item.get("metadata")
        if isinstance(meta, dict):
            cleaned_meta = dict(meta)
            cleaned_meta.pop("remoteSync", None)
            item["metadata"] = cleaned_meta
        if target_type == "matching_assays":
            # 规范化 condition_patch：17 列旧表与 19 列空表型标记/空时点表保持同一指纹
            raw_patch = item.pop("condition_patch", None)
            if isinstance(raw_patch, dict):
                compact_patch: Dict[str, Any] = {}
                if raw_patch.get("has_halo"):
                    compact_patch["has_halo"] = True
                if raw_patch.get("is_turbid"):
                    compact_patch["is_turbid"] = True
                tp_val = str(raw_patch.get("read_timepoint") or "").strip()
                if tp_val:
                    compact_patch["read_timepoint"] = tp_val
                if compact_patch:
                    item["condition_patch"] = compact_patch
        canonical_rows.append(item)

    def _sort_key(entry: Dict[str, Any]) -> Tuple[str, str, str]:
        if target_type == "matching_assays":
            return (
                str(entry.get("external_row_key") or ""),
                str(entry.get("phage_name") or ""),
                str(entry.get("host_name") or ""),
            )
        return (
            str(entry.get("sample_code") or ""),
            str(entry.get("name") or ""),
            str(entry.get("species") or ""),
        )

    canonical_rows.sort(key=_sort_key)
    payload = {
        "schema_version": NORMALIZER_SCHEMA_VERSION,
        "target_type": target_type,
        "rows": canonical_rows,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
