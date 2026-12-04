<!--
  卷大纲结构化渲染（E10）

  只读渲染 `Volume.plan`（结构化唯一真源），用于替代 Markdown 快照参与主视图。
  设计依据 `.plan/plan-chapter.md` 12.10：结构化卡片 + 对话修改，不做表格 + 输入框；
  `content` 的 Markdown 快照仅用于导出与复制。

  用法：
    <VolumePlanView :plan="selectedVolume.plan" />
    <VolumePlanView :plan="updatedPlan" :baseline="previousPlan" />   <!-- 字段路径 diff -->

  Props:
    plan       {Object}  归一化后的卷 plan（含 acts）
    baseline   {Object}  上一版 plan；传入后按字段路径高亮变化（null 表示不比对）
    collapsible {Boolean} 幕是否可折叠（默认 true）
-->
<template>
  <div class="plan-view">
    <!-- 卷级信息 -->
    <section class="plan-volume">
      <div class="plan-volume-head">
        <span class="plan-volume-title">
          第{{ plan.volume_number || '?' }}卷
          <span
            v-if="plan.title"
            class="plan-volume-name"
            :class="changedClass(['title'])"
          >{{ plan.title }}</span>
        </span>
        <span
          v-if="plan.chapter_count"
          class="plan-volume-meta"
        >共 {{ plan.chapter_count }} 章</span>
      </div>

      <div
        v-for="field in SCALAR_FIELDS"
        :key="field.key"
        class="plan-field"
        :class="changedClass([field.key])"
      >
        <span class="plan-label">{{ field.label }}</span>
        <p class="plan-text">
          {{ plan[field.key] || '—' }}
        </p>
      </div>

      <!-- 卷末状态：契约是字符串数组（逐项可核验的事实），逐条子项展示 -->
      <div
        class="plan-field"
        :class="changedClass(['end_state'])"
      >
        <span class="plan-label">卷末状态</span>
        <ul
          v-if="endStateFacts.length"
          class="plan-list"
        >
          <li
            v-for="(fact, factIdx) in endStateFacts"
            :key="factIdx"
            :class="changedClass(['end_state', factIdx])"
          >
            {{ fact }}
          </li>
        </ul>
        <p
          v-else
          class="plan-text"
        >
          —
        </p>
      </div>

      <div
        v-if="turningPoints.length"
        class="plan-field"
        :class="changedClass(['turning_points'])"
      >
        <span class="plan-label">卷级转折</span>
        <ul class="plan-list">
          <li
            v-for="(item, idx) in turningPoints"
            :key="idx"
            :class="changedClass(['turning_points', idx])"
          >
            {{ item }}
          </li>
        </ul>
      </div>

      <div
        v-if="plantedList.length"
        class="plan-field"
        :class="changedClass(['foreshadow_plant'])"
      >
        <span class="plan-label">本卷埋设伏笔</span>
        <ul class="plan-list">
          <li
            v-for="(item, idx) in plantedList"
            :key="idx"
            :class="changedClass(['foreshadow_plant', idx, 'content'])"
          >
            {{ item.content || '—' }}
            <span
              v-if="item.payoff_volume"
              class="plan-hint"
            >计划第{{ item.payoff_volume }}卷<template v-if="item.payoff_act">第{{ item.payoff_act }}幕</template>回收</span>
          </li>
        </ul>
      </div>

      <div
        v-if="payoffList.length"
        class="plan-field"
        :class="changedClass(['foreshadow_payoff'])"
      >
        <span class="plan-label">本卷回收伏笔</span>
        <ul class="plan-list">
          <li
            v-for="(item, idx) in payoffList"
            :key="idx"
            :class="changedClass(['foreshadow_payoff', idx, 'content'])"
          >
            {{ item.content || '—' }}
            <span
              v-if="item.planted_volume"
              class="plan-hint"
            >埋设于第{{ item.planted_volume }}卷<template v-if="item.planted_act">第{{ item.planted_act }}幕</template></span>
          </li>
        </ul>
      </div>
    </section>

    <!-- 幕 -->
    <section
      v-for="(act, actIdx) in plan.acts"
      :key="actIdx"
      class="plan-act"
    >
      <header
        class="plan-act-head"
        :class="{ 'is-collapsible': collapsible }"
        @click="collapsible && toggleAct(actIdx)"
      >
        <el-icon
          v-if="collapsible"
          class="plan-act-caret"
          :class="{ 'is-open': !collapsed.has(actIdx) }"
        >
          <ArrowRight />
        </el-icon>
        <span class="plan-act-range">{{ actRangeLabel(act) }}</span>
        <span
          class="plan-act-title"
          :class="changedClass(['acts', actIdx, 'title'])"
        >{{ act.title || '未命名幕' }}</span>
        <span
          v-if="actSize(act)"
          class="plan-act-size"
          :class="{ 'is-warn': actSizeWarn(act) }"
        >{{ actSize(act) }} 章</span>
      </header>

      <div v-show="!collapsible || !collapsed.has(actIdx)"class="plan-act-body">
        <div
          v-if="act.summary"
          class="plan-field"
          :class="changedClass(['acts', actIdx, 'summary'])"
        >
          <span class="plan-label">幕概要</span>
          <p class="plan-text">
            {{ act.summary }}
          </p>
        </div>

        <div
          v-if="(act.key_events || []).length"
          class="plan-field"
          :class="changedClass(['acts', actIdx, 'key_events'])"
        >
          <span class="plan-label">关键事件</span>
          <ul class="plan-list plan-list--event">
            <li
              v-for="(evt, evtIdx) in act.key_events"
              :key="evtIdx"
              :class="changedClass(['acts', actIdx, 'key_events', evtIdx, 'summary'])"
            >
              <span v-if="evt.chapters" class="plan-tag">{{ evt.chapters }}</span>
              {{ evt.summary || '—' }}
            </li>
          </ul>
        </div>

        <div
          v-if="(act.character_changes || []).length"
          class="plan-field"
          :class="changedClass(['acts', actIdx, 'character_changes'])"
        >
          <span class="plan-label">人物动态</span>
          <ul class="plan-list plan-list--event">
            <li
              v-for="(chg, chgIdx) in act.character_changes"
              :key="chgIdx"
              :class="changedClass(['acts', actIdx, 'character_changes', chgIdx, 'change'])"
            >
              <span class="plan-tag">{{ chg.name || '—' }}</span>
              {{ chg.change || '—' }}
            </li>
          </ul>
        </div>

        <div
          v-if="(act.foreshadowing || []).length"
          class="plan-field"
          :class="changedClass(['acts', actIdx, 'foreshadowing'])"
        >
          <span class="plan-label">幕内伏笔</span>
          <ul class="plan-list">
            <li
              v-for="(fs, fsIdx) in act.foreshadowing"
              :key="fsIdx"
              :class="changedClass(['acts', actIdx, 'foreshadowing', fsIdx, 'content'])"
            >
              {{ fs.content || '—' }}
              <span v-if="fs.payoff_hint" class="plan-hint">{{ fs.payoff_hint }}</span>
            </li>
          </ul>
        </div>
      </div>
    </section>

    <p
      v-if="hasDiff"
      class="plan-diff-tip"
    >
      <span class="plan-diff-dot" /> 高亮字段为本次变更
    </p>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ArrowRight } from '@element-plus/icons-vue'

