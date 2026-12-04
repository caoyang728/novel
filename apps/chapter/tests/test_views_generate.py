"""
chapter 生成类接口测试

覆盖内容生产相关视图：
- `ApiChapterSummaryGenerateView`：概述生成（提交 Celery 异步任务，返回 task_id）
- `ApiChapterMultiContentGenerateView`：生成多章正文（集合级异步任务）
- `ApiChapterContentGenerateView`：单章纯文本流式生成并保存
- `ApiChapterVerifyView` / `ApiChapterVerifyFixView`：章节校验与按问题修复
- `ApiChapterSplitView`：章节拆分（字数 / 剧情模式）
- `ApiChapterChatView`：章节对话改写
- `ChapterSummaryTaskService` / `ChapterContentTaskService`：异步任务体（幕 / 章循环）

运行命令:
    docker compose exec django python manage.py test apps.chapter.tests.test_views_generate --keepdb
    docker compose exec django python manage.py test apps.chapter.tests.test_views_generate.ChapterSummaryTaskRunTest --keepdb
"""
import json
from contextlib import ExitStack
from unittest.mock import patch, MagicMock

from apps.chapter.models import ChapterList
from apps.chapter.views import (
    BaseChapterAPIView, ApiChapterSummaryGenerateView,
    ApiChapterMultiContentGenerateView, ApiChapterContentGenerateView,
    ApiChapterVerifyView, ApiChapterVerifyFixView,
    ApiChapterSplitView, ApiChapterChatView,
)
from apps.chapter.services import (
    ChapterContextService, ChapterGenerationService, ChapterStateService,
    ChapterSummaryTaskService, ChapterContentTaskService,
    ChapterPromptService,
    _ACT_HEADING_RE, _extract_act_title, _normalize_chapter_number,
)
from apps.generation.models import GenerationTask
from apps.generation.services import GenerationTaskService
from agent.llm_client import LLMResponse, ResponseFormat
from agent.trace import get_trace_id, set_trace_id
from utils.constants import (
    MAX_CONTENT_LENGTH, MAX_CHAT_MESSAGE_LENGTH, MAX_CHAT_HISTORY_LENGTH,
    MAX_CHAPTERS_PER_VOLUME, MAX_CHAPTERS_PER_CONTENT_TASK,
    CHAPTER_TAIL_CONTEXT_LENGTH,
)

from apps.chapter.tests.base import (
    _FakeLLMClient, _read_sse, _ChapterViewTestCase,
    chapter_context_patches, chapter_quality_patches,
)


# ========================================================================
# 概述生成（提交异步任务）
# ========================================================================

