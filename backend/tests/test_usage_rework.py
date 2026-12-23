import json

import httpx
import pytest

from app.services import model_usage as accounting
from app.services.deepseek import DeepSeekService
from app.services.provider_adapters import GeminiAdapter, OpenAICompatibleAdapter, OpenAIResponsesAdapter
from app.services.reply_ending import ReplyCutOff
from test_model_usage import rows, usage_store  # noqa: F401


def adapter_for(kind, handler, monkeypatch):
    transport = httpx.MockTransport(handler)
    builder = lambda history, *args: history
    if kind == 'compatible':
        return OpenAICompatibleAdapter(provider_id='custom', base_url='https://example.invalid',
            default_model='test-model', message_builder=builder, transport=transport)
    if kind == 'responses':
        return OpenAIResponsesAdapter(message_builder=builder, transport=transport)
    if kind == 'gemini':
        return GeminiAdapter(message_builder=builder, transport=transport)
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=transport, **kwargs))
    return DeepSeekService()


def stream_event(kind, *, usage=None, text='reply'):
    if kind == 'responses':
        return ({'type': 'response.completed', 'response': {'usage': usage}} if usage is not None
                else {'type': 'response.output_text.delta', 'delta': text})
    if kind == 'gemini':
        return {'candidates': [{'content': {'parts': [{'text': text}]}, 'finishReason': 'STOP'}],
                **({'usageMetadata': usage} if usage is not None else {})}
    return {'choices': [{'delta': {'content': text}}], **({'usage': usage} if usage is not None else {})}


@pytest.mark.parametrize('kind', ['compatible', 'responses', 'deepseek'])
@pytest.mark.parametrize('details', [['malformed'], 'malformed', 23, True])
@pytest.mark.asyncio
async def test_malformed_usage_never_interrupts_stream(kind, details, usage_store, monkeypatch):
    counts = {'prompt_tokens': 100, 'completion_tokens': 20, 'prompt_tokens_details': details}
    if kind == 'responses':
        counts = {'input_tokens': 100, 'output_tokens': 20, 'input_tokens_details': details}
    events = [stream_event(kind), stream_event(kind, usage=counts), stream_event(kind, text='after')]
    def handler(request):
        return httpx.Response(200, text=''.join('data: '+json.dumps(e)+'\n\n' for e in events)+'data: [DONE]\n\n')
    adapter = adapter_for(kind, handler, monkeypatch)
    result = [chunk async for chunk in adapter.get_chat_stream([], api_key='test-key')]
    assert ''.join(chunk.get('content') or '' for chunk in result).endswith('after')
    record, = rows(usage_store)
    assert record['reported'] == 0
    assert record['input_tokens'] is record['output_tokens'] is record['cached_tokens'] is None


@pytest.mark.parametrize('kind', ['compatible', 'responses', 'gemini', 'deepseek'])
@pytest.mark.parametrize('usage', ['wrong type', [100], {'prompt_tokens': [], 'completion_tokens': 'twenty'},
                                   {'promptTokenCount': {}, 'candidatesTokenCount': []}])
@pytest.mark.asyncio
async def test_bad_counts_in_all_provider_streams_keep_reply(kind, usage, usage_store, monkeypatch):
    events = [stream_event(kind, usage=usage), stream_event(kind, text='completed')]
    adapter = adapter_for(kind, lambda request: httpx.Response(200, text=''.join(
        'data: '+json.dumps(e)+'\n\n' for e in events)+'data: [DONE]\n\n'), monkeypatch)
    result = [chunk async for chunk in adapter.get_chat_stream([], api_key='test-key')]
    assert result[-1]['content'] == 'completed'
    assert rows(usage_store)[0]['reported'] == 0


def test_parser_exception_clears_partial_counts_and_is_sticky():
    usage = accounting.Usage('custom', 'model')
    usage.observe({'usage': {'prompt_tokens': 10, 'completion_tokens': 2}})
    usage.observe({'usage': {'prompt_tokens': 20, 'completion_tokens': 3, 'prompt_tokens_details': 'bad'}})
    usage.observe({'usage': {'prompt_tokens': 30, 'completion_tokens': 4}})
    assert usage.input is usage.output is usage.cached is None


class InterruptedStream(httpx.AsyncByteStream):
    def __init__(self, first):
        self.first = first

    async def __aiter__(self):
        if self.first:
            yield self.first
        raise httpx.ReadError('synthetic interrupted body')


