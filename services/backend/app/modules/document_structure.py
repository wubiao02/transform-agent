"""Lossless source provenance, conservative reading order and translation units.

Coordinates use the PDF's unrotated page space. Roles are heuristic evidence,
not a claim that semantic understanding or OCR has been performed.
"""
from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
import re
from statistics import median

VERSION = 1
CROSS_PAGE_VERSION = 1
CROSS_PAGE_CANDIDATE_VERSION = 1
LIST_START = re.compile(r'^(?:\d+[.、)]\s*|[•●▪])')
TOC = re.compile(r'\.{3,}|…{2,}')
MARGINAL = {'header', 'footer', 'page_number', 'margin_candidate'}


def reading_order(blocks):
    # Treat tables as regions before XY-cut, then read their cells by row.
    tables = {}
    loose = []
    for block in blocks:
        if block.get('table'):
            tables.setdefault(block['table']['id'], []).append(block)
        else:
            loose.append(block)
    if tables:
        for identifier, cells in tables.items():
            loose.append({'id': identifier, 'bbox': [min(c['bbox'][0] for c in cells), min(c['bbox'][1] for c in cells),
                                                     max(c['bbox'][2] for c in cells), max(c['bbox'][3] for c in cells)],
                          '_cells': sorted(cells, key=lambda c: (c['table']['row'], c['table']['column'], c['bbox'][1]))})
        return [cell for region in _xy_order(loose) for cell in region.get('_cells', [region])]
    return _xy_order(blocks)


def _xy_order(blocks):
    """XY-cut: columns before rows, with horizontal bands for spanning content."""
    if len(blocks) < 2:
        return list(blocks)
    for axis, minimum in ((0, 12), (1, 2)):
        ordered = sorted(blocks, key=lambda b: (b['bbox'][axis], b['id']))
        edge = ordered[0]['bbox'][axis + 2]
        gaps = []
        for index, block in enumerate(ordered[1:], 1):
            start = block['bbox'][axis]
            if start - edge >= minimum:
                gaps.append((start - edge, index))
            edge = max(edge, block['bbox'][axis + 2])
        if gaps:
            _, cut = max(gaps)
            return _xy_order(ordered[:cut]) + _xy_order(ordered[cut:])
    return sorted(blocks, key=lambda b: (b['bbox'][1], b['bbox'][0], b['id']))


def _column_ids(blocks):
    """Derive conservative column regions from the same whitespace cuts as reading_order."""
    regions = [{'id': block['id'], 'bbox': block['bbox'], 'source_ids': [block['id']]}
               for block in blocks if not block.get('table')]
    result = {}

    def split_at_gap(items, axis, minimum):
        ordered = sorted(items, key=lambda block: (block['bbox'][axis], block['id']))
        edge = ordered[0]['bbox'][axis + 2]
        gaps = []
        for index, block in enumerate(ordered[1:], 1):
            start = block['bbox'][axis]
            if start - edge >= minimum:
                gaps.append((start - edge, index))
            edge = max(edge, block['bbox'][axis + 2])
        if not gaps:
            return None
        _, cut = max(gaps)
        return ordered[:cut], ordered[cut:]

    def assign(items, column_path=()):
        if len(items) < 2:
            parts = ('/'.join(column_path))
            if parts:
                for item in items:
                    for source_id in item['source_ids']:
                        result[source_id] = parts
            return
        for axis, minimum in ((0, 12), (1, 2)):
            split = split_at_gap(items, axis, minimum)
            if split:
                if axis == 0:
                    # One label on each side is not enough evidence of page columns.
                    if len(split[0]) < 2 or len(split[1]) < 2:
                        continue
                    assign(split[0], column_path + ('c0',))
                    assign(split[1], column_path + ('c1',))
                else:
                    assign(split[0], column_path)
                    assign(split[1], column_path)
                return
        parts = '/'.join(column_path)
        if parts:
            for item in items:
                for source_id in item['source_ids']:
                    result[source_id] = parts

    if regions:
        assign(regions)
    return result


