<template>
  <div
    class="project-card book-card"
    :class="{ 'book-card--deleted': deleted }"
    @click="$emit('click')"
  >
    <!-- 书页边缘 -->
    <div class="book-pages" />
    <!-- 书脊 -->
    <div class="book-spine" />
    <!-- 封面内容 -->
    <div class="book-content">
      <!-- 封面顶部装饰 -->
      <div class="book-cover-top" />
      <div class="project-card-header">
        <h3 class="project-card-title text-ellipsis">
          {{ project.title }}
        </h3>
        <el-dropdown trigger="click">
          <el-button
            size="small"
            text
            class="menu-btn"
            @click.stop
          >
            <el-icon><MoreFilled /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <template v-if="deleted">
                <el-dropdown-item @click.stop="$emit('restore', project)">
                  <el-icon><RefreshLeft /></el-icon>恢复
                </el-dropdown-item>
                <el-dropdown-item
                  divided
                  :title="graceDays > 0 ? `犹豫期还剩 ${graceDays} 天，暂不可彻底删除` : ''"
                  @click.stop="$emit('purge', project, graceDays)"
                >
                  <el-icon><Delete /></el-icon>彻底删除
                </el-dropdown-item>
              </template>
              <template v-else>
                <el-dropdown-item @click.stop="$emit('edit', project)">
                  <el-icon><Edit /></el-icon>编辑
                </el-dropdown-item>
                <el-dropdown-item
                  divided
                  @click.stop="$emit('delete', project)"
                >
                  <el-icon><Delete /></el-icon>删除
                </el-dropdown-item>
              </template>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
      <p
        v-if="project.description"
        class="project-card-desc"
      >
        {{ project.description }}
      </p>
      <!-- 底部：左侧删除时间（正常态为更新时间），右侧犹豫期状态 -->
      <div class="project-card-footer">
        <span class="project-card-date">
          {{ footerDateText }}
        </span>
        <span
          v-if="deleted"
          class="project-card-grace"
          :class="{ 'project-card-grace--expired': graceDays === 0 }"
        >
          {{ graceText }}
        </span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { MoreFilled, Edit, Delete, RefreshLeft } from '@element-plus/icons-vue'
import { formatDate } from '@/utils/format'

const DELETION_GRACE_DAYS = 7 // 犹豫期（天）

const props = defineProps({
  project: { type: Object, required: true },
  deleted: { type: Boolean, default: false },
})

defineEmits(['click', 'edit', 'delete', 'restore', 'purge'])

/** 剩余犹豫期天数（已逾期返回 0 表示可彻底删除）
 *  deleted_at 缺失时按「刚删除」保守处理，与后端 (deleted_at or now) 口径保持一致，
 *  避免出现「前端显示可删除、后端却拒绝」的矛盾。
 */
const graceDays = computed(() => {
  const deletedAt = props.project?.deleted_at
  if (!deletedAt) return DELETION_GRACE_DAYS
  const ts = new Date(deletedAt).getTime()
  if (Number.isNaN(ts)) return DELETION_GRACE_DAYS
  const elapsedDays = (Date.now() - ts) / 86400000
  return Math.max(0, Math.ceil(DELETION_GRACE_DAYS - elapsedDays))
})

/** 底部左侧文案：回收站显示删除日期，正常态显示更新时间 */
const footerDateText = computed(() => {
  if (props.deleted) {
    return formatDate(props.project?.deleted_at || props.project?.updated_at, 'date')
  }
  return formatDate(props.project?.updated_at || props.project?.created_at, 'date')
})

/** 底部右侧文案：犹豫期未满显示剩余天数，已满提示可彻底删除 */
const graceText = computed(() =>
  graceDays.value > 0 ? `犹豫期剩余 ${graceDays.value} 天` : '可彻底删除',
)
</script>

