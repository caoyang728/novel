"""
世界观文档 API

- 世界观以 Markdown 整体存储，对话式 AI 构建
- LLM 输出 patch_list（增量补丁），后端应用补丁后返回完整文档
- 按题材（genre）选择不同的提示词骨架
- SSE 流式协议（统一后，见 LLM_REFACTOR_PLAN.md 3.1）：
    status       进度提示（含重试 / 修复）
    chunk        应用补丁后的完整 Markdown 分片（字段 `content`）
    complete     完成（扁平：reply / content / options / edits_applied / edits_total）
    error        错误
"""
import json
import re
import traceback

from django.db import close_old_connections, models
from django.http import JsonResponse
from loguru import logger

from agent.llm_client import ResponseFormat, get_llm_client
from agent.llm_sse import llm_sse_response

from apps.project.base import BaseAPIView
# 索引显式触发入口：内容 / 定稿状态变更后由写入方主动触发重建
from apps.knowledge.services import sync_worldview_index
from .models import WorldView, WorldViewChatHistory
from .services import restore_worldview, soft_delete_worldview
from .prompts import (
    WORLDVIEW_BUILD_USER_PROMPT,
    # remove: 死代码（前端无入口），2026-09-26 软删除标记
    REMOVE_WORLDVIEW_FACTION_EXTRACT_PROMPT,
    build_worldview_system_prompt,
)
from apps.project.utils import (
    get_genre_label, validate_patch_data,
)
from .schemas import WORLDVIEW_BUILD_SCHEMA


class BaseWorldAPIView(BaseAPIView):
    """世界观模块基类（仅继承 BaseAPIView 的公共功能）"""

    def success_response(self, data, status=200):
        return JsonResponse({'success': True, **data}, status=status)

    def error_response(self, message, status=400):
        return JsonResponse({'success': False, 'error': message}, status=status)


def _get_or_create_doc(project):
    """获取项目的世界观文档（当前版本），不存在则创建"""
    doc = WorldView.objects.filter(
        project=project, is_deleted=False
    ).first()  # Meta.ordering = ['-version']，first() 即最新版本
    if doc:
        return doc
    # 没有未删除的文档，计算下一个版本号（避免与已删除版本冲突）
    max_v = WorldView.objects.filter(project=project).aggregate(
        models.Max('version'))['version__max'] or 0
    doc = WorldView.objects.create(
        project=project,
        version=max_v + 1,
        content='',
        title='',
    )
    return doc


# ============ 补丁应用 ============

def _apply_patch_data(data, base_content):
    """将已校验的 patch data 应用到基准文档，返回结果 dict"""
    patch_list = data.get('patch_list', [])
    reply = data.get('reply', '')
    question = data.get('question', '')
    options = data.get('options', [])

    # 应用 patches
    result_text = base_content
    applied_count = 0
    edits_summary = []

    for patch in patch_list:
        old_snippet = patch.get('old_snippet', '')
        new_snippet = patch.get('new_snippet', '')

        if not old_snippet:
            # 首次生成 / 末尾追加
            if not result_text.strip():
                result_text = new_snippet
            else:
                result_text = result_text.rstrip('\n') + '\n\n' + new_snippet
            applied_count += 1
            edits_summary.append({'type': 'add', 'preview': new_snippet[:80]})
            continue

        count = result_text.count(old_snippet)
        if count == 0:
            logger.warning(f'[WV_DOC] Patch未匹配: old_snippet={old_snippet[:60]}...')
            edits_summary.append({'type': 'failed', 'preview': old_snippet[:60]})
            continue
        if count > 1:
            logger.warning(f'[WV_DOC] Patch多处匹配({count}次): old_snippet={old_snippet[:60]}...')
            edits_summary.append({'type': 'ambiguous', 'preview': old_snippet[:60]})
            continue

        result_text = result_text.replace(old_snippet, new_snippet, 1)
        applied_count += 1
        edits_summary.append({'type': 'replace', 'old': old_snippet[:60], 'new': new_snippet[:80]})

    # 从文档首行提取标题
    title = ''
    if result_text.strip():
        first_line = result_text.split('\n', 1)[0].strip()
        if first_line.startswith('#'):
            title = first_line.lstrip('#').strip()[:200]

    return {
        'new_content': result_text,
        'title': title,
        'reply': reply,
        'question': question,
        'options': options if isinstance(options, list) else [],
        'edits_applied': applied_count,
        'edits_total': len(patch_list),
        'edits_summary': edits_summary,
    }


