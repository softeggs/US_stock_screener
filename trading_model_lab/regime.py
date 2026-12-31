"""三层大盘与宏观温度评估引擎（宽基 SPY/QQQ/IWM + 行业 SMH/SOXX/XLK + 宏观 ^VIX/^TNX/UUP）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Mapping, Sequence

from .indicators import calc_double_ema, calc_yellow_line
from .schemas import BarRecord, IndexQuoteTrend, MarketRegimeSnapshot

INDEX_METADATA: dict[str, tuple[str, str]] = {
    'SPY': ('标普500', 'broad'),
    'QQQ': ('纳指100', 'broad'),
    'IWM': ('罗素2000', 'broad'),
    'SMH': ('半导体ETF', 'sector'),
    'SOXX': ('费城半导体', 'sector'),
    'XLK': ('科技板块', 'sector'),
    '^VIX': ('恐慌指数 VIX', 'macro'),
    '^TNX': ('10Y美债利率', 'macro'),
    'UUP': ('美元指数', 'macro'),
}


def _pct_return(bars: Sequence[BarRecord], lookback: int) -> float | None:
    if len(bars) <= lookback:
        return None
    prev = bars[-1 - lookback].close
    curr = bars[-1].close
    if prev <= 0:
        return None
    return (curr / prev - 1.0) * 100.0


def evaluate_market_regime(
    daily_bars: Mapping[str, Sequence[BarRecord]],
    *,
    sources: Mapping[str, str] | None = None,
    vix_block_level: float = 28.0,
    vix_spike_block_pct: float = 12.0,
    now: datetime | None = None,
) -> MarketRegimeSnapshot:
    """根据大盘、行业与宏观指数日线序列计算当前市场温度及开仓许可。"""
    src_map = sources or {}
    indices: list[IndexQuoteTrend] = []

    vix_level: float | None = None
    vix_chg: float | None = None
    tnx_level: float | None = None
    tnx_chg: float | None = None
    ret_5d: dict[str, float | None] = {}
    trend_map: dict[str, str] = {}

    for sym, (label, category) in INDEX_METADATA.items():
        bars = list(daily_bars.get(sym, []))
        if not bars:
            continue
        closes = [b.close for b in bars]
        price = closes[-1]
        chg_1d = _pct_return(bars, 1)
        ret_5d[sym] = _pct_return(bars, 5)

        trend_status: str = 'UNKNOWN'
        dist_w: float | None = None
        dist_y: float | None = None

        if category == 'macro':
            if sym == '^VIX':
                vix_level = price
                vix_chg = chg_1d
                trend_status = 'ELEVATED' if (price >= vix_block_level or (chg_1d is not None and chg_1d >= vix_spike_block_pct)) else 'NEUTRAL'
            elif sym == '^TNX':
                # Yahoo ^TNX 通常按 10x 报价（例如 42.5 表示 4.25%）
                tnx_level = price / 10.0 if price > 15.0 else price
                tnx_chg = chg_1d
                trend_status = 'ELEVATED' if (chg_1d is not None and chg_1d >= 4.0) else 'NEUTRAL'
            else:
                trend_status = 'NEUTRAL'
        else:
            _, white_seq = calc_double_ema(closes)
            yellow_seq = calc_yellow_line(closes)
            w_now = white_seq[-1]
            y_now = yellow_seq[-1]
            if w_now is not None and price > 0:
                dist_w = round((price - w_now) / price * 100.0, 2)
            if y_now is not None and price > 0:
                dist_y = round((price - y_now) / price * 100.0, 2)
            if w_now is not None and y_now is not None:
                if w_now >= y_now and price >= w_now:
                    trend_status = 'BULL'
                elif price < y_now or (w_now < y_now and price < w_now):
                    trend_status = 'BEAR'
                else:
                    trend_status = 'NEUTRAL'
            elif len(closes) >= 20:
                ma20 = sum(closes[-20:]) / 20.0
                trend_status = 'BULL' if price >= ma20 else 'BEAR'
            trend_map[sym] = trend_status

        indices.append(
            IndexQuoteTrend(
                symbol=sym,
                label=label,
                category=category,  # type: ignore[arg-type]
                price=round(price, 4),
                change_pct=round(chg_1d, 2) if chg_1d is not None else None,
                trend_status=trend_status,  # type: ignore[arg-type]
                dist_to_white_pct=dist_w,
                dist_to_yellow_pct=dist_y,
                source=src_map.get(sym, 'warehouse'),
            )
        )

    smh_vs_qqq = (
        round(ret_5d['SMH'] - ret_5d['QQQ'], 2)
        if ret_5d.get('SMH') is not None and ret_5d.get('QQQ') is not None
        else None
    )
    qqq_vs_spy = (
        round(ret_5d['QQQ'] - ret_5d['SPY'], 2)
        if ret_5d.get('QQQ') is not None and ret_5d.get('SPY') is not None
        else None
    )

    reasons: list[str] = []
    vix_triggered = (
        (vix_level is not None and vix_level >= vix_block_level)
        or (vix_chg is not None and vix_chg >= vix_spike_block_pct)
    )
    broad_bear = trend_map.get('QQQ') == 'BEAR' and trend_map.get('SPY') == 'BEAR'

    if vix_triggered:
        regime = 'RISK_OFF'
        label_cn = '系统性避险 (VIX 警戒)'
        allow_new = False
        scale = 0.0
        reasons.append(f'^VIX 恐慌触发门控（当前 {vix_level:.2f}，单日 {vix_chg or 0:+.2f}%），暂停新开多仓')
    elif broad_bear:
        regime = 'RISK_OFF'
        label_cn = '大盘空头防线失守'
        allow_new = False
        scale = 0.0
        reasons.append('SPY 与 QQQ 日线同步跌破知行防线，系统禁止逆大势追多')
    elif trend_map.get('QQQ') == 'BULL' and trend_map.get('SMH') in ('BULL', 'UNKNOWN', 'NEUTRAL'):
        regime = 'BULL_TREND'
        label_cn = '健康多头趋势'
        allow_new = True
        scale = 1.0
        reasons.append('QQQ 处于知行双线多头结构，科技成长环境友好（满额风控权限）')
    else:
        regime = 'CHOPPY'
        label_cn = '结构分化震荡'
        allow_new = True
        scale = 0.65
        reasons.append('宽基与半导体板块存在结构分化，自动按 65% 仓位上限谨慎参与')

    if tnx_chg is not None and tnx_chg >= 4.0:
        scale = min(scale, 0.5)
        reasons.append(f'10Y 美债利率单日飙升 {tnx_chg:+.2f}%，收紧成长股开仓系数至 50%')

    return MarketRegimeSnapshot(
        regime=regime,  # type: ignore[arg-type]
        regime_label_cn=label_cn,
        allow_new_longs=allow_new,
        position_scale=round(scale, 2),
        vix_level=round(vix_level, 2) if vix_level is not None else None,
        vix_change_pct=round(vix_chg, 2) if vix_chg is not None else None,
        tnx_level=round(tnx_level, 3) if tnx_level is not None else None,
        tnx_change_pct=round(tnx_chg, 2) if tnx_chg is not None else None,
        smh_vs_qqq_5d_pct=smh_vs_qqq,
        qqq_vs_spy_5d_pct=qqq_vs_spy,
        indices=indices,
        reasons=reasons,
        updated_at=now or datetime.now(UTC),
    )
