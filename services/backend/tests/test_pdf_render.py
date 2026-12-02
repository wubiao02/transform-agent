import hashlib

import pymupdf as pdf

from app.modules.manual_pdf import page_blocks, render_translation, translated_page_image, page_image


def test_saved_page_preview_matches_final_page_without_modifying_source(tmp_path, monkeypatch):
    from app.modules import manual_pdf
    monkeypatch.setattr(manual_pdf, "_ocr_lines", lambda *args: [])
    source, final = tmp_path / "source.pdf", tmp_path / "final.pdf"
    with pdf.open() as document:
        document.new_page(width=420, height=595).insert_text((40, 60), "First original page")
        page = document.new_page(width=420, height=595)
        page.insert_text((40, 60), "驾驶员侧阅读灯", fontname="china-s", fontsize=12)
        page.draw_line((40, 90), (380, 90))
        pixels = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 100, 80), False)
        pixels.clear_with(190)
        page.insert_image(pdf.Rect(40, 110, 380, 350), pixmap=pixels)
        page.set_rotation(90)
        document.new_page(width=420, height=595).insert_text((40, 60), "Last original page")
        document.save(source)
    original_bytes = source.read_bytes()
    blocks = page_blocks(source, 1)
    for block in blocks:
        block["text"] = "Driver-side reading lamp"
    record = {"page": 2, "blocks": blocks}
    options = {"font": True, "lineHeight": True, "textBox": True}
    image = translated_page_image(source, record, options)
    assert image.startswith(b"\x89PNG")
    assert render_translation(source, final, [record], options) == []
    assert image == page_image(final, 2)
    assert source.read_bytes() == original_bytes and record["page"] == 2


def image_signature(page):
    return [(tuple(info["bbox"]), info["digest"]) for info in page.get_image_info(hashes=True)]


def test_replace_chinese_preserves_images_drawings_columns_and_rotation(tmp_path, monkeypatch):
    from app.modules import manual_pdf
    monkeypatch.setattr(manual_pdf, "_ocr_lines", lambda *args: [])
    source, output = tmp_path / "original.pdf", tmp_path / "translated.pdf"
    with pdf.open() as doc:
        for rotation in (0, 90):
            page = doc.new_page(width=420, height=595)
            page.insert_text((40, 45), "初识爱车", fontname="china-s", fontsize=10, color=(0, .3, .7))
            page.insert_text((40, 340), "驾驶员侧阅读灯", fontname="china-s", fontsize=10)
            page.insert_text((245, 340), "车内灯开关", fontname="china-s", fontsize=10)
            page.draw_line((40, 55), (380, 55), color=(.3, .3, .3))
            pixels = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 100, 80), False)
            pixels.clear_with(190)
            page.insert_image(pdf.Rect(40, 70, 380, 310), pixmap=pixels)
            page.set_rotation(rotation)
        doc.save(source)
    pages = []
    for i in range(2):
        blocks = page_blocks(source, i)
        for block in blocks:
            block["text"] = {"初识爱车": "Getting to know your vehicle", "驾驶员侧阅读灯": "Driver-side reading lamp",
                             "车内灯开关": "Interior light switch"}[block["source"]]
        pages.append({"page": i + 1, "blocks": blocks})
    assert render_translation(source, output, pages) == []
    with pdf.open(source) as original, pdf.open(output) as translated:
        assert translated.page_count == original.page_count
        for before, after in zip(original, translated):
            assert before.rect == after.rect and before.rotation == after.rotation
            assert image_signature(before) == image_signature(after)
            # Display-list sequence numbers change when text is replaced; geometry and style must not.
            assert [{k: v for k, v in d.items() if k != "seqno"} for d in before.get_drawings()] == [
                {k: v for k, v in d.items() if k != "seqno"} for d in after.get_drawings()]
            assert "驾驶员" not in after.get_text()
            assert "Driver-side reading lamp" in after.get_text()
            assert "Interior light switch" in after.get_text()
            before.set_rotation(0); after.set_rotation(0)
            bounds = pdf.Rect(40, 70, 380, 310)
            assert hashlib.sha256(before.get_pixmap(clip=bounds).samples).digest() == hashlib.sha256(after.get_pixmap(clip=bounds).samples).digest()
            for block in after.get_text("blocks"):
                assert block[0] >= 0 and block[1] >= 0 and block[2] <= 420 and block[3] <= 595


def test_impossible_fit_removes_source_and_records_issue(tmp_path):
    source, output = tmp_path / "small.pdf", tmp_path / "translated.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=100, height=100)
        page.insert_text((10, 20), "Original", fontsize=10)
        doc.save(source)
    block = page_blocks(source, 0)[0]
    block["text"] = "Long translation " * 2000
    issues = render_translation(source, output, [{"page": 1, "blocks": [block]}])
    assert issues and issues[0]["machine"] == block["text"]
    assert issues[0]["title"] == "译文低于可读字号回填"
    with pdf.open(output) as doc:
        text = doc[0].get_text()
    assert "Original" not in text
    assert "Long translation" in text


