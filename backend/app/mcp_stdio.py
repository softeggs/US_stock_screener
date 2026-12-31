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
    description='展开指定股票和周期（1m/5m/15m/1h/1d）的详细 K 线 OHLCV 与逐根技术指标（MA5/10/20/60、知行白/黄线、MACD、RSI14、BOLL、ATR14），支持时间区间与分页查询。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_candles_and_indicators(
    symbol: str | None = None,
    interval: str | None = None,
    limit: int = 30,
    start_time: int | None = None,
    end_time: int | None = None,
    cursor: int | None = None,
) -> dict[str, Any]:
    return await _get(
        '/api/mcp/candles-detail',
        {
            'symbol': symbol,
            'interval': interval,
            'limit': limit,
            'start_time': start_time,
            'end_time': end_time,
            'cursor': cursor,
        },
    )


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


@mcp.tool(
    name='screener_get_positions',
    description='获取用户已同步的全部美股持仓明细（含股数、挂单冻结数、成本均价、实时市值、未变现盈亏及仓位占比）与账户总盈亏汇总。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_positions() -> dict[str, Any]:
    return await _get('/api/mcp/positions')


@mcp.tool(
    name='screener_get_defense_lines',
    description='计算指定标的与周期的知行双线（白线双层EMA10 + 黄线四均线）当前位置、破位临界价与防守状态。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_defense_lines(symbol: str | None = None, interval: str | None = None) -> dict[str, Any]:
    return await _get('/api/mcp/defense-lines', {'symbol': symbol, 'interval': interval})


@mcp.tool(
    name='screener_scan_defense_lines',
    description='批量扫描自选股与持仓标的的知行双线防守状态。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_scan_defense_lines(interval: str | None = None) -> dict[str, Any]:
    return await _get('/api/mcp/defense-lines/scan', {'interval': interval})


@mcp.tool(name='screener_list_watch_rules', description='列出本地看盘提示规则及配置。', annotations=READONLY_ANNOTATIONS)
async def screener_list_watch_rules() -> dict[str, Any]:
    return await _get('/api/mcp/watch-rules')


@mcp.tool(name='screener_scan_watch_rules', description='试扫指定规则或当前启用规则；不保存触发、不发送通知。', annotations=READONLY_ANNOTATIONS)
async def screener_scan_watch_rules(rule_id: str | None = None, symbol: str | None = None) -> dict[str, Any]:
    return await _get('/api/mcp/watch-rules/scan', {'rule_id':rule_id,'symbol':symbol})


@mcp.tool(
    name='screener_get_orders',
    description='查询本地已同步的汇丰订单列表（支持按状态分类、股票代码、买卖方向过滤）。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_orders(
    category: str | None = None,
    symbol: str | None = None,
    side: str | None = None,
) -> dict[str, Any]:
    return await _get('/api/mcp/orders', {'category': category, 'symbol': symbol, 'side': side})


@mcp.tool(
    name='screener_get_realized_profit',
    description='查询基于已同步成交明细核算的已实现盈亏汇总。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_realized_profit() -> dict[str, Any]:
    return await _get('/api/mcp/orders/profit')


@mcp.tool(
    name='screener_get_notifications_history',
    description='查询近期价格预警、知行双线及模型模拟盘通知发送历史记录。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_notifications_history(limit: int = 50) -> dict[str, Any]:
    return await _get('/api/mcp/notifications/history', {'limit': limit})


@mcp.tool(
    name='screener_get_market_regime',
    description='获取三层大盘宏观温度快照（宽基 SPY/QQQ/IWM + 行业 SMH/SOXX/XLK + 宏观 ^VIX/^TNX/UUP 及门控状态）。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_market_regime() -> dict[str, Any]:
    return await _get('/api/mcp/quant/market-regime')


@mcp.tool(
    name='screener_list_models',
    description='列出全部已归档的交易决策模型版本（含纯白盒规则基线与 LightGBM 模型参数及评估摘要）。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_list_models() -> dict[str, Any]:
    return await _get('/api/mcp/quant/models')


@mcp.tool(
    name='screener_get_backtest_runs',
    description='查询历史零费率纯净沙盒回测运行记录列表（含核心收益、夏普、回撤指标）。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_backtest_runs(model_version: str | None = None, limit: int = 20) -> dict[str, Any]:
    return await _get('/api/mcp/quant/backtest-runs', {'model_version': model_version, 'limit': limit})


@mcp.tool(
    name='screener_get_backtest_detail',
    description='获取指定回测运行编号（run_id）的完整净值曲线、基准对比与逐笔白盒+SHAP中文归因交割明细。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_backtest_detail(run_id: str) -> dict[str, Any]:
    return await _get('/api/mcp/quant/backtest-detail', {'run_id': run_id})


@mcp.tool(
    name='screener_get_sim_portfolio',
    description='只读查询实时开盘模拟沙盒账户的资产净值、现金、虚拟持仓及当前止损防线（与汇丰真实账户完全隔离）。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_sim_portfolio(session_id: str = 'default-live') -> dict[str, Any]:
    return await _get('/api/mcp/quant/sim-portfolio', {'session_id': session_id})


@mcp.tool(
    name='screener_get_sim_signals',
    description='查询实时开盘模拟沙盒的近期盯盘扫描信号、模型胜率打分与中文白盒决策归因日志。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_sim_signals(session_id: str = 'default-live', limit: int = 50) -> dict[str, Any]:
    return await _get('/api/mcp/quant/sim-signals', {'session_id': session_id, 'limit': limit})


@mcp.tool(
    name='screener_get_dom_picker',
    description='只读查询 Chrome 扩展「页面元素拾取器」最新上报的脱敏 DOM 定位指纹（含推荐选择器、匹配数量、data-locale-key、aria 属性与所属容器 ID），用于辅助网页操作与扩展开发。',
    annotations=READONLY_ANNOTATIONS,
)
async def screener_get_dom_picker() -> dict[str, Any]:
    return await _get('/api/mcp/dom-picker')


if __name__ == '__main__':
    mcp.run(transport='stdio')
