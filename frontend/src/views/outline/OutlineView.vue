<template>
  <div
    v-loading.fullscreen.lock="conflictChecking"
    class="outline-root"
    element-loading-text="正在检查并修复冲突..."
  >
    <!-- 冲突检查：原始 JSON 流实时预览（Teleport 到 body，全屏 loading 遮罩中央下方） -->
    <StreamPreview :text="conflictPreviewTail" fullscreen/>

    <!-- Header 右侧：世界观槽位 → 该槽位大纲版本 两级下拉 -->
    <Teleport
      defer
      to="#header-right-teleport"
    >
      <el-select
        v-model="selectedWorldviewKey"
        size="small"
        class="header-select header-version-select"
        style="width: 180px"
        placeholder="选择世界观版本"
        :disabled="noLockedWorldview && unboundVersions.length === 0"
        :no-data-text="'暂无锁定的世界观'"
        @change="handleSelectWorldview"
      >
        <el-option-group
          v-if="lockedWorldviews.length"
          label="已锁定世界观"
        >
          <el-option
            v-for="wv in lockedWorldviews"
            :key="wv.id"
            :label="`世界观 v${wv.version_number}${hasOutlineInSlot(wv.id) ? '（已有大纲）' : ''}`"
            :value="String(wv.id)"
          />
        </el-option-group>
        <el-option-group
          v-if="unboundVersions.length"
          label="未绑定（历史）"
        >
          <el-option
            label="未绑定（历史）"
            value="unbound"
          />
        </el-option-group>
      </el-select>
      <el-select
        v-if="slotVersions.length"
        v-model="selectedVersionId"
        size="small"
        class="header-select header-version-select"
        style="width: 150px"
        placeholder="选择大纲版本"
        @change="handleSelectVersion"
      >
        <el-option
          v-for="v in slotVersions"
          :key="v.id"
          :label="`大纲 v${v.version_number}${v.is_deleted ? '（已删除）' : ''}${v.is_locked ? '（锁定）' : ''}`"
          :value="v.id"
        >
          <span class="header-version-option">
            <span class="header-version-option__label">大纲 v{{ v.version_number }}</span>
            <el-tag v-if="v.is_locked" size="small" type="warning" effect="dark" class="header-version-option__tag">
              锁定
            </el-tag>
            <el-tag v-if="v.is_deleted" size="small" type="danger" effect="dark" class="header-version-option__tag">
              已删除
            </el-tag>
          </span>
        </el-option>
      </el-select>
      <!-- 清理非主线版本：保留本大纲，将项目内其它全部大纲版本及其下游数据移入回收站（7 天犹豫期内可恢复） -->
      <AppButton
        v-if="!isSlot && !isUnboundSlot"
        variant="grey"
        :loading="cleaningUp"
        :disabled="isStreaming || readOnly"
        title="保留本大纲，将本项目其它大纲版本及其全部下游数据移入回收站（犹豫期内可恢复）"
        @click="openCleanup"
      >
        <el-icon><Delete /></el-icon> 清理非主线版本
      </AppButton>
    </Teleport>

    <div
      v-loading="loading"
      class="outline-view"
    >
      <!-- 未锁定世界观：禁用 AI 入口并引导 -->
      <div
        v-if="noLockedWorldview"
        class="outline-notice glass-surface"
      >
        <el-icon><WarningFilled /></el-icon>
        <span>当前项目还没有锁定的世界观版本，请先锁定世界观后再创建大纲</span>
        <AppButton
          size="small"
          variant="accent"
          @click="goWorldview"
        >
          前往世界观
        </AppButton>
      </div>
      <!-- 世界观版本落后：引导 R4 复制 + 冲突检查 -->
      <div
        v-else-if="upgradeInfo"
        class="outline-notice glass-surface"
      >
        <el-icon><InfoFilled /></el-icon>
        <span>{{ upgradeInfo.text }}，建议复制内容到新世界观后检查冲突</span>
        <AppButton
          size="small"
          variant="accent"
          @click="handleSelectWorldview(String(upgradeInfo.target.id))"
        >
          切换到世界观 v{{ upgradeInfo.target.version_number }}
        </AppButton>
      </div>

      <div class="outline-workspace">
        <!-- 左：大纲编辑/预览 -->
        <section class="outline-main glass-panel">
          <template v-if="currentVersion">
            <div class="outline-toolbar">
              <div class="toolbar-left">
                <el-tag
                  size="small"
                  effect="dark"
                  class="version-tag"
                >
                  {{ isSlot ? '未保存' : `v${currentVersion.version_number}` }}
                </el-tag>
                <span
                  v-if="currentVersion.worldview_version"
                  class="wv-badge"
                >
                  世界观 v{{ currentVersion.worldview_version }}
                </span>
                <span class="word-count">{{ content.length }} 字</span>
                <!-- 未绑定（历史）：只读，仅可删除 -->
                <template v-if="isUnboundSlot">
                  <AppButton
                    size="small"
                    variant="danger"
                    :disabled="isStreaming || readOnly"
                    @click="handleDeleteVersion(currentVersion)"
                  >
                    <el-icon><Delete /></el-icon> 删除
                  </AppButton>
                </template>
                <template v-else-if="!locked">
                  <AppButton
                    size="small"
                    variant="warning"
                    :disabled="isStreaming || isSlot || readOnly"
                    @click="handleLockCurrent"
                  >
                    <el-icon><Lock /></el-icon> 锁定
                  </AppButton>
                  <AppButton
                    v-if="!isSlot"
                    size="small"
                    variant="danger"
                    :disabled="isStreaming || readOnly"
                    @click="handleDeleteVersion(currentVersion)"
                  >
                    <el-icon><Delete /></el-icon> 删除
                  </AppButton>
                  <AppButton
                    size="small"
                    variant="accent"
                    :loading="saving"
                    :disabled="isStreaming || !content.trim() || readOnly"
                    @click="handleSave(false)"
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
                  <AppButton
                    size="small"
                    variant="ai"
                    :disabled="generatingCandidates || readOnly"
                    @click="showCandidateModal = true"
                  >
                    <el-icon><MagicStick /></el-icon> 从大纲生成角色
                  </AppButton>
                </template>
                <!-- 另存与世界观页一致：不受锁定影响。锁定只约束「改本文」，另存是新建独立版本，不动来源版本 -->
                <AppButton
                  v-if="!isSlot && !isUnboundSlot"
                  size="small"
                  :loading="saving"
                  :disabled="isStreaming || !content.trim() || readOnly"
                  @click="handleSave(true)"
                >
                  <el-icon><DocumentCopy /></el-icon> 另存
                </AppButton>
              </div>
              <div class="toolbar-right">
                <!-- 锁定版本只能查看，不展示「编辑 / 预览」切换 -->
                <el-radio-group v-if="!locked" v-model="mode" size="small" class="mode-switch" :disabled="readOnly">
                  <el-radio-button value="edit">
                    <el-icon><EditPen /></el-icon> 编辑
                  </el-radio-button>
                  <el-radio-button value="preview">
                    <el-icon><View /></el-icon> 预览
                  </el-radio-button>
                </el-radio-group>
              </div>
            </div>

            <!-- 已复制（未落库）：冲突检查入口 -->
            <div v-if="copiedFrom" class="outline-hint-bar">
              <span class="hint-text">
                已复制「{{ copiedFromLabel }}」的内容，尚未保存
              </span>
              <AppButton size="small" variant="ai" :loading="conflictChecking" @click="handleConflictCheck">
                <el-icon><MagicStick /></el-icon> 检查并修复冲突
              </AppButton>
            </div>

            <div class="outline-body">
              <el-input
                v-if="mode === 'edit'"
                v-model="content"
                type="textarea"
                class="outline-textarea"
                :disabled="locked || isUnboundSlot || readOnly"
                resize="none"
                placeholder="在这里编写大纲，或通过右侧 AI 助手描述需求自动生成..."
              />
              <div v-else class="outline-preview">
                <MarkdownRenderer
                  v-if="content.trim()"
                  :content="content"
                  :highlight-new="!locked && !isUnboundSlot && !readOnly && hasUnsavedChanges()"
                  :show-removed="!locked && !isUnboundSlot && !readOnly && hasUnsavedChanges()"
                  :baseline="previewDiffBaseline"
                />
                <EmptyState v-else icon="Document" text="暂无大纲内容">
                  <!-- 空槽位：复制其他版本内容 -->
                  <div v-if="showCopyEntry" class="copy-entry">
                    <el-select v-model="copySourceId" class="copy-source-select" placeholder="选择复制来源">
                      <el-option
                        v-for="s in copySources"
                        :key="s.id"
                        :label="sourceLabel(s)"
                        :value="s.id"
                      />
                    </el-select>
                    <AppButton
                      size="medium"
                      variant="accent"
                      :loading="copying"
                      :disabled="!copySourceId"
                      @click="handleCopyContent"
                    >
                      <el-icon><DocumentCopy /></el-icon> 复制内容
                    </AppButton>
                  </div>
                </EmptyState>
              </div>
            </div>
          </template>

          <EmptyState v-else icon="Document" :text="emptyText" class="outline-empty"/>
        </section>

        <!-- 右：AI 聊天 -->
        <transition name="chat-slide">
          <ChatPanel
            v-if="chatVisible"
            class="outline-chat"
            title="大纲助手"
            :messages="messages"
            :is-streaming="isStreaming"
            :selection-mode="selectionMode"
            :selected-count="selectedMessages.size"
            :is-selected="isSelected"
            input-placeholder="描述你想要的大纲，或提出修改意见..."
            :locked="chatLocked"
            :disabled="chatLockedFinal"
            :locked-title="chatLockedTitle"
            :locked-text="chatLockedText"
            @send="handleSend"
            @stop="stopStreaming"
            @new-chat="handleNewChat"
            @toggle-selection="enterSelectionMode"
            @exit-selection="exitSelectionMode"
            @toggle-select="toggleMessageSelect"
            @copy-selected="handleCopySelected"
          >
            <template #header-actions>
              <el-select
                v-model="contextCount"
                size="small"
                class="context-select"
                title="对话携带的上下文轮数"
              >
                <el-option label="全部上下文" value="all"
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
        </transition>

        <!-- 已删除版本覆盖层：模糊背景 + 恢复 / 预览 / 删除 -->
        <div
          v-if="isDeletedVersion && !overlayPreview"
          class="deleted-version-overlay"
        >
          <div class="deleted-overlay-body">
            <span class="deleted-overlay-title">该版本已删除（回收站）</span>
            <span class="deleted-overlay-sub">
              大纲 v{{ currentVersion?.version_number }}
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

    <!-- 冲突检查结果：逐条差异卡片，应用后进入未保存态（仍需点保存才落库） -->
    <AppModal
      v-model:visible="conflictModalVisible"
      title="冲突检查结果"
      width="720px"
      height="60vh"
    >
      <div class="conflict-list">
        <div
          v-for="(p, i) in conflictPatches"
          :key="i"
          class="conflict-item"
          :class="{ resolved: !!conflictStatus[i] }"
        >
          <div class="conflict-reason">
            <el-tag
              size="small"
              effect="dark"
              type="warning"
            >
              {{ i + 1 }}
            </el-tag>
            <span>{{ p.reason || '该片段与目标世界观存在偏差' }}</span>
          </div>
          <div class="conflict-diff">
            <MarkdownRenderer
              :content="p.new_snippet"
              :baseline="p.old_snippet"
              :highlight-new="true"
              :show-removed="true"
            />
          </div>
          <div class="conflict-actions">
            <AppButton
              size="small"
              variant="accent"
              :disabled="!!conflictStatus[i]"
              @click="applyConflictPatch(i)"
            >
              {{ conflictStatus[i] === 'applied' ? '已应用' : '应用' }}
            </AppButton>
            <AppButton
              size="small"
              variant="grey"
              :disabled="!!conflictStatus[i]"
              @click="ignoreConflictPatch(i)"
            >
              {{ conflictStatus[i] === 'ignored' ? '已忽略' : '忽略' }}
            </AppButton>
          </div>
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <span class="conflict-tip">应用后仍需点击「保存」才会写入版本</span>
          <div class="footer-right">
            <AppButton
              class="footer-btn"
              variant="default"
              @click="conflictModalVisible = false"
            >
              关闭
            </AppButton>
            <AppButton
              class="footer-btn"
              variant="accent"
              :disabled="allConflictResolved"
              @click="applyAllConflictPatches"
            >
              全部应用{{ pendingConflictCount ? `（${pendingConflictCount}）` : '' }}
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <CharacterCandidateModal
      v-model:visible="showCandidateModal"
      :project-id="projectId"
      source="outline"
      @created="onCandidatesCreated"
    />

    <!-- 清理非主线版本：移入回收站，需红色警示 + 清理清单 + 逐字确认 -->
    <AppModal
      v-model:visible="cleanupModalVisible"
      title="清理非主线版本"
      width="560px"
    >
      <div class="cleanup-modal">
        <div class="cleanup-warning">
          <el-icon class="cleanup-warning-icon">
            <WarningFilled />
          </el-icon>
          <div class="cleanup-warning-text">
            <strong>此操作将移入回收站，犹豫期内可恢复</strong>
            <span>
              被清理的大纲版本，以及其下的卷版本、卷、章节、角色、角色轨迹、时间线事件、
              图谱节点与边，都会移入回收站（标记为已删除），7 天犹豫期内可恢复。
            </span>
            <span class="cleanup-warning-note">
              清理范围为本项目内其它全部大纲版本（含其它世界观下的大纲）；世界观版本本身不受影响。
            </span>
          </div>
        </div>

        <div class="cleanup-line">
          将保留：<span class="cleanup-keep">大纲 v{{ cleanupKeepVersion }}</span>
        </div>

        <div class="cleanup-line">
          将移入回收站以下 <b>{{ cleanupTargets.length }}</b> 个大纲版本：
        </div>
        <div class="cleanup-targets">
          <div
            v-for="t in cleanupTargets"
            :key="t.id"
            class="cleanup-target"
          >
            <div class="cleanup-target-head">
              <span class="cleanup-target-version">大纲 v{{ t.version }}</span>
              <span
                v-if="t.worldview_version"
                class="cleanup-target-outline"
              >世界观 v{{ t.worldview_version }}</span>
              <span
                v-if="t.is_locked"
                class="cleanup-target-locked"
              >锁定</span>
            </div>
            <div class="cleanup-target-stats">
              {{ t.volume_version_count }} 卷版本 · {{ t.volume_count }} 卷 ·
              {{ t.chapter_count }} 章节 · {{ t.character_count }} 角色 ·
              {{ t.trajectory_count }} 角色轨迹 · {{ t.timeline_event_count }} 时间线事件 ·
              {{ t.graph_node_count }} 图谱节点 · {{ t.graph_edge_count }} 图谱边
            </div>
          </div>
        </div>

        <div class="cleanup-line">
          请输入
          <code class="cleanup-phrase">{{ CLEANUP_CONFIRM_TEXT }}</code>
          以确认：
        </div>
        <el-input
          v-model="cleanupConfirmText"
          :placeholder="CLEANUP_CONFIRM_TEXT"
          @keyup.enter="confirmCleanup"
        />
      </div>

      <template #footer>
        <div class="modal-footer-content">
          <div />
          <div class="footer-right">
            <AppButton @click="cleanupModalVisible = false">
              取消
            </AppButton>
            <AppButton
              variant="danger"
              :loading="cleaningUp"
              :disabled="!cleanupConfirmed"
              @click="confirmCleanup"
            >
              <el-icon><Delete /></el-icon> 移入回收站
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>
  </div>
