import type { RuleConfigProps, RuleValue } from '../types'

type ExitMode = 'fixed' | 'trailing_1p' | 'trailing_3p'

const EXIT_MODES: Array<{ id: ExitMode; title: string; badge?: string; desc: string }> = [
  {
    id: 'fixed',
    title: '固定止损止盈',
    desc: '按固定止损与固定目标离场，操作简单但无法吃满大波段。',
  },
  {
    id: 'trailing_1p',
    title: '一参数追踪止损',
    desc: '仅设回吐幅度，随新高/新低移动止损，让利润奔跑但易被震荡洗出。',
  },
  {
    id: 'trailing_3p',
    title: '三参数追踪止损',
    badge: '推荐',
    desc: '止损线与目标线之间过滤震荡，突破目标线后按最高浮盈比例预留利润。',
  },
]

const PRESETS: Array<{ id: string; title: string; badge?: string; params: Record<string, RuleValue> }> = [
  {
    id: 'plan_b',
    title: '方案 B · 稳健短波段',
    badge: '推荐',
    params: {
      interval: '1h',
      direction: 'long_only',
      sync_window: 1,
      require_daily_trend: true,
      require_qqq_bull: true,
      exit_mode: 'trailing_3p',
      stop_pct: 3.0,
      target_pct: 6.0,
      retain_profit_pct: 70.0,
      emit_exit_signals: true,
    },
  },
  {
    id: 'both_gated',
    title: '双向共振（抄底+逃顶）',
    params: {
      interval: '1h',
      direction: 'both',
      sync_window: 1,
      require_daily_trend: true,
      require_qqq_bull: true,
      exit_mode: 'trailing_3p',
      stop_pct: 3.0,
      target_pct: 6.0,
      retain_profit_pct: 70.0,
      emit_exit_signals: true,
    },
  },
  {
    id: 'daily_top',
    title: '日线逃顶减仓警示',
    params: {
      interval: '1d',
      direction: 'short_only',
      sync_window: 1,
      require_daily_trend: false,
      require_qqq_bull: false,
      exit_mode: 'trailing_3p',
      stop_pct: 5.0,
      target_pct: 10.0,
      retain_profit_pct: 70.0,
      emit_exit_signals: true,
    },
  },
]

