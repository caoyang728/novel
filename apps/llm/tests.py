"""apps.llm 测试：失败聚合（阶段 5）+ 服务商预设（阶段 6）

运行命令:
    python manage.py test apps.llm.tests --keepdb
"""
from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
import json
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection, models
from django.db.models import Sum
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

import agent.config as agent_config
from agent.config import model_max_output_tokens
from apps.llm.models import ApiRequestLog, ProviderModel, ProviderPreset, TokenUsageLog
from apps.llm.services import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    MODEL_CAP_CACHE_KEY,
    MODULE_OPTIMIZE,
    MODULE_OTHER,
    UNGROUPED_TRACE_NAME,
    _ceil_to_tier,
    _module_of,
    _percentile,
    _positive_int,
    _safe_div,
    _scene_name,
    _strip_subtask,
    aggregate_by_trace,
    aggregate_failures,
    can_edit_provider_presets,
    delete_provider_preset,
    get_provider_presets,
    invalidate_model_cap_cache,
    list_api_request_logs,
    provider_preset_exists,
    resolve_model_cap,
    upsert_provider_preset,
)
from apps.llm.views import (
    ApiLLMApiRequestsView,
    ApiLLMFailuresView,
    ApiLLMTraceSummaryView,
    ApiProviderPresetDetailView,
    ApiProviderPresetsView,
)
from apps.project.models import ProjectList
from apps.user.provider_presets import PROVIDER_PRESETS

User = get_user_model()

SCENE_MAIN = 'chapter_content_generate'
SCENE_OTHER = 'note_polish'


# ========== 辅助函数 ==========

def _create_user(username='llm_user'):
    return User.objects.create_user(username=username, password='pwd12345')


def _log(user, **kwargs):
    """造一条用量记录（`request_id` 默认随机，可按需覆盖）"""
    defaults = {
        'model_name': 'deepseek-chat',
        'task_type': SCENE_MAIN,
        'input_tokens': 100,
        'output_tokens': 100,
        'total_tokens': 200,
        'cost': Decimal('0.001'),
        'is_success': True,
        'request_id': uuid4().hex,
        'attempt': 1,
    }
    defaults.update(kwargs)
    return TokenUsageLog.objects.create(user=user, **defaults)


def _failed_request(user, request_id, *, attempts=3, task_type=SCENE_MAIN,
                    error_type='truncated', tokens=100, cost='0.01', **extra):
    """造一次「重试 attempts 次后最终失败」的请求"""
    logs = []
    for index in range(1, attempts + 1):
        logs.append(_log(
            user, request_id=request_id, task_type=task_type, attempt=index,
            is_success=False, error_type=error_type,
            is_final_failure=(index == attempts),
            input_tokens=0, output_tokens=tokens, total_tokens=tokens,
            cost=Decimal(cost), **extra,
        ))
    return logs


def _rows(payload, **filters):
    """取明细行（按字段精确匹配；不传 filters 即全部当前页）"""
    return [item for item in payload['rows']
            if all(item[key] == value for key, value in filters.items())]


def _json(response):
    """DRF `Response` 取 body（未 render 时不能直接读 `.content`）"""
    data = getattr(response, 'data', None)
    if data is not None:
        return data
    return json.loads(response.render().content.decode('utf-8'))


# ========== 阶段 5：失败聚合 ==========

class FailureModuleResolveTest(SimpleTestCase):
    """`task_type` → 模块解析（登记场景 / 历史场景兜底 / 子调用归一）"""

    def test_strip_subtask_suffix(self):
        self.assertEqual(_strip_subtask('chapter_content_generate_repair'),
                         'chapter_content_generate')
        self.assertEqual(_strip_subtask('outline_build_retry'), 'outline_build')
        self.assertEqual(_strip_subtask('outline_build'), 'outline_build')

    def test_registered_scene_uses_declared_group(self):
        self.assertEqual(_module_of('chapter_content_generate'),
                         ('chapter', '章节'))
        self.assertEqual(_module_of('worldview_build'), ('worldview', '世界观'))

    def test_legacy_scene_falls_back_to_token_prefix(self):
        """历史未登记场景（DB 47 个 base scene，注册表只覆盖 32 个）"""
        self.assertEqual(_module_of('chapter_content'), ('chapter', '章节'))
        self.assertEqual(_module_of('volume_plan'), ('volume', '卷'))

    def test_scene_name_falls_back_to_legacy_map(self):
        self.assertEqual(_scene_name('chapter_content_generate'), '章节正文生成')
        self.assertEqual(_scene_name('chapter_content'), '章节正文生成')
        self.assertEqual(_scene_name('volume_analysis'), '卷大纲分析')
        self.assertEqual(_scene_name('reader_review'), '章节读者审阅')
        # 脏数据 / 未登记且无中文名的场景
        self.assertEqual(_scene_name('ok'), '未分类')
        self.assertEqual(_scene_name('brand_new_scene'), 'brand_new_scene')
        self.assertEqual(_scene_name(''), '未分类')

    def test_optimize_scene_maps_to_optimize_module(self):
        self.assertEqual(_module_of('prompt_optimize_gen'), MODULE_OPTIMIZE)
        self.assertEqual(_module_of('optimize_trial'), MODULE_OPTIMIZE)

    def test_unknown_scene_maps_to_other(self):
        self.assertEqual(_module_of('whatever_unknown'), (MODULE_OTHER, '其他'))
        self.assertEqual(_module_of(''), (MODULE_OTHER, '其他'))

    def test_reader_review_belongs_to_chapter(self):
        """token 里没有 chapter，靠单列的 reader token 兜底"""
        self.assertEqual(_module_of('reader_review'), ('chapter', '章节'))

    def test_positive_int_clamps_bad_input(self):
        self.assertEqual(_positive_int('7', 1), 7)
        self.assertEqual(_positive_int(None, 20), 20)
        self.assertEqual(_positive_int('x', 20), 20)


