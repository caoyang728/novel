"""
Chapter services - 章节业务逻辑封装

从 `apps/chapter/views.py` 抽离出来的业务逻辑，视图层只保留 HTTP / SSE 编解码。

分层：
- `ChapterContextService`  上下文装配（基石 / 邻章 / 角色状态 / 时间线 / 轨迹 / 关系子图 / 向量检索）
- `ChapterStateService`    章节定稿后的领域写入（角色状态 / 新角色 / 时间线事件 / 角色轨迹）
- `ChapterQualityService`  单章质量闭环（校验 / 修复 / 评分 / 重写）
- `ChapterPromptService`   LLM 提示词变量装配（消除生成视图与单章视图的重复）
- `ChapterService`         章节 CRUD 与管理类操作（保存 / 状态 / 重排 / 删除 / 查询）
- `ChapterGenerationService` 章节生成编排（概述准备与落库 / 已有正文过滤 / 正文保存）
"""
import json
import re

from loguru import logger
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.messages import SystemMessage, HumanMessage

from apps.project.base import get_characters_context, get_worldview_context
from apps.chapter.models import ChapterList
from apps.volume.models import Volume
from apps.volume.services import VolumeService
from apps.characters.models import Character
# 索引显式触发入口：信号只管删除，正文变更后由本模块主动触发重建
from apps.knowledge.services import sync_chapter_index
from agent.llm_client import get_llm_client, ResponseFormat
from agent.trace import set_trace_id
# 异步任务体复用视图层同一套流式剥离工具（`ThinkStripper` 与 `views.py` 口径一致）
from agent.llm_sse import ThinkStripper
from apps.generation.services import GenerationTaskService
from apps.generation.models import GenerationTask
from utils.constants import (
    PREV_CHAPTER_TAIL_LENGTH,
    BATCH_PREV_CHAPTERS_COUNT, BATCH_NEXT_CHAPTERS_COUNT,
    BATCH_PREV_CHAPTERS_FULL_COUNT,
    MAX_VERIFY_FIX_LOOPS,
    SCORING_PASS_THRESHOLD,
    SCORING_DIMENSION_FLOOR,
    SCORING_LOW_DIM_THRESHOLD,
    SCORING_LOW_DIM_MIN_COUNT,
    CHAPTER_TAIL_CONTEXT_LENGTH,
    REDIS_KEY_CORNERSTONE_CTX,
    REDIS_KEY_PROJECT_OUTLINE,
    PROJECT_OUTLINE_MAX_LENGTH,
    MAX_CHAPTERS_PER_VOLUME,
)
from utils.helpers import resolve_outline_worldview, safe_parse_json
from apps.characters.prompts import CHARACTER_OUTPUT_SCHEMA
from apps.timeline.prompts import TIMELINE_EVENT_OUTPUT_SCHEMA
from apps.chapter.prompts import (
    CHAPTER_OUTLINE_SYSTEM_PROMPT,
    CHAPTER_OUTLINE_USER_PROMPT,
    CHAPTER_CONTENT_SYSTEM_PROMPT,
    CHAPTER_CONTENT_USER_PROMPT,
    CHAPTER_AUDIT_SYSTEM_PROMPT,
    CHAPTER_AUDIT_USER_PROMPT,
    CHAPTER_VERIFY_FIX_SYSTEM_PROMPT,
    CHAPTER_VERIFY_FIX_USER_PROMPT,
    CHAPTER_BATCH_CHECK_SYSTEM_PROMPT,
    CHAPTER_BATCH_CHECK_USER_PROMPT,
    CHAPTER_BATCH_FIX_SYSTEM_PROMPT,
    CHAPTER_BATCH_FIX_USER_PROMPT,
    READER_REVIEW_SYSTEM_PROMPT,
    READER_REVIEW_USER_PROMPT,
    CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT,
    CHARACTER_STATE_EXTRACT_USER_PROMPT,
)
from apps.chapter.schemas import (
    CHAPTER_AUDIT_SCHEMA, CHAPTER_SUMMARY_SCHEMA, CHAPTER_STATE_EXTRACT_SCHEMA,
)


# ========== 上下文装配 ==========

class ChapterContextService:
    """章节生成所需的各类上下文装配（无状态）"""

    @staticmethod
    def get_adjacent_context(chapter):
        """获取章节的上下文（上一章末尾、下一章概述）"""
        volume = chapter.volume
        prev_chapter_tail = ""
        next_chapter_summary = ""

        prev_chapter = ChapterList.objects.filter(
            volume=volume,
            chapter_number=chapter.chapter_number - 1,
            is_deleted=False
        ).first()
        if prev_chapter and prev_chapter.content:
            prev_chapter_tail = f"【上一章末尾】\n{prev_chapter.content[-PREV_CHAPTER_TAIL_LENGTH:]}"

        next_chapter = ChapterList.objects.filter(
            volume=volume,
            chapter_number=chapter.chapter_number + 1,
            is_deleted=False
        ).first()
        if next_chapter and next_chapter.summary:
            next_chapter_summary = f"【下一章概述】\n第{next_chapter.chapter_number}章 {next_chapter.title}：{next_chapter.summary}"

        return prev_chapter_tail, next_chapter_summary

    @staticmethod
    def get_enhanced_adjacent_context(volume, chapter_number, title=None, prev_count=None, next_count=None):
        """增强版上下文获取：取前N章摘要+后M章概述（批次生成用）

        C15 口径：紧邻的前 `BATCH_PREV_CHAPTERS_FULL_COUNT` 章取正文**全文**，
        更早的前序章仍取尾部 `CHAPTER_TAIL_CONTEXT_LENGTH` 字片段。

        返回 (prev_chapters_context, next_chapters_context)
        """
        prev_count = prev_count or BATCH_PREV_CHAPTERS_COUNT
        next_count = next_count or BATCH_NEXT_CHAPTERS_COUNT

        # 前N章摘要（已完成的章节，从数据库读取原文摘要）
        prev_chapters_context = ""
        if title:
            prev_chapters_context = f"当前章节标题：{title}\n"
        prev_chapters = ChapterList.objects.filter(
            volume=volume,
            chapter_number__lt=chapter_number,
            is_deleted=False,
            status__in=[ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED],
        ).order_by('-chapter_number')[:prev_count]

        prev_list = sorted(prev_chapters, key=lambda c: c.chapter_number)
        if prev_list:
            parts = []
            full_from = chapter_number - BATCH_PREV_CHAPTERS_FULL_COUNT
            for pc in prev_list:
                # C15：紧邻的前 N 章注入正文全文，更早的章仅取尾部片段（详见常量注释）
                if pc.chapter_number >= full_from:
                    body = pc.content or (pc.summary or "")
                else:
                    body = pc.content[-CHAPTER_TAIL_CONTEXT_LENGTH:] if pc.content else (pc.summary or "")
                parts.append(f"第{pc.chapter_number}章 {pc.title}\n{body}")
            prev_chapters_context = "\n---\n".join(parts)

        # 后M章概述
        next_chapters_context = ""
        next_chapters = ChapterList.objects.filter(
            volume=volume,
            chapter_number__gt=chapter_number,
            is_deleted=False,
            summary__isnull=False,
        ).exclude(summary="").order_by('chapter_number')[:next_count]
        if next_chapters:
            parts = []
            for nc in next_chapters:
                parts.append(f"第{nc.chapter_number}章 {nc.title}：{nc.summary}")
            next_chapters_context = "\n".join(parts)

        return prev_chapters_context, next_chapters_context

    @staticmethod
    def get_prev_chapter_tail(volume, chapter_number):
        """获取上一章末尾内容（用于逐章生成时的衔接）"""
        prev_chapter = ChapterList.objects.filter(
            volume=volume,
            chapter_number=chapter_number - 1,
            is_deleted=False,
            status__in=[ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED],
        ).first()
        if prev_chapter and prev_chapter.content:
            return prev_chapter.content[-PREV_CHAPTER_TAIL_LENGTH:]
        return ""

    @staticmethod
    def get_cornerstone_context(project, volume, outline_version_id=None):
        """
        获取基石上下文（世界观 + 角色静态属性 + 卷大纲）

        `outline_version_id`：下游选定的来源大纲版本。未传时回退「卷版本绑定的大纲」（P3），
        再回退「最新锁定大纲」，使注入的世界观与来源大纲严格配套。

        世界观 / 角色走「直接注入路径」（按卷版本收窄的 DB 取词），不走
        `get_knowledge_context` 的向量检索 —— 后者未传 `query_text` 时对空 query 立即返回空
        （`apps/knowledge/retriever.py::search` 的 `if not query or not query.strip(): return []`），
        会使本函数注入「（暂无世界观设定）/（暂无人物设定）」占位符，世界观与角色实际未进 prompt。
        口径与 `BaseAPIView.get_project_context` 保持一致（章节 / 卷生成必须按卷版本收窄）。

        TODO(缓存): 原实现用 Redis 缓存 24h（key 前缀 `REDIS_KEY_CORNERSTONE_CTX`），但 key
        只含 project / volume / outline_id，不含卷内容指纹，卷大纲修改后最长 24h 内仍命中旧值
        （`get_project_outline` 已用「key 拼 outline_id」规避同类问题，卷这一维漏了）。
        当前调用量下缓存收益有限，先移除；后期恢复时需：
        1. key 追加 `volume.updated_at` 指纹（或 plan 内容 hash），避免改卷后不失效；
        2. 重新评估世界观 / 角色是否要回到向量检索（若回到，必须传 `query_text`）。
        """
        volume_version_id = volume.volume_version_id
        resolved_outline_id = outline_version_id or (volume.volume_version.outline_id if volume_version_id else None)

        # 世界观：卷版本 → 大纲 → 绑定世界观（P3）；解析不到时由 formatter 回退「最新锁定版本」
        worldview_obj = resolve_outline_worldview(project, volume_version_id, resolved_outline_id)
        worldview = get_worldview_context(project, worldview_obj)
        # 角色按卷版本收窄（卷版本是唯一版本锚点，D1）
        characters = get_characters_context(project, volume.volume_version)
        # 统一取词（D2）：有 plan 派生 Markdown，无 plan 回落 content / summary
        volume_outline = VolumeService.outline_text(volume)
        return worldview, characters, volume_outline

    @staticmethod
    def get_project_outline(project, outline_version_id=None):
        """获取项目大纲内容，带 Redis 缓存

        缓存 key 拼接 outline 版本号，避免改大纲后缓存不失效。

        `outline_version_id`：下游选定的来源大纲版本（P3）。未传时回退「最新锁定大纲」，
        与知识库检索的默认口径保持一致。
        """
        from apps.outline.models import Outline
        if outline_version_id:
            outline = Outline.objects.filter(pk=outline_version_id, project=project, is_deleted=False).first()
        else:
            outline = Outline.objects.filter(project=project, is_locked=True, is_deleted=False, version__gte=1).order_by('-version').first()
        if not outline:
            return ""

        cache_key = f"{REDIS_KEY_PROJECT_OUTLINE}:{project.pk}:{outline.pk}"
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        content = outline.content or ""
        if len(content) > PROJECT_OUTLINE_MAX_LENGTH:
            half = PROJECT_OUTLINE_MAX_LENGTH // 2
            logger.warning(
                f"项目大纲长度 {len(content)} 字，超过 {PROJECT_OUTLINE_MAX_LENGTH} 字上限，"
                f"截取首尾后提交"
            )
            content = f"{content[:half]}\n...（中间省略）...\n{content[-half:]}"

        cache.set(cache_key, content, timeout=86400)
        return content

    @staticmethod
    def get_character_dynamic_states_context(project):
        """获取所有角色的动态状态上下文（用于 User Prompt 注入）"""
        characters = Character.objects.filter(project=project, is_deleted=False)
        parts = []
        for ch in characters:
            states = ch.dynamic_states or {}
            if states:
                state_lines = [f"- {k}: {v}" for k, v in states.items() if v]
                if state_lines:
                    parts.append(f"{ch.name}：\n" + "\n".join(state_lines))
        if parts:
            return "\n\n".join(parts)
        return ""

    @staticmethod
    def get_timeline_context(project):
        """获取时间线结构化文本（用于 User Prompt 注入），展示与当前章节相关的历史事件"""
        from apps.timeline.models import TimelineEvent
        events = TimelineEvent.objects.filter(
            project=project, is_active=True
        ).order_by('start_year', 'start_month')[:30]  # 限制数量避免 token 过长
        if not events:
            return ""
        lines = []
        for ev in events:
            era = ev.era_unit or ""
            time_str = f"{era}{ev.start_year}年" if ev.start_year is not None else "未知时间"
            if ev.end_year and ev.end_year != ev.start_year:
                time_str += f" - {era}{ev.end_year}年"
            loc = f" @{ev.location}" if ev.location else ""
            chars = "、".join(c.name for c in ev.characters.all())
            char_str = f"（{chars}）" if chars else ""
            lines.append(f"- [{time_str}] {ev.title}{char_str}{loc}")
        return "\n".join(lines)

    @staticmethod
    def get_location_context(project, chapter=None):
        """获取地点状态上下文：相关地点的最近事件"""
        from apps.timeline.models import TimelineEvent
        # 收集所有出现过的地点
        locations = set(
            TimelineEvent.objects.filter(
                project=project, is_active=True, location__isnull=False
            ).values_list('location', flat=True).distinct()[:20]
        )
        if not locations:
            return ""
        parts = []
        for loc in sorted(locations):
            recent_events = TimelineEvent.objects.filter(
                project=project, is_active=True, location=loc
            ).order_by('-start_year', '-start_month')[:3]
            if recent_events:
                ev_lines = []
                for ev in recent_events:
                    era = ev.era_unit or ""
                    time_str = f"{era}{ev.start_year}年" if ev.start_year is not None else ""
                    ev_lines.append(f"  - {ev.title}（{time_str}）")
                parts.append(f"{loc}：\n" + "\n".join(ev_lines))
        if parts:
            return "\n".join(parts)
        return ""

    @staticmethod
    def get_character_trajectories_context(project):
        """获取角色轨迹文本（用于 User Prompt 注入），展示角色在各章节中的变化"""
        from apps.characters.models import CharacterTrajectory
        trajectories = CharacterTrajectory.objects.filter(
            project=project
        ).select_related('character').order_by(
            'character__name', 'order', 'created_at'
        )
        if not trajectories:
            return ""
        # 按角色分组
        by_character = {}
        for t in trajectories:
            char_name = t.character.name if t.character else "未知"
            if char_name not in by_character:
                by_character[char_name] = []
            by_character[char_name].append(t)
        parts = []
        for char_name, trajs in by_character.items():
            lines = [f"{char_name}："]
            for t in trajs[:10]:  # 每个角色最多 10 条
                time_label = f"（{t.start_time}）" if t.start_time else ""
                location = f" @{t.details.get('location', '')}" if t.details.get('location') else ""
                desc = t.title or ""
                lines.append(f"  {time_label}{location}：{desc}")
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

    @staticmethod
    def get_relationship_subgraph_context(project):
        """获取角色关系子图上下文（结构化 N-hop），用于章节生成"""
        from apps.graph.models import GraphNode, GraphEdge
        characters = Character.objects.filter(project=project, is_deleted=False)
        if not characters.exists():
            return ""
        try:
            char_nodes = GraphNode.objects.filter(
                project_id=project.pk, node_type='character'
            ).values_list('id', 'name')
            if not char_nodes:
                return ""
            char_id_map = {nid: nname for nid, nname in char_nodes}
            char_ids = set(char_id_map.keys())
            edges = GraphEdge.objects.filter(
                project_id=project.pk,
                source_id__in=char_ids
            ).exclude(
                edge_type__in=('located_in', 'occurs_at')
            )[:30]
            if not edges:
                return ""
            lines = []
            for e in edges:
                src = char_id_map.get(e.source_id, f"#{e.source_id}")
                tgt = char_id_map.get(e.target_id, f"#{e.target_id}")
                desc = f"（{e.description}）" if e.description else ""
                lines.append(f"- {src} —[{e.edge_type}]→ {tgt}{desc}")
            return "\n".join(lines)
        except Exception:
            return ""

    @staticmethod
    def get_vector_retrieval_context(project, query_text, outline_version_id=None):
        """J4: 向量语义检索历史相关片段"""
        try:
            from apps.knowledge.retriever import (
                KnowledgeRetriever,
                resolve_default_version_filters,
            )
            from apps.outline.models import Outline

            # 版本收窄：优先「下游选定来源大纲 → 其绑定世界观版本」（P3），
            # 否则回退最新锁定大纲 / 最新锁定世界观
            outline = None
            if outline_version_id:
                outline = Outline.objects.filter(pk=outline_version_id, project=project, is_deleted=False).select_related('worldview').first()
            retriever = KnowledgeRetriever()
            # 注：Outline.is_current 字段已由迁移 0006 移除；知识库仅索引已定稿大纲
            # （见 apps/knowledge/indexer.py::rebuild_project）
            version_filters = resolve_default_version_filters(project, outline=outline)
            results = retriever.search_project_with_scores(
                project_id=str(project.pk),
                query=query_text,
                top_k=5,
                threshold=0.55,
                **version_filters,
            )
            if results:
                parts = []
                for doc_type, score, content in results[:5]:
                    parts.append(f"[{doc_type}] {content}")
                return "\n---\n".join(parts)
        except Exception as e:
            logger.warning(f"向量检索失败（非致命）: {e}")
        return ""


