import { lazy, StrictMode, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

const Page = new URLSearchParams(location.search).has('motion')
  ? lazy(() => import('./motion/MotionGallery'))
  : lazy(() => import('./App'))

createRoot(document.getElementById('root')!).render(
  <StrictMode><Suspense fallback={null}><Page /></Suspense></StrictMode>,
)
