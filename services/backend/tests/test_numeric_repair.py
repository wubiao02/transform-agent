import json

import pytest

from app.integrations.model_gateway import ModelError
from app.modules import numeric_repair as repair
from app.modules.quality import numeric_layout_issues, visible_layout_issues


def run(text='Hold for 3 seconds.', source='长按2秒', **kwargs):
    return repair.repair_numeric_translation(source, text, 'zh', 'en', [], [], '汽车', **kwargs)


def fake_responses(monkeypatch, values):
    calls = []
    outputs = iter(values)
    def request(messages, schema):
        calls.append({'instructions': messages[0]['content'], 'data': json.loads(messages[1]['content'])})
        result = next(outputs)
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(repair, 'review_json', request)
    return calls


def test_equivalent_expression_needs_no_model_call_and_no_record(monkeypatch):
    calls = fake_responses(monkeypatch, [])
    text, audit = run('Press twice.', '按2次')
    assert (text, audit) == ('Press twice.', None)
    assert not calls
    assert numeric_layout_issues([{'page': 1, 'blocks': [{'source': '按2次', 'text': text}]}]) == []


def test_corrected_value_requires_independent_full_paragraph_review(monkeypatch):
    calls = fake_responses(monkeypatch, [
        {'translation': 'Hold for 2 seconds.', 'reason': 'Corrected 3 to 2'},
        {'faithful': True, 'reason': 'All content preserved'},
    ])
    heartbeats = []
    text, audit = run(heartbeat=lambda: heartbeats.append(1))
    assert text == 'Hold for 2 seconds.' and audit['status'] == 'resolved'
    assert len(audit['attempts']) == 1 and len(calls) == len(heartbeats) == 2
    assert 'ENTIRE' in calls[1]['instructions']
    assert audit['original'] == 'Hold for 3 seconds.'
    assert numeric_layout_issues([{'page': 1, 'blocks': [{'source': '长按2秒', 'text': text, 'numeric_review': audit}]}]) == []


def test_first_fix_cannot_introduce_another_number(monkeypatch):
    calls = fake_responses(monkeypatch, [
        {'translation': 'Hold for 2 seconds, then wait 5 minutes.', 'reason': 'Fixed seconds'},
        {'translation': 'Hold for 2 seconds.', 'reason': 'Removed unsupported wait'},
        {'faithful': True, 'reason': 'Faithful'},
    ])
    text, audit = run()
    assert text == 'Hold for 2 seconds.' and len(audit['attempts']) == 2
    assert not audit['attempts'][0]['numeric_ok'] and len(calls) == 3


def test_numeric_match_does_not_hide_reversed_meaning(monkeypatch):
    calls = fake_responses(monkeypatch, [
        {'translation': 'Do hold for 2 seconds.', 'reason': 'Fixed 3 to 2'},
        {'faithful': False, 'reason': 'Negation was lost'},
        {'translation': 'Do not hold for 2 seconds.', 'reason': 'Restored negation'},
        {'faithful': True, 'reason': 'Meaning preserved'},
    ])
    text, audit = run('Do not hold for 3 seconds.', '不要长按2秒')
    assert text == 'Do not hold for 2 seconds.' and audit['status'] == 'resolved'
    assert 'Negation was lost' in calls[2]['data']['validation_feedback']


def test_missing_placeholder_prevents_acceptance(monkeypatch):
    calls = fake_responses(monkeypatch, [
        {'translation': 'Hold for 2 seconds.', 'reason': 'Fixed'},
        {'translation': 'Hold {button} for 2 seconds.', 'reason': 'Restored placeholder'},
        {'faithful': True, 'reason': 'Faithful'},
    ])
    text, audit = run('Hold {button} for 3 seconds.', '长按{button}2秒')
    assert text == 'Hold {button} for 2 seconds.' and len(calls) == 3
    assert '占位符' in audit['attempts'][0]['reason']


def test_two_failed_attempts_preserve_initial_translation_and_show_one_issue(monkeypatch):
    fake_responses(monkeypatch, [
        {'translation': 'Hold for 4 seconds.', 'reason': 'Changed'},
        {'translation': 'Hold for 5 seconds.', 'reason': 'Changed'},
    ])
    text, audit = run()
    assert text == 'Hold for 3 seconds.' and audit['status'] == 'pending'
    issues = numeric_layout_issues([{'page': 16, 'blocks': [{'source': '长按2秒', 'text': text, 'numeric_review': audit}]}])
    assert len(issues) == 1 and issues[0]['retry_count'] == 2
    assert issues[0]['machine'] == text and issues[0]['last_candidate'] == 'Hold for 5 seconds.'
    assert '保留初译' in issues[0]['explanation']


def test_review_service_failure_becomes_manual_review_not_task_failure(monkeypatch):
    fake_responses(monkeypatch, [ModelError('service unavailable'), ModelError('service unavailable')])
    text, audit = run()
    assert text == 'Hold for 3 seconds.' and audit['status'] == 'pending'
    assert len(audit['attempts']) == 2 and 'service unavailable' in audit['reason']


def test_lost_lease_stops_before_model_request(monkeypatch):
    calls = fake_responses(monkeypatch, [])
    def heartbeat():
        raise RuntimeError('lease lost')
    with pytest.raises(RuntimeError, match='lease lost'):
        run(heartbeat=heartbeat)
    assert not calls


def test_equivalent_legacy_notice_is_hidden_without_modifying_raw_data():
    old = {'id': 'numeric-1-0', 'type': '数字表达', 'source': '按2次', 'machine': 'Press twice.'}
    layout = {'id': 'layout-1-1', 'type': '版式'}
    assert visible_layout_issues([old, layout]) == [layout]
    assert old['type'] == '数字表达'
