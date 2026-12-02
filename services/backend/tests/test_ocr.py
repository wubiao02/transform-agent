from types import SimpleNamespace

import pymupdf as pdf
import pytest

from app.modules import alibaba_ocr, manual_pdf


LAYOUT = {
    "uniqueId": "layout-1",
    "text": "AIRBAG",
    "type": "text",
    "layoutConf": 0.93,
    "pos": [{"x": 100, "y": 50}, {"x": 300, "y": 50},
            {"x": 300, "y": 100}, {"x": 100, "y": 100}],
}


def scanned_label(path):
    with pdf.open() as original:
        page = original.new_page(width=300, height=200)
        page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
        page.insert_text((45, 85), "AIRBAG", fontname="helv", fontsize=28)
        pixmap = page.get_pixmap(matrix=pdf.Matrix(2, 2), alpha=False)
        scanned = pdf.open()
        image_page = scanned.new_page(width=300, height=200)
        image_page.insert_image(image_page.rect, stream=pixmap.tobytes("png"))
        scanned.save(path)


def make_source(path, pages=1):
    with pdf.open() as document:
        for index in range(pages):
            page = document.new_page(width=300, height=200)
            page.insert_text((20, 40), f"page {index + 1}")
        document.save(path)


class FakeDocMindClient:
    def __init__(self, layouts=None, confidence=0.93, status="success"):
        self.layouts = layouts if layouts is not None else [LAYOUT]
        self.confidence = confidence
        self.status = status
        self.submit_count = 0
        self.request = None

    def submit_doc_parser_job_advance(self, request, runtime):
        self.submit_count += 1
        self.request = request
        return SimpleNamespace(body=SimpleNamespace(data=SimpleNamespace(id="mock-task")))

    def query_doc_parser_status(self, request):
        return SimpleNamespace(body=SimpleNamespace(data=SimpleNamespace(
            status=self.status,
            output_format_result=[SimpleNamespace(
                output_type="pageImage",
                pages=[SimpleNamespace(page_id_cur_doc=0, image_width=600, image_height=400)],
            )],
        )))

    def get_doc_parser_result(self, request):
        return SimpleNamespace(body=SimpleNamespace(data={"layouts": self.layouts}))


def mock_client(monkeypatch, client):
    from alibabacloud_tea_util import models as util_models
    monkeypatch.setattr(alibaba_ocr, "_create_client", lambda: (client, util_models))
    alibaba_ocr.clear_cache()