# ========== 章节定稿后的领域写入 ==========

class ChapterStateService:
    """章节定稿后的合并提取：角色状态 / 新角色 / 剧情事件 / 角色轨迹"""

    @staticmethod
    def extract_and_update_character_states(project, chapter_content, user, chapter=None, max_retries=2):
        """从章节内容中进行合并提取：状态更新 + 新角色发现 + 剧情事件 + 故事时间

        Args:
            project: 项目实例
            chapter_content: 章节正文内容（全量传入，不截断）
            user: 当前用户
            chapter: ChapterList 实例（可选，用于创建轨迹记录和事件关联）
            max_retries: LLM 调用失败后的重试次数（默认 2，即最多调用 3 次）
        """
        try:
            characters = list(Character.objects.filter(project=project, is_deleted=False))
            if not characters:
                return

            # 构建角色列表（含当前状态）
            char_parts = []
            for ch in characters:
                states_str = json.dumps(ch.dynamic_states or {}, ensure_ascii=False)
                char_parts.append(f"- {ch.name}（{ch.role_type}）：当前状态={states_str}")
            characters_with_states = "\n".join(char_parts)

            # 超长章节软告警：依然全量传入，不静默截断（便于发现脏数据）
            content_len = len(chapter_content or '')
            if content_len > 30000:
                logger.warning(
                    f"章节正文长度 {content_len} 字，超过 30000 字软上限，仍全量提交状态提取"
                )

            # 流内重试：主要失败原因是 LLM 返回格式异常 / 调用抖动，重试有效；
            # 不引入 Celery，避免异步一致性问题
            result = None
            last_error = None
            for attempt in range(max_retries + 1):
                try:
                    client = get_llm_client(
                        user=user, scene="character_state_extract", project=project,
                        response_format=ResponseFormat.JSON,
                        json_schema=CHAPTER_STATE_EXTRACT_SCHEMA,
                        task_type="character_state_extract",
                    )
                    # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
                    prompt = ChatPromptTemplate.from_messages([
                        ("system", CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT),
                        ("human", CHARACTER_STATE_EXTRACT_USER_PROMPT),
                    ])
                    chain = prompt | client.runnable
                    result = client.invoke_chain(
                        chain,
                        {
                            "character_output_schema": CHARACTER_OUTPUT_SCHEMA,
                            "timeline_event_output_schema": TIMELINE_EVENT_OUTPUT_SCHEMA,
                            "characters_with_states": characters_with_states,
                            "chapter_content": chapter_content,
                        },
                    )
                    break
                except Exception as e:
                    last_error = e
                    logger.warning(
                        f"角色状态提取第 {attempt + 1}/{max_retries + 1} 次调用失败: {e}"
                    )

            if result is None:
                logger.warning(f"角色状态提取失败（已重试 {max_retries} 次，非致命）: {last_error}")
                return

            parsed = result.data
            text = result.raw_content or ''

            # 降级处理：如果返回格式异常，退化为仅做状态提取
            if not parsed or not isinstance(parsed, dict):
                logger.warning(f"合并提取返回格式异常，尝试降级为旧格式解析: {text[:200]}")
                ChapterStateService._fallback_state_only_extract(parsed, characters, text, project)
                return

            # 1. 处理角色状态更新
            state_updates = parsed.get('state_updates') or []
            if isinstance(state_updates, list):
                ChapterStateService._process_state_updates(state_updates, characters, project)

            # 2. 处理新角色发现
            new_characters = parsed.get('new_characters') or []
            if isinstance(new_characters, list) and new_characters:
                ChapterStateService._process_new_characters(new_characters, project, chapter)
                # 刷新角色列表，确保新创建的角色能被后续步骤引用
                characters = list(Character.objects.filter(project=project, is_deleted=False))

            # 3. 处理剧情事件
            timeline_events = parsed.get('timeline_events') or []
            if isinstance(timeline_events, list) and timeline_events:
                ChapterStateService._process_timeline_events(timeline_events, project, chapter, characters)

            # 4. 读取故事时间（ChapterList 无 story_year 字段，故事时间只写入
            #    TimelineEvent / CharacterTrajectory，见下一步）
            current_story_time = parsed.get('current_story_time')

            # 5. 创建角色轨迹记录
            if chapter and isinstance(state_updates, list):
                ChapterStateService._create_character_trajectories(
                    state_updates, project, chapter, characters, current_story_time,
                )

            logger.info("章节定稿合并提取完成")

        except Exception as e:
            logger.warning(f"角色状态提取失败（非致命）: {e}")

    @staticmethod
    def _fallback_state_only_extract(parsed, characters, text, project):
        """降级处理：仅做角色状态更新（兼容旧格式）"""
        try:
            # 尝试将 parsed 作为旧格式列表处理
            state_list = parsed if isinstance(parsed, list) else None
            if not state_list:
                # 尝试从 text 中解析旧格式 JSON 数组
                import re as _re
                array_match = _re.search(r'\[[\s\S]*\]', text)
                if array_match:
                    state_list = safe_parse_json(array_match.group(0))

            if not state_list or not isinstance(state_list, list):
                logger.warning("降级提取也无法解析状态数据")
                return

            ChapterStateService._process_state_updates(
                [{'character_name': item.get('character_name'), 'updates': item.get('updates', {})}
                 for item in state_list if isinstance(item, dict)],
                characters, project
            )
        except Exception as e:
            logger.warning(f"降级状态提取也失败: {e}")

    @staticmethod
    def _process_state_updates(state_updates, characters, project):
        """处理角色状态更新（覆盖写入 dynamic_states）"""
        char_map = {ch.name: ch for ch in characters}
        updated = 0
        now = timezone.now()
        for update_item in state_updates:
            name = (update_item.get("character_name") or "").strip()
            updates = update_item.get("updates", {})
            if not name or not updates:
                continue
            character = char_map.get(name)
            if not character:
                continue
            # strict 契约下无变化的维度以空字符串 "" / 空数组 [] 占位（哨兵），
            # 这些「空」值不入库，避免把已有状态覆盖成脏空值
            clean_updates = {
                k: v for k, v in updates.items()
                if v not in ('', [], None, {})
            }
            if not clean_updates:
                continue
            current_states = dict(character.dynamic_states or {})
            current_states.update(clean_updates)
            # dynamic_states 既不在向量索引文本中、也不在图谱属性中，
            # 用 QuerySet.update 绕过 post_save，消除「每章 × 每角色 × 2 个」无效任务。
            # 注意：QuerySet.update 不会自动更新 auto_now 的 updated_at，需显式传入
            Character.objects.filter(pk=character.pk).update(
                dynamic_states=current_states,
                updated_at=now,
            )
            # 同步内存中的实例，保证后续步骤读到最新状态
            character.dynamic_states = current_states
            updated += 1
        if updated:
            logger.info(f"角色动态状态更新完成，更新 {updated}/{len(characters)} 个角色")

    @staticmethod
    def _process_new_characters(new_characters, project, chapter=None):
        """处理新发现的角色（自动创建 Character 记录）

        `bulk_create` 不触发 `post_save`，避免逐个角色各产生 2 个索引任务；
        创建完成后统一提交「角色批量索引 + 批量图谱同步」。
        """
        from apps.characters.models import Character as CharacterModel
        from apps.knowledge.services import sync_characters_bulk

        existing_names = set(
            CharacterModel.objects.filter(project=project, is_deleted=False).values_list('name', flat=True)
        )
        pending = []
        for char_data in new_characters:
            if not isinstance(char_data, dict):
                continue
            name = (char_data.get('name') or '').strip()
            if not name or name in existing_names:
                continue
            char = CharacterModel(
                project=project,
                name=name,
                role_type=char_data.get('role_type', '配角'),
                gender=char_data.get('gender', '未知'),
                source='chapter_discover',
            )
            # 设置可选字段
            for field in ['age', 'identity', 'faction', 'personality', 'appearance',
                          'backstory', 'motivation', 'strengths', 'flaws', 'abilities',
                          'weaknesses', 'secrets', 'dark_history', 'development']:
                val = char_data.get(field)
                if val is not None:
                    setattr(char, field, val)
            pending.append(char)
            existing_names.add(name)

        if not pending:
            return []

        # ignore_conflicts 下数据库不回填 pk（同名角色被跳过），故按名字回查 pk
        try:
            CharacterModel.objects.bulk_create(pending, ignore_conflicts=True)
        except Exception as e:
            logger.warning(f"批量创建新角色失败: {e}")
            return []

        pks = list(
            CharacterModel.objects.filter(
                project=project,
                name__in=[c.name for c in pending],
                is_deleted=False,
            ).values_list('pk', flat=True)
        )
        if pks:
            logger.info(f"章节定稿发现并创建 {len(pks)} 个新角色（批量索引）")
            sync_characters_bulk(pks)
        return pks

    @staticmethod
    def _process_timeline_events(timeline_events, project, chapter, characters):
        """处理剧情事件（创建 TimelineEvent 记录）

        `bulk_create` 不触发 `post_save`；M2M 需在 bulk_create 后逐条 `set()`；
        完成后统一提交「事件批量索引 + 批量图谱同步」，补齐此前章节生成事件的索引缺口。
        """
        from apps.timeline.models import TimelineEvent
        from apps.knowledge.services import sync_timeline_events_bulk

        char_map = {ch.name: ch for ch in characters}
        pending, char_names_list = [], []
        for event_data in timeline_events:
            if not isinstance(event_data, dict):
                continue
            title = (event_data.get('title') or '').strip()
            if not title:
                continue
            pending.append(TimelineEvent(
                project=project,
                title=title,
                description=event_data.get('description', ''),
                era_unit=event_data.get('era_unit', ''),
                start_year=event_data.get('start_year', 0),
                start_month=event_data.get('start_month', 0),
                end_year=event_data.get('end_year', 0),
                end_month=event_data.get('end_month', 0),
                location=event_data.get('location', ''),
                event_type=event_data.get('event_type', 'main'),
                is_time_estimated=event_data.get('is_time_estimated', False),
                chapter=chapter,
            ))
            names = event_data.get('characters') or []
            char_names_list.append(names if isinstance(names, list) else [])

        if not pending:
            return []

        try:
            created = TimelineEvent.objects.bulk_create(pending)
        except Exception as e:
            logger.warning(f"批量创建时间线事件失败: {e}")
            return []

        # 关联涉及人物（bulk_create 不会处理 M2M）
        for event, names in zip(created, char_names_list):
            related = [char_map[n] for n in names if n in char_map]
            if related:
                event.characters.set(related)

        pks = [e.pk for e in created if e.pk]
        if pks:
            logger.info(f"章节定稿提取并创建 {len(pks)} 条时间线事件（批量索引）")
            sync_timeline_events_bulk(pks)
        return pks

    @staticmethod
    def _create_character_trajectories(state_updates, project, chapter, characters, story_time=None):
        """为涉及的角色创建轨迹记录"""
        from apps.characters.models import CharacterTrajectory

        char_map = {ch.name: ch for ch in characters}
        story_year = story_time.get('year') if isinstance(story_time, dict) else None
        story_month = story_time.get('month') if isinstance(story_time, dict) else None

        # year=0 为「无法推断」哨兵（strict 契约不再返回 null），视为未知，不写入时间
        if story_year == 0:
            story_year = None

        # 构建时间字符串
        time_str = ''
        if story_year is not None:
            time_str = f"开元{story_year}年"
            if story_month:
                time_str += f"{story_month}月"

        # 获取章节编号用于排序
        chapter_number = getattr(chapter, 'chapter_number', 0) or 0

        trajectories = []
        for update_item in state_updates:
            name = (update_item.get('character_name') or '').strip()
            updates = update_item.get('updates', {})
            if not name:
                continue
            character = char_map.get(name)
            if not character:
                continue

            # 生成轨迹摘要
            summary_parts = []
            if updates.get('current_location'):
                summary_parts.append(f"所在地：{updates['current_location']}")
            if updates.get('emotional_state'):
                summary_parts.append(f"情绪：{updates['emotional_state']}")
            if updates.get('key_events'):
                summary_parts.append(f"事件：{', '.join(updates['key_events'])}")
            summary = '；'.join(summary_parts)

            # 将所有状态字段存入 details JSONField
            details = {
                'location': updates.get('current_location', ''),
                'power_level': updates.get('power_level', ''),
                'faction': updates.get('faction', ''),
                'identity': updates.get('identity', ''),
                'emotional_state': updates.get('emotional_state', ''),
                'physical_state': updates.get('physical_state', ''),
                'relationship_changes': updates.get('relationship_changes', {}),
                'ability_progress': updates.get('ability_progress', ''),
                'key_events': updates.get('key_events', []),
                'summary': summary,
                'raw_data': updates,
            }

            trajectory = CharacterTrajectory(
                character=character,
                project=project,
                source='chapter',
                title=f"第{chapter_number}章状态更新" if chapter_number else '状态更新',
                start_time=time_str,
                end_time=time_str,
                chapter_ids=[chapter.id] if hasattr(chapter, 'id') and chapter.id else [],
                order=chapter_number,
                details=details,
            )
            trajectories.append(trajectory)

        if trajectories:
            CharacterTrajectory.objects.bulk_create(trajectories)
            logger.info(f"创建 {len(trajectories)} 条角色轨迹记录")
            # 图谱侧没有轨迹信号：显式按角色增量重建 trajectory 边，
            # 否则图谱上的轨迹边会停留在上一次 rebuild_graph 的快照
            from apps.knowledge.services import sync_character_trajectories
            sync_character_trajectories(project.pk, [t.character_id for t in trajectories])


