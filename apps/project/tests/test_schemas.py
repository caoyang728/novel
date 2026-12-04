"""
apps.project.schemas 守护测试

保证书名候选 / 简介完善的 JSON Schema 强约束与提示词侧契约
（`PROJECT_TITLE_SUGGEST_*` / `PROJECT_INFO_OPTIMIZE_*` 的「输出格式」段）不漂移。

运行命令:
    python manage.py test apps.project.tests.test_schemas --keepdb -v2
"""
from django.test import TestCase

from apps.project.prompts import (
    PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT,
    PROJECT_TITLE_SUGGEST_USER_PROMPT,
    PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT,
)
from apps.project.schemas import PROJECT_TITLE_SCHEMA, PROJECT_INFO_SCHEMA


def _walk_objects(node):
    if isinstance(node, dict):
        if node.get('type') == 'object':
            yield node
        for value in node.values():
            yield from _walk_objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_objects(value)


ALL_SCHEMAS = [PROJECT_TITLE_SCHEMA, PROJECT_INFO_SCHEMA]


class ProjectSchemasStrictShapeTest(TestCase):
    """root 必须是对象（DeepSeek json_object 降级档不允许根数组）"""

    def test_root_is_object(self):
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

        for schema in ALL_SCHEMAS:
            for node in walk_arrays(schema):
                with self.subTest(name=schema['name']):
                    self.assertIn('items', node)


class TitleSchemaTest(TestCase):
    def test_title_root_wrapped_not_bare_array(self):
        schema = PROJECT_TITLE_SCHEMA['schema']
        self.assertEqual(set(schema['properties']), {'titles'})
        self.assertEqual(schema['required'], ['titles'])
        # 数组元素是字符串
        items = schema['properties']['titles']['items']
        self.assertEqual(items, {'type': 'string'})

    def test_title_prompts_no_longer_bare_array(self):
        """输出契约已是对象包裹，禁止恢复裸数组（root array 在 json_object 降级档会 400）"""
        self.assertNotIn('JSON 数组', PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT)
        self.assertIn('"titles"', PROJECT_TITLE_SUGGEST_USER_PROMPT)
        # 顶层示例必须是以 `{"titles":` 开头的对象包裹（模板中即字面 `{{"titles"`）
        self.assertIn('{{"titles"', PROJECT_TITLE_SUGGEST_USER_PROMPT)


class InfoSchemaMatchesPromptTest(TestCase):
    def test_info_fields_in_prompt(self):
        schema_props = PROJECT_INFO_SCHEMA['schema']['properties']
        self.assertEqual(set(schema_props), {'title', 'description'})
        self.assertIn('"title"', PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT)
        self.assertIn('"description"', PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT)