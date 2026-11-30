"""Reference-translation alignment and similarity scoring.

Pure functions only: no database, network or model calls, so the behavior is
deterministic and can be unit-tested independently from the task pipeline.

The document is aligned in two steps. Pages are first paired as sequences, so a
reference PDF with a different pagination (extra cover/TOC pages, shifted
content) still matches the right page; page numbers are only used for locating
the finding. All paragraphs are then flattened and aligned as one sequence, so a
paragraph that spills from one reference page onto the next still finds its
counterpart, while a page window keeps the search local. Gaps mark split,
merged, missing and extra paragraphs.
"""
import re
import unicodedata
from collections import Counter

# Segments are paired in reading order even when their wording differs, because
# two valid translations of the same sentence may share few character trigrams
# ("Tap this key" vs "Press the button"). A pair still needs some surface
# overlap; otherwise the paragraph stays unmatched instead of being forced onto
# an unrelated neighbour. The document-level alignment keeps the order and page
# window, so unrelated blocks on distant pages cannot pair either.
MATCH_THRESHOLD = 0.01
GAP_PENALTY = 0.2

# Page-level alignment tolerates a shifted or re-paginated reference. A page
# pair must reach PAGE_MATCH_THRESHOLD; extra pages become gaps. The page
# penalty is lower than a segment penalty because whole pages are skipped
# routinely (covers, blank pages, different section breaks).
PAGE_MATCH_THRESHOLD = 0.1
PAGE_GAP_PENALTY = 0.1

# A machine page may only pair with the mapped reference page and its immediate
# neighbours. Reference pagination differs from the source, so content frequently
# spills into the next page, but it never jumps far ahead.
DOCUMENT_PAGE_WINDOW = 1

# Review candidates, not verdicts: a different but correct translation also
# differs from the reference, so every finding stays "待复核" until a reviewer
# confirms it. Length anomalies are only suspicious when comparing two
# translations into the same target language.
REFERENCE_DIFF_THRESHOLD = 0.6
SHORT_TRANSLATION_RATIO = 0.5
LONG_TRANSLATION_RATIO = 2.0
MAX_REFERENCE_ISSUES = 200
EXCERPT_LIMIT = 1000
ISSUE_RANK = {"可能漏译": 0, "可能多译": 1, "未对齐": 2, "参考差异": 3}

# Objective defects can be deducted without waiting for a reviewer. Numeric
# findings stay candidates: the repair pipeline already tried to fix them, and
# an unresolved one is suspicious rather than proven wrong.
AUTO_CONFIRM_TYPES = {"译文", "标记"}
# Severity 1/2/3 -> points and per-category caps. A segment is counted once at
# its highest severity, so one paragraph cannot be deducted several times.
SEVERITY_BY_TYPE = {"译文": 1, "语义差异": 1, "数字单位": 1, "数字表达": 1, "标记": 1,
                    "术语": 2, "可能漏译": 2, "可能多译": 2, "未对齐": 2, "参考差异": 3}
SEVERITY_LABELS = {1: "S1", 2: "S2", 3: "S3"}

_PUNCTUATION = re.compile(r"[^\w\s]")
_SPACE = re.compile(r"\s+")
# Older rule findings only encode their block index in the id.
_LEGACY_SEGMENT = re.compile(r"(?:quality|output)-(\d+)-(\d+)(?:-\d+)?$")


def normalize(text: str) -> str:
    """Fold width, case, punctuation and whitespace differences before matching."""
    value = unicodedata.normalize("NFKC", text or "")
    value = _PUNCTUATION.sub(" ", value)
    return _SPACE.sub(" ", value).strip().casefold()


def char_length(text: str) -> int:
    """Character weight for character-based accuracy, ignoring whitespace."""
    return len("".join((text or "").split()))


def _grams(value: str) -> Counter:
    if not value:
        return Counter()
    size = 3
    if len(value) <= size:
        return Counter((value,))
    return Counter(value[index:index + size] for index in range(len(value) - size + 1))


