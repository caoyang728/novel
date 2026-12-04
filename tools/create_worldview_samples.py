"""为世界观相关提示词创建测试样本"""
import os
import sys
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'novel_agent.settings')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
django.setup()

from apps.prompt.models import PromptTestSample

def create_samples():
    # worldview.doc_build 测试样本
    doc_build_samples = [
        {'label': '修仙世界-初始构建', 'input_variables': {
            'current_doc': '',
            'novel_name': '灵气复苏',
            'user_input': '创建一个修仙世界观，包含三大宗门、修炼境界体系、灵气来源。',
        }},
        {'label': '修仙世界-补充设定', 'input_variables': {
            'current_doc': '# 世界观\n## 宗门\n- 天剑宗：以剑修闻名\n- 丹鼎派：擅长炼丹\n- 魔道联盟：反派势力\n## 修炼境界\n练气、筑基、金丹、元婴',
            'novel_name': '灵气复苏',
            'user_input': '补充灵气来源的设定，以及各个境界的突破条件。',
        }},
        {'label': '赛博朋克-初始构建', 'input_variables': {
            'current_doc': '',
            'novel_name': '霓虹都市',
            'user_input': '创建一个赛博朋克世界观，设定在2087年的新东京，巨型企业控制一切。',
        }},
        {'label': '末日废土-初始构建', 'input_variables': {
            'current_doc': '',
            'novel_name': '废土求生',
            'user_input': '创建一个末日废土世界观，核战后人类躲在地下城市，地表充满变异生物。',
        }},
        {'label': '星际帝国-初始构建', 'input_variables': {
            'current_doc': '',
            'novel_name': '星海征途',
            'user_input': '创建一个星际帝国世界观，人类已殖民十个星系，各星系独立自治。',
        }},
    ]

    for s in doc_build_samples:
        obj, created = PromptTestSample.objects.get_or_create(
            key='worldview.doc_build', label=s['label'],
            defaults={'input_variables': s['input_variables']}
        )
        print(f'worldview.doc_build / {s["label"]}: {"created" if created else "exists"}')

    # worldview.faction_extract 测试样本
    faction_samples = [
        {'label': '修仙世界阵营', 'input_variables': {
            'doc_content': '# 世界观\n## 宗门\n- 天剑宗：以剑修闻名，位于青云山脉\n- 丹鼎派：擅长炼丹，位于药王谷\n- 魔道联盟：反派势力，位于幽冥深渊\n## 修炼境界\n练气、筑基、金丹、元婴、化神、渡劫',
        }},
        {'label': '赛博朋克阵营', 'input_variables': {
            'doc_content': '# 世界观\n## 企业\n- 荒坂集团：军工巨头，控制军事力量\n- 暴恐机动队：执法机构\n- 地下黑客联盟：反抗组织\n## 区域\n- 富人区：企业高管居住\n- 贫民窟：普通市民居住',
        }},
        {'label': '末日废土阵营', 'input_variables': {
            'doc_content': '# 世界观\n## 势力\n- 地下城联盟：人类最后的避难所\n- 地表拾荒者：在废土求生的流浪者\n- 变异生物：核战后的产物\n## 资源\n- 净水：最珍贵的资源\n- 武器：自卫必需品',
        }},
        {'label': '星际帝国阵营', 'input_variables': {
            'doc_content': '# 世界观\n## 星系\n- 地球联邦：人类母星\n- 火星共和国：第一个殖民地\n- 外环星域：边远星系联盟\n## 军事\n- 星际舰队：联邦军事力量\n- 私掠船：合法海盗',
        }},
        {'label': '魔法学院阵营', 'input_variables': {
            'doc_content': '# 世界观\n## 学院\n- 格兰芬多：勇敢者学院\n- 斯莱特林：野心家学院\n- 拉文克劳：智者学院\n- 赫奇帕夫：忠诚者学院\n## 魔法体系\n元素魔法、召唤魔法、治愈魔法',
        }},
    ]

    for s in faction_samples:
        obj, created = PromptTestSample.objects.get_or_create(
            key='worldview.faction_extract', label=s['label'],
            defaults={'input_variables': s['input_variables']}
        )
        print(f'worldview.faction_extract / {s["label"]}: {"created" if created else "exists"}')

    print(f'\nTotal worldview samples: {PromptTestSample.objects.filter(key__startswith="worldview").count()}')
    print(f'Total all samples: {PromptTestSample.objects.count()}')

if __name__ == '__main__':
    create_samples()