class ChapterSummaryGenerateSubmitTest(_ChapterViewTestCase):
    """ApiChapterSummaryGenerateView — 建任务 + 提交 Celery + 返回 task_id

    任务体本身由 `ChapterSummaryTaskRunTest` 覆盖；此处只验证视图层：
    参数校验、两层只读门禁、概述缺口预检、以及任务落库与提交。
    """

    def setUp(self):
        super().setUp()
        # 提交时把 enqueue 打桩：避免真的把任务投进 Redis 队列被 Worker 捡走
        patcher = patch.object(GenerationTaskService, 'enqueue')
        self.enqueue = patcher.start()
        self.addCleanup(patcher.stop)

    def _submit(self, data=None):
        return self._post(
            ApiChapterSummaryGenerateView,
            {'volume_id': self.volume.pk} if data is None else data,
        )

    def test_missing_volume_id_returns_400(self):
        response = self._post(ApiChapterSummaryGenerateView, {})
        self.assertEqual(response.status_code, 400)

    def test_submit_creates_running_task_and_enqueues(self):
        self.chapter.delete()
        self.volume.chapter_count = 2
        self.volume.save()

        response = self._submit()
        data = json.loads(response.content)

        self.assertTrue(data['success'])
        self.assertEqual(data['status'], GenerationTask.STATUS_RUNNING)
        task = GenerationTask.objects.get(pk=data['task_id'])
        self.assertEqual(task.task_kind, GenerationTask.KIND_CHAPTER_SUMMARY)
        self.assertEqual(task.volume, self.volume)
        self.assertEqual(task.project, self.project)
        self.assertEqual(task.user, self.user)
        self.assertEqual(task.scope['volume_id'], self.volume.pk)
        self.assertEqual(task.scope['outline_version_id'], self.outline.pk)
        self.assertEqual(self.enqueue.call_count, 1)

    def test_submit_uses_explicit_outline_version(self):
        """P3 取词口径：下游显式选定的大纲版本优先于卷关联大纲"""
        self.chapter.delete()
        self.volume.chapter_count = 1
        self.volume.save()

        data = json.loads(self._submit({
            'volume_id': self.volume.pk, 'outline_version_id': self.outline.pk,
        }).content)

        task = GenerationTask.objects.get(pk=data['task_id'])
        self.assertEqual(task.scope['outline_version_id'], self.outline.pk)

    def test_unlocked_volume_rejected(self):
        """D2 门禁：未锁定的卷不可生成章节概述（只有锁定卷才能生成）"""
        self.volume.is_locked = False
        self.volume.save(update_fields=['is_locked'])
        response = self._submit()
        self.assertEqual(response.status_code, 400)
        self.assertIn('锁定', json.loads(response.content)['message'])
        self.assertFalse(GenerationTask.objects.exists())

    def test_previous_volume_unfinished_rejected(self):
        """D3 卷级门禁：同版本下卷 1 概述未完成时不允许启动卷 2 的概述生成"""
        volume2 = self._new_volume(version=1, chapter_count=2, is_locked=True)
        resp = self._post(ApiChapterSummaryGenerateView, {'volume_id': volume2.pk})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('尚未完整', json.loads(resp.content)['message'])

    def test_all_chapters_with_content_returns_400(self):
        self.volume.chapter_count = 2
        self.volume.save()
        self.chapter.content = '正文1'
        self.chapter.status = ChapterList.STATUS_DRAFT
        self.chapter.save()
        self._new_chapter(
            chapter_number=2, title='第2章', content='正文2',
            status=ChapterList.STATUS_DRAFT,
        )

        resp = self._submit()
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(GenerationTask.objects.exists())

    def test_complete_outline_returns_400(self):
        """概述已完整（skip_outline）→ 直接报错，不建任务"""
        self.volume.chapter_count = 1
        self.volume.save()
        self._reset_to_summary(self.chapter)

        resp = self._submit()
        self.assertEqual(resp.status_code, 400)
        self.assertIn('无需生成概述', json.loads(resp.content)['message'])

    def test_duplicate_submit_returns_400(self):
        """C10 锁：同卷同类型已有 running 任务时再次提交被拒"""
        self.chapter.delete()
        self.volume.chapter_count = 2
        self.volume.save()
        GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )

        resp = self._submit()
        self.assertEqual(resp.status_code, 400)
        self.assertIn('已有任务在运行中', json.loads(resp.content)['message'])

    def test_running_task_makes_volume_read_only(self):
        """C4：任务运行期间该卷章节写接口被拦截"""
        from apps.chapter.views import ApiChapterDetailView
        GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        resp = self._patch(
            ApiChapterDetailView, {'title': '改名'}, chapter_id=self.chapter.pk,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('生成中', json.loads(resp.content)['message'])


# ========================================================================
# 生成多章正文（集合级异步任务）
# ========================================================================

class ChapterMultiContentGenerateTest(_ChapterViewTestCase):
    """ApiChapterMultiContentGenerateView — 卷 + 起止章节号 → 异步任务"""

    def setUp(self):
        super().setUp()
        patcher = patch.object(GenerationTaskService, 'enqueue')
        self.enqueue = patcher.start()
        self.addCleanup(patcher.stop)

    def _submit(self, data=None):
        return self._post(ApiChapterMultiContentGenerateView, data or {
            'volume_id': self.volume.pk, 'start_chapter': 1, 'end_chapter': 1,
        })

    def _summary_chapter(self, number):
        """造「只有概述、无正文」的章节（可生成正文）"""
        return self._new_chapter(
            chapter_number=number, title=f'第{number}章', summary=f'概述{number}', content='',
        )

    def test_missing_params_returns_400(self):
        resp = self._post(ApiChapterMultiContentGenerateView, {'volume_id': self.volume.pk})
        self.assertEqual(resp.status_code, 400)

    def test_start_greater_than_end_returns_400(self):
        resp = self._submit({
            'volume_id': self.volume.pk, 'start_chapter': 3, 'end_chapter': 1,
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn('起始章节不能大于结束章节', json.loads(resp.content)['message'])

    def test_span_over_limit_returns_400(self):
        span = MAX_CHAPTERS_PER_CONTENT_TASK + 1
        resp = self._submit({
            'volume_id': self.volume.pk, 'start_chapter': 1, 'end_chapter': span,
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn('单次最多生成', json.loads(resp.content)['message'])

    def test_range_beyond_existing_chapters_rejected(self):
        """区间远超已有章节 → 卡在章级门禁（前章不存在），不建任务"""
        resp = self._submit({
            'volume_id': self.volume.pk, 'start_chapter': 50, 'end_chapter': 55,
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn('不存在', json.loads(resp.content)['message'])

    def test_unlocked_volume_rejected(self):
        """D2 门禁：未锁定的卷不可生成章节正文（只有锁定卷才能生成）"""
        self.volume.is_locked = False
        self.volume.save(update_fields=['is_locked'])
        resp = self._submit()
        self.assertEqual(resp.status_code, 400)
        self.assertIn('锁定', json.loads(resp.content)['message'])

    def test_previous_chapter_ready_gate(self):
        """D3 章级门禁：第 2 章开始生成前，第 1 章必须有正文"""
        self._reset_to_summary(self.chapter)          # 第1章 只有概述
        self._summary_chapter(2)
        resp = self._submit({
            'volume_id': self.volume.pk, 'start_chapter': 2, 'end_chapter': 2,
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn('尚未生成正文', json.loads(resp.content)['message'])

    def test_submit_creates_task_and_enqueues(self):
        self._reset_to_summary(self.chapter)
        self._summary_chapter(2)

        data = json.loads(self._submit({
            'volume_id': self.volume.pk, 'start_chapter': 1, 'end_chapter': 2,
        }).content)

        self.assertTrue(data['success'])
        task = GenerationTask.objects.get(pk=data['task_id'])
        self.assertEqual(task.task_kind, GenerationTask.KIND_CHAPTER_CONTENT)
        self.assertEqual(task.scope['start_chapter'], 1)
        self.assertEqual(task.scope['end_chapter'], 2)
        self.assertEqual(task.scope['outline_version_id'], self.outline.pk)
        self.assertEqual(self.enqueue.call_count, 1)

    def test_deleted_chapter_excluded_from_range(self):
        """P9：软删章节不参与「范围内是否有可生成章节」的判断"""
        self._reset_to_summary(self.chapter)
        self.chapter.is_deleted = True
        self.chapter.save()

        resp = self._submit()
        self.assertEqual(resp.status_code, 400)
        self.assertIn('没有可生成的章节', json.loads(resp.content)['message'])


# ========================================================================
# 异步任务体：概述生成（按幕循环）
# ========================================================================

def _paged_client(pages):
    """按调用顺序返回不同结果的假客户端（每幕一页）

    `_FakeLLMClient.stream_structured` 每次调用都吐同一批 items，无法表达
    「第一幕返回第1-2章、第二幕返回第3-4章」，故此处按调用序号取页。
    """
    client = _FakeLLMClient()

    def _stream_structured(messages, **kwargs):
        client.calls.append({'method': 'stream_structured', 'messages': messages})
        page = pages.pop(0) if pages else []
        for item in page:
            yield item

    client.stream_structured = _stream_structured
    return client


def _prompt_text(call):
    """取一次 `stream_structured` 调用里 user 消息的文本（断言提示词变量用）"""
    return call['messages'][1].content


class ChapterSummaryTaskRunTest(_ChapterViewTestCase):
    """ChapterSummaryTaskService.run — 按幕循环 / 断点续跑 / 终态写入"""

    def setUp(self):
        super().setUp()
        # 卷大纲带两个段落组（幕）；清空既有章节以便全量生成
        self.volume.content = '## 第1-2章：开篇\n## 第3-4章：转折\n'
        self.volume.chapter_count = 4
        self.volume.save()
        self.chapter.delete()

    def _task(self):
        return GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )

    def _run(self, task, pages):
        client = _paged_client(list(pages))
        with ExitStack() as stack:
            for p in chapter_context_patches():
                stack.enter_context(p)
            mock_get = stack.enter_context(patch('apps.chapter.services.get_llm_client'))
            mock_get.return_value = client
            ChapterSummaryTaskService.run(task.pk)
        return client

    @staticmethod
    def _page(*numbers):
        """构造一页 LLM 返回（含指定章节号的概述）"""
        return [LLMResponse(type='json', data=[
            {'chapter_number': n, 'title': f'第{n}章', 'summary': f'概述{n}'}
            for n in numbers
        ], raw_content='[]')]

    def test_run_binds_trace_id_to_context_and_client(self):
        """任务体从任务记录恢复 trace：contextvar + 显式传给 `get_llm_client`"""
        set_trace_id('')
        task = GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
            trace_id='trace-summary-run',
        )
        client = _paged_client([self._page(1, 2), self._page(3, 4)])
        with ExitStack() as stack:
            for p in chapter_context_patches():
                stack.enter_context(p)
            mock_get = stack.enter_context(patch('apps.chapter.services.get_llm_client'))
            mock_get.return_value = client
            ChapterSummaryTaskService.run(task.pk)

        self.assertEqual(mock_get.call_args.kwargs['trace_id'], 'trace-summary-run')
        self.assertEqual(get_trace_id(), 'trace-summary-run')
        set_trace_id('')

    def test_run_generates_each_act_and_completes(self):
        task = self._task()
        client = self._run(task, [self._page(1, 2), self._page(3, 4)])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], 4)
        self.assertEqual(task.result['missing_chapters'], [])
        self.assertEqual(task.progress['done_acts'], 2)
        self.assertEqual(task.progress['total_acts'], 2)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(
            list(
                ChapterList.objects.filter(volume=self.volume)
                .order_by('chapter_number').values_list('chapter_number', flat=True)
            ),
            [1, 2, 3, 4],
        )

    def test_run_skips_act_with_complete_outline(self):
        """断点续跑：无缺口的幕不发 LLM 调用，直接记为完成"""
        ChapterList.objects.bulk_create([
            ChapterList(volume=self.volume, chapter_number=n, title=f'第{n}章',
                        summary=f'概述{n}', status=ChapterList.STATUS_SUMMARY)
            for n in (1, 2)
        ])
        task = self._task()
        client = self._run(task, [self._page(3, 4)])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.progress['done_acts'], 2)
        self.assertEqual(len(client.calls), 1)
        messages = [e.message for e in task.events.order_by('id')]
        self.assertTrue(any('已完整，跳过' in m for m in messages))

    def test_run_scopes_chapter_count_rule_to_act(self):
        """章节数口径按幕计数（不用卷总数）

        否则「章节数量必须为 4 章」会与「本次只生成第 3-4 章」冲突，
        LLM 会为凑满卷总数把前序幕已生成的章节一并输出，触发 E9 整幕重跑。
        """
        task = self._task()
        client = self._run(task, [self._page(1, 2), self._page(3, 4)])

        second_text = _prompt_text(client.calls[1])
        self.assertIn('必须为2章', second_text)
        self.assertIn('本次生成章节数：2章', second_text)

    def test_invoke_llm_falls_back_to_volume_count_without_range(self):
        """幕没有章节区间时，章节数口径回落卷总数"""
        self.volume.chapter_count = 7
        self.volume.save(update_fields=['chapter_count'])
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=[], raw_content='[]'),
        ])

        ChapterSummaryTaskService._invoke_llm(self.volume, {}, None, client=client)

        text = _prompt_text(client.calls[0])
        self.assertIn('必须为7章', text)
        self.assertIn('本次生成章节数：7章', text)

    def test_invoke_llm_omits_count_rule_without_any_count(self):
        """卷没有章节数且幕无区间时不产生章节数约束"""
        self.volume.chapter_count = 0
        self.volume.save(update_fields=['chapter_count'])
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=[], raw_content='[]'),
        ])

        ChapterSummaryTaskService._invoke_llm(self.volume, {}, None, client=client)

        text = _prompt_text(client.calls[0])
        self.assertNotIn('本次生成章节数', text)
        self.assertIn('根据卷大纲的情节走向和节奏，合理确定章节数量', text)

    def test_invoke_llm_uses_stream_structured_and_takes_json(self):
        """任务侧走 `stream_structured`：chunk / status 丢弃，只取最终 json

        幕级失败的主因是 JSON 语法错 / 截断，任务路径必须复用 SSE 侧同一套
        三轮容错（repair / regen），故这里消费的是 `stream_structured` 的产出。
        """
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"chapters":'),
            LLMResponse(type='status', data='输出格式异常，正在尝试修复…'),
            LLMResponse(type='json', data=[
                {'chapter_number': 1, 'title': '第1章', 'summary': '概述1'},
            ], raw_content='[]'),
        ])

        result = ChapterSummaryTaskService._invoke_llm(
            self.volume, {'start_chapter_number': 1, 'end_chapter_number': 2},
            [1, 2], client=client,
        )

        self.assertEqual(client.calls[0]['method'], 'stream_structured')
        # 提示词已渲染成消息（system + user），不是裸 chain
        self.assertEqual(len(client.calls[0]['messages']), 2)
        self.assertEqual([i['chapter_number'] for i in result], [1])

    def test_invoke_llm_unwraps_object_chapters(self):
        """顶层对象包裹（`{"chapters":[...]}`）被解包为章节列表（新契约）"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'chapters': [
                {'chapter_number': 1, 'title': '第1章', 'summary': '概述1'},
            ]}),
        ])

        result = ChapterSummaryTaskService._invoke_llm(
            self.volume, {'start_chapter_number': 1, 'end_chapter_number': 2},
            [1, 2], client=client,
        )
        self.assertEqual([i['chapter_number'] for i in result], [1])

    def test_invoke_llm_rejects_non_list_result(self):
        """既非对象包裹也无裸列表（如字符串）视为无效返回，交由幕级重试兜住"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data='not-a-list', raw_content='{}'),
        ])

        with self.assertRaises(ValueError) as ctx:
            ChapterSummaryTaskService._invoke_llm(
                self.volume, {'start_chapter_number': 1, 'end_chapter_number': 2},
                [1, 2], client=client,
            )
        self.assertIn('未返回章节概述列表', str(ctx.exception))

    def test_run_retries_act_with_shortfall(self):
        """幕内产出不足（模型少输出）触发重试，不得把「只回 1 章」当成整幕完成"""
        task = self._task()
        client = self._run(task, [
            self._page(1),      # 第1幕只回 1 章（缺第2章）→ 重试
            self._page(1, 2),   # 重试补齐
            self._page(3, 4),   # 第2幕
        ])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], 4)
        self.assertEqual(task.result['missing_chapters'], [])
        self.assertEqual(len(client.calls), 3)

    def test_run_splits_act_into_small_chunks(self):
        """一幕章节数超过单批上限 → 拆成多批调用（模型一次要太多章会退化）"""
        self.volume.content = '## 第1-5章：开篇\n'
        self.volume.chapter_count = 5
        self.volume.save()

        task = self._task()
        client = self._run(task, [self._page(1, 2, 3), self._page(4, 5)])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], 5)
        self.assertEqual(task.result['missing_chapters'], [])
        self.assertEqual(len(client.calls), 2)
        # 第二批的提示词已收窄到缺口章节号
        self.assertIn('[4, 5]', _prompt_text(client.calls[1]))

    def test_run_accumulates_across_chunk_retries(self):
        """批内每轮只回 1 章：已产出不得丢弃，逐轮累加直到补满

        模型退化时「整批重试再整体丢弃」会让批次永远只剩 1 章，必须落库后只补缺口。
        """
        self.volume.content = '## 第1-3章：开篇\n'
        self.volume.chapter_count = 3
        self.volume.save()

        task = self._task()
        # 三次调用各回 1 章（第2轮起提示词收窄到缺口，页面按缺口号返回）
        client = self._run(task, [
            self._page(1), self._page(2), self._page(3),
        ])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], 3)
        self.assertEqual(task.result['missing_chapters'], [])
        self.assertEqual(len(client.calls), 3)

    def test_generate_act_without_pending_falls_back_to_whole_act(self):
        """幕无章节区间（pending=None）→ 整幕一次调用，不做分批与缺口重试"""
        task = self._task()
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=[
                {'chapter_number': 1, 'title': '第1章', 'summary': '概述1'},
            ], raw_content='[]'),
        ])

        saved = ChapterSummaryTaskService.generate_act(
            task, self.volume, {'act_number': 1}, None, client=client,
        )

        self.assertEqual([s['chapter_number'] for s in saved], [1])
        self.assertEqual(len(client.calls), 1)

    def test_run_marks_failed_when_act_raises(self):
        task = self._task()
        client = _paged_client([])
        client.stream_structured = MagicMock(side_effect=RuntimeError('boom'))

        with ExitStack() as stack:
            for p in chapter_context_patches():
                stack.enter_context(p)
            mock_get = stack.enter_context(patch('apps.chapter.services.get_llm_client'))
            mock_get.return_value = client
            ChapterSummaryTaskService.run(task.pk)

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertIn('生成失败', task.error)
        self.assertEqual(task.stop_reason, '幕生成失败')
        # 幕内重试 MAX_ACT_RETRY 次 → 共 MAX_ACT_RETRY + 1 次调用
        self.assertEqual(
            client.stream_structured.call_count,
            ChapterSummaryTaskService.MAX_ACT_RETRY + 1,
        )

    def test_save_outline_protects_chapter_with_content(self):
        """已有正文章节保护：单幕重跑返回的整幕章节不覆盖已进入正文的章节"""
        chap = ChapterList.objects.create(
            volume=self.volume, chapter_number=1, title='旧标题',
            summary='旧概述', content='已有正文', status=ChapterList.STATUS_DRAFT,
        )

        saved = ChapterGenerationService.save_outline_chapters(self.volume, [
            {'chapter_number': 1, 'title': '新标题', 'summary': '新概述'},
            {'chapter_number': 2, 'title': '第2章', 'summary': '概述2'},
        ])

        chap.refresh_from_db()
        self.assertEqual(chap.content, '已有正文')
        self.assertEqual(chap.status, ChapterList.STATUS_DRAFT)
        self.assertEqual(chap.title, '旧标题')
        # 被保护的章节不进「本次落库」清单
        self.assertEqual([s['chapter_number'] for s in saved], [2])
        self.assertTrue(
            ChapterList.objects.filter(
                volume=self.volume, chapter_number=2,
                title='第2章', status=ChapterList.STATUS_SUMMARY,
            ).exists(),
        )

    def test_regenerate_after_soft_delete_revives(self):
        """RV11 幽灵章节修复：软删章节重新生成后复活（`is_deleted=False`）

        `update_or_create` 的 lookup 不含 `is_deleted`，命中软删行时若不在
        `defaults` 里显式复活，新生成的章节会处于「隐形 + 只读」状态。
        """
        ghost = ChapterList.objects.create(
            volume=self.volume, chapter_number=1, title='第1章',
            summary='旧概述', status=ChapterList.STATUS_SUMMARY, is_deleted=True,
        )

        ChapterGenerationService.save_outline_chapters(self.volume, [
            {'chapter_number': 1, 'title': '第1章', 'summary': '新概述'},
        ])

        ghost.refresh_from_db()
        self.assertFalse(ghost.is_deleted)
        self.assertEqual(ghost.summary, '新概述')
        self.assertEqual(ghost.status, ChapterList.STATUS_SUMMARY)

    def test_save_outline_updates_summary_chapter(self):
        """无正文的概述章节可被重跑正常覆盖（title / summary / status）"""
        ChapterList.objects.create(
            volume=self.volume, chapter_number=1, title='第1章',
            summary='旧概述', status=ChapterList.STATUS_SUMMARY,
        )

        saved = ChapterGenerationService.save_outline_chapters(self.volume, [
            {'chapter_number': 1, 'title': '第1章', 'summary': '新概述'},
        ])

        chap = ChapterList.objects.get(volume=self.volume, chapter_number=1)
        self.assertEqual(chap.summary, '新概述')
        self.assertEqual(chap.status, ChapterList.STATUS_SUMMARY)
        self.assertEqual(len(saved), 1)

    def test_run_retries_out_of_range_once_then_succeeds(self):
        """E9 越界后校验：首次越界重试一次，重试落在边界内则继续"""
        task = self._task()
        self._run(task, [self._page(9), self._page(1, 2), self._page(3, 4)])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], 4)

    def test_run_accepts_partial_after_retry(self):
        """重试后仍越界：保留边界内条目，越界章节记为缺口"""
        task = self._task()
        self._run(task, [
            self._page(1, 9), self._page(1, 9), self._page(1, 9), self._page(3, 4),
        ])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], 3)
        self.assertEqual(task.result['missing_chapters'], [2])

    def test_run_fails_when_only_out_of_range(self):
        """重试后边界内一个条目都没有 → 整幕失败，任务标记失败"""
        task = self._task()
        self._run(task, [self._page(9), self._page(9), self._page(9)])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertIn('未生成任何章节概述', task.error)

    def test_run_records_missing_chapters(self):
        """本幕产出少于待生成数 → 重试耗尽后按现状落库，缺口写进事件与终态结果

        第1幕三次都只回 1 章（缺第2章）→ 重试次数用尽后不再纠缠，直接落库并记缺口，
        保留「重新提交按缺口续跑」的容错口径（不因单章缺口把整卷判失败）。
        """
        task = self._task()
        self._run(task, [
            self._page(1), self._page(1), self._page(1),  # 第1幕三次都不足
            self._page(3, 4),                             # 第2幕
        ])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['missing_chapters'], [2])
        messages = [e.message for e in task.events.order_by('id')]
        self.assertTrue(any('仍缺章节概述' in m for m in messages))

    def test_run_stops_between_acts(self):
        """用户停止：幕边界检查到终态已非 running → 退出，不再写 completed"""
        task = self._task()
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=[
                {'chapter_number': 1, 'title': '第1章', 'summary': '概述1'},
                {'chapter_number': 2, 'title': '第2章', 'summary': '概述2'},
            ], raw_content='[]'),
        ])
        original = client.stream_structured

        def _stop_on_first_call(messages, **kwargs):
            # 第一幕生成过程中被判为已停止：第一幕仍落库，第二幕开始时退出
            GenerationTask.objects.filter(pk=task.pk).update(
                status=GenerationTask.STATUS_STOPPED,
            )
            yield from original(messages, **kwargs)

        client.stream_structured = _stop_on_first_call

        with ExitStack() as stack:
            for p in chapter_context_patches():
                stack.enter_context(p)
            mock_get = stack.enter_context(patch('apps.chapter.services.get_llm_client'))
            mock_get.return_value = client
            ChapterSummaryTaskService.run(task.pk)

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_STOPPED)
        self.assertEqual(ChapterList.objects.filter(volume=self.volume).count(), 2)

    def test_run_falls_back_to_whole_volume_without_acts(self):
        """卷大纲解析不出段落组 → 退化为整卷一次调用"""
        self.volume.content = '没有段落组结构的卷大纲'
        self.volume.chapter_count = 2
        self.volume.save()

        acts = ChapterSummaryTaskService.resolve_acts(self.volume)
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0]['start_chapter_number'], 1)

        task = self._task()
        client = self._run(task, [self._page(1, 2)])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(len(client.calls), 1)

    def test_run_returns_early_when_task_missing(self):
        with patch('apps.chapter.services.get_llm_client') as mock_get:
            ChapterSummaryTaskService.run(999999)
        mock_get.assert_not_called()

    def test_run_returns_early_when_not_running(self):
        task = self._task()
        GenerationTask.objects.filter(pk=task.pk).update(
            status=GenerationTask.STATUS_COMPLETED,
        )
        with patch('apps.chapter.services.get_llm_client') as mock_get:
            ChapterSummaryTaskService.run(task.pk)
        mock_get.assert_not_called()
        self.assertFalse(ChapterList.objects.filter(volume=self.volume).exists())


