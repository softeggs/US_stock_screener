"""桥接既有知行防线；自动告警仍由原有通知流水线负责。"""
from ...defense_lines import evaluate_defense_lines
from ...schemas import Candle, DefenseLineConfig, Interval, Source
from ..base import WatchRuleConfig, WatchRuleDefinition, WatchRuleFieldSpec, WatchRuleHit, closed_time


class DefenseLinesRule:
    definition=WatchRuleDefinition(id='defense_lines', name='知行双线',description='既有防线监控；配置与通知页共用。',fields=[
        WatchRuleFieldSpec(key='interval',label='周期',kind='select',default='1d',options=['1d','1h']),
        WatchRuleFieldSpec(key='warn_threshold_pct',label='预警距离（%）',kind='number',default=1.5,minimum=.1,maximum=10,step=.1),
        *[WatchRuleFieldSpec(key=k,label=name,kind='boolean',default=True) for k,name in (
            ('notify_pre_white','接近白线'),('notify_break_white','跌破白线'),('notify_pre_yellow','接近黄线'),
            ('notify_break_yellow','跌破黄线'),('attach_chart','既有通知附图'))]])

    def shared_config(self,config: WatchRuleConfig) -> DefenseLineConfig:
        if config.scope=='watchlist':
            raise ValueError('既有知行双线只支持持仓、持仓及自选或自定义范围')
        return DefenseLineConfig.model_validate({**config.params,'enabled':config.enabled,
            'scope':'positions_and_watchlist' if config.scope=='all' else config.scope,
            'custom_symbols':config.custom_symbols,'cooldown_minutes':config.cooldown_minutes})

    def from_shared(self,cfg: DefenseLineConfig) -> WatchRuleConfig:
        return WatchRuleConfig(enabled=cfg.enabled,scope='all' if cfg.scope=='positions_and_watchlist' else cfg.scope,
            custom_symbols=cfg.custom_symbols,cooldown_minutes=cfg.cooldown_minutes,
            params=cfg.model_dump(exclude={'enabled','scope','custom_symbols','cooldown_minutes'}))

    def normalize(self,config: WatchRuleConfig) -> WatchRuleConfig:
        return self.from_shared(self.shared_config(config))

    def intervals(self,config: WatchRuleConfig) -> tuple[Interval,...]:
        return (self.shared_config(config).interval,)

    def evaluate(self,symbol: str,config: WatchRuleConfig,candles: dict[Interval,list[Candle]],source: Source,now: int) -> WatchRuleHit|None:
        c=self.shared_config(config); seq=candles[c.interval]
        if not seq: return None
        result=evaluate_defense_lines(symbol,c.interval,seq,source=source,warn_threshold_pct=c.warn_threshold_pct)
        flag={'PRE_BREAK_WHITE':c.notify_pre_white,'BROKEN_WHITE':c.notify_break_white,
              'PRE_BREAK_YELLOW':c.notify_pre_yellow,'BROKEN_YELLOW':c.notify_break_yellow}
        if not flag.get(result.status): return None
        return WatchRuleHit(rule_id=self.definition.id,version=self.definition.version,symbol=symbol,source=source,
            interval=c.interval,closed_ts=closed_time(seq[-1].time,c.interval),title='知行双线防线提醒',details=result.model_dump(mode='json'))
