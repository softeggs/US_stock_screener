import { useEffect, useMemo, useRef, useState } from 'react'
import { Command, Eye, EyeOff, Moon, ScanSearch, Search, Settings2, Sun, TrendingUp, X } from 'lucide-react'
import type { AppPage } from './GlassNavPill'

interface PaletteItem {
  id: string
  group: string
  label: string
  hint?: string
  icon: typeof Search
  run: () => void
}

const PAGES: Array<{ id: AppPage; label: string; hint: string }> = [
  { id: 'terminal', label: '前往：看盘主终端', hint: '行情、K 线与汇丰工作区' },
  { id: 'scanner', label: '前往：多规则批量扫描', hint: '多规则共振选股与一键图上叠加' },
  { id: 'rules', label: '前往：看盘规则', hint: '配置、草稿试扫与触发历史' },
  { id: 'rule-replay', label: '前往：历史规则分析', hint: '2+2 纯规则近两年 K 线路径回放与盈亏解读' },
  { id: 'notifications', label: '前往：通知中心', hint: '价格预警、防线与推送历史' },
  { id: 'strategy', label: '前往：实时模拟策略', hint: '宏观温度与纯净模拟沙盒' },
  { id: 'review', label: '前往：模型复盘与回测', hint: '历史验证、证据审计与归因' },
]

