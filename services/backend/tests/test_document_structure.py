from copy import deepcopy
from pathlib import Path

import pymupdf as pdf
import pytest

from app.modules.document_structure import (attach_context, build_cross_page_unit, build_units, cache_key,
                                            build_cross_page_candidate, page_audit,
                                            validate_cross_page_translation_mapping,
                                            validate_cross_page_unit, validate_coverage)
from app.modules import manual_pdf
from app.modules.manual_pdf import page_blocks, recurring_margins


def line(identifier, text, x, y, width=120, **extra):
    return {'id': identifier, 'source': text, 'bbox': [x, y, x + width, y + 10],
            'font_size': 10, 'bold': False, 'color': '#000000', 'rotation': 0, **extra}


def test_interleaved_pdf_stream_reads_columns_and_keeps_line_provenance():
    originals = [line('r2', 'Right end.', 240, 75), line('l1', 'Left sentence', 40, 60),
                 line('r1', 'Right sentence', 240, 60), line('l2', 'continues.', 40, 75)]
    before = deepcopy(originals)
    units = build_units(originals, 1, 595)
    assert [u['source'] for u in units] == ['Left sentence\ncontinues.', 'Right sentence\nRight end.']
    assert [u['source_ids'] for u in units] == [['l1', 'l2'], ['r1', 'r2']]
    assert originals == before
    assert page_audit(units)['coverage'] == {'original_count': 4, 'assigned_count': 4, 'status': 'passed'}
    assert [u['unit_id'] for u in units] == [u['unit_id'] for u in build_units(originals, 1, 595)]


def test_full_width_heading_splits_columns_and_context_stays_in_column():
    originals = [line('heading', 'Overall section', 40, 20, width=340, font_size=16),
                 line('left-top', 'Left upper paragraph.', 40, 100),
                 line('left-bottom', 'Left lower paragraph.', 40, 140),
                 line('right-top', 'Right upper paragraph.', 240, 100),
                 line('right-bottom', 'Right lower paragraph.', 240, 140)]

    units = attach_context(build_units(originals, 1, 595))
    by_source = {unit['source']: unit for unit in units}

    assert [unit['source'] for unit in units] == [
        'Overall section', 'Left upper paragraph.', 'Left lower paragraph.',
        'Right upper paragraph.', 'Right lower paragraph.',
    ]
    assert by_source['Left upper paragraph.']['context']['column'] != \
        by_source['Right upper paragraph.']['context']['column']
    assert by_source['Left lower paragraph.']['context']['previous_source'] == 'Left upper paragraph.'
    assert 'previous_source' not in by_source['Right upper paragraph.']['context']
    assert 'next_source' not in by_source['Left lower paragraph.']['context']


@pytest.mark.parametrize('damage', ['missing', 'duplicate', 'unknown', 'text', 'evidence'])
def test_coverage_rejects_lost_duplicated_or_changed_source(damage):
    originals = [line('a', 'First.', 40, 60), line('b', 'Second.', 40, 100)]
    units = build_units(originals, 1, 595)
    if damage == 'missing':
        units.pop()
    elif damage == 'duplicate':
        units.append(deepcopy(units[0]))
    elif damage == 'unknown':
        units[0]['source_ids'] = ['unknown']
    elif damage == 'text':
        units[0]['source'] = 'Changed source'
    else:
        units[0]['original_blocks'][0]['source'] = 'Changed evidence'
    with pytest.raises(ValueError):
        validate_coverage(originals, units)


def test_warning_title_cannot_merge_into_body_and_footer_is_not_context():
    originals = [line('warning', '警告', 40, 60), line('body', '请系好安全带。', 40, 75),
                 line('footer', '驾驶操作 | 113', 40, 580)]
    units = attach_context(build_units(originals, 1, 595))
    assert [u['role'] for u in units] == ['warning_heading', 'body', 'footer']
    assert 'next_source' not in units[1]['context']
    assert units[2]['context']['role'] == 'footer'
    assert 'previous_source' not in units[2]['context']


