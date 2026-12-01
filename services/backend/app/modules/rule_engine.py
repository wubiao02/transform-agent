"""Deterministic rule engine (phase 1: detection only).

Every translated block is checked locally against its own source. The engine
never rewrites text, never calls a model and never blocks rendering: findings
are recorded for later disposal and human review.

Rule tiers:
- 词/短语: numbers/units, placeholders, glossary terms, negation, condition, numbering
- 单元: empty, truncation, source residue, language mix, length anomaly
- 页面: out-of-bounds blocks, footer text, OCR-only text left untranslated, empty blocks
"""
from __future__ import annotations

import re
from collections import Counter

from .quality import check as deterministic_check

WORD = "词"
UNIT = "单元"
PAGE = "页面"

NEGATION_PATTERNS = (
    r"禁止|严禁|切勿|请勿|不得|不可|不能|不应|不要|无需|无须|没有|无法|未|没|勿|否",
    r"\b(?:not|no|never|without|cannot|can't|don't|doesn't|isn't|aren't|won't|shouldn't|mustn't)\b",
    r"(?<![\u0600-\u06ff])(?:لا|لم|لن|غير|دون|ليس|عدم|بدون|ممنوع|يحظر|يمنع)(?![\u0600-\u06ff])",
    r"\b(?:no|nunca|sin|jamás)\b",
    r"\b(?:não|nunca|sem)\b",
    r"\b(?:ne|pas|jamais|sans)\b",
    r"\b(?:nicht|kein\w*|nie|ohne)\b",
    r"\b(?:не|нет|без|никогда)\b",
)

CONDITION_PATTERNS = (
    r"如果|若|一旦|除非|只有|当.{0,12}?时|在.{0,12}?时",
    r"\b(?:if|when|whenever|unless|in case|only if|once)\b",
    r"(?<![\u0600-\u06ff])(?:إذا|عندما|إلا|عند|في حال)(?![\u0600-\u06ff])",
    r"\b(?:si|cuando|a menos que)\b",
    r"\b(?:se|quando|a menos que)\b",
    r"\b(?:si|quand|à moins que)\b",
    r"\b(?:wenn|falls|sobald)\b",
    r"\b(?:если|когда|пока)\b",
)

LIST_MARKER = re.compile(r"(?m)^\s*(?:\d+[.)、]|[①-⑩]|[•·▪◦*-])\s+\S")
CJK = re.compile(r"[\u4e00-\u9fff]")
ARABIC = re.compile(r"[\u0600-\u06ff\ufb50-\ufdff\ufe70-\ufefe]")
CYRILLIC = re.compile(r"[\u0400-\u04ff]")
LATIN = re.compile(r"[A-Za-z]")
TERMINAL = "。．.!！?？"
TRAILING_CONNECTORS = (",", "，", "、", ";", "；", " and", " or", " und", " et", " y", " و", " и")

SCRIPT_BY_LANGUAGE = {"ar": ARABIC, "ru": CYRILLIC, "zh": CJK, "ja": CJK, "ko": CJK}

WARNING_TYPES = (
    ("数字", "数字单位"),
    ("占位符", "标记"),
    ("术语", "术语"),
    ("禁用译法", "术语"),
    ("为空", "空译"),
)


def _count(patterns, text):
    return sum(len(re.findall(pattern, text, re.I)) for pattern in patterns)


def _letters(text):
    return {"cjk": len(CJK.findall(text)), "arabic": len(ARABIC.findall(text)),
            "cyrillic": len(CYRILLIC.findall(text)), "latin": len(LATIN.findall(text))}


def _finding(page, segment, tier, kind, title, explanation, source, machine, severity="待复核"):
    return {"id": f"{tier}-{page}-{segment}-{kind}", "page": page, "segment": segment,
            "tier": tier, "type": kind, "severity": severity, "title": title,
            "explanation": explanation, "source": source, "machine": machine,
            "status": "pending", "human": ""}


def _dedupe(findings):
    seen, result = set(), []
    for finding in findings:
        key = (finding["page"], finding["segment"], finding["type"], finding["title"])
        if key not in seen:
            seen.add(key)
            result.append(finding)
    return result


