import { memo } from 'react'
import { Activity, BellRing, Compass, History, Home, Plus, ScanSearch, SlidersHorizontal, type LucideIcon } from 'lucide-react'

export type AppPage = 'terminal' | 'notifications' | 'scanner' | 'strategy' | 'review' | 'rules' | 'rule-replay'

interface NavItem {
  id: AppPage | `slot-${number}`
  label: string
  icon: LucideIcon
  implemented: boolean
  hint?: string
}

// 统一页面注册表：后续新增页面只需在此追加或替换预留槽位即可接入玻璃拟态导航栏。
const NAV_ITEMS: readonly NavItem[] = [
  { id: 'terminal', label: '看盘', icon: Home, implemented: true },
  { id: 'notifications', label: '通知', icon: BellRing, implemented: true },
  { id: 'scanner', label: '扫描', icon: ScanSearch, implemented: true, hint: '多规则批量扫描与共振排序' },
  { id: 'strategy', label: '策略', icon: Activity, implemented: true, hint: '实时开盘模拟测试与宏观温度' },
  { id: 'review', label: '复盘', icon: Compass, implemented: true, hint: '模型历史验证、多版本对比与白盒归因' },
  { id: 'rules', label: '规则', icon: SlidersHorizontal, implemented: true, hint: '看盘提示规则' },
  { id: 'rule-replay', label: '回放', icon: History, implemented: true, hint: '2+2 固化纯规则近两年历史回放与盈亏分析' },
]

export default memo(function GlassNavPill({
  active,
  onChange,
  badgeCount = 0,
  ruleBadgeCount = 0,
  onReservedClick,
}: {
  active: AppPage
  onChange: (page: AppPage) => void
  badgeCount?: number
  ruleBadgeCount?: number
  onReservedClick?: (label: string) => void
}) {
  return (
    <div className="glass-nav-shell" role="navigation" aria-label="主页面导航">
      <div className="glass-nav-pill">
        {NAV_ITEMS.map(item => {
          const Icon = item.icon
          const isActive = item.implemented && active === item.id
          return (
            <button
              key={item.id}
              type="button"
              className={`glass-nav-item ${isActive ? 'active' : ''} ${item.implemented ? '' : 'placeholder'}`}
              aria-current={isActive ? 'page' : undefined}
              title={item.hint ?? item.label}
              aria-label={item.hint ?? item.label}
              onClick={() => {
                if (item.implemented) {
                  onChange(item.id as AppPage)
                } else {
                  onReservedClick?.(`${item.label}页面为预留扩展位，后续可直接接入`)
                }
              }}
            >
              <span className="relative inline-flex items-center justify-center">
                <Icon size={17} strokeWidth={isActive ? 2.2 : 1.9} />
                {item.id === 'notifications' && badgeCount > 0 && !isActive && (
                  <span className="glass-nav-badge" aria-label={`${badgeCount} 条待关注通知`}>
                    {badgeCount > 9 ? '9+' : badgeCount}
                  </span>
                )}
                {item.id === 'rules' && ruleBadgeCount > 0 && !isActive && (
                  <span className="glass-nav-badge" aria-label={`${ruleBadgeCount} 条待查看规则报警`}>
                    {ruleBadgeCount > 9 ? '9+' : ruleBadgeCount}
                  </span>
                )}
              </span>
              {isActive && <span className="glass-nav-label">{item.label}</span>}
            </button>
          )
        })}
      </div>
      <button
        type="button"
        className="glass-nav-add"
        title="预留新页面扩展入口"
        aria-label="预留新页面扩展入口"
        onClick={() => onReservedClick?.('已预留新页面扩展位，后续模块可直接挂载到此导航栏')}
      >
        <Plus size={18} strokeWidth={2} />
      </button>
    </div>
  )
})
