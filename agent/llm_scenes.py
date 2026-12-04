"""
LLM 场景配置
定义不同任务场景的默认配置
"""

# 说明：本文件只放**通用场景默认值**（temperature / max_tokens / timeout / response_format /
# default_thinking）。业务 JSON Schema 属于各 app 的领域契约，就近维护在 `apps/<app>/schemas.py`，
# 调用时经 `get_llm_client(json_schema=...)` 传入，不在此登记（否则本文件会随业务膨胀）。
#
# `default_thinking` 取 `none` / `low` / `medium` / `high`（见 `agent/thinking.py`）。
# **未登记 = 不注入 = 保持供应商默认**；登记了才生效，故可逐场景实测后再切，避免一刀切。

#: 【临时·全局开关】统一关思考：非空时**压过所有场景默认与调用点显式入参**，全部按该档位执行。
#: 置回 `None` 即恢复「逐场景 / 逐调用点控制」的原设计（各场景已调好的档位值原样保留、不受影响）。
#: 消费点：`agent/config.py:resolve_config`。
GLOBAL_THINKING_OVERRIDE = 'none'

LLM_SCENES = {
    # ==================== 世界观 ====================
    "worldview_build": {
        "name": "世界观构建",
        "group": "worldview",
        "group_name": "世界观",
        "default_temperature": 0.8,
        "default_max_tokens": 100000,
        # 实测：关思考总耗时均值 36.6s→24.7s（-33%）、首 token 19.5s→12.4s（-37%），
        # 补丁契约 100% 无差异；代价是总分 8.3→8.1（-2%，含「写少了」的中介效应）
        "default_thinking": "none",
    },
    "worldview_deepen": {  # remove: 无活跃调用点（2026-09-26 死代码标记）
        "name": "世界观深化",
        "group": "worldview",
        "group_name": "世界观",
        "default_temperature": 0.5,
        "default_max_tokens": 24000,
    },
    "worldview_consistency": {  # remove: 无活跃调用点（2026-09-26 死代码标记）
        "name": "世界观一致性检查",
        "group": "worldview",
        "group_name": "世界观",
        "default_temperature": 0.3,
        "default_max_tokens": 24000,
    },
    # ==================== 世界观文档（Markdown 新版） ====================
    "worldview_doc_build": {  # remove: 无活跃调用点（2026-09-26 死代码标记）
        "name": "世界观文档构建",
        "group": "worldview",
        "group_name": "世界观",
        "default_temperature": 0.8,
        "default_max_tokens": 100000,
    },
    "worldview_doc_chat": {  # remove: 无活跃调用点（2026-09-26 死代码标记）
        "name": "世界观文档对话",
        "group": "worldview",
        "group_name": "世界观",
        "default_temperature": 0.7,
        "default_max_tokens": 16000,
    },
    "worldview_chat": {
        "name": "世界观对话",
        "group": "worldview",
        "group_name": "世界观",
        "default_temperature": 0.7,
        "default_max_tokens": 32000,
    },
    # ==================== 人物清单 ====================
    "character_design": {
        "name": "角色设计",
        "group": "character",
        "group_name": "人物清单",
        "default_temperature": 0.75,
        # 历史因「输出被截断」把上限抬到 64000，但真因是思考模式吃掉预算
        # （实测：单角色生成挂起 330 秒以上仍无响应，与 character_check / character_polish
        # 同源——供应商默认思考开启时 reasoning 会把 max_tokens 吃到 text=0）。
        # 单角色生成是创意改写型任务，无需长推理，显式关思考。
        # 卷提取两个调用点（`ApiCharacterGenerateFromOutlineView` /
        # `ApiCharacterGenerateFromVolumeView`）显式传 `thinking='low'`，入参优先，不受影响。
        "default_max_tokens": 64000,
        "default_thinking": "none",
    },
    "character_polish": {
        "name": "角色润色",
        "group": "character",
        "group_name": "人物清单",
        "default_temperature": 0.5,
        # 该场景同时服务两个调用点：单角色润色（`ApiCharacterPolishView`）+ 批量优化
        # （`ApiCharacterOptimizeView`）。批量优化需按问题条数逐条产出 operations（同类合并后
        # 仍可能是十几个角色 × 若干字段，含 content 全文重写），故留 32000 上限
        "default_max_tokens": 32000,
        # 实测（xiaomi/mimo + json_schema）：供应商默认思考模式吞满 max_tokens
        # （reasoning_tokens=16000 吃掉全部 16000 预算）→ text_tokens=0 → 截断 →
        # 「Could not parse response content」→ 234 秒后整体 500。
        # 显式关思考换取稳定输出（润色/优化是改写任务，无需推理）
        "default_thinking": "none",
    },
    "character_check": {
        "name": "角色校验",
        "group": "character",
        "group_name": "人物清单",
        "default_temperature": 0.3,
        "default_max_tokens": 32000,
        # 实测（xiaomi/mimo + json_schema）：供应商默认思考模式吞满 max_tokens
        # （reasoning_tokens=32006 吃掉全部 32000 预算）→ 文本为 0 → 截断 → 校验解析失败，
        # 423.8 秒后整体 500。显式关思考换取稳定输出（检测是规则性任务，无需推理）
        "default_thinking": "none",
        # 输出条数由 `CHARACTER_CHECK_SCHEMA` 的 `maxItems` + 提示词「同类合并 / 上限 50 条」
        # 双重约束（strict 模式本身不限数组长度），故 32000 足够；不再靠放大 max_tokens 兜截断
    },
    # ==================== 时间线 ====================
    "timeline_generate": {
        "name": "时间线生成",
        "group": "timeline",
        "group_name": "时间线",
        "default_temperature": 0.7,
        "default_max_tokens": 64000,
    },
    "timeline_merge": {
        "name": "时间线合并",
        "group": "timeline",
        "group_name": "时间线",
        "default_temperature": 0.3,
        "default_max_tokens": 16000,
        # 与 timeline_check 同源风险：供应商默认思考开启时 reasoning 会吃满 16000 预算
        # → text=0 / 截断。合并是归纳改写型任务，无需长推理，显式关思考。
        "default_thinking": "none",
    },
    "timeline_check": {
        "name": "时间线检查",
        "group": "timeline",
        "group_name": "时间线",
        "default_temperature": 0.3,
        "default_max_tokens": 16000,
        # 实测（xiaomi/mimo + json_schema）：供应商默认思考模式吞满 max_tokens
        # （TokenUsageLog id=1995：output_tokens=16000=max_tokens、finish_reason=length、
        # 「输出被截断（内容不完整）」），前端「AI 检查中」卡死超 6 分钟。检查是规则性任务，
        # 无需推理，显式关思考换取稳定输出。
        "default_thinking": "none",
    },
    # ==================== 大纲 ====================
    "outline_build": {
        "name": "大纲构建",
        "group": "outline",
        "group_name": "大纲",
        "default_temperature": 0.7,
        "default_max_tokens": 100000,
        # 默认关思考：mimo（xiaomi）在思考模式下**不推 reasoning 增量**（实测思考期
        # 静默 46s~315s+，前端只能看到 ping），且 mimo 的 low/medium/high 全等价于
        # enabled、无法调强度。真实大纲提示词（19.8k 字符）实测：关思考首帧 2.6s、
        # 开思考首帧 46.5s（另有两轮 >315s / >5min 零字节）。此处与
        # character_check / character_design 的处理口径一致（同样因 mimo 思考静默/吞
        # max_tokens 而关思考）。若换到 deepseek（medium→reasoning_effort: high 真有
        # 强度档）再考虑按场景放回。
        "default_thinking": "none",
    },
    "outline_conflict_check": {
        "name": "大纲冲突检查",
        "group": "outline",
        "group_name": "大纲",
        "default_temperature": 0.3,
        "default_max_tokens": 16384,
    },
    # ==================== 卷 ====================
    "volume_structure_analyze": {
        "name": "卷结构分析",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.3,
        "default_max_tokens": 16000,
        # A/B 实测（项目 64 大纲，各 10 轮，mimo-v2.6-flash + json_schema，LLM 双方向盲评）：
        # 关思考 结构 92.1（σ3.11）/ 质量 88.6 / 10.7s；
        # 开思考 结构 100（σ0）/ 质量 87.4 / 52.6s。
        # 关思考的失分全部来自「末卷过薄」（10/10 轮第 7 卷 35 章 < 50），开思考无此问题；
        # 代价是耗时约 5 倍、质量分 -1.2。为换取结构零缺陷，启用思考。
        "default_thinking": "low",
    },
    "volume_split": {
        "name": "超限卷拆分",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.3,
        "default_max_tokens": 8000,
        # 与卷结构分析同类的结构判断（切在哪、每份多少章）：开思考以换取切分点落
        # 在剧情断点上，而不是机械对半切。输出体量小（2~3 个子卷），单次开销可控。
        "default_thinking": "low",
    },
    "volume_detail_expand": {  # remove: 无活跃调用点（2026-09-26 死代码标记）
        "name": "卷详情扩展",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.7,
        "default_max_tokens": 128000,
    },
    "volume_quality_eval": {
        "name": "卷质量评分",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.3,
        "default_max_tokens": 8000,
    },
    "volume_single_generate": {
        "name": "单卷生成",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.7,
        "default_max_tokens": 64000,
    },
    "volume_single_optimize": {
        "name": "单卷优化",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.7,
        "default_max_tokens": 32000,
    },
    "volume_chat": {
        "name": "卷对话写作",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.7,
        "default_max_tokens": 20000,
    },
    "volume_chat_merge": {  # remove: 无活跃调用点（2026-09-26 死代码标记）
        "name": "卷对话合并",
        "group": "volume",
        "group_name": "卷",
        "default_temperature": 0.7,
        "default_max_tokens": 20000,
    },
    # ==================== 章节 ====================
    # 概述按卷生成：上限按「单卷最大 250 章 × ~0.5K tokens/章 + 裕量」估算
    "chapter_outline_generate": {
        "name": "章节大纲生成",
        "group": "chapter",
        "group_name": "章节",
        "default_temperature": 0.7,
        "default_max_tokens": 32768,
    },
    # 拆分产物 ≈ 输入正文长度，按单章 3000 字（≈4K tokens）留足裕量
    "chapter_split": {
        "name": "章节拆分",
        "group": "chapter",
        "group_name": "章节",
        "default_temperature": 0.3,
        "default_max_tokens": 32768,
    },
    "chapter_verify": {
        "name": "章节校验",
        "group": "chapter",
        "group_name": "章节",
        "default_temperature": 0.3,
        "default_max_tokens": 32768,
        # 实测（xiaomi/mimo + TEXT 响应）：供应商默认思考模式吞满 max_tokens
        # 触发截断 → 修复调用输出为空（text_parser 抛「输出内容为空」）→ fix 腿失效。
        # 显式关思考换取稳定输出（校验/修复是规则性任务，无需推理）
        "default_thinking": "none",
    },
    # 正文输出：单章 3000 字 ≈ 4050 tokens，8192 约 2 倍裕量
    "chapter_content_generate": {
        "name": "章节正文生成",
        "group": "chapter",
        "group_name": "章节",
        "default_temperature": 0.7,
        "default_max_tokens": 8192,
    },
    # 评分 / 读者审阅 / 批量校验共用本场景：输出为结构化评审，非正文
    "chapter_scoring": {
        "name": "章节多维度评分",
        "group": "chapter",
        "group_name": "章节",
        "default_temperature": 0.3,
        "default_max_tokens": 32768,
        # 实测（xiaomi/mimo + json_schema）：供应商默认思考模式吞满 max_tokens
        # （reasoning_tokens=8193 吃掉全部 8192 预算）→ 文本为 0 → 校验/修复结果解析失败。
        # 显式关思考换取稳定输出（评分/校验/修复是规则性任务，无需推理）
        "default_thinking": "none",
    },
    "character_state_extract": {
        "name": "角色动态状态提取",
        "group": "character",
        "group_name": "人物清单",
        "default_temperature": 0.3,
        "default_max_tokens": 16384,
    },
    # ==================== 随手记 ====================
    "note_polish": {
        "name": "随手记润色",
        "group": "note",
        "group_name": "随手记",
        "default_temperature": 0.5,
        "default_max_tokens": 16000,
    },
    # ==================== 提示词优化 ====================
    "prompt_optimize_generate": {
        "name": "提示词变体生成",
        "group": "optimize",
        "group_name": "提示词优化",
        "default_temperature": 0.8,
        "default_max_tokens": 50000,
    },
    "prompt_optimize_score": {
        "name": "提示词评分",
        "group": "optimize",
        "group_name": "提示词优化",
        "default_temperature": 0.3,
        "default_max_tokens": 10000,
    },
    "prompt_optimize_judge": {
        "name": "提示词评委选优",
        "group": "optimize",
        "group_name": "提示词优化",
        "default_temperature": 0.3,
        "default_max_tokens": 5000,
    },
    # ==================== 默认 ====================
    "default": {
        "name": "默认",
        "group": "default",
        "group_name": "默认",
        "default_temperature": 0.7,
        "default_max_tokens": 16000,
    },
}