const props = defineProps({
  plan: {
    type: Object,
    default: () => ({}),
  },
  baseline: {
    type: Object,
    default: null,
  },
  collapsible: {
    type: Boolean,
    default: true,
  },
})

//: 卷级文本标量字段（顺序即展示顺序）；`end_state` 是数组，单独渲染
const SCALAR_FIELDS = [
  { key: 'goal', label: '核心目标' },
  { key: 'conflict', label: '主要冲突' },
  { key: 'arc', label: '角色弧光' },
]

//: 单幕建议章节区间（R11），超出仅标注不阻断
const MIN_ACT_CHAPTERS = 5
const MAX_ACT_CHAPTERS = 15

const collapsed = ref(new Set())
// plan 变化（重新加载 / 生成 / 对话修改）后重置折叠状态，保证新内容可见
watch(() => props.plan, () => {
  collapsed.value = new Set()
})

const turningPoints = computed(() => props.plan?.turning_points || [])
const plantedList = computed(() => props.plan?.foreshadow_plant || [])
const payoffList = computed(() => props.plan?.foreshadow_payoff || [])
const endStateFacts = computed(() => props.plan?.end_state || [])

function toggleAct(idx) {
  const next = new Set(collapsed.value)
  if (next.has(idx)) next.delete(idx)
  else next.add(idx)
  collapsed.value = next
}

