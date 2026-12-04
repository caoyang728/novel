<template>
  <div
    v-loading="docLoading"
    class="wv-doc-view"
  >
    <!-- Header 右侧：世界观版本下拉（与大纲 / 卷页保持一致的 el-select 外观） -->
    <Teleport
      defer
      to="#header-right-teleport"
    >
      <el-select
        :model-value="currentVersion?.id"
        size="small"
        class="header-version-select"
        style="width: 160px"
        placeholder="选择世界观版本"
        :no-data-text="'暂无世界观版本'"
        title="选择世界观版本（已删除版本可恢复）"
        @change="handleSelectVersion"
      >
        <el-option
          v-for="v in versions"
          :key="v.id"
          :label="`v${v.version_number}${v.is_deleted ? '（已删除）' : ''}${v.is_locked ? '（锁定）' : ''}`"
          :value="v.id"
        >
          <span class="header-version-option">
            <span class="header-version-option__label">v{{ v.version_number }}</span>
            <el-tag
              v-if="v.is_locked"
              size="small"
              type="warning"
              effect="dark"
              class="header-version-option__tag"
            >
              锁定
            </el-tag>
            <el-tag
              v-if="v.is_deleted"
              size="small"
              type="danger"
              effect="dark"
              class="header-version-option__tag"
            >
              已删除
            </el-tag>
          </span>
        </el-option>
      </el-select>
    </Teleport>

    <div class="wv-doc-workspace">
      <!-- 左：世界观文档编辑/预览 -->
      <section class="wv-doc-main glass-panel">
        <template v-if="currentVersion || content">
          <div class="wv-doc-toolbar">
            <div class="toolbar-left">
              <el-tag
                v-if="currentVersion"
                size="small"
                effect="dark"
                class="version-tag"
              >
                v{{ currentVersion.version_number }}
              </el-tag>
              <span class="word-count">{{ content.length }} 字</span>
              <template v-if="!locked">
                <AppButton
                  size="small"
                  variant="warning"
                  :disabled="isStreaming || readOnly"
                  @click="handleLock"
                >
                  <el-icon><Lock /></el-icon> 锁定
                </AppButton>
                <AppButton
                  size="small"
                  variant="danger"
                  :disabled="isStreaming || readOnly"
                  @click="handleDeleteVersion"
                >
                  <el-icon><Delete /></el-icon> 删除
                </AppButton>
                <AppButton
                  size="small"
                  variant="accent"
                  :loading="saving"
                  :disabled="isStreaming || !content.trim() || readOnly"
                  @click="handleSave"
                >
                  <el-icon><DocumentChecked /></el-icon> 保存
                </AppButton>
              </template>
              <template v-else>
                <AppButton
                  size="small"
                  variant="grey"
                  :disabled="readOnly"
                  @click="handleUnlock"
                >
                  <el-icon><Lock /></el-icon> 解锁
                </AppButton>
              </template>
              <AppButton
                size="small"
                :loading="saving"
                :disabled="isStreaming || !content.trim() || readOnly"
                @click="handleSaveAs"
              >
                <el-icon><DocumentCopy /></el-icon> 另存
              </AppButton>
            </div>
            <div class="toolbar-right">
              <!-- 锁定版本只能查看，不展示「编辑 / 预览」切换 -->
              <el-radio-group
                v-if="!locked"
                v-model="mode"
                size="small"
                class="mode-switch"
                :disabled="readOnly"
              >
                <el-radio-button value="edit">
                  <el-icon><EditPen /></el-icon> 编辑
                </el-radio-button>
                <el-radio-button value="preview">
                  <el-icon><View /></el-icon> 预览
                </el-radio-button>
              </el-radio-group>
            </div>
          </div>

          <div class="wv-doc-body">
            <el-input
              v-if="mode === 'edit'"
              v-model="content"
              type="textarea"
              class="wv-doc-textarea"
              :disabled="locked || readOnly"
              resize="none"
              placeholder="在这里编写世界观文档，或通过右侧 AI 助手描述需求自动生成..."
            />
            <div
              v-else
              class="wv-doc-preview"
            >
              <template v-if="content.trim()">
                <!--
                  Diff 展示逻辑（由 MarkdownRenderer 内置 LCS diff 算法处理）：
                  - highlightNew: content !== baseline 时为 true，触发 diff 模式
                  - baseline: 上次保存时的文档快照
                  - showRemoved: 是否显示被删除的内容（红色删除线）
                  - 流式对话期间：content 持续更新，baseline 保持不变 → diff 实时展示变更
                  - 保存/另存后：baseline 同步为 content → diff 消失
                  - 设计规范：对话只返回内容不自动保存，diff 对比的是"保存前后"的差异
                -->
                <MarkdownRenderer
                  :content="content"
                  :highlight-new="!locked && hasUnsavedChanges()"
                  :show-removed="!locked && hasUnsavedChanges()"
                  :baseline="baseline"
                />
              </template>
              <EmptyState
                v-else
                icon="Reading"
                text="暂无世界观文档"
              />
            </div>
          </div>
        </template>

        <EmptyState
          v-else
          icon="Reading"
          text="暂无世界观文档版本，在右侧 AI 助手中描述你的故事题材与设定，即可开始构建"
          class="wv-doc-empty"
        />
      </section>

      <!-- 右：AI 聊天 -->
      <ChatPanel
        class="wv-doc-chat"
        title="世界观构建助手"
        :messages="messages"
        :is-streaming="isStreaming"
        :streaming-msg-id="streamingMsgId"
        :disabled="chatLockedFinal"
        :locked="chatLockedFinal"
        :input-placeholder="chatLockedFinal ? '当前版本不可编辑' : '描述你想要的题材、风格、设定...'"
        @send="handleSend"
        @stop="stopStreaming"
        @new-chat="handleNewChat"
      >
        <template #header-actions>
          <el-select
            v-model="contextCount"
            size="small"
            class="context-select"
            title="对话携带的上下文轮数"
          >
            <el-option
              label="全部上下文"
              value="all"
            />
            <el-option
              label="最近 5 轮"
              value="5"
            />
            <el-option
              label="最近 10 轮"
              value="10"
            />
            <el-option
              label="最近 20 轮"
              value="20"
            />
          </el-select>
        </template>
        <template #message-end>
          <div
            v-if="quickOptions.length && !isStreaming"
            class="quick-options"
          >
            <button
              v-for="(opt, i) in quickOptions"
              :key="i"
              class="quick-option-btn"
              @click="handleSend(opt)"
            >
              {{ opt }}
            </button>
          </div>
        </template>
      </ChatPanel>

      <!-- 已删除版本覆盖层：模糊背景 + 恢复 / 预览 / 删除 -->
      <div
        v-if="isDeletedVersion && !overlayPreview"
        class="deleted-version-overlay"
      >
        <div class="deleted-overlay-body">
          <span class="deleted-overlay-title">该版本已删除（回收站）</span>
          <span class="deleted-overlay-sub">
            v{{ currentVersion?.version_number }}
            <!-- 犹豫期剩余天数：超过 7 天后不再展示 -->
            <template v-if="graceDays > 0"> · 犹豫期剩余 {{ graceDays }} 天</template>
          </span>
          <div class="deleted-overlay-actions">
            <AppButton
              variant="accent"
              @click="handleRestoreVersion"
            >
              <el-icon><RefreshLeft /></el-icon> 恢复
            </AppButton>
            <AppButton
              variant="grey"
              @click="handlePreviewDeleted"
            >
              <el-icon><View /></el-icon> 预览
            </AppButton>
            <AppButton
              variant="danger"
              :disabled="!deleteAllowed"
              :title="graceDays > 0 ? `犹豫期剩余 ${graceDays} 天，暂不可删` : ''"
              @click="handleDeleteDeleted"
            >
              <el-icon><Delete /></el-icon> 删除
            </AppButton>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, inject, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { EditPen, View, Lock, Delete, DocumentChecked, DocumentCopy, RefreshLeft } from '@element-plus/icons-vue'
