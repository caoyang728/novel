import json
import re
import threading
from django.db import transaction
from loguru import logger
from django.shortcuts import get_object_or_404
from rest_framework.response import Response
from rest_framework import status

from apps.project.base import BaseAPIView
from apps.project.models import ProjectList
from apps.characters.models import Character
from rest_framework.throttling import UserRateThrottle
from utils.helpers import resolve_outline_worldview
from apps.volume.models import Volume, VolumeVersion
from apps.volume.services import VolumeService


def _safe_int(value):
    """把 query / 请求体参数安全转为 int；非法值返回 None（避免脏入参抛异常）"""
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _batch_sync_characters_to_graph(project, created_list):
    """批量创建角色后异步同步图谱 + 知识库索引

    只做入参适配（`[{'id': pk}]` → pk 列表），实际同步统一走
    `sync_characters_bulk`，避免图谱与索引两条触发路径分叉。
    """
    try:
        pks = [item.get('id') for item in (created_list or []) if item.get('id')]
        if pks:
            sync_characters_bulk(pks)
    except Exception:
        pass

from apps.characters.serializers import (
    CharacterListSerializer,
    CharacterDetailSerializer,
    CharacterCreateSerializer,
    CharacterUpdateSerializer,
    CharacterPolishSerializer,
    sanitize_character_name,
)


class AIGenerationRateThrottle(UserRateThrottle):
    """AI 生成类接口专用限流，比普通接口更严格"""
    scope = 'ai_gen'
from django.db import close_old_connections
from agent.llm_client import ResponseFormat, get_llm_client
from agent.llm_sse import llm_sse_response
# 索引显式触发入口：角色内容 / 关系变更后由写入方主动触发重建
from apps.knowledge.services import (
    sync_character_index,
    sync_characters_bulk,
    sync_characters_delete_bulk,
)
from apps.characters.constants import (
    CONFLICT_UPDATE_FIELDS,
    RELATIONSHIP_REVERSE,
    VALID_RELATIONSHIP_TYPES,
    get_reverse_type,
    normalize_relationship_type,
)
from apps.characters.services import (
    build_existing_characters_block,
    build_existing_map,
    extract_characters_sharded,
    merge_shard_results,
    parse_shard_output,
    split_outline_shards,
)
from apps.characters.schemas import (
    CHARACTER_CHECK_SCHEMA,
    CHARACTER_EXTRACT_SCHEMA,
    CHARACTER_GENERATE_SCHEMA,
    CHARACTER_OPTIMIZE_SCHEMA,
    CHARACTER_POLISH_SCHEMA,
)
from apps.characters.prompts import (
    CHARACTER_CHECK_SYSTEM_PROMPT,
    CHARACTER_CHECK_USER_PROMPT,
    CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT,
    CHARACTER_FROM_OUTLINE_USER_PROMPT,
    CHARACTER_FROM_VOLUME_SYSTEM_PROMPT,
    CHARACTER_FROM_VOLUME_USER_PROMPT,
    CHARACTER_GENERATE_SYSTEM_PROMPT,
    CHARACTER_GENERATE_USER_PROMPT,
    CHARACTER_OPTIMIZE_SYSTEM_PROMPT,
    CHARACTER_OPTIMIZE_USER_PROMPT,
    CHARACTER_OUTPUT_SCHEMA,
    CHARACTER_POLISH_SYSTEM_PROMPT,
    CHARACTER_POLISH_USER_PROMPT,
    get_genre_guide,
    get_genre_name,
)


