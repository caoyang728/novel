"""
note 提示词测试（阶段 2.7）

断言：提示词不再使用 `════TITLE_START════ / ════CONTENT_START════` 分隔符，
统一要求模型输出标准 JSON（`title` / `content` 两个字段）。
"""
from django.test import TestCase

from apps.note.prompts import NOTE_POLISH_SYSTEM_PROMPT, NOTE_POLISH_USER_PROMPT


class NoSeparatorFormatTest(TestCase):
    """note 提示词去分隔符 + 标准 JSON 输出"""

    def test_no_separator_markers(self):
        """提示词中不得再出现 `═` 分隔符"""
        combined = NOTE_POLISH_SYSTEM_PROMPT + NOTE_POLISH_USER_PROMPT
        self.assertNotIn('═', combined)
        self.assertNotIn('TITLE_START', combined)
        self.assertNotIn('TITLE_END', combined)
        self.assertNotIn('CONTENT_START', combined)
        self.assertNotIn('CONTENT_END', combined)

    def test_user_prompt_requires_json(self):
        """用户提示词要求输出标准 JSON，含 title / content 字段"""
        self.assertIn('JSON', NOTE_POLISH_USER_PROMPT)
        self.assertIn('title', NOTE_POLISH_USER_PROMPT)
        self.assertIn('content', NOTE_POLISH_USER_PROMPT)

    def test_user_prompt_variables(self):
        """用户提示词仅保留 content / title_section 两个变量"""
        self.assertIn('{content}', NOTE_POLISH_USER_PROMPT)
        self.assertIn('{title_section}', NOTE_POLISH_USER_PROMPT)

    def test_user_prompt_formats_with_variables(self):
        """变量可正常格式化（字面 JSON 花括号已转义）"""
        rendered = NOTE_POLISH_USER_PROMPT.format(
            content='原文内容', title_section='原标题：旧标题\n'
        )
        self.assertIn('原文内容', rendered)
        self.assertIn('旧标题', rendered)
        self.assertIn('{"title"', rendered)
