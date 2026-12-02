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


def test_semantic_review_checks_ownership_around_every_model_request(monkeypatch):
    calls = []

    def heartbeat():
        calls.append("heartbeat")

    def review(messages, schema):
        calls.append("model")
        return ({"issues": [{"index": 1, "type": "语义差异", "explanation": "复核"}]}
                if schema is semantic_review.SCHEMA else {"faithful": True, "reason": ""})

    monkeypatch.setattr(semantic_review, "review_json", review)
    semantic_review.semantic_issues([{"source": "source", "text": "translation"}], heartbeat=heartbeat)
    assert calls == ["heartbeat", "model", "heartbeat", "heartbeat", "model", "heartbeat"]


def test_semantic_review_stops_before_verification_when_lease_is_lost(monkeypatch):
    import pytest
    from app.worker import TaskLeaseLost

    requests = []

    def review(messages, schema):
        requests.append(schema)
        return {"issues": [{"index": 1, "type": "语义差异", "explanation": "复核"}]}

    def heartbeat():
        if requests:
            raise TaskLeaseLost("lost")

    monkeypatch.setattr(semantic_review, "review_json", review)
    with pytest.raises(TaskLeaseLost):
        semantic_review.semantic_issues([{"source": "source", "text": "translation"}], heartbeat=heartbeat)
    assert requests == [semantic_review.SCHEMA]
