"""Document-to-structure-block parsers used before RAG chunking."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Callable

from .rag_chunking import StructureBlock


AssetWriter = Callable[[bytes, str], str]
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_TABLE_LINE = re.compile(r"^\s*\|?.+\|.+\|?\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_CAPTION = re.compile(r"^(?:fig(?:ure)?\.?\s*\d+|图\s*\d+|illustration\s*\d+)\b", re.I)
_PAGE_NUMBER_FOOTER = re.compile(
    r"^(?:\d{1,4}\s*[|｜]\s*.+|.+\s*[|｜]\s*\d{1,4})$"
)
_NUMBERED_LIST_ITEM = re.compile(r"^\s*(\d{1,3})[.)、](?:\s+|(?=[^\d\s]))")


def _normalized_pdf_heading(value: str) -> str:
    """Normalize outline/body headings for exact matching despite line wraps or punctuation."""
    return "".join(char for char in value.casefold() if char.isalnum())


def _block_id(document_key: str, position: int, text: str, content_type: str) -> str:
    raw = f"{document_key}\x1f{position}\x1f{content_type}\x1f{text}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _make_block(document_key: str, position: int, text: str, content_type: str = "text",
                chapter_path: tuple[str, ...] = (), page: int | None = None,
                object_ref: str = "", metadata: dict | None = None) -> StructureBlock:
    return StructureBlock(_block_id(document_key, position, text, content_type), text, content_type,
                          chapter_path, page, object_ref, metadata or {})


def _markdown_blocks(document_key: str, text: str) -> list[StructureBlock]:
    blocks: list[StructureBlock] = []
    path: list[str] = []
    paragraph: list[str] = []

    def flush():
        value = " ".join(line.strip() for line in paragraph).strip()
        if value:
            blocks.append(_make_block(document_key, len(blocks), value, chapter_path=tuple(path)))
        paragraph.clear()

    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        heading = _MD_HEADING.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            path[:] = path[:level - 1]
            path.append(heading.group(2).strip())
            index += 1
            continue
        image = _MD_IMAGE.search(line)
        if image:
            flush()
            blocks.append(_make_block(document_key, len(blocks), image.group(1).strip(), "image",
                                      tuple(path), object_ref=image.group(2).strip()))
            index += 1
            continue
        if "|" in line and _TABLE_LINE.match(line):
            flush()
            rows = []
            while index < len(lines) and "|" in lines[index] and _TABLE_LINE.match(lines[index]):
                if not _TABLE_RULE.match(lines[index]):
                    rows.append(lines[index].strip())
                index += 1
            table = "\n".join(rows)
            if table:
                blocks.append(_make_block(document_key, len(blocks), table, "table", tuple(path)))
            continue
        if not line.strip():
            flush()
        else:
            paragraph.append(line)
        index += 1
    flush()
    return blocks


def _docx_blocks(document_key: str, content: bytes, asset_writer: AssetWriter | None) -> list[StructureBlock]:
    from docx import Document as DocxDocument
    from docx.oxml.ns import qn
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = DocxDocument(__import__("io").BytesIO(content))
    blocks: list[StructureBlock] = []
    path: list[str] = []
    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            paragraph = Paragraph(child, document)
            value = paragraph.text.strip()
            style_name = getattr(paragraph.style, "name", "") or ""
            heading = re.match(r"^(?:heading|标题)\s*(\d+)$", style_name, re.I)
            if heading and value:
                level = max(1, min(6, int(heading.group(1))))
                path[:] = path[:level - 1]
                path.append(value)
            elif value:
                blocks.append(_make_block(document_key, len(blocks), value, chapter_path=tuple(path)))
            image_descriptions = [item.get("descr", "").strip() or item.get("title", "").strip()
                                  for item in paragraph._p.xpath(".//wp:docPr")]
            for image_index, blip in enumerate(paragraph._p.xpath(".//a:blip")):
                relationship_id = blip.get(qn("r:embed"))
                part = document.part.related_parts.get(relationship_id) if relationship_id else None
                image_bytes = part.blob if part is not None else b""
                extension = Path(str(getattr(part, "partname", "image.bin"))).suffix or ".bin"
                ref = asset_writer(image_bytes, f"image-{len(blocks)}{extension}") if image_bytes and asset_writer else ""
                description = image_descriptions[image_index] if image_index < len(image_descriptions) else ""
                blocks.append(_make_block(document_key, len(blocks), description, "image", tuple(path),
                                          object_ref=ref))
        elif isinstance(child, CT_Tbl):
            table = Table(child, document)
            rows = [" | ".join(cell.text.replace("\n", " / ").strip() for cell in row.cells)
                    for row in table.rows]
            value = "\n".join(row for row in rows if row.strip())
            if value:
                blocks.append(_make_block(document_key, len(blocks), value, "table", tuple(path)))
    return blocks


def _repeated_pdf_headers(document) -> set[str]:
    """Find repeated running headers in the top page margin, without dropping titles."""
    import fitz

    occurrences: dict[str, set[int]] = {}
    for page_index, page in enumerate(document):
        for item in page.get_text("blocks"):
            if len(item) < 7 or int(item[6]) != 0:
                continue
            bbox = fitz.Rect(item[:4])
            if bbox.y0 > page.rect.height * 0.08 or bbox.y1 > page.rect.height * 0.09:
                continue
            value = re.sub(r"\s+", " ", str(item[4])).strip().casefold()
            if value:
                occurrences.setdefault(value, set()).add(page_index)
    return {value for value, pages in occurrences.items() if len(pages) >= 3}


def _pdf_column_split(elements: list[tuple], page_width: float, page_height: float) -> float | None:
    """Detect a stable two-column gutter from text/table block rectangles."""
    intervals = sorted(
        (float(item[1]), float(item[2]))
        for item in elements
        if item[4] != "image" and 0 < float(item[2]) - float(item[1]) <= page_width * 0.65
    )
    if len(intervals) < 6:
        return None

    merged: list[list[float]] = []
    for left, right in intervals:
        if merged and left <= merged[-1][1] + 2:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    gaps = [(right[0] - left[1], left[1], right[0])
            for left, right in zip(merged, merged[1:])]
    if not gaps:
        return None
    gap_width, gap_left, gap_right = max(gaps)
    if gap_width < max(12.0, page_width * 0.025):
        return None

    split = (gap_left + gap_right) / 2
    left_items = [item for item in elements if item[4] != "image" and item[2] <= split]
    right_items = [item for item in elements if item[4] != "image" and item[1] >= split]
    left_coverage = (max((item[3] for item in left_items), default=0)
                     - min((item[0] for item in left_items), default=page_height))
    right_coverage = (max((item[3] for item in right_items), default=0)
                      - min((item[0] for item in right_items), default=page_height))
    if min(len(left_items), len(right_items)) < 3:
        return None
    if min(left_coverage, right_coverage) < page_height * 0.20:
        return None
    return split


def _order_pdf_elements(elements: list[tuple], page_width: float, page_height: float) -> list[tuple]:
    """Read two-column pages column-first while keeping full-width blocks in place."""
    split = _pdf_column_split(elements, page_width, page_height)
    if split is None:
        ordered = sorted(elements, key=lambda item: (item[0], item[1]))
    else:
        left = [item for item in elements if item[2] <= split
                or (item[4] == "image" and (item[1] + item[2]) / 2 <= split)]
        right = [item for item in elements if item[1] >= split
                 or (item[4] == "image" and (item[1] + item[2]) / 2 > split)]
        spanning = sorted((item for item in elements
                           if item[4] != "image" and item[1] < split < item[2]),
                          key=lambda item: (item[0], item[1]))
        ordered = []
        band_top = float("-inf")
        for separator in spanning:
            band = lambda values: sorted(
                (item for item in values if item[0] >= band_top and item[3] <= separator[0]),
                key=lambda item: (item[0], item[1]),
            )
            ordered.extend(band(left))
            ordered.extend(band(right))
            ordered.append(separator)
            band_top = separator[3]
        tail = lambda values: sorted(
            (item for item in values if item[0] >= band_top), key=lambda item: (item[0], item[1])
        )
        ordered.extend(tail(left))
        ordered.extend(tail(right))

    numbered = []
    for position, item in enumerate(ordered):
        if item[4] != "text":
            continue
        match = _NUMBERED_LIST_ITEM.match(item[5])
        if match:
            numbered.append((position, int(match.group(1)), item))
    numbers = [number for _, number, _ in numbered]
    if (len(numbered) >= 5 and len(numbers) == len(set(numbers))
            and sorted(numbers) == list(range(1, max(numbers) + 1))):
        for (position, _, _), (_, _, item) in zip(numbered, sorted(numbered, key=lambda entry: entry[1])):
            ordered[position] = item
    return ordered


_PDF_TRAILING_HYPHEN = re.compile(r"(?P<fragment>[^\W\d_]{2,})-[ \t]*$", re.UNICODE)
_PDF_LEADING_WORD = re.compile(r"^(?P<word>[^\W\d_]+)(?P<rest>.*)$", re.UNICODE | re.DOTALL)
_PDF_INLINE_LINE_HYPHEN = re.compile(
    r"(?P<fragment>[^\W\d_]{2,})-[ \t]*\n[ \t]*(?P<continuation>[^\W\d_]+)", re.UNICODE
)
_PDF_SENTENCE_ENDINGS = frozenset(".!?。！？…;；:：")
_PDF_SENTENCE_CLOSERS = "\"'’”»)]}】」』"
_PDF_TOC_ENTRY = re.compile(r"(?:\.{2,}|…{2,}|·{2,}|_{2,})\s*\d{1,4}\s*$")
_PDF_CJK_CHAR = re.compile(r"[\u3400-\u9fff]")


def _pdf_text_ends_sentence(text: str) -> bool:
    final = text.rstrip().rstrip(_PDF_SENTENCE_CLOSERS)
    return bool(final and final[-1] in _PDF_SENTENCE_ENDINGS)


def _pdf_fragment_separator(left_text: str, right_text: str) -> str:
    left = left_text.rstrip()
    right = right_text.lstrip()
    if left and right and _PDF_CJK_CHAR.fullmatch(left[-1]) and _PDF_CJK_CHAR.fullmatch(right[0]):
        return ""
    return "\n"


def _dehyphenate_pdf_line_breaks(text: str) -> str:
    """Join words split by a PDF line-end hyphen, without touching inline compounds."""
    def join(match):
        fragment, continuation = match.group("fragment"), match.group("continuation")
        if fragment.islower() and continuation.islower():
            return fragment + continuation
        return match.group(0)

    return _PDF_INLINE_LINE_HYPHEN.sub(join, text)


def _join_pdf_hyphenated_fragments(elements: list[tuple], *, heading_texts=frozenset()) -> list[tuple]:
    """Join close PDF fragments split mid-sentence, including around empty images."""
    result = []
    index = 0
    while index < len(elements):
        current = elements[index]
        if current[4] != "text":
            result.append(current)
            index += 1
            continue

        current = (*current[:5], _dehyphenate_pdf_line_breaks(str(current[5]).strip()), current[6])
        crossed_images = []
        context_bridge_used = False
        next_index = index + 1
        while next_index < len(elements):
            candidate = elements[next_index]
            if candidate[4] == "image" and not str(candidate[5]).strip() and not crossed_images:
                crossed_images.append(candidate)
                next_index += 1
                continue
            if candidate[4] != "text":
                break

            left_text = str(current[5])
            left_match = _PDF_TRAILING_HYPHEN.search(left_text)
            right_text = _dehyphenate_pdf_line_breaks(str(candidate[5]).strip())
            right_match = _PDF_LEADING_WORD.match(right_text)

            left_height = max(1.0, float(current[3]) - float(current[0]))
            vertical_gap = float(candidate[0]) - float(current[3])
            horizontal_delta = float(candidate[1]) - float(current[1])
            same_column = abs(horizontal_delta) <= max(5.0, left_height * 0.6)
            lowercase_hyphen_continuation = (
                left_match is not None and right_match is not None
                and right_match.group("word")[0].islower()
            )
            # PDF bullets often indent wrapped continuation lines slightly. Only
            # accept that extra indent when text on both sides proves a split word;
            # do not broaden the general same-column rule for prose/images.
            same_indented_continuation = (
                lowercase_hyphen_continuation and horizontal_delta >= 0
                and horizontal_delta <= max(10.0, left_height)
            )
            close_lines = -2.0 <= vertical_gap <= max(18.0, left_height * 2.0)
            if not (same_column or same_indented_continuation) or not close_lines:
                break

            if lowercase_hyphen_continuation:
                prefix = left_text[:left_match.start()]
                merged_text = (prefix + left_match.group("fragment") + right_match.group("word")
                               + right_match.group("rest"))
            elif (crossed_images and not context_bridge_used and not left_match
                  and _normalized_pdf_heading(left_text) not in heading_texts
                  and _normalized_pdf_heading(right_text) not in heading_texts):
                # Keep the illustration as its own block, but don't let its empty
                # text layer sever nearby prose needed as parent context.
                merged_text = left_text.rstrip() + _pdf_fragment_separator(left_text, right_text) + right_text
                context_bridge_used = True
            elif (not left_match and not _pdf_text_ends_sentence(left_text)
                  and not _NUMBERED_LIST_ITEM.match(left_text)
                  and not _NUMBERED_LIST_ITEM.match(right_text)
                  and not _PDF_TOC_ENTRY.search(left_text)
                  and not _PDF_TOC_ENTRY.search(right_text)
                  and _normalized_pdf_heading(left_text) not in heading_texts
                  and _normalized_pdf_heading(right_text) not in heading_texts):
                # PDF text blocks may split an unfinished sentence without a hyphen
                # or intervening image; retain its nearby continuation for retrieval.
                merged_text = left_text.rstrip() + _pdf_fragment_separator(left_text, right_text) + right_text
            else:
                break

            merged_bbox = current[6] | candidate[6]
            current = (merged_bbox.y0, merged_bbox.x0, merged_bbox.x1, merged_bbox.y1,
                       current[4], merged_text, merged_bbox)
            next_index += 1

        result.append(current)
        # An uncaptioned illustration may sit between two line fragments in the
        # page reading order; retain it as a separate item after the joined text.
        result.extend(crossed_images)
        index = next_index if next_index > index + 1 else index + 1
    return result


def _pdf_blocks(document_key: str, content: bytes, asset_writer: AssetWriter | None) -> list[StructureBlock]:
    import fitz

    try:
        document = fitz.open(stream=content, filetype="pdf")
    except fitz.FileDataError as exc:
        raise ValueError("无法解析 PDF，请检查文件内容") from exc
    toc = document.get_toc(simple=True)
    repeated_headers = _repeated_pdf_headers(document)
    outline = {}
    for level, title, page_number in toc:
        outline.setdefault(int(page_number), []).append((int(level), str(title).strip()))
    path: list[str] = []
    blocks: list[StructureBlock] = []
    saved_images: dict[int, str] = {}
    for page_index, page in enumerate(document):
        page_number = page_index + 1
        page_outline = outline.get(page_number, [])
        if page_outline:
            # A new lower-level TOC entry on this page ends any inherited sibling
            # subsection before the heading itself; retain only its known parents.
            path[:] = path[:max(0, page_outline[0][0] - 1)]

        table_regions = []
        table_items = []
        try:
            tables = page.find_tables().tables
        except Exception:
            tables = []
        for table in tables:
            table_regions.append(fitz.Rect(table.bbox))
            rows = table.extract() or []
            table_text = "\n".join(" | ".join(str(cell or "").strip() for cell in row)
                                    for row in rows if any(str(cell or "").strip() for cell in row))
            if table_text.strip():
                table_items.append((float(table.bbox[1]), float(table.bbox[0]), table_text,
                                    fitz.Rect(table.bbox)))

        text_items = []
        for item in page.get_text("blocks"):
            if len(item) < 7 or int(item[6]) != 0:
                continue
            bbox = fitz.Rect(item[:4])
            value = str(item[4]).strip()
            normalized = re.sub(r"\s+", " ", value).casefold()
            if (normalized in repeated_headers
                    and bbox.y0 <= page.rect.height * 0.08
                    and bbox.y1 <= page.rect.height * 0.09):
                continue
            if (bbox.y0 >= page.rect.height * 0.93
                    and _PAGE_NUMBER_FOOTER.fullmatch(re.sub(r"\s+", " ", value))):
                continue
            if any(bbox.intersects(region) and bbox.get_area() > 0
                   and bbox.intersect(region).get_area() / bbox.get_area() > 0.5 for region in table_regions):
                continue
            if value:
                text_items.append((bbox.y0, bbox.x0, value, bbox))

        image_items = []
        for image_index, image in enumerate(page.get_image_info(xrefs=True)):
            bbox = fitz.Rect(image["bbox"])
            xref = int(image.get("xref") or 0)
            ref = saved_images.get(xref, "") if xref else ""
            if xref and not ref:
                try:
                    image_data = document.extract_image(xref)
                    extension = image_data.get("ext", "bin")
                    ref = asset_writer(image_data["image"], f"page-{page_number}-image-{xref}.{extension}") \
                        if asset_writer else ""
                    saved_images[xref] = ref
                except Exception:
                    ref = ""
            caption = ""
            nearby = sorted(text_items, key=lambda item: abs(item[3].y0 - bbox.y1))
            for _, _, candidate, _ in nearby:
                if _CAPTION.match(candidate.strip()):
                    caption = candidate[:1500]
                    break
            image_items.append((bbox.y0, bbox.x0, caption, ref,
                                {"image_index": image_index, "xref": xref}, bbox))

        elements = [(bbox.y0, bbox.x0, bbox.x1, bbox.y1, "text", value, bbox)
                    for _, _, value, bbox in text_items]
        elements += [(bbox.y0, bbox.x0, bbox.x1, bbox.y1, "table", value, bbox)
                     for y, x, value, bbox in table_items]
        elements += [(bbox.y0, bbox.x0, bbox.x1, bbox.y1, "image", value, (ref, extra))
                     for y, x, value, ref, extra, bbox in image_items]

        # PDF outlines only carry page numbers. Several real chapter entries may
        # begin on one page (often in separate columns), so applying all of them
        # at page start assigns the last section to every block on that page.
        # Match each entry to its actual body heading and transition the path at
        # that element; use page-start fallback only for a single unambiguous entry.
        heading_events: dict[str, list[tuple[int, str]]] = {}
        unmatched_outline = []
        for level, title in page_outline:
            normalized = _normalized_pdf_heading(title)
            if normalized and any(kind == "text" and _normalized_pdf_heading(value) == normalized
                                  for *_, kind, value, _details in elements):
                heading_events.setdefault(normalized, []).append((level, title))
            else:
                unmatched_outline.append((level, title))

        def apply_outline_entry(entry: tuple[int, str]) -> None:
            level, title = entry
            path[:] = path[:max(0, level - 1)]
            path.append(title)

        if len(page_outline) == 1 and unmatched_outline:
            apply_outline_entry(unmatched_outline[0])

        ordered_elements = _join_pdf_hyphenated_fragments(
            _order_pdf_elements(elements, page.rect.width, page.rect.height),
            heading_texts=set(heading_events))
        for _, _, _, _, kind, value, details in ordered_elements:
            if kind == "text":
                for entry in heading_events.pop(_normalized_pdf_heading(value), []):
                    apply_outline_entry(entry)
            if kind == "image":
                ref, extra = details
                blocks.append(_make_block(document_key, len(blocks), value, "image", tuple(path), page_number,
                                          object_ref=ref, metadata=extra))
            else:
                blocks.append(_make_block(document_key, len(blocks), value, kind, tuple(path), page_number))
    document.close()
    return blocks


def parse_knowledge_document(filename: str, content: bytes, *, document_key: str = "document",
                             asset_writer: AssetWriter | None = None) -> list[StructureBlock]:
    """Extract text, headings, tables, and image references from supported files."""
    suffix = Path(filename).suffix.casefold()
    try:
        if suffix in (".txt", ".md", ".markdown"):
            text = content.decode("utf-8-sig")
            blocks = _markdown_blocks(document_key, text)
        elif suffix == ".docx":
            blocks = _docx_blocks(document_key, content, asset_writer)
        elif suffix == ".pdf":
            blocks = _pdf_blocks(document_key, content, asset_writer)
        else:
            raise ValueError("知识文档暂支持 TXT、Markdown、DOCX 和 PDF")
    except (UnicodeDecodeError, OSError) as exc:
        raise ValueError("无法解析知识文档，请检查文件编码或格式") from exc
    if not any(block.text.strip() for block in blocks):
        raise ValueError("文档中没有可索引的文字；无 OCR/说明文字的图片无法进行文本向量检索")
    return blocks