def test_docmind_vlm_submission_maps_confidence_and_positions(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    client = FakeDocMindClient()
    mock_client(monkeypatch, client)

    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    block = blocks[0]
    assert block["source"] == "AIRBAG"
    assert block["bbox"] == [50, 25, 150, 50]
    assert block["ocr_evidence"][0]["engine"] == "aliyun_docmind_vlm"
    assert block["ocr_evidence"][0]["confidence"] == 93.0
    assert block["disposition"] == "translate"
    assert client.request.page_index == "1-1"
    assert client.request.llm_enhancement is True
    assert client.request.enhancement_mode == "VLM"
    assert client.request.output_format == ["visualLayoutInfo"]


class CapturingDocMindClient(FakeDocMindClient):
    def submit_doc_parser_job_advance(self, request, runtime):
        self.uploaded = request.file_url_object.read()
        request.file_url_object.seek(0)
        return super().submit_doc_parser_job_advance(request, runtime)


def test_docmind_uploads_single_page_for_arbitrary_page_index(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source, pages=4)
    client = CapturingDocMindClient()
    mock_client(monkeypatch, client)

    alibaba_ocr.ocr_lines(source, 2, 3, pdf.Rect(0, 0, 300, 200))

    assert client.request.page_index == "1-1"
    with pdf.open(stream=client.uploaded, filetype="pdf") as uploaded:
        assert len(uploaded) == 1
        assert uploaded[0].rect == pdf.Rect(0, 0, 300, 200)


def test_docmind_wireless_table_layout_keeps_row_column_and_cell_text():
    table = {
        "type": "table", "uniqueId": "grid-1", "numRow": 2, "numCol": 2,
        "pos": [{"x": 10, "y": 20}, {"x": 210, "y": 20},
                {"x": 210, "y": 120}, {"x": 10, "y": 120}],
        "cells": [
            {"ysc": 0, "yec": 0, "xsc": 0, "xec": 0,
             "layouts": [{"text": "Parameter"}]},
            {"ysc": 0, "yec": 0, "xsc": 1, "xec": 1,
             "layouts": [{"text": "Front"}]},
            {"ysc": 1, "yec": 1, "xsc": 0, "xec": 0,
             "layouts": [{"text": "Tyre pressure"}]},
            {"ysc": 1, "yec": 1, "xsc": 1, "xec": 1,
             "layouts": [{"text": "2.4 bar"}]},
        ],
    }

    structures = alibaba_ocr._to_table_structures([table], 3, pdf.Rect(0, 0, 300, 200), 300, 200)

    assert structures == [{
        "id": "p3-docmind-table-grid-1", "bbox": [10, 20, 210, 120],
        "row_count": 2, "column_count": 2,
        "cells": [
            {"row": 0, "column": 0, "source": "Parameter"},
            {"row": 0, "column": 1, "source": "Front"},
            {"row": 1, "column": 0, "source": "Tyre pressure"},
            {"row": 1, "column": 1, "source": "2.4 bar"},
        ], "engine": "aliyun_docmind_vlm",
    }]


def test_docmind_merged_table_cell_is_not_flattened():
    table = {
        "type": "table", "numRow": 1, "numCol": 2,
        "pos": [[0, 0], [200, 0], [200, 100], [0, 100]],
        "cells": [{"ysc": 0, "yec": 0, "xsc": 0, "xec": 1,
                   "layouts": [{"text": "Merged header"}]}],
    }

    assert alibaba_ocr._to_table_structures([table], 1, pdf.Rect(0, 0, 200, 100), 200, 100) == []


def test_docmind_low_confidence_is_preserved(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    client = FakeDocMindClient()
    client.layouts = [{**LAYOUT, "layoutConf": 0.61}]
    mock_client(monkeypatch, client)

    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    assert blocks[0]["ocr_evidence"][0]["confidence"] == 61.0
    assert blocks[0]["disposition"] == "preserve"


def test_docmind_missing_confidence_is_preserved(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    client = FakeDocMindClient()
    client.layouts = [{key: value for key, value in LAYOUT.items() if key != "layoutConf"}]
    mock_client(monkeypatch, client)

    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    evidence = blocks[0]["ocr_evidence"][0]
    assert evidence["confidence_available"] is False
    assert blocks[0]["disposition"] == "preserve"


def test_docmind_overlarge_layout_box_is_preserved(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    client = FakeDocMindClient()
    client.layouts = [{**LAYOUT, "pos": [{"x": 0, "y": 0}, {"x": 600, "y": 0},
                                          {"x": 600, "y": 400}, {"x": 0, "y": 400}]}]
    mock_client(monkeypatch, client)
    monkeypatch.setattr(alibaba_ocr, "_detect_text_boxes", lambda *args: [])

    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    assert blocks[0]["ocr_evidence"][0]["bbox_too_large"] is True
    assert blocks[0]["disposition"] == "preserve"


def test_docmind_overlarge_box_is_refined_by_unique_detection_box(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    large_layout = {**LAYOUT, "pos": [{"x": 0, "y": 0}, {"x": 600, "y": 0},
                                        {"x": 600, "y": 400}, {"x": 0, "y": 400}]}
    client = FakeDocMindClient(layouts=[large_layout])
    mock_client(monkeypatch, client)
    monkeypatch.setattr(alibaba_ocr, "_detect_text_boxes",
                        lambda *args: [([50, 70, 100, 80], 0.94)])

    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    block = blocks[0]
    evidence = block["ocr_evidence"][0]
    assert block["bbox"] == [50, 70, 100, 80]
    assert block["spans"][0]["bbox"] == block["bbox"]
    assert block["disposition"] == "translate"
    assert evidence["bbox_too_large"] is False
    assert evidence["bbox_refined"] is True
    assert evidence["bbox_before_refinement"] == [0, 0, 300, 200]
    assert evidence["bbox_refinement_engine"] == "paddleocr_pp_ocrv5_mobile_det"
    assert evidence["detector_score"] == 0.94


def test_docmind_overlarge_box_with_ambiguous_detection_is_preserved(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    large_layout = {**LAYOUT, "pos": [{"x": 0, "y": 0}, {"x": 600, "y": 0},
                                        {"x": 600, "y": 400}, {"x": 0, "y": 400}]}
    client = FakeDocMindClient(layouts=[large_layout])
    mock_client(monkeypatch, client)
    monkeypatch.setattr(alibaba_ocr, "_detect_text_boxes", lambda *args: [
        ([30, 70, 80, 80], 0.94), ([220, 70, 270, 80], 0.93),
    ])

    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    assert blocks[0]["bbox"] == [0, 0, 300, 200]
    assert blocks[0]["ocr_evidence"][0]["bbox_refinement_status"] == "ambiguous"
    assert blocks[0]["disposition"] == "preserve"


def test_docmind_overlarge_box_is_preserved_when_detector_fails(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    large_layout = {**LAYOUT, "pos": [{"x": 0, "y": 0}, {"x": 600, "y": 0},
                                        {"x": 600, "y": 400}, {"x": 0, "y": 400}]}
    client = FakeDocMindClient(layouts=[large_layout])
    mock_client(monkeypatch, client)

    def fail_detection(*args):
        raise RuntimeError("detector unavailable")

    monkeypatch.setattr(alibaba_ocr, "_detect_text_boxes", fail_detection)
    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    assert blocks[0]["bbox"] == [0, 0, 300, 200]
    assert blocks[0]["ocr_evidence"][0]["bbox_refinement_status"] == "unavailable"
    assert blocks[0]["disposition"] == "preserve"


def test_fine_box_does_not_bypass_missing_vlm_confidence(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    large_layout = {key: value for key, value in LAYOUT.items() if key != "layoutConf"}
    large_layout["pos"] = [{"x": 0, "y": 0}, {"x": 600, "y": 0},
                           {"x": 600, "y": 400}, {"x": 0, "y": 400}]
    client = FakeDocMindClient(layouts=[large_layout])
    mock_client(monkeypatch, client)
    monkeypatch.setattr(alibaba_ocr, "_detect_text_boxes",
                        lambda *args: [([50, 70, 100, 80], 0.94)])

    blocks = alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    assert blocks[0]["ocr_evidence"][0]["bbox_refined"] is True
    assert blocks[0]["disposition"] == "preserve"


def test_docmind_page_result_is_cached_by_source_version(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    client = FakeDocMindClient()
    mock_client(monkeypatch, client)

    alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))
    alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))

    assert client.submit_count == 1


def test_docmind_missing_page_dimensions_fails_closed():
    status = SimpleNamespace(output_format_result=[])
    with pytest.raises(RuntimeError, match="没有返回页面尺寸"):
        alibaba_ocr._page_image_dimensions(status, 0)


def test_docmind_failed_job_returns_clear_error(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    make_source(source)
    client = FakeDocMindClient(status="Fail")
    mock_client(monkeypatch, client)

    with pytest.raises(RuntimeError, match="解析任务失败"):
        alibaba_ocr.ocr_lines(source, 0, 1, pdf.Rect(0, 0, 300, 200))


def test_image_only_pdf_is_accepted_and_docmind_evidence_keeps_coordinates(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    scanned_label(source)
    recognized = [{
        "id": "p1-docmind-layout-1", "page": 1, "page_height": 200,
        "source": "AIRBAG", "bbox": [50, 25, 150, 50], "font_size": 25,
        "color": "#000000", "bold": False, "rotation": 0,
        "spans": [{"text": "AIRBAG", "bbox": [50, 25, 150, 50],
                   "font": "AlibabaDocMindVLM", "size": 25, "flags": 0, "color": 0}],
        "ocr_only": True, "disposition": "translate",
        "ocr_evidence": [{"engine": "aliyun_docmind_vlm", "language": "auto",
                          "confidence": 93.0, "text": "AIRBAG", "bbox": [50, 25, 150, 50],
                          "duplicate": False}],
    }]
    monkeypatch.setattr(manual_pdf, "_ocr_lines", lambda *args: recognized)

    assert manual_pdf.inspect_pdf(source) == 1
    blocks = manual_pdf.page_blocks(source, 0)
    block = next(item for item in blocks if item["source"] == "AIRBAG")
    assert block["ocr_evidence"][0]["engine"] == "aliyun_docmind_vlm"
    assert block["ocr_evidence"][0]["confidence"] == 93.0
    assert block["ocr_evidence"][0]["bbox"] == block["bbox"]
    assert block["disposition"] == "translate"
    assert any("译文替换" in note for note in block["structure_notes"])


def test_page_blocks_reviews_missing_confidence_in_docmind_output(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    scanned_label(source)
    client = FakeDocMindClient(layouts=[{key: value for key, value in LAYOUT.items()
                                        if key != "layoutConf"}])
    mock_client(monkeypatch, client)

    blocks = manual_pdf.page_blocks(source, 0)

    block = next(item for item in blocks if item["source"] == "AIRBAG")
    assert block["disposition"] == "preserve"
    assert any("未返回版面置信度" in note for note in block["structure_notes"])


def test_page_blocks_reviews_overlarge_docmind_text_bounds(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    scanned_label(source)
    large_layout = {**LAYOUT, "pos": [{"x": 0, "y": 0}, {"x": 600, "y": 0},
                                        {"x": 600, "y": 400}, {"x": 0, "y": 400}]}
    client = FakeDocMindClient(layouts=[large_layout])
    mock_client(monkeypatch, client)
    monkeypatch.setattr(alibaba_ocr, "_detect_text_boxes", lambda *args: [])

    blocks = manual_pdf.page_blocks(source, 0)

    block = next(item for item in blocks if item["source"] == "AIRBAG")
    assert block["disposition"] == "preserve"
    assert any("范围过大" in note for note in block["structure_notes"])


def test_page_blocks_reports_successful_local_box_refinement(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    scanned_label(source)
    large_layout = {**LAYOUT, "pos": [{"x": 0, "y": 0}, {"x": 600, "y": 0},
                                        {"x": 600, "y": 400}, {"x": 0, "y": 400}]}
    client = FakeDocMindClient(layouts=[large_layout])
    mock_client(monkeypatch, client)
    monkeypatch.setattr(alibaba_ocr, "_detect_text_boxes",
                        lambda *args: [([50, 70, 100, 80], 0.94)])

    blocks = manual_pdf.page_blocks(source, 0)

    block = next(item for item in blocks if item["source"] == "AIRBAG")
    assert block["bbox"] == [50, 70, 100, 80]
    assert block["disposition"] == "translate"
    assert any("PaddleOCR 文字检测细化" in note for note in block["structure_notes"])


def test_matching_vlm_over_text_layer_is_deduplicated_and_auditable():
    native = [{"id": "native-1", "source": "Printed text", "bbox": [10, 10, 110, 30]}]
    recognized = [{"id": "ocr-1", "source": "Printed text", "bbox": [10, 10, 110, 30],
                   "ocr_evidence": [{"engine": "aliyun_docmind_vlm", "confidence": 95,
                                     "text": "Printed text"}]}]

    manual_pdf._merge_ocr_lines(native, recognized, pdf)

    assert len(native) == 1
    assert native[0]["ocr_evidence"][0]["duplicate"] is True


def test_overlapping_but_different_vlm_text_is_kept_for_review():
    native = [{"id": "native-1", "source": "Printed text", "bbox": [10, 10, 110, 30]}]
    recognized = [{"id": "ocr-1", "source": "Other wording", "bbox": [10, 10, 110, 30],
                   "ocr_evidence": [{"engine": "aliyun_docmind_vlm", "confidence": 72,
                                     "text": "Other wording"}]}]

    manual_pdf._merge_ocr_lines(native, recognized, pdf)

    assert len(native) == 2
    assert native[1]["ocr_evidence"][0]["overlap_conflict"] is True
    assert native[1]["disposition"] == "preserve"


def test_partial_bbox_overlap_does_not_suppress_vlm_text():
    native = [{"id": "native-1", "source": "Printed text", "bbox": [10, 10, 110, 30]}]
    recognized = [{"id": "ocr-1", "source": "Printed text", "bbox": [60, 10, 160, 30],
                   "ocr_evidence": [{"engine": "aliyun_docmind_vlm", "confidence": 90,
                                     "text": "Printed text"}]}]

    manual_pdf._merge_ocr_lines(native, recognized, pdf)

    assert len(native) == 2
    assert native[1]["ocr_evidence"][0]["duplicate"] is False


def test_translated_ocr_replaces_image_text_and_preserves_unrelated_art(tmp_path):
    source, output = tmp_path / "scan-label.pdf", tmp_path / "translated-label.pdf"
    scanned_label(source)
    bounds = [45, 60, 150, 95]
    before = manual_pdf.page_image(source, 1)

    assert manual_pdf.render_translation(source, output, [{"page": 1, "blocks": [{
        "source": "AIRBAG", "text": "囊", "bbox": bounds, "font_size": 18,
        "color": "#000000", "bold": False, "rotation": 0, "ocr_only": True,
    }]}]) == []
    with pdf.open(output) as translated, pdf.open(source) as original:
        assert "囊" in translated[0].get_text()
        original_pixels = original[0].get_pixmap(
            matrix=pdf.Matrix(2, 2), clip=pdf.Rect(bounds), alpha=False
        )
        translated_pixels = translated[0].get_pixmap(
            matrix=pdf.Matrix(2, 2), clip=pdf.Rect(bounds), alpha=False
        )
        assert original_pixels.samples != translated_pixels.samples


def test_complex_image_background_is_left_unchanged_with_review_issue(tmp_path):
    source, output = tmp_path / "busy-label.pdf", tmp_path / "busy-output.pdf"
    with pdf.open() as original:
        page = original.new_page(width=300, height=200)
        for row, y in enumerate(range(50, 96, 5)):
            for column, x in enumerate(range(35, 125, 5)):
                color = ((.1, .4, .8), (.9, .75, .1))[(row + column) % 2]
                page.draw_rect(pdf.Rect(x, y, x + 5, y + 5), color=None, fill=color)
        page.insert_text((40, 80), "SOURCE", fontname="helv", fontsize=18)
        pixels = page.get_pixmap(matrix=pdf.Matrix(2, 2), alpha=False)
        scanned = pdf.open()
        image_page = scanned.new_page(width=300, height=200)
        image_page.insert_image(image_page.rect, stream=pixels.tobytes("png"))
        scanned.save(source)
    bounds = [38, 60, 130, 84]
    with pdf.open(source) as original:
        before = original[0].get_pixmap(
            matrix=pdf.Matrix(2, 2), clip=pdf.Rect(bounds), alpha=False
        ).samples

    issues = manual_pdf.render_translation(source, output, [{"page": 1, "blocks": [{
        "source": "SOURCE", "text": "译文", "bbox": bounds, "font_size": 18,
        "color": "#000000", "bold": False, "rotation": 0, "ocr_only": True,
    }]}])

    assert len(issues) == 1 and issues[0]["title"] == "图片背景复杂，未自动替换文字"
    with pdf.open(output) as translated:
        assert translated[0].get_text() == ""
        after = translated[0].get_pixmap(
            matrix=pdf.Matrix(2, 2), clip=pdf.Rect(bounds), alpha=False
        ).samples
        assert after == before


def test_docmind_required_only_resolves_regions_without_native_text():
    page = pdf.Rect(0, 0, 400, 600)
    native = [{"bbox": [40, 40, 200, 80]}]
    logo = [{"bbox": [10, 10, 30, 30]}]
    big_image = [{"bbox": [40, 200, 360, 500]}]
    assert manual_pdf._docmind_required([], [], page) is True
    assert manual_pdf._docmind_required(native, logo, page) is False
    assert manual_pdf._docmind_required(native, big_image, page) is True
    native_inside = native + [{"bbox": [60, 250, 200, 270]}]
    assert manual_pdf._docmind_required(native_inside, big_image, page) is False


def test_text_page_with_logo_skips_docmind(tmp_path, monkeypatch):
    source = tmp_path / "text-page.pdf"
    with pdf.open() as document:
        page = document.new_page(width=420, height=595)
        page.insert_text((40, 60), "正文内容", fontname="china-s", fontsize=12)
        pixels = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 40, 30), False)
        pixels.clear_with(200)
        page.insert_image(pdf.Rect(360, 20, 400, 50), pixmap=pixels)
        document.save(source)
    calls = []
    monkeypatch.setattr(manual_pdf, "_ocr_lines", lambda *args: calls.append("ocr") or [])
    monkeypatch.setattr(manual_pdf, "_table_structures", lambda *args: calls.append("table") or [])
    manual_pdf.page_blocks(source, 0)
    assert calls == []
