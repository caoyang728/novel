"""角色关系类型常量和工具函数"""

from loguru import logger

# 关系反向映射（只列出反向不同的条目，查找失败时使用原值）
RELATIONSHIP_REVERSE = {
    '父母': '子女',
    '子女': '父母',
    '师父': '徒弟',
    '徒弟': '师父',
    '导师': '门生',
    '门生': '导师',
    '君主': '臣子',
    '臣子': '君主',
}

# 所有允许的关系类型白名单
VALID_RELATIONSHIP_TYPES = {
    '朋友', '恋人', '配偶', '父母', '子女', '兄弟姐妹',
    '师父', '徒弟', '敌人', '对手', '导师', '门生',
    '盟友', '亲属', '君主', '臣子', '其他'
}

# 英文→中文映射（兼容 LLM 返回英文或数据库旧数据）
RELATIONSHIP_EN_TO_CN = {
    'friend': '朋友', 'lover': '恋人', 'spouse': '配偶',
    'parent': '父母', 'child': '子女', 'sibling': '兄弟姐妹',
    'master': '师父', 'apprentice': '徒弟', 'disciple': '徒弟',
    'enemy': '敌人', 'rival': '对手', 'mentor': '导师',
    'protégé': '门生', 'protege': '门生', 'partner': '盟友',
    'ally': '盟友', 'family': '亲属', 'other': '其他',
}


def get_reverse_type(rel_type):
    """获取反向关系类型，自反关系直接返回原值"""
    return RELATIONSHIP_REVERSE.get(rel_type, rel_type)


def normalize_relationship_type(rel_type):
    """归一化关系类型：英文→中文，不在白名单中的→'其他'"""
    if not rel_type:
        return '其他'
    if rel_type in VALID_RELATIONSHIP_TYPES:
        return rel_type
    cn = RELATIONSHIP_EN_TO_CN.get(rel_type.lower())
    if cn:
        return cn
    logger.warning(f"未知关系类型 '{rel_type}'，归一化为 '其他'")
    return '其他'


# ==================== 从大纲分片抽取角色 ====================
# 大纲是自由 Markdown，按 `## 模块标题` 切块再均分成若干分片并行抽取，
# 总墙钟从「各角色耗时之和」降到「最大分片耗时」，避免撞 SSE 的 600s 超时。

#: 单次抽取最多切几个分片（同时决定并发 LLM 调用数上限）
MAX_SHARDS = 4

#: 单个分片的目标字符数（分片数 = clamp(ceil(总字数 / 此值), 1, MAX_SHARDS)）
TARGET_SHARD_CHARS = 6000

#: 低于该字数不切分片，走单次调用（与改造前行为一致）
MIN_SHARD_CHARS = 2000

#: 分片抽取结果缓存时长（秒）
SHARD_CACHE_TTL = 86400

#: 分片缓存版本号：提示词或解析口径变化时递增，使旧缓存自然失效
#: v2：抽取输出契约改为 json_schema 强约束的 `{characters, conflicts}` 对象（原为裸数组）
SHARD_CACHE_VERSION = 'v2'

#: 渲染进提示词的已有角色条数上限（该块位于 system、各分片一致，可命中厂商前缀缓存）
MAX_EXISTING_IN_PROMPT = 60

#: 冲突修正允许自动覆盖的字段白名单。
#: 刻意不含 `content` / `relationships`：
#: - `content` 里含「经历」（逐章累积）与「成长轨迹」，全量覆盖会冲掉已积累的内容；
#: - `relationships` 是双向的，单向覆盖会破坏自洽（反向关系由另一套逻辑同步）。
#: 需要大改人设/关系请走「AI 润色 / 角色优化」链路。
CONFLICT_UPDATE_FIELDS = (
    'role_type', 'gender', 'age', 'identity', 'faction', 'tagline',
)

#: 冲突字段的中文标签（用于前端展示「旧值 → 新值」）
CONFLICT_FIELD_LABELS = {
    'role_type': '定位',
    'gender': '性别',
    'age': '年龄',
    'identity': '身份',
    'faction': '势力',
    'tagline': '标签',
}
