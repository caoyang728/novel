"""
chapter 管理类接口测试

覆盖章节的集合操作、状态流转、加载/详情、批量校验修复与读者审阅：
- `ApiChapterCreateView`：新建（插入并顺移后续章节）
- `ApiChapterDetailView`：PATCH 更新 / DELETE 物理删除 / GET 详情
- `ApiChapterStatusView`：publish / archive / lock / unlock / soft_delete / restore
- `ApiChapterListView`：按卷加载章节列表
- `ApiChapterReorderView`：章节号重排
- `ApiChapterBatchVerifyView` / `ApiChapterBatchFixView`：批量校验与批量修复
- `ApiChapterReaderReviewView`：读者审阅

运行命令:
    docker compose exec django python manage.py test apps.chapter.tests.test_views_manage --keepdb
    docker compose exec django python manage.py test apps.chapter.tests.test_views_manage.ChapterCreateViewTest --keepdb
"""
import json
from unittest.mock import patch

from apps.chapter.models import ChapterList
from apps.chapter.views import (
    ApiChapterCreateView, ApiChapterStatusView, ApiChapterListView,
    ApiChapterDetailView, ApiChapterReorderView,
    ApiChapterBatchVerifyView, ApiChapterBatchFixView, ApiChapterReaderReviewView,
)
from agent.llm_client import LLMResponse
from utils.constants import (
    MAX_CONTENT_LENGTH, MAX_TITLE_LENGTH, MAX_SUMMARY_LENGTH,
)

from apps.chapter.tests.base import _FakeLLMClient, _read_sse, _ChapterViewTestCase


# ========================================================================
# 保存
# ========================================================================

class ChapterCreateViewTest(_ChapterViewTestCase):
    """ApiChapterCreateView — POST /chapters/ 新建分支"""

    def test_missing_volume_id(self):
        resp = self._post(ApiChapterCreateView, {'title': '新章', 'chapter_number': 2})
        self.assertEqual(resp.status_code, 400)

    def test_empty_title(self):
        resp = self._post(ApiChapterCreateView, {
            'volume_id': self.volume.pk, 'title': '   ', 'chapter_number': 2,
        })
        self.assertEqual(resp.status_code, 400)

    def test_missing_chapter_number(self):
        resp = self._post(ApiChapterCreateView, {
            'volume_id': self.volume.pk, 'title': '新章',
        })
        self.assertEqual(resp.status_code, 400)

    def test_shifts_later_chapters(self):
        ch2 = self._new_chapter(chapter_number=2, title='第2章')
        ch3 = self._new_chapter(chapter_number=3, title='第3章')

        resp = self._post(ApiChapterCreateView, {
            'volume_id': self.volume.pk, 'chapter_number': 2,
            'title': '插入章', 'content': '插入正文',
        })
        data = json.loads(resp.content)

        self.assertTrue(data['success'])
        self.assertEqual(data['chapter']['chapter_number'], 2)
        self.assertEqual(data['chapter']['content'], '插入正文')
        self.assertEqual(ChapterList.objects.get(pk=self.chapter.pk).chapter_number, 1)
        self.assertEqual(ChapterList.objects.get(pk=ch2.pk).chapter_number, 3)
        self.assertEqual(ChapterList.objects.get(pk=ch3.pk).chapter_number, 4)


