"""
apps.timeline.schemas 守护测试

保证时间线各 JSON Schema 强约束与提示词侧契约（「输出格式」段）不漂移。

运行命令:
    python manage.py test apps.timeline.tests.test_schemas --keepdb -v2
"""
from django.test import TestCase

from apps.timeline.prompts import (
    TIMELINE_GENERATION_PROMPT,
    TIMELINE_INCREMENTAL_PROMPT,
    SINGLE_ITEM_OPTIMIZE_PROMPT,
    TIMELINE_GENERATE_FIELDS_PROMPT,
    TIMELINE_MERGE_PROMPT,
    TIMELINE_CHECK_PROMPT,
    TIMELINE_CHECK_OPTIMIZE_PROMPT,
)
from apps.timeline.schemas import (
    TIMELINE_GENERATION_SCHEMA,
    TIMELINE_CHAT_SCHEMA,
    TIMELINE_SINGLE_OPTIMIZE_SCHEMA,
    TIMELINE_GENERATE_FIELDS_SCHEMA,
    TIMELINE_MERGE_SCHEMA,
    TIMELINE_CHECK_SCHEMA,
    TIMELINE_CHECK_OPTIMIZE_SCHEMA,
)


ALL_SCHEMAS = [
    TIMELINE_GENERATION_SCHEMA,
    TIMELINE_CHAT_SCHEMA,
    TIMELINE_SINGLE_OPTIMIZE_SCHEMA,
    TIMELINE_GENERATE_FIELDS_SCHEMA,
    TIMELINE_MERGE_SCHEMA,
    TIMELINE_CHECK_SCHEMA,
    TIMELINE_CHECK_OPTIMIZE_SCHEMA,
]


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


