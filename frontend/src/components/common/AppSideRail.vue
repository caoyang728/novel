<template>
  <!-- 左侧导航轨道：恒定 64px，悬停时图标原位膨胀成玻璃态胶囊气泡（不再展开整栏） -->
  <aside class="icon-rail glass-surface">
    <div class="rail-top">
      <template
        v-for="(section, index) in sections"
        :key="section.key"
      >
        <div
          v-if="index > 0"
          class="rail-divider"
        />

        <router-link
          v-for="item in section.items"
          :key="item.key"
          :to="item.to"
          class="rail-item"
          :class="{
            active: item.key === activeKey,
            disabled: item.disabled,
            'is-hovered': hovered && hovered.key === item.key,
          }"
          @mouseenter="enterItem(item, $event)"
          @mouseleave="leaveItem"
          @focus="enterItem(item, $event)"
          @blur="leaveItem"
        >
          <el-icon :size="20">
            <component :is="item.icon" />
          </el-icon>
        </router-link>
      </template>
    </div>

    <div class="rail-bottom">
      <!-- 主题切换：图标与提示均表示「点击后将切换到的模式」（暗色下显示太阳） -->
      <button
        type="button"
        class="rail-item rail-theme"
        :class="{ 'is-hovered': hovered && hovered.key === 'theme' }"
        :aria-label="themeTitle"
        @mouseenter="enterItem({ key: 'theme', label: themeTitle, icon: themeIcon }, $event)"
        @mouseleave="leaveItem"
        @focus="enterItem({ key: 'theme', label: themeTitle, icon: themeIcon }, $event)"
        @blur="leaveItem"
        @click="uiStore.toggleTheme()"
      >
        <el-icon :size="20">
          <component :is="themeIcon" />
        </el-icon>
      </button>

      <el-dropdown
        trigger="click"
        placement="right-start"
        @visible-change="onUserMenuChange"
      >
        <div
          class="rail-user"
          title="用户菜单"
        >
          <el-icon :size="20">
            <UserFilled />
          </el-icon>
        </div>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item disabled>
              <span class="user-name">{{ authStore.username }}</span>
            </el-dropdown-item>
            <el-dropdown-item
              v-if="authStore.todayUsage"
              disabled
            >
              <span class="token-info">今日 Token: {{ formatTokenCount(authStore.todayUsage.total_tokens) }}</span>
            </el-dropdown-item>
            <el-dropdown-item
              divided
              @click="handleLogout"
            >
              <el-icon><SwitchButton /></el-icon>退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>

    <!-- 悬停膨胀气泡：常驻 DOM（hover 时只切类，不现造元素），
         fixed 定位以脱离 rail-top 的滚动裁剪，从图标中心向右展开 -->
    <div
      class="rail-bubble"
      :class="{
        'is-active': Boolean(hovered),
        'is-ready': bubbleReady,
        disabled: hovered && hovered.disabled,
      }"
      :style="{ '--rail-bubble-y': `${bubbleTop}px` }"
      aria-hidden="true"
    >
      <span class="rail-bubble-label">{{ bubbleLabel }}</span>
    </div>
  </aside>
</template>

<script setup>
import { ref, computed } from 'vue'
import { useRoute } from 'vue-router'
import { storeToRefs } from 'pinia'
import {
  UserFilled, SwitchButton, Sunny, Moon,
} from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'
import { useProjectStore } from '@/stores/project'
import { formatTokenCount } from '@/utils/format'
import {
  HOME_ITEM, GLOBAL_ITEMS, buildModuleItems,
} from '@/constants/navigation'

const route = useRoute()
const authStore = useAuthStore()
const uiStore = useUiStore()
const projectStore = useProjectStore()
const { currentProjectId } = storeToRefs(projectStore)

/** 主题切换：图标与提示均表示「点击后将切换到的模式」 */
const isDarkTheme = computed(() => uiStore.theme === 'dark')
const themeIcon = computed(() => (isDarkTheme.value ? Sunny : Moon))
const themeTitle = computed(() => (isDarkTheme.value ? '切换到亮色主题' : '切换到暗色主题'))

/** 三组导航项：主页 / 书籍模块 / 全局功能 */
const sections = computed(() => [
  { key: 'home', items: [HOME_ITEM] },
  { key: 'modules', items: buildModuleItems(currentProjectId.value) },
  { key: 'global', items: GLOBAL_ITEMS },
])

/** 当前激活项：按 route.name 反查（主页匹配 Index，因 `/` 会重定向过去） */
const activeKey = computed(() => {
  const all = [...sections.value[0].items, ...sections.value[1].items, ...sections.value[2].items]
  const hit = all.find((item) => item.routeName === route.name)
  return hit ? hit.key : ''
})

