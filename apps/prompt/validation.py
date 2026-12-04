"""
注册表构建期校验

同一份逻辑供三处使用：
- 单测（tests/test_registry.py）
- `manage.py check_prompts`（阶段 10）
- 部署 / CI 巡检

校验内容：
1. key 唯一、形如 `<app>.<purpose>`（小写 + 下划线 + 点号，且不含斜杠）；
2. `app` 合法（与 key 前缀一致）；
3. `llm_scene` 存在于 `agent.llm_scenes.LLM_SCENES`；
4. `system_prompt` / `user_prompt_template` / `system_prompt_suffix` 三者占位符的**并集** ⊆ `variables` 声明（字面文本花括号不参与校验）；
5. 单个提示词内 `variables` 名字不重复。
"""
import re

from agent.llm_scenes import LLM_SCENES
from apps.prompt.registry import _ALL_PROMPTS

#: 占位符语法：只认小写标识符（见 3.4 第 1 条）
PLACEHOLDER_RE = re.compile(r'\{([a-z][a-z0-9_]*)\}')

#: key 语法：<app>.<purpose>
KEY_RE = re.compile(r'^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$')


def extract_placeholders(text: str) -> set:
    """提取文本中的占位符（只认 `{小写标识符}`；中文 / 含空格的花括号不识别）"""
    return set(PLACEHOLDER_RE.findall(text or ''))


def validate_registry() -> list:
    """校验注册表；返回错误描述列表，**空列表 = 通过**"""
    errors = []
    seen_keys = set()

    for d in _ALL_PROMPTS:
        # 1. key 唯一
        if d.key in seen_keys:
            errors.append(f'key 重复：{d.key}')
        seen_keys.add(d.key)

        # 2. key 格式
        if '/' in d.key:
            errors.append(f'key 禁止包含斜杠：{d.key}')
        elif not KEY_RE.match(d.key):
            errors.append(f'key 必须形如 <app>.<purpose>（小写 + 下划线）：{d.key}')
        elif d.key.split('.', 1)[0] != d.app:
            errors.append(f'key 前缀与 app 不一致：key={d.key} app={d.app}')

        # 3. app 合法
        if not d.app:
            errors.append(f'app 不能为空：{d.key}')

        # 4. llm_scene 合法性
        if d.llm_scene and d.llm_scene not in LLM_SCENES:
            errors.append(f'llm_scene 未在 LLM_SCENES 登记：{d.key} -> {d.llm_scene}')

        # 5. variables 声明不重复
        declared = [v.name for v in d.variables]
        duplicates = {n for n in declared if declared.count(n) > 1}
        if duplicates:
            errors.append(f'variables 名字重复：{d.key} -> {sorted(duplicates)}')

        # 6. 模板占位符的并集 ⊆ 声明变量（system + user + 固定 system 后缀）
        placeholders = (
            extract_placeholders(d.system_prompt)
            | extract_placeholders(d.user_prompt_template)
            | extract_placeholders(getattr(d, 'system_prompt_suffix', ''))
        )
        unknown = placeholders - set(declared)
        if unknown:
            errors.append(f'模板中出现未声明的占位符：{d.key} -> {sorted(unknown)}')

    return errors
