"""apps.prompt 优化模块测试公共基础设施

本模块不是测试模块（文件名不以 test_ 开头），只提供共享基类与假对象。
"""
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.chapter.models import ChapterList
from apps.outline.models import Outline
from apps.project.models import ProjectList
from apps.volume.tests.factory import make_volume, make_volume_version

SCORE_DIMENSIONS = {
    'content_quality': {'score': 8, 'reason': '内容不错'},
    'instruction_follow': {'score': 8, 'reason': '遵循指令'},
    'consistency': {'score': 8, 'reason': '一致性良好'},
    'structure': {'score': 8, 'reason': '结构完整'},
    'stability': {'score': 8, 'reason': '稳定'},
    'ai_writing_pattern': {'score': 8, 'reason': 'AI痕迹少'},
}


class _FakeResponse:
    """对齐 LLMResponse 契约"""

    def __init__(self, data=None, raw_content='', usage=None):
        self.type = 'text'
        self.data = data
        self.raw_content = raw_content
        self.usage = usage if usage is not None else {'input_tokens': 10, 'output_tokens': 20}
        self.model = 'fake-model'
        self.finish_reason = 'stop'
        self.response_metadata = {}


class _FakeLLMClient:
    """按场景返回不同结果的假客户端

    同时提供同步 `invoke` 与异步 `ainvoke`，覆盖 plan 12.4 的并发调用链路。
    """

    def __init__(self, scene=None, generated_text=None, variant_payload=None,
                 optimize_payload=None, score_payload=None):
        self.scene = scene
        self.generated_text = generated_text or ('正文内容' * 1200)
        self.variant_payload = variant_payload
        self.optimize_payload = optimize_payload
        self.score_payload = score_payload
        self.calls = []

    def _payload(self):
        """按场景返回 `(data, raw_content)`"""
        if self.scene == 'prompt_optimize_generate':
            payload = self.variant_payload if self.variant_payload is not None else {
                'analysis': '原始提示词整体清晰',
                'variants': [
                    {
                        'strategy': '结构重构型',
                        'system_prompt': '优化后的System Prompt A',
                        'user_prompt_template': '优化后的User Prompt A',
                        'changes': '重构了层次',
                        'self_reflection': {'clarity_score': 8, 'completeness_score': 8,
                                            'potential_issues': '无', 'overall_rating': 8.0},
                    },
                    {
                        'strategy': '细节增强型',
                        'system_prompt': '优化后的System Prompt B',
                        'user_prompt_template': '优化后的User Prompt B',
                        'changes': '补充了示例',
                        'self_reflection': {'clarity_score': 8, 'completeness_score': 8,
                                            'potential_issues': '无', 'overall_rating': 8.1},
                    },
                ],
                'recommended_indices': [0, 1],
            }
            return payload, json.dumps(payload, ensure_ascii=False)
        if self.scene == 'prompt_optimize_score':
            payload = self.score_payload if self.score_payload is not None else {
                'aggregate': {
                    'dimensions': SCORE_DIMENSIONS,
                    'total_score': 8.0,
                },
                'key_issues': ['问题A'],
                'strengths': ['优点A'],
                'feedback_summary': '整体反馈',
                'suggestions': [
                    {'target': 'structure', 'issue': '结构松散', 'suggestion': '增加分段', 'priority': 'high'},
                ],
            }
            return payload, json.dumps(payload, ensure_ascii=False)
        return None, self.generated_text

    def invoke(self, messages, response_format=None, **kwargs):
        self.calls.append({'messages': messages, 'response_format': response_format})
        data, raw_content = self._payload()
        return _FakeResponse(data, raw_content)

    async def ainvoke(self, messages, response_format=None, **kwargs):
        self.calls.append({'messages': messages, 'response_format': response_format})
        data, raw_content = self._payload()
        return _FakeResponse(data, raw_content)


def fake_llm_client_factory(**kwargs):
    """替换 services.get_llm_client 的工厂函数"""
    return _FakeLLMClient(scene=kwargs.get('scene'))


