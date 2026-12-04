"""
Volume views - 卷相关视图
"""
import json
import math
import time
from datetime import timedelta
from loguru import logger
from django.http import JsonResponse, StreamingHttpResponse
from django.db import close_old_connections
from django.shortcuts import get_object_or_404
from django.utils import timezone
from langchain_core.prompts import ChatPromptTemplate

from apps.project.base import BaseAPIView
from apps.project.models import ProjectList
from apps.project.utils import build_length_target_hint
from apps.outline.models import Outline
from apps.chapter.models import ChapterList
from apps.chapter.services import ChapterService
from apps.volume.models import Volume, VolumeVersion
from apps.volume.services import (
    VolumeService, derive_chapter_budget, validate_finalized_plan, validate_plan_patch_data,
    validate_volume_structure, validate_volume_split, StaleVolumeError,
)
from apps.volume.schemas import (
    VOLUME_CHAT_SCHEMA, VOLUME_PLAN_SCHEMA, VOLUME_QUALITY_EVAL_SCHEMA,
    VOLUME_SPLIT_SCHEMA, VOLUME_STRUCTURE_SCHEMA,
)
from utils.constants import (
    MAX_CHAPTERS_PER_VOLUME, MIN_CHAPTERS_PER_VOLUME, MAX_CHAPTERS_PER_STORY_ARC,
    DELETION_GRACE_DAYS,
)
from apps.worldview.services import restore_volume_version, soft_delete_volume_version
from agent.llm_client import get_llm_client, ResponseFormat
from agent.llm_sse import llm_sse_response, VOLUME_TIMEOUT_MSG
from apps.volume.prompts import (
    VOLUME_CHAT_USER_PROMPT,
    VOLUME_DETAIL_SYSTEM_PROMPT,
    VOLUME_DETAIL_USER_PROMPT,
    VOLUME_QUALITY_EVAL_SYSTEM_PROMPT,
    VOLUME_QUALITY_EVAL_USER_PROMPT,
    VOLUME_SINGLE_OPTIMIZE_SYSTEM_PROMPT,
    VOLUME_SINGLE_OPTIMIZE_USER_PROMPT,
    VOLUME_STRUCTURE_SYSTEM_PROMPT,
    VOLUME_STRUCTURE_USER_PROMPT,
    VOLUME_SPLIT_SYSTEM_PROMPT,
    VOLUME_SPLIT_USER_PROMPT,
    build_volume_chat_system_prompt,
)


# ========== 基础视图类 ==========

class BaseVolumeAPIView(BaseAPIView):
    """卷API基础类 - 继承项目基础类"""

    @staticmethod
    def calc_chapter_range(project, volume, chapter_count):
        """按卷号推算全书统一章节范围（第 start 章 ~ 第 end 章）"""
        before_count = sum(
            Volume.objects.filter(
                volume_version=volume.volume_version,
                volume_number__lt=volume.volume_number,
            ).values_list('chapter_count', flat=True)
        )
        start_chapter = (before_count or 0) + 1
        return start_chapter, start_chapter + max(chapter_count, 1) - 1

    @staticmethod
    def format_chapter_budget(estimate, budget_min, budget_max):
        """拼装 Phase 2 的「定稿章数」提示词片段（在预估区间内按剧情敲定）

        有预估区间（Phase 1 落库的 ±20%）→ 给出可浮动范围；无预估（手工新建的空白卷）
        → 退化为固定章数、不做区间约束（与 `validate_finalized_plan` 同口径）。
        """
        if budget_min and budget_max and budget_min < budget_max:
            return f'可在 {budget_min}~{budget_max} 章之间按剧情定稿（预估 {estimate} 章）'
        return f'按 {estimate} 章定稿'

    @staticmethod
    def validate_finalized(volume, start_chapter):
        """按本卷的预估区间组装定稿校验闭包（供 `post_validate` 使用）"""
        def _validate(data):
            return validate_finalized_plan(
                data, start_chapter,
                volume.chapter_budget_min, volume.chapter_budget_max,
            )
        return _validate

    @staticmethod
    def format_previous_volume_context(volume):
        """拼装前情提要文本（上一卷摘要 + 内容节选）

        节选固定截断 500 字，故**强制 markdown**（RV14）：JSON 被截断会产出
        半截非法结构，LLM 无法解析。
        """
        excerpt = VolumeService.outline_text(volume)[:500]
        return (
            f'前情提要：第{volume.volume_number}卷「{volume.title}」\n'
            f'摘要：{volume.summary or "（无）"}\n'
            f'内容节选：{excerpt or "（无）"}'
        )

    @staticmethod
    def build_previous_volume_context(project, volume):
        """构建前情提要（上一卷摘要 + 内容节选），首卷返回空串"""
        prev = Volume.objects.filter(
            volume_version=volume.volume_version,
            volume_number__lt=volume.volume_number,
        ).order_by('-volume_number').first()
        if not prev:
            return ''
        return BaseVolumeAPIView.format_previous_volume_context(prev)

    @staticmethod
    def extract_plan(final_item, volume):
        """从流式结果中提取并归一化卷大纲 plan；结构不可用时返回 None

        供「单卷生成」与「单卷优化」共用：两者都是整卷重出 plan 的场景。
        """
        parsed = None
        if final_item is not None:
            if isinstance(final_item.data, dict):
                parsed = final_item.data
            else:
                parsed = VolumeService.parse_json_object(final_item.raw_content)
        if not isinstance(parsed, dict) or not parsed.get('acts'):
            return None
        return VolumeService.normalize_plan(parsed, volume)

    def split_oversized_volumes(self, volume_plan, outline_text, request, project,
                                worldview_context, characters_context):
        """Stage 2：把超过拆分阈值的卷各调一次 LLM，按叙事断点拆成 2~3 个子卷

        生成器：边跑边 yield SSE 事件（chunk 原始流 + status 进度），
        最终 `return (拆分后的卷规划, 拆分记录)`。

        **不引入新的用户交互**：它跑在 Stage 1 的同一条 SSE 流内、落库之前，
        所以「章号在落库前定稿」这条原则不受影响。
        任何一卷拆分失败都不阻断整体——该卷退化为均分兜底
        （见 `VolumeService.split_oversized_volumes` 的三层降级）。
        """
        indexes = VolumeService.oversized_volume_indexes(volume_plan)
        if not indexes:
            return volume_plan, []

        prompt = ChatPromptTemplate.from_messages([
            ("system", VOLUME_SPLIT_SYSTEM_PROMPT),
            ("human", VOLUME_SPLIT_USER_PROMPT),
        ])
        # 全局章号游标：让 LLM 知道该卷对应全书第几章至第几章（写入提示词上下文）
        starts = {}
        cursor = 1
        for idx, vol in enumerate(volume_plan):
            starts[idx] = cursor
            cursor += int(vol.get('chapter_count') or 0)

        splits = {}
        for idx in indexes:
            vol = volume_plan[idx]
            count = int(vol.get('chapter_count') or 0)
            title = vol.get('title') or f'第{idx + 1}卷'
            start_chapter = starts[idx]
            yield self.sse_event('status', {
                'message': f"卷《{title}》{count}章超过单卷上限{MAX_CHAPTERS_PER_VOLUME}章，"
                           f"正在按剧情拆分..."
            })

            client = get_llm_client(
                user=request.user, scene="volume_split", project=project,
                response_format=ResponseFormat.JSON, task_type="volume_split",
                # schema 在 provider 支持时于语法层强约束 2~3 个子卷的结构
                json_schema=VOLUME_SPLIT_SCHEMA,
            )
            messages = prompt.format_messages(
                worldview=worldview_context,
                outline=outline_text,
                characters=characters_context,
                volume_number=vol.get('volume_number') or (idx + 1),
                title=title,
                chapter_count=count,
                start_chapter=start_chapter,
                end_chapter=start_chapter + count - 1,
                volume_outline=vol.get('description') or vol.get('summary') or '',
            )
            try:
                final_item = None
                for item in client.stream_structured(
                    messages, preferred_keys=('volumes',),
                    # 跨字段校验：每份 20~120 章、份数和 == 原章数、卷名唯一
                    post_validate=lambda data, c=count: validate_volume_split(data, c),
                ):
                    if item.type == 'chunk':
                        if item.data:
                            yield self.sse_event('chunk', {'content': item.data})
                        continue
                    if item.type == 'status':
                        yield self.sse_event('status', {'message': item.data})
                        continue
                    final_item = item
                if final_item is not None:
                    split_data = VolumeService.parse_json_object(final_item.raw_content)
                    if split_data:
                        splits[idx] = split_data.get('volumes') or []
            except Exception as e:
                logger.warning(f"卷《{title}》Stage 2 拆分异常，将走均分兜底: {e}")

        volume_plan, split_reports = VolumeService.split_oversized_volumes(volume_plan, splits)
        for report in split_reports:
            if report['by'] == 'llm':
                message = (f"卷《{report['title']}》{report['chapter_count']}章已按剧情拆为"
                           f"{len(report['titles'])}卷：{'、'.join(report['titles'])}")
            else:
                message = (f"卷《{report['title']}》{report['chapter_count']}章按剧情拆分未成功，"
                           f"已按体量均分为{len(report['titles'])}卷")
            yield self.sse_event('status', {'message': message})
        return volume_plan, split_reports


