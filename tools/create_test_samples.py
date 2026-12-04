"""手动创建测试样本（不依赖 LLM）"""
import os
import sys
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'novel_agent.settings')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
django.setup()

from apps.prompt.models import PromptTestSample

def create_samples():
    # note.polish 测试样本
    note_samples = [
        {'label': '修仙草稿', 'input_variables': {'title_section': '原标题：修仙开局', 'content': '主角穿越到修仙世界，发现自己是一个废材弟子。经过不懈努力，他终于觉醒了隐藏的天赋。'}},
        {'label': '都市草稿', 'input_variables': {'title_section': '原标题：都市逆袭', 'content': '被公司辞退后，意外获得了系统。从此人生开挂，逆袭成为商业巨头。'}},
        {'label': '科幻草稿', 'input_variables': {'title_section': '', 'content': '2150年，人类已经殖民了火星。我是一名普通的星际快递员，直到那天我收到了一个不该存在的包裹。'}},
        {'label': '玄幻草稿', 'input_variables': {'title_section': '原标题：大陆争霸', 'content': '五大帝国争霸，战火纷飞。作为一个小国的王子，我必须在乱世中求生存。'}},
        {'label': '悬疑草稿', 'input_variables': {'title_section': '', 'content': '深夜，公寓里传来奇怪的声音。我决定去一探究竟，却发现了一个惊天秘密。'}},
    ]

    for s in note_samples:
        obj, created = PromptTestSample.objects.get_or_create(
            key='note.polish', label=s['label'],
            defaults={'input_variables': s['input_variables']}
        )
        print(f'note.polish / {s["label"]}: {"created" if created else "exists"}')

    # chapter.content_generate 测试样本
    chapter_samples = [
        {'label': '第1章-觉醒', 'input_variables': {'chapter_number': 1, 'chapter_summary': '主角觉醒异能', 'chapter_title': '觉醒', 'volume_number': 1, 'volume_summary': '第一卷概述', 'volume_title': '崛起', 'prev_chapter_tail': '', 'next_chapters_context': '后续章节概述', 'prev_chapters_context': '', 'location_context': '城市', 'character_dynamic_states': '主角状态', 'character_trajectories': '主角轨迹', 'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': ''}},
        {'label': '第2章-冲突', 'input_variables': {'chapter_number': 2, 'chapter_summary': '遇到第一个敌人', 'chapter_title': '冲突', 'volume_number': 1, 'volume_summary': '第一卷概述', 'volume_title': '崛起', 'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '后续章节概述', 'prev_chapters_context': '第1章内容', 'location_context': '战场', 'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹', 'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': ''}},
        {'label': '第3章-高潮', 'input_variables': {'chapter_number': 3, 'chapter_summary': '击败敌人', 'chapter_title': '高潮', 'volume_number': 1, 'volume_summary': '第一卷概述', 'volume_title': '崛起', 'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '卷末', 'prev_chapters_context': '前两章内容', 'location_context': '宫殿', 'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹', 'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': ''}},
        {'label': '第4章-转折', 'input_variables': {'chapter_number': 4, 'chapter_summary': '意外发现', 'chapter_title': '转折', 'volume_number': 1, 'volume_summary': '第一卷概述', 'volume_title': '崛起', 'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '后续章节概述', 'prev_chapters_context': '前三章内容', 'location_context': '密室', 'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹', 'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': ''}},
        {'label': '第5章-结局', 'input_variables': {'chapter_number': 5, 'chapter_summary': '卷末收尾', 'chapter_title': '结局', 'volume_number': 1, 'volume_summary': '第一卷概述', 'volume_title': '崛起', 'prev_chapter_tail': '上一章结尾', 'next_chapters_context': '', 'prev_chapters_context': '前四章内容', 'location_context': '城门', 'character_dynamic_states': '角色状态', 'character_trajectories': '角色轨迹', 'relationship_subgraph': '', 'relevant_history': '', 'timeline_context': ''}},
    ]

    for s in chapter_samples:
        obj, created = PromptTestSample.objects.get_or_create(
            key='chapter.content_generate', label=s['label'],
            defaults={'input_variables': s['input_variables']}
        )
        print(f'chapter.content_generate / {s["label"]}: {"created" if created else "exists"}')

    print(f'\nTotal: {PromptTestSample.objects.count()} samples')

if __name__ == '__main__':
    create_samples()
