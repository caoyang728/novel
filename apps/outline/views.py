import json
from loguru import logger
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.db import close_old_connections, transaction

from agent.llm_client import ResponseFormat, get_llm_client
from agent.llm_sse import llm_sse_response

from apps.project.base import BaseAPIView
# 索引显式触发入口：大纲内容 / 锁定状态变更后由写入方主动触发重建
from apps.knowledge.services import delete_outlines_index, sync_outline_index
from apps.outline.models import Outline, OutlineChatHistory
from apps.outline.services import OutlineService
from apps.worldview.services import restore_outline, soft_delete_outline
from apps.project.utils import validate_patch_data, build_length_target_hint
from apps.worldview.models import WorldView
from .prompts import (
    OUTLINE_BUILD_USER_PROMPT,
    OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT,
    OUTLINE_CONFLICT_CHECK_USER_PROMPT,
    build_outline_system_prompt,
)
from .schemas import OUTLINE_BUILD_SCHEMA, OUTLINE_CONFLICT_CHECK_SCHEMA


class BaseOutlineAPIView(BaseAPIView):
    """大纲API基础类 - 继承项目基础类，添加大纲相关工具方法"""

    @staticmethod
    def get_locked_worldview(project, worldview_id):
        """解析并校验目标世界观版本：必须存在且已锁定（R1/R2）

        返回 (worldview, error_response)；成功时 error_response 为 None。
        """
        if not worldview_id:
            return None, JsonResponse(
                {'success': False, 'error': '缺少 worldview_id 参数'}, status=400
            )
        worldview = WorldView.objects.filter(
            pk=worldview_id, project=project, is_deleted=False
        ).first()
        if not worldview:
            return None, JsonResponse(
                {'success': False, 'error': '世界观版本不存在'}, status=400
            )
        if not worldview.is_locked:
            return None, JsonResponse(
                {'success': False, 'error': '该世界观尚未锁定，请先锁定后再创建大纲'}, status=400
            )
        return worldview, None

    @staticmethod
    def count_outline_volume_references(outline):
        """统计某大纲被多少条卷引用（R7 引用检查）

        引用锚点已上移到 `VolumeVersion`（卷版本 → 大纲）：软删版本不计入引用。
        """
        return outline.volume_versions.filter(is_deleted=False).count()


# ============ 补丁应用 ============

def _apply_patches(data, base_content):
    """应用 patch_list 到大纲内容，返回结果字典"""
    patch_list = data.get('patch_list', [])
    reply = data.get('reply', '')
    question = data.get('question', '')
    options = data.get('options', [])

    result_text = base_content
    applied_count = 0
    edits_summary = []

    for patch in patch_list:
        old_snippet = patch.get('old_snippet', '')
        new_snippet = patch.get('new_snippet', '')

        if not old_snippet:
            # 新增内容（大纲为空或追加）
            if not result_text.strip():
                result_text = new_snippet
            else:
                result_text = result_text.rstrip('\n') + '\n\n' + new_snippet
            applied_count += 1
            edits_summary.append({'type': 'add', 'preview': new_snippet[:80]})
            continue

        count = result_text.count(old_snippet)
        if count == 0:
            logger.warning(f'[OUTLINE] Patch未匹配: old_snippet={old_snippet[:60]}...')
            edits_summary.append({'type': 'failed', 'preview': old_snippet[:60]})
            continue
        if count > 1:
            logger.warning(f'[OUTLINE] Patch多处匹配({count}次): old_snippet={old_snippet[:60]}...')
            edits_summary.append({'type': 'ambiguous', 'preview': old_snippet[:60]})
            continue

        result_text = result_text.replace(old_snippet, new_snippet, 1)
        applied_count += 1
        edits_summary.append({'type': 'replace', 'old': old_snippet[:60], 'new': new_snippet[:80]})

    # 选项统一走 options 字段（历史上曾从 question 里按 👉 前缀抠，已废弃）
    return {
        'new_content': result_text,
        'reply': reply,
        'question': question,
        'options': list(options) if isinstance(options, list) else [],
        'edits_applied': applied_count,
        'edits_total': len(patch_list),
        'edits_summary': edits_summary,
    }