def get_scene_config(scene: str) -> dict:
    """
    获取场景配置

    Args:
        scene: 场景标识

    Returns:
        dict: 场景配置字典（含 `response_format` / `default_timeout` 派生字段）
    """
    config = LLM_SCENES.get(scene, LLM_SCENES["default"])
    return _with_scene_meta(scene, config)


# ==================== 场景元数据（response_format / default_timeout） ====================

#: 产出结构化 JSON 的场景（用于派生 `response_format`）
JSON_SCENES = {
    'worldview_build',
    'worldview_deepen',  # remove: 无活跃调用点（2026-09-26 死代码标记）
    'worldview_consistency',  # remove: 无活跃调用点（2026-09-26 死代码标记）
    'worldview_chat',
    'character_design',
    'character_polish',
    'character_check',
    'character_state_extract',
    'timeline_generate',
    'timeline_merge',
    'timeline_check',
    'outline_build',
    'outline_conflict_check',
    'volume_structure_analyze',
    'volume_split',
    'volume_detail_expand',  # remove: 无活跃调用点（2026-09-26 死代码标记）
    'volume_quality_eval',
    'volume_single_generate',
    'chapter_outline_generate',
    'chapter_split',
    'chapter_verify',
    'chapter_scoring',
    'prompt_optimize_generate',
    'prompt_optimize_score',
    'prompt_optimize_judge',
}