# ========== 单章质量闭环（审核 / 修复 / 复验） ==========

class ChapterQualityService:
    """单章质量闭环：审核（问题 + 评分）→ 修复 → 全文复验

    批量场景保留两套独立机制，边界见 `ChapterBatchService`：
    - batch-verify（编辑校对视角）：输出可定位 issues，能直接喂给 batch-fix，管「对不对」
    - reader-review（普通读者视角）：输出批次评分与每章 strengths/issues，不直接修复，管「好不好看」
    """

    @staticmethod
    def _build_related_characters(project):
        """相关角色设定文本（最多 5 个，供人设一致性判定）"""
        characters = Character.objects.filter(project=project, is_deleted=False)
        if not characters.exists():
            return ""
        return "\n".join([
            f"- {ch.name}: {ch.tagline or (ch.content[:100] if ch.content else '')}"
            for ch in characters[:5]
        ])

    @staticmethod
    def build_audit_input_vars(volume, chapter_number, chapter_title, chapter_content,
                               prev_content="", next_summary=None, related_characters=None):
        """装配「单章审核」提示词变量（单章视图与质量闭环共用）"""
        if related_characters is None:
            related_characters = ChapterQualityService._build_related_characters(volume.project)
        if next_summary is None:
            next_obj = ChapterList.objects.filter(
                volume=volume,
                chapter_number=chapter_number + 1,
                is_deleted=False,
            ).first()
            next_summary = (next_obj.summary or "") if next_obj else ""

        return {
            "volume_title": volume.title,
            "volume_summary": volume.summary or "",
            # 统一取词（D2）：有 plan 派生 Markdown，无 plan 回落 content / summary
            "volume_outline": VolumeService.outline_text(volume),
            "prev_chapter_content": prev_content or "（本章为开篇，无上一章内容）",
            "next_chapter_summary": next_summary or "（本章为卷末，无下一章）",
            "related_characters": related_characters,
            "chapter_number": chapter_number,
            "chapter_title": chapter_title,
            "chapter_content": chapter_content,
        }

    @staticmethod
    def _normalize_audit(data):
        """归一化审核结果：分数为 0-100 标尺，issues 过滤非 dict 项"""
        scores = data.get("scores") if isinstance(data.get("scores"), dict) else {}
        raw_low = data.get("low_dimensions")
        issues = [i for i in (data.get("issues") or []) if isinstance(i, dict)]

        average = data.get("average")
        if not isinstance(average, (int, float)):
            # 缺 average 时按各维度分数均值兜底
            values = list(ChapterQualityService._dimension_scores(scores).values())
            average = round(sum(values) / len(values), 1) if values else 0

        return {
            "scores": scores,
            "average": average,
            "low_dimensions": raw_low if isinstance(raw_low, list) else [],
            "issues": issues,
        }

    @staticmethod
    def _dimension_scores(scores):
        """从 scores 提取 {维度: 分数}，兼容 {dim: {score: N}} 与 {dim: N} 两种结构"""
        result = {}
        if not isinstance(scores, dict):
            return result
        for key, value in scores.items():
            score = value.get("score") if isinstance(value, dict) else value
            if isinstance(score, (int, float)):
                result[key] = float(score)
        return result

    @staticmethod
    def audit_chapter(volume, chapter_info, content, user=None, project=None,
                      prev_content="", min_words=3000, max_retries=1):
        """单章审核：一次调用同时产出「问题清单 + 五维评分 + 扣分原因」

        Returns:
            dict: `{scores, average, low_dimensions, issues}`；
            审核重试仍失败时返回 `{'score_failed': True, ...}`（调用方跳过质量门槛但不阻塞定稿）
        """
        chapter_number = chapter_info['chapter_number']
        chapter_title = chapter_info.get('title', '')
        if not content:
            return {"scores": {}, "average": 100, "low_dimensions": [], "issues": []}

        # 字数不足特例：不评分，直接进扩展流程
        content_len = len(content)
        if content_len < min_words:
            return {
                "scores": {},
                "average": 0,
                "low_dimensions": ["word_count"],
                "issues": [],
                "suggestions": {
                    "word_count": (
                        f"当前章节字数仅{content_len}字，目标至少{min_words}字，"
                        f"大幅扩展情节描写、对话和场景细节"
                    )
                },
            }

        input_vars = ChapterQualityService.build_audit_input_vars(
            volume, chapter_number, chapter_title, content, prev_content=prev_content,
        )

        last_error = None
        for attempt in range(max_retries + 1):
            try:
                client = get_llm_client(
                    user=user, scene="chapter_verify", project=project or volume.project,
                    response_format=ResponseFormat.JSON,
                    json_schema=CHAPTER_AUDIT_SCHEMA,
                    task_type="chapter_verify",
                )
                # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
                prompt = ChatPromptTemplate.from_messages([
                    ("system", CHAPTER_AUDIT_SYSTEM_PROMPT),
                    ("human", CHAPTER_AUDIT_USER_PROMPT),
                ])
                chain = prompt | client.runnable
                result = client.invoke_chain(chain, input_vars)
                data = result.data
                if isinstance(data, dict):
                    return ChapterQualityService._normalize_audit(data)
                last_error = f"返回格式异常: {str(data)[:120]}"
            except Exception as e:
                last_error = e
            logger.warning(f"审核第{chapter_number}章第 {attempt + 1} 次失败: {last_error}")

        # 重试仍失败 → 标记 score_failed，跳过质量门槛（不阻塞定稿，但留痕）
        logger.warning(f"审核第{chapter_number}章失败，跳过质量门槛: {last_error}")
        return {
            "scores": {}, "average": None, "low_dimensions": [], "issues": [],
            "score_failed": True,
        }

    @staticmethod
    def should_fix(score_info):
        """质量门槛双轨判定（纯函数）

        四条并集，任一命中即进入修复：
        1. `average < SCORING_PASS_THRESHOLD`（整体不达标）
        2. 任一维度 `< SCORING_DIMENSION_FLOOR`（单维塌陷，防被总分掩盖）
        3. 低分维度（`< SCORING_LOW_DIM_THRESHOLD`）数量 `>= SCORING_LOW_DIM_MIN_COUNT`（多维普遍平庸）
        4. 存在 `severity == "high"` 的问题（硬伤）

        Returns:
            (need_fix: bool, reason: str)：reason 为命中的条件文案，便于写进 SSE 事件与日志
        """
        score_info = score_info or {}
        if score_info.get("score_failed"):
            return False, "审核失败，跳过质量门槛"

        # 字数不足特例：不评分，直接进扩展流程
        if "word_count" in (score_info.get("low_dimensions") or []):
            return True, "字数不足，需扩展"

        reasons = []
        average = score_info.get("average")
        if isinstance(average, (int, float)) and average < SCORING_PASS_THRESHOLD:
            reasons.append(f"综合评分{average}低于{SCORING_PASS_THRESHOLD}")

        dim_scores = ChapterQualityService._dimension_scores(score_info.get("scores"))

        floors = [f"{k}({v:g})" for k, v in dim_scores.items() if v < SCORING_DIMENSION_FLOOR]
        if floors:
            reasons.append(f"单维度低于{SCORING_DIMENSION_FLOOR}分：{'、'.join(floors)}")

        low_dims = [k for k, v in dim_scores.items() if v < SCORING_LOW_DIM_THRESHOLD]
        if len(low_dims) >= SCORING_LOW_DIM_MIN_COUNT:
            reasons.append(
                f"低分维度（<{SCORING_LOW_DIM_THRESHOLD}）达{len(low_dims)}个：{'、'.join(low_dims)}"
            )

        high_issues = [
            i for i in (score_info.get("issues") or []) if i.get("severity") == "high"
        ]
        if high_issues:
            reasons.append(f"存在{len(high_issues)}条高优先级问题")

        if reasons:
            return True, "；".join(reasons)
        return False, ""

    @staticmethod
    def _prev_chapter_tail(volume, chapter_number):
        """上一章末尾内容（用于连贯性审核）"""
        prev_obj = ChapterList.objects.filter(
            volume=volume,
            chapter_number=chapter_number - 1,
            status__in=[ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED],
        ).first()
        return (prev_obj.content or "")[-CHAPTER_TAIL_CONTEXT_LENGTH:] if prev_obj else ""

    @staticmethod
    def _apply_fix(volume, chapter_info, content, score_info, user=None, project=None, system_text=""):
        """按审核结果选择修复路径：字数不足走扩展重写，其余走定向修复

        Returns:
            str: 修复后的正文；无法修复时返回空串（调用方保留原文）
        """
        chapter_number = chapter_info['chapter_number']
        chapter_title = chapter_info.get('title', '')

        if "word_count" in (score_info.get("low_dimensions") or []):
            return ChapterQualityService.auto_rewrite_loop(
                volume, content, chapter_info, score_info,
                max_loops=1, user=user, project=project, system_text=system_text,
            )

        issues = score_info.get("issues") or []
        if not issues:
            return ""

        issues_text = "\n".join([
            f"- [{i.get('type', 'unknown')}][{i.get('severity', 'medium')}] "
            f"{i.get('description', '')}"
            + (f"\n  建议: {i.get('suggestion')}" if i.get('suggestion') else "")
            for i in issues
        ])
        try:
            return ChapterQualityService.fix_single_chapter(
                volume, chapter_number, chapter_title, content, issues_text,
                user=user, project=project,
            )
        except Exception as e:
            logger.warning(f"修复第{chapter_number}章失败: {e}")
            return ""

    @staticmethod
    def auto_verify_fix_loop(volume, content, chapter_info, max_loops=2, user=None,
                             project=None, min_words=3000, system_text=""):
        """单章质量闭环：审核 → 修复 → 全文复验（每轮都全文复验）

        初检 1 次 + 最多 `max_loops` 轮「修复 → 复验」，与旧「verify×2 + scoring×1」调用次数持平，
        但初检与复验使用同一套 prompt，问题可逐轮比对。

        Returns:
            (content, score_info)
        """
        chapter_number = chapter_info['chapter_number']
        project = project or volume.project

        if not content:
            return content, {}

        score_info = ChapterQualityService.audit_chapter(
            volume, chapter_info, content, user=user, project=project,
            prev_content=ChapterQualityService._prev_chapter_tail(volume, chapter_number),
            min_words=min_words,
        )

        for loop_idx in range(max_loops):
            need_fix, reason = ChapterQualityService.should_fix(score_info)
            if not need_fix:
                logger.info(f"第{chapter_number}章质量达标（第{loop_idx + 1}轮）：{reason or '未命中任何门槛'}")
                break

            logger.info(f"第{chapter_number}章命中质量门槛（第{loop_idx + 1}轮）：{reason}")
            fixed_content = ChapterQualityService._apply_fix(
                volume, chapter_info, content, score_info,
                user=user, project=project, system_text=system_text,
            )
            if not fixed_content:
                logger.warning(f"第{chapter_number}章修复未产出新内容，保留原文")
                break
            content = fixed_content

            # 每轮全文复验（与初检同一套 prompt）
            score_info = ChapterQualityService.audit_chapter(
                volume, chapter_info, content, user=user, project=project,
                prev_content=ChapterQualityService._prev_chapter_tail(volume, chapter_number),
                min_words=min_words,
            )
            if score_info.get("score_failed"):
                break

        return content, score_info

    @staticmethod
    def fix_single_chapter(volume, chapter_number, chapter_title, chapter_content, issues_text, user=None, project=None):
        """调用修复 LLM 修复章节问题"""
        input_vars = {
            "volume_title": volume.title,
            "volume_summary": volume.summary or "",
            # 统一取词（D2）：有 plan 派生 Markdown，无 plan 回落 content / summary
            "volume_outline": VolumeService.outline_text(volume),
            "chapter_number": chapter_number,
            "chapter_title": chapter_title,
            "chapter_content": chapter_content,
            "issues_text": issues_text,
        }

        client = get_llm_client(
            user=user, scene="chapter_verify", project=project,
            response_format=ResponseFormat.TEXT,
            task_type="chapter_verify_fix",
        )
        # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
        prompt = ChatPromptTemplate.from_messages([
            ("system", CHAPTER_VERIFY_FIX_SYSTEM_PROMPT),
            ("human", CHAPTER_VERIFY_FIX_USER_PROMPT),
        ])
        chain = prompt | client.runnable
        result = client.invoke_chain(chain, input_vars)

        return result.data if isinstance(result.data, str) else (result.raw_content or '')

    @staticmethod
    def auto_rewrite_loop(volume, content, chapter_info, score_info, max_loops=1, user=None, project=None, system_text=""):
        """自动重写低分章节（单章，最多 N 次）"""
        chapter_number = chapter_info['chapter_number']
        chapter_title = chapter_info.get('title', '')
        score_info = score_info or {}

        for loop_idx in range(max_loops):
            avg_score = score_info.get("average", 80)
            if avg_score >= SCORING_PASS_THRESHOLD:
                logger.info(f"第{chapter_number}章评分达标，跳过重写")
                break

            low_dims = score_info.get("low_dimensions", [])
            suggestions = score_info.get("suggestions", {})

            # 构建定向重写提示
            rewrite_hints = []
            word_count_hint = None
            for dim in low_dims:
                suggestion = suggestions.get(dim, "")
                if dim == "word_count":
                    # 字数不足：优先给出具体的字数目标
                    word_count_hint = f"请扩展本章节内容，{suggestion}"
                    continue
                if suggestion:
                    rewrite_hints.append(f"- {dim}: {suggestion}")

            if word_count_hint:
                rewrite_hints.insert(0, word_count_hint)
            if not rewrite_hints:
                rewrite_hints.append("整体质量需要提升")

            rewrite_prompt = (
                f"请重新创作第{chapter_number}章《{chapter_title}》。\n"
                f"本章概述：{chapter_info.get('summary', '')}\n\n"
                f"请重点改进以下方面：\n" + "\n".join(rewrite_hints)
            )

            try:
                messages = [
                    SystemMessage(content=system_text),
                    HumanMessage(content=rewrite_prompt),
                ]
                rewrite_client = get_llm_client(
                    user=user, scene="chapter_content_generate", project=project,
                    response_format=ResponseFormat.TEXT,
                    task_type="chapter_content_generate",
                )
                result = rewrite_client.invoke(messages)
                new_content = result.data if isinstance(result.data, str) else (result.raw_content or '')
                if new_content and new_content.strip():
                    content = new_content.strip()
                    logger.info(f"第{chapter_number}章重写完成 (第{loop_idx + 1}轮)")
                else:
                    logger.warning(f"重写第{chapter_number}章返回内容为空")
            except Exception as e:
                logger.warning(f"重写第{chapter_number}章失败: {e}")

        return content