def _dice(first: Counter, second: Counter) -> float:
    total = sum(first.values()) + sum(second.values())
    if not total:
        return 0.0
    return 2 * sum((first & second).values()) / total


def similarity(machine: str, reference: str) -> float:
    """Character 3-gram Dice score in 0..1; a surface signal, not semantic proof."""
    return _dice(_grams(normalize(machine)), _grams(normalize(reference)))


def align_blocks(machine_blocks: list[str], reference_blocks: list[str]) -> list[dict]:
    """Align one page with dynamic programming, preserving reading order.

    Returns every machine/reference segment exactly once, in page order:
    ``{"machine_index": int|None, "reference_index": int|None, "similarity": float}``.
    A ``None`` index marks a segment with no counterpart on that side.
    """
    machine_values = [normalize(block) for block in machine_blocks]
    reference_values = [normalize(block) for block in reference_blocks]
    machine_grams = [_grams(value) for value in machine_values]
    reference_grams = [_grams(value) for value in reference_values]
    rows, columns = len(machine_values), len(reference_values)
    scores = [[0.0] * (columns + 1) for _ in range(rows + 1)]
    moves = [[None] * (columns + 1) for _ in range(rows + 1)]
    for row in range(1, rows + 1):
        scores[row][0] = scores[row - 1][0] - GAP_PENALTY
        moves[row][0] = "machine"
    for column in range(1, columns + 1):
        scores[0][column] = scores[0][column - 1] - GAP_PENALTY
        moves[0][column] = "reference"
    for row in range(1, rows + 1):
        for column in range(1, columns + 1):
            pair_similarity = _dice(machine_grams[row - 1], reference_grams[column - 1])
            pair = (scores[row - 1][column - 1] + pair_similarity - MATCH_THRESHOLD
                    if pair_similarity >= MATCH_THRESHOLD else float("-inf"))
            best, move = pair, "pair"
            skip_machine = scores[row - 1][column] - GAP_PENALTY
            if skip_machine > best:
                best, move = skip_machine, "machine"
            skip_reference = scores[row][column - 1] - GAP_PENALTY
            if skip_reference > best:
                best, move = skip_reference, "reference"
            scores[row][column], moves[row][column] = best, move
    pairs = []
    row, column = rows, columns
    while row or column:
        move = moves[row][column]
        if move == "pair":
            pairs.append({"machine_index": row - 1, "reference_index": column - 1,
                          "similarity": round(_dice(machine_grams[row - 1], reference_grams[column - 1]), 4)})
            row, column = row - 1, column - 1
        elif move == "machine":
            pairs.append({"machine_index": row - 1, "reference_index": None, "similarity": 0.0})
            row -= 1
        else:
            pairs.append({"machine_index": None, "reference_index": column - 1, "similarity": 0.0})
            column -= 1
    pairs.reverse()
    return pairs


