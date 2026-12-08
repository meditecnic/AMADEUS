import http.client
import socket
from unittest.mock import AsyncMock, Mock

import httpcore
import httpx
import pytest


def test_external_sync_http_is_blocked_before_connection(monkeypatch):
    network = Mock(side_effect=AssertionError("network reached"))
    monkeypatch.setattr(httpcore.ConnectionPool, "handle_request", network)
    monkeypatch.setattr(socket, "create_connection", network)
    with httpx.HTTPTransport() as transport:
        with pytest.raises(pytest.fail.Exception, match="external HTTP forbidden"):
            transport.handle_request(httpx.Request("GET", "https://offline-check.invalid"))
    with pytest.raises(pytest.fail.Exception, match="external HTTP forbidden"):
        http.client.HTTPConnection("offline-check.invalid").request("GET", "/")
    network.assert_not_called()


async def test_external_async_http_requires_a_mock_transport(monkeypatch):
    url = "https://offline-check.invalid"
    network = AsyncMock(side_effect=AssertionError("network reached"))
    monkeypatch.setattr(httpcore.AsyncConnectionPool, "handle_async_request", network)
    async with httpx.AsyncHTTPTransport() as transport:
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(pytest.fail.Exception, match="external HTTP forbidden"):
                await client.get(url)
    network.assert_not_awaited()

    mock = httpx.MockTransport(lambda request: httpx.Response(204))
    async with httpx.AsyncClient(transport=mock) as client:
        assert (await client.get(url)).status_code == 204
