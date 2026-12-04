"""
chapter 提示词格式测试

覆盖 LLM 重构 2.5：去 `CONTENT_*` / `ITEM_*` 分隔符，统一为标准 JSON 数组 / 纯文本输出。

运行命令:
    python manage.py test apps.chapter.tests.test_prompts --keepdb -v2
"""
from django.test import TestCase

from apps.chapter import prompts


class NoSeparatorFormatTest(TestCase):
    """提示词不得再依赖分隔符（分隔符解析已从前端 / 后端移除）"""

    def test_content_prompt_is_plain_text(self):
        """逐章正文提示词输出纯文本，无分隔符"""
        self.assertNotIn('═', prompts.CHAPTER_CONTENT_SYSTEM_PROMPT)
        self.assertIn('直接输出章节正文纯文本', prompts.CHAPTER_CONTENT_SYSTEM_PROMPT)

    def test_content_user_prompt_has_single_chapter_fields(self):
        """逐章正文 User 提示词包含单章概述与上一章衔接字段"""
        self.assertNotIn('═', prompts.CHAPTER_CONTENT_USER_PROMPT)
        self.assertIn('{chapter_title}', prompts.CHAPTER_CONTENT_USER_PROMPT)
        self.assertIn('{chapter_summary}', prompts.CHAPTER_CONTENT_USER_PROMPT)
        self.assertIn('{prev_chapter_tail}', prompts.CHAPTER_CONTENT_USER_PROMPT)

    def test_split_prompts_are_wrapped_object(self):
        """拆分提示词（系统 / 按字数 / 按情节）均改为对象包裹（root array 在 json_object 档会 400）"""
        for text in (
            prompts.CHAPTER_SPLIT_SYSTEM_PROMPT,
            prompts.CHAPTER_SPLIT_USER_PROMPT,
            prompts.CHAPTER_SPLIT_BY_PLOT_USER_PROMPT,
        ):
            self.assertNotIn('═', text)
            self.assertNotIn('JSON 数组', text)
            self.assertIn('JSON 对象', text)
            self.assertIn('"chapters"', text)

    def test_audit_prompt_is_json_object(self):
        """审核提示词输出标准 JSON 对象（问题 + 评分合并），无 ITEM 分隔符"""
        self.assertNotIn('═', prompts.CHAPTER_AUDIT_USER_PROMPT)
        self.assertIn('JSON格式返回审核结果', prompts.CHAPTER_AUDIT_USER_PROMPT)
        self.assertIn('"scores"', prompts.CHAPTER_AUDIT_SYSTEM_PROMPT)
        self.assertIn('"issues"', prompts.CHAPTER_AUDIT_SYSTEM_PROMPT)

    def test_outline_prompt_includes_cornerstone(self):
        """章节概述生成提示词需带世界观与项目大纲（不可违反）"""
        self.assertIn('{worldview}', prompts.CHAPTER_OUTLINE_SYSTEM_PROMPT)
        self.assertIn('{project_outline}', prompts.CHAPTER_OUTLINE_SYSTEM_PROMPT)

    def test_outline_prompt_example_is_not_single_item(self):
        """输出示例不得只给 1 个元素

        单元素示例会把模型锚成「只输出一章」（实测 mimo-v2.6-flash 在 50 章卷上
        每幕只回 1~2 章且 summary 截断），故示例必须多元素 + 明示元素个数要求。
        """
        for text in (
            prompts.CHAPTER_OUTLINE_SYSTEM_PROMPT,
            prompts.CHAPTER_OUTLINE_USER_PROMPT,
        ):
            start = text.index('"chapters"')
            example = text[start:text.index(']', start) + 1]
            self.assertGreaterEqual(example.count('"chapter_number"'), 2, example)
            self.assertIn('元素个数必须等于', text)

    def test_outline_prompt_includes_characters_and_constraints(self):
        """E8：概述生成需带人物清单，且卷级约束在卷大纲之前单独前置"""
        self.assertIn('{characters}', prompts.CHAPTER_OUTLINE_SYSTEM_PROMPT)
        self.assertIn('{volume_constraints}', prompts.CHAPTER_OUTLINE_USER_PROMPT)
        self.assertLess(
            prompts.CHAPTER_OUTLINE_USER_PROMPT.index('{volume_constraints}'),
            prompts.CHAPTER_OUTLINE_USER_PROMPT.index('{volume_outline}'),
        )