class ChapterSummaryActParsingTest(_ChapterViewTestCase):
    """幕解析 / 缺口比对 / 越界校验（纯函数分支）"""

    def test_parse_acts_from_headings(self):
        text = (
            '## 第1-10章：开篇\n'
            '正文里的第3-5章不算\n'
            '**第11章~第20章 转折\n'
            '### 第21章：收束\n'
        )
        acts = ChapterSummaryTaskService.parse_acts_from_outline(text)

        self.assertEqual([a['start_chapter_number'] for a in acts], [1, 11, 21])
        self.assertEqual([a['end_chapter_number'] for a in acts], [10, 20, 21])
        self.assertEqual([a['title'] for a in acts], ['开篇', '转折', '收束'])
        self.assertEqual([a['act_number'] for a in acts], [1, 2, 3])

    def test_parse_acts_handles_typo_and_reversed_range(self):
        acts = ChapterSummaryTaskService.parse_acts_from_outline(
            '## 第第151-160章：笔误\n## 第30-20章：倒序\n'
        )
        self.assertEqual(
            [(a['start_chapter_number'], a['end_chapter_number']) for a in acts],
            [(20, 30), (151, 160)],
        )

    def test_parse_acts_deduplicates_and_sorts(self):
        acts = ChapterSummaryTaskService.parse_acts_from_outline(
            '## 第30-40章：后半\n## 第1-10章：开篇\n## 第1-10章：开篇\n'
        )
        self.assertEqual([a['start_chapter_number'] for a in acts], [1, 30])
        self.assertEqual([a['act_number'] for a in acts], [1, 2])

    def test_parse_acts_falls_back_to_whole_volume(self):
        acts = ChapterSummaryTaskService.parse_acts_from_outline('', fallback_total=88)
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0]['start_chapter_number'], 1)
        self.assertEqual(acts[0]['end_chapter_number'], 88)
        self.assertEqual(acts[0]['title'], '全卷')

    def test_resolve_acts_prefers_structured_plan(self):
        """E1 落地后优先取 `plan.acts`，不再解析 Markdown

        显式给了 `act_number` 就沿用；缺号幕回退为位置序号（1 基）。
        """
        self.volume.plan = {'acts': [
            {'act_number': 2, 'title': '第二幕', 'start_chapter_number': 5,
             'end_chapter_number': 8},
            {'title': '第一幕', 'start_chapter_number': 1, 'end_chapter_number': 4},
        ]}
        acts = ChapterSummaryTaskService.resolve_acts(self.volume)
        self.assertEqual([a['title'] for a in acts], ['第二幕', '第一幕'])
        self.assertEqual([a['act_number'] for a in acts], [2, 2])

    def test_pending_chapters_returns_gap(self):
        pending = ChapterSummaryTaskService.pending_chapters(
            self.volume,
            {'start_chapter_number': 1, 'end_chapter_number': 4},
        )
        self.assertEqual(pending, [2, 3, 4])

    def test_pending_chapters_ignores_deleted(self):
        """P9：软删章节不占位，仍算缺口"""
        self.chapter.is_deleted = True
        self.chapter.save()
        pending = ChapterSummaryTaskService.pending_chapters(
            self.volume,
            {'start_chapter_number': 1, 'end_chapter_number': 1},
        )
        self.assertEqual(pending, [1])

    def test_pending_chapters_without_range_returns_none(self):
        self.assertIsNone(
            ChapterSummaryTaskService.pending_chapters(self.volume, {'title': '全卷'})
        )

    def test_validate_range_splits_out_of_range(self):
        in_range, out_of_range = ChapterSummaryTaskService._validate_range(
            [{'chapter_number': 1}, {'chapter_number': 9}],
            {'start_chapter_number': 1, 'end_chapter_number': 2}, None,
        )
        self.assertEqual([i['chapter_number'] for i in in_range], [1])
        self.assertEqual(out_of_range, [9])

    def test_validate_range_fills_missing_numbers(self):
        """LLM 漏写章节号时按待生成顺序补齐"""
        in_range, out_of_range = ChapterSummaryTaskService._validate_range(
            [{'title': 'a'}, {'chapter_number': '2'}, {'chapter_number': 3}],
            {'start_chapter_number': 1, 'end_chapter_number': 3}, [1, 2, 3],
        )
        self.assertEqual([i['chapter_number'] for i in in_range], [1, 2, 3])
        self.assertEqual(out_of_range, [])

    def test_validate_range_ignores_non_dict_and_reversed_range(self):
        in_range, out_of_range = ChapterSummaryTaskService._validate_range(
            ['x', 1, {'chapter_number': 2}],
            {'start_chapter_number': 3, 'end_chapter_number': 1}, None,
        )
        self.assertEqual([i['chapter_number'] for i in in_range], [2])
        self.assertEqual(out_of_range, [])

    def test_normalize_chapter_number(self):
        self.assertEqual(_normalize_chapter_number(3), 3)
        self.assertEqual(_normalize_chapter_number(' 12 '), 12)
        self.assertIsNone(_normalize_chapter_number('十二'))
        self.assertIsNone(_normalize_chapter_number(None))

    def test_extract_act_title(self):
        match = _ACT_HEADING_RE.search('## 第1-10章：开篇')
        self.assertEqual(_extract_act_title('## 第1-10章：开篇', match), '开篇')
        match = _ACT_HEADING_RE.search('## 第1章')
        self.assertEqual(_extract_act_title('## 第1章', match), '第1章')

    def test_build_range_instruction(self):
        text = ChapterSummaryTaskService.build_range_instruction(
            {'start_chapter_number': 5, 'end_chapter_number': 7}, [5, 6, 7],
        )
        self.assertIn('第 5-7 章', text)
        self.assertIn('[5, 6, 7]', text)
        # 必须点名输出条数：只给范围时模型会按提示词示例的元素个数「凑一条就停」（实测只输出 1 章）
        self.assertIn('chapters 数组长度必须为 3', text)
        # 不得写成「原样保留勿动」：LLM 会理解为「一并输出」，整幕重复生成已有章节
        self.assertIn('已存在概述的章节无需输出', text)
        self.assertEqual(
            ChapterSummaryTaskService.build_range_instruction({}, None), ''
        )

    def test_build_range_instruction_single_pending(self):
        """只剩 1 个缺口时不得再写「不得只输出 1 个」（自相矛盾）"""
        text = ChapterSummaryTaskService.build_range_instruction(
            {'start_chapter_number': 5, 'end_chapter_number': 7}, [7],
        )
        self.assertIn('chapters 数组必须恰好包含 1 个元素', text)
        self.assertNotIn('不得只输出 1 个', text)

    def test_build_existing_info(self):
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2')
        info = ChapterSummaryTaskService.build_existing_info(
            self.volume, {'start_chapter_number': 2, 'end_chapter_number': 4},
        )
        self.assertIn('【本卷已生成章节标题列表】', info)
        self.assertIn('【上一幕尾部章节概述】', info)
        self.assertIn('第1章', info)
        # 必须明示只读，否则 LLM 把这批标题当成待输出清单
        self.assertIn('禁止出现在本次输出中', info)

    def test_build_existing_info_empty(self):
        self.chapter.delete()
        self.assertEqual(
            ChapterSummaryTaskService.build_existing_info(self.volume, {}), ''
        )

    # ---------- E8 卷级约束前置 / 全量 plan ----------

    def test_build_volume_constraints_extracts_plan_fields(self):
        """E8：goal / conflict / arc / end_state 被提取为前置约束块"""
        self.volume.plan = {
            'goal': '拿下外门名额', 'conflict': '与二房争资源',
            'arc': '从隐忍到反击', 'end_state': ['已掌控外门'],
            'acts': [{'act_number': 1}],
        }
        self.volume.save(update_fields=['plan'])

        text = ChapterSummaryTaskService.build_volume_constraints(self.volume)

        self.assertIn('【本卷约束（本幕必须与之对齐）】', text)
        self.assertIn('拿下外门名额', text)
        self.assertIn('已掌控外门', text)

    def test_build_volume_constraints_renders_end_state_list(self):
        """end_state 为数组时按子项渲染，不把 Python repr 喂给 LLM"""
        self.volume.plan = {
            'goal': '拿下外门名额',
            'end_state': ['已掌控外门', '身世线索指向北境'],
            'acts': [{'act_number': 1}],
        }
        self.volume.save(update_fields=['plan'])

        text = ChapterSummaryTaskService.build_volume_constraints(self.volume)

        self.assertIn('- 本卷核心目标：拿下外门名额', text)
        self.assertIn('- 卷末必须达成的状态：', text)
        self.assertIn('  - 已掌控外门', text)
        self.assertIn('  - 身世线索指向北境', text)
        self.assertNotIn("['", text)

    def test_build_volume_constraints_empty_without_plan(self):
        """存量 Markdown 卷（plan 为空）不产生约束块"""
        self.assertEqual(
            ChapterSummaryTaskService.build_volume_constraints(self.volume), ''
        )

    def test_build_volume_constraints_skips_when_fields_missing(self):
        """plan 存在但约束字段全空时不产生空块"""
        self.volume.plan = {'acts': [{'act_number': 1}]}
        self.volume.save(update_fields=['plan'])
        self.assertEqual(
            ChapterSummaryTaskService.build_volume_constraints(self.volume), ''
        )

    def test_build_volume_outline_prefers_structured_plan(self):
        """RV7：有 plan 时派生 Markdown（不读脏 content），无 plan 时回落快照"""
        self.volume.plan = {'goal': '目标', 'acts': [{'act_number': 1}]}
        self.volume.content = '# 第1卷 概述快照'
        self.volume.save(update_fields=['plan', 'content'])

        text = ChapterSummaryTaskService.build_volume_outline(self.volume)
        self.assertIn('目标', text)
        self.assertNotIn('概述快照', text)
        # 口径已切换为 markdown：不再输出 JSON 结构的字段名
        self.assertNotIn('"goal"', text)

        self.volume.plan = {}
        self.volume.save(update_fields=['plan'])
        self.assertEqual(
            ChapterSummaryTaskService.build_volume_outline(self.volume), '# 第1卷 概述快照'
        )

    # ---------- 5.13 跨卷衔接 ----------

    def test_build_previous_volume_tail_first_volume(self):
        """首卷没有上一卷，返回空串"""
        self.assertEqual(
            ChapterSummaryTaskService.build_previous_volume_tail(self.volume), ''
        )

    def test_build_previous_volume_tail_injects_prev_volume_chapters(self):
        """非首卷注入上一卷末尾章节的标题 + 概述"""
        from apps.volume.tests.factory import make_volume
        next_volume = make_volume(
            self.project, self.outline, version=1,
            volume_number=2, title='第2卷', summary='', content='', chapter_count=3,
        )
        self.chapter.summary = '上一卷末尾概述'
        self.chapter.save()

        tail = ChapterSummaryTaskService.build_previous_volume_tail(next_volume)

        self.assertIn('【上一卷（第1卷 第1卷）结尾章节】', tail)
        self.assertIn('上一卷末尾概述', tail)
        # 该槽位复用 existing_chapters_info，非首卷时随之注入
        info = ChapterSummaryTaskService.build_existing_info(next_volume, {})
        self.assertIn('【上一卷（第1卷 第1卷）结尾章节】', info)

    def test_build_previous_volume_tail_skips_volume_without_chapters(self):
        """上一卷尚无章节时不产生注入内容"""
        from apps.volume.tests.factory import make_volume
        empty_prev = make_volume(
            self.project, self.outline, version=3,
            volume_number=1, title='空卷', summary='', content='', chapter_count=0,
        )
        next_volume = make_volume(
            self.project, self.outline, version=3,
            volume_number=2, title='后续卷', summary='', content='', chapter_count=0,
        )
        self.assertEqual(
            ChapterSummaryTaskService.build_previous_volume_tail(next_volume), ''
        )
        self.assertTrue(empty_prev.pk)


