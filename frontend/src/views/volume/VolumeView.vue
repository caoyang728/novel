<template>
  <div class="volume-view">
    <Teleport
      defer
      to="#header-right-teleport"
    >
      <el-select
        v-model="outlineVersionId"
        size="small"
        class="header-version-select"
        style="width: 180px"
        placeholder="选择大纲版本"
        :disabled="generating || isStreaming"
        title="仅列出已锁定的大纲版本；切换后展示该大纲下最后一个卷版本"
        :no-data-text="'暂无锁定的大纲'"
        @change="handleOutlineChange"
      >
        <el-option v-for="v in outlineSelectOptions" :key="v.id" :label="outlineOptionLabel(v)" :value="v.id"/>
      </el-select>
      <!-- 卷版本选择器：卷页需要排在「大纲版本」之后（其余模块由 AppTopBar 全局渲染），
           并按当前大纲过滤，只列出该大纲下的卷版本 -->
      <VolumeVersionSelect
        :project-id="projectId"
        :outline-id="outlineVersionId"
        creatable
        :deletable="deletableVersion"
        @create="createEmptyVersion"
        @delete="handleDeleteVersion"
      />
      <AppButton variant="accent" :disabled="!currentVersionId || readOnly" @click="saveAsNewVersion">
        <el-icon><DocumentCopy /></el-icon> 另存新版本
      </AppButton>
      <AppButton
        :variant="isVersionFinalized ? 'warning' : 'success'"
        :disabled="!currentVersionId || readOnly"
        @click="toggleFinalize"
      >
        <el-icon><component :is="isVersionFinalized ? 'Unlock' : 'Lock'" /></el-icon>
        {{ isVersionFinalized ? '版本解锁' : '版本锁定' }}
      </AppButton>
      <AppButton
        v-if="currentVersionId"
        variant="ai"
        :loading="evaluating"
        :disabled="readOnly"
        @click="evaluateVersion"
      >
        <el-icon><DataAnalysis /></el-icon> 校验评分
      </AppButton>
      <AppButton
        v-if="isVersionFinalized && currentVersionId"
        variant="ai"
        :disabled="readOnly"
        @click="showCandidateModal = true"
      >
        <el-icon><MagicStick /></el-icon> 从卷生成角色
      </AppButton>
    </Teleport>
    <div
      v-loading="generating || singleGenerating"
      class="volume-workspace"
      :element-loading-text="genStatus"
    >
      <!-- 生成中原始流预览：纯文字显示最新的3行，生成结束后自动清空收起 -->
      <StreamPreview :text="streamPreviewTail" />
      <!-- 左：卷列表 -->
      <aside class="volume-list glass-surface">
        <div class="list-header">
          <span class="list-title">卷列表（{{ volumes.length }}）</span>
          <AppButton
            size="small"
            variant="accent"
            :disabled="isVersionFinalized || generating || readOnly"
            @click="openAddModal"
          >
            <el-icon><Plus /></el-icon> 新增
          </AppButton>
        </div>
        <div class="list-body">
          <EmptyState
            v-if="volumes.length === 0"
            class="volume-list-empty"
            icon="Files"
            :text="emptyVolumesText"
          >
            <div class="empty-vol-actions">
              <!-- 主入口：按当前大纲重新抽取卷结构 -->
              <AppButton
                class="empty-vol-btn"
                variant="ai"
                :loading="generating"
                :disabled="!outlineVersionId || readOnly"
                @click="generateAll"
              >
                <el-icon><MagicStick /></el-icon> AI 生成卷
              </AppButton>
              <!-- 次入口：复制其它已生成的卷到当前大纲（复用「另存为新版本」接口：按大纲取/建卷版本后写入卷） -->
              <template v-if="copySourceOptions.length">
                <div class="empty-vol-divider">
                  <span>或复制已有卷版本</span>
                </div>
                <div class="copy-source">
                  <el-select
                    v-model="copySourceVersion"
                    class="copy-source-select"
                    size="small"
                    placeholder="选择要复制的卷版本"
                  >
                    <el-option
                      v-for="v in copySourceOptions"
                      :key="v.version"
                      :label="`卷 v${v.version}（${v.volume_count} 卷）`"
                      :value="v.version"
                    />
                  </el-select>
                  <AppButton
                    class="empty-vol-btn"
                    variant="accent"
                    :loading="copying"
                    :disabled="!copySourceVersion || !outlineVersionId || readOnly"
                    @click="copyVolumesFrom"
                  >
                    <el-icon><DocumentCopy /></el-icon> 复制卷
                  </AppButton>
                </div>
              </template>
            </div>
          </EmptyState>
          <div
            v-for="vol in sortedVolumes"
            :key="vol.volume_number"
            class="volume-item"
            :class="{
              active: selectedVolumeNumber === vol.volume_number,
              locked: vol.is_locked,
              failed: vol._failed,
            }"
            @click="selectVolume(vol.volume_number)"
          >
            <div class="volume-item-row">
              <span class="volume-item-number">{{ vol.volume_number }}</span>
              <span class="volume-item-title text-ellipsis">{{ vol.title }}</span>
              <el-icon v-if="vol.is_locked" class="lock-icon">
                <Lock />
              </el-icon>
            </div>
            <div class="volume-item-meta">
              <el-tag v-if="vol._failed" type="danger" size="small">生成失败</el-tag>
              <template v-else>
                <span v-if="vol.chapter_count">{{ chapterCountLabel(vol) }} · </span>
                <span>{{ vol.content ? vol.content.length + ' 字' : '暂无大纲' }}</span>
              </template>
            </div>
          </div>
        </div>
      </aside>

      <!-- 中：卷详情 -->
      <section class="volume-detail glass-panel">
        <template v-if="selectedVolume">
          <div class="detail-header">
            <div class="detail-title">
              <span class="detail-number">{{ selectedVolume.volume_number }}</span>
              <span class="detail-name">{{ selectedVolume.title }}</span>
              <el-tag v-if="selectedVolume.is_locked" type="warning" size="small">
                <el-icon><Lock /></el-icon> 已锁定
              </el-tag>
              <el-tag v-if="selectedVolume.chapter_count" type="info" size="small">
                {{ chapterCountLabel(selectedVolume) }}
              </el-tag>
            </div>
            <div class="detail-actions">
              <AppButton
                size="small"
                :variant="selectedVolume.is_locked ? 'warning' : 'success'"
                :disabled="isVersionFinalized || generating || readOnly || !selectedVolume.id"
                @click="toggleVolumeLock"
              >
                <el-icon><Unlock v-if="selectedVolume.is_locked" /><Lock v-else /></el-icon>
                {{ selectedVolume.is_locked ? '解锁' : '锁定' }}
              </AppButton>
              <!-- 编辑仅在该卷未锁定时展示；清空 / 删除已收进编辑弹窗 footer -->
              <AppButton
                v-if="!selectedVolume.is_locked"
                size="small"
                variant="accent"
                :disabled="isVersionFinalized || generating || readOnly"
                @click="openEditModal"
              >
                <el-icon><EditPen /></el-icon> 编辑
              </AppButton>
              <!-- 锁定后卷结构定稿，此时才允许从本卷抽角色 -->
              <AppButton
                v-if="selectedVolume.is_locked"
                size="small"
                variant="ai"
                :disabled="!selectedVolume.id || !selectedVolume.content || readOnly"
                @click="showCandidateModal = true"
              >
                <el-icon><MagicStick /></el-icon> 从本卷生成角色
              </AppButton>
            </div>
          </div>

          <div class="detail-body">
            <!-- 结构化卷大纲（plan 为唯一真源）；存量 Markdown 卷回落快照渲染 -->
            <template v-if="hasPlan(selectedVolume)">
              <VolumePlanView :plan="selectedVolume.plan" />
            </template>
            <template v-else-if="selectedVolume.content">
              <MarkdownRenderer :content="selectedVolume.content" />
            </template>
            <div
              v-else
              class="detail-empty"
            >
              <p>该卷暂无大纲</p>
              <AppButton
                variant="ai"
                type="primary"
                :loading="singleGenerating"
                :disabled="isVersionFinalized || selectedVolume.is_locked || !selectedVolume.id || readOnly"
                @click="generateSingle"
              >
                <el-icon><MagicStick /></el-icon> AI 生成卷大纲
              </AppButton>
            </div>
          </div>
        </template>

        <EmptyState
          v-else-if="volumes.length === 0"
          icon="Files"
          text="暂无卷，请在左侧点击 AI 生成卷"
        />

        <EmptyState
          v-else
          icon="Files"
          text="请从左侧选择一个卷"
        />
      </section>

      <!-- 右：AI 聊天 -->
      <transition name="chat-slide">
        <div
          v-if="chatVisible"
          class="volume-chat"
        >
          <ChatPanel
            title="卷调整助手"
            :messages="messages"
            :is-streaming="isStreaming"
            :selection-mode="selectionMode"
            :selected-count="selectedMessages.size"
            :is-selected="isSelected"
            :disabled="readOnly"
            :locked="readOnly"
            :locked-title="'版本已删除'"
            :locked-text="'该卷版本已移入回收站，预览状态下不可修改。恢复版本后可正常编辑。'"
            input-placeholder="选中一卷后，描述调整需求..."
            @send="handleSend"
            @stop="stopStreaming"
            @new-chat="handleNewChat"
            @toggle-selection="enterSelectionMode"
            @exit-selection="exitSelectionMode"
            @toggle-select="toggleMessageSelect"
            @copy-selected="handleCopySelected"
          />
          <!-- 流式预览：loading 下方显示最后 3 行 -->
          <transition name="fade">
            <div
              v-if="isStreaming && streamingPreviewText"
              class="streaming-preview"
            >
              <div class="streaming-preview-header">
                <el-icon class="is-loading">
                  <Loading />
                </el-icon>
                <span>AI 正在生成...</span>
              </div>
              <pre class="streaming-preview-text">{{ streamingPreviewText }}</pre>
            </div>
          </transition>
        </div>
      </transition>

      <!-- 已删除版本覆盖层：模糊背景 + 恢复 / 预览 / 删除 -->
      <div
        v-if="isDeletedVersion && !overlayPreview"
        class="deleted-version-overlay"
      >
        <div class="deleted-overlay-body">
          <span class="deleted-overlay-title">该版本已删除（回收站）</span>
          <span class="deleted-overlay-sub">
            卷 v{{ currentVersionId }}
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

    <!-- 聊天结果弹窗 -->
    <AppModal
      v-model:visible="chatResultModalVisible"
      :title="`卷调整结果 — 第${chatResultData?.volumeNumber || ''}卷 ${chatResultData?.volumeTitle || ''}`"
      width="720px"
      height="65vh"
    >
      <div
          v-if="chatResultData"
          class="chat-result-container"
        >
        <div class="chat-result-reply">
          <div class="result-section-label">
            AI 回复
          </div>
          <MarkdownRenderer :content="chatResultData.reply" />
        </div>
        <div
          v-if="chatResultData.plan || chatResultData.content"
          class="chat-result-content"
        >
          <div class="result-section-label">
            更新后卷大纲
          </div>
          <VolumePlanView
            v-if="hasPlan(chatResultData)"
            :plan="chatResultData.plan"
            :baseline="chatResultData.baselinePlan"
          />
          <MarkdownRenderer
            v-else
            :content="chatResultData.content"
          />
        </div>
        <div
          v-if="chatResultData.targetVolume"
          class="chat-result-target"
        >
          <div class="result-section-label">
            跨卷更新 — 第{{ chatResultData.targetVolume.volume_number }}卷 {{ chatResultData.targetVolume.title }}
          </div>
          <VolumePlanView
            v-if="hasPlan(chatResultData.targetVolume)"
            :plan="chatResultData.targetVolume.plan"
            :baseline="chatResultData.targetBaselinePlan"
          />
          <MarkdownRenderer
            v-else
            :content="chatResultData.targetVolume.content"
          />
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <div />
          <div class="footer-right">
            <AppButton
              variant="accent"
              @click="chatResultModalVisible = false"
            >
              确定
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <!-- 新增/编辑卷弹窗 -->
    <AppModal
      v-model:visible="editModalVisible"
      :title="editForm.isNew ? '新增卷' : '编辑卷'"
      width="800px"
      height="72vh"
    >
      <div v-loading="optimizing" class="edit-modal-container" element-loading-text="正在优化卷大纲...">
        <StreamPreview :text="streamPreviewTail" />
        <div class="edit-form">
          <div class="edit-row">
            <div class="edit-field">
              <label>卷编号</label>
              <el-input-number
                v-model="editForm.volumeNumber"
                :min="1"
                :max="999"
                controls-position="right"
              />
            </div>
            <div class="edit-field">
              <label>{{ editCountLabel }}</label>
              <el-input-number
                v-model="editForm.chapterCount"
                :min="0"
                :max="999"
                controls-position="right"
              />
            </div>
            <div class="edit-field">
              <label>卷标题</label>
              <el-input
                v-model="editForm.title"
                placeholder="例如：第一卷 风起"
                maxlength="100"
              />
            </div>
          </div>
          <div class="edit-field">
            <label>卷概述</label>
            <el-input 
              v-model="editForm.summary" 
              type="textarea" 
              :autosize="{ minRows: 4, maxRows: 4 }" 
              resize="none" 
              placeholder="本卷概要（可选）" 
              maxlength="2000" 
              show-word-limit 
            />
          </div>

          <!-- 卷级设定：plan 卷级标量（D3）；plan 是唯一真源，保存时整体回传 -->
          <div class="form-section">
            <div class="edit-content-head">
              <label>卷级设定</label>
            </div>
            <div class="edit-grid">
              <div
                v-for="field in EDIT_SCALAR_FIELDS"
                :key="field.key"
                class="edit-field"
              >
                <label>{{ field.label }}</label>
                <el-input
                  v-model="editForm.plan[field.key]"
                  type="textarea"
                  :rows="4"
                  resize="none"
                  :placeholder="field.placeholder"
                  maxlength="500"
                />
              </div>
            </div>
            <div class="edit-field edit-field--stack">
              <div class="edit-content-head">
                <label>卷级转折</label>
                <AppButton size="small" @click="addTurningPoint">
                  + 添加
                </AppButton>
              </div>
              <div
                v-for="(item, idx) in editForm.plan.turning_points"
                :key="idx"
                class="edit-list-row"
              >
                <el-input
                  v-model="editForm.plan.turning_points[idx]"
                  placeholder="例如：主角身份暴露，被迫离开宗门"
                  maxlength="200"
                />
                <AppButton size="small" variant="danger" @click="removeTurningPoint(idx)">
                  删除
                </AppButton>
              </div>
              <div
                v-if="!editForm.plan.turning_points.length"
                class="edit-content-hint"
              >
                暂无卷级转折
              </div>
            </div>
          </div>

          <!-- 幕设定（A+）：只开放 title / summary 两个纯文本字段；
               章节范围与数组型字段仍走右侧「卷调整助手」对话（Q1） -->
          <div class="form-section">
            <div class="edit-content-head">
              <label>幕设定</label>
              <span class="edit-content-hint">章节范围由 AI 规划，调整请用右侧「卷调整助手」</span>
            </div>
            <div
              v-for="(act, idx) in editForm.plan.acts"
              :key="idx"
              class="act-card"
            >
              <div class="act-card-head">
                <span class="act-range">{{ actRangeLabel(act) }}</span>
                <span class="act-hint">第{{ idx + 1 }}幕</span>
              </div>
              <div class="edit-field">
                <label>幕标题</label>
                <el-input
                  v-model="editForm.plan.acts[idx].title"
                  placeholder="例如：初入宗门"
                  maxlength="60"
                />
              </div>
              <div class="edit-field">
                <label>幕概要</label>
                <el-input
                  v-model="editForm.plan.acts[idx].summary"
                  type="textarea"
                  :autosize="{ minRows: 3, maxRows: 6 }"
                  resize="none"
                  placeholder="该幕剧情概要（后续逐章概述生成的直接依据）"
                  maxlength="1000"
                />
              </div>
            </div>
            <div
              v-if="!editForm.plan.acts.length"
              class="edit-content-hint"
            >
              本卷暂无幕结构：保存后用「AI 优化」生成，或用右侧「卷调整助手」对话构建
            </div>
            <div
              v-else
              class="edit-content-hint"
            >
              关键事件 / 角色变化 / 伏笔等字段请在右侧「卷调整助手」对话中修改
            </div>
          </div>
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <AppButton
            variant="ai"
            :loading="optimizing"
            :disabled="!editForm.title?.trim() && !editForm.summary?.trim()"
            @click="aiOptimize"
          >
            <el-icon><MagicStick /></el-icon> AI 优化
          </AppButton>
          <div class="footer-right">
            <!-- 清空 / 删除只在已有卷上出现；新增卷尚未落库，无内容可清 -->
            <template v-if="!editForm.isNew">
              <AppButton
                variant="danger"
                :disabled="!selectedVolume?.content || saving"
                @click="openClearModalFromEdit"
              >
                <el-icon><Delete /></el-icon> 清空大纲
              </AppButton>
              <AppButton
                variant="danger"
                :disabled="saving"
                @click="deleteVolumeFromEdit"
              >
                <el-icon><Delete /></el-icon> 删除
              </AppButton>
              <span class="footer-divider" />
            </template>
            <AppButton @click="editModalVisible = false">
              取消
            </AppButton>
            <AppButton
              variant="accent"
              :loading="saving"
              @click="saveEditVolume"
            >
              保存
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <!-- 清空卷大纲弹窗（Q2：章节二选一，物理删除需输入卷名确认） -->
    <AppModal
      v-model:visible="clearModalVisible"
      title="清空卷大纲"
      width="560px"
      height="auto"
    >
      <div v-loading="clearLoading" class="clear-modal">
        <!-- 警示块：整块底色 + 左侧色条 + 图标，避免单行文字悬在空白里 -->
        <div class="clear-alert">
          <el-icon class="clear-alert-icon">
            <WarningFilled />
          </el-icon>
          <p class="clear-warning">
            将清空第{{ clearTarget?.volume_number }}卷「{{ clearTarget?.title }}」的卷大纲，
            <span class="clear-warning-keep">标题 / 概述 / 章节数保留</span>。
            <strong>此操作不可撤销。</strong>
          </p>
        </div>

        <template v-if="targetChapterCount > 0">
          <p class="clear-subtitle">
            该卷共 {{ targetChapterCount }} 章，已生成摘要 {{ targetSummaryCount }} 章，
            已生成内容 {{ targetContentCount }} 章（共 {{ targetWordCount }} 字）：
          </p>
          <el-radio-group
            v-model="clearChapterAction"
            class="clear-choices"
          >
            <el-radio value="keep">
              保留章节
              <span class="clear-choice-hint">这些章节与新的卷大纲不再对应，但已写正文不会被覆盖</span>
            </el-radio>
            <el-radio value="hard_delete">
              删除章节
              <span class="clear-choice-hint clear-choice-hint--danger">
                永久删除 {{ targetChapterCount }} 章 / 共 {{ targetWordCount }} 字，不可恢复
              </span>
            </el-radio>
          </el-radio-group>
          <div
            v-if="clearChapterAction === 'hard_delete'"
            class="edit-field clear-confirm-field"
          >
            <label>请输入卷名「{{ clearTarget?.title }}」以确认删除</label>
            <el-input
              v-model="clearConfirmText"
              :placeholder="clearTarget?.title"
              maxlength="100"
            />
          </div>
        </template>
        <!-- 无章节：给一行明确的「仅清大纲」说明，替代原先的大片空白 -->
        <div v-else-if="!clearLoading" class="clear-empty">
          <el-icon><InfoFilled /></el-icon>
          <span>该卷暂无章节，本次仅清除卷大纲内容</span>
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <div />
          <div class="footer-right">
            <AppButton @click="clearModalVisible = false">
              取消
            </AppButton>
            <AppButton
              variant="danger"
              :loading="clearSubmitting"
              :disabled="clearChapterAction === 'hard_delete' && clearConfirmText.trim() !== clearTarget?.title"
              @click="confirmClearOutline"
            >
              确认清空
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <!-- 删除卷弹窗：比清空大纲更重（整卷永久消失，需输入卷名确认），并在弹窗内给出更轻的推荐路径 -->
    <AppModal
      v-model:visible="deleteModalVisible"
      title="删除卷"
      width="560px"
      height="auto"
    >
      <div v-loading="deleteLoading" class="clear-modal">
        <div class="clear-alert clear-alert--danger">
          <el-icon class="clear-alert-icon">
            <WarningFilled />
          </el-icon>
          <p class="clear-warning">
            将永久删除第{{ deleteTarget?.volume_number }}卷「{{ deleteTarget?.title }}」及其卷大纲，
            <strong>此操作不可撤销。</strong>
            <template v-if="deleteIsLastVolume">
              <br>
              这是该版本最后一个卷：删除后版本会变成 0 卷的空版本并继续保留，
              你仍可「新增」卷或「AI 生成卷」重新填充。
            </template>
          </p>
        </div>

        <p v-if="targetChapterCount > 0" class="clear-subtitle">
          该卷共 {{ targetChapterCount }} 章（已生成摘要 {{ targetSummaryCount }} 章，
          已生成内容 {{ targetContentCount }} 章 / 共 {{ targetWordCount }} 字）。
          <span class="delete-impact">卷本身无法直接删除</span>：需先清空该卷章节，请改用下面的
          「清空卷大纲」并选择「删除章节」。
        </p>
        <div v-else-if="!deleteLoading" class="clear-empty">
          <el-icon><InfoFilled /></el-icon>
          <span>该卷暂无章节，本次仅删除卷本身及其大纲</span>
        </div>

        <!-- 推荐路径：多数「删卷」其实只是想重写大纲，引导到影响面更小的清空 -->
        <div class="delete-suggest">
          <el-icon class="delete-suggest-icon">
            <InfoFilled />
          </el-icon>
          <div class="delete-suggest-body">
            <p>
              若只是想重写卷大纲，推荐使用<strong>「清空卷大纲」</strong>：
              标题 / 概述 / 章节数保留，章节还能自行选择保留或删除。
            </p>
            <AppButton size="small" @click="switchToClearFromDelete">
              改为清空卷大纲
            </AppButton>
          </div>
        </div>

        <div class="edit-field clear-confirm-field">
          <label>请输入卷名「{{ deleteTarget?.title }}」以确认删除</label>
          <el-input
            v-model="deleteConfirmText"
            :placeholder="deleteTarget?.title"
            maxlength="100"
          />
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <div />
          <div class="footer-right">
            <AppButton @click="deleteModalVisible = false">
              取消
            </AppButton>
            <AppButton
              variant="danger"
              :loading="deleteSubmitting"
              :disabled="deleteConfirmText.trim() !== deleteTarget?.title || deleteBlockedByChapters"
              @click="confirmDeleteVolume"
            >
              确认删除
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <!-- 彻底删除版本弹窗：犹豫期已满后的物理删除，不可恢复，需精确输入「卷 vN」确认 -->
    <AppModal
      v-model:visible="purgeModalVisible"
      title="彻底删除版本"
      width="560px"
      height="auto"
    >
      <div class="clear-modal">
        <div class="clear-alert clear-alert--danger">
          <el-icon class="clear-alert-icon">
            <WarningFilled />
          </el-icon>
          <p class="clear-warning">
            将<strong>永久删除</strong>卷 v{{ purgeTargetVersion }} 及其下全部卷 / 章节 /
            角色 / 时间线 / 图谱数据，<strong>此操作不可撤销、无法恢复。</strong>
            <br>
            若只想暂时下线，请改用工具栏的「删除当前版本」（移入回收站，7 天内可恢复）。
          </p>
        </div>
        <div class="edit-field clear-confirm-field">
          <label>请输入「卷 v{{ purgeTargetVersion }}」以确认彻底删除</label>
          <el-input
            v-model="purgeConfirmText"
            :placeholder="`卷 v${purgeTargetVersion}`"
            maxlength="20"
          />
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <div />
          <div class="footer-right">
            <AppButton @click="purgeModalVisible = false">
              取消
            </AppButton>
            <AppButton
              variant="danger"
              :loading="purgeSubmitting"
              :disabled="purgeConfirmText.trim() !== `卷 v${purgeTargetVersion}`"
              @click="confirmPurgeVersion"
            >
              彻底删除
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <!-- 校验评分结果弹窗 -->
    <AppModal
      v-model:visible="evaluateModalVisible"
      title="结构校验与质量评分"
      width="640px"
      height="60vh"
    >
      <div
        v-if="evaluateResult"
        class="evaluate-result"
      >
        <div class="evaluate-score">
          <span class="score-value">{{ evaluateResult.quality.score }}</span>
          <span class="score-label">/ 100 分</span>
        </div>
        <div v-if="evaluateResult.quality.dimensions" class="evaluate-dimensions">
          <div
            v-for="(val, key) in evaluateResult.quality.dimensions"
            :key="key"
            class="dimension-item"
          >
            <span class="dimension-name">{{ dimensionLabel(key) }}</span>
            <span class="dimension-value">{{ val }}</span>
          </div>
        </div>
        <div v-if="evaluateResult.validation.errors.length" class="evaluate-section">
          <div class="result-section-label">
            结构问题
          </div>
          <ul class="evaluate-list error-list">
            <li v-for="(item, i) in evaluateResult.validation.errors" :key="i">
              {{ item }}
            </li>
          </ul>
        </div>
        <div
          v-if="evaluateResult.validation.warnings.length"
          class="evaluate-section"
        >
          <div class="result-section-label">提示</div>
          <ul class="evaluate-list">
            <li v-for="(item, i) in evaluateResult.validation.warnings" :key="i">
              {{ item }}
            </li>
          </ul>
        </div>
        <div
          v-if="evaluateResult.quality.issues && evaluateResult.quality.issues.length"
          class="evaluate-section"
        >
          <div class="result-section-label">AI 评审问题</div>
          <ul class="evaluate-list error-list">
            <li v-for="(item, i) in evaluateResult.quality.issues" :key="i">
              {{ item }}
            </li>
          </ul>
        </div>
        <div v-if="evaluateResult.quality.suggestions.length" class="evaluate-section">
          <div class="result-section-label">
            优化建议
          </div>
          <ul class="evaluate-list">
            <li v-for="(item, i) in evaluateResult.quality.suggestions" :key="i">
              {{ item }}
            </li>
          </ul>
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <div />
          <div class="footer-right">
            <AppButton variant="accent" @click="evaluateModalVisible = false">确定</AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <CharacterCandidateModal
      v-model:visible="showCandidateModal"
      :project-id="projectId"
      source="volume"
      :volume-id="selectedVolumeId"
      @created="onCandidatesCreated"
    />
  </div>
