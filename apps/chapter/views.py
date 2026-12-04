import json
from loguru import logger
from django.http import JsonResponse
from django.shortcuts import get_object_or_404

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.messages import SystemMessage, HumanMessage

from apps.project.base import BaseAPIView
from apps.chapter.models import ChapterList
from apps.volume.models import Volume
from apps.volume.services import VolumeService
from agent.llm_client import get_llm_client, ResponseFormat
from agent.llm_sse import llm_sse_response, ThinkStripper, VOLUME_TIMEOUT_MSG
from utils.constants import (
    MAX_VERIFY_FIX_LOOPS, MAX_CHAT_HISTORY_LENGTH,
    MAX_CONTENT_LENGTH,
)
from apps.chapter.prompts import (
    CHAPTER_OUTLINE_SYSTEM_PROMPT,
    CHAPTER_OUTLINE_USER_PROMPT,
    CHAPTER_AUDIT_SYSTEM_PROMPT,
    CHAPTER_AUDIT_USER_PROMPT,
    CHAPTER_VERIFY_FIX_SYSTEM_PROMPT,
    CHAPTER_VERIFY_FIX_USER_PROMPT,
    CHAPTER_SPLIT_SYSTEM_PROMPT,
    CHAPTER_SPLIT_BY_PLOT_USER_PROMPT,
    CHAPTER_SPLIT_USER_PROMPT,
    CHAPTER_CHAT_WRITE_SYSTEM_PROMPT,
    CHAPTER_CHAT_WRITE_USER_PROMPT,
)
from apps.chapter.schemas import (
    CHAPTER_AUDIT_SCHEMA,
    CHAPTER_BATCH_CHECK_SCHEMA,
    CHAPTER_BATCH_FIX_SCHEMA,
    CHAPTER_READER_REVIEW_SCHEMA,
    CHAPTER_SPLIT_SCHEMA,
    CHAPTER_CHAT_SCHEMA,
)
from apps.chapter.serializers import (
    ChapterGenerateSerializer,
    ChapterContentGenerateSerializer,
    ChapterContentSerializer,
    ChapterVerifyFixSerializer,
    ChapterSplitSerializer,
    ChapterCreateSerializer,
    ChapterUpdateSerializer,
    ChapterStatusSerializer,
    ChapterReorderSerializer,
    ChapterBatchCheckSerializer,
    ChapterBatchFixSerializer,
    ReaderReviewSerializer,
    ChapterChatSerializer,
    ChapterListSerializer,
    ChapterDetailSerializer,
)
from apps.chapter.services import (
    ChapterContextService,
    ChapterStateService,
    ChapterQualityService,
    ChapterPromptService,
    ChapterService,
    ChapterGenerationService,
    ChapterBatchService,
)

from apps.generation.models import GenerationTask
from apps.generation.services import GenerationTaskService


# ========== 基础视图类 ==========

class BaseChapterAPIView(BaseAPIView):
    """章节API基础类 - 继承项目基础类，仅保留章节接口的 HTTP 层工具方法"""

    def get_chapter_or_error(self, request, chapter_id=None):
        """获取章节对象，验证权限；返回 (chapter, error_response)

        `chapter_id` 统一从 URL path 取（RESTful：`/chapters/<cid>/...`）。
        """
        if chapter_id is None:
            chapter_id = self.kwargs.get('chapter_id')
        if not chapter_id:
            return None, JsonResponse({'success': False, 'message': '缺少chapter_id'}, status=400)
        try:
            return ChapterService.get_chapter(request.user, chapter_id), None
        except ChapterList.DoesNotExist:
            return None, JsonResponse({'success': False, 'message': '章节不存在'}, status=404)

    def reject_if_volume_busy(self, volume):
        """C4：任务运行期间该卷只读，拒绝该卷章节的一切写操作

        返回错误响应；可写返回 None。与 `Volume.is_locked`（定稿语义）不复用同一字段。
        """
        if GenerationTaskService.has_running_task(volume):
            return JsonResponse({
                'success': False,
                'message': '该卷正在生成中，暂时无法修改章节，请等待任务完成或先停止任务',
            }, status=400)
        return None

    def validate_data(self, serializer_class, data):
        """入参校验统一出口；返回 (validated_data, error_response)"""
        serializer = serializer_class(data=data)
        if not serializer.is_valid():
            return None, JsonResponse(
                {'success': False, 'message': self._first_error_message(serializer.errors)},
                status=400,
            )
        return serializer.validated_data, None

    @staticmethod
    def _first_error_message(errors):
        """从 DRF 校验错误中取出第一条可读文案"""
        if isinstance(errors, dict):
            for value in errors.values():
                message = BaseChapterAPIView._first_error_message(value)
                if message:
                    return message
            return '参数校验失败'
        if isinstance(errors, (list, tuple)):
            for item in errors:
                message = BaseChapterAPIView._first_error_message(item)
                if message:
                    return message
            return '参数校验失败'
        return str(errors)