import EmptyState from '@/components/common/EmptyState.vue'
import AppButton from '@/components/common/AppButton.vue'
import MarkdownRenderer from '@/components/common/MarkdownRenderer.vue'
import ChatPanel from '@/components/chat/ChatPanel.vue'
import { worldviewApi, worldviewUrls } from '@/api/worldview'
import { createSseController } from '@/api/sse'
import { useProjectId } from '@/composables/useProjectId'
import { useChat } from '@/composables/useChat'
import { useDiffBaseline } from '@/composables/useDiffBaseline'
import { showSuccess, showError, showWarning } from '@/utils/notify'
import { showConfirmModal } from '@/utils/modal'

const setPageHeader = inject('setPageHeader')
const { projectId } = useProjectId()

const sseController = createSseController()

const {
  messages,
  isStreaming,
  stopStreaming,
  clearMessages,
} = useChat()

// ---- 版本与内容状态 ----
const docLoading = ref(false)
const saving = ref(false)
const versions = ref([])
const currentVersion = ref(null)
// content / baseline / hasUnsavedChanges 由 useDiffBaseline 统一管理
// （baseline 为上次保存时的快照，用于未保存检测与 diff 高亮）
const { content, baseline, hasUnsavedChanges, reset, loadSnapshot, commit, revert } = useDiffBaseline()
const mode = ref('preview')
// 保存时才持久化的最后一条 AI 消息
const pendingQuestion = ref('')
const pendingOptions = ref([])
const contextCount = ref('5')
const streamingMsgId = ref(null) // 当前正在流式的消息 ID
let typewriterTimer = null // 打字机效果定时器引用

