"""章节模块 JSON Schema 约束（structured outputs）

schema 就近维护：本 app 的 schema 定义在这里，调用时（`get_llm_client(json_schema=...)`）显式传入，
不集中挂在 `agent/llm_scenes.py`。

- provider 能力档：仅 `xiaomi` / `openai` 强制 `json_schema`；DeepSeek 等仅 `json_object`，
  **root 必须是对象**，故所有契约顶层都用对象包装（如 `{"chapters": [...]}`），而非裸数组，
  否则在 `json_object` 降级档会触发 400。
- strict 模式下 `additionalProperties: False` 会禁止契约外字段，故提示词「输出格式」
  必须与 schema 字段严格一致。

共用的枚举定义（issue severity / type 等）列在本文件末尾，scores 五维评分的结构统一。
"""

#: 通用问题项（单章审核 / 批量校验 / 读者审阅高度复用，字段从严定义）
_ISSUE_TYPE_CHOICES = ["continuity", "logic", "character", "plot", "writing", "consistency", "language", "dialogue", "word_count", "expression", "readability", "pace"]
_SEVERITY_CHOICES = ["high", "medium", "low"]

#: 五维评分子结构（单章审核）
_SCORE_ITEM = {
    'type': 'object',
    'properties': {
        'score': {'type': 'integer'},
        'deduction': {'type': 'string'},
    },
    'required': ['score', 'deduction'],
    'additionalProperties': False,
}


def _issue_item(types=None, extra=None):
    """构造 issues 数组元素。

    strict 模式要求每个对象 `required == properties`（不允许额外可空字段），
    故 `extra` 传入的对象声明会整体进入 required。type 可选收紧到给定枚举。
    """
    properties = {
        'type': {'type': 'string', **({'enum': types} if types else {})},
        'severity': {'type': 'string', 'enum': _SEVERITY_CHOICES},
        'description': {'type': 'string'},
        'suggestion': {'type': 'string'},
    }
    if extra:
        properties.update(extra)
    return {
        'type': 'object',
        'properties': properties,
        'required': list(properties.keys()),
        'additionalProperties': False,
    }


#: 单章审核（问题清单 + 五维评分 + 扣分原因），见 `ApiChapterVerifyView`
CHAPTER_AUDIT_SCHEMA = {
    'name': 'chapter_audit',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'scores': {
                'type': 'object',
                'properties': {
                    'continuity': _SCORE_ITEM,
                    'logic': _SCORE_ITEM,
                    'character': _SCORE_ITEM,
                    'plot': _SCORE_ITEM,
                    'writing': _SCORE_ITEM,
                },
                'required': ['continuity', 'logic', 'character', 'plot', 'writing'],
                'additionalProperties': False,
            },
            'average': {'type': 'number'},
            'low_dimensions': {'type': 'array', 'items': {'type': 'string'}},
            'issues': {
                'type': 'array',
                'items': _issue_item(
                    ["continuity", "logic", "character", "plot", "writing", "consistency"],
                    extra={'original_text': {'type': 'string'}},
                ),
            },
        },
        'required': ['scores', 'average', 'low_dimensions', 'issues'],
        'additionalProperties': False,
    },
}

#: 批量章节校验，见 `ApiChapterBatchVerifyView`
CHAPTER_BATCH_CHECK_SCHEMA = {
    'name': 'chapter_batch_check',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'overall_assessment': {'type': 'string'},
            'issues': {
                'type': 'array',
                'items': _issue_item(
                    ["continuity", "logic", "character", "plot", "language", "dialogue", "word_count"],
                    extra={
                        'chapter_number': {'type': 'integer'},
                        'original_text': {'type': 'string'},
                    },
                ),
            },
            'cross_chapter_issues': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'chapters': {'type': 'array', 'items': {'type': 'integer'}},
                        'type': {'type': 'string', 'enum': ["continuity", "logic", "character", "plot"]},
                        'severity': {'type': 'string', 'enum': _SEVERITY_CHOICES},
                        'description': {'type': 'string'},
                        'suggestion': {'type': 'string'},
                    },
                    'required': ['chapters', 'type', 'severity', 'description', 'suggestion'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['overall_assessment', 'issues', 'cross_chapter_issues'],
        'additionalProperties': False,
    },
}

