"""级联软删除 / 恢复到顶的 service 层测试（apps/worldview/services.py）

覆盖三锚点（WorldView / Outline / VolumeVersion）的删除传播与恢复不变式：
「不存在祖先已删、后代未删」。下游（卷 / 章节 / 角色 / 时间线 / 图谱）不额外
打标，删除态 = 所属 VolumeVersion.is_deleted。
"""
from django.contrib.auth.models import User
from django.test import TestCase

from apps.project.models import ProjectList as Project
from apps.worldview.models import WorldView
from apps.outline.models import Outline
from apps.volume.models import VolumeVersion, Volume
from apps.worldview import services


def _create_user(username='svcuser'):
    return User.objects.create_user(username=username, password='p')


def _create_project(user):
    return Project.objects.create(user=user, title='测试', genre='xuanhuan', description='t')


def _create_worldview(project, version=1):
    return WorldView.objects.create(project=project, version=version, content='wv')


def _create_outline(worldview, version):
    return Outline.objects.create(
        project=worldview.project, worldview=worldview, version=version, content='outline',
    )


def _create_vv(outline, version):
    return VolumeVersion.objects.create(project=outline.project, outline=outline, version=version)


def _create_volume(vv, number=1):
    return Volume.objects.create(
        project=vv.project, volume_version=vv, volume_number=number,
        title=f'第{number}卷', summary='', content='',
    )


class SoftDeleteServiceTest(TestCase):
    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.wv = _create_worldview(self.project, version=1)

    def test_soft_delete_volume_version_marks_self_only(self):
        """删卷版本：只打标本体，下游卷保留（删除态=跟随卷版本）"""
        outline = _create_outline(self.wv, version=1)
        vv = _create_vv(outline, version=1)
        volume = _create_volume(vv)

        services.soft_delete_volume_version(vv)
        vv.refresh_from_db()
        self.assertTrue(vv.is_deleted)
        self.assertIsNotNone(vv.deleted_at)
        # 下游卷仍物理存在（跟随卷版本删除态）
        self.assertTrue(Volume.objects.filter(pk=volume.pk).exists())
        # 大纲不被打标
        outline.refresh_from_db()
        self.assertFalse(outline.is_deleted)

    def test_soft_delete_outline_cascades_volume_versions(self):
        """删大纲：打标自身 + 其下全部卷版本"""
        outline = _create_outline(self.wv, version=1)
        vv1 = _create_vv(outline, version=1)
        vv2 = _create_vv(outline, version=2)

        services.soft_delete_outline(outline)
        outline.refresh_from_db()
        vv1.refresh_from_db()
        vv2.refresh_from_db()
        self.assertTrue(outline.is_deleted)
        self.assertTrue(vv1.is_deleted)
        self.assertTrue(vv2.is_deleted)
        self.assertEqual(vv1.deleted_at, outline.deleted_at)
        # 世界观不被打标
        self.wv.refresh_from_db()
        self.assertFalse(self.wv.is_deleted)

    def test_soft_delete_worldview_cascades_all(self):
        """删世界观：打标自身 + 全部大纲（连带卷）"""
        o1 = _create_outline(self.wv, version=1)
        _create_vv(o1, version=1)
        services.soft_delete_worldview(self.wv)

        self.wv.refresh_from_db()
        o1.refresh_from_db()
        self.assertTrue(self.wv.is_deleted)
        self.assertTrue(o1.is_deleted)


class RestoreServiceTest(TestCase):
    def setUp(self):
        self.user = _create_user('svcuser2')
        self.project = _create_project(self.user)
        self.wv = _create_worldview(self.project, version=1)
        self.outline = _create_outline(self.wv, version=1)
        self.vv1 = _create_vv(self.outline, version=1)
        self.vv_other = _create_vv(self.outline, version=9)

    def _delete_all(self):
        """整体软删世界观（连带大纲/卷）到回收站"""
        services.soft_delete_worldview(self.wv)
        self.wv.refresh_from_db()
        self.outline.refresh_from_db()
        self.vv1.refresh_from_db()
        self.vv_other.refresh_from_db()

    def test_restore_volume_version_to_top_siblings_stay_deleted(self):
        """恢复叶子卷：向上清祖先链到顶，兄弟卷保持删态"""
        self._delete_all()
        services.restore_volume_version(self.vv1)

        self.vv1.refresh_from_db()
        self.outline.refresh_from_db()
        self.wv.refresh_from_db()
        self.vv_other.refresh_from_db()
        # 自身 + 祖先链恢复
        self.assertFalse(self.vv1.is_deleted)
        self.assertIsNone(self.vv1.deleted_at)
        self.assertFalse(self.outline.is_deleted)
        self.assertFalse(self.wv.is_deleted)
        # 兄弟卷保持删除态（叔伯/兄弟不管）
        self.assertTrue(self.vv_other.is_deleted)

    def test_restore_outline_down_to_volume_versions(self):
        """恢复大纲：向上到顶 + 向下其全部卷版本"""
        self._delete_all()
        services.restore_outline(self.outline)

        self.outline.refresh_from_db()
        self.wv.refresh_from_db()
        self.vv1.refresh_from_db()
        self.vv_other.refresh_from_db()
        self.assertFalse(self.outline.is_deleted)
        self.assertFalse(self.wv.is_deleted)
        self.assertFalse(self.vv1.is_deleted)
        self.assertFalse(self.vv_other.is_deleted)

    def test_restore_worldview_down_to_outlines(self):
        """恢复世界观：向下恢复全部大纲（连带卷）"""
        self._delete_all()
        services.restore_worldview(self.wv)

        self.wv.refresh_from_db()
        self.outline.refresh_from_db()
        self.vv1.refresh_from_db()
        self.vv_other.refresh_from_db()
        self.assertFalse(self.wv.is_deleted)
        self.assertIsNone(self.wv.deleted_at)
        self.assertFalse(self.outline.is_deleted)
        self.assertFalse(self.vv1.is_deleted)
        self.assertFalse(self.vv_other.is_deleted)