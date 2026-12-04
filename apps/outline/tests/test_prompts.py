"""大纲提示词分层与组装测试

锁定「线上 system prompt = 层1 + 层2 + 层3 + 层4」这一结构（层号即拼接顺序）：
- 层1 基础约束层（OUTLINE_BUILD_SYSTEM_PROMPT）不含占位符与输出协议，是提示词工作台的优化目标
- 层2 协议约束层（OUTLINE_BUILD_PROTOCOL_LAYER）承载 patch 机制与 JSON 协议，不参与优化
- 层3 题材约束层按项目题材查表，未知题材回退 general
- 层4 上下文层带运行时占位符，空值有兜底文案
- 组装入口的后半段必须与提示词工作台的固定段（层2+层3+层4）一致，保证「评测 = 线上」
"""
from django.test import TestCase

from apps.outline.prompts import (
    OUTLINE_BUILD_PROTOCOL_LAYER,
    OUTLINE_BUILD_SYSTEM_PROMPT,
    OUTLINE_CONTEXT_TEMPLATE,
    OUTLINE_GENRE_SKELETONS_DICT,
    build_outline_genre_guide,
    build_outline_system_prompt,
)
from apps.outline.prompts_outline_genre import (
    OUTLINE_OPTIONAL_TOPICS,
    OUTLINE_UNIVERSAL_SKELETON,
    _GENRE_BODIES,
)


