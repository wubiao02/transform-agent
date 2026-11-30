"""Alibaba Cloud Document Mind VLM OCR for PDF pages containing images."""
from __future__ import annotations

import copy
import json
import os
import tempfile
import time
from functools import lru_cache
from pathlib import Path

from ..config import settings

MAX_AUTOMATIC_OCR_BOX_AREA_RATIO = 0.25
MAX_DETECTION_BOX_AREA_RATIO = 0.02
MIN_DETECTION_SCORE = 0.5
MIN_TEXT_LINE_ASPECT_RATIO = 1.8


def _field(value, *names, default=None):
    if isinstance(value, dict):
        for name in names:
            if name in value:
                return value[name]
        return default
    for name in names:
        if hasattr(value, name):
            result = getattr(value, name)
            if result is not None:
                return result
    return default


def _create_client():
    if not settings.alibaba_cloud_access_key_id or not settings.alibaba_cloud_access_key_secret:
        raise RuntimeError(
            "阿里云文档智能未配置 AK/SK；请在项目根目录 .env 中设置 "
            "ALIBABA_CLOUD_ACCESS_KEY_ID 和 ALIBABA_CLOUD_ACCESS_KEY_SECRET"
        )
    try:
        from alibabacloud_docmind_api20220711.client import Client
        from alibabacloud_tea_openapi import models as open_api_models
        from alibabacloud_tea_util import models as util_models
    except ImportError as exc:
        raise RuntimeError("阿里云文档智能 SDK 未安装，请重建后端依赖") from exc

    config = open_api_models.Config(
        access_key_id=settings.alibaba_cloud_access_key_id,
        access_key_secret=settings.alibaba_cloud_access_key_secret,
        endpoint=settings.docmind_endpoint,
        region_id=settings.docmind_region,
        connect_timeout=10_000,
        read_timeout=settings.docmind_request_timeout * 1000,
    )
    return Client(config), util_models


def _parse_data(data):
    if isinstance(data, str):
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            return {}
    return data if isinstance(data, dict) else {}


def _single_page_pdf(path: Path, page_index: int) -> Path:
    """DocMind's PageIndex only accepts the 1-n prefix form, so upload one page as 1-1."""
    import pymupdf as pdf

    with pdf.open(path) as document:
        single = pdf.open()
        try:
            single.insert_pdf(document, from_page=page_index, to_page=page_index)
            handle = tempfile.NamedTemporaryFile(prefix="docmind-page-", suffix=".pdf", delete=False)
            handle.close()
            single.save(handle.name)
            return Path(handle.name)
        finally:
            single.close()


def _submit_and_collect(path: Path, page_index: int):
    client, util_models = _create_client()
    upload_path = _single_page_pdf(path, page_index)
    try:
        from alibabacloud_docmind_api20220711 import models

        with upload_path.open("rb") as document_stream:
            request = models.SubmitDocParserJobAdvanceRequest(
                file_url_object=document_stream,
                file_name=upload_path.name,
                page_index="1-1",
                llm_enhancement=True,
                enhancement_mode="VLM",
                output_format=["visualLayoutInfo"],
            )
            runtime = util_models.RuntimeOptions(
                connect_timeout=10_000,
                read_timeout=settings.docmind_request_timeout * 1000,
            )
            submitted = client.submit_doc_parser_job_advance(request, runtime)

        submit_body = _field(submitted, "body", default=submitted)
        task_id = _field(_field(submit_body, "data", default={}), "id")
        if not task_id:
            raise RuntimeError("阿里云文档解析未返回任务编号")

        deadline = time.monotonic() + max(1, settings.docmind_timeout)
        status_data = None
        while time.monotonic() < deadline:
            status = client.query_doc_parser_status(
                models.QueryDocParserStatusRequest(id=task_id)
            )
            status_data = _field(_field(status, "body", default=status), "data", default={})
            state = str(_field(status_data, "status", default="")).casefold()
            if state in {"success", "succeeded"}:
                break
            if state in {"fail", "failed"}:
                raise RuntimeError("阿里云文档解析任务失败")
            time.sleep(max(0.1, settings.docmind_poll_interval))
        else:
            raise RuntimeError("阿里云文档解析等待超时；原 PDF 未修改，可重试当前页")

        dimensions = _page_image_dimensions(status_data, 0)
        layouts = []
        start = 0
        step = 300
        while True:
            response = client.get_doc_parser_result(
                models.GetDocParserResultRequest(
                    id=task_id, layout_num=start, layout_step_size=step
                )
            )
            body = _field(response, "body", default=response)
            data = _parse_data(_field(body, "data", default={}))
            batch = data.get("layouts", [])
            if not isinstance(batch, list):
                raise RuntimeError("阿里云文档解析返回的版面数据格式无效")
            layouts.extend(batch)
            if len(batch) < step:
                break
            start += len(batch)
        return layouts, dimensions[0], dimensions[1]
    except RuntimeError:
        raise
    except Exception as exc:
        # SDK exceptions may contain request details; keep logs and task errors credential-free.
        raise RuntimeError(
            f"阿里云文档解析请求失败（{type(exc).__name__}）；请检查地域、AK/SK 权限和网络"
        ) from exc
    finally:
        upload_path.unlink(missing_ok=True)


