import { BellRing, Check, ChevronRight, Clock3, RefreshCw, Wifi } from 'lucide-react'
import { type CSSProperties, type PointerEvent, useEffect, useRef, useState } from 'react'
import { moveCardTilt } from '../components/TerminalMotion'

export type DemoId = 'spotlight' | 'scroll-reveal' | 'border-beam' | 'magnetic-button'
  | 'scrollytelling' | '3d-tilt' | 'text-scramble' | 'shimmer' | 'parallax' | 'count-up'
  | 'hover-lift' | 'typewriter' | 'stagger' | 'marquee' | 'spring' | 'easing'

const quotes = [
  ['NVDA', '英伟达', '147.82', '+2.48%'],
  ['AAPL', '苹果', '226.34', '+0.62%'],
  ['MSFT', '微软', '435.19', '−0.31%'],
  ['TSLA', '特斯拉', '328.52', '+1.73%'],
] as const

const samples = [
  ['09:30', '订单已提交', '限价买入 NVDA · 20 股'],
  ['09:31', '订单待成交', '等待市场价格触及 $146.80'],
  ['09:34', '订单已成交', '已成交 20 股 · 均价 $146.80'],
] as const

const orderHistory = [
  ['NVDA · 买入 20 股', '$146.80 已成交'],
  ['AAPL · 卖出 8 股', '$226.00 已成交'],
  ['MSFT · 买入 5 股', '$432.00 待成交'],
  ['TSLA · 买入 12 股', '$325.50 已成交'],
  ['AMD · 卖出 16 股', '$153.10 已撤销'],
  ['AMZN · 买入 4 股', '$194.30 已成交'],
] as const

const volume = [22, 34, 26, 44, 36, 51, 42, 58, 46, 63, 58, 75, 63, 71, 58, 84, 73, 89, 78, 95]
const useViewTimeline = CSS.supports('(animation-timeline: view()) and (animation-range: entry)')
const useScrollTimeline = CSS.supports('(animation-timeline: scroll()) and (animation-range: 0% 100%)')
const formatCurrency = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })

function QuoteCard() {
  return (
    <span className="mg-quote">
      <span className="mg-ticker"><span className="mg-symbol">NV</span><span><strong>NVDA</strong><small>英伟达 · NASDAQ</small></span></span>
      <span className="mg-quote-value"><strong>$147.82</strong><span>+2.48%</span></span>
    </span>
  )
}

// 用固定容器测量坐标，避免卡片倾斜或按钮平移后影响指针计算。
function trackPointer(event: PointerEvent<HTMLElement>) {
  if (event.pointerType === 'touch') return
  const host = event.currentTarget
  const rect = host.getBoundingClientRect()
  const x = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width))
  const y = Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height))
  host.style.setProperty('--mg-x', (x - 0.5).toFixed(3))
  host.style.setProperty('--mg-y', (y - 0.5).toFixed(3))
  host.style.setProperty('--mg-light-x', `${x * 100}%`)
  host.style.setProperty('--mg-light-y', `${y * 100}%`)
}

function MarketRows() {
  return (
    <ul className="mg-rows mg-stagger">
      {quotes.map(([symbol, label, price, change], index) =>
        <li key={symbol} style={{ '--mg-delay': `${index * 50}ms` } as CSSProperties}>
          <span><strong>{symbol}</strong><small>{label}</small></span>
          <span><strong>${price}</strong><small className={change.startsWith('+') ? 'mg-up' : 'mg-down'}>{change}</small></span>
        </li>
      )}
    </ul>
  )
}

function OrderHistory({ reduced }: { reduced: boolean }) {
  const viewport = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const root = viewport.current
    if (!root || reduced || useViewTimeline || !('IntersectionObserver' in window)) return
    // 旧浏览器用交叉观察器触发一次淡入，滚动时无需轮询列表位置。
    const observer = new IntersectionObserver(entries => {
      for (const { target, isIntersecting } of entries) {
        if (!isIntersecting) continue
        target.classList.add('mg-visible')
        observer.unobserve(target)
      }
    }, { root, threshold: 0.3 })
    root.classList.add('mg-reveal-fallback')
    root.querySelectorAll('li').forEach(row => observer.observe(row))
    return () => observer.disconnect()
  }, [reduced])

  return (
    <div ref={viewport} className="mg-scroll" role="region" aria-label="订单历史，可滚动" tabIndex={0}>
      <div className="mg-reveal-intro"><Clock3 size={27} /><strong>汇丰订单历史</strong><span>向下滚动查看 6 笔模拟订单</span></div>
      <ul className="mg-rows mg-reveal">
        {orderHistory.map(([name, status]) => <li key={name}><strong>{name}</strong><span>{status}</span></li>)}
      </ul>
    </div>
  )
}

