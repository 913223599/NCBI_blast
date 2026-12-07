# -*- coding: utf-8 -*-
"""
斑马标签打印编排门面服务 (`LabelPrintService`)。

整合打印机枚举/校准、模板 CRUD、样表生成、表格导入、渲染预览、分片 ZPL 下发，
并与 `PreservationService` 保藏批次及 `strain.db` 台账记录双向衔接。
"""
from __future__ import annotations

import base64
import io
import logging
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .batch_processor import BatchProcessor, CheckpointManager
from .biobank_adapter import (
    enrich_label_records_latin_names,
    preservation_payload_to_label_records,
    resolve_species_latin_batch,
    strain_records_to_label_records,
)
from .config import DEFAULT_LABEL_PRINT_CONFIG, LabelSpec
from .layout_engine import LayoutEngine
from .printer_service import PrinterService
from .rasterizer import render_single_label_image
from .templates import TemplateManager, render_template_elements
from .zpl_builder import ZplBuilder

logger = logging.getLogger(__name__)


class LabelPrintService:
    """标签打印统一业务编排服务。"""

    def __init__(
        self,
        *,
        db_path: Optional[Path] = None,
        custom_templates_dir: Optional[Path] = None,
        checkpoint_dir: Optional[Path] = None,
    ) -> None:
        self.db_path = db_path
        self.custom_templates_dir = custom_templates_dir
        self.checkpoint_dir = checkpoint_dir

    def _resolve_db_path(self) -> Path:
        if self.db_path is not None:
            return self.db_path
        from ..sync_pipeline import DEFAULT_DB_PATH

        return DEFAULT_DB_PATH

    def list_printers(self) -> Dict[str, Any]:
        return {
            "printers": PrinterService.get_printers(),
            "capabilities": PrinterService.get_runtime_capabilities(),
            "default_printer": DEFAULT_LABEL_PRINT_CONFIG.printer_name,
            "default_spec": DEFAULT_LABEL_PRINT_CONFIG.label_spec.model_dump(),
        }

    def calibrate_printer(self, printer_name: str) -> Dict[str, Any]:
        result = PrinterService.send_calibration_command(printer_name)
        return {"status": "success" if result.get("success") else "error", "result": result}

    def print_test_page(
        self,
        printer_name: str,
        spec: Optional[LabelSpec] = None,
    ) -> Dict[str, Any]:
        resolved_spec = spec or DEFAULT_LABEL_PRINT_CONFIG.label_spec
        builder = ZplBuilder(resolved_spec)
        zpl_content = builder.build_test_pattern_zpl()
        result = PrinterService.send_raw_zpl(
            printer_name,
            zpl_content,
            doc_name="GT820_Test_Pattern",
        )
        return {
            "status": "success" if result.get("success") else "error",
            "result": result,
            "zpl": zpl_content,
        }

    def list_templates(self) -> List[Dict[str, Any]]:
        return TemplateManager.get_all_templates(custom_dir=self.custom_templates_dir)

    def get_template(self, template_id: str) -> Optional[Dict[str, Any]]:
        return TemplateManager.get_template(template_id, custom_dir=self.custom_templates_dir)

    def save_template(self, data: Dict[str, Any]) -> Dict[str, Any]:
        return TemplateManager.save_custom_template(data, custom_dir=self.custom_templates_dir)

    def delete_template(self, template_id: str) -> bool:
        return TemplateManager.delete_custom_template(template_id, custom_dir=self.custom_templates_dir)

    def generate_sample_excel(self, template_id: str) -> tuple[str, bytes]:
        tpl = self.get_template(template_id)
        tpl_name = str(tpl.get("name") or "标签模板") if tpl else "标签模板"
        safe_name = "".join(ch for ch in tpl_name if ch not in r'\/:*?"<>|').strip() or "标签模板"
        data_bytes = TemplateManager.generate_sample_excel_bytes(
            template_id,
            custom_dir=self.custom_templates_dir,
        )
        return f"{safe_name}_导入样表.xlsx", data_bytes

    def parse_import_bytes(self, filename: str, content_bytes: bytes) -> Dict[str, Any]:
        clean_name = Path(str(filename or "import.xlsx")).name
        suffix = Path(clean_name).suffix.lower()
        if suffix not in (".xlsx", ".xls", ".csv"):
            raise ValueError("仅支持 .xlsx, .xls 或 .csv 格式文件")
        if not content_bytes:
            raise ValueError("上传文件内容为空")

        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
                tmp_file.write(content_bytes)
                tmp_path = Path(tmp_file.name)
            records = BatchProcessor.parse_file_to_records(tmp_path)
            if not records:
                raise ValueError("文件内未解析出有效数据记录")
            columns = list(records[0].keys())
            return {
                "status": "success",
                "filename": clean_name,
                "total_count": len(records),
                "columns": columns,
                "preview_rows": records[:200],
            }
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError as exc:
                    logger.debug("清理临时导入文件失败 (%s): %s", tmp_path, exc)

    def _render_label_b64(
        self,
        width_dots: int,
        height_dots: int,
        template_id: str,
        data: Dict[str, Any],
        custom_elements: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> str:
        elems = render_template_elements(
            template_id,
            data,
            custom_elements=custom_elements,
            custom_dir=self.custom_templates_dir,
        )
        img = render_single_label_image(width_dots, height_dots, elems)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode('utf-8')}"

    def resolve_latin_names(self, names: Sequence[str]) -> Dict[str, str]:
        """批量从翻译词典库检索中文种名对应的拉丁学名。"""
        return resolve_species_latin_batch(names)

    def _enrich_item_data(self, data: Dict[str, Any]) -> Dict[str, Any]:
        enriched = enrich_label_records_latin_names([data])
        return enriched[0] if enriched else data

    def render_preview(
        self,
        *,
        template_id: str = "cryovial_2ml_dm",
        left_data: Optional[Dict[str, Any]] = None,
        right_data: Optional[Dict[str, Any]] = None,
        custom_elements: Optional[Sequence[Dict[str, Any]]] = None,
        spec: Optional[LabelSpec] = None,
    ) -> Dict[str, Any]:
        resolved_spec = spec or DEFAULT_LABEL_PRINT_CONFIG.label_spec
        w = resolved_spec.single_width_dots
        h = resolved_spec.single_height_dots

        left_b64 = (
            self._render_label_b64(w, h, template_id, self._enrich_item_data(left_data), custom_elements)
            if left_data is not None
            else (
                self._render_label_b64(w, h, template_id, {}, custom_elements)
                if custom_elements is not None
                else None
            )
        )
        right_b64 = (
            self._render_label_b64(w, h, template_id, self._enrich_item_data(right_data), custom_elements)
            if right_data is not None
            else (left_b64 if custom_elements is not None and left_data is None else None)
        )
        return {
            "status": "success",
            "left_image": left_b64,
            "right_image": right_b64,
            "single_width": w,
            "single_height": h,
            "col_gap": resolved_spec.col_gap_dots,
        }

    def _mark_preservation_printed_if_needed(
        self,
        preservation_batch_id: Optional[str],
        success: bool,
    ) -> bool:
        if not success or not preservation_batch_id:
            return False
        try:
            from ..preservation_service import PreservationService

            PreservationService(db_path=self._resolve_db_path()).mark_batch_printed(
                preservation_batch_id,
                status="printed",
            )
            return True
        except Exception as exc:
            logger.warning("回写保藏批次打印状态失败 (%s): %s", preservation_batch_id, exc)
            return False

    def print_direct(
        self,
        *,
        printer_name: str,
        template_id: str = "cryovial_2ml_dm",
        mode: str = "dual_sequential",
        items: Sequence[Dict[str, Any]],
        elements: Optional[Sequence[Dict[str, Any]]] = None,
        spec: Optional[LabelSpec] = None,
        preservation_batch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not items:
            raise ValueError("打印数据列表不能为空")
        enriched_items = enrich_label_records_latin_names(items)
        resolved_spec = spec or DEFAULT_LABEL_PRINT_CONFIG.label_spec
        builder = ZplBuilder(resolved_spec)
        pairs = LayoutEngine.pair_items_sequential(enriched_items, mode=mode)

        all_zpl: List[str] = []
        for left_data, right_data in pairs:
            left_elems = (
                render_template_elements(
                    template_id,
                    left_data,
                    custom_elements=elements,
                    custom_dir=self.custom_templates_dir,
                )
                if left_data is not None
                else None
            )
            right_elems = (
                render_template_elements(
                    template_id,
                    right_data,
                    custom_elements=elements,
                    custom_dir=self.custom_templates_dir,
                )
                if right_data is not None
                else None
            )
            all_zpl.append(builder.build_dual_column_raster(left_elems, right_elems))

        result = PrinterService.send_raw_zpl(
            printer_name,
            "".join(all_zpl),
            doc_name=f"Direct_Print_{template_id}",
        )
        batch_marked = self._mark_preservation_printed_if_needed(
            preservation_batch_id,
            bool(result.get("success")),
        )
        return {
            "status": "success" if result.get("success") else "error",
            "result": result,
            "total_pairs": len(pairs),
            "total_items": len(items),
            "preservation_batch_marked": batch_marked,
        }

    def _execute_chunked_print(
        self,
        *,
        printer_name: str,
        template_id: str,
        expanded_items: Sequence[Dict[str, Any]],
        mode: str,
        elements: Optional[Sequence[Dict[str, Any]]],
        spec: LabelSpec,
        doc_prefix: str,
    ) -> Dict[str, Any]:
        builder = ZplBuilder(spec)
        pairs = LayoutEngine.pair_items_sequential(expanded_items, mode=mode)
        chunk_size = DEFAULT_LABEL_PRINT_CONFIG.batch_chunk_size

        ckpt = CheckpointManager(checkpoint_dir=self.checkpoint_dir)
        ckpt.init_task(
            total_items=len(expanded_items),
            chunk_size=chunk_size,
            template_id=template_id,
        )

        total_chunks = max(1, (len(pairs) + chunk_size - 1) // chunk_size)
        all_zpl: List[str] = []

        for chunk_idx, chunk_pairs in enumerate(LayoutEngine.chunk_stream(pairs, chunk_size=chunk_size)):
            chunk_records: List[Dict[str, Any]] = []
            for left_data, right_data in chunk_pairs:
                chunk_records.append({"left": left_data, "right": right_data})
                left_elems = (
                    render_template_elements(
                        template_id,
                        left_data,
                        custom_elements=elements,
                        custom_dir=self.custom_templates_dir,
                    )
                    if left_data is not None
                    else None
                )
                right_elems = (
                    render_template_elements(
                        template_id,
                        right_data,
                        custom_elements=elements,
                        custom_dir=self.custom_templates_dir,
                    )
                    if right_data is not None
                    else None
                )
                all_zpl.append(builder.build_dual_column_raster(left_elems, right_elems))
            ckpt.save_chunk(chunk_idx, chunk_records)
            ckpt.update_progress(processed_chunks=chunk_idx + 1)

        result = PrinterService.send_raw_zpl(
            printer_name,
            "".join(all_zpl),
            doc_name=f"{doc_prefix}_{ckpt.task_id}",
        )
        ckpt.update_progress(
            processed_chunks=total_chunks,
            status="completed" if result.get("success") else "failed",
        )
        return {
            "task_id": ckpt.task_id,
            "result": result,
            "total_pairs": len(pairs),
            "total_chunks": total_chunks,
        }

    def print_batch_records(
        self,
        *,
        printer_name: str,
        template_id: str = "cryovial_2ml_dm",
        records: Sequence[Dict[str, Any]],
        copies: int = 1,
        repeat_mode: str = "item_first",
        mode: str = "dual_sequential",
        elements: Optional[Sequence[Dict[str, Any]]] = None,
        spec: Optional[LabelSpec] = None,
        preservation_batch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not records:
            raise ValueError("打印数据列表不能为空")
        enriched_records = enrich_label_records_latin_names(records)
        resolved_spec = spec or DEFAULT_LABEL_PRINT_CONFIG.label_spec
        expanded = LayoutEngine.expand_items_with_copies(
            enriched_records,
            copies=max(1, int(copies)),
            repeat_mode=repeat_mode,
        )
        outcome = self._execute_chunked_print(
            printer_name=printer_name,
            template_id=template_id,
            expanded_items=expanded,
            mode=mode,
            elements=elements,
            spec=resolved_spec,
            doc_prefix="Batch_Records",
        )
        batch_marked = self._mark_preservation_printed_if_needed(
            preservation_batch_id,
            bool(outcome["result"].get("success")),
        )
        return {
            "status": "success" if outcome["result"].get("success") else "error",
            "task_id": outcome["task_id"],
            "result": outcome["result"],
            "raw_records_count": len(records),
            "total_labels": len(expanded),
            "total_pairs": outcome["total_pairs"],
            "total_chunks": outcome["total_chunks"],
            "copies": copies,
            "repeat_mode": repeat_mode,
            "preservation_batch_marked": batch_marked,
        }

    def print_batch_sequence(
        self,
        *,
        printer_name: str,
        template_id: str = "serial_sn",
        prefix: str = "SN-",
        start_num: int = 1,
        count: int = 10,
        step: int = 1,
        digits: int = 4,
        suffix: str = "",
        extra_fields: Optional[Dict[str, Any]] = None,
        mode: str = "dual_sequential",
        elements: Optional[Sequence[Dict[str, Any]]] = None,
        spec: Optional[LabelSpec] = None,
    ) -> Dict[str, Any]:
        if count <= 0:
            raise ValueError("生成数量必须大于 0")
        resolved_spec = spec or DEFAULT_LABEL_PRINT_CONFIG.label_spec
        items = list(
            BatchProcessor.generate_serial_sequence(
                prefix=prefix,
                start_num=start_num,
                count=count,
                step=step,
                digits=digits,
                suffix=suffix,
                extra_fields=extra_fields,
            )
        )
        outcome = self._execute_chunked_print(
            printer_name=printer_name,
            template_id=template_id,
            expanded_items=items,
            mode=mode,
            elements=elements,
            spec=resolved_spec,
            doc_prefix="Batch_Seq",
        )
        return {
            "status": "success" if outcome["result"].get("success") else "error",
            "task_id": outcome["task_id"],
            "result": outcome["result"],
            "total_items": len(items),
            "total_pairs": outcome["total_pairs"],
            "total_chunks": outcome["total_chunks"],
        }

    def build_records_from_preservation_batch(
        self,
        batch_id: str,
        *,
        expand_tubes: bool = True,
    ) -> Dict[str, Any]:
        from ..preservation_service import PreservationService

        svc = PreservationService(db_path=self._resolve_db_path())
        payload = svc.get_batch_print_payload(batch_id)
        records = preservation_payload_to_label_records(payload, expand_tubes=expand_tubes)
        return {
            "batch_id": batch_id,
            "print_status": payload.get("print_status") or "pending",
            "source_module": payload.get("source_module") or "",
            "job_count": len(payload.get("jobs") or []),
            "label_count": len(records),
            "records": records,
            "payload": payload,
        }

    def build_records_from_strain_ids(
        self,
        record_ids: Sequence[str],
        *,
        expand_tubes: bool = True,
    ) -> Dict[str, Any]:
        cleaned_ids = [str(rid).strip() for rid in record_ids if str(rid).strip()]
        if not cleaned_ids:
            return {"record_count": 0, "label_count": 0, "records": []}

        db_path = self._resolve_db_path()
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            placeholders = ",".join("?" for _ in cleaned_ids)
            rows = conn.execute(
                f"""
                SELECT id, name, accession, species, strain, sample_type, host,
                       box_id, position, sample_code, code_source, code_genus,
                       code_passage, collection_date, metadata
                FROM records
                WHERE id IN ({placeholders})
                """,
                cleaned_ids,
            ).fetchall()
            row_by_id = {str(r["id"]): dict(r) for r in rows}
            ordered_rows = [row_by_id[rid] for rid in cleaned_ids if rid in row_by_id]
        finally:
            conn.close()

        records = strain_records_to_label_records(ordered_rows, expand_tubes=expand_tubes)
        return {
            "record_count": len(ordered_rows),
            "label_count": len(records),
            "records": records,
        }
