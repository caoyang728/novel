"""
apps.volume.schemas 守护测试

保证卷结构分析的 JSON Schema 强约束与提示词侧契约
（`VOLUME_STRUCTURE_SYSTEM_PROMPT` 的「五、输出格式」段）不漂移。

运行命令:
    python manage.py test apps.volume.tests.test_schemas --keepdb -v2
"""
import re

from django.test import TestCase

from apps.volume.prompts import (
    VOLUME_CHAT_PROTOCOL_LAYER,
    VOLUME_DETAIL_USER_PROMPT,
    VOLUME_PLAN_JSON_CONTRACT,
    VOLUME_QUALITY_EVAL_SYSTEM_PROMPT,
    VOLUME_SINGLE_OPTIMIZE_USER_PROMPT,
    VOLUME_SPLIT_SYSTEM_PROMPT,
    VOLUME_SPLIT_USER_PROMPT,
    VOLUME_STRUCTURE_SYSTEM_PROMPT,
)
from apps.volume.schemas import (
    VOLUME_CHAT_SCHEMA, VOLUME_ITEM_SCHEMA, VOLUME_PLAN_SCHEMA,
    VOLUME_QUALITY_EVAL_SCHEMA, VOLUME_SPLIT_ITEM_SCHEMA, VOLUME_SPLIT_SCHEMA,
    VOLUME_STRUCTURE_SCHEMA,
)
from apps.volume.services import (
    derive_chapter_budget, validate_finalized_plan, validate_volume_structure,
)
from agent.llm_scenes import get_scene_config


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
        objects = list(_walk_objects(VOLUME_STRUCTURE_SCHEMA))
        # 顶层对象 + 单卷对象
        self.assertEqual(len(objects), 2)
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

        visit(VOLUME_STRUCTURE_SCHEMA)
        self.assertEqual(empty_items, [])

    def test_volumes_has_min_items_without_max_items(self):
        """卷数由大纲体量决定：只保底 minItems，不设 maxItems（避免语法层截断）"""
        volumes = VOLUME_STRUCTURE_SCHEMA['schema']['properties']['volumes']
        self.assertEqual(volumes['minItems'], 1)
        self.assertNotIn('maxItems', volumes)

    def test_wrapper_name_and_strict_flag(self):
        self.assertEqual(VOLUME_STRUCTURE_SCHEMA['name'], 'volume_structure')
        self.assertIs(VOLUME_STRUCTURE_SCHEMA['strict'], True)
        self.assertEqual(set(VOLUME_STRUCTURE_SCHEMA['schema']['properties']),
                         {'total_chapters', 'volumes'})


class SchemaMatchesPromptContractTest(TestCase):
    """schema 字段 == 提示词输出示例中的字段（同一份契约两处同改）"""

    def test_top_level_fields_match_prompt_text(self):
        # 提示词示例中顶层字段缩进 2 空格（示例用 `{{` 转义，字段单独成行）
        top_level = set(re.findall(r'^  "(\w+)":', VOLUME_STRUCTURE_SYSTEM_PROMPT, re.MULTILINE))
        self.assertEqual(set(VOLUME_STRUCTURE_SCHEMA['schema']['properties']), top_level)

    def test_volume_item_fields_match_prompt_text(self):
        # 单卷元素字段缩进 6 空格
        nested = set(re.findall(r'^      "(\w+)":', VOLUME_STRUCTURE_SYSTEM_PROMPT, re.MULTILINE))
        self.assertEqual(set(VOLUME_ITEM_SCHEMA['properties']), nested)

    def test_field_types_match_prompt_semantics(self):
        """章节数 / 卷号为正整数，卷名与描述为字符串（对齐「三、单卷必填要素」）"""
        props = VOLUME_ITEM_SCHEMA['properties']
        self.assertEqual(props['volume_number']['type'], 'integer')
        self.assertEqual(props['chapter_count']['type'], 'integer')
        self.assertEqual(props['title']['type'], 'string')
        self.assertEqual(props['description']['type'], 'string')
        self.assertEqual(props['summary']['type'], 'string')
        self.assertEqual(
            VOLUME_STRUCTURE_SCHEMA['schema']['properties']['total_chapters']['type'],
            'integer',
        )

    def test_prompt_declares_estimate_semantics(self):
        """Phase 1 提示词口径是「预估 + ±20%」，不再是「之和严格等于 total_chapters」"""
        self.assertIn('预估章数', VOLUME_STRUCTURE_SYSTEM_PROMPT)
        self.assertIn('±20%', VOLUME_STRUCTURE_SYSTEM_PROMPT)
        self.assertNotIn('严格等于 total_chapters', VOLUME_STRUCTURE_SYSTEM_PROMPT)