# ========================================================================
# C15：正文生成上下文装配口径
# ========================================================================

class ChapterContextC15Test(_ChapterViewTestCase):
    """C15：第 N-1 章取正文全文，更早的前序章取尾部片段，且尾部片段不重复注入"""

    def _mk(self, number, content):
        return ChapterList.objects.create(
            volume=self.volume, chapter_number=number, title=f'第{number}章',
            summary=f'概述{number}', content=content,
            status=ChapterList.STATUS_DRAFT,
        )

    def test_nearest_prev_chapter_uses_full_text(self):
        """N-1 全文；N-2 / N-3 仅尾部片段"""
        full_prev = 'B' * 800
        self._mk(2, full_prev)
        self._mk(3, 'C' * 800)

        prev_ctx, _next = ChapterContextService.get_enhanced_adjacent_context(self.volume, 4)

        self.assertIn('C' * 800, prev_ctx)                       # N-1（第3章）全文
        self.assertNotIn('B' * 800, prev_ctx)                    # N-2（第2章）非全文
        self.assertIn('B' * CHAPTER_TAIL_CONTEXT_LENGTH, prev_ctx)  # 仅尾部 500 字
        self.assertIn('原始正文内容', prev_ctx)                   # N-3（第1章）正文短于窗口

    def test_prompt_vars_dedupe_prev_tail(self):
        """上一章末尾与「第 N-1 章全文」重复时不再注入第二遍"""
        self._mk(2, 'D' * 900)
        with patch.object(ChapterContextService, 'get_vector_retrieval_context', return_value=''), \
                patch.object(ChapterContextService, 'get_character_dynamic_states_context', return_value=''), \
                patch.object(ChapterContextService, 'get_character_trajectories_context', return_value=''), \
                patch.object(ChapterContextService, 'get_relationship_subgraph_context', return_value=''), \
                patch.object(ChapterContextService, 'get_timeline_context', return_value=''), \
                patch.object(ChapterContextService, 'get_location_context', return_value=''):
            vars_ = ChapterPromptService.build_content_prompt_vars(
                self.project, self.volume,
                {'chapter_number': 3, 'title': '第3章', 'summary': '概述3'},
            )

        self.assertIn('D' * 900, vars_['prev_chapters_context'])
        self.assertEqual(vars_['prev_chapter_tail'], '')


