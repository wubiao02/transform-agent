"""PDF parsing/rendering, with explicit reports when a translation cannot fit."""
import html
import difflib
import importlib
import logging
import re
import tempfile
from statistics import median
from pathlib import Path
from uuid import uuid4

from ..config import settings
from .alibaba_ocr import ocr_lines as _ocr_lines, table_structures as _table_structures

logger = logging.getLogger(__name__)


def pdf_module():
    try:
        return importlib.import_module("pymupdf")
    except ImportError as exc:
        raise RuntimeError("PDF 服务依赖未安装，请安装 requirements.txt 中的 PyMuPDF") from exc


def inspect_pdf(path: Path):
    pdf = pdf_module()
    with pdf.open(path) as document:
        if document.needs_pass or not document.page_count:
            raise ValueError("PDF 已加密或没有页面，请上传未加密的 PDF")
        if document.page_count > 3000:
            raise ValueError("PDF 不能超过 3000 页")
        if not any(page.get_text().strip() or page.get_image_info() for page in document):
            raise ValueError("PDF 中未找到可提取文字或可识别图像")
        return document.page_count


def _merge_ocr_lines(native, recognized, pdf):
    """Suppress matching hidden text layers while retaining OCR alternatives for audit."""
    for candidate in recognized:
        rect = pdf.Rect(candidate["bbox"])
        match = None
        match_overlap = 0.0
        match_similarity = 0.0
        for original in native:
            other = pdf.Rect(original["bbox"])
            smaller_area = min(rect.get_area(), other.get_area())
            overlap = (rect & other).get_area() / smaller_area if smaller_area else 0
            if overlap < .35:
                continue
            left = re.sub(r"\W+", "", original["source"]).casefold()
            right = re.sub(r"\W+", "", candidate["source"]).casefold()
            similarity = difflib.SequenceMatcher(None, left, right).ratio() if left and right else 0
            if similarity > match_similarity:
                match, match_overlap, match_similarity = original, overlap, similarity
        evidence = candidate["ocr_evidence"][0]
        evidence.setdefault("duplicate", False)
        if match and match_overlap >= .55 and match_similarity >= .78:
            evidence["duplicate"] = True
            evidence["native_source_id"] = match["id"]
            match.setdefault("ocr_evidence", []).append(evidence)
        else:
            if match and match_overlap >= .55:
                evidence["overlap_conflict"] = True
            confidence = evidence.get("confidence", 0)
            candidate["disposition"] = (
                "translate" if evidence.get("confidence_available") is not False
                and not evidence.get("bbox_too_large")
                and confidence >= settings.ocr_confidence_threshold
                and not evidence.get("overlap_conflict") else "preserve")
            native.append(candidate)


def _table_text_key(value):
    import unicodedata

    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = re.sub(r"\s+", " ", text).strip()
    # DocMind may omit the space between a number and its unit.
    return re.sub(r"(?<=\d)\s+(?=[a-zµμ°%])", "", text)


def _aligned_multicolumn_candidate(originals):
    """Use a cheap geometry check so DocMind is queried on likely wireless-table pages."""
    if len(originals) < 4:
        return False
    rows = []
    for block in sorted(originals, key=lambda item: (item["bbox"][1], item["bbox"][0])):
        center_y = (block["bbox"][1] + block["bbox"][3]) / 2
        tolerance = max(2.0, float(block.get("font_size", 10)) * 0.45)
        if rows and abs(center_y - rows[-1]["center_y"]) <= tolerance:
            rows[-1]["blocks"].append(block)
            rows[-1]["center_y"] = sum(
                (item["bbox"][1] + item["bbox"][3]) / 2 for item in rows[-1]["blocks"]
            ) / len(rows[-1]["blocks"])
        else:
            rows.append({"center_y": center_y, "blocks": [block]})
    aligned_rows = [row for row in rows if len(row["blocks"]) >= 2]
    if len(aligned_rows) < 2:
        return False
    repeated_columns = {}
    for row_index, row in enumerate(aligned_rows):
        starts = []
        for block in sorted(row["blocks"], key=lambda item: item["bbox"][0]):
            x = block["bbox"][0]
            tolerance = max(12.0, float(block.get("font_size", 10)) * 2)
            if not starts or x - starts[-1][0] > tolerance:
                starts.append([x, [block]])
            else:
                starts[-1][1].append(block)
        for start, _ in starts:
            key = round(start / 12)
            repeated_columns.setdefault(key, set()).add(row_index)
    return sum(1 for row_ids in repeated_columns.values() if len(row_ids) >= 2) >= 2