const locked = computed(() => !!currentVersion.value?.is_locked)

// ---- 已删除版本（级联软删）恢复/预览/删除 ----
const DELETION_GRACE_DAYS = 7 // 犹豫期（天）
const overlayPreview = ref(false) // 覆盖层「预览」只读态
const isDeletedVersion = computed(() => !!currentVersion.value?.is_deleted)
const deletedAt = computed(() => currentVersion.value?.deleted_at || null)
const graceDays = computed(() => remainingGraceDays(deletedAt.value))
const deleteAllowed = computed(() => graceDays.value <= 0)
// 已删除版本预览后进入纯只读：禁一切编辑/生成/AI
const readOnly = computed(() => isDeletedVersion.value && overlayPreview.value)
const chatLockedFinal = computed(() => locked.value || readOnly.value)

/** 剩余犹豫期天数（不足/为 0 返回 0 表示可删除；deleted_at 缺失视为不可删保护） */
function remainingGraceDays(deletedAt) {
  if (!deletedAt) return 1
  const ts = new Date(deletedAt).getTime()
  if (Number.isNaN(ts)) return 1
  const elapsedDays = (Date.now() - ts) / 86400000
  return Math.max(0, Math.ceil(DELETION_GRACE_DAYS - elapsedDays))
}

/** 滚动聊天面板到底部 */
function scrollChatToBottom() {
  nextTick(() => {
    setTimeout(() => {
      const container = document.querySelector('.chat-panel-messages')
      if (container) container.scrollTop = container.scrollHeight
    }, 100)
  })
}

// ---- Diff 预览（baseline 对比机制） ----
// 核心设计：content.value 是当前文档内容，baseline.value 是上次保存时的快照。
// 当 content !== baseline 时，MarkdownRenderer 以 LCS 行级 diff 高亮展示变更（绿色=新增，红色=删除）。
//
// baseline 同步时机（且仅在以下时机同步）：
//   1. doLoadVersion()     — 加载历史版本 → baseline = 保存的内容
//   2. handleSave()        — 保存当前版本 → baseline = content（diff 消失）
//   3. handleSaveAs()      — 另存新版本   → baseline = content（diff 消失）
//
// baseline 不同步的时机：
//   - handleSend() 流式完成后 → content 更新但 baseline 不变 → diff 持续显示
//   - 用户手动编辑 textarea → content 更新但 baseline 不变 → diff 持续显示
//
// 这确保了：对话只展示变更 diff，不自动保存；用户手动保存/另存后变更被持久化，diff 清除。

// ---- 快捷选项 ----
const quickOptions = ref([])

const lastAssistantOptions = computed(() => {
  const msgs = messages.value
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (m.role === 'assistant' && (m.content || m.question) && Array.isArray(m.options) && m.options.length) {
      return [...m.options]
    }
  }
  return []
})

watch(lastAssistantOptions, (opts) => {
  quickOptions.value = opts
})

let msgSeq = 0
function nextMsgId() {
  msgSeq += 1
  return Date.now() + msgSeq
}

/** 根据 id 查找消息在 messages 中的索引（避免 indexOf 对象引用在 Vue 响应式代理中失效） */
function findMsgIndexById(id) {
  return messages.value.findIndex((m) => m.id === id)
}

/** 通过 id 更新消息内容并触发响应式 */
function updateMsgById(id, patch) {
  const idx = findMsgIndexById(id)
  if (idx !== -1) {
    messages.value[idx] = { ...messages.value[idx], ...patch }
  }
}

// ---- 版本加载 ----
async function loadVersions(selectId = null) {
  docLoading.value = true
  try {
    const res = await worldviewApi.getList(projectId.value)
    const data = res || {}
    versions.value = data.versions || []
    if (selectId) {
      const target = versions.value.find((v) => v.id === selectId)
      if (target) {
        await doLoadVersion(target)
        return
      }
    }
    if (versions.value.length > 0) {
      await doLoadVersion(versions.value[0])
    } else {
      // 无版本时：加载文档内容，显示虚拟 v1
      currentVersion.value = { id: null, version_number: 1, is_locked: false }
      try {
        const docRes = await worldviewApi.get(projectId.value)
        const docData = docRes || {}
        loadSnapshot(docData.content)
      } catch (e) { console.warn('加载文档内容失败:', e) }
    }
  } catch {
    // request.js 已统一提示
  } finally {
    docLoading.value = false
  }
}