def _page_image_dimensions(status_data, page_index: int):
    results = _field(status_data, "output_format_result", "outputFormatResult", default=[]) or []
    pages = []
    for result in results:
        output_type = str(_field(result, "output_type", "outputType", default="")).casefold()
        if output_type in {"pageimage", "visuallayoutinfo"}:
            pages.extend(_field(result, "pages", default=[]) or [])
    selected = None
    for page in pages:
        current = _field(page, "page_id_cur_doc", "pageIdCurDoc")
        if current in {page_index, page_index + 1}:
            selected = page
            break
    if selected is None and len(pages) == 1:
        selected = pages[0]
    width = _field(selected, "image_width", "imageWidth") if selected else None
    height = _field(selected, "image_height", "imageHeight") if selected else None
    if not width or not height:
        raise RuntimeError("阿里云文档解析没有返回页面尺寸，无法安全定位图片文字")
    return float(width), float(height)


@lru_cache(maxsize=128)
def _cached_page_result(path_string: str, size: int, mtime_ns: int, page_index: int):
    del size, mtime_ns  # Included in the key to invalidate cached OCR after a source file changes.
    return _submit_and_collect(Path(path_string), page_index)


def _layout_points(layout):
    points = _field(layout, "pos", default=[])
    if not isinstance(points, (list, tuple)):
        return []
    normalized = []
    for point in points:
        if isinstance(point, dict):
            x, y = point.get("x"), point.get("y")
        elif isinstance(point, (list, tuple)) and len(point) >= 2:
            x, y = point[0], point[1]
        else:
            continue
        try:
            normalized.append((float(x), float(y)))
        except (TypeError, ValueError):
            continue
    return normalized


def _layout_text(layout):
    text = _field(layout, "text", default="")
    if isinstance(text, str) and text.strip():
        return text.strip()
    blocks = _field(layout, "blocks", default=[]) or []
    return " ".join(
        str(_field(block, "text", default="")).strip()
        for block in blocks if _field(block, "text", default="").strip()
    ).strip()


def _to_blocks(layouts, page_number: int, page_rect, image_width: float, image_height: float):
    page_width, page_height = float(page_rect.width), float(page_rect.height)
    blocks = []
    for index, layout in enumerate(layouts):
        text = _layout_text(layout)
        points = _layout_points(layout)
        if not text or len(points) < 3:
            continue
        x0 = max(0.0, min(x for x, _ in points) * page_width / image_width)
        y0 = max(0.0, min(y for _, y in points) * page_height / image_height)
        x1 = min(page_width, max(x for x, _ in points) * page_width / image_width)
        y1 = min(page_height, max(y for _, y in points) * page_height / image_height)
        if x1 <= x0 or y1 <= y0:
            continue
        bounds = [x0, y0, x1, y1]
        confidence_value = _field(layout, "layout_conf", "layoutConf")
        try:
            confidence = round(float(confidence_value) * 100, 1)
        except (TypeError, ValueError):
            confidence = 0.0
        confidence_available = confidence_value is not None
        area_ratio = ((x1 - x0) * (y1 - y0)) / max(page_width * page_height, 1)
        bbox_too_large = area_ratio > MAX_AUTOMATIC_OCR_BOX_AREA_RATIO
        font_size = max(4, min(72, y1 - y0))
        unique_id = _field(layout, "unique_id", "uniqueId", default=index)
        blocks.append({
            "id": f"p{page_number}-docmind-{unique_id}",
            "page": page_number,
            "page_height": page_height,
            "source": text,
            "bbox": bounds,
            "font_size": font_size,
            "color": "#000000",
            "bold": False,
            "rotation": 0,
            "spans": [{"text": text, "bbox": bounds, "font": "AlibabaDocMindVLM",
                       "size": font_size, "flags": 0, "color": 0}],
            "ocr_only": True,
            "disposition": "translate" if confidence_available
            and confidence >= settings.ocr_confidence_threshold and not bbox_too_large else "preserve",
            "ocr_evidence": [{"engine": "aliyun_docmind_vlm", "language": "auto",
                              "confidence": confidence, "text": text, "bbox": bounds,
                              "confidence_available": confidence_available,
                              "bbox_area_ratio": round(area_ratio, 4),
                              "bbox_too_large": bbox_too_large, "duplicate": False}],
        })
    return blocks


