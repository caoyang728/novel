"""
Volume 模块测试
覆盖：模型、VolumeService、API 视图
"""
import json
from datetime import timedelta
from unittest.mock import patch, MagicMock
from django.test import TestCase, TransactionTestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.project.models import ProjectList
from apps.outline.models import Outline
from apps.chapter.models import ChapterList
from apps.characters.models import Character
from apps.timeline.models import TimelineEvent
from apps.volume.models import Volume, VolumeVersion
from apps.volume.tests.factory import make_volume, make_volume_version
from apps.volume.services import (
    VolumeService, validate_plan_patch_data, validate_volume_split, StaleVolumeError,
)
from apps.volume.schemas import VOLUME_SPLIT_SCHEMA, VOLUME_STRUCTURE_SCHEMA
from apps.volume.serializers import VolumeSerializer
from utils.constants import (
    MAX_CHAPTERS_PER_STORY_ARC, MAX_CHAPTERS_PER_VOLUME, MIN_CHAPTERS_PER_SPLIT_PART,
)
from apps.volume.views import (
    ApiVolumeVersionListView,
    ApiVolumeVersionCreateView,
    ApiVolumeVersionDetailView,
    ApiVolumeVersionFinalizeView,
    ApiVolumeVersionEvaluateView,
    ApiVolumeVersionInheritView,
    ApiVolumeVersionRestoreView,
    ApiVolumeVersionPurgeView,
    ApiVolumeDeleteView,
    ApiVolumeLockView,
    ApiVolumeOutlineClearView,
    ApiVolumeOptimizeView,
    ApiVolumeGenerateView,
    ApiVolumeVersionChatView,
    ApiVolumeVersionSaveView,
    BaseVolumeAPIView,
)
from agent.llm_client import LLMResponse, ResponseFormat
from agent.parsers import ParseError

User = get_user_model()


# ========== 辅助函数 ==========

def _create_user(username='testuser'):
    return User.objects.create_user(username=username, password='testpass123')


def _create_project(user, title='测试项目'):
    return ProjectList.objects.create(user=user, title=title)


def _create_outline(project, content='测试大纲内容', version=1, is_locked=True, worldview=None):
    """创建大纲（默认已锁定：卷只能关联已锁定大纲，R5）"""
    return Outline.objects.create(
        project=project,
        content=content,
        version=version,
        is_locked=is_locked,
        worldview=worldview,
    )


def _create_volume(project, outline, version=1, volume_number=1, **kwargs):
    defaults = {
        'title': f'第{volume_number}卷',
        'summary': f'第{volume_number}卷摘要',
        'content': f'第{volume_number}卷大纲内容',
        'chapter_count': 30,
    }
    defaults.update(kwargs)
    # `version` / `outline` 保持旧口径，由工厂解析出卷版本（下游数据的版本锚点）
    return make_volume(
        project, outline, version=version,
        volume_number=volume_number,
        **defaults,
    )


# ========== 模型测试 ==========

class VolumeModelTest(TestCase):
    """Volume 模型测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_create_volume(self):
        """创建卷记录"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        self.assertEqual(vol.volume_number, 1)
        self.assertEqual(vol.title, '第1卷')
        self.assertFalse(vol.is_locked)
        # 版本号已上移到卷版本实体
        self.assertEqual(vol.volume_version.version, 1)

    def test_str_representation(self):
        """__str__ 格式"""
        vol = _create_volume(self.project, self.outline, volume_number=1, title='觉醒')
        expected = f'{self.project.title} - V1 第1卷 觉醒'
        self.assertEqual(str(vol), expected)

    def test_unique_together_constraint(self):
        """唯一约束：同一项目+版本+卷号不能重复"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        with self.assertRaises(Exception):
            _create_volume(self.project, self.outline, version=1, volume_number=1)

    def test_cascade_delete_volume_version(self):
        """删除卷版本时级联删除其卷"""
        _create_volume(self.project, self.outline)
        VolumeVersion.objects.filter(project=self.project).delete()
        self.assertEqual(Volume.objects.count(), 0)

    def test_cascade_delete_project(self):
        """删除项目时级联删除卷版本与卷（大纲为 PROTECT，需先解除卷版本引用）"""
        _create_volume(self.project, self.outline)
        VolumeVersion.objects.filter(project=self.project).delete()
        self.outline.delete()
        self.project.delete()
        self.assertEqual(Volume.objects.count(), 0)
        self.assertEqual(VolumeVersion.objects.count(), 0)

    def test_cascade_delete_outline(self):
        """删除大纲时级联删除卷版本与卷（改为 CASCADE）"""
        _create_volume(self.project, self.outline)
        self.outline.delete()
        self.assertEqual(Volume.objects.count(), 0)
        self.assertEqual(VolumeVersion.objects.count(), 0)

    def test_ordering(self):
        """排序：version + volume_number"""
        _create_volume(self.project, self.outline, version=1, volume_number=2)
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        _create_volume(self.project, self.outline, version=2, volume_number=1)
        volumes = list(Volume.objects.all())
        self.assertEqual(volumes[0].volume_number, 1)
        self.assertEqual(volumes[1].volume_number, 2)
        self.assertEqual(volumes[2].volume_version.version, 2)


# ========== VolumeService 测试 ==========

class VolumeServiceTest(TestCase):
    """VolumeService 单元测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_volume_to_dict(self):
        """volume_to_dict 转换"""
        vol = _create_volume(self.project, self.outline)
        d = VolumeService.volume_to_dict(vol)
        self.assertEqual(d['id'], vol.id)
        self.assertEqual(d['volume_number'], 1)
        self.assertEqual(d['title'], '第1卷')
        self.assertIn('summary', d)
        self.assertIn('content', d)
        self.assertIn('updated_at', d)
        # 预估区间一并下发（前端据此区分「预估」与「定稿」两种章数语义）
        self.assertIn('chapter_budget_min', d)
        self.assertIn('chapter_budget_max', d)

    def test_volume_to_dict_carries_chapter_budget(self):
        """volume_to_dict 透出 Phase 1 落库的预估区间"""
        vol = _create_volume(
            self.project, self.outline, chapter_budget_min=40, chapter_budget_max=60,
        )
        d = VolumeService.volume_to_dict(vol)
        self.assertEqual(d['chapter_budget_min'], 40)
        self.assertEqual(d['chapter_budget_max'], 60)

    def test_create_volume(self):
        """create_volume 创建记录"""
        vv = make_volume_version(self.project, self.outline, version=1)
        vol = VolumeService.create_volume(vv, {
            'volume_number': 1,
            'title': '测试卷',
            'summary': '摘要',
            'chapter_count': 20,
        })
        self.assertEqual(vol.volume_number, 1)
        self.assertEqual(vol.title, '测试卷')
        self.assertEqual(vol.project, self.project)

    def test_get_next_version_empty(self):
        """空项目返回版本号 1"""
        self.assertEqual(VolumeService.get_next_version(self.project), 1)

    def test_get_next_version(self):
        """有卷时返回最大版本号+1"""
        _create_volume(self.project, self.outline, version=2)
        self.assertEqual(VolumeService.get_next_version(self.project), 3)

    def test_get_version_volumes(self):
        """获取指定版本的卷"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        _create_volume(self.project, self.outline, version=1, volume_number=2)
        _create_volume(self.project, self.outline, version=2, volume_number=1)
        qs = VolumeService.get_version_volumes(self.project, 1)
        self.assertEqual(qs.count(), 2)

    def test_get_volumes_list(self):
        """获取卷数据列表"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        result = VolumeService.get_volumes_list(self.project, 1)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['volume_number'], 1)

    def test_is_version_locked_all_locked(self):
        """所有卷锁定时返回 True"""
        _create_volume(self.project, self.outline, version=1, is_locked=True)
        _create_volume(self.project, self.outline, version=1, volume_number=2, is_locked=True)
        self.assertTrue(VolumeService.is_version_locked(self.project, 1))

    def test_is_version_locked_partial(self):
        """部分卷锁定时返回 False"""
        _create_volume(self.project, self.outline, version=1, is_locked=True)
        _create_volume(self.project, self.outline, version=1, volume_number=2, is_locked=False)
        self.assertFalse(VolumeService.is_version_locked(self.project, 1))

    def test_is_version_locked_empty(self):
        """空版本返回 False"""
        self.assertFalse(VolumeService.is_version_locked(self.project, 99))

    def test_get_version_groups(self):
        """版本分组统计"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        _create_volume(self.project, self.outline, version=1, volume_number=2)
        groups = list(VolumeService.get_version_groups(self.project))
        self.assertEqual(len(groups), 1)
        # get_version_groups 现返回 VolumeVersion 实体（带 volume_count 注解）
        self.assertEqual(groups[0].version, 1)
        self.assertEqual(groups[0].volume_count, 2)


class VolumeServiceParseTest(TestCase):
    """VolumeService 解析方法测试"""

    def test_parse_volumes_json_list(self):
        """解析列表格式"""
        data = [{'volume_number': 1, 'title': '卷一'}]
        result, err = VolumeService.parse_volumes_json(data)
        self.assertIsNone(err)
        self.assertEqual(len(result), 1)

    def test_parse_volumes_json_string(self):
        """解析 JSON 字符串"""
        data = json.dumps([{'volume_number': 1}])
        result, err = VolumeService.parse_volumes_json(data)
        self.assertIsNone(err)
        self.assertEqual(len(result), 1)

    def test_parse_volumes_json_invalid(self):
        """无效 JSON 返回错误"""
        result, err = VolumeService.parse_volumes_json('not json')
        self.assertIsNone(result)
        self.assertIn('格式错误', err)

    def test_parse_volumes_json_empty(self):
        """空数据返回错误"""
        result, err = VolumeService.parse_volumes_json([])
        self.assertIsNone(result)
        self.assertIn('为空', err)

    def test_parse_volumes_json_none(self):
        """None 返回错误"""
        result, err = VolumeService.parse_volumes_json(None)
        self.assertIsNone(result)

    def test_parse_analysis_json_valid(self):
        """解析有效分析 JSON"""
        text = json.dumps({'volumes': [{'title': '卷一'}]})
        result = VolumeService.parse_analysis_json(text)
        self.assertEqual(len(result), 1)

    def test_parse_analysis_json_with_text(self):
        """从文本中提取 JSON"""
        text = '分析结果如下：\n{"volumes": [{"title": "卷一"}]}\n以上是分析。'
        result = VolumeService.parse_analysis_json(text)
        self.assertEqual(len(result), 1)

    def test_parse_analysis_json_invalid(self):
        """无效文本返回空列表"""
        result = VolumeService.parse_analysis_json('no json here')
        self.assertEqual(result, [])

    def test_parse_volumes_from_llm_output_json(self):
        """解析纯 JSON 输出"""
        output = json.dumps({'volumes': [{'title': '卷一'}, {'title': '卷二'}]})
        result = VolumeService.parse_volumes_from_llm_output(output)
        self.assertEqual(len(result), 2)

    def test_parse_volumes_from_llm_output_single(self):
        """解析单个卷 JSON"""
        output = json.dumps({'title': '卷一', 'chapter_count': 30})
        result = VolumeService.parse_volumes_from_llm_output(output)
        self.assertEqual(len(result), 1)

    def test_parse_volumes_from_llm_output_invalid(self):
        """无效输出返回空列表"""
        result = VolumeService.parse_volumes_from_llm_output('not valid')
        self.assertEqual(result, [])

    def test_parse_volumes_from_llm_output_json_list(self):
        """解析 JSON 数组格式"""
        output = json.dumps([{'title': '卷一', 'chapter_count': 30}, {'title': '卷二', 'chapter_count': 20}])
        result = VolumeService.parse_volumes_from_llm_output(output)
        self.assertEqual(len(result), 2)

    # ---- plan 字段级 patch 协议（E3）----

    def _plan_fixture(self):
        """一份可用的 plan 样本（深拷贝，避免用例间互相污染）"""
        return {
            'volume_number': 1,
            'title': '觉醒与立足',
            'chapter_count': 12,
            'goal': '夺回外门掌控权',
            'turning_points': ['初次交手'],
            'foreshadow_plant': [],
            'foreshadow_payoff': [],
            'acts': [
                {
                    'act_number': 1,
                    'title': '穿越',
                    'start_chapter_number': 1,
                    'end_chapter_number': 6,
                    'summary': '旧的幕概要',
                    'key_events': [{'chapters': '1-2', 'summary': '醒来'}],
                    'character_changes': [],
                    'foreshadowing': [],
                },
                {
                    'act_number': 2,
                    'title': '立足',
                    'start_chapter_number': 7,
                    'end_chapter_number': 12,
                    'summary': '第二幕概要',
                    'key_events': [],
                    'character_changes': [],
                    'foreshadowing': [],
                },
            ],
        }

    # ---- validate_plan_patch_data 测试 ----

    def test_validate_patch_data_valid(self):
        """合法 patch 结构通过校验"""
        data = {'reply': '已修改', 'patch_list': [{'path': 'acts.1.summary', 'op': 'set', 'value': 'x'}]}
        self.assertTrue(validate_plan_patch_data(data))

    def test_validate_patch_data_empty_patch_list(self):
        """本轮无修改（空 patch_list）也合法"""
        self.assertTrue(validate_plan_patch_data({'reply': '无需修改', 'patch_list': []}))

    def test_validate_patch_data_not_dict(self):
        self.assertFalse(validate_plan_patch_data([]))

    def test_validate_patch_data_patch_list_not_list(self):
        self.assertFalse(validate_plan_patch_data({'patch_list': {}}))

    def test_validate_patch_data_patch_not_dict(self):
        self.assertFalse(validate_plan_patch_data({'patch_list': ['x']}))

    def test_validate_patch_data_missing_path(self):
        self.assertFalse(validate_plan_patch_data({'patch_list': [{'op': 'set', 'value': 1}]}))

    def test_validate_patch_data_blank_path(self):
        self.assertFalse(validate_plan_patch_data({'patch_list': [{'path': '  ', 'op': 'set', 'value': 1}]}))

    def test_validate_patch_data_unknown_op(self):
        self.assertFalse(validate_plan_patch_data(
            {'patch_list': [{'path': 'title', 'op': '压扁', 'value': 1}]}
        ))

    def test_validate_patch_data_set_without_value(self):
        self.assertFalse(validate_plan_patch_data({'patch_list': [{'path': 'title', 'op': 'set'}]}))

    def test_validate_patch_data_remove_without_value(self):
        """remove 不需要 value"""
        self.assertTrue(validate_plan_patch_data(
            {'patch_list': [{'path': 'turning_points.1', 'op': 'remove'}]}
        ))

    def test_validate_patch_data_bad_target_volume(self):
        self.assertFalse(validate_plan_patch_data(
            {'patch_list': [{'path': 'title', 'op': 'set', 'value': 'x', 'target_volume_number': '2'}]}
        ))

    def test_validate_patch_data_bad_top_target_volume(self):
        self.assertFalse(validate_plan_patch_data(
            {'patch_list': [], 'target_volume_number': '2'}
        ))

    def test_validate_patch_data_bad_reply(self):
        self.assertFalse(validate_plan_patch_data({'reply': 1, 'patch_list': []}))

    # ---- split_patches_by_volume 测试 ----

    def test_split_patches_default_volume(self):
        """未标注 target_volume_number 的 patch 归当前卷，且剔除该键"""
        grouped = VolumeService.split_patches_by_volume(
            [{'path': 'title', 'op': 'set', 'value': 'x'}], 1
        )
        self.assertEqual(list(grouped), [1])
        self.assertNotIn('target_volume_number', grouped[1][0])

    def test_split_patches_by_target(self):
        """显式标注 target_volume_number 的 patch 归目标卷"""
        grouped = VolumeService.split_patches_by_volume([
            {'path': 'acts.1.summary', 'op': 'set', 'value': 'a'},
            {'path': 'acts.1.summary', 'op': 'set', 'value': 'b', 'target_volume_number': 2},
        ], 1)
        self.assertEqual(set(grouped), {1, 2})
        self.assertEqual(len(grouped[1]), 1)
        self.assertEqual(len(grouped[2]), 1)
        self.assertNotIn('target_volume_number', grouped[2][0])

    def test_split_patches_skips_invalid(self):
        """非对象 patch / 无默认卷号时跳过"""
        self.assertEqual(VolumeService.split_patches_by_volume(['x', {'path': 'title'}], None), {})

    def test_split_patches_empty(self):
        self.assertEqual(VolumeService.split_patches_by_volume([], 1), {})

    def test_split_patches_none(self):
        self.assertEqual(VolumeService.split_patches_by_volume(None, 1), {})

    # ---- apply_plan_patches 测试 ----

    def test_apply_plan_patches_empty(self):
        """空 patch_list 时 plan 原样返回"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [])
        self.assertEqual(result['edits_applied'], 0)
        self.assertEqual(result['edits_total'], 0)
        self.assertEqual(result['new_plan']['acts'][0]['summary'], '旧的幕概要')

    def test_apply_plan_patches_set_act_field(self):
        """set 幕内字段（数组下标从 1 开始）"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.1.summary', 'op': 'set', 'value': '新的幕概要'},
        ])
        self.assertEqual(result['edits_applied'], 1)
        self.assertEqual(result['new_plan']['acts'][0]['summary'], '新的幕概要')
        self.assertEqual(result['edits_summary'][0]['type'], 'set')

    def test_apply_plan_patches_set_top_field(self):
        """set 卷级字段"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'goal', 'op': 'set', 'value': '夺回家族'},
        ])
        self.assertEqual(result['new_plan']['goal'], '夺回家族')

    def test_apply_plan_patches_set_array_index(self):
        """set 数组元素（1 起下标）"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'turning_points.1', 'op': 'set', 'value': '改后的转折'},
        ])
        self.assertEqual(result['new_plan']['turning_points'], ['改后的转折'])

    def test_apply_plan_patches_set_creates_missing_field(self):
        """set 幕内不存在的白名单字段时创建该字段"""
        plan = self._plan_fixture()
        plan['acts'][0].pop('character_changes')
        result = VolumeService.apply_plan_patches(plan, [
            {'path': 'acts.1.character_changes', 'op': 'set',
             'value': [{'name': '林辰', 'change': '从迷茫到适应'}]},
        ])
        self.assertEqual(result['edits_applied'], 1)
        self.assertEqual(result['new_plan']['acts'][0]['character_changes'][0]['name'], '林辰')

    def test_apply_plan_patches_add_new_act(self):
        """add 到 acts 数组末尾"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts', 'op': 'add',
             'value': {'title': '第三幕', 'start_chapter_number': 13, 'end_chapter_number': 15}},
        ])
        self.assertEqual(result['edits_applied'], 1)
        self.assertEqual(len(result['new_plan']['acts']), 3)

    def test_apply_plan_patches_add_dash_path(self):
        """add 时 `acts.-` 与 `acts` 等价"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.-', 'op': 'add', 'value': {'title': '第三幕'}},
        ])
        self.assertEqual(len(result['new_plan']['acts']), 3)

    def test_apply_plan_patches_add_key_event(self):
        """add 到幕内数组字段"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.2.key_events', 'op': 'add',
             'value': {'chapters': '7-8', 'summary': '立威'}},
        ])
        self.assertEqual(len(result['new_plan']['acts'][1]['key_events']), 1)

    def test_apply_plan_patches_add_creates_missing_array(self):
        """add 到不存在的数组字段时自动建数组"""
        plan = self._plan_fixture()
        plan['acts'][1].pop('character_changes')
        result = VolumeService.apply_plan_patches(plan, [
            {'path': 'acts.2.character_changes', 'op': 'add',
             'value': {'name': '林辰', 'change': '立足'}},
        ])
        self.assertEqual(result['edits_applied'], 1)
        self.assertEqual(len(result['new_plan']['acts'][1]['character_changes']), 1)

    def test_apply_plan_patches_remove_element(self):
        """remove 数组元素"""
        plan = self._plan_fixture()
        plan['acts'][0]['key_events'] = [
            {'chapters': '1-2', 'summary': 'a'},
            {'chapters': '3-4', 'summary': 'b'},
        ]
        result = VolumeService.apply_plan_patches(plan, [
            {'path': 'acts.1.key_events.1', 'op': 'remove'},
        ])
        self.assertEqual(len(result['new_plan']['acts'][0]['key_events']), 1)
        self.assertEqual(result['new_plan']['acts'][0]['key_events'][0]['summary'], 'b')

    def test_apply_plan_patches_remove_field(self):
        """remove 卷级字段"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'goal', 'op': 'remove'},
        ])
        self.assertEqual(result['edits_applied'], 1)
        self.assertNotIn('goal', result['new_plan'])

    def test_apply_plan_patches_remove_missing_field(self):
        """remove 不存在的字段时该条失败"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'end_state', 'op': 'remove'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertEqual(result['edits_summary'][0]['type'], 'failed')

    def test_apply_plan_patches_unknown_top_field(self):
        """顶层字段不在白名单内"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'villain', 'op': 'set', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('未知字段', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_unknown_act_field(self):
        """幕内字段不在白名单内"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.1.mood', 'op': 'set', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('幕内未知字段', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_index_out_of_range(self):
        """数组下标越界"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.9.summary', 'op': 'set', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('越界', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_invalid_op(self):
        """不支持的操作"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'title', 'op': '压扁', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('不支持的操作', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_not_dict(self):
        """patch 不是对象"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), ['x'])
        self.assertEqual(result['edits_applied'], 0)
        self.assertEqual(result['edits_total'], 1)
        self.assertEqual(result['edits_summary'][0]['type'], 'failed')

    def test_apply_plan_patches_empty_path(self):
        """空路径被拒"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': '  ', 'op': 'set', 'value': 1},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('路径为空', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_list_needs_index(self):
        """数组必须用下标定位"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.first.summary', 'op': 'set', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('下标', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_missing_nested_field(self):
        """路径中途字段不存在"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.1.key_events.1.nonexist.deeper', 'op': 'set', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('字段不存在', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_add_on_non_list(self):
        """对非数组字段做 add"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'title', 'op': 'add', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('不是数组', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_add_wrong_path_on_list(self):
        """对数组元素路径做 add（应指向数组本身）"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts.1', 'op': 'add', 'value': {}},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertIn('指向数组本身', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_shape_invalid_rolls_back_one(self):
        """使结构非法的 patch 只回滚该条，其余照常生效"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'turning_points', 'op': 'set', 'value': '不是数组'},
            {'path': 'title', 'op': 'set', 'value': '新卷名'},
        ])
        self.assertEqual(result['edits_applied'], 1)
        self.assertEqual(result['edits_total'], 2)
        self.assertIsInstance(result['new_plan']['turning_points'], list)
        self.assertEqual(result['new_plan']['title'], '新卷名')

    def test_apply_plan_patches_cannot_clear_acts(self):
        """幕列表不能被 patch 清空"""
        result = VolumeService.apply_plan_patches(self._plan_fixture(), [
            {'path': 'acts', 'op': 'set', 'value': []},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertEqual(len(result['new_plan']['acts']), 2)
        self.assertIn('幕列表不能清空', result['edits_summary'][0]['reason'])

    def test_apply_plan_patches_on_empty_plan(self):
        """空 plan 上应用 patch 时因缺少字段而失败（存量 Markdown 卷）"""
        result = VolumeService.apply_plan_patches({}, [
            {'path': 'acts.1.summary', 'op': 'set', 'value': 'x'},
        ])
        self.assertEqual(result['edits_applied'], 0)
        self.assertEqual(result['new_plan'], {})

    # ---- validate_plan_shape 测试 ----

    def test_validate_plan_shape_valid(self):
        valid, error = VolumeService.validate_plan_shape(self._plan_fixture())
        self.assertTrue(valid)
        self.assertIsNone(error)

    def test_validate_plan_shape_not_dict(self):
        valid, error = VolumeService.validate_plan_shape([])
        self.assertFalse(valid)
        self.assertIn('不是对象', error)

    def test_validate_plan_shape_list_field_not_list(self):
        valid, error = VolumeService.validate_plan_shape({'acts': 'x'})
        self.assertFalse(valid)
        self.assertIn('不是数组', error)

    def test_validate_plan_shape_act_not_dict(self):
        valid, error = VolumeService.validate_plan_shape({'acts': ['x']})
        self.assertFalse(valid)
        self.assertIn('幕不是对象', error)

    def test_validate_plan_shape_act_start_not_int(self):
        valid, error = VolumeService.validate_plan_shape(
            {'acts': [{'start_chapter_number': '一'}]}
        )
        self.assertFalse(valid)
        self.assertIn('起始章号不是整数', error)

    def test_validate_plan_shape_act_end_not_int(self):
        valid, error = VolumeService.validate_plan_shape(
            {'acts': [{'end_chapter_number': None, 'start_chapter_number': 1}]}
        )
        self.assertTrue(valid)  # end 为 None 视为缺省，不报错
        self.assertIsNone(error)

    def test_validate_plan_shape_act_range_reversed(self):
        valid, error = VolumeService.validate_plan_shape(
            {'acts': [{'start_chapter_number': 10, 'end_chapter_number': 3}]}
        )
        self.assertFalse(valid)
        self.assertIn('倒挂', error)

    def test_validate_plan_shape_act_end_bad_type(self):
        valid, error = VolumeService.validate_plan_shape(
            {'acts': [{'start_chapter_number': 1, 'end_chapter_number': '六'}]}
        )
        self.assertFalse(valid)
        self.assertIn('结束章号不是整数', error)

    # ---- normalize_plan / render_plan_markdown 测试 ----

    def test_normalize_plan_renumbers_acts(self):
        """重排幕序号并从 1 开始"""
        normalized = VolumeService.normalize_plan({
            'volume_number': 1,
            'acts': [{'title': '甲', 'summary': 'a'}, {'title': '乙', 'summary': 'b'}],
        })
        self.assertEqual([act['act_number'] for act in normalized['acts']], [1, 2])

    def test_normalize_plan_fills_act_defaults(self):
        """幕缺失 title / summary 时补空串，非数组字段归零"""
        normalized = VolumeService.normalize_plan({
            'volume_number': 3,
            'acts': [{'key_events': '不是数组'}],
        })
        act = normalized['acts'][0]
        self.assertEqual(act['title'], '')
        self.assertEqual(act['summary'], '')
        self.assertEqual(act['key_events'], [])

    def test_normalize_plan_skips_non_dict_act(self):
        """非对象的幕被剔除"""
        normalized = VolumeService.normalize_plan({'acts': ['x', {'title': '甲'}]})
        self.assertEqual(len(normalized['acts']), 1)

    def test_normalize_plan_fills_foreshadow_ids(self):
        """幕内伏笔自动补稳定 id"""
        normalized = VolumeService.normalize_plan({
            'volume_number': 2,
            'acts': [{'title': '甲', 'foreshadowing': [{'content': '伏笔一'}, {'content': '伏笔二'}]}],
        })
        ids = [item['id'] for item in normalized['acts'][0]['foreshadowing']]
        self.assertEqual(ids, ['v2-a1-f1', 'v2-a1-f2'])

    def test_normalize_plan_keeps_existing_foreshadow_id(self):
        """已有 id 不被覆盖"""
        normalized = VolumeService.normalize_plan({
            'volume_number': 2,
            'acts': [{'foreshadowing': [{'content': 'x', 'id': 'custom'}]}],
        })
        self.assertEqual(normalized['acts'][0]['foreshadowing'][0]['id'], 'custom')

    def test_normalize_plan_not_dict(self):
        """非对象输入退化为空 plan"""
        self.assertEqual(VolumeService.normalize_plan('x'), {})

    def test_normalize_plan_without_acts(self):
        """没有 acts 时不补伏笔 id"""
        normalized = VolumeService.normalize_plan({'volume_number': 1})
        self.assertEqual(normalized, {'volume_number': 1})

    def test_render_plan_markdown_empty(self):
        """空 plan 渲染为空串"""
        self.assertEqual(VolumeService.render_plan_markdown({}), '')
        self.assertEqual(VolumeService.render_plan_markdown(None), '')

    def test_render_plan_markdown_full(self):
        """完整 plan 渲染出标题 / 章节范围 / 幕与伏笔"""
        plan = self._plan_fixture()
        plan.update({
            'conflict': '与长老会冲突',
            'arc': '从迷茫到坚定',
            'end_state': ['已掌控外门'],
            'foreshadow_plant': [{'content': '穿越非偶然', 'payoff_volume': 3, 'payoff_act': 2}],
            'foreshadow_payoff': [{'content': '旧伤来源', 'planted_volume': 1}],
        })
        plan['acts'][0]['foreshadowing'] = [
            {'content': '玉佩的来历', 'payoff_hint': '计划第3幕回收'},
        ]
        plan['acts'][0]['character_changes'] = [{'name': '林辰', 'change': '觉醒'}]
        markdown = VolumeService.render_plan_markdown(plan)
        self.assertIn('# 第1卷 觉醒与立足', markdown)
        self.assertIn('- 章节范围：第1章至第12章（共12章）', markdown)
        self.assertIn('- 核心目标：夺回外门掌控权', markdown)
        self.assertIn('- 主要冲突：与长老会冲突', markdown)
        self.assertIn('- 角色弧光：从迷茫到坚定', markdown)
        self.assertIn('- 卷末状态：', markdown)
        self.assertIn('  - 已掌控外门', markdown)
        self.assertIn('**卷级转折**：', markdown)
        self.assertIn('**本卷埋设伏笔**：', markdown)
        self.assertIn('（第3卷第2幕）', markdown)
        self.assertIn('**本卷回收伏笔**：', markdown)
        self.assertIn('（第1卷）', markdown)
        self.assertIn('## 第1-6章：穿越', markdown)
        self.assertIn('## 第7-12章：立足', markdown)
        self.assertIn('- 第1-2章：醒来', markdown)
        self.assertIn('- 林辰：觉醒', markdown)
        self.assertIn('- 玉佩的来历（计划第3幕回收）', markdown)

    def test_render_plan_markdown_act_without_range(self):
        """幕缺少章节范围时用幕标题兜底"""
        markdown = VolumeService.render_plan_markdown({
            'volume_number': 1,
            'title': '卷名',
            'acts': [{'act_number': 1, 'title': '无名幕'}],
        })
        self.assertIn('## 无名幕', markdown)

    def test_render_plan_markdown_act_without_title(self):
        """幕缺少标题时用「第N幕」兜底"""
        markdown = VolumeService.render_plan_markdown({
            'volume_number': 1,
            'acts': [{'act_number': 2, 'start_chapter_number': 5, 'end_chapter_number': 9}],
        })
        self.assertIn('## 第5-9章：第2幕', markdown)

    def test_render_plan_markdown_without_volume_number(self):
        """无卷号时只用卷名作标题"""
        markdown = VolumeService.render_plan_markdown({'title': '无号卷'})
        self.assertIn('# 无号卷', markdown)

    # ---- 卷末状态（字符串数组）渲染 ----

    def test_render_plan_markdown_scalar_list_as_sub_items(self):
        """多条卷末状态渲染为父项 + 子项，不出现 Python repr"""
        markdown = VolumeService.render_plan_markdown({
            'volume_number': 2,
            'title': '整军经武',
            'end_state': ['绣衣府已运转', '黄皓被抄家处死'],
            'acts': [],
        })
        self.assertIn('- 卷末状态：', markdown)
        self.assertIn('  - 绣衣府已运转', markdown)
        self.assertIn('  - 黄皓被抄家处死', markdown)
        self.assertNotIn("['", markdown)

    def test_normalize_plan_normalizes_end_state_to_list(self):
        """end_state 单串 / 数组统一归一为字符串数组"""
        self.assertEqual(
            VolumeService.normalize_plan({'end_state': '已掌控外门'})['end_state'],
            ['已掌控外门'],
        )
        self.assertEqual(
            VolumeService.normalize_plan({'end_state': '第一条\n第二条'})['end_state'],
            ['第一条', '第二条'],
        )
        self.assertEqual(
            VolumeService.normalize_plan({'end_state': [' 甲 ', '乙']})['end_state'],
            ['甲', '乙'],
        )

    def test_normalize_plan_skips_absent_end_state(self):
        """end_state 键不存在时不凭空补键；存在但为空时归零为数组"""
        self.assertNotIn('end_state', VolumeService.normalize_plan({'volume_number': 1}))
        self.assertEqual(
            VolumeService.normalize_plan({'end_state': ''})['end_state'], []
        )


class VolumePlanVolumeAwareTest(TestCase):
    """plan 与 Volume 关联部分：章节范围推算 / 归一化 / 序列化器派生快照（E2）"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_expected_chapter_range_first_volume(self):
        """首卷从第 1 章开始"""
        vol = _create_volume(self.project, self.outline, volume_number=1, chapter_count=20)
        self.assertEqual(VolumeService.expected_chapter_range(vol), (1, 20))

    def test_expected_chapter_range_second_volume(self):
        """后续卷起始章号 = 前序卷章节数之和 + 1"""
        _create_volume(self.project, self.outline, volume_number=1, chapter_count=20)
        vol2 = _create_volume(self.project, self.outline, volume_number=2, chapter_count=15)
        self.assertEqual(VolumeService.expected_chapter_range(vol2), (21, 35))

    def test_expected_chapter_range_zero_count_falls_back_to_one(self):
        """chapter_count 为 0 时至少占 1 章，避免范围倒挂"""
        vol = _create_volume(self.project, self.outline, volume_number=1, chapter_count=0)
        self.assertEqual(VolumeService.expected_chapter_range(vol), (1, 1))

    def test_normalize_plan_fills_from_volume(self):
        """归一化时用 Volume 字段补卷号 / 卷名 / 章节数"""
        vol = _create_volume(
            self.project, self.outline, volume_number=2,
            title='北境争锋', chapter_count=18,
        )
        normalized = VolumeService.normalize_plan({'goal': '立足北境'}, vol)
        self.assertEqual(normalized['volume_number'], 2)
        self.assertEqual(normalized['title'], '北境争锋')
        self.assertEqual(normalized['chapter_count'], 18)

    def test_normalize_plan_keeps_explicit_values(self):
        """plan 自带的卷号 / 卷名优先于 Volume 字段"""
        vol = _create_volume(self.project, self.outline, volume_number=2, title='北境争锋')
        normalized = VolumeService.normalize_plan(
            {'volume_number': 5, 'title': '自定义卷名'}, vol
        )
        self.assertEqual(normalized['volume_number'], 5)
        self.assertEqual(normalized['title'], '自定义卷名')

    def test_normalize_plan_skips_chapter_count_when_volume_empty(self):
        """Volume.chapter_count 为 0 时不写入 chapter_count"""
        vol = _create_volume(self.project, self.outline, volume_number=1, chapter_count=0)
        normalized = VolumeService.normalize_plan({'goal': 'x'}, vol)
        self.assertNotIn('chapter_count', normalized)

    def test_normalize_plan_warns_on_act_out_of_bounds(self):
        """幕章节数越界仅告警，不阻断归一化"""
        vol = _create_volume(self.project, self.outline, volume_number=1, chapter_count=30)
        normalized = VolumeService.normalize_plan({
            'acts': [
                {'title': '太短', 'start_chapter_number': 1, 'end_chapter_number': 2},
                {'title': '太长', 'start_chapter_number': 3, 'end_chapter_number': 30},
            ],
        }, vol)
        self.assertEqual(len(normalized['acts']), 2)

    def test_normalize_plan_warns_on_act_missing_range(self):
        """幕缺少章节范围时告警并保留该幕"""
        vol = _create_volume(self.project, self.outline, volume_number=1, chapter_count=30)
        normalized = VolumeService.normalize_plan({'acts': [{'title': '无范围'}]}, vol)
        self.assertEqual(len(normalized['acts']), 1)

    def test_normalize_plan_warns_on_range_mismatch(self):
        """幕首尾章号与全书统一编号不一致时告警（不修改数据）"""
        vol = _create_volume(self.project, self.outline, volume_number=1, chapter_count=10)
        normalized = VolumeService.normalize_plan({
            'acts': [{'title': '甲', 'start_chapter_number': 5, 'end_chapter_number': 9}],
        }, vol)
        self.assertEqual(normalized['acts'][0]['start_chapter_number'], 5)

    def test_serializer_derives_content_from_plan(self):
        """提交 plan 时 content 由 plan 渲染派生"""
        plan = {
            'volume_number': 1,
            'title': '觉醒',
            'chapter_count': 6,
            'goal': '立足',
            'acts': [{
                'act_number': 1, 'title': '穿越',
                'start_chapter_number': 1, 'end_chapter_number': 6,
                'summary': '醒来', 'key_events': [], 'character_changes': [],
                'foreshadowing': [],
            }],
        }
        vol = VolumeService.create_volume(
            make_volume_version(self.project, self.outline, version=1), {
                'volume_number': 1,
                'title': '觉醒',
                'chapter_count': 6,
                'content': '这段提交内容会被 plan 派生覆盖',
                'plan': plan,
            })
        self.assertEqual(vol.plan['acts'][0]['title'], '穿越')
        self.assertIn('# 第1卷 觉醒', vol.content)
        self.assertIn('## 第1-6章：穿越', vol.content)

    def test_serializer_ignores_content_when_plan_exists(self):
        """已有 plan 时忽略提交的 content，快照仍由原 plan 派生（R9）"""
        plan = {
            'volume_number': 1,
            'title': '觉醒',
            'chapter_count': 6,
            'acts': [{
                'act_number': 1, 'title': '穿越',
                'start_chapter_number': 1, 'end_chapter_number': 6,
                'summary': '醒来',
            }],
        }
        vol = _create_volume(
            self.project, self.outline, volume_number=1,
            title='觉醒', chapter_count=6, plan=plan, content='旧快照',
        )
        updated = VolumeService.update_volume(vol, {
            'volume_number': 1,
            'title': '觉醒',
            'chapter_count': 6,
            'content': '用户手改的内容',
        })
        self.assertEqual(updated.plan, plan)
        self.assertIn('## 第1-6章：穿越', updated.content)
        self.assertNotIn('用户手改的内容', updated.content)

    def test_serializer_keeps_content_for_legacy_volume(self):
        """存量 Markdown 卷（无 plan）：`content` 不接受写入，原快照保持不变"""
        vol = _create_volume(self.project, self.outline, volume_number=1, content='旧内容')
        updated = VolumeService.update_volume(vol, {
            'volume_number': 1,
            'title': '第1卷',
            'chapter_count': 30,
            'content': '新内容',
        })
        self.assertEqual(updated.content, '旧内容')
        self.assertEqual(updated.plan, {})


