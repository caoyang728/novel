import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

// 布局组件
const AuthLayout = () => import('@/layouts/AuthLayout.vue')
const MainLayout = () => import('@/layouts/MainLayout.vue')
const ProjectNavRailLayout = () => import('@/layouts/ProjectNavRailLayout.vue')

// 页面组件
const LoginView = () => import('@/views/auth/LoginView.vue')
const RegisterView = () => import('@/views/auth/RegisterView.vue')
const ResetPasswordView = () => import('@/views/auth/ResetPasswordView.vue')
const IndexView = () => import('@/views/home/IndexView.vue')
const TokenUsageView = () => import('@/views/home/TokenUsageView.vue')
const FailureAnalysisView = () => import('@/views/home/FailureAnalysisView.vue')
const LlmConfigView = () => import('@/views/home/LlmConfigView.vue')
const ProjectHomeView = () => import('@/views/project/ProjectHomeView.vue')
const OutlineView = () => import('@/views/outline/OutlineView.vue')
const VolumeView = () => import('@/views/volume/VolumeView.vue')
const ChapterView = () => import('@/views/chapter/ChapterView.vue')
const ContentManagerView = () => import('@/views/chapter/ContentManagerView.vue')
const WorldviewView = () => import('@/views/worldview/WorldviewView.vue')
const CharacterView = () => import('@/views/character/CharacterView.vue')
const TimelineView = () => import('@/views/timeline/TimelineView.vue')
const NoteView = () => import('@/views/note/NoteView.vue')
const GraphView = () => import('@/views/graph/GraphView.vue')
const PromptWorkspaceView = () => import('@/views/prompt/PromptWorkspaceView.vue')

const routes = [
  // 认证页面（AuthLayout 布局；父路径 /auth 仅作布局载体，子路由用绝对路径，URL 仍为 /login 等）
  {
    path: '/auth',
    component: AuthLayout,
    redirect: '/login',
    children: [
      {
        path: '/login',
        name: 'Login',
        component: LoginView,
        meta: { title: '登录', guest: true },
      },
      {
        path: '/register',
        name: 'Register',
        component: RegisterView,
        meta: { title: '注册', guest: true },
      },
      {
        path: '/reset-password',
        name: 'ResetPassword',
        component: ResetPasswordView,
        meta: { title: '重置密码', guest: true },
      },
    ],
  },
  // 全局页面（需要认证）
  {
    path: '/',
    component: MainLayout,
    meta: { requiresAuth: true },
    children: [
      // 主页：继续创作 / 新建书籍 / 书籍列表 / 功能导航
      {
        path: '',
        name: 'Index',
        component: IndexView,
        meta: { title: '主页', subtitle: '继续创作、管理书籍与进入各功能模块' },
      },
      {
        path: 'token-usage',
        name: 'TokenUsage',
        component: TokenUsageView,
        meta: { title: 'Token 统计', subtitle: '查看您的 Token 使用情况和缓存命中统计' },
      },
      {
        path: 'failure-analysis',
        name: 'FailureAnalysis',
        component: FailureAnalysisView,
        meta: { title: '失败分析', subtitle: '定位失败调用、重试浪费与 Token 损失' },
      },
      {
        path: 'llm-config',
        name: 'LlmConfig',
        component: LlmConfigView,
        meta: { title: 'LLM 配置', subtitle: '管理模型服务商与各场景使用的模型' },
      },
      {
        path: 'prompts',
        name: 'PromptWorkspace',
        component: PromptWorkspaceView,
        meta: { title: '提示词工作台', subtitle: '查看提示词、优化存档与优化结果' },
      },
    ],
  },
  // 项目内页面
  {
    path: '/projects/:projectId(\\d+)',
    component: ProjectNavRailLayout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        name: 'ProjectHome',
        component: ProjectHomeView,
        meta: { title: '项目主页' },
      },
      {
        path: 'outline',
        name: 'Outline',
        component: OutlineView,
        meta: { title: '大纲' },
      },
      {
        path: 'volume',
        name: 'Volume',
        component: VolumeView,
        meta: { title: '卷' },
      },
      {
        path: 'chapter',
        name: 'Chapter',
        component: ChapterView,
        meta: { title: '章节' },
      },
      {
        path: 'content',
        name: 'Content',
        component: ContentManagerView,
        meta: { title: '内容管理' },
      },
      {
        path: 'worldview',
        name: 'Worldview',
        component: WorldviewView,
        meta: { title: '世界观' },
      },

      {
        path: 'character',
        name: 'Character',
        component: CharacterView,
        meta: { title: '角色' },
      },
      {
        path: 'timeline',
        name: 'Timeline',
        component: TimelineView,
        meta: { title: '时间线' },
      },
      {
        path: 'note',
        name: 'Note',
        component: NoteView,
        meta: { title: '随手记' },
      },
      {
        path: 'graph',
        name: 'Graph',
        component: GraphView,
        meta: { title: '图谱' },
      },
    ],
  },
  // 404 回退
  {
    path: '/:pathMatch(.*)*',
    redirect: '/',
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) return savedPosition
    return { top: 0 }
  },
})

// 陈旧 chunk 自愈：发版后旧哈希 chunk 已被 Vite 清空，浏览器仍跑上一版代码时切页会
// 报「Failed to fetch dynamically imported module」。此时整页刷新一次拉取最新
// index.html 与 chunk；用 sessionStorage 记录时间，避免刷新死循环。
const CHUNK_RELOAD_KEY = 'chunk-reload-at'
router.onError((error) => {
  const message = error?.message || ''
  const isStaleChunk =
    /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed/i.test(
      message,
    )
  if (!isStaleChunk) return

  const lastReloadAt = Number(sessionStorage.getItem(CHUNK_RELOAD_KEY) || 0)
  if (Date.now() - lastReloadAt < 10000) return

  sessionStorage.setItem(CHUNK_RELOAD_KEY, String(Date.now()))
  window.location.reload()
})

// 路由守卫
router.beforeEach((to, from, next) => {
  const authStore = useAuthStore()

  // 设置页面标题
  const baseTitle = 'Novel Agent'
  document.title = to.meta.title ? `${to.meta.title} - ${baseTitle}` : baseTitle

  // 已登录用户访问登录页 → 重定向主页
  if (to.meta.guest && authStore.isAuthenticated) {
    return next({ name: 'Index' })
  }

  // 需要认证的页面
  if (to.meta.requiresAuth && !authStore.isAuthenticated) {
    return next({ name: 'Login', query: { redirect: to.fullPath } })
  }

  next()
})

export default router
