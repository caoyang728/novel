"""
characters 模型测试

运行命令:
    python manage.py test apps.characters.tests.test_models --keepdb -v2
"""
from django.test import TestCase
from django.db import IntegrityError, transaction

from apps.characters.models import Character, CharacterTrajectory
from apps.characters.tests.conftest import _create_test_data


class CharacterModelTest(TestCase):
    """Character 模型测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()

    def test_create_character(self):
        """创建角色并验证所有字段"""
        char = self.character
        self.assertEqual(char.project, self.project)
        self.assertEqual(char.name, '张三')
        self.assertEqual(char.role_type, '主角')
        self.assertEqual(char.gender, '男')
        self.assertEqual(char.age, 25)
        self.assertEqual(char.faction, '正派')
        self.assertEqual(char.identity, '剑仙')
        self.assertEqual(char.tagline, '一剑破万法')
        self.assertEqual(char.source, 'manual')
        self.assertFalse(char.is_deleted)
        self.assertIsNotNone(char.created_at)
        self.assertIsNotNone(char.updated_at)

    def test_character_source_choices(self):
        """验证 source 字段的 choices"""
        valid_sources = ['manual', 'ai_generate', 'outline_extract', 'volume_extract', 'chapter_discover']
        for source in valid_sources:
            char = Character.objects.create(
                project=self.project,
                name=f'角色_{source}',
                source=source,
            )
            self.assertEqual(char.source, source)

    def test_character_unique_name_per_project(self):
        """同项目下重名应报 IntegrityError"""
        with self.assertRaises(IntegrityError):
            Character.objects.create(
                project=self.project,
                name='张三',
            )

    def test_character_content_field(self):
        """验证 content Markdown 字段存储和读取"""
        markdown_content = """## 外貌

身高八尺，面容俊朗。

## 背景

出身名门，自幼修剑。

### 能力
- 御剑飞行
- 剑气纵横
"""
        self.character.content = markdown_content
        self.character.save()

        refreshed = Character.objects.get(pk=self.character.pk)
        self.assertEqual(refreshed.content, markdown_content)
        self.assertIn('## 外貌', refreshed.content)
        self.assertIn('- 御剑飞行', refreshed.content)


class CharacterTrajectoryModelTest(TestCase):
    """CharacterTrajectory 模型测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()

    def test_create_trajectory(self):
        """创建轨迹并验证字段"""
        trajectory = CharacterTrajectory.objects.create(
            character=self.character,
            project=self.project,
            title='初入江湖',
            start_time='第一章',
            end_time='第五章',
            chapter_ids=[1, 2, 3],
            order=1,
            details={
                'location': '青云镇',
                'power_level': '筑基期',
            },
        )
        self.assertEqual(trajectory.character, self.character)
        self.assertEqual(trajectory.project, self.project)
        self.assertEqual(trajectory.title, '初入江湖')
        self.assertEqual(trajectory.start_time, '第一章')
        self.assertEqual(trajectory.end_time, '第五章')
        self.assertEqual(trajectory.chapter_ids, [1, 2, 3])
        self.assertEqual(trajectory.order, 1)

    def test_trajectory_str(self):
        """验证 __str__ 返回 f'{character.name} - {title}'"""
        trajectory = CharacterTrajectory.objects.create(
            character=self.character,
            project=self.project,
            title='踏入修仙界',
        )
        self.assertEqual(str(trajectory), '张三 - 踏入修仙界')

    def test_trajectory_details_json(self):
        """验证 details JSON 字段存储 location、power_level 等"""
        details = {
            'description': '在青云镇拜入仙门',
            'location': '青云镇',
            'emotional_state': '兴奋',
            'power_level': '筑基期',
            'key_events': ['拜师', '获得法宝'],
            'tags': ['成长', '转折'],
        }
        trajectory = CharacterTrajectory.objects.create(
            character=self.character,
            project=self.project,
            title='拜师入门',
            details=details,
        )

        refreshed = CharacterTrajectory.objects.get(pk=trajectory.pk)
        self.assertEqual(refreshed.details['location'], '青云镇')
        self.assertEqual(refreshed.details['power_level'], '筑基期')
        self.assertEqual(refreshed.details['emotional_state'], '兴奋')
        self.assertEqual(refreshed.details['key_events'], ['拜师', '获得法宝'])
        self.assertEqual(refreshed.details['tags'], ['成长', '转折'])

    def test_trajectory_cascade_delete(self):
        """删除角色时轨迹级联删除"""
        CharacterTrajectory.objects.create(
            character=self.character,
            project=self.project,
            title='轨迹1',
        )
        CharacterTrajectory.objects.create(
            character=self.character,
            project=self.project,
            title='轨迹2',
        )
        char_id = self.character.id
        self.assertEqual(CharacterTrajectory.objects.filter(character_id=char_id).count(), 2)

        self.character.delete()
        self.assertEqual(CharacterTrajectory.objects.filter(character_id=char_id).count(), 0)


class CharacterVersionScopedUniqueTest(TestCase):
    """重名唯一性按「卷版本」收窄（plan-volume-version-tree.md §5）

    唯一约束拆两条：绑定卷版本按 `(volume_version, name)`，未绑定（NULL）按
    `(project, name)` —— PostgreSQL 中 NULL 互不相等，不拆则未绑定数据失去重名校验。
    """

    def setUp(self):
        from django.contrib.auth.models import User
        from apps.project.models import ProjectList
        from apps.outline.models import Outline
        from apps.volume.tests.factory import make_volume_version

        self.user = User.objects.create_user(username='uq_user', password='pass123')
        self.project = ProjectList.objects.create(user=self.user, title='约束测试项目')
        self.outline = Outline.objects.create(
            project=self.project, version=1, content='大纲', is_locked=True,
        )
        self.vv1 = make_volume_version(self.project, self.outline, version=1)
        self.vv2 = make_volume_version(self.project, self.outline, version=2)

    def test_unbound_group_still_enforces_unique_name(self):
        """未绑定（NULL）分组：同项目重名仍报 IntegrityError"""
        Character.objects.create(project=self.project, name='张三', volume_version=None)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Character.objects.create(project=self.project, name='张三', volume_version=None)

    def test_same_name_allowed_across_versions(self):
        """不同卷版本可有同名角色（各自是独立的故事投影）"""
        Character.objects.create(project=self.project, name='张三', volume_version=self.vv1)
        Character.objects.create(project=self.project, name='张三', volume_version=self.vv2)
        self.assertEqual(
            Character.objects.filter(project=self.project, name='张三').count(), 2
        )

    def test_same_name_rejected_within_one_version(self):
        """同一卷版本内重名报 IntegrityError"""
        Character.objects.create(project=self.project, name='张三', volume_version=self.vv1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Character.objects.create(
                project=self.project, name='张三', volume_version=self.vv1
            )

    def test_bound_and_unbound_do_not_conflict(self):
        """绑定分组与未绑定分组互不干扰"""
        Character.objects.create(project=self.project, name='张三', volume_version=None)
        Character.objects.create(project=self.project, name='张三', volume_version=self.vv1)

        self.assertTrue(
            Character.objects.filter(
                project=self.project, name='张三', volume_version__isnull=True
            ).exists()
        )
        self.assertTrue(
            Character.objects.filter(
                project=self.project, name='张三', volume_version=self.vv1
            ).exists()
        )