class ValidateVolumeStructureTest(TestCase):
    """`validate_volume_structure`：schema 无法表达的跨字段约束"""

    @staticmethod
    def _plan(**overrides):
        plan = {
            'total_chapters': 20,
            'volumes': [
                {'volume_number': 1, 'title': '觉醒', 'chapter_count': 10,
                 'description': '本卷涵盖第1章至第10章。', 'summary': '摘要1'},
                {'volume_number': 2, 'title': '风云', 'chapter_count': 10,
                 'description': '本卷涵盖第11章至第20章。', 'summary': '摘要2'},
            ],
        }
        plan.update(overrides)
        return plan

    def test_valid_structure_passes(self):
        self.assertTrue(validate_volume_structure(self._plan()))

    def test_non_dict_rejected(self):
        self.assertFalse(validate_volume_structure(['not-a-dict']))

    def test_empty_volumes_rejected(self):
        self.assertFalse(validate_volume_structure(self._plan(volumes=[])))

    def test_missing_total_chapters_rejected(self):
        plan = self._plan()
        del plan['total_chapters']
        self.assertFalse(validate_volume_structure(plan))

    def test_total_within_elasticity_tolerance_accepted(self):
        """total_chapters 与分卷之和不必严格相等，落在 ±20% 区间内即可

        预估 10+10 章 → 区间 [8+8, 12+12] = [16, 24]，故 19 是合法预估。
        """
        self.assertTrue(validate_volume_structure(self._plan(total_chapters=19)))

    def test_total_at_lower_bound_accepted(self):
        self.assertTrue(validate_volume_structure(self._plan(total_chapters=16)))

    def test_total_at_upper_bound_accepted(self):
        self.assertTrue(validate_volume_structure(self._plan(total_chapters=24)))

    def test_total_below_lower_bound_rejected(self):
        """低于 Σmin：说明总章数与小卷划分量级错乱"""
        self.assertFalse(validate_volume_structure(self._plan(total_chapters=15)))

    def test_total_above_upper_bound_rejected(self):
        self.assertFalse(validate_volume_structure(self._plan(total_chapters=100)))

    def test_volume_number_not_sequential_rejected(self):
        plan = self._plan()
        plan['volumes'][1]['volume_number'] = 3
        self.assertFalse(validate_volume_structure(plan))

    def test_volume_number_starting_from_zero_rejected(self):
        plan = self._plan()
        plan['volumes'][0]['volume_number'] = 0
        self.assertFalse(validate_volume_structure(plan))

    def test_non_positive_chapter_count_rejected(self):
        plan = self._plan(total_chapters=10)
        plan['volumes'][1]['chapter_count'] = 0
        self.assertFalse(validate_volume_structure(plan))

    def test_non_dict_volume_item_rejected(self):
        self.assertFalse(validate_volume_structure(
            self._plan(volumes=['not-a-dict']),
        ))


class DeriveChapterBudgetTest(TestCase):
    """`derive_chapter_budget`：±20% 预估区间由后端派生（不让模型自己算）"""

    def test_typical_range(self):
        """预估 50 → 40~60；预估 10 → 8~12"""
        self.assertEqual(derive_chapter_budget(50), (40, 60))
        self.assertEqual(derive_chapter_budget(10), (8, 12))

    def test_bounds_are_ceil_and_floor(self):
        """非整除时下界向上取整、上界向下取整，保证区间内都是整数章数"""
        # 7 → 5.6 / 8.4
        self.assertEqual(derive_chapter_budget(7), (6, 8))
        # 3 → 2.4 / 3.6
        self.assertEqual(derive_chapter_budget(3), (3, 3))

    def test_unknown_count_yields_empty_range(self):
        """估算不出的章数视为「无预估区间」（手工新建的空白卷）"""
        self.assertEqual(derive_chapter_budget(0), (0, 0))
        self.assertEqual(derive_chapter_budget(None), (0, 0))
        self.assertEqual(derive_chapter_budget('abc'), (0, 0))

    def test_numeric_string_accepted(self):
        self.assertEqual(derive_chapter_budget('50'), (40, 60))