def align_pages(machine_pages: list[list[str]], reference_pages: list[list[str]]) -> list[dict]:
    """Align page sequences by whole-page similarity before segment alignment.

    Returns every page in reading order:
    ``{"machine_index": int|None, "reference_index": int|None, "similarity": float}``.
    A ``None`` index marks a page without a counterpart (cover, blank page or a
    pagination shift). Content is joined per page only for this mapping step;
    the actual comparison still happens paragraph by paragraph.
    """
    machine_grams = [_grams(normalize("\n".join(page))) for page in machine_pages]
    reference_grams = [_grams(normalize("\n".join(page))) for page in reference_pages]
    rows, columns = len(machine_grams), len(reference_grams)
    page_similarity = [[_dice(machine_grams[row], reference_grams[column])
                        for column in range(columns)] for row in range(rows)]
    scores = [[0.0] * (columns + 1) for _ in range(rows + 1)]
    moves = [[None] * (columns + 1) for _ in range(rows + 1)]
    for row in range(1, rows + 1):
        scores[row][0] = scores[row - 1][0] - PAGE_GAP_PENALTY
        moves[row][0] = "machine"
    for column in range(1, columns + 1):
        scores[0][column] = scores[0][column - 1] - PAGE_GAP_PENALTY
        moves[0][column] = "reference"
    for row in range(1, rows + 1):
        for column in range(1, columns + 1):
            value = page_similarity[row - 1][column - 1]
            pair = (scores[row - 1][column - 1] + value - PAGE_MATCH_THRESHOLD
                    if value >= PAGE_MATCH_THRESHOLD else float("-inf"))
            best, move = pair, "pair"
            skip_machine = scores[row - 1][column] - PAGE_GAP_PENALTY
            if skip_machine > best:
                best, move = skip_machine, "machine"
            skip_reference = scores[row][column - 1] - PAGE_GAP_PENALTY
            if skip_reference > best:
                best, move = skip_reference, "reference"
            scores[row][column], moves[row][column] = best, move
    pairs = []
    row, column = rows, columns
    while row or column:
        move = moves[row][column]
        if move == "pair":
            pairs.append({"machine_index": row - 1, "reference_index": column - 1,
                          "similarity": round(page_similarity[row - 1][column - 1], 4)})
            row, column = row - 1, column - 1
        elif move == "machine":
            pairs.append({"machine_index": row - 1, "reference_index": None, "similarity": 0.0})
            row -= 1
        else:
            pairs.append({"machine_index": None, "reference_index": column - 1, "similarity": 0.0})
            column -= 1
    pairs.reverse()
    return pairs


def align_document(machine_texts: list[str], reference_texts: list[str],
                   machine_page_of: list[int], reference_page_of: list[int],
                   page_map: dict[int, int], page_window: int = DOCUMENT_PAGE_WINDOW) -> list[dict]:
    """Align flattened block sequences across page boundaries.

    ``align_pages`` only chooses which pages correspond; reference pagination
    still differs inside a page, so a paragraph can start on one reference page
    and continue on the next. This DP runs over all blocks while restricting a
    machine block to reference pages within ``page_window`` of its mapped page.
    The restriction keeps the alignment local without forcing page boundaries
    onto paragraphs.

    Returns ``{"machine_index", "reference_index", "similarity"}`` in reading
    order, with ``None`` for an unmatched side.
    """
    reference_first = {}
    reference_last = {}
    for index, page in enumerate(reference_page_of):
        reference_first.setdefault(page, index + 1)
        reference_last[page] = index + 1
    highest_page = max(reference_page_of, default=-1)
    machine_grams = [_grams(normalize(text)) for text in machine_texts]
    reference_grams = [_grams(normalize(text)) for text in reference_texts]
    rows, columns = len(machine_grams), len(reference_grams)
    moves = [bytearray(columns + 1) for _ in range(rows + 1)]
    previous = [0.0] * (columns + 1)
    for column in range(1, columns + 1):
        previous[column] = previous[column - 1] - GAP_PENALTY
        moves[0][column] = 3
    for row in range(1, rows + 1):
        expected = page_map.get(machine_page_of[row - 1])
        if expected is None:
            low, high = 1, 0
        else:
            low = reference_first.get(max(0, expected - page_window), 1)
            high = reference_last.get(min(highest_page, expected + page_window), 0)
        current = [0.0] * (columns + 1)
        current[0] = previous[0] - GAP_PENALTY
        moves[row][0] = 2
        row_grams = machine_grams[row - 1]
        for column in range(1, columns + 1):
            pair = float("-inf")
            if low <= column <= high:
                value = _dice(row_grams, reference_grams[column - 1])
                if value >= MATCH_THRESHOLD:
                    pair = previous[column - 1] + value - MATCH_THRESHOLD
            best, move = pair, 1
            skip_machine = previous[column] - GAP_PENALTY
            if skip_machine > best:
                best, move = skip_machine, 2
            skip_reference = current[column - 1] - GAP_PENALTY
            if skip_reference > best:
                best, move = skip_reference, 3
            current[column] = best
            moves[row][column] = move
        previous = current
    pairs = []
    row, column = rows, columns
    while row or column:
        move = moves[row][column]
        if move == 1:
            pairs.append({"machine_index": row - 1, "reference_index": column - 1,
                          "similarity": round(_dice(machine_grams[row - 1], reference_grams[column - 1]), 4)})
            row, column = row - 1, column - 1
        elif move == 2:
            pairs.append({"machine_index": row - 1, "reference_index": None, "similarity": 0.0})
            row -= 1
        elif move == 3:
            pairs.append({"machine_index": None, "reference_index": column - 1, "similarity": 0.0})
            column -= 1
        else:
            break
    pairs.reverse()
    return pairs


