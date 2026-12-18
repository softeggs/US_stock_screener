"""显式注册安全的本地规则；不执行任意插件或访问交易接口。"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ..schemas import Candle, CandleSeries, Interval
from .base import (WatchRuleConfig, WatchRuleEvent, WatchRuleHandler, WatchRuleItem, WatchRuleScanResult,
                   filter_completed_candles)
from .defense_lines.rule import DefenseLinesRule
from .ma_cross.rule import MaCrossRule
from .three_elements.rule import ThreeElementsRule

if TYPE_CHECKING:
    from ..config import SettingsStore
    from ..market_data import MarketData
    from ..storage import Storage

log=logging.getLogger(__name__)
DEFENSE=DefenseLinesRule()
RULES: dict[str,WatchRuleHandler]={obj.definition.id:obj for obj in (ThreeElementsRule(),DEFENSE,MaCrossRule())}


class WatchRuleEngine:
    def __init__(self,settings: SettingsStore,storage: Storage,market: MarketData) -> None:
        self.settings=settings; self.storage=storage; self.market=market

    def config(self,rule_id: str) -> WatchRuleConfig:
        rule=RULES[rule_id]
        if rule_id==DEFENSE.definition.id:
            return DEFENSE.from_shared(self.storage.notification_settings().defense_lines)
        return rule.normalize(self.storage.watch_rule_config(rule_id) or WatchRuleConfig(enabled=rule.definition.default_enabled))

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

    async def scan(self,rule_id: str|None=None,symbols: list[str]|None=None,*,live: bool=False) -> WatchRuleScanResult:
        settings=self.settings.load()
        result=WatchRuleScanResult(hits=[])
        if live and settings.data_source=='mock': return result
        configs={key:self.config(key) for key in ([rule_id] if rule_id is not None else RULES) if not live or key!=DEFENSE.definition.id}
        selected=[(key,cfg,sym) for key,cfg in configs.items() if key==rule_id and not live or cfg.enabled
                  for sym in self.targets(cfg,symbols)]
        jobs={(sym,iv) for key,cfg,sym in selected for iv in RULES[key].intervals(cfg)}
        async def fetch(sym: str,iv: Interval) -> CandleSeries:
            return await self.market.candles(sym,iv,settings)
        keys=sorted(jobs)
        responses=dict(zip(keys,await asyncio.gather(*(fetch(sym,iv) for sym,iv in keys),return_exceptions=True)))
        now=int(self.market.clock())
        for key,cfg,sym in selected:
            rule=RULES[key]; by_interval: dict[Interval,list[Candle]]={}
            sources=set()
            reason=None
            for iv in rule.intervals(cfg):
                raw=responses[sym,iv]
                if not isinstance(raw,CandleSeries) or (raw.source=='mock' and (live or settings.data_source!='mock')):
                    reason='行情不可用'; break
                if raw.source!='mock' and raw.observed_at_ts is None:
                    reason='行情缺少快照时间，无法确认收盘'; break
                sources.add(raw.source)
                seq=filter_completed_candles(raw.candles,iv,now,raw.observed_at_ts)
                if iv!='1d' and raw.source!='mock':
                    # Alpaca 小时柱可能从 09:00 聚合，保留与历史研究同类的常规时段标签。
                    from .base import NY
                    seq=[b for b in seq if (t:=datetime.fromtimestamp(b.time,NY)).weekday()<5 and 570<=t.hour*60+t.minute<960]
                by_interval[iv]=seq
            if reason or len(sources)!=1:
                result.errors[f'{key}:{sym}']=reason or '周期行情来源不同'; continue
            try:
                hit=rule.evaluate(sym,cfg,by_interval,next(iter(sources)),now)
            except (ValueError,ArithmeticError):
                log.warning('看盘规则无法评估 %s:%s',key,sym,exc_info=True)
                result.errors[f'{key}:{sym}']='规则数据异常'; continue
            if hit is not None: result.hits.append(hit)
        return result

    async def live_events(self) -> list[WatchRuleEvent]:
        hits=(await self.scan(live=True)).hits
        now=datetime.fromtimestamp(self.market.clock(),UTC)
        events=[]
        for hit in hits:
            cfg=self.config(hit.rule_id)
            if not cfg.enabled: continue
            event=WatchRuleEvent(hit=hit,triggered_at=now)
            if self.storage.record_watch_rule_event(event,cooldown_minutes=cfg.cooldown_minutes): events.append(event)
        return events