class ChapterUpdateViewTest(_ChapterViewTestCase):
    """ApiChapterDetailView.patch — PATCH /chapters/<cid>/ 更新分支"""

    def test_not_found(self):
        resp = self._patch(ApiChapterDetailView, {'title': '标题'}, chapter_id=999999)
        self.assertEqual(resp.status_code, 404)

    def test_published_rejected(self):
        self.chapter.status = ChapterList.STATUS_PUBLISHED
        self.chapter.save()
        resp = self._patch(ApiChapterDetailView, {'content': '改动'}, chapter_id=self.chapter.pk)
        self.assertFalse(json.loads(resp.content)['success'])

    def test_locked_rejected(self):
        self.chapter.state = ChapterList.STATE_LOCKED
        self.chapter.save()
        resp = self._patch(ApiChapterDetailView, {'content': '改动'}, chapter_id=self.chapter.pk)
        self.assertFalse(json.loads(resp.content)['success'])

    def test_deleted_rejected(self):
        self.chapter.is_deleted = True
        self.chapter.save()
        resp = self._patch(ApiChapterDetailView, {'content': '改动'}, chapter_id=self.chapter.pk)
        self.assertFalse(json.loads(resp.content)['success'])

    def test_empty_title(self):
        resp = self._patch(ApiChapterDetailView, {'title': '  '}, chapter_id=self.chapter.pk)
        self.assertEqual(resp.status_code, 400)

    def test_title_too_long(self):
        resp = self._patch(
            ApiChapterDetailView, {'title': '标' * (MAX_TITLE_LENGTH + 1)},
            chapter_id=self.chapter.pk,
        )
        self.assertEqual(resp.status_code, 400)

    def test_summary_too_long(self):
        resp = self._patch(
            ApiChapterDetailView, {'summary': '概' * (MAX_SUMMARY_LENGTH + 1)},
            chapter_id=self.chapter.pk,
        )
        self.assertEqual(resp.status_code, 400)

    def test_content_too_long(self):
        resp = self._patch(
            ApiChapterDetailView, {'content': '文' * (MAX_CONTENT_LENGTH + 1)},
            chapter_id=self.chapter.pk,
        )
        self.assertEqual(resp.status_code, 400)

    def test_empty_content_falls_back_to_summary_status(self):
        self.chapter.content = ''
        self.chapter.status = ChapterList.STATUS_DRAFT
        self.chapter.save()

        resp = self._patch(ApiChapterDetailView, {'content': ''}, chapter_id=self.chapter.pk)
        data = json.loads(resp.content)

        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, ChapterList.STATUS_SUMMARY)

    def test_success(self):
        resp = self._patch(ApiChapterDetailView, {
            'title': '改名', 'summary': '新概述', 'content': '新正文',
        }, chapter_id=self.chapter.pk)
        data = json.loads(resp.content)

        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.title, '改名')
        self.assertEqual(self.chapter.summary, '新概述')
        self.assertEqual(self.chapter.content, '新正文')
        self.assertEqual(self.chapter.word_count, len('新正文'))


# ========================================================================
# 状态操作
# ========================================================================

class ChapterStatusViewTest(_ChapterViewTestCase):
    """ApiChapterStatusView 六个动作全分支"""

    def _act(self, action):
        return json.loads(self._post(
            ApiChapterStatusView, {'action': action}, chapter_id=self.chapter.pk,
        ).content)

    def test_missing_action(self):
        resp = self._post(ApiChapterStatusView, {}, chapter_id=self.chapter.pk)
        self.assertEqual(resp.status_code, 400)

    def test_missing_chapter_id(self):
        resp = self._post(ApiChapterStatusView, {'action': 'archive'})
        self.assertEqual(resp.status_code, 400)

    def test_invalid_action(self):
        resp = self._post(
            ApiChapterStatusView, {'action': 'unknown'}, chapter_id=self.chapter.pk,
        )
        self.assertEqual(resp.status_code, 400)

    def test_publish_without_content(self):
        self.chapter.content = ''
        self.chapter.state = ChapterList.STATE_LOCKED
        self.chapter.save()
        self.assertFalse(self._act('publish')['success'])

    def test_publish_not_locked(self):
        self.assertTrue(self.chapter.content)
        self.assertFalse(self._act('publish')['success'])

    def test_publish_success(self):
        self.chapter.state = ChapterList.STATE_LOCKED
        self.chapter.save()
        data = self._act('publish')
        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, ChapterList.STATUS_PUBLISHED)
        self.assertIsNotNone(self.chapter.published_at)

    def test_archive_success(self):
        data = self._act('archive')
        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, ChapterList.STATUS_ARCHIVED)

    def test_lock_deleted_rejected(self):
        self.chapter.is_deleted = True
        self.chapter.save()
        self.assertFalse(self._act('lock')['success'])

    def test_lock_already_locked(self):
        self.chapter.state = ChapterList.STATE_LOCKED
        self.chapter.save()
        self.assertFalse(self._act('lock')['success'])

    def test_lock_success(self):
        data = self._act('lock')
        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.state, ChapterList.STATE_LOCKED)

    def test_unlock_not_locked(self):
        self.assertFalse(self._act('unlock')['success'])

    def test_unlock_success(self):
        self.chapter.state = ChapterList.STATE_LOCKED
        self.chapter.save()
        data = self._act('unlock')
        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.state, ChapterList.STATE_NORMAL)

    def test_soft_delete_locked_rejected(self):
        self.chapter.state = ChapterList.STATE_LOCKED
        self.chapter.save()
        self.assertFalse(self._act('soft_delete')['success'])

    def test_soft_delete_already_deleted(self):
        self.chapter.is_deleted = True
        self.chapter.save()
        self.assertFalse(self._act('soft_delete')['success'])

    def test_soft_delete_success(self):
        data = self._act('soft_delete')
        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertTrue(self.chapter.is_deleted)
        self.assertEqual(self.chapter.state, ChapterList.STATE_NORMAL)

    def test_restore_not_deleted(self):
        self.assertFalse(self._act('restore')['success'])

    def test_restore_success(self):
        self.chapter.is_deleted = True
        self.chapter.save()
        data = self._act('restore')
        self.assertTrue(data['success'])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.state, ChapterList.STATE_NORMAL)


