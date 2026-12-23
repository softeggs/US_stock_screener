"""看盘规则契约、时序边界与本地存储回归。"""
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from app.main import create_app
from app.schemas import Candle
from app.storage import Storage


def ts(value: str) -> int:
    return int(datetime.fromisoformat(value).timestamp())


def bar(t: int, o: float=100, h: float=101, lo: float=99, c: float=100) -> Candle:
    return Candle(time=t, open=o, high=h, low=lo, close=c, volume=100)


def test_rule_routes_default_off_and_defense_config_has_one_source(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path/'registry'))
    with TestClient(create_app(tmp_path)) as client:
        config = client.get('/api/settings').json()
        config['data_source']='mock'
        assert client.put('/api/settings',json=config).status_code==200
        listing=client.get('/api/watch-rules')
        assert listing.status_code==200
        rules={r['definition']['id']:r['config'] for r in listing.json()}
        assert {'three_elements', 'defense_lines', 'ma_cross'}.issubset(set(rules))
        assert not rules['three_elements']['enabled'] and not rules['ma_cross']['enabled']
        bad={**rules['three_elements'],'params':{'min_touches':3}}
        assert client.put('/api/watch-rules/three_elements',json=bad).status_code==422
        assert client.put('/api/watch-rules/three_elements',json={**rules['three_elements'],'enabled':True}).status_code==200
        assert client.put('/api/watch-rules/defense_lines',json={**rules['defense_lines'],'enabled':True,'scope':'custom','custom_symbols':['NVDA']}).status_code==200
        stored=client.get('/api/notifications/settings').json()['defense_lines']
        assert stored['enabled'] and stored['custom_symbols']==['NVDA']
        assert client.post('/api/watch-rules/three_elements/scan',json={'symbols':['AMD']}).status_code==200
        assert client.get('/api/watch-rules/events').json()==[]
        assert client.get('/api/positions').json()==[]


def test_completed_bars_respect_observation_time_and_daily_midnight() -> None:
    from app.watch_rules.base import filter_completed_candles
    a=bar(ts('2026-03-10T14:00:00+00:00'))
    assert filter_completed_candles([a],'1h',a.time+3601,a.time+3599)==[]
    assert filter_completed_candles([a],'1h',a.time+3600,a.time+3600)==[a]
    d=bar(ts('2026-03-10T00:00:00+00:00'))
    end=ts('2026-03-10T20:00:00+00:00')
    assert filter_completed_candles([d],'1d',end-1)==[]
    assert filter_completed_candles([d],'1d',end)==[d]


def test_pivot_requires_right_closed_bars() -> None:
    from app.watch_rules.three_elements.rule import confirmed_pivots
    seq=[bar(i,h=h,lo=98) for i,h in enumerate([101,102,103,108,103,102,101])]
    assert not confirmed_pivots(seq[:-1],3)
    assert [(p.index,p.price) for p in confirmed_pivots(seq,3)]==[(3,108)]


def test_config_and_cooldown_are_persisted(tmp_path: Path) -> None:
    from app.watch_rules.base import WatchRuleConfig, WatchRuleEvent, WatchRuleHit
    s=Storage(tmp_path/'local.sqlite'); s.initialize()
    cfg=WatchRuleConfig(enabled=True)
    s.save_watch_rule_config('three_elements',cfg)
    assert s.watch_rule_config('three_elements')==cfg
    now=datetime(2026,3,2,16,tzinfo=UTC)
    def ev(at: datetime, closed_ts: int) -> WatchRuleEvent:
        return WatchRuleEvent(hit=WatchRuleHit(rule_id='three_elements', version='1.0.0', symbol='AMD', interval='1h', source='alpaca', closed_ts=closed_ts, title='观察'), triggered_at=at)
    first=ev(now,900)
    assert s.record_watch_rule_event(first,cooldown_minutes=15)
    assert not s.record_watch_rule_event(ev(now+timedelta(hours=1),900),cooldown_minutes=15)
    assert not s.record_watch_rule_event(ev(now+timedelta(minutes=5),1800),cooldown_minutes=15)
    assert s.record_watch_rule_event(ev(now+timedelta(minutes=16),1800),cooldown_minutes=15)
    assert len(s.watch_rule_events())==2


def test_three_elements_confirms_after_signal_with_prior_daily_trend() -> None:
    from app.watch_rules.base import WatchRuleConfig, closed_time
    from app.watch_rules.three_elements.rule import ThreeElementsRule
    start=ts('2026-03-12T10:00:00-04:00')
    daily_base=ts('2026-02-10T00:00:00+00:00')
    daily=[bar(daily_base+i*86400,v,v+1,v-1,v) for i,v in enumerate([95,96,99,97,96,93,96,98,100,103,100,99,96,98,100,102,104])]
    hour=[bar(start+i*3600,100,101,99.8,100.5) for i in range(18)]
    hour[9]=bar(hour[9].time,100,101,98.8,100)
    hour[-2]=bar(hour[-2].time,100.2,101,98.9,100.5)
    hour[-1]=bar(hour[-1].time,100.5,102.1,100,102)
    rule=ThreeElementsRule(); conf=WatchRuleConfig(params={'pivot_span':2,'min_touches':1})
    now=closed_time(hour[-1].time,'1h')
    hit=rule.evaluate('AMD',conf,{'1d':daily,'1h':hour},'alpaca',now)
    assert hit is not None and hit.stage=='confirmed' and hit.risk_valid is True
    assert hit.details['support_zone']['touches']==1
    assert not rule.evaluate('AMD',WatchRuleConfig(params={'pivot_span':2,'min_touches':2}),{'1d':daily,'1h':hour},'alpaca',now)
    assert not rule.evaluate('AMD',conf,{'1d':daily[:10],'1h':hour},'alpaca',now)
    assert not rule.evaluate('AMD',conf,{'1d':daily,'1h':hour},'alpaca',now+7201)
    weak=hour[:-1]+[bar(hour[-1].time,100.5,101.2,100,101)]
    assert not rule.evaluate('AMD',conf,{'1d':daily,'1h':weak},'alpaca',now)
    gap=hour[:-1]+[bar(hour[-1].time,109,111,109,111)]
    hit=rule.evaluate('AMD',conf,{'1d':daily,'1h':gap},'alpaca',now)
    assert hit is not None and hit.risk_valid is False


