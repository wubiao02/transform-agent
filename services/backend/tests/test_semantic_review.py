import json

from app.modules import semantic_review


def test_semantic_review_verifies_candidates_and_ignores_structural_noise(monkeypatch):
    def fake_review(messages, schema):
        if schema is semantic_review.SCHEMA:
            return {"issues": [
                {"index": 1, "type": "可能多译", "explanation": "增加内容"},
                {"index": 1, "type": "语义差异", "explanation": "意思错误"},
                {"index": 2, "type": "语义差异", "explanation": "标题措辞不同"},
                {"index": 9, "type": "语义差异", "explanation": "不存在的块"},
                {"index": 1, "type": "未知类型", "explanation": "忽略"},
            ]}
        payload = json.loads(messages[-1]["content"])
        return {"faithful": not payload["source"].startswith("禁止"), "reason": "译文漏掉否定"}

    monkeypatch.setattr(semantic_review, "review_json", fake_review)
    findings = semantic_review.semantic_issues([
        {"source": "禁止调节方向盘。", "text": "Adjust the steering wheel."},
        {"source": "乘坐车辆", "text": "Ride in the vehicle"},
    ])
    assert findings == [{"index": 0, "type": "语义差异", "explanation": "译文漏掉否定"}]


def test_semantic_review_returns_empty_when_every_block_is_faithful(monkeypatch):
    monkeypatch.setattr(semantic_review, "review_json", lambda messages, schema: (
        {"issues": [{"index": 1, "type": "语义差异", "explanation": "措辞"}]}
        if schema is semantic_review.SCHEMA else {"faithful": True, "reason": ""}))
    assert semantic_review.semantic_issues([{"source": "乘坐车辆", "text": "Ride in the vehicle"}]) == []