# ========================================================================
# 加载 / 详情 / 硬删除 / 重排
# ========================================================================

class ChapterLoadDetailViewTest(_ChapterViewTestCase):
    """ApiChapterListView（GET /chapters/?volume_id=）/ ApiChapterDetailView"""

    def test_load_returns_chapters(self):
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2')
        resp = self._get(ApiChapterListView, query={'volume_id': self.volume.pk})
        data = json.loads(resp.content)

        self.assertTrue(data['success'])
        self.assertEqual(len(data['chapters']), 2)
        self.assertEqual(data['chapters'][0]['chapter_number'], 1)

    def test_load_exposes_has_summary_flag(self):
        """列表项以 `has_summary` 透出摘要有无，但不下发摘要正文

        消费方（卷大纲清空弹窗）只需统计「已生成摘要几章」，
        故列表只给布尔标记，避免传输摘要文本。
        """
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2')
        self._new_chapter(chapter_number=3, title='第3章', summary='')

        resp = self._get(ApiChapterListView, query={'volume_id': self.volume.pk})
        rows = {c['chapter_number']: c for c in json.loads(resp.content)['chapters']}

        self.assertTrue(rows[1]['has_summary'])
        self.assertTrue(rows[2]['has_summary'])
        self.assertFalse(rows[3]['has_summary'])
        self.assertNotIn('summary', rows[1])

    def test_load_missing_volume_id(self):
        resp = self._get(ApiChapterListView)
        self.assertEqual(resp.status_code, 400)

    def test_load_volume_not_found(self):
        resp = self._get(ApiChapterListView, query={'volume_id': 999999})
        self.assertEqual(resp.status_code, 404)

    def test_detail_success(self):
        resp = self._get(ApiChapterDetailView, chapter_id=self.chapter.pk)
        data = json.loads(resp.content)

        self.assertTrue(data['success'])
        self.assertEqual(data['chapter']['content'], '原始正文内容')

    def test_detail_not_found(self):
        resp = self._get(ApiChapterDetailView, chapter_id=999999)
        self.assertEqual(resp.status_code, 404)