def test_context_changes_cache_key_without_changing_translation_source():
    def units(title):
        return attach_context(build_units([line('h', title, 40, 60, font_size=16),
                                          line('b', '再次按下即可关闭。', 40, 100)], 1, 595))
    seat, mirror = units('座椅加热'), units('后视镜加热')
    assert seat[1]['source'] == mirror[1]['source']
    assert seat[1]['context']['section'] == '座椅加热'
    assert cache_key(seat[1]) != cache_key(mirror[1])


def test_page_context_skips_marginalia_and_does_not_merge_pages():
    previous = build_units([line('a', '上一页正文', 40, 400), line('f', '113', 40, 580)], 1, 595)
    current = build_units([line('h', '页眉', 40, 10, margin_role='header'), line('b', '下一页续句。', 40, 80)], 2, 595)
    following = build_units([line('c', '后续说明。', 40, 80)], 3, 595)
    attach_context(current, previous, following)
    assert current[1]['context']['previous_page_source'] == '上一页正文'
    assert current[1]['context']['next_page_source'] == '后续说明。'
    assert current[1]['source'] == '下一页续句。'
    assert current[1]['source_ids'] == ['b']
    assert current[1]['structure_notes']


def test_cross_page_unit_keeps_stable_segment_and_source_position_mapping():
    first_originals = [
        line('p1-a', '制动系统可能在', 40, 500, width=90),
        line('p1-b', '驾驶过程中发出声音。', 40, 512, width=120),
    ]
    second_originals = [line('p2-a', '这是正常现象。', 40, 60, width=100)]
    members = [
        {'unit_id': 'p1-u-a', 'page': 1, 'source': '制动系统可能在\n驾驶过程中发出声音。',
         'bbox': [40, 500, 160, 522], 'source_ids': ['p1-a', 'p1-b'],
         'original_blocks': first_originals},
        {'unit_id': 'p2-u-a', 'page': 2, 'source': '这是正常现象。',
         'bbox': [40, 50, 140, 70], 'source_ids': ['p2-a'],
         'original_blocks': second_originals},
    ]

    unit = build_cross_page_unit(members)

    assert unit['source'] == '制动系统可能在\n驾驶过程中发出声音。\n这是正常现象。'
    assert unit['source_ids'] == ['p1-a', 'p1-b', 'p2-a']
    assert [segment['page'] for segment in unit['segments']] == [1, 2]
    assert unit['segments'][0]['source_locations'][1] == {
        'source_id': 'p1-b', 'source': '驾驶过程中发出声音。', 'bbox': [40.0, 512.0, 160.0, 522.0]
    }
    assert validate_cross_page_unit(unit) == {
        'source_count': 3, 'segment_count': 2, 'status': 'passed'
    }
    assert build_cross_page_unit(members)['cross_page_unit_id'] == unit['cross_page_unit_id']
    corrupted = deepcopy(unit)
    corrupted['segments'][0]['source_locations'][0]['bbox'][2] = 10
    with pytest.raises(ValueError, match='坐标无效'):
        validate_cross_page_unit(corrupted)


def test_cross_page_unit_rejects_duplicate_source_mapping():
    original = line('same-id', '重复来源', 40, 50)
    members = [
        {'unit_id': 'p1-u', 'page': 1, 'source': '重复来源', 'bbox': [40, 50, 160, 60],
         'source_ids': ['same-id'], 'original_blocks': [original]},
        {'unit_id': 'p2-u', 'page': 2, 'source': '重复来源', 'bbox': [40, 50, 160, 60],
         'source_ids': ['same-id'], 'original_blocks': [original]},
    ]

    with pytest.raises(ValueError, match='重复引用原文块'):
        build_cross_page_unit(members)


def cross_page_boundary_unit(page, identifier, source, role='body', section='制动系统', **extra):
    original = line(f'p{page}-{identifier}-source', source, 40, 500 if page == 1 else 40)
    if extra.get('ocr_only'):
        original['ocr_only'] = True
    return {
        'unit_id': f'p{page}-u-{identifier}', 'page': page, 'source': source,
        'bbox': original['bbox'], 'source_ids': [original['id']],
        'original_blocks': [original], 'structure_version': 1,
        'role': role, 'disposition': extra.get('disposition', 'translate'),
        'context': {'section': section}, 'layout_column': extra.get('column'),
    }


