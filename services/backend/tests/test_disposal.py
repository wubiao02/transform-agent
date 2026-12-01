from app.integrations.model_gateway import ModelError
from app.modules import disposal


def page_with(source, text, page=1):
    return {"page": page, "blocks": [{"source": source, "text": text,
                                      "bbox": [10, 10, 500, 100], "page_height": 800, "font_size": 12}]}


def test_batch_repair_writes_back_and_clears_findings(monkeypatch):
    calls = []

    def review(messages, schema):
        calls.append(1)
        return {"translations": [{"index": 0, "translation": "Hold for 2 seconds.", "reason": "fixed"}]}

    monkeypatch.setattr(disposal, "review_json", review)
    pages, issues, repaired = disposal.dispose_pages(
        [page_with("长按2秒", "Hold for 3 seconds.")], terms=[], source_language="zh", target_language="en")

    block = pages[0]["blocks"][0]
    assert block["text"] == "Hold for 2 seconds."
    assert block["rule_review"]["status"] == "fixed"
    assert issues == [] and repaired == 1 and calls == [1]


def test_failed_repair_keeps_original_and_marks_pending(monkeypatch):
    def review(messages, schema):
        return {"translations": [{"index": 0, "translation": "Hold for 9 seconds.", "reason": "wrong"}]}

    monkeypatch.setattr(disposal, "review_json", review)
    pages, issues, repaired = disposal.dispose_pages(
        [page_with("长按2秒", "Hold for 3 seconds.")], terms=[], source_language="zh", target_language="en")

    block = pages[0]["blocks"][0]
    assert block["text"] == "Hold for 3 seconds."  # never publish a failed correction
    assert block["rule_review"]["status"] == "pending"
    assert repaired == 0
    assert any(issue["type"] == "数字单位" and issue["status"] == "pending" for issue in issues)


def test_model_failure_marks_pending_without_crashing(monkeypatch):
    def review(messages, schema):
        raise ModelError("offline")

    monkeypatch.setattr(disposal, "review_json", review)
    pages, issues, repaired = disposal.dispose_pages(
        [page_with("长按2秒", "Hold for 3 seconds.")], terms=[], source_language="zh", target_language="en")

    assert pages[0]["blocks"][0]["text"] == "Hold for 3 seconds."
    assert pages[0]["blocks"][0]["rule_review"]["status"] == "pending"
    assert repaired == 0 and issues


def test_forbidden_term_is_fixed_locally_without_model(monkeypatch):
    def review(messages, schema):
        raise AssertionError("deterministic fixes must not call the model")

    monkeypatch.setattr(disposal, "review_json", review)
    terms = [{"source": "电池", "target": "البطارية", "forbidden": "أكمام"}]
    pages, issues, repaired = disposal.dispose_pages(
        [page_with("检查电池状态", "افحص حالة أكمام")], terms=terms, source_language="zh", target_language="ar")

    assert pages[0]["blocks"][0]["text"] == "افحص حالة البطارية"
    assert pages[0]["blocks"][0]["rule_review"]["status"] == "fixed"
    assert repaired == 1
    assert not any(issue["type"] == "术语" for issue in issues)


def test_clean_block_never_calls_model(monkeypatch):
    def review(messages, schema):
        raise AssertionError("clean pages must not call the model")

    monkeypatch.setattr(disposal, "review_json", review)
    pages, issues, repaired = disposal.dispose_pages(
        [page_with("打开车门", "افتح الباب")], terms=[], source_language="zh", target_language="ar")
    assert issues == [] and repaired == 0