def _associate_docmind_tables(originals, structures):
    """Attach table row/column context only after an exact, complete text match."""
    for structure in structures:
        x0, y0, x1, y1 = structure["bbox"]
        candidates = [block for block in originals if not block.get("ocr_only")
                      and not block.get("table")
                      and x0 <= (block["bbox"][0] + block["bbox"][2]) / 2 <= x1
                      and y0 <= (block["bbox"][1] + block["bbox"][3]) / 2 <= y1]
        cells = [cell for cell in structure["cells"] if _table_text_key(cell["source"])]
        ordered_blocks = sorted(candidates, key=lambda block: (
            (block["bbox"][1] + block["bbox"][3]) / 2,
            (block["bbox"][0] + block["bbox"][2]) / 2,
        ))
        if not cells or len(cells) != len(ordered_blocks):
            if candidates:
                for block in candidates:
                    block["table_structure_note"] = (
                        "阿里云检测到无线框表格，但单元格与原文行未能完整一一匹配，表格原文保留待复核"
                    )
            continue
        matched = all(
            _table_text_key(cell["source"]) == _table_text_key(block["source"])
            for cell, block in zip(cells, ordered_blocks)
        )
        if not matched:
            for block in candidates:
                block["table_structure_note"] = (
                    "阿里云检测到无线框表格，但单元格文字与原文行顺序不一致，表格原文保留待复核"
                )
            continue
        row_blocks = {}
        for cell, block in zip(cells, ordered_blocks):
            row_blocks.setdefault(cell["row"], []).append((cell, block))
        row_centers = []
        geometry_valid = True
        for row_index in sorted(row_blocks):
            row = sorted(row_blocks[row_index], key=lambda item: item[0]["column"])
            centers_x = [(block["bbox"][0] + block["bbox"][2]) / 2 for _, block in row]
            centers_y = [(block["bbox"][1] + block["bbox"][3]) / 2 for _, block in row]
            font_tolerance = max(4.0, max(float(block.get("font_size", 10)) for _, block in row) * 1.5)
            if (any(right <= left for left, right in zip(centers_x, centers_x[1:]))
                    or (centers_y and max(centers_y) - min(centers_y) > font_tolerance)):
                geometry_valid = False
                break
            row_centers.append(sum(centers_y) / len(centers_y))
        if (not geometry_valid or any(right <= left for left, right in zip(row_centers, row_centers[1:]))):
            for block in candidates:
                block["table_structure_note"] = (
                    "阿里云检测到无线框表格，但行列位置无法唯一对应，表格原文保留待复核"
                )
            continue
        for cell, block in zip(cells, ordered_blocks):
            block["table"] = {
                "id": structure["id"], "row": cell["row"], "column": cell["column"],
                "row_count": structure["row_count"], "column_count": structure["column_count"],
                "source": structure["engine"],
            }


def _associate_figure_captions(originals, image_infos, page_number):
    """Link short nearby labels to substantial embedded figure images conservatively."""
    image_candidates = []
    for index, info in enumerate(image_infos):
        bounds = [float(value) for value in info.get("bbox", [])]
        if len(bounds) != 4:
            continue
        width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
        # Ignore logos, glyph images and decorative strips.
        if width < 72 or height < 48:
            continue
        image_candidates.append((index, bounds))

    candidates_by_block = {}
    for image_index, image_bounds in image_candidates:
        ix0, iy0, ix1, iy1 = image_bounds
        image_width = max(ix1 - ix0, 1)
        candidates = []
        for block in originals:
            if (block.get("ocr_only") or block.get("table") or block.get("margin_role")
                    or block.get("role") in {"footer", "page_number"}):
                continue
            text = block["source"].strip()
            if (not text or len(text) > 80 or re.match(r"^\s*\d+[.)、]", text)
                    or re.search(r"[。！？!?]$", text)):
                continue
            x0, y0, x1, y1 = block["bbox"]
            overlap = max(0.0, min(ix1, x1) - max(ix0, x0))
            overlap_ratio = overlap / max(min(image_width, x1 - x0), 1)
            if overlap_ratio < 0.65:
                continue
            if y1 <= iy0:
                gap, relation = iy0 - y1, "above"
            elif y0 >= iy1:
                gap, relation = y0 - iy1, "below"
            else:
                continue
            font_size = float(block.get("font_size", 10))
            max_gap = max(14.0, font_size * 1.8)
            if gap > max_gap:
                continue
            candidates_by_block.setdefault(block["id"], []).append((
                gap / max(font_size, 1), -overlap_ratio, image_index, block, relation, image_bounds
            ))

    candidates_by_image = {}
    for matches in candidates_by_block.values():
        matches.sort(key=lambda item: (item[0], item[1], item[2]))
        if len(matches) > 1 and abs(matches[1][0] - matches[0][0]) < 0.25:
            continue
        best = matches[0]
        candidates_by_image.setdefault(best[2], []).append(best)

    for matches in candidates_by_image.values():
        matches.sort(key=lambda item: (item[0], item[1], item[3]["id"]))
        if len(matches) > 1 and abs(matches[1][0] - matches[0][0]) < 0.25:
            continue
        _, _, image_index, selected, relation, image_bounds = matches[0]
        selected["figure_caption"] = {
            "id": f"p{page_number}-figure-{image_index + 1}",
            "image_bbox": image_bounds,
            "relation": relation,
        }


