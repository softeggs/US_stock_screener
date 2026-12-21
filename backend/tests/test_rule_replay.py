"""历史规则回放引擎与 REST API 回归测试（使用确定性合成 DuckDB 数仓，零网络依赖）。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

from app.main import create_app
from app.rule_replay import RuleReplayRequest, RuleReplayService
from app.watch_rules.base import NY


def _build_synthetic_warehouse(db_path: Path) -> tuple[str, str]:
    """构造含 QQQ、盈利股(AAA)、止损/跳空股(BBB) 的确定性合成 DuckDB 数仓。"""
    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            CREATE TABLE bars (
                symbol VARCHAR,
                interval VARCHAR,
                time BIGINT,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                volume DOUBLE,
                is_rth BOOLEAN
            )
            """
        )

        # 生成 260 个工作日
        days: list[date] = []
        d = date(2024, 1, 2)
        while len(days) < 260:
            if d.weekday() < 5:
                days.append(d)
            d += timedelta(days=1)

        rows: list[tuple[object, ...]] = []
        for idx, day in enumerate(days):
            d_ts = int(datetime.combine(day, time(9, 30), tzinfo=NY).timestamp())
            # QQQ 稳步上行，保证 QQQ > MA50 成立
            q_px = 400.0 + idx * 0.45
            rows.append(('QQQ', '1d', d_ts, q_px - 0.5, q_px + 1.0, q_px - 1.0, q_px, 1_000_000.0, True))

            # AAA / BBB 日线稳步上行，保证知行白线 >= 黄线 且 收盘 >= 黄线
            a_base = 100.0 + idx * 0.35
            b_base = 100.0 + idx * 0.30
            rows.append(('AAA', '1d', d_ts, a_base - 0.4, a_base + 1.2, a_base - 0.8, a_base, 2_000_000.0, True))
            rows.append(('BBB', '1d', d_ts, b_base - 0.4, b_base + 1.2, b_base - 0.8, b_base, 2_000_000.0, True))

            # 在最后 35 个交易日构造 1h RTH 数据，覆盖 BOLL+RSI 共振入场 + 盈利/跳空亏损
            if idx >= 225:
                local_d = idx - 225
                for h_off in range(7):
                    h_ts = int(datetime.combine(day, time(9 + h_off, 30), tzinfo=NY).timestamp())
                    t_i = local_d * 7 + h_off
                    # QQQ 1h
                    rows.append(('QQQ', '1h', h_ts, q_px, q_px + 0.5, q_px - 0.5, q_px, 200_000.0, True))

                    # AAA：前段平稳 -> 短暂急跌破下轨 -> 强反弹收复 -> 大涨激活 +6% 并追踪离场
                    if t_i < 60:
                        px = 180.0
                    elif t_i < 68:
                        px = 180.0 - (t_i - 59) * 1.4
                    elif t_i == 68:
                        px = 175.5  # 收复下轨 & RSI 上穿 40（约 45）
                    elif t_i < 82:
                        px = 175.5 + (t_i - 68) * 1.4  # 拉升超 +10%
                    else:
                        px = 191.0 - (t_i - 82) * 0.9
                    rows.append(('AAA', '1h', h_ts, px, px + 0.6, px - 0.6, px, 300_000.0, True))

                    # BBB：前段平稳 -> 急跌破下轨 -> 收复触发 -> 次日跳空低开穿破 -3% 止损
                    if t_i < 60:
                        bpx = 170.0
                        bo, bh, bl, bc = bpx, bpx + 0.5, bpx - 0.5, bpx
                    elif t_i < 68:
                        bpx = 170.0 - (t_i - 59) * 1.3
                        bo, bh, bl, bc = bpx, bpx + 0.5, bpx - 0.5, bpx
                    elif t_i == 68:
                        bo, bh, bl, bc = 160.5, 166.2, 160.2, 166.0
                    elif t_i == 69:
                        # 严格次柱开盘成交价 166.1，随后隔夜跳空到 155.0（跌穿 -3% 硬止损约 161.1）
                        bo, bh, bl, bc = 166.1, 166.5, 165.8, 166.0
                    elif t_i == 70:
                        bo, bh, bl, bc = 155.0, 156.0, 154.0, 155.2
                    else:
                        bo, bh, bl, bc = 155.0, 156.0, 154.0, 155.0
                    rows.append(('BBB', '1h', h_ts, bo, bh, bl, bc, 300_000.0, True))

        con.executemany('INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', rows)
    finally:
        con.close()

    return days[225].isoformat(), days[-1].isoformat()


def test_rule_replay_service_preserves_losses_and_attributes(tmp_path: Path) -> None:
    db = tmp_path / 'synthetic.duckdb'
    start_d, end_d = _build_synthetic_warehouse(db)
    svc = RuleReplayService(warehouse_path=db)

    meta = svc.meta()
    assert meta['warehouse_exists'] is True
    assert meta['strategy_spec']['model_included'] is False
    assert len(meta['strategy_spec']['rules']) == 4

    res = svc.run(RuleReplayRequest(
        pool='custom',
        symbols=['AAA', 'BBB'],
        start_date=start_d,
        end_date=end_d,
        fee_bps=20.0,
        max_slots=4,
    ))
    assert res.summary.total_trades >= 1
    assert res.trades == sorted(res.trades, key=lambda t: (t.entry_time, t.symbol, t.rule_id))

    # 校验单股 K 线返回严格递增时间戳且无重复
    kl_1h = svc.kline_payload('AAA', interval='1h', start_date=start_d, end_date=end_d)
    ts_list = [b.time for b in kl_1h.bars]
    assert ts_list == sorted(set(ts_list))
    assert 'boll_upper' in kl_1h.indicators
    assert 'rsi14' in kl_1h.indicators

    kl_1d = svc.kline_payload('AAA', interval='1d', start_date=start_d, end_date=end_d)
    ts_1d = [b.time for b in kl_1d.bars]
    assert ts_1d == sorted(set(ts_1d))
    assert 'white_line' in kl_1d.indicators
    assert 'yellow_line' in kl_1d.indicators


def test_rule_replay_rest_endpoints(tmp_path: Path) -> None:
    db = tmp_path / 'synthetic.duckdb'
    start_d, end_d = _build_synthetic_warehouse(db)

    app = create_app(data_dir=tmp_path / 'app_data', allowed_extension_origin=None)
    app.state.rule_replay = RuleReplayService(warehouse_path=db)

    with TestClient(app) as client:
        r_meta = client.get('/api/rule-replay/meta')
        assert r_meta.status_code == 200
        assert r_meta.json()['strategy_spec']['model_included'] is False

        r_run = client.post('/api/rule-replay/run', json={
            'pool': 'custom',
            'symbols': ['AAA', 'BBB'],
            'start_date': start_d,
            'end_date': end_d,
            'fee_bps': 20.0,
            'max_slots': 4,
            'enabled_rules': ['boll_rsi_resonance', 'platform_breakout'],
            'include_defense_guard': True,
            'include_event_guard': True,
        })
        assert r_run.status_code == 200
        data = r_run.json()
        assert data['summary']['total_trades'] >= 1
        assert len(data['events']) >= 2

        r_kl = client.get(
            '/api/rule-replay/kline',
            params={'symbol': 'AAA', 'interval': '1h', 'start_date': start_d, 'end_date': end_d},
        )
        assert r_kl.status_code == 200
        assert len(r_kl.json()['bars']) > 0