async function doLoadVersion(version, { reloadChat = false } = {}) {
  try {
    const res = await worldviewApi.getVersion(projectId.value, version.id)
    const data = res || {}
    currentVersion.value = {
      ...version,
      version_number: data.version_number ?? version.version_number,
      is_locked: data.is_locked ?? version.is_locked,
      last_question: data.last_question || '',
      last_options: data.last_options || [],
    }
    loadSnapshot(data.content)
    mode.value = 'preview'
    // 切换版本后重置覆盖层预览态（由 data.is_deleted 驱动，切回已删除版本仍回模糊态）
    overlayPreview.value = false
    // 重置 pending 数据为版本中保存的值
    pendingQuestion.value = data.last_question || ''
    pendingOptions.value = data.last_options || []
    // 聊天重载由 watch(currentVersion) 统一处理，此处不再重复 clearMessages
  } catch {
    // 统一提示
  }
}

function handleSelectVersion(versionId) {
  const version = versions.value.find((v) => v.id === versionId)
  if (!version || version.id === currentVersion.value?.id) return
  if (isStreaming.value) {
    showWarning('AI 正在生成内容，请等待完成后再切换版本')
    return
  }
  if (hasUnsavedChanges()) {
    showConfirmModal({
      title: '未保存的修改',
      message: '当前文档有未保存的修改，切换版本将丢失。确定切换吗？',
      confirmText: '切换',
      onConfirm: (close) => {
        close()
        doLoadVersion(version, { reloadChat: true })
      },
      onCancel: () => {
        // 取消切换：下拉框由 :model-value 绑定 currentVersion，无需手动重置
        // refreshHeader()
      },
    })
    return
  }
  doLoadVersion(version, { reloadChat: true })
}

// ---- Header 右侧：版本选择下拉（改为模板内 el-select + Teleport，不再使用 v-html） ----

/** 刷新版本列表元数据（不重新加载版本内容，避免清空聊天） */
async function refreshVersionList(switchToId = null) {
  const res = await worldviewApi.getList(projectId.value)
  const data = res || {}
  versions.value = data.versions || []
  // 切换到指定版本（如另存后跳转到新版本）
  if (switchToId) {
    const target = versions.value.find(v => v.id === switchToId)
    if (target) {
      currentVersion.value = {
        ...target,
        last_question: pendingQuestion.value || '',
        last_options: pendingOptions.value || [],
      }
    }
  } else if (currentVersion.value?.id) {
    // 保持当前版本，同步最新状态（如 is_locked）
    const updated = versions.value.find(v => v.id === currentVersion.value.id)
    if (updated) {
      currentVersion.value = {
        ...updated,
        last_question: currentVersion.value.last_question || '',
        last_options: currentVersion.value.last_options || [],
      }
    }
  }
  // refreshHeader()  // 下拉由模板 el-select 绑定 versions / currentVersion，无需手动刷新
}

watch(currentVersion, (newVal, oldVal) => {
  // refreshHeader()  // 同上：模板绑定已自动同步
  // 版本切换时自动重载聊天
  if (newVal && oldVal && newVal.id !== oldVal.id && !isStreaming.value) {
    clearMessages()
    if (!locked.value) loadWelcome()
  }
})

// ---- 版本操作 ----
async function handleSave() {
  // 保存按钮：将对话产生的内容变更持久化到当前版本。
  // 保存后 baseline.value = content.value，diff 消失。
  // 后续对话会再次产生 content !== baseline，diff 重新出现。
  // 返回是否保存成功，供「未保存修改时锁定」流程判断是否继续。
  if (!projectId.value) return false
  if (!content.value.trim()) {
    showError('文档为空，无法保存')
    return false
  }
  saving.value = true
  try {
    // 有当前版本则更新，无则创建新版本
    const saveData = {
      content: content.value,
      last_question: pendingQuestion.value,
      last_options: pendingOptions.value,
    }
    if (currentVersion.value?.id) {
      saveData.version_id = currentVersion.value.id
      await worldviewApi.updateVersion(projectId.value, saveData)
    } else {
      await worldviewApi.saveVersion(projectId.value, saveData)
    }
    showSuccess('已保存')
    commit()
    // 刷新版本列表，保持当前版本选中（刷新失败不影响保存结果）
    try {
      await refreshVersionList()
    } catch (e) { console.warn('刷新版本列表失败:', e) }
    return true
  } catch (err) {
    showError('保存失败')
    console.error(err)
    return false
  } finally {
    saving.value = false
  }
}