class ChapterHardDeleteViewTest(_ChapterViewTestCase):
    """ApiChapterDetailView.delete — DELETE /chapters/<cid>/ 确认标题校验"""

    def _soft_deleted_chapter(self):
        self.chapter.is_deleted = True
        self.chapter.save()
        return self.chapter

    def test_missing_chapter_id(self):
        resp = self._delete(ApiChapterDetailView, {'confirm_title': 'x'})
        self.assertEqual(resp.status_code, 400)

    def test_missing_confirm_title(self):
        chapter = self._soft_deleted_chapter()
        resp = self._delete(ApiChapterDetailView, {}, chapter_id=chapter.pk)
        self.assertEqual(resp.status_code, 400)

    def test_confirm_title_mismatch(self):
        chapter = self._soft_deleted_chapter()
        resp = self._delete(
            ApiChapterDetailView, {'confirm_title': '错误标题'}, chapter_id=chapter.pk,
        )
        self.assertEqual(resp.status_code, 400)

    def test_success(self):
        chapter = self._soft_deleted_chapter()
        resp = self._delete(
            ApiChapterDetailView, {'confirm_title': chapter.title}, chapter_id=chapter.pk,
        )
        data = json.loads(resp.content)

        self.assertTrue(data['success'])
        self.assertFalse(ChapterList.objects.filter(pk=chapter.pk).exists())


class ChapterReorderViewTest(_ChapterViewTestCase):
    """ApiChapterReorderView 重排（含负数中间态避免唯一约束冲突）"""

    def test_missing_volume_id(self):
        resp = self._post(ApiChapterReorderView, {})
        self.assertEqual(resp.status_code, 400)

    def test_success(self):
        self._new_chapter(chapter_number=3, title='第3章')
        self._new_chapter(chapter_number=5, title='第5章')
        self._new_chapter(chapter_number=7, title='第7章')

        resp = self._post(ApiChapterReorderView, {'volume_id': self.volume.pk})
        data = json.loads(resp.content)

        self.assertTrue(data['success'])
        numbers = list(
            ChapterList.objects.filter(volume=self.volume)
            .order_by('chapter_number').values_list('chapter_number', flat=True)
        )
        self.assertEqual(numbers, [1, 2, 3, 4])


# ========================================================================
# 批量校验 / 批量修复
# ========================================================================

class ChapterBatchVerifyViewTest(_ChapterViewTestCase):
    """ApiChapterBatchVerifyView — check_result 扁平结构"""

    @patch('apps.chapter.views.get_llm_client')
    def test_batch_check_flat_result(self, mock_get):
        check_data = {
            'issues': [{'chapter_number': 1, 'type': 'logic'}],
            'cross_chapter_issues': [],
            'overall_assessment': '整体尚可',
        }
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=check_data, raw_content='{}'),
        )

        events = _read_sse(self._post(ApiChapterBatchVerifyView, {
            'volume_id': self.volume.pk, 'start_chapter': 1, 'end_chapter': 1,
        }))

        self.assertEqual([e['type'] for e in events], ['check_result', 'complete'])
        self.assertEqual(events[0]['issues'], check_data['issues'])
        self.assertEqual(events[0]['overall_assessment'], '整体尚可')
        self.assertEqual(events[0]['main_range'], [1, 1])

    @patch('apps.chapter.views.get_llm_client')
    def test_batch_check_parse_failure_returns_error(self, mock_get):
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=None, raw_content='bad'),
        )

        events = _read_sse(self._post(ApiChapterBatchVerifyView, {
            'volume_id': self.volume.pk, 'start_chapter': 1, 'end_chapter': 1,
        }))

        self.assertEqual(events[-1]['type'], 'error')

    def test_batch_check_invalid_range_returns_400(self):
        response = self._post(ApiChapterBatchVerifyView, {
            'volume_id': self.volume.pk, 'start_chapter': 3, 'end_chapter': 1,
        })
        self.assertEqual(response.status_code, 400)