# ========================================================================
# 异步任务体：正文生成（按章循环）
# ========================================================================

class ChapterContentTaskRunTest(_ChapterViewTestCase):
    """ChapterContentTaskService.run — 按章循环 / 门禁 / 跳过已有正文"""

    def _task(self, start, end):
        return GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_CONTENT, volume=self.volume,
            scope={
                'start_chapter': start, 'end_chapter': end,
                'outline_version_id': self.outline.pk,
            },
        )

    def _run(self, task, stream_items=None, patches=None):
        if stream_items is None:
            stream_items = [
                LLMResponse(type='chunk', data='正文内容'),
                LLMResponse(type='text', data='正文内容', raw_content='正文内容'),
            ]
        with ExitStack() as stack:
            for p in chapter_context_patches() + chapter_quality_patches():
                stack.enter_context(p)
            for p in (patches or []):
                stack.enter_context(p)
            mock_get = stack.enter_context(patch('apps.chapter.services.get_llm_client'))
            mock_get.return_value = _FakeLLMClient(stream_items=stream_items)
            ChapterContentTaskService.run(task.pk)

    def test_run_binds_trace_id_to_context(self):
        """正文任务体同样从任务记录恢复 trace（同线程内的 `get_llm_client` 走 contextvar）"""
        set_trace_id('')
        self._reset_to_summary(self.chapter)
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2', content='')
        task = GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_CONTENT, volume=self.volume,
            scope={'start_chapter': 1, 'end_chapter': 1,
                   'outline_version_id': self.outline.pk},
            trace_id='trace-content-run',
        )

        self._run(task)

        self.assertEqual(get_trace_id(), 'trace-content-run')
        set_trace_id('')

    def test_run_generates_chapters_in_range(self):
        self._reset_to_summary(self.chapter)
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2', content='')

        task = self._task(1, 2)
        self._run(task)

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], [1, 2])
        for number in (1, 2):
            chapter = ChapterList.objects.get(
                volume=self.volume, chapter_number=number,
            )
            self.assertEqual(chapter.content, '正文内容')
            self.assertEqual(chapter.status, ChapterList.STATUS_DRAFT)
            self.assertEqual(chapter.word_count, len('正文内容'))

    def test_run_skips_chapters_with_content(self):
        self.chapter.content = '已有正文'
        self.chapter.status = ChapterList.STATUS_DRAFT
        self.chapter.save()
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2', content='')

        task = self._task(1, 2)
        self._run(task)

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], [2])
        self.assertEqual(task.result['skipped_chapters'], [1])
        messages = [e.message for e in task.events.order_by('id')]
        self.assertTrue(any('跳过已有正文的章节' in m for m in messages))

    def test_run_completes_when_all_have_content(self):
        self.chapter.content = '已有正文'
        self.chapter.status = ChapterList.STATUS_DRAFT
        self.chapter.save()

        task = self._task(1, 1)
        self._run(task)

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result['generated_chapters'], [])

    def test_run_marks_failed_without_chapters_in_range(self):
        task = self._task(50, 55)
        with patch('apps.chapter.services.get_llm_client') as mock_get:
            ChapterContentTaskService.run(task.pk)
        mock_get.assert_not_called()

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertIn('没有可生成的章节', task.error)

    def test_run_marks_failed_on_chapter_gate(self):
        """D3 章级门禁：第1章无正文时不允许从第2章开始生成"""
        self._reset_to_summary(self.chapter)
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2', content='')

        task = self._task(2, 2)
        with patch('apps.chapter.services.get_llm_client') as mock_get:
            ChapterContentTaskService.run(task.pk)
        mock_get.assert_not_called()

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertEqual(task.stop_reason, '章级门禁未通过')
        self.assertIn('尚未生成正文', task.error)

    def test_run_marks_failed_when_generation_empty(self):
        self._reset_to_summary(self.chapter)

        task = self._task(1, 1)
        self._run(task, stream_items=[])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertEqual(task.stop_reason, '章节生成失败')
        self.assertIn('第1章生成失败', task.error)

    def test_run_stops_mid_loop(self):
        """用户停止：章边界检查到终态已非 running → 退出，不再写 completed"""
        self._reset_to_summary(self.chapter)
        self._new_chapter(chapter_number=2, title='第2章', summary='概述2', content='')
        task = self._task(1, 2)

        def _stop_then_generate(project, volume, chapter, **kwargs):
            GenerationTask.objects.filter(pk=task.pk).update(
                status=GenerationTask.STATUS_STOPPED,
            )
            return 10

        self._run(task, patches=[patch.object(
            ChapterContentTaskService, 'generate_chapter',
            side_effect=_stop_then_generate,
        )])

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_STOPPED)
        self.assertEqual(ChapterList.objects.filter(volume=self.volume).count(), 2)

    def test_run_returns_early_when_task_missing(self):
        with patch('apps.chapter.services.get_llm_client') as mock_get:
            ChapterContentTaskService.run(999999)
        mock_get.assert_not_called()

    def test_run_returns_early_when_not_running(self):
        task = self._task(1, 1)
        GenerationTask.objects.filter(pk=task.pk).update(
            status=GenerationTask.STATUS_FAILED,
        )
        with patch('apps.chapter.services.get_llm_client') as mock_get:
            ChapterContentTaskService.run(task.pk)
        mock_get.assert_not_called()


