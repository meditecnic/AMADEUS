"""Reject cross-site HTTP writes before routing, body reads, or side effects."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.middleware.cors import ALL_METHODS
from starlette.responses import JSONResponse
from starlette.routing import Route


WRITE_METHODS = ('POST', 'PUT', 'PATCH', 'DELETE')
ALLOWED_ORIGINS = ('http://localhost:1420', 'http://127.0.0.1:1420')
FORBIDDEN = {'detail': {'code': 'origin_not_allowed'}}


@pytest.fixture
def http_client(app_client):
    # app_client supplies an allowed Origin by default; omission must be real.
    del app_client.headers['origin']
    return app_client


@pytest.fixture
def probe(http_client, monkeypatch):
    from app.main import app

    calls = []

    async def endpoint(request):
        calls.append(request.method)
        return JSONResponse({'ok': True})

    route = Route('/__origin_guard_probe', endpoint, methods=[*WRITE_METHODS, 'GET', 'HEAD', 'OPTIONS'])
    monkeypatch.setattr(app.router, 'routes', [*app.router.routes, route])
    return SimpleNamespace(client=http_client, calls=calls, path=route.path)


def test_write_allows_local_and_missing_origin(probe):
    for method in WRITE_METHODS:
        for origin in (None, *ALLOWED_ORIGINS):
            probe.calls.clear()
            headers = {} if origin is None else {'origin': origin}
            response = probe.client.request(method, probe.path, headers=headers)

            assert response.status_code == 200
            assert response.json() == {'ok': True}
            assert probe.calls == [method]
            if origin is not None:
                assert response.headers['access-control-allow-origin'] == origin
                assert response.headers['access-control-allow-credentials'] == 'true'


def test_write_rejects_untrusted_origin_before_route(probe):
    untrusted = (
        [('origin', 'https://evil.example')],
        [('origin', 'null')],
        [('origin', '')],
        [('origin', ' http://localhost:1420')],
        [('origin', 'http://127.0.0.1:1420.evil.example')],
        [('origin', 'http://localhost:1420, https://evil.example')],
        [('origin', 'http://localhost:1420 https://evil.example')],
        [('origin', 'http://localhost:1420'), ('origin', 'http://localhost:1420')],
        [('origin', 'http://localhost:1420'), ('origin', 'https://evil.example')],
        [('origin', 'https://evil.example'), ('origin', 'http://localhost:1420')],
    )
    for method in WRITE_METHODS:
        for headers in untrusted:
            probe.calls.clear()
            response = probe.client.request(method, probe.path, headers=headers)

            assert probe.calls == []
            assert response.status_code == 403
            assert response.json() == FORBIDDEN
            if headers[0][1] not in ALLOWED_ORIGINS:
                assert 'access-control-allow-origin' not in response.headers


def test_simple_post_content_types_cannot_bypass_guard(probe):
    for content_type in (
        'text/plain', 'application/x-www-form-urlencoded', 'multipart/form-data; boundary=probe',
    ):
        probe.calls.clear()
        response = probe.client.post(probe.path, content=b'ignored', headers={
            'origin': 'https://evil.example', 'content-type': content_type,
        })

        assert probe.calls == []
        assert response.status_code == 403
        assert response.json() == FORBIDDEN


def test_safe_methods_reach_route_with_foreign_origin(probe):
    for method in ('GET', 'HEAD', 'OPTIONS'):
        probe.calls.clear()
        response = probe.client.request(method, probe.path, headers={'origin': 'https://evil.example'})

        assert response.status_code == 200
        assert probe.calls == [method]
        assert 'access-control-allow-origin' not in response.headers


def test_allowed_preflight_keeps_cors_headers(probe):
    for origin in ALLOWED_ORIGINS:
        probe.calls.clear()
        response = probe.client.options(probe.path, headers={
            'origin': origin,
            'access-control-request-method': 'POST',
            'access-control-request-headers': 'content-type,x-probe',
        })

        assert response.status_code == 200
        assert response.text == 'OK'
        assert response.headers['access-control-allow-origin'] == origin
        assert response.headers['access-control-allow-credentials'] == 'true'
        assert response.headers['access-control-allow-headers'] == 'content-type,x-probe'
        assert response.headers['access-control-allow-methods'] == ', '.join(ALL_METHODS)
        assert response.headers['access-control-max-age'] == '600'
        assert 'Origin' in response.headers['vary']
        assert probe.calls == []


def test_provider_test_blocks_outbound_request(http_client, monkeypatch):
    outbound = AsyncMock(return_value=httpx.Response(
        200,
        content=b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n',
        headers={'content-type': 'text/event-stream'},
        request=httpx.Request('POST', 'https://provider.example/chat/completions'),
    ))
    monkeypatch.setattr(httpx.AsyncClient, 'send', outbound)

    rejected = http_client.post(
        '/api/providers/deepseek/chat-check',
        json={'model_id': 'deepseek-flash'},
        headers={'origin': 'https://evil.example'},
    )

    outbound.assert_not_awaited()
    assert rejected.status_code == 403
    assert rejected.json() == FORBIDDEN

    # Positive control exercises the real adapter path through the transport spy.
    allowed = http_client.post(
        '/api/providers/deepseek/chat-check',
        json={'model_id': 'deepseek-flash'},
        headers={'origin': ALLOWED_ORIGINS[0]},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()['ok'] is True
    outbound.assert_awaited_once()


async def test_guard_rejects_before_body_read():
    from app.security.local_transport import HTTPOriginGuardMiddleware

    downstream = AsyncMock()
    receive = AsyncMock(side_effect=AssertionError('rejected request body was read'))
    send = AsyncMock()
    scope = {'type': 'http', 'method': 'POST', 'headers': [(b'Origin', b'null')]}

    await HTTPOriginGuardMiddleware(downstream)(scope, receive, send)

    downstream.assert_not_awaited()
    receive.assert_not_awaited()
    assert send.await_args_list[0].args[0]['status'] == 403
    assert send.await_args_list[1].args[0]['body'] == b'{"detail":{"code":"origin_not_allowed"}}'


@pytest.mark.parametrize('scope_type', ['websocket', 'lifespan'])
async def test_guard_passes_non_http_unchanged(scope_type):
    from app.security.local_transport import HTTPOriginGuardMiddleware

    downstream, receive, send = AsyncMock(), AsyncMock(), AsyncMock()
    scope = {'type': scope_type}

    await HTTPOriginGuardMiddleware(downstream)(scope, receive, send)

    downstream.assert_awaited_once_with(scope, receive, send)
    receive.assert_not_awaited()
    send.assert_not_awaited()


async def test_guard_preserves_streaming_messages():
    from app.security.local_transport import HTTPOriginGuardMiddleware

    scope = {'type': 'http', 'method': 'POST', 'headers': [(b'origin', ALLOWED_ORIGINS[0].encode())]}
    receive = AsyncMock()
    sent = []

    async def send(message):
        sent.append(message)

    async def downstream(actual_scope, actual_receive, actual_send):
        assert (actual_scope, actual_receive, actual_send) == (scope, receive, send)
        await actual_send({'type': 'http.response.start', 'status': 200, 'headers': []})
        first = {'type': 'http.response.body', 'body': b'first', 'more_body': True}
        await actual_send(first)
        # The first chunk must arrive before downstream produces the next one.
        assert sent[-1] is first
        await actual_send({'type': 'http.response.body', 'body': b'last', 'more_body': False})

    await HTTPOriginGuardMiddleware(downstream)(scope, receive, send)

    assert [message.get('body') for message in sent[1:]] == [b'first', b'last']
    receive.assert_not_awaited()
