"""组合级四重刚性风控网关（单票上限 + 子赛道集中度 + 风险预算定仓 + 回撤/VIX 熔断）。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .config import symbol_to_sector
from .schemas import MarketRegimeSnapshot, PortfolioRiskConfig


@dataclass(slots=True)
class OpenPositionState:
    symbol: str
    shares: int
    avg_cost: float
    current_price: float
    stop_loss_price: float
    take_profit_price: float | None
    opened_at: int
    bars_held: int
    max_hold_bars: int
    strategy_id: str
    entry_atr: float
    # 三参数追踪止损状态（向后兼容旧 atr_static 持仓）
    peak_price: float = 0.0
    trailing_activated: bool = False
    exit_mode: str = 'atr_static'
    retain_profit_pct: float = 0.70
    hard_stop_price: float = 0.0


@dataclass(slots=True)
class RiskSizingDecision:
    allowed: bool
    target_shares: int
    reason: str


class PortfolioRiskManager:
    """执行仅做多正股整股买卖的四重组合刚性风控校验。"""

    def __init__(self, config: PortfolioRiskConfig, *, allow_single_full_weight: bool = False) -> None:
        self.config = config
        self.allow_single_full_weight = allow_single_full_weight

    def size_buy_order(
        self,
        *,
        symbol: str,
        entry_price: float,
        stop_loss_price: float,
        cash: float,
        total_equity: float,
        peak_equity: float,
        positions: dict[str, OpenPositionState],
        regime: MarketRegimeSnapshot,
        model_weight_hint: float = 1.0,
        universe_size: int = 1,
    ) -> RiskSizingDecision:
        if entry_price <= 0 or total_equity <= 0 or cash < entry_price:
            return RiskSizingDecision(False, 0, '可用现金不足买入 1 股或价格无效')

        if symbol in positions:
            return RiskSizingDecision(False, 0, f'{symbol} 当前已在模拟持仓中，跳过重复开仓')

        if not regime.allow_new_longs:
            return RiskSizingDecision(False, 0, f'大盘宏观门控禁止开新仓（{regime.regime_label_cn}）')

        drawdown_pct = max(0.0, (peak_equity - total_equity) / peak_equity) if peak_equity > 0 else 0.0
        if drawdown_pct >= self.config.drawdown_pause_pct:
            return RiskSizingDecision(
                False,
                0,
                f'账户回撤 {drawdown_pct*100:.2f}% 触及暂停阈值 {self.config.drawdown_pause_pct*100:.1f}%，进入冷静期',
            )

        dd_scale = 0.5 if drawdown_pct >= self.config.drawdown_reduce_pct else 1.0
        regime_scale = regime.position_scale

        # 1. 单票最大仓位上限（单票专项回测时允许满仓 100%）
        single_cap_ratio = (
            1.0 if (self.allow_single_full_weight and universe_size == 1) else self.config.max_single_weight
        )
        single_cap_ratio *= dd_scale * regime_scale * max(0.2, min(1.0, model_weight_hint))
        max_single_notional = total_equity * single_cap_ratio

        # 2. 子赛道集中度上限（Storage / Chips / AI）
        sector = symbol_to_sector(symbol)
        sector_cap_notional = total_equity
        if sector is not None and not (self.allow_single_full_weight and universe_size == 1):
            current_sector_mv = sum(
                p.shares * p.current_price
                for p in positions.values()
                if symbol_to_sector(p.symbol) == sector
            )
            max_sector_mv = total_equity * self.config.max_sector_weight * dd_scale
            sector_cap_notional = max(0.0, max_sector_mv - current_sector_mv)
            if sector_cap_notional < entry_price:
                return RiskSizingDecision(
                    False,
                    0,
                    f'{sector} 子赛道持仓已达集中度上限 {self.config.max_sector_weight*100:.0f}%',
                )

        # 3. 单笔风险预算定仓（单票模式若资金允许则以仓位上限为主，同时不违背风险预算）
        per_share_risk = max(entry_price - stop_loss_price, entry_price * 0.008)
        risk_budget = total_equity * self.config.risk_per_trade_pct * dd_scale * regime_scale
        risk_based_notional = (risk_budget / per_share_risk) * entry_price
        if self.allow_single_full_weight and universe_size == 1:
            # 单票独立回测时给与充足仓位以便准确观测策略曲线，同时仍遵守硬止损
            risk_based_notional = max(risk_based_notional, total_equity * 0.90 * dd_scale * regime_scale)

        allowed_notional = min(cash, max_single_notional, sector_cap_notional, risk_based_notional)
        shares = int(math.floor(allowed_notional / entry_price))
        if shares <= 0:
            return RiskSizingDecision(False, 0, '按风险预算与仓位上限折算不足 1 股')

        return RiskSizingDecision(
            True,
            shares,
            f'风控放行 {shares} 股（单票上限 {single_cap_ratio*100:.1f}%，回撤缩放 {dd_scale:.2f}）',
        )