def test_watch_rules_start_without_optional_quant_model(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from app import main

    monkeypatch.setattr(main, 'QuantService', None)
    with TestClient(main.create_app(tmp_path)) as client:
        assert client.get('/api/health').status_code == 200
        rules = client.get('/api/watch-rules')
        assert rules.status_code == 200
        assert {'three_elements', 'defense_lines', 'ma_cross'}.issubset({row['definition']['id'] for row in rules.json()})
        assert client.get('/api/quant/models').status_code == 503


def test_draft_scan_does_not_persist_and_rejects_invalid_params(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    with TestClient(create_app(tmp_path)) as client:
        config = client.get('/api/settings').json()
        config['data_source'] = 'mock'
        assert client.put('/api/settings', json=config).status_code == 200

        # 非法草稿参数应返回 422
        bad = {'draft_config': {'enabled': False, 'scope': 'custom', 'custom_symbols': ['AMD'], 'cooldown_minutes': 60, 'params': {'min_touches': 9}}}
        assert client.post('/api/watch-rules/three_elements/scan', json=bad).status_code == 422

        # 合法草稿试扫不得修改持久化配置或写入触发历史
        good = {'draft_config': {'enabled': True, 'scope': 'custom', 'custom_symbols': ['AMD'], 'cooldown_minutes': 15, 'params': {'min_touches': 1}}}
        res = client.post('/api/watch-rules/three_elements/scan', json=good)
        assert res.status_code == 200
        rules = {r['definition']['id']: r['config'] for r in client.get('/api/watch-rules').json()}
        assert rules['three_elements']['enabled'] is False
        assert rules['three_elements']['cooldown_minutes'] == 60
        assert client.get('/api/watch-rules/events').json() == []


def test_live_events_discards_stale_hit_when_config_changes_mid_scan(tmp_path: Path) -> None:
    import asyncio
    from app.config import SettingsStore
    from app.schemas import AppSettings, CandleSeries
    from app.watch_rules.base import WatchRuleConfig, closed_time
    from app.watch_rules.registry import WatchRuleEngine

    start = ts('2026-03-12T10:00:00-04:00')
    daily_base = ts('2026-02-10T00:00:00+00:00')
    daily = [bar(daily_base + i * 86400, v, v + 1, v - 1, v) for i, v in enumerate([95, 96, 99, 97, 96, 93, 96, 98, 100, 103, 100, 99, 96, 98, 100, 102, 104])]
    hour = [bar(start + i * 3600, 100, 101, 99.8, 100.5) for i in range(18)]
    hour[9] = bar(hour[9].time, 100, 101, 98.8, 100)
    hour[-2] = bar(hour[-2].time, 100.2, 101, 98.9, 100.5)
    hour[-1] = bar(hour[-1].time, 100.5, 102.1, 100, 102)
    now_ts = closed_time(hour[-1].time, '1h')

    settings = SettingsStore(tmp_path / 'settings.json')
    settings.save(AppSettings(data_source='alpaca'))
    storage = Storage(tmp_path / 'local.sqlite')
    storage.initialize()
    storage.save_watch_rule_config(
        'three_elements',
        WatchRuleConfig(enabled=True, scope='custom', custom_symbols=['AMD'], params={'pivot_span': 2, 'min_touches': 1}),
    )

    class MutatingMarket:
        def __init__(self) -> None:
            self.mutated = False

        def clock(self) -> float:
            return float(now_ts)

        async def candles(self, symbol: str, interval: str, _cfg: AppSettings) -> CandleSeries:
            await asyncio.sleep(0)
            if not self.mutated:
                self.mutated = True
                # 模拟异步行情等待期间用户修改了规则参数（保持 enabled=True）
                storage.save_watch_rule_config(
                    'three_elements',
                    WatchRuleConfig(enabled=True, scope='custom', custom_symbols=['AMD'], params={'pivot_span': 2, 'min_touches': 2}),
                )
            return CandleSeries(symbol=symbol, interval=interval, source='alpaca', candles=daily if interval == '1d' else hour, observed_at_ts=now_ts)

    engine = WatchRuleEngine(settings, storage, MutatingMarket())  # type: ignore[arg-type]
    events = asyncio.run(engine.live_events())
    assert events == []
    assert storage.watch_rule_events() == []


def test_all_ten_rules_registered_and_new_rules_default_off(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    import json

    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    expected = {
        'three_elements', 'defense_lines', 'ma_cross',
        'custom_condition', 'volume_surge', 'event_calendar',
        'platform_breakout', 'ma_squeeze_breakout', 'rsi_midline_pullback', 'low_vol_leader',
        'boll_rsi_resonance', 'connors_rsi2_guarded',
    }
    with TestClient(create_app(tmp_path)) as client:
        rows = client.get('/api/watch-rules').json()
        by_id = {r['definition']['id']: r for r in rows}
        assert set(by_id) == expected
        for rid in ('custom_condition', 'volume_surge', 'event_calendar', 'platform_breakout', 'ma_squeeze_breakout', 'rsi_midline_pullback', 'low_vol_leader', 'boll_rsi_resonance', 'connors_rsi2_guarded'):
            assert by_id[rid]['config']['enabled'] is False

        # custom_condition 非法字段/表达式必须返回 422 拒收
        bad_cond = {
            **by_id['custom_condition']['config'],
            'params': {'interval': '1d', 'logic': 'and', 'max_bar_age_bars': 3, 'conditions_json': json.dumps([{'field': '__import__', 'op': '>', 'right': 1}])},
        }
        assert client.put('/api/watch-rules/custom_condition', json=bad_cond).status_code == 422

        # 合法条件组合可保存
        good_cond = {
            **by_id['custom_condition']['config'],
            'params': {'interval': '1d', 'logic': 'and', 'max_bar_age_bars': 3, 'conditions_json': json.dumps([{'field': 'close', 'op': '>', 'right': 'field:ma5'}])},
        }
        assert client.put('/api/watch-rules/custom_condition', json=good_cond).status_code == 200


def test_new_rules_logic_and_batch_scan(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    import json
    from app.watch_rules.base import WatchRuleConfig, closed_time
    from app.watch_rules.custom_condition.rule import CustomConditionRule
    from app.watch_rules.event_calendar.rule import EventCalendarRule
    from app.watch_rules.low_vol_leader.rule import LowVolLeaderRule
    from app.watch_rules.ma_squeeze_breakout.rule import MaSqueezeBreakoutRule
    from app.watch_rules.platform_breakout.rule import PlatformBreakoutRule
    from app.watch_rules.rsi_midline_pullback.rule import RsiMidlinePullbackRule
    from app.watch_rules.volume_surge.rule import VolumeSurgeRule

    base = ts('2026-01-02T00:00:00+00:00')
    # 构造 70 日稳步上行 + 末日放量突破序列
    bars = [Candle(time=base + i * 86400, open=100 + i * 0.2, high=101 + i * 0.2, low=99.5 + i * 0.2, close=100.3 + i * 0.2, volume=1000) for i in range(69)]
    last_close = bars[-1].close
    bars.append(Candle(time=base + 69 * 86400, open=last_close, high=last_close + 4.0, low=last_close - 0.2, close=last_close + 3.5, volume=3000))
    now_d = closed_time(bars[-1].time, '1d')

    # custom_condition 正向命中
    cc = CustomConditionRule()
    cc_cfg = cc.normalize(WatchRuleConfig(params={'interval': '1d', 'logic': 'and', 'conditions_json': json.dumps([{'field': 'close', 'op': '>', 'right': 'field:ma20'}, {'field': 'vol_ratio_5d', 'op': '>=', 'right': 2.0}])}))
    assert cc.evaluate('NVDA', cc_cfg, {'1d': bars}, 'alpaca', now_d) is not None

    # volume_surge 正向命中
    vs = VolumeSurgeRule()
    vs_cfg = vs.normalize(WatchRuleConfig(params={'interval': '1d', 'lookback_bars': 10, 'min_vol_ratio': 2.0, 'direction': 'up', 'min_change_pct': 1.0}))
    assert vs.evaluate('NVDA', vs_cfg, {'1d': bars}, 'alpaca', now_d) is not None

    # platform_breakout：前 10 日窄幅横盘 + 末日放量突破
    flat = [Candle(time=base + i * 86400, open=100, high=102, low=99, close=100.5, volume=1000) for i in range(15)]
    flat.append(Candle(time=base + 15 * 86400, open=101, high=105, low=100.8, close=104.5, volume=2600))
    pb = PlatformBreakoutRule()
    assert pb.evaluate('AMD', pb.normalize(WatchRuleConfig()), {'1d': flat}, 'alpaca', closed_time(flat[-1].time, '1d')) is not None

    # ma_squeeze_breakout：构造粘合后放量突破
    sq = [Candle(time=base + i * 86400, open=100, high=100.8, low=99.2, close=100.0 + (0.1 if i % 2 else -0.1), volume=1000) for i in range(30)]
    sq.append(Candle(time=base + 30 * 86400, open=100.1, high=104.0, low=100.0, close=103.5, volume=2200))
    msb = MaSqueezeBreakoutRule()
    assert msb.evaluate('MU', msb.normalize(WatchRuleConfig()), {'1d': sq}, 'alpaca', closed_time(sq[-1].time, '1d')) is not None

    # rsi_midline_pullback：可正常评估（构造先涨后微回调）
    rmp = RsiMidlinePullbackRule()
    rmp_bars = [Candle(time=base + i * 86400, open=100 + i * 0.4, high=101 + i * 0.4, low=99.5 + i * 0.4, close=100.5 + i * 0.4, volume=1000) for i in range(65)]
    rmp_bars.extend([
        Candle(time=base + 65 * 86400, open=126.5, high=126.8, low=123.5, close=124.0, volume=1000),
        Candle(time=base + 66 * 86400, open=124.0, high=124.2, low=122.0, close=122.4, volume=1000),
        Candle(time=base + 67 * 86400, open=122.4, high=122.5, low=120.8, close=121.1, volume=1000),
    ])
    hit_rsi = rmp.evaluate('MSFT', rmp.normalize(WatchRuleConfig()), {'1d': rmp_bars}, 'alpaca', closed_time(rmp_bars[-1].time, '1d'))
    assert hit_rsi is not None

    # low_vol_leader 正向命中
    lvl = LowVolLeaderRule()
    assert lvl.evaluate('MSFT', lvl.normalize(WatchRuleConfig()), {'1d': bars[:40]}, 'alpaca', closed_time(bars[39].time, '1d')) is not None

    # event_calendar 内置标签窗口内命中、窗口外不触发
    ec = EventCalendarRule()
    ev_cfg = ec.normalize(WatchRuleConfig(params={'events_json': json.dumps([
        {'symbol': 'NVDA', 'event_type': '财报', 'remind_date': '2026-03-15', 'lead_days': 3, 'note': '盘后'},
    ])}))
    assert ec.evaluate('NVDA', ev_cfg, {}, 'local', ts('2026-03-13T15:00:00-04:00')) is not None
    assert ec.evaluate('NVDA', ev_cfg, {}, 'local', ts('2026-03-10T15:00:00-04:00')) is None

    # scan-batch API（OR 与 AND 共振模式，离线验证 event_calendar 不写事件表）
    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    with TestClient(create_app(tmp_path)) as client:
        config = client.get('/api/settings').json()
        config['data_source'] = 'mock'
        assert client.put('/api/settings', json=config).status_code == 200
        resp = client.post('/api/watch-rules/scan-batch', json={'rule_ids': ['platform_breakout', 'low_vol_leader'], 'symbols': ['NVDA', 'AMD'], 'mode': 'and', 'min_hits': 2})
        assert resp.status_code == 200
        body = resp.json()
        assert body['scanned_rules'] == ['platform_breakout', 'low_vol_leader']
        assert client.get('/api/watch-rules/events').json() == []


def test_live_session_halt_and_confirm_snapshot(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    with TestClient(create_app(tmp_path)) as client:
        put_res = client.put('/api/quant/live/session', json={
            'session_id': 'test-halt',
            'model_version': 'v0.0.0-rule-baseline',
            'initial_capital': 50000,
            'execution_interval': '15m',
            'symbols': ['NVDA'],
            'notify_ras': False,
            'reset': True,
        })
        assert put_res.status_code == 200
        snap = put_res.json()
        assert snap['weights_sha256'] == 'rule:v0.0.0-rule-baseline'
        assert snap['halt_reason'] is None

        # 确认新快照接口应正常返回并清空熔断
        confirm = client.post('/api/quant/live/session/confirm-snapshot?session_id=test-halt')
        assert confirm.status_code == 200
        assert confirm.json()['halt_reason'] is None


def test_boll_rsi_resonance_entry_and_three_exit_modes(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """覆盖 BOLL+RSI 参数校验、抄底/逃顶共振、窗口同步及三种追踪出场状态机。"""
    import pytest
    from app.cross_predictor import _rsi
    from app.watch_rules.base import WatchRuleConfig, closed_time
    from app.watch_rules.boll_rsi_resonance.rule import (
        BollRsiResonanceRule,
        Parameters,
        _calc_boll,
        _open_position,
        _step_position,
    )

    rule = BollRsiResonanceRule()
    # 1. 参数校验：API 与 normalize 均须拒绝 rsi_low >= rsi_high 和 target_pct < stop_pct
    with pytest.raises(ValueError):
        rule.normalize(WatchRuleConfig(params={'rsi_low': 60.0, 'rsi_high': 50.0}))
    with pytest.raises(ValueError):
        rule.normalize(WatchRuleConfig(params={'stop_pct': 5.0, 'target_pct': 3.0}))

    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    with TestClient(create_app(tmp_path)) as client:
        bad_res = client.put('/api/watch-rules/boll_rsi_resonance', json={
            'enabled': False, 'scope': 'watchlist', 'custom_symbols': [], 'cooldown_minutes': 60,
            'params': {'stop_pct': 4.0, 'target_pct': 2.0},
        })
        assert bad_res.status_code == 422

    # 2. 构造抄底多头严格同柱共振序列（prev 跌破下轨且 RSI<40，cur 收复下轨且 RSI>=40）
    base = ts('2026-03-02T10:00:00-05:00')
    def make_seq(closes: list[float]) -> list[Candle]:
        out: list[Candle] = []
        for idx, c in enumerate(closes):
            o = closes[idx - 1] if idx > 0 else c
            out.append(Candle(time=base + idx * 3600, open=o, high=max(o, c) + 0.1, low=min(o, c) - 0.1, close=c, volume=1000))
        return out

    # 构造 20 根震荡横盘 + 连跌跌破下轨并 RSI<40 + 阳线反弹收复下轨且 RSI 上穿 40
    long_closes = [100.0 + (0.6 if i % 2 == 0 else -0.6) for i in range(20)] + [98.5, 97.5, 96.0, 98.5]
    long_bars = make_seq(long_closes)
    # 校验构造前提确实满足严格共振
    _, _, lo_seq = _calc_boll(long_closes, 20, 2.0)
    rsi_seq = _rsi(long_closes, 14)
    assert long_closes[-2] < (lo_seq[-2] or 0) and (rsi_seq[-2] or 99) < 40.0
    assert long_closes[-1] >= (lo_seq[-1] or 999) and 40.0 <= (rsi_seq[-1] or 0) <= 60.0

    cfg_long = rule.normalize(WatchRuleConfig(params={
        'interval': '1h', 'direction': 'both', 'sync_window': 1, 'exit_mode': 'trailing_3p',
        'require_daily_trend': False, 'require_qqq_bull': False, 'stop_pct': 2.0, 'target_pct': 4.0,
    }))
    now_long = closed_time(long_bars[-1].time, '1h')
    hit_long = rule.evaluate('NVDA', cfg_long, {'1h': long_bars}, 'alpaca', now_long)
    assert hit_long is not None
    assert hit_long.details['signal_type'] == 'entry_long'
    assert hit_long.details['exit_mode'] == 'trailing_3p'
    assert hit_long.details['overlay']['markers'] and hit_long.details['overlay']['price_lines']
    assert hit_long.risk_valid is True

    # 方向过滤、过期及样本不足均返回 None
    assert rule.evaluate('NVDA', rule.normalize(WatchRuleConfig(params={'direction': 'short_only', 'require_daily_trend': False, 'require_qqq_bull': False})), {'1h': long_bars}, 'alpaca', now_long) is None
    assert rule.evaluate('NVDA', cfg_long, {'1h': long_bars}, 'alpaca', now_long + 5 * 3600) is None
    assert rule.evaluate('NVDA', cfg_long, {'1h': long_bars[:10]}, 'alpaca', now_long) is None

    # 3. 构造逃顶空头严格同柱共振（镜像序列）
    short_closes = [200.0 - x for x in long_closes]
    short_bars = make_seq(short_closes)
    now_short = closed_time(short_bars[-1].time, '1h')
    hit_short = rule.evaluate('NVDA', cfg_long, {'1h': short_bars}, 'alpaca', now_short)
    assert hit_short is not None and hit_short.details['signal_type'] == 'entry_short'
    assert rule.evaluate('NVDA', rule.normalize(WatchRuleConfig(params={'direction': 'long_only', 'require_daily_trend': False, 'require_qqq_bull': False})), {'1h': short_bars}, 'alpaca', now_short) is None

    # 4. 窗口共振（sync_window=2）：前柱 RSI 已回到 40+，本柱才收复下轨
    win_closes = [100.0 + (0.6 if i % 2 == 0 else -0.6) for i in range(22)] + [98.2, 98.5, 99.6]
    win_bars = make_seq(win_closes)
    win_rsi = _rsi(win_closes, 14)
    _, _, win_lo = _calc_boll(win_closes, 20, 2.0)
    if (win_rsi[-3] or 99) < 40 <= (win_rsi[-2] or 0) <= 60 and win_closes[-2] < (win_lo[-2] or 0) and win_closes[-1] >= (win_lo[-1] or 999):
        cfg_w2 = rule.normalize(WatchRuleConfig(params={'interval': '1h', 'sync_window': 2, 'require_daily_trend': False, 'require_qqq_bull': False}))
        assert rule.evaluate('NVDA', cfg_w2, {'1h': win_bars}, 'alpaca', closed_time(win_bars[-1].time, '1h')) is not None

    # 5. 出场状态机单元测试：fixed / trailing_1p / trailing_3p（含多空双向）
    p_fix = Parameters(exit_mode='fixed', stop_pct=2.0, target_pct=4.0)
    pos_fix = _open_position('long', 0, Candle(time=base, open=100, high=100, low=100, close=100), p_fix)
    # 同柱同时触及止损与止盈：保守优先判止损
    assert _step_position(pos_fix, Candle(time=base + 3600, open=100, high=105, low=97, close=104), p_fix) == ('fixed_stop', 98.0)
    assert _step_position(pos_fix, Candle(time=base + 3600, open=100, high=104.5, low=99.5, close=104.2), p_fix) == ('fixed_tp', 104.0)

    # 一参数移动止损：创新高上移，未创新高不回退，回吐触发离场
    p_t1 = Parameters(exit_mode='trailing_1p', trail_pct=2.0)
    pos_t1 = _open_position('long', 0, Candle(time=base, open=100, high=100, low=100, close=100), p_t1)
    assert _step_position(pos_t1, Candle(time=base + 3600, open=100, high=110, low=99.5, close=109), p_t1) is None
    assert abs(pos_t1.active_exit_line - 107.8) < 1e-6  # 110 * 0.98
    assert _step_position(pos_t1, Candle(time=base + 7200, open=109, high=109.5, low=108.0, close=108.5), p_t1) is None
    assert abs(pos_t1.active_exit_line - 107.8) < 1e-6  # 未创新高保持不变
    ex_t1 = _step_position(pos_t1, Candle(time=base + 10800, open=108.5, high=108.6, low=107.5, close=107.6), p_t1)
    assert ex_t1 is not None and ex_t1[0] == 'trailing_1p_exit' and abs(ex_t1[1] - 107.8) < 1e-6

    # 三参数追踪止损（多单）：区间震荡过滤 -> 突破目标线不立即平仓 -> 创新高按 70% 预留上移 -> 跌破追踪止盈
    p_t3 = Parameters(exit_mode='trailing_3p', stop_pct=2.0, target_pct=4.0, retain_profit_pct=70.0)
    pos_t3 = _open_position('long', 0, Candle(time=base, open=100, high=100, low=100, close=100), p_t3)
    # 震荡于 [98.2, 103.5] 之间，不激活也不触发
    assert _step_position(pos_t3, Candle(time=base + 3600, open=100, high=103.5, low=98.2, close=99.0), p_t3) is None
    assert pos_t3.activated is False and abs(pos_t3.active_exit_line - 98.0) < 1e-6
    # 突破目标线 104 达 106：激活追踪但不立即平仓，离场线 = 100 + 6 * 0.7 = 104.2
    assert _step_position(pos_t3, Candle(time=base + 7200, open=100, high=106.0, low=99.8, close=105.5), p_t3) is None
    assert pos_t3.activated is True and abs(pos_t3.active_exit_line - 104.2) < 1e-6
    # 续涨至 110：离场线 = 100 + 10 * 0.7 = 107.0
    assert _step_position(pos_t3, Candle(time=base + 10800, open=105.5, high=110.0, low=105.0, close=109.0), p_t3) is None
    assert abs(pos_t3.active_exit_line - 107.0) < 1e-6
    # 回落击穿 107.0：触发三参数追踪止盈离场
    ex_t3 = _step_position(pos_t3, Candle(time=base + 14400, open=108.5, high=108.8, low=106.8, close=106.9), p_t3)
    assert ex_t3 is not None and ex_t3[0] == 'trailing_3p_exit' and abs(ex_t3[1] - 107.0) < 1e-6

    # 三参数追踪止损（空单反向计算）
    pos_s3 = _open_position('short', 0, Candle(time=base, open=100, high=100, low=100, close=100), p_t3)
    assert _step_position(pos_s3, Candle(time=base + 3600, open=100, high=101.8, low=96.5, close=99.0), p_t3) is None
    assert pos_s3.activated is False and abs(pos_s3.active_exit_line - 102.0) < 1e-6
    assert _step_position(pos_s3, Candle(time=base + 7200, open=99, high=99.5, low=90.0, close=91.0), p_t3) is None
    assert pos_s3.activated is True and abs(pos_s3.active_exit_line - 93.0) < 1e-6  # 100 - 10 * 0.7
    ex_s3 = _step_position(pos_s3, Candle(time=base + 10800, open=91.5, high=93.2, low=91.2, close=93.1), p_t3)
    assert ex_s3 is not None and ex_s3[0] == 'trailing_3p_exit' and abs(ex_s3[1] - 93.0) < 1e-6

    # 6. 端到端追踪出场命中 + emit_exit_signals=False 屏蔽 + 完结后不重复触发
    entry_p = long_bars[-1].close
    follow_up = [
        Candle(time=long_bars[-1].time + 3600, open=entry_p, high=entry_p * 1.06, low=entry_p * 0.995, close=entry_p * 1.055, volume=1000),
        Candle(time=long_bars[-1].time + 7200, open=entry_p * 1.055, high=entry_p * 1.058, low=entry_p * 1.03, close=entry_p * 1.032, volume=1000),
    ]
    exit_seq = long_bars + follow_up
    exit_now = closed_time(exit_seq[-1].time, '1h')
    hit_exit = rule.evaluate('NVDA', cfg_long, {'1h': exit_seq}, 'alpaca', exit_now)
    assert hit_exit is not None and hit_exit.details['signal_type'] == 'exit_long'
    assert hit_exit.details['exit_reason'] == 'trailing_3p_exit'
    assert len(hit_exit.details['overlay']['markers']) == 2
    assert rule.evaluate('NVDA', rule.normalize(WatchRuleConfig(params={'interval': '1h', 'emit_exit_signals': False, 'require_daily_trend': False, 'require_qqq_bull': False})), {'1h': exit_seq}, 'alpaca', exit_now) is None
    # 完结后下一根无关横盘柱不再重复触发
    after_seq = exit_seq + [Candle(time=exit_seq[-1].time + 3600, open=entry_p * 1.03, high=entry_p * 1.035, low=entry_p * 1.028, close=entry_p * 1.031, volume=1000)]
    assert rule.evaluate('NVDA', cfg_long, {'1h': after_seq}, 'alpaca', closed_time(after_seq[-1].time, '1h')) is None


def test_boll_rsi_resonance_plan_b_trend_and_qqq_gates(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """校验方案 B 默认参数、前一日日线知行多头门控、QQQ>MA50 门控及零前视约束。"""
    from app.watch_rules.base import WatchRuleConfig, closed_time
    from app.watch_rules.boll_rsi_resonance.rule import BollRsiResonanceRule

    rule = BollRsiResonanceRule()
    assert rule.definition.version == '1.1.0'
    default_cfg = rule.normalize(WatchRuleConfig())
    assert default_cfg.params['interval'] == '1h'
    assert default_cfg.params['direction'] == 'long_only'
    assert default_cfg.params['require_daily_trend'] is True
    assert default_cfg.params['require_qqq_bull'] is True
    assert default_cfg.params['exit_mode'] == 'trailing_3p'
    assert default_cfg.params['stop_pct'] == 3.0
    assert default_cfg.params['target_pct'] == 6.0
    assert default_cfg.params['retain_profit_pct'] == 70.0
    assert rule.intervals(default_cfg) == ('1d', '1h')
    assert rule.benchmark_requests(default_cfg) == (('QQQ', '1d'),)

    # 构造 1h 抄底共振序列（最后一柱为 2026-03-04 美东时段）
    h_base = ts('2026-03-03T10:00:00-05:00')
    long_closes = [100.0 + (0.6 if i % 2 == 0 else -0.6) for i in range(20)] + [98.5, 97.5, 96.0, 98.5]
    hour_bars = [
        Candle(time=h_base + idx * 3600, open=long_closes[idx - 1] if idx > 0 else c, high=c + 0.8, low=c - 0.8, close=c, volume=1000)
        for idx, c in enumerate(long_closes)
    ]
    now_h = closed_time(hour_bars[-1].time, '1h')

    # 构造 125 根日线（结束于 2026-03-03，即严格早于小时线最后一日 2026-03-04）
    d_start = datetime.fromisoformat('2025-10-30T00:00:00+00:00')
    def make_daily(vals: list[float]) -> list[Candle]:
        return [
            Candle(time=int((d_start + timedelta(days=i)).timestamp()), open=v, high=v + 1, low=v - 1, close=v, volume=10000)
            for i, v in enumerate(vals)
        ]

    bull_daily = make_daily([100.0 + i * 0.5 for i in range(125)])
    bear_daily = make_daily([200.0 - i * 0.5 for i in range(125)])
    qqq_bull = make_daily([400.0 + i * 0.6 for i in range(125)])
    qqq_bear = make_daily([500.0 - i * 0.6 for i in range(125)])

    # 双门控通过 -> 命中且记录门控校验数值
    hit = rule.evaluate('NVDA', default_cfg, {'1d': bull_daily, '1h': hour_bars}, 'alpaca', now_h, benchmarks={('QQQ', '1d'): qqq_bull})
    assert hit is not None
    assert hit.details['daily_trend_checked'] is True
    assert hit.details['qqq_bull_checked'] is True
    assert 'daily_white' in hit.details and 'qqq_ma50' in hit.details

    # 任一门控为空头或缺失基准切片 -> 必须拦截多单
    assert rule.evaluate('NVDA', default_cfg, {'1d': bear_daily, '1h': hour_bars}, 'alpaca', now_h, benchmarks={('QQQ', '1d'): qqq_bull}) is None
    assert rule.evaluate('NVDA', default_cfg, {'1d': bull_daily, '1h': hour_bars}, 'alpaca', now_h, benchmarks={('QQQ', '1d'): qqq_bear}) is None
    assert rule.evaluate('NVDA', default_cfg, {'1d': bull_daily, '1h': hour_bars}, 'alpaca', now_h, benchmarks=None) is None

    # 零前视验证：前一日仍空头，仅当日（与 hour_bars[-1] 同日）暴涨翻多 -> 仍须拦截
    last_bar_day = datetime.fromtimestamp(hour_bars[-1].time, UTC).date()
    bear_then_same_day_jump = bear_daily + [
        Candle(time=int(datetime(last_bar_day.year, last_bar_day.month, last_bar_day.day, tzinfo=UTC).timestamp()), open=300, high=350, low=300, close=340, volume=10000)
    ]
    assert rule.evaluate('NVDA', default_cfg, {'1d': bear_then_same_day_jump, '1h': hour_bars}, 'alpaca', now_h, benchmarks={('QQQ', '1d'): qqq_bull}) is None

    # 空单逃顶（direction='both'）不受多头门控限制
    short_closes = [200.0 - x for x in long_closes]
    short_hour_bars = [
        Candle(time=h_base + idx * 3600, open=short_closes[idx - 1] if idx > 0 else c, high=c + 0.8, low=c - 0.8, close=c, volume=1000)
        for idx, c in enumerate(short_closes)
    ]
    both_cfg = rule.normalize(WatchRuleConfig(params={'direction': 'both'}))
    short_hit = rule.evaluate('NVDA', both_cfg, {'1d': bear_daily, '1h': short_hour_bars}, 'alpaca', now_h, benchmarks={('QQQ', '1d'): qqq_bear})
    assert short_hit is not None and short_hit.details['signal_type'] == 'entry_short'

    # 端到端 API 扫描（mock 模式自动抓取 QQQ 日线基准切片）
    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    with TestClient(create_app(tmp_path)) as client:
        settings = client.get('/api/settings').json()
        settings['data_source'] = 'mock'
        assert client.put('/api/settings', json=settings).status_code == 200
        resp = client.post('/api/watch-rules/boll_rsi_resonance/scan', json={'symbols': ['AMD']})
        assert resp.status_code == 200
        assert resp.json()['errors'] == {}


def test_watch_rule_ras_outbox_and_formatting(tmp_path: Path) -> None:
    """校验逐规则 Ras 开关默认值、冷却去重入队、Mock 拦截与推送正文格式化。"""
    import asyncio
    from app.config import SettingsStore
    from app.ras_relay import RelayPublisher, RelayTargets, format_watch_rule_event
    from app.schemas import AppSettings, CandleSeries
    from app.watch_rules.base import WatchRuleConfig, WatchRuleEvent, WatchRuleHit, closed_time
    from app.watch_rules.registry import WatchRuleEngine

    storage = Storage(tmp_path / 'local.sqlite')
    storage.initialize()
    settings = SettingsStore(tmp_path / 'settings.json')
    settings.save(AppSettings(data_source='alpaca'))

    route = {'groupId': '00000000-0000-0000-0000-000000000001'}
    now = datetime(2026, 3, 4, 16, tzinfo=UTC)

    # 1. boll_rsi_resonance 默认 enabled=False 且 notify_ras=True；three_elements 默认 notify_ras=False
    class _DummyMarket:
        def clock(self) -> float:
            return now.timestamp()
        async def candles(self, symbol: str, interval: str, _cfg: AppSettings) -> CandleSeries:
            return CandleSeries(symbol=symbol, interval=interval, source='alpaca', candles=[], observed_at_ts=int(now.timestamp()))

    engine = WatchRuleEngine(settings, storage, _DummyMarket())  # type: ignore[arg-type]
    boll_cfg = engine.config('boll_rsi_resonance')
    te_cfg = engine.config('three_elements')
    assert boll_cfg.enabled is False and boll_cfg.notify_ras is True
    assert te_cfg.enabled is False and te_cfg.notify_ras is False

    # 2. record_watch_rule_event：真实来源首次入队、冷却期不重复、mock 绝不入队
    real_ev = WatchRuleEvent(
        hit=WatchRuleHit(
            rule_id='boll_rsi_resonance', version='1.1.0', symbol='NVDA', interval='1h',
            source='alpaca', closed_ts=1700000000, title='BOLL+RSI 抄底多头共振 · 三参数追踪止损',
            details={'reference_price': 188.1, 'stop': 182.46, 'target_line': 199.39, 'daily_trend_checked': True, 'qqq_bull_checked': True},
        ),
        triggered_at=now,
    )
    assert storage.record_watch_rule_event(real_ev, cooldown_minutes=60, relay_route=route) is True
    assert storage.record_watch_rule_event(real_ev, cooldown_minutes=60, relay_route=route) is False
    mock_ev = real_ev.model_copy(update={'hit': real_ev.hit.model_copy(update={'symbol': 'AMD', 'source': 'mock', 'closed_ts': 1700003600})})
    assert storage.record_watch_rule_event(mock_ev, cooldown_minutes=60, relay_route=route) is True
    hist = storage.relay_history()
    assert len(hist) == 1 and hist[0].kind == 'watch_rule' and hist[0].symbol == 'NVDA'

    # 3. 格式化与 RelayPublisher.payload()
    formatted = format_watch_rule_event(real_ev, 'rule-test-1', route)
    assert formatted['title'] == '[看盘规则] NVDA · BOLL+RSI 抄底多头共振 · 三参数追踪止损'
    assert '188.1' in formatted['body'] and '日线知行多头 ✓' in formatted['body'] and 'QQQ > MA50 ✓' in formatted['body']
    due = storage.relay_due(int(now.timestamp()) + 10)
    assert len(due) == 1
    targets = RelayTargets(group_id='00000000-0000-0000-0000-000000000001')  # type: ignore[arg-type]
    async def _no_candles(_ev, _iv):
        return CandleSeries(symbol='NVDA', interval=_iv, source='alpaca', candles=[])
    publisher = RelayPublisher(targets, 'A' * 43, storage, _no_candles)
    frozen = asyncio.run(publisher.payload(due[0]))
    assert frozen['title'] == formatted['title']

    # 4. WatchRuleEngine.live_events：仅 notify_ras=True 的规则入队 relay_outbox
    storage2 = Storage(tmp_path / 'local2.sqlite')
    storage2.initialize()
    # 构造严格落在美东工作日常规时段（10:00~15:00 ET）的 24 根 1h 柱，避免被 RTH 过滤器裁掉
    rth_days = ['2026-02-26', '2026-02-27', '2026-03-02', '2026-03-03']
    rth_times = [ts(f'{d}T{h:02d}:00:00-05:00') for d in rth_days for h in (10, 11, 12, 13, 14, 15)]
    long_closes = [100.0 + (0.6 if i % 2 == 0 else -0.6) for i in range(20)] + [98.5, 97.5, 96.0, 98.5]
    hour_bars = [Candle(time=t, open=long_closes[idx - 1] if idx > 0 else c, high=c + 0.8, low=c - 0.8, close=c, volume=1000) for idx, (t, c) in enumerate(zip(rth_times, long_closes))]
    now_h = closed_time(hour_bars[-1].time, '1h')
    d_start = datetime.fromisoformat('2025-10-30T00:00:00+00:00')
    bull_daily = [Candle(time=int((d_start + timedelta(days=i)).timestamp()), open=100 + i * 0.5, high=101 + i * 0.5, low=99 + i * 0.5, close=100 + i * 0.5, volume=10000) for i in range(125)]
    qqq_bull = [Candle(time=int((d_start + timedelta(days=i)).timestamp()), open=400 + i * 0.6, high=401 + i * 0.6, low=399 + i * 0.6, close=400 + i * 0.6, volume=10000) for i in range(125)]

    class _LiveMarket:
        def clock(self) -> float:
            return float(now_h)
        async def candles(self, symbol: str, interval: str, _cfg: AppSettings) -> CandleSeries:
            data = qqq_bull if symbol == 'QQQ' else (bull_daily if interval == '1d' else hour_bars)
            return CandleSeries(symbol=symbol, interval=interval, source='alpaca', candles=data, observed_at_ts=now_h)

    storage2.save_watch_rule_config('boll_rsi_resonance', WatchRuleConfig(enabled=True, notify_ras=False, scope='custom', custom_symbols=['NVDA']))
    eng2 = WatchRuleEngine(settings, storage2, _LiveMarket())  # type: ignore[arg-type]
    evs_local = asyncio.run(eng2.live_events(relay_route=route))
    assert len(evs_local) == 1 and storage2.relay_history() == []

    # 开启 notify_ras=True 后，新闭合/新标的可正常入队
    storage2.save_watch_rule_config('boll_rsi_resonance', WatchRuleConfig(enabled=True, notify_ras=True, scope='custom', custom_symbols=['AMD']))
    evs_ras = asyncio.run(eng2.live_events(relay_route=route))
    assert len(evs_ras) == 1
    hist2 = storage2.relay_history()
    assert len(hist2) == 1 and hist2[0].symbol == 'AMD' and hist2[0].kind == 'watch_rule'


def test_connors_rsi2_guarded_rule_and_gates() -> None:
    """校验 Connors RSI-2 规则的 Wilder RSI、prev_high/sma5 退出参考、知行门控与 QQQ Fail-Closed。"""
    from app.watch_rules.base import WatchRuleConfig, closed_time
    from app.watch_rules.connors_rsi2_guarded.rule import ConnorsRsi2GuardedRule, _wilder_rsi

    assert _wilder_rsi([10.0, 10.0, 10.0, 11.0]) == [None, None, 50.0, 100.0]
    assert _wilder_rsi([10.0, 9.0, 8.0])[2] == 0.0

    rule = ConnorsRsi2GuardedRule()
    default_cfg = rule.normalize(WatchRuleConfig())
    assert default_cfg.params['rsi_threshold'] == 10.0
    assert default_cfg.params['sma_trend_period'] == 200
    assert default_cfg.params['exit_mode'] == 'prev_high'
    assert default_cfg.params['require_zhixing_bull'] is False
    assert default_cfg.params['qqq_gate'] is False
    assert rule.intervals(default_cfg) == ('1d',)
    assert rule.benchmark_requests(default_cfg) == ()
    assert rule.benchmark_requests(rule.normalize(WatchRuleConfig(params={'qqq_gate': True}))) == (('QQQ', '1d'),)

    # 构造 210 根上升日线 + 末尾 2 日急跌（仍高于 SMA200 且 Wilder RSI(2) < 10）
    d_start = datetime.fromisoformat('2025-07-01T00:00:00+00:00')
    closes = [100.0 + i * 0.5 for i in range(208)] + [200.0, 194.0]
    bars = [
        Candle(time=int((d_start + timedelta(days=i)).timestamp()), open=c + 0.5, high=c + 1.0, low=c - 0.5, close=c, volume=10000)
        for i, c in enumerate(closes)
    ]
    now_d = closed_time(bars[-1].time, '1d')

    # 默认配置命中 entry（schema 合法 stage='confirmed'，业务类型通过 details.signal_type='entry_long' 区分）
    assert rule.definition.version == '1.1.0'
    assert rule.definition.default_notify_ras is True
    assert default_cfg.params['parallel_exit_monitor'] is True
    assert default_cfg.params['exit_ras_notify'] is True
    hit = rule.evaluate('NVDA', default_cfg, {'1d': bars}, 'alpaca', now_d)
    assert hit is not None and hit.stage == 'confirmed' and hit.details['signal_type'] == 'entry_long' and hit.details['rsi2'] < 10.0
    # 买点当日（sig_idx == last_idx）的 next-bar prev_high 离场参考价应为信号柱自身高点 last.high
    assert hit.details['exit_ref_price'] == round(bars[-1].high, 4)
    assert set(hit.details['exit_profiles'].keys()) == {'prev_high', 'rsi70', 'trail5'}
    assert hit.details['overlay']['markers'] and len(hit.details['overlay']['price_lines']) >= 3

    # 样本不足安全跳过
    assert rule.evaluate('NVDA', default_cfg, {'1d': bars[:100]}, 'alpaca', now_d) is None

    # 开启 QQQ 门控：缺失基准或空头基准必须 Fail-Closed 拦截；多头基准放行
    qqq_cfg = rule.normalize(WatchRuleConfig(params={'qqq_gate': True}))
    assert rule.evaluate('NVDA', qqq_cfg, {'1d': bars}, 'alpaca', now_d, benchmarks=None) is None
    qqq_bear = [
        Candle(time=bars[i].time, open=500.0 - i, high=501.0 - i, low=499.0 - i, close=500.0 - i, volume=10000)
        for i in range(len(bars))
    ]
    qqq_bull = [
        Candle(time=bars[i].time, open=400.0 + i * 0.5, high=401.0 + i * 0.5, low=399.0 + i * 0.5, close=400.0 + i * 0.5, volume=10000)
        for i in range(len(bars))
    ]
    assert rule.evaluate('NVDA', qqq_cfg, {'1d': bars}, 'alpaca', now_d, benchmarks={('QQQ', '1d'): qqq_bear}) is None
    assert rule.evaluate('NVDA', qqq_cfg, {'1d': bars}, 'alpaca', now_d, benchmarks={('QQQ', '1d'): qqq_bull}) is not None

    # v1.1.0 默认并行三档追踪：突破前高且 RSI(2)>70 当日触发 exit_monitor
    exit_bars = bars + [
        Candle(time=bars[-1].time + 86400, open=195.0, high=203.0, low=194.5, close=202.5, volume=12000)
    ]
    mon_hit = rule.evaluate('NVDA', default_cfg, {'1d': exit_bars}, 'alpaca', closed_time(exit_bars[-1].time, '1d'))
    assert mon_hit is not None and mon_hit.stage == 'preview' and mon_hit.details['signal_type'] == 'exit_monitor'
    assert 'prev_high' in mon_hit.details['just_triggered_legs']
    assert mon_hit.details['exit_profiles']['trail5']['status'] == 'activated'

    # 兼容关闭并行监控：回退为单日 exit_ref_long，且 sma5 / rsi70 模式均正常
    legacy_cfg = rule.normalize(WatchRuleConfig(params={'parallel_exit_monitor': False}))
    exit_hit = rule.evaluate('NVDA', legacy_cfg, {'1d': exit_bars}, 'alpaca', closed_time(exit_bars[-1].time, '1d'))
    assert exit_hit is not None and exit_hit.stage == 'preview' and exit_hit.details['signal_type'] == 'exit_ref_long'
    sma5_cfg = rule.normalize(WatchRuleConfig(params={'parallel_exit_monitor': False, 'exit_mode': 'sma5'}))
    sma5_hit = rule.evaluate('NVDA', sma5_cfg, {'1d': exit_bars}, 'alpaca', closed_time(exit_bars[-1].time, '1d'))
    assert sma5_hit is not None and sma5_hit.stage == 'preview' and sma5_hit.details['signal_type'] == 'exit_ref_long' and sma5_hit.details['exit_mode'] == 'sma5'


def test_connors_rsi2_parallel_monitor_solver_trail_and_ras_switch(tmp_path: Path) -> None:
    """校验 rsi70 闭式反推精度、trail5 峰值只升不降、无前视截断与 Ras 子开关控制。"""
    import asyncio
    from app.schemas import AppSettings, CandleSeries
    from app.storage import Storage
    from app.ras_relay import format_watch_rule_event
    from app.watch_rules.base import WatchRuleConfig, WatchRuleEvent, closed_time
    from app.watch_rules.connors_rsi2_guarded.rule import (
        ConnorsRsi2GuardedRule,
        Parameters as ConnorsParams,
        _solve_rsi_trigger_close,
        _wilder_rsi_with_state,
        trace_virtual_exits,
    )
    from app.watch_rules.registry import WatchRuleEngine

    # 1. rsi70 闭式反推价回代验算（误差 < 1e-4）
    d_start = datetime.fromisoformat('2025-07-01T00:00:00+00:00')
    closes = [100.0 + i * 0.5 for i in range(208)] + [200.0, 194.0]
    rsi_seq, ag_seq, al_seq = _wilder_rsi_with_state(closes, 2)
    assert rsi_seq[-1] is not None and rsi_seq[-1] < 10.0
    solve_px = _solve_rsi_trigger_close(ag_seq[-1], al_seq[-1], closes[-1], period=2, target_rsi=70.0)
    assert solve_px is not None and solve_px > closes[-1]
    verify_rsi, _, _ = _wilder_rsi_with_state([*closes, solve_px], 2)
    assert verify_rsi[-1] is not None and abs(verify_rsi[-1] - 70.0) < 1e-2

    # 2. 三腿状态机：入场 -> prev_high/trail5 激活冲高 -> 回落跌破峰值 5% 触发 trail5
    bars = [
        Candle(time=int((d_start + timedelta(days=i)).timestamp()), open=c + 0.5, high=c + 1.0, low=c - 0.5, close=c, volume=10000)
        for i, c in enumerate(closes)
    ]
    bars += [
        Candle(time=bars[-1].time + 86400, open=195.0, high=196.0, low=193.0, close=194.5, volume=10000),  # 入场日，未破昨高
        Candle(time=bars[-1].time + 86400 * 2, open=196.0, high=210.0, low=195.5, close=208.0, volume=15000),  # 破前高 + 激活 trail5 (peak=210 -> stop=199.5)
        Candle(time=bars[-1].time + 86400 * 3, open=207.0, high=209.0, low=198.0, close=198.5, volume=14000),  # 收盘 < 199.5 触发 trail5
    ]
    p = ConnorsParams()
    mon_mid = trace_virtual_exits('NVDA', bars[:-1], 'alpaca', p)
    assert mon_mid is not None
    assert mon_mid['exit_profiles']['prev_high']['status'] == 'triggered'
    assert mon_mid['exit_profiles']['trail5']['status'] == 'activated'
    assert mon_mid['exit_profiles']['trail5']['peak_high'] == 210.0
    assert mon_mid['exit_profiles']['trail5']['ref_price'] == 199.5

    mon_end = trace_virtual_exits('NVDA', bars, 'alpaca', p)
    assert mon_end is not None
    assert 'trail5' in mon_end['just_triggered_legs']
    assert mon_end['exit_profiles']['trail5']['status'] == 'triggered'
    # 无前视：追加未来柱不改变前一段历史触发日期
    assert mon_end['exit_profiles']['prev_high']['trigger_date'] == mon_mid['exit_profiles']['prev_high']['trigger_date']

    # 3. format_watch_rule_event 正确输出三档摘要
    rule = ConnorsRsi2GuardedRule()
    hit = rule.evaluate('NVDA', rule.normalize(WatchRuleConfig()), {'1d': bars}, 'alpaca', closed_time(bars[-1].time, '1d'))
    assert hit is not None
    ev = WatchRuleEvent(hit=hit, triggered_at=datetime.now(UTC))
    payload = format_watch_rule_event(ev, 'req-1', {'channel': 'default'})
    assert '震荡档' in payload['body'] and '轮动档' in payload['body'] and '趋势档' in payload['body']

    # 4. exit_ras_notify=False 时只落库不入 relay_outbox；exit_ras_notify=True 时入队
    now_ts = closed_time(bars[-1].time, '1d')
    class _FakeMarket:
        def clock(self) -> int:
            return now_ts
        async def candles(self, symbol: str, interval: str, settings: object) -> CandleSeries:
            return CandleSeries(symbol=symbol, interval=interval, candles=bars, source='alpaca', observed_at_ts=now_ts)  # type: ignore[arg-type]

    class _FakeSettings:
        def load(self) -> AppSettings:
            return AppSettings(data_source='alpaca')

    route = {'channel': 'default'}
    s1 = Storage(tmp_path / 'ras_off.db'); s1.initialize()
    s1.save_watch_rule_config('connors_rsi2_guarded', WatchRuleConfig(
        enabled=True, notify_ras=True, scope='custom', custom_symbols=['NVDA'],
        params={'exit_ras_notify': False},
    ))
    e1 = WatchRuleEngine(_FakeSettings(), s1, _FakeMarket())  # type: ignore[arg-type]
    evs1 = asyncio.run(e1.live_events(relay_route=route))
    assert len(evs1) == 1 and len(s1.relay_history()) == 0

    s2 = Storage(tmp_path / 'ras_on.db'); s2.initialize()
    s2.save_watch_rule_config('connors_rsi2_guarded', WatchRuleConfig(
        enabled=True, notify_ras=True, scope='custom', custom_symbols=['NVDA'],
        params={'exit_ras_notify': True},
    ))
    e2 = WatchRuleEngine(_FakeSettings(), s2, _FakeMarket())  # type: ignore[arg-type]
    evs2 = asyncio.run(e2.live_events(relay_route=route))
    assert len(evs2) == 1 and len(s2.relay_history()) == 1 and s2.relay_history()[0].kind == 'watch_rule'

    # 5. 只读 connors_exit_monitor 端点方法返回活跃观察单且不写事件库
    s3 = Storage(tmp_path / 'mon.db'); s3.initialize()
    s3.save_watch_rule_config('connors_rsi2_guarded', WatchRuleConfig(enabled=False, scope='custom', custom_symbols=['NVDA']))
    e3 = WatchRuleEngine(_FakeSettings(), s3, _FakeMarket())  # type: ignore[arg-type]
    res = asyncio.run(e3.connors_exit_monitor())
    assert res['rule_enabled'] is False and len(res['items']) == 1 and res['items'][0]['symbol'] == 'NVDA'
    assert len(s3.watch_rule_events()) == 0


def test_boll_rsi_new_optional_switches_and_backward_compat() -> None:
    """校验 BOLL+RSI 3 个新增正向开关默认值关闭且逐一按无前视口径生效。"""
    from app.watch_rules.base import WatchRuleConfig, closed_time
    from app.watch_rules.boll_rsi_resonance.rule import (
        BollRsiResonanceRule,
        _build_macd_pos_bear_cross_days,
        _is_in_macd_cooldown,
        _is_new_low_bar,
    )

    rule = BollRsiResonanceRule()
    base_cfg = rule.normalize(WatchRuleConfig())
    assert base_cfg.params['exclude_new_low_bar'] is False
    assert base_cfg.params['new_low_lookback'] == 20
    assert base_cfg.params['confirm_break_prev_high'] is False
    assert base_cfg.params['macd_pos_bear_cross_cooldown_days'] == 0

    # 1. 新低柱剔除开关
    h_base = ts('2026-03-03T10:00:00-05:00')
    long_closes = [100.0 + (0.6 if i % 2 == 0 else -0.6) for i in range(20)] + [98.5, 97.5, 96.0, 98.5]
    hour_bars = [
        Candle(time=h_base + idx * 3600, open=long_closes[idx - 1] if idx > 0 else c, high=c + 0.8, low=c - 0.8, close=c, volume=1000)
        for idx, c in enumerate(long_closes)
    ]
    # 人为把最后信号柱 low 压到全序列新低
    hour_bars[-1] = Candle(time=hour_bars[-1].time, open=hour_bars[-1].open, high=hour_bars[-1].high, low=90.0, close=hour_bars[-1].close, volume=1000)
    assert _is_new_low_bar(hour_bars, len(hour_bars) - 1, 20) is True
    now_h = closed_time(hour_bars[-1].time, '1h')
    no_gate_base = rule.normalize(WatchRuleConfig(params={'require_daily_trend': False, 'require_qqq_bull': False, 'emit_exit_signals': False}))
    assert rule.evaluate('NVDA', no_gate_base, {'1h': hour_bars}, 'alpaca', now_h) is not None
    excl_cfg = rule.normalize(WatchRuleConfig(params={'require_daily_trend': False, 'require_qqq_bull': False, 'emit_exit_signals': False, 'exclude_new_low_bar': True, 'new_low_lookback': 20}))
    assert rule.evaluate('NVDA', excl_cfg, {'1h': hour_bars}, 'alpaca', now_h) is None

    # 2. 次柱收盘破信号柱高点确认开关（严格因果：信号柱本身不发，t+1 收盘 > high[t] 才发）
    hour_bars[-1] = Candle(time=hour_bars[-1].time, open=hour_bars[-1].open, high=hour_bars[-1].close + 0.5, low=hour_bars[-1].close - 0.5, close=hour_bars[-1].close, volume=1000)
    confirm_cfg = rule.normalize(WatchRuleConfig(params={'require_daily_trend': False, 'require_qqq_bull': False, 'emit_exit_signals': False, 'confirm_break_prev_high': True}))
    assert rule.evaluate('NVDA', confirm_cfg, {'1h': hour_bars}, 'alpaca', now_h) is None
    weak_next = hour_bars + [Candle(time=hour_bars[-1].time + 3600, open=98.5, high=99.2, low=98.2, close=98.8, volume=1000)]
    assert rule.evaluate('NVDA', confirm_cfg, {'1h': weak_next}, 'alpaca', closed_time(weak_next[-1].time, '1h')) is None
    strong_next = hour_bars + [Candle(time=hour_bars[-1].time + 3600, open=98.6, high=99.8, low=98.5, close=99.5, volume=1000)]
    c_hit = rule.evaluate('NVDA', confirm_cfg, {'1h': strong_next}, 'alpaca', closed_time(strong_next[-1].time, '1h'))
    assert c_hit is not None and c_hit.details['signal_type'] == 'entry_long'

    # 3. 日线 MACD(DIF>0) 死叉冷却开关（预热不足备注 data_quality 且不偷看当日）
    short_d = [Candle(time=ts('2026-02-01T00:00:00+00:00') + i * 86400, open=100, high=101, low=99, close=100, volume=1000) for i in range(10)]
    macd_cfg = rule.normalize(WatchRuleConfig(params={'require_daily_trend': False, 'require_qqq_bull': False, 'emit_exit_signals': False, 'macd_pos_bear_cross_cooldown_days': 5}))
    assert rule.intervals(macd_cfg) == ('1d', '1h')
    dq_hit = rule.evaluate('NVDA', macd_cfg, {'1d': short_d, '1h': hour_bars}, 'alpaca', now_h)
    assert dq_hit is not None and dq_hit.details.get('data_quality') == 'daily_macd_insufficient_warmup'

    # 构造先涨后微回落的 60 根日线，验证能检测到 DIF>0 死叉且冷却仅看严格早于 target_day 的交易日
    d_base = datetime.fromisoformat('2026-01-01T00:00:00+00:00')
    d_vals = [100.0 + i * 0.8 for i in range(45)] + [135.0 - j * 1.1 for j in range(15)]
    d_bars = [Candle(time=int((d_base + timedelta(days=i)).timestamp()), open=v, high=v + 0.5, low=v - 0.5, close=v, volume=10000) for i, v in enumerate(d_vals)]
    all_days, cross_days, ready = _build_macd_pos_bear_cross_days(d_bars)
    assert ready is True and len(cross_days) >= 1
    first_cross = cross_days[0]
    # 当天（inclusive=False）不得提前看到当日收盘的死叉；下一日可见
    assert _is_in_macd_cooldown(first_cross, all_days, cross_days, 5, inclusive=False) is False
    next_idx = all_days.index(first_cross) + 1
    if next_idx < len(all_days):
        assert _is_in_macd_cooldown(all_days[next_idx], all_days, cross_days, 5, inclusive=False) is True