def _role(block, body_size, height):
    text = block['source'].strip()
    if block.get('table'):
        return 'table_cell'
    if block.get('figure_caption'):
        return 'figure_caption'
    if re.fullmatch(r'\d+|[ivxlcdmIVXLCDM]+', text) and (block['bbox'][1] < height * .06 or block['bbox'][3] > height * .94):
        return 'page_number'
    if (re.search(r'[|｜]\s*\d+\s*$', text) or re.match(r'^\d+\s*[|｜]', text)) and block['bbox'][3] > height * .90:
        return 'footer'
    if block.get('margin_role'):
        return block['margin_role']
    if TOC.search(text):
        return 'toc_entry'
    if text in ('危险', '警告', '注意', '提示', 'Danger', 'Warning', 'Caution', 'Note'):
        return 'warning_heading'
    if LIST_START.match(text):
        return 'list_item'
    if len(text) <= 100 and (block['font_size'] >= body_size * 1.2 or block.get('bold') and len(text) <= 45):
        return 'heading'
    if block['bbox'][1] < height * .045 or block['bbox'][3] > height * .955:
        return 'margin_candidate'
    return 'body'


def _joinable(previous, block, barriers):
    a, b = previous['bbox'], block['bbox']
    if previous.get('ocr_only') or block.get('ocr_only'):
        return False
    if previous['role'] not in ('body', 'list_item', 'table_cell') or block['role'] not in ('body', 'table_cell'):
        return False
    if previous.get('table') != block.get('table'):
        return False
    if previous.get('layout_column') != block.get('layout_column'):
        return False
    if previous.get('rotation', 0) or block.get('rotation', 0):
        return False
    same_cell = (previous.get('table') and previous['role'] == 'table_cell'
                 and block['role'] == 'table_cell')
    if same_cell:
        # Indented continuation lines inside one cell must stay one unit; the
        # cell rectangle, not the line x-offset, defines the text area. Icons
        # and grid lines inside the cell are not barriers between its lines.
        return (b[1] >= a[3] - 1 and b[1] - a[3] <= block['font_size'] * 1.2
                and b[0] < a[2] + block['font_size'] * 2)
    if not (-max(.5, block['font_size'] * .1) <= b[0] - a[0] < block['font_size'] * 1.6
              and b[0] < a[2]
              and 0 <= b[1] - a[3] <= block['font_size'] * .7
              and abs(previous['font_size'] - block['font_size']) < .5
              and previous.get('bold') == block.get('bold') and previous.get('color') == block.get('color')):
        return False
    # Do not enlarge a translation box across another source line or artwork.
    gap = [min(a[0], b[0]), a[3], max(a[2], b[2]), b[1]]
    return not any(o[0] < gap[2] and o[2] > gap[0] and o[1] < gap[3] and o[3] > gap[1]
                   and not (o[0] <= min(a[0], b[0]) and o[1] <= a[1]
                            and o[2] >= max(a[2], b[2]) and o[3] >= b[3]) for o in barriers)