def _docmind_required(originals, images, page_rect):
    """DocMind only resolves regions the native text layer cannot cover.

    Scanned pages (no native text) always need it. A large image needs it only
    when the text layer has no text inside that image, so logos, icons and
    figures whose labels are already native text never trigger a billed call.
    """
    if not originals:
        return True
    pdf = pdf_module()
    page_area = page_rect.get_area()
    for info in images:
        rect = pdf.Rect(info["bbox"]) & page_rect
        if rect.is_empty or rect.get_area() < page_area * .10:
            continue
        if not any(_native_text_inside(original, rect, pdf) for original in originals):
            return True
    return False


def _native_text_inside(original, rect, pdf):
    block = pdf.Rect(original["bbox"])
    inter = block & rect
    return not inter.is_empty and inter.get_area() >= block.get_area() * .2


def page_blocks(path: Path, page_index: int, margins=None):
    """Return translation units with lossless line provenance and PDF positions."""
    from .document_structure import build_units, margin_key

    pdf = pdf_module()
    with pdf.open(path) as document:
        page = document.load_page(page_index)
        # Extraction coordinates and rendering both use unrotated page space.
        page.set_rotation(0)
        cells, table_notes = [], []
        try:
            for table_index, table in enumerate(page.find_tables().tables):
                for row_index, row in enumerate(table.rows):
                    for column_index, cell in enumerate(row.cells):
                        if cell is not None:
                            bounds = pdf.Rect(cell)
                            cells.append((bounds, {'id': f'p{page_index + 1}-t{table_index}',
                                          'row': row_index, 'column': column_index,
                                          'bbox': list(bounds)}))
        except (ValueError, RuntimeError) as exc:
            table_notes.append('表格结构识别失败，按原文位置保留并待复核：' + str(exc)[:160])
        originals = []
        for block_index, block in enumerate(page.get_text(
                "dict", flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)["blocks"]):
            if block.get('type') != 0:
                continue
            for line_index, line in enumerate(block.get('lines', [])):
                spans = line['spans']
                source = ''.join(span['text'] for span in spans)
                if not source.strip():
                    continue
                style = max(spans, key=lambda span: len(span['text']))
                direction = tuple(round(v) for v in line.get('dir', (1, 0)))
                bounds = pdf.Rect(line['bbox'])
                original = {'id': f'p{page_index + 1}-b{block_index}-l{line_index}',
                            'page': page_index + 1, 'page_height': page.rect.height, 'source': source, 'bbox': list(bounds),
                            'font_size': max(4, min(72, sum(s['size'] for s in spans) / len(spans))),
                            'color': f"#{style.get('color', 0):06x}",
                            'bold': bool(style.get('flags', 0) & 16),
                            'rotation': {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}.get(direction, 0),
                            'spans': [{'text': span['text'], 'bbox': list(span['bbox']),
                                       'font': span['font'], 'size': span['size'],
                                       'flags': span.get('flags', 0), 'color': span.get('color', 0)}
                                      for span in spans]}
                matches = [metadata for cell, metadata in cells if cell.contains((bounds.tl + bounds.br) / 2)]
                if len(matches) == 1:
                    original['table'] = matches[0]
                margin_role = (margins or {}).get(margin_key(source, bounds, page.rect.height))
                if margin_role:
                    original['margin_role'] = margin_role
                originals.append(original)
        images = page.get_image_info()
        need_ocr_text = bool(images) and _docmind_required(originals, images, page.rect)
        need_table_structure = not cells and _aligned_multicolumn_candidate(originals)
        logger.info("DocMind decision page=%s ocr_text=%s table_structure=%s images=%s "
                    "native_blocks=%s", page_index + 1, need_ocr_text, need_table_structure,
                    len(images), len(originals))
        if need_ocr_text:
            _merge_ocr_lines(originals, _ocr_lines(path, page_index, page_index + 1, page.rect), pdf)
        if need_ocr_text or need_table_structure:
            try:
                structures = _table_structures(path, page_index, page_index + 1, page.rect)
                _associate_docmind_tables(originals, structures)
            except RuntimeError:
                if not need_ocr_text:
                    table_notes.append("阿里云表格结构识别失败，当前页面未补充表格行列上下文")
        for original in originals:
            bounds = pdf.Rect(original['bbox'])
            center = (bounds.tl + bounds.br) / 2
            matches = [metadata for cell, metadata in cells if cell.contains(center)]
            if len(matches) == 1:
                original['table'] = matches[0]
            if original.get('ocr_only') and any(cell.contains(center) for cell, _ in cells):
                # Icon glyphs inside table cells stay in the image; translating
                # them would draw 2pt text over the warning light.
                original['disposition'] = 'preserve'
                original['table_icon_text'] = True
        _associate_figure_captions(originals, images, page_index + 1)
        barriers = [list(info['bbox']) for info in images]
        barriers.extend(list(drawing['rect']) for drawing in page.get_drawings())
        units = build_units(originals, page_index + 1, page.rect.height, barriers)
        for unit in units:
            unit['structure_notes'].extend(table_notes)
            for original in unit['original_blocks']:
                note = original.get('table_structure_note')
                if note and note not in unit['structure_notes']:
                    unit['structure_notes'].append(note)
            evidence = [item for original in unit['original_blocks']
                        for item in original.get('ocr_evidence', [])]
            if evidence:
                unit['ocr_evidence'] = evidence
                ocr_originals = [original for original in unit['original_blocks'] if original.get('ocr_only')]
                if ocr_originals:
                    if any(item.get('confidence_available') is False for item in evidence):
                        unit['structure_notes'].append('阿里云未返回版面置信度，图片文字已保留原图并需人工复核')
                    elif any(item.get('bbox_too_large') for item in evidence):
                        unit['structure_notes'].append('OCR 文字框范围过大或本地细化未能唯一匹配，已保留原图并需人工复核')
                    elif any(item.get('bbox_refined') for item in evidence):
                        unit['structure_notes'].append(
                            'OCR 超大框已由 PaddleOCR 文字检测细化'
                            + ('，可参与翻译和译文替换' if unit['disposition'] == 'translate'
                               else '，但安全门控未通过，已保留原图并需人工复核'))
                    else:
                        unit['structure_notes'].append(
                            '图片内文字通过置信度检查，可参与翻译和译文替换'
                            if unit['disposition'] == 'translate'
                            else '图片内文字置信度低或与文字层冲突，已保留原图并需人工复核')
                if any(not item.get('duplicate') and
                       item.get('confidence_available') is not False and
                       item.get('confidence', 100) < settings.ocr_confidence_threshold for item in evidence):
                    unit['structure_notes'].append('扫描文字 OCR 置信度较低，未自动翻译或回填')
                if any(item.get('overlap_conflict') for item in evidence):
                    unit['structure_notes'].append('OCR 与同一区域文字层识别结果不同，需复核')
        return units