class BuildOutlineSystemPromptTest(TestCase):
    """组装入口：层1 + 层2 + 层3 + 层4"""

    def _build(self, genre='xuanhuan', current_outline='# 大纲\n\n已有内容', **kwargs):
        params = {
            'genre': genre,
            'worldview_context': '# 世界观\n\n已有内容',
            'characters_context': '- 林辰',
            'current_outline': current_outline,
            'novel_name': '灵气复苏',
            'length_target': '篇幅目标样例',
        }
        params.update(kwargs)
        return build_outline_system_prompt(**params)

    def test_compose_order_layer1_to_layer4(self):
        prompt = self._build()
        # 层1 在最前
        self.assertTrue(prompt.startswith(OUTLINE_BUILD_SYSTEM_PROMPT))
        # 层2 紧随层1，且在层3 之前
        self.assertIn(OUTLINE_BUILD_PROTOCOL_LAYER, prompt)
        self.assertLess(prompt.index(OUTLINE_BUILD_PROTOCOL_LAYER),
                        prompt.index(OUTLINE_GENRE_SKELETONS_DICT['xuanhuan']))
        # 层3 在层2 之后
        self.assertIn(OUTLINE_GENRE_SKELETONS_DICT['xuanhuan'], prompt)
        # 层4 在末尾：作品名与当前大纲都落到最后一段（模板末尾自带换行，故 rstrip 后比较）
        self.assertTrue(prompt.rstrip().endswith('# 大纲\n\n已有内容'))
        self.assertIn('## 作品名\n灵气复苏', prompt)

    def test_layer1_excludes_output_protocol(self):
        """层1 是优化目标，必须不含 patch 协议与 JSON 格式（否则优化器可改坏输出协议）"""
        self.assertNotIn('patch_list', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('## 修改规则', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('## 输出格式', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('old_snippet', OUTLINE_BUILD_SYSTEM_PROMPT)

    def test_layer2_carries_output_protocol(self):
        self.assertIn('patch_list', OUTLINE_BUILD_PROTOCOL_LAYER)
        self.assertIn('old_snippet', OUTLINE_BUILD_PROTOCOL_LAYER)
        self.assertIn('## 输出格式（严格遵守）', OUTLINE_BUILD_PROTOCOL_LAYER)

    def test_layer2_not_inside_optimizable_target(self):
        """层2 与可优化目标不得有包含关系（否则固定段会重复注入一遍）"""
        self.assertNotIn(OUTLINE_BUILD_PROTOCOL_LAYER, OUTLINE_BUILD_SYSTEM_PROMPT)

    def test_layer2_and_layer3_separated_by_blank_line(self):
        """层2 末行与层3 首行之间必须空行分隔（历史缺陷：两段直接粘连成一行）"""
        prompt = self._build()
        self.assertNotIn('字段不可省略本题材', prompt)

    def test_base_and_sub_genre_separated_by_blank_line(self):
        """层3 内部：父题材骨架与子题材补充之间同样空行分隔"""
        skeleton = OUTLINE_GENRE_SKELETONS_DICT['xuanhuan/chuan_yue']
        self.assertIn('\n\n- **穿越设定**', skeleton)

    def test_unknown_genre_falls_back_to_general(self):
        prompt = self._build(genre='不存在的题材')
        self.assertIn(OUTLINE_GENRE_SKELETONS_DICT['general'], prompt)

    def test_empty_genre_falls_back_to_general(self):
        self.assertEqual(
            build_outline_genre_guide(''), OUTLINE_GENRE_SKELETONS_DICT['general'],
        )

    def test_empty_context_has_fallback(self):
        prompt = self._build(
            genre='general', worldview_context='', characters_context='',
            current_outline='', novel_name='',
        )
        self.assertIn('## 作品名\n小说', prompt)
        self.assertIn('（暂无世界观设定）', prompt)
        self.assertIn('（暂无人物清单）', prompt)
        self.assertIn('（空，首次生成）', prompt)

    def test_tail_matches_fixed_suffix(self):
        """后半段（层3+层4）与提示词工作台的固定段逐字节一致"""
        genre_guide = build_outline_genre_guide('scifi')
        prompt = self._build(genre='scifi', current_outline='当前大纲', novel_name='星际')
        expected_tail = genre_guide + '\n\n' + OUTLINE_CONTEXT_TEMPLATE.format(
            worldview_context='# 世界观\n\n已有内容',
            characters_context='- 林辰',
            current_outline='当前大纲',
            novel_name='星际',
            length_target='篇幅目标样例',
        )
        self.assertTrue(prompt.endswith(expected_tail))

    def test_length_target_rendered_in_context(self):
        """篇幅目标片段落到层4 的「## 篇幅目标」小节"""
        prompt = self._build(length_target='作者已指定全书计划约 100 万字；全书约 333 章。')
        self.assertIn('## 篇幅目标\n作者已指定全书计划约 100 万字；全书约 333 章。', prompt)

    def test_length_target_default_fallback(self):
        """未传篇幅目标时有兜底文案，不出现裸占位符"""
        prompt = self._build(length_target='')
        self.assertIn('## 篇幅目标\n（未指定，请根据故事体量自行决定全书篇幅）', prompt)
        self.assertNotIn('{length_target}', prompt)

    def test_h1_rule_appears_once(self):
        """H1 固定规则只保留在层1 的「文档格式」小节里（曾与层4 重复一遍）"""
        prompt = self._build(genre='general')
        self.assertEqual(prompt.count('固定为 `# 大纲`'), 1)

    def test_genre_skeletons_dict_covers_all_genre_keys(self):
        """层3 查表字典必须覆盖所有题材 key（含 general 兜底）"""
        self.assertIn('general', OUTLINE_GENRE_SKELETONS_DICT)
        for key, value in OUTLINE_GENRE_SKELETONS_DICT.items():
            with self.subTest(genre=key):
                self.assertTrue(value.strip())

    def test_genre_skeletons_exclude_layer1_and_layer2(self):
        """层3 只放题材骨架：不得混入层1 的角色定位句或层2 的协议片段"""
        for key, value in OUTLINE_GENRE_SKELETONS_DICT.items():
            with self.subTest(genre=key):
                self.assertNotIn('你是一位专业的小说大纲构建引导师', value)
                self.assertNotIn('patch_list', value)


class OutlineContentTierTest(TestCase):
    """内容三层分级：通用必填 + 可选专题 + 题材专属"""

    UNIVERSAL_CHAPTERS = (
        '## 故事定位', '## 故事梗概', '## 主角设定', '## 核心能力与限制',
        '## 人物体系', '## 主线剧情结构', '## 分卷规划', '## 结局走向',
    )

    def test_universal_skeleton_has_eight_required_dims(self):
        """通用必填骨架八项齐全（含「分卷规划」「结局走向」），并给出文档骨架"""
        for keyword in ('故事定位', '故事梗概', '主角设定', '核心能力与限制',
                        '人物体系', '主线剧情结构', '分卷规划', '结局走向'):
            self.assertIn(keyword, OUTLINE_UNIVERSAL_SKELETON)
        for chapter in self.UNIVERSAL_CHAPTERS:
            self.assertIn(chapter, OUTLINE_UNIVERSAL_SKELETON)
        # H1 由通用骨架给出，且明示「缺少任一项即视为大纲未完善」
        self.assertIn('# 大纲', OUTLINE_UNIVERSAL_SKELETON)
        self.assertIn('缺少任一项即视为大纲未完善', OUTLINE_UNIVERSAL_SKELETON)

    def test_layer1_mentions_three_tier_grading(self):
        """层1 必须写明三档判定强度（否则 AI 无法区分必填/可选/题材专属）"""
        for keyword in ('通用必填模块', '可选专题', '题材专属模块'):
            self.assertIn(keyword, OUTLINE_BUILD_SYSTEM_PROMPT)
        # 豁免强度差异：可选专题不解释，题材专属须说明理由
        self.assertIn('可主动补充', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertIn('不需要在 reply 中解释为何没有', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertIn('须在 reply 中说明理由', OUTLINE_BUILD_SYSTEM_PROMPT)

    def test_layer1_mentions_first_round_full_generation(self):
        """首轮全量生成：空大纲必须一轮铺满，且只用 1 个补丁"""
        self.assertIn('首轮全量生成', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertIn('首轮只输出 1 个补丁', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertIn('一次性输出完整大纲骨架', OUTLINE_BUILD_SYSTEM_PROMPT)

    def test_layer1_forces_closing_question(self):
        """收尾提问强制化：已完善也必须提问，且不得留「建议锁定」逃逸口"""
        self.assertIn('当前大纲已经非常完善，您还有想要修改或补充的吗？',
                      OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertNotIn('如果没有，建议锁定', OUTLINE_BUILD_SYSTEM_PROMPT)
        # 首轮不得自称「已经非常完善」，改用初稿方向确认句
        self.assertIn('这是首轮生成的完整大纲框架，您觉得整体方向如何？想先调整哪个模块？', OUTLINE_BUILD_SYSTEM_PROMPT)
        self.assertIn('禁止自称「已经非常完善」', OUTLINE_BUILD_SYSTEM_PROMPT)

    def test_every_genre_layer_is_three_part_assembled(self):
        """每个题材的层3 = 通用必填 + 可选专题 + 题材专属，且顺序固定"""
        for key, value in OUTLINE_GENRE_SKELETONS_DICT.items():
            with self.subTest(genre=key):
                self.assertTrue(value.startswith(OUTLINE_UNIVERSAL_SKELETON))
                self.assertIn(OUTLINE_OPTIONAL_TOPICS, value)
                self.assertLess(value.index(OUTLINE_OPTIONAL_TOPICS),
                                value.index(_GENRE_BODIES[key]))
                self.assertTrue(value.endswith(_GENRE_BODIES[key]))

    def test_genre_body_does_not_repeat_universal_chapters(self):
        """题材专属段不得重写通用章节（保证单一真源，避免产出重复章节）"""
        for key, body in _GENRE_BODIES.items():
            with self.subTest(genre=key):
                for chapter in self.UNIVERSAL_CHAPTERS:
                    self.assertNotIn(chapter, body)
                self.assertNotIn('## 可选专题', body)
                # 通用项（如「分卷规划」）不得在题材段里重述
                self.assertNotIn('分卷规划', body)

    def test_h1_heading_line_appears_once(self):
        """H1 只由通用必填骨架给出一次（题材段不得自带 `# 大纲`）"""
        for key, body in _GENRE_BODIES.items():
            with self.subTest(genre=key):
                lines = [line.strip() for line in body.splitlines()]
                self.assertNotIn('# 大纲', lines)
        prompt = build_outline_system_prompt(
            genre='xuanhuan', worldview_context='', characters_context='',
            current_outline='', novel_name='x',
        )
        lines = [line.strip() for line in prompt.splitlines()]
        self.assertEqual(lines.count('# 大纲'), 1)