class ApiVolumeGenerateView(BaseVolumeAPIView):
    """单卷AI生成（用于补生成失败的卷）"""

    def post(self, request, project_id, volume_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        volume = get_object_or_404(Volume, pk=volume_id, project=project)

        if volume.is_locked:
            return JsonResponse({'success': False, 'message': '该卷已锁定，无法修改'}, status=400)

        # P3 正文保护：生成会在预估区间内**重新定稿**章数，已有正文的卷不可再定稿
        count_error = VolumeService.check_chapter_count_changeable(volume)
        if count_error:
            return JsonResponse({'success': False, 'message': count_error}, status=400)

        outline_text = volume.volume_version.outline.content if volume.volume_version.outline else ''
        if not outline_text:
            return JsonResponse({'success': False, 'message': '缺少大纲内容'}, status=400)

        chapter_count = volume.chapter_count or 10
        description = volume.summary or ''
        worldview_context, characters_context, timeline_context = self.get_project_context(
            project, volume.volume_version
        )
        # 本卷起始章号由前序卷定稿章数累加得出（全局累计编号）；结束章号随定稿章数浮动，
        # 不再进提示词——交给模型在预估区间内按剧情敲定（见 validate_finalized_plan）
        start_chapter = self.calc_chapter_range(project, volume, chapter_count)[0]

        client = get_llm_client(
            user=request.user, scene="volume_single_generate", project=project,
            response_format=ResponseFormat.JSON, task_type='volume_single_generate',
            # schema 在 provider 支持时于语法层强约束单卷 plan 结构
            json_schema=VOLUME_PLAN_SCHEMA,
        )
        # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
        prompt = ChatPromptTemplate.from_messages([
            ("system", VOLUME_DETAIL_SYSTEM_PROMPT),
            ("human", VOLUME_DETAIL_USER_PROMPT),
        ])

        input_vars = {
            "outline": outline_text,
            "volume_number": volume.volume_number,
            "title": volume.title,
            "chapter_count": chapter_count,
            "chapter_budget": self.format_chapter_budget(
                chapter_count, volume.chapter_budget_min, volume.chapter_budget_max,
            ),
            "description": description,
            "volume_outline": description,
            "start_chapter": start_chapter,
            "previous_volume_context": self.build_previous_volume_context(project, volume),
            "worldview": worldview_context,
            "characters": characters_context,
            "timeline": timeline_context,
        }

        def generate():
            # 外层重试只兜「整次流失败」（如三轮容错后抛 RepeatedParseError / 网络异常）；
            # 结构不合格不在这里判——`post_validate` 已在流内把关，越界一律以异常结束，
            # 故不再有「生成结果结构不完整」分支（流内成功即结构合格）
            MAX_RETRIES = 2
            # 定稿校验（预算区间 + 幕区间首尾相接覆盖全卷 + Σ幕 == 定稿章数）：
            # 越界触发 stream_structured 内部修复 / 重生成，不静默落库
            post_validate = self.validate_finalized(volume, start_chapter)
            try:
                messages = prompt.format_messages(**input_vars)
                plan = None
                for attempt in range(1, MAX_RETRIES + 1):
                    yield self.sse_event('status', {'message': f'正在生成「{volume.title}」卷大纲...'})
                    try:
                        # 统一封装层负责 token 记录 / 流式收集 / 三轮容错
                        # （语法错→repair→降温度 regen），避免 LLM 偶发 JSON 语法错误直接失败；
                        # 原始 JSON 流实时转发给前端（生成遮罩内预览），便于用户感知进度
                        final_item = None
                        for item in client.stream_structured(messages, post_validate=post_validate):
                            if item.type == 'chunk':
                                if item.data:
                                    yield self.sse_event('chunk', {'content': item.data})
                                continue
                            if item.type == 'status':
                                # 修复 / 重生成进度透传到生成遮罩
                                yield self.sse_event('status', {'message': item.data})
                                continue
                            final_item = item
                        plan = self.extract_plan(final_item, volume)
                        break
                    except Exception as stream_err:
                        logger.warning(f"单卷生成流异常(第{attempt}次): {stream_err}")
                        if attempt < MAX_RETRIES:
                            yield self.sse_event('status', {'message': f'生成异常，正在重试({attempt}/{MAX_RETRIES})...'})
                            continue
                        break

                if plan:
                    # plan 为唯一真源；content 由写入口在同一次操作内派生（R9 / D9）
                    VolumeService.write_volume(volume, plan=plan)
                    # 定稿可能改动了本卷章数（预估 → 定稿），后继卷区间随之位移 → 立刻重排
                    VolumeService.reindex_volume_ranges(volume)
                    # 卷不参与向量检索，无需触发索引
                    logger.info(f"单卷生成成功: 第{volume.volume_number}卷 - {volume.title}")
                    # 扁平 complete（D18）。`chapter_count` 是本次**定稿**结果（由 plan 投影，
                    # 与预估值可能不同），前端据此把列表里的「预估」刷新为定稿章数
                    yield self.sse_event('complete', {
                        'volume_number': volume.volume_number,
                        'title': volume.title,
                        'summary': volume.summary,
                        'content': volume.content,
                        'plan': volume.plan,
                        'chapter_count': volume.chapter_count,
                    })
                else:
                    yield self.sse_event('error', {'message': f'「{volume.title}」生成失败，请重试'})

            except Exception as e:
                logger.error(f"单卷生成失败: {e}")
                yield self.sse_event('error', {'message': '单卷生成失败，请重试'})

        return self.sse_response(generate, timeout=600, timeout_msg=VOLUME_TIMEOUT_MSG)


# ========== 单卷操作 ==========

class ApiVolumeDeleteView(BaseVolumeAPIView):
    """删除单个卷（永久删除）

    只删卷本身，**卷版本保留**：删光即为 0 卷的空版本，可继续「新增」卷或
    「AI 生成卷」填充。版本级软删只由 `ApiVolumeVersionDetailView.delete` 触发，
    因此「恢复版本」必然恢复完整卷数据，不会再出现「删最后一个卷→版本进回收站
    →恢复只剩一个卷」的半可恢复畸形态。
    """

    def delete(self, request, project_id, volume_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        volume = Volume.objects.filter(
            pk=volume_id, project=project
        ).select_related('volume_version').first()
        if volume is None:
            return JsonResponse({'success': False, 'message': '卷不存在'}, status=404)

        volume_version = volume.volume_version
        if volume_version.is_deleted:
            return JsonResponse({'success': False, 'message': '该卷所属版本已删除，无法修改'}, status=400)
        if volume.is_locked:
            return JsonResponse({'success': False, 'message': '该卷已锁定，无法删除'}, status=400)

        # P10 护栏：已生成章节的卷拒绝删除，引导走「清空卷大纲」
        guard_error = VolumeService.check_volumes_deletable([volume])
        if guard_error:
            return JsonResponse({'success': False, 'message': guard_error}, status=400)

        volume_number = volume.volume_number
        volume.delete()
        return JsonResponse({
            'success': True,
            'volume_number': volume_number,
            'remaining': Volume.objects.filter(volume_version=volume_version).count(),
        })


class ApiVolumeLockView(BaseVolumeAPIView):
    """单卷锁定/解锁"""

    def put(self, request, project_id, volume_id):
        is_locked = self._get_param(request, 'is_locked')
        if is_locked is None:
            return JsonResponse({'success': False, 'message': '缺少is_locked参数'}, status=400)

        volume = get_object_or_404(Volume, pk=volume_id, project__user=request.user)
        new_state = str(is_locked).lower() in ('true', '1')
        if not new_state and volume.is_locked:
            # 解锁保护：卷已生成章节（概述/正文）后禁止解锁，避免改卷导致章节内容不一致
            if ChapterList.objects.filter(volume=volume, is_deleted=False).exists():
                return JsonResponse({
                    'success': False,
                    'message': '该卷已生成章节概述，无法解锁（需先删除该卷全部章节）',
                }, status=400)

        volume.is_locked = new_state
        volume.save(update_fields=['is_locked', 'updated_at'])

        return JsonResponse({'success': True, 'is_locked': volume.is_locked})


class ApiVolumeOutlineClearView(BaseVolumeAPIView):
    """清空单卷大纲（D6 / Q2）

    `plan = {}` → `content = ''`（同一次操作内经写入口派生，D9）；
    `title` / `summary` / `chapter_count` 保留。已有章节二选一处理：
    保留（默认）或物理删除（需精确匹配卷名确认，不可逆）。
    """

    def post(self, request, project_id, volume_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        volume = get_object_or_404(Volume, pk=volume_id, project=project)

        # 护栏 1：版本已定稿（锁定）→ 整版本只读
        if VolumeService.is_version_locked(project, volume.volume_version.version):
            return JsonResponse({
                'success': False, 'message': '该卷版本已定稿，无法清空卷大纲',
            }, status=400)
        # 护栏 2：该卷已锁定
        if volume.is_locked:
            return JsonResponse({
                'success': False, 'message': '该卷已锁定，无法清空卷大纲',
            }, status=400)

        chapter_action = str(self._get_param(request, 'chapter_action') or 'keep').strip()
        if chapter_action not in ('keep', 'hard_delete'):
            return JsonResponse({
                'success': False, 'message': 'chapter_action 仅支持 keep / hard_delete',
            }, status=400)

        # 含软删行一并统计：软删章节占号不放，重排时会撞 (volume, chapter_number) 唯一约束
        chapters = list(ChapterList.objects.filter(volume=volume))
        chapter_count = len(chapters)
        word_count = sum(len(c.content or '') for c in chapters)

        if chapter_action == 'hard_delete':
            # 护栏 3：物理删除不可逆，确认卷名必须精确匹配（对齐单章物理删强度）
            confirm_text = str(self._get_param(request, 'confirm_text') or '').strip()
            if confirm_text != volume.title:
                return JsonResponse({'success': False, 'message': '确认卷名不匹配'}, status=400)
            for chapter in chapters:
                # 向量索引由 post_delete 信号清理；软删行一并清理，避免幽灵占位（Q2）
                ChapterService.hard_delete(chapter)
            logger.info(
                f"[VOLUME] 清空卷大纲并物理删除章节: 第{volume.volume_number}卷 "
                f"共 {chapter_count} 章 / {word_count} 字"
            )

        VolumeService.write_volume(volume, plan={})
        logger.info(f"[VOLUME] 清空卷大纲: 第{volume.volume_number}卷「{volume.title}」")

        return JsonResponse({
            'success': True,
            'chapter_action': chapter_action,
            'chapter_count': chapter_count,
            'word_count': word_count,
            'volume': VolumeService.volume_to_dict(volume),
        })


class ApiVolumeOptimizeView(BaseVolumeAPIView):
    """单卷AI优化（按优化需求重出整卷 plan）"""

    def post(self, request, project_id):
        version = self._get_param(request, 'version')
        volume_number = self._get_param(request, 'volume_number')
        volume_title = self._get_param(request, 'volume_title')
        volume_summary = self._get_param(request, 'volume_summary')
        user_feedback = self._get_param(request, 'user_feedback') or '请优化这一卷的大纲'

        if not volume_title and not volume_summary:
            return JsonResponse({'success': False, 'message': '缺少卷信息'}, status=400)

        project, err = self.get_project(request, project_id)
        if err:
            return err

        if not version:
            return JsonResponse({'success': False, 'message': '缺少version'}, status=400)

        if VolumeService.is_version_locked(project, version):
            return JsonResponse({'success': False, 'message': '该版本已锁定，无法修改'}, status=400)

        if not volume_number:
            return JsonResponse({'success': False, 'message': '缺少volume_number'}, status=400)

        volume_version = VolumeService.get_volume_version(project, version)
        if volume_version is None:
            return JsonResponse({'success': False, 'message': '卷版本不存在'}, status=400)

        volume = Volume.objects.filter(
            volume_version=volume_version, volume_number=volume_number
        ).first()
        if volume is None:
            return JsonResponse({'success': False, 'message': '卷不存在'}, status=400)
        if volume.is_locked:
            return JsonResponse({'success': False, 'message': '该卷已锁定，无法修改'}, status=400)

        # P3 正文保护：优化同样会重出整卷 plan（含重新定稿章数）
        count_error = VolumeService.check_chapter_count_changeable(volume)
        if count_error:
            return JsonResponse({'success': False, 'message': count_error}, status=400)

        outline_text = '（暂无大纲）'
        if volume_version.outline_id:
            outline_obj = Outline.objects.filter(pk=volume_version.outline_id).first()
            if outline_obj:
                outline_text = outline_obj.content

        chapter_count = volume.chapter_count or 10
        # 起始章号由前序卷定稿章数累加得出；结束章号随定稿章数浮动，不进提示词
        start_chapter = self.calc_chapter_range(project, volume, chapter_count)[0]
        worldview_context, characters_context, timeline_context = self.get_project_context(
            project, volume_version
        )

        client = get_llm_client(
            user=request.user, scene="volume_single_optimize", project=project,
            response_format=ResponseFormat.JSON, task_type='volume_single_optimize',
            # schema 在 provider 支持时于语法层强约束单卷 plan 结构
            json_schema=VOLUME_PLAN_SCHEMA,
        )
        # 取词直接引用本 app 的 prompts 常量
        prompt = ChatPromptTemplate.from_messages([
            ("system", VOLUME_SINGLE_OPTIMIZE_SYSTEM_PROMPT),
            ("human", VOLUME_SINGLE_OPTIMIZE_USER_PROMPT),
        ])

        input_vars = {
            "volume_number": volume_number,
            "volume_title": volume_title or volume.title,
            "volume_summary": volume_summary or volume.summary,
            "chapter_count": chapter_count,
            "chapter_budget": self.format_chapter_budget(
                chapter_count, volume.chapter_budget_min, volume.chapter_budget_max,
            ),
            "start_chapter": start_chapter,
            # 优化以现有 plan 为基准（唯一真源）；未 JSON 化的存量卷退化为 Markdown 快照。
            # 紧凑分隔符（无缩进）：省 token，且 patch path 由字段名拼成，与缩进无关（5.5）
            "current_plan": json.dumps(
                volume.plan or {'content': volume.content or ''},
                ensure_ascii=False, separators=(',', ':'),
            ),
            "outline": outline_text,
            "worldview": worldview_context,
            "characters": characters_context,
            "timeline": timeline_context,
            "user_feedback": user_feedback,
        }

        def _build_volume(item):
            """JSON 流结束：落库 plan + Markdown 快照，组装扁平 complete（D18）

            `post_validate` 已在流内把关（定稿章数落区间 + 幕区间首尾相接 +
            Σ幕 == 定稿章数），越界一律以 `ParseError` 结束、不会走到这里，
            故 `extract_plan` 的结果恒为可用 plan。
            """
            plan = self.extract_plan(item, volume)
            # 写入口：plan → content 同一次操作内派生（R9 / D9）
            VolumeService.write_volume(volume, plan=plan)
            # 优化同样会改动本卷章数（预估 → 定稿），后继卷区间随之位移 → 立刻重排
            VolumeService.reindex_volume_ranges(volume)
            return {
                'volume_number': volume_number,
                'title': volume.title,
                'summary': volume.summary,
                'content': volume.content,
                'plan': volume.plan,
                # 与 generate 同口径：本次定稿章数（前端列表「预估 → 定稿」文案刷新用）
                'chapter_count': volume.chapter_count,
            }

        return llm_sse_response(
            client, messages=prompt.format_messages(**input_vars),
            structured=True,
            structured_kwargs={
                # 定稿校验：预算区间 + 幕区间首尾相接覆盖全卷 + Σ幕 == 定稿章数
                'post_validate': self.validate_finalized(volume, start_chapter),
            },
            response_format=ResponseFormat.JSON, timeout=600,
            error_msg='AI优化失败，请重试',
            post_process=_build_volume,
        )


class ApiVolumeVersionChatView(BaseVolumeAPIView):
    """卷对话 API（字段级 patch 协议，E3）

    请求体：{ message, context_messages, current_volume_number }
    流程：LLM 输出字段级 patch JSON → 后端按卷分组应用 → 分卷落库 plan + Markdown 快照
    输出协议：status / chunk（原始 JSON 流，供生成遮罩预览）/ complete（扁平，D18）/ error

    `plan` 是卷大纲的唯一真源，`content` 由 `plan` 单向派生（R9），
    因此本接口不提供独立的 content 写入路径。
    """

    def post(self, request, project_id, version):
        message = self._get_param(request, 'message')
        context_messages = self._get_param(request, 'context_messages') or []
        current_volume_number = self._get_param(request, 'current_volume_number')

        if not message:
            return JsonResponse({'success': False, 'message': '缺少消息内容'}, status=400)

        project, err = self.get_project(request, project_id)
        if err:
            return err

        current_volumes = VolumeService.get_volumes_list(project, version)

        # 检查版本锁定
        if VolumeService.is_version_locked(project, version):
            return JsonResponse({'success': False, 'message': '该版本已锁定，无法修改'}, status=400)

        # 获取当前选中卷
        current_volume = None
        if current_volume_number:
            try:
                current_volume_number = int(current_volume_number)
            except (ValueError, TypeError):
                return JsonResponse({'success': False, 'message': 'current_volume_number格式错误'}, status=400)
            current_volume = next((v for v in current_volumes if v['volume_number'] == current_volume_number), None)

        if current_volume and current_volume.get('is_locked'):
            return JsonResponse({'success': False, 'message': '该卷已锁定，无法修改'}, status=400)

        # 构建历史对话
        history_text = ''
        if context_messages:
            if isinstance(context_messages, str):
                try:
                    context_messages = json.loads(context_messages)
                except json.JSONDecodeError:
                    context_messages = []
            if not isinstance(context_messages, list):
                context_messages = []
            context_messages = context_messages[-20:]
            for msg in context_messages:
                if isinstance(msg, dict):
                    role = '用户' if msg.get('role') == 'user' else '助手'
                    history_text += f'{role}：{msg.get("content", "")}\n'

        volumes_list = '\n'.join([f"第{v['volume_number']}卷「{v['title']}」" for v in current_volumes])
        cv_title = current_volume.get('title', '') if current_volume else ''
        cv_summary = current_volume.get('summary', '') if current_volume else ''
        cv_plan = current_volume.get('plan', {}) if current_volume else {}
        history_section = f'历史对话：\n{history_text}\n' if history_text else ''

        volume_version = VolumeService.get_volume_version(project, version)
        outline = volume_version.outline if volume_version else None
        worldview_context, characters_context, _timeline_context = self.get_project_context(
            project, volume_version
        )

        client = get_llm_client(
            user=request.user, scene="volume_chat", project=project,
            response_format=ResponseFormat.JSON, task_type='volume_chat',
            # patch 协议本体在语法层约束；业务自洽由 post_validate=validate_plan_patch_data 兜底
            json_schema=VOLUME_CHAT_SCHEMA,
        )
        # 取词直接引用本 app 的 prompts 常量；system 为「层1 可优化 + 层2 固定协议」的组装结果
        messages = [
            ("system", build_volume_chat_system_prompt()),
            ("user", VOLUME_CHAT_USER_PROMPT.format(
                worldview=worldview_context,
                outline=outline.content if outline else '',
                characters=characters_context,
                current_volume_number=current_volume_number or 0,
                current_volume_title=cv_title,
                current_volume_summary=cv_summary,
                # 以结构化 plan 作为 patch 基准；存量 Markdown 卷退化为快照文本。
                # 紧凑分隔符（无缩进）：省 token，patch path 与缩进无关（5.5）
                current_plan=json.dumps(
                    cv_plan or {'content': (current_volume or {}).get('content') or ''},
                    ensure_ascii=False, separators=(',', ':'),
                ),
                volumes_list=volumes_list,
                history=history_section,
                message=message,
            )),
        ]

        def _apply_plan_response(item):
            """按卷分组应用字段级 patch → 落库 plan + Markdown 快照 → 扁平 complete（D18）"""
            close_old_connections()
            data = item.data if isinstance(item.data, dict) else {}
            reply = data.get('reply') or '已完成调整'
            patch_list = data.get('patch_list') or []
            target_volume_number = data.get('target_volume_number')

            # 顶层 target_volume_number 是「未显式标注归属的 patch」的默认落点
            default_volume_number = target_volume_number or current_volume_number
            grouped = VolumeService.split_patches_by_volume(patch_list, default_volume_number)

            edits_applied = 0
            edits_total = 0
            target_volume_data = None

            for vol_number, patches in grouped.items():
                vol_obj = Volume.objects.filter(
                    volume_version=volume_version, volume_number=vol_number
                ).first()
                if vol_obj is None:
                    logger.warning(f"[VOLUME] 卷对话 patch 目标卷不存在: 第{vol_number}卷")
                    edits_total += len(patches)
                    continue
                if vol_obj.is_locked:
                    logger.warning(f"[VOLUME] 卷对话 patch 目标卷已锁定，已跳过: 第{vol_number}卷")
                    edits_total += len(patches)
                    continue

                # P3 正文保护：已有正文的卷章数已定稿 → 丢弃改 `chapter_count` 的 patch
                # （patch 由 LLM 现场产出，无法在请求入口预判，故在此过滤）
                if VolumeService.has_generated_content(vol_obj):
                    kept, dropped = [], 0
                    for patch in patches:
                        if patch.get('path') == 'chapter_count':
                            dropped += 1
                        else:
                            kept.append(patch)
                    if dropped:
                        logger.warning(
                            f"[VOLUME] 卷对话 patch 目标卷第{vol_number}卷已有正文，"
                            f"章数已定稿，已忽略 {dropped} 条改章数的 patch"
                        )
                        edits_total += dropped
                    patches = kept
                    if not patches:
                        continue

                result = VolumeService.apply_plan_patches(vol_obj.plan or {}, patches)
                edits_total += result['edits_total']
                if result['edits_applied'] <= 0:
                    continue

                plan = VolumeService.normalize_plan(result['new_plan'], vol_obj)
                # 写入口：plan → content 同一次操作内派生（R9 / D9）
                VolumeService.write_volume(vol_obj, plan=plan)
                # 卷不参与向量检索，无需触发索引
                edits_applied += result['edits_applied']
                logger.info(
                    f"[VOLUME] 卷对话生效: 第{vol_number}卷 "
                    f"patch {result['edits_applied']}/{result['edits_total']}"
                )

                if vol_number != current_volume_number:
                    target_volume_data = {
                        'volume_number': vol_obj.volume_number,
                        'title': vol_obj.title,
                        'plan': vol_obj.plan,
                        'content': vol_obj.content,
                    }

            return {
                'reply': reply,
                'volumes': VolumeService.get_volumes_list(project, version),
                'target_volume': target_volume_data,
                'edits_applied': edits_applied,
                'edits_total': edits_total,
            }

        return llm_sse_response(
            client, messages=messages,
            structured=True,
            structured_kwargs={
                'post_validate': validate_plan_patch_data,
                'preferred_keys': ('patch_list',),
            },
            response_format=ResponseFormat.JSON, timeout=600,
            error_msg='AI处理失败，请重试',
            post_process=_apply_plan_response,
        )


class ApiVolumeVersionFinalizeView(BaseVolumeAPIView):
    """锁定/解锁卷版本"""

    def post(self, request, project_id, version):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        volumes = VolumeService.get_version_volumes(project, version)
        if not volumes.exists():
            return JsonResponse({'success': False, 'message': '版本不存在'}, status=404)

        # 解锁保护：版本内任一卷已生成章节（概述/正文）则禁止整版本解锁，
        # 避免改卷导致章节内容不一致（锁定总是允许）
        if all(v.is_locked for v in volumes):
            with_chapters = set(
                ChapterList.objects.filter(volume__in=volumes, is_deleted=False)
                .values_list('volume_id', flat=True)
            )
            if with_chapters:
                titles = '、'.join(
                    volumes.filter(pk__in=with_chapters).values_list('title', flat=True)
                )
                return JsonResponse({
                    'success': False,
                    'message': f'以下卷已生成章节概述，无法解锁：{titles}',
                }, status=400)

        new_state = VolumeService.toggle_version_lock(project, version)
        if new_state is None:
            return JsonResponse({'success': False, 'message': '版本不存在'}, status=404)

        return JsonResponse({'success': True, 'is_locked': new_state})


class ApiVolumeVersionEvaluateView(BaseVolumeAPIView):
    """Phase 3：结构校验 + 质量评分（手动触发）

    结构校验使用本地规则；质量评分优先使用 LLM（volume_quality_eval），
    LLM 调用或解析失败时回退到本地规则评分。
    """

    def post(self, request, project_id, version):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        volumes = VolumeService.get_volumes_list(project, version)
        if not volumes:
            return JsonResponse({'success': False, 'message': '版本不存在'}, status=404)

        validation = VolumeService.validate_structure(volumes)
        quality, llm_used = self._evaluate_quality_with_llm(request, project, version, volumes, validation)
        logger.info(f"Phase 3 完成：质量评分 {quality['score']}/100（LLM={llm_used}）")

        return JsonResponse({
            'success': True,
            'version': version,
            'llm_used': llm_used,
            'validation': validation,
            'quality': quality,
        })

    def _evaluate_quality_with_llm(self, request, project, version, volumes, validation):
        """优先 LLM 评分，失败回退本地规则评分

        返回 (quality_dict, llm_used)
        """
        try:
            volume_version = VolumeService.get_volume_version(project, version)
            outline_content = volume_version.outline.content if volume_version and volume_version.outline else ''

            eval_client = get_llm_client(
                user=request.user, scene="volume_quality_eval", project=project,
                response_format=ResponseFormat.JSON, task_type="volume_quality_eval",
                json_schema=VOLUME_QUALITY_EVAL_SCHEMA,
            )
            # 取词直接引用本 app 的 prompts 常量
            eval_prompt = ChatPromptTemplate.from_messages([
                ("system", VOLUME_QUALITY_EVAL_SYSTEM_PROMPT),
                ("human", VOLUME_QUALITY_EVAL_USER_PROMPT),
            ])
            eval_chain = eval_prompt | eval_client.runnable

            result = eval_client.invoke_chain(eval_chain, {
                "volumes_json": json.dumps(volumes, ensure_ascii=False),
                "outline": outline_content,
            }, ResponseFormat.JSON)
            data = result.data if isinstance(result.data, dict) else None
            if not data:
                data = VolumeService.parse_json_object(result.raw_content)
            if data and 'score' in data:
                logger.info(f"Phase 3 使用 LLM 评分：{data.get('score')}/100")
                return {
                    'score': int(data.get('score') or 0),
                    'dimensions': data.get('dimensions', {}),
                    'issues': data.get('issues', []),
                    'suggestions': data.get('suggestions', []),
                }, True
            logger.warning("Phase 3 LLM 评分结果缺少 score 字段，回退本地规则评分")
        except Exception as e:
            logger.warning(f"Phase 3 LLM 评分失败，回退本地规则评分: {e}")

        return VolumeService.evaluate_quality(volumes, validation), False


class ApiVolumeVersionSaveView(BaseVolumeAPIView):
    """另存为新版本"""

    def post(self, request, project_id, version):
        """另存为新版本"""
        outline_version_id = self._get_param(request, 'outline_version_id')
        volumes_json = self._get_param(request, 'volumes') or '[]'

        volumes_data, err_msg = VolumeService.parse_volumes_json(volumes_json)
        if err_msg:
            return JsonResponse({'success': False, 'message': err_msg}, status=400)

        project, err = self.get_project(request, project_id)
        if err:
            return err

        # 卷版本必须绑定大纲（R5）：未显式指定时沿用源卷版本的大纲
        source_version = VolumeService.get_volume_version(project, version)
        outline = None
        if outline_version_id:
            outline = get_object_or_404(Outline, pk=outline_version_id, project=project)
            binding_err = VolumeService.validate_outline_binding(project, outline)
            if binding_err:
                return JsonResponse({'success': False, 'message': binding_err}, status=400)
        elif source_version is not None:
            outline = source_version.outline
        if outline is None:
            return JsonResponse({'success': False, 'message': '缺少outline_version_id'}, status=400)

        volume_version = VolumeService.get_or_create_volume_version(project, outline)
        for vol_data in volumes_data:
            VolumeService.create_volume(volume_version, vol_data)

        return JsonResponse({'success': True, 'version': volume_version.version})


class ApiVolumeVersionCreateView(BaseVolumeAPIView):
    """新建**空白**卷版本（不含任何卷）

    请求体：`outline_version_id`（必填，须为已锁定大纲）。
    用于卷版本下拉框的「新增版本」：先得到一个绑定当前大纲版本的空载体，
    再手动「新增」卷或由「AI 生成卷」填充（后者会复用该空版本）。
    """

    def post(self, request, project_id):
        outline_version_id = self._get_param(request, 'outline_version_id')
        if not outline_version_id:
            return JsonResponse({'success': False, 'message': '缺少outline_version_id'}, status=400)

        project, err = self.get_project(request, project_id)
        if err:
            return err
        outline = get_object_or_404(Outline, pk=outline_version_id, project=project)
        binding_err = VolumeService.validate_outline_binding(project, outline)
        if binding_err:
            return JsonResponse({'success': False, 'message': binding_err}, status=400)

        volume_version = VolumeService.get_or_create_volume_version(project, outline)
        return JsonResponse({
            'success': True,
            'id': volume_version.pk,
            'version': volume_version.version,
        })


# ========== 卷版本管理 ==========

class ApiVolumeVersionListView(BaseVolumeAPIView):
    """
    卷版本列表
    GET  - 获取版本列表
    POST - 生成新版本
    """

    def get(self, request, project_id):
        """获取项目的卷版本列表（按版本号分组，含已删除版本）"""
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)

        versions_data = []
        for vg in VolumeVersion.objects.filter(project=project).select_related('outline').order_by('-version'):
            versions_data.append({
                # `id` 是 VolumeVersion 主键：下游接口的 `volume_version_id` 用它
                'id': vg.pk,
                'version': vg.version,
                'outline_id': vg.outline_id,
                'outline_version': vg.outline.version if vg.outline_id else None,
                'volume_count': vg.volumes.count(),
                'is_locked': VolumeService.is_version_locked(project, vg.version),
                'is_deleted': vg.is_deleted,
                'deleted_at': vg.deleted_at.isoformat() if vg.deleted_at else None,
                'created_at': vg.created_at.strftime('%Y-%m-%d %H:%M') if vg.created_at else '',
            })

        return JsonResponse({'success': True, 'versions': versions_data})

    def post(self, request, project_id):
        """Phase 1：分析大纲 → 落库卷规划 → 停止

        逐卷内容生成由单卷接口（ApiVolumeGenerateView）触发，每次生成一卷；
        校验评分由 ApiVolumeVersionEvaluateView 手动触发。
        """
        outline_version_id = self._get_param(request, 'outline_version_id')
        if not outline_version_id:
            return JsonResponse({'success': False, 'message': '缺少outline_version_id'}, status=400)
        # 当前选中的卷版本（可空）：为空版本时复用它落库，见 resolve_generation_target
        volume_version_id = self._get_param(request, 'volume_version_id')

        project, err = self.get_project(request, project_id)
        if err:
            return err
        outline = get_object_or_404(Outline, pk=outline_version_id, project=project)
        binding_err = VolumeService.validate_outline_binding(project, outline)
        if binding_err:
            return JsonResponse({'success': False, 'message': binding_err}, status=400)

        def generate():
            try:
                # ===== Phase 1：分析大纲 =====
                yield self.sse_event('status', {'message': '正在分析大纲...'})

                worldview_context, characters_context, _timeline_context = self.get_project_context(project)

                analysis_client = get_llm_client(
                    user=request.user, scene="volume_structure_analyze", project=project,
                    response_format=ResponseFormat.JSON, task_type="volume_structure_analyze",
                    # schema 在 provider 支持时于语法层强约束卷结构（不支持则自动降级 json_object）
                    json_schema=VOLUME_STRUCTURE_SCHEMA,
                )
                # 取词直接引用本 app 的 prompts 常量
                analysis_prompt = ChatPromptTemplate.from_messages([
                    ("system", VOLUME_STRUCTURE_SYSTEM_PROMPT),
                    ("human", VOLUME_STRUCTURE_USER_PROMPT),
                ])
                # 补齐提示词必需变量（worldview / outline / characters / length_target）
                # 卷结构分析无对话通道，未指定计划字数时由 LLM 按剧情体量自行决定
                analysis_messages = analysis_prompt.format_messages(
                    worldview=worldview_context,
                    outline=outline.content,
                    characters=characters_context,
                    length_target=build_length_target_hint(
                        project.planned_words, project.min_words_per_chapter,
                        ask_when_missing=False,
                    ),
                )

                # 统一层负责记录 token / 流式收集 / 三轮容错（语法错→repair→降温度 regen），
                # 避免 LLM 偶发 JSON 语法错误直接导致整次生成失败；
                # 原始 JSON 流实时转发给前端（生成遮罩内预览），便于用户感知进度
                analysis_result = None
                for item in analysis_client.stream_structured(
                    analysis_messages, preferred_keys=('volumes',),
                    # 数据自洽兜底：卷号连续 / 分卷章数之和 == total_chapters
                    post_validate=validate_volume_structure,
                ):
                    if item.type == 'chunk':
                        if item.data:
                            yield self.sse_event('chunk', {'content': item.data})
                        continue
                    if item.type == 'status':
                        # 修复 / 重生成进度透传到生成遮罩
                        yield self.sse_event('status', {'message': item.data})
                        continue
                    analysis_result = item

                if analysis_result is None:
                    yield self.sse_event('error', {'message': '无法从大纲中解析出卷结构规划'})
                    return
                volume_plan = VolumeService.parse_analysis_json(analysis_result.raw_content)
                if not volume_plan:
                    yield self.sse_event('error', {'message': '无法从大纲中解析出卷结构规划'})
                    return

                # 单故事弧硬上限：超过 300 章的卷说明该段剧情包含多个故事弧，
                # 加后缀硬切只会得到一个没有独立故事弧的巨型卷 → 直接拒绝，要求重新生成
                arc_error = VolumeService.check_story_arc_limit(volume_plan)
                if arc_error:
                    yield self.sse_event('error', {'message': arc_error})
                    return

                # 体量越界（<20 或 >300 章）属业务建议项，不做硬拒（避免把略不完美的划分
                # 升级为生成失败）；此处告警以便观察提示词硬约束的实际达成率
                out_of_range = [
                    (v.get('volume_number'), v.get('title'), v.get('chapter_count'))
                    for v in volume_plan
                    if not (MIN_CHAPTERS_PER_VOLUME
                            <= (v.get('chapter_count') or 0)
                            <= MAX_CHAPTERS_PER_STORY_ARC)
                ]
                if out_of_range:
                    logger.warning(f"卷结构体量越界（卷号, 卷名, 章数）：{out_of_range}")

                # ===== Stage 2：超限卷按剧情拆分 =====
                # 与 Stage 1 同一条 SSE 流、落库之前完成，不引入新的用户交互；
                # 章号重排在全部拆分方案确定后统一执行（见 split_oversized_volumes）
                volume_plan, split_reports = yield from self.split_oversized_volumes(
                    volume_plan, outline.content, request, project,
                    worldview_context, characters_context,
                )

                # 落库卷规划（content 留空，等待逐卷生成）；传入的空版本直接复用
                volume_version = VolumeService.resolve_generation_target(project, outline, volume_version_id)
                volume_count = 0
                for idx, vol_plan in enumerate(volume_plan, start=1):
                    vol_num = vol_plan.get('volume_number') or idx
                    description = vol_plan.get('description') or vol_plan.get('summary') or ''
                    chapter_count = vol_plan.get('chapter_count') or 10
                    # 预估区间（±20%）由后端派生落库：Phase 2 定稿时按它约束实际章数
                    budget_min, budget_max = derive_chapter_budget(chapter_count)
                    VolumeService.create_volume(volume_version, {
                        'volume_number': vol_num,
                        'title': vol_plan.get('title') or f'第{vol_num}卷',
                        'summary': description,
                        'chapter_count': chapter_count,
                        'chapter_budget_min': budget_min,
                        'chapter_budget_max': budget_max,
                    })
                    volume_count += 1

                total_chapters = sum(v.get('chapter_count', 0) for v in volume_plan)
                logger.info(f"Phase 1 完成：分析出 {volume_count} 卷，共 {total_chapters} 章")

                yield self.sse_event('analysis', {
                    'total_volumes': volume_count,
                    'total_chapters': total_chapters,
                    'volume_plan': volume_plan,
                    'split_reports': split_reports,
                })
                # 阶段结束：后续由用户逐卷点击「AI 生成卷大纲」触发
                yield self.sse_event('complete', {
                    'version': volume_version.version,
                    'volume_count': volume_count
                })

            except Exception as e:
                logger.error(f"生成卷失败: {e}")
                yield self.sse_event('error', {'message': '生成卷结构失败，请重试'})

        return self.sse_response(generate, timeout=600)


class ApiVolumeVersionInheritView(BaseVolumeAPIView):
    """从指定卷版本继承下游数据（懒复制，D5）

    请求体：`source_version`（源版本号，必填）
    只复制角色与时间线事件；已存在的同名角色 / 同标题事件跳过，可重复执行。
    """

    def post(self, request, project_id, version):
        source_version = self._get_param(request, 'source_version')
        if not source_version:
            return JsonResponse({'success': False, 'message': '缺少source_version'}, status=400)

        project, err = self.get_project(request, project_id)
        if err:
            return err

        target = VolumeService.get_volume_version(project, version)
        if target is None:
            return JsonResponse({'success': False, 'message': '目标卷版本不存在'}, status=404)

        source = VolumeService.get_volume_version(project, source_version)
        if source is None:
            return JsonResponse({'success': False, 'message': '源卷版本不存在'}, status=404)
        if source.pk == target.pk:
            return JsonResponse({'success': False, 'message': '不能从自身继承'}, status=400)

        stats = VolumeService.inherit_downstream_data(target, source)
        return JsonResponse({'success': True, 'version': version, **stats})


class ApiVolumeVersionRestoreView(BaseVolumeAPIView):
    """恢复被软删的卷版本（级联恢复到顶 + 自身；兄弟卷保持删态）"""

    def post(self, request, project_id, version):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        volume_version = VolumeVersion.objects.filter(
            project=project, version=version, is_deleted=True
        ).first()
        if volume_version is None:
            return JsonResponse({'success': False, 'message': '版本不存在或未被删除'}, status=400)
        if VolumeVersion.objects.filter(
            project=project, version=version, is_deleted=False
        ).exists():
            return JsonResponse({'success': False, 'message': '同号版本已启用，无法恢复'}, status=400)

        restore_volume_version(volume_version)
        return JsonResponse({'success': True, 'version': volume_version.version})


class ApiVolumeVersionDetailView(BaseVolumeAPIView):
    """
    单个卷版本
    GET    - 获取版本详情
    PUT    - 保存版本（覆盖当前版本的卷数据）
    DELETE - 删除版本（软删除）
    """

    def get(self, request, project_id, version):
        """获取单个卷版本详情（含已删除版本，供恢复预览）"""
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        volume_version = VolumeVersion.objects.filter(
            project=project, version=version
        ).first()
        if volume_version is None:
            return JsonResponse({'success': False, 'message': '版本不存在'}, status=404)

        volumes = VolumeService.get_volumes_list(project, version, include_deleted=True)
        is_locked = VolumeService.is_version_locked(project, version)
        return JsonResponse({
            'success': True,
            'volumes': volumes,
            'outline_version_id': volume_version.outline_id,
            'version': version,
            'is_version_locked': is_locked,
            'is_deleted': volume_version.is_deleted,
            'deleted_at': volume_version.deleted_at.isoformat() if volume_version.deleted_at else None,
        })

    def put(self, request, project_id, version):
        """保存卷版本（覆盖当前版本的卷数据）"""
        outline_version_id = self._get_param(request, 'outline_version_id')
        volumes_json = self._get_param(request, 'volumes') or '[]'

        volumes_data, err_msg = VolumeService.parse_volumes_json(volumes_json)
        if err_msg:
            return JsonResponse({'success': False, 'message': err_msg}, status=400)

        project, err = self.get_project(request, project_id)
        if err:
            return err

        volume_version = VolumeService.get_volume_version(project, version)
        if volume_version is None:
            return JsonResponse({'success': False, 'message': '版本不存在'}, status=404)

        outline = None
        if outline_version_id:
            outline = get_object_or_404(Outline, pk=outline_version_id, project=project)
            binding_err = VolumeService.validate_outline_binding(project, outline)
            if binding_err:
                return JsonResponse({'success': False, 'message': binding_err}, status=400)
            switch_err = VolumeService.validate_outline_switch(volume_version, outline.pk)
            if switch_err:
                return JsonResponse({'success': False, 'message': switch_err}, status=400)

        try:
            success, err_msg = VolumeService.save_version_overwrite(volume_version, volumes_data)
        except StaleVolumeError as stale_err:
            # D8 乐观锁：编辑弹窗打开期间该卷被其他路径（如卷对话）改过 → 拒绝覆盖
            logger.warning(f"[VOLUME] 版本覆盖保存被乐观锁拒绝: {stale_err}")
            return JsonResponse({'success': False, 'message': str(stale_err)}, status=409)
        if not success:
            return JsonResponse({'success': False, 'message': err_msg}, status=400)

        # 来源大纲变更落在卷版本上（卷版本是唯一版本锚点）：空版本允许换绑
        if outline is not None and outline.pk != volume_version.outline_id:
            volume_version.outline = outline
            volume_version.save(update_fields=['outline', 'updated_at'])

        return JsonResponse({'success': True, 'version': version})

    def delete(self, request, project_id, version):
        """删除卷版本（级联软删除，D8）

        数据保留、可恢复（`restore/`）。本体打标删除，下游（卷 / 章节 / 角色 /
        时间线 / 图谱）跟随卷版本删除态。非主线版本的批量清理由大纲页
        「清理非主线版本」（`POST /outline/cleanup/`）承担。
        """
        project, err = self.get_project(request, project_id)
        if err:
            return err
        volume_version = VolumeVersion.objects.filter(
            project=project, version=version, is_deleted=False
        ).first()
        if volume_version is None:
            return JsonResponse({'success': False, 'message': '版本不存在'}, status=404)
        if VolumeService.is_version_locked(project, version):
            return JsonResponse({'success': False, 'message': '该版本已锁定，无法删除。'}, status=400)
        soft_delete_volume_version(volume_version)
        return JsonResponse({'success': True})


class ApiVolumeVersionPurgeView(BaseVolumeAPIView):
    """彻底删除卷版本API（回收站）

    仅允许「已删除且犹豫期已满（≥7 天）」的卷版本执行**物理删除**（下游 CASCADE），
    并显式清空其下游对象的向量索引与图谱节点（对齐 `ApiProjectPurgeView`）。
    与 `delete`（软删进回收站、可恢复）区分：本接口不可恢复。
    """

    def delete(self, request, project_id, version):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        volume_version = VolumeVersion.objects.filter(
            project=project, version=version
        ).first()
        if volume_version is None:
            return JsonResponse({'success': False, 'message': '版本不存在'}, status=404)
        if not volume_version.is_deleted:
            return JsonResponse(
                {'success': False, 'message': '该版本未被删除，无法彻底删除'}, status=400
            )

        now = timezone.now()
        grace_deadline = (volume_version.deleted_at or now) + timedelta(days=DELETION_GRACE_DAYS)
        if now < grace_deadline:
            remain_days = math.ceil((grace_deadline - now).total_seconds() / 86400)
            return JsonResponse({
                'success': False,
                'message': f'犹豫期未满，还剩 {remain_days} 天可恢复，暂不可彻底删除',
            }, status=400)

        try:
            VolumeService.purge_volume_version(volume_version)
        except Exception as e:
            logger.error(f"[卷版本] v{version} 彻底删除失败: {e}")
            return JsonResponse({'success': False, 'message': '彻底删除失败，请重试'}, status=500)
        return JsonResponse({'success': True})