class ChapterOutlineCountLimitTest(_ChapterViewTestCase):
    """单卷概述生成数量上限

    概述生成是「一次 LLM 调用产出全部章节概述」，待生成数过大会同时撑爆
    `max_tokens`（32768）与 SSE 超时窗口（600s），表现为生成到一半静默中断。
    校验按「本次实际待生成数量」而非卷设定的 `chapter_count`。
    """

    def test_check_limit_boundaries(self):
        self.assertIsNone(ChapterGenerationService._check_outline_count_limit(0))
        self.assertIsNone(ChapterGenerationService._check_outline_count_limit(None))
        self.assertIsNone(
            ChapterGenerationService._check_outline_count_limit(MAX_CHAPTERS_PER_VOLUME)
        )
        err = ChapterGenerationService._check_outline_count_limit(MAX_CHAPTERS_PER_VOLUME + 1)
        self.assertIn(f'超过单卷上限{MAX_CHAPTERS_PER_VOLUME}章', err)
        # 提示应引导用户重新生成卷结构（由 Stage 2 按剧情拆卷），而非仅手动拆分
        self.assertIn('重新生成卷结构', err)
        self.assertIn('按剧情拆分为多个卷', err)

    def test_fresh_generation_over_limit_returns_error(self):
        self.chapter.delete()
        self.volume.chapter_count = MAX_CHAPTERS_PER_VOLUME + 1
        self.volume.save()

        prep = ChapterGenerationService.prepare_outline_context(self.volume)

        self.assertIn('超过单卷上限', prep['error'])
        self.assertEqual(prep['existing_chapters'], [])

    def test_fresh_generation_at_limit_passes(self):
        self.chapter.delete()
        self.volume.chapter_count = MAX_CHAPTERS_PER_VOLUME
        self.volume.save()

        prep = ChapterGenerationService.prepare_outline_context(self.volume)

        self.assertIsNone(prep['error'])
        self.assertFalse(prep['skip_outline'])

    def test_gap_completion_over_limit_returns_error(self):
        """已有 1 章、卷设定 250 章 → 本次待补 249 章，超限拦截"""
        self._reset_to_summary(self.chapter)
        self.volume.chapter_count = 250
        self.volume.save()

        prep = ChapterGenerationService.prepare_outline_context(self.volume)

        self.assertIn('本次需生成249章概述', prep['error'])

    def test_gap_completion_counts_missing_only(self):
        """已有章节不计入本次待生成数量：大卷补全少量章节不应被误拦"""
        self.chapter.delete()
        ChapterList.objects.bulk_create([
            ChapterList(volume=self.volume, chapter_number=n, title=f'第{n}章',
                        summary=f'概述{n}', content='', status=ChapterList.STATUS_SUMMARY)
            for n in range(1, MAX_CHAPTERS_PER_VOLUME + 1)
        ])
        self.volume.chapter_count = MAX_CHAPTERS_PER_VOLUME + 50
        self.volume.save()

        prep = ChapterGenerationService.prepare_outline_context(self.volume)

        self.assertIsNone(prep['error'])
        self.assertFalse(prep['skip_outline'])
        self.assertEqual(prep['outline_gap_info']['missing_range'],
                         f'{MAX_CHAPTERS_PER_VOLUME + 1}-{MAX_CHAPTERS_PER_VOLUME + 50}章')

    def test_over_limit_view_returns_400(self):
        self.chapter.delete()
        self.volume.chapter_count = MAX_CHAPTERS_PER_VOLUME + 1
        self.volume.save()

        resp = self._post(ApiChapterSummaryGenerateView, {'volume_id': self.volume.pk})

        self.assertEqual(resp.status_code, 400)
        self.assertIn('超过单卷上限', json.loads(resp.content)['message'])


