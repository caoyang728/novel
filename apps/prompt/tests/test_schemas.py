"""
apps.prompt.schemas 守护测试

保证 prompt 优化流水线三类 JSON Schema（单评委评分 / 批量评分 / 评委选优）
强约束与提示词侧契约（`SCORING_*` / `BATCH_SCORING_*` / `JUDGE_SELECT_*`）不漂移。

运行命令:
    python manage.py test apps.prompt.tests.test_schemas --keepdb -v2
"""
from django.test import TestCase

from apps.prompt.prompts import (
    SCORING_USER_PROMPT,
    BATCH_SCORING_USER_PROMPT,
    JUDGE_SELECT_USER_PROMPT,
    VARIANT_GENERATE_SYSTEM_PROMPT,
    VARIANT_GENERATE_USER_PROMPT,
    EVOLUTION_GENERATE_SYSTEM_PROMPT,
    EVOLUTION_GENERATE_USER_PROMPT,
)
from apps.prompt.schemas import (
    SINGLE_SCORE_SCHEMA,
    BATCH_SCORE_SCHEMA,
    JUDGE_SCHEMA,
    PROMPT_VARIANT_GENERATE_SCHEMA,
    PROMPT_EVOLUTION_GENERATE_SCHEMA,
    VARIANT_STRATEGY_ENUM,
    EVOLUTION_STRATEGY_ENUM,
)

ALL_SCHEMAS = [
    SINGLE_SCORE_SCHEMA, BATCH_SCORE_SCHEMA, JUDGE_SCHEMA,
    PROMPT_VARIANT_GENERATE_SCHEMA, PROMPT_EVOLUTION_GENERATE_SCHEMA,
]

#: 六个评分维度 key（与 schema / 提示词 / services.DIMENSION_KEYS 对齐）
DIMENSION_KEYS = (
    'content_quality', 'instruction_follow', 'consistency',
    'structure', 'stability', 'ai_writing_pattern',
)


def _walk_objects(node):
    if isinstance(node, dict):
        if node.get('type') == 'object':
            yield node
        for value in node.values():
            yield from _walk_objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_objects(value)


