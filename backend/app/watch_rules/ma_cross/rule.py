"""桥接既有均线预测计算，不改变原有指标默认行为。"""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from ...cross_predictor import predict_cross
from ...schemas import Candle, Interval, Source
from ..base import WatchRuleConfig, WatchRuleDefinition, WatchRuleFieldSpec, WatchRuleHit, closed_time, with_params


class Parameters(BaseModel):
    model_config=ConfigDict(extra='forbid')
    interval: Literal['15m','1h','1d']='1h'
    signal_filter: Literal['GOLDEN_ONLY','ALL_ACTIVE']='GOLDEN_ONLY'
    min_confidence: int=Field(default=65,ge=0,le=100)


class MaCrossRule:
    definition=WatchRuleDefinition(id='ma_cross',name='均线交叉预判',description='可选的已闭合 K 线交叉提示；不改变指标卡。',fields=[
        WatchRuleFieldSpec(key='interval',label='周期',kind='select',default='1h',options=['15m','1h','1d']),
        WatchRuleFieldSpec(key='signal_filter',label='方向',kind='select',default='GOLDEN_ONLY',options=['GOLDEN_ONLY','ALL_ACTIVE']),
        WatchRuleFieldSpec(key='min_confidence',label='最低置信度',kind='number',default=65,minimum=0,maximum=100)])

    def normalize(self,config: WatchRuleConfig) -> WatchRuleConfig:
        return with_params(config,Parameters.model_validate(config.params))

    def intervals(self,config: WatchRuleConfig) -> tuple[Interval,...]:
        return (Parameters.model_validate(config.params).interval,)

    def evaluate(self,symbol: str,config: WatchRuleConfig,candles: dict[Interval,list[Candle]],source: Source,now: int) -> WatchRuleHit|None:
        p=Parameters.model_validate(config.params); seq=candles[p.interval]
        if not seq or now-closed_time(seq[-1].time,p.interval)>{'15m':1800,'1h':7200,'1d':86400}[p.interval]: return None
        r=predict_cross(symbol,p.interval,seq)
        active={'PRE_GOLDEN_CROSS','GOLDEN_CONFIRMED'}
        if p.signal_filter=='ALL_ACTIVE': active.update(('PRE_DEATH_CROSS','DEATH_CONFIRMED'))
        if r.signal_type not in active or r.confidence<p.min_confidence: return None
        return WatchRuleHit(rule_id=self.definition.id,version=self.definition.version,symbol=symbol,source=source,
            interval=p.interval,closed_ts=closed_time(seq[-1].time,p.interval),title='均线交叉观察',details=r.model_dump(mode='json'))
