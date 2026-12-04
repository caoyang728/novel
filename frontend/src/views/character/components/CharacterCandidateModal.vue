<template>
  <AppModal
    :visible="visible"
    :title="modalTitle"
    width="860px"
    @update:visible="$emit('update:visible', $event)"
  >
    <div class="modal-body-wrapper">
      <!-- 检测阶段 -->
      <div
        v-if="phase === 'candidates'"
        class="candidate-phase"
      >
        <!-- 流式分析阶段 -->
        <div
          v-if="streaming"
          class="streaming-phase"
        >
          <div class="streaming-header">
            <div class="streaming-spinner" />
            <span class="streaming-label">{{ streamingLabel }}</span>
          </div>
          <div
            ref="terminalRef"
            class="streaming-terminal"
          >
            <span class="streaming-text">{{ streamingText }}</span>
            <span class="streaming-cursor" />
          </div>
        </div>
        <!-- 候选列表阶段 -->
        <div
          v-else
          v-loading="loading"
          :element-loading-text="loadingText"
          class="candidate-body"
        >
          <div class="candidate-summary">
            <span class="summary-item">共识别 <b>{{ totalIdentified }}</b> 个角色</span>
            <span
              v-if="newCount > 0"
              class="summary-item new"
            >新角色 <b>{{ newCount }}</b></span>
            <span
              v-if="existingNoConflictCount > 0"
              class="summary-item existing"
            >已有角色 <b>{{ existingNoConflictCount }}</b>（无冲突）</span>
            <span
              v-if="conflicts.length > 0"
              class="summary-item conflict"
            >需修正 <b>{{ conflicts.length }}</b></span>
          </div>

          <div class="candidate-list">
            <div
              v-if="candidates.length === 0 && conflicts.length === 0 && !loading"
              class="candidate-empty"
            >
              <el-icon class="empty-icon">
                <Warning />
              </el-icon>
              <span>未识别到角色，请检查大纲内容是否充分</span>
            </div>
            <div
              v-for="(item, idx) in candidates"
              :key="idx"
              class="candidate-card"
              :class="{ 'is-existing': !item.is_new, 'is-selected': item.selected, 'is-editing': editingIdx === idx }"
            >
              <!-- 查看模式 -->
              <template v-if="editingIdx !== idx">
                <div class="card-header">
                  <el-checkbox
                    v-model="item.selected"
                    :disabled="!item.is_new"
                  />
                  <span class="card-name">{{ item.name }}</span>
                  <!-- 标签组：紧挨名字排成一行 -->
                  <div class="card-meta">
                    <el-tag v-if="!item.is_new" size="small" type="info" effect="plain">已有</el-tag>
                    <el-tag v-else size="small" type="success" effect="dark">新</el-tag>
                    <el-tag size="small" effect="plain">
                      {{ item.role_type || '未知' }}
                    </el-tag>
                    <span v-if="item.gender" class="card-gender">{{ item.gender }}</span>
                    <span v-if="item.age" class="card-age">{{ item.age }}岁</span>
                  </div>
                  <el-icon
                    v-if="item.is_new"
                    class="card-edit-btn"
                    title="编辑候选角色"
                    @click.stop="startEdit(idx)"
                  >
                    <Edit />
                  </el-icon>
                </div>
                <!-- 已有角色只展示 card-header，明细不再重复占用空间 -->
                <div v-if="item.is_new" class="card-details">
                  <div v-if="item.identity" class="detail-row">
                    <span class="detail-label">身份：</span>
                    <span>{{ item.identity }}</span>
                  </div>
                  <div v-if="item.faction" class="detail-row">
                    <span class="detail-label">势力：</span>
                    <span>{{ item.faction }}</span>
                  </div>
                </div>
                <div v-if="item.is_new && item.content" class="card-content-preview">
                  <div class="detail-row">
                    <span class="detail-label">内容：</span>
                    <span>{{ truncate(item.content, 200) }}</span>
                  </div>
                </div>
                <div v-if="item.is_new && item.relationships?.length" class="card-details">
                  <div class="detail-row">
                    <span class="detail-label">关系：</span>
                    <span>{{ formatRelationships(item.relationships) }}</span>
                  </div>
                </div>
              </template>

              <!-- 编辑模式 -->
              <template v-else>
                <div class="edit-form">
                  <div class="edit-row-group">
                    <div class="edit-row">
                      <label class="edit-label">姓名</label>
                      <el-input
                        v-model="editDraft.name"
                        size="small"
                        placeholder="角色名称"
                        maxlength="100"
                        class="edit-input"
                      />
                    </div>
                    <div class="edit-row">
                      <label class="edit-label">势力</label>
                      <el-input
                        v-model="editDraft.faction"
                        size="small"
                        placeholder="如：青云门"
                        maxlength="100"
                        class="edit-input"
                      />
                    </div>
                  </div>
                  <!-- 定位 / 性别 / 年龄 三项同行 -->
                  <div class="edit-row-group">
                    <div class="edit-row">
                      <label class="edit-label">角色定位</label>
                      <el-select
                        v-model="editDraft.role_type"
                        size="small"
                        class="edit-input"
                      >
                        <el-option label="主角" value="主角"/>
                        <el-option label="反派" value="反派"/>
                        <el-option label="配角" value="配角"/>
                        <el-option label="路人" value="路人"/>
                      </el-select>
                    </div>
                    <div class="edit-row">
                      <label class="edit-label">性别</label>
                      <el-select
                        v-model="editDraft.gender"
                        size="small"
                        class="edit-input"
                      >
                        <el-option label="男" value="男"/>
                        <el-option label="女" value="女"/>
                        <el-option label="未知" value="未知"/>
                      </el-select>
                    </div>
                    <div class="edit-row">
                      <label class="edit-label">年龄</label>
                      <el-input-number
                        v-model="editDraft.age"
                        size="small"
                        :min="0"
                        :max="9999"
                        controls-position="right"
                        class="edit-input"
                      />
                    </div>
                  </div>
                  <div class="edit-row">
                    <label class="edit-label">身份/称号</label>
                    <el-input
                      v-model="editDraft.identity"
                      size="small"
                      placeholder="如：青云门执法堂首座"
                      maxlength="200"
                      class="edit-input"
                    />
                  </div>
                  <div class="edit-actions">
                    <AppButton
                      variant="default"
                      size="small"
                      @click="cancelEdit"
                    >
                      <el-icon><Close /></el-icon> 取消
                    </AppButton>
                    <AppButton
                      variant="accent"
                      size="small"
                      @click="confirmEdit"
                    >
                      <el-icon><Check /></el-icon> 确认
                    </AppButton>
                  </div>
                </div>
              </template>
            </div>
            <!-- 冲突卡片：已有角色与大纲冲突，只允许逐字段修正（content / relationships 不参与） -->
            <div
              v-for="(conflict, ci) in conflicts"
              :key="`conflict-${ci}`"
              class="conflict-card"
            >
              <div class="card-header">
                <span class="card-name">{{ conflict.name }}</span>
                <el-tag
                  size="small"
                  type="warning"
                  effect="dark"
                >
                  需修改
                </el-tag>
              </div>
              <div
                v-if="conflict.reason"
                class="conflict-reason"
              >
                {{ conflict.reason }}
              </div>
              <div
                v-if="conflict.changes?.length"
                class="conflict-changes"
              >
                <div
                  v-for="(change, fi) in conflict.changes"
                  :key="fi"
                  class="change-row"
                >
                  <el-checkbox v-model="change.selected" />
                  <span class="change-label">{{ change.label }}：</span>
                  <span class="change-old">{{ change.old || '（空）' }}</span>
                  <el-icon class="change-arrow">
                    <Right />
                  </el-icon>
                  <span class="change-new">{{ change.new }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 结果阶段 -->
      <div
        v-else-if="phase === 'result'"
        class="result-phase"
      >
        <div class="result-body">
          <div
            v-if="createdCount > 0"
            class="result-success"
          >
            <el-icon class="result-icon">
              <CircleCheck />
            </el-icon>
            <span>成功创建 <b>{{ createdCount }}</b> 个角色</span>
          </div>
          <div
            v-if="updatedCount > 0"
            class="result-success"
          >
            <el-icon class="result-icon">
              <CircleCheck />
            </el-icon>
            <span>已更新 <b>{{ updatedCount }}</b> 个角色的设定</span>
          </div>
          <div
            v-if="resultErrors.length"
            class="result-errors"
          >
            <div
              v-for="(err, i) in resultErrors"
              :key="i"
              class="result-error-item"
            >
              {{ err }}
            </div>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <AppButton @click="close">
        {{ phase === 'result' ? '关闭' : '取消' }}
      </AppButton>
      <AppButton
        v-if="phase === 'candidates'"
        variant="accent"
        :loading="creating"
        :disabled="selectedNewCount === 0 && selectedChangeCount === 0"
        @click="handleBatchCreate"
      >
        <el-icon><Plus /></el-icon>
        {{ footerActionText }}
      </AppButton>
    </template>
  </AppModal>
</template>

<script setup>
import { ref, computed, watch, nextTick, onUnmounted } from 'vue'
import { Plus, CircleCheck, Warning, Edit, Check, Close, Right } from '@element-plus/icons-vue'
import AppModal from '@/components/common/AppModal.vue'
import AppButton from '@/components/common/AppButton.vue'
import { streamRequestRaw } from '@/api/sse'
import { characterApi } from '@/api/character'
import { showSuccess, showError } from '@/utils/notify'
import { normalizeRoleType } from '../characterUtils'

const props = defineProps({
  visible: { type: Boolean, default: false },
  projectId: { type: [String, Number], default: '' },
  source: { type: String, default: 'outline' }, // outline | volume | chapter
  volumeId: { type: [String, Number], default: null },
  outlineId: { type: [String, Number], default: null },
})

const emit = defineEmits(['update:visible', 'created'])

const SOURCE_TITLES = {
  outline: '从大纲生成角色',
  volume: '从卷生成角色',
  chapter: '章节中发现新角色',
}

const SOURCE_LABELS = {
  outline: '大纲',
  volume: '卷',
  chapter: '章节',
}

const loading = ref(false)
const creating = ref(false)
const streaming = ref(false)
const streamingText = ref('')
// 流式阶段的进度文案：后端分片抽取时经 `status` 事件下发（第 N/M 个分片…）
const streamingLabel = ref('AI 正在分析，提取角色信息...')
const phase = ref('candidates') // candidates | result
const candidates = ref([])
const conflicts = ref([])
const existingCharacters = ref([])
const createdCount = ref(0)
const updatedCount = ref(0)
const resultErrors = ref([])
const terminalRef = ref(null)
let abortController = null

const modalTitle = computed(() => SOURCE_TITLES[props.source] || '生成角色')
const loadingText = computed(() => creating.value ? '正在创建角色...' : 'AI 正在分析中...')
const newCount = computed(() => candidates.value.length)
// 已有角色总数 - 有冲突的 = 无冲突的（无冲突不占卡片，只体现在汇总计数里）
const existingNoConflictCount = computed(
  () => Math.max(0, existingCharacters.value.length - conflicts.value.length),
)
const totalIdentified = computed(
  () => newCount.value + existingNoConflictCount.value + conflicts.value.length,
)
const selectedNewCount = computed(() => candidates.value.filter(c => c.selected).length)
const selectedChangeCount = computed(
  () => conflicts.value.reduce(
    (sum, c) => sum + (c.changes || []).filter(ch => ch.selected).length, 0,
  ),
)
const footerActionText = computed(() => {
  const parts = []
  if (selectedNewCount.value > 0) parts.push(`创建 ${selectedNewCount.value} 个角色`)
  if (selectedChangeCount.value > 0) parts.push(`修正 ${selectedChangeCount.value} 处`)
  return parts.join(' · ') || '无可提交内容'
})

function truncate(str, len) {
  if (!str) return ''
  return str.length > len ? str.slice(0, len) + '...' : str
}

function formatRelationships(rels) {
  if (!Array.isArray(rels)) return ''
  return rels.map(r => {
    if (typeof r === 'object') {
      return `${r.targetName}(${r.relationshipType})`
    }
    return String(r)
  }).join('、')
}

function close() {
  // 关闭时中止 SSE 流
  if (abortController) {
    abortController.abort()
    abortController = null
  }
  emit('update:visible', false)
}

onUnmounted(() => {
  if (abortController) {
    abortController.abort()
    abortController = null
  }
})

// ---- 内联编辑 ----
const editingIdx = ref(-1)
const editDraft = ref({})

function startEdit(idx) {
  const c = candidates.value[idx]
  editDraft.value = {
    name: c.name || '',
    faction: c.faction || '',
    role_type: c.role_type || '配角',
    gender: c.gender || '未知',
    age: c.age ?? null,
    identity: c.identity || '',
  }
  editingIdx.value = idx
}

function confirmEdit() {
  const idx = editingIdx.value
  if (idx < 0) return
  const c = candidates.value[idx]
  c.name = editDraft.value.name.trim() || c.name
  c.faction = (editDraft.value.faction || '').trim()
  c.role_type = normalizeRoleType(editDraft.value.role_type)
  c.gender = editDraft.value.gender
  c.age = editDraft.value.age === '' || editDraft.value.age === null ? null : Number(editDraft.value.age)
  c.identity = editDraft.value.identity
  editingIdx.value = -1
}

function cancelEdit() {
  editingIdx.value = -1
}

async function fetchCandidates() {
  if (!props.projectId) return
  loading.value = true
  streaming.value = true
  streamingText.value = ''
  streamingLabel.value = `AI 正在分析${SOURCE_LABELS[props.source] || '内容'}，提取角色信息...`
  phase.value = 'candidates'
  candidates.value = []
  conflicts.value = []
  resultErrors.value = []
  createdCount.value = 0
  updatedCount.value = 0

  // 构建请求 URL 和 body
  let url, body
  if (props.source === 'volume') {
    url = `/api/projects/${props.projectId}/characters/generate-from-volume/`
    body = { volume_id: props.volumeId }
  } else {
    url = `/api/projects/${props.projectId}/characters/generate-from-outline/`
    body = { outline_id: props.outlineId }
  }

  abortController = new AbortController()

  try {
    await streamRequestRaw(
      url,
      {
        method: 'POST',
        body,
        signal: abortController.signal,
        timeout: 600000,
        // onEvent: 消费 status 事件更新进度文案（分片并行抽取时下发）
        onEvent: (evt) => {
          if (evt.type === 'status' && evt.message) {
            streamingLabel.value = evt.message
          }
        },
        // onComplete: 解析最终候选列表与冲突项
        onComplete: (evt) => {
          const list = Array.isArray(evt.candidates) ? evt.candidates : []
          existingCharacters.value = evt.existing_characters || []
          candidates.value = list.map(c => ({
            ...c,
            selected: true,
            expanded: false,
          }))
          conflicts.value = (Array.isArray(evt.conflicts) ? evt.conflicts : []).map(c => ({
            ...c,
            changes: (c.changes || []).map(change => ({ ...change, selected: true })),
          }))
        },
      },
      // onChunk: 实时追加流式文本
      (chunk) => {
        streamingText.value += chunk
        // 自动滚动到底部
        nextTick(() => {
          if (terminalRef.value) {
            terminalRef.value.scrollTop = terminalRef.value.scrollHeight
          }
        })
      },
    )
  } catch (err) {
    if (err.message !== '请求已取消或超时') {
      console.error('生成角色候选失败:', err)
      showError(err.message || '生成失败，请重试')
      close()
    }
  } finally {
    streaming.value = false
    loading.value = false
    abortController = null
  }
}

async function handleBatchCreate() {
  const selected = candidates.value.filter(c => c.selected)
  // updates 只带勾选中的字段，且只允许后端白名单内的字段
  const updates = conflicts.value
    .map(c => ({
      name: c.name,
      changes: Object.fromEntries(
        (c.changes || []).filter(ch => ch.selected).map(ch => [ch.field, ch.new]),
      ),
    }))
    .filter(u => Object.keys(u.changes).length > 0)

  if (!selected.length && !updates.length) {
    showError('请至少选择一个要创建的角色或要修正的字段')
    return
  }
  creating.value = true
  try {
    const characters = selected.map(c => ({
      name: c.name,
      role_type: c.role_type || '配角',
      gender: c.gender || '未知',
      age: c.age || null,
      identity: c.identity || '',
      faction: c.faction || '',
      tagline: c.tagline || '',
      content: c.content || '',
      relationships: c.relationships || [],
      source: props.source === 'outline' ? 'outline_extract'
        : props.source === 'volume' ? 'volume_extract'
        : 'chapter_discover',
    }))
    const res = await characterApi.batchCreate(props.projectId, { characters, updates })
    createdCount.value = res.created_count || 0
    updatedCount.value = res.updated_count || 0
    resultErrors.value = res.errors || []
    phase.value = 'result'
    if (createdCount.value > 0 || updatedCount.value > 0) {
      const parts = []
      if (createdCount.value > 0) parts.push(`成功创建 ${createdCount.value} 个角色`)
      if (updatedCount.value > 0) parts.push(`已更新 ${updatedCount.value} 个角色`)
      showSuccess(parts.join('，'))
      emit('created')
    }
  } catch (err) {
    console.error('批量创建角色失败:', err)
    showError(err.message || '创建失败，请重试')
  } finally {
    creating.value = false
  }
}

watch(
  () => props.visible,
  (v) => {
    if (v) {
      fetchCandidates()
    }
  },
)
</script>

<style lang="scss" scoped>
/*
  布局结构 (纯 flex，无固定高度):
  el-dialog.app-glass-dialog (flex column, max-height: 90vh)
  ├── el-dialog__header (固定)
  ├── el-dialog__body (flex: 1, flex column, overflow: hidden)
  │   └── .app-modal-body (flex: 1, flex column)
  │       └── .modal-body-wrapper (flex: 1, flex column, overflow: hidden)
  │           ├── .candidate-phase (flex: 1, flex column) — 检测阶段
  │           │   ├── .streaming-phase (flex: 1, flex column)
  │           │   │   └── .streaming-terminal (flex: 1, overflow-y: auto) ← 占满剩余空间
  │           │   └── .candidate-body (flex: 1, flex column) — 候选列表阶段
  │           │       ├── .candidate-summary (固定, flex-shrink: 0)
  │           │       └── .candidate-list (flex: 1, overflow-y: auto) ← 内部滚动
  │           └── .result-phase (flex: 1, flex column) — 结果阶段
  └── el-dialog__footer (固定)
*/

.modal-body-wrapper {
  flex: 1;
  min-height: 360px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.candidate-phase,
.result-phase {
  flex: 1;
  min-height: 360px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* ---- 流式分析阶段 ---- */
.streaming-phase {
  flex: 1;
  min-height: 0; /* 让终端能吃掉 header 之外的剩余高度 */
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.streaming-header {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--radius-sm);
  background: rgba(99, 102, 241, 0.08);
  border: 1px solid var(--glass-border);
  font-size: 13px;
  color: var(--text-secondary);
}

.streaming-spinner {
  width: 14px;
  height: 14px;
  border: 2px solid rgba(99, 102, 241, 0.25);
  border-top-color: var(--primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
  flex-shrink: 0;
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

.streaming-label {
  font-weight: 500;
}

.streaming-terminal {
  flex: 1;
  min-height: 120px;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  background: var(--code-bg);
  border: 1px solid var(--glass-border);
  font-family: 'SF Mono', 'Fira Code', 'Consolas', monospace;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-all;
}

.streaming-text {
  opacity: 0.85;
}

.streaming-cursor {
  display: inline-block;
  width: 6px;
  height: 14px;
  background: var(--primary);
  margin-left: 1px;
  vertical-align: text-bottom;
  animation: blink 1s step-end infinite;
}

@keyframes blink {
  50% { opacity: 0; }
}

/* 候选阶段的 flex 传递层：缺失会让 .candidate-list 的 flex:1 失效，导致列表撑破容器且无法滚动 */
.candidate-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.candidate-summary {
  display: flex;
  gap: 16px;
  align-items: center;
  padding: 10px 14px;
  margin-bottom: 14px;
  border-radius: var(--radius-sm);
  background: rgba(99, 102, 241, 0.08);
  border: 1px solid var(--glass-border);
  font-size: 13px;
  color: var(--text-secondary);
  flex-shrink: 0;

  b {
    color: var(--text-primary);
    font-size: 15px;
  }

  .summary-item.new b { color: var(--success); }
  .summary-item.existing b { color: var(--text-muted); }
  .summary-item.conflict b { color: var(--warning); }
}

.candidate-list {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow-y: auto;
}

.candidate-empty {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--text-muted);
  font-size: 14px;

  .empty-icon {
    font-size: 36px;
    opacity: 0.4;
  }
}

.candidate-card {
  padding: 16px 18px;
  border-radius: var(--radius-md);
  background: var(--overlay-subtle);
  border: 1px solid var(--glass-border);
  transition: all 0.2s;
  flex-shrink: 0; /* 列表溢出时不被压缩，交由 .candidate-list 滚动 */

  &:hover {
    border-color: var(--line-strong);
    background: var(--overlay-soft);
  }

  &.is-selected {
    border-color: var(--primary);
    background: rgba(99, 102, 241, 0.06);
  }

  &.is-existing {
    opacity: 0.55;
  }
}

.card-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.card-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

/* 标签组：紧挨角色名排成一行，多余空间留给右侧编辑按钮 */
.card-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.card-gender,
.card-age {
  font-size: 12px;
  color: var(--text-muted);
}

.card-details {
  // padding-left: 32px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.detail-row {
  font-size: 13px;
  line-height: 1.7;
  color: var(--text-secondary);

  .detail-label {
    color: var(--text-muted);
    flex-shrink: 0;
  }
}

.card-expand {
  padding-left: 32px;
  margin-top: 6px;
}

/* ---- 冲突卡片（已有角色需修正，只允许字段级覆盖）---- */
.conflict-card {
  padding: 16px 18px;
  border-radius: var(--radius-md);
  background: rgba(251, 191, 36, 0.06);
  border: 1px solid rgba(251, 191, 36, 0.35);
  flex-shrink: 0;

  .card-header {
    margin-bottom: 0;

    /* 冲突卡片：角色名左、状态标签右，保持原有对排 */
    .card-name {
      margin-right: auto;
    }
  }
}

.conflict-reason {
  margin-top: 8px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--text-secondary);
}

.conflict-changes {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 10px;
  padding-left: 4px;
}

.change-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.change-label {
  color: var(--text-muted);
  flex-shrink: 0;
}

.change-old {
  color: var(--text-muted);
  text-decoration: line-through;
}

.change-arrow {
  font-size: 12px;
  color: var(--text-muted);
}

.change-new {
  color: var(--warning);
  font-weight: 500;
}

.result-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
}

.result-success {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 16px;
  color: var(--text-primary);

  .result-icon {
    font-size: 24px;
    color: var(--success);
  }

  b {
    color: var(--success);
    font-size: 20px;
  }
}

.result-errors {
  width: 100%;
  max-width: 500px;
}

.result-error-item {
  font-size: 13px;
  color: var(--warning);
  padding: 6px 10px;
  background: rgba(251, 191, 36, 0.08);
  border-radius: var(--radius-sm);
  margin-bottom: 4px;
}

// 内联编辑
.card-edit-btn {
  /* 推到行末，独占最右侧；显式 36×36 方块 + 底色描边，一眼可见可点 */
  margin-left: auto;
  flex-shrink: 0;
  cursor: pointer;
  width: 20px;
  height: 20px;
  font-size: 22px;
  transition: all 0.2s;

  &:hover {
    color: var(--primary);
    background: rgba(99, 102, 241, 0.22);
    border-color: rgba(99, 102, 241, 0.6);
  }
}

.is-editing {
  border-color: var(--primary);
  background: rgba(99, 102, 241, 0.06);
}

.edit-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.edit-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* 一行内并排放 N 个字段（姓名+势力 / 定位+性别+年龄） */
.edit-row-group {
  display: flex;
  gap: 12px;

  .edit-row {
    flex: 1;
    min-width: 0;
  }
}

.edit-label {
  width: 72px;
  flex-shrink: 0;
  font-size: 12px;
  color: var(--text-muted);
  text-align: right;
}

.edit-input {
  flex: 1;
}

.edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}
</style>