class ApiWorldviewView(BaseWorldAPIView):
    """世界观文档 GET/PUT"""

    def get(self, request, project_id):
        project = self.get_project_or_404(request, project_id)
        doc = WorldView.objects.filter(project=project, is_deleted=False).first()
        if not doc:
            return self.success_response({
                'exists': False,
                'id': None,
                'genre': 'general',
                'genre_label': '通用',
                'title': '',
                'content': '',
                'version': 0,
                'faction_index': [],
            })
        return self.success_response({
            'exists': True,
            'id': doc.id,
            'genre': project.genre or 'general',
            'genre_label': get_genre_label(project.genre),
            'title': doc.title,
            'content': doc.content,
            'version': doc.version,
            'faction_index': doc.faction_index or [],
            'updated_at': doc.updated_at.isoformat(),
        })

    def put(self, request, project_id):
        """手动保存文档"""
        project = self.get_project_or_404(request, project_id)
        doc = _get_or_create_doc(project)

        title = request.data.get('title')
        content = request.data.get('content')
        truncated = False

        if title is not None:
            doc.title = str(title).strip()[:200]
        if content is not None:
            raw = str(content)
            if len(raw) > 500000:
                truncated = True
                logger.warning(f'[WV_DOC] 文档内容被截断: 原始长度={len(raw)}, 限制=500000')
            doc.content = raw[:500000]
            doc.version = (doc.version or 1) + 1

        doc.save()
        # 仅「正文变更 + 已锁定」才触发索引（标题变更 / 未锁定编辑不触发）
        if content is not None and doc.is_locked:
            sync_worldview_index(doc)

        resp = {
            'exists': True,
            'id': doc.id,
            'genre': project.genre or 'general',
            'genre_label': get_genre_label(project.genre),
            'title': doc.title,
            'content': doc.content,
            'version': doc.version,
        }
        if truncated:
            resp['truncated'] = True
            resp['truncated_message'] = '文档内容超过 500KB 限制，已自动截断'
        return self.success_response(resp)


