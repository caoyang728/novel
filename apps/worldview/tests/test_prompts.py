"""世界观提示词分层与组装测试

锁定「线上 system prompt = 层1 + 层2 + 层3 + 层4」这一结构（层号即拼接顺序）：
- 层1 基础约束层（WORLDVIEW_BUILD_SYSTEM_PROMPT）不含占位符与输出协议，是提示词工作台的优化目标
- 层2 协议约束层（WORLDVIEW_BUILD_PROTOCOL_LAYER）承载 patch 机制与 JSON 协议，不参与优化
- 层3 题材约束层按项目题材查表，未知题材回退 general
- 层4 上下文层带运行时占位符，空值有兜底文案
- 组装入口的后半段必须与提示词工作台的固定段（层2+层3+层4）一致，保证「评测 = 线上」
"""
from django.test import TestCase

from apps.worldview.prompts import (
    WORLDVIEW_BUILD_PROTOCOL_LAYER,
    WORLDVIEW_BUILD_SYSTEM_PROMPT,
    WORLDVIEW_CONTEXT_TEMPLATE,
    WORLDVIEW_GENRE_SKELETONS_DICT,
    build_worldview_genre_guide,
    build_worldview_system_prompt,
)
from apps.worldview.prompts_worldview_genre import (
    WORLDVIEW_OPTIONAL_TOPICS,
    WORLDVIEW_UNIVERSAL_SKELETON,
    _GENRE_BODIES,
)


