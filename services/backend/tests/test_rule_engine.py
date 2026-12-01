from app.modules.rule_engine import check_block, check_page


def types(findings):
    return {finding["type"] for finding in findings}


def test_numeric_and_placeholder_are_word_findings():
    findings = check_block("长按 5 秒后松开", "按住 لمدة 3 ثوانٍ ثم حرر", page=1, segment=0)
    assert "数字单位" in types(findings)
    assert all(finding["tier"] in ("词", "单元") for finding in findings)

    findings = check_block("{{name}} 设置", "الإعداد", page=1, segment=1)
    assert "标记" in types(findings)


def test_glossary_term_missing_and_forbidden():
    terms = [{"source": "电池", "target": "البطارية", "forbidden": "بطارية"}]
    findings = check_block("检查电池状态", "افحص حالة البطارية", terms=terms, page=1, segment=2)
    assert "术语" in types(findings)


def test_negation_and_condition_loss_are_detected():
    findings = check_block("请勿打开车门", "Open the door.", target_language="en", page=1, segment=3)
    assert "否定" in types(findings)

    findings = check_block("如果车门未关，请关闭", "Close the door.", target_language="en", page=1, segment=4)
    assert "条件" in types(findings)


def test_numbering_count_mismatch():
    source = "1. 打开车门\n2. 关闭车门"
    findings = check_block(source, "1. Open the door.", target_language="en", page=1, segment=5)
    assert "编号" in types(findings)


def test_truncation_is_detected():
    findings = check_block("长按确认键5秒进行重置。", "Press and hold the confirm key",
                           target_language="en", page=1, segment=6)
    assert "截断" in types(findings)

    findings = check_block("设置名称", "اسم (setting", target_language="ar", page=1, segment=7)
    assert "截断" in types(findings)


def test_source_residue_and_language_mix():
    findings = check_block("打开车门", "دليل المستخدم 打开车门电动隐藏式门把手", target_language="ar",
                           page=1, segment=8)
    assert "原文残留" in types(findings)

    findings = check_block("افتح الباب", "Open the door by pressing the button", target_language="ar",
                           page=1, segment=9)
    assert "语言混入" in types(findings)


def test_length_anomaly():
    findings = check_block("请将车辆停放在安全区域", "停车", target_language="zh", page=1, segment=10)
    assert "长度异常" in types(findings)


def test_faithful_block_has_no_findings():
    findings = check_block("打开车门", "افتح الباب", target_language="ar", page=1, segment=11)
    assert findings == []


def test_page_rules_footer_out_of_bounds_and_ocr_only():
    record = {"page": 4, "blocks": [
        {"source": "打开车门", "text": "افتح الباب", "bbox": [10, 300, 200, 340], "page_height": 800},
        {"source": "长按确认键五秒即可完成车辆设置重置操作", "text": "اضغط مع الاستمرار على مفتاح التأكيد خمس ثوانٍ لإعادة ضبط إعدادات المركبة",
         "bbox": [10, 740, 200, 780], "page_height": 800},
        {"source": "AIRBAG", "text": "AIRBAG", "bbox": [10, 100, 200, 140],
         "page_height": 800, "ocr_only": True},
        {"source": "超出", "text": "خارج", "bbox": [10, 100, 200, 900], "page_height": 800},
    ]}
    findings = check_page(record)
    assert {"页脚", "图片文字", "版式"} <= types(findings)
    assert all(finding["tier"] == "页面" for finding in findings)


def test_page_missing_translation_and_no_duplicate_findings():
    record = {"page": 5, "blocks": [
        {"source": "打开车门", "text": "", "bbox": [10, 300, 200, 340], "page_height": 800},
        {"source": "", "text": "", "bbox": [10, 350, 200, 380], "page_height": 800},
    ]}
    findings = check_page(record)
    assert [finding["type"] for finding in findings] == ["缺译"]


def test_findings_are_stable_and_do_not_modify_text():
    source, text = "请勿打开车门。", "Open the door."
    first = check_block(source, text, target_language="en", page=2, segment=3)
    second = check_block(source, text, target_language="en", page=2, segment=3)
    assert first == second
    assert source == "请勿打开车门。" and text == "Open the door."
    assert all(finding["status"] == "pending" for finding in first)


def test_page_column_gap_is_detected():
    blocks = [
        {"source": "左栏一", "text": "العمود الأيسر", "bbox": [50, 100, 235, 140], "page_height": 800},
        {"source": "左栏二", "text": "العمود الأيسر أيضا", "bbox": [50, 150, 235, 190], "page_height": 800},
        {"source": "右栏一", "text": "العمود الأيمن", "bbox": [237, 100, 430, 140], "page_height": 800},
        {"source": "右栏二", "text": "العمود الأيمن أيضا", "bbox": [237, 150, 430, 190], "page_height": 800},
    ]
    findings = check_page({"page": 7, "blocks": blocks})
    assert "双栏间距过小" in {finding["title"] for finding in findings}


def test_page_coverage_shortfall_is_detected():
    blocks = [{"source": f"第{i}段", "text": "نص" if i < 4 else "",
               "bbox": [50, 100 + i * 40, 400, 130 + i * 40], "page_height": 800} for i in range(5)]
    findings = check_page({"page": 8, "blocks": blocks})
    assert "覆盖" in types(findings)