class VolumeWriteEntryTest(TestCase):
    """VolumeService.write_volume —— 卷内容唯一写入口（D9 / R9 / D7 / D8）"""

    def setUp(self):
        self.user = _create_user('volume_write_entry_user')
        self.project = _create_project(self.user, '写入口项目')
        self.outline = _create_outline(self.project)

    @staticmethod
    def _plan(**overrides):
        plan = {
            'volume_number': 1,
            'title': '觉醒',
            'chapter_count': 6,
            'goal': '立足',
            'acts': [{
                'act_number': 1, 'title': '穿越',
                'start_chapter_number': 1, 'end_chapter_number': 6,
                'summary': '醒来',
            }],
        }
        plan.update(overrides)
        return plan

    def test_write_volume_derives_content(self):
        """传 plan → content 与 render_plan_markdown 完全一致，旧快照被替换"""
        vol = _create_volume(self.project, self.outline, volume_number=1, content='旧快照')
        VolumeService.write_volume(vol, plan=self._plan())
        vol.refresh_from_db()
        self.assertEqual(vol.content, VolumeService.render_plan_markdown(vol.plan))
        self.assertIn('## 第1-6章：穿越', vol.content)
        self.assertNotIn('旧快照', vol.content)

    def test_write_volume_rejects_content(self):
        """签名不接受 content：传了直接 TypeError（R9 的代码级保证）"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        with self.assertRaises(TypeError):
            VolumeService.write_volume(vol, plan=self._plan(), content='手改内容')

    def test_write_volume_syncs_volume_meta(self):
        """D7：plan.title / chapter_count 单向同步回 Volume（投影关系）"""
        vol = _create_volume(self.project, self.outline, volume_number=1,
                             title='第1卷', chapter_count=30)
        VolumeService.write_volume(vol, plan=self._plan(title='觉醒', chapter_count=6))
        vol.refresh_from_db()
        self.assertEqual(vol.title, '觉醒')
        self.assertEqual(vol.chapter_count, 6)
        self.assertEqual(vol.plan['title'], '觉醒')

    def test_write_volume_scalar_overrides_plan(self):
        """显式提交的 title / chapter_count 强制覆盖 plan 内旧值（D7）"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan(), title='新卷名', chapter_count=9)
        vol.refresh_from_db()
        self.assertEqual(vol.plan['title'], '新卷名')
        self.assertEqual(vol.plan['chapter_count'], 9)
        self.assertEqual(vol.title, '新卷名')
        self.assertEqual(vol.chapter_count, 9)

    def test_write_volume_scalar_merges_into_existing_plan(self):
        """已有 plan 时单独改标量：并入 plan 并重渲染快照，避免投影分叉"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan())
        before = vol.content
        VolumeService.write_volume(vol, chapter_count=12)
        vol.refresh_from_db()
        self.assertEqual(vol.chapter_count, 12)
        self.assertEqual(vol.plan['chapter_count'], 12)
        self.assertNotEqual(vol.content, before)

    def test_write_volume_clears_outline(self):
        """plan={} → plan / content 归零，卷级标量与 summary 保留"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan())
        VolumeService.write_volume(vol, plan={})
        vol.refresh_from_db()
        self.assertEqual(vol.plan, {})
        self.assertEqual(vol.content, '')
        self.assertEqual(vol.title, '觉醒')
        self.assertEqual(vol.summary, '第1卷摘要')

    def test_write_volume_clear_with_scalars_stays_cleared(self):
        """plan={} 且同时提交卷级标量：仍按整卷清空处理，不得渲染出幽灵卷头

        回归：写入前若把 title / chapter_count 并入空 plan，`base` 由空转非空，
        会渲染成「# 第N卷 标题」这种只有卷头的假大纲 —— 清空后的卷在任意一次
        整版保存（如删除别的卷）后又会变回「有内容」，并因此丢掉「AI 生成卷大纲」入口。
        """
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan())
        VolumeService.write_volume(vol, plan={}, title='新卷名', chapter_count=9)
        vol.refresh_from_db()
        self.assertEqual(vol.plan, {})
        self.assertEqual(vol.content, '')
        # 显式提交的标量仍按 D7 落到标量字段（但不进 plan）
        self.assertEqual(vol.title, '新卷名')
        self.assertEqual(vol.chapter_count, 9)

    def test_save_version_overwrite_keeps_cleared_volume_empty(self):
        """整版覆盖保存（删除别的卷走这条路径）不得把已清空的卷重新渲染出卷头"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan())
        VolumeService.write_volume(vol, plan={})

        version = make_volume_version(self.project, self.outline, 1)
        ok, err = VolumeService.save_version_overwrite(version, [{
            'id': vol.pk,
            'volume_number': 1,
            'title': '觉醒',
            'summary': '第1卷摘要',
            'chapter_count': 30,
            'plan': {},
        }])
        self.assertTrue(ok, err)
        vol.refresh_from_db()
        self.assertEqual(vol.plan, {})
        self.assertEqual(vol.content, '')

    def test_write_volume_legacy_volume_keeps_content(self):
        """存量无 plan 卷：只改标量不动 content，plan 仍为空"""
        vol = _create_volume(self.project, self.outline, volume_number=1, content='存量大纲')
        VolumeService.write_volume(vol, title='改名', summary='新摘要')
        vol.refresh_from_db()
        self.assertEqual(vol.content, '存量大纲')
        self.assertEqual(vol.plan, {})
        self.assertEqual(vol.title, '改名')
        self.assertEqual(vol.summary, '新摘要')

    def test_write_volume_stale_updated_at(self):
        """D8：expected_updated_at 不匹配抛 StaleVolumeError"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        with self.assertRaises(StaleVolumeError):
            VolumeService.write_volume(
                vol, plan=self._plan(), expected_updated_at='2000-01-01 00:00:00',
            )
        vol.refresh_from_db()
        self.assertEqual(vol.plan, {})

    def test_write_volume_accepts_matching_updated_at(self):
        """D8：expected_updated_at 与库中值一致时正常写入"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        stamp = VolumeService.volume_to_dict(vol)['updated_at']
        VolumeService.write_volume(vol, plan=self._plan(), expected_updated_at=stamp)
        vol.refresh_from_db()
        self.assertEqual(vol.plan['title'], '觉醒')

    def test_write_volume_minute_precision_not_stale(self):
        """D8：分钟精度时间戳（前端旧口径）也能匹配上（按调用方精度比对）"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        minute_stamp = vol.updated_at.strftime('%Y-%m-%d %H:%M')
        VolumeService.write_volume(vol, plan=self._plan(), expected_updated_at=minute_stamp)
        vol.refresh_from_db()
        self.assertTrue(vol.plan)

    def test_write_volume_without_expected_updated_at(self):
        """D8：不传 expected_updated_at 视为不加锁"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan())
        vol.refresh_from_db()
        self.assertTrue(vol.plan)

    def test_write_volume_noop_keeps_updated_at(self):
        """不提交任何字段时不做无意义 save（updated_at 不变）"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        before = vol.updated_at
        VolumeService.write_volume(vol)
        vol.refresh_from_db()
        self.assertEqual(vol.updated_at, before)

    def test_write_volume_accepts_datetime_stamp(self):
        """D8：expected_updated_at 也接受 datetime 对象"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan(), expected_updated_at=vol.updated_at)
        vol.refresh_from_db()
        self.assertTrue(vol.plan)


class VolumeOutlineTextTest(TestCase):
    """VolumeService.outline_text —— 统一取词入口（D2 / 5.1c / RV14）"""

    def setUp(self):
        self.user = _create_user('volume_outline_text_user')
        self.project = _create_project(self.user, '取词项目')
        self.outline = _create_outline(self.project)

    @staticmethod
    def _plan(**overrides):
        plan = {
            'volume_number': 1,
            'title': '觉醒',
            'chapter_count': 6,
            'goal': '立足',
            'acts': [{
                'act_number': 1, 'title': '穿越',
                'start_chapter_number': 1, 'end_chapter_number': 6,
                'summary': '醒来',
            }],
        }
        plan.update(overrides)
        return plan

    def test_outline_text_prefers_plan_markdown(self):
        """有 plan：markdown 口径复用 render_plan_markdown，不读 content 快照"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan())
        # 人为写入脏快照，证明取词走 plan 派生而非直接读 content
        vol.content = '脏快照'
        vol.save(update_fields=['content'])
        self.assertEqual(
            VolumeService.outline_text(vol),
            VolumeService.render_plan_markdown(vol.plan),
        )
        self.assertNotIn('脏快照', VolumeService.outline_text(vol))

    def test_outline_text_json_is_compact(self):
        """json 口径：紧凑分隔符（无缩进 / 无多余空格）"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(vol, plan=self._plan())
        text = VolumeService.outline_text(vol, fmt='json')
        self.assertEqual(json.loads(text), json.loads(json.dumps(vol.plan)))
        self.assertNotIn(', ', text)
        self.assertNotIn('\n', text)

    def test_outline_text_falls_back_to_content(self):
        """存量卷（无 plan）：回落 content"""
        vol = _create_volume(self.project, self.outline, volume_number=1,
                             content='存量 Markdown 大纲')
        self.assertEqual(VolumeService.outline_text(vol), '存量 Markdown 大纲')

    def test_outline_text_falls_back_to_summary(self):
        """plan / content 皆空：回落 summary"""
        vol = _create_volume(self.project, self.outline, volume_number=1,
                             content='', summary='仅摘要')
        self.assertEqual(VolumeService.outline_text(vol), '仅摘要')

    def test_outline_text_empty(self):
        """plan / content / summary 皆空：返回空串"""
        vol = _create_volume(self.project, self.outline, volume_number=1,
                             content='', summary='')
        self.assertEqual(VolumeService.outline_text(vol), '')

    def test_outline_text_json_fallback_wraps_content(self):
        """无 plan 的 json 口径：包一层 {'content': ...}，保证调用方可 JSON 解析"""
        vol = _create_volume(self.project, self.outline, volume_number=1,
                             content='存量大纲', summary='摘要')
        self.assertEqual(
            json.loads(VolumeService.outline_text(vol, fmt='json')),
            {'content': '存量大纲'},
        )

    def test_previous_volume_context_uses_markdown(self):
        """RV14：前情提要走取词入口，有 plan 时为 markdown 而非 JSON"""
        prev = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(prev, plan=self._plan())
        context = BaseVolumeAPIView.format_previous_volume_context(prev)
        self.assertIn('前情提要：第1卷「觉醒」', context)
        self.assertIn('## 第1-6章：穿越', context)
        self.assertNotIn('{"', context)

    def test_previous_volume_context_truncates_markdown_not_json(self):
        """RV14：500 字截断落在 markdown 上，不产出半截非法 JSON"""
        prev = _create_volume(self.project, self.outline, volume_number=1)
        VolumeService.write_volume(prev, plan=self._plan(goal='目' * 800))
        context = BaseVolumeAPIView.format_previous_volume_context(prev)
        excerpt = context.split('内容节选：', 1)[1]
        self.assertEqual(len(excerpt), 500)
        self.assertFalse(excerpt.startswith('{'))
        self.assertNotIn('"goal"', excerpt)


class VolumeServiceValidateTest(TestCase):
    """VolumeService 结构校验测试"""

    def test_validate_empty(self):
        """空列表校验失败"""
        result = VolumeService.validate_structure([])
        self.assertFalse(result['valid'])
        self.assertIn('卷列表为空', result['errors'][0])

    def test_validate_missing_title(self):
        """缺少标题"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'chapter_count': 30}
        ])
        self.assertFalse(result['valid'])
        self.assertTrue(any('缺少标题' in e for e in result['errors']))

    def test_validate_missing_chapter_count(self):
        """章节数无效"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'title': '卷一', 'chapter_count': 0}
        ])
        self.assertFalse(result['valid'])
        self.assertTrue(any('章节数无效' in e for e in result['errors']))

    def test_validate_title_with_number(self):
        """标题含数字"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'title': '第1卷', 'chapter_count': 30}
        ])
        self.assertFalse(result['valid'])
        self.assertTrue(any('含数字' in e for e in result['errors']))

    def test_validate_title_with_chapter_char(self):
        """标题含'章'字"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'title': '觉醒章', 'chapter_count': 30}
        ])
        self.assertFalse(result['valid'])
        self.assertTrue(any('章/回/节' in e for e in result['errors']))

    def test_validate_title_length_warning(self):
        """标题长度异常产生警告"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'title': '一', 'chapter_count': 30}
        ])
        self.assertTrue(any('标题长度异常' in w for w in result['warnings']))

    def test_validate_chapter_range_continuous(self):
        """章节范围连续性校验通过"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'title': '卷一', 'chapter_count': 50,
             'description': '本卷涵盖第1章至第50章。'},
            {'volume_number': 2, 'title': '卷二', 'chapter_count': 50,
             'description': '本卷涵盖第51章至第100章。'},
        ])
        self.assertTrue(result['valid'])

    def test_validate_chapter_range_discontinuous(self):
        """章节范围不连续"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'title': '卷一', 'chapter_count': 50,
             'description': '本卷涵盖第1章至第50章。'},
            {'volume_number': 2, 'title': '卷二', 'chapter_count': 50,
             'description': '本卷涵盖第60章至第110章。'},
        ])
        self.assertFalse(result['valid'])
        self.assertTrue(any('不连续' in e for e in result['errors']))

    def test_validate_valid_volumes(self):
        """完全合法的卷数据"""
        result = VolumeService.validate_structure([
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 30,
             'content': '大纲内容', 'summary': '摘要'},
            {'volume_number': 2, 'title': '风云', 'chapter_count': 30,
             'content': '大纲内容', 'summary': '摘要'},
        ])
        self.assertTrue(result['valid'])
        self.assertEqual(len(result['errors']), 0)