#: 批量章节修复，见 `ApiChapterBatchFixView`（root 为对象包装，`chapters` 数组为元素）
CHAPTER_BATCH_FIX_SCHEMA = {
    'name': 'chapter_batch_fix',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'chapters': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'chapter_number': {'type': 'integer'},
                        'title': {'type': 'string'},
                        'content': {'type': 'string'},
                    },
                    'required': ['chapter_number', 'title', 'content'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['chapters'],
        'additionalProperties': False,
    },
}

#: 读者模式审阅，见 `ApiChapterReaderReviewView`
CHAPTER_READER_REVIEW_SCHEMA = {
    'name': 'chapter_reader_review',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'batch_overall_score': {'type': 'number'},
            'batch_overall_comment': {'type': 'string'},
            'chapter_reviews': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'chapter_number': {'type': 'integer'},
                        'score': {'type': 'number'},
                        'strengths': {'type': 'array', 'items': {'type': 'string'}},
                        'issues': {
                            'type': 'array',
                            'items': _issue_item(
                                ["pace", "continuity", "character", "expression", "readability"]
                            ),
                        },
                    },
                    'required': ['chapter_number', 'score', 'strengths', 'issues'],
                    'additionalProperties': False,
                },
            },
            'cross_chapter_issues': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'chapters': {'type': 'array', 'items': {'type': 'integer'}},
                        'type': {'type': 'string', 'enum': ["continuity", "character", "pace"]},
                        'description': {'type': 'string'},
                        'suggestion': {'type': 'string'},
                    },
                    'required': ['chapters', 'type', 'description', 'suggestion'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['batch_overall_score', 'batch_overall_comment', 'chapter_reviews', 'cross_chapter_issues'],
        'additionalProperties': False,
    },
}


#: 章节拆分，见 `ApiChapterSplitView`（原契约是裸数组，改对象包装以满足 `json_object` 根对象约束）
CHAPTER_SPLIT_SCHEMA = {
    'name': 'chapter_split',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'chapters': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'chapter_number': {'type': 'integer'},
                        'title': {'type': 'string'},
                        'content': {'type': 'string'},
                    },
                    'required': ['chapter_number', 'title', 'content'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['chapters'],
        'additionalProperties': False,
    },
}

#: 章节对话改写，见 `ApiChapterChatView`（`chapter_chat`）
CHAPTER_CHAT_SCHEMA = {
    'name': 'chapter_chat',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'response': {'type': 'string'},
            'content': {'type': 'string'},
            'title': {'type': 'string'},
        },
        'required': ['response', 'content', 'title'],
        'additionalProperties': False,
    },
}

#: 幕概述（章节标题 + 概述）schema：顶层对象，`chapters` 数组为元素
CHAPTER_SUMMARY_SCHEMA = {
    'name': 'chapter_summary',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'chapters': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'chapter_number': {'type': 'integer'},
                        'title': {'type': 'string'},
                        'summary': {'type': 'string'},
                    },
                    'required': ['chapter_number', 'title', 'summary'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['chapters'],
        'additionalProperties': False,
    },
}


#: 角色动态状态提取（`character_state_extract`）：一次调用提取
#: 「状态更新 + 新角色 + 剧情事件 + 故事时间」。
#: strict 契约下所有维度/字段一律 required，用哨兵值表达「无变化 / 未知」：
#: - `state_updates[].updates` 的字符串维度无变化填 ""，`key_events` 无变化填 []
#: - `current_story_time` 无法推断时 year=0、month=0（不再返回 null，strict 不支持可空联合类型）

