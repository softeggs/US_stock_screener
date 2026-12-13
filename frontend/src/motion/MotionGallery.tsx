import { Activity, ArrowDown, ArrowLeft, ArrowRight, MousePointer2, Pause, Play, RotateCcw } from 'lucide-react'
import { useEffect, useState, useSyncExternalStore } from 'react'
import { Demo, type DemoId } from './MotionPreviews'
import './motion.css'

const demos = [
  ['spotlight', 'Spotlight', '鼠标聚光灯', '行情快照', '在 NVDA 卡片上移动鼠标，观察光晕如何跟随指针。', '卡片的局部随指针变亮，适合突出鼠标正在查看的区域。'],
  ['scroll-reveal', 'Scroll Reveal', '滚动显现', '汇丰订单', '在预览框内向下滚动，查看依次显现的历史订单。', '每条订单进入视口时淡入并轻微上移。'],
  ['border-beam', 'Border Beam', '边缘流光', '待成交订单', '观察光束沿卡片边框绕行。点击暂停可停在当前帧。', '循环光束将注意力集中在待处理状态。'],
  ['magnetic-button', 'Magnetic Button', '磁吸按钮', '持仓刷新', '在按钮周围移动鼠标，再移开。点击可切换模拟刷新时间。', '按钮朝指针轻移，离开感应区后平滑复位。'],
  ['scrollytelling', 'Scrollytelling', '滚动叙事', '订单进度', '向下滚动三个订单阶段，观察右侧进度卡如何更新。', '进度卡固定在预览框中，内容随滚动阶段切换。'],
  ['3d-tilt', '3D Tilt', '3D 倾斜', '持仓摘要', '将鼠标移向持仓卡的不同角落，再移出卡片。', '卡片随指针改变旋转角度，形成轻微的透视感。'],
  ['text-scramble', 'Text Scramble', '文字解码', '汇丰连接状态', '点击重播，观察随机字符逐个还原成连接状态。', '从左至右锁定字符，最后显示可读状态。'],
  ['shimmer', 'Shimmer', '流光扫过', '行情骨架屏', '重播后观察高光扫过占位条，等待模拟行情出现。', '加载时展示结构占位，数据就绪后换成行情卡。'],
  ['parallax', 'Parallax Scrolling', '视差滚动', '行情趋势图', '在预览框内上下滚动，对比报价卡和背景量柱的位移。', '前景卡与背景图层按不同速率移动，体现层次。'],
  ['count-up', 'Count Up', '数字递增', '持仓市值', '点击重播，观察市值从 0 递增至目标值。', '数值前段变化较快，接近目标时减速。'],
  ['hover-lift', 'Hover Lift', '悬停上浮', '自选行情', '将鼠标移到卡片上，或用 Tab 聚焦卡片。', '卡片上浮并加深阴影，提示它可以点击。'],
  ['typewriter', 'Typewriter', '打字机效果', '价格预警', '点击重播，观察模拟预警逐字出现。', '文字按字符推进，并在输入过程中显示光标。'],
  ['stagger', 'Stagger Animation', '错峰动画', '自选列表', '点击重播，观察四条行情依次进入。', '每条行情比上一条晚 50 毫秒开始淡入。'],
  ['marquee', 'Marquee', '跑马灯', '市场行情带', '观察无缝横向滚动。将鼠标移到行情带上或点击暂停。', '行情带首尾相接，便于在有限宽度内浏览多个标的。'],
  ['spring', 'Spring Animation', '弹性动画', '预警确认', '点击确认按钮，观察勾标越过目标大小后回弹。', '让确认反馈有一次短促的超调和回弹。'],
  ['easing', 'Easing', '缓动效果', '预警进场节奏', '点击重播，对比等距离、等时长的两条轨道。', 'Linear 全程匀速，Ease Out 起步更快并在末端减速。'],
] as const satisfies readonly (readonly [DemoId, string, string, string, string, string])[]