// ---- 悬停膨胀气泡 ----
// 常驻 DOM：元素在挂载时就带着 will-change 参与合成，hover 时只需切类，不再现造元素
// 初始位置取屏内坐标：屏外元素会被光栅化剔除，首次 hover 才现画，正好卡在首帧上
const bubbleTop = ref(40)
const bubbleReady = ref(false)
const hovered = ref(null)
// 文案单独存：mouseleave 时不清空，避免淡出途中文字被抽走造成一次重排
const bubbleLabel = ref('')

function enterItem(item, event) {
  const rect = event.currentTarget.getBoundingClientRect()
  bubbleTop.value = rect.top + rect.height / 2
  bubbleLabel.value = item.disabled ? '请先选择书籍' : item.label
  hovered.value = {
    key: item.key,
    disabled: Boolean(item.disabled),
  }
  if (!bubbleReady.value) {
    // 首次落位瞬时到位（基础态不含 --rail-bubble-y 过渡），下一帧起才允许在相邻项间平滑位移
    requestAnimationFrame(() => {
      bubbleReady.value = true
    })
  }
}

function leaveItem() {
  hovered.value = null
}

// 点击头像展开下拉时，触发获取今日 Token 用量
function onUserMenuChange(visible) {
  if (visible) {
    authStore.fetchTodayUsage()
  }
}

async function handleLogout() {
  await authStore.logout()
}
</script>

<style lang="scss" scoped>
// ---- 轨道局部颜色 token ----
.icon-rail {
  --rail-hover-bg: rgba(255, 255, 255, 0.06);
  --rail-hover-bg-strong: rgba(255, 255, 255, 0.10);
  --rail-active-bg: rgba(129, 140, 248, 0.12);
  --rail-active-bg-strong: rgba(129, 140, 248, 0.15);
}

// 亮色主题覆盖：白色叠层反转为深色低透明叠层
html:not(.dark) .icon-rail {
  --rail-hover-bg: rgba(15, 23, 42, 0.06);
  --rail-hover-bg-strong: rgba(15, 23, 42, 0.10);
  --rail-active-bg: rgba(99, 102, 241, 0.12);
  --rail-active-bg-strong: rgba(99, 102, 241, 0.15);
}

// ---- 导航轨道 ----
.icon-rail {
  width: 64px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  align-items: center;
  padding: 12px 0;
  position: fixed;
  top: 0;
  left: 0;
  bottom: 0;
  z-index: 100;
  border-radius: 0;
  border-left: none;
  border-top: none;
  border-bottom: none;
}

.rail-top {
  width: 100%;
  flex: 1;
  min-height: 0;
  padding: 0 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  overflow-y: auto;
  overflow-x: hidden;

  &::-webkit-scrollbar {
    width: 4px;
  }

  &::-webkit-scrollbar-thumb {
    background: var(--scrollbar-thumb);
    border-radius: 2px;
  }
}

// 组间分隔线
.rail-divider {
  width: 100%;
  height: 1px;
  margin: 4px 0;
  background: var(--glass-border);
  flex-shrink: 0;
}

.rail-item {
  width: 40px;
  height: 36px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
  color: var(--text-muted);
  transition: all var(--transition-fast);
  text-decoration: none;
  // 常驻 relative：悬停时只切 z-index（不触发重排）。
  // 若放在 .is-hovered 里，每次 hover 都要做一次 static→relative 的布局
  position: relative;

  &:hover {
    color: var(--text-primary);
    background: var(--rail-hover-bg);
  }

  &.active {
    color: var(--primary);
    background: var(--rail-active-bg);
  }

  // 无当前书籍时模块项置灰（不可点击）
  &.disabled {
    color: var(--text-muted);
    opacity: 0.45;
  }

  // 悬停时气泡接管背景，图标抬到气泡之上保持清晰（不被气泡的模糊层糊掉）。
  // position 已在基础态声明为 relative，这里只抬层级，避免每次 hover 触发重排
  &.is-hovered {
    z-index: 2;
    background: transparent;
  }
}

// 主题切换是 button，需要重置默认样式
.rail-theme {
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
}