class ApiChatOutlineView(BaseOutlineAPIView):
    """大纲对话流式构建（patch_list 增量补丁协议）

    请求体：{ message, worldview_id, messages, current_outline? }
    流程：LLM 输出 JSON patch → 后端应用补丁 → 分块推送完整大纲 → complete
    输出协议：status / chunk（字段 `content`）/ complete（扁平）/ error

    对话与聊天历史挂在该 (project, worldview) 的**槽位行**（version=0）上；
    槽位行首次保存时原地升级为正式版本，聊天历史 FK 不动。
    """

    # 输入长度限制
    MAX_USER_INPUT_LENGTH = 5000
    MAX_OUTLINE_LENGTH = 200000
    MAX_ROUNDS = 3
    MAX_REPAIR_ATTEMPTS = 3
    #: 大纲预览分片大小（字符）
    DOC_CHUNK_SIZE = 50

    def post(self, request, project_id):
        project_id = project_id or request.data.get('project_id')
        user_input = request.data.get('message', '')
        current_outline = request.data.get('current_outline', '')
        worldview_id = request.data.get('worldview_id')

        if not project_id:
            return JsonResponse({'success': False, 'error': 'project_id 参数不能为空'}, status=400)

        if not user_input.strip():
            return JsonResponse({'success': False, 'error': '消息内容不能为空'}, status=400)

        if len(user_input) > self.MAX_USER_INPUT_LENGTH:
            return JsonResponse({'success': False, 'error': f'消息内容不能超过{self.MAX_USER_INPUT_LENGTH}字符'}, status=400)

        if len(current_outline) > self.MAX_OUTLINE_LENGTH:
            return JsonResponse({'success': False, 'error': f'大纲内容不能超过{self.MAX_OUTLINE_LENGTH}字符'}, status=400)

        project = self.get_project_or_404(request, project_id)

        # R2：只有已锁定的世界观才能创建/生成大纲
        worldview, err = self.get_locked_worldview(project, worldview_id)
        if err:
            return err

        # 从 project 获取题材（不从子模型读取）
        genre = project.genre or 'general'

        # 前端传来的历史对话消息（避免从数据库读取已放弃的对话）
        history_messages = request.data.get('messages', [])

        # 获取上下文：分别调用，不走 get_project_context（去掉 timeline）
        # 世界观按**本次选定的槽位版本**取词，而非「最新未删除版本」
        worldview_context = self.get_worldview_context(project, worldview)
        characters_context = self.get_characters_context(project)
        logger.info(f'[OUTLINE] genre={genre}, worldview_id={worldview.pk}, '
                    f'worldview_len={len(worldview_context)}, characters_len={len(characters_context)}')

        # 持久化用户消息（操作该世界观的槽位行）
        outline = Outline.get_or_create_building(project, worldview)
        OutlineChatHistory.objects.create(
            outline=outline, role='user', content=user_input
        )

        # 补丁基准：前端传来的当前大纲内容
        base_content = current_outline or ''

        # 构建提示词：层1 基础约束层 + 层2 协议约束层 + 层3 题材约束层 + 层4 上下文层，统一走组装函数
        # 篇幅目标：作者在项目里指定了计划字数就据此收敛分卷，未指定则要求 LLM 在对话中先行确认
        system_prompt = build_outline_system_prompt(
            genre=genre,
            worldview_context=worldview_context,
            characters_context=characters_context,
            current_outline=base_content or '',
            novel_name=project.title,
            length_target=build_length_target_hint(
                project.planned_words, project.min_words_per_chapter,
                ask_when_missing=True,
            ),
        )

        # 构建消息列表：system + history + user
        messages = [("system", system_prompt)]
        # 使用前端传入的历史消息（格式：[{role: 'user'|'assistant', content: '...'}]）
        for msg in history_messages:
            role = msg.get('role', 'user')
            content = msg.get('content', '')
            if role in ('user', 'assistant') and content:
                messages.append((role, content))
        messages.append(("user", OUTLINE_BUILD_USER_PROMPT.format(user_input=user_input)))

        def _apply_patches_response(item):
            """应用补丁 → 持久化助手消息 → 返回扁平 complete 载荷

            传入的是最终 `LLMResponse`（`data` 为已通过 `validate_patch_data` 的 patch JSON）。
            """
            close_old_connections()
            data = item.data if isinstance(item.data, dict) else {}
            result = _apply_patches(data, base_content)

            new_content = result.get('new_content', '')
            assistant_reply = result.get('reply') or ''
            assistant_question = result.get('question') or ''
            options = result.get('options', [])

            logger.info(f'[OUTLINE] patches: applied={result.get("edits_applied", 0)}/{result.get("edits_total", 0)}, '
                        f'reply_len={len(assistant_reply)}, question_len={len(assistant_question)}, '
                        f'content_len={len(new_content)}')

            # 持久化助手消息：content 存 reply + question（只写不回读，保持消息日志完整）
            history_content = '\n\n'.join(t for t in (assistant_reply, assistant_question) if t) or '大纲已更新'
            OutlineChatHistory.objects.create(
                outline=outline, role='assistant',
                content=history_content,
            )

            return {
                'reply': assistant_reply,
                'question': assistant_question or None,
                'content': new_content or base_content,
                'options': options,
                'edits_applied': result.get('edits_applied', 0),
                'edits_total': result.get('edits_total', 0),
            }

        def _outline_chunks(value):
            """把应用补丁后的完整大纲分片推送（前端左侧实时刷新）"""
            content = (value or {}).get('content') or ''
            if not content.strip() or content.strip() == base_content.strip():
                return []
            return [content[i:i + self.DOC_CHUNK_SIZE]
                    for i in range(0, len(content), self.DOC_CHUNK_SIZE)]

        client = get_llm_client(
            user=request.user, scene='outline_build', project=project,
            response_format=ResponseFormat.JSON,
            # schema 就近定义在本 app（见 apps/outline/schemas.py），调用时显式传入
            json_schema=OUTLINE_BUILD_SCHEMA,
        )

        return llm_sse_response(
            client,
            messages=messages,
            structured=True,
            structured_kwargs={
                'post_validate': validate_patch_data,
                'preferred_keys': ('patch_list',),
                'max_rounds': self.MAX_ROUNDS,
            },
            timeout=600,
            error_msg='大纲生成失败，请重试',
            post_process=_apply_patches_response,
            post_chunks=_outline_chunks,
        )