def test_cross_page_candidate_is_review_only_and_keeps_both_page_mappings():
    previous = cross_page_boundary_unit(1, 'last', '松开制动踏板后，车辆可能短暂', column='c1')
    following = cross_page_boundary_unit(2, 'first', '继续滑行。', column='c0')

    candidate = build_cross_page_candidate([previous], [following])

    assert candidate['status'] == 'candidate_requires_semantic_confirmation'
    assert candidate['source'] == '松开制动踏板后，车辆可能短暂\n继续滑行。'
    assert [member['page'] for member in candidate['members']] == [1, 2]
    assert [member['layout_column'] for member in candidate['members']] == ['c1', 'c0']
    assert candidate['members'][0]['source_locations'][0]['bbox'] == previous['original_blocks'][0]['bbox']
    assert 'previous_not_sentence_final' in candidate['signals']
    assert 'same_section' in candidate['signals']
    assert 'cross_page_unit_id' not in candidate
    assert build_cross_page_candidate([previous], [following])['candidate_id'] == candidate['candidate_id']


def test_cross_page_translation_mapping_validates_complete_page_and_source_coverage():
    previous = cross_page_boundary_unit(1, 'last', '制动系统可能短暂')
    following = cross_page_boundary_unit(2, 'first', '继续滑行。')
    candidate = build_cross_page_candidate([previous], [following])
    translations = {previous['unit_id']: 'may continue briefly', following['unit_id']: 'moving.'}

    assert validate_cross_page_translation_mapping(
        candidate, translations, [previous], [following]) == {
            'source_count': 2, 'segment_count': 2, 'status': 'passed',
            'previous_index': 0, 'current_index': 0,
        }
    with pytest.raises(ValueError, match='ID 不完全对应'):
        validate_cross_page_translation_mapping(
            candidate, {previous['unit_id']: 'translated'}, [previous], [following])

    corrupted = deepcopy(following)
    corrupted['original_blocks'][0]['bbox'][2] += 1
    with pytest.raises(ValueError, match='原文或位置映射不一致'):
        validate_cross_page_translation_mapping(
            candidate, translations, [previous], [corrupted])


@pytest.mark.parametrize('previous_role,next_role,previous_text,previous_section,next_section', [
    ('body', 'body', '制动系统工作正常。', '制动系统', '制动系统'),
    ('table_cell', 'body', '最大允许载荷', '制动系统', '制动系统'),
    ('body', 'body', '安全带：', '维护保养', '维护保养'),
    ('body', 'body', '制动系统可能出现抖动', '制动系统', '维修保养'),
])
def test_cross_page_candidate_rejects_completed_or_structural_boundaries(
        previous_role, next_role, previous_text, previous_section, next_section):
    previous = cross_page_boundary_unit(1, 'last', previous_text, role=previous_role,
                                        section=previous_section)
    following = cross_page_boundary_unit(2, 'first', '请及时检查。', role=next_role,
                                         section=next_section)

    assert build_cross_page_candidate([previous], [following]) is None


def test_cross_page_candidate_rejects_preserved_ocr_and_nonadjacent_pages():
    previous = cross_page_boundary_unit(1, 'last', '说明文字尚未结束', ocr_only=True)
    following = cross_page_boundary_unit(2, 'first', '下一页内容')
    assert build_cross_page_candidate([previous], [following]) is None
    previous = cross_page_boundary_unit(1, 'last', '说明文字尚未结束')
    following['page'] = 3
    following['unit_id'] = 'p3-u-first'
    following['original_blocks'][0]['id'] = 'p3-first-source'
    following['source_ids'] = ['p3-first-source']
    assert build_cross_page_candidate([previous], [following]) is None