class ReindexVolumeRangesTest(TestCase):
    """`VolumeService.reindex_volume_ranges` — Phase 2 定稿后的区间重排（P2）

    定稿会改动本卷 `chapter_count`（预估 50 → 定稿 60），全书章号是全局累计编号，
    故其后所有卷的区间声明必须随之位移；口径与 `split_oversized_volumes` 的
    `cursor` 一致（前序卷章数累加）。
    """

    def setUp(self):
        self.user = _create_user('volume_reindex_user')
        self.project = _create_project(self.user, '区间重排项目')
        self.outline = _create_outline(self.project)

    def _make_volumes(self, *summaries):
        """按给定摘要依次创建第 1..N 卷（同一卷版本，各 50 章）"""
        volumes = []
        for idx, summary in enumerate(summaries, start=1):
            volumes.append(_create_volume(
                self.project, self.outline, version=1, volume_number=idx,
                chapter_count=50, summary=summary,
            ))
        return volumes

    def test_rewrites_current_and_pending_successors(self):
        """本卷 + 后继未定稿卷的区间声明按定稿章数整体位移"""
        v1, v2, v3 = self._make_volumes(
            '本卷涵盖第1章至第50章。开局',
            '本卷涵盖第51章至第100章。承上',
            '本卷涵盖第101章至第150章。收束',
        )
        v1.chapter_count = 60
        v1.save(update_fields=['chapter_count'])

        result = VolumeService.reindex_volume_ranges(v1)

        v1.refresh_from_db()
        v2.refresh_from_db()
        v3.refresh_from_db()
        self.assertEqual(v1.summary, '本卷涵盖第1章至第60章。开局')
        self.assertEqual(v2.summary, '本卷涵盖第61章至第110章。承上')
        self.assertEqual(v3.summary, '本卷涵盖第111章至第160章。收束')
        self.assertEqual(result['total_chapters'], 160)
        self.assertEqual(result['rewritten'], [1, 2, 3])
        self.assertEqual(result['skipped'], [])
        # 入参实例的内存态同步为最新 summary（调用方随后即用）
        self.assertEqual(v1.summary, '本卷涵盖第1章至第60章。开局')

    def test_idempotent_on_second_run(self):
        """第二次执行不产生写入（幂等）"""
        v1, v2 = self._make_volumes(
            '本卷涵盖第1章至第50章。', '本卷涵盖第51章至第100章。',
        )
        v1.chapter_count = 60
        v1.save(update_fields=['chapter_count'])

        VolumeService.reindex_volume_ranges(v1)
        again = VolumeService.reindex_volume_ranges(v1)

        self.assertEqual(again['rewritten'], [])
        self.assertEqual(again['total_chapters'], 110)

    def test_settled_successors_are_skipped_but_cursor_advances(self):
        """后继已定稿卷（plan 非空）跳过改写，但游标照常推进"""
        v1, v2, v3 = self._make_volumes(
            '本卷涵盖第1章至第50章。', '本卷涵盖第51章至第100章。',
            '本卷涵盖第101章至第150章。',
        )
        # 第 2 卷已定稿（其区间由自己的 plan 决定，没有字段级重排入口）
        v2.plan = {'chapter_count': 50, 'acts': []}
        v2.save(update_fields=['plan'])
        v1.chapter_count = 60
        v1.save(update_fields=['chapter_count'])

        result = VolumeService.reindex_volume_ranges(v1)

        v2.refresh_from_db()
        v3.refresh_from_db()
        self.assertEqual(result['skipped'], [2])
        self.assertEqual(result['rewritten'], [1, 3])
        self.assertEqual(v2.summary, '本卷涵盖第51章至第100章。')
        # 游标仍按已定稿卷的实际章数推进：60 + 50 → 第3卷从 111 起
        self.assertEqual(v3.summary, '本卷涵盖第111章至第160章。')
        self.assertEqual(result['total_chapters'], 160)

    def test_summary_without_range_stays_untouched(self):
        """摘要里没有区间声明时不凭空补写（避免把空摘要变非空）"""
        v1, v2 = self._make_volumes('', '承接上一卷的收束')
        v1.chapter_count = 60
        v1.save(update_fields=['chapter_count'])

        result = VolumeService.reindex_volume_ranges(v1)

        v1.refresh_from_db()
        v2.refresh_from_db()
        self.assertEqual(v1.summary, '')
        self.assertEqual(v2.summary, '承接上一卷的收束')
        self.assertEqual(result['rewritten'], [])
        self.assertEqual(result['skipped'], [])
        self.assertEqual(result['total_chapters'], 110)

    def test_earlier_volumes_untouched(self):
        """前序卷不改写，只用于累加游标"""
        v1, v2 = self._make_volumes(
            '本卷涵盖第1章至第50章。', '本卷涵盖第51章至第100章。',
        )
        v2.chapter_count = 60
        v2.save(update_fields=['chapter_count'])
        pending_v3 = _create_volume(
            self.project, self.outline, version=1, volume_number=3,
            chapter_count=50, summary='本卷涵盖第101章至第150章。',
        )

        result = VolumeService.reindex_volume_ranges(v2)

        v1.refresh_from_db()
        v2.refresh_from_db()
        pending_v3.refresh_from_db()
        self.assertEqual(v1.summary, '本卷涵盖第1章至第50章。')
        self.assertEqual(v2.summary, '本卷涵盖第51章至第110章。')
        self.assertEqual(pending_v3.summary, '本卷涵盖第111章至第160章。')
        self.assertEqual(result['rewritten'], [2, 3])


class ChapterCountGuardTest(TestCase):
    """P3 正文保护：`has_generated_content` / `check_chapter_count_changeable`

    口径（PLAN §8 #1）是**完全拒绝**：只要卷内存在正文（`content` 非空、未软删），
    该卷章数即视为定稿，不做「已生成章数以内收缩」的中间路径。
    """

    def setUp(self):
        self.user = _create_user('volume_content_guard_user')
        self.project = _create_project(self.user, '正文保护项目')
        self.outline = _create_outline(self.project)
        self.volume = _create_volume(self.project, self.outline, volume_number=1)

    def _chapter(self, number=1, content='正文', is_deleted=False, summary='概述'):
        return ChapterList.objects.create(
            volume=self.volume, chapter_number=number, title=f'第{number}章',
            summary=summary, content=content, is_deleted=is_deleted,
            status=ChapterList.STATUS_DRAFT,
        )

    def test_no_chapters_allows_change(self):
        """没有章节 → 可改"""
        self.assertFalse(VolumeService.has_generated_content(self.volume))
        self.assertIsNone(VolumeService.check_chapter_count_changeable(self.volume))

    def test_summary_only_allows_change(self):
        """只有章节概述（`content` 为空）不算正文 → 可改"""
        self._chapter(content='', summary='第1章概述')
        self.assertFalse(VolumeService.has_generated_content(self.volume))
        self.assertIsNone(VolumeService.check_chapter_count_changeable(self.volume))

    def test_content_blocks_change_with_message(self):
        """有正文 → 拒绝，文案含卷号卷名与「章数已定稿」"""
        self._chapter()
        self.assertTrue(VolumeService.has_generated_content(self.volume))
        msg = VolumeService.check_chapter_count_changeable(self.volume)
        self.assertIn('第1卷', msg)
        self.assertIn('第1卷', msg)
        self.assertIn('已有正文章节，章数已定稿，无法再调整', msg)

    def test_soft_deleted_content_allows_change(self):
        """正文已软删 → 不再算正文，可改"""
        self._chapter(is_deleted=True)
        self.assertFalse(VolumeService.has_generated_content(self.volume))
        self.assertIsNone(VolumeService.check_chapter_count_changeable(self.volume))

    def test_other_volume_content_does_not_block(self):
        """正文字段按卷隔离：别的卷有正文不影响本卷"""
        other = _create_volume(self.project, self.outline, volume_number=2)
        ChapterList.objects.create(
            volume=other, chapter_number=1, title='第1章', summary='概述',
            content='正文', status=ChapterList.STATUS_DRAFT,
        )
        self.assertFalse(VolumeService.has_generated_content(self.volume))
        self.assertIsNone(VolumeService.check_chapter_count_changeable(self.volume))


class VolumeServiceQualityTest(TestCase):
    """VolumeService 质量评分测试"""

    def test_perfect_score(self):
        """完美卷数据得100分"""
        volumes = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 30,
             'content': 'x' * 600, 'summary': '摘要'},
        ]
        validation = VolumeService.validate_structure(volumes)
        result = VolumeService.evaluate_quality(volumes, validation)
        self.assertEqual(result['score'], 100)
        self.assertEqual(result['dimensions']['structure'], 40)
        self.assertEqual(result['dimensions']['richness'], 30)

    def test_missing_content_penalty(self):
        """缺失内容扣分"""
        volumes = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 30, 'content': ''},
        ]
        validation = VolumeService.validate_structure(volumes)
        result = VolumeService.evaluate_quality(volumes, validation)
        self.assertLess(result['score'], 100)
        self.assertTrue(any('内容缺失' in s for s in result['suggestions']))

    def test_short_content_penalty(self):
        """内容偏短扣分"""
        volumes = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 30, 'content': '短内容'},
        ]
        validation = VolumeService.validate_structure(volumes)
        result = VolumeService.evaluate_quality(volumes, validation)
        self.assertLess(result['score'], 100)
        self.assertTrue(any('偏短' in s for s in result['suggestions']))

    def test_structure_error_penalty(self):
        """结构错误扣分"""
        volumes = [
            {'volume_number': 1, 'title': '', 'chapter_count': 0},
        ]
        validation = VolumeService.validate_structure(volumes)
        result = VolumeService.evaluate_quality(volumes, validation)
        self.assertLess(result['score'], 80)

    def test_score_not_negative(self):
        """分数不低于0"""
        volumes = [{'volume_number': 1}]
        validation = {'valid': False, 'errors': ['e'] * 10, 'warnings': []}
        result = VolumeService.evaluate_quality(volumes, validation)
        self.assertGreaterEqual(result['score'], 0)


# ========== 序列化器测试 ==========

