"""生成自包含财务研究报告与可机读结果。"""

from __future__ import annotations

import json
from math import isfinite
from pathlib import Path
from typing import Any

import numpy as np


def finite_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: finite_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite_data(item) for item in value]
    if isinstance(value, np.generic):
        return finite_data(value.item())
    if isinstance(value, float) and not isfinite(value):
        return None
    return value


def write_report(results: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "panel_metrics_summary.json"
    html_path = output_dir / "panel_sentiment_report.html"
    payload = json.dumps(finite_data(results), ensure_ascii=False, allow_nan=False, indent=2)
    json_path.write_text(payload + "\n", encoding="utf-8")
    # 评分文本不可成为 HTML；转义小于号，防止提前结束内嵌 JSON 的 script。
    html_path.write_text(TEMPLATE.replace("__DATA__", payload.replace("<", "\\u003c"), 1), encoding="utf-8")
    return json_path, html_path


TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI 半导体 · 六股舆情面板</title><style>
:root{color-scheme:dark;--bg:#0b111c;--pane:#121b2b;--line:#24344d;--ink:#e4ecf7;--muted:#a9b9cf;--green:#59dfb5;--red:#ff9a9a;--blue:#80afff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,sans-serif}
main{max-width:1360px;margin:auto;padding:24px}header,section{padding:20px;background:var(--pane);border:1px solid var(--line);border-radius:12px;margin:0 0 16px}
h1,h2,h3{line-height:1.2;margin:0 0 12px}h3{margin-top:20px}p{margin:8px 0;color:var(--muted)}.eyebrow{font-weight:700;letter-spacing:2px;color:var(--blue)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}.card{border:1px solid var(--line);border-radius:9px;padding:12px}
.good{color:var(--green)}.bad{color:var(--red)}label{display:inline-block;margin:4px 16px 4px 0}select,input{background:var(--bg);color:var(--ink);font:inherit;border:1px solid var(--line);border-radius:6px;padding:4px 8px}input{max-width:100%}
.table{overflow:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;white-space:nowrap}td,th{text-align:right;padding:7px 10px;border-bottom:1px solid var(--line)}td:first-child,th:first-child{text-align:left}th{color:var(--muted);font-size:13px}td.up{background:#123733;color:var(--green)}td.down{background:#392531;color:var(--red)}
details{margin:12px 0}summary{cursor:pointer;color:var(--blue)}.plot{overflow-x:auto}.plot svg{width:100%;min-width:620px;display:block}svg text{fill:var(--ink);font-size:13px}a{color:var(--blue)}
@media(max-width:640px){main{padding:10px}header,section{padding:12px}h1{font-size:24px}}
</style></head><body><main>
<header><div class="eyebrow">事件研究 · 六股面板</div><h1>AI 半导体舆情与超额收益</h1><p id="meta"></p><div id="decision"></div><label>分析时钟 <select id="clock"><option value="replay">离线事件回放</option><option value="scored">实际评分可用时点</option></select></label></header>
<section><h2>Go / No-Go 判定清单</h2><p id="coverage"></p><div id="checks" class="grid"></div></section>
<section><h2>H1 / H2 · 纯事件后漂移</h2><p>分开展示事件前至 T 日（−5…0）、当天（0）和纯事件后（+1…+5、+1…+10、+6…+10）的累计异常收益。置信区间为 95%，双侧 p 值按视角做 Holm 校正。</p><label>类别 <select id="category"></select></label><div id="drift-chart" class="plot"></div><div id="drift"></div><h3>六股 × 事件类别</h3><label>窗口 <select id="window"></select></label><div id="matrix"></div></section>
<section><h2>H3 · 舆情 × 技术风控</h2><p>信号日收盘判定，下个交易日开盘买入，持有第 5 / 10 个交易日收盘卖出。每股同时最多一笔，各股可同时持仓；每笔名义本金 $10,000，双边合计扣 $36。回撤和夏普按六个资金分仓每日盯市。</p><div id="veto"></div><h3>分股票与被否决机会</h3><label>持有期与策略 <select id="policy"></select></label><div id="veto-detail"></div></section>
<section><h2>H4 · 固定效应局部投影与样本外预测</h2><p>LP 控制五项技术变量，按股去均值；标准误先按交易日合并各股得分，再做 Bartlett 日度 HAC（滞后 = 持有期）。样本外预测按整日扩窗，仅用首个测试日前已到期标签，IC / Rank IC 为按日计算后等权平均。</p><div id="lp-chart" class="plot"></div><div id="lp"></div><h3>Walk-Forward</h3><div id="wf"></div></section>
<section><h2>跨股多模型校准</h2><p>配对比较同一事件的模型分值，用此前同时可见的重叠评分估计模型加性偏差（每个模型对至少 5 条）。当前事件不进入自身的校准集；表格列出实际重叠样本，不承诺恰好 95 条。</p><label>按股票、簇 ID 或标题过滤 <input id="search" type="search"></label><div id="calibration"></div></section>
<section><h2>方法与局限</h2><ul>
<li>事件回放假定事件发布时具有事后生成的模型评分，仅为研究对照。实际时点以首条非复盘评分和事件可用时刻中较晚者决定首个可用开盘，并仅合并该开盘前已出现的评分；盘中/盘后信号顺延。H1/H2 普通类别的回放以原事件交易日为锚，严格模式与极端类以信号日为锚，H3/H4 仅用可用信号。历史分位不使用当日自身或未来事件。</li>
<li>使用过去 60 个交易日对 SMH 和 QQQ 拟合滞后 Beta；作为样本期平均效应，CAR/LP 无法排除同期催化与内生性。跨股交易日区块有放回重抽，同日各股同步；有限数据、区块长度与事件窗口重叠仍可能影响推断。</li>
<li>新闻含供应商截断风险和事后精选样本，缺少资讯不等于无事件；复盘过滤、类别和情绪受模型误差、模型知识截止与后见影响。实际打分时钟不是原始行情与新闻的逐时可见快照。</li>
<li>被否决机会按各否决策略当时的可开仓状态逐笔重算；因拒绝后本金空闲，反事实窗口可能重叠，不可将其损益简单叠加为实际获利。回测未计滑点、冲击、税费或融资成本。</li>
<li>样本外指标为固定模型规格的探索性比较；上市/ADR 制度、板块选择、有限日期与模型选择限制外推。空值代表缺样、无有效估计或退化，不视为零。Go 仅授权进一步验证，不是部署或交易建议。</li>
</ul></section></main>
<script type="application/json" id="panel-data">__DATA__</script>
<script>
"use strict";
const el = id => document.getElementById(id);
const data = JSON.parse(el("panel-data").textContent);
const esc = v => String(v ?? "—").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const number = (v,n=3) => v == null ? "—" : v.toFixed(n);
const pct = (v,n=2) => v == null ? "—" : (100*v).toFixed(n)+"%";
const money = v => v == null ? "—" : new Intl.NumberFormat("en-US", {style:"currency",currency:"USD",maximumFractionDigits:0}).format(v);
const table = (headers, rows) => `<div class="table"><table><thead><tr>${headers.map(h=>`<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(c=>`<td${Array.isArray(c) ? ` class="${c[1]}"` : ""}>${esc(Array.isArray(c)?c[0]:c)}</td>`).join("")}</tr>`).join("")}</tbody></table>${rows.length ? "" : "<p>无可用观测</p>"}</div>`;
const opts = (id, options) => {const old=el(id).value;el(id).innerHTML=options.map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join("");if(options.some(([k])=>k===old))el(id).value=old;};
const windows = {pre_5_0:"−5…0",d0:"0",post_1_5:"+1…+5",post_1_10:"+1…+10",post_6_10:"+6…+10"};
const scopes = ["All-6","Leave-NVDA-Out"];
const post = ["post_1_5","post_1_10","post_6_10"];
const status = v => `<strong class="${v==="Go" ? "good":"bad"}">${esc(v)}</strong>`;
el("meta").textContent=`${data.symbols.join(" / ")} │ ${data.first_date} → ${data.last_date} │ ${data.trading_days} 个交易日 │ ${data.clusters} 个事件簇 / ${data.scores} 条评分`;
el("decision").innerHTML=`路线 2 · ${status(data.route_2)}<p>${esc(data.route_2_criterion)}</p>`;
opts("window",post.map(w=>[w,windows[w]]));
function plot(rows, title) {
  const available=rows.filter(r=>r.value!=null);
  if (!available.length) return "<p>该视角暂无可计算效应。</p>";
  const vmax=Math.max(.001,...available.flatMap(r=>[Math.abs(r.value),Math.abs(r.low??0),Math.abs(r.high??0)]))*1.12;
  const x=v=>420+v/vmax*225, height=35*rows.length+30;
  return `<svg viewBox="0 0 700 ${height}" role="img" aria-label="${esc(title)}"><path d="M420 5V${height-22}" stroke="#63718a"/>${rows.map((r,i)=>{const y=21+i*35, color=r.alt?"#59dfb5":"#80afff";return `<text x="10" y="${y+4}">${esc(r.label)}</text>${r.value==null ? `<text x="190" y="${y+4}">无估计</text>` : `${r.low!=null ? `<path d="M${x(r.low)} ${y}H${x(r.high)}" stroke="${color}" stroke-width="2"/>`:""}<circle cx="${x(r.value)}" cy="${y}" r="5" fill="${color}"><title>${pct(r.value)} (${pct(r.low)}, ${pct(r.high)})</title></circle>`}`;}).join("")}<text x="185" y="${height-4}">${pct(-vmax)}</text><text x="410" y="${height-4}">0%</text><text x="615" y="${height-4}">${pct(vmax)}</text></svg>`;
}
function policy(r) {return `${r.horizon}d · ${r.strategy}`;}
const tradeFields=["交易数","净损益","收益累加","单笔均值","胜率","最大回撤","年化夏普","盈亏比","否决数","否决均值","否决胜率"];
const tradeRow=r=>[r.trades,money(r.net_pnl_usd),pct(r.net_return_sum),pct(r.mean_net_return),pct(r.win_rate),pct(r.max_drawdown),number(r.sharpe,2),number(r.win_loss_ratio,2),r.rejected_count,pct(r.rejected_mean_net_return),pct(r.rejected_win_rate)];
function result(){return data[el("clock").value];}
function drift(){
  const cat=el("category").value, win=el("window").value, all=result().event_study;
  const compare=all.filter(r=>r.category===cat && scopes.includes(r.scope));
  el("drift-chart").innerHTML=plot(post.flatMap(w=>scopes.map(scope=>compare.find(r=>r.scope===scope&&r.window===w)).filter(Boolean).map(r=>({label:`${windows[r.window]} · ${r.scope}`,value:r.mean_car,low:r.ci_low,high:r.ci_high,alt:r.scope!=="All-6"}))),"全面板与剔除 NVDA 的纯事件后漂移");
  el("drift").innerHTML=table(["视角","窗口","事件/日期/股","CAR","95% CI","p","Holm p"],compare.map(r=>[r.scope,windows[r.window],`${r.n_events} / ${r.n_dates} / ${r.n_symbols}`,pct(r.mean_car),`${pct(r.ci_low)} ~ ${pct(r.ci_high)}`,number(r.p),number(r.p_holm)]));
  const cats=[...new Set(all.map(r=>r.category))];
  el("matrix").innerHTML=table(["股票",...cats],data.symbols.map(s=>[s,...cats.map(c=>{const r=all.find(x=>x.scope===s&&x.category===c&&x.window===win);return !r||r.mean_car==null?"—":[`${pct(r.mean_car)} · n=${r.n_dates}`,r.mean_car>0?"up":r.mean_car<0?"down":""];})]));
}
function vetoDetail(){
  const r=result().veto_backtest.find(x=>policy(x)===el("policy").value);
  if(!r)return;
  el("veto-detail").innerHTML=table(["股票",...tradeFields],r.by_symbol.map(x=>[x.symbol,...tradeRow(x)]))+`<details><summary>被否决交易明细（${r.rejected_count} 笔）</summary>${table(["股票","信号日","入场日","出场日","否决因子","事后净收益"],r.rejected_trades.map(t=>[t.symbol,t.signal_date,t.entry_date,t.exit_date,t.reason,pct(t.net_return)]))}</details>`;
}
function calibration(){
  const query=el("search").value.trim().toLowerCase();
  const models=[...new Set(data.calibration.flatMap(r=>Object.keys(r.scores)))].sort();
  const rows=data.calibration.filter(r=>`${r.symbol} ${r.cluster_id} ${r.headline}`.toLowerCase().includes(query));
  el("calibration").innerHTML=`<p>${rows.length} / ${data.calibration_count} 条共同评分事件</p>`+table(["股票","日期","簇 ID",...models,"标题"],rows.map(r=>[r.symbol,r.event_date,r.cluster_id,...models.map(m=>number(r.scores[m])),r.headline]));
}
function render(){
  const r=result();
  el("coverage").textContent=`有效评分簇 ${r.available_clusters}；正权重事件 ${r.weighted_clusters}，覆盖 ${r.eligible_cluster_symbols} 股。重抽 ${data.bootstrap.draws} 次，每区块 ${data.bootstrap.block_trading_days} 个交易日。`;
  el("checks").innerHTML=Object.entries(r.checks).map(([k,v])=>`<article class="card"><h3>${esc(k)} · ${status(v.decision)}</h3><p>${esc(v.criterion)}</p></article>`).join("");
  opts("category",[...new Set(r.event_study.map(x=>x.category))].map(k=>[k,k]));
  opts("policy",r.veto_backtest.map(x=>[policy(x),policy(x)]));
  el("veto").innerHTML=table(["持有期 / 策略",...tradeFields],r.veto_backtest.map(x=>[policy(x),...tradeRow(x)]));
  el("lp-chart").innerHTML=plot(r.local_projections.map(x=>({label:`${x.horizon} 日`,value:x.coef,low:x.ci_low,high:x.ci_high})),"局部投影：单位情绪冲击及 95% 置信区间");
  el("lp").innerHTML=table(["持有期","观测 / 日期","单位冲击系数","标准误","95% CI","Holm p"],r.local_projections.map(x=>[`${x.horizon} 日`,`${x.n} / ${x.n_dates}`,pct(x.coef),pct(x.se),`${pct(x.ci_low)} ~ ${pct(x.ci_high)}`,number(x.p_holm)]));
  el("wf").innerHTML=table(["持有期","模型","特征集","可计 IC 日 / OOS 日","IC","Rank IC","方向胜率","ΔIC","ΔRank IC","Δ胜率"],r.walk_forward.map(x=>{const b=r.walk_forward.find(y=>y.model===x.model&&y.horizon===x.horizon&&y.features==="Tech-Only");const d=k=>x.features==="Tech-Only"||x[k]==null||b[k]==null?null:x[k]-b[k];return [x.horizon,x.model,x.features,`${x.ic_dates} / ${x.n_dates}`,number(x.ic),number(x.rank_ic),pct(x.direction_accuracy),number(d("ic")),number(d("rank_ic")),pct(d("direction_accuracy"))];}));
  drift();vetoDetail();
}
el("clock").addEventListener("change",render);el("category").addEventListener("change",drift);el("window").addEventListener("change",drift);el("policy").addEventListener("change",vetoDetail);el("search").addEventListener("input",calibration);
render();calibration();
</script></body></html>
"""
