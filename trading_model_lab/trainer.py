"""按点时可用性构建三栏标签、滚动训练并独立选择阈值。"""

from __future__ import annotations

import subprocess
from collections import Counter
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal, Sequence

import lightgbm as lgb
import numpy as np
from numpy.typing import NDArray
from sklearn.metrics import accuracy_score, roc_auc_score

from .config import BENCHMARK_SYMBOLS, CORE_SYNC_SYMBOLS, MACRO_REGIME_SYMBOLS, Interval, get_weights_dir
from .features import FEATURE_NAME_CN, FEATURE_NAMES, extract_features, window_return_pct
from .indicators import calc_atr, calc_sma
from .regime import evaluate_market_regime
from .registry import ModelRegistry
from .schemas import BarRecord, CandidateSignal, MarketRegimeSnapshot, ModelManifest
from .simulator import fill_exit_levels
from .strategies import (
    ALL_STRATEGY_IDS,
    LIGHTWEIGHT_STRATEGY_IDS,
    REGISTERED_STRATEGY_IDS,
    ExitProfile,
    StrategyContext,
    StrategyPool,
    _higher_tf_trend_state,
    is_daily_bull_trend,
)
from .time_alignment import CONTINUOUS_DAILY_START_TS, NY_TZ, bar_available_ts, slice_available_bars
from .warehouse import MarketWarehouse