# ========================================================================
# 单章内容生成
# ========================================================================

class ChapterContentViewTest(_ChapterViewTestCase):
    """ApiChapterContentGenerateView — 单章纯文本流式生成并保存"""

    def test_content_streams_text_and_saves(self):
        with ExitStack() as stack:
            for p in chapter_context_patches():
                stack.enter_context(p)
            mock_get = stack.enter_context(patch('apps.chapter.views.get_llm_client'))
            mock_get.return_value = _FakeLLMClient(stream_items=[
                LLMResponse(type='chunk', data='正文片段'),
                LLMResponse(type='text', data='正文片段', raw_content='正文片段'),
            ])
            events = _read_sse(self._post(ApiChapterContentGenerateView, {}, chapter_id=self.chapter.pk))

        # chunk 累积原文，status 为质量闭环 / 状态提取阶段提示，complete 为定稿
        self.assertEqual([e['type'] for e in events], ['chunk', 'status', 'status', 'complete'])
        self.assertEqual(events[-1]['word_count'], len('正文片段'))
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, '正文片段')
        self.assertEqual(self.chapter.status, ChapterList.STATUS_DRAFT)

    def test_content_missing_chapter_id_returns_400(self):
        response = self._post(ApiChapterContentGenerateView, {})
        self.assertEqual(response.status_code, 400)


class ChapterContentViewExtraTest(_ChapterViewTestCase):
    """ApiChapterContentGenerateView 参考章节 / 额外上下文 / 异常分支"""

    def _run(self, data, stream_items=None, extra_patches=None):
        # chapter_id 已移入 URL path：从 body 取出后作为 path 参数传入
        data = dict(data)
        chapter_id = data.pop('chapter_id', None) or self.chapter.pk
        with ExitStack() as stack:
            for p in chapter_context_patches():
                stack.enter_context(p)
            for p in (extra_patches or []):
                stack.enter_context(p)
            mock_get = stack.enter_context(patch('apps.chapter.views.get_llm_client'))
            mock_get.return_value = _FakeLLMClient(stream_items=stream_items or [])
            return _read_sse(self._post(ApiChapterContentGenerateView, data, chapter_id=chapter_id))

    def test_content_at_limit_rejected(self):
        self.chapter.content = 'x' * MAX_CONTENT_LENGTH
        self.chapter.save()
        resp = self._post(ApiChapterContentGenerateView, {}, chapter_id=self.chapter.pk)
        self.assertEqual(resp.status_code, 400)

    def test_reference_chapter_id_used(self):
        ref = self._new_chapter(
            chapter_number=2, title='参考章', content='参考正文',
            status=ChapterList.STATUS_DRAFT,
        )
        events = self._run(
            {'chapter_id': self.chapter.pk, 'reference_chapter_id': ref.pk},
            stream_items=[LLMResponse(type='text', data='生成的正文', raw_content='生成的正文')],
        )

        self.assertEqual(events[-1]['type'], 'complete')
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, '生成的正文')

    def test_prev_draft_chapter_used_as_reference(self):
        self.chapter.chapter_number = 2
        self.chapter.save()
        self._new_chapter(
            chapter_number=1, title='前置章', content='前置正文',
            status=ChapterList.STATUS_DRAFT,
        )
        events = self._run(
            {'chapter_id': self.chapter.pk},
            stream_items=[LLMResponse(type='text', data='生成内容', raw_content='生成内容')],
        )
        self.assertEqual(events[-1]['type'], 'complete')

    def test_empty_generated_content_emits_error(self):
        events = self._run(
            {'chapter_id': self.chapter.pk},
            stream_items=[LLMResponse(type='text', data='', raw_content='')],
        )
        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('生成的章节内容为空', events[-1]['message'])

    def test_extra_context_appended(self):
        events = self._run(
            {'chapter_id': self.chapter.pk},
            stream_items=[LLMResponse(type='text', data='正文', raw_content='正文')],
            extra_patches=[patch.object(
                BaseChapterAPIView, 'get_knowledge_context_for_chapter',
                return_value=('', '', '额外写作参考'),
            )],
        )
        self.assertEqual(events[-1]['type'], 'complete')

    def test_extract_states_failure_is_non_fatal(self):
        events = self._run(
            {'chapter_id': self.chapter.pk},
            stream_items=[LLMResponse(type='text', data='正文', raw_content='正文')],
            extra_patches=[patch.object(
                ChapterStateService, 'extract_and_update_character_states',
                side_effect=RuntimeError('boom'),
            )],
        )
        self.assertEqual(events[-1]['type'], 'complete')


# ========================================================================
# 校验 / 修复
# ========================================================================

class ChapterVerifyViewTest(_ChapterViewTestCase):
    """ApiChapterVerifyView — 审核结果（问题 + 评分）扁平返回"""

    @patch('apps.chapter.views.get_llm_client')
    def test_verify_flat_audit(self, mock_get):
        issues = [{'type': 'logic', 'description': '逻辑漏洞', 'suggestion': '补充铺垫'}]
        audit = {
            'scores': {'logic': {'score': 82}, 'plot': {'score': 88}},
            'average': 85.0,
            'low_dimensions': [],
            'issues': issues,
        }
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=audit, raw_content='{...}'),
        ])

        events = _read_sse(self._post(ApiChapterVerifyView, {}, chapter_id=self.chapter.pk))

        self.assertEqual([e['type'] for e in events], ['complete'])
        self.assertEqual(events[0]['issues'], issues)
        self.assertEqual(events[0]['average'], 85.0)
        self.assertEqual(events[0]['low_dimensions'], [])
        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'chapter_verify')
        self.assertEqual(kwargs['task_type'], 'chapter_verify')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)

    @patch('apps.chapter.views.get_llm_client')
    def test_verify_non_dict_returns_empty_issues(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=None, raw_content='bad'),
        ])

        events = _read_sse(self._post(ApiChapterVerifyView, {}, chapter_id=self.chapter.pk))

        self.assertEqual(events[-1]['issues'], [])

    def test_verify_missing_chapter_id_returns_400(self):
        response = self._post(ApiChapterVerifyView, {})
        self.assertEqual(response.status_code, 400)


class ChapterVerifyBranchesTest(_ChapterViewTestCase):
    """ApiChapterVerifyView 结果归一化分支"""

    @patch('apps.chapter.views.get_llm_client')
    def test_non_list_issues_becomes_empty(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'issues': 'not-a-list'}, raw_content='{}'),
        ])
        events = _read_sse(self._post(ApiChapterVerifyView, {}, chapter_id=self.chapter.pk))
        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['issues'], [])
        self.assertEqual(complete['average'], 0)

    @patch('apps.chapter.views.get_llm_client')
    def test_non_dict_issues_filtered_out(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'issues': [{'type': 'logic'}, 'x', 1]}, raw_content='{}'),
        ])
        events = _read_sse(self._post(ApiChapterVerifyView, {}, chapter_id=self.chapter.pk))
        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['issues'], [{'type': 'logic'}])


class ChapterVerifyFixViewTest(_ChapterViewTestCase):
    """ApiChapterVerifyFixView — 纯文本流式修复"""

    @patch('apps.chapter.views.get_llm_client')
    def test_verify_fix_streams_text(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='修复片段'),
            LLMResponse(type='text', data='修复后的完整正文', raw_content='修复后的完整正文'),
        ])

        events = _read_sse(self._post(
            ApiChapterVerifyFixView, {'issues_text': '问题1'},
            chapter_id=self.chapter.pk,
        ))

        self.assertEqual([e['type'] for e in events], ['chunk', 'complete'])
        self.assertEqual(events[0]['content'], '修复片段')
        self.assertEqual(events[1]['content'], '修复后的完整正文')

    def test_verify_fix_missing_issues_returns_400(self):
        response = self._post(ApiChapterVerifyFixView, {}, chapter_id=self.chapter.pk)
        self.assertEqual(response.status_code, 400)


