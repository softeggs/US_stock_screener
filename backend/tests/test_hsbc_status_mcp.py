from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.hsbc_status import HsbcStatusReport
from app.main import create_app


class MutableClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 1, 1, tzinfo=UTC).timestamp()

    def __call__(self) -> float:
        return self.value


def _tool_call(client: TestClient, headers: dict[str, str], request_id: int) -> dict[str, object]:
    response = client.post('/mcp/', json={
        'jsonrpc': '2.0', 'id': request_id, 'method': 'tools/call',
        'params': {'name': 'screener_get_hsbc_connection_status', 'arguments': {}},
    }, headers=headers)
    assert response.status_code == 200
    result = response.json()['result']
    assert not result.get('isError')
    return result['structuredContent']


def test_hsbc_status_mcp_tool_returns_current_and_stale_state(tmp_path: Path) -> None:
    clock = MutableClock()
    app = create_app(tmp_path, clock=clock)
    with TestClient(app, base_url='http://127.0.0.1:8000') as client:
        headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}
        list_response = client.post('/mcp/', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {},
        }, headers=headers)
        assert list_response.status_code == 200
        tools = {tool['name'] for tool in list_response.json()['result']['tools']}
        assert 'screener_get_hsbc_connection_status' in tools

        unknown = _tool_call(client, headers, 2)
        assert unknown['status'] == 'unknown'
        assert unknown['stale'] is True

        app.state.hsbc_status.report(HsbcStatusReport(status='connected', page='holdings', diagnostic=''))
        connected = _tool_call(client, headers, 3)
        assert connected['status'] == 'connected'
        assert connected['stale'] is False

        clock.value += 181
        stale = _tool_call(client, headers, 4)
        assert stale['status'] == 'unknown'
        assert stale['stale'] is True


def test_hsbc_status_stdio_mcp_registers_tool() -> None:
    import asyncio
    from app.mcp_stdio import mcp as stdio_mcp

    tools = {tool.name for tool in asyncio.run(stdio_mcp.list_tools())}
    assert 'screener_get_hsbc_connection_status' in tools
