"""提示词取词入口

`apps.prompt` 的定位已收敛为「提示词清单 + 优化结果存档」：

- **运行时唯一真源是各 app 的 `prompts.py` 常量**，业务代码直接 `import` 使用，
  不经过本模块，也不再从数据库取词；
- 本模块只服务两类内部用途：
  1. `apps.prompt` 内的优化模块取「当前生产提示词」作为优化基线；
  2. 管理页详情 / 试渲染（`PromptRegistryService.render_preview`）。

约定：
- key 不在注册表 → 抛 `KeyError`（fail fast，D-17）；
- **不查库、不缓存**：`PromptRevision` 只是历史存档，不再参与取词。
"""
from dataclasses import dataclass

from loguru import logger

from apps.prompt.registry import get_prompt_def
from apps.prompt.rendering import render_prompt


@dataclass(frozen=True)
class PromptResolution:
    """一次取词的结果"""

    key: str
    system_prompt: str
    user_prompt_template: str
    source: str                 # 恒为 'code'（保留字段以兼容调用方）
    revision_id: int = None
    variables: tuple = ()


def get_prompt(key: str) -> PromptResolution:
    """按 key 取代码常量

    Raises:
        KeyError: key 不在注册表中（编码错误，fail fast）
    """
    definition = get_prompt_def(key)
    logger.debug(f'get_prompt: key={key} 使用代码常量（各 app prompts.py 为唯一真源）')
    return PromptResolution(
        key=definition.key,
        system_prompt=definition.system_prompt,
        user_prompt_template=definition.user_prompt_template,
        source='code',
        revision_id=None,
        variables=definition.variables,
    )


def build_prompt(key: str, variables: dict) -> tuple:
    """取词 + 渲染，返回 `(system, user)`"""
    resolved = get_prompt(key)
    system = render_prompt(resolved.system_prompt, variables, resolved.variables)
    user = render_prompt(resolved.user_prompt_template, variables, resolved.variables)
    return system, user