class ChapterVerifyFixBranchesTest(_ChapterViewTestCase):
    """ApiChapterVerifyFixView 缺少章节分支"""

    def test_missing_chapter_id(self):
        resp = self._post(ApiChapterVerifyFixView, {'issues_text': '问题'})
        self.assertEqual(resp.status_code, 400)


# ========================================================================
# 章节拆分
# ========================================================================

class ChapterSplitViewTest(_ChapterViewTestCase):
    """ApiChapterSplitView — 标准 JSON 数组 + split_chapter 事件"""

    @patch('apps.chapter.views.get_llm_client')
    def test_split_emits_split_chapter_and_complete(self, mock_get):
        chapters = [
            {'chapter_number': 1, 'title': '上半', 'content': 'A'},
            {'chapter_number': 2, 'title': '下半', 'content': 'B'},
        ]
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='[{'),
            LLMResponse(type='json', data=chapters, raw_content='[...]'),
        ])

        events = _read_sse(self._post(
            ApiChapterSplitView, {'split_mode': 'word_count'},
            chapter_id=self.chapter.pk,
        ))

        self.assertEqual(
            [e['type'] for e in events],
            ['chunk', 'split_chapter', 'split_chapter', 'complete'],
        )
        self.assertEqual(events[1]['title'], '上半')
        self.assertEqual(events[-1]['split_chapters'], chapters)
        self.assertEqual(events[-1]['original']['chapter_id'], self.chapter.pk)

    @patch('apps.chapter.views.get_llm_client')
    def test_split_insufficient_chapters_returns_error(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=[{'chapter_number': 1, 'content': 'A'}], raw_content='[]'),
        ])

        events = _read_sse(self._post(ApiChapterSplitView, {}, chapter_id=self.chapter.pk))

        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('拆分结果不完整', events[-1]['message'])

    def test_split_published_returns_error(self):
        self.chapter.status = ChapterList.STATUS_PUBLISHED
        self.chapter.save()

        response = self._post(ApiChapterSplitView, {}, chapter_id=self.chapter.pk)

        self.assertFalse(json.loads(response.content)['success'])


class ChapterSplitViewBranchesTest(_ChapterViewTestCase):
    """ApiChapterSplitView 发布拦截 / plot 模式 / 结果异常分支"""

    def test_missing_chapter_id(self):
        resp = self._post(ApiChapterSplitView, {'split_mode': 'plot'})
        self.assertEqual(resp.status_code, 400)

    def test_published_rejected(self):
        self.chapter.status = ChapterList.STATUS_PUBLISHED
        self.chapter.save()
        resp = self._post(ApiChapterSplitView, {}, chapter_id=self.chapter.pk)
        data = json.loads(resp.content)
        self.assertFalse(data['success'])

    @patch('apps.chapter.views.get_llm_client')
    def test_plot_mode_success(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'chapters': [
                {'chapter_number': 1, 'title': '上半', 'content': 'A'},
                {'chapter_number': 2, 'title': '下半', 'content': 'B'},
            ]}, raw_content='{}'),
        ])
        events = _read_sse(self._post(
            ApiChapterSplitView, {'split_mode': 'plot'},
            chapter_id=self.chapter.pk,
        ))
        types = [e['type'] for e in events]
        self.assertEqual(types.count('split_chapter'), 2)
        self.assertEqual(types[-1], 'complete')

    @patch('apps.chapter.views.get_llm_client')
    def test_insufficient_split_result(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'chapters': []}, raw_content='{}'),
        ])
        events = _read_sse(self._post(ApiChapterSplitView, {}, chapter_id=self.chapter.pk))
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.chapter.views.get_llm_client')
    def test_stream_exception_emits_error(self, mock_get):
        client = _FakeLLMClient()
        client.stream_chain = MagicMock(side_effect=RuntimeError('boom'))
        mock_get.return_value = client
        events = _read_sse(self._post(ApiChapterSplitView, {}, chapter_id=self.chapter.pk))
        self.assertEqual(events[-1]['type'], 'error')


# ========================================================================
# 章节对话
# ========================================================================

class ChapterChatViewTest(_ChapterViewTestCase):
    """ApiChapterChatView — JSON 对话结果扁平返回"""

    @patch('apps.chapter.views.get_llm_client')
    def test_chat_flat_complete(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"response":'),
            LLMResponse(type='json', data={
                'response': '已按指令修改', 'content': '新正文', 'title': '新标题',
            }, raw_content='{...}'),
        ])

        events = _read_sse(self._post(
            ApiChapterChatView, {'message': '改写开头'},
            chapter_id=self.chapter.pk,
        ))

        self.assertEqual([e['type'] for e in events], ['chunk', 'complete'])
        self.assertEqual(events[-1]['response'], '已按指令修改')
        self.assertEqual(events[-1]['content'], '新正文')
        self.assertEqual(events[-1]['title'], '新标题')
        self.assertEqual(events[-1]['chapter_id'], self.chapter.pk)
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'chapter_chat')

    @patch('apps.chapter.views.get_llm_client')
    def test_chat_non_dict_falls_back_to_raw(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=None, raw_content='非 JSON 文本'),
        ])

        events = _read_sse(self._post(
            ApiChapterChatView, {'message': '你好'},
            chapter_id=self.chapter.pk,
        ))

        self.assertEqual(events[-1]['response'], '非 JSON 文本')
        self.assertEqual(events[-1]['content'], self.chapter.content)

    def test_chat_missing_message_returns_400(self):
        response = self._post(ApiChapterChatView, {}, chapter_id=self.chapter.pk)
        self.assertEqual(response.status_code, 400)


class ChapterChatViewBranchesTest(_ChapterViewTestCase):
    """ApiChapterChatView 校验与结果兼容分支"""

    def _chat(self, data, stream_items=None):
        # chapter_id 已移入 URL path：从 body 取出后作为 path 参数传入
        data = dict(data)
        chapter_id = data.pop('chapter_id', None) or self.chapter.pk
        with patch('apps.chapter.views.get_llm_client') as mock_get:
            mock_get.return_value = _FakeLLMClient(stream_items=stream_items or [])
            return _read_sse(self._post(ApiChapterChatView, data, chapter_id=chapter_id))

    def test_missing_chapter_id(self):
        resp = self._post(ApiChapterChatView, {'message': '你好'})
        self.assertEqual(resp.status_code, 400)

    def test_published_rejected(self):
        self.chapter.status = ChapterList.STATUS_PUBLISHED
        self.chapter.save()
        resp = self._post(
            ApiChapterChatView, {'message': '你好'},
            chapter_id=self.chapter.pk,
        )
        self.assertFalse(json.loads(resp.content)['success'])

    def test_message_too_long(self):
        resp = self._post(
            ApiChapterChatView, {'message': 'x' * (MAX_CHAT_MESSAGE_LENGTH + 1)},
            chapter_id=self.chapter.pk,
        )
        self.assertEqual(resp.status_code, 400)

    def test_history_json_string_not_list_becomes_empty(self):
        events = self._chat(
            {'chapter_id': self.chapter.pk, 'message': '你好', 'history': '{"a": 1}'},
            stream_items=[LLMResponse(type='json', data={'response': '好的'}, raw_content='{}')],
        )
        self.assertEqual(events[-1]['type'], 'complete')

    def test_history_invalid_json_falls_back(self):
        events = self._chat(
            {'chapter_id': self.chapter.pk, 'message': '你好', 'history': 'not-json{'},
            stream_items=[LLMResponse(type='json', data={'response': '好的'}, raw_content='{}')],
        )
        self.assertEqual(events[-1]['type'], 'complete')

    def test_history_truncated_to_recent(self):
        history = [{'role': 'user', 'content': str(i)} for i in range(MAX_CHAT_HISTORY_LENGTH + 5)]
        events = self._chat(
            {'chapter_id': self.chapter.pk, 'message': '你好', 'history': history},
            stream_items=[LLMResponse(type='json', data={'response': '好的'}, raw_content='{}')],
        )
        self.assertEqual(events[-1]['type'], 'complete')

    def test_non_dict_result_falls_back_to_raw_text(self):
        events = self._chat(
            {'chapter_id': self.chapter.pk, 'message': '你好'},
            stream_items=[LLMResponse(type='json', data=None, raw_content='纯文本回复')],
        )
        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['response'], '纯文本回复')
