"""Structure-aware parent/child chunking for the knowledge RAG pipeline.

Input blocks are produced by document parsers.  This module deliberately does
not parse files or call an embedding model; an optional similarity callback
lets the BGE-M3 service decide whether adjacent paragraphs belong together.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Callable, Literal, Sequence


ContentType = Literal["text", "table", "image"]


@dataclass(frozen=True)
class StructureBlock:
    block_id: str
    text: str
    content_type: ContentType = "text"
    chapter_path: tuple[str, ...] = ()
    page: int | None = None
    object_ref: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ChunkConfig:
    parent_tokens: int = 2048
    child_tokens: int = 512
    overlap_ratio: float = 0.125
    semantic_merge_threshold: float = 0.55

    def __post_init__(self):
        if self.parent_tokens <= 0 or self.child_tokens <= 0:
            raise ValueError("父块和子块长度必须大于 0")
        if not 0.10 <= self.overlap_ratio <= 0.15:
            raise ValueError("文本子块重叠比例必须在 10%–15% 之间")
        if not 0 <= self.semantic_merge_threshold <= 1:
            raise ValueError("语义合并阈值必须在 0 到 1 之间")


Similarity = Callable[[str, str], float]
_TOKEN_SPAN = re.compile(r"[\u3400-\u9fff]|[^\W_]+(?:[’'-][^\W_]+)*|[^\s]", re.UNICODE)
_SENTENCE_BREAK = re.compile(r"(?<=[。！？!?；;])\s*|\n+")


def approximate_tokens(text: str) -> int:
    """Conservative multilingual token estimate used until model tokenization is available."""
    return len(_TOKEN_SPAN.findall(text))


def _stable_id(*parts: str) -> str:
    raw = "\x1f".join(parts).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def _split_oversized(text: str, max_tokens: int) -> list[str]:
    spans = list(_TOKEN_SPAN.finditer(text))
    if len(spans) <= max_tokens:
        return [text.strip()] if text.strip() else []
    result = []
    for start in range(0, len(spans), max_tokens):
        end = min(start + max_tokens, len(spans))
        left = spans[start].start()
        right = spans[end - 1].end()
        part = text[left:right].strip()
        if part:
            result.append(part)
    return result


def _text_units(text: str, max_tokens: int) -> list[str]:
    units = [part.strip() for part in _SENTENCE_BREAK.split(text) if part.strip()]
    if not units:
        units = [text.strip()] if text.strip() else []
    expanded: list[str] = []
    for unit in units:
        expanded.extend(_split_oversized(unit, max_tokens))
    return expanded


def _tail_tokens(text: str, count: int) -> str:
    spans = list(_TOKEN_SPAN.finditer(text))
    if not spans or count <= 0:
        return ""
    return text[spans[max(0, len(spans) - count)].start():].strip()


def _same_structure(left: StructureBlock, right: StructureBlock) -> bool:
    return left.content_type == right.content_type == "text" and left.chapter_path == right.chapter_path


def _unique_blocks(blocks: Sequence[StructureBlock]) -> tuple[StructureBlock, ...]:
    seen: set[str] = set()
    unique = []
    for block in blocks:
        if block.block_id not in seen:
            seen.add(block.block_id)
            unique.append(block)
    return tuple(unique)


def _semantic_groups(blocks: Sequence[StructureBlock], similarity: Similarity | None,
                     threshold: float) -> list[list[StructureBlock]]:
    groups: list[list[StructureBlock]] = []
    current: list[StructureBlock] = []
    for block in blocks:
        if block.content_type != "text":
            if current:
                groups.append(current)
                current = []
            groups.append([block])
            continue
        if not current:
            current = [block]
            continue
        previous = current[-1]
        joins = _same_structure(previous, block)
        if joins and similarity is not None:
            joins = similarity(previous.text, block.text) >= threshold
        if joins:
            current.append(block)
        else:
            groups.append(current)
            current = [block]
    if current:
        groups.append(current)
    return groups


def _split_text_group(group: Sequence[StructureBlock], max_tokens: int) -> list[list[tuple[str, StructureBlock]]]:
    """Keep semantic groups together while enforcing a hard parent-size ceiling."""
    result: list[list[tuple[str, StructureBlock]]] = []
    current: list[tuple[str, StructureBlock]] = []
    current_tokens = 0
    for block in group:
        pieces = _split_oversized(block.text, max_tokens)
        for piece in pieces:
            size = approximate_tokens(piece)
            if current and current_tokens + size > max_tokens:
                result.append(current)
                current = []
                current_tokens = 0
            current.append((piece, block))
            current_tokens += size
    if current:
        result.append(current)
    return result


def _make_child_texts(items: Sequence[tuple[str, StructureBlock]], child_tokens: int,
                      overlap_ratio: float) -> list[tuple[str, tuple[str, ...], tuple[int, ...]]]:
    overlap_tokens = max(1, round(child_tokens * overlap_ratio))
    content_budget = child_tokens - overlap_tokens
    units: list[tuple[str, StructureBlock]] = []
    for text, block in items:
        units.extend((unit, block) for unit in _text_units(text, content_budget))

    base_chunks: list[list[tuple[str, StructureBlock]]] = []
    current: list[tuple[str, StructureBlock]] = []
    current_tokens = 0
    for unit, block in units:
        size = approximate_tokens(unit)
        if current and current_tokens + size > content_budget:
            base_chunks.append(current)
            current = []
            current_tokens = 0
        current.append((unit, block))
        current_tokens += size
    if current:
        base_chunks.append(current)

    output = []
    previous_text = ""
    previous_blocks: tuple[StructureBlock, ...] = ()
    for index, chunk in enumerate(base_chunks):
        text = "\n".join(part for part, _ in chunk).strip()
        used_blocks = _unique_blocks([block for _, block in chunk])
        carry = _tail_tokens(previous_text, overlap_tokens) if index else ""
        if carry:
            text = f"{carry}\n{text}".strip()
            used_blocks = _unique_blocks((*previous_blocks, *used_blocks))
        output.append((text, tuple(b.block_id for b in used_blocks),
                       tuple(sorted({b.page for b in used_blocks if b.page is not None}))))
        previous_text = "\n".join(part for part, _ in chunk).strip()
        previous_blocks = tuple(b for _, b in chunk)
    # A child may start in the middle of a sentence because the PDF text layer
    # or parent split occurs there. Send the next overlap units forward as well
    # so a hit contains the complete sentence/condition instead of a tail-only
    # fragment. This remains bounded by child_tokens and uses the same source
    # metadata as the child itself.
    if len(output) > 1:
        forward_source = _text_units(
            "\n".join(part for part, _ in base_chunks[1]), content_budget)
        available_tokens = child_tokens - approximate_tokens(output[0][0])
        forward: list[str] = []
        forward_tokens = 0
        for unit in forward_source:
            size = approximate_tokens(unit)
            if forward_tokens + size > min(overlap_tokens, available_tokens):
                break
            forward.append(unit)
            forward_tokens += size
        if forward:
            text, source_ids, pages = output[0]
            output[0] = (f"{text}\n{'\n'.join(forward)}".strip(), source_ids, pages)
    return output


def chunk_document(document_id: str, blocks: Sequence[StructureBlock], *,
                   config: ChunkConfig = ChunkConfig(), similarity: Similarity | None = None,
                   document_metadata: dict | None = None) -> list[dict]:
    """Return parent and child records with source and chapter-path metadata.

    Tables and images are each emitted as their own parent/child pair and are
    never merged with nearby prose.  Image text should contain OCR/caption text;
    ``object_ref`` retains the image asset location separately.
    """
    valid_blocks = []
    for block in blocks:
        if block.content_type not in ("text", "table", "image"):
            raise ValueError(f"不支持的内容类型：{block.content_type}")
        if block.text.strip() or (block.content_type == "image" and block.object_ref):
            valid_blocks.append(block)

    result: list[dict] = []
    extra = document_metadata or {}
    for group_index, group in enumerate(_semantic_groups(valid_blocks, similarity,
                                                          config.semantic_merge_threshold)):
        content_type = group[0].content_type
        chapter_path = list(group[0].chapter_path)
        if content_type != "text":
            parent_groups = [[(group[0].text.strip(), group[0])]]
        else:
            parent_groups = _split_text_group(group, config.parent_tokens)

        for parent_index, parent_items in enumerate(parent_groups):
            parent_text = "\n".join(text for text, _ in parent_items).strip()
            parent_blocks = _unique_blocks([block for _, block in parent_items])
            parent_id = _stable_id(document_id, str(group_index), str(parent_index),
                                   *(block.block_id for block in parent_blocks))
            pages = sorted({block.page for block in parent_blocks if block.page is not None})
            common = {
                "document_id": document_id,
                "chapter_path": chapter_path,
                "chapter_path_text": " / ".join(chapter_path),
                "content_type": content_type,
                "source_block_ids": [block.block_id for block in parent_blocks],
                "pages": pages,
                "object_refs": [block.object_ref for block in parent_blocks if block.object_ref],
                "document_metadata": dict(extra),
            }
            result.append({"id": parent_id, "parent_id": "", "level": "parent",
                           "content": parent_text, "overlap_tokens": 0, **common})

            if content_type != "text":
                child_items = [(parent_text, tuple(b.block_id for b in parent_blocks), tuple(pages))]
            else:
                child_items = _make_child_texts(parent_items, config.child_tokens, config.overlap_ratio)
            for child_index, (child_text, source_ids, child_pages) in enumerate(child_items):
                child_id = _stable_id(parent_id, str(child_index), child_text)
                result.append({"id": child_id, "parent_id": parent_id, "level": "child",
                               "content": child_text,
                               "overlap_tokens": 0 if child_index == 0 or content_type != "text"
                               else max(1, round(config.child_tokens * config.overlap_ratio)),
                               "source_block_ids": list(source_ids), "pages": list(child_pages),
                               "document_id": document_id, "chapter_path": chapter_path,
                               "chapter_path_text": " / ".join(chapter_path),
                               "content_type": content_type,
                               "object_refs": [block.object_ref for block in parent_blocks if block.object_ref],
                               "document_metadata": dict(extra)})
    return result
