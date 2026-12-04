"""LLM 服务商预设（**seed 源与兜底**，运行时真源已迁至 DB）

原为本模块的代码常量即「唯一真源」（P41 / D21）。现由
`apps/llm/models.py::ProviderPreset` / `ProviderModel` 承担运行时真源：

- 灌数据：`python manage.py seed_provider_presets`（幂等，支持 `--reset`）
- 读取：`apps/llm/services.py::get_provider_presets()`（DB 优先；**DB 为空时回退本表**）
- 消费链路：本表 → `LLMConfigService.get_all()` → `ApiLLMConfigView.get` → `LlmConfigView.vue`

因此修改本表**不再自动生效**，需重新跑 seed 命令（或在「服务商预设」弹窗里改）。

字段说明：
    name            展示名称
    base_url        默认 API 地址
    models          预设模型列表（含单价，单位：元/百万 Token）
    requires_proxy  是否需要代理 / 中转才能访问（前端展示提示）
    proxy_note      代理提示文案

模型项可选的 `max_output_tokens`（输出硬上限）本表未声明——该字段是
`agent/config.py::model_max_output_tokens` 的 DB 真源，由前端预设编辑弹窗维护。
"""

# 需要代理的服务商提示文案
_PROXY_NOTE = '该服务商在部分网络环境下需配置代理或使用中转地址'

PROVIDER_PRESETS = {
    'deepseek': {
        'name': 'DeepSeek',
        'base_url': 'https://api.deepseek.com',
        'requires_proxy': False,
        'proxy_note': '',
        'models': [
            {
                'name': 'deepseek-v4-flash',
                'label': 'deepseek-v4-flash',
                'input_price': 1,
                'output_price': 2,
                'cache_hit_price': 0.02,
            },
            {
                'name': 'deepseek-v4-pro',
                'label': 'deepseek-v4-pro',
                'input_price': 3,
                'output_price': 6,
                'cache_hit_price': 0.025,
            },
        ],
    },
    'openai': {
        'name': 'OpenAI',
        'base_url': 'https://api.openai.com/v1',
        'requires_proxy': True,
        'proxy_note': _PROXY_NOTE,
        'models': [
            {
                'name': 'gpt-4o',
                'label': 'GPT-4o',
                'input_price': 17.5,
                'output_price': 70,
                'cache_hit_price': 8.75,
            },
            {
                'name': 'gpt-4o-mini',
                'label': 'GPT-4o Mini',
                'input_price': 1.05,
                'output_price': 4.2,
                'cache_hit_price': 0.525,
            },
            {
                'name': 'o3',
                'label': 'o3',
                'input_price': 14,
                'output_price': 56,
                'cache_hit_price': 3.5,
            },
            {
                'name': 'o4-mini',
                'label': 'o4-mini',
                'input_price': 8.75,
                'output_price': 35,
                'cache_hit_price': 2.19,
            },
        ],
    },
    'anthropic': {
        'name': 'Anthropic',
        'base_url': 'https://api.anthropic.com',
        'requires_proxy': True,
        'proxy_note': _PROXY_NOTE,
        'models': [
            {
                'name': 'claude-sonnet-4-20250514',
                'label': 'Claude Sonnet 4',
                'input_price': 21,
                'output_price': 105,
                'cache_hit_price': 2.1,
            },
            {
                'name': 'claude-3-5-haiku-20241022',
                'label': 'Claude 3.5 Haiku',
                'input_price': 7,
                'output_price': 35,
                'cache_hit_price': 0.7,
            },
        ],
    },
    'qwen': {
        'name': '通义千问',
        'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'requires_proxy': False,
        'proxy_note': '',
        'models': [
            {
                'name': 'qwen-max',
                'label': 'Qwen Max',
                'input_price': 14,
                'output_price': 56,
                'cache_hit_price': 1.4,
            },
            {
                'name': 'qwen-plus',
                'label': 'Qwen Plus',
                'input_price': 1.4,
                'output_price': 5.6,
                'cache_hit_price': 0.14,
            },
            {
                'name': 'qwen-turbo',
                'label': 'Qwen Turbo',
                'input_price': 0.7,
                'output_price': 2.8,
                'cache_hit_price': 0.07,
            },
        ],
    },
    'gemini': {
        'name': 'Gemini',
        'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'requires_proxy': True,
        'proxy_note': _PROXY_NOTE,
        'models': [
            {
                'name': 'gemini-2.5-pro',
                'label': 'Gemini 2.5 Pro',
                'input_price': 9.38,
                'output_price': 37.5,
                'cache_hit_price': 2.34,
            },
            {
                'name': 'gemini-2.5-flash',
                'label': 'Gemini 2.5 Flash',
                'input_price': 0.98,
                'output_price': 3.92,
                'cache_hit_price': 0.245,
            },
        ],
    },
    'xiaomi': {
        'name': 'MiMo',
        'base_url': 'https://api.xiaomimimo.com/v1',
        'requires_proxy': False,
        'proxy_note': '',
        'models': [
            {
                'name': 'mimo-v2.5-pro',
                'label': 'MiMo V2.5 Pro',
                'input_price': 3,
                'output_price': 6,
                'cache_hit_price': 0.025,
            },
            {
                'name': 'mimo-v2.5',
                'label': 'MiMo V2.5',
                'input_price': 1,
                'output_price': 2,
                'cache_hit_price': 0.02,
            },
        ],
    },
    'doubao': {
        'name': '豆包',
        'base_url': 'https://ark.cn-beijing.volces.com/api/v3',
        'requires_proxy': False,
        'proxy_note': '',
        'models': [
            {
                'name': 'doubao-1-5-pro-256k-250115',
                'label': '豆包 1.5 Pro 256K',
                'input_price': 4,
                'output_price': 9,
                'cache_hit_price': 0.4,
            },
            {
                'name': 'doubao-1-5-lite-32k-250115',
                'label': '豆包 1.5 Lite 32K',
                'input_price': 0.8,
                'output_price': 2,
                'cache_hit_price': 0.08,
            },
            {
                'name': 'doubao-seed-1-6-thinking-250711',
                'label': '豆包 Seed 1.6 思维版',
                'input_price': 3,
                'output_price': 9,
                'cache_hit_price': 0.3,
            },
        ],
    },
    'hunyuan': {
        'name': '混元',
        'base_url': 'https://api.hunyuan.cloud.tencent.com/v1',
        'requires_proxy': False,
        'proxy_note': '',
        'models': [
            {
                'name': 'hunyuan-turbos-latest',
                'label': '混元 TurboS',
                'input_price': 1.5,
                'output_price': 6,
                'cache_hit_price': 0.15,
            },
            {
                'name': 'hunyuan-t1-latest',
                'label': '混元 T1',
                'input_price': 1,
                'output_price': 4,
                'cache_hit_price': 0.1,
            },
            {
                'name': 'hunyuan-large-latest',
                'label': '混元 Large',
                'input_price': 4,
                'output_price': 12,
                'cache_hit_price': 0.4,
            },
        ],
    },
}