def build_units(originals, page_number, page_height, barriers=()):
    """Each original line belongs to exactly one unit, including preserved data."""
    if not originals:
        return []
    body_size = median(b['font_size'] for b in originals)
    units = []
    roles = {b['id']: b.get('role') or _role(b, body_size, page_height) for b in originals}
    column_ids = _column_ids([b for b in originals
                              if roles[b['id']] not in ('header', 'footer', 'page_number')
                              and not b.get('margin_role')])
    headers = [b for b in originals if roles[b['id']] == 'header']
    footers = [b for b in originals if roles[b['id']] in ('footer', 'page_number')]
    middle = [b for b in originals if roles[b['id']] not in ('header', 'footer', 'page_number')]
    for original in reading_order(headers) + reading_order(middle) + reading_order(footers):
        block = deepcopy(original)
        block['role'] = roles[block['id']]
        if block['id'] in column_ids:
            block['layout_column'] = column_ids[block['id']]
        if units and _joinable(units[-1], block, barriers):
            unit = units[-1]
            unit['source'] += '\n' + block['source']
            unit['source_ids'].append(block['id'])
            unit['original_blocks'].append(deepcopy(original))
            unit['bbox'] = [min(unit['bbox'][0], block['bbox'][0]), min(unit['bbox'][1], block['bbox'][1]),
                            max(unit['bbox'][2], block['bbox'][2]), max(unit['bbox'][3], block['bbox'][3])]
        else:
            block.update(unit_id=f"p{page_number}-u-{block['id']}", source_ids=[block['id']],
                         original_blocks=[deepcopy(original)], structure_version=VERSION,
                         disposition=block.get('disposition') or
                         ('preserve' if block['role'] == 'page_number' else 'translate'))
            units.append(block)
    for index, unit in enumerate(units):
        unit['reading_order'] = index
        unit['structure_notes'] = []
        if unit.get('rotation'):
            unit['structure_notes'].append('旋转文字保留原方向，阅读顺序待复核')
        if unit['role'] == 'margin_candidate':
            unit['structure_notes'].append('页面边缘文字身份待复核，保留翻译但不作为正文上下文')
    validate_coverage(originals, units)
    return units


def validate_coverage(originals, units):
    expected = {b['id']: b for b in originals}
    if len(expected) != len(originals):
        raise ValueError('原文标识重复')
    actual = Counter(sid for u in units for sid in u['source_ids'])
    if actual != Counter({sid: 1 for sid in expected}):
        raise ValueError('原文覆盖校验失败：存在遗漏、重复分配或未知原文')
    identifiers = [u['unit_id'] for u in units]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('翻译单元标识重复')
    for unit in units:
        if unit.get('disposition') not in ('translate', 'preserve'):
            raise ValueError('原文没有明确处理方式')
        if unit['original_blocks'] != [expected[sid] for sid in unit['source_ids']]:
            raise ValueError('翻译单元原文证据不一致')
        if unit['source'] != '\n'.join(expected[sid]['source'] for sid in unit['source_ids']):
            raise ValueError('翻译单元内容与原文不一致')
    return {'original_count': len(originals), 'assigned_count': sum(actual.values()), 'status': 'passed'}


