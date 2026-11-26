import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import Layout from '@/views/Layout.vue'
import { loginReturnPath } from '@/utils/loginReturnPath'
import { readAuthIdentity } from '@/utils/authSession'

const routes: RouteRecordRaw[] = [
  {
    // 必须排在 /share/:token 之前，否则 "folder" 会被当成 token
    path: '/share/folder/:token',
    name: 'FolderShareView',
    component: () => import('@/views/FolderShareView.vue'),
    meta: { title: '收藏夹分享' },
  },
  {
    path: '/share/:token',
    name: 'ShareView',
    component: () => import('@/views/ShareView.vue'),
    meta: { title: '分享题目' },
  },
  {
    path: '/login',
    name: 'Login',
    component: () => import('@/views/Login.vue'),
    meta: { title: '登录' },
  },
  {
    path: '/',
    component: Layout,
    redirect: '/questions',
    children: [
      {
        path: 'questions',
        name: 'QuestionManage',
        component: () => import('@/views/QuestionManage.vue'),
        meta: { title: '题目管理' },
      },
      {
        path: 'settings',
        name: 'SettingsPage',
        component: () => import('@/views/SettingsPage.vue'),
        meta: { title: '设置' },
      },
      {
        path: 'formula-audit',
        name: 'FormulaAuditPage',
        component: () => import('@/views/FormulaAuditPage.vue'),
        meta: { title: '公式体检' },
      },
      {
        path: 'wrong-book',
        name: 'WrongBookPage',
        component: () => import('@/views/WrongBookPage.vue'),
        meta: { title: '错题本' },
      },
      {
        path: 'stats',
        name: 'StatsPage',
        component: () => import('@/views/StatsPage.vue'),
        meta: { title: '数据统计' },
      },
      {
        path: 'batch-import',
        name: 'BatchImport',
        component: () => import('@/views/BatchImport.vue'),
        meta: { title: '批量导入' },
      },
      {
        path: 'favorites',
        name: 'FavoritesPage',
        component: () => import('@/views/FavoritesPage.vue'),
        meta: { title: '我的收藏' },
      },
      {
        path: 'papers',
        name: 'PaperManage',
        component: () => import('@/views/PaperManage.vue'),
        meta: { title: '试卷管理' },
      },
      {
        path: 'papers/new',
        name: 'PaperComposeNew',
        component: () => import('@/views/PaperCompose.vue'),
        meta: { title: '新建试卷' },
      },
      {
        path: 'papers/:id/edit',
        name: 'PaperCompose',
        component: () => import('@/views/PaperCompose.vue'),
        meta: { title: '组卷' },
      },
      {
        path: 'practice',
        name: 'PracticePage',
        component: () => import('@/views/PracticePage.vue'),
        meta: { title: '答题练习' },
      },
    ],
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

// Auth guard: redirect to login if no token
router.beforeEach((to, from, next) => {
  const token = localStorage.getItem('auth_token')
  // 分享页面无需登录
  if (to.path.startsWith('/share/')) {
    next()
  } else if (to.path !== '/login' && !token) {
    next({ name: 'Login', query: { redirect: loginReturnPath(to.fullPath) } })
  } else if (to.path === '/login' && token) {
    next(loginReturnPath(to.query.redirect))
  } else {
    next()
  }
})

function redirectExpiredSession() {
  const current = router.currentRoute.value
  if (current.name === 'Login' || current.name === 'ShareView') return
  void router.replace({ name: 'Login', query: { redirect: loginReturnPath(current.fullPath), reason: 'expired' } })
}

let reloadingSession = false
let observedIdentity = readAuthIdentity()
function observeLocalSession() {
  observedIdentity = readAuthIdentity()
}
function syncSession(event: StorageEvent) {
  if (event.storageArea !== localStorage || (event.key !== null && !['auth_token', 'auth_session'].includes(event.key))) return
  const currentIdentity = readAuthIdentity()
  if (currentIdentity.token === observedIdentity.token && currentIdentity.session === observedIdentity.session) return
  observedIdentity = currentIdentity
  if (!currentIdentity.token) {
    window.dispatchEvent(new Event('auth-cleared'))
    redirectExpiredSession()
  } else if (event.oldValue !== event.newValue && !reloadingSession && router.currentRoute.value.name !== 'ShareView') {
    // A different tab signed in: discard account-owned mounted forms and stores.
    reloadingSession = true
    window.location.reload()
  }
}
window.addEventListener('auth-expired', redirectExpiredSession)
window.addEventListener('auth-session-changed', observeLocalSession)
window.addEventListener('storage', syncSession)
if (import.meta.hot) import.meta.hot.dispose(() => {
  window.removeEventListener('auth-expired', redirectExpiredSession)
  window.removeEventListener('auth-session-changed', observeLocalSession)
  window.removeEventListener('storage', syncSession)
})

export default router