def _walk_arrays(node):
    if isinstance(node, dict):
        if node.get('type') == 'array':
            yield node
        for value in node.values():
            yield from _walk_arrays(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_arrays(value)


class PromptSchemasStrictShapeTest(TestCase):
    """三类 schema 统一 strict 形态 + root 对象（DeepSeek json_object 降级档禁根数组）"""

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
        for schema in ALL_SCHEMAS:
            for node in _walk_arrays(schema):
                with self.subTest(name=schema['name']):
                    self.assertIn('items', node)


class SingleScoreSchemaTest(TestCase):
    """单评委评分：schema 六个维度 == 提示词维度"""

    def test_dimensions_keys_in_prompt(self):
        dims = SINGLE_SCORE_SCHEMA['schema']['properties']['dimensions']['properties']
        self.assertEqual(set(dims), set(DIMENSION_KEYS))
        # 维度 key 出现在「输出格式」示例所在的 USER 提示词中
        for key in DIMENSION_KEYS:
            self.assertIn(key, SCORING_USER_PROMPT)

    def test_scoring_fields_in_prompt(self):
        props = SINGLE_SCORE_SCHEMA['schema']['properties']
        for field in ('dimensions', 'total_score', 'key_issues', 'strengths', 'suggestions'):
            self.assertIn(field, props)

    def test_suggestion_fields_in_prompt(self):
        suggest_item = SINGLE_SCORE_SCHEMA['schema']['properties']['suggestions']['items']
        for field in ('target', 'issue', 'suggestion', 'priority'):
            self.assertIn(field, suggest_item['properties'])


class BatchScoreSchemaTest(TestCase):
    """批量反思评分：schema 聚合维度 == 提示词维度"""

    def test_aggregate_dimensions_in_prompt(self):
        agg_dims = BATCH_SCORE_SCHEMA['schema']['properties']['aggregate']['properties']['dimensions']
        self.assertEqual(set(agg_dims['properties']), set(DIMENSION_KEYS))

    def test_batch_fields_in_prompt(self):
        props = BATCH_SCORE_SCHEMA['schema']['properties']
        for field in ('per_sample_scores', 'aggregate', 'key_issues', 'strengths', 'feedback_summary'):
            self.assertIn(field, props)
            self.assertIn(field, BATCH_SCORING_USER_PROMPT)


class JudgeSchemaTest(TestCase):
    """评委选优：schema 字段 == 提示词字段"""

    def test_judge_fields_in_prompt(self):
        props = JUDGE_SCHEMA['schema']['properties']
        for field in ('chosen_index', 'reason', 'scores'):
            self.assertIn(field, props)
        self.assertIn('chosen_index', JUDGE_SELECT_USER_PROMPT)

    def test_score_item_fields(self):
        item = JUDGE_SCHEMA['schema']['properties']['scores']['items']
        for field in ('index', 'score', 'strengths', 'weaknesses'):
            self.assertIn(field, item['properties'])


class VariantGenerateSchemaTest(TestCase):
    """变体生成：schema 字段 == 提示词契约（含 recommended_indices）"""

    def test_root_fields_in_prompt(self):
        props = PROMPT_VARIANT_GENERATE_SCHEMA['schema']['properties']
        for field in ('analysis', 'variants', 'recommended_indices'):
            self.assertIn(field, props)
        self.assertIn('recommended_indices', VARIANT_GENERATE_USER_PROMPT)

    def test_variant_item_fields_in_prompt(self):
        item = PROMPT_VARIANT_GENERATE_SCHEMA['schema']['properties']['variants']['items']
        for field in ('strategy', 'system_prompt', 'user_prompt_template', 'changes', 'self_reflection'):
            self.assertIn(field, item['properties'])
            self.assertIn(field, VARIANT_GENERATE_USER_PROMPT)
        self.assertNotIn('parent_rounds', item['properties'])

    def test_strategy_enum_matches_prompt(self):
        item = PROMPT_VARIANT_GENERATE_SCHEMA['schema']['properties']['variants']['items']
        self.assertEqual(item['properties']['strategy']['enum'], VARIANT_STRATEGY_ENUM)
        for value in VARIANT_STRATEGY_ENUM:
            self.assertIn(value, VARIANT_GENERATE_SYSTEM_PROMPT)

    def test_self_reflection_fields(self):
        item = PROMPT_VARIANT_GENERATE_SCHEMA['schema']['properties']['variants']['items']
        reflection = item['properties']['self_reflection']
        for field in ('clarity_score', 'completeness_score', 'potential_issues', 'overall_rating'):
            self.assertIn(field, reflection['properties'])
            self.assertIn(field, VARIANT_GENERATE_USER_PROMPT)


class EvolutionGenerateSchemaTest(TestCase):
    """进化变体生成：schema 字段 == 提示词契约（无 recommended_indices）"""

    def test_root_excludes_recommended_indices(self):
        props = PROMPT_EVOLUTION_GENERATE_SCHEMA['schema']['properties']
        self.assertEqual(set(props), {'analysis', 'variants'})
        self.assertNotIn('recommended_indices', EVOLUTION_GENERATE_USER_PROMPT)

    def test_variant_item_has_parent_rounds(self):
        item = PROMPT_EVOLUTION_GENERATE_SCHEMA['schema']['properties']['variants']['items']
        for field in ('strategy', 'parent_rounds', 'system_prompt', 'user_prompt_template',
                      'changes', 'self_reflection'):
            self.assertIn(field, item['properties'])
            self.assertIn(field, EVOLUTION_GENERATE_USER_PROMPT)

    def test_strategy_enum_matches_prompt(self):
        item = PROMPT_EVOLUTION_GENERATE_SCHEMA['schema']['properties']['variants']['items']
        self.assertEqual(item['properties']['strategy']['enum'], EVOLUTION_STRATEGY_ENUM)
        for value in EVOLUTION_STRATEGY_ENUM:
            self.assertIn(value, EVOLUTION_GENERATE_SYSTEM_PROMPT)


class NoUnionTypesTest(TestCase):
    """禁止 anyOf / oneOf / 'type': [...] 联合类型（DeepSeek strict 不支持）"""

    def _walk_nodes(self, node):
        if isinstance(node, dict):
            yield node
            for value in node.values():
                yield from self._walk_nodes(value)
        elif isinstance(node, list):
            for value in node:
                yield from self._walk_nodes(value)

    def test_no_union_types(self):
        for schema in ALL_SCHEMAS:
            for node in self._walk_nodes(schema):
                with self.subTest(name=schema['name']):
                    self.assertNotIn('anyOf', node)
                    self.assertNotIn('oneOf', node)
                    if 'type' in node:
                        self.assertIsInstance(node['type'], str)