def _excerpt(value: str) -> str:
    return (value or "")[:EXCERPT_LIMIT]


def _candidate(page, identifier, slug, kind, title, explanation, source, machine, human,
               segment=None, reference_page=None):
    return {"id": f"ref-{page}-{identifier}-{slug}", "page": page, "type": kind,
            "severity": "待复核", "title": title, "explanation": explanation,
            "source": _excerpt(source), "machine": _excerpt(machine), "human": _excerpt(human),
            "segment": segment, "reference_page": reference_page,
            "machine_chars": char_length(machine), "human_chars": char_length(human)}


def _issue_for_pair(page, reference_page, identifier, block, reference, pair_similarity,
                    segment=None):
    if reference is None:
        return _candidate(
            page, identifier, "extra", "未对齐",
            "机器译文有段落未出现在参考译文中",
            "可能是多译或重复，也可能只是段落拆分方式不同，请人工复核。",
            block["source"], block["text"], "", segment=segment, reference_page=reference_page)
    if block is None:
        return _candidate(
            page, identifier, "missing", "未对齐",
            "参考译文有段落未出现在机器译文中",
            "可能是漏译，也可能只是段落拆分方式不同，请人工复核。",
            "", "", reference["source"], reference_page=reference_page)
    machine_length = len(normalize(block["text"]))
    reference_length = len(normalize(reference["source"]))
    if reference_length and machine_length < reference_length * SHORT_TRANSLATION_RATIO:
        slug, kind, title, explanation = (
            "short", "可能漏译", "机器译文明显短于参考译文",
            "长度比低于 0.5，可能漏译或删减；请对照原文与参考译文复核。")
    elif reference_length and machine_length > reference_length * LONG_TRANSLATION_RATIO:
        slug, kind, title, explanation = (
            "long", "可能多译", "机器译文明显长于参考译文",
            "长度比高于 2.0，可能增译或重复；请对照原文与参考译文复核。")
    elif pair_similarity < REFERENCE_DIFF_THRESHOLD:
        slug, kind, title, explanation = (
            "diff", "参考差异", "与人工参考表述差异较大",
            "字符相似度低于 60%；两种译法都可能正确，请人工判断语义是否一致。")
    else:
        return None
    return _candidate(page, identifier, slug, kind, title, explanation,
                      block["source"], block["text"], reference["source"],
                      segment=segment, reference_page=reference_page)


def reference_issues(page: int, machine_blocks: list[dict], reference_blocks: list[dict],
                     pairs: list[dict], reference_page: int | None = None) -> list[dict]:
    """Turn one page's alignment into review candidates.

    ``source``/``machine`` come from the translated block; ``human`` is the
    matching reference text. Alignment and length anomalies are hints only, so
    none of these records is counted as an error before human confirmation.
    """
    issues = []
    for pair in pairs:
        machine_index, reference_index = pair["machine_index"], pair["reference_index"]
        block = machine_blocks[machine_index] if machine_index is not None else None
        reference = reference_blocks[reference_index] if reference_index is not None else None
        identifier = f"m{machine_index}" if machine_index is not None else f"r{reference_index}"
        issue = _issue_for_pair(page, reference_page, identifier, block, reference,
                                pair["similarity"], segment=machine_index)
        if issue:
            issues.append(issue)
    return issues