function OrderStory() {
  const [step, setStep] = useState(0)
  return (
    <div className="mg-scroll" role="region" aria-label="订单阶段，可滚动" tabIndex={0} onScroll={({ currentTarget }) => {
      const { scrollTop, clientHeight } = currentTarget
      setStep(Math.min(samples.length - 1, Math.round(scrollTop / clientHeight)))
    }}>
      <div className="mg-story">
        <div className="mg-story-steps">
          {samples.map(([time, title, detail]) => (
            <section key={time}><small>{time}</small><h3>{title}</h3><p>{detail}</p></section>
          ))}
        </div>
        <div className="mg-story-sticky" aria-hidden="true">
          <div className="mg-mini-card">
            <small>NVDA · 限价买入</small>
            <strong key={step} className="mg-story-status">{samples[step][1]}</strong>
            <div className="mg-progress">{samples.map(([time], index) => <i key={time} data-done={index <= step} />)}</div>
            <small>{samples[step][0]} · {step + 1} / {samples.length}</small>
          </div>
        </div>
      </div>
    </div>
  )
}

function Parallax({ reduced }: { reduced: boolean }) {
  return (
    <div className="mg-scroll mg-parallax-scroll" role="region" aria-label="视差趋势图，可滚动" tabIndex={0}
      onScroll={useScrollTimeline || reduced ? undefined : ({ currentTarget }) => {
        const { scrollTop, scrollHeight, clientHeight, style } = currentTarget
        style.setProperty('--mg-scroll-progress', String(scrollTop / Math.max(1, scrollHeight - clientHeight)))
      }}>
      <div className="mg-parallax-space">
        <div className="mg-parallax-sticky">
          <div className="mg-volume" aria-hidden="true">{volume.map((size, i) => <i key={i} style={{ height: `${size}%` }} />)}</div>
          <div className="mg-parallax-quote mg-card"><QuoteCard /></div>
        </div>
      </div>
    </div>
  )
}

