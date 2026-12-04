from django.apps import AppConfig


class LLMModuleConfig(AppConfig):
    """LLM 域 app 配置

    类名刻意不用 `LlmConfig`——它与 `apps/user/models.py::LLMConfig`（模型）
    几乎同名，同时被 import 时极易误读。
    """

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.llm'
    verbose_name = 'LLM 域'

    def ready(self):
        """注册模型输出上限解析器（让 `agent/config.py` 拿到 DB 真源）

        用注册器模式而非直接 import，保持 `agent/` 层不依赖 Django。
        """
        from agent.config import register_model_cap_resolver

        from .services import resolve_model_cap

        register_model_cap_resolver(resolve_model_cap)