def _warning_finding(page, segment, warning, source, text):
    kind = next((value for marker, value in WARNING_TYPES if marker in warning), "标记")
    tier = UNIT if kind == "空译" else WORD
    return _finding(page, segment, tier, kind, warning, "确定性规则检查，请结合原文复核。",
                    source, text)


def check_block(source, text, *, terms=None, source_language="auto", target_language="",
                page=0, segment=0):
    """Run every block-level rule. Returns findings; the text is never modified."""
    source, text = source or "", text or ""
    findings = [_warning_finding(page, segment, warning, source, text)
                for warning in deterministic_check(source, text, terms or [])]
    if not text.strip() or not source.strip():
        return _dedupe(findings)

    source_negation, target_negation = _count(NEGATION_PATTERNS, source), _count(NEGATION_PATTERNS, text)
    if source_negation and not target_negation:
        findings.append(_finding(page, segment, WORD, "否定", "否定词缺失",
                                 "原文含否定表达，译文未检出对应否定词，可能改变指令含义。", source, text))
    elif target_negation and not source_negation:
        findings.append(_finding(page, segment, WORD, "否定", "译文新增否定",
                                 "原文没有否定表达，译文出现否定词，可能改变指令含义。", source, text))

    source_condition, target_condition = _count(CONDITION_PATTERNS, source), _count(CONDITION_PATTERNS, text)
    if source_condition and not target_condition:
        findings.append(_finding(page, segment, WORD, "条件", "条件表达缺失",
                                 "原文含条件表达（如果/当…时/除非等），译文未检出条件连接词。", source, text))

    source_markers = len(LIST_MARKER.findall(source))
    target_markers = len(LIST_MARKER.findall(text))
    if source_markers and source_markers != target_markers:
        findings.append(_finding(page, segment, WORD, "编号", "列表编号数量不一致",
                                 f"原文列表标记 {source_markers} 个，译文 {target_markers} 个。", source, text))

    if _unbalanced(text):
        findings.append(_finding(page, segment, UNIT, "截断", "括号或引号不配对",
                                 "译文括号/引号未成对，可能被截断。", source, text))
    elif source.rstrip()[-1:] in TERMINAL and text.rstrip()[-1:] not in TERMINAL:
        findings.append(_finding(page, segment, UNIT, "截断", "句末标点缺失",
                                 "原文以句末标点结束，译文没有句末标点，可能被截断。", source, text))
    elif any(text.rstrip().endswith(connector) for connector in TRAILING_CONNECTORS):
        findings.append(_finding(page, segment, UNIT, "截断", "译文以连接词或逗号结尾",
                                 "译文结尾是逗号或连接词，后续内容可能缺失。", source, text))

    letters = _letters(text)
    total = sum(letters.values())
    residue = False
    if target_language not in ("zh", "ja", "ko") and total:
        if letters["cjk"] >= 6 and letters["cjk"] / total >= 0.2:
            residue = True
            findings.append(_finding(page, segment, UNIT, "原文残留", "译文含大段中文原文",
                                     f"中文占比 {round(100 * letters['cjk'] / total)}%，疑似原文未翻译。",
                                     source, text))
    if not residue and total >= 20:
        expected = SCRIPT_BY_LANGUAGE.get(target_language, LATIN)
        ratio = len(expected.findall(text)) / total
        if ratio < 0.6:
            findings.append(_finding(page, segment, UNIT, "语言混入", "译文语言与目标语言不符",
                                     f"目标语言字符占比 {round(100 * ratio)}%，疑似混入其他语言。",
                                     source, text))

    if len(source) >= 8:
        ratio = len(text) / len(source)
        lower, upper = _length_bounds(source, source_language, target_language)
        if ratio < lower or ratio > upper:
            findings.append(_finding(page, segment, UNIT, "长度异常", "译文长度异常",
                                     f"译文/原文长度比 {ratio:.2f}，可能漏译或扩写。", source, text))

    return _dedupe(findings)


