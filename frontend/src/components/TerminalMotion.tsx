import { useEffect, useRef, useState, useSyncExternalStore, type PointerEvent } from 'react'
import { fmt } from '../api'

const motionPreference = window.matchMedia('(prefers-reduced-motion: no-preference)')
const motionEnabled = () => motionPreference.matches
const subscribeMotion = (callback: () => void) => {
  motionPreference.addEventListener('change', callback)
  return () => motionPreference.removeEventListener('change', callback)
}

export function moveQuoteSpotlight(event: PointerEvent<HTMLDivElement>) {
  if (event.pointerType === 'touch' || !motionEnabled()) return
  const card = event.currentTarget
  const bounds = card.getBoundingClientRect()
  // 位移只作用于装饰光层，盘口文字和交互区域始终保持原位。
  card.style.setProperty('--quote-light-x', `${event.clientX - bounds.left}px`)
  card.style.setProperty('--quote-light-y', `${event.clientY - bounds.top}px`)
}

export function moveCardTilt(event: PointerEvent<HTMLElement>) {
  if (event.pointerType === 'touch' || !motionEnabled()) return
  const { currentTarget: frame, clientX, clientY } = event
  const bounds = frame.getBoundingClientRect()
  // 用固定外框测量指针，卡片旋转后也不会改变坐标基准。
  const x = Math.min(.5, Math.max(-.5, (clientX - bounds.left) / bounds.width - .5))
  const y = Math.min(.5, Math.max(-.5, (clientY - bounds.top) / bounds.height - .5))
  frame.style.setProperty('--tilt-x', x.toFixed(3))
  frame.style.setProperty('--tilt-y', y.toFixed(3))
}

export function MarketValueCount({ value }: { value: number }) {
  const animate = useSyncExternalStore(subscribeMotion, motionEnabled)
  const target = value
  const displayed = useRef(0)
  const [amount, setAmount] = useState(0)
  const [width, setWidth] = useState(0)

  useEffect(() => {
    if (!animate || target === displayed.current) {
      displayed.current = target
      setAmount(target)
      setWidth(0)
      return
    }
    // 报价更新时从屏幕上已显示的数值起步，避免刷新时反复从零跳起。
    const start = displayed.current
    const duration = start === 0 ? 520 : 260
    const began = performance.now()
    let frame = 0
    setWidth(fmt(start).length)
    const tick = (now: number) => {
      const progress = Math.min(1, (now - began) / duration)
      displayed.current = progress === 1 ? target : start + (target - start) * (1 - (1 - progress) ** 3)
      setAmount(displayed.current)
      if (progress < 1) frame = requestAnimationFrame(tick)
      else setWidth(0)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [animate, target])

  return <span className="terminal-count" style={{ minInlineSize: animate ? `${width ? width + 1 : 0}ch` : undefined }}>
    <span className="sr-only">${fmt(value)}</span>
    <span aria-hidden="true" className="terminal-count-reserve">${fmt(value)}</span>
    <span aria-hidden="true">${fmt(animate ? amount : value)}</span>
  </span>
}

export function ConnectedText({ label }: { label: string }) {
  const animate = useSyncExternalStore(subscribeMotion, motionEnabled)
  const [step, setStep] = useState(0)
  const length = label.length

  useEffect(() => {
    if (!animate) { setStep(length); return }
    setStep(0)
    let current = 0
    const timer = window.setInterval(() => {
      current += 1
      setStep(current)
      if (current >= length) window.clearInterval(timer)
    }, 48)
    return () => window.clearInterval(timer)
  }, [animate, label, length])

  const glyphs = '连接验证同步'
  // 固定字宽并逐字锁定，避免状态变化时推动旁边的顶栏控件。
  const text = animate ? Array.from(label, (char, index) => index < step ? char : glyphs[(index + step) % glyphs.length]).join('') : label
  return <span aria-hidden="true">{text}</span>
}
