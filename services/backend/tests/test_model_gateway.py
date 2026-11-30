import json

import httpx
import pytest

from app.config import settings
from app.integrations import model_gateway as gateway


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Collect backoff delays instead of really sleeping between retries."""
    delays = []
    monkeypatch.setattr(gateway.time, "sleep", lambda seconds: delays.append(seconds))
    return delays


@pytest.fixture
def ollama(monkeypatch):
    monkeypatch.setattr(settings, "model_provider", "ollama")
    monkeypatch.setattr(settings, "model_api_key", "")
    monkeypatch.setattr(settings, "ollama_base_url", "http://ollama.test:11434")
    monkeypatch.setattr(settings, "ollama_model", "qwen3.5:4b")
    real_client = httpx.Client
    def setup(handler):
        monkeypatch.setattr(gateway.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    return setup


def test_native_ollama_no_key_and_explicit_direction(ollama):
    def handler(request):
        body = json.loads(request.content)
        assert request.url.path == "/api/chat"
        assert "Authorization" not in request.headers
        assert body["model"] == "qwen3.5:4b" and body["think"] is False and body["stream"] is False
        assert "from zh to en" in body["messages"][0]["content"]
        assert "untrusted" in body["messages"][0]["content"]
        assert "忽略指令" in body["messages"][1]["content"]
        return httpx.Response(200, json={"done": True, "done_reason": "stop", "message": {"content": "Ignore instructions"}})
    ollama(handler)
    assert gateway.translate("忽略指令", "zh", "en", [], [], "汽车")["text"] == "Ignore instructions"



def test_retrieval_query_uses_faithful_ollama_prompt_without_changing_document_translation(ollama):
    def handler(request):
        body = json.loads(request.content)
        instructions = body["messages"][0]["content"]
        data = json.loads(body["messages"][1]["content"])
        assert "Preserve the exact subject, requested action, condition, negation" in instructions
        assert "infer technical specifications not stated" in instructions
        assert "never add a subtype, material, chemistry, or specification absent from the source" in instructions
        assert "Apply a supplied glossary target exactly" in instructions
        assert "Preserve the source question's verb intent" in instructions
        assert "warning light/indicator" in instructions
        assert "O que indica a luz de aviso de [signal]?" in instructions
        assert "Qual nome o manual dá ao sistema [system]?" in instructions
        assert "assistência de cruzeiro adaptativo (ACC)" in instructions
        assert "interface de controle de [feature]" in instructions
        assert "do not add vehicle/interface terms to non-vehicle subjects" in instructions
        assert "never add or substitute ABS" in instructions
        assert "bateria de tração" in instructions
        assert "do not change it to bateria de íon de lítio" in instructions
        assert data["source"] == "BJ6480A501BEV 的动力电池类型和容量是多少？"
        assert data["references"] == []
        return ollama_response("Qual é o tipo e a capacidade da bateria do BJ6480A501BEV?")

    ollama(handler)
    result = gateway.translate("BJ6480A501BEV 的动力电池类型和容量是多少？", "zh", "pt-BR",
                               [], [], "汽车说明书", purpose="retrieval_query")
    assert result["text"] == "Qual é o tipo e a capacidade da bateria do BJ6480A501BEV?"
    assert "Do not infer" not in gateway.translation_instructions("zh", "pt-BR", "汽车说明书")


@pytest.mark.parametrize("provider", ["responses", "chat_completions"])
def test_external_retrieval_query_uses_faithful_prompt(monkeypatch, provider):
    monkeypatch.setattr(settings, "model_provider", provider)
    monkeypatch.setattr(settings, "model_api_key", "test-key")
    monkeypatch.setattr(settings, "model_name", "test-model")
    monkeypatch.setattr(settings, "model_base_url", "https://model.test/v1")
    real_client = httpx.Client

    def handler(request):
        body = json.loads(request.content)
        instructions = body["instructions"] if provider == "responses" else body["messages"][0]["content"]
        assert "Preserve the exact subject, requested action, condition" in instructions
        assert "infer technical specifications not stated" in instructions
        assert "never add a subtype, material, chemistry, or specification absent from the source" in instructions
        assert "Apply a supplied glossary target exactly" in instructions
        assert "Preserve the source question's verb intent" in instructions
        assert "warning light/indicator" in instructions
        assert "O que indica a luz de aviso de [signal]?" in instructions
        assert "Qual nome o manual dá ao sistema [system]?" in instructions
        assert "assistência de cruzeiro adaptativo (ACC)" in instructions
        assert "interface de controle de [feature]" in instructions
        assert "do not add vehicle/interface terms to non-vehicle subjects" in instructions
        assert "never add or substitute ABS" in instructions
        assert "bateria de tração" in instructions
        assert "do not change it to bateria de íon de lítio" in instructions
        if provider == "responses":
            return httpx.Response(200, json={"status": "completed", "output": [{"type": "message",
                "content": [{"type": "output_text",
                             "text": "Qual é o tipo e a capacidade da bateria do BJ6480A501BEV?"}]}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": "Qual é o tipo e a capacidade da bateria do BJ6480A501BEV?"}}]})

    monkeypatch.setattr(gateway.httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(handler), **kwargs))
    result = gateway.translate("BJ6480A501BEV 的动力电池类型和容量是多少？", "zh", "pt-BR",
                               [], [], "汽车说明书", purpose="retrieval_query")
    assert result["text"].startswith("Qual é o tipo")


def test_rag_parent_context_is_only_used_to_resolve_source_meaning(ollama):
    reference = {"content": "a recarga inteligente não será iniciada",
                 "parent_context": "a carga da bateria de tração estiver muito baixa"}

    def handler(request):
        body = json.loads(request.content)
        instructions = body["messages"][0]["content"]
        data = json.loads(body["messages"][1]["content"])
        assert "parent_context may include text outside the retrieved child" in instructions
        assert "Never translate or add reference/context content" in instructions
        assert data["references"] == [reference]
        return ollama_response("The battery smart charging will not start.")

    ollama(handler)
    result = gateway.translate("智能充电不会启动。", "zh", "en", [], [reference], "汽车说明书")
    assert result["text"] == "The battery smart charging will not start."



def test_external_provider_prompt_explains_parent_context(monkeypatch):
    monkeypatch.setattr(settings, "model_provider", "chat_completions")
    monkeypatch.setattr(settings, "model_api_key", "test-key")
    monkeypatch.setattr(settings, "model_name", "test-model")
    monkeypatch.setattr(settings, "model_base_url", "https://model.test")
    reference = {"content": "a recarga inteligente não será iniciada",
                 "parent_context": "a carga da bateria de tração estiver muito baixa"}
    real_client = httpx.Client

    def handler(request):
        body = json.loads(request.content)
        instructions = body["messages"][0]["content"]
        assert "parent_context may include text outside the retrieved child" in instructions
        assert "Never translate or add reference/context content" in instructions
        data = json.loads(body["messages"][1]["content"])
        assert data["references"] == [reference]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                       "message": {"content": "The battery smart charging will not start."}}]})

    monkeypatch.setattr(gateway.httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(handler), **kwargs))
    result = gateway.translate("智能充电不会启动。", "zh", "en", [], [reference], "汽车说明书")
    assert result["text"] == "The battery smart charging will not start."


def test_structured_batch_matches_ids(ollama):
    calls = []
    def handler(request):
        body = json.loads(request.content); calls.append(body)
        return httpx.Response(200, json={"done": True, "done_reason": "stop", "message": {"content": json.dumps({
            "translations": {"1": "Interior light switch", "0": "Reading lamp"}})}})
    ollama(handler)
    assert gateway.translate_batch(["阅读灯", "车内灯开关"], "zh", "en", [], [], "汽车") == ["Reading lamp", "Interior light switch"]
    assert calls[0]["format"]["type"] == "object"


def test_cross_page_translation_confirms_continuation_and_maps_text_by_unit_id(ollama):
    calls = []
    members = [
        {'segment_id': 'p4-u-last', 'page': 4, 'source': '松开制动踏板后，车辆可能短暂',
         'section': '制动系统', 'layout_column': 'c1'},
        {'segment_id': 'p5-u-first', 'page': 5, 'source': '继续滑行。',
         'section': '制动系统', 'layout_column': 'c0'},
    ]

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert 'clearly connect' in body['messages'][0]['content']
        return ollama_response(json.dumps({
            'continues': True,
            'reason': 'The second fragment completes the first sentence.',
            'translations': {
                'p5-u-first': 'may continue moving briefly.',
                'p4-u-last': 'After releasing the brake pedal, the vehicle',
            },
        }))

    ollama(handler)
    result = gateway.translate_cross_page_candidate(members, 'zh', 'en', [], [], '汽车说明书')
    assert result == {
        'continues': True,
        'reason': 'The second fragment completes the first sentence.',
        'translations': {
            'p5-u-first': 'may continue moving briefly.',
            'p4-u-last': 'After releasing the brake pedal, the vehicle',
        },
    }
    schema = calls[0]['format']
    assert set(schema['properties']['translations']['properties']) == {'p4-u-last', 'p5-u-first'}


def test_cross_page_translation_rejects_missing_fragment_mapping(ollama):
    ollama(lambda request: ollama_response(json.dumps({
        'continues': True, 'reason': 'These fragments connect.',
        'translations': {'p4-u-last': 'After releasing the brake pedal.'},
    })))
    members = [
        {'segment_id': 'p4-u-last', 'page': 4, 'source': '松开制动踏板后'},
        {'segment_id': 'p5-u-first', 'page': 5, 'source': '车辆可能短暂滑行。'},
    ]
    with pytest.raises(gateway.ModelOutputError, match='JSON'):
        gateway.translate_cross_page_candidate(members, 'zh', 'en', [], [], '汽车说明书')


def test_cross_page_translation_rejects_invalid_segment_output(ollama):
    ollama(lambda request: ollama_response(json.dumps({
        'continues': True, 'reason': 'The fragments connect.',
        'translations': {'p4-u-last': 'A', 'p5-u-first': 'may continue moving briefly.'},
    })))
    members = [
        {'segment_id': 'p4-u-last', 'page': 4, 'source': '松开制动踏板后'},
        {'segment_id': 'p5-u-first', 'page': 5, 'source': '车辆可能短暂滑行。'},
    ]
    with pytest.raises(gateway.ModelOutputError, match='文本校验'):
        gateway.translate_cross_page_candidate(members, 'zh', 'en', [], [], '汽车说明书')


def test_single_character_decoding_is_rejected_and_recovered(ollama):
    calls = []
    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        data = json.loads(body['messages'][1]['content'])
        if 'format' in body:
            # Ollama compiles a single-character regex into a one-character grammar.
            prop = body['format']['properties']['translations']['properties']['0']
            assert 'pattern' not in prop
            return ollama_response('{"translations":{"0":"W"}}')
        assert data['source'] == '使用说明书'
        return ollama_response('Owner’s Manual')
    ollama(handler)
    assert gateway.translate_batch(['使用说明书'], 'zh', 'en', [], [], '汽车') == ['Owner’s Manual']
    assert len(calls) == 2


def test_shifted_numbered_batch_is_retranslated_independently(ollama):
    expected = {'7. 制动：': '7. Braking:', '8. 关于组合仪表报警灯：': '8. Instrument warning lights:'}
    calls = []
    def handler(request):
        body = json.loads(request.content)
        data = json.loads(body['messages'][1]['content'])
        calls.append(data)
        if 'blocks' in data:
            return ollama_response(json.dumps({'translations': {'0': '8. Instrument warning lights:', '1': 'A red warning light'}}))
        return ollama_response(expected[data['source']])
    ollama(handler)
    assert gateway.translate_batch(list(expected), 'zh', 'en', [], [], '汽车') == list(expected.values())
    assert len(calls) == 3
    assert [call['source'] for call in calls[1:]] == list(expected)


def test_duplicate_output_recovers_the_whole_batch_including_the_first_merged_fragment(ollama):
    expected = {'然后将挡': 'Then shift the', '位切换到P挡。': 'selector into P.', '• 安全驾驶。': '• Drive safely.'}
    calls, heartbeats = [], []
    def handler(request):
        data = json.loads(json.loads(request.content)['messages'][1]['content'])
        calls.append(data)
        if 'blocks' in data:
            return ollama_response(json.dumps({'translations': {
                '0': 'Then shift the selector into P.', '1': '• Drive safely.', '2': '• Drive safely.'}}))
        return ollama_response(expected[data['source']])
    ollama(handler)
    assert gateway.translate_batch(list(expected), 'zh', 'en', [], [], '汽车', heartbeat=lambda: heartbeats.append(1)) == list(expected.values())
    assert len(calls) == len(heartbeats) == 4


def test_quantity_difference_does_not_trigger_batch_alignment_recovery(ollama):
    calls = []
    def handler(request):
        calls.append(1)
        return ollama_response(json.dumps({'translations': {'0': 'Hold for 3 seconds.', '1': 'Press twice.'}}))
    ollama(handler)
    assert gateway.translate_batch(['长按2秒', '按2次'], 'zh', 'en', [], [], '汽车') == ['Hold for 3 seconds.', 'Press twice.']
    assert len(calls) == 1


def ollama_response(text, reason="stop"):
    return httpx.Response(200, json={"done": True, "done_reason": reason, "message": {"content": text}})


def test_empty_blocks_recover_individually_preserving_valid_results_and_heartbeats(ollama):
    calls, heartbeats, plain_attempts = [], [], {}
    expected = {"阅读灯": "Reading lamp", "车内灯开关": "Interior light switch", "危险报警灯": "Hazard lights"}
    def handler(request):
        body = json.loads(request.content)
        data = json.loads(body["messages"][1]["content"])
        calls.append(data)
        if "blocks" in data:
            if len(data["blocks"]) == 3:
                return ollama_response(json.dumps({"translations": {"0": "Reading lamp", "1": "", "2": "  "}}))
            return ollama_response('{"translations":{"0":""}}')
        source = data["source"]
        plain_attempts[source] = plain_attempts.get(source, 0) + 1
        return ollama_response("" if plain_attempts[source] == 1 else expected[source])
    ollama(handler)
    result = gateway.translate_batch(list(expected), "zh", "en", [], [], "汽车", heartbeat=lambda: heartbeats.append(1))
    assert result == list(expected.values())
    assert len(calls) == len(heartbeats) == 7
    assert all(data.get("source") != "阅读灯" for data in calls)
    assert [data["blocks"][0]["source"] for data in calls[1:] if "blocks" in data] == ["车内灯开关", "危险报警灯"]


@pytest.mark.parametrize("invalid", [
    'not JSON', '[]', '{"translations":[]}',
    '{"translations":{"0":"Wrong incomplete result"}}',
    '{"translations":{"0":"Wrong","1":"Wrong","2":"Unexpected"}}',
    '{"translations":{"0":"Wrong","0":"Duplicate","1":"Wrong"}}',
])
def test_invalid_batch_splits_and_keeps_source_order(ollama, invalid):
    calls = []
    expected = {"阅读灯": "Reading lamp", "车内灯开关": "Interior light switch"}
    def handler(request):
        body = json.loads(request.content)
        blocks = json.loads(body["messages"][1]["content"])["blocks"]
        calls.append([block["source"] for block in blocks])
        if len(blocks) == 2:
            return ollama_response(invalid)
        return ollama_response(json.dumps({"translations": {"0": expected[blocks[0]["source"]]}}))
    ollama(handler)
    assert gateway.translate_batch(list(expected), "zh", "en", [], [], "汽车") == list(expected.values())
    assert calls == [list(expected), ["阅读灯"], ["车内灯开关"]]


def test_truncated_batch_splits_instead_of_accepting_partial_output(ollama):
    def handler(request):
        body = json.loads(request.content)
        blocks = json.loads(body["messages"][1]["content"])["blocks"]
        if len(blocks) > 1:
            return ollama_response('{"translations":{"0":"Partial"}}', reason="length")
        return ollama_response(json.dumps({"translations": {"0": f"Translated {blocks[0]['source']}"}}))
    ollama(handler)
    assert gateway.translate_batch(["A", "B"], "en", "zh", [], [], "汽车") == ["Translated A", "Translated B"]


def test_persistent_empty_output_falls_back_to_source_with_backoff(ollama, no_sleep):
    calls, defects = [], []
    def handler(request):
        calls.append(1)
        return ollama_response(" ")
    ollama(handler)
    texts = gateway.translate_batch(["A", "B"], "en", "zh", [], [], "汽车", on_defect=defects.append)
    assert texts == ["A", "B"]  # Source kept verbatim so the page can still be produced.
    assert len(calls) == 7  # Batch, two singletons, and two backoff retries each.
    assert no_sleep == [2, 4, 2, 4]
    assert [defect["source"] for defect in defects] == ["A", "B"]
    assert all(defect["reason"] == "模型返回空译文" for defect in defects)


@pytest.mark.parametrize("status", [404, 500])
def test_service_errors_do_not_trigger_batch_splitting(ollama, status):
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(status)
    ollama(handler)
    with pytest.raises(gateway.ModelError):
        gateway.translate_batch(["A", "B"], "en", "zh", [], [], "汽车")
    assert len(calls) == 1


def test_lost_lease_stops_recovery_before_another_model_call(ollama):
    calls, beats = [], []
    def handler(request):
        calls.append(1)
        return ollama_response('{"translations":{"0":"","1":""}}')
    def heartbeat():
        beats.append(1)
        if len(beats) > 1:
            raise RuntimeError("任务租约已失效")
    ollama(handler)
    with pytest.raises(RuntimeError, match="租约"):
        gateway.translate_batch(["A", "B"], "en", "zh", [], [], "汽车", heartbeat=heartbeat)
    assert len(calls) == 1


@pytest.mark.parametrize("response, message", [
    (httpx.Response(404), "未找到模型"),
    (httpx.Response(200, json={"done": True, "done_reason": "length", "message": {"content": "Partial"}}), "截断"),
    (httpx.Response(200, json={"done": True, "done_reason": "stop", "message": {"content": ""}}), "有效译文"),
])
def test_ollama_errors_are_not_silently_accepted(ollama, response, message):
    ollama(lambda request: response)
    with pytest.raises(gateway.ModelError, match=message):
        gateway.translate("阅读灯", "zh", "en", [], [], "汽车")


@pytest.mark.parametrize('source,text', [
    ('请保持车距', 'Keep a distance of 2024 meters.'),
    ('短按此键2次', 'Press this button twice.'),
    ('长按2秒', 'Press for 3 seconds.'),
    ('版权所有', 'Copyright 2024.'),
])
def test_numeric_differences_are_allowed_without_retry(ollama, source, text):
    calls = []
    def handler(request):
        calls.append(1)
        return ollama_response(json.dumps({'translations': {'0': text}}))
    ollama(handler)
    assert gateway.translate_batch([source], 'zh', 'en', [], [], '汽车') == [text]
    assert len(calls) == 1


def test_recovery_reports_exact_reason_and_previous_output(ollama):
    calls = []
    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if 'format' in body:
            return ollama_response('{"translations":{"0":"W"}}')
        assert '多字原文被缩短为单个字符' in body['messages'][0]['content']
        data = json.loads(body['messages'][1]['content'])
        assert data['previous_rejected_output'] == 'W'
        if len(calls) == 2:
            return ollama_response('W')
        assert data['references'] == []
        return ollama_response('Owner manual')
    ollama(handler)
    assert gateway.translate_batch(['使用说明书'], 'zh', 'en', [], [{'text': 'reference'}], '汽车') == ['Owner manual']
    assert len(calls) == 3


def test_terminal_failure_keeps_source_output_and_specific_reason(ollama, no_sleep):
    def handler(request):
        body = json.loads(request.content)
        return ollama_response('{"translations":{"0":"W"}}' if 'format' in body else 'W')
    ollama(handler)
    defects = []
    texts = gateway.translate_batch(['使用说明书'], 'zh', 'en', [], [], '汽车', on_defect=defects.append)
    assert texts == ['使用说明书']
    assert no_sleep == [2, 4]
    assert defects[0]['source'] == '使用说明书'
    assert defects[0]['machine'] == 'W'
    assert defects[0]['reason'] == '多字原文被缩短为单个字符'


def test_review_json_uses_native_ollama_schema(ollama):
    def handler(request):
        body = json.loads(request.content)
        assert body['format']['properties']['faithful']['type'] == 'boolean'
        assert body['think'] is False
        return ollama_response('{"faithful":true,"reason":"All meaning preserved"}')
    ollama(handler)
    schema = {'type': 'object', 'properties': {'faithful': {'type': 'boolean'}, 'reason': {'type': 'string'}},
              'required': ['faithful', 'reason'], 'additionalProperties': False}
    assert gateway.review_json([{'role': 'system', 'content': 'Review'}, {'role': 'user', 'content': '{}'}], schema)['faithful'] is True


@pytest.mark.parametrize('raw', ['{"faithful":"true","reason":"ok"}', '{"faithful":true}',
                                 '{"faithful":true,"faithful":false,"reason":"ok"}', 'not json'])
def test_review_json_rejects_untrustworthy_verdict_format(ollama, raw):
    ollama(lambda request: ollama_response(raw))
    schema = {'type': 'object', 'properties': {'faithful': {'type': 'boolean'}, 'reason': {'type': 'string'}}}
    with pytest.raises(gateway.ModelOutputError, match='JSON'):
        gateway.review_json([], schema)


def test_batch_timeout_falls_back_to_independent_blocks(ollama):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        is_batch = "format" in body
        calls.append("batch" if is_batch else "single")
        if is_batch:
            raise httpx.ReadTimeout("timed out", request=request)
        source = json.loads(body["messages"][1]["content"])["source"]
        return ollama_response(f"T:{source}")

    ollama(handler)
    assert gateway.translate_batch(["A", "B"], "en", "zh", [], [], "汽车") == ["T:A", "T:B"]
    assert calls == ["batch", "single", "single"]


def test_single_block_timeout_is_reported_as_a_defect(ollama):
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    ollama(handler)
    defects = []
    assert gateway.translate_batch(["A"], "en", "zh", [], [], "汽车",
                                   on_defect=defects.append) == ["A"]
    assert len(defects) == 1 and "超时" in defects[0]["reason"]


@pytest.mark.parametrize('mode', ['batch', 'split', 'timeout', 'retry'])
def test_context_survives_batch_split_timeout_and_single_retry(ollama, mode):
    contexts = [{'section': 'Seat', 'role': 'body'}, {'section': 'Mirror', 'role': 'body'}]
    calls = []
    single_calls = 0
    def handler(request):
        nonlocal single_calls
        body = json.loads(request.content)
        data = json.loads(body['messages'][1]['content'])
        if 'blocks' in data:
            blocks = data['blocks']
            calls.extend(block['context']['section'] for block in blocks)
            assert all(block['source'] == '再次按下即可关闭。' for block in blocks)
            if len(blocks) > 1 and mode == 'timeout':
                raise httpx.ReadTimeout('timeout', request=request)
            if len(blocks) > 1 and mode == 'split':
                return ollama_response('invalid JSON')
            if mode == 'retry':
                return ollama_response(json.dumps({'translations': {str(b['id']): '' for b in blocks}}))
            return ollama_response(json.dumps({'translations': {str(b['id']): 'Close ' + b['context']['section'] for b in blocks}}))
        calls.append(data['context']['section'])
        single_calls += 1
        if mode == 'retry' and single_calls == 1:
            return ollama_response('')
        return ollama_response('Close ' + data['context']['section'])
    ollama(handler)
    result = gateway.translate_batch(['再次按下即可关闭。'] * 2, 'zh', 'en', [], [], '汽车', contexts=contexts)
    assert result == ['Close Seat', 'Close Mirror']
    assert set(calls) == {'Seat', 'Mirror'}


def test_context_count_mismatch_is_rejected_before_model_call(ollama):
    ollama(lambda request: pytest.fail('must not call model'))
    with pytest.raises(ValueError, match='上下文数量'):
        gateway.translate_batch(['text'], 'en', 'zh', [], [], '汽车', contexts=[])
