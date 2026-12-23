"""显式注册安全的本地规则；不执行任意插件或访问交易接口。"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ..schemas import Candle, CandleSeries, Interval
from .base import (NY, WatchRuleBatchRow, WatchRuleBatchScanResult, WatchRuleConfig, WatchRuleEvent,
                   WatchRuleHandler, WatchRuleItem, WatchRuleScanResult, config_digest,
                   filter_completed_candles)
from .boll_rsi_resonance.rule import BollRsiResonanceRule
from .connors_rsi2_guarded.rule import ConnorsRsi2GuardedRule, Parameters as ConnorsParams, trace_virtual_exits
from .custom_condition.rule import CustomConditionRule
from .defense_lines.rule import DefenseLinesRule
from .event_calendar.rule import EventCalendarRule
from .low_vol_leader.rule import LowVolLeaderRule
from .ma_cross.rule import MaCrossRule
from .ma_squeeze_breakout.rule import MaSqueezeBreakoutRule
from .platform_breakout.rule import PlatformBreakoutRule
from .rsi_midline_pullback.rule import RsiMidlinePullbackRule
from .three_elements.rule import ThreeElementsRule
from .volume_surge.rule import VolumeSurgeRule

if TYPE_CHECKING:
    from ..config import SettingsStore
    from ..market_data import MarketData
    from ..storage import Storage

log=logging.getLogger(__name__)
DEFENSE=DefenseLinesRule()
RULES: dict[str,WatchRuleHandler]={
    obj.definition.id: obj for obj in (
        ThreeElementsRule(),
        DEFENSE,
        MaCrossRule(),
        CustomConditionRule(),
        VolumeSurgeRule(),
        EventCalendarRule(),
        PlatformBreakoutRule(),
        MaSqueezeBreakoutRule(),
        RsiMidlinePullbackRule(),
        LowVolLeaderRule(),
        BollRsiResonanceRule(),
        ConnorsRsi2GuardedRule(),
    )
}


class WatchRuleEngine:
    def __init__(self,settings: SettingsStore,storage: Storage,market: MarketData) -> None:
        self.settings=settings; self.storage=storage; self.market=market

    def config(self,rule_id: str) -> WatchRuleConfig:
        rule=RULES[rule_id]
        if rule_id==DEFENSE.definition.id:
            return DEFENSE.from_shared(self.storage.notification_settings().defense_lines)
        return rule.normalize(self.storage.watch_rule_config(rule_id) or WatchRuleConfig(
            enabled=rule.definition.default_enabled,
            notify_ras=rule.definition.default_notify_ras,
        ))

    def items(self) -> list[WatchRuleItem]:
        return [WatchRuleItem(definition=rule.definition,config=self.config(key)) for key,rule in RULES.items()]

    def save(self,rule_id: str,config: WatchRuleConfig) -> WatchRuleItem:
        rule=RULES[rule_id]; cfg=rule.normalize(config)
        if rule_id==DEFENSE.definition.id:
            old=self.storage.notification_settings()
            self.storage.save_notification_settings(old.model_copy(update={'defense_lines':DEFENSE.shared_config(cfg)}))
        else:
            self.storage.save_watch_rule_config(rule_id,cfg)
        return WatchRuleItem(definition=rule.definition,config=cfg)

    def targets(self,cfg: WatchRuleConfig,override: list[str]|None) -> list[str]:
        if override is not None: return list(dict.fromkeys(override))[:50]
        if cfg.scope=='custom': return list(dict.fromkeys(cfg.custom_symbols))[:50]
        watch=[x.symbol for x in self.storage.watchlist()] if cfg.scope in ('watchlist','all') else []
        held=[x.symbol for x in self.storage.positions() if x.shares>0] if cfg.scope in ('positions','all') else []
        return list(dict.fromkeys([*watch,*held]))[:50]

    async def _scan_with_snapshots(
        self,
        rule_id: str | None = None,
        symbols: list[str] | None = None,
        *,
        live: bool = False,
        draft_config: WatchRuleConfig | None = None,
        rule_ids: list[str] | None = None,
    ) -> tuple[WatchRuleScanResult, dict[str, str], list[str], list[str]]:
        settings = self.settings.load()
        result = WatchRuleScanResult(hits=[])
        if live and settings.data_source == 'mock':
            return result, {}, [], []

        if rule_id is not None:
            target_keys = [rule_id]
        elif rule_ids is not None:
            target_keys = [key for key in dict.fromkeys(rule_ids) if key in RULES]
        else:
            target_keys = list(RULES)

        configs: dict[str, WatchRuleConfig] = {}
        digests: dict[str, str] = {}
        for key in target_keys:
            if live and key == DEFENSE.definition.id:
                continue
            if draft_config is not None and rule_id == key and not live:
                cfg = RULES[key].normalize(draft_config)
            else:
                cfg = self.config(key)
            configs[key] = cfg
            digests[key] = config_digest(cfg)

        explicit_scan = rule_id is not None or rule_ids is not None
        selected = [
            (key, cfg, sym)
            for key, cfg in configs.items()
            if (explicit_scan and not live) or cfg.enabled
            for sym in self.targets(cfg, symbols)
        ]
        scanned_rules = list(dict.fromkeys(key for key, _, _ in selected))
        scanned_symbols = list(dict.fromkeys(sym for _, _, sym in selected))

        # 仅抓取声明了行情周期的规则数据，无周期依赖（如日历提醒）可离线评估。
        jobs = {(sym, iv) for key, cfg, sym in selected for iv in RULES[key].intervals(cfg)}
        for key, cfg, _ in selected:
            bench_fn = getattr(RULES[key], 'benchmark_requests', None)
            if callable(bench_fn):
                for b_sym, b_iv in bench_fn(cfg):
                    jobs.add((b_sym, b_iv))
        async def fetch(sym: str, iv: Interval) -> CandleSeries:
            return await self.market.candles(sym, iv, settings)
        keys = sorted(jobs)
        responses = dict(zip(keys, await asyncio.gather(*(fetch(sym, iv) for sym, iv in keys), return_exceptions=True))) if keys else {}
        now = int(self.market.clock())

        # 同轮扫描内缓存已完成收盘裁切与常规时段过滤的切片，避免多规则重复计算。
        slice_cache: dict[tuple[str, Interval], tuple[list[Candle] | None, str | None, str | None]] = {}

        def get_slice(sym: str, iv: Interval) -> tuple[list[Candle] | None, str | None, str | None]:
            cached = slice_cache.get((sym, iv))
            if cached is not None:
                return cached
            raw = responses[sym, iv]
            if not isinstance(raw, CandleSeries) or (raw.source == 'mock' and (live or settings.data_source != 'mock')):
                entry: tuple[list[Candle] | None, str | None, str | None] = (None, None, '行情不可用')
            elif raw.source != 'mock' and raw.observed_at_ts is None:
                entry = (None, None, '行情缺少快照时间，无法确认收盘')
            else:
                seq = filter_completed_candles(raw.candles, iv, now, raw.observed_at_ts)
                if iv != '1d' and raw.source != 'mock':
                    # Alpaca 小时柱可能从 09:00 聚合，保留与历史研究同类的常规时段标签。
                    seq = [b for b in seq if (t := datetime.fromtimestamp(b.time, NY)).weekday() < 5 and 570 <= t.hour * 60 + t.minute < 960]
                entry = (seq, raw.source, None)
            slice_cache[(sym, iv)] = entry
            return entry

        for key, cfg, sym in selected:
            rule = RULES[key]
            required_intervals = rule.intervals(cfg)
            by_interval: dict[Interval, list[Candle]] = {}
            sources: set[str] = set()
            reason: str | None = None
            for iv in required_intervals:
                seq, src, err = get_slice(sym, iv)
                if err or seq is None or src is None:
                    reason = err or '行情不可用'
                    break
                sources.add(src)
                by_interval[iv] = seq
            if required_intervals and (reason or len(sources) != 1):
                result.errors[f'{key}:{sym}'] = reason or '周期行情来源不同'
                continue
            bench_fn = getattr(rule, 'benchmark_requests', None)
            bench_reqs = bench_fn(cfg) if callable(bench_fn) else ()
            bench_slices: dict[tuple[str, Interval], list[Candle]] = {}
            bench_err: str | None = None
            for b_sym, b_iv in bench_reqs:
                b_seq, _, b_reason = get_slice(b_sym, b_iv)
                if b_reason or b_seq is None:
                    bench_err = b_reason or f'基准行情 {b_sym} 不可用'
                    break
                bench_slices[(b_sym, b_iv)] = b_seq
            if bench_err:
                result.errors[f'{key}:{sym}'] = bench_err
                continue
            eval_source = next(iter(sources)) if required_intervals else 'local'
            try:
                if bench_reqs:
                    hit = rule.evaluate(sym, cfg, by_interval, eval_source, now, benchmarks=bench_slices)  # type: ignore[call-arg]
                else:
                    hit = rule.evaluate(sym, cfg, by_interval, eval_source, now)  # type: ignore[arg-type]
            except (ValueError, ArithmeticError):
                log.warning('看盘规则无法评估 %s:%s', key, sym, exc_info=True)
                result.errors[f'{key}:{sym}'] = '规则数据异常'
                continue
            if hit is not None:
                result.hits.append(hit)
        return result, digests, scanned_rules, scanned_symbols

    async def scan(
        self,
        rule_id: str | None = None,
        symbols: list[str] | None = None,
        *,
        live: bool = False,
        draft_config: WatchRuleConfig | None = None,
    ) -> WatchRuleScanResult:
        result, _, _, _ = await self._scan_with_snapshots(
            rule_id=rule_id, symbols=symbols, live=live, draft_config=draft_config
        )
        return result

    async def scan_batch(
        self,
        rule_ids: list[str] | None = None,
        symbols: list[str] | None = None,
        *,
        mode: str = 'or',
        min_hits: int = 1,
    ) -> WatchRuleBatchScanResult:
        chosen = list(RULES) if not rule_ids else [rid for rid in dict.fromkeys(rule_ids) if rid in RULES]
        if not chosen:
            return WatchRuleBatchScanResult(rows=[], total_hits=0, scanned_rules=[], scanned_symbols=[])
        result, _, scanned_rules, scanned_symbols = await self._scan_with_snapshots(
            symbols=symbols, live=False, rule_ids=chosen
        )
        grouped: dict[str, list] = {}
        for hit in result.hits:
            grouped.setdefault(hit.symbol, []).append(hit)
        threshold = max(1, min_hits) if mode == 'and' else 1
        rows: list[WatchRuleBatchRow] = []
        for sym, hits in grouped.items():
            uniq_rules = list(dict.fromkeys(h.rule_id for h in hits))
            if len(uniq_rules) < threshold:
                continue
            rows.append(WatchRuleBatchRow(symbol=sym, hit_count=len(uniq_rules), rule_ids=uniq_rules, hits=hits))
        rows.sort(key=lambda r: (-r.hit_count, r.symbol))
        return WatchRuleBatchScanResult(
            rows=rows,
            total_hits=sum(len(r.hits) for r in rows),
            scanned_rules=scanned_rules,
            scanned_symbols=scanned_symbols,
            errors=result.errors,
        )

    async def live_events(self, *, relay_route: dict[str, object] | None = None) -> list[WatchRuleEvent]:
        scan_result, digests, _, _ = await self._scan_with_snapshots(live=True)
        now = datetime.fromtimestamp(self.market.clock(), UTC)
        events = []
        for hit in scan_result.hits:
            cfg = self.config(hit.rule_id)
            # 异步行情等待期间若规则被关闭或参数被修改，丢弃陈旧配置产生的命中。
            if not cfg.enabled or config_digest(cfg) != digests.get(hit.rule_id):
                continue
            event = WatchRuleEvent(hit=hit, triggered_at=now)
            # 若规则对三档离场监控单独关闭了 Ras 开关，仍落库供 GUI 面板展示但不外发手机通知。
            exit_ras_allowed = not (
                hit.details.get('signal_type') == 'exit_monitor'
                and hit.details.get('exit_ras_notify') is False
            )
            route = relay_route if (relay_route is not None and cfg.notify_ras and exit_ras_allowed) else None
            if self.storage.record_watch_rule_event(event, cooldown_minutes=cfg.cooldown_minutes, relay_route=route):
                events.append(event)
        return events

    async def connors_exit_monitor(self) -> dict[str, object]:
        """只读拉取 Connors RSI-2 三档并行离场追踪卡片（不落库、不发通知）。"""
        rule_id = 'connors_rsi2_guarded'
        cfg = self.config(rule_id)
        p = ConnorsParams.model_validate(cfg.params)
        settings = self.settings.load()
        symbols = self.targets(cfg, None)
        if not symbols:
            return {'rule_enabled': cfg.enabled, 'notify_ras': cfg.notify_ras, 'exit_ras_notify': p.exit_ras_notify, 'items': []}

        jobs = list(dict.fromkeys([*symbols, *(['QQQ'] if p.qqq_gate else [])]))
        responses = dict(zip(
            jobs,
            await asyncio.gather(*(self.market.candles(sym, '1d', settings) for sym in jobs), return_exceptions=True),
        ))
        now = int(self.market.clock())

        def _slice(sym: str) -> tuple[list[Candle] | None, str | None]:
            raw = responses.get(sym)
            if not isinstance(raw, CandleSeries):
                return None, None
            if raw.source != 'mock' and raw.observed_at_ts is None:
                return None, None
            return filter_completed_candles(raw.candles, '1d', now, raw.observed_at_ts), raw.source

        benchmarks: dict[tuple[str, Interval], list[Candle]] = {}
        if p.qqq_gate:
            q_seq, _ = _slice('QQQ')
            if q_seq:
                benchmarks[('QQQ', '1d')] = q_seq

        items: list[dict[str, object]] = []
        for sym in symbols:
            seq, src = _slice(sym)
            if not seq or not src:
                continue
            mon = trace_virtual_exits(sym, seq, src, p, benchmarks=benchmarks or None)
            if mon is None or not mon.get('is_active'):
                continue
            items.append(mon)

        items.sort(key=lambda x: (
            0 if x.get('just_triggered_legs') else 1,
            0 if x.get('is_signal_bar') else 1,
            str(x.get('signal_date', '')),
            str(x.get('symbol', '')),
        ), reverse=False)
        return {
            'rule_enabled': cfg.enabled,
            'notify_ras': cfg.notify_ras,
            'exit_ras_notify': p.exit_ras_notify,
            'items': items,
        }