# ========== 提示词变量装配 ==========

class ChapterPromptService:
    """章节相关 LLM 提示词的变量装配（只做变量拼装，不改提示词文本）"""

    @staticmethod
    def build_content_prompt_vars(project, volume, chapter_info, prev_chapter_tail=None, reference_context="", outline_version_id=None):
        """装配「章节正文生成」的 system / user 变量

        批量生成与单章生成共用；`reference_context` 为显式指定的参考章节正文。
        `outline_version_id` 用于向量检索的版本收窄（P3），未传时回退最新锁定版本。
        """
        chapter_number = chapter_info['chapter_number']
        chapter_title = chapter_info.get('title', '')

        # 前N章末尾 + 后M章概述
        prev_chapters_context, next_chapters_context = ChapterContextService.get_enhanced_adjacent_context(
            volume, chapter_number, title=chapter_title
        )
        # 上一章末尾衔接（优先使用显式指定的参考章节，否则取上一章末尾）
        if prev_chapter_tail is None:
            if reference_context:
                prev_chapter_tail = reference_context[-PREV_CHAPTER_TAIL_LENGTH:]
            else:
                prev_chapter_tail = ChapterContextService.get_prev_chapter_tail(volume, chapter_number)
        # C15 去重：第 N-1 章已按全文注入 `prev_chapters_context`，同一内容的尾部片段不再重复注入
        if prev_chapter_tail and prev_chapter_tail in prev_chapters_context:
            prev_chapter_tail = ""

        return {
            'worldview': None,  # 由调用方填充（基石上下文）
            'characters': None,
            'volume_outline': None,
            'min_words_per_chapter': project.min_words_per_chapter,
            'chapter_number': chapter_number,
            'volume_number': volume.volume_number,
            'volume_title': volume.title,
            'volume_summary': volume.summary or "",
            'chapter_title': chapter_title,
            'chapter_summary': chapter_info.get('summary', '') or "",
            'prev_chapter_tail': prev_chapter_tail,
            'prev_chapters_context': prev_chapters_context,
            'next_chapters_context': next_chapters_context,
            'character_dynamic_states': ChapterContextService.get_character_dynamic_states_context(project),
            'character_trajectories': ChapterContextService.get_character_trajectories_context(project),
            'relationship_subgraph': ChapterContextService.get_relationship_subgraph_context(project),
            'timeline_context': ChapterContextService.get_timeline_context(project),
            'location_context': ChapterContextService.get_location_context(project),
            'relevant_history': ChapterContextService.get_vector_retrieval_context(
                project, chapter_info.get('summary') or chapter_title,
                outline_version_id=outline_version_id,
            ),
        }

    @staticmethod
    def build_batch_check_vars(volume, context_before, main_chapters, context_after,
                               context_start, context_end, start_chapter, end_chapter,
                               chapters_text):
        """装配「批量章节校验」提示词变量"""
        return {
            'volume_title': volume.title,
            'volume_summary': volume.summary or '',
            'context_before_count': len(context_before),
            'context_before_start': context_start if context_before else 0,
            'context_before_end': start_chapter - 1 if context_before else 0,
            'main_count': len(main_chapters),
            'main_start': start_chapter,
            'main_end': end_chapter,
            'context_after_count': len(context_after),
            'context_after_start': end_chapter + 1 if context_after else 0,
            'context_after_end': context_end if context_after else 0,
            'chapters_text': chapters_text,
        }

    @staticmethod
    def build_batch_fix_vars(volume, chapters_text, issues_text):
        """装配「批量章节修复」提示词变量"""
        return {
            'volume_title': volume.title,
            'volume_summary': volume.summary or '',
            'chapters_text': chapters_text,
            'issues_text': issues_text,
        }

    @staticmethod
    def build_reader_review_vars(volume, review_chapters, overlap_count, chapters_text):
        """装配「读者模式审阅」提示词变量"""
        return {
            'volume_title': volume.title,
            'volume_summary': volume.summary or '',
            'total_chapters': len(review_chapters),
            'overlap_count': overlap_count,
            'chapters_text': chapters_text,
        }

    @staticmethod
    def render_content_prompts(content_vars):
        """渲染章节正文的 system / user 文本（变量齐全后调用）"""
        system_text = CHAPTER_CONTENT_SYSTEM_PROMPT.format(**content_vars)
        user_text = CHAPTER_CONTENT_USER_PROMPT.format(**content_vars)
        return system_text, user_text

    @staticmethod
    def render_batch_check_prompts(vars_dict):
        """渲染批量校验的 system / user 文本"""
        return (
            CHAPTER_BATCH_CHECK_SYSTEM_PROMPT.format(**vars_dict),
            CHAPTER_BATCH_CHECK_USER_PROMPT.format(**vars_dict),
        )

    @staticmethod
    def render_batch_fix_prompts(vars_dict):
        """渲染批量修复的 system / user 文本"""
        return (
            CHAPTER_BATCH_FIX_SYSTEM_PROMPT.format(**vars_dict),
            CHAPTER_BATCH_FIX_USER_PROMPT.format(**vars_dict),
        )

    @staticmethod
    def render_reader_review_prompts(vars_dict):
        """渲染读者审阅的 system / user 文本"""
        return (
            READER_REVIEW_SYSTEM_PROMPT.format(**vars_dict),
            READER_REVIEW_USER_PROMPT.format(**vars_dict),
        )


# ========== 章节 CRUD 与管理类操作 ==========