def check_page(record, *, page=None):
    """Run page-level rules over one page record. Never modifies the record."""
    page = page or record.get("page") or 0
    blocks = record.get("blocks") or []
    heights = [block.get("page_height") or 0 for block in blocks]
    height = max(heights) if heights else 0
    findings = []
    for index, block in enumerate(blocks):
        source, text = block.get("source") or "", block.get("text") or ""
        bbox = block.get("bbox") or []
        if len(bbox) == 4 and height and (bbox[1] < -1 or bbox[3] > height + 1):
            findings.append(_finding(page, index, PAGE, "版式", "文本块超出页面边界",
                                     "文本块坐标超出页面范围，译文可能不可见。", source, text, severity="一般"))
        if (height and len(bbox) == 4 and bbox[1] >= height * 0.9 and len(source.strip()) >= 12
                and text.strip() and text.strip() != source.strip()):
            findings.append(_finding(page, index, PAGE, "页脚", "页脚区域文本被翻译",
                                     "页面底部 90% 以下的文本被当作正文翻译，可能是页脚/页码。",
                                     source, text, severity="一般"))
        ocr_only = block.get("ocr_only") or any(
            origin.get("ocr_only") for origin in block.get("original_blocks") or [])
        textual = bool(CJK.search(source)) or len(source.strip()) >= 6
        if ocr_only and textual and text.strip() and text.strip() == source.strip():
            findings.append(_finding(page, index, PAGE, "图片文字", "图内文字未替换",
                                     "OCR 识别的图内文字未翻译，成品仍显示原文。", source, text))
        if not text.strip() and source.strip():
            findings.append(_finding(page, index, PAGE, "缺译", "文本块没有译文",
                                     "该文本块没有可用译文，渲染将保留原文。", source, text))

    source_blocks = [block for block in blocks if (block.get("source") or "").strip()]
    translated = [block for block in source_blocks if (block.get("text") or "").strip()]
    if len(source_blocks) >= 4 and len(translated) < len(source_blocks) * 0.9:
        findings.append(_finding(page, 0, PAGE, "覆盖", "页面译文覆盖不足",
                                 f"{len(translated)}/{len(source_blocks)} 个文本块有译文，可能有漏译。",
                                 "", "", severity="一般"))

    gap = _column_gap(blocks)
    if gap is not None and gap < 4:
        findings.append(_finding(page, 0, PAGE, "版式", "双栏间距过小",
                                 f"左右两栏文字间距约 {gap:.1f}pt，译文可能贴在一起。",
                                 "", "", severity="一般"))
    return _dedupe(findings)


def _column_gap(blocks):
    """Return the gap between two column clusters, or None when not two-column."""
    boxes = [block["bbox"] for block in blocks if len(block.get("bbox") or []) == 4]
    if len(boxes) < 4:
        return None
    centers = [(x0 + x1) / 2 for x0, _, x1, _ in boxes]
    middle = (min(centers) + max(centers)) / 2
    left = [box for box in boxes if (box[0] + box[2]) / 2 < middle]
    right = [box for box in boxes if (box[0] + box[2]) / 2 >= middle]
    if len(left) < 2 or len(right) < 2:
        return None
    left_edge, right_edge = max(box[2] for box in left), min(box[0] for box in right)
    if left_edge >= right_edge:
        return None
    return right_edge - left_edge


def _unbalanced(text):
    pairs = {"(": ")", "[": "]", "{": "}", "（": "）", "【": "】", "《": "》"}
    for opening, closing in pairs.items():
        if Counter(text)[opening] != Counter(text)[closing]:
            return True
    if text.count('"') % 2:
        return True
    return text.count("“") != text.count("”")


LATIN_TARGETS = ("en", "es", "pt", "fr", "de", "it", "nl", "sv", "no", "da", "pl", "cs",
                 "sk", "sl", "hu", "hr", "sr", "tr", "id", "ms", "vi")


def _length_bounds(source, source_language, target_language):
    """Chinese characters carry more meaning per character than Latin letters."""
    source_is_cjk = source_language in ("zh", "ja", "ko") or bool(CJK.search(source))
    if source_is_cjk and target_language in LATIN_TARGETS:
        return 0.4, 8.0
    if source_is_cjk and target_language in ("ar", "he", "fa", "ur"):
        return 0.2, 6.5
    if target_language in ("zh", "ja", "ko") and not source_is_cjk:
        return 0.15, 2.5
    return 0.3, 3.0
