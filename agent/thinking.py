"""统一「思考（推理）档位」参数

对外只暴露一个四档入参，内部翻译成各供应商的请求参数：

    thinking='none' | 'low' | 'medium' | 'high'

**两轴分离**（不消灭供应商差异，只做一层薄转换）：

- **开关轴** `thinking: {"type": "enabled" | "disabled"}`
  mimo（xiaomi）与 deepseek 的 **Chat Completions 文档参数**。
  xiaomi 侧已实测：`disabled` 下推理 token 3273 → 0（基线与探针同 prompt）。
- **强度轴** 扁平 `reasoning_effort`
  仅 deepseek（原生 low / high / max）与 openai（原生 low / medium / high）支持。

**能力缺口一律显式降级，不做假装**：

- mimo：Chat 端**只有开关、没有强度档**（官方文档明确 low/medium/high 效果一致）
  → `low` / `medium` / `high` 全部等价于「开」。
- deepseek：原生**无 `medium`** → 降级到 `high`；`high` 映射到其顶档 `max`。
- openai：`reasoning_effort` **无 `none`** → 请求关闭时跳过注入并告警。
- anthropic：档位语义不同（靠 `budget_tokens` 而非档位名）→ 本期不支持，跳过。
- 纯推理模型（`o1`/`o3`/`o4`、`deepseek-reasoner`）：**思考不可关** → 请求关闭时跳过。

与 `adapters.output_capability` 有一处**有意的不对称**：格式约束对未知 provider
保底可传（OpenAI 兼容端点基本都认 `json_object`），而思考参数对未知 provider
**一律不传** —— 各家字段名与取值差异大，乱传可能直接 400。
"""
from typing import Any, Dict, Optional

from loguru import logger

from agent.adapters import ANTHROPIC_PROVIDERS

#: 统一档位；`none` = 关闭思考
THINKING_NONE = 'none'
THINKING_LEVELS = (THINKING_NONE, 'low', 'medium', 'high')

#: 能力档位
THINKING_CAP_SWITCH = 'switch'   # 至少能开关（thinking.type）
THINKING_CAP_EFFORT = 'effort'   # 能开关 + 有强度档
THINKING_CAP_NONE = 'none'       # 不支持（不注入任何参数）

#: 接受 `thinking: {"type": ...}` 开关的 provider（Chat Completions 文档参数）
SWITCH_PROVIDERS = {'xiaomi', 'deepseek'}

#: 强度轴映射：provider → {统一档位: 原生 `reasoning_effort` 值}
EFFORT_LEVEL_MAP = {
    # deepseek 原生 low / high / max（无 medium，故 medium 降级到 high）
    'deepseek': {'low': 'low', 'medium': 'high', 'high': 'max'},
    # openai 原生 low / medium / high（无 none，故无法关闭思考）
    'openai': {'low': 'low', 'medium': 'medium', 'high': 'high'},
}

#: 思考**不可关闭**的模型名前缀（纯推理模型）
ALWAYS_REASONING_PREFIXES = ('o1', 'o3', 'o4', 'deepseek-reasoner')


def is_always_reasoning(model: Optional[str]) -> bool:
    """是否纯推理模型（思考无法关闭）"""
    return bool(model) and model.lower().startswith(ALWAYS_REASONING_PREFIXES)


def thinking_capability(provider: str, model: str = '') -> str:
    """返回 provider（结合 model）的思考控制能力档

    - `effort`：可开关且有强度档（deepseek / openai）
    - `switch`：只有开关（mimo）
    - `none`  ：不支持（anthropic / 未知 provider）
    """
    provider = (provider or '').lower()
    if provider in ANTHROPIC_PROVIDERS:
        return THINKING_CAP_NONE
    if provider in EFFORT_LEVEL_MAP:
        return THINKING_CAP_EFFORT
    if provider in SWITCH_PROVIDERS:
        return THINKING_CAP_SWITCH
    return THINKING_CAP_NONE


def thinking_kwargs(provider: str, model: str = '', level: str = '') -> Dict[str, Any]:
    """把统一档位翻译成该 provider 的请求参数

    Args:
        provider: 供应商标识
        model: 模型名（用于识别「思考不可关」的纯推理模型）
        level: `none` / `low` / `medium` / `high`

    Returns:
        可直接并入调用 kwargs 的字典（形如 `{'extra_body': {...}}`）；
        不支持的组合返回 `{}`（**静默跳过**，绝不向不认识的 provider 传猜测字段）。
    """
    level = (level or '').lower()
    if level not in THINKING_LEVELS:
        return {}
    provider = (provider or '').lower()
    cap = thinking_capability(provider, model)
    if cap == THINKING_CAP_NONE:
        logger.debug(
            f'[thinking] provider={provider} model={model} 不支持思考控制，'
            f'level={level} 已跳过'
        )
        return {}

    # 开关轴只对认得 `thinking.type` 的 provider 生效（openai 不认该字段）
    has_switch = provider in SWITCH_PROVIDERS
    body: Dict[str, Any] = {}
    if level == THINKING_NONE:
        if not has_switch or is_always_reasoning(model):
            # openai 只有 reasoning_effort（无 none 档）；纯推理模型本就关不掉
            logger.warning(
                f'[thinking] provider={provider} model={model} 无法关闭思考，'
                f'level=none 已跳过（保持供应商默认）'
            )
            return {}
        body['thinking'] = {'type': 'disabled'}
    else:
        if has_switch:
            body['thinking'] = {'type': 'enabled'}
        effort = (EFFORT_LEVEL_MAP.get(provider) or {}).get(level)
        if effort:
            body['reasoning_effort'] = effort

    return {'extra_body': body} if body else {}