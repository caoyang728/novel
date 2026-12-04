/**
 * LLM 配置相关 API
 */
import { api } from './request'

export const llmConfigApi = {
  // 获取所有配置（含场景、Provider 选项）
  getAll: () => api.get('/api/llm-config/'),

  // 创建配置
  create: (data) => api.post('/api/llm-config/', data),

  // 更新配置
  update: (data) => api.put('/api/llm-config/', data),

  // 删除配置
  delete: (configId) => api.del('/api/llm-config/', { body: { config_id: configId } }),

  // 启用/停用配置
  toggleActive: (configId, isActive) =>
    api.post('/api/llm-config/toggle/', { config_id: configId, is_active: isActive }),

  // 测试已保存配置的连通性
  test: (configId) => api.post('/api/llm-config/test/', { config_id: configId }),

  // 用弹窗中填写的参数直接测试（未保存）
  testParams: (data) => api.post('/api/llm-config/test-params/', data),

  // 设置任务配置
  setTask: (data) => api.post('/api/llm-config/task/', data),
}

export const embeddingConfigApi = {
  // 获取 Embedding/Rerank 配置
  get: () => api.get('/api/embedding-config/'),

  // 保存 Embedding/Rerank 配置
  save: (data) => api.post('/api/embedding-config/', { ...data, action: 'save' }),

  // 测试连接
  test: (data) => api.post('/api/embedding-config/', { ...data, action: 'test' }),
}
