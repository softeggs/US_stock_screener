import { GenericConfig } from '../registry'
import type { RuleConfigProps } from '../types'
export default function ConfigPanel(props: RuleConfigProps) {
  return <div className="space-y-3"><p className="text-sm text-slate-400">金叉模式仅提示金叉预判或确认；全方向包含活跃死叉。不会改变看盘指标卡。</p><GenericConfig {...props} /></div>
}
