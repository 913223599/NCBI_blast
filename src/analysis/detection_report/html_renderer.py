# -*- coding: utf-8 -*-
"""HTML 报告预览（支持行内纯文本编辑）与静态导出引擎。"""
from __future__ import annotations

import base64
import html
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import content_tree as CT
from . import flags_and_summary as FS
from . import photos as PH
from .paths import load_report_config

_BASE_CSS = (
    "body{background:#eef2f6;margin:0;color:#111;font:15px/1.55 'SimSun','Songti SC','Noto Serif CJK SC',serif}"
    "article{box-sizing:border-box;max-width:850px;margin:24px auto;padding:56px 72px;background:#fff;box-shadow:0 2px 16px rgba(15,23,42,.06)}"
    "h1{text-align:center;font:700 26px/1.4 'SimHei','Heiti SC','Noto Sans CJK SC',sans-serif;margin:0 0 18px}"
    "h2{font:700 19px/1.4 'SimHei','Heiti SC','Noto Sans CJK SC',sans-serif;margin:24px 0 12px;break-after:avoid}"
    "h2.h1break{margin-top:36px;padding-top:24px;border-top:2px dashed #cbd5e1}"
    "h3{font:700 16px/1.4 'SimHei','Heiti SC','Noto Sans CJK SC',sans-serif;margin:18px 0 10px;break-after:avoid}"
    ".numeric{text-align:center}.meta{text-align:center;font-size:13px}.end{text-align:center;font-size:13px;text-indent:0;margin:24px 0 8px}.reference{font-size:13px;overflow-wrap:anywhere;white-space:pre-line;text-indent:0}"
    "p{margin:0 0 8px}p.body{text-indent:2em;text-align:left}p.info,p.meta,p.end{text-indent:0}p.info{font-size:13px}"
    "table{width:100%;table-layout:fixed;border-collapse:collapse;font-size:13px;line-height:1.4;margin:12px 0 16px}"
    "th,td{border:1px solid #d9d9d9;padding:7px 8px;vertical-align:middle;overflow-wrap:anywhere;white-space:pre-line}"
    "th{background:#d9e2f3;text-align:center}"
    "figure{margin:16px 0;text-align:center;break-inside:avoid}"
    "figure img{display:block;max-width:100%;height:auto;margin:auto;object-fit:cover}"
    "figcaption{font-size:13px;line-height:1.5;margin:8px 0 14px;overflow-wrap:anywhere}"
    ".figure-pair{display:flex;justify-content:center;align-items:flex-start;gap:18px;break-inside:avoid}.figure-pair figure{flex:0 1 calc(50% - 9px);min-width:0}"
    ".report-identity{text-align:center;font-size:13px;color:#475569;margin:0 0 22px;padding-bottom:8px;border-bottom:1px solid #e2e8f0}"
    ".report-footer{font-size:12px;line-height:1.5;margin-top:26px;padding-top:10px;border-top:1px solid #e2e8f0;text-align:center;color:#475569;break-inside:avoid}"
    ".report-footer p{margin:0}"
    "@media print{body{background:#fff}article{margin:0;max-width:none;padding:0;box-shadow:none}.h1break{break-before:page;page-break-before:always;margin-top:0;padding-top:0;border-top:none}thead{display:table-header-group}tr{break-inside:avoid}}"
)

_EDIT_CSS = (
    ".report-editable{white-space:pre-wrap;min-width:2em;min-height:1.4em;display:inline;max-width:100%;outline:1px dashed #93c5fd;border-radius:3px;padding:0 2px}"
    ".report-editable:empty{display:inline-block;min-width:8em}"
    ".report-editable:empty:before{content:'点击补充文字';color:#94a3b8}"
    ".report-editable:focus{outline:2px solid #2563eb;background:#eff6ff}"
    ".report-editable[data-edited='1']{background:#f1f5f9}"
)


def _render_figure(
    project: Dict[str, Any],
    block: Dict[str, Any],
    storage_root: Optional[Path],
) -> str:
    photo = block["photo"]
    w_cm, h_cm = PH.normalize_photo_size_cm(photo)
    raw = PH.render_cropped_photo_bytes(project["project_id"], photo, storage_root=storage_root)
    b64 = base64.b64encode(raw).decode("ascii")
    cap = html.escape(str(block["caption"]))
    style = f"width:{w_cm:.2f}cm;height:{h_cm:.2f}cm;max-width:100%;height:auto;aspect-ratio:{w_cm:.3f}/{h_cm:.3f};object-fit:cover"
    return f'<figure><img src="data:image/jpeg;base64,{b64}" alt="{cap}" style="{style}"><figcaption>{cap}</figcaption></figure>'


