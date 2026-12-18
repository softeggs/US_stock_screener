import { GenericConfig } from '../registry'
import type { RuleConfigProps } from '../types'
export default function ConfigPanel(props: RuleConfigProps) {
  return <div className="space-y-3"><p className="text-sm text-amber-400">实验观察 · 默认关闭。固定上一交易日日线 → 闭合 1 小时 K 线；仅做一次确认。</p><GenericConfig {...props} /><p className="text-sm text-slate-400">1 个支撑结构点为 A1，2 个为 A2，不是二次确认。预提醒历史频次约为正式提示的 4 倍；建议保持关闭。</p></div>
}
