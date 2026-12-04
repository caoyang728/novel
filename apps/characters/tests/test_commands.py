"""
管理命令测试：`rebuild_trajectories`（章节轨迹补录 + 同步图谱 trajectory 边）

运行命令:
    python manage.py test apps.characters.tests.test_commands --keepdb
"""
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from apps.characters.models import Character, CharacterTrajectory
from apps.chapter.models import ChapterList
from apps.graph.models import GraphEdge, GraphNode
from apps.outline.models import Outline
from apps.project.models import ProjectList
from apps.volume.tests.factory import make_volume, make_volume_version


class RebuildTrajectoriesCommandTest(TestCase):
    """补录命令：命中章节创建轨迹；dry-run 不写入；补录后同步重建图谱轨迹边"""

    def setUp(self):
        self.user = User.objects.create_user(username='cmd_user', password='pass12345')
        self.project = ProjectList.objects.create(user=self.user, title='命令测试项目', genre='xuanhuan')
        self.outline = Outline.objects.create(project=self.project, version=1, content='大纲', is_locked=True)
        self.volume_version = make_volume_version(self.project, self.outline, version=1)
        self.volume = make_volume(
            self.project, self.outline, version=1,
            volume_number=1, title='第1卷', content='卷内容',
        )
        self.chapter = ChapterList.objects.create(volume=self.volume, chapter_number=1, title='第1章', content='林风登场，风起云涌。', state='normal')
        # 角色须与章节同属一个卷版本，轨迹补录才会命中（轨迹由章节派生）
        self.character = Character.objects.create(
            project=self.project, name='林风', volume_version=self.volume_version,
        )
        # 静音信号层入队，避免测试向真实 broker 投递任务
        for target in ('apps.knowledge.tasks._enqueue', 'apps.graph.tasks._enqueue'):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, *args):
        out = StringIO()
        call_command('rebuild_trajectories', '--project_id', str(self.project.pk), *args, stdout=out)
        return out.getvalue()

    def test_backfills_trajectory_and_rebuilds_edges(self):
        """命中角色的章节 → 创建轨迹；同时按角色重建图谱轨迹边"""
        GraphNode.objects.create(project=self.project, node_type='character', source_id=self.character.pk, name=self.character.name)
        output = self._run()

        self.assertEqual(CharacterTrajectory.objects.filter(project=self.project).count(), 1)
        self.assertIn('共处理 1 个章节', output)
        self.assertIn('已重建 1 个角色的图谱轨迹边', output)
        self.assertEqual(GraphEdge.objects.filter(project_id=self.project.pk, edge_type='trajectory').count(), 1)

    def test_dry_run_writes_nothing(self):
        """dry-run：不写轨迹、不建图谱边"""
        output = self._run('--dry-run')

        self.assertIn('[预览]', output)
        self.assertEqual(CharacterTrajectory.objects.filter(project=self.project).count(), 0)
        self.assertEqual(GraphEdge.objects.filter(project_id=self.project.pk, edge_type='trajectory').count(), 0)

    def test_skips_chapter_with_existing_trajectory(self):
        """已有轨迹的章节跳过，不重复补录"""
        CharacterTrajectory.objects.create(character=self.character, project=self.project, source='chapter', title='已有轨迹', chapter_ids=[self.chapter.pk])
        output = self._run()

        self.assertIn('跳过 1 个已有轨迹的章节', output)
        self.assertEqual(CharacterTrajectory.objects.filter(project=self.project).count(), 1)

    def test_no_character_matched_creates_nothing(self):
        """章节正文里没有角色名 → 不创建轨迹，也不触发边重建"""
        ChapterList.objects.filter(pk=self.chapter.pk).update(content='无人出场。')
        output = self._run()

        self.assertIn('补录了 0 条轨迹记录', output)
        self.assertNotIn('已重建', output)
        self.assertEqual(CharacterTrajectory.objects.filter(project=self.project).count(), 0)

    def test_extracts_story_time_from_events(self):
        """章节关联事件时，把故事时间与地点写进轨迹"""
        from apps.timeline.models import TimelineEvent
        TimelineEvent.objects.create(
            project=self.project, title='事件', description='描述',
            chapter=self.chapter, start_year=3, start_month=5,
            location='青云山', is_active=True,
        )
        self._run()

        trajectory = CharacterTrajectory.objects.get(project=self.project)
        self.assertEqual(trajectory.start_time, '开元3年5月')
        self.assertEqual(trajectory.details['location'], '青云山')

    def test_no_finished_chapter_returns_early(self):
        """项目下没有已写正文的章节 → 直接返回"""
        ChapterList.objects.filter(pk=self.chapter.pk).update(content='')
        output = self._run()
        self.assertIn('没有已完成的章节', output)

    def test_no_character_returns_early(self):
        """项目下没有角色 → 直接返回"""
        Character.objects.filter(pk=self.character.pk).update(is_deleted=True)
        output = self._run()
        self.assertIn('没有角色', output)
