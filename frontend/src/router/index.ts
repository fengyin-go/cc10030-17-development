import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import RescheduleView from '@/views/RescheduleView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/reschedule', name: 'reschedule', component: RescheduleView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
