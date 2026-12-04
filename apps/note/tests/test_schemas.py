"""
apps.note.schemas 守护测试

保证随手记润色 JSON Schema 强约束与提示词侧契约
（`NOTE_POLISH_SYSTEM_PROMPT` / `NOTE_POLISH_USER_PROMPT` 的「输出格式」段）不漂移。

运行命令:
    python manage.py test apps.note.tests.test_schemas --keepdb -v2
"""
from django.test import TestCase

from apps.note.prompts import NOTE_POLISH_SYSTEM_PROMPT, NOTE_POLISH_USER_PROMPT
from apps.note.schemas import NOTE_POLISH_SCHEMA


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


class NotePolishSchemaShapeTest(TestCase):
    """note_polish schema 的 strict 形态"""

    def test_root_is_object(self):
        schema = NOTE_POLISH_SCHEMA
        self.assertEqual(schema['name'], 'note_polish')
        self.assertIs(schema['strict'], True)
        self.assertEqual(schema['schema']['type'], 'object')
        self.assertEqual(set(schema['schema']['properties']), {'title', 'content'})
        self.assertEqual(schema['schema']['required'], ['title', 'content'])

    def test_objects_are_strict(self):
        for node in _walk_objects(NOTE_POLISH_SCHEMA):
            self.assertIs(node.get('additionalProperties'), False)
            self.assertEqual(set(node['required']), set(node['properties']))

    def test_fields_match_prompt_contract(self):
        """schema 字段 == 提示词「输出格式」示例字段"""
        self.assertIn('"title"', NOTE_POLISH_USER_PROMPT)
        self.assertIn('"content"', NOTE_POLISH_USER_PROMPT)

    def test_prompt_requires_object_not_array(self):
        self.assertNotIn('JSON 数组', NOTE_POLISH_SYSTEM_PROMPT)
        self.assertNotIn('JSON 数组', NOTE_POLISH_USER_PROMPT)