class ChapterService:
    """章节的查询、创建、更新、状态流转与重排"""

    @staticmethod
    def get_chapter(user, chapter_id):
        """按用户权限获取章节；不存在或越权均抛 `ChapterList.DoesNotExist`"""
        return ChapterList.objects.select_related('volume', 'volume__project').get(
            pk=chapter_id, volume__project__user=user,
        )

    @staticmethod
    def create_chapter(volume, chapter_number, title, content):
        """新建章节：后续章节序号后移 + 正文非空时重建索引"""
        # 后续章节序号后移
        later_chapters = ChapterList.objects.filter(
            volume=volume,
            chapter_number__gte=chapter_number
        ).order_by('-chapter_number')
        for chap in later_chapters:
            chap.chapter_number += 1
            chap.save()

        chapter = ChapterList.objects.create(
            volume=volume,
            chapter_number=chapter_number,
            title=title.strip(),
            summary="",
            content=content or "",
            word_count=len(content) if content else 0,
            status=ChapterList.STATUS_DRAFT,
        )

        # 手动新增章节若自带正文 → 显式触发索引（仅标题不触发）
        if (chapter.content or '').strip():
            sync_chapter_index(chapter)

        return chapter

    @staticmethod
    def update_chapter(chapter, title=None, summary=None, content=None):
        """更新章节字段；内容清空时回退到「已生成概述」状态"""
        if title is not None:
            chapter.title = title
        if summary is not None:
            chapter.summary = summary
        if content is not None:
            chapter.content = content
            chapter.word_count = len(content) if content else 0
            # 内容为空时回退到"已生成概述"状态，前端展示"生成正文"按钮
            if not content or not content.strip():
                chapter.status = ChapterList.STATUS_SUMMARY

        chapter.save()
        # 仅当本次提交包含正文时才重建索引（仅改标题 / 摘要不触发）
        if content is not None:
            sync_chapter_index(chapter)

        return chapter

    @staticmethod
    def apply_status_action(chapter, action):
        """执行章节状态操作

        Returns:
            (ok, message, payload)：失败时 payload 为 None，成功时 payload 为响应数据
        """
        if action == 'publish':
            if not chapter.content:
                return False, '章节无内容，无法发布', None
            if chapter.state != ChapterList.STATE_LOCKED:
                return False, '请先锁定章节再发布', None
            chapter.status = ChapterList.STATUS_PUBLISHED
            chapter.published_at = timezone.now()
            chapter.save()
            return True, None, {'state': chapter.state, 'status': chapter.status}

        elif action == 'archive':
            chapter.status = ChapterList.STATUS_ARCHIVED
            chapter.save()
            return True, None, {'state': chapter.state, 'status': chapter.status}

        elif action == 'lock':
            if chapter.is_deleted:
                return False, '已删除章节无法锁定', None
            if chapter.state == ChapterList.STATE_LOCKED:
                return False, '章节已锁定', None
            chapter.state = ChapterList.STATE_LOCKED
            chapter.save()
            return True, None, {'state': chapter.state}

        elif action == 'unlock':
            if chapter.state != ChapterList.STATE_LOCKED:
                return False, '章节未锁定', None
            chapter.state = ChapterList.STATE_NORMAL
            chapter.save()
            return True, None, {'state': chapter.state}

        elif action == 'soft_delete':
            if chapter.state == ChapterList.STATE_LOCKED:
                return False, '章节已锁定，无法删除', None
            if chapter.is_deleted:
                return False, '章节已删除', None
            chapter.is_deleted = True
            chapter.save()
            return True, None, {'state': chapter.state, 'is_deleted': chapter.is_deleted}

        elif action == 'restore':
            if not chapter.is_deleted:
                return False, '该章节未被删除，无需恢复', None
            chapter.is_deleted = False
            chapter.state = ChapterList.STATE_NORMAL
            chapter.save()
            # 恢复后正文仍在 → 重新入索引（软删时向量已由信号清除）
            sync_chapter_index(chapter)
            return True, None, {
                'state': chapter.state, 'status': chapter.status,
                'is_deleted': chapter.is_deleted,
            }

        return False, f'无效的操作: {action}', None

    @staticmethod
    def hard_delete(chapter):
        """永久删除章节"""
        chapter.delete()

    @staticmethod
    def reorder_chapters(volume):
        """重新排列卷内章节序号，返回章节数量"""
        chapters = ChapterList.objects.filter(
            volume=volume,
            is_deleted=False
        ).order_by('chapter_number')

        with transaction.atomic():
            # 先将所有 chapter_number 设为负值，避免 unique_together 冲突
            for idx, chap in enumerate(chapters):
                chap.chapter_number = -(idx + 1)
                chap.save()

            # 再按顺序设置正确的 chapter_number
            for idx, chap in enumerate(chapters):
                chap.chapter_number = idx + 1
                chap.save()

        return chapters.count()

    @staticmethod
    def get_volume_chapters(volume):
        """按卷获取章节列表（不含正文）"""
        return list(volume.chapter_list.all().order_by('chapter_number'))


# ========== 生成编排 ==========

class ChapterGenerationService:
    """章节生成编排：概述准备与落库、已有正文过滤、正文保存"""

    @staticmethod
    def _check_outline_count_limit(pending_count):
        """校验本次待生成概述的章节数是否超限

        Stage 2 已把超限卷拆到 ≤ `MAX_CHAPTERS_PER_VOLUME` 章才落库，正常链路不会触发；
        这里是**存量数据与手动编辑的兜底**：历史遗留的大卷、或用户在卷编辑弹窗把
        `chapter_count` 改到超限，会让一次「卷大纲（幕结构）」生成被截断。
        返回错误信息；未超限返回 None。
        """
        if pending_count and pending_count > MAX_CHAPTERS_PER_VOLUME:
            return (f'本次需生成{pending_count}章概述，超过单卷上限'
                    f'{MAX_CHAPTERS_PER_VOLUME}章。请重新生成卷结构，'
                    f'该段剧情会由 AI 按剧情拆分为多个卷后分别生成')
        return None

    @staticmethod
    def check_previous_volumes_ready(volume):
        """卷级门禁（D3）：卷 N 概述完成才能启动卷 N+1 的概述生成

        返回错误文案；通过返回 None。判断口径与 `prepare_outline_context` 的
        「概述是否完整」一致：无章节、或缺口未补齐即视为未完成。
        """
        previous_volumes = Volume.objects.filter(
            volume_version=volume.volume_version,
            volume_number__lt=volume.volume_number,
        ).order_by('volume_number')
        for prev in previous_volumes:
            existing = list(ChapterList.objects.filter(volume=prev).values_list('chapter_number', flat=True))
            if not existing:
                return (f'第{prev.volume_number}卷「{prev.title}」尚未生成章节概述，'
                        f'请先生成该卷概述')
            if prev.chapter_count and len(existing) < prev.chapter_count:
                return (f'第{prev.volume_number}卷「{prev.title}」的章节概述尚未完整'
                        f'（{len(existing)}/{prev.chapter_count}），请先补齐该卷概述')
        return None

    @staticmethod
    def check_previous_chapter_ready(volume, chapter_number):
        """章级门禁（D3）：生成第 N 章正文前，第 N-1 章必须有正文

        返回错误文案；通过返回 None。
        """
        if chapter_number <= 1:
            return None
        prev = ChapterList.objects.filter(
            volume=volume, chapter_number=chapter_number - 1,
        ).first()
        if prev is None:
            return f'第{chapter_number - 1}章不存在，无法生成第{chapter_number}章'
        if not prev.content or prev.status not in (
            ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED, ChapterList.STATUS_ARCHIVED,
        ):
            return f'第{chapter_number - 1}章尚未生成正文，请先生成第{chapter_number - 1}章'
        return None

    @staticmethod
    def prepare_outline_context(volume):
        """检测卷内已有章节，判断是否需要生成概述、是否存在概述缺口

        Returns:
            dict: {
                'error': str|None,             # 非空表示该卷已有全部正文，需直接返回 400
                'existing_chapters': list,     # 卷内已有章节
                'skip_outline': bool,          # 是否跳过阶段1
                'outline_gap_info': dict|None, # 概述缺口信息
            }
        """
        existing_chapters = list(ChapterList.objects.filter(volume=volume).order_by('chapter_number'))
        skip_outline = False
        outline_gap_info = None  # { "existing_chapters_text": "第1章...", "missing_range": "第5-10章" }
        if not existing_chapters:
            # 全新生成：本次待生成数量 = 卷设定的章节数
            err = ChapterGenerationService._check_outline_count_limit(volume.chapter_count or 0)
            if err:
                return {
                    'error': err, 'existing_chapters': [],
                    'skip_outline': False, 'outline_gap_info': None,
                }
            return {
                'error': None, 'existing_chapters': existing_chapters,
                'skip_outline': skip_outline, 'outline_gap_info': outline_gap_info,
            }

        chapters_with_content = sum(
            1 for ch in existing_chapters
            if ch.status in (ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED, ChapterList.STATUS_ARCHIVED)
            and ch.content
        )
        if chapters_with_content == len(existing_chapters):
            return {
                'error': f'该卷已有{len(existing_chapters)}个章节（含已生成内容），请先删除后再重新生成',
                'existing_chapters': existing_chapters,
                'skip_outline': skip_outline,
                'outline_gap_info': outline_gap_info,
            }

        # 检测概述缺口：volume.chapter_count 已知时判断是否有章节缺失
        if volume.chapter_count and volume.chapter_count > 0:
            max_num = max(ch.chapter_number for ch in existing_chapters)
            existing_nums = {ch.chapter_number for ch in existing_chapters}
            all_nums = set(range(1, volume.chapter_count + 1))
            missing_nums = sorted(all_nums - existing_nums)
            # 同时检查 LLM 输出是否超过 chapter_count（部分生成但未完整）
            extra_nums = sorted(existing_nums - all_nums)
            if missing_nums or (max_num < volume.chapter_count) or extra_nums:
                # 补全生成：本次待生成数量 = 缺失章节数（而非卷设定的总章节数），
                # 这样「已有 200 章、仅补 50 章」的大卷不会被误拦
                err = ChapterGenerationService._check_outline_count_limit(len(missing_nums))
                if err:
                    return {
                        'error': err, 'existing_chapters': existing_chapters,
                        'skip_outline': False, 'outline_gap_info': None,
                    }
                # 有缺口：让 Phase 1 补全
                skip_outline = False
                recent_chapters = existing_chapters[-3:]  # 最后3章
                existing_text = "\n".join([
                    f"第{ch.chapter_number}章 {ch.title}：{ch.summary or '(无概述)'}"
                    for ch in existing_chapters
                ])
                recent_text = "\n".join([
                    f"第{ch.chapter_number}章 {ch.title}：{ch.summary or '(无概述)'}"
                    for ch in recent_chapters
                ]) if recent_chapters else "(暂无)"
                missing_range = f"{min(missing_nums or [volume.chapter_count])}-{volume.chapter_count}章" if missing_nums else f"第{max_num + 1}-{volume.chapter_count}章"
                # 清理多余章节（超过 chapter_count 的）
                if extra_nums:
                    ChapterList.objects.filter(
                        volume=volume,
                        chapter_number__in=extra_nums
                    ).delete()
                    existing_chapters = [ch for ch in existing_chapters if ch.chapter_number not in extra_nums]
                outline_gap_info = {
                    "existing_chapters_text": existing_text,
                    "recent_chapters_text": recent_text,
                    "missing_range": missing_range,
                    "existing_count": len(existing_chapters),
                    "target_count": volume.chapter_count,
                }
            else:
                # 无缺口 → 所有概述完整，跳过 Phase 1
                skip_outline = True
        else:
            # volume.chapter_count 未设置，无法判断完整性，直接跳过 Phase 1
            skip_outline = True

        return {
            'error': None, 'existing_chapters': existing_chapters,
            'skip_outline': skip_outline, 'outline_gap_info': outline_gap_info,
        }

    @staticmethod
    def save_outline_chapters(volume, outline_data):
        """将阶段1 LLM 返回的章节概述落库，返回扁平化的章节信息列表

        已有正文章节保护：已进入正文（`content` 非空）的章节**不覆盖**——
        单幕重跑 / 按缺口续跑时 LLM 可能把整幕章节一并返回，若不跳过，
        会把正文章节打回 summary 态并覆盖其概述。

        RV11 幽灵章节修复：`update_or_create` 的 lookup 不含 `is_deleted`，
        命中软删行时会把标题 / 概述更新上去却不复活它，新生成的章节处于
        「隐形 + 只读」状态。故在 `defaults` 中显式 `is_deleted=False` 复活。
        """
        outline_chapters = []
        chapter_number_counter = 0
        for chap_data in outline_data:
            chapter_number_counter += 1
            if not isinstance(chap_data, dict):
                continue
            chap_number = chap_data.get('chapter_number') or chapter_number_counter
            chap_title = chap_data.get('title') or f'第{chap_number}章'
            chap_summary = chap_data.get('summary', '')

            # 已有正文章节保护（软删章节不在此列：它们仍算缺口，由续跑重建）
            existing = ChapterList.objects.filter(
                volume=volume, chapter_number=chap_number, is_deleted=False,
            ).first()
            if existing and existing.content:
                continue

            ChapterList.objects.update_or_create(
                volume=volume,
                chapter_number=chap_number,
                defaults={
                    'title': chap_title,
                    'summary': chap_summary,
                    'status': ChapterList.STATUS_SUMMARY,
                    'word_count': 0,
                    # RV11：命中软删行时显式复活，避免产出「隐形 + 只读」的幽灵章节
                    'is_deleted': False,
                },
            )

            outline_chapters.append({
                'chapter_number': chap_number,
                'title': chap_title,
                'summary': chap_summary,
            })

        return outline_chapters

    @staticmethod
    def filter_chapters_without_content(volume, outline_chapters):
        """过滤掉已有正文的章节，返回 (剩余章节, 被跳过的章节号列表)"""
        existing_chapter_numbers = set(
            ChapterList.objects.filter(
                volume=volume,
                chapter_number__in=[ch['chapter_number'] for ch in outline_chapters],
                status__in=(ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED, ChapterList.STATUS_ARCHIVED),
            ).exclude(content='').values_list('chapter_number', flat=True)
        )
        if not existing_chapter_numbers:
            return outline_chapters, []

        skipped = []
        remaining = []
        for ch in outline_chapters:
            if ch['chapter_number'] in existing_chapter_numbers:
                skipped.append(ch['chapter_number'])
            else:
                remaining.append(ch)

        return remaining, sorted(skipped)

    @staticmethod
    def save_generated_content(chapter, content):
        """保存生成的章节正文并重建向量索引，返回字数"""
        word_count = len(content)
        chapter.content = content
        chapter.word_count = word_count
        chapter.status = ChapterList.STATUS_DRAFT
        chapter.save()
        # 正文变更 → 显式重建向量索引（概述阶段不触发）
        sync_chapter_index(chapter)
        return word_count