class ApiWorldviewStreamView(BaseWorldAPIView):
    """世界观文档对话流式构建（patch_list 增量补丁协议）

    请求体：{ message: 用户输入, messages: [{role, content}...], current_content?: 当前工作内容 }
    流程：LLM 输出 JSON patch → 后端应用补丁 → 分块推送完整文档 → complete
    输出协议：status / chunk（字段 `content`，应用补丁后的文档分片）/ complete（扁平）/ error
    """

    #: 文档预览分片大小（字符）
    DOC_CHUNK_SIZE = 50

    def post(self, request, project_id):
        project = self.get_project_or_404(request, project_id)

        user_input = (request.data.get('message') or '').strip()
        if not user_input:
            return self.error_response('消息不能为空')

        # 前端传来的当前工作内容（未持久化的最新版本），作为补丁基准
        current_content = request.data.get('current_content')

        # 前端传来的历史对话消息（避免从数据库读取已放弃的对话）
        history_messages = request.data.get('messages', [])

        # 题材统一从 project 获取
        effective_genre = project.genre or 'general'

        doc = _get_or_create_doc(project)

        # 持久化用户消息
        WorldViewChatHistory.objects.create(
            worldview=doc, role='user', content=user_input
        )

        # 确定补丁基准：前端传来的当前工作内容 > 数据库持久化内容
        base_content = current_content if current_content is not None else (doc.content or '')

        # 构建提示词：层1 基础约束层 + 层2 协议约束层 + 层3 题材约束层 + 层4 上下文层，统一走组装函数
        system_prompt = build_worldview_system_prompt(
            genre=effective_genre,
            current_doc=base_content or '',
            novel_name=project.title,
        )

        # 构建消息列表：system + history + user
        messages = [("system", system_prompt)]
        for msg in history_messages:
            role = msg.get('role', 'user')
            content = msg.get('content', '')
            if role in ('user', 'assistant') and content:
                messages.append((role, content))
        messages.append(("user", WORLDVIEW_BUILD_USER_PROMPT.format(user_input=user_input)))

        def _apply_patches(item):
            """应用补丁 → 持久化助手消息 → 返回扁平 complete 载荷

            传入的是最终 `LLMResponse`（`data` 为已通过 `validate_patch_data` 的 patch JSON）。
            """
            close_old_connections()
            data = item.data if isinstance(item.data, dict) else {}
            result = _apply_patch_data(data, base_content)

            new_content = result.get('new_content', '')
            assistant_reply = result.get('reply') or ''
            assistant_question = result.get('question') or ''
            options = result.get('options', [])

            logger.info(f'[WV_DOC] patches: applied={result.get("edits_applied", 0)}/{result.get("edits_total", 0)}, '
                        f'reply_len={len(assistant_reply)}, question_len={len(assistant_question)}, '
                        f'content_len={len(new_content)}')

            # 持久化助手消息：content 存 reply + question（只写不回读，保持消息日志完整）
            history_content = '\n\n'.join(t for t in (assistant_reply, assistant_question) if t) or '世界观文档已更新'
            WorldViewChatHistory.objects.create(
                worldview=doc, role='assistant',
                content=history_content,
                options=options or []
            )

            return {
                'reply': assistant_reply,
                'question': assistant_question or None,
                'content': new_content or base_content,
                'options': options,
                'edits_applied': result.get('edits_applied', 0),
                'edits_total': result.get('edits_total', 0),
            }

        def _doc_chunks(value):
            """把应用补丁后的完整文档分片推送（前端左侧预览实时刷新）"""
            content = (value or {}).get('content') or ''
            if not content.strip() or content.strip() == base_content.strip():
                return []
            return [content[i:i + self.DOC_CHUNK_SIZE]
                    for i in range(0, len(content), self.DOC_CHUNK_SIZE)]

        client = get_llm_client(
            user=request.user, scene='worldview_build', project=project,
            response_format=ResponseFormat.JSON,
            # schema 就近定义在本 app（见 apps/worldview/schemas.py），调用时显式传入
            json_schema=WORLDVIEW_BUILD_SCHEMA,
        )

        return llm_sse_response(
            client,
            messages=messages,
            structured=True,
            structured_kwargs={
                'post_validate': validate_patch_data,
                'preferred_keys': ('patch_list',),
                'max_rounds': 3,
            },
            timeout=600,
            error_msg='世界观生成失败，请重试',
            post_process=_apply_patches,
            post_chunks=_doc_chunks,
        )


