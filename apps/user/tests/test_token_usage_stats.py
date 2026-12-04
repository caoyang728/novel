"""Token 用量统计接口测试（apps.user.views.ApiTokenUsageStats）

运行命令:
    python manage.py test apps.user.tests.test_token_usage_stats --keepdb
"""
from datetime import timedelta
from decimal import Decimal
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.llm.models import TokenUsageLog
from apps.project.models import ProjectList
from apps.user.views import ApiTokenUsageStats

User = get_user_model()


def _create_user(username='usage_user'):
    return User.objects.create_user(username=username, password='pwd12345')


def _create_project(user, title, is_deleted=False):
    project = ProjectList.objects.create(user=user, title=title)
    if is_deleted:
        project.is_deleted = True
        project.deleted_at = timezone.now()
        project.save(update_fields=['is_deleted', 'deleted_at'])
    return project


def _log(user, project=None, **kwargs):
    defaults = {
        'model_name': 'deepseek-chat',
        'task_type': 'outline',
        'input_tokens': 100,
        'output_tokens': 100,
        'total_tokens': 200,
        'cost': Decimal('0.001'),
        'is_success': True,
    }
    defaults.update(kwargs)
    return TokenUsageLog.objects.create(user=user, project=project, **defaults)


def _call_stats(user, range_key=None):
    """直接调用 ApiTokenUsageStats 视图，返回 (status_code, payload)"""
    url = '/api/token-usage/stats/'
    if range_key:
        url += f'?range={range_key}'
    request = APIRequestFactory().get(url)
    force_authenticate(request, user=user)
    response = ApiTokenUsageStats.as_view()(request)
    return response.status_code, json.loads(response.content)


