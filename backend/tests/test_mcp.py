"""MCP 接口、视口状态同步与多周期讲解数据聚合单元测试。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app

NOW = 1_735_689_600


def _make_client(tmp_path: Path) -> TestClient:
    app = create_app(tmp_path, clock=lambda: NOW)
    return TestClient(app, base_url='http://127.0.0.1:8000')


def test_view_state_sync_and_mcp_rest_endpoints(tmp_path: Path) -> None:
    """验证前端视口同步、自动读取当前股票以及展开未选择周期的完整分析。"""
    with _make_client(tmp_path) as client:
        cfg = client.get('/api/settings').json()
        client.put('/api/settings', json={**cfg, 'data_source': 'mock', 'time_zone': 'cn'})

        # 模拟用户在页面切换到 NVDA 的 1m 周期
        put_res = client.put('/api/view-state', json={
            'symbol': 'nvda',
            'interval': '1m',
            'indicators': ['MA5', 'MA20', 'RSI'],
        })
        assert put_res.status_code == 200
        state = put_res.json()
        assert state['symbol'] == 'NVDA'
        assert state['interval'] == '1m'
        assert state['updated_at'] is not None

        # 1. screener_get_active_view
        view = client.get('/api/mcp/active-view').json()
        assert view['active_symbol'] == 'NVDA'
        assert view['active_interval'] == '1m'
        assert view['active_indicators'] == ['MA5', 'MA20', 'RSI']
        assert '北京时间' in view['time_zone']

        # 2. screener_get_full_analysis（不传 symbol 自动同步 NVDA，并自动展开 5m/15m/1h/1d 未选周期）
        analysis = client.get('/api/mcp/full-analysis').json()
        assert analysis['view_context']['symbol'] == 'NVDA'
        assert analysis['view_context']['synced_with_user_screen'] is True
        assert analysis['view_context']['user_selected_interval'] == '1m'
        assert set(analysis['view_context']['unselected_intervals_expanded']) == {'5m', '15m', '1h', '1d'}
        assert analysis['quote']['symbol'] == 'NVDA'
        assert analysis['quote']['bid_demand_pct'] is not None
        assert analysis['cross_prediction']['symbol'] == 'NVDA'
        tf_intervals = [tf['interval'] for tf in analysis['timeframes']]
        assert tf_intervals == ['1m', '5m', '15m', '1h', '1d']
        assert analysis['timeframes'][0]['is_user_selected'] is True
        assert analysis['timeframes'][1]['is_user_selected'] is False

        # 3. screener_get_candles_and_indicators
        detail = client.get('/api/mcp/candles-detail?interval=15m&limit=10').json()
        assert detail['symbol'] == 'NVDA'
        assert detail['interval'] == '15m'
        assert detail['returned_bars'] == 10
        assert detail['latest']['ma5'] is not None
        assert detail['latest']['ma20'] is not None
        assert detail['latest']['rsi14'] is not None

        # 4. screener_get_cross_prediction
        pred = client.get('/api/mcp/cross-prediction?interval=1h&higher_tf=1d').json()
        assert pred['symbol'] == 'NVDA'
        assert pred['interval'] == '1h'
        assert 0 <= pred['confidence'] <= 100

        # 5. screener_list_watchlist_overview
        overview = client.get('/api/mcp/watchlist-overview').json()
        assert overview['active_symbol'] == 'NVDA'
        assert overview['count'] >= 1
        assert any(item['symbol'] == 'NVDA' and item['is_active'] for item in overview['items'])


def test_streamable_http_mcp_protocol(tmp_path: Path) -> None:
    """验证挂载在 /mcp 的 Streamable HTTP MCP 协议工具发现与调用。"""
    headers = {
        'Accept': 'application/json, text/event-stream',
        'Content-Type': 'application/json',
    }
    with _make_client(tmp_path) as client:
        cfg = client.get('/api/settings').json()
        client.put('/api/settings', json={**cfg, 'data_source': 'mock'})
        client.put('/api/view-state', json={'symbol': 'MSFT', 'interval': '15m', 'indicators': ['MA5', 'MA20']})

        list_req = {
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'tools/list',
            'params': {},
        }
        list_resp = client.post('/mcp/', json=list_req, headers=headers)
        assert list_resp.status_code == 200
        tools = {t['name'] for t in list_resp.json()['result']['tools']}
        assert {
            'screener_get_hsbc_connection_status',
            'screener_get_active_view',
            'screener_get_full_analysis',
            'screener_get_candles_and_indicators',
            'screener_get_cross_prediction',
            'screener_list_watchlist_overview',
        }.issubset(tools)

        call_req = {
            'jsonrpc': '2.0',
            'id': 2,
            'method': 'tools/call',
            'params': {
                'name': 'screener_get_active_view',
                'arguments': {},
            },
        }
        call_resp = client.post('/mcp/', json=call_req, headers=headers)
        assert call_resp.status_code == 200
        result = call_resp.json()['result']
        assert not result.get('isError')
        assert 'MSFT' in result['content'][0]['text']
