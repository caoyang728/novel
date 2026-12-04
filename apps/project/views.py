import json
import math
import traceback
from datetime import timedelta
from loguru import logger
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views import View
from django.http import JsonResponse, StreamingHttpResponse
from django.conf import settings
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.views import APIView, Response
from rest_framework import status
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from apps.project.models import ProjectList, GENRE_CHOICES
from apps.outline.models import Outline, OutlineChatHistory
from apps.volume.models import Volume
from apps.volume.services import VolumeService
from apps.chapter.models import ChapterList
from apps.worldview.models import WorldView
from agent.llm_client import get_llm_client, ResponseFormat
from agent.parsers import ParseError
from apps.project.base import BaseAPIView
from apps.project.schemas import PROJECT_TITLE_SCHEMA, PROJECT_INFO_SCHEMA
from utils.constants import DELETION_GRACE_DAYS
from .prompts import (
    PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT,
    PROJECT_INFO_OPTIMIZE_USER_PROMPT,
    PROJECT_TITLE_REFERENCE_FROM_OUTLINE,
    PROJECT_TITLE_REFERENCE_FROM_TITLE,
    PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT,
    PROJECT_TITLE_SUGGEST_USER_PROMPT,
    build_project_optimize_instruction,
)


def suggest_title_candidates(title: str = '', outline: str = '', user=None, project=None) -> list:
    """书名候选（返回 JSON 数组）

    传入 title → 基于当前书名改写；未传 title → 从大纲提炼；两者都没有 → 返回空列表。
    """
    if title:
        reference = PROJECT_TITLE_REFERENCE_FROM_TITLE.format(title=title)
    elif outline:
        reference = PROJECT_TITLE_REFERENCE_FROM_OUTLINE.format(outline=outline)
    else:
        return []

    # 取词 + 渲染直接引用本 app 的 prompts 常量
    prompt = PROJECT_TITLE_SUGGEST_USER_PROMPT.format(reference=reference)

    messages = [
        SystemMessage(content=PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT),
        HumanMessage(content=prompt)
    ]

    client = get_llm_client(
        user=user, scene="default", project=project,
        response_format=ResponseFormat.JSON,
        task_type='project_title_candidates',
        json_schema=PROJECT_TITLE_SCHEMA,
    )

    try:
        result = client.invoke(messages).data
    except ParseError as e:
        logger.error(f"解析书名候选响应失败: {e}")
        return []

    if isinstance(result, dict) and isinstance(result.get('titles'), list):
        return result['titles'][:5]
    return []


def enhance_project_info(title: str = '', description: str = '', worldview: str = '',
                         outline: str = '', optimize_title: bool = True,
                         optimize_description: bool = True, user=None, project=None) -> dict:
    """项目信息优化核心：一次调用产出 {title, description}

    未列入优化目标的一方原样返回（不信任模型输出）。
    服务于 /description-optimization/，并被遗留 /description/suggest/ 薄壳复用。
    """
    # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
    prompt_template = ChatPromptTemplate.from_messages([
        ("system", PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT),
        ("user", PROJECT_INFO_OPTIMIZE_USER_PROMPT)
    ])

    # 统一封装层：标准 JSON 输出（不再手写正则提取 JSON）
    client = get_llm_client(
        user=user, scene="default", project=project,
        response_format=ResponseFormat.JSON,
        task_type='project_enhance_description',
        json_schema=PROJECT_INFO_SCHEMA,
    )
    chain = prompt_template | client.runnable

    result = client.invoke_chain(chain, {
        "optimize_instruction": build_project_optimize_instruction(
            optimize_title, optimize_description
        ),
        "title": title or '（未提供，请原创一个）',
        "description": description or '（未提供，请新写一个）',
        "worldview": worldview,
        "outline": outline,
    })

    parsed = result.data if isinstance(result.data, dict) else {}
    new_title = (parsed.get('title') or '').strip()
    new_description = (parsed.get('description') or '').strip()

    # 未列入优化目标的项一律返回原值，不信任模型输出
    if not optimize_title or not new_title:
        new_title = title
    if not optimize_description or not new_description:
        new_description = description

    return {'title': new_title, 'description': new_description}