class FailureAggregationServiceTest(TestCase):
    """双口径 / 分母健壮性 / 浪费计量 / 归因"""

    def setUp(self):
        self.user = _create_user()

    def test_empty_data_returns_zero_structure(self):
        data = aggregate_failures(user=self.user)

        self.assertEqual(data['rows'], [])
        self.assertEqual(data['filters'], {'modules': [], 'scenes': [], 'error_types': []})
        self.assertEqual(data['pagination'],
                         {'page': 1, 'page_size': DEFAULT_PAGE_SIZE,
                          'total': 0, 'total_pages': 0})
        summary = data['summary']
        self.assertEqual(summary['total_requests'], 0)
        self.assertEqual(summary['total_attempts'], 0)
        self.assertEqual(summary['failed_requests'], 0)
        self.assertEqual(summary['failed_attempts'], 0)
        self.assertEqual(summary['request_failure_rate'], 0.0)
        self.assertEqual(summary['attempt_failure_rate'], 0.0)
        self.assertEqual(summary['avg_attempts_per_failed_request'], 0.0)
        self.assertEqual(summary['retry_rescued_rate'], 0.0)
        self.assertEqual(summary['wasted_tokens'], 0)
        self.assertEqual(summary['wasted_cost'], 0.0)
        self.assertEqual(summary['interrupted_requests'], 0)
        self.assertIn('order_by', data)
        self.assertIn('notes', data)

    def test_request_level_and_attempt_level_coexist(self):
        """一次请求重试 3 次失败 → 3 条失败记录、1 条最终失败（两个口径互不覆盖）"""
        _failed_request(self.user, 'req-3', attempts=3, tokens=100, cost='0.01')

        summary = aggregate_failures(user=self.user)['summary']

        self.assertEqual(summary['total_requests'], 1)
        self.assertEqual(summary['total_attempts'], 3)
        self.assertEqual(summary['failed_requests'], 1)
        self.assertEqual(summary['failed_attempts'], 3)
        self.assertEqual(summary['avg_attempts_per_failed_request'], 3.0)
        self.assertEqual(summary['retry_rescued_rate'], 0.0)
        self.assertEqual(summary['wasted_tokens'], 300)
        self.assertEqual(summary['wasted_cost'], 0.03)

    def test_retry_rescued_rate_counts_successful_requests(self):
        """A：1 次失败后成功（被挽回）；B：2 次尝试全败"""
        _log(self.user, request_id='req-a', attempt=1, is_success=False,
             error_type='json_parse', total_tokens=50, cost=Decimal('0.001'))
        _log(self.user, request_id='req-a', attempt=2, is_success=True)
        _failed_request(self.user, 'req-b', attempts=2)

        summary = aggregate_failures(user=self.user)['summary']

        self.assertEqual(summary['total_requests'], 2)
        self.assertEqual(summary['failed_requests'], 1)
        self.assertEqual(summary['retry_rescued_rate'], 0.5)
        # 重试后成功的那次失败尝试同样计入浪费
        self.assertEqual(summary['wasted_tokens'], 50 + 200)

    def test_blank_request_id_does_not_collapse_into_one_request(self):
        """分母红线：100 条空 request_id 不能坍缩成 1 个「伪请求」"""
        for _ in range(100):
            _log(self.user, request_id='', is_success=False, total_tokens=10,
                 error_type='unknown')
        for index in range(2):
            _log(self.user, request_id=f'real-{index}')

        summary = aggregate_failures(user=self.user)['summary']

        self.assertEqual(summary['total_requests'], 2)
        self.assertEqual(summary['failed_requests'], 0)
        # 空值记录仍是真实调用，计入尝试级分母
        self.assertEqual(summary['total_attempts'], 102)
        self.assertEqual(summary['attempt_failure_rate'], round(100 / 102, 4))

    def test_interrupted_excluded_from_request_failure_rate(self):
        _log(self.user, request_id='req-int', is_success=False, is_final_failure=True,
             error_type='interrupted', total_tokens=30, cost=Decimal('0.001'))
        for index in range(4):
            _log(self.user, request_id=f'ok-{index}')

        summary = aggregate_failures(user=self.user)['summary']

        self.assertEqual(summary['total_requests'], 5)
        self.assertEqual(summary['failed_requests'], 1)
        self.assertEqual(summary['interrupted_requests'], 1)
        # 中断不算系统问题：从失败率分子中剔除
        self.assertEqual(summary['request_failure_rate'], 0.0)
        self.assertEqual(summary['wasted_tokens'], 30)

    def test_subtask_suffix_normalized_into_single_scene(self):
        """同一请求的三轮（正文 / _repair / _retry）必须归成一个「场景 + 失败原因」行"""
        request_id = 'req-structured'
        _log(self.user, request_id=request_id, task_type=SCENE_MAIN,
             is_success=False, error_type='json_parse', total_tokens=10)
        _log(self.user, request_id=request_id, task_type=SCENE_MAIN + '_repair',
             is_success=False, error_type='json_parse', total_tokens=10)
        _log(self.user, request_id=request_id, task_type=SCENE_MAIN + '_retry',
             is_success=False, error_type='json_parse', is_final_failure=True,
             total_tokens=10)

        data = aggregate_failures(user=self.user)

        self.assertEqual(len(data['rows']), 1)
        row = data['rows'][0]
        self.assertEqual(row['scene'], SCENE_MAIN)
        self.assertEqual(row['scene_name'], '章节正文生成')
        self.assertEqual(row['module'], 'chapter')
        self.assertEqual(row['module_name'], '章节')
        self.assertEqual(row['error_type'], 'json_parse')
        self.assertEqual(row['error_type_name'], 'JSON 解析失败')
        self.assertEqual(row['failed_attempts'], 3)
        self.assertEqual(row['failed_requests'], 1)

    def test_rows_default_order_is_wasted_cost(self):
        """低频高浪费的组合要排在前面（按失败次数排序会被高频小失败掩盖）"""
        for index in range(1, 6):
            _log(self.user, request_id='low-freq', task_type=SCENE_OTHER, attempt=index,
                 is_success=False, error_type='truncated', is_final_failure=(index == 5),
                 input_tokens=0, output_tokens=100000, total_tokens=100000,
                 cost=Decimal('1.0'))
        for index in range(10):
            _log(self.user, request_id=f'high-freq-{index}', task_type=SCENE_MAIN,
                 is_success=False, error_type='json_parse', is_final_failure=True,
                 input_tokens=0, output_tokens=100, total_tokens=100,
                 cost=Decimal('0.001'))

        default_data = aggregate_failures(user=self.user)
        self.assertEqual(default_data['rows'][0]['scene'], SCENE_OTHER)
        self.assertEqual(default_data['order_by'], 'wasted_cost')

        by_attempts = aggregate_failures(user=self.user, order_by='failed_attempts')
        self.assertEqual(by_attempts['rows'][0]['scene'], SCENE_MAIN)

        by_requests = aggregate_failures(user=self.user, order_by='failed_requests')
        self.assertEqual(by_requests['rows'][0]['scene'], SCENE_MAIN)

    def test_error_type_share_and_unknown_merge(self):
        """`error_type=''` 与 `'unknown'` 归一成同一行；share 的分母是本页筛选后的失败请求数"""
        _failed_request(self.user, 'req-t1', attempts=1, error_type='truncated',
                        tokens=800, cost='0.5', max_tokens=8192, finish_reason='length')
        _failed_request(self.user, 'req-t2', attempts=1, error_type='truncated',
                        tokens=800, cost='0.5', max_tokens=8192, finish_reason='length')
        # 历史数据 `error_type` 为空 → 归入 unknown
        _failed_request(self.user, 'req-u1', attempts=1, error_type='')
        _failed_request(self.user, 'req-u2', attempts=1, error_type='unknown')

        data = aggregate_failures(user=self.user, scene=SCENE_MAIN)
        truncated = _rows(data, error_type='truncated')[0]
        unknown = _rows(data, error_type='unknown')[0]

        self.assertEqual(len(data['rows']), 2)
        self.assertEqual(truncated['failed_requests'], 2)
        self.assertEqual(truncated['share'], 0.5)
        self.assertEqual(truncated['max_tokens_in_effect'], 8192)
        # '' 与 'unknown' 合并成一条
        self.assertEqual(unknown['failed_requests'], 2)
        self.assertEqual(unknown['error_type_name'], '未识别原因')
        self.assertEqual(len(data['filters']['error_types']), 2)

    def test_action_mapping_for_non_truncated_types(self):
        _failed_request(self.user, 'req-auth', attempts=1, error_type='auth')

        row = _rows(aggregate_failures(user=self.user), error_type='auth')[0]

        self.assertIn('API Key', row['action'])
        self.assertIsNone(row['suggested_max_tokens'])
        self.assertEqual(row['module'], 'chapter')

    def test_scene_filter_covers_subtasks(self):
        _failed_request(self.user, 'req-x', attempts=1, task_type=SCENE_MAIN)
        _log(self.user, request_id='req-y', task_type=SCENE_MAIN + '_repair',
             is_success=False, error_type='json_parse')

        data = aggregate_failures(user=self.user, scene=SCENE_MAIN)

        self.assertEqual(len(data['rows']), 2)
        self.assertEqual(data['summary']['total_attempts'], 2)
        self.assertEqual(aggregate_failures(user=self.user, scene=SCENE_OTHER)['rows'], [])

    def test_module_filter_translates_to_scene_keys(self):
        """模块是场景的派生维度，筛选须翻译成 task_type 集合（含历史未登记场景）"""
        _failed_request(self.user, 'req-chapter', attempts=1, task_type=SCENE_MAIN)
        _log(self.user, request_id='req-legacy-chapter', task_type='chapter_content',
             is_success=False, error_type='json_parse', is_final_failure=True)
        _failed_request(self.user, 'req-note', attempts=1, task_type=SCENE_OTHER)
        # 与本模块无关的普通调用：应一并纳入分母（total_requests）
        _log(self.user, request_id='req-plain', task_type='chapter_verify')

        data = aggregate_failures(user=self.user, module='chapter')

        self.assertEqual({row['module'] for row in data['rows']}, {'chapter'})
        scenes = {row['scene'] for row in data['rows']}
        self.assertEqual(scenes, {SCENE_MAIN, 'chapter_content'})
        # 顶部指标按模块范围统计（含同模块的普通调用）
        self.assertEqual(data['summary']['total_requests'], 3)

        self.assertEqual(
            aggregate_failures(user=self.user, module='timeline')['rows'], [])

    def test_module_and_scene_filters_combine(self):
        _failed_request(self.user, 'req-a', attempts=1, task_type=SCENE_MAIN)
        _log(self.user, request_id='req-b', task_type='chapter_content',
             is_success=False, error_type='json_parse', is_final_failure=True)

        data = aggregate_failures(user=self.user, module='chapter', scene=SCENE_MAIN)

        self.assertEqual([row['scene'] for row in data['rows']], [SCENE_MAIN])

    def test_error_type_filter_unknown_matches_blank(self):
        _failed_request(self.user, 'req-blank', attempts=1, error_type='')
        _failed_request(self.user, 'req-trunc', attempts=1, error_type='truncated')

        data = aggregate_failures(user=self.user, error_type='unknown')

        self.assertEqual(len(data['rows']), 1)
        self.assertEqual(data['rows'][0]['failed_attempts'], 1)

    def test_pagination_slices_rows_and_clamps_params(self):
        for index in range(5):
            _failed_request(self.user, f'req-{index}', attempts=1,
                            task_type=f'chapter_verify_{index}',
                            error_type='json_parse')

        first = aggregate_failures(user=self.user, page=1, page_size=2)
        self.assertEqual(len(first['rows']), 2)
        self.assertEqual(first['pagination'],
                         {'page': 1, 'page_size': 2, 'total': 5, 'total_pages': 3})

        last = aggregate_failures(user=self.user, page=3, page_size=2)
        self.assertEqual(len(last['rows']), 1)

        # 越界页回落到最后一页
        beyond = aggregate_failures(user=self.user, page=99, page_size=2)
        self.assertEqual(beyond['pagination']['page'], 3)

        # 非法 / 越界参数被夹紧
        clamped = aggregate_failures(user=self.user, page='x', page_size=9999)
        self.assertEqual(clamped['pagination']['page'], 1)
        self.assertEqual(clamped['pagination']['page_size'], MAX_PAGE_SIZE)

    def test_facets_ignore_own_filter(self):
        """选中模块后，其余模块仍要留在候选里，否则用户无法切回"""
        _failed_request(self.user, 'req-c', attempts=1, task_type=SCENE_MAIN)
        _failed_request(self.user, 'req-n', attempts=1, task_type=SCENE_OTHER)

        data = aggregate_failures(user=self.user, module='chapter')

        self.assertEqual({entry['value'] for entry in data['filters']['modules']},
                         {'chapter', 'note'})
        chapter = next(entry for entry in data['filters']['modules']
                       if entry['value'] == 'chapter')
        self.assertEqual(chapter['label'], '章节')
        self.assertEqual(chapter['count'], 1)
        # 提示词候选只保留模块内的，且带上模块信息
        self.assertEqual([entry['value'] for entry in data['filters']['scenes']],
                         [SCENE_MAIN])
        self.assertEqual(data['filters']['scenes'][0]['module_name'], '章节')

    def test_facets_expose_labels_and_counts(self):
        _failed_request(self.user, 'req-1', attempts=2, error_type='truncated')

        data = aggregate_failures(user=self.user)
        modules = data['filters']['modules'][0]
        error_types = data['filters']['error_types'][0]

        self.assertEqual(modules['value'], 'chapter')
        self.assertEqual(modules['failed_attempts'], 2)
        self.assertEqual(error_types['label'], '输出截断')
        self.assertEqual(error_types['count'], 1)
        self.assertGreater(error_types['wasted_cost'], 0)

    def test_project_and_date_filters(self):
        project = ProjectList.objects.create(user=self.user, title='P1')
        _log(self.user, request_id='with-project', project=project)
        _log(self.user, request_id='no-project')
        old = _log(self.user, request_id='old')
        TokenUsageLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=30))

        by_project = aggregate_failures(user=self.user, project_id=project.id)
        self.assertEqual(by_project['summary']['total_requests'], 1)

        start = (timezone.localdate() - timedelta(days=3)).isoformat()
        by_date = aggregate_failures(user=self.user, start=start)
        self.assertEqual(by_date['summary']['total_requests'], 2)

        end = (timezone.localdate() - timedelta(days=20)).isoformat()
        only_old = aggregate_failures(user=self.user, end=end)
        self.assertEqual(only_old['summary']['total_requests'], 1)

        # 非法日期不报错，等同不过滤
        bad = aggregate_failures(user=self.user, start='not-a-date', end='x')
        self.assertEqual(bad['summary']['total_requests'], 3)

    def test_exclude_legacy_switch(self):
        _log(self.user, request_id='legacy-1')
        _log(self.user, request_id='real-1')

        with_legacy = aggregate_failures(user=self.user)['summary']
        without_legacy = aggregate_failures(user=self.user, exclude_legacy=True)['summary']

        self.assertEqual(with_legacy['total_requests'], 2)
        self.assertEqual(without_legacy['total_requests'], 1)

    def test_other_users_are_isolated(self):
        other = _create_user('llm_other')
        _log(other, request_id='other-req')
        _log(self.user, request_id='my-req')

        self.assertEqual(aggregate_failures(user=self.user)['summary']['total_requests'], 1)