function AnimatedText({ mode, reduced }: { mode: 'count' | 'scramble' | 'typewriter'; reduced: boolean }) {
  const message = 'NVDA 已触及预警价格 $147.50'
  const target = 271840
  const [progress, setProgress] = useState(reduced ? 1 : 0)
  const duration = { count: 1000, scramble: 1000, typewriter: 1500 }[mode]

  useEffect(() => {
    if (reduced) return
    let frame = 0
    let start: number | undefined
    const tick = (now: number) => {
      start ??= now
      const next = Math.min(1, (now - start) / duration)
      // 字符动效以约 14 帧更新，避免随机字符以显示器刷新率跳动。
      setProgress(mode === 'count' || next === 1 ? next : Math.floor(next * duration / 70) * 70 / duration)
      if (next < 1) frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [duration, mode, reduced])

  if (mode === 'count') {
    const final = formatCurrency.format(target)
    const value = formatCurrency.format(Math.round((1 - (1 - progress) ** 3) * target))
    return <div className="mg-card mg-metric"><small>持仓总市值 · USD</small><strong aria-label={final}><span aria-hidden="true">{value}</span></strong><span className="mg-up">今日 +$2,416</span></div>
  }
  if (mode === 'typewriter') {
    return <div className="mg-card mg-type"><small><BellRing size={16} /> 价格预警</small><strong aria-label={message}><span aria-hidden="true">{message.slice(0, Math.floor(message.length * progress))}{progress < 1 && <i />}</span></strong></div>
  }
  const status = 'HSBC CONNECTED'
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'
  const shown = Array.from(status, (char, i) =>
    char === ' ' || i < Math.floor(progress * status.length) ? char : alphabet[(i * 17 + Math.floor(progress * 43) * 13) % alphabet.length],
  ).join('')
  return (
    <div className="mg-card mg-connection">
      <small><Wifi size={16} /> 汇丰连接状态</small>
      <strong aria-label={status}><span aria-hidden="true">{shown}</span></strong>
    </div>
  )
}

function Shimmer({ reduced }: { reduced: boolean }) {
  const [done, setDone] = useState(reduced)
  useEffect(() => {
    if (reduced) return
    const timer = window.setTimeout(() => setDone(true), 1700)
    return () => window.clearTimeout(timer)
  }, [reduced])
  return (
    <div className="mg-card" role="status" aria-busy={!done}>
      {done ? <QuoteCard /> : <div className="mg-skeleton"><span className="mg-sr">行情加载中</span><i /><i /><i /></div>}
    </div>
  )
}

function Marquee() {
  return (
    <div className="mg-marquee">
      <ul className="mg-sr">{quotes.map(([symbol, , price, change]) => <li key={symbol}>{symbol} · ${price} · {change}</li>)}</ul>
      <div aria-hidden="true" className="mg-marquee-track">
        {[0, 1].map(copy => <div key={copy} className="mg-marquee-strip">
          {/* 每段加长到超过预览区宽度，切到下一段时右侧不会出现空档。 */}
          {[...quotes, ...quotes].map(([symbol, , price, change], index) =>
            <span key={index} data-repeat={index >= quotes.length}><strong>{symbol}</strong> ${price} <b className={change.startsWith('+') ? 'mg-up' : 'mg-down'}>{change}</b></span>
          )}
        </div>)}
      </div>
    </div>
  )
}

function RefreshButton({ reduced }: { reduced: boolean }) {
  const [refreshed, setRefreshed] = useState(false)
  return (
    <div className="mg-card mg-refresh-card">
      <small role="status">持仓同步 · {refreshed ? '09:36:04' : '09:35:12'}</small>
      <div className="mg-magnet-area" onPointerMove={reduced ? undefined : trackPointer}>
        <button type="button" className="mg-primary mg-magnet" onClick={() => setRefreshed(value => !value)}><RefreshCw size={16} /> 模拟刷新</button>
      </div>
    </div>
  )
}

function LiftCard() {
  const [open, setOpen] = useState(false)
  return (
    <button type="button" className="mg-lift" aria-pressed={open} onClick={() => setOpen(value => !value)}>
      <span className="mg-card"><QuoteCard /><span className="mg-lift-note">{open ? '已选中 · 自选行情' : '选择行情'} <ChevronRight size={14} /></span></span>
    </button>
  )
}

function SpringButton() {
  const [presses, setPresses] = useState(0)
  return (
    <div className="mg-card mg-spring-card">
      <span key={presses} className="mg-spring-icon" data-confirmed={presses > 0}>{presses ? <Check size={24} /> : <BellRing size={21} />}</span>
      <button type="button" className="mg-primary" onClick={() => setPresses(count => count + 1)}>{presses ? '再次确认' : '确认预警'}</button>
      <span className="mg-sr" role="status">{presses > 0 ? '已确认模拟预警' : ''}</span>
    </div>
  )
}

export function Demo({ id, reduced }: { id: DemoId; reduced: boolean }) {
  const pointer = reduced ? undefined : trackPointer
  switch (id) {
    case 'spotlight':
      return <div className="mg-card mg-spotlight" onPointerMove={pointer}><QuoteCard /></div>
    case 'scroll-reveal':
      return <OrderHistory reduced={reduced} />
    case 'border-beam':
      return <div className="mg-beam"><article className="mg-card mg-order"><small><Clock3 size={16} /> 待成交订单</small><strong>NVDA · 限价买入</strong><span>20 股 · $146.80</span></article></div>
    case 'magnetic-button':
      return <RefreshButton reduced={reduced} />
    case 'scrollytelling':
      return <OrderStory />
    case '3d-tilt':
      return <div className="mg-tilt" onPointerMove={reduced ? undefined : moveCardTilt}><article className="mg-card mg-metric"><small>NVDA · 当前持仓</small><strong>120 股</strong><span className="mg-up">浮盈 +$1,284.00</span></article></div>
    case 'text-scramble':
      return <AnimatedText mode="scramble" reduced={reduced} />
    case 'shimmer':
      return <Shimmer reduced={reduced} />
    case 'parallax':
      return <Parallax reduced={reduced} />
    case 'count-up':
      return <AnimatedText mode="count" reduced={reduced} />
    case 'hover-lift':
      return <LiftCard />
    case 'typewriter':
      return <AnimatedText mode="typewriter" reduced={reduced} />
    case 'stagger':
      return <MarketRows />
    case 'marquee':
      return <Marquee />
    case 'spring':
      return <SpringButton />
    case 'easing':
      return <div className="mg-easing">{['Linear', 'Ease Out'].map(curve => <div key={curve}><strong>{curve}</strong><div className="mg-rail" aria-hidden="true"><i><b /></i></div></div>)}</div>
  }
}