# remove: 死代码（前端无入口），2026-09-26 软删除标记
class RemoveApiWorldviewFactionExtractView(BaseWorldAPIView):
    """从世界观文档提取阵营索引（供角色表单下拉框使用）"""

    def post(self, request, project_id):
        project = self.get_project_or_404(request, project_id)
        doc = _get_or_create_doc(project)

        if not (doc.content or '').strip():
            return self.success_response({'faction_index': [], 'message': '文档为空，暂无阵营'})

        try:
            client = get_llm_client(
                user=request.user, scene='worldview_chat', project=project,
                response_format=ResponseFormat.TEXT,
                # 独立任务类型仅用于 token 记录标签（D17）
                task_type='worldview_faction_extract',
            )
            # 取词 + 渲染直接引用本 app 的 prompts 常量
            faction_user_prompt = REMOVE_WORLDVIEW_FACTION_EXTRACT_PROMPT.format(
                doc_content=doc.content,
            )
            result = client.invoke([
                ("system", "你是信息提取助手，严格按要求输出 JSON。"),
                ("human", faction_user_prompt),
            ])

            text = result.data or ''
            factions = []
            try:
                m = re.search(r'\[.*\]', text, re.DOTALL)
                if m:
                    factions = json.loads(m.group(0))
            except Exception:
                factions = []

            # 清洗结构
            cleaned = []
            for item in factions if isinstance(factions, list) else []:
                if isinstance(item, dict) and item.get('name'):
                    cleaned.append({
                        'name': str(item['name']).strip(),
                        'subs': [str(s).strip() for s in (item.get('subs') or []) if str(s).strip()],
                    })

            doc.faction_index = cleaned
            doc.save(update_fields=['faction_index'])

            return self.success_response({'faction_index': cleaned})
        except Exception as e:
            logger.error(f'阵营索引提取失败: {e}')
            logger.error(traceback.format_exc())
            return self.error_response(f'提取失败：{e}')


# ============ 版本管理 API ============

class ApiWorldviewVersionsView(BaseWorldAPIView):
    """世界观文档版本列表"""

    def get(self, request, project_id):
        project = self.get_project_or_404(request, project_id)
        versions = WorldView.objects.filter(project=project)
        latest_id = (
            versions.filter(is_deleted=False).first().id
            if versions.filter(is_deleted=False).exists() else None
        )
        data = [{
            'id': v.id,
            'version_number': v.version,
            'snapshot': (v.content or '')[:500],
            'is_current': v.id == latest_id,
            'is_locked': v.is_locked,
            'is_deleted': v.is_deleted,
            'deleted_at': v.deleted_at.isoformat() if v.deleted_at else None,
            'created_at': v.created_at.strftime('%Y-%m-%d %H:%M'),
        } for v in versions]

        latest = next((d for d in data if not d['is_deleted']), None)
        return self.success_response({'versions': data, 'latest': latest})


class ApiWorldviewVersionLoadView(BaseWorldAPIView):
    """加载指定版本（含已删除版本，供恢复预览）"""

    def get(self, request, project_id, version_id):
        project = self.get_project_or_404(request, project_id)
        version = WorldView.objects.filter(
            id=version_id, project=project
        ).first()
        if not version:
            return self.error_response('版本不存在')

        return self.success_response({
            'id': version.id,
            'version_number': version.version,
            'content': version.content,
            'is_locked': version.is_locked,
            'is_deleted': version.is_deleted,
            'deleted_at': version.deleted_at.isoformat() if version.deleted_at else None,
            'last_question': version.last_question,
            'last_options': version.last_options or [],
        })


class ApiWorldviewVersionSaveView(BaseWorldAPIView):
    """保存新版本（创建新的 WorldView 行）"""

    def post(self, request, project_id):
        project = self.get_project_or_404(request, project_id)

        content = (request.data.get('content') or '').strip()
        if not content:
            return self.error_response('内容不能为空')

        # 计算下一个版本号
        next_vn = (WorldView.objects.filter(project=project).aggregate(
            models.Max('version'))['version__max'] or 0) + 1

        last_question = (request.data.get('last_question') or '').strip()
        last_options = request.data.get('last_options') or []

        version = WorldView.objects.create(
            project=project,
            version=next_vn,
            content=content,
            last_question=last_question,
            last_options=last_options,
        )

        return self.success_response({
            'id': version.id,
            'version_number': version.version,
            'content': version.content,
        })