class FailureSuggestionTest(TestCase):
    """2.7 `max_tokens` 建议算法"""

    def setUp(self):
        self.user = _create_user()

    def _add_samples(self, count, output_tokens, finish_reason='stop', task_type=SCENE_MAIN):
        for _ in range(count):
            _log(self.user, request_id=uuid4().hex,
                 task_type=task_type, is_success=True, finish_reason=finish_reason,
                 output_tokens=output_tokens, total_tokens=output_tokens)

    def _truncated(self, model_name='deepseek-chat', max_tokens=8192):
        _failed_request(self.user, 'req-trunc', attempts=1, error_type='truncated',
                        tokens=max_tokens, cost='0.1', model_name=model_name,
                        max_tokens=max_tokens, finish_reason='length')

    def _entry(self, scene=SCENE_MAIN, error_type='truncated'):
        data = aggregate_failures(user=self.user, scene=scene, error_type=error_type)
        return _rows(data, error_type=error_type)[0]

    def test_suggestion_ok_when_target_fits_cap(self):
        # deepseek-reasoner 常量上限 65536；p95=10000 → 12000 → 档位 16384
        self._add_samples(12, 10000)
        self._truncated(model_name='deepseek-reasoner', max_tokens=60000)

        entry = self._entry()

        self.assertEqual(entry['p95_success_output_tokens'], 10000)
        self.assertEqual(entry['model_cap'], 65536)
        self.assertEqual(entry['suggested_max_tokens'], 16384)
        self.assertIn('调到 16384', entry['action'])

    def test_suggestion_flipped_when_over_cap(self):
        # deepseek-chat 常量上限 8192；p95=7000 → 8400 → 档位 16384 > 8192
        self._add_samples(12, 7000)
        self._truncated()

        entry = self._entry()

        self.assertIsNone(entry['suggested_max_tokens'])
        self.assertEqual(entry['model_cap'], 8192)
        self.assertIn('需改为分段生成', entry['action'])

    def test_suggestion_skipped_when_samples_insufficient(self):
        self._add_samples(3, 1000)
        self._truncated()

        entry = self._entry()

        self.assertEqual(entry['p95_success_output_tokens'], 1000)
        self.assertIsNone(entry['suggested_max_tokens'])
        self.assertIn('样本不足', entry['action'])

    def test_suggestion_none_when_beyond_top_tier(self):
        self._add_samples(12, 120000)
        self._truncated(model_name='deepseek-reasoner', max_tokens=120000)

        entry = self._entry()

        self.assertIsNone(entry['suggested_max_tokens'])
        self.assertIn('最大档位', entry['action'])

    def test_truncated_samples_excluded_from_p95(self):
        """截断样本是「撞墙值」，绝不能参与外推"""
        self._add_samples(12, 1000, finish_reason='stop')
        self._add_samples(12, 8000, finish_reason='length')
        self._truncated()

        entry = self._entry()

        self.assertEqual(entry['p95_success_output_tokens'], 1000)

    def test_no_samples_keeps_null_p95(self):
        self._truncated()

        entry = self._entry()

        self.assertIsNone(entry['p95_success_output_tokens'])
        self.assertIsNone(entry['suggested_max_tokens'])


class FailureAggregationApiTest(TestCase):
    """`GET /api/llm/failures/`"""

    def setUp(self):
        self.user = _create_user()
        self.factory = APIRequestFactory()

    def _get(self, params=None, authenticated=True):
        request = self.factory.get('/api/llm/failures/', params or {})
        if authenticated:
            force_authenticate(request, user=self.user)
        return ApiLLMFailuresView.as_view()(request)

    def test_requires_authentication(self):
        self.assertEqual(self._get(authenticated=False).status_code, 401)

    def test_returns_empty_structure(self):
        response = self._get()
        body = _json(response)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(body['success'])
        self.assertEqual(body['rows'], [])
        self.assertEqual(body['summary']['total_attempts'], 0)
        self.assertEqual(body['filters'], {'modules': [], 'scenes': [], 'error_types': []})
        self.assertEqual(body['pagination'],
                         {'page': 1, 'page_size': DEFAULT_PAGE_SIZE,
                          'total': 0, 'total_pages': 0})

    def test_returns_payload_with_filters(self):
        _failed_request(self.user, 'req-1', attempts=2, error_type='truncated')
        _log(self.user, request_id='ok-1')

        response = self._get({'scene': SCENE_MAIN, 'order_by': 'failed_attempts'})
        body = _json(response)

        self.assertEqual(body['order_by'], 'failed_attempts')
        self.assertEqual(body['summary']['failed_requests'], 1)
        self.assertEqual(body['summary']['failed_attempts'], 2)
        self.assertEqual(len(body['rows']), 1)
        self.assertEqual(body['rows'][0]['module'], 'chapter')
        self.assertEqual(body['pagination']['total'], 1)
        self.assertEqual(body['filters']['modules'][0]['value'], 'chapter')

    def test_invalid_order_by_falls_back(self):
        response = self._get({'order_by': 'nonsense'})
        self.assertEqual(_json(response)['order_by'], 'wasted_cost')

    def test_exclude_legacy_flag_parsing(self):
        _log(self.user, request_id='legacy-9')
        _log(self.user, request_id='legacy-8')
        _log(self.user, request_id='real-9')

        self.assertEqual(_json(self._get())['summary']['total_requests'], 3)
        self.assertEqual(
            _json(self._get({'exclude_legacy': '1'}))['summary']['total_requests'], 1)

    def test_service_error_returns_500(self):
        with patch('apps.llm.views.aggregate_failures', side_effect=RuntimeError('boom')):
            response = self._get()
        self.assertEqual(response.status_code, 500)
        self.assertFalse(_json(response)['success'])


# ========== 阶段 6：服务商预设 ==========


class TokenUsageLogModelTest(TestCase):
    """模型层：`__str__` / 今日用量"""

    def setUp(self):
        self.user = _create_user('model_user')

    def test_str_representations(self):
        log = _log(self.user, request_id='str-req')
        self.assertIn('model_user', str(log))

        preset = ProviderPreset.objects.create(code='strprov', name='StrProv')
        self.assertEqual(str(preset), 'strprov - StrProv')
        model = ProviderModel.objects.create(provider=preset, name='m1')
        self.assertEqual(str(model), 'strprov/m1')

    def test_get_daily_usage_only_counts_today_and_success(self):
        _log(self.user, request_id='today-ok', input_tokens=10, output_tokens=20,
             total_tokens=30, input_cache_hit_tokens=1, input_cache_miss_tokens=9)
        _log(self.user, request_id='today-fail', is_success=False, total_tokens=999)
        old = _log(self.user, request_id='old-ok', total_tokens=500)
        TokenUsageLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=2))

        usage = TokenUsageLog.get_daily_usage(self.user)

        self.assertEqual(usage['count'], 1)
        self.assertEqual(usage['total_tokens'], 30)
        self.assertEqual(usage['input_tokens'], 10)
        self.assertEqual(usage['output_tokens'], 20)
        self.assertEqual(usage['input_cache_hit_tokens'], 1)
        self.assertEqual(usage['input_cache_miss_tokens'], 9)