def extract_text(path: Path, page_limit: int | None = None):
    pdf = pdf_module()
    with pdf.open(path) as document:
        count = document.page_count if page_limit is None else min(page_limit, document.page_count)
        return "\n\n".join(document.load_page(i).get_text() for i in range(count))


def _text_area(blocks, page_rect):
    x0 = [block["bbox"][0] for block in blocks
          if block.get("margin_role") not in ("header", "footer", "page_number")]
    x1 = [block["bbox"][2] for block in blocks
          if block.get("margin_role") not in ("header", "footer", "page_number")]
    if not x0 or not x1:
        return page_rect.x0 + 24, page_rect.x1 - 24
    return min(x0), max(x1)


def _unobstructed_full_width(bounds, band, obstacles, text_area):
    """Allow full width only when the other column is empty at this y-range."""
    if not band:
        return None
    left, right = text_area
    for other in obstacles:
        if other.x1 <= left or other.x0 >= right:
            continue
        if other.y0 >= bounds.y1 or other.y1 <= bounds.y0:
            continue
        if other.x1 <= band[1] + 6 or other.x0 >= band[0] - 6:
            continue
        return None
    return left, right


def _column_bands(blocks, page_rect):
    """Return the left/right column x-ranges when the page is clearly two-column."""
    spans = []
    for block in blocks:
        if block.get("margin_role") in ("header", "footer", "page_number"):
            continue
        if block.get("disposition") == "preserve" or block.get("table"):
            continue
        x0, _, x1, _ = block["bbox"]
        if x1 - x0 >= 4:
            spans.append((x0, x1))
    if len(spans) < 6:
        return None
    spans.sort()
    merged = [list(spans[0])]
    for x0, x1 in spans[1:]:
        if x0 <= merged[-1][1] + 4:
            merged[-1][1] = max(merged[-1][1], x1)
        else:
            merged.append([x0, x1])
    if len(merged) < 2:
        return None
    split_index = max(range(1, len(merged)), key=lambda i: merged[i][0] - merged[i - 1][1])
    gap = merged[split_index][0] - merged[split_index - 1][1]
    if gap < page_rect.width * .06:
        return None
    split = (merged[split_index - 1][1] + merged[split_index][0]) / 2
    if not page_rect.width * .3 <= split <= page_rect.width * .7:
        return None
    left = [span for span in spans if (span[0] + span[1]) / 2 < split]
    right = [span for span in spans if (span[0] + span[1]) / 2 >= split]
    if len(left) < 3 or len(right) < 3:
        return None
    if merged[split_index - 1][1] - merged[0][0] < page_rect.width * .2:
        return None
    if merged[-1][1] - merged[split_index][0] < page_rect.width * .2:
        return None
    return ((merged[0][0], split - 4), (split + 4, merged[-1][1]))