def test_table_cells_keep_row_column_and_read_by_rows(tmp_path):
    path = tmp_path / 'table.pdf'
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        for x in (40, 180, 320):
            page.draw_line((x, 80), (x, 160))
        for y in (80, 120, 160):
            page.draw_line((40, y), (320, y))
        for x, y, text in [(50, 100, 'Device'), (190, 100, 'Rating'), (50, 140, 'EF12'), (190, 140, '50A')]:
            page.insert_text((x, y), text, fontsize=10)
        doc.save(path)
    units = attach_context(page_blocks(path, 0))
    assert [u['source'] for u in units] == ['Device', 'Rating', 'EF12', '50A']
    assert all(u['role'] == 'table_cell' for u in units)
    assert [u['table']['row'] for u in units] == [0, 0, 1, 1]
    assert units[2]['context']['row_cells'] == [{'column': 0, 'source': 'EF12'}, {'column': 1, 'source': '50A'}]
    assert all(len(u['source_ids']) == 1 for u in units)


def test_aliyun_wireless_table_cells_match_native_text_and_add_row_context(tmp_path, monkeypatch):
    path = tmp_path / 'wireless-table.pdf'
    values = [
        [('Parameter', 40), ('Front', 180), ('Rear', 320)],
        [('Tyre pressure', 40), ('2.4 bar', 180), ('2.2 bar', 320)],
        [('Wheel bolt torque', 40), ('140 N.m', 180), ('140 N.m', 320)],
    ]
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=240)
        for row_index, row in enumerate(values):
            for text, x in row:
                page.insert_text((x, 80 + row_index * 40), text, fontsize=10)
        doc.save(path)

    cells = [
        {'row': row_index, 'column': column_index, 'source': text.replace(' bar', 'bar')}
        for row_index, row in enumerate(values)
        for column_index, (text, _) in enumerate(row)
    ]
    structure = {'id': 'p1-docmind-table-grid', 'bbox': [30, 60, 410, 180],
                 'row_count': 3, 'column_count': 3, 'cells': cells,
                 'engine': 'aliyun_docmind_vlm'}
    monkeypatch.setattr(manual_pdf, '_table_structures', lambda *args: [structure])

    units = attach_context(page_blocks(path, 0))

    assert [unit['source'] for unit in units] == [text for row in values for text, _ in row]
    assert [(unit['table']['row'], unit['table']['column']) for unit in units] == [
        (row, column) for row in range(3) for column in range(3)
    ]
    assert units[7]['context']['row_cells'] == [
        {'column': 0, 'source': 'Wheel bolt torque'},
        {'column': 1, 'source': '140 N.m'},
        {'column': 2, 'source': '140 N.m'},
    ]
    assert all(not unit['structure_notes'] for unit in units)


def test_aliyun_wireless_table_text_mismatch_does_not_attach_cells(tmp_path, monkeypatch):
    path = tmp_path / 'wireless-table-mismatch.pdf'
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=200)
        for row_index, texts in enumerate((('Parameter', 'Value'), ('Tyre pressure', '2.4 bar'))):
            page.insert_text((40, 80 + row_index * 40), texts[0], fontsize=10)
            page.insert_text((240, 80 + row_index * 40), texts[1], fontsize=10)
        doc.save(path)
    structure = {'id': 'p1-docmind-table-grid', 'bbox': [30, 60, 410, 150],
                 'row_count': 2, 'column_count': 2, 'cells': [
                     {'row': 0, 'column': 0, 'source': 'Parameter'},
                     {'row': 0, 'column': 1, 'source': 'Value'},
                     {'row': 1, 'column': 0, 'source': 'Tyre pressure'},
                     {'row': 1, 'column': 1, 'source': '2.2 bar'},
                 ], 'engine': 'aliyun_docmind_vlm'}
    monkeypatch.setattr(manual_pdf, '_table_structures', lambda *args: [structure])

    units = page_blocks(path, 0)

    assert all('table' not in unit for unit in units)
    assert all(any('阿里云检测到无线框表格' in note for note in unit['structure_notes'])
               for unit in units)