#: 状态更新维度（8 个字符串维度，另加 `key_events` 字符串数组）
_STATE_UPDATE_DIMENSIONS = [
    'current_location', 'power_level', 'faction', 'identity',
    'emotional_state', 'physical_state', 'relationship_changes', 'ability_progress',
]

#: 新角色关系条目（与 `CHARACTER_OUTPUT_SCHEMA` 的 relationships 字段对齐）
_STATE_RELATIONSHIP_ITEM = {
    'type': 'object',
    'properties': {
        'targetName': {'type': 'string'},
        'relationshipType': {'type': 'string'},
        'description': {'type': 'string'},
    },
    'required': ['targetName', 'relationshipType', 'description'],
    'additionalProperties': False,
}

#: 新角色固定字段（与 `CHARACTER_OUTPUT_SCHEMA` 一致，另加 `summary` 说明本章出场情况；
#: `age` 未知填 0，避免 strict 下的可空联合类型）
_STATE_NEW_CHARACTER_ITEM = {
    'type': 'object',
    'properties': {
        'name': {'type': 'string'},
        'role_type': {'type': 'string'},
        'gender': {'type': 'string'},
        'age': {'type': 'integer'},
        'identity': {'type': 'string'},
        'faction': {'type': 'string'},
        'tagline': {'type': 'string'},
        'content': {'type': 'string'},
        'relationships': {'type': 'array', 'items': _STATE_RELATIONSHIP_ITEM},
        'summary': {'type': 'string'},
    },
    'required': [
        'name', 'role_type', 'gender', 'age', 'identity',
        'faction', 'tagline', 'content', 'relationships', 'summary',
    ],
    'additionalProperties': False,
}

#: 剧情事件固定字段（与 `TIMELINE_EVENT_OUTPUT_SCHEMA` 一致）
_STATE_TIMELINE_EVENT_ITEM = {
    'type': 'object',
    'properties': {
        'title': {'type': 'string'},
        'description': {'type': 'string'},
        'location': {'type': 'string'},
        'characters': {'type': 'array', 'items': {'type': 'string'}},
        'event_type': {'type': 'string', 'enum': ['main', 'side', 'character', 'world']},
        'start_year': {'type': 'integer'},
        'start_month': {'type': 'integer'},
        'end_year': {'type': 'integer'},
        'end_month': {'type': 'integer'},
        'is_time_estimated': {'type': 'boolean'},
    },
    'required': [
        'title', 'description', 'location', 'characters', 'event_type',
        'start_year', 'start_month', 'end_year', 'end_month', 'is_time_estimated',
    ],
    'additionalProperties': False,
}

#: 角色动态状态提取（章节定稿内嵌调用，root 为对象四字段）
CHAPTER_STATE_EXTRACT_SCHEMA = {
    'name': 'chapter_state_extract',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'state_updates': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'character_name': {'type': 'string'},
                        'updates': {
                            'type': 'object',
                            'properties': {
                                **{dim: {'type': 'string'} for dim in _STATE_UPDATE_DIMENSIONS},
                                'key_events': {'type': 'array', 'items': {'type': 'string'}},
                            },
                            'required': _STATE_UPDATE_DIMENSIONS + ['key_events'],
                            'additionalProperties': False,
                        },
                    },
                    'required': ['character_name', 'updates'],
                    'additionalProperties': False,
                },
            },
            'new_characters': {
                'type': 'array',
                'items': _STATE_NEW_CHARACTER_ITEM,
            },
            'timeline_events': {
                'type': 'array',
                'items': _STATE_TIMELINE_EVENT_ITEM,
            },
            'current_story_time': {
                'type': 'object',
                'properties': {
                    'year': {'type': 'integer'},
                    'month': {'type': 'integer'},
                },
                'required': ['year', 'month'],
                'additionalProperties': False,
            },
        },
        'required': ['state_updates', 'new_characters', 'timeline_events', 'current_story_time'],
        'additionalProperties': False,
    },
}