export default function ConfigPanel({ draft, change }: RuleConfigProps) {
  const num = (key: string, fallback: number) => {
    const v = draft.params[key]
    return typeof v === 'number' && Number.isFinite(v) ? v : fallback
  }
  const str = (key: string, fallback: string) => {
    const v = draft.params[key]
    return typeof v === 'string' ? v : fallback
  }
  const bool = (key: string, fallback: boolean) => {
    const v = draft.params[key]
    return typeof v === 'boolean' ? v : fallback
  }
  const patch = (key: string, next: RuleValue) => change({ ...draft, params: { ...draft.params, [key]: next } })
  const applyPreset = (params: Record<string, RuleValue>) => change({ ...draft, params: { ...draft.params, ...params } })

  const exitMode = (str('exit_mode', 'trailing_3p') as ExitMode)
  const stopPct = num('stop_pct', 3.0)
  const targetPct = num('target_pct', 6.0)
  const trailPct = num('trail_pct', 1.5)
  const retainPct = num('retain_profit_pct', 70.0)
  const rrRatio = stopPct > 0 ? targetPct / stopPct : 0
  const emitExit = bool('emit_exit_signals', true)
  const requireDailyTrend = bool('require_daily_trend', true)
  const requireQqqBull = bool('require_qqq_bull', true)
  const excludeNewLowBar = bool('exclude_new_low_bar', false)
  const newLowLookback = num('new_low_lookback', 20)
  const confirmBreakPrevHigh = bool('confirm_break_prev_high', false)
  const macdCooldownDays = num('macd_pos_bear_cross_cooldown_days', 0)

  return (
    <div className="space-y-4">
      <section className="space-y-2 rounded-xl border border-[#beb3ff]/25 bg-[#beb3ff]/[0.06] p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-slate-100">快捷方案预设（仅填入草稿，不自动保存）</h3>
        </div>
        <div className="flex flex-wrap gap-2">
          {PRESETS.map(p => (
            <button
              key={p.id}
              type="button"
              className="button !py-1.5 text-xs"
              onClick={() => applyPreset(p.params)}
            >
              <span>{p.title}</span>
              {p.badge && (
                <span className="ml-1 rounded-full bg-emerald-400/20 px-1.5 py-0.5 text-[10px] text-emerald-200">{p.badge}</span>
              )}
            </button>
          ))}
        </div>
      </section>

      <section className="space-y-2.5 rounded-xl border border-white/[0.08] bg-black/20 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-slate-100">1. 大周期顺势与大盘门控（方案 B 核心）</h3>
          <span className="text-xs text-slate-400">仅过滤抄底多单，不影响逃顶减仓提醒</span>
        </div>
        <div className="grid gap-2.5 sm:grid-cols-2">
          <label className="flex items-start gap-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-2.5 text-xs text-slate-200">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={requireDailyTrend}
              onChange={e => patch('require_daily_trend', e.target.checked)}
            />
            <span>
              <strong>个股前一日日线知行多头</strong>
              <span className="mt-0.5 block text-slate-400">要求白线 ≥ 黄线 且 收盘 ≥ 黄线，避免在下降趋势中接飞刀。</span>
            </span>
          </label>
          <label className="flex items-start gap-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-2.5 text-xs text-slate-200">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={requireQqqBull}
              onChange={e => patch('require_qqq_bull', e.target.checked)}
            />
            <span>
              <strong>大盘 QQQ 前一日收盘 &gt; MA50</strong>
              <span className="mt-0.5 block text-slate-400">大盘转弱或缺失基准数据时自动拦截多单开仓提醒。</span>
            </span>
          </label>
        </div>
        <p className="text-xs text-slate-400">
          方案 B 默认口径（1h + 双门控 + 3%/6%/70% 三参数追踪）：14 只科技股约每周 1~2 次、均持 ~5 个交易日，仅本地观察参考。
        </p>
      </section>

      <section className="space-y-2.5 rounded-xl border border-white/[0.08] bg-black/20 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-slate-100">2. BOLL + RSI 入场共振参数</h3>
          <span className="text-xs text-slate-400">主图收复布林上下轨 + 副图 RSI 回到盘整带</span>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <label className="grid gap-1 text-xs text-slate-300">
            <span>执行周期</span>
            <select className="input !py-1.5 text-sm" value={str('interval', '1h')} onChange={e => patch('interval', e.target.value)}>
              <option value="1h">1h（默认推荐）</option>
              <option value="1d">1d（波段低频）</option>
              <option value="15m">15m（高频噪音高）</option>
            </select>
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>观察方向</span>
            <select className="input !py-1.5 text-sm" value={str('direction', 'long_only')} onChange={e => patch('direction', e.target.value)}>
              <option value="long_only">仅抄底多头（方案 B 默认）</option>
              <option value="both">双向（抄底 + 逃顶）</option>
              <option value="short_only">仅逃顶空头</option>
            </select>
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>共振同步窗口（柱）</span>
            <select className="input !py-1.5 text-sm" value={String(num('sync_window', 1))} onChange={e => patch('sync_window', Number(e.target.value))}>
              <option value="1">1 柱（严格同柱共振）</option>
              <option value="2">2 柱（放宽窗口）</option>
              <option value="3">3 柱（宽松窗口）</option>
            </select>
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>布林周期</span>
            <input type="number" className="input !py-1.5 text-sm" min={10} max={60} step={1} value={num('boll_period', 20)} onChange={e => patch('boll_period', Number(e.target.value))} />
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>布林标准差</span>
            <input type="number" className="input !py-1.5 text-sm" min={1.0} max={3.5} step={0.1} value={num('boll_std', 2.0)} onChange={e => patch('boll_std', Number(e.target.value))} />
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>RSI 周期</span>
            <input type="number" className="input !py-1.5 text-sm" min={6} max={28} step={1} value={num('rsi_period', 14)} onChange={e => patch('rsi_period', Number(e.target.value))} />
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>RSI 下沿（抄底上穿线）</span>
            <input type="number" className="input !py-1.5 text-sm" min={20} max={49} step={1} value={num('rsi_low', 40)} onChange={e => patch('rsi_low', Number(e.target.value))} />
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>RSI 上沿（逃顶下穿线）</span>
            <input type="number" className="input !py-1.5 text-sm" min={51} max={80} step={1} value={num('rsi_high', 60)} onChange={e => patch('rsi_high', Number(e.target.value))} />
          </label>
          <label className="grid gap-1 text-xs text-slate-300">
            <span>提示有效柱数</span>
            <input type="number" className="input !py-1.5 text-sm" min={1} max={12} step={1} value={num('max_bar_age_bars', 4)} onChange={e => patch('max_bar_age_bars', Number(e.target.value))} />
          </label>
        </div>
      </section>

      <section className="space-y-2.5 rounded-xl border border-white/[0.08] bg-black/20 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-slate-100">2.5 正向增强过滤开关（实证可选 · 默认全关）</h3>
          <span className="text-xs text-slate-400">不影响第 3 节既有止损方案，开启前建议先试扫</span>
        </div>
        <div className="grid gap-2.5 sm:grid-cols-2">
          <label className="flex items-start gap-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-2.5 text-xs text-slate-200">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={excludeNewLowBar}
              onChange={e => patch('exclude_new_low_bar', e.target.checked)}
            />
            <span>
              <strong>剔除信号柱创前 N 柱新低</strong>
              <span className="mt-0.5 block text-slate-400">过滤尚未止跌的接飞刀柱（实证 core13 PF 1.94→2.35）。</span>
            </span>
          </label>
          <label className="grid gap-1 rounded-lg border border-white/[0.06] bg-white/[0.02] p-2.5 text-xs text-slate-300">
            <span>新低回看柱数（N）</span>
            <input
              type="number"
              className="input !py-1.5 text-sm"
              min={5}
              max={60}
              step={1}
              disabled={!excludeNewLowBar}
              value={newLowLookback}
              onChange={e => patch('new_low_lookback', Number(e.target.value))}
            />
          </label>
          <label className="flex items-start gap-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-2.5 text-xs text-slate-200">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={confirmBreakPrevHigh}
              onChange={e => patch('confirm_break_prev_high', e.target.checked)}
            />
            <span>
              <strong>次柱收盘破信号柱高点再确认</strong>
              <span className="mt-0.5 block text-slate-400">仅多头二次确认，交易频次减半但更稳（实证 all25 PF 1.93）。</span>
            </span>
          </label>
          <label className="grid gap-1 rounded-lg border border-white/[0.06] bg-white/[0.02] p-2.5 text-xs text-slate-300">
            <span>日线 MACD(DIF&gt;0) 死叉禁开多（交易日）</span>
            <input
              type="number"
              className="input !py-1.5 text-sm"
              min={0}
              max={20}
              step={1}
              value={macdCooldownDays}
              onChange={e => patch('macd_pos_bear_cross_cooldown_days', Number(e.target.value))}
            />
            <span className="text-[10.5px] text-slate-400">0 为关闭；推荐观察值 5（严禁偷看当日未收盘日线）。</span>
          </label>
        </div>
      </section>

      <section className="space-y-3 rounded-xl border border-white/[0.08] bg-black/20 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-slate-100">3. 三种出场方法配置</h3>
          {exitMode === 'fixed' && (
            <span className="rounded-full border border-sky-400/30 bg-sky-400/10 px-2.5 py-0.5 font-mono text-xs text-sky-200">
              理论盈亏比 1 : {rrRatio.toFixed(2)}
            </span>
          )}
          {exitMode === 'trailing_3p' && (
            <span className="rounded-full border border-emerald-400/30 bg-emerald-400/10 px-2.5 py-0.5 font-mono text-xs text-emerald-200">
              预留最高浮盈 {retainPct.toFixed(0)}%
            </span>
          )}
        </div>

        <div className="grid gap-2 sm:grid-cols-3">
          {EXIT_MODES.map(m => {
            const active = exitMode === m.id
            return (
              <button
                key={m.id}
                type="button"
                onClick={() => patch('exit_mode', m.id)}
                className={`rounded-xl border p-2.5 text-left transition ${
                  active
                    ? 'border-[#beb3ff]/70 bg-[#beb3ff]/15 text-slate-100'
                    : 'border-white/[0.08] bg-white/[0.02] text-slate-300 hover:border-white/20'
                }`}
              >
                <div className="flex items-center gap-2 text-sm font-medium">
                  <span>{m.title}</span>
                  {m.badge && (
                    <span className="rounded-full bg-emerald-400/20 px-1.5 py-0.5 text-[10px] text-emerald-200">{m.badge}</span>
                  )}
                </div>
                <p className="mt-1 text-xs leading-relaxed text-slate-400">{m.desc}</p>
              </button>
            )
          })}
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {exitMode !== 'trailing_1p' && (
            <label className="grid gap-1 text-xs text-slate-300">
              <span>硬止损幅度（%）</span>
              <input type="number" className="input !py-1.5 text-sm" min={0.3} max={15.0} step={0.1} value={stopPct} onChange={e => patch('stop_pct', Number(e.target.value))} />
            </label>
          )}
          {exitMode !== 'trailing_1p' && (
            <label className="grid gap-1 text-xs text-slate-300">
              <span>{exitMode === 'fixed' ? '固定止盈幅度（%）' : '目标激活线幅度（%）'}</span>
              <input type="number" className="input !py-1.5 text-sm" min={0.5} max={30.0} step={0.1} value={targetPct} onChange={e => patch('target_pct', Number(e.target.value))} />
            </label>
          )}
          {exitMode === 'trailing_1p' && (
            <label className="grid gap-1 text-xs text-slate-300">
              <span>允许回吐幅度（%）</span>
              <input type="number" className="input !py-1.5 text-sm" min={0.2} max={15.0} step={0.1} value={trailPct} onChange={e => patch('trail_pct', Number(e.target.value))} />
            </label>
          )}
          {exitMode === 'trailing_3p' && (
            <label className="grid gap-1 text-xs text-slate-300">
              <span>预留利润比例（%）</span>
              <input type="number" className="input !py-1.5 text-sm" min={30} max={95} step={1} value={retainPct} onChange={e => patch('retain_profit_pct', Number(e.target.value))} />
            </label>
          )}
        </div>

        <p className="text-xs leading-relaxed text-slate-400">
          {exitMode === 'fixed' && `公式：多单止损 = 入场 × (1 - ${stopPct}%)，止盈 = 入场 × (1 + ${targetPct}%)；空单反向计算。`}
          {exitMode === 'trailing_1p' && `公式：多单随新高将止损上移至 最高价 × (1 - ${trailPct}%)；空单随新低下移至 最低价 × (1 + ${trailPct}%)。`}
          {exitMode === 'trailing_3p' && `公式：未突破 +${targetPct}% 目标线前，仅守 -${stopPct}% 硬止损过滤震荡；突破目标线后不立即平仓，按 入场 + 最高浮盈 × ${retainPct}% 单调上移离场线（空单反向）。`}
        </p>
      </section>

      <section className="grid gap-3 rounded-xl border border-white/[0.08] bg-black/20 p-3 sm:grid-cols-2">
        <label className="flex items-center gap-2 text-sm text-slate-200">
          <input
            type="checkbox"
            checked={emitExit}
            onChange={e => patch('emit_exit_signals', e.target.checked)}
          />
          <span>同时追踪并提示出场信号（纯因果回溯）</span>
        </label>
        <label className="grid gap-1 text-xs text-slate-300">
          <span>出场追踪回溯柱数</span>
          <input
            type="number"
            className="input !py-1.5 text-sm"
            min={5}
            max={80}
            step={1}
            disabled={!emitExit}
            value={num('track_lookback_bars', 30)}
            onChange={e => patch('track_lookback_bars', Number(e.target.value))}
          />
        </label>
      </section>
    </div>
  )
}