# ========== 批量校验 / 修复 / 读者审阅的数据准备 ==========

class ChapterBatchService:
    """批量校验、批量修复、读者审阅的章节切片与文本构建"""

    BATCH_SIZE = 10   # 每批核心章节数
    OVERLAP = 3       # 前后扩展 / 重叠章节数

    @staticmethod
    def build_chapter_text(chapter, with_word_count=False):
        """构建单章文本片段（批量场景截断到 5000 字）"""
        content = chapter.content or ''
        if with_word_count:
            return f"=== 第{chapter.chapter_number}章 {chapter.title or ''} ===\n字数: {len(content)}\n{content[:5000]}"
        return f"=== 第{chapter.chapter_number}章 {chapter.title or ''} ===\n{content[:5000]}"

    @staticmethod
    def prepare_batch_check(volume, start_chapter, end_chapter):
        """批量校验的章节切片：前3章上下文 / 核心10章 / 后3章上下文

        Returns:
            (ok, message, payload)
        """
        all_chapters = list(ChapterList.objects.filter(
            volume=volume,
            is_deleted=False,
        ).order_by('chapter_number'))

        if not all_chapters:
            return False, '该卷下没有可用章节', None

        min_ch = all_chapters[0].chapter_number
        max_ch = all_chapters[-1].chapter_number

        # 扩展前后各3章作为上下文
        context_start = max(min_ch, start_chapter - ChapterBatchService.OVERLAP)
        context_end = min(max_ch, end_chapter + ChapterBatchService.OVERLAP)

        # 筛选范围内的章节
        review_chapters = [ch for ch in all_chapters
                           if context_start <= ch.chapter_number <= context_end]

        # 按内容划分：前3章（只读上下文）、核心10章（主要校验）、后3章（可修改上下文）
        context_before = [ch for ch in review_chapters if ch.chapter_number < start_chapter]
        main_chapters = [ch for ch in review_chapters
                         if start_chapter <= ch.chapter_number <= end_chapter]
        context_after = [ch for ch in review_chapters if ch.chapter_number > end_chapter]

        chapters_text = "\n\n".join([
            ChapterBatchService.build_chapter_text(ch, with_word_count=True)
            for ch in review_chapters
        ])

        return True, None, {
            'context_start': context_start,
            'context_end': context_end,
            'context_before': context_before,
            'main_chapters': main_chapters,
            'context_after': context_after,
            'chapters_text': chapters_text,
        }

    @staticmethod
    def prepare_batch_fix(volume, issues):
        """批量修复的章节与问题文本准备

        Returns:
            (ok, message, payload)
        """
        # 收集涉及的所有章节号
        chapter_numbers = set()
        for issue in issues:
            cn = issue.get('chapter_number')
            if cn:
                chapter_numbers.add(int(cn))
        # 也收集跨章节问题的章节号（`chapters` 可能为 None：单章问题的
        # 该字段为空，前端会传 `chapters: i.chapters || null`，需容错）
        for issue in issues:
            chs = issue.get('chapters') or []
            for cn in chs:
                chapter_numbers.add(int(cn))

        if not chapter_numbers:
            return False, '无法确定需要修复的章节', None

        # 获取相关章节
        chapters = list(ChapterList.objects.filter(
            volume=volume,
            chapter_number__in=chapter_numbers,
            is_deleted=False,
        ).order_by('chapter_number'))

        # 构建上下文：获取所有涉及章节前后各1章作为参考
        all_context_numbers = set(chapter_numbers)
        for cn in chapter_numbers:
            all_context_numbers.add(cn - 1)
            all_context_numbers.add(cn + 1)
        all_context_numbers = {n for n in all_context_numbers
                                if min(chapter_numbers) - 3 <= n <= max(chapter_numbers) + 3}

        context_chapters = list(ChapterList.objects.filter(
            volume=volume,
            chapter_number__in=all_context_numbers,
            is_deleted=False,
        ).order_by('chapter_number'))

        chapters_text = "\n\n".join([
            ChapterBatchService.build_chapter_text(ch) for ch in context_chapters
        ])

        # 构建问题文本
        issues_text_parts = []
        for i, issue in enumerate(issues):
            cn = issue.get('chapter_number', '?')
            t = issue.get('type', '?')
            desc = issue.get('description', '')
            suggestion = issue.get('suggestion', '')
            user_comment = issue.get('user_comment', '')
            text = f"问题{i + 1}[第{cn}章][{t}]: {desc}"
            if suggestion:
                text += f"\n  建议: {suggestion}"
            if user_comment:
                text += f"\n  用户意见: {user_comment}"
            issues_text_parts.append(text)
        issues_text = "\n\n".join(issues_text_parts)

        # 记录原内容用于对比
        original_chapters = {}
        for ch in chapters:
            original_chapters[ch.chapter_number] = {
                'id': ch.pk,
                'title': ch.title,
                'content': ch.content,
                'word_count': ch.word_count,
            }

        return True, None, {
            'chapters_text': chapters_text,
            'issues_text': issues_text,
            'original_chapters': original_chapters,
        }

    @staticmethod
    def prepare_reader_review(volume):
        """读者审阅的可审阅章节列表

        Returns:
            (ok, message, chapters)
        """
        chapters = list(ChapterList.objects.filter(
            volume=volume,
            is_deleted=False,
            status__in=(ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED, ChapterList.STATUS_ARCHIVED),
        ).exclude(content='').order_by('chapter_number'))

        if len(chapters) < 2:
            return False, '可审阅的章节不足（至少需要2章）', []

        return True, None, chapters


# ========== 异步任务体（Celery 任务调用的业务实现） ==========

#: 卷大纲段落组（幕）标题的容错解析
#: 兼容「第1-10章」「第1章-第10章」「第1章~第10章」，以及模型笔误「第第151-160章」
_ACT_HEADING_RE = re.compile(
    r'第\s*(\d{1,4})\s*章?\s*(?:[-—–~～至到]\s*第?\s*(\d{1,4})\s*章)?'
)


def _normalize_chapter_number(value):
    """把 LLM 返回的章节号归一为 int；无法解析返回 None"""
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _extract_act_title(line, match):
    """从段落组标题行里取「段落主题」文本"""
    text = line.strip().lstrip('#').strip().strip('*').strip()
    # `match` 的偏移是在原始行上算的，去掉 `#` / `*` 前缀后需在 text 上重新定位
    inner = _ACT_HEADING_RE.search(text)
    tail = text[(inner or match).end():].strip()
    for sep in ('：', ':', '—', '–', '-', '、'):
        if tail.startswith(sep):
            tail = tail[len(sep):].strip()
            break
    return tail or text


