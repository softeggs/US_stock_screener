import { memo, useEffect, useRef } from 'react'
import { fmt } from '../api'

interface PriceFlipProps {
  value?: number | null
  digits?: number
  className?: string
}

type Direction = 'up' | 'down' | 'none'

/**
 * 逐位 3D 翻页价格组件：仅对发生变化的数位触发翻页动画，保持整体宽度稳定不抖动。
 */
export const PriceFlip = memo(function PriceFlip({ value, digits = 2, className = '' }: PriceFlipProps) {
  const formatted = fmt(value, digits)
  const prevValue = useRef<number | null | undefined>(value)
  const prevText = useRef<string>(formatted)
  const tick = useRef(0)

  let direction: Direction = 'none'
  if (
    value != null &&
    prevValue.current != null &&
    formatted !== prevText.current &&
    value !== prevValue.current
  ) {
    direction = value > prevValue.current ? 'up' : 'down'
    tick.current += 1
  }

  const previousChars = prevText.current.split('')
  const currentChars = formatted.split('')
  const currentTick = tick.current

  useEffect(() => {
    prevValue.current = value
    prevText.current = formatted
  }, [value, formatted])

  const dirClass = direction === 'up' ? 'price-flip-up' : direction === 'down' ? 'price-flip-down' : ''

  return (
    <span className={`price-flip ${dirClass} ${className}`} key={currentTick > 0 ? currentTick : 'init'}>
      {currentChars.map((char, index) => {
        // 从右向左对齐比较，避免整数位长度不变时小数位错位，或仅在文本变化时高亮变化位
        const prevIndex = previousChars.length - (currentChars.length - index)
        const changed = direction !== 'none' && (prevIndex < 0 || previousChars[prevIndex] !== char)
        return (
          <span
            key={changed ? `${index}-${currentTick}` : index}
            className="price-flip-char"
            data-changed={changed ? 'true' : 'false'}
          >
            {char}
          </span>
        )
      })}
    </span>
  )
})