def generate_project_title():
    projects_count = ProjectList.objects.count() + 1
    return f"小说{projects_count}"


# 单章最低字数的合法区间（create / put 共用，与前端 el-input-number 的 min/max 对齐）
MIN_WORDS_PER_CHAPTER = 500
MAX_WORDS_PER_CHAPTER = 50000
# 全书计划字数区间：0 表示由 LLM 决定篇幅
MIN_PLANNED_WORDS = 10000
MAX_PLANNED_WORDS = 100000000


def _parse_min_words(raw):
    """解析单章最低字数，非法 / 越界返回 None（按「未提供」处理）"""
    try:
        value = int(raw)
    except (ValueError, TypeError):
        return None
    return value if MIN_WORDS_PER_CHAPTER <= value <= MAX_WORDS_PER_CHAPTER else None


def _parse_planned_words(raw):
    """解析全书计划字数：0 表示由 LLM 决定，其余需落在 [MIN_PLANNED_WORDS, MAX_PLANNED_WORDS]"""
    try:
        value = int(raw)
    except (ValueError, TypeError):
        return None
    if value == 0 or MIN_PLANNED_WORDS <= value <= MAX_PLANNED_WORDS:
        return value
    return None


# ============ Project Views ============

class ProjectListView(View):
    '''项目列表视图 - 根路径重定向到 index.html'''

    def get(self, request):
        return redirect('/index.html')


class ProjectCreateView(View):
    '''项目创建视图'''
    def get(self, request):
        return render(request, 'index.html')

    def post(self, request):
        title = request.POST.get('title', '')
        if not title or title.strip() == '':
            title = generate_project_title()
        description = request.POST.get('description', '')
        project = ProjectList.objects.create(title=title, description=description, user=request.user)
        # 路由参数名是 project_id（见 urls.py: '<int:project_id>/'），传 pk= 会 NoReverseMatch
        return redirect('project_detail', project_id=project.pk)


class ApiAutoSaveChatView(BaseAPIView):
    '''自动保存聊天内容（已废弃，请使用 ApiSaveProjectView）'''

    def post(self, request):
        try:
            project_id = request.data.get('project_id')
            outline = request.data.get('outline', '')
            messages = request.data.get('messages', '[]')
            create_version = request.data.get('create_version', 'false').lower() == 'true'
            title = request.data.get('title', '')
            description = request.data.get('description', '')

            messages_list = json.loads(messages) if messages else []

            if project_id:
                # 更新现有项目
                project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
            else:
                # 创建新项目
                project = ProjectList.objects.create(
                    title=title or generate_project_title(),
                    description=description or '',
                    user=request.user
                )

            # 更新项目标题和描述
            if title and project.title != title:
                project.title = title
                project.save()
            if description is not None and project.description != description:
                project.description = description
                project.save()

            # 只保存大纲内容到 Outline（聊天记录由 ChatNewOutlineStreamView 保存）
            # 槽位行必须绑定一个已锁定的世界观版本（R1）
            from apps.worldview.models import WorldView
            locked_worldview = WorldView.objects.filter(
                project=project, is_locked=True, is_deleted=False
            ).order_by('-version').first()
            if locked_worldview is None:
                return JsonResponse(
                    {'success': False, 'error': '请先锁定世界观，再保存大纲'}, status=400
                )
            building_version = Outline.get_or_create_building(project, locked_worldview)
            building_version.content = outline
            building_version.save()

            # 如果是手动保存（create_version=true），创建新版本
            if create_version and outline:
                # 检查是否已存在 version=1 的版本
                existing_version = project.outlines.filter(
                    is_deleted=False,
                    version=1
                ).first()

                if existing_version:
                    # 更新现有版本
                    existing_version.content = outline
                    existing_version.save()
                else:
                    # 创建新版本 version=1
                    # 注：Outline.is_current 字段已在迁移 0006 移除，不再传该参数
                    Outline.objects.create(
                        project=project,
                        worldview=locked_worldview,
                        version=1,
                        content=outline,
                        is_locked=False
                    )
                # 将 version=0 的版本标记为已删除（如果存在）
                project.outlines.filter(
                    is_deleted=False,
                    version=0
                ).update(is_deleted=True)

            return JsonResponse({
                'success': True,
                'project_id': project.id
            })
        except Exception as e:
            traceback.print_exc()
            return JsonResponse({'success': False, 'error': str(e)})