def _walk_arrays(node):
    """深度遍历，产出所有 `type == 'array'` 节点（校验必须带 items）"""
    if isinstance(node, dict):
        if node.get('type') == 'array':
            yield node
        for value in node.values():
            yield from _walk_arrays(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_arrays(value)


class StrictSchemaShapeTest(TestCase):
    """strict 模式硬性形态：root 是对象、additionalProperties=False、required==properties、数组带 items"""

    def test_root_is_object_wrapped(self):
        for schema in ALL_SCHEMAS:
            with self.subTest(name=schema['name']):
                self.assertEqual(schema['schema']['type'], 'object')
                self.assertIs(schema['strict'], True)

    def test_every_object_is_strict(self):
        for schema in ALL_SCHEMAS:
            for node in _walk_objects(schema):
                with self.subTest(name=schema['name']):
                    self.assertIs(node.get('additionalProperties'), False)
                    self.assertEqual(set(node['required']), set(node['properties']))

    def test_arrays_all_have_items(self):
        for schema in ALL_SCHEMAS:
            for node in _walk_arrays(schema):
                with self.subTest(name=schema['name']):
                    self.assertIn('items', node)

    def test_names_unique_and_kebab(self):
        names = [s['name'] for s in ALL_SCHEMAS]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertRegex(name, r'^[a-z][a-z0-9_]*$')


class ArrayWrapperSchemaTest(TestCase):
    """裸数组→对象包裹场景：generate / chat / check / check_optimize 的 root 只含数组键"""

    def test_generate_wraps_events(self):
        schema = TIMELINE_GENERATION_SCHEMA['schema']
        self.assertEqual(set(schema['properties']), {'events'})
        self.assertEqual(schema['required'], ['events'])
        self.assertEqual(schema['properties']['events']['type'], 'array')

    def test_chat_wraps_items(self):
        schema = TIMELINE_CHAT_SCHEMA['schema']
        self.assertEqual(set(schema['properties']), {'items'})
        self.assertEqual(schema['required'], ['items'])
        self.assertEqual(schema['properties']['items']['type'], 'array')

    def test_check_wraps_issues(self):
        schema = TIMELINE_CHECK_SCHEMA['schema']
        self.assertEqual(set(schema['properties']), {'issues'})
        self.assertEqual(schema['properties']['issues']['type'], 'array')

    def test_check_optimize_wraps_items(self):
        schema = TIMELINE_CHECK_OPTIMIZE_SCHEMA['schema']
        self.assertEqual(set(schema['properties']), {'items'})
        self.assertEqual(schema['properties']['items']['type'], 'array')

    def test_event_item_fields(self):
        props = TIMELINE_GENERATION_SCHEMA['schema']['properties']['events']['items']['properties']
        self.assertEqual(
            set(props),
            {'title', 'content', 'era_unit', 'start_year', 'start_month', 'end_year', 'end_month'},
        )


class SchemaMatchesPromptContractTest(TestCase):
    """schema 字段 == 提示词「输出格式」示例字段（同一份契约两处同改）"""

    def test_generation_fields_in_prompt(self):
        for field in ('events', 'title', 'content', 'era_unit',
                      'start_year', 'start_month', 'end_year', 'end_month'):
            self.assertIn(field, TIMELINE_GENERATION_PROMPT)

    def test_generation_no_bare_array(self):
        self.assertNotIn('只输出一个 JSON 数组', TIMELINE_GENERATION_PROMPT)

    def test_chat_fields_in_prompt(self):
        for field in ('items', 'operation', 'match_title', 'title', 'content'):
            self.assertIn(field, TIMELINE_INCREMENTAL_PROMPT)
        for op in ('add', 'modify', 'delete'):
            self.assertIn(op, TIMELINE_INCREMENTAL_PROMPT)

    def test_chat_no_bare_array(self):
        self.assertNotIn('仅输出一个 JSON 数组', TIMELINE_INCREMENTAL_PROMPT)
        self.assertIn('"items"', TIMELINE_INCREMENTAL_PROMPT)

    def test_single_optimize_fields_in_prompt(self):
        for field in ('title', 'content', 'era_unit', 'start_year', 'end_year', 'end_month'):
            self.assertIn(field, SINGLE_ITEM_OPTIMIZE_PROMPT)

    def test_generate_fields_in_prompt(self):
        for field in ('title', 'content', 'era_unit', 'start_year', 'end_year', 'end_month'):
            self.assertIn(field, TIMELINE_GENERATE_FIELDS_PROMPT)

    def test_merge_fields_in_prompt(self):
        for field in ('title', 'description', 'era_unit', 'start_year', 'end_year', 'end_month'):
            self.assertIn(field, TIMELINE_MERGE_PROMPT)

    def test_check_fields_in_prompt(self):
        for field in ('issues', 'type', 'events', 'id', 'title', 'description'):
            self.assertIn(field, TIMELINE_CHECK_PROMPT)
        for t in ('unreasonable', 'conflict', 'contradiction', 'duplicate', 'pass'):
            self.assertIn(t, TIMELINE_CHECK_PROMPT)

    def test_check_no_bare_array(self):
        self.assertNotIn('只输出一个 JSON 数组', TIMELINE_CHECK_PROMPT)
        self.assertIn('"issues"', TIMELINE_CHECK_PROMPT)

    def test_check_optimize_fields_in_prompt(self):
        for field in ('items', 'match_title', 'title', 'description', 'merge_with',
                      'era_unit', 'start_year', 'end_year', 'end_month'):
            self.assertIn(field, TIMELINE_CHECK_OPTIMIZE_PROMPT)

    def test_check_optimize_no_bare_array(self):
        self.assertNotIn('只输出一个 JSON 数组', TIMELINE_CHECK_OPTIMIZE_PROMPT)
        self.assertIn('"items"', TIMELINE_CHECK_OPTIMIZE_PROMPT)


class DirectObjectSchemaTest(TestCase):
    """本就为单对象的场景（single_optimize / fields / merge）root 字段——不带数组包装"""

    def test_single_optimize_is_object(self):
        schema = TIMELINE_SINGLE_OPTIMIZE_SCHEMA['schema']
        self.assertEqual(schema['type'], 'object')
        self.assertEqual(
            set(schema['properties']),
            {'title', 'content', 'era_unit', 'start_year', 'start_month', 'end_year', 'end_month'},
        )

    def test_generate_fields_is_object(self):
        schema = TIMELINE_GENERATE_FIELDS_SCHEMA['schema']
        self.assertEqual(schema['type'], 'object')
        self.assertEqual(
            set(schema['properties']),
            {'title', 'content', 'era_unit', 'start_year', 'start_month', 'end_year', 'end_month'},
        )

    def test_merge_is_object(self):
        schema = TIMELINE_MERGE_SCHEMA['schema']
        self.assertEqual(schema['type'], 'object')
        self.assertEqual(
            set(schema['properties']),
            {'title', 'description', 'era_unit', 'start_year', 'start_month', 'end_year', 'end_month'},
        )

    def test_check_optimize_item_requires_merge_with(self):
        """检查修复条目 merge_with 为 required（不再用可选联合类型），非合并填 ''"""
        item = TIMELINE_CHECK_OPTIMIZE_SCHEMA['schema']['properties']['items']['items']
        self.assertEqual(item['properties']['merge_with']['type'], 'string')
        self.assertIn('merge_with', item['required'])

    def test_operation_item_enums(self):
        item = TIMELINE_CHAT_SCHEMA['schema']['properties']['items']['items']
        self.assertEqual(item['properties']['operation']['enum'], ['add', 'modify', 'delete'])
        # delete 也必须输出全字段，故无 and/or 联合类型
        self.assertEqual(item['required'], ['operation', 'match_title', 'title', 'content',
                                            'era_unit', 'start_year', 'start_month',
                                            'end_year', 'end_month'])