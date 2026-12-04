"""apps.prompt.samples 样本构建测试

重点：卷大纲取词统一走 `VolumeService.outline_text`（5.1c 口径表），
有 plan 时按 plan 派生 markdown，不再直接读 `Volume.content` 快照。
"""
from django.contrib.auth.models import User
from django.test import TestCase

from apps.outline.models import Outline
from apps.project.models import ProjectList
from apps.prompt import samples
from apps.volume.services import VolumeService
from apps.volume.tests.factory import make_volume


class VolumeSampleAccessorTest(TestCase):
    """试渲染取样走统一取词入口（有 plan 时按 plan 派生）"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='prompt_samples_user', password='testpass123',
        )
        self.project = ProjectList.objects.create(user=self.user, title='样本项目')
        self.outline = Outline.objects.create(project=self.project, content='大纲内容', version=1)
        self.volume = make_volume(
            self.project, self.outline, version=1,
            volume_number=1, title='第一卷', summary='第一卷摘要',
            content='存量快照', chapter_count=6,
        )
        VolumeService.write_volume(self.volume, plan={
            'volume_number': 1, 'title': '觉醒', 'chapter_count': 6,
            'goal': '立足',
            'acts': [{
                'act_number': 1, 'title': '穿越',
                'start_chapter_number': 1, 'end_chapter_number': 6,
                'summary': '醒来',
            }],
        })
        # 写入口已派生快照；再人为污染 content，验证取样不再直接读它
        self.volume.content = '脏快照'
        self.volume.save(update_fields=['content'])

    def test_volume_single_optimize_sample_uses_accessor(self):
        """单卷优化取样：current_content 为 plan 派生的 markdown"""
        candidates = samples._build_volume_single_optimize(self.project)
        self.assertEqual(len(candidates), 1)
        current_content = candidates[0]['variables']['current_content']
        self.assertIn('## 第1-6章：穿越', current_content)
        self.assertNotIn('脏快照', current_content)

    def test_characters_from_volume_sample_uses_accessor(self):
        """从卷生成角色取样：volume_content 为 plan 派生的 markdown"""
        candidates = samples._build_characters_from_volume(self.project)
        self.assertEqual(len(candidates), 1)
        volume_content = candidates[0]['variables']['volume_content']
        self.assertIn('## 第1-6章：穿越', volume_content)
        self.assertNotIn('脏快照', volume_content)

    def test_volume_single_generate_sample_uses_volume_summary(self):
        """单卷生成取样：volume_outline 口径为「卷概述」，与真实调用一致"""
        candidates = samples._build_volume_single(self.project)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]['variables']['volume_outline'], '第一卷摘要')