class BaseCharacterAPIView(BaseAPIView):
    """角色API基础类 - 继承 BaseAPIView，封装鉴权、项目查询和限流"""
    throttle_classes = [AIGenerationRateThrottle]  # 默认 10次/分钟/用户，子类可按需覆盖

    def get_project(self, request, pk):
        """获取项目，如果不存在则抛出404异常（URL 路径参数场景）"""
        return get_object_or_404(ProjectList, pk=pk, user=request.user)

    def _resolve_volume_version(self, project, params, fallback_latest=False):
        """解析下游数据归属的卷版本（下游数据统一挂卷版本，D3）

        入参优先级：
        1. `volume_version_id` → 按 id 取（限本项目未软删卷版本）
        2. `volume_id` → 按卷反查其所属卷版本
        3. `volume_version` → 按版本号取
        均解析不到时：`fallback_latest=True` 回退「项目最新未删除卷版本」（创建场景，
        存量/默认归最新卷版本）；否则返回 None（列表过滤场景，保持原有「全项目」行为，
        不默认只取最新版本）。项目尚无任何卷版本时同样返回 None，不报错。
        """
        if params:
            vv_id = _safe_int(params.get('volume_version_id'))
            if vv_id is not None:
                volume_version = VolumeVersion.objects.filter(
                    pk=vv_id, project=project, is_deleted=False
                ).first()
                if volume_version is not None:
                    return volume_version
            volume_id = _safe_int(params.get('volume_id'))
            if volume_id is not None:
                volume = Volume.objects.select_related('volume_version').filter(
                    pk=volume_id, project=project
                ).first()
                if volume is not None and volume.volume_version is not None:
                    return volume.volume_version
            version = _safe_int(params.get('volume_version'))
            if version is not None:
                volume_version = VolumeService.get_volume_version(project, version)
                if volume_version is not None:
                    return volume_version
        if fallback_latest:
            return VolumeService.get_latest_volume_version(project)
        return None

    def _volume_version_filter(self, volume_version):
        """把卷版本解析结果转为查询条件：None 表示只匹配未绑定（NULL）的存量数据"""
        if volume_version is None:
            return {'volume_version__isnull': True}
        return {'volume_version': volume_version}

    def _handle_validation_error(self, serializer):
        """统一处理序列化器校验错误，返回标准错误响应"""
        error_messages = [
            str(err)
            for errors in serializer.errors.values()
            for err in errors
        ]

        # 检测是否为重复名称错误（优先用 DRF error code，回退到文本匹配）
        name_errors = serializer.errors.get('name', [])
        is_duplicate = any(
            getattr(e, 'code', '') == 'DUPLICATE_NAME'
            for e in name_errors
        )
        if not is_duplicate:
            is_duplicate = any('已存在' in msg for msg in error_messages)

        return Response({
            'success': False,
            'error': '; '.join(error_messages) if error_messages else '参数校验失败',
            'error_type': 'duplicate' if is_duplicate else 'validation'
        }, status=status.HTTP_400_BAD_REQUEST)

    def _get_worldview_str(self, project, volume_version_id=None, outline_version_id=None):
        """获取项目世界观描述字符串

        `volume_version_id`：下游选定的卷版本（主口径）——取「该卷版本绑定大纲所绑定的世界观版本」。
        `outline_version_id`：过渡期兼容口径（前端仍传来源大纲 id）。
        均未传 / 解析不到时回退「最新锁定世界观」。
        """
        worldview = resolve_outline_worldview(
            project,
            volume_version_id=volume_version_id,
            outline_version_id=outline_version_id,
        )
        worldview_text = self.get_worldview_context(project, worldview)
        if worldview_text and '暂无' not in worldview_text:
            return worldview_text
        return '暂无世界观设定'

    # 文本字段最大长度限制（供子类校验方法使用）
    MAX_TEXT_FIELD_LENGTH = 2000

    def _validate_field_length(self, field_name, value, warnings=None):
        """校验文本字段长度，超长则截断"""
        if isinstance(value, str) and len(value) > self.MAX_TEXT_FIELD_LENGTH:
            msg = f"字段 '{field_name}' 值超长({len(value)}字符)，已截断至{self.MAX_TEXT_FIELD_LENGTH}字符"
            logger.warning(f"优化保存: {msg}")
            if warnings is not None:
                warnings.append(msg)
            return value[:self.MAX_TEXT_FIELD_LENGTH]
        if isinstance(value, list):
            # JSON 字段（relationships/experiences）序列化后检查总长度
            serialized = json.dumps(value, ensure_ascii=False)
            if len(serialized) > self.MAX_TEXT_FIELD_LENGTH:
                msg = f"字段 '{field_name}' JSON超长({len(serialized)}字符)，已清空"
                logger.warning(f"优化保存: {msg}")
                if warnings is not None:
                    warnings.append(msg)
                return []
        return value

    # 结构化字段→LLM 显示标签映射
    _CHARACTER_STRUCTURED_FIELDS = [
        ('定位', 'role_type'),
        ('性别', 'gender'),
        ('年龄', 'age'),
        ('身份', 'identity'),
        ('势力', 'faction'),
    ]

    def _format_character_data(self, characters):
        """将角色列表格式化为 LLM 输入字符串（结构化字段 + Markdown content）"""
        characters_data_parts = []
        for c in characters:
            parts = [f"角色：{c.name}"]
            for label, field_name in self._CHARACTER_STRUCTURED_FIELDS:
                val = getattr(c, field_name, None)
                if val:
                    parts.append(f"  {label}：{val}")
            # Markdown 内容直接输出
            if c.content:
                parts.append(f"  内容：\n{c.content}")
            # 关系字段需要特殊格式化
            if c.relationships:
                rels = c.relationships
                if isinstance(rels, list):
                    rel_strs = []
                    for r in rels:
                        if isinstance(r, dict):
                            r_type = normalize_relationship_type(r.get('relationshipType'))
                            r_target = r.get('targetName', '?')
                            r_desc = r.get('description', '')
                            rel_strs.append(f"{r_target}是我的{r_type}{' - ' + r_desc if r_desc else ''}")
                        else:
                            rel_strs.append(str(r))
                    parts.append(f"  关系（以本人为基准，描述对方相对于本人的角色）：{'; '.join(rel_strs)}")
                elif isinstance(rels, str):
                    parts.append(f"  关系（以本人为基准）：{rels}")
            characters_data_parts.append('\n'.join(parts))
        return '\n\n'.join(characters_data_parts)

    @transaction.atomic
    def _create_reverse_relationships(self, project, character, relationships):
        """创建反向关系（事务保护，批量保存）"""
        # 批量查询所有目标角色，避免 N+1
        target_names = [
            rel.get('targetName') for rel in relationships
            if isinstance(rel, dict) and rel.get('createReverse') and rel.get('targetName')
        ]
        if not target_names:
            return

        target_chars_map = {
            char.name: char
            for char in Character.objects.filter(
                project=project, name__in=target_names, is_deleted=False
            )
        }

        dirty_chars = []  # 收集修改过的角色，统一 bulk_update

        for rel in relationships:
            if not isinstance(rel, dict):
                continue
            if not rel.get('createReverse') or not rel.get('targetName'):
                continue

            target_name = rel.get('targetName')
            target_char = target_chars_map.get(target_name)
            if not target_char:
                continue

            rel_type = normalize_relationship_type(rel.get('relationshipType'))
            reverse_type = get_reverse_type(rel_type)

            target_rels = list(target_char.relationships or [])

            existing_rel = next(
                (r for r in target_rels if isinstance(r, dict)
                 and r.get('targetName') == character.name),
                None
            )

            if existing_rel:
                existing_type = existing_rel.get('relationshipType', '其他')
                if existing_type != reverse_type:
                    existing_rel['relationshipType'] = reverse_type
                    existing_rel['createReverse'] = False
                    target_char.relationships = target_rels
                    dirty_chars.append(target_char)
                continue

            target_rels.append({
                'targetName': character.name,
                'relationshipType': reverse_type,
                'description': rel.get('description', ''),
                'createReverse': False
            })
            target_char.relationships = target_rels
            dirty_chars.append(target_char)

        if dirty_chars:
            Character.objects.bulk_update(dirty_chars, ['relationships'])
            # relationships 参与索引文本，且 bulk_update 不触发 post_save → 显式重建
            sync_characters_bulk([c.pk for c in dirty_chars])

    def _sync_reverse_relationships(self, project, character, old_relationships, new_relationships):
        """精确对比新旧关系差异，同步更新反向关系（批量保存）"""
        old_map = {rel['targetName']: rel for rel in old_relationships
                   if isinstance(rel, dict) and rel.get('targetName')}
        new_map = {rel['targetName']: rel for rel in new_relationships
                   if isinstance(rel, dict) and rel.get('targetName')}

        old_targets = set(old_map.keys())
        new_targets = set(new_map.keys())
        all_target_names = old_targets | new_targets

        if not all_target_names:
            return

        target_chars_map = {
            char.name: char
            for char in Character.objects.filter(
                project=project, name__in=all_target_names, is_deleted=False
            )
        }

        dirty_chars = []

        # 1. 被删除的关系 → 清理反向
        for target_name in (old_targets - new_targets):
            target_char = target_chars_map.get(target_name)
            if target_char:
                target_rels = list(target_char.relationships or [])
                updated_rels = [
                    r for r in target_rels
                    if not (isinstance(r, dict) and r.get('targetName') == character.name)
                ]
                if len(updated_rels) != len(target_rels):
                    target_char.relationships = updated_rels
                    dirty_chars.append(target_char)

        # 2. 新增的关系 → 创建反向
        for target_name in (new_targets - old_targets):
            new_rel = new_map[target_name]
            new_type = new_rel.get('relationshipType', '其他')
            reverse_type = get_reverse_type(new_type)
            target_char = target_chars_map.get(target_name)
            if target_char:
                target_rels = list(target_char.relationships or [])
                existing = next(
                    (r for r in target_rels if isinstance(r, dict) and r.get('targetName') == character.name),
                    None
                )
                if existing:
                    existing['relationshipType'] = reverse_type
                    existing['createReverse'] = False
                else:
                    target_rels.append({
                        'targetName': character.name,
                        'relationshipType': reverse_type,
                        'description': new_rel.get('description', ''),
                        'createReverse': False
                    })
                target_char.relationships = target_rels
                dirty_chars.append(target_char)

        # 3. 类型变更的关系 → 更新反向类型
        for target_name in (old_targets & new_targets):
            old_type = old_map[target_name].get('relationshipType', '其他')
            new_type = new_map[target_name].get('relationshipType', '其他')
            if old_type != new_type:
                reverse_type = get_reverse_type(new_type)
                target_char = target_chars_map.get(target_name)
                if target_char:
                    target_rels = list(target_char.relationships or [])
                    for r in target_rels:
                        if isinstance(r, dict) and r.get('targetName') == character.name:
                            r['relationshipType'] = reverse_type
                            r['createReverse'] = False
                            break
                    target_char.relationships = target_rels
                    dirty_chars.append(target_char)

        if dirty_chars:
            Character.objects.bulk_update(dirty_chars, ['relationships'])
            # relationships 参与索引文本，且 bulk_update 不触发 post_save → 显式重建
            sync_characters_bulk([c.pk for c in dirty_chars])

    def _update_reverse_for_single_change(self, project, character, origin_rel, new_rel):
        """基于单条关系变更，精确更新目标角色的反向关系（批量保存）

        处理场景：
        1. origin 有 targetName, new 也有 targetName（同一目标，类型变了）→ 更新反向类型
        2. origin 有 targetName, new 无或 targetName 不同（关系被删除/替换）→ 清理旧反向
        3. origin 无, new 有 targetName（新增关系）→ 创建反向
        """
        origin_target = None
        origin_type = None
        new_target = None
        new_type = None

        # 解析 origin
        if isinstance(origin_rel, dict):
            origin_target = origin_rel.get('targetName')
            origin_type = origin_rel.get('relationshipType')
        elif isinstance(origin_rel, str):
            parsed = self._parse_relationship_string(origin_rel)
            if parsed:
                origin_target = parsed.get('targetName')
                origin_type = parsed.get('relationshipType')

        # 解析 new
        if isinstance(new_rel, dict):
            new_target = new_rel.get('targetName')
            new_type = new_rel.get('relationshipType')
        elif isinstance(new_rel, str):
            parsed = self._parse_relationship_string(new_rel)
            if parsed:
                new_target = parsed.get('targetName')
                new_type = parsed.get('relationshipType')

        dirty_chars = []

        # 场景1: 同一目标，类型变了 → 更新反向关系的类型
        if origin_target and new_target and origin_target == new_target:
            if origin_type != new_type and new_type:
                target_char = Character.objects.filter(
                    project=project, name=new_target, is_deleted=False
                ).first()
                if target_char:
                    reverse_type = get_reverse_type(new_type)
                    target_rels = list(target_char.relationships or [])
                    for r in target_rels:
                        if isinstance(r, dict) and r.get('targetName') == character.name:
                            r['relationshipType'] = reverse_type
                            r['createReverse'] = False
                            break
                    target_char.relationships = target_rels
                    dirty_chars.append(target_char)
            if dirty_chars:
                Character.objects.bulk_update(dirty_chars, ['relationships'])
                # relationships 参与索引文本，且 bulk_update 不触发 post_save → 显式重建
                sync_characters_bulk([c.pk for c in dirty_chars])
            return

        # 场景2: 目标变了或关系被删除 → 清理旧目标的反向关系
        if origin_target and origin_target != new_target:
            target_char = Character.objects.filter(
                project=project, name=origin_target, is_deleted=False
            ).first()
            if target_char:
                target_rels = list(target_char.relationships or [])
                updated_rels = [
                    r for r in target_rels
                    if not (isinstance(r, dict) and r.get('targetName') == character.name)
                ]
                if len(updated_rels) != len(target_rels):
                    target_char.relationships = updated_rels
                    dirty_chars.append(target_char)

        # 场景3: 新增关系 → 在目标角色创建反向关系
        if new_target and new_target != origin_target:
            target_char = Character.objects.filter(
                project=project, name=new_target, is_deleted=False
            ).first()
            if target_char:
                reverse_type = get_reverse_type(new_type or '其他')
                target_rels = list(target_char.relationships or [])

                existing = next(
                    (r for r in target_rels if isinstance(r, dict) and r.get('targetName') == character.name),
                    None
                )
                if existing:
                    existing['relationshipType'] = reverse_type
                    existing['createReverse'] = False
                else:
                    desc = new_rel.get('description', '') if isinstance(new_rel, dict) else ''
                    target_rels.append({
                        'targetName': character.name,
                        'relationshipType': reverse_type,
                        'description': desc,
                        'createReverse': False
                    })
                target_char.relationships = target_rels
                dirty_chars.append(target_char)

        if dirty_chars:
            Character.objects.bulk_update(dirty_chars, ['relationships'])
            # relationships 参与索引文本，且 bulk_update 不触发 post_save → 显式重建
            sync_characters_bulk([c.pk for c in dirty_chars])

    def _apply_relationship_change(self, character, origin, new_value):
        """增量更新 relationships 字段：只修改指定的那条关系记录

        支持的输入格式：
        1. origin/new 都是 dict（推荐）：精确匹配并替换单条关系
        2. origin/new 都是 list：直接替换整个关系数组
        3. origin/new 是字符串：解析后按 targetName 匹配替换
        """
        current_rels = list(character.relationships or [])

        # 格式1: dict → dict，精确替换单条关系
        if isinstance(new_value, dict):
            new_rel = new_value
            # 归一化关系类型
            new_rel['relationshipType'] = normalize_relationship_type(new_rel.get('relationshipType'))
            # 确保有 createReverse 标记
            new_rel.setdefault('createReverse', True)

            if isinstance(origin, dict) and origin.get('targetName'):
                # 按 targetName 找到旧关系，替换
                target_name = origin['targetName']
                found = False
                for i, r in enumerate(current_rels):
                    if isinstance(r, dict) and r.get('targetName') == target_name:
                        current_rels[i] = new_rel
                        found = True
                        break
                if not found:
                    current_rels.append(new_rel)
            else:
                # 没有 origin 或 origin 无 targetName，追加
                current_rels.append(new_rel)

            character.relationships = current_rels
            return

        # 格式2: list → list，直接替换整个关系数组（逐条归一化）
        if isinstance(new_value, list):
            for r in new_value:
                if isinstance(r, dict):
                    r['relationshipType'] = normalize_relationship_type(r.get('relationshipType'))
            character.relationships = new_value
            return

        # 格式3: 字符串，解析后按 targetName 匹配替换
        if isinstance(new_value, str):
            new_rel = self._parse_relationship_string(new_value)
            if not new_rel:
                logger.warning(f"优化保存: 无法解析关系字符串 '{new_value}'，跳过")
                return

            origin_rel = self._parse_relationship_string(origin) if isinstance(origin, str) else None

            if origin_rel:
                target_name = origin_rel.get('targetName')
                found = False
                for i, r in enumerate(current_rels):
                    if isinstance(r, dict) and r.get('targetName') == target_name:
                        current_rels[i] = new_rel
                        found = True
                        break
                if not found:
                    current_rels.append(new_rel)
            else:
                current_rels.append(new_rel)

            character.relationships = current_rels

    @staticmethod
    def _parse_relationship_string(rel_str):
        """将格式化后的关系字符串解析为关系对象
        支持格式：
        - "刘禅是我的父母"
        - "刘禅是我的父母 - 严厉但深爱"
        - "父母-刘禅-严厉但深爱"（旧格式兼容）
        """
        if not rel_str or not isinstance(rel_str, str):
            return None

        rel_str = rel_str.strip()

        # 格式1: "XXX是我的YYY" 或 "XXX是我的YYY - 描述"
        match = re.match(r'(.+?)是我的(.+?)(?:\s*-\s*(.+))?$', rel_str)
        if match:
            return {
                'targetName': match.group(1).strip(),
                'relationshipType': normalize_relationship_type(match.group(2).strip()),
                'description': match.group(3).strip() if match.group(3) else '',
                'createReverse': True
            }

        # 格式2: "类型-目标名-描述"（旧格式兼容）
        parts = rel_str.split('-', 2)
        if len(parts) >= 2:
            return {
                'targetName': parts[1].strip(),
                'relationshipType': normalize_relationship_type(parts[0].strip()),
                'description': parts[2].strip() if len(parts) > 2 else '',
                'createReverse': True
            }

        return None


