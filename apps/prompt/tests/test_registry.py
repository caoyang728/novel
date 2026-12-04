"""
提示词注册表测试（阶段 1）

覆盖注册表相关用例：
- `validate_registry()` 返回空；
- `extract_placeholders` 只认小写标识符，中文 / 含空格的花括号不识别；
- 红线断言：`apps/*/prompts*.py` 不得反向引用 `apps.prompt`；
- 反向断言：注册表引用与 app 常量是同一对象（防止复制文本造成双真源）。
"""
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.chapter.prompts import (
    CHAPTER_AUDIT_SYSTEM_PROMPT,
    CHAPTER_AUDIT_USER_PROMPT,
    CHAPTER_BATCH_CHECK_SYSTEM_PROMPT,
    CHAPTER_BATCH_CHECK_USER_PROMPT,
    CHAPTER_BATCH_FIX_SYSTEM_PROMPT,
    CHAPTER_BATCH_FIX_USER_PROMPT,
    CHAPTER_CHAT_WRITE_SYSTEM_PROMPT,
    CHAPTER_CHAT_WRITE_USER_PROMPT,
    CHAPTER_CONTENT_SYSTEM_PROMPT,
    CHAPTER_CONTENT_USER_PROMPT,
    CHAPTER_OUTLINE_SYSTEM_PROMPT,
    CHAPTER_OUTLINE_USER_PROMPT,
    CHAPTER_SPLIT_BY_PLOT_USER_PROMPT,
    CHAPTER_SPLIT_SYSTEM_PROMPT,
    CHAPTER_SPLIT_USER_PROMPT,
    CHAPTER_VERIFY_FIX_SYSTEM_PROMPT,
    CHAPTER_VERIFY_FIX_USER_PROMPT,
    CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT,
    CHARACTER_STATE_EXTRACT_USER_PROMPT,
    READER_REVIEW_SYSTEM_PROMPT,
    READER_REVIEW_USER_PROMPT,
)
from apps.characters.prompts import (
    CHARACTER_CHECK_SYSTEM_PROMPT,
    CHARACTER_CHECK_USER_PROMPT,
    CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT,
    CHARACTER_FROM_OUTLINE_USER_PROMPT,
    CHARACTER_FROM_VOLUME_SYSTEM_PROMPT,
    CHARACTER_FROM_VOLUME_USER_PROMPT,
    CHARACTER_GENERATE_SYSTEM_PROMPT,
    CHARACTER_GENERATE_USER_PROMPT,
    CHARACTER_OPTIMIZE_SYSTEM_PROMPT,
    CHARACTER_OPTIMIZE_USER_PROMPT,
    CHARACTER_OUTPUT_SCHEMA,
    CHARACTER_POLISH_SYSTEM_PROMPT,
    CHARACTER_POLISH_USER_PROMPT,
)
from apps.note.prompts import (
    NOTE_POLISH_SYSTEM_PROMPT,
    NOTE_POLISH_USER_PROMPT,
)
from apps.outline.prompts import (
    OUTLINE_BUILD_SYSTEM_PROMPT,
    OUTLINE_BUILD_USER_PROMPT,
    OUTLINE_FIXED_SUFFIX_TEMPLATE,
)
from apps.prompt.models import PromptRevision
from apps.project.prompts import (
    PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT,
    PROJECT_INFO_OPTIMIZE_USER_PROMPT,
    PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT,
    PROJECT_TITLE_SUGGEST_USER_PROMPT,
)
from apps.prompt.registry import (
    PROMPT_REGISTRY,
    PromptDef,
    PromptVariable,
    get_prompt_def,
)
from apps.prompt.rendering import render_prompt
from apps.prompt.validation import extract_placeholders, validate_registry
from apps.timeline.prompts import (
    SINGLE_ITEM_OPTIMIZE_PROMPT,
    TIMELINE_CHECK_OPTIMIZE_PROMPT,
    TIMELINE_CHECK_PROMPT,
    TIMELINE_GENERATE_FIELDS_PROMPT,
    TIMELINE_GENERATION_PROMPT,
    TIMELINE_INCREMENTAL_PROMPT,
    TIMELINE_MERGE_PROMPT,
)
from apps.volume.prompts import (
    VOLUME_CHAT_SYSTEM_PROMPT,
    VOLUME_CHAT_USER_PROMPT,
    VOLUME_DETAIL_SYSTEM_PROMPT,
    VOLUME_DETAIL_USER_PROMPT,
    VOLUME_QUALITY_EVAL_SYSTEM_PROMPT,
    VOLUME_QUALITY_EVAL_USER_PROMPT,
    VOLUME_SINGLE_OPTIMIZE_SYSTEM_PROMPT,
    VOLUME_SINGLE_OPTIMIZE_USER_PROMPT,
    VOLUME_STRUCTURE_SYSTEM_PROMPT,
    VOLUME_STRUCTURE_USER_PROMPT,
)
from apps.worldview.prompts import (
    WORLDVIEW_BUILD_USER_PROMPT,
    # remove: 死代码（前端无入口），2026-09-26 软删除标记
    REMOVE_WORLDVIEW_FACTION_EXTRACT_PROMPT,
    WORLDVIEW_FIXED_SUFFIX_TEMPLATE,
    WORLDVIEW_BUILD_SYSTEM_PROMPT,
)