function actRangeLabel(act) {
  const start = act?.start_chapter_number
  const end = act?.end_chapter_number
  if (!start || !end) return '章节范围待定'
  return `第${start}-${end}章`
}

function actSize(act) {
  const start = act?.start_chapter_number
  const end = act?.end_chapter_number
  if (!start || !end || end < start) return 0
  return end - start + 1
}

function actSizeWarn(act) {
  const size = actSize(act)
  return size > 0 && (size < MIN_ACT_CHAPTERS || size > MAX_ACT_CHAPTERS)
}

/** 按字段路径取值（数组用数字下标） */
function pick(source, path) {
  let current = source
  for (const key of path) {
    if (current === null || current === undefined) return undefined
    current = current[key]
  }
  return current
}

/** 字段路径是否与 baseline 不同（无 baseline 时恒为 false） */
function isChanged(path) {
  if (!props.baseline) return false
  const before = pick(props.baseline, path)
  const after = pick(props.plan, path)
  return JSON.stringify(before ?? null) !== JSON.stringify(after ?? null)
}

function changedClass(path) {
  return { 'is-changed': isChanged(path) }
}

//: 是否存在任一变更（用于底部图例）
const hasDiff = computed(() => {
  if (!props.baseline) return false
  if (JSON.stringify(props.baseline) === JSON.stringify(props.plan)) return false
  return true
})
</script>

<style lang="scss" scoped>
.plan-view {
  display: flex;
  flex-direction: column;
  gap: var(--space-md);
  font-size: 13px;
  line-height: 1.7;
  color: var(--text-regular);
}

.plan-volume,
.plan-act {
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--overlay-subtle);
  overflow: hidden;
}

.plan-volume {
  padding: var(--space-md);
}

.plan-volume-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--space-sm);
  padding-bottom: var(--space-sm);
  margin-bottom: var(--space-sm);
  border-bottom: 1px solid var(--line-faint);
}

.plan-volume-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.plan-volume-name {
  margin-left: var(--space-xs);
}

.plan-volume-meta {
  font-size: 12px;
  color: var(--text-secondary);
}

.plan-field + .plan-field {
  margin-top: var(--space-sm);
}

.plan-label {
  display: block;
  margin-bottom: 2px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.plan-text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.plan-list {
  margin: 0;
  padding-left: 18px;
  list-style: disc;
}

.plan-list--event {
  list-style: none;
  padding-left: 0;
}

.plan-list li + li {
  margin-top: 2px;
}

.plan-tag {
  display: inline-block;
  min-width: 42px;
  margin-right: var(--space-xs);
  padding: 0 6px;
  border-radius: var(--radius-xs);
  background: var(--overlay-weak);
  font-size: 12px;
  color: var(--text-secondary);
  text-align: center;
}

.plan-hint {
  margin-left: var(--space-xs);
  font-size: 12px;
  color: var(--text-muted);
}

.plan-act-head {
  display: flex;
  align-items: center;
  gap: var(--space-sm);
  padding: 10px var(--space-md);
  background: var(--overlay-faint);
}

.plan-act-head.is-collapsible {
  cursor: pointer;
}

.plan-act-head.is-collapsible:hover {
  background: var(--overlay-soft);
}

.plan-act-caret {
  color: var(--text-secondary);
  transition: transform var(--transition-fast);
}

.plan-act-caret.is-open {
  transform: rotate(90deg);
}

.plan-act-range {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--text-muted);
}

.plan-act-title {
  font-weight: 600;
  color: var(--text-primary);
}

.plan-act-size {
  margin-left: auto;
  flex-shrink: 0;
  font-size: 12px;
  color: var(--text-secondary);
}

.plan-act-size.is-warn {
  color: var(--warning);
}

.plan-act-body {
  padding: var(--space-md);
  border-top: 1px solid var(--line-faint);
}

.plan-act-body .plan-field + .plan-field {
  margin-top: var(--space-sm);
}

/* 字段路径 diff 高亮 */
.is-changed {
  border-radius: var(--radius-xs);
  background: rgba(251, 191, 36, 0.12);
  box-shadow: 0 0 0 2px rgba(251, 191, 36, 0.12);
}

.plan-label.is-changed,
.plan-act-title.is-changed {
  padding: 0 4px;
  color: var(--warning);
}

.plan-diff-tip {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
}

.plan-diff-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--warning);
}
</style>