class ApiCharacterListView(BaseCharacterAPIView):
    """人物列表API"""

    def get(self, request, pk):
        """获取角色列表（包含已删除角色）

        可选按卷版本过滤（`volume_version_id` / `volume_version` query 参数）；
        未传或解析不到时保持原有「全项目」行为。
        """
        project = self.get_project(request, pk)
        volume_version = self._resolve_volume_version(project, request.query_params)
        characters = project.characters.all()
        if volume_version is not None:
            characters = characters.filter(volume_version=volume_version)
        characters = characters.order_by('is_deleted', 'role_type', 'name')
        serializer = CharacterListSerializer(characters, many=True)
        return Response({'success': True, 'characters': serializer.data})

    def post(self, request, pk):
        """创建角色"""
        project = self.get_project(request, pk)

        # 归属卷版本：请求体 volume_version_id / volume_id 优先，否则回退最新卷版本
        volume_version = self._resolve_volume_version(project, request.data, fallback_latest=True)

        serializer = CharacterCreateSerializer(data=request.data, context={'project': project, 'volume_version': volume_version})
        
        if not serializer.is_valid():
            return self._handle_validation_error(serializer)

        with transaction.atomic():
            character = serializer.save(project=project, volume_version=volume_version)

            relationships = serializer.validated_data.get('relationships')
            if relationships and isinstance(relationships, list):
                self._create_reverse_relationships(project, character, relationships)

        # 角色内容落库 → 显式触发知识库索引 + 图谱同步
        sync_character_index(character)

        return Response({
            'success': True,
            'character': {
                'id': character.id,
                'name': character.name,
                'role_type': character.role_type,
                'gender': character.gender
            }
        }, status=status.HTTP_201_CREATED)


