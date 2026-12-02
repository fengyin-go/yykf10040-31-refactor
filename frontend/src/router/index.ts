import { createRouter, createWebHistory } from 'vue-router'

import EvidenceLedgers from '@/views/EvidenceLedgers.vue'
import Overview from '@/views/Overview.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/evidence-ledgers', name: 'evidence-ledgers', component: EvidenceLedgers },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