def attach_context(units, previous_units=(), next_units=()):
    """Context never changes the source or its mapping; marginalia stay separate."""
    previous_content = [u for u in previous_units if u.get('role') not in MARGINAL]
    next_content = [u for u in next_units if u.get('role') not in MARGINAL]
    content = [u for u in units if u.get('role') not in MARGINAL]
    previous_section = previous_units[-1].get('context', {}).get('section', '') if previous_units else ''
    if not previous_section:
        previous_section = next((u['source'] for u in reversed(previous_units)
                                 if u.get('role') in ('heading', 'header')), '')
    next_section = next((u['source'] for u in next_units if u.get('role') in ('heading', 'header')), '')
    section = previous_section
    section_by_column = {}
    if previous_content and previous_content[-1].get('role') == 'toc_entry' and content and content[0].get('role') != 'toc_entry':
        section = ''
    for index, unit in enumerate(units):
        role = unit.get('role', 'body')
        column = unit.get('layout_column')
        if role in ('heading', 'header', 'figure_caption') and len(unit['source']) <= 100:
            if column:
                section_by_column[column] = unit['source']
            else:
                section = unit['source']
        active_section = section_by_column.get(column, section) if column else section
        context = {'section': active_section[:600], 'role': role}
        if column:
            context['column'] = column
        if role in ('body', 'list_item', 'warning_heading'):
            # Stop at headings, tables and marginalia rather than borrowing their text.
            position = next(i for i, other in enumerate(content) if other['unit_id'] == unit['unit_id'])
            if column:
                barriers = {'heading', 'header', 'figure_caption', 'table_cell', 'toc_entry', 'warning_heading'}

                def same_column_neighbor(start, step):
                    cursor = start
                    while 0 <= cursor < len(content):
                        other = content[cursor]
                        other_role = other.get('role')
                        if other_role in barriers:
                            return None
                        other_column = other.get('layout_column')
                        if other_column and other_column != column:
                            cursor += step
                            continue
                        if other_role in ('body', 'list_item'):
                            return other
                        cursor += step
                    return None

                before = same_column_neighbor(position - 1, -1)
                after = same_column_neighbor(position + 1, 1)
            else:
                before = content[position - 1] if position else None
                after = content[position + 1] if position + 1 < len(content) else None
            if before and before.get('role') in ('body', 'list_item'):
                context['previous_source'] = before['source'][-1200:]
            elif (position == 0 and previous_content and previous_content[-1].get('role') in ('body', 'list_item')
                  and (not previous_section or not section or previous_section == section)):
                context['previous_page_source'] = previous_content[-1]['source'][-1200:]
                context['previous_page_unit_id'] = previous_content[-1].get('unit_id', '')
                note = '跨页正文仅作上下文，续接关系待复核，未自动合并'
                if note not in unit['structure_notes']:
                    unit['structure_notes'].append(note)
            if after and after.get('role') in ('body', 'list_item'):
                context['next_source'] = after['source'][:1200]
            elif (position == len(content) - 1 and next_content and next_content[0].get('role') in ('body', 'list_item')
                  and (not next_section or not section or next_section == section)):
                context['next_page_source'] = next_content[0]['source'][:1200]
                context['next_page_unit_id'] = next_content[0].get('unit_id', '')
                note = '跨页正文仅作上下文，续接关系待复核，未自动合并'
                if note not in unit['structure_notes']:
                    unit['structure_notes'].append(note)
        elif role == 'table_cell':
            context['table'] = unit['table']
            context['row_cells'] = [{'column': other['table']['column'], 'source': other['source'][:400]}
                                    for other in units if other.get('table', {}).get('id') == unit['table']['id']
                                    and other['table']['row'] == unit['table']['row']][:12]
        elif role == 'figure_caption':
            context['figure'] = unit['figure_caption']
        unit['context'] = context
    return units


def cache_key(unit):
    if not unit.get('structure_version'):
        return unit['source']  # Legacy checkpoints carry no context metadata.
    data = [VERSION, unit['source'], unit.get('context', {}), unit.get('disposition')]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def page_audit(units):
    structured = [u for u in units if u.get('structure_version')]
    if not structured:
        return None
    originals = [b for u in structured for b in u['original_blocks']]
    coverage = validate_coverage(originals, structured)
    return {'version': VERSION, 'original_blocks': originals, 'coverage': coverage,
            'notes': [{'unit_id': u['unit_id'], 'notes': u['structure_notes']}
                      for u in structured if u.get('structure_notes')]}