class ApiChapterSummaryGenerateView(BaseChapterAPIView):
    """章节概述生成（异步任务）：卷级门禁 → 建任务 → 提交 Celery → 返回 task_id

    消费方式（12.5 定案）：章节侧只走 REST 轮询，进度 / 停止 / 重新发起统一走
    `apps.generation` 的任务接口。原「两阶段 SSE」实现按 C12 直接替换，不保留降级分支。
    """

    def post(self, request, project_id):
        data, err = self.validate_data(ChapterGenerateSerializer, request.data)
        if err:
            return err
        volume = get_object_or_404(
            Volume.objects.select_related('project'),
            pk=data['volume_id'],
            project__user=request.user,
        )
        project = volume.project

        # D2 门禁：只有锁定（定稿）的卷才能生成章节概述——
        # 锁定代表卷大纲定稿确认，此后章节构建以锁定内容为基准
        if not volume.is_locked:
            return JsonResponse({'success': False, 'message': '请先锁定卷后再生成章节概述'}, status=400)

        # D3 卷级门禁：卷 N 概述完成才能启动卷 N+1 的概述生成
        gate_error = ChapterGenerationService.check_previous_volumes_ready(volume)
        if gate_error:
            return JsonResponse({'success': False, 'message': gate_error}, status=400)

        # 概述缺口预检（章节数超限 / 已全部有正文等硬错误）
        prep = ChapterGenerationService.prepare_outline_context(volume)
        if prep['error']:
            return JsonResponse({'success': False, 'message': prep['error']}, status=400)
        if prep['skip_outline']:
            return JsonResponse({
                'success': False,
                'message': '该卷未设置章节数或概述已完整，无需生成概述',
            }, status=400)

        # 世界观取词口径（P3）：优先下游显式选定的大纲版本，否则回退卷版本绑定大纲
        outline_version_id = request.data.get('outline_version_id') or volume.volume_version.outline_id
        scope = {'outline_version_id': outline_version_id}
        try:
            task = GenerationTaskService.create_task(
                user=request.user, project=project,
                task_kind=GenerationTask.KIND_CHAPTER_SUMMARY,
                volume=volume,
                scope=scope,
                trace_id=getattr(request, 'trace_id', ''),
            )
        except ValueError as e:
            return JsonResponse({'success': False, 'message': str(e)}, status=400)

        GenerationTaskService.enqueue(task)
        task.refresh_from_db(fields=['status'])
        logger.info(f"[章节概述] 已提交任务 task_id={task.pk}, volume={volume.pk}")
        return JsonResponse({'success': True, 'task_id': task.pk, 'status': task.status})


class ApiChapterMultiContentGenerateView(BaseChapterAPIView):
    """生成多章正文（集合级异步任务）：卷 + 起止章节号 → 建任务 → 提交 Celery

    单章生成仍走 `POST /chapters/<cid>/content/generate/`（SSE 不变）；
    多章按 C13 / 5.4b 走 Celery 异步 + 轮询，单次 ≤ `MAX_CHAPTERS_PER_CONTENT_TASK` 章。
    """

    def post(self, request, project_id):
        data, err = self.validate_data(ChapterContentGenerateSerializer, request.data)
        if err:
            return err
        volume = get_object_or_404(
            Volume.objects.select_related('project'),
            pk=data['volume_id'],
            project__user=request.user,
        )
        project = volume.project
        start_chapter = data['start_chapter']
        end_chapter = data['end_chapter']

        # D2 门禁：只有锁定（定稿）的卷才能生成章节正文（与概述生成同口径）
        if not volume.is_locked:
            return JsonResponse({'success': False, 'message': '请先锁定卷后再生成章节正文'}, status=400)

        # D3 章级门禁：区间首章的前一章必须有正文
        gate_error = ChapterGenerationService.check_previous_chapter_ready(volume, start_chapter)
        if gate_error:
            return JsonResponse({'success': False, 'message': gate_error}, status=400)

        chapters = list(
            ChapterList.objects.filter(
                volume=volume,
                chapter_number__gte=start_chapter,
                chapter_number__lte=end_chapter,
            ).filter(is_deleted=False)
        )
        if not chapters:
            return JsonResponse({'success': False, 'message': '该范围内没有可生成的章节'}, status=400)

        # 世界观取词口径（P3）：优先下游显式选定的大纲版本，否则回退卷版本绑定大纲
        outline_version_id = request.data.get('outline_version_id') or volume.volume_version.outline_id
        try:
            task = GenerationTaskService.create_task(
                user=request.user, project=project,
                task_kind=GenerationTask.KIND_CHAPTER_CONTENT,
                volume=volume,
                scope={
                    'start_chapter': start_chapter,
                    'end_chapter': end_chapter,
                    'outline_version_id': outline_version_id,
                },
                trace_id=getattr(request, 'trace_id', ''),
            )
        except ValueError as e:
            return JsonResponse({'success': False, 'message': str(e)}, status=400)

        GenerationTaskService.enqueue(task)
        task.refresh_from_db(fields=['status'])
        logger.info(
            f"[章节正文] 已提交任务 task_id={task.pk}, volume={volume.pk}, "
            f"{start_chapter}-{end_chapter}"
        )
        return JsonResponse({'success': True, 'task_id': task.pk, 'status': task.status})


# ========== 批量章节校验与修复 ==========

