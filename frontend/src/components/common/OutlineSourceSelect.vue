<template>
  <el-select
    :model-value="internalValue"
    size="small"
    style="width: 180px"
    placeholder="选择大纲版本"
    :clearable="clearable"
    :disabled="loading || disabled"
    :title="selectTitle"
    :no-data-text="emptyText"
    @change="handleChange"
    @clear="handleChange(null)"
    @visible-change="loadIfNeeded"
  >
    <el-option
      v-for="v in lockedOptions"
      :key="v.id"
      :label="optionLabel(v)"
      :value="v.id"
    />
  </el-select>
</template>

<script setup>
import { ref, computed, watch, onMounted } from 'vue'
import { outlineApi } from '@/api/outline'

/**
 * 下游来源大纲选择器（R8）
 *
 * 只列出「已锁定」的大纲版本，供下游页面（章节/时间线/角色等）在头部
 * 选择来源大纲。选择结果通过 v-model 回传，父组件调用各自 AI 接口时以
 * `outline_version_id` 携带；持久化由父组件调用 `useProjectStore` 的
 * `getOutlineSource` / `setOutlineSource` 完成。
 *
 * 默认值口径（R8）：优先沿用传入的 modelValue；若其已失效（被解锁/删除）
 * 或为空，则自动回退到「最新锁定版本」并 emit 出去。
 *
 * Props:
 *  - modelValue   选中的大纲版本 id
 *  - projectId    当前项目 id
 *  - clearable    是否允许清空（清空 = 交给后端取最新锁定）
 *  - disabled     外部禁用
 *  - disabledHint 禁用 / 无锁定版本时的 title 提示
 */
const props = defineProps({
  modelValue: { type: [Number, String, null], default: null },
  projectId: { type: [Number, String], required: true },
  clearable: { type: Boolean, default: true },
  disabled: { type: Boolean, default: false },
  disabledHint: { type: String, default: '' },
})

const emit = defineEmits(['update:modelValue'])

const allVersions = ref([])
const loading = ref(false)
const loaded = ref(false)
/** 内部受控值（避免 el-select 乐观更新与外部回退冲突） */
const internalValue = ref(props.modelValue ?? null)

const lockedOptions = computed(() => allVersions.value.filter((v) => v.is_locked))
/** 无锁定版本时下拉列表内的提示（此时下拉框仍可展开，便于用户看到原因） */
const emptyText = computed(() => '暂无锁定的大纲')
const selectTitle = computed(() => {
  if (props.disabled && props.disabledHint) return props.disabledHint
  if (!loading.value && loaded.value && lockedOptions.value.length === 0) {
    return '暂无已锁定的大纲版本，请先到大纲页面锁定大纲'
  }
  return '选择下游来源大纲（仅列出已锁定版本）'
})

function optionLabel(v) {
  const wv = v.worldview_version ? `世界观 v${v.worldview_version}` : '未绑定'
  return `大纲 v${v.version_number}（${wv}）`
}

async function load() {
  if (loaded.value || loading.value || !props.projectId) return
  loading.value = true
  try {
    const res = await outlineApi.getVersions(props.projectId)
    allVersions.value = (res || {}).versions || []
    loaded.value = true
    syncSelection()
  } catch {
    // request.js 已统一提示后端错误
  } finally {
    loading.value = false
  }
}

/** 校正选中项：失效则回退最新锁定版本 */
function syncSelection() {
  const ids = lockedOptions.value.map((v) => v.id)
  if (internalValue.value && ids.includes(internalValue.value)) return
  const fallback = ids.length ? ids[0] : null
  internalValue.value = fallback
  emit('update:modelValue', fallback)
}

function loadIfNeeded(visible) {
  if (visible) load()
}

function handleChange(val) {
  internalValue.value = val ?? null
  emit('update:modelValue', internalValue.value)
}

// 外部（父组件 / 项目切换）更新时同步，避免双向绑定失联
watch(
  () => props.modelValue,
  (val) => {
    if (val !== internalValue.value) internalValue.value = val ?? null
  },
)

watch(
  () => props.projectId,
  () => {
    loaded.value = false
    allVersions.value = []
    internalValue.value = null
    load()
  },
)

onMounted(load)
</script>