class ValidateRegistryTest(TestCase):
    """注册表自身校验"""

    def test_validate_registry_returns_empty(self):
        """注册表必须无错误"""
        self.assertEqual(validate_registry(), [])

    def test_first_batch_keys_registered(self):
        """第一批 3 个 key 均已登记"""
        self.assertTrue(
            {'note.polish', 'chapter.content_generate', 'volume.single_generate'}
            <= set(PROMPT_REGISTRY.keys())
        )

    def test_volume_batch_keys_registered(self):
        """第二批（volume）5 个 key 均已登记"""
        self.assertTrue(
            {
                'volume.structure_analyze',
                'volume.single_optimize', 'volume.chat', 'volume.quality_eval',
            }
            <= set(PROMPT_REGISTRY.keys())
        )

    def test_chapter_batch_keys_registered(self):
        """第二批（chapter）10 个 key 均已登记（scoring 已并入 verify）"""
        self.assertTrue(
            {
                'chapter.outline_generate', 'chapter.split', 'chapter.split_by_plot',
                'chapter.verify', 'chapter.verify_fix', 'chapter.chat_write',
                'chapter.state_extract', 'chapter.reader_review',
                'chapter.batch_check', 'chapter.batch_fix',
            }
            <= set(PROMPT_REGISTRY.keys())
        )

    def test_timeline_batch_keys_registered(self):
        """第二批（timeline）7 个有调用点的 key 均已登记"""
        self.assertTrue(
            {
                'timeline.generate', 'timeline.incremental', 'timeline.single_optimize',
                'timeline.generate_fields', 'timeline.merge',
                'timeline.check', 'timeline.check_optimize',
            }
            <= set(PROMPT_REGISTRY.keys())
        )

    def test_characters_batch_keys_registered(self):
        """第二批（characters）6 个 key 均已登记"""
        self.assertTrue(
            {
                'characters.generate', 'characters.polish', 'characters.check',
                'characters.optimize', 'characters.from_outline', 'characters.from_volume',
            }
            <= set(PROMPT_REGISTRY.keys())
        )

    def test_get_prompt_def_missing_key_raises(self):
        """未知 key 抛 KeyError（fail fast）"""
        with self.assertRaises(KeyError):
            get_prompt_def('not.exist')

    def test_def_fields_type(self):
        """PromptDef / PromptVariable 字段类型正确"""
        d = get_prompt_def('note.polish')
        self.assertIsInstance(d, PromptDef)
        self.assertTrue(all(isinstance(v, PromptVariable) for v in d.variables))
        self.assertEqual(d.app, 'note')
        self.assertEqual(d.llm_scene, 'note_polish')


class ExtractPlaceholdersTest(TestCase):
    """占位符提取规则"""

    def test_only_lowercase_identifier_recognized(self):
        """小写标识符被识别；大写 / 数字开头不被识别"""
        self.assertEqual(extract_placeholders('a {worldview} b'), {'worldview'})
        self.assertEqual(extract_placeholders('{Count} {1a}'), set())

    def test_literal_braces_not_recognized(self):
        """中文 / 含空格的花括号属字面文本，不识别"""
        self.assertEqual(extract_placeholders('{角色1的JSON对象}'), set())
        self.assertEqual(extract_placeholders('{ "name": "..." }'), set())

    def test_escaped_double_braces_not_recognized(self):
        """`{{...}}` 是转义的字面花括号，不是占位符"""
        self.assertEqual(extract_placeholders('{{"title": "x"}}'), set())


