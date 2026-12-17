import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Any, Callable
from uuid import UUID

import httpx

from fastapi import FastAPI, Header, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import TypeAdapter, ValidationError

from .config import DATA_DIR, SettingsStore
from .cross_predictor import predict_cross
from .hsbc_parser import parse_hsbc_positions
from .hsbc_orders import OrderSyncRequest, parse_hsbc_orders
from .hsbc_status import HsbcSessionLogCreate, HsbcStatusReport, HsbcStatusStore
from .hsbc_trade_preview import TradePreviewDraft, TradePreviewQueue
from .hsbc_profit import ExecutionDetail
from .hsbc_refresh import HsbcRefreshQueue
from .market_data import MarketData, test_proxy
from .ras_relay import ORIGIN, ConfirmationDraft, RelayPublisher, RelayTargets, credential
from .mcp_server import ScreenerService, create_mcp_server
from .schemas import (
    ActiveViewState, AlertCreate, AlertEvent, AlertItem, AppSettings, CandleSeries, CrossPredictionResult, CrossPredictorConfig,
    CrossPredictRequest, Interval, PositionItem, PositionParseRequest, PositionParseResponse, PositionSyncRequest,
    PositionSyncResponse, PositionUpsert, ProxyTestRequest, ProxyTestResult,
    QuoteData, QuoteUpdate, Symbol, TradePlanCreate, TradePlanItem, WatchlistItem,
)
from .storage import Storage

ORIGINS = ['http://localhost:5173', 'http://127.0.0.1:5173']
symbol_adapter = TypeAdapter(Symbol)


