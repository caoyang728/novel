"""
apps.chapter.schemas 守护测试

保证幕概述等 JSON Schema 强约束与提示词侧契约
（`CHAPTER_OUTLINE_SYSTEM_PROMPT` / `CHAPTER_OUTLINE_USER_PROMPT` 的「输出格式」段）不漂移。

运行命令:
    python manage.py test apps.chapter.tests.test_schemas --keepdb -v2
"""
from django.test import TestCase

from apps.chapter.prompts import (
    CHAPTER_OUTLINE_SYSTEM_PROMPT,
    CHAPTER_OUTLINE_USER_PROMPT,
    CHAPTER_AUDIT_SYSTEM_PROMPT,
    CHAPTER_SPLIT_SYSTEM_PROMPT,
    CHAPTER_SPLIT_USER_PROMPT,
    CHAPTER_SPLIT_BY_PLOT_USER_PROMPT,
    CHAPTER_BATCH_CHECK_SYSTEM_PROMPT,
    CHAPTER_BATCH_FIX_SYSTEM_PROMPT,
    READER_REVIEW_SYSTEM_PROMPT,
    CHAPTER_CHAT_WRITE_USER_PROMPT,
    CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT,
)
from apps.chapter.schemas import (
    CHAPTER_SUMMARY_SCHEMA,
    CHAPTER_AUDIT_SCHEMA,
    CHAPTER_BATCH_CHECK_SCHEMA,
    CHAPTER_BATCH_FIX_SCHEMA,
    CHAPTER_READER_REVIEW_SCHEMA,
    CHAPTER_SPLIT_SCHEMA,
    CHAPTER_CHAT_SCHEMA,
    CHAPTER_STATE_EXTRACT_SCHEMA,
)


def _walk_objects(node):
    """深度遍历 schema，产出所有 `type == 'object'` 的子 schema"""
    if isinstance(node, dict):
        if node.get('type') == 'object':
            yield node
        for value in node.values():
            yield from _walk_objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_objects(value)


class StrictSchemaShapeTest(TestCase):
    """strict 模式的硬性形态：additionalProperties=False 且 required 覆盖全部属性"""

    def test_objects_are_strict(self):
        objects = list(_walk_objects(CHAPTER_SUMMARY_SCHEMA))
        # 顶层对象 + chapters 元素对象
        self.assertEqual(len(objects), 2)
        for node in objects:
            self.assertIs(node.get('additionalProperties'), False)
            self.assertEqual(set(node['required']), set(node['properties']))

    def test_top_level_schema_is_object(self):
        """root 必须是对象（DeepSeek json_object 降级档不允许根数组）"""
        schema = CHAPTER_SUMMARY_SCHEMA['schema']
        self.assertEqual(schema['type'], 'object')
        self.assertEqual(set(schema['properties']), {'chapters'})
        self.assertEqual(schema['required'], ['chapters'])

    def test_chapters_items_have_schema(self):
        chapters = CHAPTER_SUMMARY_SCHEMA['schema']['properties']['chapters']
        self.assertEqual(chapters['type'], 'array')
        self.assertIn('items', chapters)
        self.assertEqual(
            set(chapters['items']['properties']),
            {'chapter_number', 'title', 'summary'},
        )

    def test_wrapper_name_and_strict_flag(self):
        self.assertEqual(CHAPTER_SUMMARY_SCHEMA['name'], 'chapter_summary')
        self.assertIs(CHAPTER_SUMMARY_SCHEMA['strict'], True)


class SchemaMatchesPromptContractTest(TestCase):
    """schema 字段 == 提示词「输出格式」示例字段（同一份契约两处同改）"""

    def test_chapters_key_in_both_prompts(self):
        self.assertIn('chapters', CHAPTER_OUTLINE_SYSTEM_PROMPT)
        self.assertIn('chapters', CHAPTER_OUTLINE_USER_PROMPT)

    def test_chapter_fields_in_prompts(self):
        for field in ('chapter_number', 'title', 'summary'):
            self.assertIn(field, CHAPTER_OUTLINE_SYSTEM_PROMPT)
            self.assertIn(field, CHAPTER_OUTLINE_USER_PROMPT)

    def test_prompts_no_longer_output_bare_array(self):
        """输出契约已是对象包裹，禁止恢复裸数组结构（root array 在 json_object 降级档会 400）"""
        self.assertNotIn('只输出一个 JSON 数组', CHAPTER_OUTLINE_SYSTEM_PROMPT)
        self.assertNotIn('只输出数组本身', CHAPTER_OUTLINE_USER_PROMPT)