<style lang="scss" scoped>
.book-card {
  position: relative;
  /* 书籍配色走 Token：暗色基线见 variables.scss，亮色覆盖见 theme-light.scss */
  background: linear-gradient(135deg, 
    var(--book-bg-1) 0%, 
    var(--book-bg-2) 40%,
    var(--book-bg-3) 100%
  );
  border-radius: 4px 12px 12px 4px;
  border: 1px solid var(--book-border);
  box-shadow: 
    4px 4px 12px var(--book-shadow),
    -1px 0 3px var(--book-shadow-soft),
    inset 0 0 20px var(--book-inset);
  overflow: hidden;
  transition: all 0.4s cubic-bezier(0.25, 0.46, 0.45, 0.94);
  cursor: pointer;
  height: 280px;
  width: 180px;
  display: flex;
  flex-direction: column;
  transform-origin: left center;
  
  &:hover {
    transform: perspective(800px) rotateY(-8deg) translateX(-5px);
    box-shadow: 
      12px 8px 24px var(--book-shadow),
      4px 4px 8px var(--book-shadow-soft),
      inset 0 0 30px rgba(129, 140, 248, 0.1);
    border-color: rgba(129, 140, 248, 0.4);
    
    .book-spine {
      width: 12px;
      background: linear-gradient(180deg, 
        rgba(129, 140, 248, 0.9) 0%, 
        rgba(99, 102, 241, 0.95) 50%, 
        rgba(55, 48, 163, 0.9) 100%
      );
    }
    
    .book-pages {
      width: 6px;
      opacity: 0.9;
    }
  }
}

.book-pages {
  position: absolute;
  right: 0;
  top: 8px;
  bottom: 8px;
  width: 4px;
  background: linear-gradient(180deg, 
    rgba(200, 190, 170, 0.4) 0%,
    rgba(180, 170, 150, 0.5) 50%,
    rgba(160, 150, 130, 0.4) 100%
  );
  border-radius: 0 2px 2px 0;
  transition: all 0.4s ease;
  opacity: 0.7;
}

.book-spine {
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 8px;
  background: linear-gradient(180deg, 
    rgba(99, 102, 241, 0.7) 0%, 
    rgba(79, 70, 229, 0.8) 30%, 
    rgba(67, 56, 202, 0.85) 60%,
    rgba(55, 48, 163, 0.8) 100%
  );
  border-radius: 6px 0 0 6px;
  transition: all 0.4s ease;
  box-shadow: 
    inset -1px 0 2px var(--book-shadow-soft),
    1px 0 3px var(--book-inset);
}

.book-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  margin-left: 8px;
  position: relative;
  overflow: hidden;
}

.book-cover-top {
  height: 4px;
  background: linear-gradient(90deg, 
    rgba(129, 140, 248, 0.3) 0%,
    rgba(99, 102, 241, 0.4) 20%,
    rgba(129, 140, 248, 0.5) 50%,
    rgba(99, 102, 241, 0.4) 80%,
    rgba(129, 140, 248, 0.3) 100%
  );
}

.project-card-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  padding: 1rem 1rem 0.75rem 1.25rem;
  background: linear-gradient(180deg, rgba(99, 102, 241, 0.08) 0%, transparent 100%);
  border-bottom: 1px solid var(--book-divider);
}

.menu-btn {
  color: var(--book-menu) !important;
  padding: 4px !important;
  &:hover {
    color: var(--text-primary) !important;
    background: var(--glass-bg-2) !important;
  }
}

.project-card-title {
  font-size: 1.1rem;
  font-weight: 700;
  color: var(--book-title);
  margin: 0;
  flex: 1;
  min-width: 0;
  text-shadow: 0 1px 2px var(--book-title-shadow);
}

.project-card-desc {
  font-size: 0.85rem;
  color: var(--book-desc);
  margin: 0;
  line-height: 1.5;
  padding: 0.75rem 1rem 0.5rem 1.25rem;
  flex: 1;
  display: -webkit-box;
  line-clamp: 4;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
  text-overflow: ellipsis;
}

.project-card-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.6rem 1rem 0.6rem 1.25rem;
  border-top: 1px solid var(--book-divider);
  margin-top: auto;
  background: linear-gradient(0deg, var(--book-footer-bg) 0%, transparent 100%);
}

.project-card-date {
  font-size: 0.75rem;
  color: var(--book-date);
  font-weight: 500;
}

/* ==================== 回收站（已删除）态 ==================== */
.book-card--deleted {
  filter: grayscale(0.75);
  opacity: 0.68;

  &:hover {
    transform: none;
    border-color: var(--book-border);
    box-shadow:
      4px 4px 12px var(--book-shadow),
      -1px 0 3px var(--book-shadow-soft),
      inset 0 0 20px var(--book-inset);
  }
}

/* 回收站卡片不再显示「已删除」角标（卡片已在回收站分区内，标识冗余） */
.project-card-grace {
  font-size: 0.75rem;
  color: #f87171;
  font-weight: 500;
  flex-shrink: 0;
}

/* 犹豫期已满：转为可彻底删除的正向提示 */
.project-card-grace--expired {
  color: #34d399;
}
</style>