class VolumeSceneThinkingTest(TestCase):
    """卷结构分析启用思考(low)：A/B 实测结构 100(σ0) vs 关思考 92.1，代价是耗时约 5 倍"""

    def test_structure_analyze_thinking_enabled(self):
        self.assertEqual(
            get_scene_config('volume_structure_analyze')['default_thinking'], 'low',
        )


# ========== P2：Phase 2 定稿（`volume_single_generate` / `volume_single_optimize`） ==========

class ValidateFinalizedPlanTest(TestCase):
    """`validate_finalized_plan`：定稿输出的跨字段约束（作为 `post_validate` 把关）

    三条硬约束：定稿章数落预估区间、幕区间首尾相接覆盖全卷、Σ幕章数 == 定稿章数。
    **幕级不做区间校验**（各幕章数不均衡属正常，幕是与卷同性质、力度更小的剧情划分）。
    """

    @staticmethod
    def _plan(**overrides):
        plan = {
            'chapter_count': 20,
            'acts': [
                {'start_chapter_number': 1, 'end_chapter_number': 10},
                {'start_chapter_number': 11, 'end_chapter_number': 20},
            ],
        }
        plan.update(overrides)
        return plan

    def test_valid_plan_passes(self):
        self.assertTrue(validate_finalized_plan(self._plan(), 1))

    def test_start_chapter_offset_validated(self):
        """起始章号不是 1 时（非首卷）同样按游标推进校验"""
        plan = self._plan(acts=[
            {'start_chapter_number': 51, 'end_chapter_number': 60},
            {'start_chapter_number': 61, 'end_chapter_number': 70},
        ])
        self.assertTrue(validate_finalized_plan(plan, 51))
        self.assertFalse(validate_finalized_plan(plan, 1))

    def test_non_dict_rejected(self):
        self.assertFalse(validate_finalized_plan(['not-a-dict'], 1))
        self.assertFalse(validate_finalized_plan(None, 1))

    def test_invalid_chapter_count_rejected(self):
        for bad in (0, -3, '20', None):
            with self.subTest(bad=bad):
                self.assertFalse(validate_finalized_plan(
                    self._plan(chapter_count=bad), 1,
                ))

    def test_count_inside_budget_accepted(self):
        """定稿章数落在预估区间内（含两端）"""
        for count in (16, 20, 24):
            with self.subTest(count=count):
                self.assertTrue(validate_finalized_plan(
                    self._plan(chapter_count=count, acts=[
                        {'start_chapter_number': 1, 'end_chapter_number': count},
                    ]),
                    1, 16, 24,
                ))

    def test_count_outside_budget_rejected(self):
        """越界（多写 / 少写）一律拒绝，触发修复或重生成"""
        self.assertFalse(validate_finalized_plan(self._plan(chapter_count=20), 1, 21, 24))
        self.assertFalse(validate_finalized_plan(self._plan(chapter_count=20), 1, 16, 19))

    def test_budget_skipped_when_absent(self):
        """无预估区间（手工新建的空白卷）→ 跳过区间校验，只查幕结构"""
        self.assertTrue(validate_finalized_plan(self._plan(chapter_count=20), 1))
        self.assertTrue(validate_finalized_plan(self._plan(chapter_count=20), 1, None, None))
        self.assertTrue(validate_finalized_plan(self._plan(chapter_count=20), 1, 0, 0))

    def test_budget_requires_both_bounds(self):
        """只有一个边界时视为无区间（与 `derive_chapter_budget` 口径一致）"""
        self.assertTrue(validate_finalized_plan(self._plan(chapter_count=20), 1, None, 24))
        self.assertTrue(validate_finalized_plan(self._plan(chapter_count=20), 1, 16, None))

    def test_empty_acts_rejected(self):
        self.assertFalse(validate_finalized_plan(self._plan(acts=[]), 1))
        self.assertFalse(validate_finalized_plan(self._plan(acts=None), 1))

    def test_non_dict_act_rejected(self):
        plan = self._plan(acts=['not-a-dict',
                                {'start_chapter_number': 1, 'end_chapter_number': 20}])
        self.assertFalse(validate_finalized_plan(plan, 1))

    def test_missing_range_fields_rejected(self):
        self.assertFalse(validate_finalized_plan(
            self._plan(acts=[{'start_chapter_number': 1}]), 1,
        ))

    def test_reversed_range_rejected(self):
        plan = self._plan(acts=[
            {'start_chapter_number': 1, 'end_chapter_number': 10},
            {'start_chapter_number': 20, 'end_chapter_number': 11},
        ])
        self.assertFalse(validate_finalized_plan(plan, 1))

    def test_gap_or_overlap_rejected(self):
        """幕区间必须首尾相接：跳号（有遗漏）与重叠都不通过"""
        gap = self._plan(acts=[
            {'start_chapter_number': 1, 'end_chapter_number': 9},
            {'start_chapter_number': 11, 'end_chapter_number': 20},
        ])
        overlap = self._plan(acts=[
            {'start_chapter_number': 1, 'end_chapter_number': 11},
            {'start_chapter_number': 11, 'end_chapter_number': 20},
        ])
        self.assertFalse(validate_finalized_plan(gap, 1))
        self.assertFalse(validate_finalized_plan(overlap, 1))

    def test_acts_sum_mismatch_rejected(self):
        """Σ幕章数 != 定稿章数（覆盖不足 / 超出）"""
        short = self._plan(chapter_count=21)
        long = self._plan(chapter_count=19)
        self.assertFalse(validate_finalized_plan(short, 1))
        self.assertFalse(validate_finalized_plan(long, 1))

    def test_uneven_acts_accepted(self):
        """幕级章数不均衡属正常（10/12/12/11/5 之类），不做区间校验"""
        plan = self._plan(chapter_count=50, acts=[
            {'start_chapter_number': 1, 'end_chapter_number': 10},
            {'start_chapter_number': 11, 'end_chapter_number': 22},
            {'start_chapter_number': 23, 'end_chapter_number': 34},
            {'start_chapter_number': 35, 'end_chapter_number': 45},
            {'start_chapter_number': 46, 'end_chapter_number': 50},
        ])
        self.assertTrue(validate_finalized_plan(plan, 1, 40, 60))


