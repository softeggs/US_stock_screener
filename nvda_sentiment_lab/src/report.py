"""输出严格 JSON 与不依赖后端的交互报告。"""

from __future__ import annotations

from datetime import date, datetime
from html import escape
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


def json_safe(value: object) -> Any:
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, np.generic):
        return json_safe(value.item())
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    raise TypeError(f"不支持的 JSON 类型：{type(value).__name__}")


def _table(rows: list[dict[str, Any]], fields: list[tuple[str, str]], percent: set[str] | None = None) -> str:
    def value(key: str, item: object) -> str:
        if item is None:
            return "—"
        if isinstance(item, (int, float)) and key in (percent or set()):
            return f"{item:.2%}"
        if isinstance(item, float):
            return f"{item:.4g}"
        return escape(str(item))
    if not rows:
        return '<p class="muted">暂无可比较数据。</p>'
    headers = "".join(f"<th>{escape(title)}</th>" for _, title in fields)
    body = "".join("<tr>" + "".join(f"<td>{value(key, row.get(key))}</td>" for key, _ in fields) + "</tr>" for row in rows)
    return f'<div class="tablewrap"><table><thead><tr>{headers}</tr></thead><tbody>{body}</tbody></table></div>'


CSS = """
:root{color-scheme:dark;--text:#dfebf2;--muted:#98aebd;--line:#263d50;--accent:#5ce1c1;--surface:#101c29;background:#0a111a}
*{box-sizing:border-box}body{margin:0;color:var(--text);font:15px/1.55 system-ui,sans-serif}main{max-width:1280px;margin:auto;padding:24px 20px 48px}header{border-bottom:1px solid var(--line);padding:12px 0 25px}h1{font-size:clamp(27px,5vw,47px);letter-spacing:-.025em;margin:8px 0}h2{margin:0 0 12px;font-size:21px}h3{font-size:16px;margin:20px 0 6px}.eyebrow{color:var(--accent);font:700 13px ui-monospace,monospace;letter-spacing:.18em}.muted,small{color:var(--muted)}.cards,.grid{display:grid;gap:14px}.cards{grid-template-columns:repeat(auto-fit,minmax(160px,1fr));margin:18px 0}.grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr))}.card,section{background:var(--surface);border:1px solid var(--line);border-radius:11px;padding:15px;min-width:0}.card b{display:block;font:700 22px ui-monospace,monospace;color:var(--accent);margin-top:6px}section{margin:14px 0}.grid section{margin:0}select{font:inherit;padding:4px 10px;margin:4px 8px 4px 0;border:1px solid var(--line);border-radius:6px;color:inherit;background:#142638}.chart{height:340px}.widechart{height:430px}.tablewrap{overflow:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}td,th{text-align:left;padding:7px 9px;border-bottom:1px solid var(--line);white-space:nowrap}td:first-child{white-space:normal}th{color:var(--accent);font-size:12px}.notice{color:#ffce85}.diagnosis{border-left:3px solid var(--accent)}li{margin:8px 0}
"""