def test_expanded_translation_keeps_a_readable_gap_between_columns(tmp_path):
    source, output = tmp_path / 'columns.pdf', tmp_path / 'translated-columns.pdf'
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        page.insert_text((40, 60), '左栏第一行', fontname='china-s', fontsize=10)
        page.insert_text((40, 75), '左栏第二行', fontname='china-s', fontsize=10)
        page.insert_text((240, 60), '右栏第一行', fontname='china-s', fontsize=10)
        page.insert_text((240, 75), '右栏第二行', fontname='china-s', fontsize=10)
        doc.save(source)
    blocks = page_blocks(source, 0)
    for block in blocks:
        block['text'] = ('Long left column translation with enough words to fill the available width.'
                         if block['bbox'][0] < 200 else 'Right column translation.')
    assert render_translation(source, output, [{'page': 1, 'blocks': blocks}]) == []
    with pdf.open(output) as doc:
        lines = [line for block in doc[0].get_text('dict')['blocks'] if block['type'] == 0
                 for line in block['lines']]
        left = [line for line in lines if line['bbox'][0] < 200]
        assert left and max(line['bbox'][2] for line in left) <= 234


def test_fragmented_paragraph_is_joined_but_columns_stay_separate(tmp_path):
    source = tmp_path / "lines.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        for y, text in [(60, "可用保险丝拔出器拔出"), (75, "保险丝。"), (100, "请检查保险丝。")]:
            page.insert_text((40, y), text, fontname="china-s", fontsize=10)
        page.insert_text((245, 60), "右侧栏", fontname="china-s", fontsize=10)
        # Print crop marks can share one path whose union bbox encloses the whole page.
        shape = page.new_shape()
        shape.draw_line((-20, 0), (-5, 0)); shape.draw_line((425, 595), (440, 595))
        shape.finish(color=(0, 0, 0)); shape.commit()
        doc.save(source)
    blocks = page_blocks(source, 0)
    assert any(b["source"] == "可用保险丝拔出器拔出\n保险丝。" for b in blocks)
    assert any(b["source"] == "请检查保险丝。" for b in blocks)
    assert any(b["source"] == "右侧栏" for b in blocks)


def test_toc_rows_stay_separate_and_hanging_list_continues(tmp_path):
    source = tmp_path / 'toc-list.pdf'
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        page.insert_text((40, 60), '前言........1', fontname='china-s', fontsize=10)
        page.insert_text((40, 75), '敬告用户........2', fontname='china-s', fontsize=10)
        page.insert_text((40, 120), '1. 请按规定进行车辆', fontname='china-s', fontsize=10)
        page.insert_text((54, 135), '保养和维护。', fontname='china-s', fontsize=10)
        page.insert_text((40, 160), '2. 下一条', fontname='china-s', fontsize=10)
        doc.save(source)
    sources = [b['source'] for b in page_blocks(source, 0)]
    assert '前言........1' in sources
    assert '敬告用户........2' in sources
    assert '1. 请按规定进行车辆\n保养和维护。' in sources
    assert '2. 下一条' in sources


def test_toc_generated_leaders_cannot_wrap_or_change_page_numbers(tmp_path):
    source, output = tmp_path / 'toc.pdf', tmp_path / 'translated-toc.pdf'
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        page.insert_text((40, 60), '维护保养........................169', fontname='china-s', fontsize=10)
        page.insert_text((40, 75), '车辆清洁........................170', fontname='china-s', fontsize=10)
        doc.save(source)
    blocks = page_blocks(source, 0)
    for block in blocks:
        block['text'] = ('Maintenance' if '维护' in block['source'] else 'Vehicle Cleaning') + '.' * 150 + ' 999'
    assert render_translation(source, output, [{'page': 1, 'blocks': blocks}]) == []
    with pdf.open(output) as doc:
        lines = [line for b in doc[0].get_text('dict')['blocks'] if b['type'] == 0 for line in b['lines']]
        assert len(lines) == 2
        text = doc[0].get_text()
        assert '169' in text and '170' in text and '999' not in text
        assert lines[0]['bbox'][3] < lines[1]['bbox'][1]


def test_short_labels_may_shrink_below_body_text_floor():
    from app.modules.manual_pdf import _minimum_font_size
    assert _minimum_font_size("标识", 10, {}) == 3.0
    assert _minimum_font_size("长" * 40, 10, {}) == 4.0  # dense paragraph keeps more shrink room
    assert _minimum_font_size("这是一段普通正文内容用于测试字号下限的行为", 10, {}) == 6
    assert _minimum_font_size("这是一段普通正文内容用于测试字号下限的行为", 10, {"font": True}) == 5