def _git_head_short() -> str:
    try:
        return subprocess.check_output(
            ['git', 'rev-parse', '--short', 'HEAD'],
            cwd=Path(__file__).resolve().parent.parent,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return 'unknown'


def _day_start(day: date) -> int:
    return int(datetime.combine(day, time.min, tzinfo=NY_TZ).timestamp())


def _day_end(day: date) -> int:
    return _day_start(day + timedelta(days=1)) - 1


def _triple_barrier_label(
    bars: Sequence[BarRecord],
    signal_idx: int,
    *,
    atr_now: float,
    tp_mult: float = 2.0,
    sl_mult: float = 1.5,
    max_hold_bars: int = 24,
    interval: Interval = '15m',
    candidate: CandidateSignal | None = None,
    exit_profile: ExitProfile | None = None,
) -> tuple[int, float, int] | None:
    """从下一柱开盘开始计算静态三栏标签，并记录结果真正可知的时点。"""
    end_idx = signal_idx + (exit_profile.max_hold_bars if exit_profile else max_hold_bars)
    if end_idx <= signal_idx or end_idx >= len(bars):
        return None
    entry = bars[signal_idx + 1].open
    if entry <= 0:
        return None
    if exit_profile is not None and exit_profile.exit_mode == 'trailing_3p':
        # 三参数追踪标签：与模拟器保持一致的因果追踪离场口径
        hard_stop = round(entry * (1.0 - exit_profile.stop_pct), 4)
        target_act = round(entry * (1.0 + exit_profile.target_pct), 4)
        stop_line = hard_stop
        peak_price = entry
        for k in range(signal_idx + 1, end_idx + 1):
            bar = bars[k]
            if bar.low <= stop_line:
                fill_p = min(bar.open, stop_line)
                ret = fill_p / entry - 1.0
                return int(ret > 0.002), ret, bar_available_ts(bar.time, interval)
            peak_price = max(peak_price, bar.high)
            if peak_price >= target_act:
                dyn_line = round(entry + (peak_price - entry) * exit_profile.retain_profit_pct, 4)
                stop_line = max(hard_stop, stop_line, dyn_line)
                if bar.close <= stop_line:
                    ret = bar.close / entry - 1.0
                    return int(ret > 0.002), ret, bar_available_ts(bar.time, interval)
        last = bars[end_idx]
        ret = last.close / entry - 1.0
        return int(ret > 0.002), ret, bar_available_ts(last.time, interval)

    if exit_profile is not None and candidate is not None:
        # 策略候选已根据 15m/1h 波动率设定止损；用回测同一重锚函数避免口径偏移。
        stop, take = fill_exit_levels(candidate, entry, exit_profile.max_stop_pct)
    else:
        atr = max(atr_now, entry * 0.006)
        stop, take = entry - sl_mult * atr, entry + tp_mult * atr
    for k in range(signal_idx + 1, end_idx + 1):
        bar = bars[k]
        if bar.low <= stop:
            return 0, min(bar.open, stop) / entry - 1.0, bar_available_ts(bar.time, interval)
        if take is not None and bar.high >= take:
            return 1, max(bar.open, take) / entry - 1.0, bar_available_ts(bar.time, interval)
    last = bars[end_idx]
    ret = last.close / entry - 1.0
    return int(ret > 0.002), ret, bar_available_ts(last.time, interval)


def build_training_samples(
    warehouse: MarketWarehouse,
    symbols: Sequence[str],
    *,
    execution_interval: Interval = '15m',
    tp_mult: float = 2.0,
    sl_mult: float = 1.5,
    max_hold_bars: int = 24,
    min_rule_score_sample: float = 35.0,
    enabled_strategies: Sequence[str] | None = None,
    exit_profile: ExitProfile | None = None,
    pure_signals_only: bool = True,
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[dict[str, Any]]:
    """按点时口径取特征；日期模式不读取验证截止日之后的柱。"""
    first = _day_start(date.fromisoformat(start_date)) if start_date else None
    last = _day_end(date.fromisoformat(end_date)) if end_date else None
    macro_daily = {
        sym: warehouse.query_bars(sym, '1d', start_ts=CONTINUOUS_DAILY_START_TS, end_ts=last, rth_only=True)
        for sym in [*BENCHMARK_SYMBOLS, *MACRO_REGIME_SYMBOLS]
    }
    macro_ts = {sym: [bar_available_ts(b.time, '1d') for b in seq] for sym, seq in macro_daily.items()}
    macro_cache: dict[date, tuple[MarketRegimeSnapshot, float | None, float | None, bool | None]] = {}
    pool = StrategyPool(enabled_strategies, exit_profile=exit_profile)
    only_lightweight = bool(pool.enabled_ids) and pool.enabled_ids <= set(LIGHTWEIGHT_STRATEGY_IDS)
    samples: list[dict[str, Any]] = []
    horizon = exit_profile.max_hold_bars if exit_profile else max_hold_bars

    for sym in symbols:
        if sym in macro_daily:
            continue
        exec_bars = warehouse.query_bars(sym, execution_interval, end_ts=last, rth_only=True)
        bars_15m = exec_bars if execution_interval == '15m' else warehouse.query_bars(sym, '15m', end_ts=last, rth_only=True)
        bars_1h = exec_bars if execution_interval == '1h' else warehouse.query_bars(sym, '1h', end_ts=last, rth_only=True)
        bars_1d = warehouse.query_bars(sym, '1d', start_ts=CONTINUOUS_DAILY_START_TS, end_ts=last, rth_only=True)
        if len(exec_bars) < 60 or len(bars_1d) < 30 or len(bars_1h) < 30:
            continue
        ts_15m = [bar_available_ts(b.time, '15m') for b in bars_15m]
        ts_1h = [bar_available_ts(b.time, '1h') for b in bars_1h]
        ts_1d = [bar_available_ts(b.time, '1d') for b in bars_1d]
        atr_seq = calc_atr(exec_bars, 14) if exit_profile is None else None
        previous_day: date | None = None
        htf_key: tuple[date, int] | None = None
        htf_state: tuple[bool, str, float | None] | None = None
        day_allowed = False
        for i in range(40, len(exec_bars) - horizon):
            bar = exec_bars[i]
            if first is not None and bar.time < first:
                continue
            decision_ts = bar_available_ts(bar.time, execution_interval)
            day = datetime.fromtimestamp(bar.time, NY_TZ).date()
            if day != previous_day:
                previous_day = day
                if day not in macro_cache:
                    daily_macro = {m: slice_available_bars(seq, macro_ts[m], bar.time) for m, seq in macro_daily.items()}
                    qqq_daily = daily_macro.get('QQQ') or []
                    qqq_ma50 = calc_sma([b.close for b in qqq_daily], 50)[-1] if len(qqq_daily) >= 50 else None
                    qqq_bull = (qqq_daily[-1].close >= qqq_ma50) if qqq_ma50 is not None else None
                    macro_cache[day] = (
                        evaluate_market_regime(daily_macro, now=datetime.fromtimestamp(bar.time, UTC)),
                        window_return_pct(daily_macro['SMH'], 5),
                        window_return_pct(daily_macro['QQQ'], 20),
                        qqq_bull,
                    )
                regime, smh_5d, qqq_20d, qqq_bull_ma50 = macro_cache[day]
                # 所有旧规则都要求同一个日线趋势；轻量策略在各自函数内完成门控，不提前拦截。
                daily = slice_available_bars(bars_1d, ts_1d, bar.time)
                stock_5d = window_return_pct(daily, 5)
                day_allowed = regime.allow_new_longs and len(daily) >= (12 if only_lightweight else 30) and (
                    only_lightweight or not pure_signals_only or is_daily_bull_trend(daily)
                )
            if not day_allowed:
                continue
            hourly = slice_available_bars(bars_1h, ts_1h, decision_ts)
            if len(hourly) < 30:
                continue
            if only_lightweight:
                htf_state = None
            else:
                key = (day, hourly[-1].time)
                if key != htf_key or htf_state is None:
                    # 只要可见的日线和 1h 窗口没变，五种策略的共同判定就一致。
                    htf_key = key
                    htf_state = _higher_tf_trend_state(daily, hourly)
                if pure_signals_only and not htf_state[0]:
                    continue
            ctx = StrategyContext(
                symbol=sym,
                execution_interval=execution_interval,
                exec_bars=exec_bars[max(0, i + 1 - 180):i + 1],
                bars_15m=slice_available_bars(bars_15m, ts_15m, decision_ts),
                bars_1h=hourly,
                bars_1d=daily,
                regime=regime,
                smh_5d_return_pct=smh_5d,
                stock_5d_return_pct=stock_5d,
                htf_state=htf_state,
                qqq_bull_ma50=qqq_bull_ma50,
            )
            best = pool.best_signal(ctx)
            if best is None and (pure_signals_only or i % 6 != 0 or min_rule_score_sample > 42.0):
                continue
            strategy_id = best.strategy_id if best is not None else ''
            rule_score = best.explanation.sub_scores.total if best is not None else 42.0
            atr = (atr_seq[i] if atr_seq is not None else None) or bar.close * 0.012
            label_result = _triple_barrier_label(
                exec_bars, i, atr_now=atr, tp_mult=tp_mult, sl_mult=sl_mult, max_hold_bars=horizon,
                interval=execution_interval, candidate=best, exit_profile=exit_profile,
            )
            if label_result is None:
                continue
            label, ret, label_end = label_result
            samples.append({
                'symbol': sym, 'timestamp': decision_ts, 'label_end_ts': label_end,
                'strategy_id': strategy_id, 'is_strategy_hit': best is not None, 'label': label, 'fwd_ret': ret,
                'features': extract_features(ctx, rule_score_total=rule_score, strategy_id=strategy_id, qqq_20d_return_pct=qqq_20d),
            })
    samples.sort(key=lambda s: s['timestamp'])
    return samples


def _calendar_split_indices(
    samples: Sequence[dict[str, Any]],
    *, train_start: str, train_end: str, val_start: str, val_end: str, holdout_start: str,
) -> tuple[list[int], list[int]]:
    tr_start, tr_end, va_start, va_end, ho_start = map(date.fromisoformat, (train_start, train_end, val_start, val_end, holdout_start))
    if not tr_start <= tr_end < va_start <= va_end < ho_start:
        raise ValueError('日期边界必须依次为训练期、验证期和留出期，且不得重叠')
    tr_lo, tr_hi = _day_start(tr_start), _day_end(tr_end)
    va_lo, va_hi = _day_start(va_start), _day_end(va_end)
    tr, va = [], []
    for i, sample in enumerate(samples):
        ts, label_end = sample['timestamp'], sample['label_end_ts']
        if tr_lo <= ts <= label_end <= tr_hi:
            tr.append(i)
        elif va_lo <= ts <= label_end <= va_hi:
            va.append(i)
    return tr, va


def _choose_threshold(
    scores: NDArray[np.float64], fwd_returns: NDArray[np.float64],
    *, payoff_ratio: float, min_coverage: float = 0.25, max_coverage: float = 0.45,
) -> dict[str, float] | None:
    best = None
    if not scores.size:
        return None
    order = np.argsort(-scores, kind='stable')
    ranked = scores[order]
    cum_ret = np.cumsum(fwd_returns[order])
    cum_score = np.cumsum(ranked)
    # 分数相同必须全收或全拒，否则线上阈值无法复现验证覆盖率。
    endpoints = np.flatnonzero(np.r_[ranked[:-1] != ranked[1:], True])
    for idx in endpoints:
        count = int(idx) + 1
        coverage = count / len(ranked)
        if coverage > max_coverage:
            break
        if coverage < min_coverage:
            continue
        mean_score = float(cum_score[idx] / count)
        ev = mean_score * payoff_ratio - (1 - mean_score)
        mean_ret = float(cum_ret[idx] / count * 100)
        if ev > 0 and mean_ret > 0 and (best is None or mean_ret > best['realized_mean_return_pct']):
            best = {
                'threshold': float(ranked[idx]), 'coverage': coverage,
                'theoretical_ev_in_r': ev, 'realized_mean_return_pct': mean_ret,
                'mean_score': mean_score,
            }
    return best


def _walk_forward_indices(
    samples: Sequence[dict[str, Any]], trade_days: Sequence[date],
) -> list[tuple[list[int], list[int], dict[str, Any]]]:
    """以 SPY 实际交易日切折，避免同一市场时点被拆进两组。"""
    folds = []
    days = sorted(set(trade_days))
    cuts = [int(len(days) * fraction) for fraction in (0.5, 0.625, 0.75, 0.875)] + [len(days)]
    for begin, end in zip(cuts, cuts[1:]):
        if begin < 6 or end <= begin:
            continue
        cutoff, val_start, val_end = days[begin - 6], days[begin], days[end - 1]
        tr_hi, va_lo, va_hi = _day_end(cutoff), _day_start(val_start), _day_end(val_end)
        tr = [i for i, s in enumerate(samples) if s['timestamp'] <= s['label_end_ts'] <= tr_hi]
        va = [i for i, s in enumerate(samples) if va_lo <= s['timestamp'] <= s['label_end_ts'] <= va_hi]
        folds.append((tr, va, {
            'train_end': str(cutoff), 'val_start': str(val_start), 'val_end': str(val_end),
            'embargo_sessions': 5, 'train_samples': len(tr), 'val_samples': len(va),
        }))
    return folds


def train_lightgbm_meta_model(
    warehouse: MarketWarehouse,
    *,
    version: str = 'v0.2.0-lgbm-tech-oos',
    name: str = 'LightGBM 科技股元标签决策模型',
    description: str = '按点时可用性构建交易特征，通过独立校准期筛选先验策略信号。',
    symbols: Sequence[str] | None = None,
    execution_interval: Literal['5m', '15m', '1h'] = '15m',
    prob_threshold: float = 0.52,
    registry: ModelRegistry | None = None,
    weights_dir: Path | None = None,
    lgb_params: dict[str, Any] | None = None,
    split_mode: Literal['calendar', 'ratio'] = 'calendar',
    train_start: str = '2022-01-03',
    train_end: str = '2025-09-30',
    val_start: str = '2025-10-08',
    val_end: str = '2026-03-31',
    holdout_start: str = '2026-04-08',
    enabled_strategies: Sequence[str] | None = None,
    exit_profile: ExitProfile | None = None,
    pure_signals_only: bool = True,
) -> ModelManifest:
    """仅在 Train 内确定树数，随后使用独立 Val 计算 AUC 和准入阈值。"""
    if split_mode not in ('calendar', 'ratio'):
        raise ValueError(f'不支持的数据切分模式：{split_mode}')
    calendar = split_mode == 'calendar'
    boundaries = dict(train_start=train_start, train_end=train_end, val_start=val_start, val_end=val_end, holdout_start=holdout_start)
    if calendar:
        _calendar_split_indices([], **boundaries)
    strategy_ids = list(dict.fromkeys(enabled_strategies or ALL_STRATEGY_IDS))
    if unknown := set(strategy_ids) - set(REGISTERED_STRATEGY_IDS):
        raise ValueError(f'未知策略：{", ".join(sorted(unknown))}')
    target_symbols = list(dict.fromkeys(s.strip().upper() for s in (symbols or CORE_SYNC_SYMBOLS)))
    target_symbols = [s for s in target_symbols if s and s not in BENCHMARK_SYMBOLS and s not in MACRO_REGIME_SYMBOLS]
    w_root = (weights_dir or (registry.weights_dir if registry else get_weights_dir())) / version
    reg = registry or ModelRegistry(weights_dir=weights_dir)
    if w_root.exists() or reg.get_manifest(version) is not None:
        raise FileExistsError(f'版本 {version} 已存在，不覆盖模型归档，请指定新版本')
    samples = build_training_samples(
        warehouse, target_symbols, execution_interval=execution_interval,
        enabled_strategies=strategy_ids, exit_profile=exit_profile, pure_signals_only=pure_signals_only,
        start_date=train_start if calendar else None, end_date=val_end if calendar else None,
    )
    if calendar:
        tr, va = _calendar_split_indices(samples, **boundaries)
        if len(tr) < 60 or len(va) < 20:
            raise ValueError(f'日期切分后样本不足（训练集 {len(tr)} 条，验证集 {len(va)} 条）')
    else:
        if len(samples) < 60:
            raise ValueError(f'可用训练样本不足（{len(samples)} 条，至少需要 60 条）')
        pivot = int(len(samples) * 0.8)
        tr, va = list(range(pivot)), list(range(pivot, len(samples)))
    train_samples = [samples[i] for i in tr]
    val_samples = [samples[i] for i in va]

    def arrays(rows: Sequence[dict[str, Any]]) -> tuple[NDArray[np.float64], NDArray[np.int32]]:
        return (
            np.array([[s['features'][f] for f in FEATURE_NAMES] for s in rows], dtype=np.float64),
            np.array([s['label'] for s in rows], dtype=np.int32),
        )

    x_tr, y_tr = arrays(train_samples)
    x_va, y_va = arrays(val_samples)
    if np.unique(y_tr).size < 2 or (calendar and np.unique(y_va).size < 2):
        raise ValueError('训练集或独立验证集只含单一标签，无法可靠训练或验证 AUC')
    params = {
        'objective': 'binary', 'metric': 'auc', 'boosting_type': 'gbdt', 'learning_rate': 0.04,
        'num_leaves': 15, 'max_depth': 4, 'min_child_samples': max(10, min(30, len(tr) // 20)),
        'subsample': 0.85, 'colsample_bytree': 0.85, 'reg_alpha': 0.5, 'reg_lambda': 1.0,
        'verbose': -1, 'seed': 42, 'num_threads': 2, **(lgb_params or {}),
    }
    if calendar:
        first_day, last_day = date.fromisoformat(train_start), date.fromisoformat(train_end)
        spy = warehouse.query_bars(
            'SPY', '1d', start_ts=_day_start(first_day - timedelta(days=1)),
            end_ts=_day_end(last_day + timedelta(days=1)), rth_only=True,
        )
        trading_days = [
            day for b in spy
            if first_day <= (day := datetime.fromtimestamp(bar_available_ts(b.time, '1d'), NY_TZ).date()) <= last_day
        ]
        folds = _walk_forward_indices(train_samples, trading_days)
    else:
        points = [int(len(tr) * fraction) for fraction in (0.50, 0.66, 0.82)] + [len(tr)]
        folds = [(list(range(a)), list(range(a, b)), {'mode': 'synthetic_ratio'}) for a, b in zip(points, points[1:])]
    fold_stats: list[dict[str, Any]] = []
    iterations: list[int] = []
    fold_aucs: list[float] = []
    pooled_scores: list[float] = []
    pooled_y: list[int] = []
    for ti, vi, stats in folds:
        fold_stats.append(stats)
        if len(ti) < 30 or len(vi) < 10 or np.unique(y_tr[ti]).size < 2 or np.unique(y_tr[vi]).size < 2:
            stats['status'] = 'insufficient_two_class_samples'
            continue
        train_set = lgb.Dataset(x_tr[ti], label=y_tr[ti], feature_name=FEATURE_NAMES)
        early_stop_set = lgb.Dataset(x_tr[vi], label=y_tr[vi], reference=train_set)
        booster = lgb.train(params, train_set, num_boost_round=160, valid_sets=[early_stop_set], callbacks=[lgb.early_stopping(25, verbose=False)])
        pred = booster.predict(x_tr[vi], num_threads=2)
        auc = float(roc_auc_score(y_tr[vi], pred))
        iterations.append(booster.best_iteration)
        fold_aucs.append(auc)
        pooled_scores.extend(pred.tolist())
        pooled_y.extend(y_tr[vi].tolist())
        stats.update(auc=round(auc, 4), best_iteration=booster.best_iteration)
    if calendar and len(iterations) != 4:
        raise ValueError(f'按实际交易日切分后仅 {len(iterations)}/4 折满足双类别样本要求')
    best_iteration = max(1, int(round(float(np.median(iterations))))) if iterations else 25
    model = lgb.train(params, lgb.Dataset(x_tr, label=y_tr, feature_name=FEATURE_NAMES), num_boost_round=best_iteration)
    scores = model.predict(x_va, num_threads=2)
    val_auc = float(roc_auc_score(y_va, scores)) if np.unique(y_va).size >= 2 else None
    if exit_profile is not None and exit_profile.exit_mode == 'trailing_3p':
        tp_mult, sl_mult = exit_profile.target_pct, exit_profile.stop_pct
    elif exit_profile is not None:
        tp_mult, sl_mult = exit_profile.tp_atr_mult, exit_profile.sl_atr_mult
    else:
        tp_mult, sl_mult = 2.0, 1.5
    realized = np.array([s['fwd_ret'] for s in val_samples], dtype=np.float64)
    calibration = _choose_threshold(scores, realized, payoff_ratio=tp_mult / sl_mult) if calendar else None
    threshold = calibration['threshold'] if calibration is not None else prob_threshold
    selected = scores >= threshold
    pooled_auc = float(roc_auc_score(pooled_y, pooled_scores)) if len(set(pooled_y)) >= 2 else None
    gains = model.feature_importance(importance_type='gain')
    importance = sorted(zip(FEATURE_NAMES, gains), key=lambda item: item[1], reverse=True)
    days_used = [datetime.fromtimestamp(train_samples[i]['timestamp'], NY_TZ).date() for i in (0, -1)]
    manifest = ModelManifest(
        version=version, name=name, model_type='lightgbm_meta', description=description,
        execution_interval=execution_interval, symbols=target_symbols, feature_names=list(FEATURE_NAMES),
        enabled_strategies=strategy_ids, prob_threshold=threshold, external_signal_weight=0.0,
        train_window=f'{days_used[0]} ~ {days_used[1]} ({len(tr)} 样本)', git_commit=_git_head_short(),
        train_end_date=train_end if calendar else '', val_end_date=val_end if calendar else '',
        holdout_start_date=holdout_start if calendar else '', calibrated_threshold=calibration['threshold'] if calibration else None,
        exit_profile=exit_profile.to_manifest_dict() if exit_profile else {}, weight_filename='model.txt',
        params={
            **params, 'split_mode': split_mode, 'calendar': boundaries if calendar else {},
            'pure_signals_only': pure_signals_only, 'tp_atr_mult': tp_mult, 'sl_atr_mult': sl_mult,
            'max_hold_bars': exit_profile.max_hold_bars if exit_profile else 24, 'best_iteration': best_iteration,
            'prob_threshold': threshold, 'fallback_prob_threshold': prob_threshold,
            'label': 'T+1 开盘静态三栏；同柱先止损；到期按当柱收盘收益 >0.2% 标正，不含黄线与移动止损',
        },
        eval_summary={
            'sample_count': len(tr) + len(va), 'train_sample_count': len(tr), 'val_sample_count': len(va),
            'excluded_sample_count': len(samples) - len(tr) - len(va),
            'strategy_hit_count': sum(s['is_strategy_hit'] for s in train_samples + val_samples),
            'positive_label_rate': round(float(y_tr.mean()), 4), 'val_positive_label_rate': round(float(y_va.mean()), 4),
            'train_strategy_counts': dict(Counter(s['strategy_id'] or 'background' for s in train_samples)),
            'val_strategy_counts': dict(Counter(s['strategy_id'] or 'background' for s in val_samples)),
            'train_symbol_counts': dict(Counter(s['symbol'] for s in train_samples)),
            'val_symbol_counts': dict(Counter(s['symbol'] for s in val_samples)),
            'train_year_counts': dict(Counter(str(datetime.fromtimestamp(s['timestamp'], NY_TZ).year) for s in train_samples)),
            'fold_aucs': [round(a, 4) for a in fold_aucs], 'folds': fold_stats,
            'walk_forward_oos_auc': round(pooled_auc, 4) if pooled_auc is not None else None,
            'walk_forward_mean_fold_auc': round(float(np.mean(fold_aucs)), 4) if fold_aucs else None,
            'walk_forward_oos_accuracy': round(float(accuracy_score(pooled_y, np.array(pooled_scores) >= prob_threshold)), 4) if pooled_y else None,
            'val_auc': round(val_auc, 4) if val_auc is not None else None,
            'threshold_calibration_status': 'selected' if calibration else ('no_positive_ev_threshold' if calendar else 'synthetic_ratio'),
            'threshold_calibration': calibration,
            'val_coverage_at_threshold': round(float(selected.mean()), 4),
            'val_selected_mean_return_pct': round(float(realized[selected].mean() * 100), 6) if selected.any() else None,
            'top10_feature_importance': [{'feature': f, 'feature_cn': FEATURE_NAME_CN[f], 'gain': round(float(g), 2)} for f, g in importance[:10]],
        },
        created_at=datetime.now(UTC),
    )
    w_root.mkdir(parents=True, exist_ok=False)
    model.save_model(str(w_root / 'model.txt'))
    reg.save_manifest_bundle(manifest)
    return manifest
