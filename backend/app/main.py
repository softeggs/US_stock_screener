import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, time
from typing import Any, Callable
from uuid import UUID, uuid4

import anyio
import httpx

from fastapi import FastAPI, Header, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import TypeAdapter, ValidationError

from .config import DATA_DIR, SettingsStore
from .cross_predictor import predict_cross
from .defense_lines import evaluate_defense_lines
from .hsbc_parser import parse_hsbc_positions
from .hsbc_orders import OrderSyncRequest, parse_hsbc_orders
from .hsbc_status import (
    HsbcSessionLogCreate,
    HsbcStatusReport,
    HsbcStatusStore,
    is_hsbc_midnight_check_window,
    is_hsbc_overnight_watch_window,
)
from .hsbc_trade_preview import TradePreviewDraft, TradePreviewQueue
from .hsbc_profit import ExecutionDetail
from .hsbc_refresh import HsbcRefreshQueue
from .market_data import MarketData, test_proxy
from .ras_relay import BEIJING, ORIGIN, ConfirmationDraft, RelayPublisher, RelayTargets, credential
from .rule_replay import RuleReplayKlineResult, RuleReplayRequest, RuleReplayResult, RuleReplayService
from .mcp_server import ScreenerService, create_mcp_server
from .schemas import (
    ActiveViewState, AlertCreate, AlertEvent, AlertItem, AppSettings, CandleSeries, CrossPredictionResult, CrossPredictorConfig,
    CrossPredictRequest, DefenseEventType, DefenseInterval, DefenseLineConfig, DefenseLineEvaluation, DefenseLineEvent,
    Interval, NotificationHistoryItem, NotificationSettings, PositionItem, PositionParseRequest, PositionParseResponse, PositionSyncRequest,
    PositionSyncResponse, PositionUpsert, ProxyTestRequest, ProxyTestResult,
    QuoteData, QuoteUpdate, Symbol, TradePlanCreate, TradePlanItem, WatchlistItem, WatchRuleEvent,
)
from .storage import Storage
from .watch_rules.base import WatchRuleBatchScan, WatchRuleBatchScanResult, WatchRuleConfig, WatchRuleItem, WatchRuleScan, WatchRuleScanResult

try:
    from .quant_service import QuantService
except ModuleNotFoundError:
    # 普通看盘不依赖研究工作树及其机器学习依赖。
    QuantService = None

ORIGINS = ['http://localhost:5173', 'http://127.0.0.1:5173']
symbol_adapter = TypeAdapter(Symbol)