def build_cross_page_unit(members):
    """Create a stable semantic-unit envelope without changing page-local units."""
    if not isinstance(members, (list, tuple)) or len(members) < 2:
        raise ValueError('跨页语义单元至少需要两个页内翻译单元')
    segments = []
    seen_segment_ids = set()
    seen_source_ids = set()
    previous_page = 0
    for member in members:
        try:
            page = int(member['page'])
            segment_id = str(member['unit_id'])
            source = str(member['source'])
            source_ids = [str(value) for value in member['source_ids']]
            bbox = [float(value) for value in member['bbox']]
            originals = member['original_blocks']
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError('跨页成员缺少页码、翻译单元、原文或位置映射') from exc
        if page <= previous_page:
            raise ValueError('跨页成员必须按页码严格递增排列')
        previous_page = page
        if not segment_id or segment_id in seen_segment_ids or not source.strip():
            raise ValueError('跨页成员标识重复或原文为空')
        seen_segment_ids.add(segment_id)
        if (len(bbox) != 4 or not all(math.isfinite(value) for value in bbox)
                or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]):
            raise ValueError('跨页成员坐标无效')
        if not source_ids or len(source_ids) != len(set(source_ids)):
            raise ValueError('跨页成员原文标识为空或重复')
        if not isinstance(originals, (list, tuple)) or len(originals) != len(source_ids):
            raise ValueError('跨页成员原文块与来源标识数量不一致')
        if [str(block.get('id', '')) for block in originals] != source_ids:
            raise ValueError('跨页成员原文块与来源标识顺序不一致')
        if '\n'.join(str(block.get('source', '')) for block in originals) != source:
            raise ValueError('跨页成员文本与原文证据不一致')
        if seen_source_ids.intersection(source_ids):
            raise ValueError('跨页语义单元重复引用原文块')
        seen_source_ids.update(source_ids)
        source_locations = []
        for block in originals:
            try:
                source_bbox = [float(value) for value in block['bbox']]
                source_text = str(block['source'])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError('跨页原文块缺少文字或坐标') from exc
            if (len(source_bbox) != 4 or not all(math.isfinite(value) for value in source_bbox)
                    or source_bbox[2] <= source_bbox[0] or source_bbox[3] <= source_bbox[1]):
                raise ValueError('跨页原文块坐标无效')
            source_locations.append({
                'source_id': str(block['id']), 'source': source_text, 'bbox': source_bbox,
            })
        segments.append({
            'segment_id': segment_id,
            'page': page,
            'source': source,
            'bbox': bbox,
            'source_ids': source_ids,
            'source_locations': source_locations,
        })

    identity = [(segment['page'], segment['segment_id'], segment['source_ids']) for segment in segments]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    unit = {
        'cross_page_version': CROSS_PAGE_VERSION,
        'cross_page_unit_id': f'xpu-{digest[:24]}',
        'source': '\n'.join(segment['source'] for segment in segments),
        'source_ids': [source_id for segment in segments for source_id in segment['source_ids']],
        'segments': segments,
    }
    validate_cross_page_unit(unit)
    return unit


def validate_cross_page_unit(unit):
    """Verify stable identity, complete source coverage and per-page position provenance."""
    if unit.get('cross_page_version') != CROSS_PAGE_VERSION:
        raise ValueError('跨页语义单元版本不受支持')
    segments = unit.get('segments')
    if not isinstance(segments, list) or len(segments) < 2:
        raise ValueError('跨页语义单元成员不足')
    source_ids = [source_id for segment in segments for source_id in segment.get('source_ids', [])]
    if len(source_ids) != len(set(source_ids)) or source_ids != unit.get('source_ids'):
        raise ValueError('跨页语义单元原文覆盖存在重复或映射不一致')
    if unit.get('source') != '\n'.join(segment.get('source', '') for segment in segments):
        raise ValueError('跨页语义单元文本与成员片段不一致')
    previous_page = 0
    segment_ids = set()
    for segment in segments:
        try:
            page = int(segment['page'])
            bbox = [float(value) for value in segment['bbox']]
            segment_id = str(segment['segment_id'])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError('跨页成员页码、标识或坐标无效') from exc
        if (page <= previous_page or not segment_id or segment_id in segment_ids
                or len(bbox) != 4 or not all(math.isfinite(value) for value in bbox)
                or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]):
            raise ValueError('跨页成员顺序、标识或坐标无效')
        previous_page = page
        segment_ids.add(segment_id)
        locations = segment.get('source_locations', [])
        if [item.get('source_id') for item in locations] != segment.get('source_ids'):
            raise ValueError('跨页成员位置与原文标识不一致')
        if '\n'.join(item.get('source', '') for item in locations) != segment.get('source'):
            raise ValueError('跨页成员文字与位置证据不一致')
        for item in locations:
            try:
                bbox = [float(value) for value in item['bbox']]
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError('跨页原文块坐标无效') from exc
            if (len(bbox) != 4 or not all(math.isfinite(value) for value in bbox)
                    or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]):
                raise ValueError('跨页原文块坐标无效')
    identity = [(segment['page'], segment['segment_id'], segment['source_ids']) for segment in segments]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    if unit.get('cross_page_unit_id') != f'xpu-{digest[:24]}':
        raise ValueError('跨页语义单元标识与成员映射不一致')
    return {'source_count': len(source_ids), 'segment_count': len(segments), 'status': 'passed'}