async function handleSaveAs() {
  // 另存按钮：将当前内容创建为新版本。保存后 baseline.value = content.value，diff 消失。
  if (!projectId.value) return
  if (!content.value.trim()) {
    showError('文档为空，无法保存')
    return
  }
  showConfirmModal({
    title: '另存为新版本',
    message: '将当前内容保存为一个新的版本？',
    confirmText: '确认另存',
    variant: 'accent',
    onConfirm: async (close) => {
      close()
      saving.value = true
      try {
        const res = await worldviewApi.saveVersion(projectId.value, {
          content: content.value,
          last_question: pendingQuestion.value,
          last_options: pendingOptions.value,
        })
        const data = res || {}
        showSuccess(`已保存为 v${data.version_number || '?'} 版本`)
        commit()
        // 刷新版本列表并切换到新版本（刷新失败不影响保存结果）
        try {
          await refreshVersionList(data.id)
        } catch (e) { console.warn('刷新版本列表失败:', e) }
      } catch (err) {
        showError('另存失败')
        console.error(err)
      } finally {
        saving.value = false
      }
    },
  })
}

async function handleLock() {
  if (!currentVersion.value) return
  // 有未保存修改时先拦截：提示需先保存，避免「锁定」静默丢弃修改
  if (hasUnsavedChanges()) {
    showConfirmModal({
      title: '需要先保存',
      message: '当前版本有未保存的修改，锁定前需要先保存，否则这些修改将丢失。',
      confirmText: '保存并锁定',
      cancelText: '取消',
      variant: 'accent',
      onConfirm: async (close) => {
        close()
        const ok = await handleSave()
        if (ok) lockVersion()
      },
    })
    return
  }
  lockVersion()
}

function lockVersion() {
  showConfirmModal({
    title: '锁定版本',
    message: `确定锁定 v${currentVersion.value.version_number} 版本吗？锁定后将无法修改文档内容和发送聊天消息。`,
    confirmText: '确认锁定',
    variant: 'accent',
    onConfirm: async (close) => {
      close()
      try {
        await worldviewApi.lock(projectId.value, currentVersion.value.id)
        showSuccess('版本已锁定')
        clearMessages()
        await loadVersions(currentVersion.value.id)
      } catch {
        // request.js 已统一提示后端错误
      }
    },
  })
}

async function handleUnlock() {
  if (!currentVersion.value) return
  showConfirmModal({
    title: '解锁版本',
    message: `确定解锁 v${currentVersion.value.version_number} 版本吗？解锁后可编辑文档内容和发送聊天消息。`,
    confirmText: '确认解锁',
    variant: 'accent',
    onConfirm: async (close) => {
      close()
      try {
        await worldviewApi.unlock(projectId.value, currentVersion.value.id)
        showSuccess('版本已解锁')
        await loadVersions(currentVersion.value.id)
        clearMessages()
        loadWelcome()
      } catch {
        // request.js 已统一提示后端错误（含「已被 N 个大纲版本引用，无法解锁」的引用拦截文案）
      }
    },
  })
}

async function handleDeleteVersion() {
  if (!currentVersion.value) return
  if (currentVersion.value.is_locked) {
    showWarning('锁定版本不能删除，请先解锁')
    return
  }
  const deletedVersionId = currentVersion.value.id
  showConfirmModal({
    title: '删除版本',
    message: `确定删除 v${currentVersion.value.version_number} 版本吗？将级联移入回收站（含其下卷版本与下游数据），可在 7 天犹豫期内恢复。`,
    confirmText: '删除',
    cancelText: '取消',
    danger: true,
    onConfirm: async (close) => {
      close()
      try {
        await worldviewApi.remove(projectId.value, deletedVersionId)
        showSuccess('版本已移入回收站')
        // 重新加载版本列表并切换到最新版本
        await loadVersions()
        // loadVersions 会加载 versions[0]（最新版本），确保聊天也重新加载
        if (currentVersion.value && !locked.value) {
          clearMessages()
          loadWelcome()
        }
      } catch {
        // request.js 已统一提示后端错误（含「已被 N 个大纲版本引用，无法删除」的引用拦截文案）
      }
    },
  })
}

// ---- 已删除版本覆盖层：恢复 / 预览 / 删除（犹豫期） ----

/** 恢复：调 restore 接口，成功后刷新版本列表并选中恢复后的版本（进入正常态） */
async function handleRestoreVersion() {
  if (!isDeletedVersion.value || !currentVersion.value?.id) return
  showConfirmModal({
    title: '恢复版本',
    message: `确定恢复 v${currentVersion.value.version_number} 版本吗？将级联恢复到顶，并向恢复其下所有卷版本与下游数据。`,
    confirmText: '恢复',
    variant: 'accent',
    onConfirm: async (close) => {
      close()
      try {
        await worldviewApi.restore(projectId.value, currentVersion.value.id)
        showSuccess('版本已恢复')
        overlayPreview.value = false
        await refreshVersionList(currentVersion.value.id)
        // 恢复后进入正常态（chat 已在 watch(currentVersion) 中重载）
      } catch {
        // request.js 已统一提示
      }
    },
  })
}