class ProviderPresetServiceTest(TestCase):
    """预设读源 / 写回"""

    def setUp(self):
        cache.delete(MODEL_CAP_CACHE_KEY)

    def tearDown(self):
        cache.delete(MODEL_CAP_CACHE_KEY)

    def test_falls_back_to_constants_when_db_empty(self):
        presets = get_provider_presets()

        self.assertEqual(set(presets.keys()), set(PROVIDER_PRESETS.keys()))
        self.assertEqual(len(presets), 8)
        self.assertEqual(presets['deepseek']['name'], 'DeepSeek')
        self.assertIn('max_output_tokens', presets['deepseek']['models'][0])
        self.assertIsNone(presets['deepseek']['models'][0]['max_output_tokens'])

    def test_db_is_source_of_truth_when_present(self):
        upsert_provider_preset('custom', {
            'name': '自定义', 'base_url': 'https://example.com', 'requires_proxy': True,
            'proxy_note': 'x', 'models': [
                {'name': 'm1', 'label': 'M1', 'input_price': 1.5, 'output_price': 2.5,
                 'cache_hit_price': 0.5, 'max_output_tokens': 4096},
            ],
        })

        presets = get_provider_presets()

        self.assertEqual(list(presets.keys()), ['custom'])
        self.assertTrue(presets['custom']['requires_proxy'])
        model = presets['custom']['models'][0]
        self.assertEqual(model['input_price'], 1.5)
        self.assertEqual(model['max_output_tokens'], 4096)

    def test_upsert_replaces_models_as_a_whole(self):
        upsert_provider_preset('p1', {'name': 'P1', 'models': [
            {'name': 'a'}, {'name': 'b'}]})
        upsert_provider_preset('p1', {'name': 'P1 改名', 'models': [{'name': 'c'}]})

        preset = ProviderPreset.objects.get(code='p1')
        self.assertEqual(preset.name, 'P1 改名')
        self.assertEqual(list(preset.models.values_list('name', flat=True)), ['c'])

    def test_upsert_skips_blank_model_name_and_parses_prices(self):
        upsert_provider_preset('p2', {'models': [
            {'name': '  '}, {'name': 'ok', 'input_price': 'bad'}]})

        preset = ProviderPreset.objects.get(code='p2')
        self.assertEqual(preset.name, 'p2')
        self.assertEqual(preset.models.count(), 1)
        self.assertEqual(preset.models.first().input_price, Decimal('0'))

    def test_delete_cascades_models(self):
        upsert_provider_preset('p3', {'models': [{'name': 'a'}, {'name': 'b'}]})

        self.assertTrue(delete_provider_preset('p3'))
        self.assertEqual(ProviderModel.objects.count(), 0)
        self.assertFalse(delete_provider_preset('p3'))

    def test_exists_and_permission_helpers(self):
        self.assertFalse(provider_preset_exists('nope'))
        upsert_provider_preset('yes', {'models': []})
        self.assertTrue(provider_preset_exists('yes'))

        self.assertTrue(can_edit_provider_presets(self._user()))

    def _user(self):
        return User.objects.create_user(username='preset_perm_user', password='pwd12345')

    def test_can_edit_rejects_anonymous(self):
        from django.contrib.auth.models import AnonymousUser
        self.assertFalse(can_edit_provider_presets(AnonymousUser()))
        self.assertFalse(can_edit_provider_presets(None))

    def test_invalidate_model_cap_cache_on_write(self):
        cache.set(MODEL_CAP_CACHE_KEY, {'m': 1}, 300)
        upsert_provider_preset('p4', {'models': []})
        self.assertIsNone(cache.get(MODEL_CAP_CACHE_KEY))

    def test_resolve_model_cap_reads_db_and_ignores_blank(self):
        self.assertIsNone(resolve_model_cap(''))
        self.assertIsNone(resolve_model_cap(None))
        upsert_provider_preset('p5', {'models': [
            {'name': 'with-cap', 'max_output_tokens': 2048},
            {'name': 'no-cap'},
        ]})

        self.assertEqual(resolve_model_cap('with-cap'), 2048)
        self.assertIsNone(resolve_model_cap('no-cap'))


class ProviderPresetApiTest(TestCase):
    """`/api/llm/provider-presets/` CRUD"""

    def setUp(self):
        self.user = _create_user()
        self.factory = APIRequestFactory()
        cache.delete(MODEL_CAP_CACHE_KEY)

    def tearDown(self):
        cache.delete(MODEL_CAP_CACHE_KEY)

    def _call(self, view, method, path, data=None, code=None, authenticated=True):
        request = getattr(self.factory, method)(path, data or {}, format='json')
        if authenticated:
            force_authenticate(request, user=self.user)
        if code is None:
            return view.as_view()(request)
        return view.as_view()(request, code=code)

    def test_get_returns_presets_dict_and_permission(self):
        response = self._call(ApiProviderPresetsView, 'get', '/api/llm/provider-presets/')
        body = _json(response)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(body['provider_presets']), 8)
        self.assertTrue(body['can_edit'])

    def test_post_creates_preset(self):
        response = self._call(ApiProviderPresetsView, 'post', '/api/llm/provider-presets/',
                              {'code': 'myprov', 'name': 'MyProv', 'models': [
                                  {'name': 'm', 'max_output_tokens': 4096}]})

        self.assertEqual(response.status_code, 201)
        self.assertIn('myprov', _json(response)['provider_presets'])
        self.assertEqual(ProviderModel.objects.get(name='m').max_output_tokens, 4096)

    def test_post_rejects_duplicate_and_bad_code_and_bad_models(self):
        upsert_provider_preset('dup', {'models': []})

        duplicate = self._call(ApiProviderPresetsView, 'post', '/',
                               {'code': 'dup'})
        self.assertEqual(duplicate.status_code, 409)

        bad_code = self._call(ApiProviderPresetsView, 'post', '/', {'code': 'Bad Code'})
        self.assertEqual(bad_code.status_code, 400)

        bad_models = self._call(ApiProviderPresetsView, 'post', '/',
                                {'code': 'okcode', 'models': 'nope'})
        self.assertEqual(bad_models.status_code, 400)

    def test_post_without_permission_returns_403(self):
        with patch('apps.llm.views.can_edit_provider_presets', return_value=False):
            response = self._call(ApiProviderPresetsView, 'post', '/', {'code': 'x'})
        self.assertEqual(response.status_code, 403)

    def test_put_updates_and_404_when_missing(self):
        upsert_provider_preset('upd', {'name': '旧', 'models': [{'name': 'a'}]})

        response = self._call(ApiProviderPresetDetailView, 'put', '/',
                              {'name': '新', 'models': [{'name': 'b'}]}, code='upd')

        self.assertEqual(response.status_code, 200)
        preset = ProviderPreset.objects.get(code='upd')
        self.assertEqual(preset.name, '新')
        self.assertEqual(list(preset.models.values_list('name', flat=True)), ['b'])

        missing = self._call(ApiProviderPresetDetailView, 'put', '/', {'name': 'x'},
                             code='nope')
        self.assertEqual(missing.status_code, 404)

        bad_models = self._call(ApiProviderPresetDetailView, 'put', '/',
                                {'models': [1, 2]}, code='upd')
        self.assertEqual(bad_models.status_code, 400)

    def test_delete_removes_and_404_when_missing(self):
        upsert_provider_preset('del', {'models': [{'name': 'a'}]})

        response = self._call(ApiProviderPresetDetailView, 'delete', '/', code='del')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ProviderPreset.objects.filter(code='del').exists())

        again = self._call(ApiProviderPresetDetailView, 'delete', '/', code='del')
        self.assertEqual(again.status_code, 404)

    def test_write_without_permission_returns_403(self):
        upsert_provider_preset('perm', {'models': []})
        with patch('apps.llm.views.can_edit_provider_presets', return_value=False):
            put_response = self._call(ApiProviderPresetDetailView, 'put', '/',
                                      {'models': []}, code='perm')
            delete_response = self._call(ApiProviderPresetDetailView, 'delete', '/',
                                         code='perm')
        self.assertEqual(put_response.status_code, 403)
        self.assertEqual(delete_response.status_code, 403)

    def test_requires_authentication(self):
        response = self._call(ApiProviderPresetsView, 'get', '/', authenticated=False)
        self.assertEqual(response.status_code, 401)

    def test_post_without_models_key_creates_empty_preset(self):
        response = self._call(ApiProviderPresetsView, 'post', '/', {'code': 'naked'})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(ProviderModel.objects.count(), 0)

    def test_get_error_returns_500(self):
        with patch('apps.llm.views.get_provider_presets', side_effect=RuntimeError('boom')):
            response = self._call(ApiProviderPresetsView, 'get', '/')
        self.assertEqual(response.status_code, 500)

    def test_write_errors_return_500(self):
        upsert_provider_preset('boom', {'models': []})
        with patch('apps.llm.views.upsert_provider_preset', side_effect=RuntimeError('boom')):
            post_response = self._call(ApiProviderPresetsView, 'post', '/', {'code': 'newbie'})
            put_response = self._call(ApiProviderPresetDetailView, 'put', '/',
                                      {'models': []}, code='boom')
        self.assertEqual(post_response.status_code, 500)
        self.assertEqual(put_response.status_code, 500)

    def test_delete_error_returns_500(self):
        with patch('apps.llm.views.delete_provider_preset', side_effect=RuntimeError('boom')):
            response = self._call(ApiProviderPresetDetailView, 'delete', '/', code='boom')
        self.assertEqual(response.status_code, 500)