class ApiChapterBatchVerifyView(BaseChapterAPIView):
    """批量章节校验：每批10章核心，前后各扩展3章上下文"""

    BATCH_SIZE = ChapterBatchService.BATCH_SIZE   # 每批核心校验章节数
    OVERLAP = ChapterBatchService.OVERLAP         # 前后扩展上下文章节数

    def post(self, request, project_id):
        data, err = self.validate_data(ChapterBatchCheckSerializer, request.data)
        if err:
            return err
        start_chapter = data['start_chapter']
        end_chapter = data['end_chapter']

        try:
            volume = Volume.objects.get(id=data['volume_id'], project_id=project_id)
        except Volume.DoesNotExist:
            return JsonResponse({'success': False, 'message': '卷不存在'}, status=404)

        ok, message, prep = ChapterBatchService.prepare_batch_check(volume, start_chapter, end_chapter)
        if not ok:
            return JsonResponse({'success': False, 'message': message}, status=400)

        context_start = prep['context_start']
        context_end = prep['context_end']
        chapters_text = prep['chapters_text']

        def stream():
            try:
                # 取词 + 渲染直接引用本 app 的 prompts 常量
                batch_check_vars = ChapterPromptService.build_batch_check_vars(
                    volume, prep['context_before'], prep['main_chapters'], prep['context_after'],
                    context_start, context_end, start_chapter, end_chapter, chapters_text,
                )
                batch_check_system, batch_check_user = ChapterPromptService.render_batch_check_prompts(
                    batch_check_vars
                )
                messages = [
                    SystemMessage(content=batch_check_system),
                    HumanMessage(content=batch_check_user),
                ]

                check_client = get_llm_client(
                    user=request.user, scene="chapter_scoring", project=volume.project,
                    response_format=ResponseFormat.JSON,
                    json_schema=CHAPTER_BATCH_CHECK_SCHEMA,
                    task_type="batch_chapter_check",
                )
                result = check_client.invoke(messages)
                check_data = result.data

                if not check_data or not isinstance(check_data, dict):
                    yield self.sse_event('error', {'message': '校验结果解析失败'})
                    return

                # 扁平结构（D18 / P45）：结构化结果直接平铺到事件顶层
                yield self.sse_event('check_result', {
                    **check_data,
                    'context_range': [context_start, context_end],
                    'main_range': [start_chapter, end_chapter],
                })

                yield self.sse_event('complete', {'message': '校验完成'})

            except Exception as e:
                logger.error(f"批量章节校验失败: {e}")
                yield self.sse_event('error', {'message': f'校验失败: {str(e)}'})

        return self.sse_response(stream)


class ApiChapterBatchFixView(BaseChapterAPIView):
    """批量章节修复：根据校验问题列表修复章节"""

    def post(self, request, project_id):
        data, err = self.validate_data(ChapterBatchFixSerializer, request.data)
        if err:
            return err
        issues = data['issues']

        try:
            volume = Volume.objects.get(id=data['volume_id'], project_id=project_id)
        except Volume.DoesNotExist:
            return JsonResponse({'success': False, 'message': '卷不存在'}, status=404)

        ok, message, prep = ChapterBatchService.prepare_batch_fix(volume, issues)
        if not ok:
            return JsonResponse({'success': False, 'message': message}, status=400)

        chapters_text = prep['chapters_text']
        issues_text = prep['issues_text']
        original_chapters = prep['original_chapters']

        def stream():
            try:
                # 取词 + 渲染直接引用本 app 的 prompts 常量
                batch_fix_vars = ChapterPromptService.build_batch_fix_vars(
                    volume, chapters_text, issues_text,
                )
                batch_fix_system, batch_fix_user = ChapterPromptService.render_batch_fix_prompts(
                    batch_fix_vars
                )
                messages = [
                    SystemMessage(content=batch_fix_system),
                    HumanMessage(content=batch_fix_user),
                ]

                fix_client = get_llm_client(
                    user=request.user, scene="chapter_scoring", project=volume.project,
                    response_format=ResponseFormat.JSON,
                    json_schema=CHAPTER_BATCH_FIX_SCHEMA,
                    task_type="batch_chapter_fix",
                )
                result = fix_client.invoke(messages)
                fix_data = result.data

                if not fix_data or not isinstance(fix_data, (list, dict)):
                    yield self.sse_event('error', {'message': '修复结果解析失败'})
                    return

                # 统一转为列表
                fixed_chapters = fix_data if isinstance(fix_data, list) else fix_data.get('chapters', [fix_data])

                # 构建对比数据
                compare_data = []
                for fc in fixed_chapters:
                    cn = fc.get('chapter_number')
                    if cn is None:
                        continue
                    orig = original_chapters.get(cn, {})
                    compare_data.append({
                        'chapter_number': cn,
                        'chapter_id': orig.get('id'),
                        'original_title': orig.get('title', ''),
                        'original_content': orig.get('content', ''),
                        'modified_title': fc.get('title', orig.get('title', '')),
                        'modified_content': fc.get('content', ''),
                    })

                yield self.sse_event('fix_complete', {
                    'fixed_count': len(compare_data),
                    'compare_data': compare_data,
                })

                yield self.sse_event('complete', {'message': f'修复完成，共{len(compare_data)}章'})

            except Exception as e:
                logger.error(f"批量章节修复失败: {e}")
                yield self.sse_event('error', {'message': f'修复失败: {str(e)}'})

        return self.sse_response(stream)