class ChapterSummaryTaskService:
    """章节概述生成的异步任务体（D1 分批 / D2 批间上下文 / E6 按幕落库 / E7 按卷循环）

    任务粒度 = 卷，任务内按「幕」（卷大纲段落组）串行循环：
    逐幕生成 → 逐幕幂等落库 → 逐幕推进进度；断点续跑由「按幕比对缺口」实现。
    """

    #: 幕内失败重试次数（12.7 修订：重试 2 次 → 共 3 次尝试，仍失败则停止整个任务并标记失败幕）
    MAX_ACT_RETRY = 2

    #: 单次 LLM 调用的最大章节数（12.8 修订）
    #: 实测 `mimo-v2.6-flash` 在「一次要 10 章」时高频退化为只回 1~2 章且 summary 半句截断
    #: （同一提示词 3 轮采样：9 / 2 / 1 章），故把单次输出规模压到小批，用调用次数换稳定性。
    MAX_CHAPTERS_PER_CALL = 3

    @staticmethod
    def build_prompt():
        """章节概述生成的提示词模板（取词直接引用本 app 的 prompts 常量）"""
        return ChatPromptTemplate.from_messages([
            ("system", CHAPTER_OUTLINE_SYSTEM_PROMPT),
            ("human", CHAPTER_OUTLINE_USER_PROMPT),
        ])

    @staticmethod
    def run(task_id):
        """任务体入口（由 `apps/chapter/tasks.py` 的 Celery 任务调用）"""
        from apps.generation.models import GenerationTask, GenerationTaskEvent
        from apps.generation.services import GenerationTaskService

        task = GenerationTask.objects.filter(pk=task_id).select_related(
            'project', 'volume', 'user',
        ).first()
        if task is None:
            logger.error(f'章节概述任务不存在: task_id={task_id}')
            return
        if task.status != GenerationTask.STATUS_RUNNING:
            logger.info(f'章节概述任务 #{task_id} 已非运行中（{task.status}），跳过执行')
            return

        # Celery worker 无 HTTP 上下文：从任务记录恢复请求级 trace，
        # 使任务内每次 LLM 调用都归到发起请求的同一个 trace（统计口径「一次请求 = 一行」）
        set_trace_id(task.trace_id)

        volume = task.volume
        project = task.project
        user = task.user
        outline_version_id = (task.scope or {}).get('outline_version_id')

        GenerationTaskService.record_event(
            task.pk, GenerationTaskEvent.STEP_PREPARE,
            GenerationTaskEvent.STATUS_STARTED, '开始生成章节概述',
        )

        acts = ChapterSummaryTaskService.resolve_acts(volume)
        total_acts = len(acts)
        GenerationTaskService.update_progress(
            task, done_acts=0, total_acts=total_acts, current_act=0, generated_chapters=0,
        )

        client = get_llm_client(
            user=user, scene="chapter_outline_generate", project=project,
            response_format=ResponseFormat.JSON,
            json_schema=CHAPTER_SUMMARY_SCHEMA,
            task_type="chapter_outline_generate",
            trace_id=task.trace_id,
        )
        # 基石上下文（带 Redis 缓存）与项目大纲全卷复用一次，不再逐幕重复装配
        # 人物清单（E8）：给 LLM「本卷有哪些角色」的固定基底
        worldview, characters, _volume_outline = ChapterContextService.get_cornerstone_context(
            project, volume, outline_version_id=outline_version_id,
        )
        project_outline = ChapterContextService.get_project_outline(
            project, outline_version_id=outline_version_id,
        )
        # 取词直接引用本 app 的 prompts 常量
        prompt = ChapterSummaryTaskService.build_prompt()

        done_acts = 0
        generated_total = 0
        missing_total = []

        for index, act in enumerate(acts, start=1):
            if not GenerationTaskService.is_running(task):
                logger.info(f'章节概述任务 #{task.pk} 已被停止，退出循环')
                return

            start = act.get('start_chapter_number')
            end = act.get('end_chapter_number')
            pending = ChapterSummaryTaskService.pending_chapters(volume, act)

            if pending == []:
                done_acts += 1
                GenerationTaskService.record_event(
                    task.pk, GenerationTaskEvent.STEP_ACT,
                    GenerationTaskEvent.STATUS_DONE,
                    f'第{index}幕（{act.get("title") or "未命名"}）概述已完整，跳过',
                    detail={'act_number': index},
                )
                GenerationTaskService.update_progress(
                    task, done_acts=done_acts, current_act=index,
                    generated_chapters=generated_total,
                )
                continue

            act_label = f'{start}-{end} 章' if start and end else '全卷'
            GenerationTaskService.update_progress(
                task, current_act=index, current_act_range=act_label,
            )
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_ACT,
                GenerationTaskEvent.STATUS_STARTED,
                f'正在生成第{act_label}概述（第{index}/{total_acts}幕）',
                detail={'act_number': index, 'start_chapter': start, 'end_chapter': end},
            )

            try:
                saved = ChapterSummaryTaskService.generate_act(
                    task, volume, act, pending,
                    client=client, prompt=prompt,
                    worldview=worldview, project_outline=project_outline,
                    characters=characters, total_acts=total_acts,
                )
            except Exception as e:
                logger.error(f'章节概述任务 #{task.pk} 第{index}幕生成失败: {e}')
                GenerationTaskService.record_event(
                    task.pk, GenerationTaskEvent.STEP_ACT,
                    GenerationTaskEvent.STATUS_FAILED,
                    f'第{index}幕生成失败：{e}',
                    detail={'act_number': index},
                )
                GenerationTaskService.mark_failed(
                    task, f'第{index}幕（{act_label}）生成失败：{e}', stop_reason='幕生成失败',
                )
                return

            saved_numbers = {ch['chapter_number'] for ch in saved}
            generated_total += len(saved)
            done_acts += 1
            GenerationTaskService.update_progress(
                task, done_acts=done_acts, current_act=index,
                generated_chapters=generated_total,
            )
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_ACT,
                GenerationTaskEvent.STATUS_DONE,
                f'第{act_label}概述完成，生成 {len(saved)} 章',
                detail={'act_number': index, 'chapter_numbers': sorted(saved_numbers)},
            )

            if pending:
                missing = [n for n in pending if n not in saved_numbers]
                if missing:
                    missing_total.extend(missing)
                    GenerationTaskService.record_event(
                        task.pk, GenerationTaskEvent.STEP_ACT,
                        GenerationTaskEvent.STATUS_FAILED,
                        f'第{act_label}仍缺章节概述：{missing}（可重新提交按缺口续跑）',
                        detail={'act_number': index, 'missing_chapters': missing},
                    )

        GenerationTaskService.mark_completed(
            task,
            result={
                'volume_id': volume.pk,
                'generated_chapters': generated_total,
                'missing_chapters': sorted(missing_total),
            },
            message=f'章节概述生成完成，共 {generated_total} 章',
        )

    # ---------- 幕（批次）解析 ----------

    @staticmethod
    def resolve_acts(volume):
        """解析该卷的「幕」列表（批次边界）

        优先取卷大纲结构化后的 `plan.acts`（E1）；未 JSON 化时按卷大纲自身的
        段落组（`## 第X-Y章：段落主题`）解析（D1）。段落组解析失败仅告警，
        退化为「整卷一次调用」，不做三层兜底（5.1 定案）。
        """
        plan = getattr(volume, 'plan', None) or {}
        plan_acts = plan.get('acts') if isinstance(plan, dict) else None
        if plan_acts:
            acts = [
                {
                    'act_number': act.get('act_number') or idx,
                    'title': act.get('title') or '',
                    'start_chapter_number': act.get('start_chapter_number'),
                    'end_chapter_number': act.get('end_chapter_number'),
                }
                for idx, act in enumerate(plan_acts, start=1)
                if isinstance(act, dict)
            ]
            if acts:
                return acts

        acts = ChapterSummaryTaskService.parse_acts_from_outline(
            volume.content or '', fallback_total=volume.chapter_count,
        )
        if len(acts) == 1 and acts[0].get('start_chapter_number') == 1:
            logger.warning(
                f'卷 #{volume.pk} 未解析出段落组结构，退化为整卷一次调用'
                f'（章节数={volume.chapter_count}）'
            )
        return acts

    @staticmethod
    def parse_acts_from_outline(text, fallback_total=None):
        """按卷大纲的段落组标题解析「幕」

        Returns:
            list[dict]: 每幕含 act_number / title / start_chapter_number / end_chapter_number
        """
        acts = []
        seen = set()
        if text:
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or not (stripped.startswith('#') or stripped.startswith('**')):
                    continue
                match = _ACT_HEADING_RE.search(stripped)
                if not match:
                    continue
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else start
                if end < start:
                    start, end = end, start
                if (start, end) in seen:
                    continue
                seen.add((start, end))
                acts.append({
                    'act_number': len(acts) + 1,
                    'title': _extract_act_title(stripped, match),
                    'start_chapter_number': start,
                    'end_chapter_number': end,
                })

        acts.sort(key=lambda a: a['start_chapter_number'])
        for idx, act in enumerate(acts, start=1):
            act['act_number'] = idx
        if not acts:
            # 解析失败：退化为整卷一次调用
            return [{
                'act_number': 1, 'title': '全卷',
                'start_chapter_number': 1, 'end_chapter_number': fallback_total,
            }]
        return acts

    @staticmethod
    def pending_chapters(volume, act):
        """该幕待生成概述的章节号（断点续跑按幕比对缺口）

        Returns:
            list[int] | None: 待生成章节号；`None` 表示无法判断（无章节数时全跑）
        """
        start = act.get('start_chapter_number')
        end = act.get('end_chapter_number')
        existing_numbers = set(
            ChapterList.objects.filter(volume=volume)
            .filter(is_deleted=False)
            .values_list('chapter_number', flat=True)
        )
        if not start or not end:
            return None
        if start > end:
            start, end = end, start
        return [n for n in range(start, end + 1) if n not in existing_numbers]

    # ---------- 单幕生成 ----------

    @staticmethod
    def generate_act(task, volume, act, pending, client=None, prompt=None,
                     worldview='', project_outline='', characters='', total_acts=0):
        """生成一幕的章节概述并落库（按小批切分 + 逐批补缺口重试）

        单次调用规模压到 `MAX_CHAPTERS_PER_CALL` 章：模型在「一次要 10 章」时会退化为
        只回 1~2 章且 summary 半句截断（实测 3 轮：9 / 2 / 1 章），拆小批后每次只需
        产出 3 章，缺口由 `_generate_chunk` 逐轮补齐。

        Returns:
            list[dict]: 落库的章节 [{chapter_number, title, summary}]

        Raises:
            Exception: 某批全部尝试均一无所获
        """
        if not pending:
            # 无法判断缺口（幕无章节区间）时退回整幕一次调用
            return ChapterSummaryTaskService._generate_chunk(
                volume, act, None, client=client, prompt=prompt,
                worldview=worldview, project_outline=project_outline,
                characters=characters,
            )

        chunk_size = ChapterSummaryTaskService.MAX_CHAPTERS_PER_CALL
        chunks = [pending[i:i + chunk_size] for i in range(0, len(pending), chunk_size)]
        saved = []
        for index, chunk in enumerate(chunks, start=1):
            logger.info(
                f'章节概述第{act.get("act_number")}幕第{index}/{len(chunks)}批：{chunk}'
            )
            saved.extend(ChapterSummaryTaskService._generate_chunk(
                volume, act, chunk, client=client, prompt=prompt,
                worldview=worldview, project_outline=project_outline,
                characters=characters,
            ))
        return saved

    @staticmethod
    def _generate_chunk(volume, act, pending, client=None, prompt=None,
                        worldview='', project_outline='', characters=''):
        """生成一批章节概述并落库（`pending=None` 表示整幕一次调用）

        每轮产出**立即落库、只对缺口重试**：模型偶发「只回 1 章」时该轮产出不被丢弃，
        下一轮 prompt 也能从「已生成章节」里看到它；因此即使模型每次都只回 1 章，
        缺口也会单调收敛，不会出现「整批重试 3 次后只剩 1 章」。

        Returns:
            list[dict]: 本批落库的章节；重试耗尽仍缺缺口时返回已落库的部分

        Raises:
            Exception: 全部尝试均无产出且最后一次为异常
        """
        max_attempt = ChapterSummaryTaskService.MAX_ACT_RETRY + 1
        collected = []
        remaining = list(pending) if pending else None
        allowed = set(remaining) if remaining else None
        last_error = None
        for attempt in range(1, max_attempt + 1):
            try:
                raw_items = ChapterSummaryTaskService._invoke_llm(
                    volume, act, remaining, client=client, prompt=prompt,
                    worldview=worldview, project_outline=project_outline,
                    characters=characters,
                )
                in_range, out_of_range = ChapterSummaryTaskService._validate_range(
                    raw_items, act, remaining,
                )
                if allowed is not None:
                    # 只收本批章节号：模型顺带多输出的其他章号丢弃，交由对应批次处理
                    in_range = [
                        item for item in in_range
                        if item['chapter_number'] in allowed
                    ]
                if in_range:
                    # 立即落库：本轮已产出即使不足也保留，重试只补缺口
                    saved_now = ChapterGenerationService.save_outline_chapters(
                        volume, in_range,
                    )
                    collected.extend(saved_now)
                    if allowed is None:
                        return collected
                    allowed -= {item['chapter_number'] for item in saved_now}
                    remaining = [n for n in remaining if n in allowed]
                    if not remaining:
                        return collected
                if not in_range:
                    last_error = ValueError('未生成任何章节概述')
                elif out_of_range:
                    last_error = ValueError(f'生成了越界章节号：{out_of_range}')
                else:
                    last_error = ValueError(f'产出章节数不足，仍缺 {remaining}')
                if attempt < max_attempt:
                    logger.warning(
                        f'章节概述产出不足（第{act.get("act_number")}幕，第{attempt}次）：'
                        f'{last_error}，重试'
                    )
            except Exception as e:
                logger.warning(
                    f'第{act.get("act_number")}幕生成异常（第{attempt}次）: {e}'
                )
                last_error = e
        if collected:
            return collected
        raise last_error or ValueError('幕生成失败')

    @staticmethod
    def _invoke_llm(volume, act, pending, client=None, prompt=None,
                    worldview='', project_outline='', characters=''):
        """调用 LLM 生成一幕概述（流式收集，过程中不做 SSE 推送）

        走 `client.stream_structured`：任务路径拿不到 SSE 的三轮容错（repair / regen），
        而幕内容动辄上万 token，截断与 JSON 语法错是主要失败原因（实测幕级 `json_parse` /
        `truncated`），故这里复用同一套容错，只消费最终的 `type='json'` 结果，
        `chunk` / `status` 丢弃（章节侧只走 REST 轮询，事件表仅作进度日志）。
        """
        prompt = prompt or ChapterSummaryTaskService.build_prompt()
        start = act.get('start_chapter_number')
        end = act.get('end_chapter_number')
        # 本次调用的输出规模按幕（或缺口）计数：直接用卷总数会与【生成范围约束】冲突，
        # 实测 LLM 会为凑满卷总数把前序幕已生成的章节号一并输出，触发 E9 越界重试。
        if pending:
            scope_count = len(pending)
        elif start and end:
            scope_count = abs(end - start) + 1
        else:
            scope_count = volume.chapter_count or 0
        if scope_count:
            chapter_count_section = f"本次生成章节数：{scope_count}章"
            chapter_count_requirement = "请严格按照本次生成章节数生成章节，"
            chapter_count_rule = f"本次章节数量必须为{scope_count}章，不能多也不能少"
        else:
            chapter_count_section = ""
            chapter_count_requirement = "请根据卷大纲合理规划章节数量，"
            chapter_count_rule = "根据卷大纲的情节走向和节奏，合理确定章节数量"

        input_vars = {
            "worldview": worldview,
            "characters": characters,
            "project_outline": project_outline,
            # E8：卷级约束单独前置 + 全量 plan（无 plan 的存量卷回落 Markdown 快照）
            "volume_constraints": ChapterSummaryTaskService.build_volume_constraints(volume),
            "volume_outline": ChapterSummaryTaskService.build_volume_outline(volume),
            "volume_number": volume.volume_number,
            "volume_title": volume.title,
            "volume_summary": volume.summary or "",
            "chapter_count_section": chapter_count_section,
            "chapter_count_requirement": chapter_count_requirement,
            "chapter_count_rule": chapter_count_rule,
            "existing_chapters_info": ChapterSummaryTaskService.build_existing_info(volume, act),
            "gap_instruction": ChapterSummaryTaskService.build_range_instruction(act, pending),
        }

        outline_data = None
        messages = prompt.format_messages(**input_vars)
        for item in client.stream_structured(messages):
            if item.type != 'json':
                continue
            outline_data = item.data
        # LLM 输出契约顶层为 `{"chapters": [...]}`（root 对象，见 chapter.schemas）；
        # 宽容解析根对象 / 裸数组两种形态，统一汇聚为 chapters 列表供上层消费。
        if isinstance(outline_data, dict):
            outline_data = outline_data.get('chapters')
        if not isinstance(outline_data, list):
            raise ValueError('LLM 未返回章节概述列表')
        return outline_data

    @staticmethod
    def build_range_instruction(act, pending):
        """本幕的输出范围约束（E9：越界不靠削弱输入视野解决，靠输出后校验兜住）"""
        start = act.get('start_chapter_number')
        end = act.get('end_chapter_number')
        if not start or not end:
            return ""
        parts = [
            "【生成范围约束】",
            f"本次只生成第 {start}-{end} 章（含两端）的概述，"
            f"chapter_number 必须落在 {start}~{end} 内，不得越界。",
        ]
        if pending:
            parts.append(f"本次待生成的章节号：{pending}")
            # 必须逐号点名要求：只给范围时模型会按提示词示例的元素个数「凑一条就停」
            # （实测 mimo 只输出 1 章并把 summary 截断，故这里把「输出条数」写死）
            if len(pending) == 1:
                parts.append("本次只需生成这 1 个章节，chapters 数组必须恰好包含 1 个元素。")
            else:
                parts.append(
                    f"必须为上述 {len(pending)} 个章节号各输出一个元素，"
                    f"chapters 数组长度必须为 {len(pending)}，不得只输出 1 个。"
                )
            # 不能说「原样保留」：LLM 会理解为「一并输出」，导致整幕重复生成已有章节
            parts.append("已存在概述的章节无需输出，也不要出现在结果中。")
        return "\n".join(parts) + "\n"

    @staticmethod
    def build_volume_constraints(volume):
        """【本卷约束】块（E8）：从 `plan` 提取卷级约束并单独前置

        `goal` / `conflict` / `arc` / `end_state` 混在整卷大纲中间时 LLM 容易忽略，
        而它们恰是本幕最该对齐的；存量 Markdown 卷（`plan` 为空）返回空串，
        退化为「仅靠卷大纲」。
        """
        plan = getattr(volume, 'plan', None) or {}
        if not isinstance(plan, dict) or not plan:
            return ''
        lines = []
        for label, key in (
            ('本卷核心目标', 'goal'),
            ('本卷主要冲突', 'conflict'),
            ('主角角色弧光', 'arc'),
        ):
            value = plan.get(key)
            if value:
                lines.append(f'- {label}：{value}')
        # `end_state` 是事实清单（字符串数组），逐条子项展开，
        # 避免把数组以 Python repr 形态喂给 LLM
        end_state = [fact for fact in plan.get('end_state') or [] if fact]
        if end_state:
            lines.append('- 卷末必须达成的状态：')
            lines.extend(f'  - {fact}' for fact in end_state)
        if not lines:
            return ''
        return '【本卷约束（本幕必须与之对齐）】\n' + '\n'.join(lines) + '\n\n'

    @staticmethod
    def build_volume_outline(volume):
        """整卷大纲文本（逐幕概述生成的输入）：统一走取词入口（5.1c #4）

        RV7：口径由 `json(indent=2)` 切换为 **markdown** —— 概述生成是叙事消费
        场景，markdown 贴近原文且省 token；结构化约束由 `build_volume_constraints`
        单独提供（卷级标量），二者互补。
        """
        return VolumeService.outline_text(volume)

    @staticmethod
    def build_existing_info(volume, act):
        """批次间上下文（D2）+ 本卷已生成章节标题列表（E8）+ 跨卷衔接（5.13）"""
        start = act.get('start_chapter_number') or 0
        chapters = list(
            ChapterList.objects.filter(volume=volume)
            .filter(is_deleted=False)
            .order_by('chapter_number')
        )
        sections = []
        # 5.13 跨卷衔接：注入上一卷末尾 1-3 章的标题 + 概述（复用本槽位，与 D2 同一机制）
        previous_volume_tail = ChapterSummaryTaskService.build_previous_volume_tail(volume)
        if previous_volume_tail:
            sections.append(previous_volume_tail)
        if chapters:
            # 廉价脉络：只给标题，防角色 / 伏笔跨幕重复
            titles = "\n".join(
                f"第{ch.chapter_number}章 {ch.title or '(无标题)'}" for ch in chapters
            )
            # 明示只读：否则 LLM 会把这批标题当成待输出清单，整幕重复生成已有章节（触发 E9 重跑）
            sections.append(
                f"【本卷已生成章节标题列表】\n{titles}\n"
                "（以上章节均已生成，仅供衔接与去重参考，禁止出现在本次输出中）"
            )
        # 上一幕尾部 2-3 章概述（精确衔接）
        previous = [ch for ch in chapters if ch.chapter_number < start][-3:]
        if previous:
            tail = "\n".join(
                f"第{ch.chapter_number}章 {ch.title}：{ch.summary or '(无概述)'}"
                for ch in previous
            )
            sections.append(f"【上一幕尾部章节概述】\n{tail}")
        return "\n\n".join(sections) + ("\n" if sections else "")

    #: 跨卷衔接注入的上一卷尾部章节数（5.13）
    PREV_VOLUME_TAIL_CHAPTERS = 3

    @staticmethod
    def build_previous_volume_tail(volume):
        """跨卷衔接（5.13）：上一卷末尾 1-3 章的「标题 + 概述」，首卷返回空串"""
        previous_volume = Volume.objects.filter(
            volume_version=volume.volume_version,
            volume_number__lt=volume.volume_number,
        ).order_by('-volume_number').first()
        if previous_volume is None:
            return ""
        tail = list(
            ChapterList.objects.filter(volume=previous_volume, is_deleted=False)
            .order_by('-chapter_number')[:ChapterSummaryTaskService.PREV_VOLUME_TAIL_CHAPTERS]
        )
        if not tail:
            return ""
        tail.sort(key=lambda ch: ch.chapter_number)
        lines = "\n".join(
            f"第{ch.chapter_number}章 {ch.title or '(无标题)'}：{ch.summary or '(无概述)'}"
            for ch in tail
        )
        return (
            f"【上一卷（第{previous_volume.volume_number}卷 {previous_volume.title}）结尾章节】\n"
            f"{lines}"
        )

    @staticmethod
    def _validate_range(raw_items, act, pending):
        """越界后校验（E9）+ 缺失章节号补齐

        Returns:
            (in_range, out_of_range): 落在幕边界内的条目 / 越界的章节号列表
        """
        start = act.get('start_chapter_number')
        end = act.get('end_chapter_number')
        items = [item for item in (raw_items or []) if isinstance(item, dict)]
        if start and end and start > end:
            start, end = end, start

        in_range = []
        out_of_range = []
        for idx, item in enumerate(items):
            number = _normalize_chapter_number(item.get('chapter_number'))
            if number is None and pending and idx < len(pending):
                # LLM 漏写章节号时，按本幕待生成章节号顺序补齐
                number = pending[idx]
            if number is None:
                number = (start or 1) + idx
            if start and end and not (start <= number <= end):
                out_of_range.append(number)
                continue
            item = dict(item)
            item['chapter_number'] = number
            in_range.append(item)
        return in_range, out_of_range