</template>

<script setup>
import { ref, reactive, computed, inject, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { MagicStick, Plus, EditPen, Delete, Lock, Unlock, Loading, DocumentCopy, DataAnalysis, RefreshLeft, View, WarningFilled, InfoFilled } from '@element-plus/icons-vue'
import EmptyState from '@/components/common/EmptyState.vue'
import AppModal from '@/components/common/AppModal.vue'
import AppButton from '@/components/common/AppButton.vue'
import MarkdownRenderer from '@/components/common/MarkdownRenderer.vue'
import StreamPreview from '@/components/common/StreamPreview.vue'
import VolumePlanView from '@/components/volume/VolumePlanView.vue'
import ChatPanel from '@/components/chat/ChatPanel.vue'
import CharacterCandidateModal from '@/views/character/components/CharacterCandidateModal.vue'
import { volumeApi } from '@/api/volume'
import { outlineApi } from '@/api/outline'
import { chapterApi } from '@/api/chapter'
import { createSseController } from '@/api/sse'

const sseController = createSseController()
import { useProjectId } from '@/composables/useProjectId'
import { useChat } from '@/composables/useChat'
import { useStreamPreview } from '@/composables/useStreamPreview'
import { useVolumeVersions } from '@/composables/useVolumeVersions'
import VolumeVersionSelect from '@/components/common/VolumeVersionSelect.vue'
import { showSuccess, showError, showWarning } from '@/utils/notify'
import { showConfirmModal } from '@/utils/modal'

const { projectId } = useProjectId()
const setPageHeader = inject('setPageHeader')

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

// ---- 版本状态 ----
const loading = ref(false)
const generating = ref(false)
const genStatus = ref('')
const singleGenerating = ref(false)
const saving = ref(false)
const optimizing = ref(false)

// 生成中原始流实时预览（生成遮罩内展示最新 3 行，生成结束后自动清空收起）
const { previewTail: streamPreviewTail, append: appendStream, reset: resetStream } = useStreamPreview()

const outlineVersions = ref([])
const outlineVersionId = ref(null)
const isVersionFinalized = ref(false)
const volumes = ref([])
const selectedVolumeNumber = ref(null)
const chatVisible = ref(true)

// 卷版本上下文：全局选中值（顶栏选择器）为唯一入口，本页只维护「版本号」本地口径
// （`volumeApi` 的版本接口按版本号寻址，见 apps/volume/urls.py）
const {
  versions: volumeVersions,
  currentId: globalVolumeVersionId,
  currentVersion: globalVolumeVersionNumber,
  load: loadVolumeVersionList,
} = useVolumeVersions(projectId)
const currentVersionId = ref(null)

// ---- 已删除版本（级联软删）恢复/预览/删除 ----
const DELETION_GRACE_DAYS = 7
const overlayPreview = ref(false)
const currentIsDeleted = ref(false)
const currentDeletedAt = ref(null)
// 彻底删除（物理删除）强确认弹窗：需精确输入「卷 vN」才能提交
const purgeModalVisible = ref(false)
const purgeTargetVersion = ref(null)
const purgeConfirmText = ref('')
const purgeSubmitting = ref(false)
const isDeletedVersion = computed(() => currentIsDeleted.value)
const deletedAt = computed(() => currentDeletedAt.value)
const graceDays = computed(() => remainingGraceDays(deletedAt.value))
const deleteAllowed = computed(() => graceDays.value <= 0)
// 已删除版本预览后进入纯只读：禁一切编辑/生成/AI
const readOnly = computed(() => isDeletedVersion.value && overlayPreview.value)

// 下拉框内「删除当前版本」可见性：有选中版本、未进回收站、未锁定（锁定版本后端拒绝删除）
const deletableVersion = computed(
  () => !!currentVersionId.value && !isDeletedVersion.value && !isVersionFinalized.value,
)

/** 剩余犹豫期天数（0 表示可删除；deleted_at 缺失视为不可删保护） */
function remainingGraceDays(deletedAt) {
  if (!deletedAt) return 1
  const ts = new Date(deletedAt).getTime()
  if (Number.isNaN(ts)) return 1
  const elapsedDays = (Date.now() - ts) / 86400000
  return Math.max(0, Math.ceil(DELETION_GRACE_DAYS - elapsedDays))
}

// 版本号清空时（删除/切空大纲）重置已删除态与覆盖层预览
watch(currentVersionId, (versionNumber) => {
  if (!versionNumber) {
    currentIsDeleted.value = false
    currentDeletedAt.value = null
    overlayPreview.value = false
  }
})

const sortedVolumes = computed(() =>
  [...volumes.value].sort((a, b) => (a.volume_number || 0) - (b.volume_number || 0)),
)

//: 卷只能关联已锁定的大纲（R5）
const lockedOutlineVersions = computed(() => outlineVersions.value.filter((v) => v.is_locked))

//: 下拉选项：已锁定大纲 + 当前已绑定但未锁定的历史大纲（避免存量卷显示空白）
const outlineSelectOptions = computed(() => {
  const list = lockedOutlineVersions.value.map((v) => ({ ...v, _unlocked: false }))
  const cur = outlineVersionId.value
  if (cur && !list.some((v) => v.id === cur)) {
    const bound = outlineVersions.value.find((v) => v.id === cur)
    if (bound) list.unshift({ ...bound, _unlocked: true })
  }
  return list
})

function outlineOptionLabel(v) {
  const wv = v.worldview_version ? `世界观 v${v.worldview_version}` : '未绑定'
  return `大纲 v${v.version_number}（${wv}）${v._unlocked ? ' · 未锁定' : ''}`
}

//: 当前大纲下还没有卷版本（切大纲后进入空状态）
const hasNoVersionForOutline = computed(() => !currentVersionId.value)

const emptyVolumesText = computed(() => {
  if (!outlineVersionId.value) return '暂无卷，请先选择大纲版本'
  if (hasNoVersionForOutline.value) {
    return '该大纲下暂无卷版本，可「AI 生成卷」重新抽取，或从其它卷版本复制已生成的卷'
  }
  return '暂无卷，点击「AI 生成卷」按当前大纲生成卷结构'
})

/** 可复制的源卷版本：已有卷数据，且不是当前版本 */
const copySourceOptions = computed(() =>
  volumeVersions.value.filter(
    (v) => (v.volume_count || 0) > 0 && v.version !== currentVersionId.value,
  ),
)

const selectedVolume = computed(
  () => volumes.value.find((v) => v.volume_number === selectedVolumeNumber.value) || null,
)

/** 卷是否已 Phase 2 定稿：唯一判据是 `plan.acts` 非空

    定稿由 `validate_finalized_plan` 把关（acts 必填且幕区间首尾相接），故
    「有 acts」⟺「已定稿」。不能只看 `plan` 是否有键：历史 Markdown 卷的 plan
    是个薄壳（只有 title / volume_number），把一个薄壳当「定稿」会让文案误判。 */
function isVolumeFinalized(vol) {
  return !!(vol?.plan && Array.isArray(vol.plan.acts) && vol.plan.acts.length)
}

/** 卷列表 / 详情里的章数文案：区分「预估」与「定稿」两种语义

    `chapter_count` 在 Phase 1 是预估（此时 `chapter_budget_min/max` 为 ±20%
    区间、尚未定稿），Phase 2 定稿后被改写为定稿章数。
    只有「尚未定稿且存在有效区间」时才叫「预估」，否则直接报章数。 */
function chapterCountLabel(vol) {
  if (!vol || !vol.chapter_count) return ''
  const min = vol.chapter_budget_min
  const max = vol.chapter_budget_max
  const hasRange = min && max && min < max
  if (hasRange && !isVolumeFinalized(vol)) return `预估 ${vol.chapter_count} 章`
  return `${vol.chapter_count} 章`
}

// ---- 从卷生成角色 ----
const showCandidateModal = ref(false)
const selectedVolumeId = computed(() => selectedVolume.value?.id || null)

function onCandidatesCreated() {
  showCandidateModal.value = false
}

// ---- Phase 3 校验评分 ----
const evaluating = ref(false)
const evaluateModalVisible = ref(false)
const evaluateResult = ref(null)

const DIMENSION_LABELS = {
  coherence: '剧情连贯性',
  structure: '结构完整性（40）',
  richness: '内容丰富度（30）',
  chapter_numbering: '章节编号（20）',
  format: '格式规范（10）',
}

function dimensionLabel(key) {
  return DIMENSION_LABELS[key] || key
}

async function evaluateVersion() {
  if (!currentVersionId.value || evaluating.value) return
  evaluating.value = true
  try {
    const data = await volumeApi.evaluateVersion(projectId.value, currentVersionId.value)
    if (!data.success) {
      showError(data.message || '校验评分失败')
      return
    }
    evaluateResult.value = { validation: data.validation, quality: data.quality }
    evaluateModalVisible.value = true
  } catch {
    // 统一提示
  } finally {
    evaluating.value = false
  }
}

// 流式预览：最后 3 行原始输出
const streamingPreviewText = ref('')
// 聊天结果弹窗
const chatResultModalVisible = ref(false)
const chatResultData = ref(null)

// ---- 初始加载 ----
async function loadAll() {
  loading.value = true
  try {
    const outlineData = await outlineApi.getVersions(projectId.value)
    outlineVersions.value = outlineData.versions || []
    if (outlineSelectOptions.value.length > 0 && !outlineVersionId.value) {
      // 默认选中第一个已锁定大纲（若当前未绑定任何大纲版本）
      outlineVersionId.value = outlineSelectOptions.value[0]?.id
    }
    // 卷版本列表与全局选中值由 composable 校正（失效则回退最新版本）
    await loadVolumeVersionList()
    const versionNumber = globalVolumeVersionNumber.value
    if (versionNumber) {
      currentVersionId.value = versionNumber
      await doLoadVersion(versionNumber)
    }
  } catch {
    // 统一提示
  } finally {
    loading.value = false
  }
}

// 顶栏切换卷版本（全局上下文）→ 同步本地版本号并重载详情
watch(globalVolumeVersionNumber, async (versionNumber) => {
  if (!versionNumber || versionNumber === currentVersionId.value) return
  await loadVersionDetail(versionNumber)
})

/**
 * 切换「大纲版本」= 切换上层导航：展示该大纲下最后一个卷版本。
 * 该大纲下尚无卷版本时清空工作区，由空状态提供「AI 生成卷」或「复制其它卷版本的卷」。
 */
async function handleOutlineChange(outlineId) {
  if (!outlineId) return
  if (generating.value || isStreaming.value) {
    showWarning('正在生成内容，请等待完成后再切换大纲')
    return
  }
  // 卷版本列表按版本倒序，首个命中即为该大纲下最后一个卷版本
  const hit = volumeVersions.value.find((v) => Number(v.outline_id) === Number(outlineId))
  if (hit) {
    await loadVersionDetail(hit.version)
    return
  }
  // 该大纲下暂无卷版本：清空工作区与全局卷版本上下文，等待生成或复制
  currentVersionId.value = null
  globalVolumeVersionId.value = null
  volumes.value = []
  isVersionFinalized.value = false
  selectedVolumeNumber.value = null
  clearMessages()
}

// ---- 复制其它卷版本的卷到当前大纲 ----
const copySourceVersion = ref(null)
const copying = ref(false)

async function copyVolumesFrom() {
  const source = copySourceOptions.value.find((v) => v.version === copySourceVersion.value)
  if (!source || !outlineVersionId.value) return
  copying.value = true
  try {
    // 取源版本的卷数据 → 以当前选中大纲为目标另存（后端按大纲取/建卷版本后写入卷）
    const detail = await volumeApi.getVersion(projectId.value, source.version)
    const data = await volumeApi.saveVersion(projectId.value, source.version, {
      outline_version_id: outlineVersionId.value,
      volumes: detail.volumes || [],
    })
    showSuccess(`已复制「卷 v${source.version}」的卷到当前大纲（新版本 v${data.version}）`)
    await loadVolumeVersionList()
    await loadVersionDetail(data.version)
  } catch {
    // 统一提示
  } finally {
    copying.value = false
  }
}

// 本页版本号变化（新建 / 另存 / 删除后）→ 回写全局上下文（pk）
watch(currentVersionId, (versionNumber) => {
  if (!versionNumber) return
  const hit = volumeVersions.value.find((v) => v.version === versionNumber)
  if (hit && Number(globalVolumeVersionId.value) !== Number(hit.id)) {
    globalVolumeVersionId.value = hit.id
  }
})

async function loadVersionDetail(versionId) {
  if (!versionId) return
  if (generating.value || isStreaming.value) {
    showWarning('正在生成内容，请等待完成后再切换版本')
    return
  }
  await doLoadVersion(versionId)
}

async function doLoadVersion(versionId) {
  try {
    const data = await volumeApi.getVersion(projectId.value, versionId)
    currentVersionId.value = versionId
    volumes.value = data.volumes || []
    isVersionFinalized.value = data.is_version_locked || false
    if (data.outline_version_id) outlineVersionId.value = data.outline_version_id
    // 已删除状态由 data.is_deleted 驱动（回退到版本列表缓存），重置覆盖层预览
    const hit = volumeVersions.value.find((v) => Number(v.version) === Number(versionId))
    currentIsDeleted.value = !!(data.is_deleted ?? hit?.is_deleted)
    currentDeletedAt.value = data.deleted_at ?? hit?.deleted_at ?? null
    overlayPreview.value = false
    selectedVolumeNumber.value = null
    clearMessages()
  } catch {
    // 统一提示
  }
}

// ---- 新对话 ----
function handleNewChat() {
  if (isStreaming.value) {
    showWarning('AI 正在生成内容，请等待完成')
    return
  }
  clearMessages()
}

function selectVolume(volumeNumber) {
  selectedVolumeNumber.value = volumeNumber
}

// ---- AI 批量生成卷 ----
const creatingVersion = ref(false)

/**
 * 卷版本下拉框内「新增版本」：新建一个绑定当前大纲版本的**空白**卷版本。
 * 空版本随后可手动「新增」卷，或由「AI 生成卷」复用填充（见 generateAll）。
 */
async function createEmptyVersion() {
  if (!outlineVersionId.value) {
    showError('请先选择大纲版本')
    return
  }
  if (generating.value || isStreaming.value || creatingVersion.value) {
    showWarning('正在生成内容，请等待完成后再新建版本')
    return
  }
  creatingVersion.value = true
  try {
    const data = await volumeApi.createVersion(projectId.value, {
      outline_version_id: outlineVersionId.value,
    })
    showSuccess(`已新建空白版本 v${data.version}`)
    await loadVolumeVersionList()
    await doLoadVersion(data.version)
  } catch {
    // request.js 已统一提示
  } finally {
    creatingVersion.value = false
  }
}

async function generateAll() {
  if (!outlineVersionId.value) {
    showError(
      lockedOutlineVersions.value.length
        ? '请先选择大纲版本'
        : '暂无已锁定的大纲版本，请先到大纲页面锁定大纲',
    )
    return
  }
  generating.value = true
  genStatus.value = '正在分析大纲...'
  resetStream()
  volumes.value = []
  selectedVolumeNumber.value = null
  // complete 事件回传的落库版本号（复用空版本 / 新建版本均由后端决定）
  let generatedVersion = null

  try {
    await sseController.stream(
      `/api/projects/${projectId.value}/volume-versions/`,
      {
        // 带上当前选中的卷版本：若它是空版本（刚「新增版本」建出来的），
        // 后端直接复用它落库，避免空版本被弃用又多出一个版本
        body: {
          outline_version_id: outlineVersionId.value,
          volume_version_id: globalVolumeVersionId.value,
        },
        onEvent: (evt) => {
          switch (evt.type) {
            case 'chunk':
              // 分析大纲的原始 JSON 流 → 遮罩内预览框
              appendStream(evt.content)
              break
            case 'status':
              genStatus.value = evt.message || '生成中...'
              break
            case 'analysis':
              genStatus.value = `大纲分析完成：共 ${evt.total_volumes} 卷，${evt.total_chapters} 章`
              break
            case 'complete':
              generatedVersion = evt.version ?? null
              showSuccess(`分析完成：共 ${evt.volume_count} 卷，请在左侧选择卷后生成大纲`)
              break
            case 'error':
              showError(evt.message || '生成失败')
              break
          }
        },
      },
      () => {},
    )
    // 重新加载版本列表并选中本次落库的版本（复用了空版本时即为它，而非列表首项）
    const versionData = await volumeApi.getVersions(projectId.value)
    volumeVersions.value = versionData.versions || []
    const targetVersion = generatedVersion ?? volumeVersions.value[0]?.version
    if (targetVersion) {
      currentVersionId.value = targetVersion
      await doLoadVersion(targetVersion)
    }
  } catch (err) {
    if (err.message !== '请求已取消或超时') showError('生成过程出错，请重试')
  } finally {
    generating.value = false
    genStatus.value = ''
    resetStream()
  }
}

// ---- 单卷生成 ----
async function generateSingle() {
  const vol = selectedVolume.value
  if (!vol?.id) {
    showError('卷ID不存在，请刷新后重试')
    return
  }
  singleGenerating.value = true
  genStatus.value = `正在生成「${vol.title}」卷大纲...`
  resetStream()
  try {
    await sseController.stream(
      `/api/projects/${projectId.value}/volumes/${vol.id}/generate/`,
      {
        body: {},
        onEvent: (evt) => {
          if (evt.type === 'chunk') {
            // 卷大纲原始流 → 遮罩内预览框
            appendStream(evt.content)
            return
          }
          if (evt.type === 'status') {
            genStatus.value = evt.message || '生成中...'
            return
          }
          if (evt.type === 'complete') {
            const idx = volumes.value.findIndex(
              (v) => v.volume_number === evt.volume_number,
            )
            if (idx !== -1) {
              volumes.value[idx] = {
                ...volumes.value[idx],
                volume_number: evt.volume_number,
                title: evt.title ?? volumes.value[idx].title,
                summary: evt.summary ?? volumes.value[idx].summary,
                content: evt.content ?? volumes.value[idx].content,
                // plan 为唯一真源，结构化视图直接消费
                plan: evt.plan ?? volumes.value[idx].plan,
                // 本次**定稿**章数（与 Phase 1 预估值可能不同），刷新列表文案
                chapter_count: evt.chapter_count ?? volumes.value[idx].chapter_count,
                _failed: false,
              }
            }
            showSuccess(`第 ${evt.volume_number} 卷生成完成`)
          } else if (evt.type === 'error') {
            showError(evt.message || '生成失败')
          }
        },
      },
      () => {},
    )
  } catch (err) {
    if (err.message !== '请求已取消或超时') showError('生成过程出错，请重试')
  } finally {
    singleGenerating.value = false
    genStatus.value = ''
    resetStream()
  }
}

// ---- 单卷锁定/解锁 ----
async function toggleVolumeLock() {
  const vol = selectedVolume.value
  if (!vol) return
  if (isVersionFinalized.value) {
    showError('该版本已锁定，无法操作单卷锁定')
    return
  }
  const newState = !vol.is_locked
  if (vol.id) {
    try {
      await volumeApi.lockVolume(projectId.value, vol.id, newState)
    } catch {
      return
    }
  }
  const idx = volumes.value.findIndex((v) => v.volume_number === vol.volume_number)
  if (idx !== -1) volumes.value[idx].is_locked = newState
  showSuccess(newState ? '已锁定' : '已解锁')
}

// ---- 版本锁定/解锁 ----
function toggleFinalize() {
  const action = isVersionFinalized.value ? '解锁' : '锁定'
  showConfirmModal({
    title: `版本${action}`,
    message: `确定要${action}当前卷版本吗？${isVersionFinalized.value ? '' : '锁定后版本不可修改。'}`,
    confirmText: action,
    onConfirm: async (close) => {
      close()
      try {
        const data = await volumeApi.finalizeVersion(projectId.value, currentVersionId.value)
        isVersionFinalized.value = data.is_locked
        showSuccess(`版本${action}成功`)
        const list = await volumeApi.getVersions(projectId.value)
        volumeVersions.value = list.versions || []
      } catch {
        // 统一提示
      }
    },
  })
}

// ---- 另存新版本 ----
function saveAsNewVersion() {
  if (!currentVersionId.value) {
    showError('请先选择或生成一个卷版本')
    return
  }
  showConfirmModal({
    title: '另存为新版本',
    message: '将当前卷数据另存为一个新版本，现有版本不受影响。',
    confirmText: '另存',
    onConfirm: async (close) => {
      close()
      saving.value = true
      try {
        const data = await volumeApi.saveVersion(projectId.value, currentVersionId.value, {
          outline_version_id: outlineVersionId.value || '',
          volumes: volumes.value,
        })
        showSuccess(`另存成功！版本号：v${data.version}`)
        const list = await volumeApi.getVersions(projectId.value)
        volumeVersions.value = list.versions || []
        currentVersionId.value = data.version
        await doLoadVersion(data.version)
      } catch {
        // 统一提示
      } finally {
        saving.value = false
      }
    },
  })
}

// ---- 新增/编辑弹窗 ----
const editModalVisible = ref(false)

//: 卷级设定字段（顺序即展示顺序，D3）：前三个是纯文本标量，`end_state` 是字符串数组
const EDIT_SCALAR_FIELDS = [
  { key: 'goal', label: '核心目标', placeholder: '本卷要达成的核心目标（可选）' },
  { key: 'conflict', label: '主要冲突', placeholder: '本卷的主要冲突（可选）' },
  { key: 'arc', label: '角色弧光', placeholder: '本卷的角色成长弧线（可选）' },
  { key: 'end_state', label: '卷末状态', placeholder: '本卷结束时须成立的事实（可选，每行一条）' },
]

//: 纯文本标量 key；`end_state` 不在内 —— 它按行拆成字符串数组提交
const EDIT_TEXT_KEYS = ['goal', 'conflict', 'arc']

const editForm = reactive({
  isNew: true,
  volumeNumber: 1,
  title: '',
  summary: '',
  chapterCount: 0,
  //: 结构化表单字段（plan 卷级标量 + 每幕 title / summary，D3 / A+）
  plan: emptyEditPlan(),
  //: 打开弹窗时库中 `updated_at`，保存时回传做乐观锁比对（D8）
  updatedAt: '',
})

/** 编辑弹窗里的章数字段名：Phase 2 定稿过（plan 有内容）就不是「预估」了 */
const editCountLabel = computed(() => (
  isVolumeFinalized(editForm.isNew ? null : selectedVolume.value)
    ? '定稿章节数'
    : '预估章节数'
))

/** 空的编辑表单 plan 结构 */
function emptyEditPlan() {
  return {
    goal: '',
    conflict: '',
    arc: '',
    end_state: '',
    turning_points: [],
    acts: [],
  }
}

/** 用卷数据填充编辑表单（打开弹窗 / AI 优化后回读共用）

    表单只承载「可编辑」字段：幕的章节范围随 plan 带入仅用于只读展示，
    其余幕内字段（key_events / 伏笔等）在提交时从原 plan 合并，不进表单。 */
function fillEditForm(vol) {
  const plan = vol?.plan || {}
  editForm.volumeNumber = vol?.volume_number ?? editForm.volumeNumber
  editForm.title = vol?.title || ''
  editForm.summary = vol?.summary || ''
  editForm.chapterCount = vol?.chapter_count || 0
  editForm.updatedAt = vol?.updated_at || ''
  editForm.plan = {
    goal: plan.goal || '',
    conflict: plan.conflict || '',
    arc: plan.arc || '',
    //: 卷末状态是字符串数组，textarea 每行一条
    end_state: (plan.end_state || []).join('\n'),
    turning_points: Array.isArray(plan.turning_points) ? [...plan.turning_points] : [],
    acts: (Array.isArray(plan.acts) ? plan.acts : []).map((act) => ({
      title: act?.title || '',
      summary: act?.summary || '',
      start_chapter_number: act?.start_chapter_number,
      end_chapter_number: act?.end_chapter_number,
    })),
  }
}

function openAddModal() {
  if (isVersionFinalized.value) {
    showError('该版本已锁定，无法新增卷')
    return
  }
  const maxNum = volumes.value.reduce((m, v) => Math.max(m, v.volume_number || 0), 0)
  fillEditForm(null)
  editForm.isNew = true
  editForm.volumeNumber = maxNum + 1
  editModalVisible.value = true
}

function openEditModal() {
  const vol = selectedVolume.value
  if (!vol) return
  if (isVersionFinalized.value || vol.is_locked) {
    showError('版本或该卷已锁定，无法编辑')
    return
  }
  fillEditForm(vol)
  editForm.isNew = false
  editModalVisible.value = true
}

/** 卷是否已有结构化 plan：有 acts 才走结构化渲染，否则回落 Markdown 快照（存量数据） */
function hasPlan(volume) {
  return Array.isArray(volume?.plan?.acts) && volume.plan.acts.length > 0
}

/** 幕章节范围只读标签（Q1：范围编号不进表单） */
function actRangeLabel(act) {
  const start = act?.start_chapter_number
  const end = act?.end_chapter_number
  if (!start || !end) return '章节范围待定'
  return `第${start}-${end}章`
}

function addTurningPoint() {
  editForm.plan.turning_points.push('')
}

function removeTurningPoint(idx) {
  editForm.plan.turning_points.splice(idx, 1)
}

/** 组装提交用的 plan（D3 / A+）

    仅当「本卷已是结构化卷」或「表单填了结构化内容」时提交：
    存量 Markdown 卷（无 plan）未被填写时返回 null，避免用空 plan 清掉原快照（Q3 零迁移）。
    幕按下标合并回原 plan，只覆盖 title / summary，其余字段原样保留。 */
function buildPlanPayload() {
  const structured = !editForm.isNew && hasPlan(selectedVolume.value)
  const texts = {}
  EDIT_TEXT_KEYS.forEach((key) => {
    texts[key] = (editForm.plan[key] || '').trim()
  })
  //: 卷末状态契约是字符串数组，textarea 每行一条
  const endState = editForm.plan.end_state.split('\n').map((line) => line.trim()).filter(Boolean)
  const turningPoints = editForm.plan.turning_points.map((item) => item.trim()).filter(Boolean)
  const acts = editForm.plan.acts.map((act) => ({
    title: (act.title || '').trim(),
    summary: (act.summary || '').trim(),
  }))
  const touched = Object.values(texts).some(Boolean) || endState.length > 0
    || turningPoints.length > 0 || acts.some((act) => act.title || act.summary)
  if (!structured && !touched) return null

  const base = structured ? JSON.parse(JSON.stringify(selectedVolume.value.plan)) : {}
  EDIT_TEXT_KEYS.forEach((key) => {
    base[key] = texts[key]
  })
  base.end_state = endState
  base.turning_points = turningPoints
  const sourceActs = Array.isArray(base.acts) ? base.acts : []
  base.acts = acts.map((act, idx) => ({ ...(sourceActs[idx] || {}), ...act }))
  return base
}

async function aiOptimize() {
  if (editForm.isNew) {
    showError('新增卷不支持 AI 优化，请先保存')
    return
  }
  if (!editForm.title.trim() && !editForm.summary.trim()) {
    showError('请先输入卷标题或概述')
    return
  }
  optimizing.value = true
  resetStream()
  try {
    await sseController.stream(
      volumeApi.optimizeStreamUrl(projectId.value),
      {
        // 优化基准是库中的 plan（唯一真源），不再提交 current_content（R9）
        body: {
          version: currentVersionId.value,
          volume_number: editForm.volumeNumber,
          volume_title: editForm.title.trim(),
          volume_summary: editForm.summary.trim(),
          user_feedback: '请优化这一卷的大纲，以扩展和丰富内容为主',
        },
        onEvent: (evt) => {
          if (evt.type === 'error') {
            showError(evt.message || 'AI 优化失败')
          }
        },
      },
      (chunk) => {
        // 原始 JSON 流只用于「正在工作」感知，不写入正文（plan 由后端落库后回读）
        appendStream(chunk)
      },
    )
    // 后端已把 plan 落库并派生 Markdown 快照，回读版本数据整体刷新
    const data = await volumeApi.getVersion(projectId.value, currentVersionId.value)
    volumes.value = data.volumes || []
    const refreshed = volumes.value.find((v) => v.volume_number === editForm.volumeNumber)
    // 优化结果以库中 plan 为准：表单整体回填（含新的卷级标量与幕文本）
    if (refreshed) fillEditForm(refreshed)
    showSuccess('AI 优化完成')
  } catch (err) {
    if (err.message !== '请求已取消或超时') showError('AI 优化失败，请重试')
  } finally {
    optimizing.value = false
    resetStream()
  }
}

async function persistVolumes(volumesToSave) {
  const payload = {
    outline_version_id: outlineVersionId.value || '',
    volumes: volumesToSave,
  }
  if (currentVersionId.value) {
    return volumeApi.updateVersion(projectId.value, currentVersionId.value, payload)
  }
  // 无现有版本时，通过另存为接口创建新版本（后端会自动分配新版本号）
  const data = await volumeApi.saveVersion(projectId.value, 0, payload)
  currentVersionId.value = data.version
  return data
}

async function saveEditVolume() {
  const title = editForm.title.trim()
  if (!title) {
    showError('请输入卷标题')
    return
  }
  if (!editForm.volumeNumber || editForm.volumeNumber < 1) {
    showError('卷编号必须为正整数')
    return
  }

  // content 是 plan 的派生快照（R9）：提交时不带 content，也不带未编辑卷的 plan
  // （存量 Markdown 卷的 plan 为空对象，提交会被当作「整卷清空」而抹掉快照）
  const volumesToSave = volumes.value.map((v) => {
    const { content, plan, updated_at, ...rest } = v
    return rest
  })
  const planPayload = buildPlanPayload()
  const targetNumber = editForm.volumeNumber

  if (editForm.isNew) {
    // 编号冲突时自动顺延
    const used = new Set(volumesToSave.map((v) => v.volume_number))
    let num = targetNumber
    while (used.has(num)) num++
    const newVolume = {
      volume_number: num,
      title,
      summary: editForm.summary.trim(),
      chapter_count: editForm.chapterCount || 0,
      is_locked: false,
    }
    if (planPayload) newVolume.plan = planPayload
    volumesToSave.push(newVolume)
  } else {
    const idx = volumesToSave.findIndex((v) => v.volume_number === selectedVolumeNumber.value)
    if (idx === -1) {
      showError('未找到要编辑的卷')
      return
    }
    // 编号冲突处理：被占用则顺延占用者
    const conflictIdx = volumesToSave.findIndex(
      (v, i) => i !== idx && v.volume_number === targetNumber,
    )
    if (conflictIdx !== -1) {
      const used = new Set(volumesToSave.map((v) => v.volume_number))
      used.delete(volumesToSave[conflictIdx].volume_number)
      let num = targetNumber + 1
      while (used.has(num)) num++
      volumesToSave[conflictIdx].volume_number = num
    }
    volumesToSave[idx] = {
      ...volumesToSave[idx],
      volume_number: targetNumber,
      title,
      summary: editForm.summary.trim(),
      chapter_count: editForm.chapterCount || 0,
      // D8 乐观锁：回传打开弹窗时记下的 updated_at，期间被对话 / AI 优化改过则后端返回 409
      expected_updated_at: editForm.updatedAt || undefined,
    }
    if (planPayload) volumesToSave[idx].plan = planPayload
  }

  saving.value = true
  try {
    await persistVolumes(volumesToSave)
    editModalVisible.value = false
    await doLoadVersion(currentVersionId.value)
    const target = editForm.isNew
      ? volumesToSave[volumesToSave.length - 1].volume_number
      : targetNumber
    selectedVolumeNumber.value = volumes.value.find((v) => v.volume_number === target)
      ? target
      : selectedVolumeNumber.value
    showSuccess(editForm.isNew ? '新增成功' : '修改成功')
  } catch (err) {
    // 乐观锁冲突（D8）：本卷在编辑期间被其他写入路径改过 → 关闭弹窗并重新拉取，
    // 避免用旧快照覆盖别人的修改（提示文案由请求层统一弹出）
    if (err?.status === 409) {
      editModalVisible.value = false
      await doLoadVersion(currentVersionId.value)
    }
    // 其他错误：统一提示
  } finally {
    saving.value = false
  }
}

// ---- 目标卷章节统计（清空大纲 / 删除卷弹窗共用，不含正文） ----
const targetChapterCount = ref(0)
const targetWordCount = ref(0)
//: 已生成摘要 / 已生成内容的章节数（弹窗文案用；口径与后端一致，含软删章节）
const targetSummaryCount = ref(0)
const targetContentCount = ref(0)

/** 按卷拉一次章节列表（不含正文）填充统计，供清空 / 删除弹窗展示影响范围 */
async function loadTargetChapterStats(vol) {
  targetChapterCount.value = 0
  targetWordCount.value = 0
  targetSummaryCount.value = 0
  targetContentCount.value = 0
  try {
    const data = await chapterApi.list(projectId.value, vol.id)
    const chapters = data.chapters || []
    targetChapterCount.value = chapters.length
    targetWordCount.value = chapters.reduce((sum, c) => sum + (c.word_count || 0), 0)
    // 摘要有无由后端 `has_summary` 标记给出（列表不下发摘要正文）
    targetSummaryCount.value = chapters.filter((c) => c.has_summary).length
    targetContentCount.value = chapters.filter((c) => (c.word_count || 0) > 0).length
  } catch {
    // 拉取失败时按「无章节」处理：仍可继续操作，只是不展示影响范围
  }
}

// ---- 清空卷大纲（Q2：章节保留 / 物理删除 二选一） ----
const clearModalVisible = ref(false)
const clearLoading = ref(false)
const clearSubmitting = ref(false)
const clearChapterAction = ref('keep')
const clearConfirmText = ref('')
//: 弹窗打开时的目标卷快照：弹窗期间切换左侧选中项不影响本次清空对象
const clearTarget = ref(null)

async function openClearModal() {
  const vol = selectedVolume.value
  if (!vol) return
  clearTarget.value = vol
  if (isVersionFinalized.value || vol.is_locked) {
    showError('版本或该卷已锁定，无法清空卷大纲')
    return
  }
  clearChapterAction.value = 'keep'
  clearConfirmText.value = ''
  clearModalVisible.value = true
  // 章节数 / 摘要数 / 内容数 / 字数用于弹窗文案：清空前先按卷拉一次章节列表（不含正文）
  clearLoading.value = true
  await loadTargetChapterStats(vol)
  clearLoading.value = false
}

async function confirmClearOutline() {
  const vol = clearTarget.value
  if (!vol) return
  const body = { chapter_action: clearChapterAction.value }
  if (clearChapterAction.value === 'hard_delete') {
    body.confirm_text = clearConfirmText.value.trim()
  }
  clearSubmitting.value = true
  try {
    const data = await volumeApi.clearOutline(projectId.value, vol.id, body)
    clearModalVisible.value = false
    const number = vol.volume_number
    await doLoadVersion(currentVersionId.value)
    // 清空只动大纲，卷本身还在：保持选中便于立刻「AI 生成卷大纲」
    if (volumes.value.some((v) => v.volume_number === number)) {
      selectedVolumeNumber.value = number
    }
    if (data.chapter_action === 'hard_delete') {
      showSuccess(`已清空卷大纲，并删除 ${data.chapter_count} 个章节`)
    } else if (data.chapter_count > 0) {
      showWarning(`已清空卷大纲，${data.chapter_count} 个章节已保留，但与新大纲不再对应`)
    } else {
      showSuccess('已清空卷大纲')
    }
  } catch {
    // 统一提示
  } finally {
    clearSubmitting.value = false
  }
}

// ---- 删除卷（比清空大纲更重：需输入卷名确认，并在弹窗内推荐「清空卷大纲」） ----
const deleteModalVisible = ref(false)
const deleteLoading = ref(false)
const deleteSubmitting = ref(false)
const deleteConfirmText = ref('')
//: 弹窗打开时的目标卷快照：弹窗期间切换左侧选中项不影响本次删除对象
const deleteTarget = ref(null)

//: 该版本仅剩此卷：删除后版本变成 0 卷空版本（版本本身保留，文案单独提示）
const deleteIsLastVolume = computed(() => volumes.value.length === 1)

//: 该卷已有章节：后端 P10 护栏会拒绝删卷（要求先清空章节），前端直接禁用并引导走清空
const deleteBlockedByChapters = computed(() => targetChapterCount.value > 0)

async function openDeleteModal() {
  const vol = selectedVolume.value
  if (!vol) return
  deleteTarget.value = vol
  if (isVersionFinalized.value || vol.is_locked) {
    showError('版本或该卷已锁定，无法删除')
    return
  }
  deleteConfirmText.value = ''
  deleteModalVisible.value = true
  deleteLoading.value = true
  await loadTargetChapterStats(vol)
  deleteLoading.value = false
}

/** 从删除弹窗切到清空弹窗：推荐路径，保留章节与卷级设定 */
function switchToClearFromDelete() {
  deleteModalVisible.value = false
  openClearModal()
}

async function confirmDeleteVolume() {
  const vol = deleteTarget.value
  if (!vol) return
  if (deleteConfirmText.value.trim() !== vol.title) return
  deleteSubmitting.value = true
  try {
    // 只删卷本身（卷版本保留，删光即为 0 卷空版本，见 ApiVolumeDeleteView）；
    // 版本级软删只由显式「删除版本」触发，保证「恢复版本」必然是完整卷数据
    await volumeApi.deleteVolume(projectId.value, vol.id)
    showSuccess('删除成功')
    deleteModalVisible.value = false
    selectedVolumeNumber.value = null
    // 版本列表的 volume_count 会变，需一并刷新
    await loadVolumeVersionList()
    await doLoadVersion(currentVersionId.value)
  } catch {
    // 统一提示
  } finally {
    deleteSubmitting.value = false
  }
}

// ---- 编辑弹窗内的「清空大纲 / 删除」：先关弹窗再打开对应确认弹窗 ----

/** 编辑弹窗内点「清空大纲」：关闭编辑弹窗后打开清空确认弹窗 */
function openClearModalFromEdit() {
  editModalVisible.value = false
  openClearModal()
}

/** 编辑弹窗内点「删除」：关闭编辑弹窗后打开删除确认弹窗 */
function deleteVolumeFromEdit() {
  editModalVisible.value = false
  openDeleteModal()
}

// ---- 已删除版本覆盖层：恢复 / 预览 / 删除（犹豫期） ----

/** 预览：切换为只读预览态，可看内容但不可改 */
function handlePreviewDeleted() {
  overlayPreview.value = true
}

/** 恢复：调 restore 接口，成功后刷新版本列表并重新加载当前版本（进入正常态） */
async function handleRestoreVersion() {
  if (!isDeletedVersion.value || !currentVersionId.value) return
  showConfirmModal({
    title: '恢复版本',
    message: `确定恢复卷 v${currentVersionId.value} 吗？将级联恢复到顶，并恢复其下所有下游数据。`,
    confirmText: '恢复',
    variant: 'accent',
    onConfirm: async (close) => {
      close()
      try {
        await volumeApi.restoreVersion(projectId.value, currentVersionId.value)
        showSuccess('版本已恢复')
        overlayPreview.value = false
        await loadVolumeVersionList()
        await doLoadVersion(currentVersionId.value)
      } catch {
        // request.js 已统一提示
      }
    },
  })
}

/**
 * 版本被移除（软删 / 彻底删除）后：刷新共享列表，按 composable 的 reconcile 结果
 * 切换到存活的卷版本；无存活版本则清空工作区落「空白态」（全局选中值已置空）。
 */
async function switchAfterVersionRemoved() {
  await loadVolumeVersionList()
  const next = volumeVersions.value.find(
    (v) => Number(v.id) === Number(globalVolumeVersionId.value),
  )
  if (next) {
    await doLoadVersion(next.version)
    return
  }
  currentVersionId.value = null
  volumes.value = []
  isVersionFinalized.value = false
  selectedVolumeNumber.value = null
  clearMessages()
}

/** 下拉框内「删除当前版本」：软删进回收站（保留大纲与下游数据），7 天内可恢复 */
async function handleDeleteVersion() {
  const versionNumber = currentVersionId.value
  if (!versionNumber) return
  if (generating.value || isStreaming.value) {
    showWarning('正在生成内容，请等待完成后再删除版本')
    return
  }
  const volumeCount = volumes.value.length
  showConfirmModal({
    title: '删除版本',
    message:
      `确定删除卷 v${versionNumber} 吗？该版本共 ${volumeCount} 卷，` +
      '其下全部章节 / 角色 / 时间线 / 图谱数据将一并移入回收站，7 天内可恢复。',
    danger: true,
    confirmText: '删除',
    onConfirm: async (close) => {
      close()
      try {
        await volumeApi.deleteVersion(projectId.value, versionNumber)
        showSuccess('版本已删除')
        overlayPreview.value = false
        await switchAfterVersionRemoved()
      } catch {
        // request.js 已统一提示（含「锁定版本需先解锁」的后端错误透传）
      }
    },
  })
}

/** 已删除版本覆盖层的「删除」：满 7 天后才可彻底删除（物理删除），点击打开强确认弹窗 */
function handleDeleteDeleted() {
  if (!isDeletedVersion.value || !currentVersionId.value) return
  if (!deleteAllowed.value) {
    showWarning(`犹豫期剩余 ${graceDays.value} 天，暂不可删`)
    return
  }
  purgeTargetVersion.value = currentVersionId.value
  purgeConfirmText.value = ''
  purgeModalVisible.value = true
}

/** 彻底删除版本：物理删除不可恢复，需精确输入「卷 vN」才能提交 */
async function confirmPurgeVersion() {
  const versionNumber = purgeTargetVersion.value
  if (!versionNumber) return
  if (purgeConfirmText.value.trim() !== `卷 v${versionNumber}`) return
  purgeSubmitting.value = true
  try {
    await volumeApi.purgeVersion(projectId.value, versionNumber)
    showSuccess('版本已彻底删除')
    purgeModalVisible.value = false
    overlayPreview.value = false
    await switchAfterVersionRemoved()
  } catch {
    // request.js 已统一提示
  } finally {
    purgeSubmitting.value = false
  }
}

// ---- AI 聊天（流式，JSON 补丁模式） ----

/** 从文本中提取最后 N 行 */
function getLastNLines(text, n) {
  const lines = text.split('\n')
  return lines.slice(-n).join('\n')
}

async function handleSend(message) {
  if (isStreaming.value) return
  if (!currentVersionId.value) {
    showWarning('请先生成或选择一个卷版本')
    return
  }
  if (isVersionFinalized.value) {
    showWarning('该版本已锁定，无法修改')
    return
  }
  if (!selectedVolume.value) {
    showWarning('请先选择需要调整的卷')
    return
  }
  if (selectedVolume.value.is_locked) {
    showWarning('该卷已锁定，无法修改')
    return
  }
  const text = (message || '').trim()
  if (!text) return

  const history = messages.value.map((m) => ({ role: m.role, content: m.content })).slice(0, -1)

  const userMsg = { id: Date.now(), role: 'user', content: text }
  const aiMsg = { id: Date.now() + 1, role: 'assistant', content: '' }
  messages.value.push(userMsg)
  messages.value.push(aiMsg)

  isStreaming.value = true
  streamingPreviewText.value = ''
  const targetNumber = selectedVolume.value.volume_number
  // 变更前的 plan 快照（按卷号），供结果弹窗做字段路径 diff
  const beforePlans = Object.fromEntries(
    volumes.value.map((v) => [v.volume_number, v.plan || null]),
  )
  let rawBuffer = ''
  let completeEvt = null
  let hasError = false

  try {
    await sseController.stream(
      volumeApi.chatStreamUrl(projectId.value, currentVersionId.value),
      {
        body: {
          message: text,
          context_messages: history,
          current_volume_number: targetNumber,
        },
        onEvent: (evt) => {
          if (evt.type === 'complete') {
            completeEvt = evt
          } else if (evt.type === 'error') {
            hasError = true
            showError(evt.message || 'AI 处理失败')
          }
        },
      },
      (chunk) => {
        rawBuffer += chunk
        // 实时更新预览：显示最后 3 行
        streamingPreviewText.value = getLastNLines(rawBuffer, 3)
      },
    )

    // 解析 complete 事件中的回复（后端已扁平返回 reply，D18）
    if (completeEvt) {
      aiMsg.content = completeEvt.reply || '调整完成'

      // 用后端返回的最新卷数据刷新
      if (completeEvt.volumes) {
        volumes.value = completeEvt.volumes
        const stillExists = volumes.value.some((v) => v.volume_number === targetNumber)
        selectedVolumeNumber.value = stillExists
          ? targetNumber
          : volumes.value[0]?.volume_number ?? null
      }

      // 获取更新后的卷内容，打开结果弹窗（plan 为唯一真源，对照变更前的 plan 做字段级 diff）
      const updatedVol = volumes.value.find((v) => v.volume_number === targetNumber)
      const targetVolume = completeEvt.target_volume || null
      chatResultData.value = {
        reply: aiMsg.content,
        volumeNumber: targetNumber,
        volumeTitle: updatedVol?.title || selectedVolume.value?.title || '',
        content: updatedVol?.content || '',
        plan: updatedVol?.plan || null,
        baselinePlan: beforePlans[targetNumber] || null,
        targetVolume,
        targetBaselinePlan: targetVolume
          ? beforePlans[targetVolume.volume_number] || null
          : null,
      }
      chatResultModalVisible.value = true
    }

    // 反馈必须与后端落地结果一致：patch 全部未命中（目标卷不存在 / 已锁定 / 字段路径不匹配）
    // 时不能报「调整完成」；已出错的场景由 onEvent 的错误提示负责
    if (hasError) {
      // 错误提示已在 onEvent 中给出，此处不再叠加成功提示
    } else if (completeEvt && (completeEvt.edits_total || 0) > 0 && !(completeEvt.edits_applied || 0)) {
      showWarning('AI 未匹配到可修改的内容，本卷未发生变更')
    } else if (completeEvt) {
      showSuccess('调整完成')
    }
  } catch (err) {
    if (err.message !== '请求已取消或超时') {
      // error 事件的提示已在 onEvent 中给出，避免同一失败弹两次
      if (!hasError) showError('处理失败，请重试')
      if (!aiMsg.content) {
        messages.value = messages.value.filter((m) => m.id !== aiMsg.id)
      }
    }
  } finally {
    isStreaming.value = false
    streamingPreviewText.value = ''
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

onMounted(() => {
  setPageHeader('卷管理', '依据大纲 AI 生成与调整卷结构')
  loadAll()
})

onBeforeUnmount(() => {
  sseController.abort()
})
</script>

<style lang="scss">
// 覆盖父级布局（unscoped），锁定卷页面为视口高度，内部滚动
.project-layout:has(.volume-view) {
  height: 100vh;
  overflow: hidden;
}

.project-layout:has(.volume-view) .project-topbar {
  position: relative;
  flex-shrink: 0;
}

.project-layout:has(.volume-view) .page-body {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
</style>

<style lang="scss" scoped>
.volume-view {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.volume-workspace {
  flex: 1;
  display: flex;
  gap: 12px;
  min-height: 0;
  position: relative; // 生成中原始流预览（StreamPreview 局部变体）的定位祖先
}

// ---- 已删除版本覆盖层（模糊背景 + 恢复 / 预览 / 删除） ----
.deleted-version-overlay {
  position: absolute;
  inset: 0;
  z-index: 30; // 置于 StreamPreview 之上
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

// 左：卷列表
.volume-list {
  width: 280px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.list-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--glass-border);

  .el-button--text {
    color: var(--primary);
    font-weight: 500;

    &:hover {
      color: var(--primary-dark);
    }
  }
}

.list-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}

.list-body {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
}

// 卷列表空状态：左栏仅 280px，收窄内边距给两个入口留出整宽空间
.volume-list-empty {
  padding: 32px 16px;

  :deep(.empty-icon) {
    font-size: 40px;
    margin-bottom: 12px;
  }

  :deep(.empty-text) {
    font-size: 13px;
    line-height: 1.7;
    margin-bottom: 20px;
  }
}

// 卷列表空状态：生成 / 复制两个入口（纵向整宽排布，避免窄栏内换行错乱）
.empty-vol-actions {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
}

// 空状态内的整宽按钮：与列表项同宽，视觉上更整齐
.empty-vol-btn {
  width: 100%;
  margin-left: 0;
}

// 「或」分隔线：弱化次级入口的存在感
.empty-vol-divider {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-muted);

  &::before,
  &::after {
    content: '';
    flex: 1;
    height: 1px;
    background: var(--glass-border);
  }
}

// 次入口：下拉与按钮上下堆叠，占满整宽
.copy-source {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.copy-source-select {
  width: 100%;
}

.volume-item {
  padding: 10px 12px;
  border-radius: var(--radius-md);
  cursor: pointer;
  transition: all var(--transition-fast);
  margin-bottom: 6px;

  &:hover {
    background: var(--overlay-weak);
  }

  &.active {
    background: rgba(129, 140, 248, 0.1);
    border: 1px solid rgba(129, 140, 248, 0.2);
  }

  &.locked {
    opacity: 0.75;
  }

  &.failed {
    border: 1px solid rgba(248, 113, 113, 0.3);
  }
}

.volume-item-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.volume-item-number {
  width: 22px;
  height: 22px;
  border-radius: 6px;
  background: rgba(129, 140, 248, 0.15);
  color: var(--primary);
  font-size: 12px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.volume-item-title {
  flex: 1;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.lock-icon {
  color: var(--text-muted);
  font-size: 13px;
}

.volume-item-meta {
  font-size: 11px;
  color: var(--text-muted);
  padding-left: 30px;
}

// 中：详情
.volume-detail {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.detail-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--glass-border);
  flex-wrap: wrap;
}

.detail-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.detail-number {
  width: 26px;
  height: 26px;
  border-radius: 8px;
  background: rgba(129, 140, 248, 0.15);
  color: var(--primary);
  font-size: 13px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
}

.detail-name {
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
}

.detail-actions {
  display: flex;
  gap: 8px;

  .el-button {
    font-size: 12px;

    &.el-button--danger.is-plain {
      color: var(--el-color-danger);
      border-color: rgba(248, 113, 113, 0.3);

      &:hover {
        background: rgba(248, 113, 113, 0.1);
        border-color: rgba(248, 113, 113, 0.5);
      }
    }
  }
}

.detail-body {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
}

.detail-empty {
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  color: var(--text-muted);
  font-size: 14px;
}

// 右：聊天
.volume-chat {
  width: 360px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;

  :deep(.chat-panel) {
    flex: 1;
    min-height: 0;
    height: auto;
  }
}

// 流式预览
.streaming-preview {
  flex-shrink: 0;
  margin: 0 8px 8px;
  padding: 8px 12px;
  border-radius: var(--radius-md);
  background: rgba(139, 92, 246, 0.08);
  border: 1px solid rgba(139, 92, 246, 0.2);
}

.streaming-preview-header {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 6px;

  .el-icon {
    color: var(--primary);
    font-size: 14px;
  }
}

.streaming-preview-text {
  font-family: 'SF Mono', 'Fira Code', monospace;
  font-size: 11px;
  line-height: 1.5;
  color: var(--text-secondary);
  margin: 0;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 60px;
  overflow: hidden;
}

// fade 过渡
.fade-enter-active,
.fade-leave-active {
  transition: opacity var(--transition-fast);
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

// 聊天结果弹窗
.chat-result-container {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.result-section-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
  margin-bottom: 8px;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.chat-result-reply,
.chat-result-content,
.chat-result-target {
  padding: 12px;
  border-radius: var(--radius-md);
  background: var(--overlay-subtle);
  border: 1px solid var(--line-faint);
}

.chat-slide-enter-active,
.chat-slide-leave-active {
  transition: all var(--transition-fast);
}

.chat-slide-enter-from,
.chat-slide-leave-to {
  opacity: 0;
  transform: translateX(24px);
}

// 编辑弹窗
.edit-modal-container {
  position: relative; // StreamPreview 以本容器为定位基准（absolute）
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--scrollbar-thumb) transparent;

}

.edit-form {
  display: flex;
  flex-direction: column;
  gap: 0;
  flex: 1;
  min-height: 0;
}

.form-section {
  padding: 10px 0;

  & + .form-section {
    border-top: 1px solid var(--line-faint);
  }

  > label {
    display: block;
    font-size: 12px;
    color: var(--text-secondary);
    font-weight: 500;
    margin-bottom: 8px;
  }

  // 卷级设定 / 幕设定区块：面板底色与上方基础字段区分
  > .edit-content-head {
    label {
      font-size: 13px;
      font-weight: 600;
      color: var(--text-secondary);
    }
  }
}

.form-section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 14px;

  .title-bar {
    width: 3px;
    height: 14px;
    border-radius: 2px;
    background: linear-gradient(180deg, var(--primary), #a78bfa);
    box-shadow: 0 0 8px rgba(129, 140, 248, 0.3);
  }
}

.edit-row {
  display: flex;
  gap: 16px;
  margin-bottom: 14px;

  .edit-field {
    flex: 1;
  }
}

.edit-field {
  display: flex;
  flex-direction: column;
  gap: 6px;

  label {
    font-size: 12px;
    color: var(--text-secondary);
    font-weight: 500;
  }
}

.edit-content-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

// 「卷大纲快照」标题行：左侧标签、右侧复制按钮
.edit-content-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  flex-shrink: 0;

  label {
    font-size: 12px;
    color: var(--text-secondary);
    font-weight: 500;
  }
}

.edit-content-hint {
  font-size: 12px;
  color: var(--text-muted);
}

// 卷级标量：两列网格（核心目标 / 主要冲突 / 角色弧光 / 卷末状态）
.edit-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.edit-field--stack {
  margin-top: 14px;
}

// 卷级转折：一行输入 + 删除按钮
.edit-list-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

// 幕卡片：只读章节范围 + 幕标题 / 幕概要
.act-card {
  padding: 10px 12px;
  margin-bottom: 10px;
  border: 1px solid var(--line-faint);
  border-radius: 6px;
  background: var(--overlay-subtle);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.act-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;

  .act-range {
    font-size: 12px;
    font-weight: 600;
    color: var(--primary);
  }

  .act-hint {
    font-size: 12px;
    color: var(--text-muted);
  }
}

// 清空卷大纲弹窗
.clear-modal {
  display: flex;
  flex-direction: column;
  gap: 12px;
  // 内容由警示块 + 章节区自行撑开，不再用 min-height 撑高（无章节时会留大片空白）
  min-height: 0;

  // 警示块：底色 + 左侧色条 + 图标，让单行警示有视觉落点
  .clear-alert {
    display: flex;
    gap: 10px;
    padding: 10px 12px;
    border-radius: var(--radius-sm);
    background: rgba(248, 113, 113, 0.08);
    border: 1px solid rgba(248, 113, 113, 0.22);
    border-left: 3px solid var(--danger, #f87171);
  }

  // 删除卷：比清空更重，警示块底色加深、色条加粗
  .clear-alert--danger {
    background: rgba(248, 113, 113, 0.16);
    border-color: rgba(248, 113, 113, 0.38);
    border-left-width: 4px;
  }

  .clear-alert-icon {
    flex-shrink: 0;
    margin-top: 2px;
    font-size: 15px;
    color: var(--danger, #f87171);
  }

  .clear-warning {
    font-size: 13px;
    line-height: 1.7;
    color: var(--text-secondary);

    .clear-warning-keep {
      color: var(--text-primary);
    }

    strong {
      color: var(--danger, #f87171);
    }
  }

  // 无章节说明：轻量信息行，替代原先的空块
  // 底色 / 描边用主题叠层 token（`--overlay-*` / `--line`），亮色模式自动反转
  .clear-empty {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 10px 12px;
    border-radius: var(--radius-sm);
    background: var(--overlay-subtle);
    border: 1px solid var(--line);
    font-size: 13px;
    color: var(--text-muted);

    .el-icon {
      font-size: 15px;
      color: var(--primary, #818cf8);
    }
  }

  .clear-subtitle {
    font-size: 13px;
    color: var(--text-secondary);
  }

  .clear-choices {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;

    :deep(.el-radio) {
      height: auto;
      margin-right: 0;
      align-items: flex-start;

      .el-radio__label {
        white-space: normal;
        line-height: 1.6;
      }
    }
  }

  .clear-choice-hint {
    display: block;
    font-size: 12px;
    color: var(--text-muted);
  }

  .clear-choice-hint--danger {
    color: var(--danger, #f87171);
  }

  .clear-confirm-field {
    margin-top: 4px;
  }

  // 删除卷：影响范围标红，与「不可撤销」的警示口径一致
  .delete-impact {
    color: var(--danger, #f87171);
    font-weight: 600;
  }

  // 推荐路径：低饱和提示块 + 一个直达按钮，视觉上明确「这是更轻的选择」
  .delete-suggest {
    display: flex;
    gap: 10px;
    padding: 10px 12px;
    border-radius: var(--radius-sm);
    background: var(--overlay-subtle);
    border: 1px solid var(--line);

    .delete-suggest-icon {
      flex-shrink: 0;
      margin-top: 2px;
      font-size: 15px;
      color: var(--primary, #818cf8);
    }

    .delete-suggest-body {
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 8px;

      p {
        font-size: 13px;
        line-height: 1.7;
        color: var(--text-secondary);
      }

      strong {
        color: var(--text-primary);
      }
    }
  }
}

// 底部按钮
.modal-footer-content {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}

.footer-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

// 危险操作（清空 / 删除）与常规操作之间的竖向分隔
.footer-divider {
  width: 1px;
  height: 20px;
  margin: 0 2px;
  background: var(--line);
}

@media (max-width: 1200px) {
  .volume-chat {
    width: 300px;
  }
}

@media (max-width: 768px) {
  .volume-workspace {
    flex-direction: column;
    padding: 8px;
    gap: 8px;
  }
  .volume-list {
    width: 100%;
    max-height: 240px;
  }
  .volume-chat {
    width: 100%;
    max-height: 420px;
  }
}

// 校验评分结果弹窗
.evaluate-result {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.evaluate-score {
  display: flex;
  align-items: baseline;
  gap: 6px;
  padding: 12px 16px;
  border-radius: var(--radius-md);
  background: rgba(129, 140, 248, 0.1);
  border: 1px solid rgba(129, 140, 248, 0.25);
}

.evaluate-score .score-value {
  font-size: 32px;
  font-weight: 700;
  color: var(--primary);
  line-height: 1;
}

.evaluate-score .score-label {
  font-size: 13px;
  color: var(--text-muted);
}

.evaluate-dimensions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.dimension-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  border-radius: var(--radius-sm);
  background: var(--overlay-subtle);
  border: 1px solid var(--line-faint);
  font-size: 13px;
}

.dimension-name {
  color: var(--text-secondary);
}

.dimension-value {
  font-weight: 600;
  color: var(--text-primary);
}

.evaluate-section {
  padding: 12px;
  border-radius: var(--radius-md);
  background: var(--overlay-subtle);
  border: 1px solid var(--line-faint);
}

.evaluate-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.8;
}

.evaluate-list.error-list {
  color: #f87171;
}
</style>