class ApiChapterContentGenerateView(BaseChapterAPIView):
    """单章正文生成（SSE）：初稿流式生成 → 质量闭环 → 定稿保存 → 角色状态提取"""

    def post(self, request, project_id, chapter_id=None):
        data, err = self.validate_data(ChapterContentSerializer, request.data)
        if err:
            return err
        reference_chapter_id = data.get('reference_chapter_id')

        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        # 内容长度校验
        if chapter.content and len(chapter.content) >= MAX_CONTENT_LENGTH:
            return JsonResponse({'success': False, 'message': f'章节内容已达上限{MAX_CONTENT_LENGTH}字'}, status=400)

        project = chapter.volume.project
        volume = chapter.volume

        # C4：任务运行期间该卷只读
        busy = self.reject_if_volume_busy(volume)
        if busy:
            return busy

        # 上一章完整内容（reference）
        reference_context = ""
        if reference_chapter_id:
            ref_chapter = get_object_or_404(ChapterList, pk=reference_chapter_id, volume__project__user=request.user)
            reference_context = ref_chapter.content or ""
        elif chapter.chapter_number > 1:
            prev_chapter = ChapterList.objects.filter(
                volume=volume,
                chapter_number=chapter.chapter_number - 1,
                status=ChapterList.STATUS_DRAFT,
            ).first()
            if prev_chapter and prev_chapter.content:
                reference_context = prev_chapter.content

        # 世界观取词口径（P3）：优先下游显式选定的大纲版本，否则回退卷版本绑定大纲
        outline_version_id = request.data.get('outline_version_id') or volume.volume_version.outline_id
        # 构建与逐章生成一致的 prompt（取词 + 渲染直接引用本 app 的 prompts 常量）
        content_vars = ChapterPromptService.build_content_prompt_vars(
            project, volume,
            {
                'chapter_number': chapter.chapter_number,
                'title': chapter.title,
                'summary': chapter.summary,
            },
            reference_context=reference_context,
            outline_version_id=outline_version_id,
        )
        content_vars['worldview'], content_vars['characters'], content_vars['volume_outline'] = \
            ChapterContextService.get_cornerstone_context(
                project, volume, outline_version_id=outline_version_id
            )
        system_text, user_text = ChapterPromptService.render_content_prompts(content_vars)

        # 额外上下文（写作参考等）
        worldview_ctx, characters_ctx, extra_context = self.get_knowledge_context_for_chapter(
            project, chapter,
            outline_version_id=outline_version_id,
            volume_version_id=volume.volume_version_id,
        )
        if extra_context:
            user_text += f"\n\n【额外写作参考】\n{extra_context}"

        def stream():
            """初稿流式生成 → 质量闭环（审核/修复/复验）→ 定稿保存 → 角色状态提取"""
            chapter_info = {
                'chapter_number': chapter.chapter_number,
                'title': chapter.title,
                'summary': chapter.summary,
            }

            # --- 阶段1：流式生成初稿（纯文本，chunk 直接推给前端） ---
            content_parts = []
            final_text = ''
            try:
                client = get_llm_client(
                    user=request.user, scene="chapter_content_generate", project=project,
                    response_format=ResponseFormat.TEXT, task_type='chapter_content_generate',
                )
                logger.info(f"单章生成 max_tokens={client.config.params.get('max_tokens')}, model={client.model}")
                stripper = ThinkStripper()
                for item in client.stream(
                    [SystemMessage(content=system_text), HumanMessage(content=user_text)],
                    response_format=ResponseFormat.TEXT,
                ):
                    if item.type == 'chunk':
                        visible = stripper.feed(item.data or '')
                        if visible:
                            content_parts.append(visible)
                            yield self.sse_event('chunk', {'content': visible})
                    elif isinstance(item.data, str):
                        final_text = item.data
                tail = stripper.flush()
                if tail:
                    content_parts.append(tail)
                    yield self.sse_event('chunk', {'content': tail})
            except Exception as e:
                logger.error(f"单章正文生成失败: {e}")
                yield self.sse_event('error', {'message': '章节内容生成失败，请稍后重试'})
                return

            content = ''.join(content_parts).strip() or final_text.strip()
            if not content:
                yield self.sse_event('error', {'message': '生成的章节内容为空'})
                return

            # --- 阶段2：质量闭环（审核 → 修复 → 全文复验），期间以 status 告知进度 ---
            yield self.sse_event('status', {'message': '正在审核章节质量…'})
            content, score_info = ChapterQualityService.auto_verify_fix_loop(
                volume, content, chapter_info,
                max_loops=MAX_VERIFY_FIX_LOOPS,
                user=request.user, project=project,
                min_words=project.min_words_per_chapter,
                system_text=system_text,
            )

            # --- 阶段3：定稿保存（同步重建向量索引） ---
            try:
                word_count = ChapterGenerationService.save_generated_content(chapter, content)
            except Exception as e:
                logger.error(f"单章定稿保存失败: {e}")
                yield self.sse_event('error', {'message': '章节保存失败，请稍后重试'})
                return

            # --- 阶段4：定稿后提取角色状态（非致命） ---
            yield self.sse_event('status', {'message': '正在提取角色状态…'})
            try:
                ChapterStateService.extract_and_update_character_states(
                    project, content, request.user, chapter=chapter,
                )
            except Exception as e:
                logger.warning(f"单章角色状态提取失败（非致命）: {e}")

            # complete 携带最终正文（可能已被闭环修复），前端以此为准覆盖累积文本
            need_fix, reason = ChapterQualityService.should_fix(score_info)
            yield self.sse_event('complete', {
                'content': content,
                'word_count': word_count,
                'average': score_info.get('average'),
                'low_dimensions': score_info.get('low_dimensions') or [],
                'score_failed': bool(score_info.get('score_failed')),
                'quality_passed': not need_fix,
                'quality_reason': reason,
            })

        return self.sse_response(stream)



