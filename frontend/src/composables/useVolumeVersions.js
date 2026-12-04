/**
 * 卷版本上下文 composable —— 全局卷版本列表加载与选择
 *
 * 卷版本（VolumeVersion）是下游数据的唯一版本锚点：角色 / 时间线 / 轨迹 / 图谱
 * 均按卷版本隔离（见 plan-volume-version-tree.md）。本 composable 统一负责：
 * - 拉取当前书籍的卷版本列表（级联软删后仍返回，项含 `is_deleted` / `deleted_at`，用于回收站恢复）
 * - 与 projectStore 的全局选中值双向同步，选中值失效时回退最新版本
 * - 暴露「未绑定（历史）」状态：项目尚无卷版本时，下游数据全部未绑定
 *
 * 用法：`const { versions, currentId, currentVersion, unboundOnly, load } = useVolumeVersions(projectId)`
 * 其中 `projectId` 可以是 ref / computed，或返回 id 的函数。
 *
 * 注意：`versions` / `loading` 是**模块级共享**状态，多个实例（顶栏选择器 / 各页面）
 * 读到同一份列表，任一实例写入后其余实例立即同步；切换书籍时自动丢弃旧数据。
 */
import { ref, computed, watch } from 'vue'
import { volumeApi } from '@/api/volume'
import { useProjectStore } from '@/stores/project'

/**
 * 「未绑定（历史）」伪分组的取值：项目尚无卷版本时下游数据全部未绑定。
 * 取 0 而非 null，是为了让 el-select 能正常回显该选项；后端主键从 1 起，不会冲突。
 */
export const UNBOUND_VERSION_ID = 0

/**
 * 共享列表：顶栏选择器 / 卷页选择器 / 各下游页面会同时挂载多份 composable 实例。
 * 若各自持有一份列表，任一处「生成卷 / 另存 / 锁定 / 删除」后其余处仍是旧列表
 * （典型表现：卷页首次生成卷后，卷版本下拉框仍为「暂无卷版本」）。故列表与加载态
 * 提升到模块级共享：任一实例写入或 `load()`，所有实例同步可见。
 */
const versions = ref([])
const loading = ref(false)
/** 共享列表所属书籍 id（null = 尚未加载）；用于判定「本书已加载」与丢弃旧书数据 */
const loadedProjectId = ref(null)
/** 同一书籍的在途请求，供多实例复用，避免重复并发请求 */
let inflight = null

export function useVolumeVersions(projectIdRef) {
  const projectStore = useProjectStore()

  const projectId = computed(() =>
    typeof projectIdRef === 'function' ? projectIdRef() : projectIdRef?.value,
  )

  // 旧书的实例已卸载时不会触发下方 watch：这里在挂载期同步丢弃不属于本书的列表，
  // 避免新书首屏闪出上一本书的卷版本
  if (loadedProjectId.value !== null && Number(loadedProjectId.value) !== Number(projectId.value)) {
    versions.value = []
    loadedProjectId.value = null
  }

  /** 本书的卷版本列表是否已加载完成 */
  const loaded = computed(
    () => loadedProjectId.value !== null && Number(loadedProjectId.value) === Number(projectId.value),
  )

  /** 当前选中卷版本 id（全局上下文，跨页面共享；0 = 未绑定） */
  const currentId = computed({
    get: () => projectStore.getVolumeVersionId(projectId.value),
    set: (val) => projectStore.setVolumeVersionId(val, projectId.value),
  })

  /** 当前选中卷版本对象（未绑定时为 null） */
  const current = computed(
    () => versions.value.find((v) => Number(v.id) === Number(currentId.value)) || null,
  )

  /** 当前选中卷版本的版本号（下游接口的 `volume_version` 口径） */
  const currentVersion = computed(() => current.value?.version ?? null)

  /** 项目尚无卷版本：下游数据全部处于「未绑定（历史）」状态 */
  const unboundOnly = computed(() => loaded.value && versions.value.length === 0)

  /** 可供继承的其它卷版本（排除当前选中项） */
  const otherVersions = computed(() =>
    versions.value.filter((v) => Number(v.id) !== Number(currentId.value)),
  )

  /**
   * 校正选中值（自动回退规则，D8）：
   * - 本地记录仍指向**未删除**版本 → 原样保留
   * - 否则回退到**最新未删除**版本（已删除版本绝不自动选中，避免一进页面就弹回收站覆盖层）
   * - 全部版本都在回收站 → 置空，进入「空白态」（等同没有任何版本，可直接新建）
   * - 项目尚无任何卷版本 → 「未绑定（历史）」（0）
   */
  function reconcile() {
    const alive = versions.value.filter((v) => !v.is_deleted)
    if (alive.some((v) => Number(v.id) === Number(currentId.value))) return
    if (alive.length) {
      currentId.value = alive[0].id
    } else if (versions.value.length) {
      currentId.value = null
    } else {
      currentId.value = UNBOUND_VERSION_ID
    }
  }

  async function load() {
    const pid = projectId.value
    if (!pid) return []
    // 同一书籍已有请求在途：复用结果，避免多实例同时挂载时重复请求
    if (inflight && Number(inflight.pid) === Number(pid)) return inflight.promise
    loading.value = true
    const promise = (async () => {
      try {
        const data = await volumeApi.getVersions(pid)
        versions.value = data?.versions || []
        loadedProjectId.value = pid
        reconcile()
        return versions.value
      } finally {
        loading.value = false
        if (inflight?.promise === promise) inflight = null
      }
    })()
    inflight = { pid, promise }
    return promise
  }

  watch(projectId, (val, old) => {
    if (!val || val === old) return
    if (Number(loadedProjectId.value) === Number(val)) return
    versions.value = []
    loadedProjectId.value = null
    load()
  })

  return {
    versions,
    loading,
    loaded,
    unboundOnly,
    otherVersions,
    currentId,
    current,
    currentVersion,
    load,
    reconcile,
  }
}
