"""提示词清单 API 入参校验

- 长度上限与 `services.MAX_PROMPT_LENGTH` 保持一致（单字段 ≤ 200k）；
- `trim_whitespace=False`：提示词的前后空白 / 换行有意义，不能被 DRF 默认裁掉。
"""
from rest_framework import serializers

from apps.prompt.services import MAX_PROMPT_LENGTH


class RenderPreviewSerializer(serializers.Serializer):
    """POST /api/prompts/{key}/render/ 入参"""

    system_prompt = serializers.CharField(
        max_length=MAX_PROMPT_LENGTH, required=False, allow_blank=True, trim_whitespace=False,
    )
    user_prompt_template = serializers.CharField(
        max_length=MAX_PROMPT_LENGTH, required=False, allow_blank=True, trim_whitespace=False,
    )
    variables = serializers.DictField(required=False, default=dict)


class PromptTestSampleSerializer(serializers.ModelSerializer):
    """提示词测试样例序列化器"""

    class Meta:
        from apps.prompt.models import PromptTestSample
        model = PromptTestSample
        fields = ['id', 'key', 'label', 'input_variables', 'is_active', 'created_at', 'updated_at']
        read_only_fields = ['id', 'key', 'created_at', 'updated_at']


class PromptTestSampleCreateSerializer(serializers.Serializer):
    """新增测试样例入参"""

    label = serializers.CharField(max_length=256)
    input_variables = serializers.DictField(default=dict)

