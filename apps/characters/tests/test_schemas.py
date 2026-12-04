"""
apps.characters.schemas 守护测试

保证 JSON Schema 强约束与提示词侧契约（`CHARACTER_OUTPUT_SCHEMA`）、
冲突字段白名单（`CONFLICT_UPDATE_FIELDS`）三者不漂移。

运行命令:
    python manage.py test apps.characters.tests.test_schemas --keepdb -v2
"""
import re

from django.test import TestCase

from apps.characters.constants import CONFLICT_FIELD_LABELS, CONFLICT_UPDATE_FIELDS
from apps.characters.prompts import (
    CHARACTER_CHECK_SYSTEM_PROMPT,
    CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT,
    CHARACTER_FROM_VOLUME_SYSTEM_PROMPT,
    CHARACTER_GENERATE_SYSTEM_PROMPT,
    CHARACTER_OPTIMIZE_SYSTEM_PROMPT,
    CHARACTER_OUTPUT_SCHEMA,
    CHARACTER_POLISH_SYSTEM_PROMPT,
)
from apps.characters.schemas import (
    CHARACTER_CHECK_ISSUES_MAX,
    CHARACTER_CHECK_SCHEMA,
    CHARACTER_EXTRACT_SCHEMA,
    CHARACTER_GENERATE_SCHEMA,
    CHARACTER_ITEM_SCHEMA,
    CHARACTER_OPTIMIZE_SCHEMA,
    CHARACTER_POLISH_SCHEMA,
    CHARACTER_PROFILE_SCHEMA,
    CONFLICT_ITEM_SCHEMA,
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
        objects = list(_walk_objects(CHARACTER_EXTRACT_SCHEMA))
        # 顶层对象 + 角色对象 + 关系对象 + 冲突对象 + changes 对象
        self.assertEqual(len(objects), 5)
        for node in objects:
            self.assertIs(node.get('additionalProperties'), False)
            self.assertEqual(set(node['required']), set(node['properties']))

    def test_array_items_have_item_schema(self):
        empty_items = []

        def visit(node):
            if isinstance(node, dict):
                if node.get('type') == 'array' and 'items' not in node:
                    empty_items.append(node)
                for value in node.values():
                    visit(value)
            elif isinstance(node, list):
                for value in node:
                    visit(value)

        visit(CHARACTER_EXTRACT_SCHEMA)
        self.assertEqual(empty_items, [])

    def test_optional_value_expressed_as_nullable_type(self):
        """age 为可空整数（大纲未写年龄时填 null，不得编造）"""
        self.assertEqual(CHARACTER_ITEM_SCHEMA['properties']['age']['type'],
                         ['integer', 'null'])

    def test_wrapper_name_and_strict_flag(self):
        self.assertEqual(CHARACTER_EXTRACT_SCHEMA['name'], 'character_extract')
        self.assertIs(CHARACTER_EXTRACT_SCHEMA['strict'], True)
        self.assertEqual(set(CHARACTER_EXTRACT_SCHEMA['schema']['properties']),
                         {'characters', 'conflicts'})


class SchemaMatchesPromptContractTest(TestCase):
    """schema 字段 ⊆ 提示词侧的 `CHARACTER_OUTPUT_SCHEMA` 文本（同一份契约两处同改）"""

    def test_character_fields_match_prompt_text(self):
        # 顶层字段缩进 2 空格，relationships 元素字段缩进 6 空格
        top_level = set(re.findall(r'^  "(\w+)":', CHARACTER_OUTPUT_SCHEMA, re.MULTILINE))
        nested = set(re.findall(r'^      "(\w+)":', CHARACTER_OUTPUT_SCHEMA, re.MULTILINE))

        self.assertEqual(set(CHARACTER_ITEM_SCHEMA['properties']), top_level)
        self.assertEqual(
            set(CHARACTER_ITEM_SCHEMA['properties']['relationships']['items']['properties']),
            nested,
        )

    def test_prompts_declare_object_contract(self):
        """两条抽取提示词都声明了 `characters` / `conflicts` 顶层字段"""
        for prompt in (CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT,
                       CHARACTER_FROM_VOLUME_SYSTEM_PROMPT):
            self.assertIn('"characters"', prompt)
            self.assertIn('"conflicts"', prompt)


class ConflictFieldWhitelistTest(TestCase):
    """`changes.field` 的 enum 必须与白名单、中文标签严格一致"""

    def test_enum_equals_whitelist(self):
        enum = CONFLICT_ITEM_SCHEMA['properties']['changes']['items']['properties']['field']['enum']
        self.assertEqual(enum, list(CONFLICT_UPDATE_FIELDS))

    def test_labels_cover_whitelist(self):
        self.assertEqual(set(CONFLICT_FIELD_LABELS), set(CONFLICT_UPDATE_FIELDS))

    def test_content_and_relationships_not_writable(self):
        """`content` / `relationships` 永不自动覆盖，不得出现在白名单"""
        self.assertNotIn('content', CONFLICT_UPDATE_FIELDS)
        self.assertNotIn('relationships', CONFLICT_UPDATE_FIELDS)


# ============ 生成 / 润色 / 检测 / 优化 4 个同步接口的新 schema ============

WRAPPED_CALL_SCHEMAS = [
    CHARACTER_GENERATE_SCHEMA,
    CHARACTER_CHECK_SCHEMA,
    CHARACTER_OPTIMIZE_SCHEMA,
]
# 润色 root 即角色对象自身（CHARACTER_PROFILE），不在 WRAPPED_CALL_SCHEMAS 之列
ALL_CALL_SCHEMAS = [
    CHARACTER_GENERATE_SCHEMA,
    CHARACTER_POLISH_SCHEMA,
    CHARACTER_CHECK_SCHEMA,
    CHARACTER_OPTIMIZE_SCHEMA,
]


class NewCallSiteSchemasStrictTest(TestCase):
    """4 个新调用点 schema 统一 strict 形态 / root 对象 / 数组带 items"""

    def test_all_objects_are_strict(self):
        for schema in ALL_CALL_SCHEMAS:
            for node in _walk_objects(schema):
                with self.subTest(name=schema['name']):
                    self.assertIs(node.get('additionalProperties'), False)
                    self.assertEqual(set(node['required']), set(node['properties']))

    def test_arrays_have_items(self):
        def walk_arrays(node):
            if isinstance(node, dict):
                if node.get('type') == 'array':
                    yield node
                for value in node.values():
                    yield from walk_arrays(value)
            elif isinstance(node, list):
                for value in node:
                    yield from walk_arrays(value)

        for schema in ALL_CALL_SCHEMAS:
            for node in walk_arrays(schema):
                with self.subTest(name=schema['name']):
                    self.assertIn('items', node)

    def test_wrapped_schemas_root_is_object(self):
        for schema in WRAPPED_CALL_SCHEMAS:
            with self.subTest(name=schema['name']):
                self.assertEqual(schema['schema']['type'], 'object')
                self.assertIs(schema['strict'], True)

    def test_wrapper_top_keys(self):
        self.assertEqual(
            set(CHARACTER_GENERATE_SCHEMA['schema']['properties']), {'characters'})
        self.assertEqual(
            set(CHARACTER_CHECK_SCHEMA['schema']['properties']), {'issues'})
        self.assertEqual(
            set(CHARACTER_OPTIMIZE_SCHEMA['schema']['properties']), {'operations'})

    def test_polish_root_is_profile_object(self):
        self.assertEqual(CHARACTER_POLISH_SCHEMA['schema'], CHARACTER_PROFILE_SCHEMA)

    def test_profile_uses_tags_not_tagline(self):
        """生成/润色角色对象用 `tags`（关键词字符串），区别于抽取版 `tagline`"""
        self.assertIn('tags', CHARACTER_PROFILE_SCHEMA['properties'])
        self.assertNotIn('tagline', CHARACTER_PROFILE_SCHEMA['properties'])
        self.assertEqual(CHARACTER_PROFILE_SCHEMA['properties']['tags']['type'], 'string')

    def test_enums_explicit(self):
        issue = CHARACTER_CHECK_SCHEMA['schema']['properties']['issues']['items']
        self.assertEqual(
            issue['properties']['type']['enum'],
            ['contradiction', 'duplicate', 'conflict', 'missing', 'unreasonable'],
        )
        self.assertEqual(
            issue['properties']['severity']['enum'], ['high', 'medium', 'low'])
        op = CHARACTER_OPTIMIZE_SCHEMA['schema']['properties']['operations']['items']
        self.assertEqual(op['properties']['type']['enum'], ['modify', 'add', 'delete'])


class NewSchemasMatchPromptContractTest(TestCase):
    """schema 字段 / 对象包裹与提示词「输出格式」段一致（同一份契约两处同改）"""

    def test_generate_wrapped_not_bare_array(self):
        self.assertIn('characters', CHARACTER_GENERATE_SYSTEM_PROMPT)
        self.assertNotIn('生成多个角色时输出JSON数组', CHARACTER_GENERATE_SYSTEM_PROMPT)

    def test_generate_profile_fields_in_prompt(self):
        for field in ('name', 'gender', 'role_type', 'age', 'identity',
                      'faction', 'tags', 'content', 'relationships'):
            self.assertIn(field, CHARACTER_GENERATE_SYSTEM_PROMPT)

    def test_polish_profile_fields_in_prompt(self):
        for field in ('name', 'gender', 'role_type', 'age', 'identity',
                      'faction', 'tags', 'content', 'relationships'):
            self.assertIn(field, CHARACTER_POLISH_SYSTEM_PROMPT)

    def test_check_issues_wrapped_and_enum_in_prompt(self):
        self.assertIn('issues', CHARACTER_CHECK_SYSTEM_PROMPT)
        for enum in ('contradiction', 'duplicate', 'conflict', 'missing', 'unreasonable'):
            self.assertIn(enum, CHARACTER_CHECK_SYSTEM_PROMPT)
        for sev in ('high', 'medium', 'low'):
            self.assertIn(sev, CHARACTER_CHECK_SYSTEM_PROMPT)

    def test_optimize_wrapped_not_bare_array(self):
        self.assertIn('operations', CHARACTER_OPTIMIZE_SYSTEM_PROMPT)
        self.assertIn('"operations"', CHARACTER_OPTIMIZE_SYSTEM_PROMPT)
        self.assertNotIn('最外层直接为数组', CHARACTER_OPTIMIZE_SYSTEM_PROMPT)
        for op in ('modify', 'add', 'delete'):
            self.assertIn(op, CHARACTER_OPTIMIZE_SYSTEM_PROMPT)


class CheckIssuesCapTest(TestCase):
    """角色检测条数上限：schema `maxItems` 与提示词上限必须一致

    背景：strict 模式只约束结构、不约束数组长度，「每个角色 × 每个 content 章节缺失」
    的组合枚举会让条数溢出（实测 21 个角色产出 830 条）→ 撞满 max_tokens 被截断 → 500。
    """

    def test_issues_has_max_items(self):
        issues = CHARACTER_CHECK_SCHEMA['schema']['properties']['issues']
        self.assertEqual(issues.get('maxItems'), CHARACTER_CHECK_ISSUES_MAX)

    def test_prompt_declares_same_cap(self):
        self.assertIn(f'{CHARACTER_CHECK_ISSUES_MAX} 条', CHARACTER_CHECK_SYSTEM_PROMPT)

    def test_prompt_requires_merging_same_kind(self):
        self.assertIn('同类问题必须合并', CHARACTER_CHECK_SYSTEM_PROMPT)