ALL_SCHEMAS = [
    CHAPTER_SUMMARY_SCHEMA,
    CHAPTER_AUDIT_SCHEMA,
    CHAPTER_BATCH_CHECK_SCHEMA,
    CHAPTER_BATCH_FIX_SCHEMA,
    CHAPTER_READER_REVIEW_SCHEMA,
    CHAPTER_SPLIT_SCHEMA,
    CHAPTER_CHAT_SCHEMA,
    CHAPTER_STATE_EXTRACT_SCHEMA,
]


class NewSchemasStrictShapeTest(TestCase):
    """审核 / 批量校验 / 批量修复 / 读者审阅 / 拆分 的 schema 统一 strict 形态"""

    def test_root_is_object_wrapped(self):
        for schema in ALL_SCHEMAS:
            with self.subTest(name=schema['name']):
                self.assertEqual(schema['schema']['type'], 'object')
                self.assertIs(schema['strict'], True)

    def test_every_object_is_strict(self):
        """每个 object 节点都必须 additionalProperties=False 且 required==properties"""
        for schema in ALL_SCHEMAS:
            for node in _walk_objects(schema):
                with self.subTest(name=schema['name'], node=node.get('type')):
                    self.assertIs(node.get('additionalProperties'), False)
                    self.assertEqual(set(node['required']), set(node['properties']))

    def test_arrays_have_items(self):
        """所有 array 节点必须带 items"""
        def walk_arrays(node):
            if isinstance(node, dict):
                if node.get('type') == 'array':
                    yield node
                for value in node.values():
                    yield from walk_arrays(value)
            elif isinstance(node, list):
                for value in node:
                    yield from walk_arrays(value)

        for schema in ALL_SCHEMAS:
            for node in walk_arrays(schema):
                with self.subTest(name=schema['name']):
                    self.assertIn('items', node)

    def test_submit_batch_fix_root_only_chapters(self):
        self.assertEqual(
            set(CHAPTER_BATCH_FIX_SCHEMA['schema']['properties']), {'chapters'}
        )
        self.assertEqual(CHAPTER_SPLIT_SCHEMA['schema']['required'], ['chapters'])


class AuditSchemaMatchesPromptTest(TestCase):
    """单章审核：schema 字段与 CHAPTER_AUDIT_SYSTEM_PROMPT 输出契约一致"""

    def test_scores_five_dimensions(self):
        dims = CHAPTER_AUDIT_SCHEMA['schema']['properties']['scores']['properties']
        self.assertEqual(set(dims), {'continuity', 'logic', 'character', 'plot', 'writing'})
        for dim in dims:
            self.assertIn(dim, CHAPTER_AUDIT_SYSTEM_PROMPT)

    def test_audit_severity_enum_in_prompt(self):
        for sev in ('high', 'medium', 'low'):
            self.assertIn(sev, CHAPTER_AUDIT_SYSTEM_PROMPT)


class SplitSchemaMatchesPromptTest(TestCase):
    """章节拆分：契约从裸数组改为对象包裹，三个 prompt 同步"""

    def test_no_bare_array_in_split_prompts(self):
        for prompt in (CHAPTER_SPLIT_SYSTEM_PROMPT, CHAPTER_SPLIT_USER_PROMPT,
                       CHAPTER_SPLIT_BY_PLOT_USER_PROMPT):
            self.assertNotIn('只输出一个 JSON 数组', prompt)
            self.assertIn('chapters', prompt)
            self.assertIn('"chapters"', prompt)

    def test_split_fields_in_prompt(self):
        for field in ('chapter_number', 'title', 'content'):
            self.assertIn(field, CHAPTER_SPLIT_SYSTEM_PROMPT)
            self.assertIn(field, CHAPTER_SPLIT_USER_PROMPT)


class BatchSchemaMatchesPromptTest(TestCase):
    """批量校验 / 批量修复：契约与提示词输出段一致"""

    def test_batch_check_fields_in_prompt(self):
        schema_props = CHAPTER_BATCH_CHECK_SCHEMA['schema']['properties']
        for field in ('overall_assessment', 'issues', 'cross_chapter_issues'):
            self.assertIn(field, schema_props)
            self.assertIn(field, CHAPTER_BATCH_CHECK_SYSTEM_PROMPT)

    def test_batch_fix_wrapped_not_bare_array(self):
        self.assertIn('chapters', CHAPTER_BATCH_FIX_SYSTEM_PROMPT)
        for field in ('chapter_number', 'title', 'content'):
            self.assertIn(field, CHAPTER_BATCH_FIX_SYSTEM_PROMPT)