class FinalizePromptContractTest(TestCase):
    """Phase 2 定稿口径的提示词守护（改口径必须同改提示词与校验）"""

    def test_budget_placeholder_replaces_end_chapter(self):
        """`{end_chapter}` 已由 `{chapter_budget}` 取代（结束章号随定稿章数浮动，不进提示词）"""
        for template in (VOLUME_DETAIL_USER_PROMPT, VOLUME_SINGLE_OPTIMIZE_USER_PROMPT):
            self.assertIn('{chapter_budget}', template)
            self.assertNotIn('{end_chapter}', template)
            self.assertIn('{start_chapter}', template)

    def test_contract_declares_finalize_semantics(self):
        """契约声明 chapter_count 是「定稿章数」且必须与 Σ幕章数相等"""
        self.assertIn('定稿章数', VOLUME_PLAN_JSON_CONTRACT)
        self.assertIn('各幕章数之和必须等于它', VOLUME_PLAN_JSON_CONTRACT)
        self.assertNotIn('每幕 5-15 章，总和等于 chapter_count', VOLUME_PLAN_JSON_CONTRACT)

    def test_contract_declares_uneven_acts(self):
        """契约声明幕是剧情划分、不按章节数均分（各幕不均衡属正常）"""
        self.assertIn('幕是**与卷同性质、力度更小的剧情划分**', VOLUME_PLAN_JSON_CONTRACT)
        self.assertIn('不按章节数均分', VOLUME_PLAN_JSON_CONTRACT)


# ========== 新增 schema（generate / optimize / chat / quality_eval）守护 ==========
# 与批次 A（outline / chapter / characters）同口径：strict 形态、数组带 items、
# root 必须是对象（去裸数组）、字段与提示词契约一致。

#: 本次新增的 Wrapper schema（外层 `{'name','strict','schema'}`）
_NEW_SCHEMAS = (VOLUME_PLAN_SCHEMA, VOLUME_CHAT_SCHEMA, VOLUME_QUALITY_EVAL_SCHEMA)