class ProjectDetailView(View):
    '''项目详情视图'''
    def get(self, request, project_id):
        # 页面只负责渲染 HTML，数据由前端通过 API 获取
        # 这样未登录用户也能访问页面，然后由前端处理登录
        return render(request, 'project.html')


class ProjectUpdateTitleView(View):
    '''项目更新标题视图'''
    def post(self, request, project_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        title = request.POST.get('title')
        if title:
            project.title = title
            project.save()
        return JsonResponse({'success': True, 'title': project.title})


class ProjectUpdateInfoView(View):
    '''项目更新信息视图'''
    def post(self, request, project_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        title = request.POST.get('title')
        description = request.POST.get('description')
        
        if title:
            project.title = title
        if description is not None:
            project.description = description
        
        project.save()
        return JsonResponse({'success': True})


# ============ 新页面视图 ============

class OutlineBuilderView(View):
    '''大纲构建页面视图'''
    def get(self, request, project_id):
        return render(request, 'outline.html')


class TimelineView(View):
    '''时间线页面视图'''
    def get(self, request, project_id):
        return render(request, 'timeline.html')


class VolumeView(View):
    '''卷管理页面视图'''
    def get(self, request, project_id):
        return render(request, 'volume.html')


class ChapterGeneratorView(View):
    '''章节生成页面视图'''
    def get(self, request, project_id):
        return render(request, 'chapter.html')


class ContentManagerView(View):
    '''内容管理页面视图'''
    def get(self, request, project_id):
        return render(request, 'chapter.html')


class NoteView(View):
    '''随手记页面视图'''
    def get(self, request, project_id):
        return render(request, 'note.html')


class CharacterView(View):
    '''人物管理页面视图'''
    def get(self, request, project_id):
        return render(request, 'character.html')


class GraphView(View):
    '''知识图谱页面视图'''
    def get(self, request, project_id):
        return render(request, 'graph.html')


class WorldviewView(View):
    '''世界观管理页面视图'''
    def get(self, request, project_id):
        return render(request, 'worldview.html')


class WorldviewChatView(View):
    '''世界观聊天构建页面视图'''
    def get(self, request, project_id):
        return render(request, 'worldview_chat.html')


# ============ Project API Views ============

class ApiProjectListView(BaseAPIView):
    '''项目列表API'''

    def get(self, request):
        # deleted=1/true/yes 查看回收站（已删除书籍），否则查看正常书籍
        deleted_param = str(request.GET.get('deleted', '')).strip().lower()
        only_deleted = deleted_param in ('1', 'true', 'yes')
        projects = ProjectList.objects.filter(user=request.user, is_deleted=only_deleted).order_by('-created_at')

        projects_data = []
        for project in projects:
            outlines = project.outlines.filter().order_by('-version')
            version_count = outlines.count()
            latest_outline = outlines.first()
            projects_data.append({
                'id': project.id,
                'title': project.title,
                'description': project.description,
                'genre': project.genre,
                'min_words_per_chapter': project.min_words_per_chapter,
                'planned_words': project.planned_words,
                'status': 'completed' if project.finalized else ('writing' if latest_outline and latest_outline.is_locked else 'draft'),
                'version_count': version_count,
                'latest_version_number': latest_outline.version if latest_outline else 0,
                'is_deleted': project.is_deleted,
                'deleted_at': project.deleted_at.isoformat() if project.deleted_at else None,
                'created_at': project.created_at.strftime('%Y-%m-%d %H:%M'),
                'updated_at': project.updated_at.strftime('%Y-%m-%d %H:%M')
            })
        return JsonResponse({'success': True, 'projects': projects_data})


class ApiProjectDetailView(BaseAPIView):
    '''项目详情API视图（GET/PUT/DELETE）'''

    def get(self, request, pk):
        try:
            project = get_object_or_404(ProjectList, pk=pk, user=request.user)
            view_type = request.GET.get('view', 'novel')
            version_id = request.GET.get('version')

            outlines = project.outlines.filter(is_deleted=False).order_by('-created_at')
            deleted_outlines = project.outlines.filter(is_deleted=True).order_by('-created_at')
            volume_versions = Volume.objects.filter(project=project, volume_version__is_deleted=False).select_related('volume_version').order_by('-created_at')

            outline_data = [{
                'pk': v.pk,
                'version_number': v.version,
                'is_locked': v.is_locked,
                'updated_at': v.updated_at.strftime('%Y-%m-%d %H:%M'),
                'content': v.content if view_type == 'outline' and str(v.pk) == str(version_id) else None
            } for v in outlines]

            deleted_outline_data = [{
                'pk': v.pk,
                'version_number': v.version,
                'updated_at': v.updated_at.strftime('%Y-%m-%d %H:%M')
            } for v in deleted_outlines]

            volume_data = [{
                'pk': v.pk,
                'version': v.volume_version.version,
                'volume_number': v.volume_number,
                'is_locked': v.is_locked,
                'updated_at': v.updated_at.strftime('%Y-%m-%d %H:%M')
            } for v in volume_versions]

            selected_outline = None
            selected_volume = None
            selected_chapter = None
            chapter_versions = []

            if view_type == 'outline' and version_id:
                try:
                    selected_outline = Outline.objects.get(pk=version_id, project=project, is_deleted=False)
                except Outline.DoesNotExist:
                    pass
            elif view_type == 'volume' and version_id:
                try:
                    selected_volume = Volume.objects.filter(
                        project=project,
                        volume_version__version=version_id,
                        volume_version__is_deleted=False,
                    ).first()
                    if selected_volume:
                        chapters = ChapterList.objects.filter(
                            volume__project=project,
                            volume__volume_version__version=version_id,
                        ).order_by('chapter_number')
                        chapter_versions = [{
                            'pk': c.pk,
                            'chapter_number': c.chapter_number,
                            'title': c.title,
                            'status': c.status,
                            'updated_at': c.updated_at.strftime('%Y-%m-%d %H:%M')
                        } for c in chapters]
                except Exception:
                    pass
            elif view_type == 'chapter' and version_id:
                try:
                    selected_chapter = ChapterList.objects.get(pk=version_id)
                except ChapterList.DoesNotExist:
                    pass

            latest_outline = outlines.order_by('-version').first()
            return JsonResponse({
                'success': True,
                'project': {
                    'pk': project.pk,
                    'title': project.title,
                    'description': project.description,
                    'genre': project.genre,
                    'status': project.status,
                    'finalized': project.finalized,
                    'min_words_per_chapter': project.min_words_per_chapter,
                    'planned_words': project.planned_words,
                    'version_count': outlines.count(),
                    'latest_version_number': latest_outline.version if latest_outline else 0,
                    'created_at': project.created_at.strftime('%Y-%m-%d %H:%M'),
                    'updated_at': project.updated_at.strftime('%Y-%m-%d %H:%M')
                },
                'view_type': view_type,
                'outline_versions': outline_data,
                'deleted_outline_versions': deleted_outline_data,
                'volume_versions': volume_data,
                'selected_outline': {
                    'pk': selected_outline.pk,
                    'version_number': selected_outline.version,
                    'content': selected_outline.content,
                    'is_locked': selected_outline.is_locked,
                    'created_at': selected_outline.created_at.strftime('%Y-%m-%d %H:%M'),
                    'updated_at': selected_outline.updated_at.strftime('%Y-%m-%d %H:%M')
                } if selected_outline else None,
                'selected_volume': {
                    'pk': selected_volume.pk,
                    'version': selected_volume.volume_version.version,
                    'content': VolumeService.outline_text(selected_volume),
                    'is_locked': selected_volume.is_locked,
                    'created_at': selected_volume.created_at.strftime('%Y-%m-%d %H:%M'),
                    'updated_at': selected_volume.updated_at.strftime('%Y-%m-%d %H:%M')
                } if selected_volume else None,
                'selected_chapter': {
                    'pk': selected_chapter.pk,
                    'chapter_number': selected_chapter.chapter_number,
                    'title': selected_chapter.title,
                    'content': selected_chapter.content,
                    'is_finalized': selected_chapter.is_finalized,
                    'created_at': selected_chapter.created_at.strftime('%Y-%m-%d %H:%M'),
                    'updated_at': selected_chapter.updated_at.strftime('%Y-%m-%d %H:%M')
                } if selected_chapter else None,
                'chapter_versions': chapter_versions
            })
        except Exception as e:
            traceback.print_exc()
            return JsonResponse({'success': False, 'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def put(self, request, pk):
        """更新项目"""
        try:
            project = get_object_or_404(ProjectList, pk=pk, user=request.user)
            title = request.data.get('title', '').strip()
            description = request.data.get('description', '')
            genre = request.data.get('genre')
            min_words = request.data.get('min_words_per_chapter')
            planned_words = request.data.get('planned_words')

            if title and title != project.title:
                if ProjectList.objects.filter(user=request.user, title=title, is_deleted=False).exclude(pk=pk).exists():
                    return JsonResponse({'success': False, 'error': '该项目名称已存在'}, status=400)
                project.title = title
            if description is not None:
                project.description = description
            if genre is not None:
                valid_genres = [g[0] for g in GENRE_CHOICES]
                if genre in valid_genres:
                    project.genre = genre
            if min_words is not None:
                mw = _parse_min_words(min_words)
                if mw is not None:
                    project.min_words_per_chapter = mw
            if planned_words is not None:
                pw = _parse_planned_words(planned_words)
                if pw is not None:
                    project.planned_words = pw

            project.save()
            return JsonResponse({'success': True})
        except Exception as e:
            logger.error(f'[PUT] project update failed: {e}')
            return JsonResponse({'success': False, 'error': str(e)})

    def delete(self, request, pk):
        """软删除项目（移入回收站，7 天犹豫期内可恢复）"""
        try:
            project = get_object_or_404(ProjectList, pk=pk, user=request.user)
            project.is_deleted = True
            project.deleted_at = timezone.now()
            project.save()
            # TODO(回收站): 软删除阶段刻意不清理向量索引与知识图谱，保证恢复后下游数据完整可查；
            #   清理统一由 ApiProjectPurgeView（犹豫期满后的物理删除）负责调用 delete_project_stores。
            #   若后续引入「犹豫期满自动物理删除」的定时任务，必须复用同一套清理逻辑，
            #   并与世界观 / 大纲 / 卷版本三锚点的级联软删规则保持一致。
            return Response({'success': True})
        except Exception as e:
            return Response({'success': False, 'message': 'internal server error'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class ApiProjectRestoreView(BaseAPIView):
    '''恢复已删除项目API（回收站）

    恢复后若同用户已存在同名且未删除的书，则自动改名规避唯一约束冲突。
    '''

    def post(self, request, pk):
        try:
            project = get_object_or_404(ProjectList, pk=pk, user=request.user)
            if not project.is_deleted:
                return JsonResponse({'success': False, 'error': '该书籍未被删除，无需恢复'}, status=400)

            # 同用户存在同名存活书籍时自动改名：原名（已恢复）、原名（已恢复2）...
            title = project.title
            if ProjectList.objects.filter(user=request.user, title=title, is_deleted=False).exists():
                base_title = title
                suffix = 1
                while True:
                    suffix_part = '' if suffix == 1 else str(suffix)
                    candidate = f'{base_title}（已恢复{suffix_part}）'
                    if not ProjectList.objects.filter(user=request.user, title=candidate, is_deleted=False).exists():
                        title = candidate
                        break
                    suffix += 1

            project.title = title
            project.is_deleted = False
            project.deleted_at = None
            project.save()
            return JsonResponse({'success': True, 'title': title})
        except Exception as e:
            logger.error(f'[POST] project restore failed: {e}')
            return JsonResponse({'success': False, 'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class ApiProjectPurgeView(BaseAPIView):
    '''彻底删除项目API（回收站）

    仅允许「已删除且犹豫期已满（≥7 天）」的书籍执行物理删除（下游 CASCADE），
    并显式清空向量索引与知识图谱。
    '''

    def delete(self, request, pk):
        try:
            project = get_object_or_404(ProjectList, pk=pk, user=request.user)
            if not project.is_deleted:
                return JsonResponse({'success': False, 'error': '该书籍未被删除，无法彻底删除'}, status=400)

            now = timezone.now()
            grace_deadline = (project.deleted_at or now) + timedelta(days=DELETION_GRACE_DAYS)
            if now < grace_deadline:
                remain_days = math.ceil((grace_deadline - now).total_seconds() / 86400)
                return JsonResponse(
                    {'success': False, 'error': f'犹豫期未满，还剩 {remain_days} 天可恢复，暂不可彻底删除'},
                    status=400,
                )

            project_id = project.pk
            # 物理删除触发下游外键 CASCADE，随后显式清空向量与图谱（外键清理仅覆盖 ORM 关联对象）
            project.delete()
            from apps.knowledge.services import delete_project_stores
            delete_project_stores(project_id)
            return JsonResponse({'success': True})
        except Exception as e:
            logger.error(f'[DELETE] project purge failed: {e}')
            return JsonResponse({'success': False, 'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class ApiProjectCreateView(BaseAPIView):
    '''创建项目API'''

    def post(self, request):
        try:
            title = request.data.get('title', '').strip()
            description = request.data.get('description', '')
            genre = request.data.get('genre', 'general')

            if not title:
                title = generate_project_title()

            # 验证题材类型
            valid_genres = [g[0] for g in GENRE_CHOICES]
            if genre not in valid_genres:
                genre = 'general'

            # 检查同名项目是否存在
            if ProjectList.objects.filter(user=request.user, title=title, is_deleted=False).exists():
                return JsonResponse({'success': False, 'error': '该项目名称已存在'}, status=400)

            # 创建时的字数设置（非法 / 越界按「未提供」处理，回落到模型默认值）
            min_words = _parse_min_words(request.data.get('min_words_per_chapter'))
            planned_words = _parse_planned_words(request.data.get('planned_words'))

            create_kwargs = {'title': title, 'description': description, 'genre': genre, 'user': request.user}
            if min_words is not None:
                create_kwargs['min_words_per_chapter'] = min_words
            if planned_words is not None:
                create_kwargs['planned_words'] = planned_words

            project = ProjectList.objects.create(**create_kwargs)

            # 同步创建世界观文档和大纲初始版本
            WorldView.objects.create(project=project, version=1)
            # 注：Outline.is_current 字段已在迁移 0006 移除，不再传该参数
            Outline.objects.create(
                project=project, version=0,
                content=''
            )

            return JsonResponse({
                'success': True,
                'project': {
                    'id': project.id,
                    'title': project.title,
                    'description': project.description,
                    'genre': project.genre,
                    'created_at': project.created_at.strftime('%Y-%m-%d %H:%M')
                }
            })
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})


class ApiProjectFinalizeView(BaseAPIView):
    '''项目定稿API'''

    def post(self, request, pk):
        try:
            project = get_object_or_404(ProjectList, pk=pk, user=request.user)
            
            project.outlines.filter(is_deleted=False, is_locked=True).update(is_locked=False)
            
            latest_version = project.outlines.filter(is_deleted=False).order_by('-version').first()
            if latest_version:
                latest_version.is_locked = True
                latest_version.save()
            
            project.finalized = True
            project.save()
            return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})


class ApiProjectStatsView(BaseAPIView):
    '''项目统计API视图'''

    def get(self, request, pk):
        try:
            project = get_object_or_404(ProjectList, pk=pk, user=request.user)
            
            volume_count = Volume.objects.filter(project=project, volume_version__is_deleted=False).count()
            
            chapters = ChapterList.objects.filter(volume__project=project)

            chapter_count = chapters.count()
            chapter_with_summary = chapters.exclude(summary__isnull=True).exclude(summary='').count()
            chapter_with_content = chapters.exclude(content__isnull=True).exclude(content='').count()
            chapter_finalized = chapters.filter(volume__is_locked=True).count()
            chapter_published = chapters.filter(status=ChapterList.STATUS_PUBLISHED).count()
            
            return JsonResponse({
                'success': True,
                'volume_count': volume_count,
                'chapter_count': chapter_count,
                'chapter_with_summary': chapter_with_summary,
                'chapter_with_content': chapter_with_content,
                'chapter_finalized': chapter_finalized,
                'chapter_published': chapter_published
            })
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)




class ApiTitleSuggestView(BaseAPIView):
    """AI生成书名建议API（遗留接口，内部复用书名候选提示词）"""

    def post(self, request, pk):
        try:
            outline = request.data.get('outline', '')
            project_id = pk
            project = None
            
            # 如果提供了project_id，从项目获取大纲内容
            if project_id:
                try:
                    project = ProjectList.objects.get(pk=project_id, user=request.user)
                    # 获取项目的大纲内容（优先定稿版本，无定稿则取version最大的）
                    outline_obj = project.outlines.filter(is_deleted=False).order_by('-is_locked', '-version').first()
                    if outline_obj and outline_obj.content:
                        outline = outline_obj.content
                except ProjectList.DoesNotExist:
                    return JsonResponse({'success': False, 'message': '项目不存在'})
            
            if not outline:
                return JsonResponse({'success': False, 'message': '请提供大纲内容'})

            titles = suggest_title_candidates(outline=outline, user=request.user, project=project)
            
            return JsonResponse({'success': True, 'titles': titles})
        except Exception as e:
            logger.error(f"生成书名失败: {e}")
            return JsonResponse({'success': False, 'message': str(e)})


class ApiTitleCandidatesView(BaseAPIView):
    """AI 书名候选 API - 非流式

    传入 title（当前书名）→ 基于当前书名发散改写；
    未传 title → 基于大纲从零发散；大纲也缺失时返回空列表 + notice，不报错。
    """

    def post(self, request, pk):
        try:
            title = (request.data.get('title') or '').strip()

            try:
                project = ProjectList.objects.get(pk=pk, user=request.user)
            except ProjectList.DoesNotExist:
                return JsonResponse({'success': False, 'message': '项目不存在'})

            titles = []
            used_context = []
            notice = ''

            if title:
                titles = suggest_title_candidates(title=title, user=request.user, project=project)
                used_context.append('title')
            else:
                outline = project.outlines.filter(
                    is_deleted=False
                ).order_by('-is_locked', '-version').first()
                outline_content = (outline.content or '') if outline else ''

                if outline_content:
                    titles = suggest_title_candidates(
                        outline=outline_content, user=request.user, project=project
                    )
                    used_context.append('outline')
                else:
                    notice = '当前项目还没有大纲，暂时无法给出书名候选，建议先构建大纲。'

            return JsonResponse({
                'success': True,
                'titles': titles,
                'used_context': used_context,
                'notice': notice,
            })
        except Exception as e:
            logger.error(f"生成书名候选失败: {e}")
            return JsonResponse({'success': False, 'message': str(e)})


class ApiDescriptionSuggestView(BaseAPIView):
    """AI生成简介建议API（遗留接口，内部复用项目信息优化提示词）"""

    def post(self, request, pk):
        try:
            outline = request.data.get('outline', '')
            project_id = pk
            project = None
            
            # 如果提供了project_id，从项目获取大纲内容
            if project_id:
                try:
                    project = ProjectList.objects.get(pk=project_id, user=request.user)
                    # 获取项目的大纲内容（优先定稿版本，无定稿则取version最大的）
                    outline_obj = project.outlines.filter(is_deleted=False).order_by('-is_locked', '-version').first()
                    
                    if outline_obj and outline_obj.content:
                        outline = outline_obj.content
                except ProjectList.DoesNotExist:
                    return JsonResponse({'success': False, 'message': '项目不存在'})
            
            if not outline:
                return JsonResponse({'success': False, 'message': '请提供大纲内容'})

            result = enhance_project_info(outline=outline, user=request.user, project=project)
            
            return JsonResponse({'success': True, 'description': result['description']})
        except Exception as e:
            logger.error(f"生成简介失败: {e}")
            return JsonResponse({'success': False, 'message': str(e)})


class ApiSaveProjectView(BaseAPIView):
    """保存项目API（创建或更新项目）"""

    def post(self, request):
        try:
            project_id = request.data.get('project_id')
            title = request.data.get('title', '')
            description = request.data.get('description', '')
            outline = request.data.get('outline', '')
            messages = request.data.get('messages', '[]')
            
            messages_list = json.loads(messages) if messages else []

            if project_id:
                project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
                if title and project.title != title:
                    project.title = title
                if description is not None and project.description != description:
                    project.description = description
                project.save()
            else:
                project = ProjectList.objects.create(
                    title=title or generate_project_title(),
                    description=description or '',
                    user=request.user
                )

            # 槽位行必须绑定一个已锁定的世界观版本（R1）
            from apps.worldview.models import WorldView
            locked_worldview = WorldView.objects.filter(
                project=project, is_locked=True, is_deleted=False
            ).order_by('-version').first()
            if locked_worldview is None:
                return JsonResponse(
                    {'success': False, 'error': '请先锁定世界观，再保存大纲'}, status=400
                )
            building_version = Outline.get_or_create_building(project, locked_worldview)
            building_version.content = outline
            building_version.save()

            for msg in messages_list:
                OutlineChatHistory.objects.create(
                    outline=building_version,
                    role=msg.get('role', 'user'),
                    content=msg.get('content', '')
                )

            if outline:
                existing_version = project.outlines.filter(
                    is_deleted=False,
                    version=1
                ).first()

                if existing_version:
                    existing_version.content = outline
                    existing_version.save()
                else:
                    # 注：Outline.is_current 字段已在迁移 0006 移除，不再传该参数
                    Outline.objects.create(
                        project=project,
                        worldview=locked_worldview,
                        version=1,
                        content=outline,
                        is_locked=False
                    )
                project.outlines.filter(
                    is_deleted=False,
                    version=0
                ).update(is_deleted=True)

            return JsonResponse({
                'success': True,
                'project_id': project.id
            })
        except Exception as e:
            traceback.print_exc()
            logger.error(f"保存项目失败: {e}")
            return JsonResponse({'success': False, 'message': str(e)})


class ApiEnhanceDescriptionView(BaseAPIView):
    """AI 优化项目信息（书名 + 简介）API - 非流式

    按钮触发 → 等待返回 → 前端「应用」后再保存。
    支持只优化书名 / 只优化简介 / 同时优化；未列入优化目标的一方原样返回。
    素材（世界观 / 大纲）缺失时不报错，降级并返回 notice 提示。
    """

    @staticmethod
    def _build_notice(used_context: list) -> str:
        """素材缺失提示（无缺失则返回空串）。"""
        if not used_context:
            return '当前项目还没有世界观和大纲，本次仅基于已有信息优化，完善素材后效果更好。'
        if 'outline' not in used_context:
            return '当前项目还没有大纲，本次未参考大纲，完善后可再优化一次。'
        if 'worldview' not in used_context:
            return '当前项目还没有世界观，本次未参考世界观设定，完善后可再优化一次。'
        return ''

    def post(self, request, pk=None):
        try:
            title = (request.data.get('title') or '').strip()
            description = (request.data.get('description') or '').strip()
            optimize_title = request.data.get('optimize_title', True)
            optimize_description = request.data.get('optimize_description', True)
            project_id = pk

            if not optimize_title and not optimize_description:
                return JsonResponse({'success': False, 'error': '请至少选择一项优化目标'})

            if not title and not description:
                return JsonResponse({'success': False, 'error': '请提供书名或描述内容'})

            project = None
            worldview = ''
            outline = ''
            used_context = []

            if project_id:
                try:
                    project = ProjectList.objects.get(pk=project_id, user=request.user)
                except ProjectList.DoesNotExist:
                    return JsonResponse({'success': False, 'error': '项目不存在'})

                latest_version = project.outlines.filter(
                    is_deleted=False
                ).order_by('-version').first()

                if latest_version and latest_version.content:
                    outline = latest_version.content
                    used_context.append('outline')

                worldview_doc = WorldView.objects.filter(
                    project=project, is_deleted=False
                ).order_by('-version').first()

                if worldview_doc and worldview_doc.content:
                    worldview = worldview_doc.content
                    used_context.append('worldview')

            result = enhance_project_info(
                title=title,
                description=description,
                worldview=worldview,
                outline=outline,
                optimize_title=optimize_title,
                optimize_description=optimize_description,
                user=request.user,
                project=project,
            )

            return JsonResponse({
                'success': True,
                'title': result['title'],
                'description': result['description'],
                'used_context': used_context,
                'notice': self._build_notice(used_context),
            })

        except Exception as e:
            traceback.print_exc()
            logger.error(f"AI完善描述失败: {e}")
            return JsonResponse({'success': False, 'error': str(e)})
