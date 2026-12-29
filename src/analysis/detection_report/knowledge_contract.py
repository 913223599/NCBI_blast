# -*- coding: utf-8 -*-
"""QCHI-KNOWLEDGE-1.1 固定三节九段知识契约、提示词装配与审校校验。"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .paths import get_resource_dir

LEGACY_TOPIC_ALIASES: Dict[str, str] = {
    "检出意义": "重点检出解读",
    "菌群背景": "常见风险与影响",
    "样本关联": "样本情况说明",
    "鉴定分辨率": "16S 鉴定局限",
    "定量与比较边界": "数量与对比说明",
    "质控与资料完整性": "质控情况说明",
    "优先复核": "建议优先核查",
    "补充证据": "建议补充检查",
    "结果使用": "结果参考提醒",
    "相关研究背景": "常见风险与影响",
    "数量与比较限制": "数量与对比说明",
    "质控说明": "质控情况说明",
}

REPORT_TOPICS: Dict[str, str] = dict(LEGACY_TOPIC_ALIASES)

_TEMPLATE_CACHE: Optional[Dict[str, Any]] = None
_CONTRACT_CACHE: Optional[Dict[str, str]] = None
_CACHE_SIG: Optional[Tuple[int, int]] = None


def canonical_topic(name: Any) -> str:
    """将历史主题名归一为当前自然表达的主题名。"""
    raw = str(name or "").strip()
    return LEGACY_TOPIC_ALIASES.get(raw, raw)


def _topic_prefixes(topic: str) -> List[str]:
    prefixes = [f"{topic}："]
    for old_name, new_name in LEGACY_TOPIC_ALIASES.items():
        if new_name == topic:
            prefixes.append(f"{old_name}：")
    return prefixes


def load_template() -> Tuple[Dict[str, Any], Dict[str, str], str]:
    """延迟加载知识模板、规范哈希与提示词正文（文件更新时自动刷新缓存）。"""
    global _TEMPLATE_CACHE, _CONTRACT_CACHE, _CACHE_SIG
    res_dir = get_resource_dir()
    tmpl_path = res_dir / "knowledge_template.json"
    prompt_path = res_dir / "knowledge_prompt.md"
    sig = (tmpl_path.stat().st_mtime_ns, prompt_path.stat().st_mtime_ns)
    prompt_text = prompt_path.read_text(encoding="utf-8")
    if _TEMPLATE_CACHE is None or _CONTRACT_CACHE is None or _CACHE_SIG != sig:
        loaded_tmpl: Dict[str, Any] = json.loads(tmpl_path.read_text(encoding="utf-8"))
        sha = hashlib.sha256(tmpl_path.read_bytes() + b"\n" + prompt_path.read_bytes()).hexdigest()
        _TEMPLATE_CACHE = loaded_tmpl
        _CONTRACT_CACHE = {"id": str(loaded_tmpl["id"]), "sha256": sha}
        _CACHE_SIG = sig
    return _TEMPLATE_CACHE, _CONTRACT_CACHE, prompt_text


def section_keys() -> Tuple[str, ...]:
    tmpl, _, _ = load_template()
    return tuple(str(s["key"]) for s in tmpl["sections"])


def section_topics() -> Dict[str, List[str]]:
    tmpl, _, _ = load_template()
    return {str(s["key"]): [str(p["topic"]) for p in s["paragraphs"]] for s in tmpl["sections"]}


def contract() -> Dict[str, str]:
    _, c, _ = load_template()
    return dict(c)


def report_paragraph(text: str) -> str:
    topic, sep, body = text.partition("：")
    return REPORT_TOPICS.get(topic, topic) + sep + body


def source_paragraph(text: str, section: str, index: int) -> str:
    topic = section_topics()[section][index]
    if not text.strip():
        return topic + "："
    display = REPORT_TOPICS.get(topic, topic) + "："
    return topic + "：" + text[len(display):] if text.startswith(display) else text


def paragraphs(text: Any) -> List[str]:
    return [p.strip() for p in re.split(r"\n+", str(text or "").replace("\r", "")) if p.strip()]


def has_body(text: str) -> bool:
    return bool(re.search(r"[A-Za-z0-9\u3400-\u9fff]", re.sub(r"\[\d+\]", "", text)))


def reference_mode(knowledge: Dict[str, Any]) -> str:
    return "none" if knowledge.get("reference_mode") == "none" else "cited"


def tidy_punctuation(text: str) -> str:
    cleaned = re.sub(r"[,，、;；][ \t]*([。！？])", r"\1", text)
    return re.sub(r"[ \t]+([，。；：！？、])", r"\1", cleaned)


def remove_citations(text: str) -> str:
    cleaned = re.sub(r"\[\d+\](?:[ \t]*(?:[,，、;；][ \t]*)?\[\d+\])*", "", text)
    return tidy_punctuation(cleaned)


def omit_references(knowledge: Dict[str, Any]) -> None:
    knowledge.update(reference_mode="none", references=[], approved=False)
    knowledge.pop("source_review", None)
    for key in section_keys():
        knowledge[key] = remove_citations(str(knowledge.get(key, "")))


def output_shape(task_id: str = "由工作台追加的本次任务号", mode: str = "cited") -> Dict[str, Any]:
    tmpl, c, _ = load_template()
    result: Dict[str, Any] = {"schema_version": c["id"], "task_id": task_id}
    for s in tmpl["sections"]:
        result[s["key"]] = [{"topic": p["topic"], "text": "该主题的一个自然段"} for p in s["paragraphs"]]
    result["references"] = (
        []
        if mode == "none"
        else [{"title": "可核实的原始研究或官方资料题名", "url": "https://直接来源页面"}]
    )
    return result


def build_prompt(context: Dict[str, Any], mode: str = "cited") -> str:
    _, _, guide = load_template()
    policy = (
        "本次选择不引用参考资料。references必须返回空数组[]，正文不得出现[1]等引用编号，不另列参考文献；仍须核对事实依据。"
        if mode == "none"
        else "本次选择引用参考资料。允许1至4条已核实适用来源，优先2至4条；仅有1条时不凑数。引用编号与references逐项对应，来源不足时交人工处理。"
    )
    payload_json = json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return guide.replace("{{引用方式}}", policy).replace("{{在此粘贴本批 JSON 数据；保留完整字段与取值}}", payload_json)


def metadata() -> Dict[str, Any]:
    tmpl, c, _ = load_template()
    return {**tmpl, "sha256": c["sha256"], "output_shape": output_shape()}


def normalize_text(value: str) -> str:
    text = tidy_punctuation(re.sub(r"\s+", " ", value).strip())
    text = re.sub(r"[。；]\s*((?:\[\d+\]\s*)+)[。；]?$", r"\1。", text)
    if text and text[-1] not in "。！？；":
        text += "。"
    return tidy_punctuation(text)


_INTERNAL_LAB_JARGON_RE = re.compile(
    r"重新送样|重新反应|重测质控|已测序\d+次|测序失败"
)
_COLLOQUIAL_STYLE_RE = re.compile(
    r"没跑通|打折扣|还得|当线索|看吃料|留心观察|没啥|说不准|光靠|别按|别直接|先别|先看着|顺便|压根|挺接近|不太好分|对不上|跑出来|查一查|放一起看|先查一下"
)


def text_errors(text: Any, topic: str, allow_empty: bool = False) -> List[str]:
    if not isinstance(text, str):
        return [f"{topic}正文须为文本"]
    stripped = text.strip()
    if not stripped:
        return [] if allow_empty else [f"{topic}缺少正文"]
    issues: List[str] = []
    if not has_body(stripped):
        return [f"{topic}须填写实际正文，不能仅有引用编号或标点"]
    if stripped == "该主题的一个自然段":
        issues.append(f"{topic}仍为格式示意文字，请填写本批正文")
    if len(stripped) > 180:
        issues.append(f"{topic}超过 180 字，请按主题精简")
    if re.search(r"```|^\s*(?:#{1,6}\s|[-*]\s|\d+[.、]\s)|\*\*|<[^>]+>|https?://", stripped):
        issues.append(f"{topic}含额外标题、列表、标记或正文链接")
    if re.search(r"你好|您好|作为(?:一个)?AI|我认为|我建议|希望以上|综上所述", stripped, re.I):
        issues.append(f"{topic}含对话用语或套话，请改为报告书面语")
    if _INTERNAL_LAB_JARGON_RE.search(stripped):
        issues.append(f"{topic}含内部实验或返工措辞，请改为规范对外报告书面语（如「未获得有效可读序列」）")
    return issues


def reference_errors(content: Dict[str, Any]) -> List[str]:
    refs = content.get("references", [])
    if not isinstance(refs, list):
        return ["参考资料必须为数组"]
    issues: List[str] = []
    if reference_mode(content) == "none" and refs:
        issues.append("不引用模式下请清空参考资料")
    if len(refs) > 4:
        issues.append("参考资料最多 4 条")
    invalid_ref = any(
        not isinstance(r, dict)
        or not isinstance(r.get("title"), str)
        or not r["title"].strip()
        or not isinstance(r.get("url"), str)
        or not re.match(r"^https?://[^\s]+$", r["url"])
        for r in refs
    )
    if invalid_ref:
        issues.append("参考资料须包含题名和有效网页链接")
    joined = "\n".join(str(content.get(k, "")) for k in section_keys())
    cites = [int(x) for x in re.findall(r"\[(\d+)\]", joined)]
    if any(num < 1 or num > len(refs) for num in cites):
        issues.append("正文引用编号与参考资料不对应")
    missing = sorted(set(range(1, len(refs) + 1)) - set(cites))
    if missing:
        labels = "、".join(f"[{i}]" for i in missing)
        issues.append(f"正文未引用参考资料{labels}，请在支持的论述后标明编号或移除未使用的资料")
    return issues


def decode_sections(
    data: Dict[str, Any],
    expected_contract: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    keys = section_keys()
    topics_map = section_topics()
    c = contract()
    content: Dict[str, Any] = {k: "" for k in keys}
    refs = data.get("references", [])
    issues: List[str] = []
    if not isinstance(refs, list):
        issues.append("参考资料必须为数组")
        refs = []
    content["references"] = refs

    if data.get("schema_version") != c["id"]:
        issues.append(f"未使用固定规范 {c['id']}")
    if expected_contract and expected_contract != c:
        issues.append("任务的生成规范已变化，请按当前规范重新生成")
    allowed = {"schema_version", "task_id", "references", *keys}
    if set(data) - allowed:
        issues.append("回复包含固定结构以外的字段")

    for key in keys:
        values = data.get(key)
        if not isinstance(values, list) or len(values) != 3:
            issues.append(f"{key} 必须按固定主题返回 3 个独立段落")
            continue
        found: Dict[str, Any] = {}
        bad = False
        for item in values:
            if not isinstance(item, dict) or set(item) != {"topic", "text"}:
                bad = True
                continue
            canon = canonical_topic(item.get("topic"))
            if canon not in topics_map[key] or canon in found:
                bad = True
                continue
            found[canon] = item.get("text")
        if bad or set(found) != set(topics_map[key]):
            issues.append(f"{key} 的主题缺失、重复或不符合固定规范")
            continue
        lines: List[str] = []
        for topic in topics_map[key]:
            val = found[topic]
            issues.extend(text_errors(val, topic, allow_empty=True))
            if isinstance(val, str):
                lines.append(f"{topic}：{normalize_text(val)}")
        content[key] = "\n\n".join(lines)

    issues.extend(check_knowledge(content, include_references=False))
    return content, list(dict.fromkeys(issues))


def check_knowledge(knowledge: Dict[str, Any], include_references: bool = True) -> List[str]:
    keys = section_keys()
    topics_map = section_topics()
    issues: List[str] = []
    for key in keys:
        value = knowledge.get(key, "")
        if not isinstance(value, str):
            issues.append(f"{key} 须为已分段正文")
            continue
        chunks = [x.strip() for x in re.split(r"\n+", value.replace("\r", "")) if x.strip()]
        if len(chunks) != 3:
            issues.append(f"{key} 须按固定主题分成 3 段")
            continue
        populated = False
        for topic, text in zip(topics_map[key], chunks):
            matched_prefix = next((p for p in _topic_prefixes(topic) if text.startswith(p)), None)
            if matched_prefix is None:
                issues.append(f"{key} 须依次包含{'、'.join(topics_map[key])}")
                break
            body = text[len(matched_prefix):]
            if has_body(body):
                populated = True
            issues.extend(text_errors(body, topic, allow_empty=True))
        if not populated:
            issues.append(f"{key} 至少需要一个主题的正文；不适用主题可留空")

    if include_references:
        issues.extend(reference_errors(knowledge))

    bodies = [
        re.sub(r"\s|\[\d+\]", "", p.split("：", 1)[-1])
        for key in keys
        for p in paragraphs(knowledge.get(key, ""))
        if p.split("：", 1)[-1].strip()
    ]
    if len(bodies) != len(set(bodies)):
        issues.append("不同主题存在完全重复的段落，请按主题去重")
    return list(dict.fromkeys(issues))


def review_basis(knowledge: Dict[str, Any]) -> str:
    data: List[Any] = [
        *[knowledge.get(key, "") for key in section_keys()],
        [[r.get("title", ""), r.get("url", "")] for r in knowledge.get("references", [])],
    ]
    if reference_mode(knowledge) == "none":
        data.append("none")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def sources_reviewed(knowledge: Dict[str, Any]) -> bool:
    refs = knowledge.get("references", [])
    review = knowledge.get("source_review") or {}
    if reference_mode(knowledge) == "none":
        return refs == [] and not reference_errors(knowledge)
    if not isinstance(refs, list) or not 1 <= len(refs) <= 4 or reference_errors(knowledge):
        return False
    if not isinstance(review, dict) or review.get("basis") != review_basis(knowledge):
        return False
    items = review.get("items", [])
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", "\n".join(str(knowledge.get(k, "")) for k in section_keys()))}
    return (
        isinstance(items, list)
        and len(items) == len(refs)
        and cited == set(range(1, len(refs) + 1))
        and all(isinstance(x, dict) and x.get("source") is True and x.get("supports") is True for x in items)
    )


def source_review_errors(knowledge: Dict[str, Any]) -> List[str]:
    errs = reference_errors(knowledge)
    if errs:
        return errs
    if reference_mode(knowledge) == "none":
        return []
    refs = knowledge.get("references", [])
    if not refs:
        return ["请添加参考资料，或选择“不引用参考资料”后审校正文"]
    review = knowledge.get("source_review") or {}
    if not isinstance(review, dict) or review.get("basis") != review_basis(knowledge):
        return ["正文或参考资料已修改，请核对当前版本的来源"]
    items = review.get("items", [])
    missing = [
        str(i + 1)
        for i in range(len(refs))
        if i >= len(items)
        or not isinstance(items[i], dict)
        or items[i].get("source") is not True
        or items[i].get("supports") is not True
    ]
    return [f"尚未完成来源[{']、['.join(missing)}]的出处与论述支持核对"] if missing else []


def quality_warnings(knowledge: Dict[str, Any]) -> List[str]:
    topics_map = section_topics()
    texts = [
        (topic, p.split("：", 1)[-1])
        for key in section_keys()
        for topic, p in zip(topics_map[key], paragraphs(knowledge.get(key, "")))
    ]
    warnings: List[str] = []
    if re.search(r"采样日期|收样日期|委托方|报告编号|审核人|报告格式|基础信息", str(knowledge.get("recommendations", ""))):
        warnings.append("后续核实建议只讨论检测结果核实；报告基础信息请在项目信息页处理")
    for topic, body in texts:
        m = _COLLOQUIAL_STYLE_RE.search(body)
        if m:
            warnings.append(f"{topic}存在口语化表述（如「{m.group(0)}」），建议改写为正式检测报告书面语")
    for idx, (a, x) in enumerate(texts):
        for b, y in texts[idx + 1:]:
            if min(len(x), len(y)) > 30 and difflib.SequenceMatcher(None, x, y).ratio() > 0.8:
                warnings.append(f"{a}与{b}表述相近，请检查重复内容")
    refs = knowledge.get("references", [])
    if isinstance(refs, list) and refs:
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", "\n".join(str(knowledge.get(k, "")) for k in section_keys()))}
        if cited != set(range(1, len(refs) + 1)):
            warnings.append("每条参考资料须在支持的正文论述后引用对应编号")
        if len({r.get("url") for r in refs if isinstance(r, dict)}) != len(refs):
            warnings.append("参考资料含重复链接，请核对来源")
    return list(dict.fromkeys(warnings))