class ApiWorldviewVersionUpdateView(BaseWorldAPIView):
    """更新指定版本内容（不创建新版本）"""

    def post(self, request, project_id):
        project = self.get_project_or_404(request, project_id)
        version_id = request.data.get('version_id')

        if not version_id:
            return self.error_response('缺少 version_id')

        version = WorldView.objects.filter(
            id=version_id, project=project, is_deleted=False
        ).first()
        if not version:
            return self.error_response('版本不存在')

        content = (request.data.get('content') or '').strip()
        if not content:
            return self.error_response('内容不能为空')

        version.content = content
        version.last_question = (request.data.get('last_question') or '').strip()
        version.last_options = request.data.get('last_options') or []
        version.save(update_fields=['content', 'last_question', 'last_options', 'updated_at'])
        # 正文变更 + 已锁定 → 重建索引；未锁定版本不入库
        if version.is_locked:
            sync_worldview_index(version)

        return self.success_response({
            'id': version.id,
            'version_number': version.version,
            'content': version.content,
        })


class ApiWorldviewVersionLockView(BaseWorldAPIView):
    """锁定版本"""

    def post(self, request, project_id, version_id):
        project = self.get_project_or_404(request, project_id)
        version = WorldView.objects.filter(
            id=version_id, project=project, is_deleted=False
        ).first()
        if not version:
            return self.error_response('版本不存在')

        version.is_locked = True
        version.save(update_fields=['is_locked', 'updated_at'])
        # 锁定 → 显式入向量库
        sync_worldview_index(version)
        return self.success_response({'id': version.id, 'is_locked': True})


def count_worldview_references(version):
    """统计某世界观版本被多少条未删除大纲引用（解锁前校验）"""
    from apps.outline.models import Outline
    return Outline.objects.filter(worldview=version, is_deleted=False).count()


class ApiWorldviewVersionUnlockView(BaseWorldAPIView):
    """解锁版本（被大纲引用时拒绝，R6）

    解锁的引用拦截（R6）保持不变：解锁只是「取消定稿」，若仍被大纲引用会导致
    大纲引用一个未定稿世界观，因此保留拦截。删除才走级联（见 DeleteView）。
    """

    def post(self, request, project_id, version_id):
        project = self.get_project_or_404(request, project_id)
        version = WorldView.objects.filter(
            id=version_id, project=project, is_deleted=False
        ).first()
        if not version:
            return self.error_response('版本不存在')

        ref_count = count_worldview_references(version)
        if ref_count:
            return self.error_response(
                f'该世界观已被 {ref_count} 个大纲版本引用，无法解锁。'
                f'请先删除或迁移这些大纲后再解锁'
            )

        version.is_locked = False
        version.save(update_fields=['is_locked', 'updated_at'])
        # 解锁 → 显式下线向量
        sync_worldview_index(version)
        return self.success_response({'id': version.id, 'is_locked': False})


class ApiWorldviewVersionDeleteView(BaseWorldAPIView):
    """删除世界观版本（级联软删除，被大纲引用不再拦截）

    软删自身 + 其下全部大纲及这些大纲下的卷版本（下游跟随）。
    锁定版本需先解锁才能删。
    """

    def post(self, request, project_id, version_id):
        project = self.get_project_or_404(request, project_id)
        version = WorldView.objects.filter(
            id=version_id, project=project, is_deleted=False
        ).first()
        if not version:
            return self.error_response('版本不存在')

        if version.is_locked:
            return self.error_response('已锁定版本不能删除，请先解锁')

        soft_delete_worldview(version)
        return self.success_response({'deleted': True, 'deleted_at': version.deleted_at.isoformat()})


class ApiWorldviewVersionRestoreView(BaseWorldAPIView):
    """恢复世界观版本（级联恢复：向下全部大纲及其卷版本）"""

    def post(self, request, project_id, version_id):
        project = self.get_project_or_404(request, project_id)
        version = WorldView.objects.filter(
            id=version_id, project=project, is_deleted=True
        ).first()
        if not version:
            return self.error_response('版本不存在或未删除')

        restore_worldview(version)
        return self.success_response({'id': version.id, 'restored': True})