def _table_cell_text(cell):
    layouts = _field(cell, "layouts", default=[]) or []
    parts = [_layout_text(layout) for layout in layouts]
    return " ".join(part for part in parts if part).strip()


def _to_table_structures(layouts, page_number: int, page_rect, image_width: float, image_height: float):
    """Extract simple table matrices and their coarse page bounds from DocMind layouts."""
    page_width, page_height = float(page_rect.width), float(page_rect.height)
    structures = []
    for index, layout in enumerate(layouts):
        if str(_field(layout, "type", default="")).casefold() != "table":
            continue
        points = _layout_points(layout)
        raw_cells = _field(layout, "cells", default=[])
        if len(points) < 3 or not isinstance(raw_cells, list) or not raw_cells:
            continue
        try:
            row_count = int(_field(layout, "num_row", "numRow"))
            column_count = int(_field(layout, "num_col", "numCol"))
        except (TypeError, ValueError):
            continue
        if row_count < 1 or column_count < 1:
            continue
        cells = []
        occupied = set()
        simple = True
        for cell in raw_cells:
            text = _table_cell_text(cell)
            if not text:
                continue
            try:
                row, row_end = int(_field(cell, "ysc")), int(_field(cell, "yec"))
                column, column_end = int(_field(cell, "xsc")), int(_field(cell, "xec"))
            except (TypeError, ValueError):
                simple = False
                break
            # Merged cells are a separate follow-up; do not flatten their spans.
            if (row != row_end or column != column_end or row < 0 or column < 0
                    or row >= row_count or column >= column_count
                    or (row, column) in occupied):
                simple = False
                break
            occupied.add((row, column))
            cells.append({"row": row, "column": column, "source": text})
        if not simple or not cells:
            continue
        x0 = max(0.0, min(x for x, _ in points) * page_width / image_width)
        y0 = max(0.0, min(y for _, y in points) * page_height / image_height)
        x1 = min(page_width, max(x for x, _ in points) * page_width / image_width)
        y1 = min(page_height, max(y for _, y in points) * page_height / image_height)
        if x1 <= x0 or y1 <= y0:
            continue
        unique_id = _field(layout, "unique_id", "uniqueId", default=index)
        structures.append({
            "id": f"p{page_number}-docmind-table-{unique_id}",
            "bbox": [x0, y0, x1, y1],
            "row_count": row_count,
            "column_count": column_count,
            "cells": sorted(cells, key=lambda cell: (cell["row"], cell["column"])),
            "engine": "aliyun_docmind_vlm",
        })
    return structures


def table_structures(path: Path, page_index: int, page_number: int, page_rect):
    """Return DocMind's simple table matrices, cached with the page OCR response."""
    resolved = Path(path).resolve()
    stat = resolved.stat()
    layouts, image_width, image_height = _cached_page_result(
        str(resolved), stat.st_size, stat.st_mtime_ns, page_index
    )
    return _to_table_structures(layouts, page_number, page_rect, image_width, image_height)


@lru_cache(maxsize=1)
def _text_detector():
    """Load detection-only PaddleOCR lazily; its model cache follows app storage."""
    try:
        cache_dir = Path(settings.storage_dir).resolve().parent / "paddlex"
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("PADDLE_PDX_CACHE_HOME", str(cache_dir))
        from paddleocr import TextDetection

        return TextDetection(model_name="PP-OCRv5_mobile_det")
    except Exception:
        # Cache unavailability so a missing model/network does not stall every page.
        return None


def _detect_text_boxes(path: Path, page_index: int, page_rect):
    """Return local detection-only boxes in PDF points, without running OCR recognition."""
    import numpy as np
    import pymupdf as pdf

    with pdf.open(path) as document:
        page = document.load_page(page_index)
        page.set_rotation(0)
        pixmap = page.get_pixmap(matrix=pdf.Matrix(2, 2), alpha=False)
        image = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
            pixmap.height, pixmap.width, pixmap.n
        )
    detector = _text_detector()
    if detector is None:
        raise RuntimeError("PaddleOCR 文字检测器不可用")
    result = detector.predict(image)[0]
    scale_x = float(page_rect.width) / pixmap.width
    scale_y = float(page_rect.height) / pixmap.height
    boxes = []
    polygons = result["dt_polys"]
    scores = result.get("dt_scores", [])
    for polygon, score in zip(polygons, scores):
        points = [(float(point[0]), float(point[1])) for point in polygon]
        if len(points) < 4:
            continue
        boxes.append((
            [min(x for x, _ in points) * scale_x,
             min(y for _, y in points) * scale_y,
             max(x for x, _ in points) * scale_x,
             max(y for _, y in points) * scale_y],
            float(score),
        ))
    return boxes