class SeedProviderPresetsCommandTest(TestCase):
    """`seed_provider_presets` 命令"""

    def setUp(self):
        cache.delete(MODEL_CAP_CACHE_KEY)

    def tearDown(self):
        cache.delete(MODEL_CAP_CACHE_KEY)

    def test_seed_is_idempotent(self):
        call_command('seed_provider_presets')
        presets = ProviderPreset.objects.count()
        models = ProviderModel.objects.count()

        self.assertEqual(presets, len(PROVIDER_PRESETS))
        self.assertEqual(models, sum(len(p['models']) for p in PROVIDER_PRESETS.values()))

        call_command('seed_provider_presets')
        self.assertEqual(ProviderPreset.objects.count(), presets)
        self.assertEqual(ProviderModel.objects.count(), models)

    def test_seed_keeps_manually_configured_max_output_tokens(self):
        call_command('seed_provider_presets')
        ProviderModel.objects.filter(name='qwen-max').update(max_output_tokens=4096)

        call_command('seed_provider_presets')

        self.assertEqual(ProviderModel.objects.get(name='qwen-max').max_output_tokens, 4096)

    def test_seed_reset_clears_and_reloads(self):
        call_command('seed_provider_presets')
        ProviderPreset.objects.create(code='extra', name='Extra')

        call_command('seed_provider_presets', '--reset')

        self.assertFalse(ProviderPreset.objects.filter(code='extra').exists())
        self.assertEqual(ProviderPreset.objects.count(), len(PROVIDER_PRESETS))


class ModelCapResolverTest(TestCase):
    """`agent/config.py::model_max_output_tokens` 的注册器链路（2.9）"""

    def setUp(self):
        cache.delete(MODEL_CAP_CACHE_KEY)
        self._original_resolver = agent_config._model_cap_resolver

    def tearDown(self):
        agent_config.register_model_cap_resolver(self._original_resolver)
        cache.delete(MODEL_CAP_CACHE_KEY)

    def test_resolver_registered_on_app_ready(self):
        self.assertIsNotNone(agent_config._model_cap_resolver)

    def test_db_value_wins_over_constants(self):
        upsert_provider_preset('resolver', {'models': [
            {'name': 'test-cap-model', 'max_output_tokens': 1234}]})

        self.assertEqual(model_max_output_tokens('test-cap-model'), 1234)

    def test_falls_back_to_constants_when_db_missing_model(self):
        self.assertEqual(model_max_output_tokens('deepseek-chat'), 8192)
        # 未知模型不猜测
        self.assertIsNone(model_max_output_tokens('totally-unknown-model'))

    def test_unregistered_resolver_keeps_constant_behaviour(self):
        upsert_provider_preset('resolver2', {'models': [
            {'name': 'test-cap-model-2', 'max_output_tokens': 1234}]})

        agent_config.register_model_cap_resolver(None)

        self.assertIsNone(model_max_output_tokens('test-cap-model-2'))
        self.assertEqual(model_max_output_tokens('deepseek-chat'), 8192)

    def test_invalidate_after_upsert_reflects_new_cap(self):
        upsert_provider_preset('resolver3', {'models': [
            {'name': 'test-cap-model-3', 'max_output_tokens': 100}]})
        self.assertEqual(model_max_output_tokens('test-cap-model-3'), 100)

        upsert_provider_preset('resolver3', {'models': [
            {'name': 'test-cap-model-3', 'max_output_tokens': 200}]})

        self.assertEqual(model_max_output_tokens('test-cap-model-3'), 200)

    def test_clip_config_params_uses_db_cap(self):
        from agent.config import clip_config_params

        upsert_provider_preset('resolver4', {'models': [
            {'name': 'test-clip-model', 'max_output_tokens': 1000}]})

        clipped = clip_config_params({'max_tokens': 5000}, model='test-clip-model')
        self.assertEqual(clipped['max_tokens'], 1000)


class AggregationHelperTest(TestCase):
    """聚合用的小工具函数"""

    def test_percentile(self):
        self.assertIsNone(_percentile([], 0.95))
        self.assertEqual(_percentile([7], 0.95), 7)
        self.assertEqual(_percentile([1, 2, 3, 4, 5], 0.5), 3)
        self.assertEqual(_percentile(list(range(1, 101)), 0.95), 95)

    def test_ceil_to_tier(self):
        self.assertEqual(_ceil_to_tier(1), 8192)
        self.assertEqual(_ceil_to_tier(8192), 8192)
        self.assertEqual(_ceil_to_tier(8193), 16384)
        self.assertEqual(_ceil_to_tier(131072), 131072)
        self.assertIsNone(_ceil_to_tier(131073))

    def test_safe_div(self):
        self.assertEqual(_safe_div(1, 4), 0.25)
        self.assertEqual(_safe_div(1, 0), 0.0)
        self.assertEqual(_safe_div(None, 5), 0.0)
        self.assertEqual(_safe_div('bad', 5), 0.0)


# ========== 阶段 3：历史数据搬迁命令 ==========

#: 旧表名（命令默认源表）
LEGACY_TABLE = 'user_tokenusagelog'

#: 旧表 DDL —— 命令用原生 SQL 读旧表（ORM 访问不到），测试需自建同结构表
LEGACY_DDL = f'''
CREATE TABLE {LEGACY_TABLE} (
    id integer PRIMARY KEY,
    user_id integer NOT NULL,
    project_id integer,
    llm_config_id integer,
    model_name varchar(200) NOT NULL DEFAULT '',
    input_tokens integer NOT NULL DEFAULT 0,
    output_tokens integer NOT NULL DEFAULT 0,
    total_tokens integer NOT NULL DEFAULT 0,
    input_cache_hit_tokens integer NOT NULL DEFAULT 0,
    input_cache_miss_tokens integer NOT NULL DEFAULT 0,
    cost numeric(10, 4) NOT NULL DEFAULT 0,
    task_type varchar(50) NOT NULL DEFAULT '',
    is_success boolean NOT NULL DEFAULT true,
    error_message varchar(500) NOT NULL DEFAULT '',
    created_at timestamp with time zone NOT NULL
)
'''


