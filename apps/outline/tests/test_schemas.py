"""
apps.outline.schemas 守护测试

保证大纲冲突检查 / 大纲构建的 JSON Schema 强约束与提示词侧契约
（`OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT` → 「输出格式」段）不漂移。

运行命令:
    python manage.py test apps.outline.tests.test_schemas --keepdb -v2
"""
from django.test import TestCase

from apps.project.utils import PATCH_LIST_SCHEMA, validate_patch_data
from apps.outline.prompts import OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT
from apps.outline.schemas import OUTLINE_BUILD_SCHEMA, OUTLINE_CONFLICT_CHECK_SCHEMA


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


def _check_array_items(node, empty_items):
    """深度遍历，找出所有未带 `items` 的 array"""
    if isinstance(node, dict):
        if node.get('type') == 'array' and 'items' not in node:
            empty_items.append(node)
        for value in node.values():
            _check_array_items(value, empty_items)
    elif isinstance(node, list):
        for value in node:
            _check_array_items(value, empty_items)


class StrictSchemaShapeTest(TestCase):
    """strict 模式的硬性形态：additionalProperties=False 且 required 覆盖全部属性"""

    def test_outline_build_objects_are_strict(self):
        for node in _walk_objects(OUTLINE_BUILD_SCHEMA):
            self.assertIs(node.get('additionalProperties'), False)
            self.assertEqual(set(node['required']), set(node['properties']))

    def test_conflict_check_objects_are_strict(self):
        objects = list(_walk_objects(OUTLINE_CONFLICT_CHECK_SCHEMA))
        # 顶层对象 + patch 项对象
        self.assertEqual(len(objects), 2)
        for node in objects:
            self.assertIs(node.get('additionalProperties'), False)
            self.assertEqual(set(node['required']), set(node['properties']))

    def test_arrays_all_have_items(self):
        empty_items = []
        _check_array_items(OUTLINE_CONFLICT_CHECK_SCHEMA, empty_items)
        self.assertEqual(empty_items, [])

    def test_wrapper_name_and_strict_flag(self):
        self.assertEqual(OUTLINE_CONFLICT_CHECK_SCHEMA['name'], 'outline_conflict_check')
        self.assertIs(OUTLINE_CONFLICT_CHECK_SCHEMA['strict'], True)

    def test_conflict_patch_item_requires_reason(self):
        schema = OUTLINE_CONFLICT_CHECK_SCHEMA['schema']
        patch_item = schema['properties']['patch_list']['items']
        self.assertEqual(patch_item['required'], ['old_snippet', 'new_snippet', 'reason'])


class ConflictCheckSchemaMatchesPromptTest(TestCase):
    """schema 字段 == 提示词「输出格式」示例字段（同一份契约两处同改）"""

    TOP_LEVEL_FIELDS = ('patch_list', 'reply', 'question', 'options')
    PATCH_FIELDS = ('old_snippet', 'new_snippet', 'reason')

    def test_top_level_fields_in_prompt(self):
        for field in self.TOP_LEVEL_FIELDS:
            self.assertIn(field, OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT)

    def test_patch_fields_in_prompt(self):
        for field in self.PATCH_FIELDS:
            self.assertIn(field, OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT)

    def test_schema_fields_match_prompt_contract(self):
        props = OUTLINE_CONFLICT_CHECK_SCHEMA['schema']['properties']
        self.assertEqual(set(props), set(self.TOP_LEVEL_FIELDS))
        patch_props = props['patch_list']['items']['properties']
        self.assertEqual(set(patch_props), set(self.PATCH_FIELDS))


class ValidatePatchDataCompatTest(TestCase):
    """冲突检查复用 `validate_patch_data` 兜底，须接受带 reason 的业务结构"""

    def test_conflict_payload_passes_validate_patch_data(self):
        data = {
            'patch_list': [
                {'old_snippet': '灵气复苏', 'new_snippet': '魔力复苏',
                 'reason': '世界观术语不一致'},
            ],
            'reply': '已处理冲突', 'question': None, 'options': [],
        }
        self.assertTrue(validate_patch_data(data))

    def test_no_conflict_payload_passes(self):
        data = {'patch_list': [], 'reply': '未发现明显冲突', 'question': None, 'options': []}
        self.assertTrue(validate_patch_data(data))

    def test_non_dict_patch_rejected(self):
        self.assertFalse(validate_patch_data({'patch_list': ['x'], 'reply': None,
                                              'question': None, 'options': []}))

    def test_bad_reason_type_rejected_by_schema_not_validator(self):
        """reason 类型由 schema 强约束（string），业务兜底 validate_patch_data 不重复校验"""
        props = OUTLINE_CONFLICT_CHECK_SCHEMA['schema']['properties']['patch_list']['items']['properties']
        self.assertEqual(props['reason']['type'], 'string')


class OutlineBuildSchemaReuseTest(TestCase):
    """大纲构建继续复用共享 PATCH_LIST_SCHEMA（不派生、不漂移）"""

    def test_wraps_shared_schema(self):
        self.assertIs(OUTLINE_BUILD_SCHEMA['schema'], PATCH_LIST_SCHEMA)