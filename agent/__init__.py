"""
Agent 模块 - 存放 agent 相关的文件
"""
from agent.llm import (
    LLM,
    LLMConfig,
    get_llm,
    remove_create_llm,
    call_llm_with_retry,
    remove_stream_llm_response,
    log_token_usage,
    remove_collect_llm_response,
)
from agent.llm_scenes import (
    LLM_SCENES,
    get_scene_config,
    get_scene_choices,
    get_grouped_scenes,
)
# 新封装层（阶段 1）
from agent.llm_client import (
    LLMClient,
    LLMResponse,
    ResponseFormat,
    get_llm_client,
    log_usage_record,
)
from agent.llm_sse import (
    llm_sse_response,
    sse_event,
    sse_response,
    ThinkStripper,
)
from agent.adapters import get_adapter
from agent.config import ConfigurationError, resolve_config, clip_config_params
from agent.parsers import ParseError, TruncatedError

__all__ = [
    # 旧实现（阶段 4 已按 D3 加 remove_ 前缀，后续版本删除）
    'LLM',
    'LLMConfig',
    'get_llm',
    'remove_create_llm',
    'call_llm_with_retry',
    'remove_stream_llm_response',
    'remove_collect_llm_response',
    'log_token_usage',
    # 场景
    'LLM_SCENES',
    'get_scene_config',
    'get_scene_choices',
    'get_grouped_scenes',
    # 新封装层
    'LLMClient',
    'LLMResponse',
    'ResponseFormat',
    'get_llm_client',
    'log_usage_record',
    'llm_sse_response',
    'sse_event',
    'sse_response',
    'ThinkStripper',
    'get_adapter',
    'ConfigurationError',
    'ParseError',
    'TruncatedError',
    'resolve_config',
    'clip_config_params',
]