def test_caption_is_linked_to_nearby_image_as_a_separate_unit():
    originals = [line('caption', '机舱保险丝盒位置图', 80, 60, width=130),
                 line('body', '正文说明。', 80, 260),
                 line('numbered', '1. fuse label', 80, 260),
                 line('table', '编号', 80, 260, table={'id': 'table-1', 'row': 0, 'column': 0})]
    images = [{'bbox': (60, 80, 360, 240)}]

    manual_pdf._associate_figure_captions(originals, images, 7)
    units = attach_context(build_units(originals[:1], 7, 595))

    assert originals[0]['figure_caption'] == {
        'id': 'p7-figure-1', 'image_bbox': [60.0, 80.0, 360.0, 240.0], 'relation': 'above'
    }
    assert units[0]['role'] == 'figure_caption'
    assert units[0]['context']['figure']['id'] == 'p7-figure-1'
    assert not any(block.get('figure_caption') for block in originals[1:])


def test_caption_spanning_two_nearby_images_is_not_assigned_ambiguously():
    caption = line('shared-caption', '两个部件的示意图', 40, 80, width=280)
    images = [{'bbox': (40, 100, 160, 200)}, {'bbox': (200, 100, 320, 200)}]

    manual_pdf._associate_figure_captions([caption], images, 1)

    assert 'figure_caption' not in caption


def test_recurring_header_is_separate_even_when_close_to_body(tmp_path):
    path = tmp_path / 'headers.pdf'
    with pdf.open() as doc:
        for index in range(4):
            page = doc.new_page(width=420, height=595)
            page.insert_text((40, 40), 'Driving', fontsize=10)
            page.insert_text((40, 55), f'Body text {index}', fontsize=10)
        doc.save(path)
    margins = recurring_margins(path)
    units = attach_context(page_blocks(path, 0, margins=margins))
    assert units[0]['source'] == 'Driving' and units[0]['role'] == 'header'
    # Repeated position alone must not turn different body text into a header.
    assert units[1]['role'] == 'body'
    assert 'previous_source' not in units[1]['context']


def test_page_number_preserved_but_numeric_body_remains_translatable():
    units = build_units([line('a', '10000', 40, 100), line('p', '113', 40, 580)], 1, 595)
    assert [u['disposition'] for u in units] == ['translate', 'preserve']


def test_explicit_preserve_disposition_survives_unit_building():
    units = build_units([line('ocr', '图片中的文字', 40, 100, disposition='preserve')], 1, 595)
    assert units[0]['disposition'] == 'preserve'


def test_ocr_lines_keep_separate_confidence_and_review_states():
    originals = [line('ocr-1', '第一行', 40, 100, ocr_only=True, disposition='translate'),
                 line('ocr-2', '第二行', 40, 115, ocr_only=True, disposition='preserve')]
    units = build_units(originals, 1, 595)
    assert [unit['source'] for unit in units] == ['第一行', '第二行']
    assert [unit['disposition'] for unit in units] == ['translate', 'preserve']


def test_opposite_side_headers_and_footers_do_not_break_body_order():
    originals = [line('h', '驾驶操作', 300, 30, width=70, margin_role='header'),
                 line('l', '左栏正文。', 40, 80), line('r', '右栏正文。', 240, 80),
                 line('f', '113 | 驾驶操作', 40, 580)]
    units = attach_context(build_units(originals, 1, 595))
    assert [u['source_ids'] for u in units] == [['h'], ['l'], ['r'], ['f']]
    assert units[1]['context']['section'] == '驾驶操作'
    assert units[2]['context']['section'] == '驾驶操作'


def test_different_chapter_header_blocks_cross_page_context():
    previous = attach_context(build_units([line('h1', '座椅加热', 40, 30, margin_role='header'),
                                          line('b1', '关闭座椅加热。', 40, 300)], 1, 595))
    current = build_units([line('h2', '后视镜加热', 40, 30, margin_role='header'),
                           line('b2', '再次按下即可关闭。', 40, 100)], 2, 595)
    attach_context(current, previous)
    assert current[1]['context']['section'] == '后视镜加热'
    assert 'previous_page_source' not in current[1]['context']
    attach_context(previous, (), current)
    assert 'next_page_source' not in previous[1]['context']