def _column_band(bounds, bands):
    if not bands:
        return None
    center = (bounds.x0 + bounds.x1) / 2
    for band in bands:
        if band[0] <= center <= band[1]:
            return band
    return None


def _next_obstacle_y(rect, obstacles, page_bottom):
    bottom = page_bottom
    for other in obstacles:
        if other.x0 < rect.x1 and other.x1 > rect.x0 and other.y0 >= rect.y1 - .1:
            bottom = min(bottom, other.y0 - 2)
    return bottom


def _free_band_rects(rect, obstacles, page_rect):
    """Full-width empty bands below a block, used only when its column is full."""
    text_left = min((other.x0 for other in obstacles), default=page_rect.x0 + 24)
    text_right = max((other.x1 for other in obstacles), default=page_rect.x1 - 24)
    intervals = sorted((other.y0, other.y1) for other in obstacles
                       if other.x1 > text_left and other.x0 < text_right and other.y1 > rect.y1)
    cursor = rect.y1 + 4
    bands = []
    for y0, y1 in intervals:
        if y1 <= cursor:
            continue
        if y0 - cursor >= rect.height:
            bands.append(rect.__class__(text_left, cursor, text_right, y0 - 2))
        cursor = max(cursor, y1)
    if page_rect.y1 - 8 - cursor >= rect.height:
        bands.append(rect.__class__(text_left, cursor, text_right, page_rect.y1 - 8))
    return bands


_TEXT_CSS = ('body { margin: 0; padding: 0; } '
             'div { margin: 0; padding: 0; overflow-wrap: anywhere; }')


def _cell_text_box(table, images, pdf):
    """Cell rectangle, starting right of the warning-light icon when present."""
    rect = pdf.Rect(table["bbox"])
    left = rect.x0 + 2
    for info in images:
        icon = pdf.Rect(info["bbox"]) & rect
        if icon.is_empty or icon.width > rect.width * .5:
            continue
        left = max(left, icon.x1 + 2)
    return pdf.Rect(left, rect.y0 + 2, rect.x1 - 2, rect.y1 - 2)


def _cell_markup(cell, size):
    text = html.escape(cell["text"]).replace("\n", "<br>")
    color = cell.get("color", "#000000")
    weight = "bold" if cell.get("bold") else "normal"
    return (f'<div style="font-family:sans-serif;font-size:{size}pt;line-height:1.05;'
            f'color:{color};font-weight:{weight};text-align:left">{text}</div>')


def _cell_fits(test, cell, size, images, pdf):
    box = _cell_text_box(cell["table"], images, pdf)
    if box.is_empty:
        return True
    spare, _ = test.insert_htmlbox(box, _cell_markup(cell, size), css=_TEXT_CSS, scale_low=1.0)
    return spare >= 0


def _table_fonts(blocks, page, pdf):
    """One font size per table: 0.5pt steps until every cell fits its rectangle."""
    groups = {}
    for block in blocks:
        table = block.get("table") or {}
        if not table.get("bbox") or block.get("ocr_only"):
            continue
        if block.get("text", "").strip() == block.get("source", "").strip():
            continue
        groups.setdefault(table["id"], []).append(block)
    if not groups:
        return {}
    images = page.get_image_info()
    result = {}
    with pdf.open() as scratch:
        test = scratch.new_page(width=page.rect.width, height=page.rect.height)
        for table_id, cells in groups.items():
            base = max(float(cell.get("font_size") or 10) for cell in cells)
            size = base
            while size >= 1.0:
                if all(_cell_fits(test, cell, size, images, pdf) for cell in cells):
                    break
                size = round(size - .5, 2)
            result[table_id] = max(1.0, size)
    return result