#: 场景元数据默认值（`default_timeout=None` 表示回退 `settings.LLM_TIMEOUT`；
#: `default_thinking=None` 表示不注入思考参数，保持供应商默认）
SCENE_META_DEFAULTS = {
    'response_format': 'text',
    'default_timeout': None,
    'default_thinking': None,
}


def _with_scene_meta(scene: str, config: dict) -> dict:
    """补充 `response_format` / `default_timeout` / `default_thinking`（不修改原始 LLM_SCENES）"""
    merged = dict(config)
    for key, default in SCENE_META_DEFAULTS.items():
        merged.setdefault(key, default)
    merged['response_format'] = 'json' if scene in JSON_SCENES else merged['response_format']
    return merged


def validate_scene_names(scene_names) -> list:
    """校验场景名是否都已登记（P32）；返回缺失的场景名列表

    用于启动 / 测试期断言，避免拼写错误导致静默回退 `default`。
    """
    return [name for name in scene_names if name not in LLM_SCENES]


def get_scene_choices():
    """获取场景选项列表，用于模型 choices"""
    return [(key, val["name"]) for key, val in LLM_SCENES.items()]


def get_grouped_scenes():
    """获取按分组的场景列表，用于前端展示"""
    groups = {}
    for scene_key, scene_val in LLM_SCENES.items():
        group_key = scene_val.get("group", "default")
        group_name = scene_val.get("group_name", "默认")
        if group_key not in groups:
            groups[group_key] = {
                "name": group_name,
                "scenes": []
            }
        groups[group_key]["scenes"].append({
            "key": scene_key,
            "name": scene_val["name"],
            "default_temperature": scene_val["default_temperature"],
            "default_max_tokens": scene_val["default_max_tokens"],
        })
    return groups