class ApiChapterVerifyView(BaseChapterAPIView):
    """单章审核 - 一次调用同时产出「问题清单 + 五维评分 + 扣分原因」"""

    def post(self, request, project_id, chapter_id=None):
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        volume = chapter.volume

        prev_chapter = ChapterList.objects.filter(
            volume=volume,
            chapter_number=chapter.chapter_number - 1,
            is_deleted=False
        ).first()
        prev_content = prev_chapter.content if prev_chapter else ""

        input_vars = ChapterQualityService.build_audit_input_vars(
            volume, chapter.chapter_number, chapter.title,
            chapter.content or '', prev_content=prev_content,
        )

        client = get_llm_client(
            user=request.user, scene="chapter_verify", project=volume.project,
            response_format=ResponseFormat.JSON, json_schema=CHAPTER_AUDIT_SCHEMA,
            task_type='chapter_verify',
        )
        # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
        prompt = ChatPromptTemplate.from_messages([
            ("system", CHAPTER_AUDIT_SYSTEM_PROMPT),
            ("human", CHAPTER_AUDIT_USER_PROMPT),
        ])
        chain = prompt | client.runnable

        def _build_audit(item):
            """审核结果归一化为 {issues, scores, average, low_dimensions} 扁平返回"""
            data = item.data if isinstance(item.data, dict) else {}
            normalized = ChapterQualityService._normalize_audit(data)
            return {
                'issues': normalized['issues'],
                'scores': normalized['scores'],
                'average': normalized['average'],
                'low_dimensions': normalized['low_dimensions'],
            }

        # 审核输出为 JSON，原始流对用户无意义，故不推送 chunk
        return llm_sse_response(
            client,
            chain=chain,
            input_vars=input_vars,
            response_format=ResponseFormat.JSON,
            timeout=600,
            error_msg='章节校验失败，请稍后重试',
            emit_raw=False,
            post_process=_build_audit,
        )


class ApiChapterVerifyFixView(BaseChapterAPIView):
    """章节校验修复 - 根据选中的校验问题+用户意见，流式生成修复后的内容"""

    def post(self, request, project_id, chapter_id=None):
        data, err = self.validate_data(ChapterVerifyFixSerializer, request.data)
        if err:
            return err
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        volume = chapter.volume
        # 统一取词（D2）：有 plan 派生 Markdown，无 plan 回落 content / summary
        volume_outline = VolumeService.outline_text(volume)
        issues_text = data['issues_text']

        input_vars = {
            "volume_title": volume.title,
            "volume_summary": volume.summary,
            "volume_outline": volume_outline,
            "chapter_number": chapter.chapter_number,
            "chapter_title": chapter.title,
            "chapter_content": chapter.content or '',
            "issues_text": issues_text,
        }

        client = get_llm_client(
            user=request.user, scene="chapter_verify", project=volume.project,
            response_format=ResponseFormat.TEXT, task_type='chapter_verify_fix',
        )
        # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
        prompt = ChatPromptTemplate.from_messages([
            ("system", CHAPTER_VERIFY_FIX_SYSTEM_PROMPT),
            ("human", CHAPTER_VERIFY_FIX_USER_PROMPT),
        ])
        chain = prompt | client.runnable

        return llm_sse_response(
            client,
            chain=chain,
            input_vars=input_vars,
            response_format=ResponseFormat.TEXT,
            timeout=600,
            error_msg='章节修复失败，请稍后重试',
        )