class RegistryRedLineTest(TestCase):
    """依赖红线断言"""

    def test_prompts_files_do_not_import_registry(self):
        """任何 apps/*/prompts*.py 都不得反向引用 apps.prompt（会成环）"""
        apps_dir = Path(settings.BASE_DIR) / 'apps'
        offenders = []
        for path in apps_dir.glob('*/prompts*.py'):
            text = path.read_text(encoding='utf-8')
            if 'apps.prompt' in text or 'from apps.prompt' in text:
                offenders.append(str(path))
        self.assertEqual(offenders, [], f'以下 prompts 文件反向依赖了 apps.prompt：{offenders}')

    def test_registry_references_are_same_objects(self):
        """注册表引用必须与 app 常量是同一对象（防止复制文本造成双真源）"""
        cases = {
            'note.polish': (NOTE_POLISH_SYSTEM_PROMPT, NOTE_POLISH_USER_PROMPT),
            'chapter.content_generate': (CHAPTER_CONTENT_SYSTEM_PROMPT, CHAPTER_CONTENT_USER_PROMPT),
            'volume.single_generate': (VOLUME_DETAIL_SYSTEM_PROMPT, VOLUME_DETAIL_USER_PROMPT),
            'volume.structure_analyze': (VOLUME_STRUCTURE_SYSTEM_PROMPT, VOLUME_STRUCTURE_USER_PROMPT),
            'volume.single_optimize': (
                VOLUME_SINGLE_OPTIMIZE_SYSTEM_PROMPT, VOLUME_SINGLE_OPTIMIZE_USER_PROMPT,
            ),
            'volume.chat': (VOLUME_CHAT_SYSTEM_PROMPT, VOLUME_CHAT_USER_PROMPT),
            'volume.quality_eval': (VOLUME_QUALITY_EVAL_SYSTEM_PROMPT, VOLUME_QUALITY_EVAL_USER_PROMPT),
            'worldview.doc_build': (WORLDVIEW_BUILD_SYSTEM_PROMPT, WORLDVIEW_BUILD_USER_PROMPT),
            'worldview.faction_extract': ('', REMOVE_WORLDVIEW_FACTION_EXTRACT_PROMPT),
            'outline.build': (OUTLINE_BUILD_SYSTEM_PROMPT, OUTLINE_BUILD_USER_PROMPT),
            'project.description_enhance': (
                PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT, PROJECT_INFO_OPTIMIZE_USER_PROMPT,
            ),
            'project.title_candidates': (
                PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT, PROJECT_TITLE_SUGGEST_USER_PROMPT,
            ),
            'chapter.outline_generate': (CHAPTER_OUTLINE_SYSTEM_PROMPT, CHAPTER_OUTLINE_USER_PROMPT),
            'chapter.split': (CHAPTER_SPLIT_SYSTEM_PROMPT, CHAPTER_SPLIT_USER_PROMPT),
            'chapter.split_by_plot': (CHAPTER_SPLIT_SYSTEM_PROMPT, CHAPTER_SPLIT_BY_PLOT_USER_PROMPT),
            'chapter.verify': (CHAPTER_AUDIT_SYSTEM_PROMPT, CHAPTER_AUDIT_USER_PROMPT),
            'chapter.verify_fix': (CHAPTER_VERIFY_FIX_SYSTEM_PROMPT, CHAPTER_VERIFY_FIX_USER_PROMPT),
            'chapter.chat_write': (CHAPTER_CHAT_WRITE_SYSTEM_PROMPT, CHAPTER_CHAT_WRITE_USER_PROMPT),
            'chapter.state_extract': (
                CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT, CHARACTER_STATE_EXTRACT_USER_PROMPT,
            ),
            'chapter.reader_review': (READER_REVIEW_SYSTEM_PROMPT, READER_REVIEW_USER_PROMPT),
            'chapter.batch_check': (CHAPTER_BATCH_CHECK_SYSTEM_PROMPT, CHAPTER_BATCH_CHECK_USER_PROMPT),
            'chapter.batch_fix': (CHAPTER_BATCH_FIX_SYSTEM_PROMPT, CHAPTER_BATCH_FIX_USER_PROMPT),
            'timeline.generate': (TIMELINE_GENERATION_PROMPT, ''),
            'timeline.incremental': (TIMELINE_INCREMENTAL_PROMPT, ''),
            'timeline.single_optimize': ('', SINGLE_ITEM_OPTIMIZE_PROMPT),
            'timeline.generate_fields': ('', TIMELINE_GENERATE_FIELDS_PROMPT),
            'timeline.merge': (TIMELINE_MERGE_PROMPT, ''),
            'timeline.check': ('', TIMELINE_CHECK_PROMPT),
            'timeline.check_optimize': ('', TIMELINE_CHECK_OPTIMIZE_PROMPT),
            'characters.generate': (CHARACTER_GENERATE_SYSTEM_PROMPT, CHARACTER_GENERATE_USER_PROMPT),
            'characters.polish': (CHARACTER_POLISH_SYSTEM_PROMPT, CHARACTER_POLISH_USER_PROMPT),
            'characters.check': (CHARACTER_CHECK_SYSTEM_PROMPT, CHARACTER_CHECK_USER_PROMPT),
            'characters.optimize': (CHARACTER_OPTIMIZE_SYSTEM_PROMPT, CHARACTER_OPTIMIZE_USER_PROMPT),
            'characters.from_outline': (
                CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT, CHARACTER_FROM_OUTLINE_USER_PROMPT,
            ),
            'characters.from_volume': (
                CHARACTER_FROM_VOLUME_SYSTEM_PROMPT, CHARACTER_FROM_VOLUME_USER_PROMPT,
            ),
        }
        for key, (system, user) in cases.items():
            d = get_prompt_def(key)
            self.assertIs(d.system_prompt, system, f'{key} system_prompt 不是同一对象')
            self.assertIs(d.user_prompt_template, user, f'{key} user_prompt_template 不是同一对象')

    def test_worldview_fixed_suffix_is_same_object(self):
        """worldview.doc_build 的固定段 = 层2 + 层3 + 层4，与 prompts.py 常量同一对象"""
        d = get_prompt_def('worldview.doc_build')
        self.assertIs(d.system_prompt_suffix, WORLDVIEW_FIXED_SUFFIX_TEMPLATE)
        # 固定段必须同时覆盖层3（题材）与层4（上下文）
        self.assertIn('{genre_guide}', d.system_prompt_suffix)
        self.assertIn('{current_doc}', d.system_prompt_suffix)
        self.assertIn('{novel_name}', d.system_prompt_suffix)
        # 固定段还必须覆盖层2（协议约束层），否则优化评测拿不到 patch 协议
        self.assertIn('patch_list', d.system_prompt_suffix)
        self.assertIn('old_snippet', d.system_prompt_suffix)

    def test_worldview_layer1_has_no_placeholder(self):
        """层1（优化目标）必须不含占位符：优化器产出自由文本，占位符会被改坏"""
        d = get_prompt_def('worldview.doc_build')
        self.assertEqual(extract_placeholders(d.system_prompt), set())

    def test_worldview_layer1_excludes_output_protocol(self):
        """层1（可优化）不得含 patch / JSON 协议：协议已剥离到固定段，防止优化器改坏"""
        d = get_prompt_def('worldview.doc_build')
        self.assertNotIn('patch_list', d.system_prompt)
        self.assertNotIn('old_snippet', d.system_prompt)

    def test_outline_fixed_suffix_is_same_object(self):
        """outline.build 的固定段 = 层2 + 层3 + 层4，与 prompts.py 常量同一对象"""
        d = get_prompt_def('outline.build')
        self.assertIs(d.system_prompt_suffix, OUTLINE_FIXED_SUFFIX_TEMPLATE)
        # 固定段必须同时覆盖层3（题材）与层4（上下文）
        self.assertIn('{genre_guide}', d.system_prompt_suffix)
        self.assertIn('{worldview_context}', d.system_prompt_suffix)
        self.assertIn('{current_outline}', d.system_prompt_suffix)
        # 篇幅目标片段也要在固定段里（层4），否则线上与试渲染不一致
        self.assertIn('{length_target}', d.system_prompt_suffix)
        # 固定段还必须覆盖层2（协议约束层），否则优化评测拿不到 patch 协议
        self.assertIn('patch_list', d.system_prompt_suffix)
        self.assertIn('old_snippet', d.system_prompt_suffix)

    def test_length_target_declared_for_outline_and_volume(self):
        """篇幅目标占位符必须两个场景都声明（未声明则 check_prompts 非零退出）"""
        for key in ('outline.build', 'volume.structure_analyze'):
            with self.subTest(prompt_key=key):
                d = get_prompt_def(key)
                self.assertIn(
                    'length_target', {v.name for v in d.variables}, msg=key,
                )

    def test_outline_layer1_has_no_placeholder(self):
        """层1（优化目标）必须不含占位符：优化器产出自由文本，占位符会被改坏"""
        d = get_prompt_def('outline.build')
        self.assertEqual(extract_placeholders(d.system_prompt), set())

    def test_outline_layer1_excludes_output_protocol(self):
        """层1（可优化）不得含 patch / JSON 协议：协议已剥离到固定段，防止优化器改坏"""
        d = get_prompt_def('outline.build')
        self.assertNotIn('patch_list', d.system_prompt)
        self.assertNotIn('old_snippet', d.system_prompt)