class VolumeSerializerTest(TestCase):
    """VolumeSerializer 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_valid_data(self):
        """合法数据通过校验"""
        data = {'volume_number': 1, 'title': '觉醒', 'chapter_count': 30}
        s = VolumeSerializer(data=data)
        self.assertTrue(s.is_valid())

    def test_missing_title(self):
        """缺少标题失败"""
        data = {'volume_number': 1}
        s = VolumeSerializer(data=data)
        self.assertFalse(s.is_valid())
        self.assertIn('title', s.errors)

    def test_id_field_optional(self):
        """R-c：`id` 为可选字段（不传不报错，传则回传）"""
        s = VolumeSerializer(data={'volume_number': 1, 'title': '觉醒'})
        self.assertTrue(s.is_valid())
        self.assertNotIn('id', s.validated_data)
        s2 = VolumeSerializer(data={'id': 12, 'volume_number': 1, 'title': '觉醒'})
        self.assertTrue(s2.is_valid())
        self.assertEqual(s2.validated_data['id'], 12)

    def test_volume_number_min(self):
        """卷号最小值1"""
        data = {'volume_number': 0, 'title': '卷一'}
        s = VolumeSerializer(data=data)
        self.assertFalse(s.is_valid())

    def test_create_volume(self):
        """create 方法创建 Volume"""
        data = {'volume_number': 1, 'title': '觉醒', 'chapter_count': 30}
        vv = make_volume_version(self.project, self.outline, version=1)
        s = VolumeSerializer(data=data, context={
            'project': self.project,
            'volume_version': vv,
        })
        self.assertTrue(s.is_valid())
        vol = s.save()
        self.assertEqual(vol.project, self.project)
        self.assertEqual(vol.volume_version, vv)
        self.assertEqual(vol.volume_version.outline, self.outline)
        self.assertEqual(vol.volume_version.version, 1)


class VolumeSplitTest(TestCase):
    """超限卷拆分（Stage 2：split_oversized_volumes + _compute_split_counts）

    拆分阈值 `MAX_CHAPTERS_PER_VOLUME`（120 章）：
    - 主路径：视图层逐卷调 LLM 按**叙事断点**切（允许非均分），经 `splits` 传入；
    - 兜底：LLM 方案缺失/不合规时 `_compute_split_counts` 按体量均分，卷名加
      「（上）（下）」/「（上）（中）（下）」后缀；
    - > `MAX_CHAPTERS_PER_STORY_ARC`（300 章）在进入本方法前已被 `check_story_arc_limit` 拦下。
    """

    def test_no_oversized_returns_original_plan(self):
        """无超限卷时原样返回，不改写模型输出的编号"""
        plan = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 120,
             'description': '本卷涵盖第1章至第120章。'},
            {'volume_number': 2, 'title': '风云', 'chapter_count': 30,
             'description': '本卷涵盖第121章至第150章。'},
        ]
        result, reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual(result, plan)
        self.assertEqual(reports, [])

    def test_split_uses_llm_pieces_when_valid(self):
        """LLM 给出合规方案时直接采用（允许非均分 120+80），标记 by='llm'"""
        plan = [{'volume_number': 1, 'title': '北境争锋', 'chapter_count': 200,
                 'description': '本卷涵盖第1章至第200章。'}]
        splits = {0: [
            {'title': '北境争锋（上）', 'chapter_count': 120,
             'description': '本卷涵盖第1章至第120章。', 'summary': 's1'},
            {'title': '北境争锋（下）', 'chapter_count': 80,
             'description': '本卷涵盖第121章至第200章。', 'summary': 's2'},
        ]}

        result, reports = VolumeService.split_oversized_volumes(plan, splits)

        self.assertEqual([v['title'] for v in result], ['北境争锋（上）', '北境争锋（下）'])
        self.assertEqual([v['chapter_count'] for v in result], [120, 80])
        self.assertEqual([v['volume_number'] for v in result], [1, 2])
        self.assertEqual(reports[0]['by'], 'llm')
        self.assertEqual(reports[0]['parts'], [120, 80])
        self.assertEqual(reports[0]['title'], '北境争锋')

    def test_split_falls_back_when_llm_pieces_invalid(self):
        """LLM 方案份数和与原卷对不上时退化为均分兜底（by='fallback'）"""
        plan = [{'volume_number': 1, 'title': '北境争锋', 'chapter_count': 200,
                 'description': '本卷涵盖第1章至第200章。'}]
        splits = {0: [
            {'title': '北境争锋（上）', 'chapter_count': 120, 'description': '', 'summary': ''},
            {'title': '北境争锋（下）', 'chapter_count': 60, 'description': '', 'summary': ''},
        ]}

        result, reports = VolumeService.split_oversized_volumes(plan, splits)

        self.assertEqual([v['chapter_count'] for v in result], [100, 100])
        self.assertEqual(reports[0]['by'], 'fallback')

    def test_split_falls_back_when_pieces_missing(self):
        """未传该卷的 LLM 方案（调用失败）时走均分兜底，不中断其余卷"""
        plan = [{'volume_number': 1, 'title': '北境争锋', 'chapter_count': 150,
                 'description': '本卷涵盖第1章至第150章。'}]

        result, reports = VolumeService.split_oversized_volumes(plan, {})

        self.assertEqual([v['chapter_count'] for v in result], [75, 75])
        self.assertEqual(reports[0]['by'], 'fallback')

    def test_split_counts_are_balanced(self):
        """超过阈值才拆，且均分（150→75+75；240→120+120；300→100+100+100）"""
        self.assertEqual(VolumeService._compute_split_counts(150), [75, 75])
        self.assertEqual(VolumeService._compute_split_counts(240), [120, 120])
        self.assertEqual(VolumeService._compute_split_counts(300), [100, 100, 100])
        self.assertEqual(VolumeService._compute_split_counts(360), [120, 120, 120])

    def test_split_counts_rejects_beyond_max_parts(self):
        """需拆成 4 份以上（>360 章）时后缀表达不了，返回 None 而不硬切"""
        self.assertIsNone(VolumeService._compute_split_counts(361))
        self.assertIsNone(VolumeService._compute_split_counts(400))
        self.assertIsNone(VolumeService._compute_split_counts(999))

    def test_split_counts_respect_bounds(self):
        """每份章节数落在 [MIN_CHAPTERS_PER_SPLIT_PART, MAX_CHAPTERS_PER_VOLUME] 区间内"""
        for total in (121, 150, 199, 201, 240, 299, 300, 360):
            counts = VolumeService._compute_split_counts(total)
            self.assertEqual(sum(counts), total)
            self.assertGreaterEqual(min(counts), MIN_CHAPTERS_PER_SPLIT_PART)
            self.assertLessEqual(max(counts), MAX_CHAPTERS_PER_VOLUME)

    def test_split_counts_at_or_below_limit_not_split(self):
        """不超过阈值（120 章）不拆"""
        self.assertEqual(VolumeService._compute_split_counts(120), [120])
        self.assertEqual(VolumeService._compute_split_counts(103), [103])
        self.assertEqual(VolumeService._compute_split_counts(100), [100])
        self.assertEqual(VolumeService._compute_split_counts(50), [50])

    def test_split_suffixes(self):
        """只支持上/下与上/中/下两种（对应最多三个生成单元）"""
        self.assertEqual(VolumeService._split_suffixes(2), ['上', '下'])
        self.assertEqual(VolumeService._split_suffixes(3), ['上', '中', '下'])
        self.assertEqual(VolumeService._split_suffixes(4), [])

    def test_split_volume_titles_and_counts(self):
        """拆分后卷名带后缀、章节数之和不变、卷号连续"""
        plan = [{'volume_number': 1, 'title': '穿越觉醒', 'chapter_count': 150,
                 'description': '本卷涵盖第1章至第150章。主角穿越重生。'}]

        result, reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual([v['title'] for v in result], ['穿越觉醒（上）', '穿越觉醒（下）'])
        self.assertEqual([v['chapter_count'] for v in result], [75, 75])
        self.assertEqual([v['volume_number'] for v in result], [1, 2])
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]['parts'], [75, 75])
        self.assertEqual(reports[0]['chapter_count'], 150)
        self.assertEqual(reports[0]['by'], 'fallback')

    def test_split_rebases_chapter_ranges(self):
        """拆分后重排全书章节编号：范围声明首尾相接、不重叠不遗漏"""
        plan = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 150,
             'description': '本卷涵盖第1章至第150章。主角穿越重生。'},
            {'volume_number': 2, 'title': '风云', 'chapter_count': 60,
             'description': '本卷涵盖第151章至第210章。家族权力斗争。'},
        ]

        result, _reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual(
            [v['description'] for v in result],
            ['本卷涵盖第1章至第75章。主角穿越重生。',
             '本卷涵盖第76章至第150章。主角穿越重生。',
             '本卷涵盖第151章至第210章。家族权力斗争。'],
        )
        # 拆分结果应能通过结构校验（编号连续）
        self.assertTrue(VolumeService.validate_structure(result)['valid'])

    def test_split_prepends_range_when_absent(self):
        """原描述没有范围声明时，在 description 头部补一条，不丢失原文本"""
        plan = [{'volume_number': 1, 'title': '觉醒', 'chapter_count': 130,
                 'description': '主角穿越重生。'}]

        result, _reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual(result[0]['description'], '本卷涵盖第1章至第65章。主角穿越重生。')
        self.assertEqual(result[1]['description'], '本卷涵盖第66章至第130章。主角穿越重生。')

    def test_split_keeps_unset_chapter_count_untouched(self):
        """章节数未设定（0）时无法定位区间，原样保留"""
        plan = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 150,
             'description': '本卷涵盖第1章至第150章。'},
            {'volume_number': 2, 'title': '待定', 'chapter_count': 0},
        ]

        result, _reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual(len(result), 3)
        self.assertEqual(result[-1]['title'], '待定')
        self.assertEqual(result[-1]['chapter_count'], 0)

    def test_split_keeps_volume_needing_more_than_three_parts_untouched(self):
        """需拆成 4 份以上（>360 章）时加了后缀也表达不了，原样保留并告警

        该体量的卷本应由 `check_story_arc_limit` 在 Stage 2 之前拦下（>300 章即要求
        重新生成卷结构），此处只验证兜底路径不硬切、不静默丢卷。
        """
        plan = [
            {'volume_number': 1, 'title': '超长卷', 'chapter_count': 400,
             'description': '本卷涵盖第1章至第400章。'},
            {'volume_number': 2, 'title': '风云', 'chapter_count': 60,
             'description': '本卷涵盖第401章至第460章。'},
        ]

        result, reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual([v['title'] for v in result], ['超长卷', '风云'])
        self.assertEqual([v['chapter_count'] for v in result], [400, 60])
        self.assertEqual(reports, [])
        # 章节范围仍按全局累计编号重排
        self.assertEqual(result[1]['description'], '本卷涵盖第401章至第460章。')

    def test_split_three_units_with_suffix(self):
        """300 章（上/中/下 三个单元）均分为 100+100+100"""
        plan = [{'volume_number': 1, 'title': '北境争锋', 'chapter_count': 300,
                 'description': '本卷涵盖第1章至第300章。'}]

        result, reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual(
            [v['title'] for v in result],
            ['北境争锋（上）', '北境争锋（中）', '北境争锋（下）'],
        )
        self.assertEqual([v['chapter_count'] for v in result], [100, 100, 100])
        self.assertEqual(reports[0]['parts'], [100, 100, 100])

    def test_split_does_not_stack_suffix(self):
        """模型已按提示词拆过卷时，兜底拆分不叠加后缀成「（上）（上）」"""
        plan = [{'volume_number': 1, 'title': '穿越觉醒（上）', 'chapter_count': 150,
                 'description': '本卷涵盖第1章至第150章。'}]

        result, _reports = VolumeService.split_oversized_volumes(plan)

        self.assertEqual([v['title'] for v in result], ['穿越觉醒（上）', '穿越觉醒（下）'])


class VolumeSplitHelpersTest(TestCase):
    """Stage 2 辅助方法：故事弧硬拒 / 超限定位 / LLM 拆分方案校验"""

    # ---- check_story_arc_limit ----

    def test_check_arc_limit_allows_up_to_300(self):
        plan = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': MAX_CHAPTERS_PER_STORY_ARC},
            {'volume_number': 2, 'title': '风云', 'chapter_count': 20},
        ]
        self.assertIsNone(VolumeService.check_story_arc_limit(plan))

    def test_check_arc_limit_rejects_beyond_300(self):
        plan = [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 120},
            {'volume_number': 2, 'title': '超长卷', 'chapter_count': 350},
        ]
        err = VolumeService.check_story_arc_limit(plan)
        self.assertIn('《超长卷》350章', err)
        self.assertIn(f'超过单卷上限{MAX_CHAPTERS_PER_STORY_ARC}章', err)
        self.assertIn('重新生成卷结构', err)
        # 未超限的卷不应出现在错误里
        self.assertNotIn('觉醒', err)

    def test_check_arc_limit_tolerates_missing_count(self):
        """章节数缺失（None）按 0 处理，不抛异常（类型正确性由上游结构校验保证）"""
        self.assertIsNone(VolumeService.check_story_arc_limit([
            {'title': '待定', 'chapter_count': None},
            {'title': '无字段'},
        ]))

    # ---- oversized_volume_indexes ----

    def test_oversized_indexes_only_above_threshold(self):
        plan = [
            {'chapter_count': MAX_CHAPTERS_PER_VOLUME},
            {'chapter_count': MAX_CHAPTERS_PER_VOLUME + 1},
            {'chapter_count': 0},
            {'chapter_count': MAX_CHAPTERS_PER_STORY_ARC},
        ]
        self.assertEqual(VolumeService.oversized_volume_indexes(plan), [1, 3])

    def test_oversized_indexes_empty_when_none(self):
        self.assertEqual(
            VolumeService.oversized_volume_indexes([{'chapter_count': 100}]), []
        )

    # ---- validate_volume_split ----

    @staticmethod
    def _split(counts=(120, 80), titles=('北境争锋（上）', '北境争锋（下）')):
        return {'volumes': [
            {'title': t, 'chapter_count': c, 'description': '', 'summary': ''}
            for t, c in zip(titles, counts)
        ]}

    def test_validate_split_accepts_non_balanced(self):
        """允许非均分（120+80），只要每份在 [20, 120] 且份数和等于原卷"""
        self.assertTrue(validate_volume_split(self._split(), 200))

    def test_validate_split_rejects_non_dict_or_bad_volumes(self):
        self.assertFalse(validate_volume_split([], 200))
        self.assertFalse(validate_volume_split({'volumes': 'x'}, 200))
        self.assertFalse(validate_volume_split({'volumes': ['x', 'y']}, 200))

    def test_validate_split_rejects_wrong_parts_count(self):
        """1 份（没拆）与 4 份都不合法（份数由 schema 的 minItems/maxItems 双保险）"""
        one = self._split(counts=(200,), titles=('整卷',))
        four = self._split(counts=(50, 50, 50, 50), titles=('a', 'b', 'c', 'd'))
        self.assertFalse(validate_volume_split(one, 200))
        self.assertFalse(validate_volume_split(four, 200))

    def test_validate_split_rejects_over_splitting(self):
        """份数必须是「每份 ≤120 章」的最少份数：155 章拆 3 份属过度拆分

        回归防护 Project 64：155 章被切成 55+55+45 三份落库，而 ceil(155/120)=2。
        """
        three = self._split(
            counts=(55, 55, 45),
            titles=('阴平赌局（上）', '阴平赌局（中）', '阴平赌局（下）'),
        )
        self.assertFalse(validate_volume_split(three, 155))
        # 同体量拆 2 份才是正确形态（80+75）
        self.assertTrue(validate_volume_split(
            self._split(counts=(80, 75), titles=('阴平赌局（上）', '阴平赌局（下）')),
            155,
        ))

    def test_validate_split_parts_boundary_by_total(self):
        """份数边界：≤240 章必须 2 份；241~300 章才是 3 份"""
        # 240 章（恰好 2×120）：2 份合格、3 份不合格
        self.assertTrue(validate_volume_split(self._split(counts=(120, 120)), 240))
        self.assertFalse(validate_volume_split(
            self._split(counts=(80, 80, 80), titles=('甲（上）', '甲（中）', '甲（下）')),
            240,
        ))
        # 241 章：2 份必有一份 >120，只能是 3 份
        self.assertTrue(validate_volume_split(
            self._split(counts=(81, 80, 80), titles=('甲（上）', '甲（中）', '甲（下）')),
            241,
        ))
        self.assertFalse(validate_volume_split(self._split(counts=(121, 120)), 241))

    def test_validate_split_rejects_sum_mismatch(self):
        self.assertFalse(validate_volume_split(self._split(counts=(120, 60)), 200))

    def test_validate_split_rejects_part_out_of_bounds(self):
        """出现 10 章碎块、或子卷本身仍 >120 章（要二次拆分）都不合格"""
        self.assertFalse(validate_volume_split(self._split(counts=(190, 10)), 200))
        self.assertFalse(validate_volume_split(self._split(counts=(130, 70)), 200))

    def test_validate_split_rejects_duplicate_or_empty_title(self):
        dup = self._split(titles=('北境争锋（上）', '北境争锋（上）'))
        blank = self._split(titles=('  ', '北境争锋（下）'))
        self.assertFalse(validate_volume_split(dup, 200))
        self.assertFalse(validate_volume_split(blank, 200))

    def test_validate_split_rejects_non_int_count(self):
        data = self._split()
        data['volumes'][0]['chapter_count'] = str(data['volumes'][0]['chapter_count'])
        self.assertFalse(validate_volume_split(data, 200))

    # ---- _validated_split / _fallback_split ----

    def test_validated_split_normalizes_fields(self):
        pieces = VolumeService._validated_split(self._split()['volumes'], 200)
        self.assertEqual(len(pieces), 2)
        self.assertEqual(set(pieces[0]), {'title', 'chapter_count', 'description', 'summary'})

    def test_validated_split_returns_none_when_invalid(self):
        self.assertIsNone(VolumeService._validated_split(None, 200))
        self.assertIsNone(VolumeService._validated_split([], 200))

    def test_fallback_split_strips_existing_suffix(self):
        """已带「（上）」的卷名不叠成「（上）（上）」"""
        pieces = VolumeService._fallback_split(
            {'volume_number': 1, 'title': '北境争锋（上）'}, 150)
        self.assertEqual([p['title'] for p in pieces], ['北境争锋（上）', '北境争锋（下）'])
        self.assertEqual([p['chapter_count'] for p in pieces], [75, 75])

    def test_fallback_split_returns_none_beyond_max_parts(self):
        self.assertIsNone(VolumeService._fallback_split({'title': '超长卷'}, 400))


# ========== API 视图测试 ==========

class ApiVolumeVersionListViewTest(TestCase):
    """ApiVolumeVersionListView 测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_get_empty(self):
        """无卷时返回空列表"""
        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionListView.as_view()(request, project_id=self.project.pk)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['versions'], [])

    def test_get_with_volumes(self):
        """有卷时返回版本列表"""
        _create_volume(self.project, self.outline, version=1)
        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionListView.as_view()(request, project_id=self.project.pk)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(data['versions']), 1)
        self.assertEqual(data['versions'][0]['version'], 1)
        self.assertEqual(data['versions'][0]['volume_count'], 1)
        # 未锁定的卷版本仍会列出，但 is_locked 为 False
        self.assertFalse(data['versions'][0]['is_locked'])

    def test_get_version_is_locked(self):
        """版本内所有卷都锁定时 is_locked 为 True，部分锁定为 False"""
        _create_volume(self.project, self.outline, version=1, volume_number=1, is_locked=True)
        _create_volume(self.project, self.outline, version=1, volume_number=2)
        _create_volume(self.project, self.outline, version=2, volume_number=1, is_locked=True)
        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionListView.as_view()(request, project_id=self.project.pk)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        by_version = {v['version']: v for v in data['versions']}
        self.assertFalse(by_version[1]['is_locked'])
        self.assertTrue(by_version[2]['is_locked'])

    def test_post_generate_flow(self):
        """POST 触发生成流程（返回 SSE 流）"""
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volume-versions/',
            data=json.dumps({'outline_version_id': self.outline.pk}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionListView.as_view()(request, project_id=self.project.pk)
        # SSE 流式响应不渲染，直接检查状态码
        self.assertIn(response.status_code, [200, 500])  # 500 if LLM not available

    def test_post_missing_outline(self):
        """POST 缺少 outline_version_id 返回400"""
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volume-versions/',
            data=json.dumps({}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionListView.as_view()(request, project_id=self.project.pk)
        self.assertEqual(response.status_code, 400)

    def test_unauthenticated(self):
        """未认证返回401"""
        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/')
        response = ApiVolumeVersionListView.as_view()(request, project_id=self.project.pk)
        self.assertEqual(response.status_code, 401)


class ApiVolumeVersionCreateViewTest(TestCase):
    """ApiVolumeVersionCreateView：新建空白卷版本（下拉框「新增版本」）"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('version_create_user')
        self.project = _create_project(self.user, '新建版本项目')
        self.outline = _create_outline(self.project)

    def _post(self, payload):
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volume-versions/new/',
            data=json.dumps(payload),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiVolumeVersionCreateView.as_view()(request, project_id=self.project.pk)

    def test_create_empty_version(self):
        """成功新建：版本不含任何卷，绑定指定大纲"""
        response = self._post({'outline_version_id': self.outline.pk})
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(data['version'], 1)
        vv = VolumeVersion.objects.get(pk=data['id'])
        self.assertEqual(vv.outline_id, self.outline.pk)
        self.assertFalse(vv.is_deleted)
        self.assertEqual(Volume.objects.filter(volume_version=vv).count(), 0)

    def test_create_appends_next_version(self):
        """已存在版本（含已软删）时版本号继续递增，不复用历史号"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        deleted = make_volume_version(self.project, self.outline, version=2)
        deleted.is_deleted = True
        deleted.deleted_at = timezone.now()
        deleted.save(update_fields=['is_deleted', 'deleted_at'])

        response = self._post({'outline_version_id': self.outline.pk})
        data = json.loads(response.content)
        self.assertEqual(data['version'], 3)

    def test_create_missing_outline(self):
        """缺少 outline_version_id 返回 400"""
        self.assertEqual(self._post({}).status_code, 400)

    def test_create_unlocked_outline(self):
        """未锁定的大纲不可绑定（R5）返回 400"""
        unlocked = _create_outline(self.project, content='未锁定大纲', version=2, is_locked=False)
        response = self._post({'outline_version_id': unlocked.pk})
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('锁定', data['message'])

    def test_create_outline_other_project(self):
        """他人项目的大纲返回 404"""
        other_user = _create_user('version_create_other')
        other_project = _create_project(other_user, '他人项目')
        other_outline = _create_outline(other_project)
        response = self._post({'outline_version_id': other_outline.pk})
        self.assertEqual(response.status_code, 404)

    def test_unauthenticated(self):
        """未认证返回 401"""
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volume-versions/new/',
            data=json.dumps({'outline_version_id': self.outline.pk}),
            content_type='application/json',
        )
        response = ApiVolumeVersionCreateView.as_view()(request, project_id=self.project.pk)
        self.assertEqual(response.status_code, 401)


class ApiVolumeVersionDetailViewTest(TestCase):
    """ApiVolumeVersionDetailView 测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_get_version_detail(self):
        """获取版本详情"""
        _create_volume(self.project, self.outline, version=1)
        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/1/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionDetailView.as_view()(request, project_id=self.project.pk, version=1)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(data['volumes']), 1)
        self.assertEqual(data['version'], 1)
        self.assertFalse(data['is_version_locked'])

    def test_get_nonexistent(self):
        """不存在的版本返回404"""
        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/99/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionDetailView.as_view()(request, project_id=self.project.pk, version=99)
        self.assertEqual(response.status_code, 404)

    def test_delete_version(self):
        """删除版本 → 软删除（D6：物理删除会级联抹掉下游数据）"""
        _create_volume(self.project, self.outline, version=1)
        request = self.factory.delete(f'/api/projects/{self.project.pk}/volume-versions/1/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionDetailView.as_view()(request, project_id=self.project.pk, version=1)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        # 卷版本标记为已删除，其卷数据保留
        self.assertTrue(VolumeVersion.objects.get(project=self.project, version=1).is_deleted)
        self.assertEqual(Volume.objects.filter(project=self.project).count(), 1)
        # 软删版本不再出现在选择器（D8）
        self.assertEqual(VolumeService.get_version_volumes(self.project, 1).count(), 0)
        # 但回收站预览 / 复制源仍可读到卷数据（否则列表 volume_count 与详情互相矛盾）
        self.assertEqual(VolumeService.get_version_volumes(self.project, 1, include_deleted=True).count(), 1)

    def test_get_deleted_version_detail_keeps_volumes(self):
        """已删除版本的详情仍返回卷数据（供回收站预览 / 复制源）"""
        _create_volume(self.project, self.outline, version=1)
        volume_version = VolumeVersion.objects.get(project=self.project, version=1)
        volume_version.is_deleted = True
        volume_version.deleted_at = timezone.now()
        volume_version.save(update_fields=['is_deleted', 'deleted_at'])

        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/1/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionDetailView.as_view()(request, project_id=self.project.pk, version=1)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['is_deleted'])
        self.assertEqual(len(data['volumes']), 1)

    def test_delete_locked_version_blocked(self):
        """删除锁定版本被阻止"""
        _create_volume(self.project, self.outline, version=1, is_locked=True)
        request = self.factory.delete(f'/api/projects/{self.project.pk}/volume-versions/1/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionDetailView.as_view()(request, project_id=self.project.pk, version=1)
        self.assertEqual(response.status_code, 400)


class ApiVolumeVersionFinalizeViewTest(TestCase):
    """ApiVolumeVersionFinalizeView 测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_toggle_lock(self):
        """锁定/解锁切换"""
        _create_volume(self.project, self.outline, version=1, is_locked=False)
        request = self.factory.post(f'/api/projects/{self.project.pk}/volume-versions/1/finalize/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionFinalizeView.as_view()(request, project_id=self.project.pk, version=1)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['is_locked'])
        # 再次调用解锁
        request2 = self.factory.post(f'/api/projects/{self.project.pk}/volume-versions/1/finalize/')
        force_authenticate(request2, user=self.user)
        response2 = ApiVolumeVersionFinalizeView.as_view()(request2, project_id=self.project.pk, version=1)
        data2 = json.loads(response2.content)
        self.assertFalse(data2['is_locked'])

    def test_toggle_lock_blocked_when_version_has_chapters(self):
        """解锁保护：版本内任一卷已生成章节则禁止整版本解锁"""
        _create_volume(self.project, self.outline, version=1, is_locked=True)
        vol = _create_volume(self.project, self.outline, version=1, volume_number=2, is_locked=True)
        ChapterList.objects.create(
            volume=vol, chapter_number=1, title='第1章',
            status=ChapterList.STATUS_SUMMARY,
        )
        request = self.factory.post(f'/api/projects/{self.project.pk}/volume-versions/1/finalize/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionFinalizeView.as_view()(request, project_id=self.project.pk, version=1)
        self.assertEqual(response.status_code, 400)
        self.assertIn('无法解锁', json.loads(response.content)['message'])
        self.assertTrue(
            all(v.is_locked for v in Volume.objects.filter(
                volume_version__project=self.project, volume_version__version=1))
        )


class ApiVolumeLockViewTest(TestCase):
    """ApiVolumeLockView 测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_toggle_single_volume_lock(self):
        """单卷锁定/解锁"""
        vol = _create_volume(self.project, self.outline, is_locked=False)
        request = self.factory.put(
            f'/api/projects/{self.project.pk}/volumes/{vol.pk}/lock/',
            data=json.dumps({'is_locked': True}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeLockView.as_view()(request, project_id=self.project.pk, volume_id=vol.pk)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['is_locked'])
        vol.refresh_from_db()
        self.assertTrue(vol.is_locked)

    def test_unlock_blocked_when_volume_has_chapters(self):
        """解锁保护：卷已生成章节后禁止解锁（先删章节才能解锁）"""
        vol = _create_volume(self.project, self.outline, is_locked=True)
        ChapterList.objects.create(
            volume=vol, chapter_number=1, title='第1章',
            status=ChapterList.STATUS_SUMMARY,
        )
        request = self.factory.put(
            f'/api/projects/{self.project.pk}/volumes/{vol.pk}/lock/',
            data=json.dumps({'is_locked': False}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeLockView.as_view()(request, project_id=self.project.pk, volume_id=vol.pk)
        self.assertEqual(response.status_code, 400)
        self.assertIn('无法解锁', json.loads(response.content)['message'])
        vol.refresh_from_db()
        self.assertTrue(vol.is_locked)

    def test_unlock_allowed_when_all_chapters_soft_deleted(self):
        """解锁保护逃生口：章节全部软删后允许解锁"""
        vol = _create_volume(self.project, self.outline, is_locked=True)
        ChapterList.objects.create(
            volume=vol, chapter_number=1, title='第1章', is_deleted=True,
        )
        request = self.factory.put(
            f'/api/projects/{self.project.pk}/volumes/{vol.pk}/lock/',
            data=json.dumps({'is_locked': False}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeLockView.as_view()(request, project_id=self.project.pk, volume_id=vol.pk)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(json.loads(response.content)['is_locked'])

    def test_lock_missing_param(self):
        """缺少 is_locked 参数返回400"""
        vol = _create_volume(self.project, self.outline)
        request = self.factory.put(
            f'/api/projects/{self.project.pk}/volumes/{vol.pk}/lock/',
            data=json.dumps({}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeLockView.as_view()(request, project_id=self.project.pk, volume_id=vol.pk)
        self.assertEqual(response.status_code, 400)

    def test_nonexistent_volume(self):
        """不存在的卷返回404"""
        request = self.factory.put(
            f'/api/projects/{self.project.pk}/volumes/999/lock/',
            data=json.dumps({'is_locked': True}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeLockView.as_view()(request, project_id=self.project.pk, volume_id=999)
        self.assertEqual(response.status_code, 404)


class ApiVolumeDeleteViewTest(TestCase):
    """DELETE /volumes/<volume_id>/ 单卷删除（卷版本保留，删光即 0 卷空版本）"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def _delete(self, volume_id, project=None, user=None):
        project = project or self.project
        request = self.factory.delete(f'/api/projects/{project.pk}/volumes/{volume_id}/')
        force_authenticate(request, user=user or self.user)
        return ApiVolumeDeleteView.as_view()(request, project_id=project.pk, volume_id=volume_id)

    def test_delete_middle_volume_keeps_version(self):
        """删中间卷：只删该卷，版本与其余卷保留"""
        _create_volume(self.project, self.outline, volume_number=1)
        vol2 = _create_volume(self.project, self.outline, volume_number=2)
        _create_volume(self.project, self.outline, volume_number=3)

        response = self._delete(vol2.pk)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(data['volume_number'], 2)
        self.assertEqual(data['remaining'], 2)
        self.assertFalse(VolumeVersion.objects.get(project=self.project, version=1).is_deleted)
        self.assertEqual(VolumeService.get_version_volumes(self.project, 1).count(), 2)

    def test_delete_last_volume_keeps_empty_version(self):
        """删最后一个卷：版本保留为 0 卷空版本（不再连带软删版本）"""
        vol = _create_volume(self.project, self.outline, volume_number=1)

        response = self._delete(vol.pk)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['remaining'], 0)
        volume_version = VolumeVersion.objects.get(project=self.project, version=1)
        self.assertFalse(volume_version.is_deleted)
        self.assertEqual(VolumeService.get_version_volumes(self.project, 1).count(), 0)

    def test_delete_volume_with_chapters_blocked(self):
        """P10 护栏：卷已生成章节 → 拒绝删除"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        ChapterList.objects.create(
            volume=vol, chapter_number=1, title='第1章',
            status=ChapterList.STATUS_SUMMARY,
        )

        response = self._delete(vol.pk)

        self.assertEqual(response.status_code, 400)
        self.assertIn('无法删除', json.loads(response.content)['message'])
        self.assertTrue(Volume.objects.filter(pk=vol.pk).exists())

    def test_delete_locked_volume_blocked(self):
        """已锁定的卷不可删除"""
        vol = _create_volume(self.project, self.outline, volume_number=1, is_locked=True)

        response = self._delete(vol.pk)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Volume.objects.filter(pk=vol.pk).exists())

    def test_delete_volume_in_deleted_version_blocked(self):
        """版本已进入回收站：其下卷不可删除"""
        vol = _create_volume(self.project, self.outline, volume_number=1)
        volume_version = VolumeVersion.objects.get(project=self.project, version=1)
        volume_version.is_deleted = True
        volume_version.deleted_at = timezone.now()
        volume_version.save(update_fields=['is_deleted', 'deleted_at'])

        response = self._delete(vol.pk)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Volume.objects.filter(pk=vol.pk).exists())

    def test_delete_nonexistent_volume(self):
        """不存在的卷返回404"""
        response = self._delete(999)
        self.assertEqual(response.status_code, 404)

    def test_delete_volume_of_other_project(self):
        """跨项目卷返回404（项目归属过滤）"""
        other_user = _create_user('delete_other_user')
        other_project = _create_project(other_user, title='他人项目')
        other_outline = _create_outline(other_project)
        vol = _create_volume(other_project, other_outline, volume_number=1)

        response = self._delete(vol.pk)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Volume.objects.filter(pk=vol.pk).exists())

    def test_delete_project_not_found(self):
        """项目不存在（或不属于当前用户）→ 404"""
        request = self.factory.delete('/api/projects/9999/volumes/1/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeDeleteView.as_view()(request, project_id=9999, volume_id=1)
        self.assertEqual(response.status_code, 404)


class ApiVolumeVersionPurgeViewTest(TestCase):
    """DELETE /volume-versions/<version>/purge/ 彻底删除（物理删除，需已删除且犹豫期满）"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('purge_user')
        self.project = _create_project(self.user, title='彻底删除测试项目')
        self.outline = _create_outline(self.project)
        # 静音 celery 入队，避免测试触达真实 broker；清理范围由下游对象是否物理消失断言
        for target in ('apps.knowledge.tasks._enqueue', 'apps.graph.tasks._enqueue'):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _purge(self, version, project=None, user=None):
        project = project or self.project
        request = self.factory.delete(
            f'/api/projects/{project.pk}/volume-versions/{version}/purge/'
        )
        force_authenticate(request, user=user or self.user)
        return ApiVolumeVersionPurgeView.as_view()(request, project_id=project.pk, version=version)

    def _mark_deleted(self, version=1, days_ago=8):
        """把卷版本置为「已删除且犹豫期已过`days_ago`天」"""
        volume_version = VolumeVersion.objects.get(project=self.project, version=version)
        volume_version.is_deleted = True
        volume_version.deleted_at = timezone.now() - timedelta(days=days_ago)
        volume_version.save(update_fields=['is_deleted', 'deleted_at'])
        return volume_version

    def test_purge_nonexistent_version(self):
        """不存在的版本返回404"""
        self.assertEqual(self._purge(99).status_code, 404)

    def test_purge_alive_version_blocked(self):
        """未进回收站的版本不可彻底删除"""
        _create_volume(self.project, self.outline, version=1)

        response = self._purge(1)

        self.assertEqual(response.status_code, 400)
        self.assertIn('未被删除', json.loads(response.content)['message'])
        self.assertTrue(VolumeVersion.objects.filter(project=self.project, version=1).exists())

    def test_purge_within_grace_blocked(self):
        """犹豫期未满 → 拒绝，并提示剩余天数（与前端门控同口径）"""
        _create_volume(self.project, self.outline, version=1)
        self._mark_deleted(days_ago=1)

        response = self._purge(1)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 400)
        self.assertIn('犹豫期', data['message'])
        self.assertTrue(Volume.objects.filter(project=self.project).exists())

    def test_purge_after_grace_removes_version_and_downstream(self):
        """犹豫期满 → 物理删除版本及其下游（卷/章节/角色/时间线），大纲保留"""
        _create_volume(self.project, self.outline, version=1)
        volume_version = self._mark_deleted(days_ago=8)
        chapter = ChapterList.objects.create(
            volume=Volume.objects.get(project=self.project, volume_number=1),
            chapter_number=1, title='第1章', status=ChapterList.STATUS_SUMMARY,
        )
        character = Character.objects.create(
            project=self.project, name='林风', volume_version=volume_version,
        )
        event = TimelineEvent.objects.create(
            project=self.project, volume_version=volume_version,
            title='入门大典', start_year=1,
        )

        response = self._purge(1)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.assertFalse(VolumeVersion.objects.filter(project=self.project, version=1).exists())
        self.assertFalse(Volume.objects.filter(project=self.project).exists())
        self.assertFalse(ChapterList.objects.filter(pk=chapter.pk).exists())
        self.assertFalse(Character.objects.filter(pk=character.pk).exists())
        self.assertFalse(TimelineEvent.objects.filter(pk=event.pk).exists())
        # VolumeVersion.outline 是 PROTECT：删卷版本不影响大纲本身
        self.assertTrue(Outline.objects.filter(pk=self.outline.pk).exists())

    def test_purge_cross_project_returns_404(self):
        """跨项目版本返回404，且他人版本不被删除"""
        other_user = _create_user('purge_other_user')
        other_project = _create_project(other_user, title='他人项目')
        other_outline = _create_outline(other_project)
        _create_volume(other_project, other_outline, version=1)
        other_vv = VolumeVersion.objects.get(project=other_project, version=1)
        other_vv.is_deleted = True
        other_vv.deleted_at = timezone.now() - timedelta(days=8)
        other_vv.save(update_fields=['is_deleted', 'deleted_at'])

        response = self._purge(1, project=other_project)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(VolumeVersion.objects.filter(pk=other_vv.pk).exists())

    def test_purge_project_not_found(self):
        """项目不存在（或不属于当前用户）→ 404"""
        request = self.factory.delete('/api/projects/9999/volume-versions/1/purge/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionPurgeView.as_view()(request, project_id=9999, version=1)
        self.assertEqual(response.status_code, 404)


class ApiVolumeOutlineClearViewTest(TestCase):
    """ApiVolumeOutlineClearView 测试（D6 / Q2 清空接口）"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('volume_clear_user')
        self.project = _create_project(self.user, '清空项目')
        self.outline = _create_outline(self.project)

    def _post(self, volume, body=None):
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volumes/{volume.pk}/outline/clear/',
            data=json.dumps(body or {}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiVolumeOutlineClearView.as_view()(
            request, project_id=self.project.pk, volume_id=volume.pk,
        )

    def _make_volume_with_plan(self, **kwargs):
        vol = _create_volume(self.project, self.outline, volume_number=1, **kwargs)
        VolumeService.write_volume(vol, plan={
            'volume_number': 1, 'title': '觉醒', 'chapter_count': 6,
            'goal': '立足',
            'acts': [{
                'act_number': 1, 'title': '穿越',
                'start_chapter_number': 1, 'end_chapter_number': 6,
                'summary': '醒来',
            }],
        })
        return vol

    def test_clear_outline_keeps_scalars(self):
        """正常清空：plan / content 归零，卷级标量与 summary 保留"""
        vol = self._make_volume_with_plan()
        response = self._post(vol)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(data['chapter_action'], 'keep')
        vol.refresh_from_db()
        self.assertEqual(vol.plan, {})
        self.assertEqual(vol.content, '')
        self.assertEqual(vol.title, '觉醒')
        self.assertEqual(vol.summary, '第1卷摘要')
        self.assertEqual(vol.chapter_count, 6)
        self.assertEqual(data['volume']['plan'], {})

    def test_clear_legacy_volume_drops_content(self):
        """存量 Markdown 卷：清空后 content 一并归零"""
        vol = _create_volume(self.project, self.outline, volume_number=1, content='存量大纲')
        response = self._post(vol)
        self.assertEqual(response.status_code, 200)
        vol.refresh_from_db()
        self.assertEqual(vol.content, '')
        self.assertEqual(vol.plan, {})

    def test_clear_keep_chapters(self):
        """chapter_action='keep'：章节全部保留，返回章数 / 字数"""
        vol = self._make_volume_with_plan()
        ChapterList.objects.create(
            volume=vol, chapter_number=1, title='第1章', content='正' * 100,
            status=ChapterList.STATUS_SUMMARY,
        )
        ChapterList.objects.create(
            volume=vol, chapter_number=2, title='第2章', content='文' * 50,
            status=ChapterList.STATUS_DRAFT,
        )
        response = self._post(vol, {'chapter_action': 'keep'})
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['chapter_count'], 2)
        self.assertEqual(data['word_count'], 150)
        self.assertEqual(ChapterList.objects.filter(volume=vol).count(), 2)

    def test_clear_hard_delete_chapters(self):
        """chapter_action='hard_delete'：章节（含软删行）被物理删除"""
        vol = self._make_volume_with_plan()
        ChapterList.objects.create(
            volume=vol, chapter_number=1, title='第1章', content='正文',
            status=ChapterList.STATUS_SUMMARY,
        )
        ChapterList.objects.create(
            volume=vol, chapter_number=2, title='第2章', content='正文',
            status=ChapterList.STATUS_DRAFT, is_deleted=True,
        )
        response = self._post(vol, {
            'chapter_action': 'hard_delete', 'confirm_text': vol.title,
        })
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['chapter_action'], 'hard_delete')
        self.assertEqual(data['chapter_count'], 2)
        self.assertEqual(ChapterList.objects.filter(volume=vol).count(), 0)

    def test_clear_hard_delete_requires_matching_confirm_text(self):
        """物理删除：确认卷名不匹配返回400，章节不被删除"""
        vol = self._make_volume_with_plan()
        ChapterList.objects.create(
            volume=vol, chapter_number=1, title='第1章',
            status=ChapterList.STATUS_SUMMARY,
        )
        response = self._post(vol, {'chapter_action': 'hard_delete', 'confirm_text': '错的卷名'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('确认卷名不匹配', json.loads(response.content)['message'])
        self.assertEqual(ChapterList.objects.filter(volume=vol).count(), 1)
        vol.refresh_from_db()
        self.assertTrue(vol.plan)

    def test_clear_rejects_unknown_chapter_action(self):
        """chapter_action 非法值返回400"""
        vol = self._make_volume_with_plan()
        response = self._post(vol, {'chapter_action': 'soft_delete'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('chapter_action', json.loads(response.content)['message'])

    def test_clear_blocked_when_volume_locked(self):
        """护栏：该卷已锁定（版本未整体定稿）→ 拒绝清空"""
        vol = self._make_volume_with_plan(is_locked=True)
        # 另建一个未锁定卷，使「版本整体锁定」不成立，从而命中单卷护栏
        _create_volume(self.project, self.outline, volume_number=2)
        response = self._post(vol)
        self.assertEqual(response.status_code, 400)
        self.assertIn('已锁定', json.loads(response.content)['message'])
        vol.refresh_from_db()
        self.assertTrue(vol.plan)

    def test_clear_blocked_when_version_locked(self):
        """护栏：卷版本已定稿（全部卷锁定）→ 拒绝清空"""
        vol = self._make_volume_with_plan()
        vol.is_locked = True
        vol.save(update_fields=['is_locked', 'updated_at'])
        response = self._post(vol)
        self.assertEqual(response.status_code, 400)
        self.assertIn('已定稿', json.loads(response.content)['message'])

    def test_clear_nonexistent_volume(self):
        """不存在的卷返回404"""
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volumes/999/outline/clear/',
            data=json.dumps({}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeOutlineClearView.as_view()(
            request, project_id=self.project.pk, volume_id=999,
        )
        self.assertEqual(response.status_code, 404)


class ApiVolumeOptimizeViewTest(TestCase):
    """ApiVolumeOptimizeView 测试（mock LLM）"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_missing_params(self):
        """缺少参数返回400"""
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volumes/optimize/',
            data=json.dumps({}),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeOptimizeView.as_view()(request, project_id=self.project.pk)
        self.assertEqual(response.status_code, 400)


# ========== LLM 迁移测试（阶段 2.6）==========

class _FakeLLMClient:
    """测试用 LLM 客户端（对齐 `LLMClient` 契约）

    - `runnable`：供视图组合 `prompt | client.runnable`
    - `stream_chain` / `invoke_chain`：迁移后视图的统一入口
    """

    def __init__(self, stream_items=None, invoke_result=None, invoke_error=None,
                 stream_error=None, stream_batches=None):
        self.stream_items = stream_items or []
        # 多次流式调用返回不同结果（供「首次失败 → 重试成功」类用例）
        self.stream_batches = stream_batches or []
        self.stream_call_count = 0
        self.invoke_result = invoke_result
        self.invoke_error = invoke_error
        self.stream_error = stream_error
        self.calls = []
        self.config = MagicMock(params={})
        self.model = 'fake-model'

    def _pick_items(self):
        """取本次流式调用要产出的结果项（未配置 stream_batches 时恒用 stream_items）"""
        if not self.stream_batches:
            return self.stream_items
        idx = min(self.stream_call_count, len(self.stream_batches) - 1)
        self.stream_call_count += 1
        return self.stream_batches[idx]

    @property
    def runnable(self):
        from langchain_core.runnables import RunnableLambda
        return RunnableLambda(lambda _input: '')

    def stream(self, messages, response_format=None, **kwargs):
        self.calls.append({'method': 'stream', 'messages': messages,
                           'response_format': response_format})
        if self.stream_error is not None:
            raise self.stream_error
        for item in self._pick_items():
            yield item

    def stream_chain(self, chain, input_vars=None, response_format=None):
        self.calls.append({'method': 'stream_chain', 'input_vars': input_vars,
                           'response_format': response_format})
        if self.stream_error is not None:
            raise self.stream_error
        for item in self._pick_items():
            yield item

    def stream_structured(self, messages, max_rounds=3, post_validate=None,
                          preferred_keys=(), **kwargs):
        """对齐 `LLMClient.stream_structured`：chunk 推流 + 最终项结构校验"""
        self.calls.append({'method': 'stream_structured', 'messages': messages,
                           'max_rounds': max_rounds, 'preferred_keys': preferred_keys})
        if self.stream_error is not None:
            raise self.stream_error
        final = None
        for item in self._pick_items():
            if item.type == 'chunk':
                yield item
                continue
            if item.type == 'status':
                # 修复 / 重生成进度与真实实现一致：即时透传，不作为最终结果
                yield item
                continue
            final = item
        if final is None:
            raise ParseError('未返回结果')
        if post_validate is not None and not post_validate(final.data):
            raise ParseError('结构校验未通过')
        yield final

    def invoke(self, messages, response_format=None, **kwargs):
        self.calls.append({'method': 'invoke', 'messages': messages,
                           'response_format': response_format})
        if self.invoke_error is not None:
            raise self.invoke_error
        return self.invoke_result

    def invoke_chain(self, chain, input_vars=None, response_format=None, **kwargs):
        self.calls.append({'method': 'invoke_chain', 'input_vars': input_vars,
                           'response_format': response_format})
        if self.invoke_error is not None:
            raise self.invoke_error
        return self.invoke_result


def _read_sse(response):
    """消费 StreamingHttpResponse，返回解析后的 SSE 事件列表"""
    raw = b''.join(response.streaming_content).decode('utf-8')
    events = []
    for line in raw.split('\n'):
        line = line.strip()
        if line.startswith('data: '):
            events.append(json.loads(line[len('data: '):]))
    return events


class _VolumeLLMTestCase(TestCase):
    """卷 LLM 接口测试公共基类"""

    def setUp(self):
        # 卷对话 post_process 会 close_old_connections 以清理长连接，
        # 但测试用例跑在 TestCase 事务里，关闭连接会连带毁掉事务 → 打桩
        patcher = patch('apps.volume.views.close_old_connections')
        patcher.start()
        self.addCleanup(patcher.stop)

        self.factory = APIRequestFactory()
        self.user = _create_user('volume_llm_user')
        self.project = _create_project(self.user, '卷LLM测试项目')
        self.outline = _create_outline(self.project, '测试大纲内容', version=1)
        self.volume = _create_volume(self.project, self.outline, version=1, volume_number=1)

    def _post(self, view, data=None, **url_kwargs):
        request = self.factory.post(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=self.project.pk, **url_kwargs)

    def _add_content_chapter(self, volume, number=1, content='正文'):
        """给卷挂一个**有正文**的章节（P3 正文保护的触发条件）"""
        return ChapterList.objects.create(
            volume=volume, chapter_number=number, title=f'第{number}章',
            summary='概述', content=content, status=ChapterList.STATUS_DRAFT,
        )


class BaseVolumeHelperTest(TestCase):
    """BaseVolumeAPIView 辅助方法测试"""

    def setUp(self):
        self.user = _create_user('volume_helper_user')
        self.project = _create_project(self.user, '辅助方法项目')
        self.outline = _create_outline(self.project)

    def test_calc_chapter_range_first_volume(self):
        """首卷章节范围从第1章开始"""
        vol = _create_volume(self.project, self.outline, version=1, volume_number=1, chapter_count=10)
        self.assertEqual(BaseVolumeAPIView.calc_chapter_range(self.project, vol, 10), (1, 10))

    def test_calc_chapter_range_second_volume(self):
        """后续卷章节范围承接前卷"""
        _create_volume(self.project, self.outline, version=1, volume_number=1, chapter_count=12)
        vol2 = _create_volume(self.project, self.outline, version=1, volume_number=2, chapter_count=8)
        self.assertEqual(BaseVolumeAPIView.calc_chapter_range(self.project, vol2, 8), (13, 20))

    def test_calc_chapter_range_zero_count(self):
        """章节数为0时按1章兜底"""
        vol = _create_volume(self.project, self.outline, version=1, volume_number=1, chapter_count=0)
        self.assertEqual(BaseVolumeAPIView.calc_chapter_range(self.project, vol, 0), (1, 1))

    def test_format_chapter_budget_with_range(self):
        """有预估区间 → 提示词给出可浮动范围（P2 定稿口径）"""
        self.assertEqual(
            BaseVolumeAPIView.format_chapter_budget(50, 40, 60),
            '可在 40~60 章之间按剧情定稿（预估 50 章）',
        )

    def test_format_chapter_budget_without_range(self):
        """无预估区间（手工新建空白卷 / 边界相等）→ 退化为固定章数"""
        self.assertEqual(BaseVolumeAPIView.format_chapter_budget(30, None, None), '按 30 章定稿')
        self.assertEqual(BaseVolumeAPIView.format_chapter_budget(30, 0, 0), '按 30 章定稿')
        self.assertEqual(BaseVolumeAPIView.format_chapter_budget(30, 30, 30), '按 30 章定稿')

    def test_extract_plan_from_parsed_data(self):
        """`data` 为 dict 时直接归一化（补齐幕序号等）"""
        vol = _create_volume(self.project, self.outline, version=1, volume_number=1)
        item = LLMResponse(type='json', data={
            'chapter_count': 20,
            'acts': [{'start_chapter_number': 1, 'end_chapter_number': 20, 'title': '立足'}],
        }, raw_content='')
        plan = BaseVolumeAPIView.extract_plan(item, vol)
        self.assertEqual(plan['acts'][0]['title'], '立足')
        self.assertEqual(plan['volume_number'], 1)

    def test_extract_plan_falls_back_to_raw_content(self):
        """`data` 非 dict 时回落到 raw_content 解析（容忍代码块围栏）"""
        vol = _create_volume(self.project, self.outline, version=1, volume_number=1)
        raw = '```json\n' + json.dumps({
            'chapter_count': 30,
            'acts': [
                {'start_chapter_number': 1, 'end_chapter_number': 15, 'title': '穿越'},
                {'start_chapter_number': 16, 'end_chapter_number': 30, 'title': '立足'},
            ],
        }, ensure_ascii=False) + '\n```'
        item = LLMResponse(type='json', data=None, raw_content=raw)
        plan = BaseVolumeAPIView.extract_plan(item, vol)
        self.assertEqual(plan['acts'][1]['title'], '立足')

    def test_extract_plan_unusable_returns_none(self):
        """无最终项 / 非 JSON 对象 / 缺 acts 时返回 None"""
        vol = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self.assertIsNone(BaseVolumeAPIView.extract_plan(None, vol))
        self.assertIsNone(BaseVolumeAPIView.extract_plan(
            LLMResponse(type='json', data=None, raw_content='不是 JSON'), vol,
        ))
        self.assertIsNone(BaseVolumeAPIView.extract_plan(
            LLMResponse(type='json', data={'title': '缺少 acts'}, raw_content='{}'), vol,
        ))

    def test_validate_finalized_closure_uses_volume_budget(self):
        """定稿校验闭包按传入卷的预估区间把关（缺 acts 直接不通过）"""
        vol = _create_volume(
            self.project, self.outline, version=1, volume_number=1,
            chapter_budget_min=16, chapter_budget_max=24,
        )
        validate = BaseVolumeAPIView.validate_finalized(vol, 1)
        self.assertTrue(validate({
            'chapter_count': 20,
            'acts': [{'start_chapter_number': 1, 'end_chapter_number': 20}],
        }))
        self.assertFalse(validate({'title': '缺少 acts'}))
        # 越界（25 > budget_max）同样不通过
        self.assertFalse(validate({
            'chapter_count': 25,
            'acts': [{'start_chapter_number': 1, 'end_chapter_number': 25}],
        }))

    def test_format_previous_volume_context(self):
        """前情提要包含卷号、卷名、摘要、内容节选"""
        vol = _create_volume(
            self.project, self.outline, version=1, volume_number=2,
            title='风云', summary='卷摘要', content='卷内容片段',
        )
        text = BaseVolumeAPIView.format_previous_volume_context(vol)
        self.assertIn('第2卷', text)
        self.assertIn('风云', text)
        self.assertIn('卷摘要', text)
        self.assertIn('卷内容片段', text)

    def test_format_previous_volume_context_empty(self):
        """摘要/内容为空时使用占位文案"""
        vol = _create_volume(
            self.project, self.outline, version=1, volume_number=1,
            title='觉醒', summary='', content='',
        )
        text = BaseVolumeAPIView.format_previous_volume_context(vol)
        self.assertIn('（无）', text)

    def test_build_previous_volume_context_first(self):
        """首卷无前情提要"""
        vol = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self.assertEqual(BaseVolumeAPIView.build_previous_volume_context(self.project, vol), '')

    def test_build_previous_volume_context_second(self):
        """第二卷取上一卷摘要与内容"""
        _create_volume(
            self.project, self.outline, version=1, volume_number=1,
            title='觉醒', summary='卷一摘要', content='卷一内容',
        )
        vol2 = _create_volume(self.project, self.outline, version=1, volume_number=2)
        text = BaseVolumeAPIView.build_previous_volume_context(self.project, vol2)
        self.assertIn('第1卷', text)
        self.assertIn('觉醒', text)
        self.assertIn('卷一摘要', text)


class ApiVolumeGenerateViewLLMTest(_VolumeLLMTestCase):
    """ApiVolumeGenerateView — 单卷生成（统一封装 + 扁平 complete）"""

    PLAN = {
        'volume_number': 1,
        'title': '第1卷',
        'chapter_count': 30,
        'goal': '立足外门',
        'acts': [
            {'act_number': 1, 'title': '穿越', 'start_chapter_number': 1,
             'end_chapter_number': 15, 'summary': '醒来'},
            {'act_number': 2, 'title': '立足', 'start_chapter_number': 16,
             'end_chapter_number': 30, 'summary': '站稳脚跟'},
        ],
    }

    @patch('apps.volume.views.get_llm_client')
    def test_generate_flat_complete(self, mock_get):
        """JSON 流结束后落库 plan + Markdown 快照，并返回扁平 complete"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='片段', raw_content='片段'),
            LLMResponse(type='json', data=self.PLAN,
                        raw_content=json.dumps(self.PLAN, ensure_ascii=False)),
        ])

        events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))

        types = [e['type'] for e in events]
        self.assertIn('status', types)
        # 原始流实时转发给前端（生成遮罩内预览）
        chunks = [e for e in events if e['type'] == 'chunk']
        self.assertEqual([c['content'] for c in chunks], ['片段'])
        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['volume_number'], 1)
        # 定稿章数随 complete 下发：前端据此把列表里的「预估」刷新为定稿值
        self.assertEqual(complete['chapter_count'], 30)
        self.assertEqual(complete['plan']['acts'][0]['title'], '穿越')
        self.assertIn('## 第1-15章：穿越', complete['content'])
        # 扁平结构：不再包一层 volume
        self.assertNotIn('volume', complete)

        # plan 为唯一真源，content 为同次保存派生的 Markdown 快照
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['acts'][0]['title'], '穿越')
        self.assertIn('## 第16-30章：立足', self.volume.content)

        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'volume_single_generate')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)
        self.assertEqual(kwargs['task_type'], 'volume_single_generate')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_invalid_then_retry_success(self, mock_get):
        """首次定稿校验不通过（缺 acts）→ 整次失败触发视图重试；第二次成功

        P2 起 `stream_structured` 带 `post_validate`：首轮输出不满足
        「定稿章数落区间 + 幕区间首尾相接 + Σ幕 == 定稿章数」时直接抛 `ParseError`，
        走视图的「生成异常」重试分支（而非旧的「结构不完整」分支）。
        """
        mock_get.return_value = _FakeLLMClient(stream_batches=[
            [LLMResponse(type='json', data={'title': '缺少 acts'}, raw_content='{}')],
            [LLMResponse(type='json', data=self.PLAN,
                         raw_content=json.dumps(self.PLAN, ensure_ascii=False))],
        ])

        events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))

        messages = [e.get('message', '') for e in events if e['type'] == 'status']
        self.assertTrue(any('重试' in m for m in messages))
        self.assertEqual(events[-1]['type'], 'complete')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_reindexes_successor_ranges(self, mock_get):
        """定稿改变本卷章数 → 后继卷区间声明随全局游标重排（P2）"""
        v2 = _create_volume(
            self.project, self.outline, version=1, volume_number=2,
            chapter_count=20, summary='本卷涵盖第31章至第50章。',
        )
        plan = dict(self.PLAN, chapter_count=40, acts=[
            {'act_number': 1, 'title': '穿越', 'start_chapter_number': 1,
             'end_chapter_number': 20, 'summary': '醒来'},
            {'act_number': 2, 'title': '立足', 'start_chapter_number': 21,
             'end_chapter_number': 40, 'summary': '站稳'},
        ])
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=plan,
                        raw_content=json.dumps(plan, ensure_ascii=False)),
        ])

        events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))

        self.assertEqual(events[-1]['type'], 'complete')
        # 定稿章数（40）随 complete 下发，前端列表文案不再停留在预估值
        self.assertEqual(events[-1]['chapter_count'], 40)
        self.volume.refresh_from_db()
        v2.refresh_from_db()
        self.assertEqual(self.volume.chapter_count, 40)
        self.assertEqual(v2.summary, '本卷涵盖第41章至第60章。')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_out_of_budget_not_persisted(self, mock_get):
        """定稿章数越出预估区间 → 不落库，重试耗尽后发 error"""
        self.volume.chapter_budget_min = 20
        self.volume.chapter_budget_max = 40
        self.volume.save(update_fields=['chapter_budget_min', 'chapter_budget_max'])
        out_of_budget = {
            'chapter_count': 99,
            'acts': [{'act_number': 1, 'title': '全程', 'start_chapter_number': 1,
                      'end_chapter_number': 99, 'summary': '越界'}],
        }
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=out_of_budget,
                        raw_content=json.dumps(out_of_budget, ensure_ascii=False)),
        ])

        events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))

        self.assertEqual(events[-1]['type'], 'error')
        messages = [e.get('message', '') for e in events if e['type'] == 'status']
        self.assertTrue(any('重试' in m for m in messages))
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan, {})

    @patch('apps.volume.views.get_llm_client')
    def test_generate_empty_emits_error(self, mock_get):
        """流内容为空时返回 error"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='', raw_content=''),
            LLMResponse(type='json', data=None, raw_content=''),
        ])

        events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))

        # 空 chunk 不推送
        self.assertNotIn('chunk', [e['type'] for e in events])
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_repair_status_forwarded(self, mock_get):
        """修复 / 重生成阶段的 status 事件透传到生成遮罩，最终仍成功落库"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='status', data='输出格式异常，正在重新生成…'),
            LLMResponse(type='json', data=self.PLAN,
                        raw_content=json.dumps(self.PLAN, ensure_ascii=False)),
        ])

        events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))

        statuses = [e.get('message') for e in events if e['type'] == 'status']
        self.assertIn('输出格式异常，正在重新生成…', statuses)
        self.assertEqual(events[-1]['type'], 'complete')
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['acts'][0]['title'], '穿越')

    def test_generate_locked_volume_blocked(self):
        """已锁定卷拒绝生成"""
        self.volume.is_locked = True
        self.volume.save(update_fields=['is_locked'])
        response = self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk)
        self.assertEqual(response.status_code, 400)

    def test_generate_missing_outline(self):
        """缺少大纲内容返回400"""
        self.outline.content = ''
        self.outline.save(update_fields=['content'])
        response = self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk)
        self.assertEqual(response.status_code, 400)

    def test_generate_with_content_blocked(self):
        """P3 正文保护：已有正文的卷拒绝重新生成（会重新定稿章数）"""
        self._add_content_chapter(self.volume)
        response = self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk)
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.content)
        self.assertIn('已有正文章节', data['message'])
        self.assertIn('章数已定稿', data['message'])


class ApiVolumeOptimizeViewLLMTest(_VolumeLLMTestCase):
    """ApiVolumeOptimizeView — 单卷优化（llm_sse_response + 扁平 complete）"""

    PLAN = {
        'volume_number': 1,
        'title': '觉醒',
        'chapter_count': 30,
        'goal': '强化感情线',
        'acts': [
            {'act_number': 1, 'title': '穿越', 'start_chapter_number': 1,
             'end_chapter_number': 30, 'summary': '醒来并结识同伴'},
        ],
    }

    @patch('apps.volume.views.get_llm_client')
    def test_optimize_flat_complete(self, mock_get):
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"volume_number"', raw_content='{"volume_number"'),
            LLMResponse(type='json', data=self.PLAN,
                        raw_content=json.dumps(self.PLAN, ensure_ascii=False)),
        ])

        events = _read_sse(self._post(ApiVolumeOptimizeView, {
            'version': 1,
            'volume_number': 1,
            'volume_title': '觉醒',
            'volume_summary': '卷摘要',
            'user_feedback': '加强感情线',
        }))

        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['volume_number'], 1)
        # D7：plan 是唯一真源，卷级字段是它的投影 → 优化出的 title 会同步回 Volume.title
        self.volume.refresh_from_db()
        self.assertEqual(complete['title'], '觉醒')
        self.assertEqual(self.volume.title, '觉醒')
        self.assertEqual(complete['plan']['goal'], '强化感情线')
        self.assertIn('## 第1-30章：穿越', complete['content'])

        # 落库：plan 为真源，content 为派生的 Markdown 快照
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['goal'], '强化感情线')
        self.assertIn('## 第1-30章：穿越', self.volume.content)

        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'volume_single_optimize')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)

    @patch('apps.volume.views.get_llm_client')
    def test_optimize_reindexes_successor_ranges(self, mock_get):
        """优化定稿改变本卷章数 → 后继卷区间声明随全局游标重排（P2）"""
        v2 = _create_volume(
            self.project, self.outline, version=1, volume_number=2,
            chapter_count=20, summary='本卷涵盖第31章至第50章。',
        )
        plan = dict(self.PLAN, chapter_count=40, acts=[
            {'act_number': 1, 'title': '穿越', 'start_chapter_number': 1,
             'end_chapter_number': 40, 'summary': '醒来并结识同伴'},
        ])
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=plan,
                        raw_content=json.dumps(plan, ensure_ascii=False)),
        ])

        events = _read_sse(self._post(ApiVolumeOptimizeView, {
            'version': 1, 'volume_number': 1, 'volume_title': '觉醒',
        }))

        self.assertEqual(events[-1]['type'], 'complete')
        self.volume.refresh_from_db()
        v2.refresh_from_db()
        self.assertEqual(self.volume.chapter_count, 40)
        self.assertEqual(v2.summary, '本卷涵盖第41章至第60章。')

    @patch('apps.volume.views.get_llm_client')
    def test_optimize_invalid_plan_yields_error(self, mock_get):
        """定稿校验不通过（缺 acts）→ 发 error 事件，不落库

        P2 起 optimize 与 generate 同口径走 `stream_structured` + `post_validate`，
        `ParseError` 由 `llm_sse_response` 兜底为 `error`（不再返回空 content 的 complete）。
        """
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': '缺少 acts'}, raw_content='{}'),
        ])

        events = _read_sse(self._post(ApiVolumeOptimizeView, {
            'version': 1, 'volume_number': 1, 'volume_title': '觉醒',
        }))

        self.assertEqual(events[-1]['type'], 'error')
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan, {})

    def test_optimize_locked_version_blocked(self):
        """锁定版本拒绝优化"""
        self.volume.is_locked = True
        self.volume.save(update_fields=['is_locked'])
        response = self._post(ApiVolumeOptimizeView, {
            'version': 1, 'volume_number': 1, 'volume_title': '觉醒',
        })
        self.assertEqual(response.status_code, 400)

    def test_optimize_with_content_blocked(self):
        """P3 正文保护：已有正文的卷拒绝优化（会重出整卷 plan / 重新定稿章数）"""
        self._add_content_chapter(self.volume)
        response = self._post(ApiVolumeOptimizeView, {
            'version': 1, 'volume_number': 1, 'volume_title': '觉醒',
        })
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.content)
        self.assertIn('已有正文章节', data['message'])


class ApiVolumeVersionChatViewLLMTest(_VolumeLLMTestCase):
    """ApiVolumeVersionChatView — 卷对话（字段级 patch + 扁平 complete）"""

    def _seed_plan(self, volume, title=None, start=1, end=30):
        """给卷写入结构化 plan（作为 patch 基准），返回该 plan"""
        plan = {
            'volume_number': volume.volume_number,
            'title': title or volume.title,
            'chapter_count': end - start + 1,
            'goal': '原目标',
            'acts': [
                {
                    'act_number': 1,
                    'title': '第一幕',
                    'start_chapter_number': start,
                    'end_chapter_number': end,
                    'summary': '原摘要',
                },
            ],
        }
        volume.plan = plan
        volume.content = VolumeService.render_plan_markdown(plan)
        volume.save(update_fields=['plan', 'content'])
        return plan

    def _chat(self, mock_get, patch_data, message='改一下第一卷', volume_number=1, version=1):
        """跑一次卷对话并返回 (events, complete)"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"reply"', raw_content='{"reply"'),
            LLMResponse(type='json', data=patch_data,
                        raw_content=json.dumps(patch_data, ensure_ascii=False)),
        ])
        events = _read_sse(self._post(ApiVolumeVersionChatView, {
            'message': message,
            'current_volume_number': volume_number,
        }, version=version))
        complete = [e for e in events if e['type'] == 'complete'][0]
        return events, complete

    @patch('apps.volume.views.get_llm_client')
    def test_chat_flat_reply_and_patch(self, mock_get):
        """字段级 patch 落到 plan，content 由 plan 派生为快照"""
        self._seed_plan(self.volume)
        events, complete = self._chat(mock_get, {
            'reply': '已修改第一卷',
            'patch_list': [{'path': 'goal', 'op': 'set', 'value': '新目标'}],
        })

        self.assertIn('chunk', [e['type'] for e in events])
        self.assertEqual(complete['reply'], '已修改第一卷')
        self.assertIsNotNone(complete['volumes'])
        self.assertEqual(complete['edits_applied'], 1)
        self.assertEqual(complete['edits_total'], 1)

        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['goal'], '新目标')
        self.assertIn('新目标', self.volume.content)

        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'volume_chat')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)
        self.assertEqual(kwargs['task_type'], 'volume_chat')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_patch_on_act_field(self, mock_get):
        """数组路径（下标从 1 开始）可修改幕内字段"""
        self._seed_plan(self.volume)
        _, complete = self._chat(mock_get, {
            'reply': '改了幕摘要',
            'patch_list': [{'path': 'acts.1.summary', 'op': 'set', 'value': '新摘要'}],
        })

        self.assertEqual(complete['edits_applied'], 1)
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['acts'][0]['summary'], '新摘要')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_patch_list_empty(self, mock_get):
        """patch_list 为空时不改动数据，仅回回复文案"""
        before = self.volume.content
        _, complete = self._chat(mock_get, {'reply': '无需修改', 'patch_list': []})

        self.assertEqual(complete['reply'], '无需修改')
        self.assertEqual(complete['edits_applied'], 0)
        self.assertEqual(complete['edits_total'], 0)
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.content, before)

    @patch('apps.volume.views.get_llm_client')
    def test_chat_reply_fallback(self, mock_get):
        """LLM 未给 reply 时使用兜底文案"""
        self._seed_plan(self.volume)
        _, complete = self._chat(mock_get, {
            'patch_list': [{'path': 'goal', 'op': 'set', 'value': '新目标'}],
        })
        self.assertEqual(complete['reply'], '已完成调整')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_drops_chapter_count_patch_with_content(self, mock_get):
        """P3 正文保护：已有正文的卷丢弃改章数的 patch，其余 patch 照常生效

        patch 由 LLM 现场产出，请求入口无法预判，故在 `_apply_plan_response`
        内按组过滤：`chapter_count` 计入 `edits_total` 但不落地。
        """
        self._seed_plan(self.volume)
        self._add_content_chapter(self.volume)

        _, complete = self._chat(mock_get, {
            'reply': '改了章数和目标',
            'patch_list': [
                {'path': 'chapter_count', 'op': 'set', 'value': 99},
                {'path': 'goal', 'op': 'set', 'value': '新目标'},
            ],
        })

        self.assertEqual(complete['edits_applied'], 1)
        self.assertEqual(complete['edits_total'], 2)
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['goal'], '新目标')
        self.assertEqual(self.volume.plan['chapter_count'], 30)
        self.assertEqual(self.volume.chapter_count, 30)

    @patch('apps.volume.views.get_llm_client')
    def test_chat_keeps_chapter_count_patch_without_content(self, mock_get):
        """无正文时改章数的 patch 照常生效（对照组）"""
        self._seed_plan(self.volume)

        _, complete = self._chat(mock_get, {
            'reply': '改了章数',
            'patch_list': [{'path': 'chapter_count', 'op': 'set', 'value': 45}],
        })

        self.assertEqual(complete['edits_applied'], 1)
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['chapter_count'], 45)
        self.assertEqual(self.volume.chapter_count, 45)

    @patch('apps.volume.views.get_llm_client')
    def test_chat_cross_volume_target_volume(self, mock_get):
        """带 target_volume_number 的 patch 应用到目标卷，结果走 complete.target_volume"""
        target = _create_volume(
            self.project, self.outline, version=1, volume_number=2, title='第二卷',
        )
        self._seed_plan(self.volume)
        self._seed_plan(target, title='第二卷', start=31, end=60)

        events, complete = self._chat(mock_get, {
            'reply': '已迁移到第二卷',
            'patch_list': [{
                'path': 'goal', 'op': 'set', 'value': '第二卷新目标',
                'target_volume_number': 2,
            }],
        })

        self.assertNotIn('target_merge', [e['type'] for e in events])
        self.assertEqual(complete['target_volume']['volume_number'], 2)
        self.assertIn('第二卷新目标', complete['target_volume']['content'])

        target.refresh_from_db()
        self.assertEqual(target.plan['goal'], '第二卷新目标')
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['goal'], '原目标')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_top_level_target_volume(self, mock_get):
        """顶层 target_volume_number 作为 patch 归属缺省落点"""
        target = _create_volume(
            self.project, self.outline, version=1, volume_number=2, title='第二卷',
        )
        self._seed_plan(self.volume)
        self._seed_plan(target, title='第二卷', start=31, end=60)

        _, complete = self._chat(mock_get, {
            'reply': '落到第二卷',
            'target_volume_number': 2,
            'patch_list': [{'path': 'goal', 'op': 'set', 'value': '第二卷新目标'}],
        })

        self.assertEqual(complete['edits_applied'], 1)
        target.refresh_from_db()
        self.assertEqual(target.plan['goal'], '第二卷新目标')
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['goal'], '原目标')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_target_volume_missing_skipped(self, mock_get):
        """目标卷不存在时跳过该组 patch 并计入总数"""
        self._seed_plan(self.volume)
        _, complete = self._chat(mock_get, {
            'reply': '目标卷不存在',
            'patch_list': [{
                'path': 'goal', 'op': 'set', 'value': 'X', 'target_volume_number': 99,
            }],
        })

        self.assertEqual(complete['edits_applied'], 0)
        self.assertEqual(complete['edits_total'], 1)
        self.assertIsNone(complete['target_volume'])

    @patch('apps.volume.views.get_llm_client')
    def test_chat_target_volume_locked_skipped(self, mock_get):
        """目标卷已锁定时跳过该组 patch"""
        target = _create_volume(
            self.project, self.outline, version=1, volume_number=2,
            title='第二卷', is_locked=True,
        )
        self._seed_plan(self.volume)
        original = self._seed_plan(target, title='第二卷', start=31, end=60)

        _, complete = self._chat(mock_get, {
            'reply': '目标卷已锁定',
            'patch_list': [{
                'path': 'goal', 'op': 'set', 'value': 'X', 'target_volume_number': 2,
            }],
        })

        self.assertEqual(complete['edits_applied'], 0)
        self.assertEqual(complete['edits_total'], 1)
        target.refresh_from_db()
        self.assertEqual(target.plan['goal'], original['goal'])

    @patch('apps.volume.views.get_llm_client')
    def test_chat_legacy_volume_without_plan(self, mock_get):
        """存量 Markdown 卷（无 plan）也能承载顶层字段 patch"""
        _, complete = self._chat(mock_get, {
            'reply': '补了目标',
            'patch_list': [{'path': 'goal', 'op': 'set', 'value': '新目标'}],
        })

        self.assertEqual(complete['edits_applied'], 1)
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.plan['goal'], '新目标')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_invalid_patch_shape_error(self, mock_get):
        """结构校验不通过（patch 缺 path）时走 error 分支"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'reply': 'x', 'patch_list': [{'op': 'set'}]},
                        raw_content='{}'),
        ])
        response = self._post(ApiVolumeVersionChatView, {
            'message': '改一下', 'current_volume_number': 1,
        }, version=1)
        events = _read_sse(response)
        self.assertIn('error', [e['type'] for e in events])

    def test_chat_missing_message(self):
        """缺少消息内容返回400"""
        response = self._post(ApiVolumeVersionChatView, {}, version=1)
        self.assertEqual(response.status_code, 400)

    def test_chat_locked_version_blocked(self):
        """锁定版本拒绝对话"""
        self.volume.is_locked = True
        self.volume.save(update_fields=['is_locked'])
        response = self._post(ApiVolumeVersionChatView, {
            'message': '改一下', 'current_volume_number': 1,
        }, version=1)
        self.assertEqual(response.status_code, 400)


class ApiVolumeVersionSaveViewTest(TestCase):
    """ApiVolumeVersionSaveView / ApiVolumeVersionDetailView.put — 版本保存"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('volume_save_user')
        self.project = _create_project(self.user, '版本保存项目')
        self.outline = _create_outline(self.project)

    def _post(self, view, data, **url_kwargs):
        request = self.factory.post(
            '/x/', data=json.dumps(data), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=self.project.pk, **url_kwargs)

    def test_save_as_new_version(self):
        """另存为新版本"""
        response = self._post(ApiVolumeVersionSaveView, {
            'outline_version_id': self.outline.pk,
            'volumes': [{'volume_number': 1, 'title': '觉醒', 'chapter_count': 10}],
        }, version=0)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['version'], 1)
        self.assertEqual(Volume.objects.count(), 1)

    def test_save_invalid_volumes(self):
        """卷数据为空返回400"""
        response = self._post(ApiVolumeVersionSaveView, {'volumes': []}, version=0)
        self.assertEqual(response.status_code, 400)

    def test_detail_put_overwrite(self):
        """PUT 覆盖保存当前版本"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        request = self.factory.put(
            '/x/',
            data=json.dumps({
                'outline_version_id': self.outline.pk,
                'volumes': [
                    {'volume_number': 1, 'title': '觉醒', 'chapter_count': 12, 'content': '新内容'},
                    {'volume_number': 2, 'title': '风云', 'chapter_count': 8, 'content': '卷二内容'},
                ],
            }),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionDetailView.as_view()(
            request, project_id=self.project.pk, version=1,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Volume.objects.filter(
                volume_version__project=self.project, volume_version__version=1).count(), 2)

    def _put_overwrite(self, volumes):
        request = self.factory.put(
            '/x/',
            data=json.dumps({
                'outline_version_id': self.outline.pk,
                'volumes': volumes,
            }),
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiVolumeVersionDetailView.as_view()(
            request, project_id=self.project.pk, version=1,
        )

    def test_detail_put_stale_updated_at_returns_409(self):
        """D8：expected_updated_at 与库中值不一致 → 409，且整批不落库"""
        volume = _create_volume(
            self.project, self.outline, version=1, volume_number=1,
            title='第1卷', chapter_count=30,
        )
        response = self._put_overwrite([{
            'id': volume.pk, 'volume_number': 1, 'title': '改名',
            'chapter_count': 12, 'expected_updated_at': '2000-01-01 00:00:00',
        }])
        self.assertEqual(response.status_code, 409)
        self.assertFalse(json.loads(response.content)['success'])
        volume.refresh_from_db()
        self.assertEqual(volume.title, '第1卷')
        self.assertEqual(volume.chapter_count, 30)

    def test_detail_put_matching_updated_at_succeeds(self):
        """D8：expected_updated_at 与库中值一致时正常覆盖保存"""
        volume = _create_volume(
            self.project, self.outline, version=1, volume_number=1,
            title='第1卷', chapter_count=30,
        )
        stamp = VolumeService.volume_to_dict(volume)['updated_at']
        response = self._put_overwrite([{
            'id': volume.pk, 'volume_number': 1, 'title': '改名',
            'chapter_count': 12, 'expected_updated_at': stamp,
        }])
        self.assertEqual(response.status_code, 200)
        volume.refresh_from_db()
        self.assertEqual(volume.title, '改名')
        self.assertEqual(volume.chapter_count, 12)

    def test_detail_put_without_plan_preserves_legacy_content(self):
        """存量 Markdown 卷：未提交 `plan` 时 content 原样保留（Q3 零迁移）

        前端编辑弹窗对未改结构化字段的卷不提交 `plan`；若误提交空 `plan`，
        写入口会按「整卷清空」处理，把存量快照抹掉。
        """
        volume = _create_volume(
            self.project, self.outline, version=1, volume_number=1,
            title='第1卷', content='# 第1卷\n\n存量 Markdown 快照',
        )
        response = self._put_overwrite([{
            'id': volume.pk, 'volume_number': 1, 'title': '改名',
            'chapter_count': 12,
        }])
        self.assertEqual(response.status_code, 200)
        volume.refresh_from_db()
        self.assertEqual(volume.title, '改名')
        self.assertEqual(volume.content, '# 第1卷\n\n存量 Markdown 快照')
        self.assertEqual(volume.plan, {})

    def test_detail_put_plain_fields_do_not_break_optimistic_lock(self):
        """D8 回归：卷号 / 锁定态落库不得抢先顶高 `updated_at`

        前端在弹窗打开时记下 `updated_at`，保存时回传；`volume_number` /
        `is_locked` 的 `save(update_fields=[..., 'updated_at'])` 会把 `auto_now`
        顶到「现在」。若这步早于内容写入，乐观锁就会拿「现在」比对旧时间戳 →
        每次保存都误判 409。此处把库中时间回拨 10 分钟，制造跨秒边界。
        """
        volume = _create_volume(
            self.project, self.outline, version=1, volume_number=1,
            title='第1卷', chapter_count=30,
        )
        Volume.objects.filter(pk=volume.pk).update(
            updated_at=timezone.now() - timedelta(minutes=10))
        volume.refresh_from_db()
        stamp = VolumeService.volume_to_dict(volume)['updated_at']

        response = self._put_overwrite([{
            'id': volume.pk, 'volume_number': 1, 'title': '改名',
            'chapter_count': 12, 'is_locked': False,
            'expected_updated_at': stamp,
        }])

        self.assertEqual(response.status_code, 200)
        volume.refresh_from_db()
        self.assertEqual(volume.title, '改名')
        self.assertEqual(volume.chapter_count, 12)
        self.assertEqual(volume.volume_number, 1)


class ApiVolumeVersionListViewLLMTest(_VolumeLLMTestCase):
    """ApiVolumeVersionListView.post — Phase 1 结构分析并落库卷规划"""

    @patch('apps.volume.views.get_llm_client')
    def test_generate_flow_events_and_vars(self, mock_get):
        """Phase 1：分析大纲 → 落库卷规划 → 停止（不再自动逐卷生成）"""
        plan = {
            'total_chapters': 20,
            'volumes': [
                {'volume_number': 1, 'title': '觉醒', 'chapter_count': 10,
                 'description': '本卷涵盖第1章至第10章。', 'summary': '摘要1'},
                {'volume_number': 2, 'title': '风云', 'chapter_count': 10,
                 'description': '本卷涵盖第11章至第20章。', 'summary': '摘要2'},
            ],
        }
        analysis_client = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"volumes":', raw_content='{"volumes":'),
            LLMResponse(type='json', data=plan, raw_content=json.dumps(plan)),
        ])
        mock_get.return_value = analysis_client

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        types = [e['type'] for e in events]
        self.assertIn('analysis', types)
        self.assertIn('complete', types)
        # 原始 JSON 流实时转发给前端（生成遮罩内预览）
        chunks = [e for e in events if e['type'] == 'chunk']
        self.assertEqual([c['content'] for c in chunks], ['{"volumes":'])
        self.assertLess(types.index('chunk'), types.index('analysis'))
        # Phase 2 / Phase 3 已拆分到单卷接口与校验评分接口
        self.assertNotIn('volume', types)
        self.assertNotIn('phase3_result', types)

        analysis_event = [e for e in events if e['type'] == 'analysis'][0]
        self.assertEqual(analysis_event['total_volumes'], 2)
        self.assertEqual(analysis_event['total_chapters'], 20)

        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['version'], 2)
        self.assertEqual(complete['volume_count'], 2)

        # 仅调用一次 LLM（结构分析）
        mock_get.assert_called_once()
        analysis_kwargs = mock_get.call_args.kwargs
        self.assertEqual(analysis_kwargs['scene'], 'volume_structure_analyze')
        self.assertEqual(analysis_kwargs['response_format'], ResponseFormat.JSON)
        # schema 在 mimo / openai 上于语法层强约束卷结构（其余 provider 自动降级 json_object）
        self.assertEqual(analysis_kwargs['json_schema'], VOLUME_STRUCTURE_SCHEMA)
        # 走 stream_structured（三轮 JSON 容错），提示词变量已插值进 messages
        analysis_call = analysis_client.calls[0]
        self.assertEqual(analysis_call['method'], 'stream_structured')
        self.assertEqual(analysis_call['preferred_keys'], ('volumes',))
        joined = '\n'.join(str(m.content) for m in analysis_call['messages'])
        self.assertIn('测试大纲内容', joined)

        # 卷规划已落库：content 为空，summary = description
        saved = Volume.objects.filter(
            volume_version__project=self.project, volume_version__version=2,
        ).order_by('volume_number')
        self.assertEqual(saved.count(), 2)
        self.assertEqual(saved[0].title, '觉醒')
        self.assertEqual(saved[0].summary, '本卷涵盖第1章至第10章。')
        self.assertEqual(saved[0].chapter_count, 10)
        # 预估区间（±20%）由后端按预估章数派生落库，供 Phase 2 定稿约束
        self.assertEqual(saved[0].chapter_budget_min, 8)
        self.assertEqual(saved[0].chapter_budget_max, 12)
        self.assertEqual(saved[0].content, '')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_splits_oversized_volume_via_llm(self, mock_get):
        """Stage 1 产出 200 章的卷 → Stage 2 调 LLM 按剧情拆为 120+80 后一起落库

        第二个 LLM 调用（`volume_split`）与结构分析共用同一 SSE 流，落库在拆分之后，
        因此卷列表与章号一次定稿。
        """
        structure = {
            'total_chapters': 220,
            'volumes': [
                {'volume_number': 1, 'title': '北境争锋', 'chapter_count': 200,
                 'description': '本卷涵盖第1章至第200章。', 'summary': '摘要1'},
                {'volume_number': 2, 'title': '王庭之争', 'chapter_count': 20,
                 'description': '本卷涵盖第201章至第220章。', 'summary': '摘要2'},
            ],
        }
        split = {'volumes': [
            {'title': '北境争锋（上）', 'chapter_count': 120,
             'description': '初入北境，建立势力。', 'summary': '上'},
            {'title': '北境争锋（下）', 'chapter_count': 80,
             'description': '蛰伏反击，统一北境。', 'summary': '下'},
        ]}
        client = _FakeLLMClient(stream_batches=[
            [LLMResponse(type='chunk', data='{"volumes":', raw_content='{"volumes":'),
             LLMResponse(type='json', data=structure, raw_content=json.dumps(structure))],
            [LLMResponse(type='chunk', data='{"volumes":', raw_content='{"volumes":'),
             LLMResponse(type='json', data=split, raw_content=json.dumps(split))],
        ])
        mock_get.return_value = client

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        statuses = [e['message'] for e in events if e['type'] == 'status']
        self.assertTrue(any('正在按剧情拆分' in m for m in statuses), statuses)
        self.assertTrue(any('已按剧情拆为2卷' in m for m in statuses), statuses)

        analysis = [e for e in events if e['type'] == 'analysis'][0]
        self.assertEqual(analysis['total_volumes'], 3)
        self.assertEqual(analysis['total_chapters'], 220)
        self.assertEqual(analysis['split_reports'][0]['by'], 'llm')
        self.assertEqual(analysis['split_reports'][0]['parts'], [120, 80])

        saved = Volume.objects.filter(
            volume_version__project=self.project, volume_version__version=2,
        ).order_by('volume_number')
        self.assertEqual([v.title for v in saved],
                         ['北境争锋（上）', '北境争锋（下）', '王庭之争'])
        self.assertEqual([v.chapter_count for v in saved], [120, 80, 20])
        # 拆分后的子卷同样带 ±20% 预估区间（按拆分后的章数派生）
        self.assertEqual([(v.chapter_budget_min, v.chapter_budget_max) for v in saved],
                         [(96, 144), (64, 96), (16, 24)])

        # 第 2 次调用走 volume_split 场景 + 拆分 schema；章号区间已插值进提示词
        self.assertEqual(mock_get.call_count, 2)
        split_kwargs = mock_get.call_args_list[1].kwargs
        self.assertEqual(split_kwargs['scene'], 'volume_split')
        self.assertEqual(split_kwargs['json_schema'], VOLUME_SPLIT_SCHEMA)
        joined = '\n'.join(str(m.content) for m in client.calls[1]['messages'])
        self.assertIn('第1章 至 第200章', joined)

    @patch('apps.volume.views.get_llm_client')
    def test_generate_falls_back_to_even_split(self, mock_get):
        """LLM 拆分方案不合规时按体量均分兜底，不阻断落库"""
        structure = {
            'total_chapters': 200,
            'volumes': [
                {'volume_number': 1, 'title': '北境争锋', 'chapter_count': 200,
                 'description': '本卷涵盖第1章至第200章。', 'summary': '摘要1'},
            ],
        }
        bad_split = {'volumes': [
            {'title': '北境争锋（上）', 'chapter_count': 130,
             'description': '上', 'summary': '上'},
            {'title': '北境争锋（下）', 'chapter_count': 70,
             'description': '下', 'summary': '下'},
        ]}
        client = _FakeLLMClient(stream_batches=[
            [LLMResponse(type='json', data=structure, raw_content=json.dumps(structure))],
            [LLMResponse(type='json', data=bad_split, raw_content=json.dumps(bad_split))],
        ])
        mock_get.return_value = client

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        self.assertEqual(events[-1]['type'], 'complete')
        analysis = [e for e in events if e['type'] == 'analysis'][0]
        self.assertEqual(analysis['split_reports'][0]['by'], 'fallback')
        saved = Volume.objects.filter(
            volume_version__project=self.project, volume_version__version=2,
        ).order_by('volume_number')
        self.assertEqual([v.chapter_count for v in saved], [100, 100])

    @patch('apps.volume.views.get_llm_client')
    def test_generate_rejects_story_arc_over_300(self, mock_get):
        """单卷 >300 章时直接返回 error 要求重新生成，不进入 Stage 2 也不落库"""
        plan = {
            'total_chapters': 350,
            'volumes': [
                {'volume_number': 1, 'title': '超长卷', 'chapter_count': 350,
                 'description': '本卷涵盖第1章至第350章。', 'summary': '摘要'},
            ],
        }
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=plan, raw_content=json.dumps(plan)),
        ])

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('350章', events[-1]['message'])
        self.assertIn('重新生成卷结构', events[-1]['message'])
        # 只调了一次（结构分析），未进入 Stage 2
        mock_get.assert_called_once()
        self.assertFalse(Volume.objects.filter(
            volume_version__project=self.project, volume_version__version=2,
        ).exists())

    @patch('apps.volume.views.get_llm_client')
    def test_generate_analysis_empty_plan(self, mock_get):
        """分析结果无 volumes 时返回 error"""
        empty_plan = {'total_chapters': 0, 'volumes': []}
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=empty_plan, raw_content=json.dumps(empty_plan)),
        ])

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_stream_without_result(self, mock_get):
        """流只有 chunk、没有最终结果时返回 error"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"volumes"', raw_content='{"volumes"'),
        ])

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        chunks = [e for e in events if e['type'] == 'chunk']
        self.assertEqual([c['content'] for c in chunks], ['{"volumes"'])
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_repair_status_forwarded(self, mock_get):
        """修复 / 重生成阶段的 status 事件透传到生成遮罩，最终仍成功落库"""
        plan = {'total_chapters': 10, 'volumes': [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 10,
             'description': '本卷涵盖第1章至第10章。', 'summary': '摘要'},
        ]}
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"vol', raw_content='{"vol'),
            LLMResponse(type='status', data='输出格式异常，正在尝试修复…'),
            LLMResponse(type='json', data=plan, raw_content=json.dumps(plan)),
        ])

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        statuses = [e.get('message') for e in events if e['type'] == 'status']
        self.assertIn('输出格式异常，正在尝试修复…', statuses)
        self.assertEqual(events[-1]['type'], 'complete')
        self.assertTrue(Volume.objects.filter(
            volume_version__project=self.project, title='觉醒',
        ).exists())

    def test_generate_missing_outline_version(self):
        """缺少 outline_version_id 返回400"""
        response = self._post(ApiVolumeVersionListView, {})
        self.assertEqual(response.status_code, 400)

    @patch('apps.volume.views.get_llm_client')
    def test_generate_plan_fields_fallback(self, mock_get):
        """卷号 / 总章数自洽，但标题 / 描述为空时使用兜底值落库"""
        plan = {
            'total_chapters': 10,
            'volumes': [
                {'volume_number': 1, 'title': '', 'summary': '仅有摘要',
                 'description': '', 'chapter_count': 10},
            ],
        }
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=plan, raw_content=json.dumps(plan)),
        ])

        _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        saved = Volume.objects.filter(
            volume_version__project=self.project, volume_version__version=2).first()
        self.assertIsNotNone(saved)
        self.assertEqual(saved.volume_number, 1)
        self.assertEqual(saved.title, '第1卷')
        self.assertEqual(saved.summary, '仅有摘要')
        self.assertEqual(saved.chapter_count, 10)
        self.assertEqual(saved.content, '')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_invalid_structure_rejected(self, mock_get):
        """卷号不连续 / 总章数与分卷对不上时 post_validate 兜底，不落库"""
        plan = {
            'total_chapters': 20,
            'volumes': [
                {'volume_number': 0, 'title': '觉醒', 'chapter_count': 10,
                 'description': '本卷涵盖第1章至第10章。', 'summary': '摘要'},
            ],
        }
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=plan, raw_content=json.dumps(plan)),
        ])

        events = _read_sse(self._post(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        ))

        self.assertEqual(events[-1]['type'], 'error')
        self.assertFalse(Volume.objects.filter(
            volume_version__project=self.project, volume_version__version=2).exists())