def create_app(
    data_dir: Path = DATA_DIR,
    clock: Callable[[], float] | None = None,
    allowed_extension_origin: str | None = 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc',
    hsbc_monitor_interval_sec: float = 15.0,
    hsbc_check_wait_sec: float = 3.0,
) -> FastAPI:
    settings = SettingsStore(data_dir / 'settings.json')
    storage = Storage(data_dir / 'screener.db')
    market = MarketData(clock) if clock else MarketData()
    hsbc_status = HsbcStatusStore(clock)
    dom_picker_snapshot: dict[str, Any] = {
        'host': '',
        'path': '',
        'updated_at': None,
        'count': 0,
        'items': [],
    }
    last_confirmed_hsbc_status: str | None = None
    last_expired_alert_ts: float = 0.0
    trade_previews = TradePreviewQueue()
    refresh_requests = HsbcRefreshQueue()
    subscribers: set[asyncio.Queue[str]] = set()
    hsbc_subscribers: set[asyncio.Queue[str]] = set()
    hsbc_work_subscribers: set[asyncio.Queue[str]] = set()
    hsbc_work_seen: dict[asyncio.Queue[str], float] = {}
    active = asyncio.Event()
    active_view = ActiveViewState()
    relay: RelayPublisher | None = None
    relay_status = 'disabled'
    quant_service = QuantService(
        settings,
        storage,
        market,
        get_relay_route=lambda: relay.route if relay else None,
    ) if QuantService is not None else None
    screener_service = ScreenerService(
        settings,
        storage,
        market,
        lambda: active_view,
        hsbc_status,
        quant_service=quant_service,
        get_dom_picker=lambda: dict(dom_picker_snapshot),
    )
    rule_replay = RuleReplayService(storage=storage)
    mcp_server = create_mcp_server(screener_service)
    mcp_http_app = mcp_server.streamable_http_app()

    async def alert_candles(event: AlertEvent, interval: Interval) -> CandleSeries:
        return await market.candles(event.quote.symbol, interval, settings.load())

    async def defense_candles(symbol: str, interval: Interval) -> CandleSeries:
        return await market.candles(symbol, interval, settings.load())

    def defense_targets(cfg: DefenseLineConfig) -> list[str]:
        if cfg.scope == 'custom':
            return list(dict.fromkeys(cfg.custom_symbols))
        held = [item.symbol for item in storage.positions() if item.shares > 0]
        if cfg.scope == 'positions':
            return list(dict.fromkeys(held))
        watched = [item.symbol for item in storage.watchlist()]
        return list(dict.fromkeys([*held, *watched]))

    def match_defense_event(cfg: DefenseLineConfig, status: str) -> DefenseEventType | None:
        mapping: dict[str, tuple[DefenseEventType, bool]] = {
            'PRE_BREAK_WHITE': ('PRE_BREAK_WHITE', cfg.notify_pre_white),
            'BROKEN_WHITE': ('BROKEN_WHITE', cfg.notify_break_white),
            'PRE_BREAK_YELLOW': ('PRE_BREAK_YELLOW', cfg.notify_pre_yellow),
            'BROKEN_YELLOW': ('BROKEN_YELLOW', cfg.notify_break_yellow),
        }
        entry = mapping.get(status)
        return entry[0] if entry and entry[1] else None

    async def evaluate_defense_symbol(
        symbol: str,
        interval: Interval,
        cfg: DefenseLineConfig,
        config: AppSettings,
        live_quote: QuoteData | None = None,
    ) -> DefenseLineEvaluation:
        series = await market.candles(symbol, interval, config)
        live_price = live_quote.price if live_quote and live_quote.source == series.source else None
        return evaluate_defense_lines(
            symbol,
            interval,
            series.candles,
            live_price=live_price,
            source=series.source,
            warn_threshold_pct=cfg.warn_threshold_pct,
        )

    last_defense_scan = 0.0
    last_quant_scan = 0.0
    last_rule_scan = float('-inf')

    def push(message: QuoteUpdate) -> None:
        payload=message.model_dump_json()
        for queue in subscribers.copy():
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(payload)

    async def publish_rules() -> None:
        # 独立任务，避免小时线慢请求阻塞看盘报价广播；配置 Ras 通道后无浏览器连接也持续扫描。
        nonlocal last_rule_scan
        while True:
            if relay is None:
                await active.wait()
            now=monotonic()
            if (subscribers or relay is not None) and now-last_rule_scan>=60.:
                last_rule_scan=now
                try:
                    events=await screener_service.watch_rules.live_events(relay_route=relay.route if relay else None)
                    if events and subscribers:
                        push(QuoteUpdate(quotes=[],alerts=[],rule_events=events))
                except Exception:
                    logging.getLogger(__name__).exception('看盘规则扫描失败')
            await asyncio.sleep(5)

    async def publish() -> None:
        nonlocal last_defense_scan, last_quant_scan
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
                defense_events: list[DefenseLineEvent] = []
                now_mono = monotonic()
                notif_cfg = storage.notification_settings().defense_lines
                if notif_cfg.enabled and (subscribers or relay) and (now_mono - last_defense_scan >= 30.0):
                    last_defense_scan = now_mono
                    targets = defense_targets(notif_cfg)
                    if targets:
                        evals = await asyncio.gather(
                            *(evaluate_defense_symbol(sym, notif_cfg.interval, notif_cfg, config, snapshots.get(sym)) for sym in targets),
                            return_exceptions=True,
                        )
                        for item in evals:
                            if not isinstance(item, DefenseLineEvaluation):
                                continue
                            if item.source == 'mock' and not (bool(subscribers) and config.data_source == 'mock'):
                                continue
                            ev_type = match_defense_event(notif_cfg, item.status)
                            if ev_type is None:
                                continue
                            defense_event = DefenseLineEvent(
                                event_type=ev_type,
                                evaluation=item,
                                triggered_at=datetime.now(UTC),
                            )
                            recorded = storage.record_defense_event(
                                defense_event,
                                cooldown_minutes=notif_cfg.cooldown_minutes,
                                relay_route=relay.route if relay else None,
                            )
                            if recorded:
                                defense_events.append(defense_event)
                if subscribers:
                    push(QuoteUpdate(quotes=[snapshots[s] for s in broadcast_symbols if s in snapshots],
                                     alerts=events,defense_events=defense_events))
                # 独立非阻塞扫描运行中的实时模拟盘会话（每 60 秒一次）
                if quant_service is not None and now_mono - last_quant_scan >= 60.0:
                    last_quant_scan = now_mono
                    await quant_service.scan_running_live_sessions()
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
                relay = RelayPublisher(targets, credential(), storage, alert_candles, settings.load, defense_candles)
                relay_status = 'enabled'
            except Exception as error:
                relay_status = 'configuration-error'
                logging.getLogger(__name__).warning('Ras 通知未启用（%s）', type(error).__name__)
        watched = storage.watchlist()
        if watched and active_view.updated_at is None:
            active_view = ActiveViewState(symbol=watched[0].symbol, interval=active_view.interval, indicators=active_view.indicators)
        publisher = asyncio.create_task(publish())
        rule_publisher = asyncio.create_task(publish_rules())
        hsbc_monitor = asyncio.create_task(monitor_hsbc_session())
        forwarder = asyncio.create_task(relay.run()) if relay else None
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            tasks = [publisher, rule_publisher, hsbc_monitor] + ([forwarder] if forwarder else [])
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
    app.state.rule_replay = rule_replay

    @app.get('/api/health')
    def health() -> dict[str, str]:
        return {'status': 'ok'}

    @app.get('/api/relay/status')
    def get_relay_status() -> dict[str, Any]:
        replies = storage.relay_alert_reply_counts()
        return {'state': relay_status, 'origin': relay.origin if relay else ORIGIN, 'outbox': storage.relay_counts(),
                **({'alert_feedback': replies} if replies else {})}

    @app.get('/api/notifications/settings', response_model=NotificationSettings)
    def get_notification_settings() -> NotificationSettings:
        return storage.notification_settings()

    @app.put('/api/notifications/settings', response_model=NotificationSettings)
    def put_notification_settings(payload: NotificationSettings) -> NotificationSettings:
        return storage.save_notification_settings(payload)

    @app.get('/api/notifications/history', response_model=list[NotificationHistoryItem])
    def get_notification_history(limit: int = Query(default=50, ge=1, le=200)) -> list[NotificationHistoryItem]:
        return storage.relay_history(limit=limit)

    @app.get('/api/watch-rules', response_model=list[WatchRuleItem])
    def list_watch_rules() -> list[WatchRuleItem]:
        return screener_service.watch_rules.items()

    @app.get('/api/watch-rules/events')
    def list_watch_rule_events(limit: int=Query(default=50,ge=1,le=200),rule_id: str|None=None) -> list[WatchRuleEvent]:
        return storage.watch_rule_events(limit,rule_id)

    @app.get('/api/watch-rules/connors-exit-monitor')
    async def get_connors_exit_monitor() -> dict[str, Any]:
        return await screener_service.watch_rules.connors_exit_monitor()

    @app.put('/api/watch-rules/{rule_id}', response_model=WatchRuleItem)
    def update_watch_rule(rule_id: str, config: WatchRuleConfig) -> WatchRuleItem:
        try:
            return screener_service.watch_rules.save(rule_id,config)
        except KeyError as exc:
            raise HTTPException(404,'未知看盘规则') from exc
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc

    @app.post('/api/watch-rules/scan-batch', response_model=WatchRuleBatchScanResult)
    async def scan_watch_rules_batch(payload: WatchRuleBatchScan) -> WatchRuleBatchScanResult:
        return await screener_service.watch_rules.scan_batch(
            rule_ids=payload.rule_ids,
            symbols=payload.symbols,
            mode=payload.mode,
            min_hits=payload.min_hits,
        )

    @app.post('/api/watch-rules/{rule_id}/scan', response_model=WatchRuleScanResult)
    async def scan_watch_rule(rule_id: str,payload: WatchRuleScan) -> WatchRuleScanResult:
        try:
            return await screener_service.watch_rules.scan(
                rule_id,
                payload.symbols,
                draft_config=payload.draft_config,
            )
        except KeyError as exc:
            raise HTTPException(404,'未知看盘规则') from exc
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc

    @app.get('/api/rule-replay/meta')
    def get_rule_replay_meta() -> dict[str, Any]:
        return app.state.rule_replay.meta()

    @app.post('/api/rule-replay/run', response_model=RuleReplayResult)
    def run_rule_replay(payload: RuleReplayRequest) -> RuleReplayResult:
        try:
            return app.state.rule_replay.run(payload)
        except FileNotFoundError as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get('/api/rule-replay/kline', response_model=RuleReplayKlineResult)
    def get_rule_replay_kline(
        symbol: Symbol,
        interval: str = Query(default='1h', pattern='^(1h|1d)$'),
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> RuleReplayKlineResult:
        try:
            return app.state.rule_replay.kline_payload(
                symbol=symbol,
                interval=interval,  # type: ignore[arg-type]
                start_date=start_date,
                end_date=end_date,
            )
        except FileNotFoundError as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get('/api/defense-lines/scan', response_model=list[DefenseLineEvaluation])
    async def scan_defense_lines_api(interval: DefenseInterval | None = Query(default=None)) -> list[DefenseLineEvaluation]:
        cfg = storage.notification_settings().defense_lines
        use_interval: Interval = interval or cfg.interval
        targets = defense_targets(cfg)
        if not targets:
            return []
        config = settings.load()
        quotes = {q.symbol: q for q in await market.quotes(targets, config)}
        results = await asyncio.gather(
            *(evaluate_defense_symbol(sym, use_interval, cfg, config, quotes.get(sym)) for sym in targets),
            return_exceptions=True,
        )
        return [item for item in results if isinstance(item, DefenseLineEvaluation)]

    @app.get('/api/defense-lines/{symbol}', response_model=DefenseLineEvaluation)
    async def get_defense_line(symbol: Symbol, interval: Interval = Query(default='1d')) -> DefenseLineEvaluation:
        cfg = storage.notification_settings().defense_lines
        config = settings.load()
        quotes = await market.quotes([symbol], config)
        live_quote = quotes[0] if quotes else None
        return await evaluate_defense_symbol(symbol, interval, cfg, config, live_quote)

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

    def request_hsbc_status_check() -> None:
        # 00:00 主动唤醒扩展重新检查银行页面实时登录态。
        for queue in hsbc_work_subscribers.copy():
            if queue.full():
                queue.get_nowait()
            queue.put_nowait('check-status')

    async def monitor_hsbc_session() -> None:
        # 每个美股交易日北京时间 00:00 执行一次登录检查，未登录则发 Ras 提醒。
        while True:
            try:
                now_ts = clock() if clock else time()
                now_utc = datetime.fromtimestamp(now_ts, UTC)
                if is_hsbc_midnight_check_window(now_utc):
                    bjt_now = now_utc.astimezone(BEIJING)
                    bjt_date = bjt_now.strftime('%Y-%m-%d')
                    if storage.last_hsbc_midnight_check_date() != bjt_date:
                        storage.mark_hsbc_midnight_check_date(bjt_date)
                        if hsbc_status_snapshot()['extension_online']:
                            request_hsbc_status_check()
                            await asyncio.sleep(hsbc_check_wait_sec)
                        snap = hsbc_status_snapshot()
                        is_logged_in = bool(
                            snap['extension_online'] and snap['status'] == 'connected' and not snap['stale']
                        )
                        if is_logged_in:
                            record_backend_session_log(
                                'backend_midnight_check_ok',
                                status=snap['status'],
                                page=snap['page'],
                                diagnostic=snap['diagnostic'],
                                reason=f'bjt_date={bjt_date}',
                            )
                        else:
                            if not snap['extension_online']:
                                detail = '浏览器扩展未连接'
                            elif snap['status'] == 'expired':
                                detail = '汇丰会话已过期，需重新登录'
                            elif snap['stale']:
                                detail = '最近登录状态已超时'
                            else:
                                detail = f"未确认登录（{snap['diagnostic'] or snap['status']}）"
                            record_backend_session_log(
                                'backend_midnight_check_not_logged_in',
                                status=snap['status'],
                                page=snap['page'],
                                diagnostic=snap['diagnostic'],
                                reason=detail,
                            )
                            if relay is not None:
                                queued = storage.record_hsbc_session_alert(
                                    event_id=f'hsbc-midnight-{bjt_date}',
                                    event_type='midnight_not_logged_in',
                                    summary=f'00:00 登录检查未登录 · {detail}',
                                    payload_dict={
                                        'checked_at_bjt': bjt_now.strftime('%Y-%m-%d %H:%M:%S'),
                                        'status': snap['status'],
                                        'detail': detail,
                                    },
                                    relay_route=relay.route,
                                    now_ts=int(now_ts),
                                )
                                if queued:
                                    record_backend_session_log(
                                        'backend_hsbc_alert_queued',
                                        status=snap['status'],
                                        page=snap['page'],
                                        reason='midnight_not_logged_in',
                                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger(__name__).exception('汇丰 00:00 登录检查任务异常')
            await asyncio.sleep(hsbc_monitor_interval_sec)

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
        has_position = position is not None and position.shares > 0
        if draft.side == 'SELL':
            if not has_position:
                raise HTTPException(status_code=400, detail='只能为已持仓股票创建卖出预览')
            if draft.quantity > position.available_shares:
                raise HTTPException(status_code=400, detail='卖出数量超过本地可交易数量，请先同步持仓')
        bank = hsbc_status.get_status()
        if bank.status != 'connected':
            raise HTTPException(status_code=409, detail='汇丰未连接，请在 Chrome 手动登录或重新登录后再试')
        if bank.diagnostic in ('dashboard_authenticated', 'trading_platform_initializing'):
            raise HTTPException(status_code=409, detail='股票交易平台尚未就绪，请在 Chrome 打开股票交易页面后再试')
        # 未持仓或已清仓股票买入时改走汇丰自选窗口（watchlist/view）下单。
        entry = 'portfolio' if has_position else 'watchlist'
        try:
            result = trade_previews.create(draft, entry=entry)
            # 推送只包含唤醒信号，订单内容仍须通过受控接口单次领取。
            wake_hsbc_extension()
            return result
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get('/api/hsbc/trade-submissions')
    def trade_submissions() -> list[dict[str, Any]]:
        return trade_previews.submissions()

    @app.delete('/api/hsbc/trade-submissions/{request_id}')
    def dismiss_trade_submission(request_id: str, origin: str | None = Header(default=None)) -> dict[str, bool]:
        if origin not in ORIGINS:
            raise HTTPException(status_code=403, detail='不允许的请求来源')
        if not trade_previews.dismiss(request_id):
            raise HTTPException(status_code=404, detail='提交记录不存在或已完成')
        return {'ok': True}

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
        nonlocal last_confirmed_hsbc_status, last_expired_alert_ts
        # Origin 校验是网页扩展的跨源安全边界；本机其他客户端不应伪造扩展状态。
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(status_code=403, detail='不允许的状态上报来源')
        previous = hsbc_status.get_status()
        result = hsbc_status.report(payload)
        now_ts = clock() if clock else time()
        now_utc = datetime.fromtimestamp(now_ts, UTC)
        if result.status == 'connected':
            last_confirmed_hsbc_status = 'connected'
        elif result.status == 'expired':
            was_connected = (last_confirmed_hsbc_status == 'connected') or (
                previous.status == 'connected' and not previous.stale
            )
            last_confirmed_hsbc_status = 'expired'
            if (
                was_connected
                and is_hsbc_overnight_watch_window(now_utc)
                and (now_ts - last_expired_alert_ts >= 180.0)
                and relay is not None
            ):
                bjt_str = now_utc.astimezone(BEIJING).strftime('%Y-%m-%d %H:%M:%S')
                queued = storage.record_hsbc_session_alert(
                    event_id=f'hsbc-expired-{uuid4().hex[:12]}',
                    event_type='session_expired',
                    summary=f'汇丰会话已过期，需重新登录（{bjt_str[11:16]}）',
                    payload_dict={
                        'checked_at_bjt': bjt_str,
                        'status': result.status,
                        'detail': result.diagnostic or '会话失效',
                    },
                    relay_route=relay.route,
                    now_ts=int(now_ts),
                )
                if queued:
                    last_expired_alert_ts = now_ts
                    record_backend_session_log(
                        'backend_hsbc_alert_queued',
                        status=result.status,
                        page=result.page,
                        diagnostic=result.diagnostic,
                        reason='session_expired',
                    )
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

    @app.post('/api/hsbc/dom-picker')
    def save_dom_picker(payload: dict[str, Any], origin: str | None = Header(default=None)) -> dict[str, Any]:
        # 严格校验扩展 Origin，防止本机其他网页伪造元素拾取快照。
        if allowed_extension_origin is None or origin != allowed_extension_origin:
            raise HTTPException(status_code=403, detail='不允许的拾取上报来源')
        raw_items = payload.get('items', [])
        if not isinstance(raw_items, list):
            raise HTTPException(status_code=422, detail='items 必须为数组')
        items = [item for item in raw_items if isinstance(item, dict)][-30:]
        updated_at = payload.get('updated_at') or payload.get('updatedAt') or datetime.now(UTC).isoformat()
        dom_picker_snapshot.update(
            host=str(payload.get('host') or ''),
            path=str(payload.get('path') or ''),
            updated_at=str(updated_at),
            count=len(items),
            items=items,
        )
        return dict(dom_picker_snapshot)

    @app.get('/api/hsbc/dom-picker')
    def get_dom_picker() -> dict[str, Any]:
        return dict(dom_picker_snapshot)

    @app.delete('/api/hsbc/dom-picker')
    def clear_dom_picker(origin: str | None = Header(default=None)) -> dict[str, bool]:
        if origin != allowed_extension_origin and origin not in ORIGINS:
            raise HTTPException(status_code=403, detail='不允许的请求来源')
        dom_picker_snapshot.update(host='', path='', updated_at=None, count=0, items=[])
        return {'ok': True}

    @app.get('/api/mcp/dom-picker')
    def mcp_dom_picker() -> dict[str, Any]:
        return screener_service.dom_picker_payload()

    @app.get('/api/mcp/active-view')
    async def mcp_active_view() -> dict[str, Any]:
        return await screener_service.active_view_payload()

    @app.get('/api/mcp/full-analysis')
    async def mcp_full_analysis(symbol: str | None = None, include_unselected_intervals: bool = True) -> dict[str, Any]:
        return await screener_service.full_analysis_payload(symbol=symbol, include_unselected_intervals=include_unselected_intervals)

    @app.get('/api/mcp/candles-detail')
    async def mcp_candles_detail(
        symbol: str | None = None,
        interval: Interval | None = None,
        limit: int = 30,
        start_time: int | None = None,
        end_time: int | None = None,
        cursor: int | None = None,
    ) -> dict[str, Any]:
        return await screener_service.candles_detail_payload(
            symbol=symbol,
            interval=interval,
            limit=limit,
            start_time=start_time,
            end_time=end_time,
            cursor=cursor,
        )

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

    @app.get('/api/mcp/defense-lines')
    async def mcp_defense_lines(symbol: str | None = None, interval: Interval | None = None) -> dict[str, Any]:
        return await screener_service.defense_lines_payload(symbol=symbol, interval=interval)

    @app.get('/api/mcp/defense-lines/scan')
    async def mcp_scan_defense_lines(interval: DefenseInterval | None = None) -> dict[str, Any]:
        return await screener_service.scan_defense_lines_payload(interval=interval)

    @app.get('/api/mcp/watch-rules')
    def mcp_watch_rules() -> dict[str, Any]:
        return screener_service.watch_rules_payload()

    @app.get('/api/mcp/watch-rules/scan')
    async def mcp_scan_watch_rules(rule_id: str|None=None,symbol: Symbol|None=None) -> dict[str, Any]:
        return await screener_service.scan_watch_rules_payload(rule_id,symbol)

    @app.get('/api/mcp/orders')
    async def mcp_orders(category: str | None = None, symbol: str | None = None, side: str | None = None) -> dict[str, Any]:
        return await screener_service.orders_payload(category=category, symbol=symbol, side=side)

    @app.get('/api/mcp/orders/profit')
    async def mcp_orders_profit() -> dict[str, Any]:
        return await screener_service.realized_profit_payload()

    @app.get('/api/mcp/notifications/history')
    async def mcp_notifications_history(limit: int = 50) -> dict[str, Any]:
        return await screener_service.notifications_history_payload(limit=limit)

    @app.get('/api/mcp/quant/market-regime')
    async def mcp_quant_market_regime() -> dict[str, Any]:
        return await screener_service.market_regime_payload()

    @app.get('/api/mcp/quant/models')
    async def mcp_quant_models() -> dict[str, Any]:
        return await screener_service.list_models_payload()

    @app.get('/api/mcp/quant/backtest-runs')
    async def mcp_quant_backtest_runs(model_version: str | None = None, limit: int = 20) -> dict[str, Any]:
        return await screener_service.backtest_runs_payload(model_version=model_version, limit=limit)

    @app.get('/api/mcp/quant/backtest-detail')
    async def mcp_quant_backtest_detail(run_id: str) -> dict[str, Any]:
        return await screener_service.backtest_detail_payload(run_id=run_id)

    @app.get('/api/mcp/quant/sim-portfolio')
    async def mcp_quant_sim_portfolio(session_id: str = 'default-live') -> dict[str, Any]:
        return await screener_service.sim_portfolio_payload(session_id=session_id)

    @app.get('/api/mcp/quant/sim-signals')
    async def mcp_quant_sim_signals(session_id: str = 'default-live', limit: int = 50) -> dict[str, Any]:
        return await screener_service.sim_signals_payload(session_id=session_id, limit=limit)

    # ---------------- 量化决策模型、零费率历史验证与实时模拟盘 GUI 接口 ----------------

    def _require_quant() -> 'QuantService':
        if quant_service is None:
            raise HTTPException(503, '量化模型依赖未就绪，请在项目根目录执行 pip install -e . 安装 trading_model_lab 依赖')
        return quant_service

    @app.get('/api/quant/universe')
    async def quant_universe() -> dict[str, Any]:
        return await _require_quant().universe_payload()

    @app.get('/api/quant/market-regime')
    async def quant_market_regime() -> dict[str, Any]:
        return (await _require_quant().market_regime_payload()).model_dump(mode='json')

    @app.get('/api/quant/models')
    async def quant_list_models() -> list[dict[str, Any]]:
        return [m.model_dump(mode='json') for m in await _require_quant().list_models()]

    @app.get('/api/quant/models/{version}')
    async def quant_get_model(version: str) -> dict[str, Any]:
        model = await _require_quant().get_model(version)
        if model is None:
            raise HTTPException(404, f'模型版本不存在: {version}')
        return model.model_dump(mode='json')

    @app.get('/api/quant/warehouse/status')
    async def quant_warehouse_status() -> list[dict[str, Any]]:
        return await _require_quant().warehouse_status()

    @app.post('/api/quant/warehouse/sync')
    async def quant_warehouse_sync(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        symbols = payload.get('symbols') if isinstance(payload, dict) else None
        return await _require_quant().sync_warehouse(symbols=symbols)

    @app.post('/api/quant/backtest')
    async def quant_run_backtest(payload: dict[str, Any]) -> list[dict[str, Any]]:
        quant = _require_quant()
        from trading_model_lab.schemas import BacktestRequest
        try:
            req = BacktestRequest.model_validate(payload)
            results = await quant.run_backtest(req)
            return [r.model_dump(mode='json') for r in results]
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get('/api/quant/backtests')
    async def quant_list_backtests(model_version: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        return await _require_quant().list_backtest_runs(model_version=model_version, limit=limit)

    @app.get('/api/quant/backtests/{run_id}')
    async def quant_get_backtest(run_id: str) -> dict[str, Any]:
        detail = await _require_quant().get_backtest_detail(run_id)
        if detail is None:
            raise HTTPException(404, f'回测记录不存在: {run_id}')
        return detail.model_dump(mode='json')

    @app.get('/api/quant/live/session')
    async def quant_live_session(session_id: str = 'default-live') -> dict[str, Any]:
        return (await _require_quant().get_live_portfolio(session_id)).model_dump(mode='json')

    @app.put('/api/quant/live/session')
    async def quant_configure_live(payload: dict[str, Any]) -> dict[str, Any]:
        quant = _require_quant()
        from trading_model_lab.schemas import LiveSessionConfig
        reset = bool(payload.pop('reset', False)) if isinstance(payload, dict) else False
        try:
            cfg = LiveSessionConfig.model_validate(payload)
            return (await quant.configure_live_session(cfg, reset=reset)).model_dump(mode='json')
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post('/api/quant/live/session/confirm-snapshot')
    async def confirm_live_snapshot(session_id: str = Query(default='default-live')) -> dict[str, Any]:
        quant = _require_quant()
        snap = await quant.confirm_live_snapshot(session_id)
        return snap.model_dump(mode='json')

    @app.post('/api/quant/live/session/{action}')
    async def quant_control_live(action: str, session_id: str = 'default-live') -> dict[str, Any]:
        quant = _require_quant()
        try:
            if action == 'step':
                snap = await quant.step_live_session(session_id)
            else:
                snap = await quant.control_live_session(session_id, action)
            return snap.model_dump(mode='json')
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get('/api/quant/live/signals')
    async def quant_live_signals(session_id: str = 'default-live', limit: int = 50) -> list[dict[str, Any]]:
        items = await _require_quant().get_live_signals(session_id, limit=limit)
        return [s.model_dump(mode='json') for s in items]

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
            # 屏蔽外层 AnyIO 取消作用域，防止清理阶段二次取消导致 CancelledError 逃逸。
            with anyio.CancelScope(shield=True):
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
            # 屏蔽外层 AnyIO 取消作用域，防止清理阶段二次取消导致 CancelledError 逃逸。
            with anyio.CancelScope(shield=True):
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
            subscribers.discard(queue)
            if not subscribers:
                active.clear()
            for task in tasks:
                task.cancel()
            # 屏蔽外层 AnyIO 取消作用域，防止清理阶段二次取消导致 CancelledError 逃逸。
            with anyio.CancelScope(shield=True):
                await asyncio.gather(*tasks, return_exceptions=True)

    return app


app = create_app()