/** 预览：切换为只读预览态，可看内容但不可改 */
function handlePreviewDeleted() {
  overlayPreview.value = true
}

/** 已删除版本覆盖层的「删除」：按犹豫期判断，满 7 天才可删，点击仍弹确认框 */
function handleDeleteDeleted() {
  if (!isDeletedVersion.value || !currentVersion.value?.id) return
  if (!deleteAllowed.value) {
    showWarning(`犹豫期剩余 ${graceDays.value} 天，暂不可删`)
    return
  }
  const id = currentVersion.value.id
  const versionNumber = currentVersion.value.version_number
  showConfirmModal({
    title: '删除版本',
    message: `确定彻底删除 v${versionNumber} 吗？犹豫期已满，删除后不可恢复。`,
    danger: true,
    confirmText: '删除',
    onConfirm: async (close) => {
      close()
      try {
        await worldviewApi.remove(projectId.value, id)
        showSuccess('版本已删除')
        await loadVersions()
        if (currentVersion.value && !locked.value && !isDeletedVersion.value) {
          clearMessages()
          loadWelcome()
        }
      } catch {
        // request.js 已统一提示（含「锁定版本需先解锁」的后端错误透传）
      }
    },
  })
}

// ---- 开场引导 ----
const defaultWelcomeText = '你好！我是你的世界观构建助手，可以一步步帮你搭建完整的世界观。\n\n告诉我你想从哪里开始吧——可以描述一个设定构想、补充某个板块的细节，或者直接说说你还想完善哪些部分。'

async function loadWelcome() {
  if (!projectId.value) return
  const placeholderId = nextMsgId()

  try {
    // 优先从版本数据读取最后一条 AI 引导问题（随版本保存，无需额外 API 调用）
    const lastQ = currentVersion.value?.last_question
    const lastOpts = currentVersion.value?.last_options || []
    if (lastQ) {
      // last_question 只存引导问题：回复（reply）不落库，故正文留空、问题区展示
      messages.value.push({
        id: placeholderId,
        role: 'assistant',
        content: '',
        question: lastQ,
        thinking: '',
        options: lastOpts,
        timestamp: new Date().toISOString(),
      })
      return
    }

    // 无历史：直接显示通用欢迎语，无需等待 API
    // 先添加占位消息，typewriterReveal 通过 updateMsgById 更新此消息
    messages.value.push({
      id: placeholderId,
      role: 'assistant',
      content: '',
      thinking: '',
      options: [],
      timestamp: new Date().toISOString(),
    })
    await typewriterReveal(placeholderId, defaultWelcomeText, [])
  } catch (err) {
    console.error('加载引导问题失败:', err)
    // 兜底：显示默认欢迎消息
    const existing = messages.value.find(m => m.id === placeholderId)
    if (existing && !existing.content) {
      await typewriterReveal(placeholderId, defaultWelcomeText, [])
    }
  }
}

/** 打字机效果：先在思考区逐步显示文本，完成后切换到正文区 */
function typewriterReveal(msgId, text, options) {
  return new Promise((resolve) => {
    // 清除上一次可能残留的打字机定时器
    if (typewriterTimer) clearInterval(typewriterTimer)
    // 将思考区清空，开始打字机
    updateMsgById(msgId, { thinking: '', content: '', options: [] })
    let idx = 0
    const chunkSize = 3 // 每次显示3个字符
    const interval = 16 // 每16ms更新一次（约60fps）
    typewriterTimer = setInterval(() => {
      idx += chunkSize
      const partial = text.slice(0, idx)
      updateMsgById(msgId, { thinking: partial })
      if (idx >= text.length) {
        clearInterval(typewriterTimer)
        typewriterTimer = null
        // 打字完成，切换到正文显示
        updateMsgById(msgId, {
          content: text,
          thinking: '',
          options: options,
          timestamp: new Date().toISOString(),
        })
        resolve()
      }
    }, interval)
  })
}

// ---- 新对话 ----
async function handleNewChat() {
  if (isStreaming.value) {
    showWarning('AI 正在生成内容，请等待完成')
    return
  }
  if (hasUnsavedChanges()) {
    showConfirmModal({
      title: '未保存的修改',
      message: '当前文档有未保存的修改，开始新对话将丢失。确定继续吗？',
      confirmText: '继续',
      onConfirm: (close) => {
        close()
        revert()
        pendingQuestion.value = ''
        pendingOptions.value = []
        clearMessages()
        loadWelcome()
      },
    })
    return
  }
  pendingQuestion.value = ''
  pendingOptions.value = []
  clearMessages()
  loadWelcome()
}

