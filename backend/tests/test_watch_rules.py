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
        assert set(rules)=={'three_elements','defense_lines','ma_cross'}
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
        assert {row['definition']['id'] for row in rules.json()} == {'three_elements', 'defense_lines', 'ma_cross'}
        assert client.get('/api/quant/models').status_code == 503
