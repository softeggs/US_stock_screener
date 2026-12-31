"""零费率纯净历史回测引擎（无未来函数 + 5m/15m 主动择时 + 1m 高频止损巡检 + 基准对比）。"""

from __future__ import annotations

import math
import sqlite3
from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from typing import Sequence
from uuid import uuid4

from .config import BENCHMARK_SYMBOLS, MACRO_REGIME_SYMBOLS, Interval, resolve_weight_path, symbol_to_sector
from .evidence import audit_causality, bars_digest, build_backtest_evidence, file_sha256
from .features import extract_features, window_return_pct
from .indicators import calc_sma, calc_yellow_line
from .models import BaseDecisionModel
from .regime import evaluate_market_regime
from .risk import OpenPositionState, PortfolioRiskManager
from .schemas import (
    BacktestMetrics,
    BacktestOrderRecord,
    BacktestRequest,
    BacktestRunResult,
    BarRecord,
    BenchmarkCurve,
    CandidateSignal,
    DecisionExplanation,
    EquityPoint,
    ModelScoreResult,
    RuleSubScores,
)
from .strategies import ExitProfile, StrategyContext, StrategyPool
from .time_alignment import CONTINUOUS_DAILY_START_TS, NY_TZ, bar_available_ts, slice_available_bars
from .warehouse import MarketWarehouse


def _date_to_ts(date_str: str, end_of_day: bool = False) -> int:
    dt = datetime.strptime(date_str, '%Y-%m-%d').replace(tzinfo=UTC)
    if end_of_day:
        dt = dt + timedelta(days=1) - timedelta(seconds=1)
    return int(dt.timestamp())


def fill_exit_levels(
    candidate: CandidateSignal, fill_price: float, max_stop_pct: float,
) -> tuple[float, float | None]:
    """用实际成交价重锚价格；风控定仓、账本和持仓必须共用一个硬止损。"""
    stop_ratio = (candidate.entry_price_ref - candidate.stop_loss_price) / max(candidate.entry_price_ref, 1e-6)
    stop = round(fill_price * (1.0 - min(max(0.008, stop_ratio), max_stop_pct)), 4)
    take = round(fill_price + candidate.take_profit_price - candidate.entry_price_ref, 4) if candidate.take_profit_price else None
    return stop, take


