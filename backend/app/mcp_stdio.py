"""本地 Stdio MCP 桥接入口：供 Antigravity / Claude Desktop / Cursor 等桌面客户端连接运行中的看盘后端。"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

API_BASE = os.environ.get('SCREENER_API_BASE', 'http://127.0.0.1:8000').rstrip('/')

READONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

mcp = FastMCP(
    'us-stock-screener',
    instructions='读取本地运行中的美股看盘终端（当前页面股票、多周期 K 线指标、L1 盘口与金叉/死叉预测），辅助面向初级投资者的盘面讲解。',
)


async def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        async with httpx.AsyncClient(base_url=API_BASE, timeout=15.0, trust_env=False) as client:
            resp = await client.get(path, params=clean_params)
            resp.raise_for_status()
            return resp.json()
    except httpx.ConnectError:
        return {
            'error': 'SCREENER_NOT_RUNNING',
            'message': f'无法连接本地美股看盘服务（{API_BASE}），请先双击桌面「启动美股看盘.bat」或运行 start.ps1 启动看盘工具后再试。',
        }
    except httpx.HTTPError as exc:
        return {
            'error': 'SCREENER_REQUEST_FAILED',
            'message': f'请求本地看盘服务失败：{exc}',
        }


@mcp.tool(
    name='screener_get_active_view',
    description='获取用户当前在看盘工具页面上正在查看的股票代码、K线周期、已勾选技术指标以及自选股列表。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_active_view() -> dict[str, Any]:
    return await _get('/api/mcp/active-view')


@mcp.tool(
    name='screener_get_full_analysis',
    description='一键获取股票的全维度看盘信息与多周期 K 线摘要（含实时报价、L1盘口、基本面、金叉/死叉预测、当前周期及未选择的其他时间周期指标、预警与交易计划）。不传 symbol 时自动同步用户当前页面正在看的股票，最适合用于向初级投资者讲解当前盘面。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_full_analysis(
    symbol: str | None = None,
    include_unselected_intervals: bool = True,
) -> dict[str, Any]:
    return await _get(
        '/api/mcp/full-analysis',
        {'symbol': symbol, 'include_unselected_intervals': str(include_unselected_intervals).lower()},
    )


@mcp.tool(
    name='screener_get_candles_and_indicators',
    description='展开指定股票和周期（1m/5m/15m/1h/1d）的详细 K 线 OHLCV 与逐根技术指标（MA5/10/20/60、MACD、RSI14、BOLL、ATR14）。不传 symbol 或 interval 时自动使用用户当前页面设置。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_candles_and_indicators(
    symbol: str | None = None,
    interval: str | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    return await _get('/api/mcp/candles-detail', {'symbol': symbol, 'interval': interval, 'limit': limit})


@mcp.tool(
    name='screener_get_cross_prediction',
    description='针对指定股票和周期运行金叉/死叉预测引擎，返回精确临界交叉价、预计步数、置信度评分、慢线扣抵价、风控警告标签与中文原因。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_cross_prediction(
    symbol: str | None = None,
    interval: str | None = None,
    higher_tf: str | None = '1d',
    fast_period: int = 5,
    slow_period: int = 20,
) -> dict[str, Any]:
    return await _get(
        '/api/mcp/cross-prediction',
        {
            'symbol': symbol,
            'interval': interval,
            'higher_tf': higher_tf,
            'fast_period': fast_period,
            'slow_period': slow_period,
        },
    )


@mcp.tool(
    name='screener_list_watchlist_overview',
    description='获取用户自选股列表中全部标的的实时报价、涨跌幅、成交量与 L1 价差概览，便于横向对比。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_list_watchlist_overview() -> dict[str, Any]:
    return await _get('/api/mcp/watchlist-overview')


@mcp.tool(
    name='screener_get_hsbc_connection_status',
    description='只读查询本地汇丰扩展上报的页面连接状态（connected/expired/unknown）与超时判定，不会触发检查、登录或同步。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_hsbc_connection_status() -> dict[str, Any]:
    return await _get('/api/hsbc/status')


if __name__ == '__main__':
    mcp.run(transport='stdio')
