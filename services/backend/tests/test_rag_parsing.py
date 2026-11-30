from io import BytesIO

from app.modules.rag_parsing import parse_knowledge_document


def test_markdown_parser_keeps_chapter_tables_and_image_separate():
    source = """# Safety
Airbag operation instructions.

| Fuse | Rating |
| --- | ---: |
| F1 | 10 A |

![AIRBAG layout](images/airbag.png)
"""
    blocks = parse_knowledge_document("manual.md", source.encode(), document_key="doc")
    assert [block.content_type for block in blocks] == ["text", "table", "image"]
    assert all(block.chapter_path == ("Safety",) for block in blocks)
    assert blocks[1].text == "| Fuse | Rating |\n| F1 | 10 A |"
    assert blocks[2].text == "AIRBAG layout"
    assert blocks[2].object_ref == "images/airbag.png"


def test_docx_parser_extracts_heading_and_table_rows():
    from docx import Document

    document = Document()
    document.add_heading("Brakes", level=1)
    document.add_paragraph("Use the specified fluid.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Fuse"
    table.cell(0, 1).text = "Rating"
    table.cell(1, 0).text = "F1"
    table.cell(1, 1).text = "10 A"
    stream = BytesIO()
    document.save(stream)

    blocks = parse_knowledge_document("manual.docx", stream.getvalue(), document_key="doc")
    assert [block.content_type for block in blocks] == ["text", "table"]
    assert blocks[0].chapter_path == ("Brakes",)
    assert "F1 | 10 A" in blocks[1].text


def test_pdf_parser_uses_outline_as_chapter_path_and_keeps_page_metadata():
    import fitz

    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Use only the prescribed brake fluid.")
    pdf.set_toc([[1, "Brake system", 1]])
    blocks = parse_knowledge_document("manual.pdf", pdf.tobytes(), document_key="doc")
    assert len(blocks) == 1
    assert blocks[0].chapter_path == ("Brake system",)
    assert blocks[0].page == 1
    assert "prescribed brake fluid" in blocks[0].text
    pdf.close()


def test_pdf_parser_reads_two_columns_in_column_order_and_drops_running_margins():
    import fitz

    pdf = fitz.open()
    for page_number in range(3):
        page = pdf.new_page(width=420, height=595)
        page.insert_text((250, 32), "Driving operation")
        page.insert_text((50, 120), f"Left {page_number} alpha")
        page.insert_text((50, 240), f"Left {page_number} beta")
        page.insert_text((50, 360), f"Left {page_number} gamma")
        page.insert_text((220, 120), f"Right {page_number} alpha")
        page.insert_text((220, 240), f"Right {page_number} beta")
        page.insert_text((220, 360), f"Right {page_number} gamma")
        page.insert_text((44, 570), f"{120 + page_number} | Driving operation")

    blocks = parse_knowledge_document("columns.pdf", pdf.tobytes(), document_key="columns")
    first_page = [block.text for block in blocks if block.page == 1]
    assert first_page == [
        "Left 0 alpha", "Left 0 beta", "Left 0 gamma",
        "Right 0 alpha", "Right 0 beta", "Right 0 gamma",
    ]
    assert all("Driving operation" not in block.text for block in blocks)
    pdf.close()


def test_pdf_parser_keeps_numbered_figure_labels_in_numeric_order():
    import fitz

    pdf = fitz.open()
    page = pdf.new_page(width=420, height=595)
    for number in range(1, 10):
        page.insert_text((50, 120 + number * 35), f"{number}. Label {number}")
    page.insert_text((220, 155), "10.Label 10")

    blocks = parse_knowledge_document("figure-legend.pdf", pdf.tobytes(), document_key="legend")
    labels = [block.text for block in blocks if block.text[:1].isdigit()]
    assert labels == [f"{number}. Label {number}" for number in range(1, 10)] + ["10.Label 10"]
    pdf.close()


def test_pdf_parser_applies_same_page_outline_entries_at_matching_body_headings():
    import fitz

    pdf = fitz.open()
    page = pdf.new_page(width=420, height=595)
    page.insert_text((72, 50), "Maintenance")
    page.insert_text((72, 72), "Battery maintenance")
    page.insert_text((72, 95), "Battery maintenance content")
    page.insert_text((72, 120), "Smart charging")
    page.insert_text((72, 143), "Smart charging content")
    page.insert_text((72, 168), "Wheels and tires")
    page.insert_text((72, 191), "Wheels and tires content")
    page.insert_text((72, 216), "Visual inspection")
    page.insert_text((72, 239), "Inspect the wheels regularly")
    pdf.set_toc([
        [1, "Maintenance", 1],
        [2, "Battery maintenance", 1],
        [3, "Smart charging", 1],
        [2, "Wheels and tires", 1],
        [3, "Visual inspection", 1],
    ])

    blocks = parse_knowledge_document("same-page-sections.pdf", pdf.tobytes(), document_key="same-page")
    by_text = {block.text: block.chapter_path for block in blocks}
    assert by_text["Battery maintenance content"] == ("Maintenance", "Battery maintenance")
    assert by_text["Smart charging content"] == ("Maintenance", "Battery maintenance", "Smart charging")
    assert by_text["Wheels and tires content"] == ("Maintenance", "Wheels and tires")
    assert by_text["Inspect the wheels regularly"] == ("Maintenance", "Wheels and tires", "Visual inspection")
    pdf.close()



def test_pdf_parser_drops_previous_sibling_subsection_before_next_page_heading():
    import fitz

    pdf = fitz.open()
    first = pdf.new_page(width=420, height=595)
    first.insert_text((72, 72), "Manual")
    first.insert_text((72, 100), "Seat belt")
    first.insert_text((72, 128), "Correct use")
    first.insert_text((72, 151), "Correct use instructions")
    second = pdf.new_page(width=420, height=595)
    second.insert_text((72, 72), "Seat belt reminder")
    second.insert_text((72, 110), "Precautions")
    second.insert_text((72, 133), "Precautions content")
    pdf.set_toc([
        [1, "Manual", 1],
        [2, "Seat belt", 1],
        [3, "Correct use", 1],
        [3, "Precautions", 2],
    ])

    blocks = parse_knowledge_document("sibling-sections.pdf", pdf.tobytes(), document_key="siblings")
    by_text = {block.text: block.chapter_path for block in blocks}
    assert by_text["Correct use instructions"] == ("Manual", "Seat belt", "Correct use")
    assert by_text["Seat belt reminder"] == ("Manual", "Seat belt")
    assert by_text["Precautions content"] == ("Manual", "Seat belt", "Precautions")
    pdf.close()


def test_pdf_parser_joins_hyphenated_words_split_across_text_blocks():
    import fitz

    pdf = fitz.open()
    page = pdf.new_page(width=420, height=595)
    page.insert_text((50, 100), "A luz indicadora de aviso de cinto de segu-")
    pixel = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 2, 2), False)
    pixel.clear_with(255)
    page.insert_image(fitz.Rect(240, 100, 250, 110), stream=pixel.tobytes("png"))
    page.insert_text((50, 113), "rança não afivelado está localizada na tela central.")

    blocks = parse_knowledge_document("hyphenated-word.pdf", pdf.tobytes(), document_key="hyphen")
    text = "\n".join(block.text for block in blocks)
    assert "cinto de segurança não afivelado" in text
    assert "segu-" not in text
    assert any(block.content_type == "image" for block in blocks)
    pdf.close()


