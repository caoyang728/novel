"""提示词 JSON 约束守护单测

遍历 `JSON_SCENES`，断言每个 JSON 场景所属 app 的 `prompts.py` 中存在
含 `json` 输出结构约束的提示词，防止新增 JSON 场景时漏配格式约束
（`json_object` 强约束的有效前提是提示词已含 JSON 输出说明）。

新增 JSON 场景的 app 若未在 `_SCENE_PREFIX_APP` 登记，本测试会直接失败以提醒。
"""
import importlib
from collections import defaultdict

from django.test import SimpleTestCase

from agent.llm_scenes import JSON_SCENES

#: JSON 场景前缀 → 所属 app 包名（`prompts.py` 所在 app；新增 JSON 场景的 app 需在此登记）
_SCENE_PREFIX_APP = {
    'worldview': 'worldview',
    'character': 'characters',
    'timeline': 'timeline',
    'outline': 'outline',
    'volume': 'volume',
    'chapter': 'chapter',
    'note': 'note',
    'prompt': 'prompt',
}


def _resolve_app(scene: str):
    """按前缀解析 scene 所属 app；匹配失败返回 None"""
    for prefix in sorted(_SCENE_PREFIX_APP, key=len, reverse=True):
        if scene.startswith(prefix):
            return _SCENE_PREFIX_APP[prefix]
    return None


def _prompt_texts(mod):
    """提取模块内所有提示词文本（str 常量 / ChatPromptTemplate / (role, content) 元组）"""
    texts = []
    for val in vars(mod).values():
        if isinstance(val, str):
            texts.append(val)
        elif isinstance(val, tuple) and len(val) == 2 and isinstance(val[1], str):
            texts.append(val[1])
        elif hasattr(val, 'messages'):
            raw = getattr(val, 'messages', None)
            if isinstance(raw, list):
                for msg in raw:
                    content = getattr(msg, 'content', None) or (
                        msg[1] if isinstance(msg, (tuple, list)) and len(msg) >= 2 else None)
                    if isinstance(content, str):
                        texts.append(content)
    return texts


class PromptJsonGuardTest(SimpleTestCase):
    """巡检：JSON 场景的提示词必须含 json 输出约束"""

    def test_all_json_scenes_have_json_prompt(self):
        by_app = defaultdict(set)
        for scene in JSON_SCENES:
            app = _resolve_app(scene)
            self.assertIsNotNone(app, f'JSON_SCENES 场景 {scene} 未登记「前缀→app prompts」映射')
            by_app[app].add(scene)

        for app, scenes in sorted(by_app.items()):
            mod = importlib.import_module(f'apps.{app}.prompts')
            texts = _prompt_texts(mod)
            self.assertTrue(texts, f'apps/{app}/prompts.py 未解析到任何提示词文本')
            self.assertTrue(
                any('json' in t.lower() for t in texts),
                f'JSON 场景 {sorted(scenes)} 对应 apps/{app}/prompts.py 缺少 json 输出结构约束'
            )


#: patch 协议场景（reply 与 question 已拆开）→ 所属 app；strict schema 缺键即校验失败，须由提示词写死
_PATCH_PROTOCOL_SCENE_APPS = {
    'worldview_build': 'worldview',
    'outline_build': 'outline',
}


class PatchProtocolFieldGuardTest(SimpleTestCase):
    """巡检：patch 协议场景的提示词必须声明 reply / question 两个分档字段"""

    def test_patch_scenes_declare_reply_and_question(self):
        for scene, app in _PATCH_PROTOCOL_SCENE_APPS.items():
            mod = importlib.import_module(f'apps.{app}.prompts')
            text = '\n'.join(_prompt_texts(mod))
            self.assertIn('"reply"', text, f'{scene} 提示词未声明 reply 字段')
            self.assertIn('"question"', text, f'{scene} 提示词未声明 question 字段')