JS = """
const data = JSON.parse(document.getElementById('dataset').textContent);
const chartIds = ['timeline','ccf','granger','car','lp'];
if (!window.Plotly) {
  document.getElementById('offline').hidden = false;
  for (const id of chartIds) document.getElementById(id).hidden = true;
} else {
  const layout = {paper_bgcolor:'#101c29',plot_bgcolor:'#101c29',font:{color:'#dcebf4',size:12},
    margin:{t:24,b:58,l:55,r:60},legend:{orientation:'h',y:1.19},xaxis:{gridcolor:'#263d50'},yaxis:{gridcolor:'#263d50'}};
  const opts = {responsive:true,displaylogo:false};
  const palette = ['#5ce1c1','#fdb967','#87aaff','#df90f5','#ff869d','#b5e37a'];
  const x = (rows,key) => rows.map(r => r[key]);
  const trace = (rows,xx,yy,name,color,props={}) => ({x:x(rows,xx),y:x(rows,yy),name,mode:'lines',line:{color},...props});
  const draw = (id,tracks,extra={}) => Plotly.react(id,tracks,{...layout,...extra},opts);
  const band = (rows,xx) => [trace(rows,xx,'ci_high','95% 区间','rgba(0,0,0,0)',{showlegend:false,hoverinfo:'skip'}),
    trace(rows,xx,'ci_low','95% 区间','rgba(0,0,0,0)',{fill:'tonexty',fillcolor:'rgba(92,225,193,.16)',showlegend:false,hoverinfo:'skip'})];
  function render() {
    const universe = document.getElementById('universe').value;
    const clock = document.getElementById('clock').value;
    const hl = 'hl' + document.getElementById('decay').value;
    const times = data.series.timelines[clock + '_' + universe];
    const market = data.series.market;
    const model = data.analysis[universe];
    const lookup = new Map(market.map(row => [row.date,row.close]));
    const events = data.events.filter(r => (universe === 'all' || !r.is_retrospective) &&
      (clock !== 'pre_market' || r.session_bucket !== 'INTRADAY'));
    draw('timeline', [trace(market,'date','close','NVDA 收盘价',palette[0]),
      trace(market,'date','cum_ar','累计 AR',palette[2],{yaxis:'y3'}),
      trace(times,'date','sentiment_shock_' + hl,'情绪冲击',palette[1],{yaxis:'y2'}),
      trace(times,'date','buzz_zscore','声量 Z',palette[3],{yaxis:'y2',line:{color:palette[3],dash:'dot'}}),
      {x:x(events,'trade_session_date'),y:events.map(e=>lookup.get(e.trade_session_date)),text:events.map(e=>e.representative_headline),
       name:'重大事件',mode:'markers',marker:{color:palette[4],size:8,symbol:'diamond'},hovertemplate:'%{x}<br>%{text}<extra></extra>'}],
      {margin:{t:38,b:50,l:62,r:100},xaxis:{...layout.xaxis,domain:[0,.92]},yaxis:{...layout.yaxis,title:'NVDA / USD'},
       yaxis2:{title:'舆论指标',overlaying:'y',side:'right',anchor:'x',showgrid:false},
       yaxis3:{title:'累计 AR',overlaying:'y',side:'right',anchor:'free',position:1,tickformat:'.0%',showgrid:false}});
    const cc = model.ccf[hl];
    draw('ccf',[trace(cc.eod_ar,'lag','correlation','收盘信号 → AR',palette[0],{mode:'lines+markers'}),
      trace(cc.pre_gap,'lag','correlation','盘前信号 → 跳空',palette[1],{mode:'lines+markers'}),
      trace(cc.pre_ar,'lag','correlation','盘前信号 → AR',palette[2])],{xaxis:{...layout.xaxis,title:'滞后 k（交易日）',dtick:3}});
    const gg = model.granger;
    draw('granger',['signal_to_target','target_to_signal'].map((dir,i)=>trace(gg.filter(r=>r.direction===dir),'lag','p_value_holm',
       i === 0 ? '舆论 → AR' : 'AR → 舆论',palette[i],{mode:'lines+markers'})),
       {xaxis:{...layout.xaxis,dtick:1,title:'滞后阶数（日）'},yaxis:{...layout.yaxis,title:'Holm 校正 p'},
        shapes:[{type:'line',x0:0,x1:1,xref:'paper',y0:.05,y1:.05,line:{dash:'dot',color:'#fdb967'}}]});
    draw('car',Object.entries(model.event_study).flatMap(([name,rows],i)=>{
      const color=palette[i%palette.length];
      const hasCI=rows.some(r=>r.ci_low!==null);
      const t=trace(rows,'relative_day','mean_car',name,color,{visible:i<4?true:'legendonly'});
      if(!hasCI) return [t];
      const upper=rows.map(r=>r.ci_high===null ? null : r.ci_high-r.mean_car);
      const lower=rows.map(r=>r.ci_low===null ? null : r.mean_car-r.ci_low);
      // 非对称错误线可能在偏态样本中不包住均值；用区间作为 hover 保留其真实取值。
      t.customdata=rows.map(r=>[r.ci_low,r.ci_high,r.n]);
      t.hovertemplate='%{y:.2%}<br>95% CI [%{customdata[0]:.2%}, %{customdata[1]:.2%}]<br>事件日=%{customdata[2]}';
      t.error_y={type:'data',symmetric:false,array:upper.map(v=>v===null?null:Math.max(0,v)),arrayminus:lower.map(v=>v===null?null:Math.max(0,v)),color,width:2,thickness:1}; return [t];
    }),{xaxis:{...layout.xaxis,title:'相对事件日'},yaxis:{...layout.yaxis,tickformat:'.1%',title:'累计异常收益'}});
    const lp = model.local_projections;
    draw('lp',[...band(lp,'horizon'),trace(lp,'horizon','coefficient','情绪冲击系数',palette[0],{mode:'lines+markers'})],
      {xaxis:{...layout.xaxis,title:'预测窗口 h（交易日）',dtick:1},yaxis:{...layout.yaxis,title:'系数',tickformat:'.2%'}});
  }
  for (const id of ['universe','clock','decay']) document.getElementById(id).addEventListener('change',render);
  render();
}
"""