class ApiCharacterDetailView(BaseCharacterAPIView):
    """人物详情API"""

    def get(self, request, pk, character_id):
        """获取角色详情"""
        project = self.get_project(request, pk)
        character = get_object_or_404(Character, pk=character_id, project=project, is_deleted=False)
        serializer = CharacterDetailSerializer(character)
        return Response({'success': True, 'character': serializer.data})

    def put(self, request, pk, character_id):
        """更新角色"""
        project = self.get_project(request, pk)

        # 支持恢复已删除角色
        action = request.data.get('action')
        if action == 'restore':
            with transaction.atomic():
                character = get_object_or_404(
                    Character.objects.select_for_update(),
                    pk=character_id, project=project
                )
                # 再次确认同名角色不存在（在锁保护下检查）
                # 重名唯一性按「同卷版本内唯一」收窄（D2：软删角色仍占名字）
                if Character.objects.filter(
                    project=project, name=character.name, is_deleted=False,
                    volume_version_id=character.volume_version_id,
                ).exclude(pk=character.pk).exists():
                    return Response(
                        {'success': False, 'error': f'已存在同名角色"{character.name}"，无法恢复'},
                        status=400
                    )
                character.is_deleted = False
                character.save()
            # 恢复角色 → 重新建立索引与图谱节点
            sync_character_index(character)
            return Response({'success': True})

        character = get_object_or_404(Character, pk=character_id, project=project, is_deleted=False)

        serializer = CharacterUpdateSerializer(
            instance=character,
            data=request.data,
            context={'project': project}
        )
        
        if not serializer.is_valid():
            return self._handle_validation_error(serializer)

        # 保存旧关系用于清理
        old_relationships = list(character.relationships or []) if character.relationships else []

        with transaction.atomic():
            character = serializer.save()

            relationships = request.data.get('relationships', [])
            if relationships:
                # 精确对比新旧关系差异，更新反向关系
                new_relationships = character.relationships or []
                self._sync_reverse_relationships(project, character, old_relationships, new_relationships)

        # 角色字段（含 relationships）落库 → 显式触发知识库索引 + 图谱同步
        sync_character_index(character)

        return Response({'success': True})

    def delete(self, request, pk, character_id):
        """删除角色（软删除）"""
        project = self.get_project(request, pk)
        character = get_object_or_404(Character, pk=character_id, project=project, is_deleted=False)
        character.is_deleted = True
        character.save()
        return Response({'success': True})


class ApiCharacterGenerateView(BaseCharacterAPIView):
    """AI生成角色预览（单个或批量）"""

    def post(self, request, pk):
        requirement = request.data.get('requirement', '').strip()
        is_batch = request.data.get('is_batch', False)

        if not requirement:
            return Response({'success': False, 'error': '请输入角色描述'}, status=400)

        if len(requirement) > 2000:
            return Response({'success': False, 'error': '角色描述不能超过2000字'}, status=400)

        project = self.get_project(request, pk)

        existing_chars = project.characters.filter(is_deleted=False).order_by('name')
        existing_str = '\n'.join([f"- {c.name}({c.role_type})" for c in existing_chars[:10]]) or '暂无已有角色'

        worldview_str = self._get_worldview_str(
            project,
            volume_version_id=request.data.get('volume_version_id'),
            outline_version_id=request.data.get('outline_version_id'),
        )

        if is_batch:
            count_str = "合适数量的"
            extra_requirements = "请确保：\n1. 角色要契合用户描述的主题\n2. 角色之间有有趣的关系网络\n3. 能够推动故事发展"
        else:
            count_str = "1个"
            extra_requirements = "请生成一个符合用户描述的角色。"

        # 获取题材信息
        genre = project.genre or '通用'
        genre_name = get_genre_name(genre)
        genre_guide = get_genre_guide(genre)

        prompt_vars = {
            "count": count_str,
            "requirement": requirement,
            "worldview": worldview_str,
            "existing_characters": existing_str,
            "extra_requirements": extra_requirements,
            "genre_name": genre_name,
            "genre_guide": genre_guide,
        }

        try:
            client = get_llm_client(
                user=request.user, scene='character_design', project=project,
                response_format=ResponseFormat.JSON,
                json_schema=CHARACTER_GENERATE_SCHEMA,
                # 独立任务类型仅用于 token 记录标签（D17）
                task_type='character_generate',
            )
            # 取词 + 渲染直接引用本 app 的 prompts 常量
            system_text = CHARACTER_GENERATE_SYSTEM_PROMPT.format(**prompt_vars)
            user_text = CHARACTER_GENERATE_USER_PROMPT.format(**prompt_vars)
            result = client.invoke([
                ("system", system_text),
                ("human", user_text),
            ])
        except Exception as e:
            logger.error(f'[CHARACTER] 角色生成失败: {e}')
            return Response({'success': False, 'error': '角色生成失败，请重试'}, status=500)
        # 服务端按 schema 产出对象包裹 {"characters": [...]}；对前端契约保持
        # data 为 JSON 字符串（前端 extractJsonFromString 解析为数组/单对象），故解开 characters
        if isinstance(result.data, dict) and isinstance(result.data.get('characters'), list):
            char_list = result.data['characters']
        elif isinstance(result.data, list):
            char_list = result.data
        else:
            char_list = []
        return Response({'success': True, 'data': json.dumps(char_list, ensure_ascii=False)})