</template>

<script setup>
import { ref, computed, inject, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { EditPen, View, Lock, Delete, DocumentChecked, DocumentCopy, MagicStick, WarningFilled, InfoFilled, RefreshLeft } from '@element-plus/icons-vue'
import EmptyState from '@/components/common/EmptyState.vue'
import AppButton from '@/components/common/AppButton.vue'
import AppModal from '@/components/common/AppModal.vue'
import MarkdownRenderer from '@/components/common/MarkdownRenderer.vue'
import StreamPreview from '@/components/common/StreamPreview.vue'
import ChatPanel from '@/components/chat/ChatPanel.vue'
import CharacterCandidateModal from '@/views/character/components/CharacterCandidateModal.vue'
import { outlineApi, outlineUrls } from '@/api/outline'
import { worldviewApi } from '@/api/worldview'
import { createSseController } from '@/api/sse'

const sseController = createSseController()
const conflictSse = createSseController()
import { useProjectId } from '@/composables/useProjectId'
import { useChat } from '@/composables/useChat'
import { useDiffBaseline } from '@/composables/useDiffBaseline'
import { useStreamPreview } from '@/composables/useStreamPreview'
import { showSuccess, showError, showWarning, showInfo } from '@/utils/notify'
import { showConfirmModal } from '@/utils/modal'

const setPageHeader = inject('setPageHeader')

const router = useRouter()
const { projectId } = useProjectId()

const {
  messages,
  isStreaming,
  selectionMode,
  selectedMessages,
  stopStreaming,
  clearMessages,
  enterSelectionMode,
  exitSelectionMode,
  toggleMessageSelect,
  isSelected,
  getSelectedContent,
} = useChat()

// ---- 世界观槽位与版本状态 ----
//: 「未绑定（历史）」伪分组的选中值
const UNBOUND_KEY = 'unbound'

const loading = ref(false)
const saving = ref(false)
const allVersions = ref([]) // 项目内全部大纲版本（含未绑定）
const lockedWorldviews = ref([]) // 项目内已锁定世界观版本（按版本号倒序）
const selectedWorldviewKey = ref('') // 当前选中的世界观槽位（id 字符串 / 'unbound' / ''）
const appliedWorldviewKey = ref('') // 已实际加载的槽位（用于取消切换时回退下拉显示）
const selectedVersionId = ref(null) // 当前选中的大纲版本 id
const currentVersion = ref(null)
// content / baseline / hasUnsavedChanges 由 useDiffBaseline 统一管理，
// baseline 是"与数据库一致的内容基线"，用于未保存检测和 diff 高亮
const { content, baseline, hasUnsavedChanges, reset, loadSnapshot, commit, revert } = useDiffBaseline()
const mode = ref('preview') // edit | preview
const chatVisible = ref(true)
const contextCount = ref('all')

const locked = computed(() => !!currentVersion.value?.is_locked)

// ---- 已删除版本（级联软删）恢复/预览/删除 ----
const DELETION_GRACE_DAYS = 7
const overlayPreview = ref(false)
const isDeletedVersion = computed(() => !!currentVersion.value?.is_deleted)
const deletedAt = computed(() => currentVersion.value?.deleted_at || null)
const graceDays = computed(() => remainingGraceDays(deletedAt.value))
const deleteAllowed = computed(() => graceDays.value <= 0)
// 已删除版本预览后进入纯只读：禁一切编辑/生成/AI
const readOnly = computed(() => isDeletedVersion.value && overlayPreview.value)
const chatLockedFinal = computed(() => chatLocked.value || readOnly.value)

/** 剩余犹豫期天数（0 表示可删除；deleted_at 缺失视为不可删保护） */
function remainingGraceDays(deletedAt) {
  if (!deletedAt) return 1
  const ts = new Date(deletedAt).getTime()
  if (Number.isNaN(ts)) return 1
  const elapsedDays = (Date.now() - ts) / 86400000
  return Math.max(0, Math.ceil(DELETION_GRACE_DAYS - elapsedDays))
}
//: 槽位行（尚未升级为正式版本，version=0）
const isSlot = computed(() => !!currentVersion.value && currentVersion.value.version_number === 0)
const isUnboundSlot = computed(() => selectedWorldviewKey.value === UNBOUND_KEY)
const noLockedWorldview = computed(() => lockedWorldviews.value.length === 0)

//: 「未绑定（历史）」大纲：项目尚无锁定世界观时的存量版本
const unboundVersions = computed(() => allVersions.value.filter((v) => !v.worldview_id))

//: 当前槽位下的大纲版本（后端按 version 倒序返回）
const slotVersions = computed(() => {
  if (isUnboundSlot.value) return unboundVersions.value
  if (!selectedWorldviewKey.value) return []
  const wvId = Number(selectedWorldviewKey.value)
  return allVersions.value.filter((v) => v.worldview_id === wvId)
})

const chatLocked = computed(() => locked.value || isUnboundSlot.value || noLockedWorldview.value)
const chatLockedTitle = computed(() => {
  if (noLockedWorldview.value) return '尚未锁定世界观'
  if (isUnboundSlot.value) return '大纲未绑定世界观'
  return '版本已锁定'
})
const chatLockedText = computed(() => {
  if (noLockedWorldview.value) {
    return '大纲必须基于已锁定的世界观版本构建。请先到世界观页面锁定一个版本，再回到此处创建大纲。'
  }
  if (isUnboundSlot.value) {
    return '该大纲为历史存量版本，未绑定任何世界观版本，无法继续生成。可删除该版本，或在已锁定世界观槽位中重新构建大纲。'
  }
  return '当前版本已锁定，不支持修改。如需修改文档，请先解锁当前版本，或点击「另存」创建一个可编辑的新版本后再进行修改。'
})

//: 存在比当前大纲绑定版本更新的锁定世界观 → 引导 R4（复制 + 冲突检查）
const upgradeInfo = computed(() => {
  const cur = currentVersion.value
  if (!cur?.worldview_id) return null
  const curWv = lockedWorldviews.value.find((w) => w.id === cur.worldview_id)
  if (!curWv) return null
  const newer = lockedWorldviews.value.find((w) => w.version_number > curWv.version_number)
  if (!newer) return null
  return {
    target: newer,
    text: `当前大纲基于世界观 v${curWv.version_number}，已有 v${newer.version_number} 锁定`,
  }
})

const emptyText = computed(() =>
  noLockedWorldview.value
    ? '请先锁定世界观版本，再创建大纲'
    : '暂无大纲版本，在右侧 AI 助手中描述你的故事，即可开始生成',
)

// ---- 从大纲生成角色 ----
const showCandidateModal = ref(false)
const generatingCandidates = ref(false)

function onCandidatesCreated() {
  showCandidateModal.value = false
}

// ---- 空槽位复制其他版本内容（不落库） ----
const copySources = ref([])
const copySourceId = ref(null)
const copying = ref(false)
const copiedFrom = ref(null)

const showCopyEntry = computed(
  () => !!currentVersion.value && !isUnboundSlot.value && isSlot.value && !content.value.trim(),
)

function sourceLabel(s) {
  const wv = s.worldview_version ? `世界观 v${s.worldview_version}` : '未绑定'
  return `大纲 v${s.version_number}（${wv}）${s.is_locked ? ' · 锁定' : ''}`
}

const copiedFromLabel = computed(() => {
  if (!copiedFrom.value) return ''
  const wv = copiedFrom.value.worldview_version
    ? `世界观 v${copiedFrom.value.worldview_version}`
    : '未绑定'
  return `大纲 v${copiedFrom.value.version_number}（${wv}）`
})

// ---- 冲突检查（SSE，不落库） ----
const conflictChecking = ref(false)
const conflictModalVisible = ref(false)
const conflictPatches = ref([])
//: 每条 patch 的处理状态：'' | 'applied' | 'ignored'
const conflictStatus = ref([])
//: 待处理（未应用 / 未忽略）的冲突条数，供「全部应用」按钮展示
const pendingConflictCount = computed(
  () => conflictStatus.value.filter((s) => !s).length,
)
//: 全部冲突已处理（关闭「全部应用」按钮）
const allConflictResolved = computed(
  () => conflictPatches.value.length > 0 && pendingConflictCount.value === 0,
)
//: 冲突修复的 diff 基线 = 应用补丁前的内容快照，让预览区聚焦展示本次修复的变化
//: （为空时预览区回退到数据库基线 baseline，即「未保存变更」高亮）
const conflictBaseline = ref(null)
const previewDiffBaseline = computed(() => conflictBaseline.value ?? baseline.value)

//: 冲突检查的原始 JSON 流（loading 遮罩内实时预览，让用户感知「正在工作」）
const {previewTail: conflictPreviewTail, append: appendConflictStream, reset: resetConflictStream} = useStreamPreview()

// ---- 开场引导 ----
const quickOptions = ref([])
const pendingQuestion = ref('')
const pendingOptions = ref([])
let typewriterTimer = null

const defaultWelcomeText = '你好！我是你的大纲构建助手。\n\n世界观已就绪，现在可以开始规划故事走向了。你可以告诉我故事的核心冲突、主角的起点和目标，或者直接描述一段你想要的剧情走向。'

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

function findMsgIndexById(id) {
  return messages.value.findIndex((m) => m.id === id)
}

function updateMsgById(id, patch) {
  const idx = findMsgIndexById(id)
  if (idx !== -1) {
    messages.value[idx] = { ...messages.value[idx], ...patch }
  }
}

function scrollChatToBottom() {
  nextTick(() => {
    setTimeout(() => {
      const container = document.querySelector('.chat-panel-messages')
      if (container) container.scrollTop = container.scrollHeight
    }, 100)
  })
}

// ---- 世界观槽位与版本加载 ----
function worldviewVersionOf(worldviewId) {
  const wv = lockedWorldviews.value.find((w) => w.id === worldviewId)
  return wv ? wv.version_number : null
}

function hasOutlineInSlot(worldviewId) {
  return allVersions.value.some((v) => v.worldview_id === worldviewId)
}

async function refreshVersions() {
  const data = await outlineApi.getVersions(projectId.value)
  allVersions.value = data.versions || []
}

/** 初始化：拉取锁定世界观 + 大纲版本，并选中默认槽位 */
async function init() {
  loading.value = true
  try {
    const [wvData, outlineData] = await Promise.all([
      worldviewApi.getList(projectId.value),
      outlineApi.getVersions(projectId.value),
    ])
    lockedWorldviews.value = (wvData.versions || [])
      .filter((v) => v.is_locked)
      .sort((a, b) => b.version_number - a.version_number)
    allVersions.value = outlineData.versions || []

    if (lockedWorldviews.value.length) {
      // 优先落在「已有大纲的最新锁定世界观」，避免默认打开空槽位
      const withOutline = lockedWorldviews.value.filter((wv) => hasOutlineInSlot(wv.id))
      selectedWorldviewKey.value = String((withOutline[0] || lockedWorldviews.value[0]).id)
    } else if (unboundVersions.value.length) {
      selectedWorldviewKey.value = UNBOUND_KEY
    } else {
      selectedWorldviewKey.value = ''
    }
    await loadSlot()
  } catch {
    // request.js 已统一提示
  } finally {
    loading.value = false
  }
}

/** 加载当前世界观槽位：切换槽位才重载对话 */
async function loadSlot() {
  appliedWorldviewKey.value = selectedWorldviewKey.value
  selectedVersionId.value = null
  copiedFrom.value = null
  copySourceId.value = null
  conflictPatches.value = []
  conflictStatus.value = []
  // 切槽位时冲突修复的 diff 基线一并失效
  conflictBaseline.value = null
  // 聊天记录仅在前端维护，切换世界观槽位时清空并重新加载欢迎语
  clearMessages()

  const key = selectedWorldviewKey.value
  if (!key) {
    currentVersion.value = null
    reset()
    return
  }

  if (key === UNBOUND_KEY) {
    const list = unboundVersions.value
    if (!list.length) {
      // 未绑定组已空 → 回退到最新锁定世界观
      if (lockedWorldviews.value.length) {
        selectedWorldviewKey.value = String(lockedWorldviews.value[0].id)
        return loadSlot()
      }
      currentVersion.value = null
      reset()
      return
    }
    selectedVersionId.value = list[0].id
    await doLoadVersion(list[0], { syncChat: true })
    return
  }

  const wvId = Number(key)
  const saved = allVersions.value.filter((v) => v.worldview_id === wvId)
  if (saved.length) {
    selectedVersionId.value = saved[0].id
    await doLoadVersion(saved[0], { syncChat: true })
    return
  }

  // 无正式版本：取槽位行作为保存目标，编辑器留空
  try {
    const data = await outlineApi.getLatest(projectId.value, wvId)
    const slot = data.outline
    currentVersion.value = {
      id: slot.id,
      version_number: slot.version_number,
      is_locked: slot.is_locked,
      worldview_id: slot.worldview_id,
      worldview_version: worldviewVersionOf(wvId),
      is_slot: true,
      last_question: '',
      last_options: [],
    }
  } catch {
    currentVersion.value = null
  }
  reset()
  mode.value = 'preview'
  pendingQuestion.value = ''
  pendingOptions.value = []
  await loadWelcome()
}

async function doLoadVersion(version, { syncChat = false } = {}) {
  try {
    const data = await outlineApi.getVersion(projectId.value, version.id)
    currentVersion.value = {
      ...version,
      version_number: data.version_number ?? version.version_number,
      is_locked: data.is_locked ?? version.is_locked,
      worldview_id: data.worldview_id ?? version.worldview_id,
      worldview_version: data.worldview_version ?? version.worldview_version ?? null,
      last_question: data.last_question || '',
      last_options: data.last_options || [],
    }
    loadSnapshot(data.content)
    // 切换版本后重置覆盖层预览态（由 data.is_deleted 驱动）
    overlayPreview.value = false
    // 切换版本 / 槽位后，冲突修复的 diff 基线失效，回退到数据库基线
    conflictBaseline.value = null
    mode.value = 'preview'
    // 仅切换世界观槽位时同步对话，同槽位内切换大纲版本不动对话
    if (syncChat) {
      pendingQuestion.value = data.last_question || ''
      pendingOptions.value = data.last_options || []
      await loadWelcome()
    }
  } catch {
    // 统一提示
  }
}

/** 切换前统一守卫：流式中 / 有未保存修改（取消时回退选择器显示） */
function guardUnsaved(action, onCancel) {
  if (isStreaming.value) {
    showWarning('AI 正在生成内容，请等待生成完成后再切换')
    onCancel?.()
    return
  }
  if (hasUnsavedChanges()) {
    showConfirmModal({
      title: '未保存的修改',
      message: '当前大纲有未保存的修改，切换后将丢失这些修改。确定要切换吗？',
      confirmText: '切换',
      onConfirm: (close) => {
        close()
        action()
      },
      onCancel,
    })
    return
  }
  action()
}

function handleSelectWorldview(key) {
  const next = String(key)
  if (next === appliedWorldviewKey.value) return
  // 入口有两种：选择器（v-model 已写入新值）与「切换到世界观 vX」按钮（只传目标 id）。
  // 这里统一回写，否则 loadSlot 读到的仍是旧槽位，按钮点了表现为无反应。
  selectedWorldviewKey.value = next
  guardUnsaved(
    () => loadSlot(),
    () => {
      selectedWorldviewKey.value = appliedWorldviewKey.value
    },
  )
}

function handleSelectVersion(versionId) {
  const version = slotVersions.value.find((v) => v.id === versionId)
  if (!version || version.id === currentVersion.value?.id) return
  guardUnsaved(
    () => doLoadVersion(version),
    () => {
      selectedVersionId.value = currentVersion.value?.id ?? null
    },
  )
}

function goWorldview() {
  router.push(`/projects/${projectId.value}/worldview`)
}

async function handleLockCurrent() {
  const v = currentVersion.value
  if (!v || isSlot.value) return
  // 有未保存修改时先拦截：提示需先保存，避免「锁定」静默丢弃修改
  if (hasUnsavedChanges()) {
    showConfirmModal({
      title: '需要先保存',
      message: '当前大纲有未保存的修改，锁定前需要先保存，否则这些修改将丢失。',
      confirmText: '保存并锁定',
      cancelText: '取消',
      onConfirm: async (close) => {
        close()
        const ok = await handleSave(false)
        if (ok) lockCurrentVersion(v)
      },
    })
    return
  }
  await lockCurrentVersion(v)
}

async function lockCurrentVersion(v) {
  try {
    await outlineApi.lock(projectId.value, v.id)
    showSuccess('版本已锁定')
    await refreshVersions()
    currentVersion.value = { ...v, is_locked: true }
    // 锁定后「编辑 / 预览」切换被隐藏，强制回到预览态，避免停留在禁用的编辑框
    mode.value = 'preview'
  } catch {
    // 统一提示
  }
}

function handleUnlock() {
  const v = currentVersion.value
  if (!v) return
  showConfirmModal({
    title: '解锁版本',
    message: '确定要解锁这个版本吗？解锁后可以修改内容。',
    confirmText: '解锁',
    onConfirm: async (close) => {
      close()
      try {
        await outlineApi.unlock(projectId.value, v.id)
        showSuccess('版本已解锁')
        await refreshVersions()
        currentVersion.value = { ...v, is_locked: false }
      } catch {
        // request.js 已统一提示（含「已被 N 个卷引用」的引用拦截文案）
      }
    },
  })
}

function handleDeleteVersion(version) {
  if (version.is_locked) {
    showError('锁定版本不能删除')
    return
  }
  showConfirmModal({
    title: '删除版本',
    message: `确定要删除 v${version.version_number} 吗？将级联移入回收站（含其下卷版本与下游数据），可在 7 天犹豫期内恢复。`,
    danger: true,
    confirmText: '删除',
    onConfirm: async (close) => {
      close()
      try {
        await outlineApi.deleteOutline(projectId.value, version.id)
        showSuccess('版本已移入回收站')
        await refreshVersions()
        if (currentVersion.value?.id === version.id) {
          await loadSlot()
        }
      } catch {
        // request.js 已统一提示（含「已被 N 个卷引用」的引用拦截文案）
      }
    },
  })
}

// ---- 已删除版本覆盖层：恢复 / 预览 / 删除（犹豫期） ----

/** 恢复：调 restore 接口，成功后刷新版本列表并选中恢复后的版本（进入正常态） */
function handleRestoreVersion() {
  if (!isDeletedVersion.value || !currentVersion.value?.id) return
  const restoredId = currentVersion.value.id
  showConfirmModal({
    title: '恢复版本',
    message: `确定恢复 v${currentVersion.value.version_number} 吗？将级联恢复到顶，并恢复其下所有卷版本与下游数据。`,
    confirmText: '恢复',
    variant: 'accent',
    onConfirm: async (close) => {
      close()
      try {
        await outlineApi.restoreOutline(projectId.value, restoredId)
        showSuccess('版本已恢复')
        overlayPreview.value = false
        await refreshVersions()
        // 恢复后精确选中恢复的版本（可能位于非默认槽位）
        const restored = allVersions.value.find((v) => v.id === restoredId)
        if (restored) {
          if (restored.worldview_id) selectedWorldviewKey.value = String(restored.worldview_id)
          selectedVersionId.value = restored.id
          await doLoadVersion(restored, { syncChat: true })
        } else {
          await loadSlot()
        }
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
        await outlineApi.deleteOutline(projectId.value, id)
        showSuccess('版本已删除')
        await refreshVersions()
        await loadSlot()
      } catch {
        // request.js 已统一提示（含「锁定版本需先解锁」的后端错误透传）
      }
    },
  })
}

// ---- 清理非主线版本（移入回收站，犹豫期内可恢复）----
const CLEANUP_CONFIRM_TEXT = '确认删除非主线版本'

const cleanupModalVisible = ref(false)
const cleanupTargets = ref([])
const cleanupKeepVersion = ref(null)
const cleanupKeepId = ref(null)
const cleanupConfirmText = ref('')
const cleaningUp = ref(false)

/** 必须逐字输入确认短语才放行（批量移入回收站操作的双重保险） */
const cleanupConfirmed = computed(() => cleanupConfirmText.value.trim() === CLEANUP_CONFIRM_TEXT)

async function openCleanup() {
  const keep = currentVersion.value
  if (!keep) return
  cleanupConfirmText.value = ''
  cleaningUp.value = true
  try {
    // 先取影响预览：弹窗如实列出将移入回收站的大纲版本与下游数据量
    const data = await outlineApi.previewCleanup(projectId.value, keep.id)
    cleanupTargets.value = data.targets || []
    cleanupKeepVersion.value = data.keep_version
    cleanupKeepId.value = data.keep_outline_id
    if (!cleanupTargets.value.length) {
      showInfo('本项目没有其它需要清理的大纲版本')
      return
    }
    cleanupModalVisible.value = true
  } catch {
    // 统一提示
  } finally {
    cleaningUp.value = false
  }
}

async function confirmCleanup() {
  if (!cleanupConfirmed.value || !cleanupKeepId.value) return
  cleaningUp.value = true
  try {
    const data = await outlineApi.cleanupVersions(projectId.value, cleanupKeepId.value)
    cleanupModalVisible.value = false
    showSuccess(`已将 ${(data.deleted_versions || []).length} 个非主线大纲版本及其下游数据移入回收站`)
    // 保留的是当前版本：刷新版本列表后按槽位重新加载，确认被删版本已标记为已删除
    await refreshVersions()
    await loadSlot()
  } catch {
    // 统一提示
  } finally {
    cleaningUp.value = false
  }
}

// ---- 复制其他版本内容 / 冲突检查 ----
async function loadCopySources() {
  try {
    const data = await outlineApi.copySources(projectId.value)
    copySources.value = data.sources || []
  } catch {
    // 统一提示
  }
}

async function handleCopyContent() {
  if (!copySourceId.value) {
    showWarning('请先选择复制来源')
    return
  }
  copying.value = true
  try {
    const data = await outlineApi.copyContent(projectId.value, copySourceId.value)
    content.value = data.content || ''
    copiedFrom.value = {
      version_number: data.version_number,
      worldview_version: data.worldview_version,
    }
    mode.value = 'preview'
    showSuccess(`已复制大纲 v${data.version_number} 的内容，尚未保存`)
  } catch {
    // 统一提示
  } finally {
    copying.value = false
  }
}

async function handleConflictCheck() {
  if (conflictChecking.value) return
  if (!content.value.trim()) {
    showWarning('当前没有可检查的大纲内容')
    return
  }
  conflictChecking.value = true
  conflictPatches.value = []
  conflictStatus.value = []
  resetConflictStream()
  try {
    await conflictSse.stream(
      outlineUrls.conflictCheck(projectId.value),
      {
        body: {
          worldview_id: Number(selectedWorldviewKey.value),
          source_outline: content.value,
        },
        onEvent: (evt) => {
          if (evt.type === 'chunk') {
            // 原始 JSON 流：实时打印在 loading 遮罩上（与章节概述生成同一观感）
            appendConflictStream(evt.content)
          } else if (evt.type === 'complete') {
            resetConflictStream()
            const patches = Array.isArray(evt.patches) ? evt.patches : []
            conflictPatches.value = patches.map((p) => ({ ...p }))
            conflictStatus.value = patches.map(() => '')
            // 记录应用前内容快照，供预览区 diff 聚焦本次修复的变化；无冲突时清空
            conflictBaseline.value = patches.length ? content.value : null
            if (!patches.length) {
              showSuccess('未发现冲突，无需修复')
            } else {
              conflictModalVisible.value = true
            }
          } else if (evt.type === 'error') {
            resetConflictStream()
            showError(evt.message || '冲突检查失败')
          }
        },
      },
      () => {},
    )
  } catch (err) {
    if (err.message !== '请求已取消或超时') showError('冲突检查失败，请重试')
  } finally {
    resetConflictStream()
    conflictChecking.value = false
  }
}

/** 应用单条补丁到编辑器（不落库，仍需点保存）
 * @param {number} index 补丁下标
 * @param {{ silent?: boolean }} options silent=true 时不逐条提示（供「全部应用」复用）
 * @returns {boolean} 是否成功应用
 */
function applyConflictPatch(index, { silent = false } = {}) {
  const p = conflictPatches.value[index]
  if (!p) return false
  const oldSnippet = p.old_snippet || ''
  const newSnippet = p.new_snippet || ''

  if (!oldSnippet) {
    const base = content.value.replace(/\s+$/, '')
    content.value = base ? `${base}\n\n${newSnippet}` : newSnippet
  } else {
    const count = content.value.split(oldSnippet).length - 1
    if (count === 0) {
      if (!silent) showWarning('该片段未在当前大纲中匹配到，无法自动应用')
      return false
    }
    if (count > 1) {
      if (!silent) showWarning('该片段在当前大纲中多处匹配，无法自动应用')
      return false
    }
    content.value = content.value.replace(oldSnippet, newSnippet)
  }
  conflictStatus.value[index] = 'applied'
  // 切到预览模式，便于在预览区查看本次修复的 diff 变更
  mode.value = 'preview'
  if (!silent) {
    showSuccess('已应用到编辑器，保存后才会写入版本')
  }
  return true
}

/** 全部应用：按顺序应用所有未处理补丁，逐条未能匹配的跳过并汇总提示 */
function applyAllConflictPatches() {
  const pending = conflictPatches.value
    .map((_, i) => i)
    .filter((i) => !conflictStatus.value[i])
  if (!pending.length) {
    showWarning('没有待应用的冲突项')
    return
  }
  let applied = 0
  let failed = 0
  pending.forEach((i) => {
    if (applyConflictPatch(i, { silent: true })) {
      applied += 1
    } else {
      failed += 1
    }
  })
  if (!applied) {
    showWarning('所选冲突项均未能在当前大纲中匹配到，请逐条手动处理')
    return
  }
  mode.value = 'preview'
  const failedTip = failed ? `，${failed} 项未能匹配已跳过` : ''
  showSuccess(`已应用 ${applied} 项到编辑器${failedTip}，保存后才会写入版本`)
  // 应用后关闭弹窗，直接回到预览区查看本次修复的 diff
  conflictModalVisible.value = false
}

function ignoreConflictPatch(index) {
  conflictStatus.value[index] = 'ignored'
}

// ---- 新对话 ----
async function handleNewChat() {
  if (isStreaming.value) {
    showWarning('AI 正在生成内容，请等待完成')
    return
  }
  if (chatLocked.value) {
    showWarning(chatLockedTitle.value)
    return
  }
  if (hasUnsavedChanges()) {
    showConfirmModal({
      title: '未保存的修改',
      message: '当前大纲有未保存的修改，开始新对话将丢失这些修改。确定继续吗？',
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

// ---- 保存 / 锁定 ----
function handleSave(asNew) {
  if (!content.value.trim()) {
    showError('请先输入大纲内容')
    return
  }
  if (isStreaming.value) {
    showWarning('AI 正在生成中，请等待完成后再保存')
    return
  }
  if (!asNew && locked.value) {
    showError('当前版本已锁定，无法修改')
    return
  }
  if (asNew) {
    showConfirmModal({
      title: '另存新版本',
      message: '将当前内容保存为新的版本，现有版本不受影响。',
      confirmText: '保存',
      onConfirm: (close) => {
        close()
        doSave(true)
      },
    })
    return
  }
  return doSave(false)
}

async function doSave(asNew) {
  saving.value = true
  try {
    const data = await outlineApi.saveVersion(projectId.value, {
      content: content.value,
      // 槽位行（未升级）与正式版本都用同一 id 作为保存目标；另存时同样需要来源版本
      version_id: currentVersion.value?.id,
      new_version: asNew ? 'true' : 'false',
      last_question: pendingQuestion.value,
      last_options: pendingOptions.value,
    })
    commit()
    copiedFrom.value = null
    // 落库后冲突修复的 diff 基线随基线一同失效
    conflictBaseline.value = null
    showSuccess(`保存成功！版本号：v${data.version_number}`)
    await refreshVersions()
    currentVersion.value = {
      ...(currentVersion.value || {}),
      id: data.version_id,
      version_number: data.version_number,
      is_locked: false,
      worldview_id: data.worldview_id,
      worldview_version: worldviewVersionOf(data.worldview_id),
      is_slot: false,
    }
    selectedVersionId.value = data.version_id
    return true
  } catch {
    // 统一提示
    return false
  } finally {
    saving.value = false
  }
}

// ---- AI 聊天（流式，解析 JSON patches） ----
const MAX_INPUT_LENGTH = 5000

// ---- 开场引导 ----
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

    // 无历史：直接显示通用欢迎语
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
    const existing = messages.value.find(m => m.id === placeholderId)
    if (existing && !existing.content) {
      await typewriterReveal(placeholderId, defaultWelcomeText, [])
    }
  }
}

/** 打字机效果：先在思考区逐步显示文本，完成后切换到正文区 */
function typewriterReveal(msgId, text, options) {
  return new Promise((resolve) => {
    if (typewriterTimer) clearInterval(typewriterTimer)
    updateMsgById(msgId, { thinking: '', content: '', options: [] })
    let idx = 0
    const chunkSize = 3
    const interval = 16
    typewriterTimer = setInterval(() => {
      idx += chunkSize
      const partial = text.slice(0, idx)
      updateMsgById(msgId, { thinking: partial })
      if (idx >= text.length) {
        clearInterval(typewriterTimer)
        typewriterTimer = null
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

async function handleSend(message) {
  if (isStreaming.value) return
  if (noLockedWorldview.value) {
    showError('请先锁定世界观版本，再创建大纲')
    return
  }
  if (isUnboundSlot.value) {
    showError('该大纲未绑定世界观，无法继续生成')
    return
  }
  if (locked.value) {
    showError('当前版本已锁定，无法进行修改')
    return
  }
  const text = (message || '').trim()
  if (!text) return
  if (text.length > MAX_INPUT_LENGTH) {
    showError(`消息内容不能超过 ${MAX_INPUT_LENGTH} 字符`)
    return
  }

  // 组装上下文历史（回复或引导问题任一非空即计入：拆字段后，恢复的消息只有 question）
  let history = messages.value
    .filter((m) => m.content || m.question)
    .map((m) => ({ role: m.role, content: m.content || m.question }))
  if (contextCount.value !== 'all') {
    history = history.slice(-parseInt(contextCount.value, 10) * 2)
  }

  // 添加用户消息
  messages.value.push({
    id: nextMsgId(),
    role: 'user',
    content: text,
    timestamp: new Date().toISOString(),
  })

  // 添加 AI 占位消息（显示"正在思考中…"）
  const msgId = nextMsgId()
  messages.value.push({
    id: msgId,
    role: 'assistant',
    content: '',
    thinking: '正在思考中…',
    options: [],
    timestamp: new Date().toISOString(),
  })

  isStreaming.value = true
  let completed = false
  let streamRaw = ''

  try {
    await sseController.stream(
      `/api/projects/${projectId.value}/outline/chat/`,
      {
        body: {
          // 对话挂在「(project, 已锁定世界观版本)」的槽位行上
          worldview_id: Number(selectedWorldviewKey.value),
          message: text,
          current_outline: content.value,
          messages: history,
        },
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
            // complete 返回的是后端处理后的最终内容（已应用补丁），直接用于大纲预览
            content.value = evt.content || content.value
            const reply = evt.reply || '大纲已更新，请查看左侧编辑区'
            const question = typeof evt.question === 'string' ? evt.question : ''
            const opts = Array.isArray(evt.options) ? [...evt.options] : []
            updateMsgById(msgId, {
              content: reply,
              question,
              thinking: '',
              options: opts,
              timestamp: new Date().toISOString(),
            })
            // 记录最后一条 AI 消息，保存时持久化到版本（只存引导问题与选项）
            pendingQuestion.value = question
            pendingOptions.value = opts
            scrollChatToBottom()
          } else if (evt.type === 'error') {
            updateMsgById(msgId, {
              content: `生成失败：${evt.message || '请重试'}`,
              thinking: '',
            })
          }
        },
      },
      () => {},
    )

    if (!completed) {
      updateMsgById(msgId, {
        content: '大纲已更新，请查看左侧编辑区',
        thinking: '',
      })
      scrollChatToBottom()
    }

    // 刷新版本列表（不清空聊天）；槽位行保持为保存目标，保存时原地升级
    try {
      await refreshVersions()
    } catch {
      // ignore
    }
  } catch (err) {
    if (err.message === '请求已取消或超时') {
      updateMsgById(msgId, { content: '已停止生成', thinking: '' })
    } else {
      showError('生成失败：' + err.message)
      updateMsgById(msgId, { content: `生成失败：${err.message}`, thinking: '' })
    }
    revert()
  } finally {
    isStreaming.value = false
  }
}

async function handleCopySelected() {
  const text = getSelectedContent()
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    showSuccess('已复制选中内容')
  } catch {
    showError('复制失败')
  }
  exitSelectionMode()
}

// 空槽位出现时按需拉取复制来源
watch(showCopyEntry, (val) => {
  if (val) loadCopySources()
})

onMounted(async () => {
  setPageHeader('大纲', 'AI 协作构建故事大纲')
  await init()
  // loadWelcome 已在 loadSlot 内调用，无需重复
})

onBeforeUnmount(() => {
  if (typewriterTimer) {
    clearInterval(typewriterTimer)
    typewriterTimer = null
  }
  sseController.abort()
  conflictSse.abort()
})
</script>

<style lang="scss">
// 覆盖父级布局（unscoped），锁定大纲页面为视口高度，内部滚动
.project-layout:has(.outline-view) {
  height: 100vh;
  overflow: hidden;
}

.project-layout:has(.outline-view) .project-topbar {
  position: relative;
  flex-shrink: 0;
}

.project-layout:has(.outline-view) .page-body {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
</style>

<style lang="scss" scoped>
.outline-root {
  height: 100%;
}
.outline-view {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.outline-workspace {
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

// 大纲编辑区
.outline-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.outline-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  margin: 0 0 1px;
  border-bottom: 1px solid var(--glass-border);
  flex-shrink: 0;
}

.toolbar-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.version-tag {
  font-weight: 600;
}

.wv-badge {
  font-size: 12px;
  color: var(--text-muted);
  background: rgba(99, 102, 241, 0.12);
  border: 1px solid rgba(99, 102, 241, 0.25);
  padding: 1px 8px;
  border-radius: 10px;
  white-space: nowrap;
}

// 顶部提示条（未锁定世界观 / 版本落后引导）
.outline-notice {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 0 10px;
  padding: 8px 14px;
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--text-secondary);

  .el-icon {
    font-size: 18px;
    flex-shrink: 0;
  }

  span {
    flex: 1;
  }
}

// 已复制未保存 提示条
.outline-hint-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 0 1px;
  padding: 8px 16px;
  border-bottom: 1px dashed var(--glass-border);
  flex-shrink: 0;

  .hint-text {
    font-size: 12px;
    color: var(--text-secondary);
  }
}

// 空态内的复制入口（空槽位可从其他版本复制内容）
.copy-entry {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;

  .copy-source-select {
    width: 280px;
    font-size: 14px;
  }
}

// 冲突检查结果
.conflict-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-bottom: 4px;
}

.conflict-item {
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-sm);
  overflow: hidden;
  transition: opacity var(--transition-fast);

  &.resolved {
    opacity: 0.55;
  }
}

.conflict-reason {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: rgba(251, 191, 36, 0.06);
  border-bottom: 1px solid rgba(255, 255, 255, 0.05);
  font-size: 13px;
  color: var(--text-secondary);
}

.conflict-diff {
  padding: 10px 12px;
  max-height: 220px;
  overflow-y: auto;
}

.conflict-actions {
  display: flex;
  gap: 8px;
  padding: 8px 12px;
  border-top: 1px solid rgba(255, 255, 255, 0.05);
}

.conflict-tip {
  font-size: 12px;
  color: var(--text-muted);
}

// 右侧聊天
.outline-chat {
  width: 460px;
  flex-shrink: 0;

  // 隐藏 ChatPanel 自带的选择/清空按钮
  :deep(.chat-panel-header-actions > .el-button) {
    display: none;
  }
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.mode-switch {
  :deep(.el-radio-button__inner) {
    padding: 5px 12px;
    font-size: 12px;
  }
}

.word-count {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.outline-body {
  flex: 1;
  min-height: 0;
  padding: 0 16px 12px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.outline-textarea {
  flex: 1;
  display: flex;

  :deep(.el-textarea__inner) {
    height: 100% !important;
    background: var(--overlay-faint);
    border-color: var(--glass-border);
    color: var(--text-primary);
    line-height: 1.9;
    font-size: 14px;
    border-radius: var(--radius-sm);

    &:focus {
      border-color: var(--primary);
      box-shadow: 0 0 0 2px rgba(129, 140, 248, 0.15);
    }
  }
}

.outline-preview {
  flex: 1;
  overflow-y: auto;
  padding: 8px 4px;
}

// 右侧聊天
.outline-chat {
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

.chat-slide-enter-active,
.chat-slide-leave-active {
  transition: all var(--transition-normal);
}

.chat-slide-enter-from,
.chat-slide-leave-to {
  opacity: 0;
  transform: translateX(20px);
}

@media (max-width: 1200px) {
  .outline-chat {
    width: 300px;
  }
}

@media (max-width: 768px) {
  .outline-workspace {
    flex-direction: column;
    padding: 8px;
    gap: 8px;
  }
  .outline-chat {
    width: 100%;
    max-height: 420px;
  }
  .word-count {
    display: none;
  }
}

// ---- 清理非主线版本弹窗（移入回收站警示）----
.cleanup-modal {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

// 红色警告块：左侧红色竖条 + 半透明红底，突出「批量清理」操作
.cleanup-warning {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  background: rgba(248, 113, 113, 0.1);
  border: 1px solid rgba(248, 113, 113, 0.35);
  border-left: 3px solid #f87171;
}

.cleanup-warning-icon {
  flex-shrink: 0;
  margin-top: 2px;
  font-size: 18px;
  color: #f87171;
}

.cleanup-warning-text {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--text-secondary);

  strong {
    font-size: 14px;
    color: #f87171;
  }

  em {
    font-style: normal;
    font-weight: 600;
    color: #f87171;
  }
}

.cleanup-warning-note {
  font-size: 12px;
  color: var(--text-muted);
}

.cleanup-line {
  font-size: 13px;
  line-height: 1.7;
  color: var(--text-secondary);

  b {
    color: #f87171;
  }
}

.cleanup-keep {
  font-weight: 600;
  color: var(--primary);
}

// 待删清单：逐版本列出下游数据量
.cleanup-targets {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 220px;
  overflow-y: auto;
  padding: 2px;
}

.cleanup-target {
  padding: 8px 12px;
  border-radius: var(--radius-md);
  background: var(--overlay-subtle);
  border: 1px solid var(--line-faint);
}

.cleanup-target-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.cleanup-target-version {
  font-size: 13px;
  font-weight: 600;
  color: #f87171;
  text-decoration: line-through;
}

.cleanup-target-outline {
  font-size: 12px;
  color: var(--text-muted);
}

.cleanup-target-locked {
  padding: 0 6px;
  border-radius: 4px;
  font-size: 11px;
  color: var(--text-muted);
  background: var(--overlay-subtle);
  border: 1px solid var(--line-faint);
}

.cleanup-target-stats {
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-muted);
}

// 确认短语：等宽显示，便于逐字比对
.cleanup-phrase {
  padding: 1px 6px;
  border-radius: 4px;
  font-family: var(--font-mono, monospace);
  font-size: 12px;
  color: #f87171;
  background: rgba(248, 113, 113, 0.12);
  border: 1px solid rgba(248, 113, 113, 0.3);
}
</style>