class ChapterContentTaskService:
    """章节正文生成的异步任务体（多章串行 for 循环，C13 / C14 / D3 章级门禁）

    逐章复用「生成一章」的同一条链路：上下文装配 → 生成 → 质量闭环 → 落库 → 状态抽取。
    单次上限由视图层保证（≤ `MAX_CHAPTERS_PER_CONTENT_TASK` 章，超出由前端切段串行提交）。
    """

    @staticmethod
    def run(task_id):
        """任务体入口（由 `apps/chapter/tasks.py` 的 Celery 任务调用）"""
        from apps.generation.models import GenerationTask, GenerationTaskEvent
        from apps.generation.services import GenerationTaskService

        task = GenerationTask.objects.filter(pk=task_id).select_related(
            'project', 'volume', 'user',
        ).first()
        if task is None:
            logger.error(f'章节正文任务不存在: task_id={task_id}')
            return
        if task.status != GenerationTask.STATUS_RUNNING:
            logger.info(f'章节正文任务 #{task_id} 已非运行中（{task.status}），跳过执行')
            return

        # Celery worker 无 HTTP 上下文：从任务记录恢复请求级 trace，
        # 使任务内每次 LLM 调用（含 repair / regen 子调用）都归到发起请求的同一个 trace
        set_trace_id(task.trace_id)

        volume = task.volume
        project = task.project
        user = task.user
        scope = task.scope or {}
        start_chapter = scope.get('start_chapter')
        end_chapter = scope.get('end_chapter')
        outline_version_id = scope.get('outline_version_id')

        GenerationTaskService.record_event(
            task.pk, GenerationTaskEvent.STEP_PREPARE,
            GenerationTaskEvent.STATUS_STARTED, '开始生成章节正文',
        )

        queryset = ChapterList.objects.filter(volume=volume, is_deleted=False)
        if start_chapter:
            queryset = queryset.filter(chapter_number__gte=start_chapter)
        if end_chapter:
            queryset = queryset.filter(chapter_number__lte=end_chapter)
        chapters = list(queryset.order_by('chapter_number'))

        if not chapters:
            GenerationTaskService.mark_failed(task, '该范围内没有可生成的章节')
            return

        # 章级门禁（D3）：区间首章的前一章必须有正文
        gate_error = ChapterGenerationService.check_previous_chapter_ready(
            volume, chapters[0].chapter_number,
        )
        if gate_error:
            GenerationTaskService.mark_failed(task, gate_error, stop_reason='章级门禁未通过')
            return

        # 跳过已有正文的章节（C13）
        pending = [
            ch for ch in chapters
            if not (ch.content and ch.status in (
                ChapterList.STATUS_DRAFT, ChapterList.STATUS_PUBLISHED, ChapterList.STATUS_ARCHIVED,
            ))
        ]
        skipped = [ch.chapter_number for ch in chapters if ch not in pending]
        if skipped:
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_PREPARE,
                GenerationTaskEvent.STATUS_DONE,
                f'跳过已有正文的章节：{skipped}',
                detail={'skipped_chapters': skipped},
            )
        if not pending:
            GenerationTaskService.mark_completed(
                task,
                result={'volume_id': volume.pk, 'generated_chapters': []},
                message='该范围内章节均已有正文，无需生成',
            )
            return

        total = len(pending)
        GenerationTaskService.update_progress(
            task, done_chapters=0, total_chapters=total, current_chapter=0,
        )

        generated = []
        for index, chapter in enumerate(pending, start=1):
            if not GenerationTaskService.is_running(task):
                logger.info(f'章节正文任务 #{task.pk} 已被停止，退出循环')
                return

            # 每章开始前再过一次章级门禁（前章正文已落库）
            gate_error = ChapterGenerationService.check_previous_chapter_ready(
                volume, chapter.chapter_number,
            )
            if gate_error:
                GenerationTaskService.record_event(
                    task.pk, GenerationTaskEvent.STEP_CHAPTER,
                    GenerationTaskEvent.STATUS_FAILED, gate_error,
                    detail={'chapter_number': chapter.chapter_number},
                )
                GenerationTaskService.mark_failed(task, gate_error, stop_reason='章级门禁未通过')
                return

            GenerationTaskService.update_progress(
                task, current_chapter=chapter.chapter_number,
                current_chapter_title=chapter.title or '',
            )
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_CHAPTER,
                GenerationTaskEvent.STATUS_STARTED,
                f'正在生成第{chapter.chapter_number}章：{chapter.title or ""}'
                f'（{index}/{total}）',
                detail={'chapter_number': chapter.chapter_number, 'current': index, 'total': total},
            )

            try:
                word_count = ChapterContentTaskService.generate_chapter(
                    project, volume, chapter, user=user,
                    outline_version_id=outline_version_id,
                )
            except Exception as e:
                logger.error(f'章节正文任务 #{task.pk} 第{chapter.chapter_number}章生成失败: {e}')
                GenerationTaskService.record_event(
                    task.pk, GenerationTaskEvent.STEP_CHAPTER,
                    GenerationTaskEvent.STATUS_FAILED,
                    f'第{chapter.chapter_number}章生成失败：{e}',
                    detail={'chapter_number': chapter.chapter_number},
                )
                GenerationTaskService.mark_failed(
                    task, f'第{chapter.chapter_number}章生成失败：{e}', stop_reason='章节生成失败',
                )
                return

            generated.append(chapter.chapter_number)
            GenerationTaskService.update_progress(
                task, done_chapters=len(generated), current_chapter=chapter.chapter_number,
            )
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_CHAPTER,
                GenerationTaskEvent.STATUS_DONE,
                f'第{chapter.chapter_number}章完成，{word_count} 字',
                detail={'chapter_number': chapter.chapter_number, 'word_count': word_count},
            )

        GenerationTaskService.mark_completed(
            task,
            result={
                'volume_id': volume.pk,
                'generated_chapters': generated,
                'skipped_chapters': skipped,
            },
            message=f'章节正文生成完成，共 {len(generated)} 章',
        )

    @staticmethod
    def generate_chapter(project, volume, chapter, user=None, outline_version_id=None):
        """生成单章正文并落库（含质量闭环与角色状态抽取）

        Returns:
            int: 字数

        Raises:
            Exception: 生成失败 / 生成为空
        """
        chap_info = {
            'chapter_number': chapter.chapter_number,
            'title': chapter.title or '',
            'summary': chapter.summary or '',
        }
        # 基石上下文（缓存命中则跳过 LLM 查询，System Prompt 命中厂商缓存）
        worldview, characters, volume_outline = ChapterContextService.get_cornerstone_context(
            project, volume, outline_version_id=outline_version_id,
        )
        content_vars = ChapterPromptService.build_content_prompt_vars(
            project, volume, chap_info, outline_version_id=outline_version_id,
        )
        content_vars['worldview'] = worldview
        content_vars['characters'] = characters
        content_vars['volume_outline'] = volume_outline
        system_text, user_text = ChapterPromptService.render_content_prompts(content_vars)

        messages = [
            SystemMessage(content=system_text),
            HumanMessage(content=user_text),
        ]
        client = get_llm_client(
            user=user, scene="chapter_content_generate", project=project,
            response_format=ResponseFormat.TEXT,
            task_type="chapter_content_generate",
        )
        # 流式收集（repair / regen 子调用同样走流式，避免非流式分支丢内容）
        stripper = ThinkStripper()
        content_parts = []
        final_text = ''
        for item in client.stream(messages, response_format=ResponseFormat.TEXT):
            if item.type == 'chunk':
                visible = stripper.feed(item.data or '')
                if visible:
                    content_parts.append(visible)
            elif isinstance(item.data, str):
                final_text = item.data
        tail = stripper.flush()
        if tail:
            content_parts.append(tail)

        content = ''.join(content_parts).strip() or final_text.strip()
        if not content:
            raise ValueError('生成为空')

        # 质量闭环：审核 → 修复 → 全文复验
        content, _score_info = ChapterQualityService.auto_verify_fix_loop(
            volume, content, chap_info,
            max_loops=MAX_VERIFY_FIX_LOOPS,
            user=user, project=project,
            min_words=project.min_words_per_chapter,
            system_text=system_text,
        )

        word_count = ChapterGenerationService.save_generated_content(chapter, content)

        # 定稿后：角色状态提取（非致命）
        try:
            ChapterStateService.extract_and_update_character_states(
                project, content, user, chapter=chapter,
            )
        except Exception as e:
            logger.warning(f'角色状态提取失败（非致命）: {e}')

        return word_count
