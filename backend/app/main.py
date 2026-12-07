import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import TypeAdapter, ValidationError

from .config import DATA_DIR, SettingsStore
from .cross_predictor import predict_cross
from .market_data import MarketData, test_proxy
from .schemas import (
    AlertCreate, AlertItem, AppSettings, CandleSeries, CrossPredictionResult, CrossPredictorConfig,
    CrossPredictRequest, Interval, ProxyTestRequest, ProxyTestResult,
    QuoteData, QuoteUpdate, Symbol, TradePlanCreate, TradePlanItem, WatchlistItem,
)
from .storage import Storage

ORIGINS = ['http://localhost:5173', 'http://127.0.0.1:5173']
symbol_adapter = TypeAdapter(Symbol)


def create_app(data_dir: Path = DATA_DIR, clock: Callable[[], float] | None = None) -> FastAPI:
    settings = SettingsStore(data_dir / 'settings.json')
    storage = Storage(data_dir / 'screener.db')
    market = MarketData(clock) if clock else MarketData()
    subscribers: set[asyncio.Queue[str]] = set()
    active = asyncio.Event()

    async def publish() -> None:
        while True:
            await active.wait()
            config = settings.load()
            try:
                watched = [item.symbol for item in storage.watchlist()]
                # 预警可独立于自选，集中判定一次再广播，避免多个页面争抢同一触发事件。
                symbols = list(dict.fromkeys([*watched, *(a.symbol for a in storage.alerts() if not a.triggered)]))
                snapshots = {quote.symbol: quote for quote in await market.quotes(symbols, config)}
                if subscribers:
                    events = storage.trigger(snapshots, allow_mock=config.data_source == 'mock')
                    message = QuoteUpdate(quotes=[snapshots[s] for s in watched], alerts=events).model_dump_json()
                    for queue in subscribers.copy():
                        if queue.full():
                            queue.get_nowait()
                        queue.put_nowait(message)
            except Exception:
                pass
            await asyncio.sleep(config.refresh_interval_sec)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        storage.initialize()
        publisher = asyncio.create_task(publish())
        try:
            yield
        finally:
            publisher.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await publisher
            finally:
                await market.aclose()

    app = FastAPI(title='US Stock Screener', lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=['GET', 'POST', 'PUT', 'DELETE'], allow_headers=['Content-Type'])

    @app.get('/api/health')
    def health() -> dict[str, str]:
        return {'status': 'ok'}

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