class CharactersFStringMigrationTest(TestCase):
    """锁定 characters 两个原 f-string 提示词的渲染结果

    改造前它们靠「f-string 先吃一层花括号 + `.format()` 再吃一层」工作；改造后入库的是
    纯文本，只有 `render_prompt()` 一次替换。本测试锁定改造前后最终提示词逐字一致：
    不残留 `{{` / `}}`，JSON 举例是单层花括号，占位符与 schema 变量全部按预期落地。
    """

    VARS = {
        'character_output_schema': CHARACTER_OUTPUT_SCHEMA,
        'worldview': '【世界观】灵气复苏',
        'existing_characters': '暂无已有角色',
        'outline_content': '【大纲】主角觉醒',
        'volume_content': '卷标题：觉醒与立足',
    }

    FSTRING_KEYS = ('characters.from_outline', 'characters.from_volume')

    # 各 key 的 JSON 举例：两条提示词统一为 `{characters, conflicts}` 对象契约；
    # 源码里都是 `{{...}}`，渲染后应为单层花括号
    JSON_EXAMPLES = {
        'characters.from_outline': ('"characters": [ {角色对象} ]',
                                    '"changes": [{"field": "identity", "value": "青云门弟子"}]'),
        'characters.from_volume': ('"characters": [ {角色对象} ]',
                                   '"conflicts": ['),
    }

    def test_system_prompts_render_as_before_migration(self):
        """system 模板：schema 注入 + 单层花括号举例 + 占位符全替换"""
        for key in self.FSTRING_KEYS:
            with self.subTest(key=key):
                d = get_prompt_def(key)
                rendered = render_prompt(d.system_prompt, self.VARS, d.variables)
                # `{{...}}` 改造后是字面量单层花括号，不再需要转义
                for example in self.JSON_EXAMPLES[key]:
                    self.assertIn(example, rendered)
                # 改造前 `.format()` 会把双括号还原成单括号，改造后由 render_prompt 负责，结果一致
                self.assertNotIn('{{', rendered)
                self.assertNotIn('}}', rendered)
                # 空结果契约也是单层花括号（`{{ }}` 转义还原正确）
                self.assertIn('{"characters": [], "conflicts": []}', rendered)
                # `{CHARACTER_OUTPUT_SCHEMA}` 改造为显式占位符，注入的是同一份 schema 文本
                self.assertIn(CHARACTER_OUTPUT_SCHEMA, rendered)
                self.assertIn('【世界观】灵气复苏', rendered)
                self.assertIn('暂无已有角色', rendered)
                for name in ('character_output_schema', 'worldview', 'existing_characters'):
                    self.assertNotIn('{' + name + '}', rendered)

    def test_user_prompts_render_placeholders(self):
        """user 模板：大纲 / 卷内容占位符被替换"""
        for key, var, value in (
            ('characters.from_outline', 'outline_content', '【大纲】主角觉醒'),
            ('characters.from_volume', 'volume_content', '卷标题：觉醒与立足'),
        ):
            with self.subTest(key=key):
                d = get_prompt_def(key)
                rendered = render_prompt(d.user_prompt_template, self.VARS, d.variables)
                self.assertIn(value, rendered)
                self.assertNotIn('{' + var + '}', rendered)
                self.assertNotIn('{{', rendered)