class MigrateTokenUsageCommandTest(TestCase):
    """`migrate_token_usage` 命令（阶段 3）

    验收口径（方案「五、测试与验收」）：行数 / SUM(total_tokens) / SUM(cost) 三项全等；
    `created_at` 逐条保留；sequence 已推进；重复执行不产生重复行；源表不存在正常退出；
    孤儿外键跳过且不中断整批；搬完后 `request_id` 为空的行数为 0，历史记录形如 `legacy-123`。
    """

    def setUp(self):
        self.user = _create_user('migrate_user')
        self._drop_legacy_table()
        with connection.cursor() as cursor:
            cursor.execute(LEGACY_DDL)

    def tearDown(self):
        self._drop_legacy_table()

    # ---------- 辅助 ----------

    @staticmethod
    def _drop_legacy_table():
        with connection.cursor() as cursor:
            cursor.execute(f'DROP TABLE IF EXISTS {LEGACY_TABLE}')

    @staticmethod
    def _insert_legacy(row_id, user_id, *, project_id=None, llm_config_id=None,
                       model_name='deepseek-chat', total_tokens=100, cost='0.0100',
                       created_at=None, is_success=True, task_type='chapter_content_generate'):
        """按旧表结构插一行（input/output 固定 40/60，校验只看总 token 与费用）"""
        with connection.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {LEGACY_TABLE} '
                '(id, user_id, project_id, llm_config_id, model_name, input_tokens, output_tokens, '
                ' total_tokens, input_cache_hit_tokens, input_cache_miss_tokens, cost, task_type, '
                ' is_success, error_message, created_at) '
                'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, 0, %s, %s, %s, %s, %s)',
                [row_id, user_id, project_id, llm_config_id, model_name, 40, 60,
                 total_tokens, Decimal(cost), task_type, is_success, '',
                 created_at or timezone.now()],
            )

    # ---------- 用例 ----------

    def test_exits_cleanly_when_source_table_missing(self):
        self._drop_legacy_table()
        out = StringIO()

        call_command('migrate_token_usage', stdout=out)

        self.assertIn('不存在', out.getvalue())
        self.assertEqual(TokenUsageLog.objects.count(), 0)

    def test_migrates_rows_preserving_created_at_and_request_id(self):
        ts1 = timezone.now() - timedelta(days=3)
        ts2 = timezone.now() - timedelta(days=1)
        self._insert_legacy(1, self.user.id, total_tokens=100, cost='0.0100', created_at=ts1)
        self._insert_legacy(2, self.user.id, total_tokens=250, cost='0.0250', created_at=ts2)
        out = StringIO()

        call_command('migrate_token_usage', stdout=out)

        self.assertEqual(TokenUsageLog.objects.count(), 2)
        self.assertEqual(TokenUsageLog.objects.aggregate(t=Sum('total_tokens'))['t'], 350)
        # SUM(cost) 用 Decimal 比较（禁用 float 转换）
        self.assertEqual(TokenUsageLog.objects.aggregate(c=Sum('cost'))['c'], Decimal('0.0350'))
        self.assertIn('三项校验一致', out.getvalue())

        row1 = TokenUsageLog.objects.get(id=1)
        self.assertEqual(row1.request_id, 'legacy-1')
        self.assertEqual(row1.request_id, f'legacy-{row1.id}')
        self.assertEqual(row1.task_type, 'chapter_content_generate')
        # created_at 逐条保留（auto_now_add 不会把它改写成执行时刻）
        self.assertAlmostEqual(row1.created_at, ts1, delta=timedelta(seconds=1))
        self.assertAlmostEqual(TokenUsageLog.objects.get(id=2).created_at, ts2,
                               delta=timedelta(seconds=1))

    def test_blank_request_id_count_is_zero_after_migration(self):
        self._insert_legacy(1, self.user.id)
        self._insert_legacy(2, self.user.id)
        out = StringIO()

        call_command('migrate_token_usage', stdout=out)

        self.assertIn('request_id 为空的记录数: 0', out.getvalue())
        self.assertEqual(TokenUsageLog.objects.filter(request_id='').count(), 0)
        self.assertEqual(
            sorted(TokenUsageLog.objects.values_list('request_id', flat=True)),
            ['legacy-1', 'legacy-2'],
        )

    def test_second_run_is_idempotent(self):
        self._insert_legacy(1, self.user.id)
        call_command('migrate_token_usage', stdout=StringIO())
        out = StringIO()

        call_command('migrate_token_usage', stdout=out)

        self.assertEqual(TokenUsageLog.objects.count(), 1)
        self.assertIn('新写入 0 行', out.getvalue())

    def test_sequence_advanced_so_new_insert_does_not_conflict(self):
        self._insert_legacy(7, self.user.id)
        call_command('migrate_token_usage', stdout=StringIO())

        created = _log(self.user)          # 不显式给 id，走 sequence

        self.assertGreater(created.id, 7)

    def test_orphan_rows_skipped_without_aborting_batch(self):
        self._insert_legacy(1, self.user.id)
        self._insert_legacy(2, 999999)                        # 用户不存在
        self._insert_legacy(3, self.user.id, project_id=999999)  # 项目不存在
        out = StringIO()

        # 孤儿行被跳过 → 源表 3 行 / 新表 1 行 → 三项校验必然不一致，
        # 命令据此拒绝放行「DROP 旧表」步骤（SystemExit 是预期行为，不是崩溃）
        with self.assertRaises(SystemExit):
            call_command('migrate_token_usage', stdout=out, stderr=StringIO())

        self.assertIn('孤儿外键行: 2', out.getvalue())
        self.assertEqual(TokenUsageLog.objects.count(), 1)
        self.assertEqual(TokenUsageLog.objects.get().request_id, 'legacy-1')

    def test_no_skip_orphans_flag_drops_the_filter(self):
        self._insert_legacy(1, self.user.id)

        call_command('migrate_token_usage', '--no-skip-orphans', stdout=StringIO())

        self.assertEqual(TokenUsageLog.objects.count(), 1)

    def test_empty_source_table_passes_verification(self):
        out = StringIO()

        call_command('migrate_token_usage', stdout=out)

        self.assertIn('三项校验一致', out.getvalue())
        self.assertEqual(TokenUsageLog.objects.count(), 0)

    def test_batch_size_and_custom_request_prefix(self):
        self._insert_legacy(1, self.user.id)
        self._insert_legacy(2, self.user.id)

        call_command('migrate_token_usage', '--batch-size', '1',
                     '--legacy-request-prefix', 'old-', stdout=StringIO())

        self.assertEqual(TokenUsageLog.objects.count(), 2)
        self.assertEqual(
            sorted(TokenUsageLog.objects.values_list('request_id', flat=True)),
            ['old-1', 'old-2'],
        )

    def test_dry_run_writes_nothing(self):
        self._insert_legacy(1, self.user.id)
        out = StringIO()

        call_command('migrate_token_usage', '--dry-run', stdout=out)

        self.assertEqual(TokenUsageLog.objects.count(), 0)
        self.assertIn('[dry-run]', out.getvalue())

    def test_verification_mismatch_raises_system_exit(self):
        self._insert_legacy(1, self.user.id, total_tokens=100, cost='0.0100')
        # 目标表预置同 id 但数值不同的行 → ON CONFLICT DO NOTHING 跳过 → 三项校验不一致
        TokenUsageLog.objects.create(
            id=1, user=self.user, model_name='deepseek-chat', total_tokens=5,
            cost=Decimal('0.0001'), request_id='legacy-1', is_final_failure=True,
        )

        with self.assertRaises(SystemExit):
            call_command('migrate_token_usage', stdout=StringIO(), stderr=StringIO())


class BackfillFailureMetaCommandTest(TestCase):
    """`backfill_failure_meta` 命令：历史数据补 `error_type` / `is_final_failure`"""

    def setUp(self):
        self.user = _create_user('backfill_user')

    def test_dry_run_writes_nothing(self):
        _log(self.user, request_id='r1', is_success=False, error_type='',
             error_message='JSON 解析失败')
        out = StringIO()

        call_command('backfill_failure_meta', '--dry-run', stdout=out)

        log = TokenUsageLog.objects.get(request_id='r1')
        self.assertEqual(log.error_type, '')
        self.assertFalse(log.is_final_failure)
        self.assertIn('[dry-run]', out.getvalue())

    def test_marks_last_failure_only_when_request_never_succeeded(self):
        for index in range(1, 4):
            _log(self.user, request_id='r-fail', attempt=index, is_success=False,
                 error_type='')
        _log(self.user, request_id='r-ok', attempt=1, is_success=False, error_type='')
        _log(self.user, request_id='r-ok', attempt=2, is_success=True)

        call_command('backfill_failure_meta', stdout=StringIO())

        failed = list(TokenUsageLog.objects.filter(request_id='r-fail')
                      .order_by('attempt').values_list('attempt', 'is_final_failure'))
        self.assertEqual(failed, [(1, False), (2, False), (3, True)])
        # 重试成功的请求不算最终失败（成功那轮更不能被标记）
        self.assertFalse(TokenUsageLog.objects.filter(request_id='r-ok',
                                                     is_final_failure=True).exists())

    def test_clears_stale_final_failure_flag(self):
        _log(self.user, request_id='r-ok', attempt=1, is_success=False,
             error_type='json_parse', is_final_failure=True)
        _log(self.user, request_id='r-ok', attempt=2, is_success=True)
        out = StringIO()

        call_command('backfill_failure_meta', stdout=out)

        self.assertFalse(TokenUsageLog.objects.get(request_id='r-ok',
                                                  attempt=1).is_final_failure)
        self.assertIn('待清除误标的「最终失败」: 1 条', out.getvalue())

    def test_blank_request_id_is_not_merged(self):
        _log(self.user, request_id='', is_success=False, error_type='truncated')

        call_command('backfill_failure_meta', stdout=StringIO())

        self.assertFalse(TokenUsageLog.objects.get(request_id='').is_final_failure)

    def test_backfills_error_type_and_is_idempotent(self):
        _log(self.user, request_id='r-a', is_success=False, error_type='',
             error_message='JSON 解析失败')
        _log(self.user, request_id='r-b', is_success=False, error_type='',
             error_message='')
        # 已有分类不覆盖（回填只处理 error_type 为空的记录）
        _log(self.user, request_id='r-c', is_success=False, error_type='auth',
             error_message='JSON 解析失败')

        call_command('backfill_failure_meta', stdout=StringIO())

        self.assertEqual(TokenUsageLog.objects.get(request_id='r-a').error_type, 'json_parse')
        self.assertEqual(TokenUsageLog.objects.get(request_id='r-b').error_type, 'unknown')
        self.assertEqual(TokenUsageLog.objects.get(request_id='r-c').error_type, 'auth')

        # 二次执行无待处理记录（幂等）
        out = StringIO()
        call_command('backfill_failure_meta', stdout=out)
        self.assertIn('失败原因 0 条', out.getvalue())


class UnifyTaskLabelsCommandTest(TestCase):
    """`unify_task_labels` 命令：归并同一操作的重复日志标签"""

    def setUp(self):
        self.user = _create_user('unify_user')

    def _task_types(self):
        return set(TokenUsageLog.objects.values_list('task_type', flat=True))

    def test_dry_run_writes_nothing(self):
        _log(self.user, task_type='chapter_content')
        out = StringIO()

        call_command('unify_task_labels', '--dry-run', stdout=out)

        self.assertEqual(self._task_types(), {'chapter_content'})
        self.assertIn('[dry-run]', out.getvalue())

    def test_merges_alias_into_scene_name(self):
        _log(self.user, task_type='chapter_content')
        _log(self.user, task_type='chapter_content_generate')
        _log(self.user, task_type='chapter_outline')
        _log(self.user, task_type='prompt_optimize_gen')

        call_command('unify_task_labels', stdout=StringIO())

        self.assertEqual(self._task_types(), {
            'chapter_content_generate', 'chapter_outline_generate',
            'prompt_optimize_generate'})

    def test_subtask_suffix_is_preserved(self):
        """`chapter_content_repair` 只替换基准名，后缀原样保留"""
        _log(self.user, task_type='chapter_content_repair')
        _log(self.user, task_type='chapter_content_retry')

        call_command('unify_task_labels', stdout=StringIO())

        self.assertEqual(self._task_types(), {
            'chapter_content_generate_repair', 'chapter_content_generate_retry'})

    def test_idempotent(self):
        _log(self.user, task_type='chapter_content')

        call_command('unify_task_labels', stdout=StringIO())
        out = StringIO()
        call_command('unify_task_labels', stdout=out)

        self.assertEqual(self._task_types(), {'chapter_content_generate'})
        self.assertIn('无需处理', out.getvalue())

    def test_distinct_operations_are_not_merged(self):
        """与 scene 不同名但确实是不同操作的标签，必须原样保留"""
        for task_type in ('chapter_verify', 'chapter_verify_fix',
                          'batch_chapter_check', 'batch_chapter_fix',
                          'reader_review', 'chapter_chat', 'chapter_scoring'):
            _log(self.user, task_type=task_type)

        call_command('unify_task_labels', stdout=StringIO())

        self.assertEqual(self._task_types(), {
            'chapter_verify', 'chapter_verify_fix', 'batch_chapter_check',
            'batch_chapter_fix', 'reader_review', 'chapter_chat', 'chapter_scoring'})


