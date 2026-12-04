"""
项目级基础视图类 - 所有 API 视图的公共基类
提供：鉴权、参数获取、项目查询、SSE工具、LLM chunk 解析、项目上下文
"""
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated

from apps.project.models import ProjectList
from novel_agent.authentication import JWTAuthentication


# ---------- 项目上下文（模块级函数，供 services 层复用） ----------

def get_worldview_context(project, worldview=None):
    """获取项目世界观上下文（显式传入则按该版本取词，否则回退最新锁定版本）"""
    from utils.helpers import format_worldview_context
    return format_worldview_context(project, worldview)


def get_characters_context(project, volume_version=None):
    """获取项目人物上下文（传入卷版本则只取该版本下的角色）"""
    from utils.helpers import format_characters_context
    return format_characters_context(project, volume_version)


def get_timeline_context(project, volume_version=None):
    """获取项目时间线上下文（传入卷版本则只取该版本下的事件）"""
    from utils.helpers import format_timeline_context
    return format_timeline_context(project, volume_version)


def _format_knowledge_result(raw):
    """将知识库检索结果格式化为 (worldview_text, characters_text, extra_context) 元组"""
    parts = []

    # 世界观
    worldview_parts = []
    for item in raw.get("worldview", []):
        worldview_parts.append(item.get("content", ""))
    worldview_text = "\n".join(worldview_parts) if worldview_parts else "（暂无世界观设定）"

    # 角色
    character_parts = []
    for item in raw.get("character", []):
        character_parts.append(item.get("content", ""))
    characters_text = "\n".join(character_parts) if character_parts else "（暂无人物设定）"

    # 大纲
    for item in raw.get("outline", []):
        parts.append(f"【大纲】\n{item.get('content', '')}")

    # 章节
    for item in raw.get("chapter", []):
        parts.append(f"【章节片段】\n{item.get('content', '')}")

    # 时间线事件（索引侧已补齐，此处必须消费，否则向量写入对生成无收益）
    for item in raw.get("timeline_event", []):
        parts.append(f"【时间线事件】\n{item.get('content', '')}")

    # 注：卷大纲 / 随手记不参与向量检索
    # 检索结果里不会出现这两类，故此处无对应分支
    extra_context = "\n\n".join(parts) if parts else ""

    return worldview_text, characters_text, extra_context


def get_knowledge_context(project, include=None, exclude=None, query_text=None, volume_version_id=None, outline_version_id=None):
    """
    从知识库（Milvus/降级DB）检索项目上下文
    返回 (worldview_text, characters_text, extra_context) 三元组

    `volume_version_id`：下游选定的卷版本。传入时检索按「该卷版本 → 其大纲 + 绑定世界观
    + 卷版本自身」收窄；未传则回退「最新锁定大纲 / 最新锁定世界观」。
    `outline_version_id`：下游显式选定的来源大纲版本（卷版本锚点已定时由卷版本覆盖）。
    """
    try:
        from apps.knowledge.retriever import (
            KnowledgeRetriever,
            resolve_default_version_filters,
        )
        from apps.volume.models import VolumeVersion

        retriever = KnowledgeRetriever()
        # 版本收窄：解析出「卷版本 + 其大纲 + 绑定世界观」
        # 注：Outline.is_current 字段已由迁移 0006 移除；知识库仅索引已锁定大纲
        # （见 apps/knowledge/indexer.py::rebuild_project）
        volume_version = None
        if volume_version_id:
            volume_version = VolumeVersion.objects.filter(pk=volume_version_id, project=project, is_deleted=False).select_related('outline__worldview').first()
        outline = None
        if outline_version_id:
            from apps.outline.models import Outline
            outline = Outline.objects.filter(
                pk=outline_version_id, project=project, is_deleted=False
            ).first()
        version_filters = resolve_default_version_filters(
            project, outline=outline, volume_version=volume_version
        )

        raw = retriever.search_project_with_scores(
            project_id=str(project.pk),
            query=query_text or "",
            top_k=20,
            threshold=0.5,
            **version_filters,
        )
        # 将搜索结果转换为 _format_knowledge_result 期望的 dict 格式
        grouped = {}
        for doc_type, score, content in raw:
            if doc_type not in grouped:
                grouped[doc_type] = []
            grouped[doc_type].append({"content": content, "score": score})
        return _format_knowledge_result(grouped)
    except Exception as e:
        from loguru import logger
        logger.warning(f"知识库检索失败, 降级到传统格式化: {e}")
        return (
            get_worldview_context(project),
            get_characters_context(project),
            "",
        )