def _cross_page_boundary_member(units, from_end):
    content = [unit for unit in units if unit.get('role') not in {'header', 'footer', 'page_number'}]
    if not content:
        return None
    member = content[-1] if from_end else content[0]
    boundary_text = re.sub(r'\s+', '', str(member.get('source', '')))
    if len(boundary_text) <= 32 and boundary_text.endswith(('：', ':')):
        return None
    if (member.get('role') != 'body' or member.get('disposition') == 'preserve'
            or not member.get('structure_version') or not member.get('source_ids')
            or not member.get('original_blocks') or not member.get('source', '').strip()):
        return None
    if any(block.get('ocr_only') for block in member['original_blocks']):
        return None
    return member


def _sentence_final(source):
    text = str(source or '').rstrip()
    text = re.sub(r'["”’」』）)\]}】]+$', '', text).rstrip()
    return bool(re.search(r'[。！？!?…]+$', text))


def build_cross_page_candidate(previous_units, next_units):
    """Create a review-only candidate for adjacent body units at a page boundary."""
    previous = _cross_page_boundary_member(previous_units, from_end=True)
    following = _cross_page_boundary_member(next_units, from_end=False)
    if not previous or not following:
        return None
    previous_page = int(previous.get('page', 0))
    next_page = int(following.get('page', 0))
    if previous_page < 1 or next_page != previous_page + 1:
        return None
    previous_section = previous.get('context', {}).get('section', '').strip()
    next_section = following.get('context', {}).get('section', '').strip()
    if previous_section and next_section and previous_section != next_section:
        return None
    if _sentence_final(previous['source']):
        return None

    mapping = build_cross_page_unit((previous, following))
    members = mapping['segments']
    for member, unit in zip(members, (previous, following)):
        member['role'] = unit.get('role')
        member['layout_column'] = unit.get('layout_column')
        member['section'] = unit.get('context', {}).get('section', '')
    identity = [(member['page'], member['segment_id'], member['source_ids']) for member in members]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    signals = ['adjacent_page_boundary', 'body_units', 'previous_not_sentence_final']
    if previous['source'].rstrip().endswith(('-', '‐', '‑', '\u00ad')):
        signals.append('trailing_hyphen')
    if previous_section and previous_section == next_section:
        signals.append('same_section')
    return {
        'candidate_version': CROSS_PAGE_CANDIDATE_VERSION,
        'candidate_id': f'xpc-{digest[:24]}',
        'status': 'candidate_requires_semantic_confirmation',
        'signals': signals,
        'source': mapping['source'],
        'members': members,
    }