// ---- 发送消息 ----
async function handleSend(rawText) {
  if (isStreaming.value) return
  if (locked.value) {
    showWarning('当前版本已锁定，无法发送消息')
    return
  }
  const text = (rawText || '').trim()
  if (!text) return

  // 上下文只取当前页面会话内的消息：刷新/重进项目后 messages 会被重建为一条开场问题，
  // 历史虽已写入 WorldViewChatHistory，但按设计不回读，因此不会进入本轮上下文
  // 回复或引导问题任一非空即计入（拆字段后，恢复的消息只有 question）
  const contextAll = messages.value.filter((m) => m.content || m.question)
  const contextSliced = contextCount.value === 'all'
    ? contextAll
    : contextAll.slice(-parseInt(contextCount.value, 10) * 2)
  const context = contextSliced.map((m) => ({ role: m.role, content: m.content || m.question }))

  // 添加用户消息
  messages.value.push({
    id: nextMsgId(),
    role: 'user',
    content: text,
    timestamp: new Date().toISOString(),
  })

  const msgId = nextMsgId()
  messages.value.push({
    id: msgId,
    role: 'assistant',
    content: '',
    thinking: '正在思考中…',
    options: [],
    timestamp: new Date().toISOString(),
  })

  // 保存流式开始前的 baseline 快照，用于失败时回滚
  const oldBaseline = content.value
  isStreaming.value = true
  streamingMsgId.value = msgId
  let streamRaw = ''
  let completed = false

  try {
    await sseController.stream(
      worldviewUrls.stream(projectId.value),
      {
        body: { message: text, messages: context, current_content: content.value },
        onEvent: (evt) => {
          if (evt.type === 'status' && evt.message) {
            // 后端重试/修复进度提示
            updateMsgById(msgId, { thinking: evt.message })
          } else if (evt.type === 'chunk' && evt.content) {
            // 流式 chunk 打印在对话区的思考区域，给用户「正在工作」的感知
            streamRaw += evt.content
            updateMsgById(msgId, { thinking: streamRaw })
          } else if (evt.type === 'complete') {
            completed = true
            // complete 返回的是后端处理后的最终内容（已应用补丁），直接用于文档预览
            content.value = evt.content || content.value
            const reply = evt.reply || '世界观文档已更新，请查看左侧预览区'
            const question = typeof evt.question === 'string' ? evt.question : ''
            const opts = Array.isArray(evt.options) ? [...evt.options] : []
            updateMsgById(msgId, {
              content: reply,
              question,
              thinking: '',
              options: opts,
              timestamp: new Date().toISOString(),
            })
            // 记录最后一条 AI 消息，保存/另存时才持久化到版本（只存引导问题与选项）
            pendingQuestion.value = question
            pendingOptions.value = opts
            scrollChatToBottom()
          } else if (evt.type === 'error') {
            updateMsgById(msgId, { content: `抱歉，生成失败：${evt.message || '请重试'}`, thinking: '' })
          }
        },
      },
      () => {},
    )

    if (!completed) {
      updateMsgById(msgId, { content: '世界观文档已更新，请查看左侧预览区', thinking: '' })
      scrollChatToBottom()
    }

    // ---- Diff 基准同步策略 ----
    // 这里不同步 baseline.value，让 diff 持续显示本次对话的修改内容。
    // baseline 的唯一同步时机：
    //   - handleSave():  保存当前版本 → baseline.value = content.value
    //   - handleSaveAs(): 另存新版本   → baseline.value = content.value
    //   - doLoadVersion(): 加载历史版本 → baseline.value = data.content
    // 这确保了：对话只展示变更 diff，用户手动保存/另存后 diff 消失，后续对话再产生新 diff。
    // 只刷新版本列表，不加载版本内容（避免清空聊天）
    try {
      await refreshVersionList()
    } catch (e) { console.warn('刷新版本列表失败:', e) }
  } catch (err) {
    if (err.message === '请求已取消或超时') {
      updateMsgById(msgId, { content: '已停止生成，文档已保存的内容可在左侧预览查看' })
    } else {
      console.error('世界观文档聊天流式失败:', err)
      updateMsgById(msgId, { content: `抱歉，生成失败：${err.message || '请重试'}` })
      showError(err.message || '生成失败，请重试')
    }
    // 流式失败：回滚 content 到流式前的状态（oldBaseline），diff 消失
    content.value = oldBaseline
  } finally {
    isStreaming.value = false
    streamingMsgId.value = null
  }
}

// ---- 生命周期 ----
function handleBeforeUnload(e) {
  if (hasUnsavedChanges()) {
    e.preventDefault()
    e.returnValue = ''
  }
}

onMounted(async () => {
  if (setPageHeader) setPageHeader('世界观构建', '与 AI 对话增量构建世界观文档')
  // 版本下拉已改为模板内 el-select + Teleport，无需注册 v-html 的全局回调
  // window.__wvVersionSelect = handleSelectVersion
  // refreshHeader()
  await loadVersions()
  loadWelcome()
  window.addEventListener('beforeunload', handleBeforeUnload)
})

