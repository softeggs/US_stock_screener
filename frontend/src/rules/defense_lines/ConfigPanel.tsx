import { GenericConfig } from '../registry'
import type { RuleConfigProps } from '../types'
export default function ConfigPanel(props: RuleConfigProps) {
  return <div className="space-y-3"><p className="text-sm text-amber-400">与「通知」页共用配置。启用或更改这里的选项会影响既有知行提醒通道（包括已配置的 Ras）。</p><GenericConfig {...props} /></div>
}