class NewSchemaWrapperShapeTest(TestCase):
    """新增 schema 的外层包装形态"""

    def test_wrapper_names_and_strict_flag(self):
        # schema 所在提示词常量为「固定 / 分开优化」，见 registry.py 登记
        self.assertEqual(VOLUME_PLAN_SCHEMA['name'], 'volume_plan')
        self.assertEqual(VOLUME_CHAT_SCHEMA['name'], 'volume_chat_patch')
        self.assertEqual(VOLUME_QUALITY_EVAL_SCHEMA['name'], 'volume_quality_eval')
        for wrapper in _NEW_SCHEMAS:
            self.assertIs(wrapper['strict'], True)

    def test_root_is_object_not_array(self):
        """root 必须对象包裹（DeepSeek json_object 档拒绝裸数组 400）"""
        for wrapper in _NEW_SCHEMAS:
            self.assertEqual(wrapper['schema']['type'], 'object')
            self.assertIs(wrapper['schema'].get('additionalProperties'), False)

    def test_all_objects_strict(self):
        """每个 type=='object' 节点：additionalProperties False + required == properties"""
        for wrapper in _NEW_SCHEMAS:
            objects = list(_walk_objects(wrapper['schema']))
            self.assertGreaterEqual(len(objects), 1)
            for node in objects:
                self.assertIs(node.get('additionalProperties'), False,
                              msg=f"{wrapper['name']} 存在非 strict 对象")
                self.assertEqual(set(node['required']), set(node['properties']),
                                 msg=f"{wrapper['name']} 的 required != properties")

    def test_all_arrays_have_items(self):
        """数组必须有 items（无 items 的数组在 strict 下不可校验）"""
        for wrapper in _NEW_SCHEMAS:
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

            visit(wrapper['schema'])
            self.assertEqual(empty_items, [],
                             msg=f"{wrapper['name']} 存在缺少 items 的数组")


class NewSchemaMatchesPromptsTest(TestCase):
    """schema 字段 == 提示词输出示例字段（同一契约两处同改）"""

    def test_plan_fields_match_prompt_contract(self):
        """单卷 plan 顶层字段与 VOLUME_PLAN_JSON_CONTRACT 示例一致"""
        root_props = set(VOLUME_PLAN_SCHEMA['schema']['properties'])
        expected = set(re.findall(r'^  "(\w+)":', VOLUME_PLAN_JSON_CONTRACT, re.MULTILINE))
        self.assertEqual(root_props, expected)

    def test_plan_act_fields_match_prompt_contract(self):
        """幕内字段与提示词 acts 元素一致（缩进 4 空格）"""
        act_props = set(VOLUME_PLAN_SCHEMA['schema']['properties']['acts']['items']['properties'])
        expected = set(re.findall(r'^      "(\w+)":', VOLUME_PLAN_JSON_CONTRACT, re.MULTILINE))
        # foreshadowing.id 由后端《_fill_foreshadow_ids》补，契约禁 LLM 生成，不应在 schema 内
        self.assertNotIn('id', act_props)
        self.assertEqual(act_props, expected)

    def test_chat_root_fields(self):
        """卷对话 root 字段 == 协议层声明的 reply / patch_list / target_volume_number"""
        self.assertEqual(set(VOLUME_CHAT_SCHEMA['schema']['properties']),
                         {'reply', 'patch_list', 'target_volume_number'})
        # 协议在『层2 固定协议』声明 op 白名单
        patch_item = VOLUME_CHAT_SCHEMA['schema']['properties']['patch_list']['items']
        self.assertEqual(patch_item['properties']['op']['enum'], ['set', 'add', 'remove'])
        self.assertIs('reply' in VOLUME_CHAT_PROTOCOL_LAYER, True)

    def test_quality_eval_fields_match_prompt(self):
        """评分 root 字段 / dimensions 字段与提示词输出示例一致"""
        root_props = set(VOLUME_QUALITY_EVAL_SCHEMA['schema']['properties'])
        expected = set(re.findall(r'^  "(\w+)":', VOLUME_QUALITY_EVAL_SYSTEM_PROMPT, re.MULTILINE))
        self.assertEqual(root_props, expected)

        dim_props = set(
            VOLUME_QUALITY_EVAL_SCHEMA['schema']['properties']['dimensions']['properties']
        )
        expected_dims = set(re.findall(r'^    "(\w+)":', VOLUME_QUALITY_EVAL_SYSTEM_PROMPT, re.MULTILINE))
        self.assertEqual(dim_props, expected_dims)


# ========== Stage 2 超限卷拆分 schema 守护 ==========