class ApiVolumeVersionEvaluateViewTest(_VolumeLLMTestCase):
    """ApiVolumeVersionEvaluateView — Phase 3 结构校验 + LLM 质量评分"""

    @patch('apps.volume.views.get_llm_client')
    def test_evaluate_with_llm(self, mock_get):
        """LLM 评分成功时返回 LLM 结果"""
        self.volume.content = '卷大纲内容' * 50
        self.volume.save(update_fields=['content'])

        eval_data = {
            'score': 88,
            'dimensions': {'coherence': 28, 'chapter_numbering': 22,
                           'richness': 20, 'format': 18},
            'issues': ['第1卷与第2卷衔接不自然'],
            'suggestions': ['建议补充过渡段落'],
        }
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data=eval_data, raw_content=json.dumps(eval_data),
        ))

        response = self._post(ApiVolumeVersionEvaluateView, {}, version=1)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.assertTrue(data['llm_used'])
        self.assertEqual(data['quality']['score'], 88)
        self.assertEqual(data['quality']['issues'], ['第1卷与第2卷衔接不自然'])
        self.assertIn('validation', data)

        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'volume_quality_eval')
        self.assertEqual(kwargs['task_type'], 'volume_quality_eval')

    @patch('apps.volume.views.get_llm_client')
    def test_evaluate_llm_error_fallback(self, mock_get):
        """LLM 调用异常时回退本地规则评分"""
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))

        response = self._post(ApiVolumeVersionEvaluateView, {}, version=1)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(data['llm_used'])
        self.assertIn('score', data['quality'])

    @patch('apps.volume.views.get_llm_client')
    def test_evaluate_llm_invalid_result_fallback(self, mock_get):
        """LLM 返回内容缺少 score 时回退本地规则评分"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='text', data='not a json', raw_content='not a json',
        ))

        response = self._post(ApiVolumeVersionEvaluateView, {}, version=1)
        data = json.loads(response.content)

        self.assertFalse(data['llm_used'])
        self.assertIn('score', data['quality'])

    def test_evaluate_missing_version(self):
        """版本不存在返回404"""
        response = self._post(ApiVolumeVersionEvaluateView, {}, version=99)
        self.assertEqual(response.status_code, 404)


# ========== 覆盖率补充测试 ==========

class VolumeServiceParseExtraTest(TestCase):
    """VolumeService 解析方法容错分支补充测试"""

    def test_parse_analysis_json_regex_invalid(self):
        """正则提取到 JSON 片段但解析失败，返回空列表"""
        result = VolumeService.parse_analysis_json('前缀 {不是合法JSON} 后缀')
        self.assertEqual(result, [])

    def test_parse_json_object_empty(self):
        """空文本返回 None"""
        self.assertIsNone(VolumeService.parse_json_object(''))

    def test_parse_json_object_plain_dict(self):
        """纯 JSON 对象解析"""
        self.assertEqual(VolumeService.parse_json_object('{"a": 1}'), {'a': 1})

    def test_parse_json_object_non_dict(self):
        """顶层为数组时返回 None"""
        self.assertIsNone(VolumeService.parse_json_object('[1, 2]'))

    def test_parse_json_object_from_text(self):
        """从带前后缀的文本中提取 JSON 对象"""
        self.assertEqual(
            VolumeService.parse_json_object('结果：{"score": 90} 完毕'),
            {'score': 90},
        )

    def test_parse_json_object_regex_invalid(self):
        """文本中的 JSON 片段非法时返回 None"""
        self.assertIsNone(VolumeService.parse_json_object('结果：{不是JSON}'))

    def test_parse_volumes_from_llm_output_from_text(self):
        """从带前后缀文本中提取 volumes 列表"""
        text = '前缀 {"volumes": [{"title": "卷一"}, {"title": "卷二"}]} 后缀'
        result = VolumeService.parse_volumes_from_llm_output(text)
        self.assertEqual(len(result), 2)

    def test_parse_volumes_from_llm_output_from_text_single(self):
        """从带前后缀文本中提取单个卷对象"""
        text = '前缀 {"title": "卷一", "chapter_count": 30} 后缀'
        result = VolumeService.parse_volumes_from_llm_output(text)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['title'], '卷一')

    def test_parse_volumes_from_llm_output_regex_invalid(self):
        """文本中的 JSON 片段非法时返回空列表"""
        result = VolumeService.parse_volumes_from_llm_output('前缀 {非法} 后缀')
        self.assertEqual(result, [])


class VolumeServiceQualityExtraTest(TestCase):
    """VolumeService 质量评分格式分支补充测试"""

    def test_format_issue_penalty(self):
        """标题长度异常触发格式维度扣分"""
        volumes = [
            {'volume_number': 1, 'title': '一', 'chapter_count': 30,
             'content': 'x' * 600, 'summary': '摘要'},
        ]
        validation = VolumeService.validate_structure(volumes)
        result = VolumeService.evaluate_quality(volumes, validation)
        self.assertLess(result['dimensions']['format'], 10)


class VolumeServiceVersionOpsTest(TestCase):
    """save_version_overwrite / toggle_version_lock 测试"""

    def setUp(self):
        self.user = _create_user('volume_ops_user')
        self.project = _create_project(self.user, '版本操作项目')
        self.outline = _create_outline(self.project)

    def _vv(self, version=1):
        """取被测卷版本实体（覆盖保存以卷版本为操作对象）"""
        return VolumeService.get_volume_version(self.project, version)

    def test_save_overwrite_locked_version(self):
        """整版本锁定时拒绝覆盖保存"""
        _create_volume(self.project, self.outline, version=1, is_locked=True)
        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 10},
        ])
        self.assertFalse(ok)
        self.assertIn('锁定', msg)

    def test_save_overwrite_missing_locked_volume(self):
        """提交数据缺少已锁定卷时拒绝"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        _create_volume(self.project, self.outline, version=1, volume_number=2,
                       title='锁定卷', is_locked=True)
        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'volume_number': 1, 'title': '觉醒', 'chapter_count': 10},
        ])
        self.assertFalse(ok)
        self.assertIn('锁定卷', msg)

    def test_save_overwrite_keeps_locked_content(self):
        """已锁定卷被提交时保留原内容"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        _create_volume(self.project, self.outline, version=1, volume_number=2,
                       title='锁定卷', content='原始锁定内容', is_locked=True)
        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'volume_number': 2, 'title': '改动标题', 'chapter_count': 5, 'content': '新内容'},
        ])
        self.assertTrue(ok)
        self.assertIsNone(msg)
        saved = Volume.objects.get(
            volume_version__project=self.project, volume_version__version=1, volume_number=2)
        self.assertEqual(saved.title, '锁定卷')
        self.assertEqual(saved.content, '原始锁定内容')
        self.assertTrue(saved.is_locked)

    def test_toggle_version_lock_empty(self):
        """版本不存在返回 None"""
        self.assertIsNone(VolumeService.toggle_version_lock(self.project, 99))

    # ---------- R-c：按 id upsert（避免 CASCADE 级联删章） ----------

    def _add_chapter(self, volume, number=1, content='正文'):
        from apps.chapter.models import ChapterList
        return ChapterList.objects.create(
            volume=volume, chapter_number=number, title=f'第{number}章',
            summary='概述', content=content, status=ChapterList.STATUS_DRAFT,
        )

    def test_save_overwrite_upsert_keeps_volume_id_and_chapters(self):
        """提交项含 id 时更新原记录：卷 id 稳定、章节不被级联删除

        章节只写概述（`content` 留空）：P3 正文保护只管正文，概述不锁章数，
        故本例仍可提交新的 `chapter_count`；有正文的拒绝路径见 `test_save_overwrite_rejects_chapter_count_change_with_content`。
        """
        volume = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self._add_chapter(volume, content='')

        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'id': volume.pk, 'volume_number': 1, 'title': '改名后的卷', 'chapter_count': 20},
        ])

        self.assertTrue(ok)
        self.assertIsNone(msg)
        saved = Volume.objects.get(pk=volume.pk)
        self.assertEqual(saved.title, '改名后的卷')
        self.assertEqual(saved.chapter_count, 20)
        self.assertEqual(saved.chapter_list.count(), 1)

    def test_save_overwrite_rejects_chapter_count_change_with_content(self):
        """P3 正文保护：已有正文的卷提交改章数 → 整版拒绝，且未产生任何写入"""
        volume = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self._add_chapter(volume)

        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'id': volume.pk, 'volume_number': 1, 'title': '改名后的卷', 'chapter_count': 20},
        ])

        self.assertFalse(ok)
        self.assertIn('已有正文章节', msg)
        self.assertIn('章数已定稿', msg)
        saved = Volume.objects.get(pk=volume.pk)
        self.assertEqual(saved.title, '第1卷')      # 标题也未被写入
        self.assertEqual(saved.chapter_count, 30)   # 章数未被改动

    def test_save_overwrite_allows_same_chapter_count_with_content(self):
        """提交同值章数不算「改」，有正文也放行（只改标题）"""
        volume = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self._add_chapter(volume)

        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'id': volume.pk, 'volume_number': 1, 'title': '改名后的卷', 'chapter_count': 30},
        ])

        self.assertTrue(ok)
        self.assertIsNone(msg)
        self.assertEqual(Volume.objects.get(pk=volume.pk).title, '改名后的卷')

    def test_save_overwrite_allows_chapter_count_change_without_content(self):
        """章节只写概述（无正文）时仍可调整章数"""
        volume = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self._add_chapter(volume, content='')

        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'id': volume.pk, 'volume_number': 1, 'title': '第1卷', 'chapter_count': 24},
        ])

        self.assertTrue(ok)
        self.assertIsNone(msg)
        self.assertEqual(Volume.objects.get(pk=volume.pk).chapter_count, 24)

    def test_save_overwrite_rejects_deleting_volume_with_chapters(self):
        """P10：未提交即视为删除，但已有章节的卷拒绝删除"""
        volume = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self._add_chapter(volume)

        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'volume_number': 2, 'title': '另一卷', 'chapter_count': 10},
        ])

        self.assertFalse(ok)
        self.assertIn('无法删除', msg)
        self.assertIn('1 个章节', msg)
        self.assertTrue(Volume.objects.filter(pk=volume.pk).exists())

    def test_save_overwrite_deletes_volume_without_chapters(self):
        """未提交且无章节的卷按删除处理"""
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        _create_volume(self.project, self.outline, version=1, volume_number=2)

        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'volume_number': 1, 'title': '保留卷', 'chapter_count': 10},
        ])

        self.assertTrue(ok)
        self.assertIsNone(msg)
        self.assertEqual(
            list(Volume.objects.filter(
                volume_version__project=self.project, volume_version__version=1)
                 .values_list('volume_number', flat=True)),
            [1],
        )

    def test_save_overwrite_renumber_swap(self):
        """卷号互换（顺延重排）不会撞 unique_together"""
        first = _create_volume(self.project, self.outline, version=1, volume_number=1)
        second = _create_volume(self.project, self.outline, version=1, volume_number=2)

        ok, msg = VolumeService.save_version_overwrite(self._vv(), [
            {'id': first.pk, 'volume_number': 2, 'title': '第一卷', 'chapter_count': 10},
            {'id': second.pk, 'volume_number': 1, 'title': '第二卷', 'chapter_count': 10},
        ])

        self.assertTrue(ok)
        self.assertIsNone(msg)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.volume_number, 2)
        self.assertEqual(second.volume_number, 1)

    def test_update_volume_assigns_all_fields(self):
        """update_volume 按提交数据写回字段（`content` 不再接受外部写入，R9）"""
        volume = _create_volume(self.project, self.outline, version=1, volume_number=1,
                                content='原大纲')
        VolumeService.update_volume(volume, {
            'id': volume.pk, 'volume_number': 1, 'title': '新标题',
            'summary': '新摘要', 'chapter_count': 7, 'content': '新大纲',
        })
        volume.refresh_from_db()
        self.assertEqual(volume.title, '新标题')
        self.assertEqual(volume.summary, '新摘要')
        self.assertEqual(volume.chapter_count, 7)
        # content 只由 plan 派生：提交的 content 被忽略，存量快照保持原值
        self.assertEqual(volume.content, '原大纲')

    def test_check_volumes_deletable_without_chapters(self):
        """无章节时护栏放行"""
        volume = _create_volume(self.project, self.outline, version=1, volume_number=1)
        self.assertIsNone(VolumeService.check_volumes_deletable([volume]))
        self.assertIsNone(VolumeService.check_volumes_deletable([]))

    def test_toggle_version_lock(self):
        """切换整版本锁定状态"""
        _create_volume(self.project, self.outline, version=1, is_locked=False)
        self.assertTrue(VolumeService.toggle_version_lock(self.project, 1))
        self.assertFalse(VolumeService.toggle_version_lock(self.project, 1))


class VolumeGenerationTargetTest(TestCase):
    """resolve_generation_target：Phase 1 落库目标对「空版本」的复用规则"""

    def setUp(self):
        self.user = _create_user('gen_target_user')
        self.project = _create_project(self.user, '落库目标项目')
        self.outline = _create_outline(self.project)

    def test_reuse_empty_version(self):
        """未删除 + 同一大纲 + 尚无卷 → 直接复用（「新增版本」的空载体）"""
        empty = make_volume_version(self.project, self.outline, version=1)
        target = VolumeService.resolve_generation_target(self.project, self.outline, empty.pk)
        self.assertEqual(target.pk, empty.pk)

    def test_new_when_version_has_volumes(self):
        """版本已有卷 → 不复用，另建新版本，避免覆盖已有内容"""
        vol = _create_volume(self.project, self.outline, version=1, volume_number=1)
        target = VolumeService.resolve_generation_target(
            self.project, self.outline, vol.volume_version.pk)
        self.assertNotEqual(target.pk, vol.volume_version.pk)
        self.assertEqual(target.version, 2)

    def test_new_when_version_deleted(self):
        """版本已软删 → 不复用（回收站版本不得被复活写入）"""
        empty = make_volume_version(self.project, self.outline, version=1)
        empty.is_deleted = True
        empty.deleted_at = timezone.now()
        empty.save(update_fields=['is_deleted', 'deleted_at'])
        target = VolumeService.resolve_generation_target(self.project, self.outline, empty.pk)
        self.assertNotEqual(target.pk, empty.pk)
        self.assertEqual(target.version, 2)

    def test_new_when_outline_differs(self):
        """版本绑定的是别的大纲 → 不复用（否则会把落库结果挂到错的大纲上）"""
        other_outline = _create_outline(self.project, content='另一条大纲', version=2)
        empty = make_volume_version(self.project, other_outline, version=1)
        target = VolumeService.resolve_generation_target(self.project, self.outline, empty.pk)
        self.assertNotEqual(target.pk, empty.pk)
        self.assertEqual(target.version, 2)
        self.assertEqual(target.outline_id, self.outline.pk)

    def test_new_when_version_other_project(self):
        """版本属于别的项目 → 不复用"""
        other_user = _create_user('gen_target_other')
        other_project = _create_project(other_user, '他人项目')
        other_outline = _create_outline(other_project)
        empty = make_volume_version(other_project, other_outline, version=1)
        target = VolumeService.resolve_generation_target(self.project, self.outline, empty.pk)
        self.assertNotEqual(target.pk, empty.pk)
        self.assertEqual(target.project_id, self.project.pk)

    def test_new_without_version_id(self):
        """未传版本 id（历史调用口径）→ 新建版本"""
        target = VolumeService.resolve_generation_target(self.project, self.outline, None)
        self.assertEqual(target.version, 1)
        self.assertEqual(target.outline_id, self.outline.pk)


class VolumeOutlineBindingTest(TestCase):
    """R5 门禁：卷只能关联已锁定大纲、有内容版本禁止换大纲"""

    def setUp(self):
        self.user = _create_user('volume_binding_user')
        self.project = _create_project(self.user, '关联校验项目')
        self.outline = _create_outline(self.project)
        self.other_outline = _create_outline(self.project, content='另一条大纲', version=2)
        self.other_project = _create_project(self.user, '其他项目')
        self.other_project_outline = _create_outline(self.other_project)

    def test_validate_outline_binding_ok(self):
        """已锁定大纲合法"""
        self.assertIsNone(VolumeService.validate_outline_binding(self.project, self.outline))

    def test_validate_outline_binding_none(self):
        """缺少大纲返回错误"""
        self.assertEqual(VolumeService.validate_outline_binding(self.project, None), '缺少关联大纲')

    def test_validate_outline_binding_other_project(self):
        """跨项目大纲被拒绝"""
        self.assertEqual(
            VolumeService.validate_outline_binding(self.project, self.other_project_outline),
            '大纲不属于当前项目',
        )

    def test_validate_outline_binding_deleted(self):
        """已删除大纲被拒绝"""
        self.outline.is_deleted = True
        self.outline.save(update_fields=['is_deleted'])
        self.assertEqual(
            VolumeService.validate_outline_binding(self.project, self.outline),
            '关联大纲已被删除',
        )

    def test_validate_outline_binding_unlocked(self):
        """未锁定大纲被拒绝（卷只能选锁定大纲）"""
        unlocked = _create_outline(self.project, content='未锁定大纲', version=3, is_locked=False)
        self.assertEqual(
            VolumeService.validate_outline_binding(self.project, unlocked),
            '卷只能关联已锁定的大纲，请先锁定大纲',
        )

    def test_validate_outline_switch_same_outline_ok(self):
        """换同一大纲合法"""
        _create_volume(self.project, self.outline, version=1, content='已有内容')
        vv = VolumeService.get_volume_version(self.project, 1)
        self.assertIsNone(VolumeService.validate_outline_switch(vv, self.outline.pk))

    def test_validate_outline_switch_no_volumes_ok(self):
        """版本无卷时可绑定任意大纲"""
        vv = make_volume_version(self.project, self.outline, version=1)
        self.assertIsNone(VolumeService.validate_outline_switch(vv, self.outline.pk))

    def test_validate_outline_switch_empty_version_allowed(self):
        """版本卷内容全空时允许换大纲"""
        _create_volume(self.project, self.outline, version=1, content='')
        vv = VolumeService.get_volume_version(self.project, 1)
        self.assertIsNone(VolumeService.validate_outline_switch(vv, self.other_outline.pk))

    def test_validate_outline_switch_content_blocks(self):
        """版本已有内容时禁止换大纲"""
        _create_volume(self.project, self.outline, version=1, content='已有内容')
        vv = VolumeService.get_volume_version(self.project, 1)
        self.assertEqual(
            VolumeService.validate_outline_switch(vv, self.other_outline.pk),
            '该版本已有卷内容，无法更换来源大纲；请使用「另存新版」',
        )

    def test_validate_outline_switch_missing_version(self):
        """卷版本不存在返回错误"""
        self.assertEqual(
            VolumeService.validate_outline_switch(None, self.outline.pk),
            '卷版本不存在',
        )

    def test_volume_version_single_outline_is_structural(self):
        """同一卷版本只可能指向一条大纲（outline 是 VolumeVersion 的 FK，D1/§5）"""
        vv = make_volume_version(self.project, self.outline, version=1)
        _create_volume(self.project, self.outline, version=1, volume_number=1)
        _create_volume(self.project, self.outline, version=1, volume_number=2)
        vv.refresh_from_db()
        self.assertEqual(vv.outline_id, self.outline.pk)
        # 同版本下所有卷共享同一卷版本 → 大纲天然唯一
        self.assertEqual(
            set(Volume.objects.filter(volume_version=vv).values_list('volume_version_id', flat=True)),
            {vv.pk},
        )


class VolumeViewProjectErrorTest(_VolumeLLMTestCase):
    """各视图 get_project 失败分支（项目不存在）"""

    def _post_bad_project(self, view, data=None, **url_kwargs):
        request = self.factory.post(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=999999, **url_kwargs)

    def _put_bad_project(self, view, data=None, **url_kwargs):
        request = self.factory.put(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=999999, **url_kwargs)

    def _delete_bad_project(self, view, **url_kwargs):
        request = self.factory.delete('/x/')
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=999999, **url_kwargs)

    def test_generate_project_error(self):
        response = self._post_bad_project(ApiVolumeGenerateView, {}, volume_id=self.volume.pk)
        self.assertEqual(response.status_code, 404)

    def test_optimize_project_error(self):
        response = self._post_bad_project(
            ApiVolumeOptimizeView, {'version': 1, 'volume_title': '觉醒'},
        )
        self.assertEqual(response.status_code, 404)

    def test_chat_project_error(self):
        response = self._post_bad_project(
            ApiVolumeVersionChatView, {'message': 'hi'}, version=1,
        )
        self.assertEqual(response.status_code, 404)

    def test_finalize_project_error(self):
        response = self._post_bad_project(ApiVolumeVersionFinalizeView, {}, version=1)
        self.assertEqual(response.status_code, 404)

    def test_evaluate_project_error(self):
        response = self._post_bad_project(ApiVolumeVersionEvaluateView, {}, version=1)
        self.assertEqual(response.status_code, 404)

    def test_save_project_error(self):
        response = self._post_bad_project(ApiVolumeVersionSaveView, {
            'volumes': [{'volume_number': 1, 'title': '觉醒', 'chapter_count': 10}],
        }, version=0)
        self.assertEqual(response.status_code, 404)

    def test_list_post_project_error(self):
        response = self._post_bad_project(
            ApiVolumeVersionListView, {'outline_version_id': self.outline.pk},
        )
        self.assertEqual(response.status_code, 404)

    def test_create_project_error(self):
        response = self._post_bad_project(
            ApiVolumeVersionCreateView, {'outline_version_id': self.outline.pk},
        )
        self.assertEqual(response.status_code, 404)

    def test_detail_put_project_error(self):
        response = self._put_bad_project(ApiVolumeVersionDetailView, {
            'volumes': [{'volume_number': 1, 'title': '觉醒', 'chapter_count': 10}],
        }, version=1)
        self.assertEqual(response.status_code, 404)

    def test_detail_delete_project_error(self):
        response = self._delete_bad_project(ApiVolumeVersionDetailView, version=1)
        self.assertEqual(response.status_code, 404)


class ApiVolumeViewBranchTest(_VolumeLLMTestCase):
    """视图分支补充测试"""

    def test_optimize_missing_version(self):
        """缺少 version 返回400"""
        response = self._post(ApiVolumeOptimizeView, {'volume_title': '觉醒'})
        self.assertEqual(response.status_code, 400)

    def test_optimize_locked_single_volume_blocked(self):
        """单卷锁定时拒绝优化该卷"""
        _create_volume(self.project, self.outline, version=1, volume_number=2, is_locked=True)
        response = self._post(ApiVolumeOptimizeView, {
            'version': 1, 'volume_number': 2, 'volume_title': '卷二',
        })
        self.assertEqual(response.status_code, 400)

    def test_chat_invalid_volume_number(self):
        """current_volume_number 非法返回400"""
        response = self._post(ApiVolumeVersionChatView, {
            'message': 'hi', 'current_volume_number': 'abc',
        }, version=1)
        self.assertEqual(response.status_code, 400)

    def test_chat_locked_current_volume_blocked(self):
        """当前选中卷已锁定返回400"""
        _create_volume(self.project, self.outline, version=1, volume_number=2, is_locked=True)
        response = self._post(ApiVolumeVersionChatView, {
            'message': 'hi', 'current_volume_number': 2,
        }, version=1)
        self.assertEqual(response.status_code, 400)

    def test_finalize_missing_version(self):
        """锁定不存在的版本返回404"""
        response = self._post(ApiVolumeVersionFinalizeView, {}, version=99)
        self.assertEqual(response.status_code, 404)

    @patch('apps.volume.views.get_llm_client')
    def test_chat_context_messages_string_list(self, mock_get):
        """context_messages 为 JSON 字符串（列表）时解析历史"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'reply': 'ok', 'patch_list': []}, raw_content='{}'),
        ])
        events = _read_sse(self._post(ApiVolumeVersionChatView, {
            'message': 'hi',
            'context_messages': json.dumps([
                {'role': 'user', 'content': '你好'},
                {'role': 'assistant', 'content': '在的'},
                'not-a-dict',
            ]),
        }, version=1))
        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['reply'], 'ok')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_context_messages_string_non_list(self, mock_get):
        """context_messages 解析结果非列表时置空"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'reply': 'ok', 'patch_list': []}, raw_content='{}'),
        ])
        events = _read_sse(self._post(ApiVolumeVersionChatView, {
            'message': 'hi',
            'context_messages': json.dumps({'role': 'user'}),
        }, version=1))
        complete = [e for e in events if e['type'] == 'complete'][0]
        self.assertEqual(complete['reply'], 'ok')

    @patch('apps.volume.views.get_llm_client')
    def test_chat_non_dict_result(self, mock_get):
        """结构化结果非 dict（校验不过）时返回 error"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=None, raw_content='{}'),
        ])
        events = _read_sse(self._post(ApiVolumeVersionChatView, {'message': 'hi'}, version=1))
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.volume.views.get_llm_client')
    @patch('apps.volume.views.VolumeService.apply_plan_patches',
           side_effect=RuntimeError('boom'))
    def test_chat_exception_emits_error(self, mock_apply, mock_get):
        """补丁应用异常时返回 error"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={
                'reply': 'x',
                'patch_list': [{'path': 'goal', 'op': 'set', 'value': '新目标'}],
            }, raw_content='{}'),
        ])
        events = _read_sse(self._post(ApiVolumeVersionChatView, {
            'message': 'hi', 'current_volume_number': 1,
        }, version=1))
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_stream_error_retried(self, mock_get):
        """单卷生成流异常重试耗尽后返回 error"""
        client = _FakeLLMClient(stream_error=RuntimeError('boom'))
        mock_get.return_value = client
        events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(events[-1]['type'], 'error')

    @patch('apps.volume.views.get_llm_client')
    def test_generate_save_error_emits_error(self, mock_get):
        """落库异常时返回 error"""
        plan = {
            'volume_number': 1, 'title': '第1卷', 'chapter_count': 30,
            'acts': [{'act_number': 1, 'title': '第一幕', 'start_chapter_number': 1,
                      'end_chapter_number': 30, 'summary': '摘要'}],
        }
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=plan, raw_content=json.dumps(plan, ensure_ascii=False)),
        ])
        with patch.object(Volume, 'save', side_effect=RuntimeError('boom')):
            events = _read_sse(self._post(ApiVolumeGenerateView, {}, volume_id=self.volume.pk))
        self.assertEqual(events[-1]['type'], 'error')


# ========== 卷版本生命周期（软删 / 恢复 / 继承 / 清理） ==========

class VolumeVersionLifecycleTest(TestCase):
    """卷版本生命周期：单版本软删 / 恢复保留数据；批量清理为物理删除"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('lifecycle_user')
        self.project = _create_project(self.user, title='卷版本生命周期项目')
        self.outline = _create_outline(self.project)
        self.vv1 = make_volume_version(self.project, self.outline, version=1)
        self.vv2 = make_volume_version(self.project, self.outline, version=2)
        _create_volume(self.project, self.outline, version=1)
        _create_volume(self.project, self.outline, version=2)
        self.character = Character.objects.create(
            project=self.project, name='林风', role_type='主角',
            volume_version=self.vv1,
        )

    def test_soft_delete_keeps_downstream_data(self):
        """软删版本：下游角色保留（不做物理删除），列表含已删除标记"""
        self.vv1.is_deleted = True
        self.vv1.save(update_fields=['is_deleted'])

        self.character.refresh_from_db()
        self.assertEqual(self.character.volume_version_id, self.vv1.pk)
        self.assertTrue(
            Character.objects.filter(pk=self.character.pk).exists()
        )
        # 列表保留已删除版本，并标记 is_deleted
        request = self.factory.get(f'/api/projects/{self.project.pk}/volume-versions/')
        force_authenticate(request, user=self.user)
        response = ApiVolumeVersionListView.as_view()(request, project_id=self.project.pk)
        items = json.loads(response.content)['versions']
        versions = [v['version'] for v in items]
        self.assertEqual(versions, [2, 1])
        self.assertTrue(items[1]['is_deleted'])

    def test_restore_version_makes_data_usable_again(self):
        """恢复版本：下游数据完整可用，且重新出现在选择器"""
        self.vv1.is_deleted = True
        self.vv1.save(update_fields=['is_deleted'])

        volume_version, err = VolumeService.restore_version(self.project, 1)

        self.assertIsNone(err)
        self.assertFalse(volume_version.is_deleted)
        self.assertEqual(
            VolumeService.get_volume_version(self.project, 1).pk, self.vv1.pk
        )
        self.assertEqual(
            list(Character.objects.filter(
                volume_version=self.vv1, is_deleted=False
            ).values_list('name', flat=True)),
            ['林风'],
        )
        self.assertEqual(VolumeService.get_version_volumes(self.project, 1).count(), 1)

    def test_restore_missing_version_returns_error(self):
        """恢复未被删除（或不存在）的版本 → 返回错误文案"""
        volume_version, err = VolumeService.restore_version(self.project, 1)
        self.assertIsNone(volume_version)
        self.assertEqual(err, '版本不存在或未被删除')