def _html(data: dict[str, Any]) -> str:
    meta = data["meta"]
    # 防止外部新闻标题中的脚本闭合标签改变 HTML 的解析边界。
    embedded = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    diagnostic = "".join(f"<li>{escape(line)}</li>" for line in data["diagnosis"])
    walk = [("model", "模型"), ("horizon", "预测日"), ("n", "样本数"), ("ic", "IC"), ("rank_ic", "Rank IC"),
            ("direction_accuracy", "方向胜率"), ("long_short_net", "多空净收益"), ("long_only_net", "多头净收益"),
            ("long_short_trades", "多空笔数"), ("long_only_trades", "多头笔数")]
    vol = [("target", "目标"), ("horizon", "预测日"), ("n", "样本数"), ("delta_r2", "增量 R²"),
           ("buzz_p", "声量 p"), ("dispersion_p", "分歧 p"), ("joint_p", "联合 p"), ("joint_p_holm", "联合 Holm p")]
    granger = [("direction", "方向"), ("lag", "滞后"), ("p_value", "p 值"), ("p_value_holm", "Holm p 值"), ("n", "样本数")]
    inference = ""
    for key, title in (("filtered_weighted", "过滤复盘 × 新颖度／声量／来源加权"), ("all", "全量评分事件 · 等权")):
        block = data["analysis"][key]
        inference += (f"<h3>{title} · {block['event_count']} 簇</h3>" +
                      _table(block["walk_forward"], walk, {"direction_accuracy", "long_short_net", "long_only_net"}) +
                      "<h3>波动率检验 · OLS-HAC</h3>" + _table(block["volatility"], vol) +
                      "<details><summary>双向 Granger p 值</summary>" + _table(block["granger"], granger) + "</details>")
    cal = [("model_a", "模型 A"), ("model_b", "模型 B"), ("n", "重叠"), ("spearman", "Spearman ρ"), ("mae", "MAE"),
           ("mean_a", "A 均值"), ("mean_b", "B 均值"), ("mean_bias_b_minus_a", "均值差 B−A"),
           ("sd_a", "A 标准差"), ("sd_b", "B 标准差"), ("sd_bias_b_minus_a", "标准差差 B−A")]
    events = _table(data["events"], [("trade_session_date", "生效日"), ("session_bucket", "时段"), ("category", "类型"),
                                      ("representative_headline", "标题"), ("is_retrospective", "复盘")])
    reference = data["full_sample_reference_only"]
    description = escape(json.dumps(reference["coefficients"], ensure_ascii=False, allow_nan=False))
    start, end = str(meta["start"])[:10], str(meta["end"])[:10]
    mode = "历史文本回放" if meta["availability"] == "event" else "按评分入库时间延迟"
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>NVDA 舆情研究实验室</title><style>{CSS}</style><script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script></head>
<body><main><header><div class="eyebrow">NVDA / SENTIMENT RESEARCH</div><h1>NVDA 舆情研究实验室</h1><div class="muted">{start} → {end} ｜ {mode} ｜ 取样与时点限制见下</div></header>
<div class="cards"><div class="card">交易日<b>{meta['sessions']}</b></div><div class="card">有效事件簇<b>{meta['events_available']} / {meta['events_in_db']}</b></div><div class="card">模型评分条数<b>{meta['score_rows']}</b></div><div class="card">校准集 ID 数<b>{meta['calibration_ids']}</b></div></div>
<section class="diagnosis"><h2>研究诊断</h2><ul>{diagnostic}</ul></section>
<p id="offline" class="notice" hidden>未加载 Plotly CDN：图表暂不可用。下方表格和诊断仍可阅读；联网后刷新即可。</p><noscript><p class="notice">JavaScript 已关闭；下方表格仍可阅读。</p></noscript>
<section><h2>股价、累计超额收益与舆论</h2><label>事件口径 <select id="universe"><option value="filtered_weighted">过滤加权</option><option value="all">全量等权</option></select></label>
<label>时点 <select id="clock"><option value="eod_all">收盘</option><option value="pre_market">盘前</option></select></label>
<label>半衰期 <select id="decay"><option>1</option><option selected>3</option><option>5</option></select></label>
<div class="chart widechart" id="timeline"></div><small>重大事件仅作回看注释。半衰期选项影响时间线及 CCF，其余研究固定使用 3 日半衰期。</small></section>
<div class="grid"><section><h2>领先滞后 · CCF</h2><div class="chart" id="ccf"></div><small>负 k 表示价格领先。收盘信号 k=0 仅描述同日关联，不是预测。</small></section>
<section><h2>双向 Granger</h2><div class="chart" id="granger"></div><small>条件预测关系不等于经济因果；未通过连续样本检查则留空。</small></section>
<section><h2>分组事件研究 · CAR[-5,+10]</h2><div class="chart" id="car"></div><small>事件日去重、完整窗、16 个交易日同区块重抽样。误差线与悬浮数值展示逐期 95% CI；区块少时不画区间。</small></section>
<section><h2>Jordà 局部投影</h2><div class="chart" id="lp"></div><small>未来累计 AR，控制当日/滞后一日 AR 与声量；95% Newey–West HAC 点区间（非同时区间）。</small></section></div>
<section><h2>样本外收益与波动率</h2><small>AR 预测用 T+1 至 T+h 收盘收益；交易模拟为 T+1 开盘至 T+h 收盘的实际 NVDA 复权价格收益。每笔 $10,000 固定名义本金、无重叠、双边佣金 36 bps；不含滑点、融资、借券或印花税。不等同可执行报价。波动率为未来逐日指标平均，增量 R² 对比仅含当日同类指标的基线；不是 GARCH 拟合。</small>{inference}</section>
<section><h2>三模型校准一致性</h2><small>下表仅描述整个重叠校准集；用于去偏的均值和标准差只从对应信号时点以前的已知评分拟合。</small>{_table(data['calibration'],cal)}</section>
<section><h2>重大事件与方法限制</h2>{events}<p class="muted">研究库为 {meta['events_in_db']} 个代表性事件簇的样本，不是全部新闻。Finnhub 单次查询约有 250 条硬上限，热门月份曾有单日查询触顶，因此高声量日的 Buzz 计数可能被截断而低估。</p><p class="muted">完整成员发布时间无法核验的数据库事件簇：{meta['clusters_with_unverified_member_times']}。若缺少原文，采用契约中全簇可用时间；回放不代表实盘。全样本 OLS 只作参照（n={reference['n']}）：{description}。</p></section>
</main><script id="dataset" type="application/json">{embedded}</script><script>{JS}</script></body></html>'''


def write_outputs(metrics: dict[str, object], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    clean = json_safe(metrics)
    json_path = output_dir / "metrics_summary.json"
    html_path = output_dir / "nvda_sentiment_report.html"
    json_path.write_text(json.dumps(clean, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    html_path.write_text(_html(clean), encoding="utf-8")
    return json_path, html_path