@pytest.mark.parametrize('kind', ['compatible', 'responses', 'gemini', 'deepseek'])
@pytest.mark.parametrize('method', ['stream', 'json', 'translation', 'compression'])
@pytest.mark.parametrize('failure', ['401', 'connect'])
@pytest.mark.asyncio
async def test_rejected_or_unconnected_requests_are_not_unreported(kind, method, failure, usage_store, monkeypatch):
    def handler(request):
        if failure == '401':
            return httpx.Response(401, json={'error': 'rejected'})
        raise httpx.ConnectError('synthetic connect failure', request=request)
    adapter = adapter_for(kind, handler, monkeypatch)
    # DeepSeek's existing compression intentionally returns '' on upstream error;
    # the other entry points keep their existing exception contracts.
    if kind == 'deepseek' and method == 'compression':
        assert await adapter.compress_history([], api_key='test-key') == ''
    else:
        with pytest.raises(Exception):
            if method == 'stream':
                _ = [chunk async for chunk in adapter.get_chat_stream([], api_key='test-key')]
            elif method == 'json':
                await adapter.complete_json([], api_key='test-key')
            elif method == 'translation':
                await adapter.translate_to_zh('hello', api_key='test-key')
            else:
                await adapter.compress_history([], api_key='test-key')
    assert rows(usage_store) == []


@pytest.mark.parametrize('kind', ['compatible', 'responses', 'gemini', 'deepseek'])
@pytest.mark.parametrize('text, expected', [
    pytest.param(None, [], id='no-body'),
    pytest.param('ordinary reply', ['ordinary reply'], id='ordinary'),
    pytest.param('<think>private</think>reply', ['reply'], id='confirmed'),
])
@pytest.mark.asyncio
async def test_stream_body_start_controls_truncated_call_accounting(kind, text, expected, usage_store, monkeypatch):
    first = ('data: '+json.dumps(stream_event(kind, text=text))+'\n\n').encode('utf-8') if text else b''
    adapter = adapter_for(kind, lambda req: httpx.Response(200, stream=InterruptedStream(first)), monkeypatch)
    chunks = []
    with pytest.raises(httpx.ReadError):
        async for chunk in adapter.get_chat_stream([], api_key='test-key'):
            chunks.append(chunk)
    if kind != 'compatible' and text == '<think>private</think>reply':
        expected = [text]
    assert [chunk['content'] for chunk in chunks] == expected
    if text:
        record, = rows(usage_store)
        assert record['reported'] == 0 and record['input_tokens'] is None
    else:
        assert rows(usage_store) == []


@pytest.mark.parametrize('kind', ['compatible', 'responses', 'gemini', 'deepseek'])
@pytest.mark.asyncio
async def test_empty_200_stream_does_not_create_a_call(kind, usage_store, monkeypatch):
    adapter = adapter_for(kind, lambda req: httpx.Response(200, content=b''), monkeypatch)
    with pytest.raises(ReplyCutOff):
        async for _ in adapter.get_chat_stream([], api_key='test-key'):
            pytest.fail('an empty body has no chunks')
    assert rows(usage_store) == []


@pytest.mark.parametrize('model,peak_cost', [('deepseek-flash', 1.3824), ('deepseek-v4-flash', 1.3824),
                                            ('deepseek-v4-pro', 4.7696)])
@pytest.mark.parametrize('timestamp,peak', [
    ('2026-11-02T00:59:00+00:00', False), ('2026-11-02T01:00:00+00:00', True),
    ('2026-11-02T03:59:59+00:00', True), ('2026-11-02T04:00:00+00:00', False),
    ('2026-11-02T05:59:59+00:00', False), ('2026-11-02T06:00:00+00:00', True),
    ('2026-11-02T09:59:59+00:00', True), ('2026-11-02T10:00:00+00:00', False),
    ('2026-11-06T01:00:00+00:00', True), ('2026-11-07T01:00:00+00:00', False),
    ('2026-11-08T06:00:00+00:00', False), ('2026-11-02T05:00:00+04:00', True),
])
def test_deepseek_schedule_uses_each_call_time(timestamp, peak, model, peak_cost, usage_store):
    from contextlib import closing
    import sqlite3
    from app.services.usage_report import usage_report
    with closing(sqlite3.connect(usage_store)) as conn:
        conn.execute('''INSERT INTO model_usage
            (time_utc,category,source,provider_id,model_id,input_tokens,output_tokens,cached_tokens,reported)
            VALUES(?,'chat','chat','deepseek',?,1000000,1000000,400000,1)''', (timestamp, model))
        conn.commit()
    result = usage_report('all', None, 0)
    group, = result['groups']
    assert group['estimated_cost'] == pytest.approx(peak_cost if peak else peak_cost/2)
    assert result['totals_by_currency']['USD'] == group['estimated_cost']
    assert group['input_tokens'] == 1000000 and group['cached_tokens'] == 400000
    assert result['estimate'] is True