class BaseAPIView(APIView):
    """项目级API基础类 - 封装鉴权、项目查询和通用工具方法"""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    # ---------- 参数获取 ----------

    def _get_param(self, request, key):
        """统一从 request.data 获取参数"""
        if hasattr(request, 'data') and isinstance(request.data, dict):
            return request.data.get(key)
        return None

    # ---------- 项目查询 ----------

    def get_project(self, request, pk=None):
        """获取项目，支持 pk 或 project_id 参数，不存在则返回404或错误响应"""
        project_id = pk or self._get_param(request, 'project_id')
        if not project_id:
            return None, JsonResponse({'success': False, 'message': '缺少project_id'}, status=400)
        try:
            project = ProjectList.objects.get(pk=project_id, user=request.user)
            return project, None
        except ProjectList.DoesNotExist:
            return None, JsonResponse({'success': False, 'message': '项目不存在'}, status=404)

    def get_project_or_404(self, request, pk):
        """获取项目，不存在直接抛404（用于URL路径参数场景）"""
        return get_object_or_404(ProjectList, pk=pk, user=request.user)

    # ---------- 项目上下文 ----------

    def get_worldview_context(self, project, worldview=None):
        """获取项目世界观上下文（显式传入则按该版本取词，否则回退最新锁定版本）"""
        return get_worldview_context(project, worldview)

    def get_characters_context(self, project, volume_version=None):
        """获取项目人物上下文（传入卷版本则只取该版本下的角色）"""
        return get_characters_context(project, volume_version)

    def get_timeline_context(self, project, volume_version=None):
        """获取项目时间线上下文（传入卷版本则只取该版本下的事件）"""
        return get_timeline_context(project, volume_version)

    def get_project_context(self, project, volume_version=None):
        """获取项目的世界观、人物、时间线上下文（组合方法，按需使用）

        **直接注入路径**：传入 `volume_version` 时，三者都按该卷版本收窄
        （世界观经「卷版本 → 大纲 → 绑定世界观」解析），否则回退项目级全量。
        章节 / 卷生成必须传入，否则跨版本数据会照旧污染正文。
        """
        from utils.helpers import resolve_outline_worldview

        volume_version_id = getattr(volume_version, 'pk', volume_version)
        worldview = resolve_outline_worldview(project, volume_version_id)
        return (
            self.get_worldview_context(project, worldview),
            self.get_characters_context(project, volume_version),
            self.get_timeline_context(project, volume_version),
        )

    def get_knowledge_context(self, project, include=None, exclude=None, query_text=None, volume_version_id=None, outline_version_id=None):
        """
        从知识库（Milvus/降级DB）检索项目上下文
        返回 (worldview_text, characters_text, extra_context) 三元组
        """
        return get_knowledge_context(project, include=include, exclude=exclude, query_text=query_text, volume_version_id=volume_version_id, outline_version_id=outline_version_id)

    @staticmethod
    def _format_knowledge_result(raw):
        """将知识库检索结果格式化为 (worldview_text, characters_text) 元组"""
        return _format_knowledge_result(raw)

    def get_knowledge_context_for_chapter(self, project, chapter, include=None, exclude=None, volume_version_id=None, outline_version_id=None):
        """
        章节生成专用：从知识库检索上下文
        返回 (worldview_text, characters_text, extra_context) 三元组
        extra_context 包含大纲、相关章节段落、时间线事件
        """
        query_text = chapter.summary or chapter.title or ""
        return self.get_knowledge_context(
            project=project,
            include=include,
            exclude=exclude,
            query_text=query_text,
            volume_version_id=volume_version_id,
            outline_version_id=outline_version_id,
        )

    # ---------- SSE 工具 ----------

    @staticmethod
    def sse_event(event_type, data=None, **kwargs):
        """格式化 SSE 事件（转发统一封装层 `agent/llm_sse.py`，签名保持不变）"""
        from agent.llm_sse import sse_event as _sse_event
        return _sse_event(event_type, data, **kwargs)

    @staticmethod
    def sse_response(generator_func, timeout=600, timeout_msg=None, stop_event=None):
        """创建 SSE StreamingHttpResponse（转发统一封装层 `agent/llm_sse.py`，签名保持不变）

        Args:
            generator_func: 生成器函数（无参数）
            timeout: 超时时间（秒），默认 600 秒（10分钟）
            timeout_msg: 超时提示文案（`{timeout}` 会被替换为实际秒数），
                默认通用文案；卷 / 章节批量生成场景可传 `VOLUME_TIMEOUT_MSG`
            stop_event: 可选，外部传入的中断事件。生成器会阻塞等待子任务
                （如分片并行抽取的队列）时必须传入，否则超时后无法在静默期跳出
        """
        from agent.llm_sse import sse_response as _sse_response
        return _sse_response(generator_func, timeout=timeout, timeout_msg=timeout_msg, stop_event=stop_event)

    # ---------- Token 统计 ----------

    @staticmethod
    def log_token_usage(task_type, result=None, input_tokens=0, output_tokens=0, user=None, project=None, usage_result=None, llm_config=None):
        """记录Token使用量（转发统一封装层 `agent/llm_client.py::log_usage_record`，签名保持不变）

        3种调用模式：
        1. 流式模式：传入 result（last_chunk）和 usage_result（含 usage_metadata 的 chunk）
           self.log_token_usage('worldview_foundation', result=last_chunk, usage_result=usage_chunk, user=request.user, project=project)
        2. 非流式模式：传入 result（含 usage_metadata 的 AIMessage）
           self.log_token_usage('worldview_deepen', result=result, user=request.user, project=project)
        3. 手动模式：仅传入 input_tokens/output_tokens（cache 字段为 0，前端标记为"预估"）
           self.log_token_usage('worldview_generate', input_tokens=100, output_tokens=200, user=request.user, project=project)
        """
        from agent.llm_client import log_usage_record
        from uuid import uuid4

        # 优先从 usage_result 提取（流式场景中 usage_metadata 可能在倒数第二个 chunk）
        usage_source = None
        if usage_result is not None and getattr(usage_result, 'usage_metadata', None):
            usage_source = usage_result
        elif result is not None and getattr(result, 'usage_metadata', None):
            usage_source = result

        # request_id：本转发路径不经过 `LLMClient`，需自行生成。
        # 留空串会让聚合层请求级分母坍缩成 1 个伪请求（见方案 2.5）
        request_id = uuid4().hex

        if usage_source is not None:
            usage = dict(usage_source.usage_metadata)
            log_usage_record(task_type=task_type, usage=usage, user=user,
                             project=project, llm_config=llm_config,
                             request_id=request_id)
        elif input_tokens or output_tokens:
            log_usage_record(task_type=task_type, input_tokens=input_tokens,
                             output_tokens=output_tokens, user=user,
                             project=project, llm_config=llm_config,
                             request_id=request_id)
        else:
            from loguru import logger
            logger.warning(f"log_token_usage: skipping, no tokens to record, task_type={task_type}")

    # ---------- LLM 工具 ----------

    @staticmethod
    def get_chunk_text(chunk):
        """从 LangChain 的 stream chunk 中提取纯文本内容"""
        if hasattr(chunk, 'content'):
            content = chunk.content
            if isinstance(content, list):
                return ''.join(block.get('text', str(block)) if isinstance(block, dict) else str(block) for block in content)
            elif isinstance(content, str):
                return content
            else:
                return str(content)
        return str(chunk)