class ApiChapterSplitView(BaseChapterAPIView):
    """章节拆分 - 流式响应，返回拆分对比数据，不自动保存"""

    def post(self, request, project_id, chapter_id=None):
        data, err = self.validate_data(ChapterSplitSerializer, request.data)
        if err:
            return err
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        if chapter.status == ChapterList.STATUS_PUBLISHED:
            return JsonResponse({'success': False, 'message': '已发布章节不能拆分'})

        split_mode = data['split_mode']

        volume = chapter.volume
        # 统一取词（D2）：有 plan 派生 Markdown，无 plan 回落 content / summary
        volume_outline = VolumeService.outline_text(volume)
        original_content = chapter.content or ""
        original_title = chapter.title or ""

        input_vars = {
            "volume_outline": volume_outline,
            "volume_title": volume.title,
            "volume_summary": volume.summary,
            "chapter_number": chapter.chapter_number,
            "chapter_title": chapter.title,
            "chapter_content": chapter.content,
            "next_chapter_number": chapter.chapter_number + 1,
        }

        client = get_llm_client(
            user=request.user, scene="chapter_split", project=volume.project,
            response_format=ResponseFormat.JSON, json_schema=CHAPTER_SPLIT_SCHEMA,
            task_type='chapter_split',
        )

        # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
        if split_mode == 'plot':
            split_system_prompt = CHAPTER_SPLIT_SYSTEM_PROMPT
            split_user_prompt = CHAPTER_SPLIT_BY_PLOT_USER_PROMPT
        else:
            split_system_prompt = CHAPTER_SPLIT_SYSTEM_PROMPT
            split_user_prompt = CHAPTER_SPLIT_USER_PROMPT
        prompt = ChatPromptTemplate.from_messages([
            ("system", split_system_prompt),
            ("human", split_user_prompt),
        ])
        chain = prompt | client.runnable

        def generate():
            split_chapters = []
            final_item = None
            try:
                # 统一封装层负责 JSON 提取 / 截断检测 / 重试 / token 记录
                for item in client.stream_chain(chain, input_vars):
                    if item.type == 'chunk':
                        yield self.sse_event('chunk', {'content': item.data or ''})
                        continue
                    final_item = item

                chapters = final_item.data if final_item else None
                if isinstance(chapters, dict):
                    chapters = chapters.get('chapters') or []
                if isinstance(chapters, list):
                    split_chapters = [c for c in chapters if isinstance(c, dict)]

                if len(split_chapters) < 2:
                    yield self.sse_event('error', {'message': '拆分结果不完整，请重试'})
                    return

                for chap_data in split_chapters:
                    yield self.sse_event('split_chapter', chap_data)

                yield self.sse_event('complete', {
                    'original': {
                        'chapter_id': chapter.pk,
                        'chapter_number': chapter.chapter_number,
                        'title': original_title,
                        'content': original_content,
                    },
                    'split_chapters': split_chapters,
                })
            except Exception as e:
                logger.error(f"流式拆分章节失败: {e}")
                yield self.sse_event('error', {'message': str(e)})

        return self.sse_response(generate)


class ApiChapterStatusView(BaseChapterAPIView):
    """章节状态操作：发布、归档、锁定/解锁、软删除、恢复"""

    def post(self, request, project_id, chapter_id=None):
        data, err = self.validate_data(ChapterStatusSerializer, request.data)
        if err:
            return err
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        # C4：任务运行期间该卷只读
        busy = self.reject_if_volume_busy(chapter.volume)
        if busy:
            return busy

        ok, message, payload = ChapterService.apply_status_action(chapter, data['action'])
        if not ok:
            return JsonResponse({'success': False, 'message': message})
        return JsonResponse({'success': True, **payload})


class ApiChapterListView(BaseChapterAPIView):
    """按卷加载章节列表（不含正文内容，减少传输量）：GET /chapters/?volume_id=<vid>"""

    def get(self, request, project_id):
        volume_id = request.query_params.get('volume_id')
        if not volume_id:
            return JsonResponse({'success': False, 'message': '缺少volume_id'}, status=400)

        volume = get_object_or_404(Volume, pk=volume_id, project__user=request.user)

        chapters = ChapterListSerializer(
            ChapterService.get_volume_chapters(volume), many=True,
        ).data

        return JsonResponse({
            'success': True,
            'chapters': chapters,
        })


class ApiChapterCreateView(ApiChapterListView):
    """新建章节（拆分产生的新章节）：POST /chapters/

    与 `ApiChapterListView` 共用集合路由 `/chapters/`，故继承其 `get`。
    """

    def post(self, request, project_id):
        data, err = self.validate_data(ChapterCreateSerializer, request.data)
        if err:
            return err

        volume = get_object_or_404(
            Volume.objects.select_related('project'),
            pk=data['volume_id'],
            project__user=request.user
        )

        # C4：任务运行期间该卷只读
        busy = self.reject_if_volume_busy(volume)
        if busy:
            return busy

        chapter = ChapterService.create_chapter(
            volume, data['chapter_number'], data['title'], data['content'],
        )

        return JsonResponse({'success': True, 'chapter': ChapterDetailSerializer(chapter).data})