def create_app(
    data_dir: Path = DATA_DIR,
    clock: Callable[[], float] | None = None,
    allowed_extension_origin: str | None = 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc',
) -> FastAPI:
    settings = SettingsStore(data_dir / 'settings.json')
    storage = Storage(data_dir / 'screener.db')
    market = MarketData(clock) if clock else MarketData()
    hsbc_status = HsbcStatusStore(clock)
    trade_previews = TradePreviewQueue()
    refresh_requests = HsbcRefreshQueue()
    subscribers: set[asyncio.Queue[str]] = set()
    hsbc_subscribers: set[asyncio.Queue[str]] = set()
    hsbc_work_subscribers: set[asyncio.Queue[str]] = set()
    hsbc_work_seen: dict[asyncio.Queue[str], float] = {}
    active = asyncio.Event()
    active_view = ActiveViewState()
    screener_service = ScreenerService(settings, storage, market, lambda: active_view, hsbc_status)
    mcp_server = create_mcp_server(screener_service)
    mcp_http_app = mcp_server.streamable_http_app()
    relay: RelayPublisher | None = None
    relay_status = 'disabled'

    async def alert_candles(event: AlertEvent, interval: Interval) -> CandleSeries:
        return await market.candles(event.quote.symbol, interval, settings.load())

    async def publish() -> None:
        while True:
            if relay is None:
                await active.wait()
            config = settings.load()
            if not subscribers and config.data_source == 'mock':
                await asyncio.sleep(config.refresh_interval_sec)
                continue
            try:
                watched = [item.symbol for item in storage.watchlist()] if subscribers else []
                held = [item.symbol for item in storage.positions()] if subscribers else []
                broadcast_symbols = list(dict.fromkeys([*watched, *held]))
                # 预警与持仓可独立于自选，集中拉取一次快照，确保所有监控标的都有实时报价。
                symbols = list(dict.fromkeys([*broadcast_symbols, *(a.symbol for a in storage.alerts() if not a.triggered)]))
                snapshots = {quote.symbol: quote for quote in await market.quotes(symbols, config)} if symbols else {}
                events = storage.trigger(
                    snapshots, allow_mock=bool(subscribers) and config.data_source == 'mock',
                    relay_route=relay.route if relay else None,
                ) if snapshots and (subscribers or relay) else []
                if subscribers:
                    message = QuoteUpdate(quotes=[snapshots[s] for s in broadcast_symbols if s in snapshots], alerts=events).model_dump_json()
                    for queue in subscribers.copy():
                        if queue.full():
                            queue.get_nowait()
                        queue.put_nowait(message)
            except Exception:
                pass
            await asyncio.sleep(config.refresh_interval_sec)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal active_view, relay, relay_status
        storage.initialize()
        relay_config = data_dir / 'ras-relay.json'
        if relay_config.is_file():
            try:
                targets = RelayTargets.model_validate_json(relay_config.read_text(encoding='utf-8'))
                relay = RelayPublisher(targets, credential(), storage, alert_candles, settings.load)
                relay_status = 'enabled'
            except Exception as error:
                relay_status = 'configuration-error'
                logging.getLogger(__name__).warning('Ras 通知未启用（%s）', type(error).__name__)
        watched = storage.watchlist()
        if watched and active_view.updated_at is None:
            active_view = ActiveViewState(symbol=watched[0].symbol, interval=active_view.interval, indicators=active_view.indicators)
        publisher = asyncio.create_task(publish())
        forwarder = asyncio.create_task(relay.run()) if relay else None
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            tasks = [publisher, forwarder] if forwarder else [publisher]
            for task in tasks:
                task.cancel()
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                await market.aclose()

    app = FastAPI(title='US Stock Screener', lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[*ORIGINS, *([allowed_extension_origin] if allowed_extension_origin else [])], allow_methods=['GET', 'POST', 'PUT', 'DELETE'], allow_headers=['Content-Type'])
    app.mount('/mcp', mcp_http_app)
    app.state.hsbc_status = hsbc_status

    @app.get('/api/health')
    def health() -> dict[str, str]:
        return {'status': 'ok'}

    @app.get('/api/relay/status')
    def get_relay_status() -> dict[str, Any]:
        replies = storage.relay_alert_reply_counts()
        return {'state': relay_status, 'origin': relay.origin if relay else ORIGIN, 'outbox': storage.relay_counts(),
                **({'alert_feedback': replies} if replies else {})}

    @app.post('/api/relay/test')
    async def test_relay(origin: str | None = Header(default=None)) -> dict[str, int]:
        if origin not in ORIGINS:
            raise HTTPException(403, '不允许的请求来源')
        if relay is None:
            raise HTTPException(409, '公网通知未启用，请配置通知组和本机发件凭据后重启看盘工具')
        try:
            accepted, total = await relay.test_push()
        except httpx.HTTPStatusError as error:
            code = error.response.status_code
            message = '测试请求过于频繁，请稍后重试' if code == 429 else f'公网通知平台拒绝测试（HTTP {code}）'
            raise HTTPException(429 if code == 429 else 502, message) from error
        except (httpx.RequestError, ValueError, KeyError) as error:
            raise HTTPException(502, '无法确认公网平台是否接收，请先检查设备再重试') from error
        return {'accepted': accepted, 'total': total}

    def configured_relay() -> RelayPublisher:
        if relay is None:
            raise HTTPException(409, '请配置 Ras 通知组和本机发件凭据后重启看盘工具')
        return relay

    async def feedback_request(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await configured_relay().feedback_request(endpoint, payload)
        except httpx.HTTPStatusError as error:
            code = error.response.status_code
            try:
                detail = error.response.json().get('error')
            except (ValueError, AttributeError):
                detail = None
            if code in (400, 403, 404, 409, 410) and detail == '接口不存在':
                raise HTTPException(502, '当前 Ras 通知服务尚未提供反馈接口') from error
            status = code if code in (400, 403, 404, 409, 410, 429) else 502
            message = detail if isinstance(detail, str) else f'通知平台请求失败（HTTP {code}）'
            raise HTTPException(status, message) from error
        except (httpx.RequestError, ValueError) as error:
            raise HTTPException(502, '暂时无法确认通知平台结果，请稍后重试') from error

    @app.get('/api/relay/feedback-targets')
    async def feedback_targets() -> dict[str, Any]:
        return await feedback_request('feedback-targets', configured_relay().route)

    def confirmation_item(row: dict[str, Any]) -> dict[str, Any]:
        info = json.loads(row['payload'])
        return {'id': row['id'], 'relay_id': row['relay_id'], 'created': row['created'],
                'question': info['feedback']['question'], 'round': info['feedback']['round'],
                'device_ids': info['deviceIds']}

    @app.get('/api/relay/confirmations')
    def list_confirmations() -> list[dict[str, Any]]:
        return [confirmation_item(row) for row in storage.confirmations()]

    async def send_confirmation(row: dict[str, Any]) -> dict[str, Any]:
        if row['relay_id'] is None:
            payload = json.loads(row['payload'])
            config = configured_relay().route
            if payload['groupId'] != config['groupId'] or (
                config.get('deviceIds') and not set(payload['deviceIds']).issubset(config['deviceIds'])
            ):
                raise HTTPException(409, '原目标与当前通知配置不一致')
            result = await feedback_request('feedback-messages', payload)
            try:
                relay_id = str(UUID(result['id']))
                if result.get('feedback') is not True:
                    raise ValueError('反馈未登记')
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                raise HTTPException(502, '通知平台未确认已登记反馈，可重试原请求') from error
            storage.mark_confirmation(row['id'], relay_id)
            row['relay_id'] = relay_id
        return confirmation_item(row)

    @app.post('/api/relay/confirmations')
    async def create_confirmation(draft: ConfirmationDraft, origin: str | None = Header(default=None)) -> dict[str, Any]:
        if origin not in ORIGINS:
            raise HTTPException(403, '不允许的请求来源')
        config = configured_relay().route
        devices = sorted(str(device) for device in draft.device_ids)
        if config.get('deviceIds') and not set(devices).issubset(config['deviceIds']):
            raise HTTPException(403, '目标设备不在本机发件配置中')
        request_id = str(draft.id)
        previous = storage.confirmation(str(draft.previous_id)) if draft.previous_id else None
        if draft.previous_id and (not previous or not previous['relay_id']):
            raise HTTPException(409, '上一轮尚未发出')
        last = json.loads(previous['payload'])['feedback'] if previous else None
        feedback = {
            'taskId': last['taskId'] if last else request_id,
            'round': last['round'] + 1 if last else 1,
            'question': draft.question, 'mode': draft.mode, 'policy': draft.policy,
            'options': [{'id': f'option-{i}', 'label': label} for i, label in enumerate(draft.options, 1)],
            'deadlineAt': draft.deadline_at,
        }
        payload = {'groupId': config['groupId'], 'deviceIds': devices, 'requestId': request_id,
                   'title': f"美股看盘 · 确认请求（第 {feedback['round']} 轮）",
                   'body': '打开通知详情查看问题并回复。', 'feedback': feedback}
        row = storage.save_confirmation(request_id, payload)
        if json.loads(row['payload']) != payload:
            raise HTTPException(409, '请求编号已经用于另一条确认')
        return await send_confirmation(row)

    @app.post('/api/relay/confirmations/{request_id}/retry')
    async def retry_confirmation(request_id: UUID, origin: str | None = Header(default=None)) -> dict[str, Any]:
        if origin not in ORIGINS:
            raise HTTPException(403, '不允许的请求来源')
        row = storage.confirmation(str(request_id))
        if not row:
            raise HTTPException(404, '确认请求不存在')
        return await send_confirmation(row)

    @app.get('/api/relay/confirmations/{request_id}')
    async def read_confirmation(request_id: UUID) -> dict[str, Any]:
        row = storage.confirmation(str(request_id))
        if not row or not row['relay_id']:
            raise HTTPException(404, '确认请求尚未发出')
        return await feedback_request('feedback', {'id': row['relay_id']})

    def hsbc_status_snapshot() -> dict[str, Any]:
        now = monotonic()
        return {**hsbc_status.get_status().model_dump(mode='json'),
                'extension_online': any(now - seen <= 55 for seen in hsbc_work_seen.values())}

    def publish_hsbc_status() -> None:
        message = json.dumps(hsbc_status_snapshot(), ensure_ascii=False)
        for queue in hsbc_subscribers.copy():
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(message)

    def wake_hsbc_extension() -> None:
        # 沿用旧版唤醒消息，订单和手动检查仍由各自的接口单次领取。
        for queue in hsbc_work_subscribers.copy():
            if queue.empty():
                queue.put_nowait('trade-preview')

    def record_backend_session_log(
        event: str,
        *,
        status: str | None = None,
        page: str | None = None,
        diagnostic: str = '',
        reason: str = '',
    ) -> None:
        try:
            storage.append_hsbc_session_log(
                'backend',
                {
                    'event': event,
                    'status': status,
                    'page': page,
                    'diagnostic': diagnostic[:160],
                    'reason': reason[:160],
                },
            )
        except Exception:
            pass

    @app.get('/api/hsbc/status')
    async def get_hsbc_status() -> dict[str, Any]:
        return hsbc_status_snapshot()

    @app.post('/api/hsbc/session-logs')
    def create_hsbc_session_log(
        payload: HsbcSessionLogCreate, origin: str | None = Header(default=None)
    ) -> dict[str, Any]:
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(403, detail='不允许的日志上报来源')
        return storage.append_hsbc_session_log('extension', payload.model_dump(mode='json'))

    @app.get('/api/hsbc/session-logs')
    def get_hsbc_session_logs(
        limit: int = Query(default=200, ge=1, le=1000),
        event: str | None = None,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        return storage.list_hsbc_session_logs(limit=limit, event=event, since=since)

    @app.get('/api/hsbc/session-logs/summary')
    def get_hsbc_session_logs_summary(since: str | None = None) -> dict[str, Any]:
        return storage.summarize_hsbc_session_logs(since=since)

    @app.post('/api/hsbc/refresh/{kind}')
    async def create_hsbc_refresh(kind: str, origin: str | None = Header(default=None)) -> dict[str, Any]:
        if origin not in ORIGINS:
            raise HTTPException(403, '不允许的请求来源')
        if kind not in ('positions', 'orders'):
            raise HTTPException(422, '无效检查类型')
        result = refresh_requests.create(kind)
        wake_hsbc_extension()
        return result

    @app.post('/api/hsbc/refresh-claim')
    def claim_hsbc_refresh(origin: str | None = Header(default=None)) -> dict[str, Any] | None:
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(403, '不允许的扩展来源')
        return refresh_requests.claim()

    @app.get('/api/hsbc/refresh/{request_id}')
    def hsbc_refresh_status(request_id: str) -> dict[str, Any]:
        result = refresh_requests.get(request_id)
        if result is None:
            raise HTTPException(404, '检查请求不存在')
        return result

    @app.post('/api/hsbc/refresh/{request_id}/result')
    def finish_hsbc_refresh(request_id: str, payload: dict[str, Any], origin: str | None = Header(default=None)) -> dict[str, bool]:
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(403, '不允许的扩展来源')
        if not isinstance(payload.get('ok'), bool) or not isinstance(payload.get('message', ''), str):
            raise HTTPException(422, '无效检查结果')
        if not refresh_requests.finish(request_id, payload['ok'], payload.get('message', '')):
            raise HTTPException(409, '请求已过期或完成')
        return {'ok': True}

    @app.post('/api/hsbc/trade-preview')
    async def create_trade_preview(draft: TradePreviewDraft, origin: str | None = Header(default=None)) -> dict[str, Any]:
        if origin not in ORIGINS:
            raise HTTPException(status_code=403, detail='不允许的请求来源')
        position = storage.position(draft.symbol)
        if not position:
            raise HTTPException(status_code=400, detail='只能为已持仓股票创建预览')
        if draft.side == 'SELL' and draft.quantity > position.available_shares:
            raise HTTPException(status_code=400, detail='卖出数量超过本地可交易数量，请先同步持仓')
        bank = hsbc_status.get_status()
        if bank.status != 'connected':
            raise HTTPException(status_code=409, detail='汇丰未连接，请在 Chrome 手动登录或重新登录后再试')
        if bank.diagnostic in ('dashboard_authenticated', 'trading_platform_initializing'):
            raise HTTPException(status_code=409, detail='股票交易平台尚未就绪，请在 Chrome 打开股票交易页面后再试')
        try:
            result = trade_previews.create(draft)
            # 推送只包含唤醒信号，订单内容仍须通过受控接口单次领取。
            wake_hsbc_extension()
            return result
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get('/api/hsbc/trade-submissions')
    def trade_submissions() -> list[dict[str, Any]]:
        return trade_previews.submissions()

    @app.get('/api/hsbc/trade-preview/{request_id}')
    def trade_preview_status(request_id: str) -> dict[str, Any]:
        result = trade_previews.status(request_id)
        if result is None:
            raise HTTPException(status_code=404, detail='预览请求不存在')
        return result

    @app.post('/api/hsbc/trade-preview-claim')
    def claim_trade_preview(origin: str | None = Header(default=None)) -> dict[str, Any] | None:
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(status_code=403, detail='不允许的扩展来源')
        return trade_previews.claim()

    @app.post('/api/hsbc/trade-preview/{request_id}/result')
    def finish_trade_preview(request_id: str, payload: dict[str, str], origin: str | None = Header(default=None)) -> dict[str, bool]:
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(status_code=403, detail='不允许的扩展来源')
        status = payload.get('status')
        if status not in ('ready', 'failed', 'submitted'):
            raise HTTPException(status_code=400, detail='无效状态')
        if not trade_previews.finish(request_id, status, payload.get('message', '')):
            raise HTTPException(status_code=409, detail='请求已过期或完成')
        return {'ok': True}

    @app.post('/api/hsbc/status')
    async def report_hsbc_status(payload: HsbcStatusReport, origin: str | None = Header(default=None)) -> dict[str, Any]:
        # Origin 校验是网页扩展的跨源安全边界；本机其他客户端不应伪造扩展状态。
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(status_code=403, detail='不允许的状态上报来源')
        previous = hsbc_status.get_status()
        result = hsbc_status.report(payload)
        if (
            previous.stale
            or previous.status != result.status
            or previous.page != result.page
            or previous.diagnostic != result.diagnostic
        ):
            record_backend_session_log(
                'backend_status_changed',
                status=result.status,
                page=result.page,
                diagnostic=result.diagnostic,
                reason=f'{previous.status}->{result.status}' if previous.status != result.status else '',
            )
        publish_hsbc_status()
        return result.model_dump(mode='json')

    @app.get('/api/view-state')
    def get_view_state() -> ActiveViewState:
        return active_view

    @app.put('/api/view-state')
    def put_view_state(state: ActiveViewState) -> ActiveViewState:
        nonlocal active_view
        active_view = state.model_copy(update={'updated_at': datetime.now(UTC)})
        return active_view

    @app.get('/api/mcp/active-view')
    async def mcp_active_view() -> dict[str, Any]:
        return await screener_service.active_view_payload()

    @app.get('/api/mcp/full-analysis')
    async def mcp_full_analysis(symbol: str | None = None, include_unselected_intervals: bool = True) -> dict[str, Any]:
        return await screener_service.full_analysis_payload(symbol=symbol, include_unselected_intervals=include_unselected_intervals)

    @app.get('/api/mcp/candles-detail')
    async def mcp_candles_detail(symbol: str | None = None, interval: Interval | None = None, limit: int = 30) -> dict[str, Any]:
        return await screener_service.candles_detail_payload(symbol=symbol, interval=interval, limit=limit)

    @app.get('/api/mcp/cross-prediction')
    async def mcp_cross_prediction(
        symbol: str | None = None,
        interval: Interval | None = None,
        higher_tf: Interval | None = '1d',
        fast_period: int = 5,
        slow_period: int = 20,
    ) -> dict[str, Any]:
        return await screener_service.cross_prediction_payload(
            symbol=symbol,
            interval=interval,
            higher_tf=higher_tf,
            fast_period=fast_period,
            slow_period=slow_period,
        )

    @app.get('/api/mcp/watchlist-overview')
    async def mcp_watchlist_overview() -> dict[str, Any]:
        return await screener_service.watchlist_overview_payload()

    @app.get('/api/mcp/positions')
    async def mcp_positions() -> dict[str, Any]:
        return await screener_service.positions_payload()

    @app.get('/api/settings')
    def get_settings() -> AppSettings:
        return settings.load()

    @app.put('/api/settings')
    def put_settings(config: AppSettings) -> AppSettings:
        return settings.save(config)

    @app.post('/api/settings/test-proxy')
    async def proxy_check(request: ProxyTestRequest) -> ProxyTestResult:
        return await test_proxy(request.proxy_url)

    @app.get('/api/watchlist')
    def watchlist() -> list[WatchlistItem]:
        return storage.watchlist()

    @app.post('/api/watchlist', status_code=201)
    def add_symbol(item: WatchlistItem) -> WatchlistItem:
        return storage.add_symbol(item)

    def deleted(found: bool) -> Response:
        if not found:
            raise HTTPException(404, '记录不存在')
        return Response(status_code=204)

    @app.delete('/api/watchlist/{symbol}', status_code=204)
    def delete_symbol(symbol: Symbol) -> Response:
        return deleted(storage.delete_symbol(symbol))

    @app.get('/api/quotes')
    async def quotes(symbols: str = '') -> list[QuoteData]:
        if not symbols.strip():
            return []
        parts = symbols.split(',')
        if len(parts) > 50:
            raise HTTPException(422, '一次最多查询 50 个代码')
        try:
            validated = list(dict.fromkeys(symbol_adapter.validate_python(part) for part in parts))
        except ValidationError as exc:
            raise HTTPException(422, '包含无效的美股代码') from exc
        return await market.quotes(validated, settings.load())

    @app.get('/api/quote/{symbol}')
    async def quote(symbol: Symbol) -> QuoteData:
        return await market.quote(symbol, settings.load())

    @app.get('/api/candles/{symbol}')
    async def candles(symbol: Symbol, interval: Interval = '5m') -> CandleSeries:
        return await market.candles(symbol, interval, settings.load())

    @app.post('/api/signals/predict')
    def predict_signal(payload: CrossPredictRequest) -> CrossPredictionResult:
        return predict_cross(
            symbol=payload.symbol,
            interval=payload.interval,
            candles=payload.candles,
            config=payload.config,
            higher_tf_candles=payload.higher_tf_candles,
        )

    @app.get('/api/signals/{symbol}')
    async def signal_for_symbol(
        symbol: Symbol,
        interval: Interval = '1h',
        fast_period: int = 5,
        slow_period: int = 20,
        lookback_chop: int = 20,
        max_est_bars: int = 3,
        higher_tf: Interval | None = None,
    ) -> CrossPredictionResult:
        try:
            cfg = CrossPredictorConfig(
                fast_period=fast_period,
                slow_period=slow_period,
                lookback_chop=lookback_chop,
                max_est_bars=max_est_bars,
            )
        except ValidationError as exc:
            raise HTTPException(422, '预测引擎参数无效') from exc
        config = settings.load()
        if higher_tf and higher_tf != interval:
            main_series, htf_series = await asyncio.gather(
                market.candles(symbol, interval, config),
                market.candles(symbol, higher_tf, config),
            )
            higher_candles = htf_series.candles
        else:
            main_series = await market.candles(symbol, interval, config)
            higher_candles = None
        return predict_cross(
            symbol=symbol,
            interval=interval,
            candles=main_series.candles,
            config=cfg,
            higher_tf_candles=higher_candles,
        )

    @app.get('/api/alerts')
    def alerts() -> list[AlertItem]:
        return storage.alerts()

    @app.post('/api/alerts', status_code=201)
    def add_alert(alert: AlertCreate) -> AlertItem:
        if alert.ask_feedback and relay is None:
            raise HTTPException(409, '请先配置 Ras 通知转发，再创建需要反馈的预警')
        return storage.add_alert(alert)

    @app.delete('/api/alerts/{alert_id}', status_code=204)
    def delete_alert(alert_id: int) -> Response:
        return deleted(storage.delete_alert(alert_id))

    @app.post('/api/alerts/{alert_id}/reset')
    def reset_alert(alert_id: int) -> AlertItem:
        alert = storage.reset_alert(alert_id)
        if alert is None:
            raise HTTPException(404, '预警不存在')
        return alert

    @app.get('/api/trade-plans')
    def plans() -> list[TradePlanItem]:
        return storage.plans()

    @app.post('/api/trade-plans', status_code=201)
    def add_plan(plan: TradePlanCreate) -> TradePlanItem:
        return storage.add_plan(plan)

    @app.delete('/api/trade-plans/{plan_id}', status_code=204)
    def delete_plan(plan_id: int) -> Response:
        return deleted(storage.delete_plan(plan_id))

    @app.post('/api/orders/sync')
    def sync_orders(payload: OrderSyncRequest) -> dict[str, int]:
        try:
            orders = parse_hsbc_orders([item.model_dump(mode='json') for item in payload.orders])
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return storage.upsert_orders(orders)

    @app.get('/api/hsbc/sync-times')
    def hsbc_sync_times() -> dict[str, str | None]:
        return storage.hsbc_sync_times()

    @app.get('/api/orders')
    def list_orders(category: str | None = None, symbol: str | None = None, side: str | None = None,
                    date_from: str | None = None, date_to: str | None = None) -> list[Any]:
        if category is not None and category not in {'filled', 'pending', 'invalid'}:
            raise HTTPException(422, '订单分类无效')
        if side is not None and side not in {'BUY', 'SELL'}:
            raise HTTPException(422, '交易方向无效')
        for value in (date_from, date_to):
            if value is not None:
                try:
                    datetime.strptime(value, '%Y-%m-%d')
                except ValueError as exc:
                    raise HTTPException(422, '日期必须使用 YYYY-MM-DD 格式') from exc
        if date_from and date_to and date_from > date_to:
            raise HTTPException(422, '开始日期不能晚于结束日期')
        return storage.orders(category, symbol, side, date_from, date_to)

    @app.get('/api/orders/summary')
    def order_summary(category: str | None = None, symbol: str | None = None, side: str | None = None) -> list[Any]:
        if category is not None and category not in {'filled', 'pending', 'invalid'}:
            raise HTTPException(422, '订单分类无效')
        if side is not None and side not in {'BUY', 'SELL'}:
            raise HTTPException(422, '交易方向无效')
        return storage.order_summary(category, symbol, side)

    @app.get('/api/orders/profit')
    def order_profit() -> dict[str, Any]:
        return storage.realized_profit()

    @app.post('/api/orders/execution-needed')
    def needed_execution_details(origin: str | None = Header(default=None)) -> list[str]:
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(403, '不允许的扩展来源')
        return storage.missing_execution_references()

    @app.post('/api/orders/execution-detail')
    def save_order_execution_detail(detail: ExecutionDetail, origin: str | None = Header(default=None)) -> dict[str, bool]:
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(403, '不允许的扩展来源')
        try:
            storage.save_execution_detail(detail)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return {'ok': True}

    @app.get('/api/positions')
    def list_positions() -> list[PositionItem]:
        return storage.positions()

    @app.put('/api/positions/{symbol}')
    def upsert_position(symbol: Symbol, payload: PositionUpsert) -> PositionItem:
        return storage.upsert_position(payload.model_copy(update={'symbol': symbol}))

    @app.delete('/api/positions/{symbol}', status_code=204)
    def delete_position(symbol: Symbol) -> Response:
        return deleted(storage.delete_position(symbol))

    @app.post('/api/positions/parse-hsbc')
    def parse_hsbc(payload: PositionParseRequest) -> PositionParseResponse:
        return parse_hsbc_positions(payload.raw_text)

    @app.post('/api/positions/sync')
    def sync_positions(payload: PositionSyncRequest) -> PositionSyncResponse:
        saved = storage.sync_positions(payload.positions, replace_all=payload.replace_all)
        if payload.auto_watch:
            for item in saved:
                if item.shares > 0:
                    storage.add_symbol(WatchlistItem(symbol=item.symbol))
        return PositionSyncResponse(synced=len(saved), positions=saved, synced_at=datetime.now(UTC))

    @app.websocket('/ws/hsbc-work')
    async def hsbc_work_socket(socket: WebSocket) -> None:
        if allowed_extension_origin is None or socket.headers.get('origin') != allowed_extension_origin:
            await socket.close(code=1008)
            return
        await socket.accept()
        was_online_before = hsbc_status_snapshot()['extension_online']
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        hsbc_work_subscribers.add(queue)
        hsbc_work_seen[queue] = monotonic()
        if not was_online_before:
            current_bank = hsbc_status.get_status()
            record_backend_session_log(
                'backend_extension_online',
                status=current_bank.status,
                page=current_bank.page,
                diagnostic=current_bank.diagnostic,
            )
        publish_hsbc_status()
        queue.put_nowait('trade-preview')

        async def send() -> None:
            while True:
                await socket.send_text(await queue.get())

        async def listen() -> None:
            while True:
                event = await socket.receive()
                if event['type'] == 'websocket.disconnect':
                    return
                if event.get('text') == 'ping':
                    was_online = hsbc_status_snapshot()['extension_online']
                    hsbc_work_seen[queue] = monotonic()
                    if not was_online:
                        publish_hsbc_status()
                    await socket.send_text('pong')

        tasks = {asyncio.create_task(send()), asyncio.create_task(listen())}
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            hsbc_work_subscribers.discard(queue)
            hsbc_work_seen.pop(queue, None)
            if not hsbc_status_snapshot()['extension_online']:
                previous_bank = hsbc_status.get_status()
                # 新连接必须重新证明银行状态，旧会话不能继续放行。
                hsbc_status.invalidate()
                record_backend_session_log(
                    'backend_extension_offline',
                    status=previous_bank.status,
                    page=previous_bank.page,
                    diagnostic=previous_bank.diagnostic,
                    reason='extension_work_socket_closed',
                )
            publish_hsbc_status()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @app.websocket('/ws/hsbc-status')
    async def hsbc_status_socket(socket: WebSocket) -> None:
        if socket.headers.get('origin') not in [None, *ORIGINS]:
            await socket.close(code=1008)
            return
        await socket.accept()
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        hsbc_subscribers.add(queue)
        queue.put_nowait(json.dumps(hsbc_status_snapshot(), ensure_ascii=False))

        async def send() -> None:
            while True:
                await socket.send_text(await queue.get())

        async def listen() -> None:
            while (await socket.receive())['type'] != 'websocket.disconnect':
                pass

        tasks = {asyncio.create_task(send()), asyncio.create_task(listen())}
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            hsbc_subscribers.discard(queue)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @app.websocket('/ws/quotes')
    async def quote_socket(socket: WebSocket) -> None:
        if socket.headers.get('origin') not in [None, *ORIGINS]:
            await socket.close(code=1008)
            return
        await socket.accept()
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=16)
        subscribers.add(queue)
        active.set()

        async def send() -> None:
            while True:
                await socket.send_text(await queue.get())

        async def listen() -> None:
            while (await socket.receive())['type'] != 'websocket.disconnect':
                pass

        tasks = {asyncio.create_task(send()), asyncio.create_task(listen())}
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            subscribers.discard(queue)
            if not subscribers:
                active.clear()

    return app


app = create_app()