class ValidateRegistryErrorsTest(TestCase):
    """校验函数的各条错误分支（用假定义注入，避免污染真实注册表）"""

    @staticmethod
    def _def(**overrides):
        """构造一个合法的 PromptDef，再按需覆盖字段"""
        base = dict(
            key='fake.polish',
            app='fake',
            name='假提示词',
            group='假分组',
            system_prompt='系统 {content}',
            user_prompt_template='用户 {content}',
            variables=(PromptVariable(name='content', label='内容', sample='x'),),
            llm_scene='note_polish',
        )
        base.update(overrides)
        return PromptDef(**base)

    def _errors(self, *defs):
        """把假定义注入 validation 后取校验结果"""
        with mock.patch('apps.prompt.validation._ALL_PROMPTS', tuple(defs)):
            return validate_registry()

    def test_duplicate_key(self):
        errors = self._errors(self._def(), self._def())
        self.assertTrue(any('key 重复' in e for e in errors), errors)

    def test_key_with_slash(self):
        errors = self._errors(self._def(key='fake/polish', app='fake'))
        self.assertTrue(any('禁止包含斜杠' in e for e in errors), errors)

    def test_key_bad_format(self):
        errors = self._errors(self._def(key='FakePolish', app='FakePolish'))
        self.assertTrue(any('必须形如' in e for e in errors), errors)

    def test_key_prefix_mismatch_app(self):
        errors = self._errors(self._def(key='fake.polish', app='other'))
        self.assertTrue(any('前缀与 app 不一致' in e for e in errors), errors)

    def test_empty_app(self):
        errors = self._errors(self._def(app=''))
        self.assertTrue(any('app 不能为空' in e for e in errors), errors)

    def test_llm_scene_not_registered(self):
        errors = self._errors(self._def(llm_scene='not_a_scene'))
        self.assertTrue(any('未在 LLM_SCENES 登记' in e for e in errors), errors)

    def test_duplicate_variable_names(self):
        errors = self._errors(self._def(variables=(
            PromptVariable(name='content', label='内容'),
            PromptVariable(name='content', label='内容副本'),
        )))
        self.assertTrue(any('variables 名字重复' in e for e in errors), errors)

    def test_undeclared_placeholder(self):
        errors = self._errors(self._def(
            system_prompt='系统 {unknown_var}',
            variables=(PromptVariable(name='content', label='内容'),),
        ))
        self.assertTrue(any('未声明的占位符' in e for e in errors), errors)

    def test_valid_def_has_no_error(self):
        self.assertEqual(self._errors(self._def()), [])


class CheckPromptsCommandTest(TestCase):
    """`manage.py check_prompts` 巡检命令（阶段 10）"""

    def _run(self):
        """执行命令并返回 stdout"""
        out = StringIO()
        call_command('check_prompts', stdout=out)
        return out.getvalue()

    def test_command_passes_on_clean_state(self):
        stdout = self._run()
        self.assertIn('提示词巡检通过', stdout)

    def test_command_fails_when_registry_invalid(self):
        """注册表校验不通过 → 非零码退出（CommandError）"""
        with mock.patch(
            'apps.prompt.management.commands.check_prompts.validate_registry',
            return_value=['key 重复：fake.polish'],
        ):
            with self.assertRaises(CommandError) as ctx:
                self._run()
        self.assertIn('key 重复', str(ctx.exception))

    def test_command_fails_on_orphan_revision(self):
        """DB 里存在注册表未登记的 key → 报孤儿版本"""
        PromptRevision.objects.create(
            key='ghost.key', version=1,
            system_prompt='s', user_prompt_template='u',
        )
        with self.assertRaises(CommandError) as ctx:
            self._run()
        self.assertIn('孤儿版本', str(ctx.exception))
        self.assertIn('ghost.key', str(ctx.exception))