export default function CommandPalette({
  open,
  symbols,
  desktop,
  desktopTheme,
  colorScheme,
  privacyMode,
  onClose,
  onNavigate,
  onSelectSymbol,
  onToggleTheme,
  onTogglePrivacy,
  onToggleColorScheme,
  onOpenSettings,
}: {
  open: boolean
  symbols: string[]
  desktop: boolean
  desktopTheme: 'dark' | 'light'
  colorScheme: 'us' | 'cn'
  privacyMode: boolean
  onClose: () => void
  onNavigate: (page: AppPage) => void
  onSelectSymbol: (symbol: string) => void
  onToggleTheme: () => void
  onTogglePrivacy: () => void
  onToggleColorScheme: () => void
  onOpenSettings: () => void
}) {
  const [query, setQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (open) {
      setQuery('')
      setActiveIdx(0)
      window.setTimeout(() => inputRef.current?.focus(), 20)
    }
  }, [open])

  const items = useMemo<PaletteItem[]>(() => {
    const q = query.trim().toLowerCase()
    const upper = query.trim().toUpperCase()
    const list: PaletteItem[] = []

    const matchedSyms = symbols.filter(s => !q || s.toLowerCase().includes(q))
    for (const sym of matchedSyms.slice(0, 8)) {
      list.push({
        id: `sym:${sym}`,
        group: '标的切图',
        label: `查看 ${sym}`,
        hint: '切换到看盘主终端',
        icon: TrendingUp,
        run: () => { onSelectSymbol(sym); onClose() },
      })
    }
    if (upper && /^[A-Z0-9^][A-Z0-9.^=-]{0,14}$/.test(upper) && !symbols.includes(upper)) {
      list.push({
        id: `sym-direct:${upper}`,
        group: '标的切图',
        label: `直接打开 ${upper}`,
        hint: '切换至该代码',
        icon: TrendingUp,
        run: () => { onSelectSymbol(upper); onClose() },
      })
    }

    for (const p of PAGES) {
      if (!q || p.label.toLowerCase().includes(q) || p.hint.toLowerCase().includes(q)) {
        list.push({
          id: `page:${p.id}`,
          group: '页面导航',
          label: p.label,
          hint: p.hint,
          icon: p.id === 'scanner' ? ScanSearch : Command,
          run: () => { onNavigate(p.id); onClose() },
        })
      }
    }

    const actions: PaletteItem[] = [
      {
        id: 'act:privacy',
        group: '快捷操作',
        label: privacyMode ? '关闭防窥模式（Alt+P）' : '开启防窥模式（Alt+P）',
        hint: '隐藏持仓并磨砂遮盖主图',
        icon: privacyMode ? Eye : EyeOff,
        run: () => { onTogglePrivacy(); onClose() },
      },
      {
        id: 'act:scheme',
        group: '快捷操作',
        label: `切换配色（当前：${colorScheme === 'us' ? '美股绿涨红跌' : 'A股红涨绿跌'}）`,
        icon: Command,
        run: () => { onToggleColorScheme(); onClose() },
      },
      {
        id: 'act:settings',
        group: '快捷操作',
        label: '打开设置弹窗',
        icon: Settings2,
        run: () => { onOpenSettings(); onClose() },
      },
    ]
    if (desktop) {
      actions.unshift({
        id: 'act:theme',
        group: '快捷操作',
        label: `切换外观（当前：${desktopTheme === 'dark' ? '深色' : '浅色'}）`,
        icon: desktopTheme === 'dark' ? Sun : Moon,
        run: () => { onToggleTheme(); onClose() },
      })
    }
    for (const act of actions) {
      if (!q || act.label.toLowerCase().includes(q)) list.push(act)
    }
    return list
  }, [colorScheme, desktop, desktopTheme, onClose, onNavigate, onOpenSettings, onSelectSymbol, onToggleColorScheme, onTogglePrivacy, onToggleTheme, privacyMode, query, symbols])

  useEffect(() => {
    setActiveIdx(idx => Math.min(idx, Math.max(items.length - 1, 0)))
  }, [items.length])

  if (!open) return null

  return (
    <div
      className="fixed inset-0 z-50 grid place-items-start bg-black/55 p-4 pt-[12vh] backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="快捷指令面板"
      onClick={onClose}
    >
      <div
        className="panel w-full max-w-xl overflow-hidden !border-white/20 !bg-[#1e1e22]/95 shadow-2xl"
        onClick={e => e.stopPropagation()}
        onKeyDown={e => {
          if (e.key === 'Escape') { e.preventDefault(); onClose() }
          else if (e.key === 'ArrowDown') { e.preventDefault(); setActiveIdx(i => (i + 1) % Math.max(items.length, 1)) }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setActiveIdx(i => (i - 1 + Math.max(items.length, 1)) % Math.max(items.length, 1)) }
          else if (e.key === 'Enter' && items[activeIdx]) { e.preventDefault(); items[activeIdx].run() }
        }}
      >
        <div className="flex items-center gap-2 border-b border-white/[0.08] px-4 py-3">
          <Search size={16} className="text-[#beb3ff]" />
          <input
            ref={inputRef}
            className="w-full !border-0 !bg-transparent !p-0 text-sm text-slate-100 !shadow-none focus:!outline-none"
            value={query}
            onChange={e => { setQuery(e.target.value); setActiveIdx(0) }}
            placeholder="输入美股代码、页面名称或快捷操作…"
          />
          <button type="button" className="icon" aria-label="关闭指令面板" onClick={onClose}>
            <X size={16} />
          </button>
        </div>
        <ul className="max-h-[52vh] overflow-y-auto p-2">
          {!items.length && <li className="px-3 py-6 text-center text-xs text-slate-400">未找到匹配指令</li>}
          {items.map((item, idx) => {
            const Icon = item.icon
            const active = idx === activeIdx
            return (
              <li key={item.id}>
                <button
                  type="button"
                  onMouseEnter={() => setActiveIdx(idx)}
                  onClick={item.run}
                  className={`flex w-full items-center gap-3 rounded-xl px-3 py-2 text-left text-sm transition-colors ${active
                    ? 'bg-[#594796]/35 text-[#f4f1ff]'
                    : 'text-slate-200 hover:bg-white/[0.05]'}`}
                >
                  <Icon size={15} className="shrink-0 text-[#beb3ff]" />
                  <span className="min-w-0 flex-1 truncate">{item.label}</span>
                  {item.hint && <span className="shrink-0 text-[11px] text-slate-400">{item.hint}</span>}
                </button>
              </li>
            )
          })}
        </ul>
      </div>
    </div>
  )
}
