import { lazy } from 'react'
import { ShieldCheck } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const extension: FrontendExtension = {
  id: 'personal.portfolio-risk',
  apiVersion: 1,
  routes: [{ id: 'portfolio-risk', path: '/portfolio-risk', component: lazy(() => import('./Page')) }],
  navigation: [{ id: 'portfolio-risk', routeId: 'portfolio-risk', label: '持仓风控', icon: ShieldCheck }],
}
export default extension