def render_translation(source: Path, destination: Path, pages: list, options: dict | None = None, heartbeat=None):
    pdf = pdf_module()
    options = options or {}
    issues = []
    with pdf.open(source) as document:
        for record in pages:
            if heartbeat:
                heartbeat()
            page = document.load_page(record["page"] - 1)
            rotation = page.rotation
            page.set_rotation(0)
            # OCR text lives in the image; normal PDF text remains a separate redaction path.
            page_images = page.get_image_info()
            obstacles = [pdf.Rect(b["bbox"]) for b in record["blocks"]]
            obstacles.extend(pdf.Rect(image["bbox"]) for image in page_images)
            obstacles.extend(drawing["rect"] for drawing in page.get_drawings())
            fitted = []
            text_area = _text_area(record["blocks"], page.rect)
            table_fonts = _table_fonts(record["blocks"], page, pdf)
            image_redactions = False
            for index, block in enumerate(record["blocks"]):
                if block.get("disposition") == "preserve":
                    continue
                if block["text"].strip() == block["source"].strip():
                    continue
                original_bounds = pdf.Rect(block["bbox"]) & page.rect
                bounds = pdf.Rect(original_bounds)
                if bounds.is_empty:
                    continue
                ocr_only = bool(block.get("ocr_only") or any(
                    original.get("ocr_only") for original in block.get("original_blocks", [])))
                background = None
                if ocr_only:
                    bounds = pdf.Rect(max(page.rect.x0, bounds.x0 - 1), max(page.rect.y0, bounds.y0 - 1),
                                      min(page.rect.x1, bounds.x1 + 1), min(page.rect.y1, bounds.y1 + 1))
                    background = _uniform_background(page, bounds)
                    if background is None:
                        issues.append({"id": f"ocr-background-{record['page']}-{index}", "page": record["page"],
                                       "type": "图片文字", "severity": "待复核", "title": "图片背景复杂，未自动替换文字",
                                       "explanation": "为避免遮盖插图，原图文字已保留；请人工处理该处译文。",
                                       "source": block["source"], "machine": block["text"], "human": ""})
                        continue
                table = block.get("table") or {}
                table_font = table_fonts.get(table.get("id")) if table.get("bbox") else None
                font_size = table_font or block["font_size"]
                short_label = len(block["source"].strip()) <= 20 and "\n" not in block["source"]
                dense_paragraph = len(block["source"].strip()) >= 40 and bounds.height <= font_size * 1.8
                line_height = 1.0 if options.get("lineHeight") else 1.05
                align = "left"
                if original_bounds.x0 > page.rect.width * .65 and original_bounds.x1 > page.rect.width * .85:
                    align = "right"
                if table_font:
                    bounds = _cell_text_box(table, page_images, pdf)
                elif not ocr_only:
                    # Use the full column width and the space below the block before
                    # shrinking; table cells expand only into their own padding.
                    band = None if block.get("table") else _column_band(
                        original_bounds, _column_bands(record["blocks"], page.rect))
                    full_width = _unobstructed_full_width(original_bounds, band, obstacles, text_area) if band else None
                    if full_width:
                        bounds.x0, bounds.x1 = full_width
                    elif band:
                        if align == "right":
                            bounds.x0 = band[0]
                        else:
                            bounds.x1 = band[1]
                    else:
                        bounds.x1 = max(bounds.x1, page.rect.x1 - min(24, max(12, bounds.x0)))
                        for other in obstacles:
                            if other.y0 < original_bounds.y1 and other.y1 > original_bounds.y0 and other.x0 >= original_bounds.x1 - .1:
                                bounds.x1 = min(bounds.x1, max(original_bounds.x1, other.x0 - 8))
                        if align == "right":
                            bounds.x0 = 24
                            for other in obstacles:
                                if other.y0 < original_bounds.y1 and other.y1 > original_bounds.y0 and other.x1 <= original_bounds.x0 + .1:
                                    bounds.x0 = max(bounds.x0, min(original_bounds.x0, other.x1 + 8))
                if not ocr_only and not table_font:
                    bounds.y1 = max(bounds.y1, _next_obstacle_y(
                        bounds, obstacles + [item[0] for item in fitted], page.rect.y1 - 8))
                readable_floor = max(2.0, font_size - 2)
                min_size = readable_floor
                css = 'body { margin: 0; padding: 0; } div { margin: 0; padding: 0; overflow-wrap: anywhere; }'
                color = block.get("color", "#000000")
                weight = "bold" if block.get("bold") else "normal"
                display_text = block["text"]
                toc = re.match(r'^(.+?)\.{3,}\s*(\d+)\s*$', block['source'])
                if toc:
                    # Leaders and page references are layout, not model output.
                    # Fit a single row before adding dots; never let generated
                    # leaders wrap a TOC entry into the following entry.
                    title = re.split(r'\.{2,}|…+', display_text, maxsplit=1)[0].strip()
                    title = re.sub(r'\s+\d+\s*$', '', title).strip()
                    number = toc.group(2)
                    font = pdf.Font('hebo' if block.get('bold') else 'helv')
                    unit_width = font.text_length(title + ' .. ' + number, fontsize=1)
                    font_size = min(font_size, max(min_size, (bounds.width - 6) / max(unit_width, 1)))
                    available = bounds.width - 6 - font.text_length(title + ' ' + number, fontsize=font_size)
                    dot_width = font.text_length('.', fontsize=font_size)
                    dots = max(2, int(available / max(dot_width, .01)))
                    display_text = title + '.' * dots + ' ' + number
                    # Keep the entry within its original row even when the
                    # translated title needs a smaller font.
                    bounds.y1 = original_bounds.y1 + 2
                def _markup(size, line):
                    return (f'<div style="font-family:sans-serif;font-size:{size}pt;line-height:{line};'
                            f'color:{color};font-weight:{weight};text-align:{align}">'
                            f'{html.escape(display_text).replace(chr(10), "<br>")}</div>')
                text_rotation = block.get("rotation", 0)
                markup = _markup(font_size, line_height)
                fit_size = font_size
                # Measure on a scratch page before removing any original content.
                with pdf.open() as scratch:
                    test = scratch.new_page(width=page.rect.width, height=page.rect.height)
                    spare, scale = test.insert_htmlbox(bounds, markup, css=css, rotate=text_rotation,
                                                       scale_low=min_size / font_size)
                    fit_size = font_size * scale
                    # 1) shrink to the readable floor, then tighten line spacing.
                    if spare < 0:
                        for line in (line_height, 0.92, 0.85):
                            candidate = _markup(min_size, line)
                            spare, scale = test.insert_htmlbox(bounds, candidate, css=css,
                                                               rotate=text_rotation, scale_low=1.0)
                            if spare >= 0:
                                markup, fit_size = candidate, min_size * scale
                                break
                    # 2) the column is full: use a full-width blank band below,
                    # never push other blocks down.
                    if spare < 0 and not block.get("table") and not ocr_only:
                        for band in _free_band_rects(bounds, obstacles + [item[0] for item in fitted],
                                                     page.rect):
                            candidate = _markup(min_size, line_height)
                            spare, scale = test.insert_htmlbox(band, candidate, css=css,
                                                               rotate=text_rotation, scale_low=1.0)
                            if spare >= 0:
                                bounds, markup, fit_size = band, candidate, min_size * scale
                                break
                    # 3) font size has no lower bound: keep shrinking until the whole
                    # translation fits. Never keep the source, never truncate it.
                    if spare < 0:
                        markup = _markup(font_size, line_height)
                        for scale_low in (0.5, 0.35, 0.25, 0.18, 0.12, 0.08, 0.05, 0.03,
                                          0.02, 0.01, 0.005, 0.002, 0.001, 0.0005):
                            spare, scale = test.insert_htmlbox(bounds, markup, css=css,
                                                               rotate=text_rotation, scale_low=scale_low)
                            if spare >= 0:
                                fit_size = font_size * scale
                                break
                if spare < 0:
                    raise RuntimeError("PDF 译文写入失败，未发布不完整的文档")
                if table_font and fit_size < 7.5:
                    issues.append({"id": f"table-small-{record['page']}-{index}", "page": record["page"],
                                   "type": "版式", "severity": "待复核", "title": "表格字号低于可读下限",
                                   "explanation": f"为让整表单元格放下译文，全表统一缩到约 {fit_size:.2f}pt；"
                                                 "未改表格结构、未压图标，请人工确认可读性。",
                                   "source": block["source"], "machine": block["text"], "human": ""})
                elif fit_size < readable_floor - 1e-6:
                    issues.append({"id": f"layout-small-{record['page']}-{index}", "page": record["page"],
                                   "type": "版式", "severity": "待复核", "title": "译文低于可读字号回填",
                                   "explanation": f"本栏和页面空白都放不下译文，已缩小到约 {fit_size:.2f}pt"
                                                 f"（可读下限 {readable_floor:.1f}pt）回填；未保留原文、未截断，请人工确认可读性。",
                                   "source": block["source"], "machine": block["text"], "human": ""})
                # Redact only source lines: the union may contain unrelated text.
                if ocr_only:
                    page.add_redact_annot(bounds, fill=background, cross_out=False)
                    image_redactions = True
                else:
                    for original in block.get('original_blocks', [block]):
                        page.add_redact_annot(pdf.Rect(original['bbox']) & page.rect, fill=False)
                fitted.append((bounds, markup, scale, text_rotation, css))
            if fitted:
                page.apply_redactions(images=2 if image_redactions else 0, graphics=0)
                for bounds, markup, scale, text_rotation, css in fitted:
                    spare, _ = page.insert_htmlbox(bounds, markup, css=css, rotate=text_rotation, scale_low=0.0001)
                    if spare < 0:
                        raise RuntimeError("PDF 译文写入失败，未发布不完整的文档")
            page.set_rotation(rotation)
        temporary = destination.with_name(f".{destination.stem}.{uuid4().hex}.tmp.pdf")
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            document.save(temporary, garbage=3, deflate=True)
            if heartbeat:
                heartbeat()
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return issues