onBeforeRouteLeave((to, from, next) => {
  if (hasUnsavedChanges()) {
    showConfirmModal({
      title: '未保存的修改',
      message: '当前文档有未保存的修改，离开页面将丢失。确定离开吗？',
      confirmText: '离开',
      onConfirm: (close) => {
        close()
        next()
      },
      onCancel: () => {
        next(false)
      },
    })
  } else {
    next()
  }
})

onBeforeUnmount(() => {
  // 清除打字机效果定时器
  if (typewriterTimer) {
    clearInterval(typewriterTimer)
    typewriterTimer = null
  }
  // 清理全局回调（版本下拉已改 Teleport，DOM 随组件卸载自动移除）
  // delete window.__wvVersionSelect
  sseController.abort()
  window.removeEventListener('beforeunload', handleBeforeUnload)
  // pageHeaderRightRef.value = ''
})
</script>

<style lang="scss">
/* 覆盖父级布局，锁定为视口高度 */
.project-layout:has(.wv-doc-view) {
  height: 100vh;
  overflow: hidden;
}

.project-layout:has(.wv-doc-view) .project-topbar {
  position: relative;
  flex-shrink: 0;
}

.project-layout:has(.wv-doc-view) .page-body {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
</style>

<style lang="scss" scoped>
.wv-doc-view {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.wv-doc-workspace {
  flex: 1;
  display: flex;
  gap: 12px;
  min-height: 0;
  position: relative; // 已删除版本覆盖层的定位祖先
}

// ---- 已删除版本覆盖层（模糊背景 + 恢复 / 预览 / 删除） ----
.deleted-version-overlay {
  position: absolute;
  inset: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(15, 23, 42, 0.55);
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
  border-radius: var(--radius-md);
}

.deleted-overlay-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  padding: 28px 40px;
  border-radius: var(--radius-lg);
  background: var(--surface);
  border: 1px solid var(--glass-border);
  box-shadow: 0 8px 32px rgba(0, 0, 0, 0.4);
}

.deleted-overlay-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--text-primary);
}

.deleted-overlay-sub {
  font-size: 12px;
  color: var(--text-muted);
}

.deleted-overlay-actions {
  display: flex;
  gap: 12px;
  margin-top: 8px;
}

// ---- 左侧文档区 ----
.wv-doc-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.wv-doc-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 16px;
  border-bottom: 1px solid var(--glass-border);
  flex-shrink: 0;
  flex-wrap: wrap;
  gap: 8px;
}

.toolbar-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.version-tag {
  font-family: monospace;
  font-weight: 600;
}

.word-count {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.mode-switch {
  --el-radio-button-checked-bg: #6366f1;
  --el-radio-button-checked-border-color: #6366f1;
}

.wv-doc-body {
  flex: 1;
  min-height: 0;
  display: flex;
  overflow: hidden;
}

.wv-doc-textarea {
  height: 100%;

  :deep(.el-textarea__inner) {
    height: 100% !important;
    background: transparent;
    border: none;
    border-radius: 0;
    box-shadow: none;
    color: var(--text-primary);
    font-size: 14px;
    line-height: 1.7;
    padding: 16px 20px;
  }
}

.wv-doc-preview {
  flex: 1;
  overflow-y: auto;
  padding: 16px 20px;
}

.wv-doc-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}

// ---- 右侧聊天区 ----
.wv-doc-chat {
  width: 460px;
  flex-shrink: 0;
}

.context-select {
  width: 120px;
}

// ---- 快捷选项 ----
.quick-options {
  padding: 8px 12px;
  border-top: 1px solid var(--glass-border);
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  max-height: 240px;
  overflow-y: auto;
}

.quick-option-btn {
  padding: 6px 12px;
  font-size: 12px;
  color: #8b9cf7;
  background: rgba(99, 102, 241, 0.08);
  border: 1px solid rgba(99, 102, 241, 0.2);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all var(--transition-fast);

  &:hover {
    background: rgba(99, 102, 241, 0.15);
    border-color: rgba(99, 102, 241, 0.4);
    transform: translateY(-1px);
  }
}

// ---- 用户消息样式覆盖 ----
:deep(.wv-doc-chat) {
  .chat-message--user {
    .chat-message-avatar {
      margin-left: 0;
      margin-right: 0;
    }

    .chat-message-content {
      align-items: flex-end;
    }
  }
}

@media (max-width: 1200px) {
  .wv-doc-workspace {
    flex-direction: column;
  }
  .wv-doc-chat {
    width: 100%;
    max-height: 480px;
  }
}
</style>
