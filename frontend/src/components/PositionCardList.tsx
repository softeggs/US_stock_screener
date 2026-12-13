import { Component, createRef, type ReactNode } from 'react'

interface Props {
  symbols: readonly string[]
  selected: string
  renderCard: (symbol: string) => ReactNode
}

interface State { order: string[] }
interface Snapshot { focused: HTMLElement | null; positions: Map<string, DOMRect> | null }

const easeOut = 'cubic-bezier(.22, 1, .36, 1)'
const transform = (x: number, y: number, scale: number) => `translate3d(${x}px, ${y}px, 0) scale(${scale})`

export default class PositionCardList extends Component<Props, State, Snapshot | null> {
  state: State = { order: [] }
  private readonly list = createRef<HTMLUListElement>()
  private readonly running = new Map<HTMLElement, Animation>()
  private readonly motion = matchMedia('(prefers-reduced-motion: no-preference)')

  static getDerivedStateFromProps({ symbols, selected }: Props, { order }: State): State | null {
    const available = new Set(symbols)
    const next = order.filter(symbol => available.has(symbol))
    const retained = new Set(next)
    next.push(...symbols.filter(symbol => !retained.has(symbol)))

    // 只把本次选中的持仓提到首位，其余持仓保留刚才在屏幕上的相对顺序。
    const selectedIndex = next.indexOf(selected)
    if (selectedIndex > 0) next.unshift(...next.splice(selectedIndex, 1))
    return next.length === order.length && next.every((symbol, index) => symbol === order[index])
      ? null : { order: next }
  }

  componentDidMount() {
    this.motion.addEventListener('change', this.onMotionChange)
  }

  componentWillUnmount() {
    this.motion.removeEventListener('change', this.onMotionChange)
    this.stopAnimations()
  }

  getSnapshotBeforeUpdate(previousProps: Props, previousState: State): Snapshot | null {
    const list = this.list.current
    if (!list || previousState.order === this.state.order) return null
    const { selected } = this.props
    const shouldAnimate = this.motion.matches && typeof list.animate === 'function'
      && selected !== previousProps.selected && this.state.order[0] === selected
      && previousState.order.indexOf(selected) > 0
    const focused = document.activeElement instanceof HTMLElement && list.contains(document.activeElement)
      ? document.activeElement : null
    // React 移动 DOM 前先测量实际画面，快速切换时也能从上一段动画的当前帧接续。
    return { focused, positions: shouldAnimate ? this.measure() : null }
  }

  componentDidUpdate(_previousProps: Props, _previousState: State, snapshot: Snapshot | null) {
    if (!snapshot) return
    const { focused, positions } = snapshot
    if (focused?.isConnected && document.activeElement === document.body) focused.focus({ preventScroll: true })

    this.stopAnimations()
    if (!positions) return
    const destinations = this.measure()
    const cards = this.list.current?.querySelectorAll<HTMLElement>(':scope > [data-position-symbol]')
    cards?.forEach(card => {
      const symbol = card.dataset.positionSymbol ?? ''
      const before = positions.get(symbol)
      const after = destinations.get(symbol)
      if (!before || !after || !after.width) return
      const x = before.x + before.width / 2 - after.x - after.width / 2
      const y = before.y + before.height / 2 - after.y - after.height / 2
      const scale = before.width / after.width
      if (Math.abs(x) < .5 && Math.abs(y) < .5 && Math.abs(scale - 1) < .002) return

      const incoming = symbol === this.props.selected
      const start = transform(x, y, scale)
      const end = transform(0, 0, 1)
      const animation = incoming
        ? card.animate([
          { transform: start, offset: 0, easing: easeOut },
          { transform: transform(x, y - 9, 1.022), offset: .17, easing: easeOut },
          { transform: transform(0, -6, 1.014), offset: .82, easing: easeOut },
          { transform: end, offset: 1 },
        ], { duration: 420 })
        : card.animate([{ transform: start }, { transform: end }], {
          duration: 340, delay: 62, easing: easeOut, fill: 'backwards',
        })
      if (incoming) card.dataset.promoting = 'true'
      this.running.set(card, animation)
      animation.onfinish = () => {
        if (this.running.get(card) !== animation) return
        delete card.dataset.promoting
        this.running.delete(card)
      }
    })
  }

  private measure() {
    const positions = new Map<string, DOMRect>()
    const list = this.list.current
    if (!list) return positions
    const origin = list.getBoundingClientRect()
    list.querySelectorAll<HTMLElement>(':scope > [data-position-symbol]').forEach(card => {
      const { x, y, width, height } = card.getBoundingClientRect()
      positions.set(card.dataset.positionSymbol ?? '', new DOMRect(x - origin.x, y - origin.y, width, height))
    })
    return positions
  }

  private onMotionChange = () => {
    if (!this.motion.matches) this.stopAnimations()
  }

  private stopAnimations() {
    this.running.forEach((animation, card) => {
      animation.cancel()
      delete card.dataset.promoting
    })
    this.running.clear()
  }

  render() {
    const { selected, renderCard } = this.props
    const { order } = this.state
    return <>
      <p role="status" className="sr-only">{order[0] === selected ? `当前选中 ${selected}，位于持仓列表首位` : ''}</p>
      <ul className="position-cards" aria-label="持仓股票" ref={this.list}>
        {order.map(renderCard)}
      </ul>
    </>
  }
}