const motionPreference = matchMedia('(prefers-reduced-motion: reduce)')
const subscribeMotion = (callback: () => void) => {
  motionPreference.addEventListener('change', callback)
  return () => motionPreference.removeEventListener('change', callback)
}
const currentHash = () => window.location.hash
const subscribeHash = (callback: () => void) => {
  window.addEventListener('hashchange', callback)
  return () => window.removeEventListener('hashchange', callback)
}

export default function MotionGallery() {
  const hash = useSyncExternalStore(subscribeHash, currentHash)
  const reduced = useSyncExternalStore(subscribeMotion, () => motionPreference.matches)
  const index = Math.max(0, demos.findIndex(([id]) => `#${id}` === hash))
  const [id, name, label, module, instruction, description] = demos[index]
  const previous = demos[index - 1]
  const next = demos[index + 1]

  useEffect(() => {
    document.title = `${name} · 看盘 GUI 动效演示`
  }, [name])

  return (
    <div className="motion-gallery">
      <header className="mg-top">
        <div className="mg-top-inner">
          <a className="mg-brand" href={location.pathname}><Activity size={19} aria-hidden="true" /> 美股看盘</a>
          <a className="mg-back" href={location.pathname}><ArrowLeft size={15} aria-hidden="true" /> 返回看盘</a>
        </div>
      </header>
      <main className="mg-main">
        <div className="mg-intro">
          <h1>动效演示</h1>
          <p>16 种界面动效，逐个体验它们在看盘模块中的表现。</p>
        </div>
        <div className="mg-layout">
          <nav className="mg-index" aria-label="动效目录">
            {demos.map(([slug, english, chinese]) => (
              <a key={slug} href={`#${slug}`} aria-current={slug === id ? 'page' : undefined}>
                <span>{english}</span><small>{chinese}</small>
              </a>
            ))}
          </nav>
          <section className="mg-detail" aria-labelledby="mg-demo-title">
            <header className="mg-detail-heading">
              <div><h2 id="mg-demo-title">{name}</h2><p>{label}</p></div>
              <span className="mg-tag">{module}</span>
            </header>
            <DemoStage key={id} id={id} instruction={instruction} reduced={reduced} />
            <p className="mg-description">{description}</p>
            <footer className="mg-pager">
              {previous && <a href={`#${previous[0]}`} rel="prev"><ArrowLeft size={15} /> {previous[1]}</a>}
              {next && <a href={`#${next[0]}`} rel="next">{next[1]} <ArrowRight size={15} /></a>}
            </footer>
          </section>
        </div>
      </main>
    </div>
  )
}

function DemoStage({ id, instruction, reduced }: { id: DemoId; instruction: string; reduced: boolean }) {
  const [run, setRun] = useState(0)
  const [paused, setPaused] = useState(false)
  const loop = id === 'border-beam' || id === 'marquee'
  const scroll = id === 'scroll-reveal' || id === 'scrollytelling' || id === 'parallax'
  const hover = id === 'spotlight' || id === 'magnetic-button' || id === '3d-tilt' || id === 'hover-lift'
  const GuideIcon = scroll ? ArrowDown : MousePointer2

  return (
    <div className="mg-stage">
      <div className="mg-stage-head">
        <span><i aria-hidden="true" /> 模拟数据</span>
        <div className="mg-controls">
          {loop && !reduced && <button type="button" onClick={() => setPaused(value => !value)}>
            {paused ? <Play size={14} /> : <Pause size={14} />}{paused ? '继续' : '暂停'}
          </button>}
          {(!hover || id === 'magnetic-button' || id === 'hover-lift') && <button type="button" onClick={() => {
            setPaused(false)
            setRun(value => value + 1)
          }}><RotateCcw size={14} />{scroll || hover || reduced ? '重置' : '重播'}</button>}
        </div>
      </div>
      <div className="mg-preview" data-paused={paused} data-scroll={scroll}>
        <Demo key={`${run}-${reduced}`} id={id} reduced={reduced} />
      </div>
      <p className="mg-instruction"><GuideIcon size={15} aria-hidden="true" />
        {reduced ? '系统已启用减少动态效果，预览使用静态或简化反馈。' : instruction}
      </p>
    </div>
  )
}