class TokenUsageStatsTest(TestCase):
    """Token 用量统计接口（含已删除项目标记）"""

    def setUp(self):
        self.user = _create_user()
        self.active = _create_project(self.user, '在写的小说')
        self.deleted = _create_project(self.user, '已删除的小说', is_deleted=True)

    def test_project_stats_marks_deleted_project(self):
        """项目聚合结果带 project_is_deleted，区分正常项目与已删除项目"""
        _log(self.user, self.active, total_tokens=300, input_tokens=150, output_tokens=150)
        _log(self.user, self.deleted, total_tokens=500, input_tokens=200, output_tokens=300)

        status_code, payload = _call_stats(self.user)

        self.assertEqual(status_code, 200)
        self.assertTrue(payload['success'])
        stats = {item['project_title']: item for item in payload['usage']['project_stats']}
        self.assertEqual(set(stats), {'在写的小说', '已删除的小说'})
        self.assertFalse(stats['在写的小说']['project_is_deleted'])
        self.assertTrue(stats['已删除的小说']['project_is_deleted'])
        # 软删除不清理 token 日志：用量数据仍在
        self.assertEqual(stats['已删除的小说']['total_tokens'], 500)
        self.assertEqual(stats['已删除的小说']['count'], 1)

    def test_logs_marks_deleted_project(self):
        """最近日志同样带 project_is_deleted，供前端归类展示"""
        _log(self.user, self.active, task_type='outline')
        _log(self.user, self.deleted, task_type='character_generate')

        _, payload = _call_stats(self.user)

        logs = {item['project']: item for item in payload['usage']['logs']}
        self.assertFalse(logs['在写的小说']['project_is_deleted'])
        self.assertTrue(logs['已删除的小说']['project_is_deleted'])
        self.assertEqual(logs['已删除的小说']['task_type'], 'character_generate')

    def test_log_without_project_is_untagged(self):
        """无项目日志（project 为空）不进项目聚合，最近日志中标记为未删除"""
        _log(self.user, None, total_tokens=100)

        _, payload = _call_stats(self.user)

        self.assertEqual(payload['usage']['project_stats'], [])
        self.assertEqual(len(payload['usage']['logs']), 1)
        self.assertEqual(payload['usage']['logs'][0]['project'], '-')
        self.assertFalse(payload['usage']['logs'][0]['project_is_deleted'])

    def test_failed_logs_excluded(self):
        """失败调用仍入库，但不计入统计与明细"""
        _log(self.user, self.active, is_success=False, total_tokens=999)
        _log(self.user, self.active, total_tokens=200)

        _, payload = _call_stats(self.user)

        self.assertEqual(payload['usage']['all']['total_tokens'], 200)
        self.assertEqual(payload['usage']['all']['count'], 1)
        self.assertEqual(len(payload['usage']['logs']), 1)
        self.assertEqual(payload['usage']['project_stats'][0]['total_tokens'], 200)

    def test_range_buckets(self):
        """按日期分桶：今日 / 本周 / 本月 / 全部"""
        old = _log(self.user, self.active, total_tokens=100)
        TokenUsageLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=40))
        _log(self.user, self.active, total_tokens=200)

        _, payload = _call_stats(self.user)
        usage = payload['usage']

        self.assertEqual(usage['today']['total_tokens'], 200)
        self.assertEqual(usage['week']['total_tokens'], 200)
        self.assertEqual(usage['month']['total_tokens'], 200)
        self.assertEqual(usage['all']['total_tokens'], 300)
        self.assertEqual(usage['all']['count'], 2)

    def test_only_own_logs_counted(self):
        """只统计当前用户的日志"""
        other = _create_user('other_user')
        other_project = _create_project(other, '别人的小说')
        _log(other, other_project, total_tokens=777)
        _log(self.user, self.active, total_tokens=200)

        _, payload = _call_stats(self.user)

        self.assertEqual(payload['usage']['all']['total_tokens'], 200)
        self.assertEqual(len(payload['usage']['project_stats']), 1)
        self.assertEqual(payload['usage']['project_stats'][0]['project_title'], '在写的小说')

    def test_range_scopes_project_stats_and_logs(self):
        """按 range 收窄：项目聚合与明细都只含该范围内的日志

        回归：项目统计此前在前端用「最近 100 条明细」重算，range=all 时严重漏计。
        """
        old = _log(self.user, self.active, total_tokens=100, task_type='outline')
        TokenUsageLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=40))
        _log(self.user, self.active, total_tokens=200, task_type='chapter_content')

        _, payload_today = _call_stats(self.user, range_key='today')
        usage_today = payload_today['usage']
        self.assertEqual(usage_today['logs_total'], 1)
        self.assertEqual(len(usage_today['logs']), 1)
        self.assertEqual(len(usage_today['project_stats']), 1)
        self.assertEqual(usage_today['project_stats'][0]['total_tokens'], 200)

        _, payload_all = _call_stats(self.user, range_key='all')
        usage_all = payload_all['usage']
        self.assertEqual(usage_all['logs_total'], 2)
        self.assertEqual(len(usage_all['logs']), 2)
        self.assertEqual(usage_all['project_stats'][0]['total_tokens'], 300)

    def test_range_scopes_project_stats_across_multiple_projects(self):
        """多个项目时按 range 聚合，不受「最近 100 条明细」截断影响"""
        other = _create_project(self.user, '另一本小说')
        old = _log(self.user, other, total_tokens=900)
        TokenUsageLog.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=40))
        _log(self.user, self.active, total_tokens=200)

        _, payload_today = _call_stats(self.user, range_key='today')
        stats = payload_today['usage']['project_stats']
        self.assertEqual([s['project_title'] for s in stats], ['在写的小说'])

        _, payload_all = _call_stats(self.user, range_key='all')
        stats_all = {s['project_title']: s['total_tokens']
                     for s in payload_all['usage']['project_stats']}
        self.assertEqual(stats_all, {'在写的小说': 200, '另一本小说': 900})

    def test_logs_total_reports_truncation(self):
        """明细最多返回 100 条，logs_total 仍给出范围内真实总数"""
        for _ in range(105):
            _log(self.user, self.active, total_tokens=10)

        _, payload = _call_stats(self.user, range_key='today')

        self.assertEqual(payload['usage']['logs_total'], 105)
        self.assertEqual(len(payload['usage']['logs']), 100)
        self.assertEqual(payload['usage']['project_stats'][0]['count'], 105)

    def test_invalid_range_falls_back_to_all(self):
        """非法 range 值按「全部」处理，不报错"""
        _log(self.user, self.active, total_tokens=200)

        status_code, payload = _call_stats(self.user, range_key='bogus')

        self.assertEqual(status_code, 200)
        self.assertTrue(payload['success'])
        self.assertEqual(payload['usage']['logs_total'], 1)
        self.assertEqual(payload['usage']['all']['total_tokens'], 200)

    def test_stats_error_returns_failure(self):
        """异常时返回 success=False 与错误信息"""
        with patch.object(TokenUsageLog.objects, 'filter', side_effect=RuntimeError('boom')):
            status_code, payload = _call_stats(self.user)

        self.assertEqual(status_code, 200)
        self.assertFalse(payload['success'])
        self.assertIn('boom', payload['error'])