class ChapterBatchVerifyValidationTest(_ChapterViewTestCase):
    """ApiChapterBatchVerifyView 参数校验分支"""

    def test_missing_volume_id(self):
        resp = self._post(ApiChapterBatchVerifyView, {'start_chapter': 1, 'end_chapter': 2})
        self.assertEqual(resp.status_code, 400)

    def test_missing_range(self):
        resp = self._post(ApiChapterBatchVerifyView, {'volume_id': self.volume.pk})
        self.assertEqual(resp.status_code, 400)

    def test_invalid_range_format(self):
        resp = self._post(ApiChapterBatchVerifyView, {
            'volume_id': self.volume.pk, 'start_chapter': 'abc', 'end_chapter': 2,
        })
        self.assertEqual(resp.status_code, 400)

    def test_volume_not_found(self):
        resp = self._post(ApiChapterBatchVerifyView, {
            'volume_id': 999999, 'start_chapter': 1, 'end_chapter': 2,
        })
        self.assertEqual(resp.status_code, 404)

    def test_volume_without_chapters(self):
        empty_volume = self._new_volume()
        resp = self._post(ApiChapterBatchVerifyView, {
            'volume_id': empty_volume.pk, 'start_chapter': 1, 'end_chapter': 2,
        })
        self.assertEqual(resp.status_code, 400)

    @patch('apps.chapter.views.get_llm_client')
    def test_batch_check_exception_emits_error(self, mock_get):
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))
        events = _read_sse(self._post(ApiChapterBatchVerifyView, {
            'volume_id': self.volume.pk, 'start_chapter': 1, 'end_chapter': 1,
        }))
        self.assertEqual(events[-1]['type'], 'error')


class ChapterBatchFixViewTest(_ChapterViewTestCase):
    """ApiChapterBatchFixView — fix_complete 扁平结构、跨章问题与异常分支"""

    @patch('apps.chapter.views.get_llm_client')
    def test_batch_fix_flat_result(self, mock_get):
        fixed = [{'chapter_number': 1, 'title': '新标题', 'content': '新内容'}]
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=fixed, raw_content='[]'),
        )

        events = _read_sse(self._post(ApiChapterBatchFixView, {
            'volume_id': self.volume.pk,
            'issues': [{'chapter_number': 1, 'type': 'logic', 'description': '描述'}],
        }))

        self.assertEqual([e['type'] for e in events], ['fix_complete', 'complete'])
        self.assertEqual(events[0]['fixed_count'], 1)
        self.assertEqual(events[0]['compare_data'][0]['modified_content'], '新内容')
        self.assertEqual(events[0]['compare_data'][0]['chapter_id'], self.chapter.pk)

    def test_batch_fix_missing_issues_returns_400(self):
        response = self._post(ApiChapterBatchFixView, {'volume_id': self.volume.pk, 'issues': []})
        self.assertEqual(response.status_code, 400)

    def test_missing_volume_id(self):
        resp = self._post(ApiChapterBatchFixView, {'issues': [{'chapter_number': 1}]})
        self.assertEqual(resp.status_code, 400)

    def test_missing_issues(self):
        resp = self._post(ApiChapterBatchFixView, {'volume_id': self.volume.pk})
        self.assertEqual(resp.status_code, 400)

    def test_volume_not_found(self):
        resp = self._post(ApiChapterBatchFixView, {
            'volume_id': 999999, 'issues': [{'chapter_number': 1}],
        })
        self.assertEqual(resp.status_code, 404)

    def test_issues_without_chapter_numbers(self):
        resp = self._post(ApiChapterBatchFixView, {
            'volume_id': self.volume.pk, 'issues': [{'type': 'logic'}],
        })
        self.assertEqual(resp.status_code, 400)

    @patch('apps.chapter.views.get_llm_client')
    def test_parse_failure_emits_error(self, mock_get):
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=None, raw_content='bad'),
        )
        events = _read_sse(self._post(ApiChapterBatchFixView, {
            'volume_id': self.volume.pk, 'issues': [{'chapter_number': 1}],
        }))
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.chapter.views.get_llm_client')
    def test_stream_exception_emits_error(self, mock_get):
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))
        events = _read_sse(self._post(ApiChapterBatchFixView, {
            'volume_id': self.volume.pk, 'issues': [{'chapter_number': 1}],
        }))
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.chapter.views.get_llm_client')
    def test_dict_result_with_cross_chapter_issues(self, mock_get):
        """跨章问题 + 建议/用户意见文本 + 缺号条目跳过"""
        self._new_chapter(
            chapter_number=2, title='第2章', content='正文2',
            status=ChapterList.STATUS_DRAFT,
        )
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data={'chapters': [
                {'chapter_number': 1, 'content': '修复1'},
                {'chapter_number': 2, 'content': '修复2'},
                {'title': '缺少章节号'},
            ]}, raw_content='{}'),
        )

        events = _read_sse(self._post(ApiChapterBatchFixView, {
            'volume_id': self.volume.pk,
            'issues': [
                {'chapter_number': 1, 'type': 'logic', 'description': '描述',
                 'suggestion': '建议', 'user_comment': '用户意见'},
                {'chapters': [2], 'type': 'cross', 'description': '跨章问题'},
            ],
        }))

        fix_event = [e for e in events if e['type'] == 'fix_complete'][0]
        self.assertEqual(fix_event['fixed_count'], 2)
        self.assertEqual(len(fix_event['compare_data']), 2)

    @patch('apps.chapter.views.get_llm_client')
    def test_list_result_supported(self, mock_get):
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=[
                {'chapter_number': 1, 'content': '修复'},
            ], raw_content='[]'),
        )
        events = _read_sse(self._post(ApiChapterBatchFixView, {
            'volume_id': self.volume.pk, 'issues': [{'chapter_number': 1}],
        }))
        fix_event = [e for e in events if e['type'] == 'fix_complete'][0]
        self.assertEqual(fix_event['fixed_count'], 1)


