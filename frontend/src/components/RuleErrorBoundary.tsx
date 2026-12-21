import { Component, type ErrorInfo, type ReactNode } from 'react'

interface Props {
  resetKey: string
  label?: string
  children: ReactNode
}

interface State {
  hasError: boolean
  message: string
}

/** 局部错误边界：单条规则配置面板或命中卡片渲染异常时降级提示，避免整页白屏。 */
export default class RuleErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false, message: '' }

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, message: error.message || '组件渲染异常' }
  }

  componentDidCatch(_error: Error, _info: ErrorInfo) {
    // 局部降级展示即可，避免在控制台外发敏感状态。
  }

  componentDidUpdate(prevProps: Props) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.hasError) {
      this.setState({ hasError: false, message: '' })
    }
  }

  render() {
    if (this.state.hasError) {
      return (
        <div role="alert" className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200">
          <p className="font-medium">{this.props.label ?? '规则模块'}渲染异常</p>
          <p className="mt-1 text-amber-300/80">{this.state.message}</p>
        </div>
      )
    }
    return this.props.children
  }
}