class ApiSaveOutlineView(BaseOutlineAPIView):
    """保存大纲

    两条路径：
    - 槽位行原地升级（`version_id` 指向 version=0 的行）：赋项目内下一个全局版本号，写入正文；
      聊天历史 FK 不动，无迁移
    - 另存新版本（`new_version=true`）：新建版本行（正文复制自当前），聊天历史留在原行
    """

    MAX_CONTENT_LENGTH = 200000

    def post(self, request, project_id):
        project_id = project_id or request.data.get('project_id')
        content = request.data.get('content')
        new_version = request.data.get('new_version', 'false') == 'true'
        version_id = request.data.get('version_id')
        last_question = request.data.get('last_question', '')
        last_options = request.data.get('last_options', [])

        if not project_id:
            return JsonResponse({'success': False, 'error': 'project_id 参数不能为空'}, status=400)

        if not content or not content.strip():
            return JsonResponse({'success': False, 'error': '大纲内容不能为空'}, status=400)

        if len(content) > self.MAX_CONTENT_LENGTH:
            return JsonResponse({'success': False, 'error': f'大纲内容不能超过{self.MAX_CONTENT_LENGTH}字符'}, status=400)

        project = self.get_project_or_404(request, project_id)

        with transaction.atomic():
            if new_version:
                # 另存新版本：正文复制自当前版本，世界观沿用当前版本绑定
                source = None
                if version_id:
                    source = get_object_or_404(
                        Outline, pk=version_id, project=project, is_deleted=False
                    )
                if source is None:
                    return JsonResponse(
                        {'success': False, 'error': '另存需要指定来源版本'}, status=400
                    )
                # 注意：锁定只约束「修改来源版本本身」（见下方 elif 分支），不禁止另存。
                # 另存是新建独立版本、不写入来源版本，与世界观页「另存始终可用」保持一致。
                outline = Outline.objects.create(
                    project=project,
                    worldview=source.worldview,
                    version=Outline.next_version_number(project),
                    content=content,
                    last_question=last_question or '',
                    last_options=last_options or [],
                )
            elif version_id:
                outline = get_object_or_404(
                    Outline, pk=version_id, project=project, is_deleted=False
                )
                if outline.is_locked:
                    return JsonResponse({'success': False, 'error': '当前版本已锁定，无法修改'}, status=400)

                outline.content = content
                if last_question:
                    outline.last_question = last_question
                if last_options is not None:
                    outline.last_options = last_options
                # 槽位行首次保存 = 原地升级为正式版本（身份维度不变）
                if outline.is_slot:
                    outline.version = Outline.next_version_number(project)
                    logger.info(f'[OUTLINE] 槽位行升级: pk={outline.pk} → v{outline.version}')
                outline.save()
            else:
                return JsonResponse(
                    {'success': False, 'error': '缺少 version_id 参数'}, status=400
                )

        return JsonResponse({
            'success': True,
            'version_id': outline.pk,
            'version_number': outline.version,
            'worldview_id': outline.worldview_id,
        })