class PureBacktestSimulator:
    """零费率纯净沙盒历史回测器：彻底剔除券商费率干扰，纯测策略与模型能力。"""

    def __init__(self, warehouse: MarketWarehouse) -> None:
        self.warehouse = warehouse

    def run(
        self,
        request: BacktestRequest,
        model: BaseDecisionModel,
    ) -> BacktestRunResult:
        symbols = list(dict.fromkeys(s.strip().upper() for s in request.symbols if s.strip()))
        exec_iv: Interval = request.execution_interval
        start_ts = _date_to_ts(request.start_date, end_of_day=False)
        end_ts = _date_to_ts(request.end_date, end_of_day=True)
        warmup_exec_start = start_ts - 45 * 86400
        warmup_1h_start = start_ts - 180 * 86400
        warmup_1d_start = max(CONTINUOUS_DAILY_START_TS, start_ts - 360 * 86400)

        # 1. 加载多周期与大盘宏观序列
        exec_bars_map: dict[str, list[BarRecord]] = {}
        bars_15m_map: dict[str, list[BarRecord]] = {}
        bars_1h_map: dict[str, list[BarRecord]] = {}
        bars_1d_map: dict[str, list[BarRecord]] = {}
        bars_1m_map: dict[str, list[BarRecord]] = {}
        bars_1m_ts: dict[str, list[int]] = {}

        for sym in symbols:
            exec_bars_map[sym] = self.warehouse.query_bars(sym, exec_iv, start_ts=warmup_exec_start, end_ts=end_ts, rth_only=True)
            bars_15m_map[sym] = (
                exec_bars_map[sym]
                if exec_iv == '15m'
                else self.warehouse.query_bars(sym, '15m', start_ts=warmup_exec_start, end_ts=end_ts, rth_only=True)
            )
            bars_1h_map[sym] = (
                exec_bars_map[sym]
                if exec_iv == '1h'
                else self.warehouse.query_bars(sym, '1h', start_ts=warmup_1h_start, end_ts=end_ts, rth_only=True)
            )
            bars_1d_map[sym] = self.warehouse.query_bars(sym, '1d', start_ts=warmup_1d_start, end_ts=end_ts, rth_only=True)
            b1m = self.warehouse.query_bars(sym, '1m', start_ts=start_ts, end_ts=end_ts, rth_only=True)
            bars_1m_map[sym] = b1m
            bars_1m_ts[sym] = [b.time for b in b1m]

        macro_daily: dict[str, list[BarRecord]] = {}
        for idx_sym in [*BENCHMARK_SYMBOLS, *MACRO_REGIME_SYMBOLS]:
            macro_daily[idx_sym] = self.warehouse.query_bars(idx_sym, '1d', start_ts=warmup_1d_start, end_ts=end_ts, rth_only=True)

        # 建立时间轴索引（只使用回测窗口 [start_ts, end_ts] 内的执行 Bar）
        all_timeline_set: set[int] = set()
        exec_idx_by_ts: dict[str, dict[int, int]] = {}
        for sym, seq in exec_bars_map.items():
            idx_map: dict[int, int] = {}
            for i, b in enumerate(seq):
                idx_map[b.time] = i
                if start_ts <= b.time <= end_ts:
                    all_timeline_set.add(b.time)
            exec_idx_by_ts[sym] = idx_map

        timeline = sorted(all_timeline_set)
        if len(timeline) < 2:
            raise ValueError(
                f'回测区间 [{request.start_date} ~ {request.end_date}] 内可用 {exec_iv} RTH 数据不足，请先同步历史数仓或调整日期范围'
            )

        ts_15m = {sym: [bar_available_ts(b.time, '15m') for b in seq] for sym, seq in bars_15m_map.items()}
        ts_1h = {sym: [bar_available_ts(b.time, '1h') for b in seq] for sym, seq in bars_1h_map.items()}
        ts_1d = {sym: [bar_available_ts(b.time, '1d') for b in seq] for sym, seq in bars_1d_map.items()}
        macro_ts_1d = {sym: [bar_available_ts(b.time, '1d') for b in seq] for sym, seq in macro_daily.items()}

        exit_profile = ExitProfile(**model.manifest.exit_profile) if model.manifest.exit_profile else None
        max_stop_pct = exit_profile.max_stop_pct if exit_profile is not None else 0.06
        strategy_pool = StrategyPool(model.manifest.enabled_strategies or None, exit_profile=exit_profile)
        risk_mgr = PortfolioRiskManager(
            request.risk_config,
            allow_single_full_weight=request.allow_single_full_weight,
        )

        cash = float(request.initial_capital)
        peak_equity = cash
        positions: dict[str, OpenPositionState] = {}
        pending_buys: list[tuple[str, CandidateSignal, ModelScoreResult]] = []
        pending_sells: dict[str, tuple[str, DecisionExplanation]] = {}
        orders: list[BacktestOrderRecord] = []
        equity_curve: list[EquityPoint] = []
        last_prices: dict[str, float] = {}
        regime_cache_day = None
        regime_snapshot = None
        qqq_bull_ma50: bool | None = None

        step_seconds = bar_available_ts(0, exec_iv)

        for step_idx, cur_ts in enumerate(timeline):
            decision_ts = cur_ts + step_seconds
            # -------- Step A: 按当前 K 线开盘价执行上一根收盘产生的挂单（杜绝未来函数） --------
            if pending_sells:
                for sym in list(pending_sells.keys()):
                    pos = positions.get(sym)
                    bar_pos = exec_idx_by_ts[sym].get(cur_ts)
                    if pos is None or bar_pos is None:
                        continue
                    open_bar = exec_bars_map[sym][bar_pos]
                    exit_reason, exit_exp = pending_sells.pop(sym)
                    fill_price = round(open_bar.open, 4)
                    notional = round(pos.shares * fill_price, 2)
                    pnl = round((fill_price - pos.avg_cost) * pos.shares, 2)
                    pnl_pct = round((fill_price / pos.avg_cost - 1.0) * 100.0, 2) if pos.avg_cost > 0 else 0.0
                    cash += notional
                    orders.append(
                        BacktestOrderRecord(
                            order_id=f'ord-{uuid4().hex[:10]}',
                            symbol=sym,
                            sector=symbol_to_sector(sym),
                            side='SELL',
                            signal_time=timeline[step_idx - 1] if step_idx > 0 else cur_ts,
                            fill_time=open_bar.time,
                            fill_price=fill_price,
                            shares=pos.shares,
                            notional=notional,
                            fee=0.0,
                            realized_pnl=pnl,
                            realized_pnl_pct=pnl_pct,
                            exit_reason=exit_reason,
                            explanation=exit_exp,
                        )
                    )
                    del positions[sym]

            # 开盘风控先只看开盘时已可见的日线，不读取这根执行柱的收盘状态。
            cur_day = datetime.fromtimestamp(cur_ts, NY_TZ).date()
            if cur_day != regime_cache_day or regime_snapshot is None:
                regime_cache_day = cur_day
                daily_slice = {
                    sym: slice_available_bars(seq, macro_ts_1d[sym], cur_ts)
                    for sym, seq in macro_daily.items()
                }
                regime_snapshot = evaluate_market_regime(
                    daily_slice,
                    vix_block_level=request.risk_config.vix_block_level,
                    vix_spike_block_pct=request.risk_config.vix_spike_block_pct,
                    now=datetime.fromtimestamp(cur_ts, UTC),
                )
                qqq_daily = daily_slice.get('QQQ') or []
                qqq_ma50 = calc_sma([b.close for b in qqq_daily], 50)[-1] if len(qqq_daily) >= 50 else None
                qqq_bull_ma50 = (qqq_daily[-1].close >= qqq_ma50) if qqq_ma50 is not None else None

            if pending_buys:
                # 估算当前开盘瞬间权益
                est_mv = 0.0
                for psym, pos in positions.items():
                    bp = exec_idx_by_ts[psym].get(cur_ts)
                    px = exec_bars_map[psym][bp].open if bp is not None else pos.current_price
                    est_mv += pos.shares * px
                est_equity = cash + est_mv
                peak_equity = max(peak_equity, est_equity)

                for sym, candidate, score_res in pending_buys:
                    bar_pos = exec_idx_by_ts[sym].get(cur_ts)
                    if bar_pos is None:
                        continue
                    open_bar = exec_bars_map[sym][bar_pos]
                    fill_price = round(open_bar.open, 4)
                    is_trailing_3p = exit_profile is not None and exit_profile.exit_mode == 'trailing_3p'
                    if is_trailing_3p:
                        assert exit_profile is not None
                        actual_stop = round(fill_price * (1.0 - exit_profile.stop_pct), 4)
                        actual_tp = round(fill_price * (1.0 + exit_profile.target_pct), 4)
                    else:
                        actual_stop, actual_tp = fill_exit_levels(candidate, fill_price, max_stop_pct)
                    sizing = risk_mgr.size_buy_order(
                        symbol=sym,
                        entry_price=fill_price,
                        stop_loss_price=actual_stop,
                        cash=cash,
                        total_equity=est_equity,
                        peak_equity=peak_equity,
                        positions=positions,
                        regime=regime_snapshot,
                        model_weight_hint=score_res.position_weight,
                        universe_size=len(symbols),
                    )
                    if not sizing.allowed or sizing.target_shares <= 0:
                        continue
                    notional = round(sizing.target_shares * fill_price, 2)
                    cash -= notional
                    positions[sym] = OpenPositionState(
                        symbol=sym,
                        shares=sizing.target_shares,
                        avg_cost=fill_price,
                        current_price=fill_price,
                        stop_loss_price=actual_stop,
                        take_profit_price=actual_tp,
                        opened_at=open_bar.time,
                        bars_held=0,
                        max_hold_bars=candidate.max_hold_bars,
                        strategy_id=candidate.strategy_id,
                        entry_atr=candidate.atr14,
                        peak_price=fill_price if is_trailing_3p else 0.0,
                        trailing_activated=False,
                        exit_mode='trailing_3p' if is_trailing_3p else 'atr_static',
                        retain_profit_pct=exit_profile.retain_profit_pct if is_trailing_3p and exit_profile is not None else 0.70,
                        hard_stop_price=actual_stop if is_trailing_3p else 0.0,
                    )
                    exp_copy = candidate.explanation.model_copy(update={
                        'shap_top5': score_res.shap_top5,
                        'exit_plan': {
                            **candidate.explanation.exit_plan,
                            'hard_stop_price': actual_stop,
                            'take_profit_price': actual_tp,
                        },
                    })
                    orders.append(
                        BacktestOrderRecord(
                            order_id=f'ord-{uuid4().hex[:10]}',
                            symbol=sym,
                            sector=symbol_to_sector(sym),
                            side='BUY',
                            signal_time=candidate.timestamp,
                            fill_time=open_bar.time,
                            fill_price=fill_price,
                            shares=sizing.target_shares,
                            notional=notional,
                            fee=0.0,
                            win_probability=score_res.win_probability,
                            explanation=exp_copy,
                        )
                    )
                pending_buys.clear()

            # -------- Step B: 持仓期间 1m 级高精度止损/止盈巡检 & 估值更新 --------
            for sym in list(positions.keys()):
                pos = positions[sym]
                bar_pos = exec_idx_by_ts[sym].get(cur_ts)
                if bar_pos is None:
                    continue
                cur_bar = exec_bars_map[sym][bar_pos]
                pos.current_price = cur_bar.close
                last_prices[sym] = cur_bar.close
                pos.bars_held += 1

                # 优先在当前时间窗 [cur_ts, cur_ts + step_seconds) 用 1m K 线精确巡检止损
                m1_list = bars_1m_map.get(sym, [])
                m1_ts_list = bars_1m_ts.get(sym, [])
                triggered_exit: tuple[float, int, str, str] | None = None
                lo_idx = bisect_right(m1_ts_list, cur_ts - 1)
                hi_idx = bisect_right(m1_ts_list, cur_ts + step_seconds - 1)
                m1_window = m1_list[lo_idx:hi_idx]
                # 其他交易日有分钟数据，不代表这一个窗口也有覆盖。
                if pos.exit_mode == 'trailing_3p':
                    # 三参数追踪模式：先用前柱已生效离场线判触及，再更新峰值与动态追踪线（严格因果）
                    inspect_bars = m1_window if m1_window else ([cur_bar] if cur_bar.time > pos.opened_at else [])
                    for ib in inspect_bars:
                        active_line = pos.stop_loss_price
                        if ib.low <= active_line:
                            fill_p = min(ib.open, active_line)
                            ex_reason = 'TRAILING_3P_EXIT' if pos.trailing_activated else 'TRAILING_3P_STOP'
                            label_cn = '三参数追踪止盈离场' if pos.trailing_activated else '三参数初始硬止损'
                            triggered_exit = (fill_p, ib.time, ex_reason, f'{label_cn}线 {active_line:.2f}')
                            break
                        pos.peak_price = max(pos.peak_price, ib.high)
                        if pos.take_profit_price is not None and pos.peak_price >= pos.take_profit_price:
                            pos.trailing_activated = True
                            dyn_line = round(
                                pos.avg_cost + (pos.peak_price - pos.avg_cost) * pos.retain_profit_pct,
                                4,
                            )
                            pos.stop_loss_price = max(pos.hard_stop_price, pos.stop_loss_price, dyn_line)
                            if ib.close <= pos.stop_loss_price:
                                triggered_exit = (
                                    ib.close,
                                    ib.time,
                                    'TRAILING_3P_EXIT',
                                    f'三参数追踪激活后收盘 {ib.close:.2f} 回撤跌破锁盈线 {pos.stop_loss_price:.2f}',
                                )
                                break
                elif m1_window:
                    for mb in m1_window:
                        if mb.low <= pos.stop_loss_price:
                            fill_p = min(mb.open, pos.stop_loss_price)
                            triggered_exit = (fill_p, mb.time, 'STOP_LOSS_ATR', f'1m 级高频风控巡检触及硬止损 {pos.stop_loss_price:.2f}')
                            break
                        if pos.take_profit_price is not None and mb.high >= pos.take_profit_price:
                            fill_p = max(mb.open, pos.take_profit_price)
                            triggered_exit = (fill_p, mb.time, 'TAKE_PROFIT', f'1m 级高频巡检触及目标止盈 {pos.take_profit_price:.2f}')
                            break
                else:
                    # 无 1m 缓存时使用当前 Bar 保守触发（先判止损）
                    if cur_bar.low <= pos.stop_loss_price and cur_bar.time > pos.opened_at:
                        fill_p = min(cur_bar.open, pos.stop_loss_price)
                        triggered_exit = (fill_p, cur_bar.time, 'STOP_LOSS_ATR', f'盘中触及硬止损线 {pos.stop_loss_price:.2f}')
                    elif pos.take_profit_price is not None and cur_bar.high >= pos.take_profit_price and cur_bar.time > pos.opened_at:
                        fill_p = max(cur_bar.open, pos.take_profit_price)
                        triggered_exit = (fill_p, cur_bar.time, 'TAKE_PROFIT', f'盘中触及目标止盈位 {pos.take_profit_price:.2f}')

                if triggered_exit is not None:
                    fill_p, ex_ts, ex_reason, ex_msg = triggered_exit
                    fill_p = round(max(0.01, fill_p), 4)
                    notional = round(pos.shares * fill_p, 2)
                    pnl = round((fill_p - pos.avg_cost) * pos.shares, 2)
                    pnl_pct = round((fill_p / pos.avg_cost - 1.0) * 100.0, 2)
                    cash += notional
                    orders.append(
                        BacktestOrderRecord(
                            order_id=f'ord-{uuid4().hex[:10]}',
                            symbol=sym,
                            sector=symbol_to_sector(sym),
                            side='SELL',
                            signal_time=ex_ts,
                            fill_time=ex_ts,
                            fill_price=fill_p,
                            shares=pos.shares,
                            notional=notional,
                            fee=0.0,
                            realized_pnl=pnl,
                            realized_pnl_pct=pnl_pct,
                            exit_reason=ex_reason,
                            explanation=DecisionExplanation(
                                strategy_id=pos.strategy_id,
                                strategy_name='刚性止损/止盈巡检',
                                regime_check=regime_snapshot.regime_label_cn,
                                entry_conditions=[ex_msg],
                                exit_plan={'triggered_price': fill_p, 'stop_loss': pos.stop_loss_price},
                                sub_scores=RuleSubScores(trend=0, pattern=0, volume=0, macro=0, total=0),
                                summary_cn=f'{sym} {ex_msg}，以 ${fill_p:.2f} 执行虚拟平仓（盈亏 ${pnl:+.2f} / {pnl_pct:+.2f}%）。',
                            ),
                        )
                    )
                    del positions[sym]
                    continue

                # 移动止损上移与 1h 知行黄线破位 / 超时检查 -> 排入下根开盘平仓
                if pos.exit_mode != 'trailing_3p':
                    if cur_bar.close > pos.avg_cost + 1.4 * max(pos.entry_atr, pos.avg_cost * 0.008):
                        pos.stop_loss_price = max(pos.stop_loss_price, round(pos.avg_cost * 1.002, 4))

                    h_slice = slice_available_bars(bars_1h_map[sym], ts_1h[sym], decision_ts, max_len=160)
                    yellow_broken = False
                    if len(h_slice) >= 114:
                        y_val = calc_yellow_line([b.close for b in h_slice])[-1]
                        if y_val is not None and cur_bar.close < y_val:
                            yellow_broken = True

                    if yellow_broken:
                        pending_sells[sym] = (
                            'STOP_LOSS_YELLOW',
                            DecisionExplanation(
                                strategy_id=pos.strategy_id,
                                strategy_name='1h 知行黄线破位风控',
                                regime_check=regime_snapshot.regime_label_cn,
                                entry_conditions=[f'收盘价 {cur_bar.close:.2f} 跌破 1h 知行黄线防守位'],
                                exit_plan={'next_open_exit': True},
                                sub_scores=RuleSubScores(trend=0, pattern=0, volume=0, macro=0, total=0),
                                summary_cn=f'{sym} 跌破 1h 知行黄线防线，次根开盘无条件平仓保护本金。',
                            ),
                        )
                        continue
                if pos.bars_held >= pos.max_hold_bars:
                    pending_sells[sym] = (
                        'TIMEOUT_EXIT',
                        DecisionExplanation(
                            strategy_id=pos.strategy_id,
                            strategy_name='时间窗口超时离场',
                            regime_check=regime_snapshot.regime_label_cn,
                            entry_conditions=[f'持仓已达最大窗口 {pos.max_hold_bars} 根，释放资金效率'],
                            exit_plan={'next_open_exit': True},
                            sub_scores=RuleSubScores(trend=0, pattern=0, volume=0, macro=0, total=0),
                            summary_cn=f'{sym} 达到最大持仓周期 {pos.max_hold_bars} 根，次根开盘平仓。',
                        ),
                    )

            # -------- Step C: 收盘后扫描，等时刻也先完成信号、再在下一根开盘撮合 --------
            if step_idx < len(timeline) - 1 and regime_snapshot.allow_new_longs:
                smh_5d = window_return_pct(daily_slice['SMH'], 5)
                qqq_20d = window_return_pct(daily_slice['QQQ'], 20)

                candidates_this_bar: list[tuple[str, CandidateSignal, ModelScoreResult]] = []
                for sym in symbols:
                    bar_pos = exec_idx_by_ts[sym].get(cur_ts)
                    if bar_pos is None or bar_pos < 35 or sym in positions or sym in pending_sells:
                        continue
                    exec_slice = exec_bars_map[sym][max(0, bar_pos + 1 - 180) : bar_pos + 1]
                    last_prices[sym] = exec_slice[-1].close
                    s15 = slice_available_bars(bars_15m_map[sym], ts_15m[sym], decision_ts)
                    s1h = slice_available_bars(bars_1h_map[sym], ts_1h[sym], decision_ts)
                    # 个股与宏观日线均以开柱时刻为准；末根柱也不会混入当日收盘。
                    s1d = slice_available_bars(bars_1d_map[sym], ts_1d[sym], cur_ts)
                    ctx = StrategyContext(
                        symbol=sym,
                        execution_interval=exec_iv,
                        exec_bars=exec_slice,
                        bars_15m=s15,
                        bars_1h=s1h,
                        bars_1d=s1d,
                        regime=regime_snapshot,
                        smh_5d_return_pct=smh_5d,
                        stock_5d_return_pct=window_return_pct(s1d, 5),
                        qqq_bull_ma50=qqq_bull_ma50,
                    )
                    best = strategy_pool.best_signal(ctx)
                    if best is None:
                        continue
                    feat = extract_features(
                        ctx, rule_score_total=best.explanation.sub_scores.total,
                        strategy_id=best.strategy_id, qqq_20d_return_pct=qqq_20d,
                    )
                    score_res = model.score_candidate(feat, best)
                    if score_res.approved:
                        candidates_this_bar.append((sym, best, score_res))

                # 多个标的同根触发时按预测胜率 * 白盒总分降序排队
                candidates_this_bar.sort(
                    key=lambda item: item[2].win_probability * 100.0 + item[1].explanation.sub_scores.total,
                    reverse=True,
                )
                pending_buys.extend(candidates_this_bar)

            # -------- Step D: 更新净值与回撤曲线 --------
            for sym in symbols:
                bp = exec_idx_by_ts[sym].get(cur_ts)
                if bp is not None:
                    px = exec_bars_map[sym][bp].close
                    last_prices[sym] = px
                    if sym in positions:
                        positions[sym].current_price = px

            mv = sum(pos.shares * last_prices.get(sym, pos.current_price) for sym, pos in positions.items())
            equity = round(cash + mv, 2)
            peak_equity = max(peak_equity, equity)
            dd_pct = ((peak_equity - equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0
            ret_pct = ((equity / request.initial_capital - 1.0) * 100.0) if request.initial_capital > 0 else 0.0
            equity_curve.append(
                EquityPoint(
                    time=cur_ts,
                    equity=equity,
                    return_pct=round(ret_pct, 2),
                    drawdown_pct=round(dd_pct, 2),
                    cash=round(cash, 2),
                    position_count=len(positions),
                )
            )

        metrics = self._compute_metrics(request.initial_capital, equity_curve, orders, exec_iv)
        benchmarks = self._build_benchmarks(
            symbols=symbols,
            timeline=timeline,
            initial_capital=request.initial_capital,
            start_ts=start_ts,
            end_ts=end_ts,
            exec_iv=exec_iv,
            exec_bars_map=exec_bars_map,
        )
        run_id = f'run-{uuid4().hex[:12]}'
        weight_path = (
            resolve_weight_path(model.version, model.manifest.weight_filename)
            if model.manifest.weight_filename
            else None
        )
        w_sha = file_sha256(weight_path) or f'rule:{model.version}'

        # 对首个有效标的做轻量因果抽检（验证基础切片/指标函数无未来依赖）。
        probe_sym = next((s for s in symbols if len(exec_bars_map.get(s, ())) >= 35), None)
        if probe_sym is not None:
            def _probe_eval(seq: Sequence[BarRecord], cutoff_ts: int) -> dict[str, float | int | None]:
                sub = [b for b in seq if b.time <= cutoff_ts]
                if not sub:
                    return {'count': 0, 'last_close': None}
                tail = sub[-20:]
                return {
                    'count': len(sub),
                    'last_close': tail[-1].close,
                    'sma20': sum(b.close for b in tail) / len(tail),
                }
            causality = audit_causality(exec_bars_map[probe_sym], _probe_eval, max_samples=3, min_warmup=30)
        else:
            causality = {'status': 'insufficient_data', 'checked_points': 0, 'message': '可用执行柱不足，跳过前视抽检。', 'mismatches': []}

        fit_end = model.manifest.val_end_date or model.manifest.train_end_date
        ho_start = model.manifest.holdout_start_date
        window_note: str | None = None
        if fit_end and request.start_date <= fit_end:
            window_note = '起始日期未晚于训练或校准截止日，不可视为纯历史留出。'
        elif ho_start and request.start_date < ho_start:
            window_note = '回测区间包含隔离段，并非纯历史留出。'

        evidence = build_backtest_evidence(
            run_id=run_id,
            model_version=model.version,
            weights_sha256=w_sha,
            symbols=symbols,
            start_date=request.start_date,
            end_date=request.end_date,
            execution_interval=exec_iv,
            params={'initial_capital': request.initial_capital, 'risk_config': request.risk_config.model_dump()},
            data_digest=bars_digest(exec_bars_map),
            causality=causality,
            window_note=window_note,
        )

        return BacktestRunResult(
            run_id=run_id,
            model_version=model.version,
            model_name=model.manifest.name,
            symbols=symbols,
            initial_capital=request.initial_capital,
            start_date=request.start_date,
            end_date=request.end_date,
            execution_interval=exec_iv,
            pure_zero_fee=True,
            metrics=metrics,
            equity_curve=equity_curve,
            benchmarks=benchmarks,
            orders=orders,
            evidence=evidence,
            created_at=datetime.now(UTC),
        )

    @staticmethod
    def _compute_metrics(
        initial_capital: float,
        equity_curve: Sequence[EquityPoint],
        orders: Sequence[BacktestOrderRecord],
        exec_iv: Interval,
    ) -> BacktestMetrics:
        if not equity_curve:
            return BacktestMetrics(
                total_return_pct=0.0,
                annualized_return_pct=0.0,
                sharpe_ratio=0.0,
                max_drawdown_pct=0.0,
                win_rate_pct=0.0,
                profit_factor=0.0,
                trade_count=0,
                closed_trade_count=0,
                final_equity=initial_capital,
            )

        final_eq = equity_curve[-1].equity
        total_ret = (final_eq / initial_capital - 1.0) * 100.0
        max_dd = max(pt.drawdown_pct for pt in equity_curve)
        span_days = max(1.0, (equity_curve[-1].time - equity_curve[0].time) / 86400.0)
        years = max(span_days / 365.25, 1.0 / 252.0)
        ann_ret = ((final_eq / initial_capital) ** (1.0 / years) - 1.0) * 100.0 if final_eq > 0 else -100.0

        # 按日末权益重采样计算日夏普率
        daily_last: dict[str, float] = {}
        for pt in equity_curve:
            day = datetime.fromtimestamp(pt.time, UTC).strftime('%Y-%m-%d')
            daily_last[day] = pt.equity
        daily_vals = list(daily_last.values())
        sharpe = 0.0
        if len(daily_vals) >= 3:
            rets = [(daily_vals[i] / daily_vals[i - 1] - 1.0) for i in range(1, len(daily_vals)) if daily_vals[i - 1] > 0]
            if len(rets) >= 2:
                mean_r = sum(rets) / len(rets)
                var_r = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
                std_r = math.sqrt(var_r)
                if std_r > 1e-9:
                    sharpe = (mean_r / std_r) * math.sqrt(252.0)

        sells = [o for o in orders if o.side == 'SELL' and o.realized_pnl is not None]
        wins = [o.realized_pnl for o in sells if (o.realized_pnl or 0.0) > 0]
        losses = [abs(o.realized_pnl or 0.0) for o in sells if (o.realized_pnl or 0.0) < 0]
        win_rate = (len(wins) / len(sells) * 100.0) if sells else 0.0
        gross_win = sum(wins)
        gross_loss = sum(losses)
        profit_factor = (gross_win / gross_loss) if gross_loss > 1e-9 else (99.0 if gross_win > 0 else 0.0)

        return BacktestMetrics(
            total_return_pct=round(total_ret, 2),
            annualized_return_pct=round(ann_ret, 2),
            sharpe_ratio=round(sharpe, 2),
            max_drawdown_pct=round(max_dd, 2),
            win_rate_pct=round(win_rate, 2),
            profit_factor=round(profit_factor, 2),
            trade_count=len(orders),
            closed_trade_count=len(sells),
            final_equity=round(final_eq, 2),
            commission_total=0.0,
        )

    def _build_benchmarks(
        self,
        *,
        symbols: Sequence[str],
        timeline: Sequence[int],
        initial_capital: float,
        start_ts: int,
        end_ts: int,
        exec_iv: Interval,
        exec_bars_map: dict[str, list[BarRecord]],
    ) -> list[BenchmarkCurve]:
        targets = ['SPY', 'QQQ', 'SMH']
        if len(symbols) == 1 and symbols[0] not in targets:
            targets.append(symbols[0])

        curves: list[BenchmarkCurve] = []
        # 抽样控制点数（避免前端大图渲染卡顿，最多保留约 800 个对齐点）
        stride = max(1, len(timeline) // 800)
        sampled_ts = timeline[::stride]
        if timeline[-1] not in sampled_ts:
            sampled_ts = [*sampled_ts, timeline[-1]]

        for sym in targets:
            bars = exec_bars_map.get(sym)
            if bars is None:
                bars = self.warehouse.query_bars(sym, exec_iv, start_ts=start_ts, end_ts=end_ts, rth_only=True)
            if not bars:
                # 若无高频基准，用日线填充
                bars = self.warehouse.query_bars(sym, '1d', start_ts=start_ts - 5 * 86400, end_ts=end_ts, rth_only=True)
            if not bars:
                continue
            b_ts = [b.time for b in bars]
            first_idx = bisect_right(b_ts, timeline[0] - 1)
            base_bar = bars[min(first_idx, len(bars) - 1)]
            base_price = base_bar.close
            if base_price <= 0:
                continue
            pts: list[dict[str, float | int]] = []
            for t in sampled_ts:
                pos = bisect_right(b_ts, t) - 1
                px = bars[max(0, pos)].close
                eq = round(initial_capital * (px / base_price), 2)
                pts.append({'time': t, 'equity': eq, 'return_pct': round((px / base_price - 1.0) * 100.0, 2)})
            curves.append(
                BenchmarkCurve(
                    symbol=sym,
                    points=pts,
                    total_return_pct=float(pts[-1]['return_pct']) if pts else 0.0,
                )
            )
        return curves
