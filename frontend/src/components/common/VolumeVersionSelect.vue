<template>
  <el-select
    ref="selectRef"
    :model-value="modelValue"
    size="small"
    class="header-version-select"
    :style="{ width: width }"
    placeholder="选择卷版本"
    :disabled="loading || disabled"
    :title="selectTitle"
    :no-data-text="'暂无卷版本'"
    @change="handleChange"
    @visible-change="onVisibleChange"
  >
    <el-option
      v-for="opt in options"
      :key="opt.value"
      :label="opt.label"
      :value="opt.value"
    >
      <span class="header-version-option">
        <span class="header-version-option__label">
          {{ opt.label }}
          <el-tag
            v-if="opt.deleted"
            size="small"
            type="danger"
            effect="dark"
            class="header-version-option__tag"
          >
            已删除
          </el-tag>
        </span>
        <span v-if="!opt.deleted && opt.hint" class="header-version-option__hint">{{ opt.hint }}</span>
      </span>
    </el-option>
    <!-- 下拉框内操作区：新建空白卷版本；需宿主页面提供大纲上下文（本组件不感知大纲） -->
    <template v-if="creatable || deletable" #footer>
      <div
        v-if="creatable"
        class="header-version-create"
        @click.stop="handleCreate"
      >
        <el-icon><Plus /></el-icon>
        <span>新增版本</span>
      </div>
      <!-- 删除当前版本：软删进回收站（保留大纲），由宿主决定可见性 -->
      <div
        v-if="deletable"
        class="header-version-delete"
        @click.stop="handleDelete"
      >
        <el-icon><Delete /></el-icon>
        <span>删除当前版本</span>
      </div>
    </template>
  </el-select>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Delete, Plus } from '@element-plus/icons-vue'
import { UNBOUND_VERSION_ID, useVolumeVersions } from '@/composables/useVolumeVersions'

/**
 * 卷版本选择器（全局上下文）
 *
 * 卷版本是下游数据（角色 / 时间线 / 轨迹 / 图谱）的唯一版本锚点，见
 * `plan-volume-version-tree.md` §10。选择结果写入 `projectStore` 的全局
 * 卷版本上下文（按书籍维度持久化），因此本组件无需 v-model，各页面直接
 * 通过 `useVolumeVersions` 读取同一个值。
 *
 * Props:
 *  - projectId    当前书籍 id
 *  - width        下拉框宽度（默认 200px）
 *  - disabled     外部禁用
 *  - disabledHint 禁用时的 title 提示
 *  - showUnbound  项目尚无卷版本时，是否展示「未绑定（历史）」伪分组（默认展示）
 *  - outlineId    只展示该大纲下的卷版本（卷页按「大纲版本」上层导航过滤）；
 *                 不传则展示项目全部卷版本（角色 / 时间线 / 图谱页的全局选择器）
 *  - creatable    是否在下拉框底部展示「新增版本」（新建空白卷版本）。
 *                 只有能提供大纲上下文的宿主（卷页）应置为 true
 *  - deletable    是否在下拉框底部展示「删除当前版本」（软删进回收站，保留大纲）。
 *                 仅卷页在「当前选中版本未删除」时应置为 true
 *  - hideDeleted  是否隐藏已软删除的卷版本（默认 false，即列出全部并打「已删除」标签）。
 *                 章节页按卷操作、无回收站语义，已删版本选进来只会是空壳，故置为 true
 *
 * Emits:
 *  - change 选中项变化时抛出 `{ id, version }`（未绑定时 `id = 0, version = null`）
 *  - create 点击下拉框内「新增版本」时抛出（无参数，由宿主决定绑定哪个大纲版本）
 *  - delete 点击下拉框内「删除当前版本」时抛出（无参数，由宿主决定删哪个版本）
 */
const props = defineProps({
  projectId: { type: [Number, String], required: true },
  width: { type: String, default: '200px' },
  disabled: { type: Boolean, default: false },
  disabledHint: { type: String, default: '' },
  showUnbound: { type: Boolean, default: true },
  outlineId: { type: [Number, String], default: null },
  creatable: { type: Boolean, default: false },
  deletable: { type: Boolean, default: false },
  hideDeleted: { type: Boolean, default: false },
})

const emit = defineEmits(['change', 'create', 'delete'])

const selectRef = ref(null)

const { versions, loading, loaded, currentId, load } = useVolumeVersions(
  computed(() => props.projectId),
)

/** 按大纲 / 隐藏规则过滤后的卷版本列表；未传 `outlineId` 时为项目全部卷版本 */
const scopedVersions = computed(() => {
  let list = props.hideDeleted ? versions.value.filter((v) => !v.is_deleted) : versions.value
  if (props.outlineId) {
    list = list.filter((v) => Number(v.outline_id) === Number(props.outlineId))
  }
  return list
})

/** 「未绑定（历史）」伪分组：仅当项目尚无卷版本时出现（§10 第 6 项）；按大纲限定时不适用 */
const showUnboundOption = computed(
  () => !props.outlineId && props.showUnbound && loaded.value && versions.value.length === 0,
)

const options = computed(() => {
  if (showUnboundOption.value) {
    return [{ value: UNBOUND_VERSION_ID, label: '未绑定（历史）', hint: '存量数据' }]
  }
  return scopedVersions.value.map((v) => ({
    value: v.id,
    label: `卷 v${v.version}`,
    deleted: !!v.is_deleted,
    // 已按大纲限定时，逐项重复「大纲 vX」是噪音，直接省略；已删除版本不再叠加大纲提示
    hint: !v.is_deleted && props.outlineId ? '' : v.outline_version ? `大纲 v${v.outline_version}` : '未绑定大纲',
  }))
})

/** 选中值不在当前限定范围内时不回显，避免显示其它大纲的卷版本 */
const modelValue = computed(() => {
  if (!props.outlineId) return currentId.value
  const inScope = scopedVersions.value.some((v) => Number(v.id) === Number(currentId.value))
  return inScope ? currentId.value : null
})

const selectTitle = computed(() => {
  if (props.disabled && props.disabledHint) return props.disabledHint
  if (showUnboundOption.value) return '项目尚无卷版本，当前下游数据均为「未绑定（历史）」'
  if (props.outlineId) return '选择卷版本（仅列出当前大纲下的卷版本）'
  return '选择卷版本（下游角色 / 时间线 / 图谱按卷版本隔离）'
})

function handleChange(val) {
  // 选择结果写入全局上下文（store），各页面通过 useVolumeVersions 共享同一值
  currentId.value = val ?? null
  const hit = versions.value.find((v) => Number(v.id) === Number(val))
  emit('change', { id: val ?? null, version: hit ? hit.version : null })
}

function onVisibleChange(visible) {
  if (visible && !loaded.value) load()
}

/** 下拉框内「新增版本」：先收起弹层，再交给宿主去建空白版本 */
function handleCreate() {
  selectRef.value?.blur()
  emit('create')
}

/** 下拉框内「删除当前版本」：先收起弹层，再交给宿主走软删确认流程 */
function handleDelete() {
  selectRef.value?.blur()
  emit('delete')
}

onMounted(load)
</script>

<style lang="scss" scoped>
/* 选项内部布局改用全局类 `.header-version-option*`（见 styles/index.scss）；
   原因：el-option 内容渲染在 Teleport 到 body 的下拉弹层中，scoped 样式无法命中。 */
</style>