.rail-bottom {
  width: 100%;
  padding: 0 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.rail-user {
  width: 40px;
  height: 40px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  color: var(--text-secondary);
  cursor: pointer;
  transition: all var(--transition-fast);
  background: var(--rail-hover-bg);

  &:hover {
    background: var(--rail-hover-bg-strong);
    color: var(--text-primary);
  }
}

.user-name {
  font-weight: 600;
}

.token-info {
  font-size: 12px;
  color: var(--text-muted);
}

// ---- 悬停膨胀气泡 ----
// 位置不写 top（布局动画每帧重排），而是由 --rail-bubble-y 驱动 translate 位移，保持纯合成
@property --rail-bubble-y {
  syntax: '<length>';
  inherits: false;
  initial-value: 0px;
}

.rail-bubble {
  position: fixed;
  left: 12px;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: center;
  height: 44px;
  padding: 0 20px 0 40px;
  border-radius: 14px;
  // 玻璃质感用「半透明底 + 高光渐变」模拟，不用 backdrop-filter：
  // 毛玻璃元素做 transform 动画时每帧都要重算 backdrop（实测平均帧 28ms → 去掉后 9ms），
  // 而气泡底色本就很淡，模糊与否肉眼几乎无差别，不值得为此牺牲帧率
  background:
    linear-gradient(135deg, rgba(255, 255, 255, 0.12), rgba(255, 255, 255, 0.02) 62%),
    rgba(129, 140, 248, 0.20);
  border: 1px solid rgba(129, 140, 248, 0.42);
  // 阴影只留两层小半径：原 0 0 20px 的大范围发光随 scale 每帧重新光栅化，实测占掉约 9ms
  box-shadow:
    0 4px 14px rgba(2, 6, 23, 0.30),
    0 0 12px rgba(129, 140, 248, 0.20);
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  pointer-events: none;
  // 常驻 DOM + 预声明合成属性，hover 时只切类，避免首次创建/合成本身导致的延迟
  will-change: transform, opacity;
  // 位移与缩放拆成两个独立属性：入场（scale/opacity）与换位（translate）才能各走各的过渡。
  // 若合成在 transform 里，基础态一旦声明过渡，首次 hover 就会从初始位置滑 160ms 才现身 —— 即「首帧慢」
  translate: 0 calc(var(--rail-bubble-y) - 50%);
  scale: 0.62;
  transform-origin: left center;
  opacity: 0;
  // 基础态只过渡 opacity + scale：位置瞬时落位
  transition:
    opacity 90ms ease,
    scale 160ms cubic-bezier(0.34, 1.45, 0.6, 1);

  // 悬停：透明度几乎即刻到位，scale 同时回弹膨胀，perceived latency 明显降低
  &.is-active {
    opacity: 1;
    scale: 1;
  }

  // 位置过渡仅在「已完成首次落位」后启用，相邻项之间才平滑滑动
  &.is-ready {
    transition:
      --rail-bubble-y 160ms ease,
      opacity 90ms ease,
      scale 160ms cubic-bezier(0.34, 1.45, 0.6, 1);
  }

  &.disabled {
    color: var(--text-muted);
  }
}

// 亮色主题：降低发光强度，避免在浅底上发灰
html:not(.dark) .rail-bubble {
  background:
    linear-gradient(135deg, rgba(255, 255, 255, 0.85), rgba(255, 255, 255, 0.35) 62%),
    rgba(99, 102, 241, 0.16);
  border-color: rgba(99, 102, 241, 0.32);
  // 与暗色一致只留两层小半径阴影，避免大范围发光阴影逐帧重新光栅化
  box-shadow:
    0 4px 14px rgba(15, 23, 42, 0.12),
    0 0 12px rgba(99, 102, 241, 0.18);
}

.rail-bubble-label {
  min-width: 0;
}

// ---- 响应式：≤768px 轨道降级为底部 tab bar ----
@media (max-width: 768px) {
  .icon-rail {
    width: 100%;
    height: 56px;
    flex-direction: row;
    position: fixed;
    top: auto;
    bottom: 0;
    left: 0;
    right: 0;
    padding: 0 12px;
    border-radius: 0;
    border-bottom: none;
    border-left: none;
    border-right: none;
    border-top: 1px solid var(--glass-border);
  }

  .rail-top {
    flex-direction: row;
    align-items: center;
    justify-content: flex-start;
    gap: 4px;
    padding: 0;
    overflow-x: auto;
    overflow-y: hidden;
  }

  .rail-divider {
    width: 1px;
    height: 24px;
    margin: 0 4px;
  }

  .rail-item {
    width: 36px;
    height: 36px;
  }

  .rail-bottom {
    flex-direction: row;
    align-items: center;
    gap: 8px;
    padding: 0;
    margin-left: auto;
  }

  // 触屏无悬停，气泡不参与
  .rail-bubble {
    display: none;
  }
}
</style>