def test_pdf_parser_keeps_context_across_an_uncaptioned_image():
    import fitz

    pdf = fitz.open()
    page = pdf.new_page(width=420, height=595)
    page.insert_text((50, 100), "O indicador está localizado na")
    pixel = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 2, 2), False)
    pixel.clear_with(255)
    page.insert_image(fitz.Rect(51, 103, 53, 105), stream=pixel.tobytes("png"))
    page.insert_text((50, 113), "tela central; essa luz indica o estado do cinto.")

    blocks = parse_knowledge_document("image-gap.pdf", pdf.tobytes(), document_key="image-gap")
    text_blocks = [block for block in blocks if block.content_type == "text"]
    image_blocks = [block for block in blocks if block.content_type == "image"]

    assert len(text_blocks) == 1
    assert "O indicador está localizado na\ntela central" in text_blocks[0].text
    assert "essa luz indica o estado do cinto" in text_blocks[0].text
    assert len(image_blocks) == 1
    assert image_blocks[0].text == ""
    pdf.close()


def test_pdf_parser_joins_line_wrapped_hyphen_without_changing_inline_hyphens():
    import fitz

    pdf = fitz.open()
    page = pdf.new_page(width=420, height=595)
    page.insert_textbox((40, 40, 380, 100), "A luz indicadora de segu-\nrança está ligada.")
    page.insert_text((50, 130), "Use o sistema anti-lock conforme indicado.")

    blocks = parse_knowledge_document("wrapped-hyphen.pdf", pdf.tobytes(), document_key="wrapped")
    text = "\n".join(block.text for block in blocks)
    assert "segurança está ligada" in text
    assert "anti-lock" in text
    pdf.close()



