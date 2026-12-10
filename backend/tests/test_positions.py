from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.hsbc_parser import parse_hsbc_positions
from app.main import create_app

NOW = 1_735_689_600

HSBC_MULTILINE_SAMPLE = """
股票編號\t價格 (%)\t數量 (可交易)\t市值\t未變現賺/蝕
INTC
INTEL CORPORA...
56.505 +1.155
+ 2.09%
1
(1)
美元
56.505
+2.365
+ 4.37%
NVDA
NVIDIA CORP
132.910 +3.050
+ 2.35%
3
(3)
美元
398.730
-73.930
- 15.64%
SNDK
SANDISK US
93.250 +3.650
+ 4.07%
4
(2)
美元
373.000
+14.760
+ 4.12%
"""

HSBC_SINGLELINE_TAB_SAMPLE = """
INTC\t56.505 +1.155 +2.09%\t1 (1)\t美元 56.505\t+2.365 +4.37%
NVDA\t132.910 +3.050 +2.35%\t3 (3)\tUSD 398.730\t-73.930 -15.64%
SNDK\t93.250 +3.650 +4.07%\t4 (2)\t美元 373.000\t+14.760 +4.12%
"""


@pytest.fixture
def api(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path, clock=lambda: NOW)) as client:
        settings = client.get('/api/settings').json()
        response = client.put('/api/settings', json={**settings, 'data_source': 'mock', 'refresh_interval_sec': 1})
        assert response.status_code == 200
        yield client


def test_parse_hsbc_multiline_and_singleline() -> None:
    for sample in (HSBC_MULTILINE_SAMPLE, HSBC_SINGLELINE_TAB_SAMPLE):
        result = parse_hsbc_positions(sample)
        assert not result.warnings
        by_sym = {item.symbol: item for item in result.items}
        assert set(by_sym) == {'INTC', 'NVDA', 'SNDK'}

        assert by_sym['INTC'].shares == 1
        assert by_sym['INTC'].available_shares == 1
        assert by_sym['INTC'].avg_cost == pytest.approx(54.14, abs=1e-3)

        assert by_sym['NVDA'].shares == 3
        assert by_sym['NVDA'].available_shares == 3
        assert by_sym['NVDA'].avg_cost == pytest.approx(157.5533, abs=1e-3)

        assert by_sym['SNDK'].shares == 4
        assert by_sym['SNDK'].available_shares == 2
        assert by_sym['SNDK'].avg_cost == pytest.approx(89.56, abs=1e-3)


def test_positions_crud_sync_and_mcp(api: TestClient) -> None:
    assert api.get('/api/positions').json() == []

    # 1) 粘贴解析接口
    parsed = api.post('/api/positions/parse-hsbc', json={'raw_text': HSBC_MULTILINE_SAMPLE})
    assert parsed.status_code == 200
    items = parsed.json()['items']
    assert len(items) == 3

    # 2) 批量同步 + 自动加入自选
    sync_resp = api.post('/api/positions/sync', json={
        'positions': [
            {
                'symbol': item['symbol'],
                'shares': item['shares'],
                'available_shares': item['available_shares'],
                'avg_cost': item['avg_cost'],
                'source': 'hsbc_sync',
                'note': '',
            }
            for item in items
        ],
        'replace_all': True,
        'auto_watch': True,
    })
    assert sync_resp.status_code == 200
    assert sync_resp.json()['synced'] == 3

    watched = {row['symbol'] for row in api.get('/api/watchlist').json()}
    assert {'INTC', 'NVDA', 'SNDK'}.issubset(watched)

    # 3) 单条编辑与校验
    bad = api.put('/api/positions/SNDK', json={'symbol': 'SNDK', 'shares': 2, 'available_shares': 5, 'avg_cost': 90})
    assert bad.status_code == 422
    updated = api.put('/api/positions/SNDK', json={
        'symbol': 'SNDK', 'shares': 4, 'available_shares': 2, 'avg_cost': 89.56, 'source': 'manual', 'note': '挂单 2 股'
    })
    assert updated.status_code == 200
    assert updated.json()['note'] == '挂单 2 股'

    # 4) MCP 持仓接口与全维度分析联动
    mcp_pos = api.get('/api/mcp/positions').json()
    assert mcp_pos['count'] == 3
    sndk_pos = next(row for row in mcp_pos['items'] if row['symbol'] == 'SNDK')
    assert sndk_pos['frozen_shares'] == 2.0
    assert sndk_pos['avg_cost'] == pytest.approx(89.56, abs=1e-3)

    full = api.get('/api/mcp/full-analysis', params={'symbol': 'SNDK', 'include_unselected_intervals': False}).json()
    assert full['position']['symbol'] == 'SNDK'
    assert full['position']['shares'] == 4.0
    assert full['portfolio_summary']['total_cost'] > 0

    # 5) 删除单条持仓
    assert api.delete('/api/positions/INTC').status_code == 204
    assert api.delete('/api/positions/INTC').status_code == 404
    assert len(api.get('/api/positions').json()) == 2