class ApiLoadOutlineView(BaseOutlineAPIView):
    def get(self, request, project_id, version_id):
        outline = get_object_or_404(Outline, pk=version_id)
        # 校验版本属于当前用户
        self.get_project_or_404(request, outline.project_id)

        return JsonResponse({
            'success': True,
            'content': outline.content,
            'version_number': outline.version,
            'is_locked': outline.is_locked,
            'is_deleted': outline.is_deleted,
            'deleted_at': outline.deleted_at.isoformat() if outline.deleted_at else None,
            'worldview_id': outline.worldview_id,
            'worldview_version': outline.worldview.version if outline.worldview_id else None,
            'last_question': outline.last_question or '',
            'last_options': outline.last_options or [],
        })


class ApiDeleteOutlineView(BaseOutlineAPIView):
    def post(self, request):
        version_id = request.data.get('version_id')
        if not version_id:
            return JsonResponse({'success': False, 'error': 'version_id 参数不能为空'}, status=400)
        outline = get_object_or_404(Outline, pk=version_id)
        # 校验版本属于当前用户
        self.get_project_or_404(request, outline.project_id)

        if outline.is_locked:
            return JsonResponse({
                'success': False,
                'message': '锁定版本不能删除'
            })

        outline.is_deleted = True
        outline.save()

        return JsonResponse({'success': True})


class ApiRestoreOutlineView(BaseOutlineAPIView):
    """恢复大纲版本（级联恢复到顶 + 向下其卷版本）

    恢复子卷版本时会连带恢复大纲；本接口用于直接恢复大纲本身。
    """

    def post(self, request, project_id):
        version_id = request.data.get('version_id')
        if not version_id:
            return JsonResponse({'success': False, 'error': 'version_id 参数不能为空'}, status=400)
        project = self.get_project_or_404(request, project_id)
        outline = get_object_or_404(Outline, pk=version_id, project=project, is_deleted=True)

        restore_outline(outline)

        return JsonResponse({'success': True})