class ApiCharacterPolishView(BaseCharacterAPIView):
    """AI角色润色API - 同步返回"""

    def post(self, request, pk):
        project = self.get_project(request, pk)

        serializer = CharacterPolishSerializer(data=request.data)
        if not serializer.is_valid():
            return self._handle_validation_error(serializer)

        character_data = serializer.validated_data
        character_json = json.dumps(character_data, ensure_ascii=False)
        
        # 获取世界观和已有角色
        worldview_str = self._get_worldview_str(
            project,
            volume_version_id=request.data.get('volume_version_id'),
            outline_version_id=request.data.get('outline_version_id'),
        )
        characters = project.characters.filter(is_deleted=False).exclude(name=character_data.get('name', ''))
        existing_str = self._format_character_data(characters) if characters.exists() else "暂无其他角色"

        # 获取题材信息
        genre = project.genre or '通用'
        genre_name = get_genre_name(genre)
        genre_guide = get_genre_guide(genre)

        prompt_vars = {
            "character_data": character_json,
            "worldview": worldview_str,
            "existing_characters": existing_str,
            "genre_name": genre_name,
            "genre_guide": genre_guide,
        }

        try:
            client = get_llm_client(
                user=request.user, scene='character_polish', project=project,
                response_format=ResponseFormat.JSON,
                json_schema=CHARACTER_POLISH_SCHEMA,
                task_type='character_polish',
            )
            # 取词 + 渲染直接引用本 app 的 prompts 常量
            system_text = CHARACTER_POLISH_SYSTEM_PROMPT.format(**prompt_vars)
            user_text = CHARACTER_POLISH_USER_PROMPT.format(**prompt_vars)
            result = client.invoke([
                ("system", system_text),
                ("human", user_text),
            ])
        except Exception as e:
            logger.error(f'[CHARACTER] 角色润色失败: {e}')
            return Response({'success': False, 'error': '角色润色失败，请重试'}, status=500)
        return Response({'success': True, 'data': json.dumps(result.data, ensure_ascii=False)})

    # [弃用] 后续版本将删除：角色润色 task_id 缓存回退链路已死（P39 / D19）
    # 无任何写入端（润色 POST 走同步 invoke，不写 polish_result:{task_id}），前端也不调用；
    # 重命名为 remove_ 前缀使其不再被 DRF 路由为 GET 处理器。
    def remove_get(self, request, pk):
        from django.core.cache import cache

        project = self.get_project(request, pk)

        task_id = request.query_params.get('task_id')
        if not task_id:
            return Response({
                'success': False,
                'error': '缺少 task_id 参数',
            }, status=status.HTTP_400_BAD_REQUEST)

        cache_key = f"polish_result:{task_id}"
        cached_data = cache.get(cache_key)

        if not cached_data:
            return Response({
                'success': False,
                'error': '结果不存在或已过期',
            }, status=status.HTTP_404_NOT_FOUND)

        if cached_data.get('status') == 'error':
            return Response({
                'success': False,
                'error': cached_data.get('error', '任务执行失败'),
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        if cached_data.get('status') == 'completed':
            return Response({
                'success': True,
                'data': cached_data.get('parsed_data'),
                'full_content': cached_data.get('full_content'),
            })

        return Response({
            'success': False,
            'error': '未知状态',
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class ApiCharacterCheckView(BaseCharacterAPIView):
    """AI角色检测API - 检查所有角色的设定问题"""
    # 检测与生成/优化分开限流，避免互相挤占配额
    throttle_classes = []  # 检测操作不限流（只读分析），如需限流可配置独立 scope

    def post(self, request, pk):
        project = self.get_project(request, pk)

        # 与列表接口（GET）保持同一口径：按卷版本收窄待检测角色集。
        # 前端角色页按 `volume_version_id` 过滤展示，检测若不收窄会校验到其它版本的角色，
        # 既与用户所见不符，也会让输出条数随项目存量角色线性膨胀（实测 21 个角色产出 830 条）。
        volume_version = self._resolve_volume_version(project, request.data)
        characters = project.characters.filter(is_deleted=False)
        if volume_version is not None:
            characters = characters.filter(volume_version=volume_version)
        characters = characters.order_by('role_type', 'name')

        if not characters.exists():
            return Response({'success': False, 'error': '暂无角色可检测'}, status=400)

        # 构建角色数据字符串
        characters_data = self._format_character_data(characters)

        # 获取世界观
        worldview_str = self._get_worldview_str(
            project,
            volume_version_id=request.data.get('volume_version_id'),
            outline_version_id=request.data.get('outline_version_id'),
        )

        prompt_vars = {"worldview": worldview_str, "characters_data": characters_data}

        try:
            client = get_llm_client(
                user=request.user, scene='character_check', project=project,
                response_format=ResponseFormat.JSON,
                json_schema=CHARACTER_CHECK_SCHEMA,
                task_type='character_check',
            )
            # 取词 + 渲染直接引用本 app 的 prompts 常量
            system_text = CHARACTER_CHECK_SYSTEM_PROMPT.format(**prompt_vars)
            user_text = CHARACTER_CHECK_USER_PROMPT.format(**prompt_vars)
            result = client.invoke([
                ("system", system_text),
                ("human", user_text),
            ])
        except Exception as e:
            logger.error(f'[CHARACTER] 角色检测失败: {e}')
            return Response({'success': False, 'error': '角色检测失败，请重试'}, status=500)
        return Response({'success': True, 'data': json.dumps(result.data, ensure_ascii=False)})


class ApiCharacterOptimizeView(BaseCharacterAPIView):
    """AI角色优化API - 根据检测结果和用户指示优化角色"""

    @staticmethod
    def _post_process_optimize(full_content):
        """优化接口后处理：从 LLM 输出提取 JSON 数组并二次编码
        解析失败时返回空数组结构，避免前端收到无法解析的数据"""
        array_match = re.search(r'\[[\s\S]*\]', full_content)
        if array_match:
            try:
                parsed = json.loads(array_match.group(0))
                if isinstance(parsed, list):
                    return json.dumps(parsed, ensure_ascii=False)
            except json.JSONDecodeError:
                pass
        # 解析失败返回空数组，前端会提示用户重试
        logger.warning(f"优化后处理: 无法从 LLM 输出解析 JSON 数组，返回空结果")
        return json.dumps([], ensure_ascii=False)

    def post(self, request, pk):
        project = self.get_project(request, pk)

        issues = request.data.get('issues', [])
        if not issues:
            return Response({'success': False, 'error': '请提供需要优化的问题列表'}, status=400)

        # 构建角色数据
        char_names = set()
        for issue in issues:
            for name in issue.get('characters', []):
                char_names.add(name)

        # 与检测 / 列表接口保持同一口径：按卷版本收窄待优化角色集。
        # 不收窄会把其它版本的同名角色一并喂给 LLM（同名角色在不同卷版本各存一份），
        # 既让 prompt 里出现重复条目，也会让返回的 operations 无法确定指向哪一份数据。
        volume_version = self._resolve_volume_version(project, request.data)
        characters = project.characters.filter(is_deleted=False, name__in=char_names)
        if volume_version is not None:
            characters = characters.filter(volume_version=volume_version)
        characters = characters.order_by('role_type', 'name')
        if not characters.exists():
            return Response({'success': False, 'error': '未找到相关角色'}, status=400)

        characters_data = self._format_character_data(characters)

        # 构建问题+指示
        issues_parts = []
        for i, issue in enumerate(issues):
            part = f"问题{i + 1}：\n"
            part += f"  类型：{issue.get('type', '')}\n"
            part += f"  涉及角色：{', '.join(issue.get('characters', []))}\n"
            part += f"  问题描述：{issue.get('description', '')}\n"
            part += f"  用户指示：{issue.get('instruction', '请自动优化')}"
            issues_parts.append(part)

        issues_with_instructions = '\n\n'.join(issues_parts)
        worldview_str = self._get_worldview_str(
            project,
            volume_version_id=request.data.get('volume_version_id'),
            outline_version_id=request.data.get('outline_version_id'),
        )

        prompt_vars = {
            "worldview": worldview_str,
            "characters_data": characters_data,
            "issues_with_instructions": issues_with_instructions,
        }

        try:
            client = get_llm_client(
                user=request.user, scene='character_polish', project=project,
                response_format=ResponseFormat.JSON,
                json_schema=CHARACTER_OPTIMIZE_SCHEMA,
                task_type='character_optimize',
            )
            # 取词 + 渲染直接引用本 app 的 prompts 常量
            system_text = CHARACTER_OPTIMIZE_SYSTEM_PROMPT.format(**prompt_vars)
            user_text = CHARACTER_OPTIMIZE_USER_PROMPT.format(**prompt_vars)
            result = client.invoke([
                ("system", system_text),
                ("human", user_text),
            ])
        except Exception as e:
            logger.error(f'[CHARACTER] 角色优化失败: {e}')
            return Response({'success': False, 'error': '角色优化失败，请重试'}, status=500)

        # 期望顶层为含 operations 数组的对象（json_object 降级档不允许裸数组）。
        # 命中则解开 operations 返回数组给前端；否则回退到旧后处理
        # （从原始文本提取 JSON 数组，失败返回空数组）
        if isinstance(result.data, dict) and isinstance(result.data.get('operations'), list):
            payload = json.dumps(result.data['operations'], ensure_ascii=False)
        else:
            payload = self._post_process_optimize(result.raw_content or '')
        return Response({'success': True, 'data': payload})


class ApiCharacterRelationshipTypesView(BaseCharacterAPIView):
    """关系类型配置 API — 前端动态获取，避免前后端重复维护映射表"""
    throttle_classes = []  # 配置类接口，无需限流

    def get(self, request, pk):
        from apps.characters.constants import VALID_RELATIONSHIP_TYPES, RELATIONSHIP_REVERSE, RELATIONSHIP_EN_TO_CN
        return Response({
            'types': sorted(VALID_RELATIONSHIP_TYPES),
            'reverse_map': RELATIONSHIP_REVERSE,
            'en_to_cn': RELATIONSHIP_EN_TO_CN,
        })


class ApiCharacterOptimizeSaveView(BaseCharacterAPIView):
    """AI角色优化保存API - 批量保存用户选择的优化结果"""

    # 中文字段名 → 模型字段名映射（叙事性字段统一映射到 content）
    FIELD_NAME_MAP = {
        '姓名': 'name', '名称': 'name',
        '性别': 'gender',
        '定位': 'role_type', '角色类型': 'role_type',
        '年龄': 'age',
        '身份': 'identity', '身份/称号': 'identity',
        '势力': 'faction', '势力/阵营': 'faction',
        # AI 优化提示词用英文 param 名回传，'tags' 对应模型字段 tagline
        '标签': 'tagline', '签名': 'tagline', 'tags': 'tagline',
        '关系': 'relationships', '人际关系': 'relationships',
        # 叙事性字段 → content（Markdown）
        '性格': 'content', '性格特点': 'content',
        '外貌': 'content', '外貌特征': 'content',
        '背景': 'content', '背景故事': 'content',
        '动机': 'content', '核心动机': 'content',
        '优点': 'content', '优点/特长': 'content',
        '缺点': 'content', '弱点/代价': 'content',
        '执念': 'content', '执念/软肋': 'content',
        '能力': 'content',
        '禁忌': 'content',
        '秘密': 'content',
        '黑历史': 'content', '过往黑历史': 'content',
        '成长': 'content', '成长轨迹': 'content',
        '经历': 'content',
    }

    # 允许 setattr 设置的字段白名单（防止设置 is_deleted、project、name 等敏感字段）
    # name 不允许通过优化修改，因为后续用 name 做查找
    ALLOWED_FIELDS = set(FIELD_NAME_MAP.values()) - {'name'}

    def post(self, request, pk):
        project = self.get_project(request, pk)
        items = request.data.get('optimizations', [])
        if not items:
            return Response({'success': False, 'error': '请提供优化项'}, status=400)

        # 卷版本收窄（可选）：显式传入 volume_version_id / volume_id 时按
        # 「同卷版本内唯一」定位角色；未传则保持项目全量（避免改变历史行为）
        volume_version = self._resolve_volume_version(project, request.data)
        version_filter = {'volume_version': volume_version} if volume_version is not None else {}

        saved_count = 0
        errors = []
        changed_pks = []   # 新增 / 修改的角色 → 事务后批量重建索引
        deleted_pks = []   # 软删的角色 → 事务后批量清理索引

        with transaction.atomic():
            for item in items:
                raw_name = item.get('name', '').strip()
                op_type = item.get('type', 'modify')
                params = item.get('params', [])

                if not raw_name:
                    errors.append(f"缺少角色名称，已跳过")
                    continue

                # 统一使用安全过滤后的名称进行查找
                safe_name = sanitize_character_name(raw_name)
                lookup_name = safe_name if safe_name else raw_name

                if op_type == 'delete':
                    # 先取 pk 再 update：QuerySet.update 不触发 post_save，需显式清理
                    targets = Character.objects.filter(project=project, name=lookup_name, is_deleted=False, **version_filter)
                    if not targets.exists():
                        # 回退到原始名称尝试
                        targets = Character.objects.filter(project=project, name=raw_name, is_deleted=False, **version_filter)
                    pks = list(targets.values_list('pk', flat=True))
                    count = targets.update(is_deleted=True) if pks else 0
                    if count:
                        deleted_pks.extend(pks)
                        saved_count += 1
                    continue

                if op_type == 'add':
                    # 安全过滤名称
                    if not safe_name:
                        errors.append(f"角色名称不合法，已跳过")
                        continue
                    # 校验名称唯一性（同卷版本内唯一）
                    if Character.objects.filter(project=project, name=safe_name, is_deleted=False, **version_filter).exists():
                        errors.append(f"角色 '{safe_name}' 已存在，已跳过")
                        continue

                    character = Character(project=project, name=safe_name, volume_version=volume_version)
                    for p in params:
                        field = self.FIELD_NAME_MAP.get(p.get('param', ''), p.get('param', ''))
                        if field not in self.ALLOWED_FIELDS:
                            logger.warning(f"优化保存: 字段 '{field}' 不在白名单中，已跳过")
                            continue
                        val = self._sanitize_field_value(character, field, p.get('new'))
                        if val is not None:
                            val = self._validate_field_length(field, val, errors)
                            try:
                                setattr(character, field, val)
                            except Exception:
                                pass
                    character.save()
                    changed_pks.append(character.pk)
                    saved_count += 1
                    continue

                # modify：优先用安全名称查找，回退到原始名称
                character = Character.objects.filter(project=project, name=lookup_name, is_deleted=False, **version_filter).first()
                if not character and lookup_name != raw_name:
                    character = Character.objects.filter(project=project, name=raw_name, is_deleted=False, **version_filter).first()
                if not character:
                    logger.warning(f"优化保存: 未找到角色 '{raw_name}'")
                    continue

                # 先保存旧关系，用于后续清理反向关系
                old_relationships = list(character.relationships or []) if character.relationships else []

                # 收集所有关系变更（origin, new 对），用于精确更新反向关系
                relationship_changes = []

                has_relationships = False
                for p in params:
                    field = self.FIELD_NAME_MAP.get(p.get('param', ''), p.get('param', ''))
                    if field not in self.ALLOWED_FIELDS:
                        logger.warning(f"优化保存: 字段 '{field}' 不在白名单中，已跳过")
                        continue
                    if field == 'relationships':
                        has_relationships = True
                        # relationships 字段走增量更新，不走 setattr
                        self._apply_relationship_change(character, p.get('origin'), p.get('new'))
                        relationship_changes.append((p.get('origin'), p.get('new')))
                        continue
                    val = self._sanitize_field_value(character, field, p.get('new'))
                    if val is not None:
                        val = self._validate_field_length(field, val, errors)
                        try:
                            setattr(character, field, val)
                        except Exception as e:
                            logger.warning(f"优化保存: 设置 {name}.{field}={val!r} 失败: {e}")

                character.save()
                changed_pks.append(character.pk)
                saved_count += 1

                if has_relationships:
                    # 基于单条关系变更，精确更新反向关系
                    for origin_rel, new_rel in relationship_changes:
                        self._update_reverse_for_single_change(project, character, origin_rel, new_rel)

        # 事务提交后批量触发索引：变更角色重建，软删角色清理
        if changed_pks:
            sync_characters_bulk(changed_pks)
        if deleted_pks:
            sync_characters_delete_bulk(deleted_pks)

        result = {'success': True, 'saved_count': saved_count}
        if errors:
            result['warnings'] = errors
        return Response(result)

    @staticmethod
    def _sanitize_field_value(instance, field_name, value):
        """对字段值做类型安全转换，返回处理后的值；返回 None 表示跳过该字段"""
        # age 必须是数字或 None
        if field_name == 'age':
            if value is None or value == '':
                return None
            try:
                # 尝试从字符串中提取数字
                if isinstance(value, str):
                    nums = re.findall(r'\d+', value)
                    if nums:
                        return int(nums[0])
                    return None
                return int(value)
            except (ValueError, TypeError):
                logger.warning(f"年龄值 '{value}' 无法解析为数字，已忽略")
                return None
        return value


class ApiCharacterGenerateFromOutlineView(BaseCharacterAPIView):
    """从大纲生成角色候选 — SSE 流式接口，实时返回 LLM 分析内容

    大纲按 `## 模块标题` 切成若干分片**并行**抽取（见 `apps/characters/services.py`），
    同一时刻只向前端转发一个分片的流，全部完成后合并产出：
    - `candidates`：新角色（可创建）
    - `conflicts`：与大纲冲突、需要字段修正的**已有角色**（已有角色默认不返回）
    """

    throttle_classes = [AIGenerationRateThrottle]

    def post(self, request, pk):
        project = self.get_project(request, pk)

        outline_id = request.data.get('outline_id')
        if outline_id:
            from apps.outline.models import Outline
            outline = get_object_or_404(Outline, pk=outline_id, project=project, is_deleted=False)
        else:
            # 使用最新锁定大纲
            from apps.outline.models import Outline
            outline = Outline.objects.filter(
                project=project, is_locked=True, is_deleted=False, version__gte=1
            ).order_by('-version').first()
            if not outline:
                return Response({'success': False, 'error': '项目还没有锁定的大纲，请先完成大纲锁定'}, status=400)

        if not outline.content or not outline.content.strip():
            return Response({'success': False, 'error': '大纲内容为空，无法提取角色'}, status=400)

        # 获取世界观（跟随来源大纲绑定版本，P3）；此接口入参仍是「来源大纲」，
        # 故走兼容口径 `outline_version_id`（§7.4 过渡期）
        worldview_str = self._get_worldview_str(project, outline_version_id=outline.pk)

        # 已有角色：system 里的明细块各分片完全一致，可命中厂商前缀缓存
        existing_chars = list(project.characters.filter(is_deleted=False).order_by('name'))
        existing_names = [c.name for c in existing_chars]
        existing_map = build_existing_map(existing_chars)
        existing_str = build_existing_characters_block(existing_chars)

        # 分片并行：墙钟从「各分片耗时之和」降到「最大分片耗时」，避免撞 600s 超时
        shards = split_outline_shards(outline.content)
        if not shards:
            return Response({'success': False, 'error': '大纲内容为空，无法提取角色'}, status=400)

        system_text = CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT.format(
            worldview=worldview_str,
            existing_characters=existing_str,
            character_output_schema=CHARACTER_OUTPUT_SCHEMA,
        )
        messages_per_shard = [
            [
                ("system", system_text),
                ("human", CHARACTER_FROM_OUTLINE_USER_PROMPT.format(
                    outline_content=shard['content'])),
            ]
            for shard in shards
        ]

        # client 在请求线程内构造（`get_llm_client` 会读 ORM 配置），每个分片一个实例，
        # 避免在 worker 线程里解析用户配置，也避免多线程共享同一个 client
        clients = [
            get_llm_client(
                user=request.user, scene='character_design', project=project,
                response_format=ResponseFormat.JSON,
                # schema 就近定义在本 app（见 apps/characters/schemas.py），调用时显式传入；
                # 能力不足的 provider 由客户端自动降级为 json_object
                json_schema=CHARACTER_EXTRACT_SCHEMA,
                # 抽取是「照大纲抄写 + 字段归类」，不涉及情节推理，低思考档已足够
                thinking='low',
                task_type='character_from_outline',
            )
            for _ in shards
        ]

        # 主循环阻塞在分片队列上，需与 `sse_response` 共享中断事件，超时才能在静默期跳出
        stop_event = threading.Event()

        def _stream():
            """把 service 的 `(事件类型, 载荷)` 元组转成 SSE 帧"""
            for event_type, payload in extract_characters_sharded(
                shards=shards,
                messages_per_shard=messages_per_shard,
                clients=clients,
                existing_names=existing_names,
                existing_map=existing_map,
                project_id=project.pk,
                stop_event=stop_event,
            ):
                yield self.sse_event(event_type, payload)

        return self.sse_response(
            _stream,
            timeout=600,
            timeout_msg='生成超时（{timeout}秒），已生成的内容未保存，请稍后重试',
            stop_event=stop_event,
        )


class ApiCharacterGenerateFromVolumeView(BaseCharacterAPIView):
    """从卷生成角色候选 — SSE 流式接口，实时返回 LLM 分析内容"""

    throttle_classes = [AIGenerationRateThrottle]

    def post(self, request, pk):
        project = self.get_project(request, pk)

        volume_id = request.data.get('volume_id')
        if not volume_id:
            return Response({'success': False, 'error': '请提供卷 ID'}, status=400)

        from apps.volume.models import Volume
        volume = get_object_or_404(Volume, pk=volume_id, project=project)

        # 拼接卷内容：标题 + 摘要 + 大纲
        volume_content_parts = [f'卷标题：{volume.title}']
        if volume.summary:
            volume_content_parts.append(f'卷摘要：{volume.summary}')
        volume_outline_text = VolumeService.outline_text(volume)
        if volume_outline_text:
            volume_content_parts.append(f'卷大纲：{volume_outline_text}')
        volume_content = '\n'.join(volume_content_parts)

        if not volume_content.strip():
            return Response({'success': False, 'error': '卷内容为空，无法提取角色'}, status=400)

        # 获取世界观（跟随卷版本绑定大纲的绑定版本，P3）；卷版本是下游统一锚点，
        # 故走主口径 `volume_version_id`（§7.4）
        worldview_str = self._get_worldview_str(project, volume_version_id=volume.volume_version_id)

        # 获取已有角色列表（按卷版本收窄：角色是「故事世界的投影」而非跨版本素材）
        existing_chars = list(project.characters.filter(is_deleted=False, volume_version=volume.volume_version).order_by('name'))
        existing_names = [c.name for c in existing_chars]
        existing_map = build_existing_map(existing_chars)
        existing_str = build_existing_characters_block(existing_chars)

        # 构建消息列表（system 含世界观/已有角色占位，user 含卷内容）
        prompt_vars = {
            "worldview": worldview_str,
            "existing_characters": existing_str,
            "character_output_schema": CHARACTER_OUTPUT_SCHEMA,
            "volume_content": volume_content,
        }
        # 取词 + 渲染直接引用本 app 的 prompts 常量
        system_text = CHARACTER_FROM_VOLUME_SYSTEM_PROMPT.format(**prompt_vars)
        user_text = CHARACTER_FROM_VOLUME_USER_PROMPT.format(**prompt_vars)
        messages = [
            ("system", system_text),
            ("human", user_text),
        ]

        def _to_complete(item):
            """流式输出结束后解析抽取结果，返回与「从大纲抽取」同形的扁平 complete 载荷"""
            close_old_connections()
            candidates, conflicts = parse_shard_output(item.raw_content or '', existing_names)
            # 单次调用视为一个分片：复用合并/冲突比对口径，保证与大纲链路输出同形
            candidates, conflicts = merge_shard_results(
                {0: {'candidates': candidates, 'conflicts': conflicts}},
                existing_names, existing_map)
            return {
                'candidates': candidates,
                'conflicts': conflicts,
                'existing_characters': existing_names,
                'new_count': len(candidates),
                'conflict_count': len(conflicts),
            }

        client = get_llm_client(
            user=request.user, scene='character_design', project=project,
            response_format=ResponseFormat.JSON,
            # schema 就近定义在本 app（见 apps/characters/schemas.py），调用时显式传入
            json_schema=CHARACTER_EXTRACT_SCHEMA,
            # 抽取是「照卷大纲抄写 + 字段归类」，低思考档已足够
            thinking='low',
            task_type='character_from_volume',
        )
        return llm_sse_response(
            client,
            messages=messages,
            timeout=600,
            error_msg='从卷提取角色失败，请重试',
            post_process=_to_complete,
        )


class ApiCharacterBatchCreateView(BaseCharacterAPIView):
    """批量确认创建角色 + 批量修正已有角色冲突字段 — 接收用户勾选后的结果

    - `characters`：要创建的**新**角色（行为不变）
    - `updates`：要修正的**已有**角色，`[{name, changes}]`；`changes` 服务端会再按
      `CONFLICT_UPDATE_FIELDS` 过一遍白名单（`content` / `relationships` 永不自动覆盖）
    """

    throttle_classes = []

    # 字段白名单，只允许设置这些字段
    CREATE_FIELDS = {
        'name', 'role_type', 'gender', 'age', 'identity', 'faction',
        'tagline', 'relationships', 'content', 'source',
    }

    def post(self, request, pk):
        project = self.get_project(request, pk)

        characters_data = request.data.get('characters', []) or []
        updates_data = request.data.get('updates', []) or []
        if not characters_data and not updates_data:
            return Response({'success': False, 'error': '请提供要创建的角色列表'}, status=400)

        if len(characters_data) > 50:
            return Response({'success': False, 'error': '单次最多创建 50 个角色'}, status=400)
        if len(updates_data) > 50:
            return Response({'success': False, 'error': '单次最多修正 50 个角色'}, status=400)

        created = []
        updated = []
        errors = []

        # 归属卷版本：请求体 volume_version_id / volume_id 优先，否则回退最新卷版本；
        # 同名唯一性按「同卷版本内唯一」收窄，故后续查询都要带上该条件
        volume_version = self._resolve_volume_version(project, request.data, fallback_latest=True)
        version_filter = self._volume_version_filter(volume_version)

        # 预查已有角色名（含已删除的，用于恢复）——限本卷版本范围
        existing_active = set(
            Character.objects.filter(project=project, is_deleted=False, **version_filter).values_list('name', flat=True)
        )
        existing_deleted = set(
            Character.objects.filter(project=project, is_deleted=True, **version_filter).values_list('name', flat=True)
        )

        with transaction.atomic():
            for i, char_data in enumerate(characters_data):
                name = (char_data.get('name') or '').strip()
                if not name:
                    errors.append(f"第{i + 1}个角色缺少姓名，已跳过")
                    continue

                # 检查名称唯一性
                if name in existing_active:
                    errors.append(f"角色「{name}」已存在，已跳过")
                    continue

                # 如果已删除的角色同名，恢复它（限本卷版本范围）
                if name in existing_deleted:
                    try:
                        deleted_char = Character.objects.select_for_update().get(
                            project=project, name=name, is_deleted=True, **version_filter
                        )
                        deleted_char.is_deleted = False
                        # 更新可更新的字段
                        for field in self.CREATE_FIELDS - {'name'}:
                            val = char_data.get(field)
                            if val is not None:
                                setattr(deleted_char, field, val)
                        deleted_char.source = char_data.get('source', 'ai_generate')
                        deleted_char.save()
                        existing_active.add(name)
                        created.append({'id': deleted_char.id, 'name': name})
                        continue
                    except Character.DoesNotExist:
                        pass

                # 新建角色（归属解析出的卷版本）
                char = Character(
                    project=project, name=name,
                    volume_version=volume_version,
                    source=char_data.get('source', 'ai_generate'),
                )
                for field in self.CREATE_FIELDS - {'name'}:
                    val = char_data.get(field)
                    if val is not None:
                        setattr(char, field, val)
                try:
                    char.save()
                    existing_active.add(name)
                    created.append({'id': char.id, 'name': name})
                except Exception as e:
                    errors.append(f"创建角色「{name}」失败：{e}")

            for i, update in enumerate(updates_data):
                name = (update.get('name') or '').strip()
                if not name:
                    errors.append(f"第{i + 1}个修正项缺少角色名，已跳过")
                    continue

                changes = update.get('changes') or {}
                # 服务端复校白名单：`content` / `relationships` 一律拒绝自动覆盖
                fields = [
                    field for field in CONFLICT_UPDATE_FIELDS
                    if changes.get(field) is not None and str(changes.get(field)).strip() != ''
                ]
                if not fields:
                    errors.append(f"角色「{name}」没有可修正的字段，已跳过")
                    continue

                char = Character.objects.select_for_update().filter(project=project, name=name, is_deleted=False, **version_filter).first()
                if char is None:
                    errors.append(f"角色「{name}」不存在，已跳过")
                    continue

                for field in fields:
                    setattr(char, field, changes[field])
                try:
                    # 只写白名单字段，`content`（含「经历」）与 `relationships` 保持原样
                    char.save(update_fields=fields)
                    updated.append({'id': char.id, 'name': name})
                except Exception as e:
                    errors.append(f"修正角色「{name}」失败：{e}")

        # 事务提交后异步同步图谱 / 知识库索引（这些字段参与索引文本）
        if created:
            transaction.on_commit(lambda: _batch_sync_characters_to_graph(project, created))
        if updated:
            updated_pks = [item['id'] for item in updated]
            transaction.on_commit(lambda: sync_characters_bulk(updated_pks))

        return Response({
            'success': True,
            'created': created,
            'created_count': len(created),
            'updated': updated,
            'updated_count': len(updated),
            'errors': errors,
        })


class ApiCharacterTrajectoryView(BaseCharacterAPIView):
    """角色轨迹 CRUD — 以时间为主，关联章节"""

    throttle_classes = []

    def get(self, request, pk, character_id):
        """获取角色的所有轨迹"""
        project = self.get_project(request, pk)
        character = get_object_or_404(Character, pk=character_id, project=project, is_deleted=False)

        from apps.characters.models import CharacterTrajectory
        from apps.characters.serializers import CharacterTrajectorySerializer

        trajectories = CharacterTrajectory.objects.filter(
            character=character, project=project
        ).order_by('order', 'created_at')

        serializer = CharacterTrajectorySerializer(trajectories, many=True)

        return Response({
            'success': True,
            'data': {
                'trajectories': serializer.data,
            }
        })


class ApiCharacterTrajectoryDetailView(BaseCharacterAPIView):
    """角色轨迹详情 CRUD"""

    throttle_classes = []

    def get(self, request, pk, character_id, trajectory_id):
        """获取单个轨迹详情"""
        project = self.get_project(request, pk)
        character = get_object_or_404(Character, pk=character_id, project=project, is_deleted=False)

        from apps.characters.models import CharacterTrajectory
        from apps.characters.serializers import CharacterTrajectorySerializer

        trajectory = get_object_or_404(
            CharacterTrajectory, pk=trajectory_id, character=character, project=project
        )

        serializer = CharacterTrajectorySerializer(trajectory)

        return Response({
            'success': True,
            'data': serializer.data
        })

    def put(self, request, pk, character_id, trajectory_id):
        """更新轨迹"""
        project = self.get_project(request, pk)
        character = get_object_or_404(Character, pk=character_id, project=project, is_deleted=False)

        from apps.characters.models import CharacterTrajectory
        from apps.characters.serializers import CharacterTrajectoryCreateSerializer

        trajectory = get_object_or_404(
            CharacterTrajectory, pk=trajectory_id, character=character, project=project
        )

        serializer = CharacterTrajectoryCreateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        for attr, value in serializer.validated_data.items():
            setattr(trajectory, attr, value)
        trajectory.save()

        # 轨迹变更 → 按角色增量重建图谱 trajectory 边（图谱侧无轨迹信号）
        from apps.knowledge.services import sync_character_trajectories
        sync_character_trajectories(project.pk, [character.pk])

        from apps.characters.serializers import CharacterTrajectorySerializer
        result_serializer = CharacterTrajectorySerializer(trajectory)

        return Response({
            'success': True,
            'data': result_serializer.data
        })

    def delete(self, request, pk, character_id, trajectory_id):
        """删除轨迹"""
        project = self.get_project(request, pk)
        character = get_object_or_404(Character, pk=character_id, project=project, is_deleted=False)

        from apps.characters.models import CharacterTrajectory

        trajectory = get_object_or_404(
            CharacterTrajectory, pk=trajectory_id, character=character, project=project
        )

        trajectory.delete()

        # 轨迹删除 → 按角色增量重建图谱 trajectory 边（图谱侧无轨迹信号）
        from apps.knowledge.services import sync_character_trajectories
        sync_character_trajectories(project.pk, [character.pk])

        return Response({
            'success': True,
            'message': '轨迹已删除'
        })


