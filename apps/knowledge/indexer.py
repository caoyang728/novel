"""
知识库索引器（PostgreSQL + pgvector 重写版，替代原 Milvus 实现）

- 对外接口与原 Milvus 版完全兼容（index_xxx / delete_xxx / rebuild_project）
- 使用 Django ORM + pg_catalog 的 pgvector：
    单条 upsert: create_or_update
    批量 upsert: bulk_create(..., update_conflicts=True, update_fields=['content','embedding','metadata','project_id','doc_type'])
    前缀删除: filter(id__startswith=prefix).delete()
- 长耗时的 embedding 不变（仍用 EmbedderFactory）
"""
import json
import re
from loguru import logger
from django.db import close_old_connections
from .client import ensure_backend_ready
from .models import KnowledgeVector
from .embedder import EmbedderFactory

# Chunk 配置
CHUNK_MAX_TOKENS = 512
CHUNK_OVERLAP_RATIO = 0.1  # 10% overlap
EMBEDDING_API_MAX_TOKENS = 3072


class KnowledgeIndexer:
    """知识库索引器（PG+pgvector 后端）"""

    def __init__(self):
        ensure_backend_ready()
        self.embedder = EmbedderFactory.create()

    # ================================================================
    # 大纲
    # ================================================================
    def index_outline(self, outline):
        """索引大纲 — 按段落分块，每块 ≤ 512 token"""
        # 仅「锁定且未删除」入向量库：与 services.sync_outline_index 的判定对齐，
        # 同时防止「任务排队期间被解锁 / 软删」导致的竞态写入
        if not outline.is_locked or outline.is_deleted:
            return self.delete_outline(outline)
        if not outline.content:
            return 0
        chunks = self._chunk_text(outline.content)
        if not chunks:
            return 0
        prefix = f"{outline.project_id}_outline_{outline.pk}"
        count = 0
        for i, chunk_text in enumerate(chunks):
            pk = f"{prefix}_{i}"
            if self._upsert_doc(
                pk=pk,
                project_id=outline.project_id,
                doc_type="outline",
                content=chunk_text,
                metadata={
                    "version_number": outline.version,
                    "outline_version_id": outline.pk,
                    # 绑定世界观版本号：便于按世界观维度排查与后续收窄，
                    # 主过滤条件仍是 outline_version_id（见 retriever）
                    "worldview_version": outline.worldview.version if outline.worldview_id else None,
                    "worldview_id": outline.worldview_id,
                    "chunk_index": i,
                    "total_chunks": len(chunks),
                },
            ):
                count += 1
        return count

    def delete_outline(self, outline):
        return self._delete_by_prefix(f"{outline.project_id}_outline_{outline.pk}")

    # ================================================================
    # 世界观（Markdown 全文分块索引）
    # ================================================================
    def index_worldview(self, worldview):
        """索引世界观 — 将 Markdown content 分块写入"""
        # 仅「锁定且未删除」入向量库：与 services.sync_worldview_index 的判定对齐，
        # 同时防止「任务排队期间被解锁 / 软删」导致的竞态写入
        if not worldview.is_locked or worldview.is_deleted:
            return self.delete_worldview(worldview)
        content = worldview.content or ''
        if not content.strip():
            return 0

        chunks = self._chunk_text(content) if self._token_count(content) > EMBEDDING_API_MAX_TOKENS else [content]
        entries, texts = [], []
        for ci, chunk_text in enumerate(chunks):
            pk = f"{worldview.project_id}_worldview_{worldview.pk}_{ci}"
            entries.append({
                "id": pk,
                "project_id": worldview.project_id,
                "doc_type": "worldview",
                "content": chunk_text[:65535],
                "metadata": {
                    "worldview_id": worldview.pk,
                    # 版本号：同一项目可能存在多个定稿版本，检索侧按此收窄（见 retriever）
                    "version": worldview.version,
                    "category": "content",
                    "chunk_index": ci,
                    "total_chunks": len(chunks),
                },
            })
            texts.append(chunk_text)

        embeddings = self._embed_batch_safe(texts)
        data = []
        for entry, emb in zip(entries, embeddings):
            if emb is None:
                continue
            entry["embedding"] = emb
            data.append(entry)
        return self._bulk_upsert(data)

    def delete_worldview(self, worldview):
        return self._delete_by_prefix(f"{worldview.project_id}_worldview_{worldview.pk}")

    # ================================================================
    # 角色
    # ================================================================
    def index_character(self, character):
        if character.is_deleted:
            return self.delete_character(character)
        content = self._format_character(character)
        if not content:
            return 0
        pk = f"{character.project_id}_character_{character.pk}"
        return self._upsert_doc(
            pk=pk,
            project_id=character.project_id,
            doc_type="character",
            content=content,
            metadata={
                "character_id": character.pk,
                "name": character.name,
                "role_type": character.role_type or "",
                "volume_version_id": character.volume_version_id,
            },
        )

    def delete_character(self, character):
        return self._delete_by_prefix(f"{character.project_id}_character_{character.pk}")

    def _format_character(self, char):
        """格式化角色为文本"""
        parts = [f"姓名: {char.name}"]
        if char.role_type:
            parts.append(f"角色类型: {char.role_type}")
        if char.gender and char.gender != "未知":
            parts.append(f"性别: {char.gender}")
        if char.age:
            parts.append(f"年龄: {char.age}")
        if char.identity:
            parts.append(f"身份: {char.identity}")
        if char.faction:
            parts.append(f"阵营: {char.faction}")
        if char.content:
            parts.append(f"内容:\n{char.content}")
        if char.relationships:
            rels = []
            for rel in char.relationships:
                if isinstance(rel, dict):
                    target = rel.get("targetName", "")
                    rel_type = rel.get("relationshipType", "")
                    if target and rel_type:
                        rels.append(f"{target}({rel_type})")
            if rels:
                parts.append(f"关系: {', '.join(rels)}")
        return "\n".join(parts)

    def index_characters_bulk(self, characters):
        """批量索引角色：一次 embed_batch + 一次 bulk_upsert（批量路径专用）"""
        entries, texts = [], []
        for c in characters:
            if c.is_deleted:
                self.delete_character(c)
                continue
            content = self._format_character(c)
            if not content:
                continue
            entries.append({
                "id": f"{c.project_id}_character_{c.pk}",
                "project_id": c.project_id,
                "doc_type": "character",
                "content": content[:65535],
                "metadata": {
                    "character_id": c.pk,
                    "name": c.name,
                    "role_type": c.role_type or "",
                    "volume_version_id": c.volume_version_id,
                },
            })
            texts.append(content)
        if not entries:
            return 0
        embeddings = self._embed_batch_safe(texts)
        data = []
        for entry, emb in zip(entries, embeddings):
            if emb is None:
                continue
            entry["embedding"] = emb
            data.append(entry)
        return self._bulk_upsert(data)

    # ================================================================
    # 章节（按段落 chunk 拆分）
    # ================================================================
    def index_chapter(self, chapter):
        """按段落拆分章节并索引"""
        # 软删章节不应有向量：与 services.sync_chapter_index 的判定对齐，
        # 同时防止「任务排队期间章节被软删」导致的竞态写入
        if chapter.is_deleted:
            return self.delete_chapter(chapter)
        # 先删除旧数据
        project_id = chapter.volume.project_id
        # 先删旧的段落
        self._delete_by_prefix(f"{project_id}_chapter_{chapter.pk}")

        # 索引文本只取正文：章节概述不入向量库（概述版向量必然被正文版覆盖，属 100% 浪费），
        # 与 services.sync_chapter_index 的「无正文即清索引」判定单一化
        text = (chapter.content or '').strip()
        if not text:
            return 0
        paragraphs = self._chunk_text(text)
        if not paragraphs:
            return 0
        entries = []
        for i, para in enumerate(paragraphs):
            pk = f"{project_id}_chapter_{chapter.pk}_{i}"
            entries.append({
                "id": pk,
                "project_id": project_id,
                "doc_type": "chapter",
                "content": para[:65535],
                "metadata": {
                    "chapter_id": chapter.pk,
                    "chapter_number": chapter.chapter_number,
                    "chapter_title": chapter.title or "",
                    "volume_id": chapter.volume_id,
                    "volume_number": chapter.volume.volume_number,
                    "paragraph_index": i,
                    "total_paragraphs": len(paragraphs),
                },
            })
        embeddings = self._embed_batch_safe(paragraphs)
        data = []
        for entry, emb in zip(entries, embeddings):
            if emb is None:
                continue
            entry["embedding"] = emb
            data.append(entry)
        n = self._bulk_upsert(data)
        logger.debug(f"章节 {chapter.pk} 索引完成: {n} 个段落")
        return n

    def delete_chapter(self, chapter):
        project_id = chapter.volume.project_id
        return self._delete_by_prefix(f"{project_id}_chapter_{chapter.pk}")

    # ================================================================
    # 时间线事件（整体索引，不分块）
    # ================================================================
    def _format_event_text(self, event):
        """构建时间线事件的索引文本：标题 + 时间 + 类型 + 地点 + 关联人物 + 描述

        单条索引与批量索引共用，保证两条路径的索引文本完全一致。
        """
        time_str = ""
        if event.start_year is not None:
            era = event.era_unit or ""
            time_str = f"{era}{event.start_year}年"
            if event.end_year and event.end_year != event.start_year:
                time_str += f" - {era}{event.end_year}年"

        chars = list(event.characters.all())
        char_names = "、".join(c.name for c in chars)

        parts = [f"事件：{event.title}"]
        if time_str:
            parts.append(f"时间：{time_str}")
        if event.event_type:
            type_labels = {"main": "主线", "side": "支线", "character": "人物", "world": "世界"}
            parts.append(f"类型：{type_labels.get(event.event_type, event.event_type)}")
        if event.location:
            parts.append(f"地点：{event.location}")
        if char_names:
            parts.append(f"相关人物：{char_names}")
        if event.description:
            parts.append(f"描述：{event.description}")
        return "\n".join(parts)

    def index_timeline_event(self, event):
        """将时间线事件索引为向量，用于章节生成时的语义检索"""
        project_id = event.project_id

        # 停用的事件不参与检索，顺带清理已有向量
        if not event.is_active:
            return self.delete_timeline_event(event)

        content = self._format_event_text(event)
        pk = f"{project_id}_timeline_{event.pk}"

        embedding = self._embed_batch_safe([content])
        if not embedding or embedding[0] is None:
            return 0

        return self._bulk_upsert([{
            "id": pk,
            "project_id": project_id,
            "doc_type": "timeline_event",
            "content": content[:65535],
            "metadata": {
                "event_id": event.pk,
                "event_title": event.title,
                "event_type": event.event_type or "",
                "start_year": event.start_year,
                "location": event.location or "",
                "volume_version_id": event.volume_version_id,
            },
            "embedding": embedding[0],
        }])

    def delete_timeline_event(self, event):
        return self._delete_by_prefix(f"{event.project_id}_timeline_{event.pk}")

    def index_timeline_events_bulk(self, events):
        """批量索引时间线事件：一次 embed_batch + 一次 bulk_upsert"""
        entries, texts = [], []
        for ev in events:
            if not ev.is_active:
                self.delete_timeline_event(ev)
                continue
            content = self._format_event_text(ev)
            if not content:
                continue
            entries.append({
                "id": f"{ev.project_id}_timeline_{ev.pk}",
                "project_id": ev.project_id,
                "doc_type": "timeline_event",
                "content": content[:65535],
                "metadata": {
                    "event_id": ev.pk,
                    "event_title": ev.title,
                    "event_type": ev.event_type or "",
                    "start_year": ev.start_year,
                    "location": ev.location or "",
                    "volume_version_id": ev.volume_version_id,
                },
            })
            texts.append(content)
        if not entries:
            return 0
        embeddings = self._embed_batch_safe(texts)
        data = []
        for entry, emb in zip(entries, embeddings):
            if emb is None:
                continue
            entry["embedding"] = emb
            data.append(entry)
        return self._bulk_upsert(data)

    # ================================================================
    # Chunk 策略（保持原 Milvus 版完全一致的 token/overlap 算法）
    # ================================================================
    def _chunk_text(self, text):
        if not text or not text.strip():
            return []

        # Step 1: 按空行拆分为段落
        raw_paragraphs = [p.strip() for p in text.split('\n\n') if p.strip()]
        if not raw_paragraphs:
            raw_paragraphs = [text.strip()]

        # Step 2: 进一步拆分超长段落
        segments = []
        for para in raw_paragraphs:
            if self._token_count(para) <= CHUNK_MAX_TOKENS:
                segments.append(para)
            else:
                segments.extend(self._split_long_paragraph(para))
        if not segments:
            return []
        return self._merge_segments(segments)

    @staticmethod
    def _token_count(text):
        """估算文本的 token 数量（中英文混合）"""
        if not text:
            return 0
        try:
            import tiktoken
            enc = tiktoken.encoding_for_model("gpt-4o")
            return len(enc.encode(text))
        except Exception:  # noqa: BLE001
            return max(1, len(text) // 2)

    @staticmethod
    def _split_long_paragraph(para):
        """拆分超长段落：先按换行，再按句子边界"""
        # 按换行拆分
        lines = [l.strip() for l in para.split('\n') if l.strip()]
        result = []
        for line in lines:
            if KnowledgeIndexer._token_count(line) <= CHUNK_MAX_TOKENS:
                result.append(line)
            else:
                # 按句子边界拆分（中文。！？英文.!?）
                sentences = re.split(r'(?<=[。！？.!?])\s*', line)
                sentences = [s.strip() for s in sentences if s.strip()]
                result.extend(sentences)
        return result

    @staticmethod
    def _merge_segments(segments):
        overlap_tokens = int(CHUNK_MAX_TOKENS * CHUNK_OVERLAP_RATIO)
        chunks, current_chunk, current_tokens = [], "", 0
        for seg in segments:
            seg_tokens = KnowledgeIndexer._token_count(seg)
            if current_tokens + seg_tokens <= CHUNK_MAX_TOKENS:
                # 可以追加到当前 chunk
                current_chunk = (current_chunk + "\n\n" + seg) if current_chunk else seg
                current_tokens = KnowledgeIndexer._token_count(current_chunk)
            else:
                # 当前 chunk 已满，保存并开始新 chunk
                if current_chunk:
                    chunks.append(current_chunk)

                # 新 chunk 从当前段落开始，加上 overlap
                if chunks and overlap_tokens > 0:
                    # 从上一个 chunk 末尾取 overlap 部分
                    prev_chunk = chunks[-1]
                    overlap_text = KnowledgeIndexer._extract_tail(prev_chunk, overlap_tokens)
                    current_chunk = overlap_text + "\n\n" + seg if overlap_text else seg
                else:
                    current_chunk = seg
                current_tokens = KnowledgeIndexer._token_count(current_chunk)
        if current_chunk:
            chunks.append(current_chunk)
        return chunks

    @staticmethod
    def _extract_tail(text, max_tokens):
        """从文本末尾截取不超过 max_tokens 的部分"""
        if not text:
            return ""
        try:
            import tiktoken
            enc = tiktoken.encoding_for_model("gpt-4o")
            tokens = enc.encode(text)
            if len(tokens) <= max_tokens:
                return text
            return enc.decode(tokens[-max_tokens:])
        except Exception:  # noqa: BLE001
            return text[-max_tokens * 2:]

    # ================================================================
    # Embedding 封装
    # ================================================================
    def _embed_safe(self, text):
        """安全获取 embedding, 失败返回 None。超长文本自动截断到 API 限制"""
        try:
            truncated = self._truncate_to_tokens(text, EMBEDDING_API_MAX_TOKENS)
            return self.embedder.embed(truncated)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"获取 embedding 失败: {e}")
            return None

    def _embed_batch_safe(self, texts):
        """安全批量获取 embedding, 失败返回与输入等长的 None 列表。超长文本自动截断"""
        try:
            truncated = [self._truncate_to_tokens(t, EMBEDDING_API_MAX_TOKENS) for t in texts]
            return self.embedder.embed_batch(truncated)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"批量获取 embedding 失败: {e}")
            return [None] * len(texts)

    @staticmethod
    def _truncate_to_tokens(text, max_tokens):
        """将文本截断到指定 token 数以内"""
        if not text:
            return text
        try:
            import tiktoken
            enc = tiktoken.encoding_for_model("gpt-4o")
            tokens = enc.encode(text)
            if len(tokens) <= max_tokens:
                return text
            return enc.decode(tokens[:max_tokens])
        except Exception:  # noqa: BLE001
            max_chars = max_tokens * 2
            return text[:max_chars] if len(text) > max_chars else text

    # ================================================================
    # 写库底层方法
    # ================================================================
    def _upsert_doc(self, pk, project_id, doc_type, content, metadata):
        """单条 upsert"""
        embedding = self._embed_safe(content)
        if embedding is None:
            return 0
        try:
            KnowledgeVector.objects.update_or_create(
                id=pk,
                defaults=dict(
                    project_id=project_id,
                    doc_type=doc_type,
                    content=content[:65535],
                    embedding=embedding,
                    metadata=metadata or {},
                ),
            )
            return 1
        except Exception as e:  # noqa: BLE001
            logger.error(f"KnowledgeVector upsert 失败 id={pk}: {e}")
            return 0

    def _bulk_upsert(self, data):
        """批量 upsert（Django 5.1+ bulk_create(update_conflicts=True) 原生支持）"""
        if not data:
            return 0
        try:
            rows = [KnowledgeVector(**d) for d in data]
            KnowledgeVector.objects.bulk_create(
                rows,
                batch_size=200,
                update_conflicts=True,
                unique_fields=['id'],
                update_fields=['project_id', 'doc_type', 'content', 'embedding', 'metadata', 'updated_at'],
            )
            return len(rows)
        except Exception as e:  # noqa: BLE001
            logger.error(f"KnowledgeVector 批量 upsert 失败: {e}")
            # 降级：逐条 update_or_create 保证成功
            ok = 0
            for d in data:
                try:
                    KnowledgeVector.objects.update_or_create(
                        id=d['id'],
                        defaults={k: v for k, v in d.items() if k != 'id'},
                    )
                    ok += 1
                except Exception as ee:  # noqa: BLE001
                    logger.error(f"降级 upsert 失败 id={d.get('id')}: {ee}")
            return ok

    def _delete_by_prefix(self, prefix):
        """按 id 前缀删（替代 Milvus 的 id like "xxx%"）"""
        if not prefix:
            return 0
        try:
            deleted, _ = KnowledgeVector.objects.filter(id__startswith=prefix).delete()
            return deleted
        except Exception as e:  # noqa: BLE001
            logger.warning(f"按前缀删除向量失败 (prefix={prefix}): {e}")
            return 0

    def delete_by_metadata(self, key, value):
        """对象已被硬删除、无法从实例取 project_id 时，按元数据业务 ID 清理向量

        硬删除（含级联删除）后对象已不在表中，按实例构造 id 前缀不可行，
        因此退化为按 metadata 中记录的业务 ID 删除。
        """
        try:
            deleted, _ = KnowledgeVector.objects.filter(**{f"metadata__{key}": value}).delete()
            return deleted
        except Exception as e:  # noqa: BLE001
            logger.warning(f"按元数据删除向量失败 ({key}={value}): {e}")
            return 0

    # ================================================================
    # 全量重建
    # ================================================================
    def rebuild_project(self, project_id):
        close_old_connections()
        logger.info(f"开始重建项目 {project_id} 的知识库索引")

        # 先清除该项目的所有旧向量记录（避免 PK 格式变更后残留孤儿数据）
        deleted, _ = KnowledgeVector.objects.filter(project_id=project_id).delete()
        logger.info(f"  已清除旧记录: {deleted} 条")

        from apps.outline.models import Outline
        from apps.worldview.models import WorldView
        from apps.characters.models import Character
        from apps.chapter.models import ChapterList
        from apps.timeline.models import TimelineEvent

        count = 0
        versions = Outline.objects.filter(
            project_id=project_id, is_locked=True, is_deleted=False
        ).select_related('worldview')
        for v in versions:
            count += self.index_outline(v) or 0
        logger.info(f"  大纲已索引: {versions.count()} 条")
        # 只索引已锁定世界观：与 services.sync_worldview_index 的策略保持一致，
        # 否则重建会写入未锁定版本的向量（显式触发路径永远不会写入）
        worldview = WorldView.objects.filter(
            project_id=project_id, is_locked=True, is_deleted=False
        ).order_by('-version').first()
        if worldview:
            count += self.index_worldview(worldview) or 0
            logger.info("  世界观已索引")
        else:
            logger.info("  世界观不存在, 跳过")
        # 注：卷大纲 / 随手记不参与向量检索，重建时同样不写入
        characters = Character.objects.filter(project_id=project_id, is_deleted=False)
        for c in characters:
            count += self.index_character(c) or 0
        logger.info(f"  角色已索引: {characters.count()} 条")
        # 排除软删章节：与 services.sync_chapter_index 的策略保持一致
        chapters = ChapterList.objects.filter(
            volume__project_id=project_id, is_deleted=False,
        )
        for ch in chapters:
            count += self.index_chapter(ch) or 0
        logger.info(f"  章节已索引: {chapters.count()} 条")
        events = TimelineEvent.objects.filter(project_id=project_id, is_active=True)
        for ev in events:
            count += self.index_timeline_event(ev) or 0
        logger.info(f"  时间线事件已索引: {events.count()} 条")
        logger.info(f"项目 {project_id} 知识库重建完成, 共 {count} 条记录")
        return count