class ApiOutlinesView(BaseOutlineAPIView):
    """大纲版本列表（按世界观分组）

    - 过滤掉 `version=0 且 content 为空` 的槽位行（不出现在版本列表 / 版本下拉中）
    - 保留已删除版本（前端渲染「已删除」tag + 模糊态 / 三按钮）
    - 返回项标注 `worldview_id` / `worldview_version`，供前端按世界观分组展示
    """

    def get(self, request, project_id):
        try:
            project = self.get_project_or_404(request, project_id)

            outlines = Outline.objects.filter(
                project=project,
            ).exclude(
                # 槽位行（无内容的 version=0）不出现在版本列表
                version=0, content=''
            ).select_related('worldview').order_by('-version')

            versions = []
            latest_version = None

            for ver in outlines:
                version_data = {
                    'id': ver.pk,
                    'version_number': ver.version,
                    'is_locked': ver.is_locked,
                    'is_deleted': ver.is_deleted,
                    'deleted_at': ver.deleted_at.isoformat() if ver.deleted_at else None,
                    'worldview_id': ver.worldview_id,
                    'worldview_version': ver.worldview.version if ver.worldview_id else None,
                    'content_length': len(ver.content or ''),
                    'created_at': ver.created_at.strftime('%Y-%m-%d %H:%M') if ver.created_at else None,
                    'updated_at': ver.updated_at.strftime('%Y-%m-%d %H:%M') if ver.updated_at else None,
                }

                versions.append(version_data)

                if (
                    not ver.is_deleted
                    and (not latest_version or ver.version > latest_version['version_number'])
                ):
                    latest_version = version_data

            return JsonResponse({
                'success': True,
                'versions': versions,
                'latest': latest_version
            })
        except Exception as e:
            logger.error(f"获取大纲版本列表异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)


class ApiOutlineDetailView(BaseOutlineAPIView):

    def get(self, request, project_id, version_id):
        try:
            outline = get_object_or_404(
                Outline,
                pk=version_id,
            )
            # 校验版本属于当前用户
            self.get_project_or_404(request, outline.project_id)

            return JsonResponse({
                'success': True,
                'id': outline.pk,
                'version_number': outline.version,
                'content': outline.content,
                'is_locked': outline.is_locked,
                'is_deleted': outline.is_deleted,
                'deleted_at': outline.deleted_at.isoformat() if outline.deleted_at else None,
                'worldview_id': outline.worldview_id,
                'worldview_version': outline.worldview.version if outline.worldview_id else None,
                'last_question': outline.last_question or '',
                'last_options': outline.last_options or [],
                'created_at': outline.created_at.strftime('%Y-%m-%d %H:%M') if outline.created_at else None,
                'updated_at': outline.updated_at.strftime('%Y-%m-%d %H:%M') if outline.updated_at else None,
            })
        except Exception as e:
            logger.error(f"获取大纲版本详情异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)


class ApiLatestOutlineView(BaseOutlineAPIView):
    """获取指定世界观的槽位行（`worldview_id` 必填）

    语义变更：由「项目最新大纲」改为「当前世界观槽位」。槽位行承载该世界观下的
    AI 对话与聊天历史，未升级为正式版本时 `version=0`。
    """

    def get(self, request, project_id):
        try:
            project = self.get_project_or_404(request, project_id)
            worldview_id = request.GET.get('worldview_id') or request.data.get('worldview_id')

            worldview, err = self.get_locked_worldview(project, worldview_id)
            if err:
                return err

            outline = Outline.get_or_create_building(project, worldview)

            return JsonResponse({
                'success': True,
                'outline': {
                    'id': outline.pk,
                    'version_number': outline.version,
                    'content': outline.content,
                    'is_locked': outline.is_locked,
                    'worldview_id': outline.worldview_id,
                    'created_at': outline.created_at.strftime('%Y-%m-%d %H:%M') if outline.created_at else None,
                    'updated_at': outline.updated_at.strftime('%Y-%m-%d %H:%M') if outline.updated_at else None
                }
            })
        except Exception as e:
            logger.error(f"获取世界观槽位异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)


class ApiOutlineLockView(BaseOutlineAPIView):
    """锁定大纲版本"""

    def post(self, request, project_id):
        try:
            version_id = request.data.get('version_id')
            project_id = project_id or request.data.get('project_id')

            if not version_id or not project_id:
                return JsonResponse({'success': False, 'error': 'version_id 和 project_id 参数不能为空'}, status=400)

            outline = get_object_or_404(
                Outline,
                pk=version_id,
                project__user=request.user,
                is_deleted=False
            )

            if outline.is_slot:
                return JsonResponse(
                    {'success': False, 'error': '槽位尚未保存为正式版本，无法锁定'}, status=400
                )

            outline.is_locked = True
            outline.save()

            # 锁定 → 入索引
            sync_outline_index(outline)

            return JsonResponse({
                'success': True,
                'version_id': outline.pk,
                'version_number': outline.version
            })
        except Exception as e:
            logger.error(f"锁定大纲版本异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)


class ApiOutlineUnlockView(BaseOutlineAPIView):
    """解锁大纲版本（被卷引用时拒绝，R7）"""

    def post(self, request, project_id):
        try:
            version_id = request.data.get('version_id')
            project_id = project_id or request.data.get('project_id')

            logger.info(f'[Unlock] user={request.user} project_id={project_id} version_id={version_id} data={request.data}')

            if not version_id or not project_id:
                return JsonResponse({'success': False, 'error': 'version_id 和 project_id 参数不能为空'}, status=400)

            outline = get_object_or_404(
                Outline,
                pk=version_id,
                project__user=request.user,
                is_deleted=False
            )

            # R7：被卷版本引用 → 禁止解锁
            ref_count = self.count_outline_volume_references(outline)
            if ref_count:
                return JsonResponse({
                    'success': False,
                    'message': f'该大纲已被 {ref_count} 个卷版本引用，无法解锁。请先删除这些卷版本后再解锁'
                }, status=400)

            outline.is_locked = False
            outline.save()

            # 解锁 = 取消锁定 → 下线索引
            sync_outline_index(outline)

            return JsonResponse({
                'success': True,
                'version_id': outline.pk,
                'version_number': outline.version
            })
        except Exception as e:
            logger.error(f"解锁大纲版本异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)


class ApiOutlineDeleteView(BaseOutlineAPIView):
    """删除大纲版本（级联软删除，被卷引用不再拦截 R7）

    软删自身 + 其下全部卷版本（下游跟随）。锁定版本需先解锁才能删。
    """

    def post(self, request, project_id):
        try:
            version_id = request.data.get('version_id')

            if not version_id:
                return JsonResponse({'success': False, 'error': 'version_id 参数不能为空'}, status=400)

            outline = get_object_or_404(
                Outline,
                pk=version_id,
                project__user=request.user,
                is_deleted=False
            )

            if outline.is_locked:
                return JsonResponse({
                    'success': False,
                    'message': '锁定版本不能删除'
                })

            soft_delete_outline(outline)

            return JsonResponse({'success': True})
        except Exception as e:
            logger.error(f"删除大纲版本异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)


class ApiOutlineCleanupView(BaseOutlineAPIView):
    """清理非主线大纲版本（**级联软删除**，可恢复）

    与「删除大纲版本」（软删、单版本、受锁定条件约束）互补：
    本接口无视锁定与引用，直接把**项目内其它全部大纲版本**及其下游数据
    （卷版本 → 卷 / 章节 / 角色 / 轨迹 / 时间线 / 图谱）整体打标进回收站，
    复用同一套「恢复到顶」，可恢复。世界观版本不受影响。

    GET  - 影响预览：返回将被清理的大纲及其下游数据量（供前端警示弹窗展示）
           查询参数：`keep_outline_id`（要保留的当前大纲 id）
    POST - 执行清理：对其它大纲版本及其下游数据整体软删除（CASCADE 级联打标）
           请求体：`keep_outline_id`（同 GET）
    """

    @staticmethod
    def _parse_keep_id(raw):
        """把 keep_outline_id 收敛为 int，非法值返回 None（避免 pk 查询抛 ValueError）"""
        try:
            return int(raw) if raw not in (None, '') else None
        except (TypeError, ValueError):
            return None

    def get(self, request, project_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err
        keep_id = self._parse_keep_id(request.GET.get('keep_outline_id'))
        if keep_id is None:
            return JsonResponse({'success': False, 'message': '缺少 keep_outline_id'}, status=400)
        keep, targets = OutlineService.get_cleanup_targets(project, keep_id)
        if keep is None:
            return JsonResponse({'success': False, 'message': '大纲版本不存在'}, status=404)
        return JsonResponse({
            'success': True,
            'keep_outline_id': keep.pk,
            'keep_version': keep.version,
            'targets': targets,
        })

    def post(self, request, project_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err
        keep_id = self._parse_keep_id(self._get_param(request, 'keep_outline_id'))
        if keep_id is None:
            return JsonResponse({'success': False, 'message': '缺少 keep_outline_id'}, status=400)
        keep = Outline.objects.filter(pk=keep_id, project=project, is_deleted=False).first()
        if keep is None:
            return JsonResponse({'success': False, 'message': '大纲版本不存在'}, status=404)
        _, targets = OutlineService.get_cleanup_targets(project, keep.pk)
        for target in targets:
            outline = Outline.objects.filter(pk=target['id'], project=project, is_deleted=False).first()
            if outline is not None:
                soft_delete_outline(outline)
        deleted_versions = [t['version'] for t in targets]
        return JsonResponse({'success': True, 'deleted_versions': deleted_versions})


class ApiOutlineCopySourcesView(BaseOutlineAPIView):
    """复制来源列表：项目内全部大纲版本（含「未绑定（历史）」伪分组）

    复制**不落库**，仅把源正文填入前端编辑器，用户确认后仍需点「保存」才落库。
    """

    def get(self, request, project_id):
        try:
            project = self.get_project_or_404(request, project_id)

            outlines = Outline.objects.filter(
                project=project,
                is_deleted=False,
                version__gte=1,  # 槽位行（version=0）不可作复制源
            ).select_related('worldview').order_by('-version')

            sources = [{
                'id': o.pk,
                'version_number': o.version,
                'worldview_id': o.worldview_id,
                'worldview_version': o.worldview.version if o.worldview_id else None,
                'is_locked': o.is_locked,
                'content_length': len(o.content or ''),
            } for o in outlines]

            return JsonResponse({'success': True, 'sources': sources})
        except Exception as e:
            logger.error(f"获取复制来源列表异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)


class ApiOutlineCopyContentView(BaseOutlineAPIView):
    """读取某个大纲版本的正文，用于「复制其他版本内容」到空槽位（不落库）"""

    def get(self, request, project_id, version_id):
        outline = get_object_or_404(Outline, pk=version_id, project=project_id, is_deleted=False)
        self.get_project_or_404(request, outline.project_id)

        return JsonResponse({
            'success': True,
            'id': outline.pk,
            'version_number': outline.version,
            'worldview_id': outline.worldview_id,
            'worldview_version': outline.worldview.version if outline.worldview_id else None,
            'content': outline.content,
        })


class ApiOutlineConflictCheckView(BaseOutlineAPIView):
    """冲突检查 SSE（R4）：把源大纲迁移到目标世界观，逐条比对并输出修复补丁

    请求体：{ worldview_id, source_outline? | source_outline_id? }
    输出协议：chunk（JSON 原始流，进思考区）→ complete（逐条 patch + reason）
    **不落库**：结果仅返回给前端，用户逐条确认后由前端把 patch 应用到编辑器，
    仍需点「保存」才写库。
    """

    MAX_SOURCE_LENGTH = 200000
    MAX_ROUNDS = 3

    def post(self, request, project_id):
        project = self.get_project_or_404(request, project_id)

        # 目标世界观：必须已锁定（R2 同口径）
        worldview, err = self.get_locked_worldview(project, request.data.get('worldview_id'))
        if err:
            return err

        # 源大纲：优先显式正文，否则按 source_outline_id 读取（复制不落库）
        source_outline = request.data.get('source_outline', '')
        source_outline_id = request.data.get('source_outline_id')
        if not source_outline and source_outline_id:
            source = Outline.objects.filter(pk=source_outline_id, project=project, is_deleted=False).first()
            if not source:
                return JsonResponse({'success': False, 'error': '源大纲版本不存在'}, status=400)
            source_outline = source.content or ''

        if not source_outline.strip():
            return JsonResponse({'success': False, 'error': '源大纲内容不能为空'}, status=400)
        if len(source_outline) > self.MAX_SOURCE_LENGTH:
            return JsonResponse(
                {'success': False, 'error': f'源大纲内容不能超过{self.MAX_SOURCE_LENGTH}字符'},
                status=400,
            )

        target_worldview = worldview.content or ''
        if not target_worldview.strip():
            return JsonResponse({'success': False, 'error': '目标世界观内容为空'}, status=400)

        from apps.characters.prompts import get_genre_name
        prompt_vars = {
            'genre_name': get_genre_name(project.genre or 'general'),
            'source_outline': source_outline,
            'target_worldview': target_worldview,
        }

        messages = [
            ("system", OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT),
            ("user", OUTLINE_CONFLICT_CHECK_USER_PROMPT.format(**prompt_vars)),
        ]

        def _to_patches(item):
            """解析 patch 列表 → 扁平 complete 载荷（含逐条 reason）"""
            close_old_connections()
            data = item.data if isinstance(item.data, dict) else {}
            patch_list = data.get('patch_list', [])
            patches = [{
                'old_snippet': p.get('old_snippet', ''),
                'new_snippet': p.get('new_snippet', ''),
                'reason': p.get('reason', ''),
            } for p in patch_list if isinstance(p, dict)]
            return {
                'patches': patches,
                'conflict_count': len(patches),
                'has_conflict': bool(patches),
            }

        client = get_llm_client(
            user=request.user, scene='outline_conflict_check', project=project,
            response_format=ResponseFormat.JSON,
            json_schema=OUTLINE_CONFLICT_CHECK_SCHEMA,
            task_type='outline_conflict_check',
        )

        return llm_sse_response(
            client,
            messages=messages,
            structured=True,
            structured_kwargs={
                'post_validate': validate_patch_data,
                'preferred_keys': ('patch_list',),
                'max_rounds': self.MAX_ROUNDS,
            },
            timeout=600,
            error_msg='冲突检查失败，请重试',
            post_process=_to_patches,
        )


class ApiChatHistoryDeleteView(BaseOutlineAPIView):
    MAX_DELETE_COUNT = 100

    def post(self, request, project_id):
        try:
            message_ids_str = request.data.get('message_ids', '')

            if not message_ids_str:
                return JsonResponse({'success': False, 'error': 'message_ids 参数不能为空且必须是数组'}, status=400)

            try:
                message_ids = json.loads(message_ids_str)
            except json.JSONDecodeError:
                return JsonResponse({'success': False, 'error': 'message_ids 格式错误，必须是JSON数组'}, status=400)

            if not isinstance(message_ids, list) or len(message_ids) == 0:
                return JsonResponse({'success': False, 'error': 'message_ids 参数不能为空且必须是数组'}, status=400)

            if len(message_ids) > self.MAX_DELETE_COUNT:
                return JsonResponse({'success': False, 'error': f'单次最多删除{self.MAX_DELETE_COUNT}条记录'}, status=400)

            # 校验所有 ID 为整数
            valid_ids = []
            for mid in message_ids:
                try:
                    valid_ids.append(int(mid))
                except (ValueError, TypeError):
                    return JsonResponse({'success': False, 'error': f'message_ids 包含无效ID: {mid}'}, status=400)

            deleted_count = OutlineChatHistory.objects.filter(id__in=valid_ids, outline__project__user=request.user).delete()[0]

            return JsonResponse({
                'success': True,
                'deleted_count': deleted_count
            })
        except Exception as e:
            logger.error(f"删除聊天记录异常: {e}")
            return JsonResponse({'success': False, 'error': 'internal server error'}, status=500)