def render_report_html(
    project: Dict[str, Any],
    final: bool = False,
    editing: bool = False,
    stats_data: Optional[Dict[str, Any]] = None,
    config: Optional[Dict[str, Any]] = None,
    storage_root: Optional[Path] = None,
) -> str:
    """渲染自包含 HTML 报告，支持在编辑模式下通过 postMessage 与宿主 Vue 通讯保存修订。"""
    from . import project_store as PS

    cfg = config if config is not None else load_report_config()
    org_header = str(cfg.get("org_header") or "").strip()
    footer_copyright = str(cfg.get("footer_copyright") or "").strip()
    computed = stats_data if stats_data is not None else PS.compute_stats(project)
    blocks = FS.apply_edits(project, CT.build(project, final, computed, editing=editing))

    parts: List[str] = []
    idx = 0
    while idx < len(blocks):
        b = blocks[idx]
        if b["kind"] == "p":
            role = str(b["role"])
            tag = "h1" if role == "title" else "h2" if role.startswith("h1") else "h3" if role.startswith("sub") else "p"
            if editing and b.get("edit_key"):
                key = html.escape(str(b["edit_key"]), quote=True)
                val = str(b.get("edit_value", b["text"]))
                prefix = str(b.get("edit_prefix") or "")
                orig = str(b.get("edit_original", val))
                edited = bool(b.get("edited"))
                if str(b["edit_key"]).startswith("summary:"):
                    field = str(b["edit_key"]).split(":", 2)[1]
                    manual = project.get("summary_manual") or {}
                    if field == "impact":
                        edited = bool(manual.get("impacts", {}).get(str(b["edit_key"]).split(":", 2)[2]))
                    else:
                        edited = bool(manual.get(field))
                parts.append(
                    f'<{tag} class="{role}">{html.escape(prefix)}'
                    f'<span class="report-editable" contenteditable="plaintext-only" role="textbox" '
                    f'aria-label="修订报告文字" data-report-edit="{key}" '
                    f'data-original="{html.escape(orig, quote=True)}" '
                    f'data-saved="{html.escape(val, quote=True)}" '
                    f'data-edited="{1 if edited else 0}">{html.escape(val)}</span></{tag}>'
                )
            else:
                parts.append(f'<{tag} class="{role}">{html.escape(str(b["text"]))}</{tag}>')
        elif b["kind"] == "figure":
            if b.get("pair_next"):
                left = _render_figure(project, b, storage_root)
                right = _render_figure(project, blocks[idx + 1], storage_root)
                parts.append(f'<div class="figure-pair">{left}{right}</div>')
                idx += 1
            else:
                parts.append(_render_figure(project, b, storage_root))
        else:
            widths = b.get("widths") or [1] * len(b["head"])
            total_w = max(1, sum(widths))
            cols = "".join(f'<col style="width:{w / total_w * 100:.2f}%">' for w in widths)
            numeric = set(b.get("numeric_columns") or [])
            thead = "".join(f"<th>{html.escape(str(x))}</th>" for x in b["head"])
            tbody = "".join(
                "<tr>"
                + "".join(
                    '<td' + (' class="numeric"' if j in numeric else '') + f'>{html.escape(str(x))}</td>'
                    for j, x in enumerate(r)
                )
                + "</tr>"
                for r in b["rows"]
            )
            parts.append(f"<table><colgroup>{cols}</colgroup><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>")
        idx += 1

    header_html = f'<header class="report-identity">{html.escape(org_header)}</header>' if org_header else ""
    footer_lines = [html.escape(footer_copyright)] if footer_copyright else []
    footer_lines.append(html.escape(CT.report_number(project)))
    footer_html = '<footer class="report-footer">' + "".join(f"<p>{line}</p>" for line in footer_lines) + "</footer>"
    css = _BASE_CSS + (_EDIT_CSS if editing else "")
    title = html.escape(str(project.get("meta", {}).get("title") or "报告预览"))
    return (
        f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{title}</title>'
        f"<style>{css}</style></head><body><article>{header_html}{''.join(parts)}{footer_html}</article></body></html>"
    )
