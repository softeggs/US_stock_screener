"""轻量级规则方案 2+（S6/S7 + 1h + 三参数追踪止损）单元测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Sequence

from trading_model_lab.config import Interval
from trading_model_lab.features import FEATURE_NAMES, _STRATEGY_CODES, extract_features
from trading_model_lab.indicators import calc_boll, calc_rsi
from trading_model_lab.regime import evaluate_market_regime
from trading_model_lab.registry import ModelRegistry
from trading_model_lab.schemas import BacktestRequest, BarRecord, PortfolioRiskConfig
from trading_model_lab.simulator import PureBacktestSimulator
from trading_model_lab.strategies import (
    ALL_STRATEGY_IDS,
    EXIT_PROFILE_LIGHTWEIGHT_3P,
    EXIT_PROFILE_V2,
    LIGHTWEIGHT_STRATEGY_IDS,
    REGISTERED_STRATEGY_IDS,
    StrategyContext,
    StrategyPool,
    evaluate_s6_boll_rsi_plan_b,
    evaluate_s7_platform_breakout,
)
from trading_model_lab.trainer import _triple_barrier_label


def _make_daily_bull(n: int = 130, start: float = 100.0) -> list[BarRecord]:
    base = datetime(2026, 6, 1, 13, 30, tzinfo=UTC)
    bars: list[BarRecord] = []
    for i in range(n):
        px = start + i * 0.6
        bars.append(
            BarRecord(
                time=int((base + timedelta(days=i)).timestamp()),
                open=px - 0.3,
                high=px + 0.5,
                low=px - 0.5,
                close=px,
                volume=1_000_000,
                is_rth=True,
            )
        )
    return bars


def _bull_regime():
    bull_d = _make_daily_bull(130, 400.0)
    vix = [
        BarRecord(
            time=bull_d[-10 + i].time,
            open=15.0,
            high=15.4,
            low=14.8,
            close=15.0,
            volume=0,
            is_rth=True,
        )
        for i in range(10)
    ]
    return evaluate_market_regime({'SPY': bull_d, 'QQQ': bull_d, 'SMH': bull_d, '^VIX': vix})


def _make_s6_hourly_bars() -> list[BarRecord]:
    """构造严格满足 BOLL 下轨收复且 RSI 由 <40 上穿至 [40, 60] 的 1h K 线序列。"""
    base = int(datetime(2026, 10, 1, 13, 30, tzinfo=UTC).timestamp())
    # 前 28 根温和横盘震荡，随后连续下跌跌破下轨并压低 RSI 至 <40，最后 1 根强势反弹收复
    closes = [
        100.0, 100.2, 99.8, 100.1, 99.9, 100.3, 100.0, 99.7, 100.2, 100.1,
        99.8, 100.0, 99.9, 100.1, 99.8, 99.6, 99.4, 99.2, 98.9, 98.7,
        98.5, 98.2, 97.9, 97.5, 97.2, 96.8, 96.4, 95.8, 94.0,
    ]
    # 动态寻找最后一个收盘价，使 prev.close < prev_lower 且 cur.close >= cur_lower 且 40 <= cur_rsi <= 60
    bars: list[BarRecord] = []
    for i, c in enumerate(closes):
        bars.append(
            BarRecord(
                time=base + i * 3600,
                open=c + 0.1,
                high=c + 0.4,
                low=c - 0.4,
                close=c,
                volume=100_000,
                is_rth=True,
            )
        )
    # 校验前置柱已满足 prev_close < prev_lower 且 prev_rsi < 40
    prev_boll = calc_boll(closes, 20, 2.0)[-1]
    prev_rsi = calc_rsi(closes, 14)[-1]
    assert prev_boll is not None and closes[-1] < prev_boll['lower']
    assert prev_rsi is not None and prev_rsi < 40.0

    # 选择恰当的反弹收盘价以满足同柱收复且 RSI ∈ [40, 60]
    rebound_close = None
    for cand in [96.0 + k * 0.25 for k in range(30)]:
        test_c = [*closes, cand]
        b_now = calc_boll(test_c, 20, 2.0)[-1]
        r_now = calc_rsi(test_c, 14)[-1]
        if b_now is not None and r_now is not None and cand >= b_now['lower'] and 40.0 <= r_now <= 60.0:
            rebound_close = cand
            break
    assert rebound_close is not None
    bars.append(
        BarRecord(
            time=base + len(closes) * 3600,
            open=closes[-1],
            high=rebound_close + 0.2,
            low=closes[-1] - 0.1,
            close=rebound_close,
            volume=180_000,
            is_rth=True,
        )
    )
    return bars


def _make_s7_daily_and_exec() -> tuple[list[BarRecord], list[BarRecord]]:
    """构造 10 日窄幅箱体 + 放量突破日线，以及跨日 1h 执行柱。"""
    base_d = datetime(2026, 9, 1, 13, 30, tzinfo=UTC)
    daily: list[BarRecord] = []
    # 前 25 根趋势，随后 10 根窄幅整理箱体 [98, 102]（振幅 4.08% <= 8%）
    for i in range(25):
        px = 90.0 + i * 0.4
        daily.append(
            BarRecord(
                time=int((base_d + timedelta(days=i)).timestamp()),
                open=px - 0.2,
                high=px + 0.4,
                low=px - 0.4,
                close=px,
                volume=100_000,
                is_rth=True,
            )
        )
    for i in range(10):
        px = 100.0 + (0.6 if i % 2 == 0 else -0.6)
        daily.append(
            BarRecord(
                time=int((base_d + timedelta(days=25 + i)).timestamp()),
                open=px - 0.2,
                high=101.8,
                low=98.2,
                close=px,
                volume=100_000,
                is_rth=True,
            )
        )
    # 突破柱：收盘 103.5 > 101.8，涨幅 > 1%，成交量 200k >= 1.5 * 100k
    daily.append(
        BarRecord(
            time=int((base_d + timedelta(days=35)).timestamp()),
            open=100.2,
            high=104.0,
            low=100.0,
            close=103.5,
            volume=200_000,
            is_rth=True,
        )
    )
    # 两日 1h 执行柱：day1 末柱 -> day2 首柱（应触发）-> day2 第二柱（不应重复触发）
    day1_last = int(datetime(2026, 10, 6, 19, 30, tzinfo=UTC).timestamp())  # 15:30 EDT
    day2_first = int(datetime(2026, 10, 7, 13, 30, tzinfo=UTC).timestamp())  # 09:30 EDT
    day2_second = int(datetime(2026, 10, 7, 14, 30, tzinfo=UTC).timestamp())  # 10:30 EDT
    exec_bars = [
        BarRecord(time=day1_last, open=103.0, high=103.6, low=102.9, close=103.5, volume=50_000, is_rth=True),
        BarRecord(time=day2_first, open=103.5, high=104.0, low=103.3, close=103.8, volume=60_000, is_rth=True),
        BarRecord(time=day2_second, open=103.8, high=104.2, low=103.6, close=104.0, volume=55_000, is_rth=True),
    ]
    return daily, exec_bars


def test_feature_names_unchanged_and_strategy_codes_extended() -> None:
    assert len(FEATURE_NAMES) == 34
    assert REGISTERED_STRATEGY_IDS == (*ALL_STRATEGY_IDS, *LIGHTWEIGHT_STRATEGY_IDS)
    assert _STRATEGY_CODES['S1_ZHIXING_PULLBACK'] == 1.0
    assert _STRATEGY_CODES['S5_DONCHIAN_MOMENTUM'] == 5.0
    assert _STRATEGY_CODES['S6_BOLL_RSI_PLAN_B'] == 6.0
    assert _STRATEGY_CODES['S7_PLATFORM_BREAKOUT'] == 7.0


def test_exit_profile_manifest_dicts_and_apply() -> None:
    v2_dict = EXIT_PROFILE_V2.to_manifest_dict()
    assert list(v2_dict.keys()) == [
        'sl_atr_mult',
        'tp_atr_mult',
        'atr_1h_mult',
        'max_hold_bars',
        'max_stop_pct',
    ]
    p3_dict = EXIT_PROFILE_LIGHTWEIGHT_3P.to_manifest_dict()
    assert p3_dict == {
        'exit_mode': 'trailing_3p',
        'stop_pct': 0.03,
        'target_pct': 0.06,
        'retain_profit_pct': 0.70,
        'max_hold_bars': 90,
        'max_stop_pct': 0.06,
    }


def test_s6_boll_rsi_plan_b_signal_and_gates() -> None:
    regime = _bull_regime()
    daily = _make_daily_bull(130, 90.0)
    hourly = _make_s6_hourly_bars()

    ctx_ok = StrategyContext(
        symbol='NVDA',
        execution_interval='1h',
        exec_bars=hourly,
        bars_15m=[],
        bars_1h=hourly,
        bars_1d=daily,
        regime=regime,
        qqq_bull_ma50=True,
    )
    sig = evaluate_s6_boll_rsi_plan_b(ctx_ok)
    assert sig is not None
    assert sig.strategy_id == 'S6_BOLL_RSI_PLAN_B'
    assert sig.explanation.sub_scores.total >= 55.0

    # 经过 StrategyPool 应用三参数退出配置
    pool = StrategyPool(enabled_ids=LIGHTWEIGHT_STRATEGY_IDS, exit_profile=EXIT_PROFILE_LIGHTWEIGHT_3P)
    pooled = pool.scan(ctx_ok)
    assert len(pooled) == 1
    assert pooled[0].stop_loss_price == round(pooled[0].entry_price_ref * 0.97, 4)
    assert pooled[0].take_profit_price == round(pooled[0].entry_price_ref * 1.06, 4)
    assert pooled[0].explanation.exit_plan['exit_mode'] == 'trailing_3p'
    assert pooled[0].explanation.exit_plan['retain_profit_pct'] == 0.70

    # QQQ 跌破 MA50 门控应拦截
    ctx_blocked = StrategyContext(
        symbol='NVDA',
        execution_interval='1h',
        exec_bars=hourly,
        bars_15m=[],
        bars_1h=hourly,
        bars_1d=daily,
        regime=regime,
        qqq_bull_ma50=False,
    )
    assert evaluate_s6_boll_rsi_plan_b(ctx_blocked) is None

    # QQQ 门控数据缺失时也必须 Fail-Closed 拦截（与主仓 watch_rules 一致）
    ctx_missing_qqq = StrategyContext(
        symbol='NVDA',
        execution_interval='1h',
        exec_bars=hourly,
        bars_15m=[],
        bars_1h=hourly,
        bars_1d=daily,
        regime=regime,
        qqq_bull_ma50=None,
    )
    assert evaluate_s6_boll_rsi_plan_b(ctx_missing_qqq) is None

    # 特征字典仍严格保持 34 维且编码为 6.0
    feat = extract_features(ctx_ok, rule_score_total=sig.explanation.sub_scores.total, strategy_id=sig.strategy_id)
    assert len(feat) == 34
    assert feat['strategy_code'] == 6.0


def test_s7_platform_breakout_first_bar_dedup_and_gate() -> None:
    regime = _bull_regime()
    daily, exec_bars = _make_s7_daily_and_exec()

    # 当日首柱触发
    ctx_first = StrategyContext(
        symbol='AMD',
        execution_interval='1h',
        exec_bars=exec_bars[:2],
        bars_15m=[],
        bars_1h=exec_bars[:2],
        bars_1d=daily,
        regime=regime,
        qqq_bull_ma50=True,
    )
    sig = evaluate_s7_platform_breakout(ctx_first)
    assert sig is not None
    assert sig.strategy_id == 'S7_PLATFORM_BREAKOUT'
    assert sig.explanation.sub_scores.total >= 55.0

    # 当日第二柱不得重复触发
    ctx_second = StrategyContext(
        symbol='AMD',
        execution_interval='1h',
        exec_bars=exec_bars,
        bars_15m=[],
        bars_1h=exec_bars,
        bars_1d=daily,
        regime=regime,
        qqq_bull_ma50=True,
    )
    assert evaluate_s7_platform_breakout(ctx_second) is None

    # QQQ 跌破 MA50 应拦截
    ctx_qqq_off = StrategyContext(
        symbol='AMD',
        execution_interval='1h',
        exec_bars=exec_bars[:2],
        bars_15m=[],
        bars_1h=exec_bars[:2],
        bars_1d=daily,
        regime=regime,
        qqq_bull_ma50=False,
    )
    assert evaluate_s7_platform_breakout(ctx_qqq_off) is None

    # QQQ 门控数据缺失时也必须 Fail-Closed 拦截（与主仓 watch_rules 一致）
    ctx_qqq_missing = StrategyContext(
        symbol='AMD',
        execution_interval='1h',
        exec_bars=exec_bars[:2],
        bars_15m=[],
        bars_1h=exec_bars[:2],
        bars_1d=daily,
        regime=regime,
        qqq_bull_ma50=None,
    )
    assert evaluate_s7_platform_breakout(ctx_qqq_missing) is None


def test_trailing_3p_triple_barrier_label() -> None:
    base = int(datetime(2026, 10, 1, 13, 30, tzinfo=UTC).timestamp())
    # 情况 1：触及 -3% 硬止损
    bars_stop = [
        BarRecord(time=base + 0 * 3600, open=100, high=101, low=99, close=100, volume=1000, is_rth=True),
        BarRecord(time=base + 1 * 3600, open=100, high=101, low=96.5, close=97.0, volume=1000, is_rth=True),
        BarRecord(time=base + 2 * 3600, open=97, high=98, low=96, close=97.5, volume=1000, is_rth=True),
        BarRecord(time=base + 3 * 3600, open=97, high=98, low=96, close=97.5, volume=1000, is_rth=True),
    ]
    res_stop = _triple_barrier_label(
        bars_stop, 0, atr_now=1.0, interval='1h', exit_profile=EXIT_PROFILE_LIGHTWEIGHT_3P.model_copy() if hasattr(EXIT_PROFILE_LIGHTWEIGHT_3P, 'model_copy') else type(EXIT_PROFILE_LIGHTWEIGHT_3P)(
            exit_mode='trailing_3p', stop_pct=0.03, target_pct=0.06, retain_profit_pct=0.70, max_hold_bars=3, max_stop_pct=0.06
        ),
    )
    assert res_stop is not None
    assert res_stop[0] == 0
    assert round(res_stop[1], 4) == -0.03

    # 情况 2：突破 +6% 激活后涨至 110（浮盈 10%），锁盈线 = 100 + 10*0.70 = 107，次柱回撤触及 107 离场
    bars_trail = [
        BarRecord(time=base + 0 * 3600, open=100, high=101, low=99, close=100, volume=1000, is_rth=True),
        BarRecord(time=base + 1 * 3600, open=100, high=110, low=99.5, close=109.0, volume=1000, is_rth=True),
        BarRecord(time=base + 2 * 3600, open=108.5, high=109, low=106.0, close=106.5, volume=1000, is_rth=True),
        BarRecord(time=base + 3 * 3600, open=106.5, high=107, low=105.0, close=105.5, volume=1000, is_rth=True),
    ]
    profile_short = type(EXIT_PROFILE_LIGHTWEIGHT_3P)(
        exit_mode='trailing_3p', stop_pct=0.03, target_pct=0.06, retain_profit_pct=0.70, max_hold_bars=3, max_stop_pct=0.06
    )
    res_trail = _triple_barrier_label(bars_trail, 0, atr_now=1.0, interval='1h', exit_profile=profile_short)
    assert res_trail is not None
    assert res_trail[0] == 1
    assert round(res_trail[1], 4) == 0.07


def test_registry_lightweight_model_and_legacy_regression(tmp_path: Path) -> None:
    registry = ModelRegistry(repo_manifests_dir=tmp_path, shared_manifests_dir=tmp_path, weights_dir=tmp_path)
    m_v0 = registry.load_model('v0.0.0-rule-baseline').manifest
    m_v2 = registry.load_model('v0.0.2-rule-v2').manifest
    m_v3 = registry.load_model('v0.0.3-rule-core-v2').manifest
    m_v4 = registry.load_model('v0.0.4-rule-s5-v2').manifest
    m_lw = registry.load_model('v0.0.5-rule-lightweight-3p').manifest

    assert m_v0.exit_profile == {}
    assert len(m_v2.exit_profile) == 5
    assert m_v3.exit_profile == m_v2.exit_profile
    assert m_v4.exit_profile == m_v2.exit_profile

    assert m_lw.model_type == 'rule_only'
    assert m_lw.execution_interval == '1h'
    assert m_lw.enabled_strategies == list(LIGHTWEIGHT_STRATEGY_IDS)
    assert m_lw.feature_names == FEATURE_NAMES
    assert m_lw.exit_profile == EXIT_PROFILE_LIGHTWEIGHT_3P.to_manifest_dict()
    assert m_lw.params['min_rule_score'] == 55.0


class _MemoryWarehouse:
    def __init__(self, data: dict[tuple[str, Interval], list[BarRecord]]) -> None:
        self.data = data

    def query_bars(
        self,
        symbol: str,
        interval: Interval,
        *,
        start_ts: int | None = None,
        end_ts: int | None = None,
        rth_only: bool = True,
    ) -> list[BarRecord]:
        seq = self.data.get((symbol, interval), [])
        out: list[BarRecord] = []
        for b in seq:
            if start_ts is not None and b.time < start_ts:
                continue
            if end_ts is not None and b.time > end_ts:
                continue
            out.append(b)
        return out


def test_simulator_runs_1h_trailing_3p_end_to_end(tmp_path: Path) -> None:
    bull_d = _make_daily_bull(150, 400.0)
    # 构造 1h 序列：前 36 根稳定，接着构造一次 S6 抄底，随后拉升至 +10% 再回撤触发 TRAILING_3P_EXIT
    base = int(datetime(2026, 9, 1, 13, 30, tzinfo=UTC).timestamp())
    h_bars: list[BarRecord] = []
    # 先填充足够 warmup 柱满足 bar_pos >= 35
    for i in range(40):
        px = 100.0 + (0.1 if i % 2 == 0 else -0.1)
        h_bars.append(BarRecord(time=base + i * 3600, open=px, high=px + 0.3, low=px - 0.3, close=px, volume=100_000, is_rth=True))
    s6_tail = _make_s6_hourly_bars()
    start_after = base + 40 * 3600
    for j, b in enumerate(s6_tail):
        h_bars.append(
            BarRecord(
                time=start_after + j * 3600,
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=b.volume,
                is_rth=True,
            )
        )
    # 信号柱之后的未来行情：先开仓，然后突破 +6% 涨至 +10%，再回撤跌破 70% 锁盈线
    entry_est = h_bars[-1].close
    t_next = h_bars[-1].time + 3600
    future_bars = [
        BarRecord(time=t_next + 0 * 3600, open=entry_est, high=entry_est * 1.10, low=entry_est * 0.99, close=entry_est * 1.09, volume=120_000, is_rth=True),
        BarRecord(time=t_next + 1 * 3600, open=entry_est * 1.09, high=entry_est * 1.10, low=entry_est * 1.06, close=entry_est * 1.065, volume=120_000, is_rth=True),
        BarRecord(time=t_next + 2 * 3600, open=entry_est * 1.065, high=entry_est * 1.07, low=entry_est * 1.05, close=entry_est * 1.055, volume=120_000, is_rth=True),
    ]
    h_bars.extend(future_bars)

    stock_d = _make_daily_bull(150, 90.0)
    data: dict[tuple[str, Interval], list[BarRecord]] = {
        ('NVDA', '1h'): h_bars,
        ('NVDA', '1d'): stock_d,
        ('SPY', '1d'): bull_d,
        ('QQQ', '1d'): bull_d,
        ('SMH', '1d'): bull_d,
        ('IWM', '1d'): bull_d,
        ('SOXX', '1d'): bull_d,
        ('XLK', '1d'): bull_d,
        ('^VIX', '1d'): [BarRecord(time=b.time, open=15.0, high=15.5, low=14.8, close=15.0, volume=0, is_rth=True) for b in bull_d],
    }
    wh = _MemoryWarehouse(data)
    registry = ModelRegistry(repo_manifests_dir=tmp_path, shared_manifests_dir=tmp_path, weights_dir=tmp_path)
    model = registry.load_model('v0.0.5-rule-lightweight-3p')
    sim = PureBacktestSimulator(wh)  # type: ignore[arg-type]
    req = BacktestRequest(
        model_versions=[model.version],
        symbols=['NVDA'],
        initial_capital=50_000.0,
        start_date='2026-09-01',
        end_date='2026-09-10',
        execution_interval='1h',
        risk_config=PortfolioRiskConfig(),
    )
    res = sim.run(req, model)
    assert res.execution_interval == '1h'
    assert res.model_version == 'v0.0.5-rule-lightweight-3p'
    # 若成交则验证退出原因绝不是固定 TAKE_PROFIT 或 STOP_LOSS_YELLOW
    for order in res.orders:
        if order.side == 'SELL':
            assert order.exit_reason in ('TRAILING_3P_STOP', 'TRAILING_3P_EXIT', 'TIMEOUT_EXIT')
