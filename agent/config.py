"""
LLM 配置合并与裁剪

合并优先级（高 → 低）：
    1. 调用方 kwargs（临时覆盖）
    2. 用户场景配置（UserLLMConfig）
    3. 用户默认配置（LLMConfig，需 is_active + test_passed）
    4. 场景默认配置（LLM_SCENES）

同时返回**实际命中**的 `LLMConfig` 实例（D15 / P35），供计费使用。
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from loguru import logger

from agent.llm_scenes import GLOBAL_THINKING_OVERRIDE, get_scene_config


class ConfigurationError(ValueError):
    """LLM 配置缺失或非法（不可重试）"""


# 批量场景：不把 max_tokens 压到 8192，否则会截断（P57 / D28）
BATCH_SCENES = {
    'chapter_outline_generate',
    'volume_detail_expand',  # remove: 无活跃调用点（2026-09-26 死代码标记）
    'chapter_content_generate',
}

# 已知模型的输出 token 硬上限（按名称前缀匹配）
MODEL_MAX_OUTPUT_TOKENS = {
    # OpenAI
    'gpt-4o': 16384,
    'gpt-4.1': 32768,
    'gpt-4-turbo': 4096,
    'gpt-4': 8192,
    'gpt-3.5-turbo': 4096,
    # DeepSeek
    'deepseek-chat': 8192,
    'deepseek-reasoner': 65536,
    # Anthropic
    'claude-sonnet-4': 64000,
    'claude-opus-4': 32000,
    'claude-3-5-sonnet': 8192,
    'claude-3-5-haiku': 8192,
    'claude-3-opus': 4096,
    'claude-3-sonnet': 4096,
    'claude-3-haiku': 4096,
    # Qwen
    'qwen-max': 8192,
    'qwen-plus': 8192,
    # Gemini
    'gemini-1.5-pro': 8192,
    'gemini-1.5-flash': 8192,
    'gemini-2.0-flash': 8192,
}


#: 模型输出上限解析器（由 `apps.llm` 在 `AppConfig.ready()` 注入 DB 真源）
_model_cap_resolver = None

#: 厂商「输出上限超限」报错的解析规则（厂商给出的 N 即该模型真实上限）
_OUTPUT_LIMIT_PATTERNS = (
    re.compile(r'supports at most\s+(\d+)\s+completion tokens', re.I),
    re.compile(r'max_completion_tokens is too large:\s*(\d+)', re.I),
    re.compile(r'max_tokens is too large:\s*(\d+)', re.I),
)

#: 进程内学到的模型输出上限（来自厂商报错告知，优先级最高）
_learned_model_caps: Dict[str, int] = {}


def parse_output_limit_from_error(message: Optional[str]) -> Optional[int]:
    """从厂商报错文本中解析模型输出上限

    例：`max_completion_tokens is too large: 200000. This model supports at most
    131072 completion tokens` → `131072`。解析不出返回 `None`。

    厂商报错里给出的是**真实上限**，据此下调属于被动学习而非猜测，
    对任意未知模型都适用（不会破坏「未知模型不主动猜测」的约定）。
    """
    if not message:
        return None
    for pattern in _OUTPUT_LIMIT_PATTERNS:
        match = pattern.search(message)
        if not match:
            continue
        try:
            limit = int(match.group(1))
        except (TypeError, ValueError):  # pragma: no cover - 正则已保证为数字
            continue
        if limit > 0:
            return limit
    return None


def remember_model_cap(model: Optional[str], cap: Optional[int]) -> None:
    """记住厂商告知的模型输出上限（进程内缓存，避免每次调用都多付一次失败请求）"""
    if not model or not cap or cap <= 0:
        return
    _learned_model_caps[model.lower()] = int(cap)


def get_learned_model_cap(model: Optional[str]) -> Optional[int]:
    """取进程内学到的模型输出上限；没有则返回 `None`"""
    if not model:
        return None
    return _learned_model_caps.get(model.lower())


def forget_model_caps() -> None:
    """清空已学到的模型上限（测试用）"""
    _learned_model_caps.clear()


def register_model_cap_resolver(resolver) -> None:
    """注入模型输出上限解析器

    用注册器模式而非直接 import models：保持 `agent/` 层不依赖 Django。
    传入 `None` 可注销（测试用）。
    """
    global _model_cap_resolver
    _model_cap_resolver = resolver


def model_max_output_tokens(model: Optional[str]) -> Optional[int]:
    """查模型输出上限；未知模型返回 None（**不主动猜测、不裁剪**）

    优先级：进程内学到的厂商上限 → DB 精确模型名匹配（经注册器注入）→
    常量表前缀匹配 → None。

    `agent/` 层不依赖 Django（可独立于 web 运行、单测不建库），
    故 DB 真源通过 `register_model_cap_resolver` 由 `apps.llm` 在 `AppConfig.ready()` 注入。
    """
    if not model:
        return None
    # 0) 进程内学到的厂商真实上限（来自 400 报错告知，最可信）
    learned = get_learned_model_cap(model)
    if learned:
        return learned
    # 1) DB 真源（精确模型名）
    if _model_cap_resolver is not None:
        try:
            cap = _model_cap_resolver(model)
        except Exception as e:  # pragma: no cover - 解析器异常不应影响主流程
            logger.debug(f'[model_max_output_tokens] resolver 失败，回退常量表: {e}')
            cap = None
        if cap:
            return cap
    # 2) 回退常量表（含前缀匹配，兼容带日期后缀的模型名）
    lowered = model.lower()
    if lowered in MODEL_MAX_OUTPUT_TOKENS:
        return MODEL_MAX_OUTPUT_TOKENS[lowered]
    best_key = ''
    best_cap = None
    for key, cap in MODEL_MAX_OUTPUT_TOKENS.items():
        if lowered.startswith(key) and len(key) > len(best_key):
            best_key = key
            best_cap = cap
    return best_cap


def clip_config_params(params: Dict[str, Any], model: Optional[str] = None,
                       scene: Optional[str] = None) -> Dict[str, Any]:
    """按**模型硬上限**裁剪参数

    - 只裁剪"已知模型硬上限被超过"的情况；未知模型不猜测、不裁剪（避免功能倒退）
    - `o1` / `o3` / `o4` 系列强制 `temperature=1`
    - 批量场景（BATCH_SCENES）不会被压到 8192（P57 / D28）
    """
    result = dict(params)

    if model and model.lower().startswith(('o1', 'o3', 'o4')):
        result['temperature'] = 1

    max_tokens = result.get('max_tokens')
    if max_tokens:
        cap = model_max_output_tokens(model)
        if cap and max_tokens > cap:
            if scene in BATCH_SCENES:
                # 批量场景被裁剪意味着有截断风险（D28 / P57）：不无脑压到 8192，但需告警建议分段
                logger.warning(
                    f'[clip_config_params] 批量场景 {scene} 的 max_tokens {max_tokens} 超过模型 '
                    f'{model} 上限 {cap}，已裁剪至 {cap}（建议分段生成以防截断）'
                )
            else:
                logger.info(f'[clip_config_params] max_tokens {max_tokens} → {cap}（模型 {model} 硬上限，scene={scene}）')
            result['max_tokens'] = cap

    return result


@dataclass
class ResolvedConfig:
    """解析后的 LLM 配置"""

    params: Dict[str, Any] = field(default_factory=dict)
    provider: str = 'openai'
    model: str = ''
    scene: Optional[str] = None
    #: 实际命中的 LLMConfig 实例（计费用，可能为 None）
    llm_config: Any = None
    response_format: str = 'text'
    timeout: Optional[int] = None
    #: 思考档位（`none` / `low` / `medium` / `high`）；None 表示不注入，保持供应商默认
    thinking: Optional[str] = None

    @property
    def temperature(self) -> Optional[float]:
        return self.params.get('temperature')

    @property
    def max_tokens(self) -> Optional[int]:
        return self.params.get('max_tokens')


def resolve_config(user=None, scene: Optional[str] = None,
                   llm_config=None, **overrides: Any) -> ResolvedConfig:
    """解析最终配置

    Args:
        user: 当前用户
        scene: 场景标识
        llm_config: 指定使用的 LLMConfig（优先级高于用户默认配置）
        **overrides: 临时覆盖参数（temperature / max_tokens / timeout / model ...）

    Raises:
        ConfigurationError: 未配置 api_key 或 model
    """
    from apps.user.models import LLMConfig as UserLLMBaseConfig
    from apps.user.models import UserLLMConfig

    params: Dict[str, Any] = {}
    provider = 'openai'
    model = ''
    billing_config = None
    response_format = 'text'
    default_timeout = None
    thinking = None

    # 1. 场景默认配置
    if scene:
        scene_config = get_scene_config(scene)
        params['temperature'] = scene_config.get('default_temperature')
        params['max_tokens'] = scene_config.get('default_max_tokens')
        response_format = scene_config.get('response_format', 'text')
        default_timeout = scene_config.get('default_timeout')
        thinking = scene_config.get('default_thinking')

    def _apply_llm_config(cfg) -> None:
        """把 LLMConfig 的 api_key / base_url / model / provider 写入参数"""
        nonlocal provider, model, billing_config
        api_key = cfg.get_api_key()
        if api_key:
            params['api_key'] = api_key
        if cfg.base_url:
            params['base_url'] = cfg.base_url
        if cfg.model_name:
            params['model'] = cfg.model_name
            model = cfg.model_name
        provider = cfg.provider or provider
        billing_config = cfg

    # 2. 指定配置 或 用户默认配置
    if llm_config is not None:
        _apply_llm_config(llm_config)
    elif user:
        try:
            user_default_config = UserLLMBaseConfig.objects.filter(
                user=user, is_default=True, is_active=True, test_passed=True
            ).first()
            if user_default_config:
                _apply_llm_config(user_default_config)
        except Exception as e:
            logger.debug(f'[resolve_config] 读取用户默认配置失败: {e}')

    # 3. 用户场景配置
    if user and scene:
        try:
            user_scene_config = UserLLMConfig.objects.filter(user=user, task_type=scene).first()
            if user_scene_config:
                scene_llm_config = user_scene_config.llm_config
                if scene_llm_config and scene_llm_config.is_active and scene_llm_config.test_passed:
                    _apply_llm_config(scene_llm_config)
                # null 表示继承场景默认
                if user_scene_config.temperature is not None:
                    params['temperature'] = user_scene_config.temperature
                if user_scene_config.max_tokens is not None:
                    params['max_tokens'] = user_scene_config.max_tokens
        except Exception as e:
            logger.debug(f'[resolve_config] 读取用户场景配置失败: {e}')

    # 4. kwargs 最终覆盖
    params.update({k: v for k, v in overrides.items() if v is not None})
    if overrides.get('model'):
        model = overrides['model']
    if overrides.get('provider'):
        provider = overrides['provider']
    if overrides.get('thinking') is not None:
        thinking = overrides['thinking']
    # 4.5 临时全局关思考（`llm_scenes.GLOBAL_THINKING_OVERRIDE`）：压过场景默认与调用点入参，
    #    普通调用点一律遵循；置回 None 即恢复逐场景 / 逐调用点控制。
    if GLOBAL_THINKING_OVERRIDE:
        thinking = GLOBAL_THINKING_OVERRIDE
    timeout = overrides.get('timeout', default_timeout)
    params.pop('timeout', None)
    params.pop('provider', None)
    # thinking 不是 SDK 构造参数（要进 extra_body），不能混进 params 传给适配器
    params.pop('thinking', None)

    # 5. 校验（D16 / P36：保留 is_active / test_passed 门槛，但错误提示明确指向原因）
    if not params.get('api_key') and user and llm_config is None:
        try:
            blocked_config = UserLLMBaseConfig.objects.filter(user=user, is_default=True).first()
        except Exception as e:
            logger.debug(f'[resolve_config] 读取用户默认配置（门槛诊断）失败: {e}')
            blocked_config = None
        if blocked_config is not None:
            if not blocked_config.is_active:
                raise ConfigurationError(
                    '默认 LLM 配置已停用，请在「LLM 配置」页面启用后重试。'
                )
            if not blocked_config.test_passed:
                raise ConfigurationError(
                    '默认 LLM 配置尚未通过连接测试，请在「LLM 配置」页面点击「测试连接」通过后重试。'
                )
    if not params.get('api_key'):
        raise ConfigurationError(
            '未配置 LLM 服务商。请在「LLM 配置」页面添加并设置默认模型配置后重试。'
        )
    if not params.get('model'):
        raise ConfigurationError(
            '未配置 LLM 模型名称。请在「LLM 配置」页面添加并设置默认模型配置后重试。'
        )

    params = clip_config_params(params, model=params.get('model'), scene=scene)

    return ResolvedConfig(
        params=params,
        provider=provider,
        model=model,
        scene=scene,
        llm_config=billing_config,
        response_format=response_format,
        timeout=timeout,
        thinking=thinking,
    )