def _select_detection_box(block, detection_boxes, page_rect):
    """Choose a unique, text-line-shaped detector box inside a coarse VLM region."""
    x0, y0, x1, y1 = block["bbox"]
    page_width, page_height = float(page_rect.width), float(page_rect.height)
    page_area = max(page_width * page_height, 1)
    page_diagonal = max((page_width ** 2 + page_height ** 2) ** 0.5, 1)
    candidates = []
    for bounds, score in detection_boxes:
        left, top, right, bottom = bounds
        width, height = right - left, bottom - top
        area_ratio = width * height / page_area
        if (score < MIN_DETECTION_SCORE or width <= 0 or height <= 0
                or area_ratio > MAX_DETECTION_BOX_AREA_RATIO
                or width / height < MIN_TEXT_LINE_ASPECT_RATIO):
            continue
        center_x, center_y = (left + right) / 2, (top + bottom) / 2
        if not (x0 <= center_x <= x1 and y0 <= center_y <= y1):
            continue
        distance = ((center_x - (x0 + x1) / 2) ** 2
                    + (center_y - (y0 + y1) / 2) ** 2) ** 0.5
        candidates.append((distance, bounds, score))

    if not candidates:
        return None, "no_candidate"
    candidates.sort(key=lambda item: item[0])
    if len(candidates) > 1:
        best, second = candidates[0][0], candidates[1][0]
        if second - best < page_diagonal * 0.08 or second < max(best, 1) * 1.5:
            return None, "ambiguous"
    if candidates[0][0] > page_diagonal * 0.3:
        return None, "ambiguous"
    return candidates[0][1:], "refined"


def _refine_large_boxes(path: Path, page_index: int, page_rect, blocks):
    large_blocks = [block for block in blocks
                    if block["ocr_evidence"][0].get("bbox_too_large")]
    if not large_blocks:
        return
    try:
        detection_boxes = _detect_text_boxes(path, page_index, page_rect)
    except Exception:
        for block in large_blocks:
            block["ocr_evidence"][0]["bbox_refinement_status"] = "unavailable"
        return

    page_area = max(float(page_rect.width) * float(page_rect.height), 1)
    claimed_boxes = set()
    for block in large_blocks:
        evidence = block["ocr_evidence"][0]
        selected, status = _select_detection_box(block, detection_boxes, page_rect)
        if selected is not None and tuple(selected[0]) in claimed_boxes:
            selected, status = None, "ambiguous"
        evidence["bbox_refinement_status"] = status
        if selected is None:
            continue
        bounds, detector_score = selected
        claimed_boxes.add(tuple(bounds))
        old_bounds = block["bbox"]
        old_area_ratio = evidence["bbox_area_ratio"]
        block["bbox"] = bounds
        block["spans"][0]["bbox"] = bounds
        block["font_size"] = max(4, min(72, bounds[3] - bounds[1]))
        block["spans"][0]["size"] = block["font_size"]
        area_ratio = ((bounds[2] - bounds[0]) * (bounds[3] - bounds[1])) / page_area
        evidence.update({
            "bbox_before_refinement": old_bounds,
            "bbox_area_ratio_before_refinement": old_area_ratio,
            "bbox": bounds,
            "bbox_area_ratio": round(area_ratio, 4),
            "bbox_too_large": area_ratio > MAX_AUTOMATIC_OCR_BOX_AREA_RATIO,
            "bbox_refined": True,
            "bbox_refinement_engine": "paddleocr_pp_ocrv5_mobile_det",
            "detector_score": round(detector_score, 4),
        })
        confidence = evidence.get("confidence", 0)
        block["disposition"] = (
            "translate" if evidence.get("confidence_available") is not False
            and confidence >= settings.ocr_confidence_threshold
            and not evidence["bbox_too_large"] else "preserve"
        )


def ocr_lines(path: Path, page_index: int, page_number: int, page_rect):
    """Return VLM OCR blocks, cached per source-page to avoid duplicate billed parsing."""
    resolved = Path(path).resolve()
    stat = resolved.stat()
    layouts, image_width, image_height = _cached_page_result(
        str(resolved), stat.st_size, stat.st_mtime_ns, page_index
    )
    blocks = _to_blocks(layouts, page_number, page_rect, image_width, image_height)
    _refine_large_boxes(resolved, page_index, page_rect, blocks)
    return copy.deepcopy(blocks)


def clear_cache():
    _cached_page_result.cache_clear()