def document_issues(machine_entries: list[dict], reference_entries: list[dict],
                    pairs: list[dict], reference_scope: set[int] | None = None) -> list[dict]:
    """Generate candidates from a whole-document alignment.

    Entries are ``{"page": int, "block": dict, "block_index": int}``. A
    reference-only paragraph has no machine page, so it is attached to the page
    of the nearest translated paragraph for locating it in the document.

    ``reference_scope`` limits reference-only findings to the given 0-based
    reference pages. Pages outside the scope are extra material (cover, TOC,
    appendix) rather than machine omissions; flagging them would flood the
    review list and keep the accuracy permanently provisional.
    """
    issues = []
    upcoming = None
    next_page = [None] * len(pairs)
    for index in range(len(pairs) - 1, -1, -1):
        machine_index = pairs[index]["machine_index"]
        if machine_index is not None:
            upcoming = machine_entries[machine_index]["page"]
        next_page[index] = upcoming
    last_page = None
    for position, pair in enumerate(pairs):
        machine_index, reference_index = pair["machine_index"], pair["reference_index"]
        machine = machine_entries[machine_index] if machine_index is not None else None
        reference = reference_entries[reference_index] if reference_index is not None else None
        if (reference_scope is not None and machine is None and reference is not None
                and reference["page"] - 1 not in reference_scope):
            continue
        page = (machine["page"] if machine else
                last_page or next_page[position] or (reference["page"] if reference else 1))
        identifier = f"m{machine_index}" if machine else f"r{reference_index}"
        issue = _issue_for_pair(
            page, reference["page"] if reference else None, identifier,
            machine["block"] if machine else None, reference["block"] if reference else None,
            pair["similarity"], segment=machine["block_index"] if machine else None)
        if issue:
            issues.append(issue)
        if machine:
            last_page = machine["page"]
    return issues


def summarize_alignment(pairs: list[dict]) -> dict:
    """Aggregate alignment coverage and the mean surface similarity (percent)."""
    matched = [pair for pair in pairs if pair["machine_index"] is not None and pair["reference_index"] is not None]
    machine_segments = sum(1 for pair in pairs if pair["machine_index"] is not None)
    reference_segments = sum(1 for pair in pairs if pair["reference_index"] is not None)
    unmatched_machine = machine_segments - len(matched)
    unmatched_reference = reference_segments - len(matched)
    mean = (round(100 * sum(pair["similarity"] for pair in matched) / len(matched), 1)
            if matched else 0.0)
    return {
        "machine_segments": machine_segments,
        "reference_segments": reference_segments,
        "matched": len(matched),
        "unmatched_machine": unmatched_machine,
        "unmatched_reference": unmatched_reference,
        "coverage": round(100 * len(matched) / machine_segments, 1) if machine_segments else 0.0,
        "similarity": mean,
    }


def _issue_segment(issue):
    segment = issue.get("segment")
    if segment is not None:
        return segment
    match = _LEGACY_SEGMENT.match(issue.get("id", ""))
    return int(match[2]) if match else None


def _issue_key(issue):
    """One review unit: a machine paragraph, or a standalone candidate."""
    segment = _issue_segment(issue)
    if segment is not None:
        return ("segment", issue.get("page"), segment)
    return ("issue", issue.get("id"))


def review_units(issues: list[dict]) -> int:
    """Number of distinct review units, including candidates not yet displayed."""
    return len({_issue_key(issue) for issue in issues})


def _is_missing(issue) -> bool:
    """A reference-only finding represents a paragraph the machine omitted."""
    return (_issue_segment(issue) is None and issue.get("type") == "未对齐"
            and bool(issue.get("human")) and not issue.get("machine"))