class ApiChapterDetailView(BaseChapterAPIView):
    """单个章节：GET 详情（含正文）/ PATCH 更新 / DELETE 永久删除"""

    def get(self, request, project_id, chapter_id=None):
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        return JsonResponse({
            'success': True,
            'chapter': ChapterDetailSerializer(chapter).data,
        })

    def patch(self, request, project_id, chapter_id=None):
        data, err = self.validate_data(ChapterUpdateSerializer, request.data)
        if err:
            return err
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        if chapter.status == ChapterList.STATUS_PUBLISHED:
            return JsonResponse({'success': False, 'message': '已发布章节不能修改'})

        if chapter.state == ChapterList.STATE_LOCKED:
            return JsonResponse({'success': False, 'message': '章节已锁定，无法修改'})

        if chapter.is_deleted:
            return JsonResponse({'success': False, 'message': '章节已删除，无法修改'})

        # C4：任务运行期间该卷只读
        busy = self.reject_if_volume_busy(chapter.volume)
        if busy:
            return busy

        ChapterService.update_chapter(
            chapter,
            title=data.get('title'),
            summary=data.get('summary'),
            content=data.get('content'),
        )

        return JsonResponse({'success': True, 'chapter': ChapterDetailSerializer(chapter).data})

    def delete(self, request, project_id, chapter_id=None):
        """永久删除章节（需确认标题，confirm_title 走 query string）"""
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        confirm_title = request.query_params.get('confirm_title') or request.data.get('confirm_title')
        if confirm_title != chapter.title:
            return JsonResponse({'success': False, 'message': '确认标题不匹配'}, status=400)

        # C4：任务运行期间该卷只读
        busy = self.reject_if_volume_busy(chapter.volume)
        if busy:
            return busy

        ChapterService.hard_delete(chapter)

        return JsonResponse({'success': True})


class ApiChapterChatView(BaseChapterAPIView):
    """章节对话写作 - 流式响应，返回修改前后对比，不再自动保存"""

    def _build_chat_context(self, chapter, current_title=None, current_content=None, current_summary=None):
        """构建对话上下文，支持前端传入的当前内容覆盖数据库"""
        volume = chapter.volume
        # 统一取词（D2）：有 plan 派生 Markdown，无 plan 回落 content / summary
        volume_outline = VolumeService.outline_text(volume)

        chapter_title = current_title or chapter.title or "未命名章节"
        chapter_content = current_content or chapter.content or ""
        chapter_summary = current_summary or chapter.summary or ""

        prev_chapter_tail, next_chapter_summary = ChapterContextService.get_adjacent_context(chapter)

        return chapter_title, chapter_content, chapter_summary, volume, volume_outline, prev_chapter_tail, next_chapter_summary

    def post(self, request, project_id, chapter_id=None):
        data, err = self.validate_data(ChapterChatSerializer, request.data)
        if err:
            return err
        chapter, err = self.get_chapter_or_error(request, chapter_id)
        if err:
            return err

        if chapter.status == ChapterList.STATUS_PUBLISHED:
            return JsonResponse({'success': False, 'message': '已发布章节不能对话修改'})

        user_message = data['message']

        # 校验聊天历史格式
        chat_history_raw = request.data.get('history', [])
        try:
            chat_history = chat_history_raw if isinstance(chat_history_raw, list) else json.loads(chat_history_raw)
            if not isinstance(chat_history, list):
                chat_history = []
            # 过滤无效条目，确保每条都有 role 和 content
            chat_history = [
                msg for msg in chat_history
                if isinstance(msg, dict) and 'role' in msg and 'content' in msg
            ]
        except (json.JSONDecodeError, TypeError):
            chat_history = []

        # 限制聊天历史长度，只保留最近的消息
        if len(chat_history) > MAX_CHAT_HISTORY_LENGTH:
            chat_history = chat_history[-MAX_CHAT_HISTORY_LENGTH:]

        # 获取前端传入的当前内容（弹窗模式下使用修改后的内容继续对话）
        chapter_title, chapter_content, chapter_summary, volume, volume_outline, prev_chapter_tail, next_chapter_summary = \
            self._build_chat_context(
                chapter,
                data.get('current_title'),
                data.get('current_content'),
                data.get('current_summary'),
            )

        # 记录原始数据（用于对比展示）
        original_title = chapter.title or "未命名章节"
        original_content = chapter.content or ""

        history_str = "\n".join([f"{msg['role']}: {msg['content']}" for msg in chat_history])

        input_vars = {
            "volume_title": volume.title,
            "volume_summary": volume.summary,
            "volume_outline": volume_outline,
            "chapter_number": chapter.chapter_number,
            "chapter_title": chapter_title,
            "chapter_summary": chapter_summary,
            "chapter_content": chapter_content,
            "prev_chapter_tail": prev_chapter_tail,
            "next_chapter_summary": next_chapter_summary,
            "history": history_str,
            "user_message": user_message,
        }

        client = get_llm_client(
            user=request.user, scene="default", project=chapter.volume.project,
            response_format=ResponseFormat.JSON, task_type='chapter_chat',
            json_schema=CHAPTER_CHAT_SCHEMA,
        )
        # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
        chat_prompt = ChatPromptTemplate.from_messages([
            ("system", CHAPTER_CHAT_WRITE_SYSTEM_PROMPT),
            ("human", CHAPTER_CHAT_WRITE_USER_PROMPT),
        ])
        chain = chat_prompt | client.runnable

        def _build_chat_result(item):
            """封装层已解析出 JSON 对象，组装扁平 complete 数据"""
            parsed = item.data
            if not isinstance(parsed, dict):
                # 兼容非 JSON 输出：直接把原文作为回复
                return {
                    'response': item.raw_content,
                    'content': chapter_content,
                    'title': chapter_title,
                    'original_content': original_content,
                    'original_title': original_title,
                    'chapter_id': chapter.pk,
                    'chapter_number': chapter.chapter_number,
                }

            response_text = parsed.get('response', '')
            new_content = parsed.get('content', '')
            new_title = parsed.get('title', '')
            return {
                'response': response_text,
                'content': new_content if new_content else chapter_content,
                'title': new_title if new_title else chapter_title,
                'original_content': original_content,
                'original_title': original_title,
                'chapter_id': chapter.pk,
                'chapter_number': chapter.chapter_number,
            }

        return llm_sse_response(
            client,
            chain=chain,
            input_vars=input_vars,
            response_format=ResponseFormat.JSON,
            timeout=600,
            error_msg='AI对话写作失败，请稍后重试',
            post_process=_build_chat_result,
        )