class ReaderReviewSchemaMatchesPromptTest(TestCase):
    """读者审阅：schema 字段与提示词契约一致"""

    def test_reader_review_fields_in_prompt(self):
        schema_props = CHAPTER_READER_REVIEW_SCHEMA['schema']['properties']
        for field in ('batch_overall_score', 'batch_overall_comment',
                      'chapter_reviews', 'cross_chapter_issues'):
            self.assertIn(field, schema_props)
            self.assertIn(field, READER_REVIEW_SYSTEM_PROMPT)


class ChatSchemaMatchesPromptTest(TestCase):
    """章节对话改写：schema 字段 == 提示词「返回格式」契约一致"""

    def test_chat_fields_in_prompt(self):
        schema_props = CHAPTER_CHAT_SCHEMA['schema']['properties']
        self.assertEqual(set(schema_props), {'response', 'content', 'title'})
        for field in ('response', 'content', 'title'):
            self.assertIn(field, CHAPTER_CHAT_WRITE_USER_PROMPT)

    def test_chat_wrapper_name_and_strict(self):
        self.assertEqual(CHAPTER_CHAT_SCHEMA['name'], 'chapter_chat')
        self.assertIs(CHAPTER_CHAT_SCHEMA['strict'], True)
        self.assertEqual(
            set(CHAPTER_CHAT_SCHEMA['schema']['required']),
            {'response', 'content', 'title'},
        )


class StateExtractSchemaTest(TestCase):
    """角色动态状态提取：strict 形态 + root 对象 + 字段与提示词输出契约一致"""

    _DIMS = {
        'current_location', 'power_level', 'faction', 'identity',
        'emotional_state', 'physical_state', 'relationship_changes', 'ability_progress',
    }

    def test_wrapper_name_strict_and_root_object(self):
        self.assertEqual(CHAPTER_STATE_EXTRACT_SCHEMA['name'], 'chapter_state_extract')
        self.assertIs(CHAPTER_STATE_EXTRACT_SCHEMA['strict'], True)
        schema = CHAPTER_STATE_EXTRACT_SCHEMA['schema']
        self.assertEqual(schema['type'], 'object')
        self.assertEqual(
            set(schema['properties']),
            {'state_updates', 'new_characters', 'timeline_events', 'current_story_time'},
        )
        self.assertEqual(set(schema['required']), set(schema['properties']))

    def test_updates_all_dimensions_required(self):
        """无变化的维度用哨兵占位，故 9 个维度全部 required（strict 禁用可空联合类型）"""
        updates = (
            CHAPTER_STATE_EXTRACT_SCHEMA['schema']['properties']['state_updates']
            ['items']['properties']['updates']
        )
        self.assertIs(updates['additionalProperties'], False)
        self.assertEqual(set(updates['properties']), self._DIMS | {'key_events'})
        self.assertEqual(set(updates['required']), self._DIMS | {'key_events'})
        self.assertEqual(updates['properties']['key_events']['type'], 'array')

    def test_current_story_time_required_object(self):
        cst = CHAPTER_STATE_EXTRACT_SCHEMA['schema']['properties']['current_story_time']
        self.assertEqual(cst['type'], 'object')
        self.assertEqual(set(cst['required']), {'year', 'month'})
        self.assertIs(cst['additionalProperties'], False)

    def test_new_characters_and_events_required_fields(self):
        props = CHAPTER_STATE_EXTRACT_SCHEMA['schema']['properties']
        char_item = props['new_characters']['items']
        self.assertEqual(
            set(char_item['required']),
            {'name', 'role_type', 'gender', 'age', 'identity',
             'faction', 'tagline', 'content', 'relationships', 'summary'},
        )
        event_item = props['timeline_events']['items']
        self.assertEqual(
            set(event_item['required']),
            {'title', 'description', 'location', 'characters', 'event_type',
             'start_year', 'start_month', 'end_year', 'end_month', 'is_time_estimated'},
        )

    def test_prompt_contract_matches_schema(self):
        """四个顶层字段 + 9 个维度 + 哨兵说明都要出现在提示词输出契约里"""
        for field in ('state_updates', 'new_characters', 'timeline_events',
                      'current_story_time'):
            self.assertIn(field, CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT)
        for dim in self._DIMS:
            self.assertIn(dim, CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT)
        self.assertIn('key_events', CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT)
        # 空值 / 未知用哨兵表达，不再出现 null
        self.assertIn('空字符串', CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT)
        self.assertNotIn('返回 null', CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT)

    def test_no_union_null_types(self):
        """strict 不支持 anyOf/oneOf 与可空联合类型"""
        def walk(node):
            if isinstance(node, dict):
                self.assertNotIn('anyOf', node)
                self.assertNotIn('oneOf', node)
                self.assertNotIsInstance(node.get('type'), list)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(CHAPTER_STATE_EXTRACT_SCHEMA)