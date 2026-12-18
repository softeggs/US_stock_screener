"""从确认枢轴到确认柱，不读取当前未完成柱和未来开盘。"""
from dataclasses import dataclass
from math import isfinite
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ...schemas import Candle, Interval, Source
from ..base import (DURATION, WatchRuleConfig, WatchRuleDefinition, WatchRuleFieldSpec, WatchRuleHit,
                    closed_time, market_day, with_params)


class Parameters(BaseModel):
    model_config=ConfigDict(extra='forbid')
    trend_interval: Literal['1d']='1d'
    exec_interval: Literal['1h']='1h'
    pivot_span: int=Field(default=3,ge=2,le=8)
    min_touches: Literal[1,2]=2
    rr_target: Literal[2.,3.]=3.
    enable_preview: bool=False
    max_bar_age_bars: int=Field(default=2,ge=1,le=6)


@dataclass(frozen=True,slots=True)
class Pivot:
    index: int
    price: float
    high: bool


def confirmed_pivots(bars: list[Candle],span: int) -> list[Pivot]:
    result=[]
    for i in range(span,len(bars)-span):
        b=bars[i]; neighbors=bars[i-span:i]+bars[i+1:i+span+1]
        if all(b.high>p.high for p in neighbors): result.append(Pivot(i,b.high,True))
        if all(b.low<p.low for p in neighbors): result.append(Pivot(i,b.low,False))
    return result


def signal_shape(b: Candle) -> bool:
    span=b.high-b.low
    return span>0 and ((min(b.open,b.close)-b.low>=.45*span and b.close-b.low>=.5*span)
                       or (b.close-b.open>=.45*span and b.close-b.low>=.65*span))


def atr14(rows: list[Candle]) -> float:
    if len(rows)<15: return 0.
    tr=[max(b.high-b.low,abs(b.high-a.close),abs(b.low-a.close)) for a,b in zip(rows,rows[1:])]
    value=sum(tr[:14])/14
    for x in tr[14:]: value=(13*value+x)/14
    return value


class ThreeElementsRule:
    definition=WatchRuleDefinition(
        id='three_elements', name='入场三要素',badge='实验观察',
        description='上一交易日日线定趋势，小时线回踩支撑并等待一次确认；不自动下单。',
        fields=[WatchRuleFieldSpec(key=k,label=label,kind=kind,default=getattr(Parameters(),k),options=opts,minimum=lo,maximum=hi)
                for k,label,kind,opts,lo,hi in (
                    ('trend_interval','趋势周期','select',['1d'],None,None),('exec_interval','执行周期','select',['1h'],None,None),
                    ('pivot_span','枢轴左右柱数','number',[],2,8),('min_touches','支撑结构数','select',[1,2],None,None),
                    ('rr_target','目标 R 倍数','select',[2,3],None,None),('enable_preview','仅信号 K 预提醒','boolean',[],None,None),
                    ('max_bar_age_bars','提示有效柱数','number',[],1,6))])

    def normalize(self,config: WatchRuleConfig) -> WatchRuleConfig:
        return with_params(config,Parameters.model_validate(config.params))

    def intervals(self,config: WatchRuleConfig) -> tuple[Interval,...]:
        return ('1d','1h')

    def evaluate(self,symbol: str,config: WatchRuleConfig,candles: dict[Interval,list[Candle]],
                 source: Source,now: int) -> WatchRuleHit|None:
        p=Parameters.model_validate(config.params)
        hour=candles['1h']; daily=candles['1d']
        if not hour or now-closed_time(hour[-1].time,'1h')>p.max_bar_age_bars*DURATION['1h']:
            return None
        if len(hour)<16: return None
        cut=market_day(hour[-1].time,'1h')
        daily=[d for d in daily if market_day(d.time,'1d')<cut]
        piv=confirmed_pivots(daily,p.pivot_span)
        highs=[x for x in piv if x.high][-2:]; lows=[x for x in piv if not x.high][-2:]
        if len(highs)!=2 or len(lows)!=2 or not (highs[1].price>highs[0].price and lows[1].price>lows[0].price and daily[-1].close>lows[1].price):
            return None
        for is_preview in (False,True) if p.enable_preview else (False,):
            s=len(hour)-(1 if is_preview else 2); b=hour[s]; confirm=None if is_preview else hour[-1]
            atr=atr14(hour[:s+1])
            if not isfinite(atr) or atr<=0 or not signal_shape(b): continue
            if confirm is not None and not (confirm.close-confirm.open>=.45*(confirm.high-confirm.low)
                    and confirm.high>confirm.low and confirm.close>b.high and confirm.low>=b.low-.15*atr): continue
            clusters: list[tuple[float,int]]=[]
            # 结构成员截止 s-1；信号柱收盘才有信号 ATR 与最终带宽。
            prefix=hour[max(0,s-80-p.pivot_span):s]; offset=max(0,s-80-p.pivot_span)
            points=sorted(q.price for q in confirmed_pivots(prefix,p.pivot_span) if offset+q.index>=s-80
                and (not q.high or any(row.close>q.price for row in prefix[q.index+p.pivot_span+1:])))
            for value in points:
                if clusters and value-clusters[-1][0]<=.6*atr:
                    center,n=clusters[-1]; clusters[-1]=((center*n+value)/(n+1),n+1)
                else: clusters.append((value,1))
            zones=[(z,n) for z,n in clusters if n>=p.min_touches and b.low<=z+.5*atr and b.close>=z-.35*atr]
            if not zones: continue
            z,n=min(zones,key=lambda item:(abs(item[0]-b.low),-item[1]))
            stop=min(b.low,confirm.low if confirm else b.low)-.15*atr
            ref=(confirm or b).close
            risk=(ref-stop)/ref if ref>0 else 0.
            marks={name:{'price':q.price,'time':daily[q.index].time,'confirmed_ts':closed_time(daily[q.index+p.pivot_span].time,'1d')}
                   for name,q in zip(('H1','H2','L1','L2'),highs+lows)}
            return WatchRuleHit(rule_id=self.definition.id,version=self.definition.version,symbol=symbol,interval='1h',source=source,
                 closed_ts=closed_time((confirm or b).time,'1h'),title='回踩支撑待确认' if is_preview else '趋势回踩已确认',
                 stage='preview' if is_preview else 'confirmed',risk_valid=.003<=risk<=.065,
                 details={'pivots':marks,'support_zone':{'lo':z-.5*atr,'hi':z+.5*atr,'center':z,'touches':n},
                          'signal_bar':b.model_dump(),'confirm_bar':confirm.model_dump() if confirm else None,
                          'atr14':atr,'reference_price':ref,'stop':stop,'target':ref+p.rr_target*(ref-stop),
                          'risk_pct':risk*100,'disclaimer':'仅观察参考，不构成自动下单；参考价为收盘价，不是下一开盘成交价。'})
        return None