# ========== 阶段 7：按任务聚合（trace_id）+ 全量 API 请求日志 ==========


def _request_log(user, **kwargs):
    """造一条 API 请求日志"""
    defaults = {
        'trace_id': uuid4().hex,
        'method': 'POST',
        'path': '/api/chapter/summary/generate/',
        'status_code': 200,
        'duration_ms': 120,
        'is_streaming': False,
        'error': '',
    }
    defaults.update(kwargs)
    return ApiRequestLog.objects.create(user=user, **defaults)


class ApiRequestLogModelTest(TestCase):
    """模型层：`__str__` / 默认值 / 外键策略"""

    def setUp(self):
        self.user = _create_user('req_log_user')

    def test_str_and_defaults(self):
        record = ApiRequestLog.objects.create(user=self.user, method='GET',
                                              path='/api/llm/failures/')

        self.assertEqual(str(record), 'GET /api/llm/failures/ [0]')
        self.assertEqual(record.trace_id, '')
        self.assertEqual(record.status_code, 0)
        self.assertEqual(record.duration_ms, 0)
        self.assertFalse(record.is_streaming)
        self.assertEqual(record.error, '')
        self.assertIsNone(record.project)

    def test_ordering_is_latest_first(self):
        first = _request_log(self.user)
        ApiRequestLog.objects.filter(id=first.id).update(
            created_at=timezone.now() - timedelta(days=1))
        second = _request_log(self.user)

        self.assertEqual(list(ApiRequestLog.objects.values_list('id', flat=True)),
                         [second.id, first.id])

    def test_user_and_project_use_set_null(self):
        """删用户 / 删项目不应连带抹掉历史请求日志"""
        for field in ('user', 'project'):
            model_field = ApiRequestLog._meta.get_field(field)
            self.assertIs(model_field.remote_field.on_delete, models.SET_NULL)
            self.assertTrue(model_field.null)

    def test_project_link_and_trace_id(self):
        project = ProjectList.objects.create(user=self.user, title='P1')
        record = _request_log(self.user, project=project, trace_id='tid-1234567890',
                              is_streaming=True, error='boom')

        self.assertEqual(record.project_id, project.id)
        self.assertEqual(record.trace_id, 'tid-1234567890')
        self.assertTrue(record.is_streaming)
        self.assertEqual(record.error, 'boom')


class AggregateByTraceTest(TestCase):
    """按任务（`trace_id`）聚合：一次请求 = 一行 = N 次调用求和"""

    def setUp(self):
        self.user = _create_user('trace_agg_user')

    def _entry(self, payload, trace_id):
        return next(row for row in payload['rows'] if row['trace_id'] == trace_id)

    def test_empty_data_returns_zero_structure(self):
        data = aggregate_by_trace(user=self.user)

        self.assertEqual(data['rows'], [])
        self.assertEqual(data['summary']['traces'], 0)
        self.assertEqual(data['summary']['calls'], 0)
        self.assertEqual(data['summary']['avg_calls_per_trace'], 0.0)
        self.assertEqual(data['pagination'],
                         {'page': 1, 'page_size': DEFAULT_PAGE_SIZE,
                          'total': 0, 'total_pages': 0})
        self.assertIn('notes', data)

    def test_sums_calls_and_tokens_per_trace(self):
        """一个前端请求内的多次调用（含 repair / 重试）合并成一行"""
        for index in range(1, 4):
            _log(self.user, trace_id='trace-abc', attempt=index,
                 task_type=SCENE_MAIN + ('_repair' if index == 2 else ''),
                 input_tokens=100, output_tokens=50, total_tokens=150,
                 cost=Decimal('0.001'))
        _log(self.user, trace_id='trace-def', input_tokens=10, output_tokens=5,
             total_tokens=15, cost=Decimal('0.002'))

        data = aggregate_by_trace(user=self.user)
        first = self._entry(data, 'trace-abc')

        self.assertEqual(len(data['rows']), 2)
        self.assertEqual(first['calls'], 3)
        self.assertEqual(first['input_tokens'], 300)
        self.assertEqual(first['output_tokens'], 150)
        self.assertEqual(first['total_tokens'], 450)
        self.assertAlmostEqual(first['cost'], 0.003, places=6)
        self.assertEqual(first['failed_calls'], 0)
        self.assertEqual(first['scene'], SCENE_MAIN)
        self.assertEqual(first['scene_name'], '章节正文生成')
        self.assertEqual(first['module'], 'chapter')

        summary = data['summary']
        self.assertEqual(summary['traces'], 2)
        self.assertEqual(summary['calls'], 4)
        self.assertEqual(summary['total_tokens'], 465)
        # 平均每次请求触发的调用次数（评估「裂成几十条」的程度）
        self.assertEqual(summary['avg_calls_per_trace'], 2.0)

    def test_blank_trace_id_collapses_into_ungrouped_row(self):
        """存量数据不回填 → 天然坍缩成「未分组」一行"""
        for _ in range(3):
            _log(self.user, trace_id='')
        _log(self.user, trace_id='trace-real')

        data = aggregate_by_trace(user=self.user)
        ungrouped = self._entry(data, '')

        self.assertEqual(len(data['rows']), 2)
        self.assertEqual(ungrouped['trace_name'], UNGROUPED_TRACE_NAME)
        self.assertEqual(ungrouped['calls'], 3)
        # 「未分组」只是 trace 维度的合并，场景仍取该批调用的代表场景
        self.assertEqual(ungrouped['scene'], SCENE_MAIN)

    def test_failed_calls_counted(self):
        _log(self.user, trace_id='trace-f', is_success=False, error_type='json_parse')
        _log(self.user, trace_id='trace-f', is_success=True)

        entry = self._entry(aggregate_by_trace(user=self.user), 'trace-f')

        self.assertEqual(entry['calls'], 2)
        self.assertEqual(entry['failed_calls'], 1)

    def test_last_at_is_latest_call_time(self):
        old = _log(self.user, trace_id='trace-time')
        newest = _log(self.user, trace_id='trace-time')
        TokenUsageLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=2))

        entry = self._entry(aggregate_by_trace(user=self.user), 'trace-time')

        self.assertIsNotNone(entry['last_at'])
        self.assertAlmostEqual(
            datetime.fromisoformat(entry['last_at']),
            TokenUsageLog.objects.get(id=newest.id).created_at,
            delta=timedelta(seconds=1),
        )

    def test_ordered_by_last_at_desc(self):
        _log(self.user, trace_id='trace-old')
        _log(self.user, trace_id='trace-new')

        rows = aggregate_by_trace(user=self.user)['rows']

        self.assertEqual(rows[0]['trace_id'], 'trace-new')

    def test_pagination_and_param_clamping(self):
        for index in range(5):
            _log(self.user, trace_id=f'trace-{index}')

        first = aggregate_by_trace(user=self.user, page=1, page_size=2)
        self.assertEqual(len(first['rows']), 2)
        self.assertEqual(first['pagination'],
                         {'page': 1, 'page_size': 2, 'total': 5, 'total_pages': 3})
        # summary 统计全范围，不受当前页影响
        self.assertEqual(first['summary']['traces'], 5)

        beyond = aggregate_by_trace(user=self.user, page=99, page_size=2)
        self.assertEqual(beyond['pagination']['page'], 3)

        clamped = aggregate_by_trace(user=self.user, page='x', page_size=9999)
        self.assertEqual(clamped['pagination']['page'], 1)
        self.assertEqual(clamped['pagination']['page_size'], MAX_PAGE_SIZE)

    def test_project_and_date_filters(self):
        project = ProjectList.objects.create(user=self.user, title='P1')
        _log(self.user, trace_id='trace-p', project=project)
        _log(self.user, trace_id='trace-np')
        old = _log(self.user, trace_id='trace-old')
        TokenUsageLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=30))

        by_project = aggregate_by_trace(user=self.user, project_id=project.id)
        self.assertEqual([row['trace_id'] for row in by_project['rows']], ['trace-p'])

        start = (timezone.localdate() - timedelta(days=3)).isoformat()
        by_date = aggregate_by_trace(user=self.user, start=start)
        self.assertEqual(by_date['summary']['traces'], 2)

        end = (timezone.localdate() - timedelta(days=20)).isoformat()
        self.assertEqual(
            [row['trace_id'] for row in aggregate_by_trace(user=self.user, end=end)['rows']],
            ['trace-old'])

        bad = aggregate_by_trace(user=self.user, start='not-a-date', end='x')
        self.assertEqual(bad['summary']['traces'], 3)

    def test_other_users_are_isolated(self):
        other = _create_user('trace_other')
        _log(other, trace_id='trace-theirs')
        _log(self.user, trace_id='trace-mine')

        self.assertEqual(
            [row['trace_id'] for row in aggregate_by_trace(user=self.user)['rows']],
            ['trace-mine'])

    def test_unknown_scene_falls_back_to_other_module(self):
        _log(self.user, trace_id='trace-unknown', task_type='brand_new_scene')

        entry = self._entry(aggregate_by_trace(user=self.user), 'trace-unknown')

        self.assertEqual(entry['scene'], 'brand_new_scene')
        self.assertEqual(entry['module'], MODULE_OTHER)


