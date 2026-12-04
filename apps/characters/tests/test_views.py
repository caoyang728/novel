"""
characters 视图 API 测试

运行命令:
    python manage.py test apps.characters.tests.test_views --keepdb -v2
"""
import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIRequestFactory, force_authenticate

from agent.llm_client import LLMResponse, ResponseFormat

from apps.characters.models import Character, CharacterTrajectory
from apps.characters.schemas import CHARACTER_EXTRACT_SCHEMA
from apps.characters.views import (
    ApiCharacterBatchCreateView,
    ApiCharacterListView,
    ApiCharacterDetailView,
    ApiCharacterRelationshipTypesView,
    ApiCharacterOptimizeSaveView,
    ApiCharacterTrajectoryView,
    ApiCharacterTrajectoryDetailView,
    ApiCharacterGenerateView,
    ApiCharacterCheckView,
    ApiCharacterOptimizeView,
    ApiCharacterPolishView,
    ApiCharacterGenerateFromOutlineView,
    ApiCharacterGenerateFromVolumeView,
)
from apps.characters.tests.conftest import _create_test_data
from apps.outline.models import Outline
from apps.volume.tests.factory import make_volume_version


# ============ 批量创建 API 测试 ============

class CharacterBatchCreateApiTest(TestCase):
    """批量创建角色 API 测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def test_batch_create_characters(self):
        """POST /api/projects/<pk>/characters/batch-create/ 验证返回 success 和创建的角色数量"""
        view = ApiCharacterBatchCreateView.as_view()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/batch-create/',
            data={
                'characters': [
                    {
                        'name': '李四',
                        'role_type': '配角',
                        'gender': '女',
                        'age': 20,
                        'source': 'ai_generate',
                    },
                    {
                        'name': '王五',
                        'role_type': '反派',
                        'gender': '男',
                        'age': 30,
                        'content': '# 角色内容\n\n暗藏野心',
                        'source': 'ai_generate',
                    },
                ]
            },
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.project.id)

        response.render()
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['created_count'], 2)
        self.assertEqual(len(data['created']), 2)

        self.assertTrue(Character.objects.filter(project=self.project, name='李四').exists())
        self.assertTrue(Character.objects.filter(project=self.project, name='王五').exists())

        lisi = Character.objects.get(project=self.project, name='李四')
        self.assertEqual(lisi.role_type, '配角')
        self.assertEqual(lisi.gender, '女')
        self.assertEqual(lisi.age, 20)
        self.assertEqual(lisi.source, 'ai_generate')

    def test_batch_create_empty_list(self):
        """空列表应返回错误"""
        view = ApiCharacterBatchCreateView.as_view()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/batch-create/',
            data={'characters': []},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.project.id)

        response.render()
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.content)
        self.assertFalse(data['success'])
        self.assertIn('error', data)

    def test_batch_create_duplicate_name_skipped(self):
        """已存在的角色名应跳过"""
        view = ApiCharacterBatchCreateView.as_view()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/batch-create/',
            data={
                'characters': [
                    {'name': '张三', 'role_type': '主角'},
                    {'name': '新角色', 'role_type': '配角'},
                ]
            },
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.project.id)
        response.render()
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['created_count'], 1)
        self.assertEqual(len(data['errors']), 1)
        self.assertIn('张三', data['errors'][0])

    def test_batch_create_exceeds_max_count(self):
        """超过50个角色返回错误"""
        chars = [{'name': f'角色{i}'} for i in range(51)]
        view = ApiCharacterBatchCreateView.as_view()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/batch-create/',
            data={'characters': chars},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)

    def test_batch_create_restores_deleted(self):
        """同名已删除角色应恢复而非重复创建"""
        char = Character.objects.create(
            project=self.project, name='李四', is_deleted=True,
        )
        view = ApiCharacterBatchCreateView.as_view()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/batch-create/',
            data={
                'characters': [
                    {'name': '李四', 'role_type': '配角', 'source': 'ai_generate'},
                ]
            },
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.project.id)
        response.render()
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['created_count'], 1)
        char.refresh_from_db()
        self.assertFalse(char.is_deleted)

    def _post_batch(self, payload):
        view = ApiCharacterBatchCreateView.as_view()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/batch-create/',
            data=payload,
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = view(request, pk=self.project.id)
        response.render()
        return response

    def test_batch_updates_conflict_fields_only(self):
        """updates 只写白名单字段，content（含经历）与 relationships 保持原样"""
        self.character.content = '# 经历\n\n第一章：拜入青云门'
        self.character.relationships = [{'targetName': '李四', 'relationshipType': '朋友'}]
        self.character.save()

        response = self._post_batch({
            'updates': [{
                'name': '张三',
                'changes': {
                    'identity': '青云门掌门',
                    'content': '# 被覆盖的人设',
                    'relationships': [],
                    'unknown_field': 'x',
                },
            }],
        })
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(data['created_count'], 0)
        self.assertEqual(data['updated_count'], 1)
        self.assertEqual(data['updated'], [{'id': self.character.id, 'name': '张三'}])

        self.character.refresh_from_db()
        self.assertEqual(self.character.identity, '青云门掌门')
        self.assertEqual(self.character.content, '# 经历\n\n第一章：拜入青云门')
        self.assertEqual(self.character.relationships, [{'targetName': '李四', 'relationshipType': '朋友'}])

    def test_batch_updates_unknown_character_records_error(self):
        """要修正的角色不存在时记 error，不产生更新"""
        response = self._post_batch({
            'updates': [{'name': '不存在的人', 'changes': {'identity': '幽灵'}}],
        })
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['updated_count'], 0)
        self.assertEqual(len(data['errors']), 1)
        self.assertIn('不存在的人', data['errors'][0])

    def test_batch_updates_empty_changes_records_error(self):
        """changes 全为空值时记 error"""
        response = self._post_batch({
            'updates': [{'name': '张三', 'changes': {'identity': '  ', 'content': 'x'}}],
        })
        data = json.loads(response.content)
        self.assertEqual(data['updated_count'], 0)
        self.assertIn('没有可修正的字段', data['errors'][0])

    def test_batch_updates_only_without_characters(self):
        """只传 updates 不传 characters 时仍可提交"""
        response = self._post_batch({
            'characters': [],
            'updates': [{'name': '张三', 'changes': {'faction': '青云门'}}],
        })
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['updated_count'], 1)
        self.character.refresh_from_db()
        self.assertEqual(self.character.faction, '青云门')

    def test_batch_updates_exceeds_max_count(self):
        """超过 50 条修正返回错误"""
        response = self._post_batch({
            'updates': [{'name': f'角色{i}', 'changes': {'identity': 'x'}} for i in range(51)],
        })
        self.assertEqual(response.status_code, 400)


# ============ 世界观取词口径（P3） ============

class CharacterWorldviewSourceTest(TestCase):
    """`_get_worldview_str` 按来源大纲 / 卷版本绑定版本取词"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        from apps.outline.models import Outline
        from apps.worldview.models import WorldView
        from apps.volume.tests.factory import make_volume_version

        self.wv1 = WorldView.objects.create(
            project=self.project, version=1, content='世界观v1', is_locked=True
        )
        self.wv2 = WorldView.objects.create(
            project=self.project, version=2, content='世界观v2', is_locked=True
        )
        self.outline_v1 = Outline.objects.create(
            project=self.project, version=1, content='大纲v1',
            is_locked=True, worldview=self.wv1,
        )
        self.volume_version = make_volume_version(
            self.project, self.outline_v1, version=1
        )

    def _view(self):
        return ApiCharacterGenerateView()

    def test_no_outline_version_uses_latest_locked(self):
        """未传版本 → 回退最新锁定世界观"""
        self.assertEqual(self._view()._get_worldview_str(self.project), '世界观v2')

    def test_explicit_outline_uses_bound_worldview(self):
        """传旧大纲 id（兼容口径）→ 取该大纲绑定的 v1，而非最新 v2"""
        result = self._view()._get_worldview_str(
            self.project, outline_version_id=self.outline_v1.pk
        )
        self.assertEqual(result, '世界观v1')

    def test_explicit_volume_version_uses_bound_worldview(self):
        """传卷版本 id（主口径）→ 沿 VolumeVersion → Outline → WorldView 取到 v1"""
        result = self._view()._get_worldview_str(
            self.project, volume_version_id=self.volume_version.pk
        )
        self.assertEqual(result, '世界观v1')

    def test_unknown_outline_version_falls_back(self):
        """不存在的 outline_version_id → 回退最新锁定世界观"""
        result = self._view()._get_worldview_str(
            self.project, outline_version_id=999999
        )
        self.assertEqual(result, '世界观v2')

    def test_unknown_volume_version_falls_back(self):
        """不存在的 volume_version_id → 回退最新锁定世界观"""
        result = self._view()._get_worldview_str(
            self.project, volume_version_id=999999
        )
        self.assertEqual(result, '世界观v2')

    def test_no_worldview_returns_placeholder(self):
        """项目无锁定世界观 → 返回占位文案"""
        from apps.project.models import ProjectList
        empty_project = ProjectList.objects.create(user=self.user, title='空项目')
        self.assertEqual(self._view()._get_worldview_str(empty_project), '暂无世界观设定')