def translated_page_image(source: Path, record: dict, options: dict | None = None):
    """Render one saved translation without rebuilding the entire document."""
    pdf = pdf_module()
    with tempfile.TemporaryDirectory(prefix="translation-preview-") as directory:
        original_page = Path(directory) / "source.pdf"
        translated_page = Path(directory) / "translated.pdf"
        with pdf.open(source) as original, pdf.open() as single_page:
            index = record["page"] - 1
            if not 0 <= index < original.page_count:
                raise ValueError("页码超出范围")
            single_page.insert_pdf(original, from_page=index, to_page=index)
            single_page.save(original_page)
        render_translation(original_page, translated_page, [{**record, "page": 1}], options)
        return page_image(translated_page, 1)


def page_image(path: Path, number: int):
    pdf = pdf_module()
    with pdf.open(path) as document:
        if number < 1 or number > document.page_count:
            raise ValueError("页码超出范围")
        page = document.load_page(number - 1)
        return page.get_pixmap(matrix=pdf.Matrix(1.3, 1.3), alpha=False).tobytes("png")


def _minimum_font_size(source, font_size, options):
    """Never leave a translated label in the source language merely because it is long.

    Short labels and dense paragraphs may shrink further than body text; the last
    resort in ``render_translation`` goes even lower before keeping the source.
    """
    short = len((source or "").strip()) <= 20 and "\n" not in (source or "")
    dense = len((source or "").strip()) >= 40
    floor = 3.0 if short else 4.0 if dense else (5 if options.get("font") else 6)
    return min(font_size, floor)


