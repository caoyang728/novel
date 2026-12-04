"""LLM 配置序列化器 — 输入校验 + 输出序列化"""
from rest_framework import serializers
from .models import LLMConfig, UserLLMConfig


# ==================== 输出 ====================

class LLMConfigReadSerializer(serializers.ModelSerializer):
    """LLM 配置输出（列表/详情通用）"""
    class Meta:
        model = LLMConfig
        fields = [
            'id', 'name', 'provider', 'model_name', 'base_url',
            'temperature', 'max_tokens', 'is_default', 'is_active',
            'input_price', 'output_price', 'cache_hit_price',
        ]


class TaskConfigReadSerializer(serializers.ModelSerializer):
    """场景任务配置输出（列表/详情通用）"""
    class Meta:
        model = UserLLMConfig
        fields = ['task_type', 'llm_config_id', 'temperature', 'max_tokens']


# ==================== 输入（创建/更新共用） ====================

class LLMConfigSerializer(serializers.Serializer):
    """创建 / 更新 LLM 配置 — config_id 存在则 update，否则 create"""
    config_id = serializers.IntegerField(required=False, default=None)
    name = serializers.CharField(max_length=100)
    provider = serializers.CharField(max_length=100)
    api_key_encrypted = serializers.CharField(max_length=1000, required=False, default='')
    base_url = serializers.CharField(max_length=500, required=False, default='')
    model_name = serializers.CharField(max_length=200)
    temperature = serializers.FloatField(default=0.7, min_value=0, max_value=2)
    max_tokens = serializers.IntegerField(default=4096, min_value=1, max_value=200000)
    input_price = serializers.FloatField(default=0, min_value=0)
    output_price = serializers.FloatField(default=0, min_value=0)
    cache_hit_price = serializers.FloatField(default=0, min_value=0)
    is_default = serializers.BooleanField(default=False)

    def create(self, validated_data):
        """创建 LLMConfig（不含 api_key / config_id）"""
        if not validated_data.get('api_key_encrypted'):
            raise serializers.ValidationError({'api_key_encrypted': '创建时必须提供 API 密钥'})
        validated_data.pop('api_key_encrypted', None)
        # config_id 是「创建/更新」判别用的请求字段，不是模型字段，必须剔除，否则 TypeError
        validated_data.pop('config_id', None)
        return LLMConfig.objects.create(**validated_data)

    def update(self, instance, validated_data):
        """批量赋值到 instance 并 save，返回 instance（api_key 由调用方从 validated_data 取）"""
        if validated_data.get('config_id') is None:
            raise serializers.ValidationError({'config_id': '更新时必须提供 config_id'})
        validated_data.pop('api_key_encrypted', '')
        validated_data.pop('config_id', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


# ==================== 其他操作 ====================

class LLMConfigDeleteSerializer(serializers.Serializer):
    """删除 LLM 配置"""
    config_id = serializers.IntegerField()


class LLMConfigToggleSerializer(serializers.Serializer):
    """启用/停用 LLM 配置"""
    config_id = serializers.IntegerField()
    is_active = serializers.BooleanField()


class LLMConfigTestSerializer(serializers.Serializer):
    """测试已保存配置的连通性"""
    config_id = serializers.IntegerField()


class LLMConfigTestParamsSerializer(serializers.Serializer):
    """用表单参数测试连通性（未保存）

    表单里没填的项（密钥 / 地址 / 模型）在带 config_id 时由服务层回退到已保存配置，
    因此这里都允许为空。
    """
    config_id = serializers.IntegerField(required=False, allow_null=True, default=None)
    api_key_encrypted = serializers.CharField(max_length=1000, required=False, default='')
    base_url = serializers.CharField(max_length=500, required=False, default='')
    model_name = serializers.CharField(max_length=200, required=False, default='')


class LLMTaskConfigSerializer(serializers.Serializer):
    """设置场景任务配置"""
    task_type = serializers.CharField(max_length=50)
    config_id = serializers.IntegerField(allow_null=True, required=False)
    temperature = serializers.FloatField(required=False, allow_null=True, default=None)
    max_tokens = serializers.IntegerField(required=False, allow_null=True, default=None)


# ==================== 认证 ====================

class LoginSerializer(serializers.Serializer):
    """登录"""
    username = serializers.CharField(max_length=150)
    password_encrypted = serializers.CharField(max_length=2000)

    def validate(self, attrs):
        from .rsa_utils import decrypt_password
        try:
            attrs['password'] = decrypt_password(attrs.pop('password_encrypted'))
        except Exception:
            raise serializers.ValidationError({'password_encrypted': '密码解密失败'})
        return attrs


class RegisterSerializer(serializers.Serializer):
    """注册"""
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password_encrypted = serializers.CharField(max_length=2000)
    password_confirm_encrypted = serializers.CharField(max_length=2000)

    def validate(self, attrs):
        from .rsa_utils import decrypt_password
        try:
            attrs['password'] = decrypt_password(attrs.pop('password_encrypted'))
            attrs['password_confirm'] = decrypt_password(attrs.pop('password_confirm_encrypted'))
        except Exception:
            raise serializers.ValidationError({'password_encrypted': '密码解密失败'})
        if attrs['password'] != attrs['password_confirm']:
            raise serializers.ValidationError({'password_confirm': '两次输入的密码不一致'})
        return attrs


class ResetPasswordSerializer(serializers.Serializer):
    """重置密码"""
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password_encrypted = serializers.CharField(max_length=2000)
    password_confirm_encrypted = serializers.CharField(max_length=2000)

    def validate(self, attrs):
        from .rsa_utils import decrypt_password
        try:
            attrs['password'] = decrypt_password(attrs.pop('password_encrypted'))
            attrs['password_confirm'] = decrypt_password(attrs.pop('password_confirm_encrypted'))
        except Exception:
            raise serializers.ValidationError({'password_encrypted': '密码解密失败'})
        if attrs['password'] != attrs['password_confirm']:
            raise serializers.ValidationError({'password_confirm': '两次输入的密码不一致'})
        return attrs


class RefreshTokenSerializer(serializers.Serializer):
    """刷新 Token"""
    refresh = serializers.CharField(max_length=500)