def test_short_label_blocked_by_diagram_is_still_translated(tmp_path):
    from app.modules.manual_pdf import page_blocks, render_translation
    source, output = tmp_path / "label.pdf", tmp_path / "label-out.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        page.insert_text((40, 60), "标识", fontname="china-s", fontsize=10)
        # A diagram right next to the label blocks horizontal expansion.
        page.draw_rect(pdf.Rect(60, 45, 300, 80), color=None, fill=(0.9, 0.9, 0.9))
        doc.save(source)
    blocks = page_blocks(source, 0)
    label = next(block for block in blocks if "标识" in block["source"])
    label["text"] = "Индикатор"
    issues = render_translation(source, output, [{"page": 1, "blocks": [label]}])
    with pdf.open(output) as doc:
        text = doc[0].get_text()
    assert "Индикатор" in text and "标识" not in text
    assert not any(issue["title"] == "译文超出原文本框" for issue in issues)


def test_label_too_long_for_box_shrinks_until_translated(tmp_path):
    from app.modules.manual_pdf import page_blocks, render_translation
    source, output = tmp_path / "note.pdf", tmp_path / "note-out.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        page.insert_text((40, 60), "标识", fontname="china-s", fontsize=10)
        page.draw_rect(pdf.Rect(60, 45, 300, 80), color=None, fill=(0.9, 0.9, 0.9))
        doc.save(source)
    blocks = page_blocks(source, 0)
    label = next(block for block in blocks if "标识" in block["source"])
    label["text"] = "Перевод " * 60
    issues = render_translation(source, output, [{"page": 1, "blocks": [label]}])
    with pdf.open(output) as doc:
        text = doc[0].get_text()
    assert "标识" not in text
    assert "Перевод" in text
    assert any(issue["title"] == "译文低于可读字号回填" for issue in issues)


def test_preserve_block_is_not_rendered(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "output.pdf"
    with pdf.open() as document:
        page = document.new_page(width=420, height=595)
        page.insert_text((40, 60), "原始标题", fontname="china-s", fontsize=12)
        document.save(source)
    blocks = page_blocks(source, 0)
    blocks[0]["text"] = "Translated title"
    blocks[0]["disposition"] = "preserve"
    render_translation(source, output, [{"page": 1, "blocks": blocks}], {})
    with pdf.open(output) as translated:
        text = translated[0].get_text()
    assert "Translated title" not in text
    assert "原始标题" in text


def test_same_cell_continuation_lines_join_with_indent(tmp_path):
    from app.modules.document_structure import _joinable
    first = {"bbox": [50, 50, 150, 60], "role": "table_cell", "font_size": 10,
             "table": {"id": "t", "row": 1, "column": 1}, "source": "ACC",
             "layout_column": None, "rotation": 0, "bold": False, "color": "#000000"}
    second = {**first, "bbox": [40, 61, 160, 71], "source": "激活车速指示灯"}
    assert _joinable(first, second, []) is True
    other_cell = {**second, "table": {"id": "t", "row": 2, "column": 1}}
    assert _joinable(first, other_cell, []) is False


def test_table_font_shrinks_uniformly_until_every_cell_fits(tmp_path):
    from app.modules import manual_pdf
    source = tmp_path / "table.pdf"
    with pdf.open() as document:
        document.new_page(width=400, height=300)
        document.save(source)
    with pdf.open(source) as document:
        page = document.load_page(0)
        cells = [
            {"text": "Short label", "source": "短", "font_size": 9.5,
             "table": {"id": "t", "bbox": [10, 10, 60, 40]}},
            {"text": "A much longer translated cell text that cannot fit at 9.5pt",
             "source": "很长的一段原文", "font_size": 9.5,
             "table": {"id": "t", "bbox": [70, 10, 120, 40]}},
        ]
        fonts = manual_pdf._table_fonts(cells, page, pdf)
    assert fonts["t"] < 9.5
    assert fonts["t"] >= 1.0


def test_body_continuation_line_with_tiny_x_jitter_joins():
    from app.modules.document_structure import _joinable
    first = {"bbox": [39.685001, 57.104, 378.552, 68.149], "role": "body",
             "font_size": 9.4645, "table": None, "layout_column": None,
             "rotation": 0, "bold": False, "color": "#000000"}
    second = {**first, "bbox": [39.675533, 72.692, 200.572, 83.737],
              "source": "保养的正确方法，充分享受驾驶乐趣。"}
    assert _joinable(first, second, []) is True