class BuildWorldviewSystemPromptTest(TestCase):
    """组装入口：层1 + 层2 + 层3 + 层4"""

    def test_compose_order_layer1_to_layer4(self):
        prompt = build_worldview_system_prompt(
            genre='xuanhuan', current_doc='# 世界观\n\n已有内容', novel_name='灵气复苏',
        )
        # 层1 在最前
        self.assertTrue(prompt.startswith(WORLDVIEW_BUILD_SYSTEM_PROMPT))
        # 层2 紧随层1
        self.assertIn(WORLDVIEW_BUILD_PROTOCOL_LAYER, prompt)
        self.assertLess(prompt.index(WORLDVIEW_BUILD_PROTOCOL_LAYER),
                        prompt.index(WORLDVIEW_GENRE_SKELETONS_DICT['xuanhuan']))
        # 层3 在层2 之后
        self.assertIn(WORLDVIEW_GENRE_SKELETONS_DICT['xuanhuan'], prompt)
        # 层4 在末尾：作品名与当前文档都落到最后一段（模板末尾自带换行，故 rstrip 后比较）
        self.assertTrue(prompt.rstrip().endswith('# 世界观\n\n已有内容'))
        self.assertIn('## 作品名\n灵气复苏', prompt)

    def test_layer1_excludes_output_protocol(self):
        """层1 是优化目标，必须不含 patch 协议与 JSON 格式（否则优化器可改坏输出协议）"""
        self.assertNotIn('patch_list', WORLDVIEW_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('## 修改规则', WORLDVIEW_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('## 输出格式', WORLDVIEW_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('old_snippet', WORLDVIEW_BUILD_SYSTEM_PROMPT)

    def test_layer2_carries_output_protocol(self):
        self.assertIn('patch_list', WORLDVIEW_BUILD_PROTOCOL_LAYER)
        self.assertIn('old_snippet', WORLDVIEW_BUILD_PROTOCOL_LAYER)
        self.assertIn('## 输出格式（严格遵守）', WORLDVIEW_BUILD_PROTOCOL_LAYER)

    def test_layer2_not_inside_optimizable_target(self):
        """层2 与可优化目标不得有包含关系（否则固定段会重复注入一遍）"""
        self.assertNotIn(WORLDVIEW_BUILD_PROTOCOL_LAYER, WORLDVIEW_BUILD_SYSTEM_PROMPT)

    def test_layer2_and_layer3_separated_by_blank_line(self):
        """层2 末行与层3 首行之间必须空行分隔（历史缺陷：两段直接粘连成一行）"""
        prompt = build_worldview_system_prompt(genre='xuanhuan', current_doc='', novel_name='x')
        self.assertNotIn('字段不可省略本世界观', prompt)

    def test_base_and_sub_genre_separated_by_blank_line(self):
        """层3 内部：父题材骨架与子题材补充之间同样空行分隔"""
        skeleton = WORLDVIEW_GENRE_SKELETONS_DICT['xuanhuan/chuan_yue']
        self.assertIn('\n\n额外关注：', skeleton)

    def test_unknown_genre_falls_back_to_general(self):
        prompt = build_worldview_system_prompt(genre='不存在的题材', current_doc='', novel_name='x')
        self.assertIn(WORLDVIEW_GENRE_SKELETONS_DICT['general'], prompt)

    def test_empty_genre_falls_back_to_general(self):
        self.assertEqual(
            build_worldview_genre_guide(''), WORLDVIEW_GENRE_SKELETONS_DICT['general'],
        )

    def test_empty_doc_and_novel_name_have_fallback(self):
        prompt = build_worldview_system_prompt(genre='general', current_doc='', novel_name='')
        self.assertIn('## 作品名\n小说', prompt)
        self.assertIn('（空，首次生成）', prompt)

    def test_tail_matches_fixed_suffix(self):
        """后半段（层3+层4）与提示词工作台的固定段逐字节一致"""
        genre_guide = build_worldview_genre_guide('scifi')
        prompt = build_worldview_system_prompt(
            genre='scifi', current_doc='当前文档', novel_name='星际',
        )
        expected_tail = genre_guide + '\n\n' + WORLDVIEW_CONTEXT_TEMPLATE.format(
            novel_name='星际', current_doc='当前文档',
        )
        self.assertTrue(prompt.endswith(expected_tail))

    def test_h1_rule_appears_once(self):
        """H1 固定规则只保留在层1 的「文档格式」小节里（曾与层4 重复一遍）"""
        prompt = build_worldview_system_prompt(genre='general', current_doc='', novel_name='x')
        self.assertEqual(prompt.count('固定为 `# 世界观`'), 1)

    def test_genre_skeletons_dict_covers_all_genre_keys(self):
        """层3 查表字典必须覆盖所有题材 key（含 general 兜底）"""
        self.assertIn('general', WORLDVIEW_GENRE_SKELETONS_DICT)
        for key, value in WORLDVIEW_GENRE_SKELETONS_DICT.items():
            with self.subTest(genre=key):
                self.assertTrue(value.strip())


class WorldviewContentTierTest(TestCase):
    """内容三层分级：通用必填 + 可选专题 + 题材专属"""

    UNIVERSAL_CHAPTERS = (
        '## 世界简介', '## 地理格局', '## 时间与历法',
        '## 社会结构', '## 势力阵营', '## 世界铁律',
    )

    def test_universal_skeleton_has_six_required_dims(self):
        """通用必填骨架六项齐全，且含「世界铁律」的 0~7 条口径"""
        for keyword in ('世界定位', '地理格局', '时间坐标', '社会结构', '势力阵营', '世界铁律'):
            self.assertIn(keyword, WORLDVIEW_UNIVERSAL_SKELETON)
        self.assertIn('0~7 条', WORLDVIEW_UNIVERSAL_SKELETON)
        for chapter in self.UNIVERSAL_CHAPTERS:
            self.assertIn(chapter, WORLDVIEW_UNIVERSAL_SKELETON)

    def test_layer1_mentions_three_tier_grading(self):
        """层1 必须写明三档判定强度（否则 AI 无法区分必填/可选/题材专属）"""
        for keyword in ('通用必填维度', '可选专题', '题材专属维度'):
            self.assertIn(keyword, WORLDVIEW_BUILD_SYSTEM_PROMPT)
        # 豁免强度差异：可选专题不解释，题材专属须说明理由
        self.assertIn('不需要在 reply 中解释为何没有', WORLDVIEW_BUILD_SYSTEM_PROMPT)
        self.assertIn('须在 reply 中说明理由', WORLDVIEW_BUILD_SYSTEM_PROMPT)

    def test_layer1_forces_closing_question(self):
        """收尾提问强制化：已完善也必须提问，且不得留「建议锁定」逃逸口"""
        self.assertIn('当前世界观已经非常完善，您还有想要修改或补充的吗？', WORLDVIEW_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('如果没有，建议锁定', WORLDVIEW_BUILD_SYSTEM_PROMPT)
        # 首轮不得自称「非常完善」，改用首版内容确认句
        self.assertIn('这是世界观的首版内容，您看看整体基调与已展开的维度是否符合预期？想先调整或补充哪个维度？', WORLDVIEW_BUILD_SYSTEM_PROMPT)
        self.assertIn('禁止自称「非常完善」', WORLDVIEW_BUILD_SYSTEM_PROMPT)

    def test_every_genre_layer_is_three_part_assembled(self):
        """每个题材的层3 = 通用必填 + 可选专题 + 题材专属，且顺序固定"""
        for key, value in WORLDVIEW_GENRE_SKELETONS_DICT.items():
            with self.subTest(genre=key):
                self.assertTrue(value.startswith(WORLDVIEW_UNIVERSAL_SKELETON))
                self.assertIn(WORLDVIEW_OPTIONAL_TOPICS, value)
                self.assertLess(value.index(WORLDVIEW_OPTIONAL_TOPICS), value.index(_GENRE_BODIES[key]))
                self.assertTrue(value.endswith(_GENRE_BODIES[key]))

    def test_genre_body_does_not_repeat_universal_chapters(self):
        """题材专属段不得重写通用章节（保证单一真源，避免产出重复章节）"""
        for key, body in _GENRE_BODIES.items():
            with self.subTest(genre=key):
                for chapter in self.UNIVERSAL_CHAPTERS:
                    self.assertNotIn(chapter, body)
                self.assertNotIn('## 可选专题', body)

    def test_h1_heading_line_appears_once(self):
        """H1 只由通用必填骨架给出一次（题材段不得自带 `# 世界观`）"""
        for key, body in _GENRE_BODIES.items():
            with self.subTest(genre=key):
                lines = [line.strip() for line in body.splitlines()]
                self.assertNotIn('# 世界观', lines)
        prompt = build_worldview_system_prompt(genre='xuanhuan', current_doc='', novel_name='x')
        lines = [line.strip() for line in prompt.splitlines()]
        self.assertEqual(lines.count('# 世界观'), 1)
