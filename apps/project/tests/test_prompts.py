"""
project 提示词格式测试（阶段 2.8）

断言：提示词不含旧式分隔符（`═` / `*_START` / `*_END`），
结构化输出要求标准 JSON，纯文本输出不做 JSON 约束。

运行命令:
    python manage.py test apps.project.tests.test_prompts --keepdb
"""
from django.test import SimpleTestCase

from apps.project import prompts


class NoSeparatorFormatTest(SimpleTestCase):
    """去分隔符 + 标准 JSON / TEXT 输出"""

    def _all_prompts(self):
        """收集模块内所有字符串常量（含模板）"""
        values = []
        for name in dir(prompts):
            if name.startswith('_'):
                continue
            value = getattr(prompts, name)
            if isinstance(value, str):
                values.append((name, value))
        return values

    def test_no_separator_markers(self):
        """所有提示词不含 `═` 分隔符与 START / END 标记"""
        for name, value in self._all_prompts():
            self.assertNotIn('═', value, f'{name} 含分隔符')
            for marker in ('TITLE_START', 'TITLE_END', 'CONTENT_START', 'CONTENT_END',
                           'ITEM_START', 'ITEM_END'):
                self.assertNotIn(marker, value, f'{name} 含旧标记 {marker}')

    def test_json_prompts_require_json(self):
        """JSON 类提示词明确要求返回 JSON"""
        for name in ('PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT',
                     'PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT'):
            value = getattr(prompts, name)
            self.assertIn('JSON', value, f'{name} 未要求 JSON')

    def test_text_prompts_have_no_json_requirement(self):
        """纯文本类提示词不要求 JSON"""
        for name in ('PROJECT_TITLE_SUGGEST_USER_PROMPT', 'PROJECT_INFO_OPTIMIZE_USER_PROMPT'):
            value = getattr(prompts, name)
            self.assertNotIn('JSON', value, f'{name} 不应要求 JSON')

    def test_json_prompts_format_variables(self):
        """模板类提示词的字面花括号已转义，可正常 format"""
        formatted = prompts.PROJECT_TITLE_SUGGEST_USER_PROMPT.format(reference='当前书名：退婚之后')
        self.assertIn('当前书名：退婚之后', formatted)
        formatted = prompts.PROJECT_INFO_OPTIMIZE_USER_PROMPT.format(
            optimize_instruction='只优化书名。',
            title='T', description='D', worldview='W', outline='O',
        )
        self.assertIn('只优化书名。', formatted)
        self.assertIn('T', formatted)

    def test_optimize_instruction_variants(self):
        """优化目标指令按开关组合返回不同文案"""
        both = prompts.build_project_optimize_instruction(True, True)
        self.assertEqual(both, prompts.PROJECT_INFO_OPTIMIZE_TARGET_BOTH)
        self.assertEqual(
            prompts.build_project_optimize_instruction(True, False),
            prompts.PROJECT_INFO_OPTIMIZE_TARGET_TITLE_ONLY,
        )
        self.assertEqual(
            prompts.build_project_optimize_instruction(False, True),
            prompts.PROJECT_INFO_OPTIMIZE_TARGET_DESCRIPTION_ONLY,
        )

    def test_title_reference_templates(self):
        """候选书名的两种参考信息来源均可正常格式化"""
        from_title = prompts.PROJECT_TITLE_REFERENCE_FROM_TITLE.format(title='退婚之后')
        self.assertIn('退婚之后', from_title)
        from_outline = prompts.PROJECT_TITLE_REFERENCE_FROM_OUTLINE.format(outline='大纲内容')
        self.assertIn('大纲内容', from_outline)