def test_pdf_parser_joins_hyphenated_bullet_with_indented_continuation_without_crossing_columns():
    import fitz
    from app.modules.rag_parsing import _join_pdf_hyphenated_fragments

    left = fitz.Rect(43.7, 116.6, 192.5, 127.2)
    continuation = fitz.Rect(51.6, 129.8, 195.7, 140.4)
    last_line = fitz.Rect(51.6, 142.9, 186.3, 153.5)
    other_column = fitz.Rect(228.8, 129.8, 367.8, 140.4)
    elements = [
        (left.y0, left.x0, left.x1, left.y1, "text",
         "• Sempre que o veículo estiver em movi-", left),
        (continuation.y0, continuation.x0, continuation.x1, continuation.y1, "text",
         "mento, todos devem usar o cinto de se-", continuation),
        (last_line.y0, last_line.x0, last_line.x1, last_line.y1, "text",
         "gurança. Isso reduz os ferimentos.", last_line),
        (other_column.y0, other_column.x0, other_column.x1, other_column.y1, "text",
         "Text from another column.", other_column),
    ]

    result = _join_pdf_hyphenated_fragments(elements)

    assert len(result) == 2
    assert "movimento, todos devem usar o cinto de segurança" in result[0][5]
    assert result[1][5] == "Text from another column."


def test_pdf_parser_joins_open_sentence_across_adjacent_text_blocks():
    import fitz
    from app.modules.rag_parsing import _join_pdf_hyphenated_fragments

    left = fitz.Rect(50, 100, 320, 110)
    right = fitz.Rect(50, 113, 320, 123)
    elements = [
        (left.y0, left.x0, left.x1, left.y1, "text", "O indicador está localizado na", left),
        (right.y0, right.x0, right.x1, right.y1, "text",
         "tela central; essa luz indica o estado do cinto.", right),
    ]

    result = _join_pdf_hyphenated_fragments(elements)

    assert len(result) == 1
    assert result[0][5] == (
        "O indicador está localizado na\n"
        "tela central; essa luz indica o estado do cinto."
    )


def test_pdf_parser_keeps_completed_adjacent_sentences_separate():
    import fitz
    from app.modules.rag_parsing import _join_pdf_hyphenated_fragments

    left = fitz.Rect(50, 100, 320, 110)
    right = fitz.Rect(50, 113, 320, 123)
    elements = [
        (left.y0, left.x0, left.x1, left.y1, "text", "O aviso do sistema está ativo.", left),
        (right.y0, right.x0, right.x1, right.y1, "text",
         "Verifique o fluido de freio.", right),
    ]

    result = _join_pdf_hyphenated_fragments(elements)

    assert [element[5] for element in result] == [
        "O aviso do sistema está ativo.",
        "Verifique o fluido de freio.",
    ]



def test_pdf_parser_keeps_adjacent_table_of_contents_entries_separate():
    import fitz
    from app.modules.rag_parsing import _join_pdf_hyphenated_fragments

    left = fitz.Rect(50, 100, 320, 110)
    right = fitz.Rect(50, 113, 320, 123)
    entries = [
        (left.y0, left.x0, left.x1, left.y1, "text", "欢迎使用.................................... 1", left),
        (right.y0, right.x0, right.x1, right.y1, "text", "前言............................................... 1", right),
    ]

    result = _join_pdf_hyphenated_fragments(entries)

    assert [entry[5] for entry in result] == [entry[5] for entry in entries]



def test_pdf_parser_joins_adjacent_cjk_fragments_without_whitespace():
    import fitz
    from app.modules.rag_parsing import _join_pdf_hyphenated_fragments

    left = fitz.Rect(50, 100, 320, 110)
    right = fitz.Rect(50, 113, 320, 123)
    elements = [
        (left.y0, left.x0, left.x1, left.y1, "text", "本使用说明书适用于B30系列车型。首", left),
        (right.y0, right.x0, right.x1, right.y1, "text", "次使用车辆前，请仔细阅读。", right),
    ]

    result = _join_pdf_hyphenated_fragments(elements)

    assert len(result) == 1
    assert result[0][5] == "本使用说明书适用于B30系列车型。首次使用车辆前，请仔细阅读。"