# ========================================================================
# 读者审阅
# ========================================================================

class ChapterReaderReviewViewTest(_ChapterViewTestCase):
    """ApiChapterReaderReviewView — status / review 事件循环"""

    def _add_second_chapter(self):
        return ChapterList.objects.create(
            volume=self.volume,
            chapter_number=2,
            title='第2章',
            content='第二章内容',
            status=ChapterList.STATUS_DRAFT,
        )

    @patch('apps.chapter.views.get_llm_client')
    def test_reader_review_emits_events(self, mock_get):
        self._add_second_chapter()
        review_data = {'batch_overall_score': 80, 'chapter_reviews': []}
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=review_data, raw_content='{}'),
        )

        events = _read_sse(self._post(ApiChapterReaderReviewView, {'volume_id': self.volume.pk}))
        types = [e['type'] for e in events]

        self.assertIn('status', types)
        self.assertIn('review', types)
        self.assertEqual(types[-1], 'complete')
        self.assertEqual(events[-1]['total_batches'], 1)
        review_evt = next(e for e in events if e['type'] == 'review')
        self.assertEqual(review_evt['batch'], 1)
        self.assertEqual(review_evt['review']['batch_overall_score'], 80)
        self.assertEqual(review_evt['review']['chapter_range'], [1, 2])

    @patch('apps.chapter.views.get_llm_client')
    def test_reader_review_parse_failure(self, mock_get):
        self._add_second_chapter()
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=None, raw_content='bad'),
        )

        events = _read_sse(self._post(ApiChapterReaderReviewView, {'volume_id': self.volume.pk}))
        review_evt = next(e for e in events if e['type'] == 'review')

        self.assertIn('error', review_evt)

    @patch('apps.chapter.views.get_llm_client')
    def test_reader_review_llm_exception(self, mock_get):
        self._add_second_chapter()
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))

        events = _read_sse(self._post(ApiChapterReaderReviewView, {'volume_id': self.volume.pk}))
        review_evt = next(e for e in events if e['type'] == 'review')

        self.assertIn('error', review_evt)

    @patch('apps.chapter.views.get_llm_client')
    def test_reader_review_insufficient_chapters_returns_400(self, mock_get):
        mock_get.return_value = _FakeLLMClient()
        response = self._post(ApiChapterReaderReviewView, {'volume_id': self.volume.pk})
        self.assertEqual(response.status_code, 400)


class ChapterReaderReviewValidationTest(_ChapterViewTestCase):
    """ApiChapterReaderReviewView 参数校验分支"""

    def test_missing_volume_id(self):
        resp = self._post(ApiChapterReaderReviewView, {})
        self.assertEqual(resp.status_code, 400)

    def test_volume_not_found(self):
        resp = self._post(ApiChapterReaderReviewView, {'volume_id': 999999})
        self.assertEqual(resp.status_code, 404)
