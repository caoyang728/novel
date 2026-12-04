import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { api } from '@/api/request'

/** 当前书籍 id 持久化键（用于 `/` 自动进入上次书籍） */
const CURRENT_PROJECT_STORAGE_KEY = 'novel-agent-current-project'

/** 全局卷版本上下文持久化键（按「书籍」维度记忆，跨页面共享） */
const VOLUME_VERSION_STORAGE_KEY = 'novel-agent-volume-version'

/** 卷选择上下文持久化键（按「书籍 → 卷版本」两级记忆，章节页按卷操作） */
const VOLUME_STORAGE_KEY = 'novel-agent-volume-by-version'

/** 旧的「下游来源大纲」持久化键（已废弃，见 plan-volume-version-tree.md §7.4） */
const LEGACY_OUTLINE_SOURCE_STORAGE_KEY = 'novel-agent-outline-source'

function readStoredProjectId() {
  const raw = localStorage.getItem(CURRENT_PROJECT_STORAGE_KEY)
  if (!raw) return null
  const num = Number(raw)
  return Number.isNaN(num) ? raw : num
}

function readStoredVolumeVersions() {
  try {
    const raw = localStorage.getItem(VOLUME_VERSION_STORAGE_KEY)
    const parsed = raw ? JSON.parse(raw) : {}
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

function readStoredVolumes() {
  try {
    const raw = localStorage.getItem(VOLUME_STORAGE_KEY)
    const parsed = raw ? JSON.parse(raw) : {}
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

// 废弃键一次性清理：来源口径已从「大纲版本」改为「卷版本」
try {
  localStorage.removeItem(LEGACY_OUTLINE_SOURCE_STORAGE_KEY)
} catch {
  // 存储不可用时忽略
}

export const useProjectStore = defineStore('project', () => {
  // ---- State ----
  const currentProject = ref(null)
  const currentProjectId = ref(readStoredProjectId())
  const projects = ref([])
  // 回收站：已软删除的书籍（7 天犹豫期内可恢复）
  const deletedProjects = ref([])
  const loading = ref(false)
  // 全局卷版本上下文：{ `${projectId}`: volumeVersionId(VolumeVersion 主键) }
  const volumeVersionSources = ref(readStoredVolumeVersions())
  // 卷选择上下文：{ `${projectId}`: { `${volumeVersionId}`: volumeId } }
  const volumeSources = ref(readStoredVolumes())

  // ---- Getters ----
  const projectId = computed(() => currentProject.value?.id || null)
  const projectTitle = computed(() => currentProject.value?.title || '')

  // ---- 当前书籍持久化 ----
  function setCurrentProjectId(id) {
    currentProjectId.value = id ?? null
    if (currentProjectId.value === null || currentProjectId.value === '') {
      localStorage.removeItem(CURRENT_PROJECT_STORAGE_KEY)
    } else {
      localStorage.setItem(CURRENT_PROJECT_STORAGE_KEY, String(currentProjectId.value))
    }
  }

  function clearCurrentProjectId() {
    setCurrentProjectId(null)
  }

  // ---- Actions ----
  async function fetchProjects() {
    loading.value = true
    try {
      const data = await api.get('/api/projects/')
      const list = Array.isArray(data) ? data : data.results || data.projects || []
      projects.value = list.map((p) => ({ ...p, id: p.id || p.pk }))
      return projects.value
    } catch (err) {
      console.error('Failed to fetch projects:', err)
      throw err
    } finally {
      loading.value = false
    }
  }

  async function fetchDeletedProjects() {
    try {
      const data = await api.get('/api/projects/?deleted=1')
      const list = Array.isArray(data) ? data : data.results || data.projects || []
      deletedProjects.value = list.map((p) => ({ ...p, id: p.id || p.pk }))
      return deletedProjects.value
    } catch (err) {
      console.error('Failed to fetch deleted projects:', err)
      throw err
    }
  }

  async function fetchProject(id) {
    try {
      const data = await api.get(`/api/projects/${id}/`)
      const project = data.project || data
      currentProject.value = { ...project, id: project.id || project.pk }
      setCurrentProjectId(currentProject.value.id)
      return currentProject.value
    } catch (err) {
      console.error('Failed to fetch project:', err)
      currentProject.value = null
      throw err
    }
  }

  async function createProject(projectData) {
    const data = await api.post('/api/projects/create/', projectData)
    const project = data.project || data
    const normalized = { ...project, id: project.id || project.pk }
    projects.value.unshift(normalized)
    return normalized
  }

  async function updateProject(id, projectData) {
    await api.put(`/api/projects/${id}/`, projectData)
    // PUT 返回 { success: true }，需要重新获取详情
    const updated = await fetchProject(id)
    const idx = projects.value.findIndex((p) => p.id === id)
    if (idx !== -1) projects.value[idx] = updated
    return updated
  }

  async function deleteProject(id) {
    await api.del(`/api/projects/${id}/`)
    projects.value = projects.value.filter((p) => p.id !== id)
    if (currentProject.value?.id === id) currentProject.value = null
    if (currentProjectId.value === id) clearCurrentProjectId()
    // 软删后书籍进入回收站，同步刷新已删除列表
    await fetchDeletedProjects()
  }

  /** 从回收站恢复书籍 */
  async function restoreProject(id) {
    const data = await api.post(`/api/projects/${id}/restore/`, {})
    await Promise.all([fetchProjects(), fetchDeletedProjects()])
    return data
  }

  /** 彻底删除（物理删除，仅犹豫期已满可用） */
  async function purgeProject(id) {
    await api.del(`/api/projects/${id}/purge/`)
    await Promise.all([fetchProjects(), fetchDeletedProjects()])
  }

  function setCurrentProject(project) {
    currentProject.value = project
  }

  // ---- 全局卷版本上下文（下游数据统一挂卷版本，见 plan-volume-version-tree.md §10）----

  /** 读取当前书籍选定的卷版本 id（VolumeVersion 主键） */
  function getVolumeVersionId(projectIdValue = currentProjectId.value) {
    if (!projectIdValue) return null
    return volumeVersionSources.value[`${projectIdValue}`] ?? null
  }

  /** 记忆当前书籍选定的卷版本 id */
  function setVolumeVersionId(volumeVersionId, projectIdValue = currentProjectId.value) {
    if (!projectIdValue) return
    const next = { ...volumeVersionSources.value }
    if (volumeVersionId === null || volumeVersionId === undefined || volumeVersionId === '') {
      delete next[`${projectIdValue}`]
    } else {
      next[`${projectIdValue}`] = volumeVersionId
    }
    volumeVersionSources.value = next
    try {
      localStorage.setItem(VOLUME_VERSION_STORAGE_KEY, JSON.stringify(next))
    } catch {
      // 存储不可用时仅保留内存态
    }
  }

  function clearCurrentProject() {
    currentProject.value = null
  }

  // ---- 卷选择上下文（章节页按卷操作，卷归属卷版本，故按版本分别记忆）----

  /** 读取「当前书籍 + 指定卷版本」下上次选中的卷 id（无记忆返回 null） */
  function getVolumeId(volumeVersionId, projectIdValue = currentProjectId.value) {
    if (!projectIdValue || !volumeVersionId) return null
    return volumeSources.value[`${projectIdValue}`]?.[`${volumeVersionId}`] ?? null
  }

  /** 记忆「当前书籍 + 指定卷版本」下选中的卷 id（传空则清除该条记忆） */
  function setVolumeId(volumeId, volumeVersionId, projectIdValue = currentProjectId.value) {
    if (!projectIdValue || !volumeVersionId) return
    const next = { ...volumeSources.value }
    const bucket = { ...(next[`${projectIdValue}`] || {}) }
    if (volumeId === null || volumeId === undefined || volumeId === '') {
      delete bucket[`${volumeVersionId}`]
    } else {
      bucket[`${volumeVersionId}`] = volumeId
    }
    if (Object.keys(bucket).length) {
      next[`${projectIdValue}`] = bucket
    } else {
      delete next[`${projectIdValue}`]
    }
    volumeSources.value = next
    try {
      localStorage.setItem(VOLUME_STORAGE_KEY, JSON.stringify(next))
    } catch {
      // 存储不可用时仅保留内存态
    }
  }

  return {
    // State
    currentProject,
    currentProjectId,
    projects,
    deletedProjects,
    loading,
    volumeVersionSources,
    volumeSources,
    // Getters
    projectId,
    projectTitle,
    // Actions
    fetchProjects,
    fetchDeletedProjects,
    fetchProject,
    createProject,
    updateProject,
    deleteProject,
    restoreProject,
    purgeProject,
    setCurrentProject,
    clearCurrentProject,
    setCurrentProjectId,
    clearCurrentProjectId,
    getVolumeVersionId,
    setVolumeVersionId,
    getVolumeId,
    setVolumeId,
  }
})
