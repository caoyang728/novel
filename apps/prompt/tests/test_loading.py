"""取词入口 `loader.get_prompt` / `build_prompt` 测试

架构定位：提示词的运行时唯一真源是各 app 的 `prompts.py`
常量，业务代码直接 `import` 使用；本模块只服务「优化基线快照」与「管理页试渲染」，
**不查库、不做白名单开关**。

覆盖用例：
- key 不在注册表 → `KeyError`（fail fast）；
- 返回的就是代码常量（对象同一性）；
- 无论库里有多少存档版本，取词都不查库、不受影响；
- `build_prompt` 取词 + 渲染一体。
"""
from django.test import TestCase

from apps.prompt.loader import build_prompt, get_prompt
from apps.prompt.models import PromptRevision
from apps.prompt.registry import PROMPT_REGISTRY, get_prompt_def


def _create_revision(key='note.polish', version=1, **kwargs):
    """构造一条存档版本（仅历史记录，不参与取词）"""
    defaults = {
        'system_prompt': 'DB 系统提示词',
        'user_prompt_template': 'DB 用户提示词 {content}',
        'source': PromptRevision.SOURCE_MANUAL,
    }
    defaults.update(kwargs)
    return PromptRevision.objects.create(key=key, version=version, **defaults)


class GetPromptTest(TestCase):
    """取词：恒取代码常量"""

    def test_key_not_in_registry_raises_keyerror(self):
        """key 不在注册表 → KeyError"""
        with self.assertRaises(KeyError):
            get_prompt('not.exist')

    def test_returns_code_constant(self):
        """返回的就是注册表里的代码常量（对象同一性）"""
        resolved = get_prompt('note.polish')
        definition = get_prompt_def('note.polish')
        self.assertEqual(resolved.source, 'code')
        self.assertIsNone(resolved.revision_id)
        self.assertIs(resolved.system_prompt, definition.system_prompt)
        self.assertIs(resolved.user_prompt_template, definition.user_prompt_template)
        self.assertIs(resolved.variables, definition.variables)

    def test_never_queries_db_even_with_archived_revisions(self):
        """库里有存档版本也不查库、不改变取词结果"""
        _create_revision(key='note.polish', version=1)
        _create_revision(key='note.polish', version=2)
        with self.assertNumQueries(0):
            resolved = get_prompt('note.polish')
        self.assertEqual(resolved.source, 'code')
        self.assertIs(resolved.system_prompt, get_prompt_def('note.polish').system_prompt)

    def test_soft_deleted_revision_has_no_effect(self):
        """软删除的存档同样不影响取词"""
        _create_revision(key='note.polish', version=1, is_deleted=True)
        with self.assertNumQueries(0):
            resolved = get_prompt('note.polish')
        self.assertEqual(resolved.source, 'code')

    def test_other_key_revision_has_no_effect(self):
        """其他 key 的存档不影响本 key"""
        _create_revision(key='volume.single_generate', version=1)
        with self.assertNumQueries(0):
            resolved = get_prompt('note.polish')
        self.assertEqual(resolved.source, 'code')

    def test_all_registered_keys_resolve_to_code(self):
        """全部已登记 key 都返回代码常量，且取词零查库"""
        with self.assertNumQueries(0):
            for key, definition in PROMPT_REGISTRY.items():
                resolved = get_prompt(key)
                self.assertEqual(resolved.source, 'code', key)
                self.assertIs(resolved.system_prompt, definition.system_prompt, key)
                self.assertIs(resolved.user_prompt_template, definition.user_prompt_template, key)


class BuildPromptTest(TestCase):
    """取词 + 渲染"""

    def test_build_prompt_from_code(self):
        """渲染出的 user 与 str.format 语义一致"""
        system, user = build_prompt('note.polish', {
            'title_section': '原标题：X\n', 'content': '正文',
        })
        self.assertIsInstance(system, str)
        self.assertIn('{"title"', user)
        self.assertIn('正文', user)

    def test_build_prompt_ignores_archived_revisions(self):
        """存档版本不参与渲染"""
        _create_revision(
            key='note.polish', version=1,
            system_prompt='DB-S', user_prompt_template='DB-U {content}',
        )
        system, user = build_prompt('note.polish', {
            'title_section': '', 'content': '正文',
        })
        self.assertNotEqual(system, 'DB-S')
        self.assertNotIn('DB-U', user)

    def test_build_prompt_unknown_key_raises(self):
        """未知 key → KeyError"""
        with self.assertRaises(KeyError):
            build_prompt('not.exist', {})