class ApiVolumeVersionInheritViewTest(TestCase):
    """POST /volume-versions/<version>/inherit/ 继承下游数据（懒复制，D5）"""

    def setUp(self):
        # 继承会触发知识库 / 图谱异步同步：屏蔽入队，避免测试依赖 Celery 与 embedder
        enqueue_patcher = patch('apps.knowledge.tasks._enqueue')
        self.enqueue = enqueue_patcher.start()
        self.addCleanup(enqueue_patcher.stop)

        self.factory = APIRequestFactory()
        self.user = _create_user('inherit_user')
        self.project = _create_project(self.user, title='继承测试项目')
        self.outline = _create_outline(self.project)
        self.vv1 = make_volume_version(self.project, self.outline, version=1)
        self.vv2 = make_volume_version(self.project, self.outline, version=2)

        self.character = Character.objects.create(
            project=self.project, name='林风', role_type='主角',
            volume_version=self.vv1, identity='青云门弟子',
        )
        self.event = TimelineEvent.objects.create(
            project=self.project, volume_version=self.vv1, title='入门大典',
            description='林风拜入青云门', start_year=1, start_month=1,
            end_year=1, end_month=1, location='青云城',
        )
        self.event.characters.set([self.character])

    def _post(self, version, body):
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volume-versions/{version}/inherit/',
            data=json.dumps(body), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiVolumeVersionInheritView.as_view()(
            request, project_id=self.project.pk, version=version
        )

    def test_inherit_copies_characters_and_events(self):
        """v1 → v2：复制角色与时间线事件，事件人物映射到目标版本角色"""
        response = self._post(2, {'source_version': 1})
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['characters'], 1)
        self.assertEqual(data['timeline_events'], 1)

        copied = Character.objects.get(volume_version=self.vv2, name='林风')
        self.assertNotEqual(copied.pk, self.character.pk)
        self.assertEqual(copied.identity, '青云门弟子')
        # 源角色仍在原位（懒复制不移动）
        self.assertTrue(
            Character.objects.filter(pk=self.character.pk, volume_version=self.vv1).exists()
        )

        event = TimelineEvent.objects.get(volume_version=self.vv2, title='入门大典')
        # 来源章节属于源卷版本，跨版本引用无意义 → 置空
        self.assertIsNone(event.chapter_id)
        self.assertEqual(
            list(event.characters.values_list('name', flat=True)), ['林风']
        )
        self.assertEqual(event.characters.first().volume_version_id, self.vv2.pk)

    def test_inherit_is_idempotent(self):
        """重复继承不产生副本（同名角色 / 同标题事件跳过）"""
        self._post(2, {'source_version': 1})
        response = self._post(2, {'source_version': 1})
        data = json.loads(response.content)

        self.assertEqual(data['characters'], 0)
        self.assertEqual(data['timeline_events'], 0)
        self.assertEqual(Character.objects.filter(volume_version=self.vv2).count(), 1)
        self.assertEqual(TimelineEvent.objects.filter(volume_version=self.vv2).count(), 1)

    def test_inherit_missing_source_version(self):
        """缺少 source_version → 400"""
        response = self._post(2, {})
        self.assertEqual(response.status_code, 400)

    def test_inherit_from_self_rejected(self):
        """不能从自身继承 → 400"""
        response = self._post(1, {'source_version': 1})
        self.assertEqual(response.status_code, 400)
        self.assertIn('不能从自身继承', json.loads(response.content)['message'])

    def test_inherit_source_not_found(self):
        """源版本不存在 → 404"""
        response = self._post(2, {'source_version': 99})
        self.assertEqual(response.status_code, 404)

    def test_inherit_target_not_found(self):
        """目标版本不存在 → 404"""
        response = self._post(99, {'source_version': 1})
        self.assertEqual(response.status_code, 404)


class ApiVolumeVersionRestoreViewTest(TestCase):
    """POST /volume-versions/<version>/restore/ 恢复软删版本（D8）"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('restore_user')
        self.project = _create_project(self.user, title='恢复测试项目')
        self.outline = _create_outline(self.project)
        self.vv1 = make_volume_version(self.project, self.outline, version=1)

    def _post(self, version):
        request = self.factory.post(
            f'/api/projects/{self.project.pk}/volume-versions/{version}/restore/'
        )
        force_authenticate(request, user=self.user)
        return ApiVolumeVersionRestoreView.as_view()(
            request, project_id=self.project.pk, version=version
        )

    def test_restore_deleted_version(self):
        """软删后恢复成功"""
        self.vv1.is_deleted = True
        self.vv1.save(update_fields=['is_deleted'])

        response = self._post(1)
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.vv1.refresh_from_db()
        self.assertFalse(self.vv1.is_deleted)

    def test_restore_alive_version_returns_400(self):
        """未被删除的版本恢复 → 400"""
        response = self._post(1)
        self.assertEqual(response.status_code, 400)