class VolumeSplitSchemaTest(TestCase):
    """`VOLUME_SPLIT_SCHEMA`：strict 形态、份数锁定 2~3、字段与提示词契约一致"""

    def test_wrapper_and_root_shape(self):
        self.assertEqual(VOLUME_SPLIT_SCHEMA['name'], 'volume_split')
        self.assertIs(VOLUME_SPLIT_SCHEMA['strict'], True)
        root = VOLUME_SPLIT_SCHEMA['schema']
        self.assertEqual(root['type'], 'object')
        self.assertIs(root.get('additionalProperties'), False)
        self.assertEqual(set(root['properties']), {'volumes'})

    def test_all_objects_are_strict(self):
        objects = list(_walk_objects(VOLUME_SPLIT_SCHEMA))
        self.assertEqual(len(objects), 2)  # root + 子卷元素
        for node in objects:
            self.assertIs(node.get('additionalProperties'), False)
            self.assertEqual(set(node['required']), set(node['properties']))

    def test_volumes_parts_locked_to_two_or_three(self):
        """份数在语法层锁死 2~3；每份章数的跨字段约束交给 validate_volume_split"""
        volumes = VOLUME_SPLIT_SCHEMA['schema']['properties']['volumes']
        self.assertEqual(volumes['minItems'], 2)
        self.assertEqual(volumes['maxItems'], 3)
        self.assertIn('items', volumes)

    def test_item_fields_match_prompt_contract(self):
        """子卷字段 == VOLUME_SPLIT_SYSTEM_PROMPT 输出示例（缩进 6 空格）"""
        nested = set(re.findall(r'^      "(\w+)":', VOLUME_SPLIT_SYSTEM_PROMPT, re.MULTILINE))
        self.assertEqual(set(VOLUME_SPLIT_ITEM_SCHEMA['properties']), nested)
        props = VOLUME_SPLIT_ITEM_SCHEMA['properties']
        self.assertEqual(props['title']['type'], 'string')
        self.assertEqual(props['chapter_count']['type'], 'integer')

    def test_split_scene_thinking_enabled(self):
        """与卷结构分析同类判断（切在哪）：开思考换取切分点落在剧情断点"""
        self.assertEqual(get_scene_config('volume_split')['default_thinking'], 'low')

    def test_split_prompt_demands_fewest_parts(self):
        """份数取最少：回归防护「155 章被拆成上中下三块」的过度拆分

        Project 64 实测：155 章的卷被切成 55+55+45 三份，而 `ceil(155/120)=2`
        只需两份。根因是旧提示词只写「拆成 2~3 个子卷」，未要求取最少份数。
        """
        self.assertIn('份数取最少', VOLUME_SPLIT_SYSTEM_PROMPT)
        self.assertIn('过度拆分', VOLUME_SPLIT_SYSTEM_PROMPT)
        # 给出可判定的数值边界，避免模型自行发挥
        self.assertIn('121~240 章一律拆 2 份', VOLUME_SPLIT_SYSTEM_PROMPT)
        self.assertIn('241~300 章才拆 3 份', VOLUME_SPLIT_SYSTEM_PROMPT)
        # 「份数取最少」必须与「按剧情断点切」绑定，且明示切分≠均分
        # （原文只写了「2 份不等于对半切」，3 份的情形没覆盖；且旧示例 80+75
        # 近乎均分，与本段「不要机械地按章数均分」自相矛盾）
        self.assertIn('切分点尽量按剧情', VOLUME_SPLIT_SYSTEM_PROMPT)
        self.assertIn('切分不等于均分', VOLUME_SPLIT_SYSTEM_PROMPT)
        self.assertIn('2 份、3 份都一样', VOLUME_SPLIT_SYSTEM_PROMPT)
        self.assertIn('尽量按剧情', VOLUME_SPLIT_USER_PROMPT)
        # 命名规则保持原样（上下 / 上中下），未被误改为「重新命名」
        self.assertIn('2 个子卷用「（上）（下）」', VOLUME_SPLIT_SYSTEM_PROMPT)
        self.assertNotIn('禁止机械命名', VOLUME_SPLIT_SYSTEM_PROMPT)
        self.assertIn('份数取最少', VOLUME_SPLIT_USER_PROMPT)
        # 输出示例仍是 2 份（120+80），示例本身就是「最少份数」的示范
        self.assertEqual(len(re.findall(r'"title": "', VOLUME_SPLIT_SYSTEM_PROMPT)), 2)