def _uniform_background(page, bounds):
    """Return a nearby solid fill color, or None when masking could damage artwork."""
    pdf = pdf_module()
    probe = pdf.Rect(max(page.rect.x0, bounds.x0 - 12), max(page.rect.y0, bounds.y0 - 12),
                     min(page.rect.x1, bounds.x1 + 12), min(page.rect.y1, bounds.y1 + 12))
    if probe.is_empty:
        return None
    pix = page.get_pixmap(matrix=pdf.Matrix(2, 2), clip=probe, alpha=False)
    if pix.n != 3:
        pix = pdf.Pixmap(pdf.csRGB, pix)
    sx, sy = pix.width / probe.width, pix.height / probe.height
    left = round((bounds.x0 - probe.x0) * sx)
    right = round((bounds.x1 - probe.x0) * sx)
    top = round((bounds.y0 - probe.y0) * sy)
    bottom = round((bounds.y1 - probe.y0) * sy)
    channels = [[], [], []]
    samples = pix.samples
    inner_margin, outer_margin = 6, 24
    for y in range(max(0, top - outer_margin), min(pix.height, bottom + outer_margin + 1)):
        for x in range(max(0, left - outer_margin), min(pix.width, right + outer_margin + 1)):
            horizontal = (left - outer_margin <= x < left - inner_margin or
                          right + inner_margin < x <= right + outer_margin) and top - outer_margin <= y <= bottom + outer_margin
            vertical = (top - outer_margin <= y < top - inner_margin or
                        bottom + inner_margin < y <= bottom + outer_margin) and left - outer_margin <= x <= right + outer_margin
            if not (horizontal or vertical):
                continue
            offset = y * pix.stride + x * pix.n
            for channel in range(3):
                channels[channel].append(samples[offset + channel])
    if not channels[0] or len(channels[0]) < 8:
        return None
    colors, channel_spreads = [], []
    for values in channels:
        ordered = sorted(values)
        color = median(ordered)
        colors.append(color)
        low = ordered[int((len(ordered) - 1) * .05)]
        high = ordered[int((len(ordered) - 1) * .95)]
        channel_spreads.append(high - low)
    if max(channel_spreads) > 18:
        return None
    return tuple(value / 255 for value in colors)


def recurring_margins(path: Path, heartbeat=None):
    """Inspect document margins once; recurring text stays out of body context."""
    from collections import Counter
    from .document_structure import margin_key

    pdf = pdf_module()
    with pdf.open(path) as document:
        count = document.page_count
        indices = range(count)
        frequencies = Counter()
        for index in indices:
            if heartbeat:
                heartbeat()
            page = document[index]
            page.set_rotation(0)
            keys = set()
            for block in page.get_text('dict', flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)['blocks']:
                if block.get('type') != 0:
                    continue
                for line in block.get('lines', []):
                    text = ''.join(span['text'] for span in line['spans'])
                    key = margin_key(text, line['bbox'], page.rect.height)
                    if key:
                        keys.add(key)
            frequencies.update(keys)
        return {key: key[0] for key, frequency in frequencies.items()
                if frequency >= 2}