def evaluation_metrics(evaluation: dict) -> dict:
    """Reference-comparison estimates and a separate severity count score.

    ``accuracy`` is a candidate-all-deducted estimate, not an audited corpus
    accuracy or statistical lower bound. The two upper-rate fields leave
    pending candidate units undeducted and are unavailable if candidates were
    truncated.
    Character rates require a reference and complete character denominators.
    """
    pages = evaluation.get("pages") or []
    legacy = "unaligned_segments" not in evaluation
    reference_available = (bool(evaluation.get("reference_id"))
                           if "reference_id" in evaluation else True)
    aligned = sum(page.get("matched", 0) for page in pages)
    total = (aligned if legacy else
             sum(page.get("machine_segments", 0) for page in pages))
    unaligned = set() if legacy else {
        tuple(item) for item in evaluation.get("unaligned_segments") or []}
    reviews = evaluation.get("reviews") or {}
    issues = evaluation.get("issues") or []
    lengths = {}
    for page in pages:
        for index, size in enumerate(page.get("segment_lengths") or []):
            lengths[(page.get("page"), index)] = size

    confirmed_count = ignored_count = pending_count = 0
    missing_unit_ids = set()
    missing_char_by_id = {}
    machine_pending = set()
    problems = {}
    issue_units = {_issue_key(issue) for issue in issues}
    confirmed_machine_units = set()

    def flag(key, page, segment, severity, issue=None):
        unit = problems.setdefault(key, {
            "page": page, "segment": segment, "severity": severity,
            "types": set(), "ids": [], "source": "", "machine": ""})
        unit["severity"] = min(unit["severity"], severity)
        unit["types"].add(issue.get("type") if issue else "未对齐")
        if issue:
            if issue.get("id"):
                unit["ids"].append(issue["id"])
            if not unit["source"] and issue.get("source"):
                unit["source"] = issue["source"]
            if not unit["machine"] and issue.get("machine"):
                unit["machine"] = issue["machine"]

    for issue in issues:
        key = _issue_key(issue)
        segment = _issue_segment(issue)
        decision = reviews.get(issue.get("id"))
        ignored = decision == "忽略"
        confirmed = not ignored and (issue.get("type") in AUTO_CONFIRM_TYPES
                                     or decision == "确认问题")
        if confirmed:
            confirmed_count += 1
            if segment is not None:
                confirmed_machine_units.add(key)
        elif ignored:
            ignored_count += 1
        else:
            pending_count += 1
            if segment is not None:
                machine_pending.add(key)
        if ignored:
            continue
        flag(key, issue.get("page"), segment,
             SEVERITY_BY_TYPE.get(issue.get("type"), 2), issue)
        if _is_missing(issue):
            missing_id = issue.get("id") or repr(key)
            missing_unit_ids.add(missing_id)
            missing_char_by_id[missing_id] = (
                issue.get("human_chars") or char_length(issue.get("human", "")))

    # Alignment gaps are candidates, never automatic semantic confirmations.
    # New evaluations expose them as review issues; older stored reports may not.
    orphan_alignment_units = set()
    for page, segment in unaligned:
        key = ("segment", page, segment)
        if key not in issue_units:
            orphan_alignment_units.add(key)
            machine_pending.add(key)
            flag(key, page, segment, 2)

    machine_problem = {key for key in problems if key[0] == "segment"}
    total_machine_chars = sum(lengths.values())
    total_chars = total_machine_chars + sum(missing_char_by_id.values())
    problem_chars = sum(missing_char_by_id.values())
    for key in machine_problem:
        size = lengths.get((key[1], key[2]))
        if size is None:
            unit = problems[key]
            size = char_length(unit["machine"] or unit["source"])
            total_chars += size
        problem_chars += size
    denominator = total + len(missing_unit_ids)
    problem_units = len(machine_problem) + len(missing_unit_ids)
    correct = max(0, denominator - problem_units)
    accuracy_segments = (round(100 * correct / denominator, 1)
                         if reference_available and denominator else None)

    expected_machine_segments = sum(page.get("machine_segments", page.get("matched", 0))
                                     for page in pages)
    known_machine_lengths = sum(len(page.get("segment_lengths") or []) for page in pages)
    character_denominator_complete = (expected_machine_segments == known_machine_lengths)
    char_data_available = bool(total_chars and character_denominator_complete)
    accuracy = (round(100 * max(0, total_chars - problem_chars) / total_chars, 1)
                if reference_available and char_data_available else None)

    # Pending reference-only candidates do not affect the candidate upper rate.
    confirmed_missing_ids = {
        issue.get("id") or repr(_issue_key(issue)) for issue in issues
        if _is_missing(issue) and reviews.get(issue.get("id")) != "忽略"
        and (issue.get("type") in AUTO_CONFIRM_TYPES
             or reviews.get(issue.get("id")) == "确认问题")
    }
    confirmed_missing_chars = sum(missing_char_by_id.get(item, 0)
                                  for item in confirmed_missing_ids)
    upper_total_chars = total_machine_chars + confirmed_missing_chars
    upper_problem_chars = confirmed_missing_chars
    for key in confirmed_machine_units:
        size = lengths.get((key[1], key[2]))
        if size is None:
            unit = problems.get(key, {})
            size = char_length(unit.get("machine") or unit.get("source", ""))
        upper_problem_chars += size
    issues_truncated = bool(evaluation.get("issues_truncated"))
    semantic_review = evaluation.get("semantic_review")
    semantic_review = semantic_review if isinstance(semantic_review, dict) else {}
    semantic_review_incomplete = bool(semantic_review.get("candidate_pages")) and (
        semantic_review.get("status") in {"unavailable", "failed", "partial"})
    candidate_set_complete = not (issues_truncated or semantic_review_incomplete)
    accuracy_upper = (
        round(100 * max(0, upper_total_chars - upper_problem_chars) / upper_total_chars, 1)
        if reference_available and char_data_available and upper_total_chars
        and candidate_set_complete else None)
    upper_segment_total = total + len(confirmed_missing_ids)
    upper_segment_problems = len(confirmed_machine_units) + len(confirmed_missing_ids)
    accuracy_segments_upper = (
        round(100 * max(0, upper_segment_total - upper_segment_problems) / upper_segment_total, 1)
        if reference_available and upper_segment_total and candidate_set_complete else None)

    score_counts = {1: 0, 2: 0, 3: 0}
    for unit in problems.values():
        score_counts[unit["severity"]] += 1
    score = max(0, 100 - score_counts[1] - score_counts[2])

    pending_count += len(orphan_alignment_units)
    provisional = bool(pending_count or not candidate_set_complete)
    unit_all = {_issue_key(issue) for issue in issues}
    all_review_units = unit_all | {("segment", page, segment) for page, segment in unaligned}
    unit_pending = set(orphan_alignment_units)
    for issue in issues:
        decision = reviews.get(issue.get("id"))
        if (decision == "忽略" or issue.get("type") in AUTO_CONFIRM_TYPES
                or decision == "确认问题"):
            continue
        unit_pending.add(_issue_key(issue))
    review_total = max(len(all_review_units), evaluation.get("review_unit_total") or 0)
    processed_units = len(all_review_units) - len(unit_pending)
    coverage = (round(100 * processed_units / review_total, 1)
                if review_total else 100.0)
    if not reference_available:
        accuracy_status, accuracy_reason = "no_reference", "no_applicable_reference"
    elif not char_data_available:
        accuracy_status, accuracy_reason = "unavailable", "character_denominator_unavailable"
    elif provisional:
        accuracy_status, accuracy_reason = "provisional", None
    else:
        accuracy_status, accuracy_reason = "final", None

    candidate_rates = {}
    for issue in issues:
        kind = issue.get("type", "未知")
        decision = reviews.get(issue.get("id"))
        if kind in AUTO_CONFIRM_TYPES or decision not in ("确认问题", "忽略"):
            continue
        bucket = candidate_rates.setdefault(kind, {"confirmed": 0, "ignored": 0})
        bucket["confirmed" if decision == "确认问题" else "ignored"] += 1
    candidate_rates = [
        {"type": kind, **counts,
         "decided": counts["confirmed"] + counts["ignored"],
         "rate": round(100 * counts["confirmed"] /
                       (counts["confirmed"] + counts["ignored"]), 1)}
        for kind, counts in sorted(candidate_rates.items())
    ]
    alignment = evaluation.get("alignment") or {}
    reference_similarity = (alignment.get("similarity")
                            if reference_available and alignment.get("matched", 0) else None)
    def unavailable_component(reason):
        return {"value": None, "status": "unavailable", "reason": reason}
    return {
        "total_segments": denominator, "machine_segments": total, "aligned_segments": aligned,
        "unaligned_segments": len(unaligned),
        "problem_segments": len(machine_problem) + len(missing_unit_ids),
        "verified_segments": correct,
        "missing_segments": len(missing_unit_ids), "pending_segments": len(machine_pending),
        "pending_missing": len({issue.get("id") for issue in issues
                                 if _is_missing(issue) and reviews.get(issue.get("id")) not in
                                 ("忽略", "确认问题") and issue.get("type") not in AUTO_CONFIRM_TYPES}),
        "confirmed": confirmed_count, "ignored": ignored_count, "pending": pending_count,
        "review_coverage": coverage, "provisional": provisional,
        "review_units_processed": processed_units,
        "review_units_total": review_total,
        "accuracy_status": accuracy_status,
        "accuracy_unavailable_reason": accuracy_reason,
        "accuracy_final": accuracy_status == "final",
        "candidate_set_complete": candidate_set_complete,
        "accuracy": accuracy, "accuracy_segments": accuracy_segments,
        "accuracy_upper": accuracy_upper, "accuracy_chars": accuracy,
        "accuracy_chars_upper": accuracy_upper, "accuracy_segments_upper": accuracy_segments_upper,
        "total_chars": total_chars, "problem_chars": problem_chars,
        "score": score, "score_min": score,
        "score_breakdown": {"S1": score_counts[1], "S2": score_counts[2],
                            "S3": score_counts[3]},
        "component_metrics": {
            "human_semantic_accuracy": unavailable_component(
                "没有全文随机/分层抽样并由人工独立审校的样本"),
            "completeness": unavailable_component(
                "没有人工标注的源文含义单元与完成审校记录"),
            "terminology_compliance": unavailable_component(
                "没有适用且版本明确的术语表及逐项核验记录"),
            "numeric_consistency": unavailable_component(
                "段落级数字疑点不足以构成已核验的数字事实项"),
            "terminology_consistency": unavailable_component(
                "没有已确认概念组及全文译法分组"),
            "reference_text_similarity": {
                "value": reference_similarity,
                "status": "available" if reference_similarity is not None else "unavailable",
                "sample_size": alignment.get("matched", 0) if reference_available else 0,
                "reason": None if reference_similarity is not None else
                ("no_applicable_reference" if not reference_available else
                 "no_aligned_paragraphs"),
            },
            "candidate_confirmation_rate": {
                "by_type": candidate_rates,
                "status": "available" if candidate_rates else "unavailable",
                "reason": None if candidate_rates else "no_explicitly_reviewed_candidates",
            },
            "sampling_confidence_interval": unavailable_component(
                "没有可追溯的代表性人工抽样设计与标签"),
        },
        "problems": [
            {"page": unit["page"], "segment": unit["segment"],
             "level": SEVERITY_LABELS[unit["severity"]],
             "types": sorted(unit["types"]), "issue_ids": unit["ids"],
             "source": (unit["source"] or "")[:200],
             "machine": (unit["machine"] or "")[:200]}
            for unit in sorted(problems.values(), key=lambda item: (
                item["page"] or 0,
                item["segment"] if item["segment"] is not None else 10 ** 6))
        ],
    }