# ============ 角色列表 API 测试 ============

class CharacterListApiTest(TestCase):
    """GET/POST /characters/ API 测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def test_get_character_list(self):
        """获取角色列表"""
        request = self.factory.get(f'/api/projects/{self.project.id}/characters/')
        force_authenticate(request, user=self.user)
        response = ApiCharacterListView.as_view()(request, pk=self.project.id)
        data = response.data
        self.assertTrue(data['success'])
        self.assertEqual(len(data['characters']), 1)
        self.assertEqual(data['characters'][0]['name'], '张三')

    def test_get_character_list_includes_deleted(self):
        """列表包含已删除角色"""
        self.character.is_deleted = True
        self.character.save()
        request = self.factory.get(f'/api/projects/{self.project.id}/characters/')
        force_authenticate(request, user=self.user)
        response = ApiCharacterListView.as_view()(request, pk=self.project.id)
        data = response.data
        self.assertEqual(len(data['characters']), 1)
        self.assertTrue(data['characters'][0]['is_deleted'])

    def test_create_character(self):
        """创建角色"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/',
            data={'name': '李四', 'role_type': '配角', 'gender': '女'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterListView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['success'])
        self.assertTrue(Character.objects.filter(project=self.project, name='李四').exists())

    def test_create_character_duplicate_name(self):
        """创建重名角色返回错误"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/',
            data={'name': '张三', 'role_type': '配角'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterListView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('duplicate', response.data.get('error_type', ''))

    def _make_two_versions(self):
        """造两个卷版本（v2 为最新），返回 (v1, v2)"""
        outline = Outline.objects.create(
            project=self.project, version=1, content='大纲v1', is_locked=True,
        )
        v1 = make_volume_version(self.project, outline, version=1)
        v2 = make_volume_version(self.project, outline, version=2)
        return v1, v2

    def test_create_character_bound_to_given_volume_version(self):
        """创建角色：传 `volume_version_id` 时必须落到该卷版本，而非回退最新卷版本

        回归：前端三处创建路径（手动 / AI 生成 / 批量）曾不带 `volume_version_id`，
        后端回退最新卷版本 → 在当前卷版本页面新建的角色落到别的版本，列表刷不出来。
        """
        v1, v2 = self._make_two_versions()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/',
            data={'name': '绑定v1', 'role_type': '配角', 'volume_version_id': v1.pk},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterListView.as_view()(request, pk=self.project.id)

        self.assertEqual(response.status_code, 201)
        created = Character.objects.get(project=self.project, name='绑定v1')
        self.assertEqual(created.volume_version_id, v1.pk)
        self.assertNotEqual(created.volume_version_id, v2.pk)

    def test_create_character_falls_back_to_latest_volume_version(self):
        """创建角色：不传卷版本时回退最新卷版本（前端必须显式传参，否则落错版本）"""
        _v1, v2 = self._make_two_versions()
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/',
            data={'name': '回退最新', 'role_type': '配角'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterListView.as_view()(request, pk=self.project.id)

        self.assertEqual(response.status_code, 201)
        created = Character.objects.get(project=self.project, name='回退最新')
        self.assertEqual(created.volume_version_id, v2.pk)

    def test_project_not_found(self):
        """不存在的项目返回404"""
        request = self.factory.get('/api/projects/99999/characters/')
        force_authenticate(request, user=self.user)
        response = ApiCharacterListView.as_view()(request, pk=99999)
        self.assertEqual(response.status_code, 404)


# ============ 角色详情 API 测试 ============

class CharacterDetailApiTest(TestCase):
    """GET/PUT/DELETE /characters/<id>/ API 测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def test_get_character_detail(self):
        """获取角色详情"""
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id,
        )
        data = response.data
        self.assertTrue(data['success'])
        self.assertEqual(data['character']['name'], '张三')
        self.assertEqual(data['character']['role_type'], '主角')
        self.assertEqual(data['character']['content'], '# 性格\n\n勇敢果断')

    def test_get_character_not_found(self):
        """获取不存在的角色返回404"""
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/99999/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterDetailView.as_view()(
            request, pk=self.project.id, character_id=99999,
        )
        self.assertEqual(response.status_code, 404)

    def test_update_character(self):
        """更新角色"""
        request = self.factory.put(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/',
            data={'name': '张三', 'role_type': '反派', 'gender': '女'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.character.refresh_from_db()
        self.assertEqual(self.character.role_type, '反派')
        self.assertEqual(self.character.gender, '女')

    def test_update_character_duplicate_name(self):
        """更新时重名返回错误"""
        Character.objects.create(project=self.project, name='李四')
        request = self.factory.put(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/',
            data={'name': '李四'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id,
        )
        self.assertEqual(response.status_code, 400)

    def test_delete_character(self):
        """删除角色（软删除）"""
        request = self.factory.delete(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id,
        )
        self.assertEqual(response.status_code, 200)
        self.character.refresh_from_db()
        self.assertTrue(self.character.is_deleted)

    def test_restore_character(self):
        """恢复已删除角色"""
        self.character.is_deleted = True
        self.character.save()
        request = self.factory.put(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/',
            data={'action': 'restore'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id,
        )
        self.assertEqual(response.status_code, 200)
        self.character.refresh_from_db()
        self.assertFalse(self.character.is_deleted)


# ============ 关系类型 API 测试 ============

class CharacterRelationshipTypesApiTest(TestCase):
    """GET /characters/relationship-types/ 测试"""

    def setUp(self):
        from django.contrib.auth.models import User
        from apps.project.models import ProjectList as Project
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.project = Project.objects.create(
            user=self.user, title='测试项目', genre='xuanhuan', description='测试',
        )
        self.factory = APIRequestFactory()

    def test_get_relationship_types(self):
        """获取关系类型配置"""
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/relationship-types/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterRelationshipTypesView.as_view()(request, pk=self.project.id)
        data = response.data
        self.assertIn('types', data)
        self.assertIn('reverse_map', data)
        self.assertIn('en_to_cn', data)
        self.assertEqual(len(data['types']), 17)
        self.assertEqual(data['reverse_map']['父母'], '子女')


# ============ 优化保存 API 测试 ============

class CharacterOptimizeSaveApiTest(TestCase):
    """POST /characters/optimize/save/ 测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def _post(self, data):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/optimize/save/',
            data=data,
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiCharacterOptimizeSaveView.as_view()(request, pk=self.project.id)

    def test_modify_character_field(self):
        """修改角色字段"""
        response = self._post({
            'optimizations': [{
                'name': '张三',
                'type': 'modify',
                'params': [{'param': '身份', 'new': '剑神'}],
            }]
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.character.refresh_from_db()
        self.assertEqual(self.character.identity, '剑神')

    def test_modify_tags_maps_to_tagline(self):
        """AI 优化回传英文 param 'tags' 时映射写入模型字段 tagline

        回归：此前 FIELD_NAME_MAP 无 'tags' 映射，导致该字段不在 ALLOWED_FIELDS
        白名单而被静默跳过，tags 优化永不落库。
        """
        response = self._post({
            'optimizations': [{
                'name': '张三',
                'type': 'modify',
                'params': [{'param': 'tags', 'new': '剑客,高冷,天才'}],
            }]
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['saved_count'], 1)
        self.character.refresh_from_db()
        self.assertEqual(self.character.tagline, '剑客,高冷,天才')

    def test_add_new_character(self):
        """新增角色"""
        response = self._post({
            'optimizations': [{
                'name': '新角色',
                'type': 'add',
                'params': [
                    {'param': '定位', 'new': '配角'},
                    {'param': '性别', 'new': '女'},
                ],
            }]
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['saved_count'], 1)
        self.assertTrue(Character.objects.filter(project=self.project, name='新角色').exists())

    def test_delete_character(self):
        """删除角色"""
        response = self._post({
            'optimizations': [{
                'name': '张三',
                'type': 'delete',
                'params': [],
            }]
        })
        self.assertEqual(response.status_code, 200)
        self.character.refresh_from_db()
        self.assertTrue(self.character.is_deleted)

    def test_empty_optimizations(self):
        """空优化列表返回错误"""
        response = self._post({'optimizations': []})
        self.assertEqual(response.status_code, 400)

    def test_modify_nonexistent_character(self):
        """修改不存在的角色跳过"""
        response = self._post({
            'optimizations': [{
                'name': '不存在的角色',
                'type': 'modify',
                'params': [{'param': '身份', 'new': '新身份'}],
            }]
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['saved_count'], 0)

    def test_add_duplicate_name(self):
        """新增重名角色返回警告"""
        response = self._post({
            'optimizations': [{
                'name': '张三',
                'type': 'add',
                'params': [{'param': '定位', 'new': '配角'}],
            }]
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('warnings', response.data)

    def test_save_scoped_by_volume_version(self):
        """保存优化：传 `volume_version_id` 时只写该卷版本下的同名角色

        回归：前端曾不带 `volume_version_id`，后端回退项目全量取第一条，
        优化被写进其它卷版本的同名记录，而角色页展示的当前版本记录原封不动。
        """
        outline = Outline.objects.create(project=self.project, content='大纲')
        volume_version = make_volume_version(self.project, outline, version=1)
        scoped = Character.objects.create(
            project=self.project, name='同名角色', role_type='配角',
            volume_version=volume_version, source='manual',
        )
        other = Character.objects.create(
            project=self.project, name='同名角色', role_type='配角',
            source='manual',
        )

        response = self._post({
            'optimizations': [{
                'name': '同名角色',
                'type': 'modify',
                'params': [{'param': '身份', 'new': '剑神'}],
            }],
            'volume_version_id': volume_version.id,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['saved_count'], 1)
        scoped.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(scoped.identity, '剑神')
        self.assertNotEqual(other.identity, '剑神')


# ============ 角色轨迹 API 测试 ============

class CharacterTrajectoryApiTest(TestCase):
    """角色轨迹 API 测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def _create_trajectory(self, **kwargs):
        defaults = {
            'character': self.character,
            'project': self.project,
            'title': '默认轨迹',
            'order': 0,
        }
        defaults.update(kwargs)
        return CharacterTrajectory.objects.create(**defaults)

    def test_get_trajectories(self):
        """获取角色所有轨迹"""
        self._create_trajectory(title='轨迹1', order=1)
        self._create_trajectory(title='轨迹2', order=2)
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/trajectories/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterTrajectoryView.as_view()(
            request, pk=self.project.id, character_id=self.character.id,
        )
        data = response.data
        self.assertTrue(data['success'])
        self.assertEqual(len(data['data']['trajectories']), 2)

    def test_get_trajectory_detail(self):
        """获取单个轨迹详情"""
        traj = self._create_trajectory(title='初入江湖')
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/trajectories/{traj.id}/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterTrajectoryDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id, trajectory_id=traj.id,
        )
        data = response.data
        self.assertTrue(data['success'])
        self.assertEqual(data['data']['title'], '初入江湖')

    def test_update_trajectory(self):
        """更新轨迹"""
        traj = self._create_trajectory(title='旧标题')
        request = self.factory.put(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/trajectories/{traj.id}/',
            data={'title': '新标题', 'start_time': '第一章'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterTrajectoryDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id, trajectory_id=traj.id,
        )
        self.assertEqual(response.status_code, 200)
        traj.refresh_from_db()
        self.assertEqual(traj.title, '新标题')

    def test_delete_trajectory(self):
        """删除轨迹"""
        traj = self._create_trajectory(title='要删除的轨迹')
        traj_id = traj.pk
        request = self.factory.delete(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/trajectories/{traj_id}/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterTrajectoryDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id, trajectory_id=traj_id,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(CharacterTrajectory.objects.filter(pk=traj_id).exists())

    def test_trajectory_not_found(self):
        """不存在的轨迹返回404"""
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/{self.character.id}/trajectories/99999/'
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterTrajectoryDetailView.as_view()(
            request, pk=self.project.id, character_id=self.character.id, trajectory_id=99999,
        )
        self.assertEqual(response.status_code, 404)


# ============ LLM 视图早期返回测试 ============

class CharacterGenerateViewValidationTest(TestCase):
    """ApiCharacterGenerateView.post 参数校验测试（不触发 LLM 调用）"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def test_empty_requirement_returns_400(self):
        """空需求返回 400"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/generate/',
            data={'requirement': ''},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterGenerateView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data['success'])
        self.assertIn('error', response.data)

    def test_whitespace_only_requirement_returns_400(self):
        """纯空格需求返回 400"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/generate/',
            data={'requirement': '   '},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterGenerateView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)

    def test_too_long_requirement_returns_400(self):
        """超过 2000 字的需求返回 400"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/generate/',
            data={'requirement': 'a' * 2001},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterGenerateView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('2000', response.data['error'])

    def test_project_not_found(self):
        """不存在的项目返回 404"""
        request = self.factory.post(
            '/api/projects/99999/characters/generate/',
            data={'requirement': '测试需求'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterGenerateView.as_view()(request, pk=99999)
        self.assertEqual(response.status_code, 404)


class CharacterCheckViewValidationTest(TestCase):
    """ApiCharacterCheckView.post 参数校验测试（不触发 LLM 调用）"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def test_no_characters_returns_400(self):
        """无角色时返回 400"""
        Character.objects.filter(project=self.project).update(is_deleted=True)
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/check/',
            data={},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterCheckView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data['success'])
        self.assertIn('暂无角色', response.data['error'])

    def test_project_not_found(self):
        """不存在的项目返回 404"""
        request = self.factory.post(
            '/api/projects/99999/characters/check/',
            data={},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterCheckView.as_view()(request, pk=99999)
        self.assertEqual(response.status_code, 404)


class CharacterOptimizeViewValidationTest(TestCase):
    """ApiCharacterOptimizeView.post 参数校验测试（不触发 LLM 调用）"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def test_empty_issues_returns_400(self):
        """空问题列表返回 400"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/optimize/',
            data={'issues': []},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterOptimizeView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('问题列表', response.data['error'])

    def test_no_matching_characters_returns_400(self):
        """问题涉及的角色不存在时返回 400"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/optimize/',
            data={'issues': [{'characters': ['不存在的角色'], 'type': 'test'}]},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterOptimizeView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('未找到相关角色', response.data['error'])

    def test_project_not_found(self):
        """不存在的项目返回 404"""
        request = self.factory.post(
            '/api/projects/99999/characters/optimize/',
            data={'issues': [{'characters': ['张三']}]},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterOptimizeView.as_view()(request, pk=99999)
        self.assertEqual(response.status_code, 404)


# [弃用] 后续需删除（P39 / D19）：角色润色 task_id 缓存回退链路已死，
# GET 端点已重命名为 remove_get（不再被路由），以下测试同步标记 remove_ 前缀停用。
class remove_CharacterPolishViewGetValidationTest(TestCase):
    """[弃用] ApiCharacterPolishView.remove_get 参数校验测试（D19 待删除）"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def remove_test_missing_task_id_returns_400(self):
        """缺少 task_id 返回 400"""
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/polish/',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterPolishView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('task_id', response.data['error'])

    def remove_test_expired_result_returns_404(self):
        """结果不存在/已过期返回 404"""
        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/polish/?task_id=nonexistent_task',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterPolishView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 404)

    def remove_test_error_status_returns_500(self):
        """缓存中状态为 error 时返回 500"""
        from django.core.cache import cache
        cache.set('polish_result:test_task', {'status': 'error', 'error': 'LLM 调用失败'}, 300)

        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/polish/?task_id=test_task',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterPolishView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 500)

    def remove_test_completed_status_returns_data(self):
        """缓存中状态为 completed 时返回数据"""
        from django.core.cache import cache
        cache.set('polish_result:completed_task', {
            'status': 'completed',
            'parsed_data': {'name': '张三', 'content': '优化后的内容'},
            'full_content': '完整的优化结果',
        }, 300)

        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/polish/?task_id=completed_task',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterPolishView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.assertEqual(response.data['data']['name'], '张三')

    def remove_test_unknown_status_returns_500(self):
        """缓存中未知状态返回 500"""
        from django.core.cache import cache
        cache.set('polish_result:unknown_task', {'status': 'unknown'}, 300)

        request = self.factory.get(
            f'/api/projects/{self.project.id}/characters/polish/?task_id=unknown_task',
        )
        force_authenticate(request, user=self.user)
        response = ApiCharacterPolishView.as_view()(request, pk=self.project.id)
        self.assertEqual(response.status_code, 500)


# ============ LLM 调用迁移测试（阶段 2.3）============

class _FakeLLMClient:
    """测试用 LLM 客户端：invoke 返回预设结果，stream 产出预设序列，并记录调用参数"""

    def __init__(self, invoke_result=None, invoke_error=None, stream_items=None):
        self.invoke_result = invoke_result
        self.invoke_error = invoke_error
        self.stream_items = stream_items or []
        self.calls = []

    def invoke(self, messages, **kwargs):
        self.calls.append({'method': 'invoke', 'messages': messages, 'kwargs': kwargs})
        if self.invoke_error is not None:
            raise self.invoke_error
        return self.invoke_result

    def stream(self, messages, response_format=None, **kwargs):
        self.calls.append({'method': 'stream', 'messages': messages,
                           'response_format': response_format})
        for item in self.stream_items:
            yield item


def _read_sse(response):
    """消费 StreamingHttpResponse，返回解析后的事件列表"""
    raw = b''.join(response.streaming_content).decode('utf-8')
    events = []
    for line in raw.split('\n'):
        line = line.strip()
        if line.startswith('data: '):
            events.append(json.loads(line[len('data: '):]))
    return events


class CharacterSyncViewLLMTest(TestCase):
    """角色生成 / 润色 / 检测 / 优化 4 个同步接口迁移到 LLMClient.invoke 后的行为"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()

    def _post(self, view, url, data):
        request = self.factory.post(url, data=data, content_type='application/json')
        force_authenticate(request, user=self.user)
        return view.as_view()(request, pk=self.project.id)

    @patch('apps.characters.views.get_llm_client')
    def test_generate_returns_json_string_and_uses_json_format(self, mock_get):
        """生成接口：JSON 结果（对象包裹 characters 数组）解包后重新序列化为字符串返回"""
        fake = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'characters': [{'name': '李四', 'role_type': '配角'}]}))
        mock_get.return_value = fake

        response = self._post(
            ApiCharacterGenerateView,
            f'/api/projects/{self.project.id}/characters/generate/',
            {'requirement': '一个剑客'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.assertEqual(json.loads(response.data['data']), [{'name': '李四', 'role_type': '配角'}])
        # 通过 get_llm_client 指定 scene / response_format / json_schema / task_type
        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'character_design')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)
        self.assertIsNotNone(kwargs.get('json_schema'))
        self.assertEqual(kwargs['task_type'], 'character_generate')
        # 传给 invoke 的 messages 为 [system, human]
        sent = fake.calls[0]['messages']
        self.assertEqual([m[0] for m in sent], ['system', 'human'])

    @patch('apps.characters.views.get_llm_client')
    def test_generate_llm_error_returns_500(self, mock_get):
        """生成接口：LLM 异常统一返回 500 + 面向用户文案"""
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))

        response = self._post(
            ApiCharacterGenerateView,
            f'/api/projects/{self.project.id}/characters/generate/',
            {'requirement': '一个剑客'},
        )

        self.assertEqual(response.status_code, 500)
        self.assertFalse(response.data['success'])
        self.assertIn('角色生成失败', response.data['error'])

    @patch('apps.characters.views.get_llm_client')
    def test_polish_returns_json_string(self, mock_get):
        """润色接口：返回 JSON 字符串，task_type=character_polish"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'name': '张三', 'content': '润色后'}))

        response = self._post(
            ApiCharacterPolishView,
            f'/api/projects/{self.project.id}/characters/polish/',
            {'name': '张三', 'role_type': '主角'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.data['data']), {'name': '张三', 'content': '润色后'})
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'character_polish')

    @patch('apps.characters.views.get_llm_client')
    def test_polish_llm_error_returns_500(self, mock_get):
        """润色接口：LLM 异常返回 500"""
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))

        response = self._post(
            ApiCharacterPolishView,
            f'/api/projects/{self.project.id}/characters/polish/',
            {'name': '张三', 'role_type': '主角'},
        )

        self.assertEqual(response.status_code, 500)
        self.assertIn('角色润色失败', response.data['error'])

    @patch('apps.characters.views.get_llm_client')
    def test_check_returns_json_string(self, mock_get):
        """检测接口：返回 JSON 字符串，task_type=character_check"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'issues': []}))

        response = self._post(
            ApiCharacterCheckView,
            f'/api/projects/{self.project.id}/characters/check/',
            {},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.data['data']), {'issues': []})
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'character_check')

    @patch('apps.characters.views.get_llm_client')
    def test_check_llm_error_returns_500(self, mock_get):
        """检测接口：LLM 异常返回 500"""
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))

        response = self._post(
            ApiCharacterCheckView,
            f'/api/projects/{self.project.id}/characters/check/',
            {},
        )

        self.assertEqual(response.status_code, 500)
        self.assertIn('角色检测失败', response.data['error'])

    @patch('apps.characters.views.get_llm_client')
    def test_check_scoped_by_volume_version(self, mock_get):
        """检测接口：传 `volume_version_id` 时只校验该卷版本下的角色（与列表 GET 同口径）

        背景：前端角色页按卷版本过滤展示，检测若不收窄会校验到其它版本的角色，
        输出条数随项目存量角色膨胀（实测 21 个角色产出 830 条）→ 撞满 max_tokens 截断 → 500。
        """
        outline = Outline.objects.create(project=self.project, content='大纲')
        volume_version = make_volume_version(self.project, outline, version=1)
        Character.objects.create(
            project=self.project, name='卷内角色', role_type='配角',
            volume_version=volume_version, source='manual',
        )
        fake = _FakeLLMClient(invoke_result=LLMResponse(type='json', data={'issues': []}))
        mock_get.return_value = fake

        response = self._post(
            ApiCharacterCheckView,
            f'/api/projects/{self.project.id}/characters/check/',
            {'volume_version_id': volume_version.id},
        )

        self.assertEqual(response.status_code, 200)
        sent = json.dumps(fake.calls[0]['messages'], ensure_ascii=False)
        self.assertIn('卷内角色', sent)
        # setUp 里的「张三」未绑定卷版本，不应进入本次检测
        self.assertNotIn('张三', sent)

    @patch('apps.characters.views.get_llm_client')
    def test_optimize_list_payload(self, mock_get):
        """优化接口：顶层为对象且 operations 为数组时，解开 operations 后序列化返回"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'operations': [{'name': '张三', 'type': 'modify'}]}))

        response = self._post(
            ApiCharacterOptimizeView,
            f'/api/projects/{self.project.id}/characters/optimize/',
            {'issues': [{'characters': ['张三'], 'type': 'test'}]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.data['data']), [{'name': '张三', 'type': 'modify'}])
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'character_optimize')

    @patch('apps.characters.views.get_llm_client')
    def test_optimize_non_list_falls_back_to_post_process(self, mock_get):
        """优化接口：顶层非数组时回退到旧后处理，从原始文本提取数组"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'unexpected': True},
            raw_content='说明文字 [{"name": "张三"}] 结束'))

        response = self._post(
            ApiCharacterOptimizeView,
            f'/api/projects/{self.project.id}/characters/optimize/',
            {'issues': [{'characters': ['张三'], 'type': 'test'}]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.data['data']), [{'name': '张三'}])

    @patch('apps.characters.views.get_llm_client')
    def test_optimize_non_list_unparseable_returns_empty_array(self, mock_get):
        """优化接口：原始文本也解析不出数组时返回空数组"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'unexpected': True}, raw_content='毫无 JSON 的输出'))

        response = self._post(
            ApiCharacterOptimizeView,
            f'/api/projects/{self.project.id}/characters/optimize/',
            {'issues': [{'characters': ['张三'], 'type': 'test'}]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.data['data']), [])

    @patch('apps.characters.views.get_llm_client')
    def test_optimize_llm_error_returns_500(self, mock_get):
        """优化接口：LLM 异常返回 500"""
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))

        response = self._post(
            ApiCharacterOptimizeView,
            f'/api/projects/{self.project.id}/characters/optimize/',
            {'issues': [{'characters': ['张三'], 'type': 'test'}]},
        )

        self.assertEqual(response.status_code, 500)
        self.assertIn('角色优化失败', response.data['error'])

    @patch('apps.characters.views.get_llm_client')
    def test_optimize_scoped_by_volume_version(self, mock_get):
        """优化接口：传 `volume_version_id` 时只把该卷版本下的同名角色喂给 LLM

        背景：同名角色在不同卷版本各存一份，按项目全量取会把两份塞进同一个 prompt
        （重复条目 + operations 无法确定指向哪一份），故需与检测 / 列表接口同口径收窄。
        """
        outline = Outline.objects.create(project=self.project, content='大纲')
        volume_version = make_volume_version(self.project, outline, version=1)
        Character.objects.create(
            project=self.project, name='同名角色', role_type='配角',
            volume_version=volume_version, source='manual', identity='卷内身份',
        )
        Character.objects.create(
            project=self.project, name='同名角色', role_type='配角',
            source='manual', identity='卷外身份',
        )
        fake = _FakeLLMClient(invoke_result=LLMResponse(type='json', data={'operations': []}))
        mock_get.return_value = fake

        response = self._post(
            ApiCharacterOptimizeView,
            f'/api/projects/{self.project.id}/characters/optimize/',
            {'issues': [{'characters': ['同名角色'], 'type': 'test'}],
             'volume_version_id': volume_version.id},
        )

        self.assertEqual(response.status_code, 200)
        sent = json.dumps(fake.calls[0]['messages'], ensure_ascii=False)
        self.assertIn('卷内身份', sent)
        # 未绑定卷版本的同名角色不应进入本次优化
        self.assertNotIn('卷外身份', sent)


@override_settings(CACHES={'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
@patch('apps.characters.views.close_old_connections')
class CharacterFromOutlineStreamTest(TestCase):
    """从大纲提取角色 SSE 接口迁移后的协议测试"""

    def setUp(self):
        from apps.outline.models import Outline
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()
        self.outline = Outline.objects.create(project=self.project, version=1, content='# 大纲\n\n少年林风拜入天玄宗', is_locked=True)

    def _post(self, data=None):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/generate-from-outline/',
            data=data or {}, content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiCharacterGenerateFromOutlineView.as_view()(request, pk=self.project.id)

    @patch('apps.characters.views.get_llm_client')
    def test_stream_chunk_and_flat_complete(self, mock_get, mock_close):
        """chunk 事件字段为 content；complete 为扁平结构且含候选列表"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"characters": [{"name": "林风"'),
            LLMResponse(type='text',
                        data='{"characters": [{"name": "林风", "role_type": "主角"}], "conflicts": []}',
                        raw_content='{"characters": [{"name": "林风", "role_type": "主角"}], "conflicts": []}'),
        ])

        events = _read_sse(self._post())
        types = [e['type'] for e in events]

        self.assertIn('chunk', types)
        self.assertEqual(types[-1], 'complete')
        # chunk 使用 content 字段
        chunk_text = ''.join(e['content'] for e in events if e['type'] == 'chunk')
        self.assertTrue(chunk_text)
        complete = events[-1]
        self.assertEqual(complete['candidates'], [{'name': '林风', 'role_type': '主角', 'is_new': True}])
        self.assertEqual(complete['new_count'], 1)
        # 抽取链路：JSON 输出 + schema 强约束 + 低思考档
        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['task_type'], 'character_from_outline')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)
        self.assertEqual(kwargs['json_schema'], CHARACTER_EXTRACT_SCHEMA)
        self.assertEqual(kwargs['thinking'], 'low')

    @patch('apps.characters.views.get_llm_client')
    def test_stream_empty_candidates(self, mock_get, mock_close):
        """LLM 未输出可解析 JSON 时 complete 返回空候选列表"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='text', data='没有数组', raw_content='没有数组'),
        ])

        events = _read_sse(self._post())
        self.assertEqual(events[-1]['candidates'], [])
        self.assertEqual(events[-1]['new_count'], 0)

    def test_missing_locked_outline_returns_400(self, mock_close):
        """项目没有锁定大纲时返回 400"""
        from apps.outline.models import Outline
        Outline.objects.all().delete()
        response = self._post()
        self.assertEqual(response.status_code, 400)
        self.assertIn('锁定的大纲', response.data['error'])

    @patch('apps.characters.views.get_llm_client')
    def test_complete_contains_conflicts_for_existing_character(self, mock_get, mock_close):
        """已有角色的冲突以冲突项返回，`content` 被白名单剔除"""
        payload = json.dumps({
            'characters': [],
            'conflicts': [{
                'name': '张三', 'reason': '大纲中已是青云门弟子',
                'changes': [
                    {'field': 'identity', 'value': '青云门弟子'},
                    {'field': 'content', 'value': '# 新的人设'},
                ],
            }],
        }, ensure_ascii=False)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='text', data=payload, raw_content=payload),
        ])

        events = _read_sse(self._post())
        complete = events[-1]

        self.assertEqual(complete['type'], 'complete')
        self.assertEqual(complete['candidates'], [])
        self.assertEqual(complete['new_count'], 0)
        self.assertEqual(complete['conflict_count'], 1)
        conflict = complete['conflicts'][0]
        self.assertEqual(conflict['name'], '张三')
        self.assertEqual(conflict['changes'], [{
            'field': 'identity', 'label': '身份', 'old': '剑仙', 'new': '青云门弟子',
        }])
        self.assertEqual(complete['existing_characters'], ['张三'])
        self.assertEqual(complete['existing_total'], 1)

    @patch('apps.characters.views.get_llm_client')
    def test_multi_shard_emits_status_and_separator(self, mock_get, mock_close):
        """大纲过长时切多个分片并行抽取，下发分片进度与分隔文本"""
        # 两个 `## 卷` 块（合计超过一个分片目标字数）→ 恰好切成 2 片，且内容互不相同
        self.outline.content = '## 卷一\n' + '甲' * 3000 + '\n\n## 卷二\n' + '乙' * 3000
        self.outline.save(update_fields=['content'])
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='原始流'),
            LLMResponse(type='text', data='{"characters": [{"name": "林风"}], "conflicts": []}',
                        raw_content='{"characters": [{"name": "林风"}], "conflicts": []}'),
        ])

        events = _read_sse(self._post())
        statuses = [e['message'] for e in events if e['type'] == 'status']
        chunks = ''.join(e.get('content', '') for e in events if e['type'] == 'chunk')

        # 启动提示 + 每片一条接收提示
        self.assertEqual(len(statuses), 3)
        self.assertIn('2 个分片', statuses[0])
        self.assertIn('分片 2/2', chunks)
        # 两个分片返回同名角色，合并去重后只剩一个
        self.assertEqual(events[-1]['candidates'], [{'name': '林风', 'is_new': True}])


@patch('apps.characters.views.close_old_connections')
class CharacterFromVolumeStreamTest(TestCase):
    """从卷提取角色 SSE 接口迁移后的协议测试"""

    def setUp(self):
        from apps.outline.models import Outline
        from apps.volume.tests.factory import make_volume, make_volume_version
        self.user, self.project, self.character = _create_test_data()
        self.factory = APIRequestFactory()
        self.outline = Outline.objects.create(project=self.project, version=1, content='# 大纲\n\n少年林风拜入天玄宗', is_locked=True)
        self.volume_version = make_volume_version(self.project, self.outline, version=1)
        self.volume = make_volume(
            self.project, self.outline, version=1, volume_number=1,
            title='第一卷', summary='少年出山',
            content='# 第一卷\n\n林风拜入天玄宗',
        )

    def _post(self, data):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/characters/generate-from-volume/',
            data=data, content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiCharacterGenerateFromVolumeView.as_view()(request, pk=self.project.id)

    @patch('apps.characters.views.get_llm_client')
    def test_stream_chunk_and_flat_complete(self, mock_get, mock_close):
        """chunk 事件字段为 content；complete 为扁平结构且含候选列表"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"characters": [{"name": "苏雨"'),
            LLMResponse(type='text',
                        data='{"characters": [{"name": "苏雨", "role_type": "配角"}], "conflicts": []}',
                        raw_content='{"characters": [{"name": "苏雨", "role_type": "配角"}], "conflicts": []}'),
        ])

        events = _read_sse(self._post({'volume_id': self.volume.id}))
        types = [e['type'] for e in events]

        self.assertEqual(types[-1], 'complete')
        complete = events[-1]
        self.assertEqual(complete['candidates'], [{'name': '苏雨', 'role_type': '配角', 'is_new': True}])
        self.assertEqual(complete['new_count'], 1)
        # 与「从大纲抽取」同口径：JSON + schema 强约束 + 低思考档
        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['task_type'], 'character_from_volume')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)
        self.assertEqual(kwargs['json_schema'], CHARACTER_EXTRACT_SCHEMA)
        self.assertEqual(kwargs['thinking'], 'low')

    def test_missing_volume_id_returns_400(self, mock_close):
        """缺少卷 ID 返回 400"""
        response = self._post({})
        self.assertEqual(response.status_code, 400)
        self.assertIn('卷 ID', response.data['error'])