def test_mixed_peak_off_peak_calls_aggregate_in_one_group(usage_store):
    from contextlib import closing
    import sqlite3
    from app.services.usage_report import usage_report
    with closing(sqlite3.connect(usage_store)) as conn:
        conn.executemany('''INSERT INTO model_usage
            (time_utc,category,source,provider_id,model_id,input_tokens,output_tokens,cached_tokens,reported)
            VALUES(?,'chat','chat','deepseek','deepseek-flash',1000000,1000000,400000,1)''',
            [('2026-11-02T01:00:00+00:00',), ('2026-11-02T04:00:00+00:00',)])
        conn.commit()
    group, = usage_report('all', None, 0)['groups']
    assert group['calls'] == 2 and group['estimated_cost'] == pytest.approx(2.0736)
    assert 'holidays' in group['pricing']['note'] and 'overestimate' in group['pricing']['note']


@pytest.mark.parametrize('patch', [
    {'weekdays': [True]}, {'weekdays': [7]}, {'weekdays': []},
    {'utc_windows': [[60, 60]]}, {'utc_windows': [[240, 60]]}, {'utc_windows': [[0, 1441]]},
    {'utc_windows': [['01:00', '04:00']]}, {'utc_windows': []},
    {'peak': {'input': -1, 'output': 1, 'cached_input': 0}}, {'off_peak': None},
])
def test_invalid_price_schedules_are_rejected(patch):
    from app.services.model_catalog import ModelCatalog, model_catalog
    manifest = model_catalog.manifest
    flash = next(row for row in manifest['providers']['deepseek']['models'] if row['id'] == 'deepseek-flash')
    flash['pricing']['schedule'].update(patch)
    with pytest.raises(ValueError):
        ModelCatalog.from_mapping(manifest)


def test_conversation_usage_api_filters_durable_id_and_removes_old_names(app_client):
    from contextlib import closing
    import sqlite3
    from app import db
    with closing(sqlite3.connect(db.get_data_root() / 'control.sqlite3')) as conn:
        conn.executemany('''INSERT INTO model_usage
            (time_utc,conversation_id,category,source,provider_id,model_id,input_tokens,output_tokens,reported)
            VALUES('2026-11-02T01:00:00+00:00',?,'chat','chat','custom','model',?,10,1)''',
            [('conversation-a', 100), ('conversation-b', 200)])
        conn.commit()
    response = app_client.get('/api/data/usage?range=conversation&conversation_id=conversation-a')
    assert response.status_code == 200
    result = response.json()
    assert result['range'] == 'conversation' and result['estimate'] is True
    group, = result['groups']
    assert group['calls'] == 1 and group['input_tokens'] == 100
    for query in ['range=conversation', 'range=conversation&conversation_id=',
                  'range=conversation&session_id=conversation-a']:
        response = app_client.get('/api/data/usage?'+query)
        assert response.status_code == 422 and response.json() == {'detail': {'code': 'conversation_id_required'}}
    assert app_client.get('/api/data/usage?range=session&session_id=conversation-a').status_code == 422
    schema = app_client.get('/openapi.json').json()['paths']['/api/data/usage']['get']
    params = {param['name']: param for param in schema['parameters']}
    assert 'conversation_id' in params and 'session_id' not in params
    assert params['range']['schema']['enum'] == ['month', 'conversation', 'all']


def test_usage_report_tolerates_token_pricing_without_currency(app_client, monkeypatch):
    from contextlib import closing
    import sqlite3
    from app import db
    from app.services.model_catalog import model_catalog

    with closing(sqlite3.connect(db.get_data_root() / 'control.sqlite3')) as conn:
        conn.execute(
            '''INSERT INTO model_usage
            (time_utc,conversation_id,category,source,provider_id,model_id,input_tokens,output_tokens,cached_tokens,reported)
            VALUES('2026-11-02T01:00:00+00:00','conv-no-cur','chat','chat','deepseek','deepseek-chat',1000,500,0,1)'''
        )
        conn.commit()
    monkeypatch.setattr(
        model_catalog,
        'pricing_for',
        lambda _provider, _model: {'input': 2, 'output': 8, 'cached_input': 0.5},
    )
    response = app_client.get('/api/data/usage?range=all')
    assert response.status_code == 200
    group, = response.json()['groups']
    assert group['estimated_cost'] is None
    assert group['unestimated_calls'] == 1
    assert response.json()['totals_by_currency'] == {}