class PromptOptimizationTestCase(TestCase):
    """公共数据基类：用户 / 项目 / 大纲 / 卷 / 章节 / 测试集"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = User.objects.create_user(username='prompt_opt_user', password='testpass123')
        self.project = ProjectList.objects.create(user=self.user, title='提示词优化测试项目',
                                                  min_words_per_chapter=3000)
        self.outline = Outline.objects.create(project=self.project, content='测试大纲内容', version=1)
        self.volume_version = make_volume_version(self.project, self.outline, version=1)
        self.volume = make_volume(self.project, self.outline, version=1, volume_number=1, title='第一卷', summary='第一卷摘要', content='第一卷大纲内容', chapter_count=3)
        for number in (1, 2, 3):
            ChapterList.objects.create(
                volume=self.volume, chapter_number=number, title=f'第{number}章',
                summary=f'第{number}章概述', content=f'第{number}章正文',
                status=ChapterList.STATUS_DRAFT,
            )

        # D-16：创建测试集样例（每个 key 5 个）
        self._create_test_samples()

    def _create_test_samples(self):
        """为优化测试常用场景创建测试样例"""
        from apps.prompt.models import PromptTestSample

        test_data = {
            'chapter.content_generate': [
                {'label': '第1章-开局', 'input_variables': {
                    'chapter_number': 1, 'chapter_summary': '主角觉醒异能',
                    'chapter_title': '觉醒', 'volume_number': 1,
                    'volume_summary': '第一卷概述', 'volume_title': '崛起',
                    'prev_chapter_tail': '', 'next_chapters_context': '后续章节概述',
                    'prev_chapters_context': '', 'location_context': '城市',
                    'character_dynamic_states': '主角状态', 'character_trajectories': '主角轨迹',
                    'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': '',
                }},
                {'label': '第2章-冲突', 'input_variables': {
                    'chapter_number': 2, 'chapter_summary': '遇到第一个敌人',
                    'chapter_title': '冲突', 'volume_number': 1,
                    'volume_summary': '第一卷概述', 'volume_title': '崛起',
                    'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '后续章节概述',
                    'prev_chapters_context': '第1章内容', 'location_context': '战场',
                    'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹',
                    'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': '',
                }},
                {'label': '第3章-高潮', 'input_variables': {
                    'chapter_number': 3, 'chapter_summary': '击败敌人',
                    'chapter_title': '高潮', 'volume_number': 1,
                    'volume_summary': '第一卷概述', 'volume_title': '崛起',
                    'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '卷末',
                    'prev_chapters_context': '前两章内容', 'location_context': '宫殿',
                    'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹',
                    'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': '',
                }},
                {'label': '第4章-转折', 'input_variables': {
                    'chapter_number': 4, 'chapter_summary': '意外发现',
                    'chapter_title': '转折', 'volume_number': 1,
                    'volume_summary': '第一卷概述', 'volume_title': '崛起',
                    'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '后续章节概述',
                    'prev_chapters_context': '前三章内容', 'location_context': '密室',
                    'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹',
                    'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': '',
                }},
                {'label': '第5章-结局', 'input_variables': {
                    'chapter_number': 5, 'chapter_summary': '卷末收尾',
                    'chapter_title': '结局', 'volume_number': 1,
                    'volume_summary': '第一卷概述', 'volume_title': '崛起',
                    'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '',
                    'prev_chapters_context': '前四章内容', 'location_context': '城门',
                    'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹',
                    'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': '',
                }},
            ],
            'worldview.doc_build': [
                {'label': '科幻世界观', 'input_variables': {
                    'novel_name': '星际迷途',
                    'user_input': '创建一个硬科幻世界观',
                    'current_doc': '（首次构建，暂无现有文档）',
                }},
                {'label': '玄幻世界观', 'input_variables': {
                    'novel_name': '九天神帝',
                    'user_input': '创建一个东方玄幻世界观',
                    'current_doc': '（首次构建，暂无现有文档）',
                }},
                {'label': '都市世界观', 'input_variables': {
                    'novel_name': '都市医仙',
                    'user_input': '创建一个都市异能世界观',
                    'current_doc': '（首次构建，暂无现有文档）',
                }},
                {'label': '历史世界观', 'input_variables': {
                    'novel_name': '大唐风云',
                    'user_input': '创建一个唐朝历史世界观',
                    'current_doc': '（首次构建，暂无现有文档）',
                }},
                {'label': '末世世界观', 'input_variables': {
                    'novel_name': '末日求生',
                    'user_input': '创建一个丧尸末世世界观',
                    'current_doc': '（首次构建，暂无现有文档）',
                }},
            ],
            'note.polish': [
                {'label': '修仙草稿', 'input_variables': {
                    'title_section': '原标题：修仙开局', 'content': '主角穿越到修仙世界，发现自己是一个废材弟子。',
                }},
                {'label': '都市草稿', 'input_variables': {
                    'title_section': '原标题：都市逆袭', 'content': '被公司辞退后，意外获得了系统。',
                }},
                {'label': '科幻草稿', 'input_variables': {
                    'title_section': '', 'content': '2150年，人类已经殖民了火星。',
                }},
                {'label': '玄幻草稿', 'input_variables': {
                    'title_section': '原标题：大陆争霸', 'content': '五大帝国争霸，战火纷飞。',
                }},
                {'label': '悬疑草稿', 'input_variables': {
                    'title_section': '', 'content': '深夜，公寓里传来奇怪的声音。',
                }},
            ],
        }

        for key, samples in test_data.items():
            for sample in samples:
                PromptTestSample.objects.get_or_create(
                    key=key,
                    label=sample['label'],
                    defaults={'input_variables': sample['input_variables']},
                )

    def _auth_request(self, method, data=None):
        if method == 'get':
            request = self.factory.get('/x/')
        else:
            request = self.factory.post('/x/', data=data or {}, content_type='application/json')
        force_authenticate(request, user=self.user)
        return request


def patch_llm(fake=None):
    """patch services.get_llm_client，返回 patch 上下文"""
    return patch(
        'apps.prompt.services.get_llm_client',
        side_effect=fake_llm_client_factory if fake is None else fake,
    )