class ListApiRequestLogsTest(TestCase):
    """请求日志明细：按用户隔离 + 时间 / 项目 / 路径 / 状态码筛选 + 分页"""

    def setUp(self):
        self.user = _create_user('req_list_user')

    def test_empty_data_returns_zero_structure(self):
        data = list_api_request_logs(user=self.user)

        self.assertEqual(data['rows'], [])
        self.assertEqual(data['pagination'],
                         {'page': 1, 'page_size': DEFAULT_PAGE_SIZE,
                          'total': 0, 'total_pages': 0})
        self.assertIn('notes', data)

    def test_row_shape(self):
        project = ProjectList.objects.create(user=self.user, title='P1')
        record = _request_log(self.user, project=project, method='POST',
                              path='/api/chapter/summary/generate/', status_code=200,
                              duration_ms=321, is_streaming=True, trace_id='tid-12345678')

        row = list_api_request_logs(user=self.user)['rows'][0]

        self.assertEqual(row['id'], record.id)
        self.assertEqual(row['trace_id'], 'tid-12345678')
        self.assertEqual(row['method'], 'POST')
        self.assertEqual(row['path'], '/api/chapter/summary/generate/')
        self.assertEqual(row['status_code'], 200)
        self.assertEqual(row['duration_ms'], 321)
        self.assertTrue(row['is_streaming'])
        self.assertEqual(row['project_id'], project.id)
        self.assertEqual(row['username'], 'req_list_user')
        self.assertIsNotNone(row['created_at'])

    def test_anonymous_rows_are_excluded(self):
        """未登录的 401 记录无用户归属，不在用户自助页面展示"""
        _request_log(None, status_code=401, path='/api/llm/failures/')
        _request_log(self.user)

        data = list_api_request_logs(user=self.user)

        self.assertEqual(data['pagination']['total'], 1)
        self.assertEqual(data['rows'][0]['username'], 'req_list_user')

        # 未登录行本身仍在库中
        self.assertTrue(ApiRequestLog.objects.filter(user__isnull=True).exists())

    def test_path_and_status_code_filters(self):
        _request_log(self.user, path='/api/chapter/summary/generate/', status_code=200)
        _request_log(self.user, path='/api/chapter/content/generate/', status_code=500)
        _request_log(self.user, path='/api/llm/failures/', status_code=401)

        by_path = list_api_request_logs(user=self.user, path='chapter')
        self.assertEqual(len(by_path['rows']), 2)

        by_code = list_api_request_logs(user=self.user, status_code='500')
        self.assertEqual(len(by_code['rows']), 1)
        self.assertEqual(by_code['rows'][0]['path'], '/api/chapter/content/generate/')

        both = list_api_request_logs(user=self.user, path='summary', status_code='200')
        self.assertEqual(len(both['rows']), 1)

        # 非法状态码 / 空路径等同不过滤
        self.assertEqual(
            list_api_request_logs(user=self.user, status_code='abc')['pagination']['total'], 3)
        self.assertEqual(
            list_api_request_logs(user=self.user, path='   ')['pagination']['total'], 3)

    def test_project_and_date_filters(self):
        project = ProjectList.objects.create(user=self.user, title='P1')
        _request_log(self.user, project=project)
        _request_log(self.user)
        old = _request_log(self.user)
        ApiRequestLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=30))

        by_project = list_api_request_logs(user=self.user, project_id=project.id)
        self.assertEqual(by_project['pagination']['total'], 1)

        start = (timezone.localdate() - timedelta(days=3)).isoformat()
        self.assertEqual(list_api_request_logs(user=self.user, start=start)['pagination']['total'], 2)

        end = (timezone.localdate() - timedelta(days=20)).isoformat()
        self.assertEqual(list_api_request_logs(user=self.user, end=end)['pagination']['total'], 1)

        bad = list_api_request_logs(user=self.user, project_id='abc',
                                   start='not-a-date', end='x')
        self.assertEqual(bad['pagination']['total'], 3)

    def test_pagination_clamps_params(self):
        for _ in range(3):
            _request_log(self.user)

        first = list_api_request_logs(user=self.user, page=1, page_size=2)
        self.assertEqual(len(first['rows']), 2)
        self.assertEqual(first['pagination']['total_pages'], 2)

        beyond = list_api_request_logs(user=self.user, page=99, page_size=2)
        self.assertEqual(beyond['pagination']['page'], 2)

        clamped = list_api_request_logs(user=self.user, page='x', page_size=0)
        self.assertEqual(clamped['pagination']['page'], 1)
        self.assertEqual(clamped['pagination']['page_size'], 1)

    def test_other_users_are_isolated(self):
        other = _create_user('req_other')
        _request_log(other)

        self.assertEqual(list_api_request_logs(user=self.user)['pagination']['total'], 0)


class TraceSummaryApiTest(TestCase):
    """`GET /api/llm/trace-summary/`"""

    def setUp(self):
        self.user = _create_user('trace_api_user')
        self.factory = APIRequestFactory()

    def _get(self, params=None, authenticated=True):
        request = self.factory.get('/api/llm/trace-summary/', params or {})
        if authenticated:
            force_authenticate(request, user=self.user)
        return ApiLLMTraceSummaryView.as_view()(request)

    def test_requires_authentication(self):
        self.assertEqual(self._get(authenticated=False).status_code, 401)

    def test_returns_grouped_rows(self):
        _log(self.user, trace_id='trace-1', total_tokens=100)
        _log(self.user, trace_id='trace-1', total_tokens=100)
        _log(self.user, trace_id='trace-2', total_tokens=50)

        response = self._get()
        body = _json(response)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(body['success'])
        self.assertEqual(body['summary']['traces'], 2)
        self.assertEqual(body['summary']['calls'], 3)
        self.assertEqual(body['summary']['total_tokens'], 250)

    def test_pagination_params_passed_through(self):
        for index in range(3):
            _log(self.user, trace_id=f'trace-{index}')

        body = _json(self._get({'page': '2', 'page_size': '1'}))

        self.assertEqual(body['pagination'],
                         {'page': 2, 'page_size': 1, 'total': 3, 'total_pages': 3})

    def test_service_error_returns_500(self):
        with patch('apps.llm.views.aggregate_by_trace', side_effect=RuntimeError('boom')):
            response = self._get()
        self.assertEqual(response.status_code, 500)
        self.assertFalse(_json(response)['success'])


class ApiRequestLogsApiTest(TestCase):
    """`GET /api/llm/api-requests/`"""

    def setUp(self):
        self.user = _create_user('req_api_user')
        self.factory = APIRequestFactory()

    def _get(self, params=None, authenticated=True):
        request = self.factory.get('/api/llm/api-requests/', params or {})
        if authenticated:
            force_authenticate(request, user=self.user)
        return ApiLLMApiRequestsView.as_view()(request)

    def test_requires_authentication(self):
        self.assertEqual(self._get(authenticated=False).status_code, 401)

    def test_returns_rows_and_pagination(self):
        project = ProjectList.objects.create(user=self.user, title='P1')
        _request_log(self.user, project=project, path='/api/chapter/summary/generate/',
                     status_code=200, duration_ms=88, is_streaming=True)

        response = self._get()
        body = _json(response)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(body['success'])
        self.assertEqual(body['pagination']['total'], 1)
        row = body['rows'][0]
        self.assertEqual(row['path'], '/api/chapter/summary/generate/')
        self.assertEqual(row['duration_ms'], 88)
        self.assertTrue(row['is_streaming'])
        self.assertIn('duration', body['notes'])

    def test_filters_are_forwarded(self):
        _request_log(self.user, path='/api/chapter/summary/generate/', status_code=200)
        _request_log(self.user, path='/api/llm/failures/', status_code=500)

        body = _json(self._get({'path': 'summary', 'status_code': '200'}))

        self.assertEqual(body['pagination']['total'], 1)
        self.assertEqual(body['rows'][0]['status_code'], 200)

    def test_bad_pagination_params_fall_back(self):
        _request_log(self.user)

        body = _json(self._get({'page': 'x', 'page_size': 'x'}))

        self.assertEqual(body['pagination']['page'], 1)
        self.assertEqual(body['pagination']['page_size'], DEFAULT_PAGE_SIZE)

    def test_service_error_returns_500(self):
        with patch('apps.llm.views.list_api_request_logs', side_effect=RuntimeError('boom')):
            response = self._get()
        self.assertEqual(response.status_code, 500)
        self.assertFalse(_json(response)['success'])


class CleanupRequestLogsTaskTest(TestCase):
    """Celery 任务 `llm.cleanup_request_logs`：按保留天数清理"""

    def setUp(self):
        self.user = _create_user('cleanup_user')

    def _aged_record(self, days):
        record = _request_log(self.user)
        ApiRequestLog.objects.filter(id=record.id).update(
            created_at=timezone.now() - timedelta(days=days))
        return record

    def test_deletes_records_beyond_retention(self):
        from apps.llm.tasks import cleanup_request_logs

        old = self._aged_record(31)
        keep = self._aged_record(3)

        result = cleanup_request_logs(retention_days=30)

        self.assertEqual(result, {'deleted': 1, 'retention_days': 30})
        self.assertFalse(ApiRequestLog.objects.filter(id=old.id).exists())
        self.assertTrue(ApiRequestLog.objects.filter(id=keep.id).exists())

    def test_uses_settings_default_when_not_passed(self):
        from apps.llm.tasks import cleanup_request_logs

        self._aged_record(40)

        result = cleanup_request_logs()

        self.assertGreaterEqual(result['retention_days'], 1)
        self.assertEqual(result['deleted'], 1)

    def test_returns_zero_when_nothing_to_delete(self):
        from apps.llm.tasks import cleanup_request_logs

        self._aged_record(1)

        self.assertEqual(cleanup_request_logs(retention_days=30)['deleted'], 0)