def validate_cross_page_translation_mapping(candidate, translations, previous_units, next_units):
    """Ensure every translated page-local unit maps once to unchanged source evidence."""
    if candidate.get('candidate_version') != CROSS_PAGE_CANDIDATE_VERSION:
        raise ValueError('跨页候选版本不受支持')
    members = candidate.get('members')
    if not isinstance(members, list) or len(members) != 2:
        raise ValueError('跨页译文成员数量不正确')
    identifiers = [str(member.get('segment_id', '')) for member in members]
    if not all(identifiers) or len(set(identifiers)) != len(identifiers):
        raise ValueError('跨页候选成员标识为空或重复')
    if not isinstance(translations, dict) or set(translations) != set(identifiers):
        raise ValueError('跨页译文与候选成员 ID 不完全对应')
    if any(not isinstance(translations[identifier], str) or not translations[identifier].strip()
           for identifier in identifiers):
        raise ValueError('跨页译文存在空片段或非文本内容')
    if int(members[1].get('page', 0)) != int(members[0].get('page', 0)) + 1:
        raise ValueError('跨页候选成员页码不相邻')

    seen_sources = set()
    resolved_indices = []
    total_sources = 0
    for member, units in zip(members, (previous_units, next_units)):
        matches = [(index, unit) for index, unit in enumerate(units)
                   if unit.get('unit_id') == member.get('segment_id')]
        if len(matches) != 1:
            raise ValueError('跨页候选未唯一映射到页内翻译单元')
        index, unit = matches[0]
        if (int(unit.get('page', 0)) != int(member.get('page', 0))
                or unit.get('source') != member.get('source')
                or [str(value) for value in unit.get('source_ids', [])] != member.get('source_ids')
                or [float(value) for value in unit.get('bbox', [])] != member.get('bbox')):
            raise ValueError('跨页候选与页内原文或位置映射不一致')
        locations = member.get('source_locations')
        originals = unit.get('original_blocks')
        source_ids = member.get('source_ids')
        if (not isinstance(locations, list) or not isinstance(originals, list)
                or not isinstance(source_ids, list) or len(locations) != len(originals)
                or len(locations) != len(source_ids)
                or [item.get('source_id') for item in locations] != source_ids
                or [str(block.get('id', '')) for block in originals] != source_ids):
            raise ValueError('跨页候选原文块覆盖不完整或顺序不一致')
        if '\n'.join(str(item.get('source', '')) for item in locations) != member.get('source'):
            raise ValueError('跨页候选位置证据与成员原文不一致')
        for location, original in zip(locations, originals):
            try:
                location_bbox = [float(value) for value in location['bbox']]
                original_bbox = [float(value) for value in original['bbox']]
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError('跨页原文块坐标无效') from exc
            if (location.get('source') != original.get('source')
                    or location_bbox != original_bbox
                    or len(location_bbox) != 4
                    or not all(math.isfinite(value) for value in location_bbox)
                    or location_bbox[2] <= location_bbox[0]
                    or location_bbox[3] <= location_bbox[1]):
                raise ValueError('跨页原文块文字或位置证据已改变')
        if seen_sources.intersection(source_ids):
            raise ValueError('跨页候选重复引用原文块')
        seen_sources.update(source_ids)
        total_sources += len(source_ids)
        resolved_indices.append(index)

    expected_source = '\n'.join(member['source'] for member in members)
    identity = [(int(member['page']), member['segment_id'], member['source_ids']) for member in members]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    if (candidate.get('source') != expected_source
            or candidate.get('candidate_id') != f'xpc-{digest[:24]}'):
        raise ValueError('跨页候选原文或稳定标识校验失败')
    return {'source_count': total_sources, 'segment_count': len(members), 'status': 'passed',
            'previous_index': resolved_indices[0], 'current_index': resolved_indices[1]}


def margin_key(text, bbox, height):
    side = 'header' if bbox[1] < height * .075 else 'footer' if bbox[1] > height * .94 else ''
    normalized = re.sub(r'\s+', '', text)
    normalized = '#' if re.fullmatch(r'\d+', normalized) else re.sub(r'([|｜])\d+$', r'\1#', normalized)
    normalized = re.sub(r'^\d+([|｜])', r'#\1', normalized)
    if len(normalized) > 60 or re.search(r'[。！？.!?]$', normalized) or LIST_START.match(normalized) or normalized in ('危险', '警告', '注意', '提示'):
        return None
    if not side or not normalized:
        return None
    return side, normalized, round(bbox[1] / height * 40)
