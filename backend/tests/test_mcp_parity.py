"""GUI-MCP 100% 强制同步契约测试：校验 Streamable HTTP、Stdio 桥接与 FastAPI /api/mcp/* 三端完全对齐。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import mcp_stdio
from app.config import SettingsStore
from app.hsbc_status import HsbcStatusStore
from app.main import create_app
from app.market_data import MarketData
from app.mcp_server import ScreenerService, create_mcp_server
from app.schemas import ActiveViewState
from app.storage import Storage


def test_mcp_http_and_stdio_tool_parity(tmp_path: Path) -> None:
    storage = Storage(tmp_path / 's.db')
    storage.initialize()
    svc = ScreenerService(
        SettingsStore(tmp_path / 'cfg.json'),
        storage,
        MarketData(),
        lambda: ActiveViewState(),
        HsbcStatusStore(),
    )
    http_mcp = create_mcp_server(svc)
    http_tools = {t.name for t in asyncio.run(http_mcp.list_tools())}
    stdio_tools = {t.name for t in asyncio.run(mcp_stdio.mcp.list_tools())}

    expected_tools = {
        'screener_get_hsbc_connection_status',
        'screener_get_active_view',
        'screener_get_full_analysis',
        'screener_get_candles_and_indicators',
        'screener_get_cross_prediction',
        'screener_list_watchlist_overview',
        'screener_get_positions',
        'screener_get_defense_lines',
        'screener_scan_defense_lines',
        'screener_list_watch_rules',
        'screener_scan_watch_rules',
        'screener_get_orders',
        'screener_get_realized_profit',
        'screener_get_notifications_history',
        'screener_get_market_regime',
        'screener_list_models',
        'screener_get_backtest_runs',
        'screener_get_backtest_detail',
        'screener_get_sim_portfolio',
        'screener_get_sim_signals',
        'screener_get_dom_picker',
    }
    assert http_tools == expected_tools
    assert stdio_tools == expected_tools


def test_mcp_endpoints_candles_pagination_and_backfill(tmp_path: Path, monkeypatch) -> None:
    # 指向隔离注册目录避免污染本机真实数据
    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    app = create_app(tmp_path)
    with TestClient(app) as client:
        # 切换至 mock 模式确保离线可测
        cfg = client.get('/api/settings').json()
        cfg['data_source'] = 'mock'
        assert client.put('/api/settings', json=cfg).status_code == 200

        # 验证 K 线详情包含知行双线字段及分页元信息，且放开 120 根上限
        r_candles = client.get('/api/mcp/candles-detail?symbol=SNDK&interval=15m&limit=160').json()
        assert r_candles['symbol'] == 'SNDK'
        assert r_candles['returned_bars'] == 160
        assert 'zhixing_white' in r_candles['latest']
        assert 'zhixing_yellow' in r_candles['latest']

        # 触发 cursor 分页查询
        first_page = client.get('/api/mcp/candles-detail?symbol=SNDK&interval=15m&limit=50&start_time=1').json()
        assert first_page['returned_bars'] == 50
        assert first_page['has_more'] is True
        assert first_page['next_cursor'] is not None

        # 验证存量缺口补齐端点全部正常响应
        assert client.get('/api/mcp/defense-lines?symbol=SNDK&interval=1d').status_code == 200
        assert client.get('/api/mcp/defense-lines/scan').status_code == 200
        assert client.get('/api/mcp/watch-rules').json()['items'] == client.get('/api/watch-rules').json()
        assert client.get('/api/mcp/watch-rules/scan?rule_id=three_elements&symbol=NVDA').json() == client.post('/api/watch-rules/three_elements/scan',json={'symbols':['NVDA']}).json()
        assert client.get('/api/mcp/orders').json() == {'count': 0, 'items': []}
        assert 'method' in client.get('/api/mcp/orders/profit').json()
        assert client.get('/api/mcp/notifications/history').json() == {'count': 0, 'items': []}

        # 验证新增量化 MCP 端点同步可用
        models_resp = client.get('/api/mcp/quant/models').json()
        assert models_resp['count'] >= 1
        assert client.get('/api/mcp/quant/market-regime').status_code == 200
        assert client.get('/api/mcp/quant/backtest-runs').status_code == 200
        assert client.get('/api/mcp/quant/sim-portfolio').status_code == 200
        assert client.get('/api/mcp/quant/sim-signals').status_code == 200


def test_dom_picker_extension_to_mcp_roundtrip(tmp_path: Path) -> None:
    extension = {'Origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}
    gui = {'Origin': 'http://127.0.0.1:5173'}
    sample = {
        'host': 'investments4.personal-banking.hsbc.com.hk',
        'path': '/stb/zh-hk/watchlist/view',
        'updatedAt': '2026-12-26T13:30:00.000Z',
        'items': [{'tag': 'button', 'recommendedSelector': '[data-locale-key="COMMON_QUICK_TRADE"]', 'matchCount': 1}],
    }
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/mcp/dom-picker').json()['count'] == 0
        # 非扩展来源禁止上报拾取结果。
        assert client.post('/api/hsbc/dom-picker', json=sample).status_code == 403
        assert client.post('/api/hsbc/dom-picker', json=sample, headers=gui).status_code == 403

        saved = client.post('/api/hsbc/dom-picker', json=sample, headers=extension)
        assert saved.status_code == 200
        assert saved.json()['count'] == 1
        assert client.get('/api/hsbc/dom-picker').json() == client.get('/api/mcp/dom-picker').json()
        assert client.get('/api/mcp/dom-picker').json()['host'] == sample['host']
        assert client.get('/api/mcp/dom-picker').json()['items'][0]['recommendedSelector'] == '[data-locale-key="COMMON_QUICK_TRADE"]'

        assert client.delete('/api/hsbc/dom-picker').status_code == 403
        assert client.delete('/api/hsbc/dom-picker', headers=extension).status_code == 200
        assert client.get('/api/mcp/dom-picker').json()['count'] == 0