class ApiChapterReorderView(BaseChapterAPIView):
    """重新排列卷内章节序号"""
    def post(self, request, project_id):
        data, err = self.validate_data(ChapterReorderSerializer, request.data)
        if err:
            return err

        volume = get_object_or_404(
            Volume,
            pk=data['volume_id'],
            project__user=request.user
        )

        # C4：任务运行期间该卷只读
        busy = self.reject_if_volume_busy(volume)
        if busy:
            return busy

        chapters_count = ChapterService.reorder_chapters(volume)

        return JsonResponse({'success': True, 'chapters_count': chapters_count})


class ApiChapterReaderReviewView(BaseChapterAPIView):
    """读者模式审阅：每10章一批，重叠3章，以读者视角评估"""

    BATCH_SIZE = ChapterBatchService.BATCH_SIZE   # 每批审阅章节数
    OVERLAP = ChapterBatchService.OVERLAP         # 重叠章节数

    def post(self, request, project_id):
        data, err = self.validate_data(ReaderReviewSerializer, request.data)
        if err:
            return err

        try:
            volume = Volume.objects.get(id=data['volume_id'], project_id=project_id)
        except Volume.DoesNotExist:
            return JsonResponse({'success': False, 'message': '卷不存在'}, status=404)

        project = volume.project

        review_client = get_llm_client(
            user=request.user, scene="chapter_scoring", project=project,
            response_format=ResponseFormat.JSON, task_type="reader_review",
            json_schema=CHAPTER_READER_REVIEW_SCHEMA,
        )

        ok, message, chapters = ChapterBatchService.prepare_reader_review(volume)
        if not ok:
            return JsonResponse({'success': False, 'message': message}, status=400)

        total = len(chapters)

        def stream():
            all_reviews = []
            batch_idx = 0
            start = 0

            while start < total:
                # 本批次实际审阅范围
                batch_end = min(start + self.BATCH_SIZE, total)
                batch_chapters = chapters[start:batch_end]

                # 重叠章节：下一批次的 OVERLAP 章在本批次中也审阅
                overlap_start = max(0, start - self.OVERLAP)
                overlap_before = chapters[overlap_start:start] if start > 0 else []

                overlap_count = len(overlap_before)
                review_chapters = overlap_before + batch_chapters

                batch_idx += 1
                total_batches = (total + self.BATCH_SIZE - self.OVERLAP - 1) // (self.BATCH_SIZE - self.OVERLAP)

                yield self.sse_event('status', {
                    'current': batch_idx,
                    'total': max(total_batches, 1),
                    'chapters': f'第{review_chapters[0].chapter_number}-{review_chapters[-1].chapter_number}章',
                    'message': f'正在审阅第{batch_idx}批...',
                })

                # 构建章节文本
                chapters_text = "\n\n".join([
                    f"=== 第{ch.chapter_number}章 {ch.title or ''} ===\n{ch.content[:4000]}"
                    for ch in review_chapters
                ])

                try:
                    # 取词 + 渲染直接引用本 app 的 prompts 常量
                    reader_review_vars = ChapterPromptService.build_reader_review_vars(
                        volume, review_chapters, overlap_count, chapters_text,
                    )
                    reader_review_system, reader_review_user = ChapterPromptService.render_reader_review_prompts(
                        reader_review_vars
                    )
                    messages = [
                        SystemMessage(content=reader_review_system),
                        HumanMessage(content=reader_review_user),
                    ]
                    result = review_client.invoke(messages)
                    review_data = result.data

                    if review_data and isinstance(review_data, dict):
                        review_data['batch'] = batch_idx
                        review_data['chapter_range'] = [
                            review_chapters[0].chapter_number,
                            review_chapters[-1].chapter_number
                        ]
                        all_reviews.append(review_data)

                        yield self.sse_event('review', {
                            'batch': batch_idx,
                            'review': review_data,
                        })
                    else:
                        logger.warning(f"第{batch_idx}批审阅解析失败")
                        yield self.sse_event('review', {
                            'batch': batch_idx,
                            'error': '审阅结果解析失败',
                        })

                except Exception as e:
                    logger.error(f"第{batch_idx}批审阅失败: {e}")
                    yield self.sse_event('review', {
                        'batch': batch_idx,
                        'error': str(e),
                    })

                # 下一批从 (start + BATCH_SIZE - OVERLAP) 开始
                start = start + self.BATCH_SIZE - self.OVERLAP
                if start < 0:
                    start = 0

            yield self.sse_event('complete', {
                'total_batches': len(all_reviews),
                'all_reviews': all_reviews,
            })

        return self.sse_response(stream)
