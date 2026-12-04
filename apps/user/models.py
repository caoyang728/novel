import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import models
from django.contrib.auth import get_user_model

from agent.llm_scenes import get_scene_choices

User = get_user_model()

# 加密存储前缀标记：有新前缀即新格式（对称加密），否则按历史 base64 兼容读取
_ENCRYPTED_PREFIX = 'enc:v1:'


def _get_fernet():
    """基于 SECRET_KEY 派生 Fernet 实例，用于 API Key 等敏感字段的对称加密存储"""
    digest = hashlib.sha256(settings.SECRET_KEY.encode('utf-8')).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plain):
    """加密敏感字段，返回带前缀的密文；空值返回空字符串"""
    if not plain:
        return ''
    token = _get_fernet().encrypt(plain.encode('utf-8')).decode('utf-8')
    return f'{_ENCRYPTED_PREFIX}{token}'


def decrypt_secret(stored):
    """解密敏感字段；兼容读取历史 base64 数据，无法解密时返回空字符串"""
    if not stored:
        return ''
    if stored.startswith(_ENCRYPTED_PREFIX):
        try:
            token = stored[len(_ENCRYPTED_PREFIX):]
            return _get_fernet().decrypt(token.encode('utf-8')).decode('utf-8')
        except (InvalidToken, ValueError):
            return ''
    # 兼容历史 base64 存储
    try:
        return base64.b64decode(stored.encode('utf-8')).decode('utf-8')
    except Exception:
        return stored


class LLMConfig(models.Model):
    """LLM配置"""
    PROVIDER_CHOICES = [
        ('openai', 'OpenAI'),
        ('anthropic', 'Anthropic'),
        ('azure', 'Azure OpenAI'),
        ('deepseek', 'DeepSeek'),
        ('bigmodel', 'BigModel'),
        ('qwen', '通义千问'),
        ('gemini', 'Gemini'),
        ('xiaomi', '小米MiMo'),
        ('doubao', '豆包'),
        ('hunyuan', '混元'),
        ('ollama', 'Ollama'),
        ('custom', '自定义'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='llm_configs', verbose_name='用户')
    name = models.CharField(max_length=100, verbose_name='配置名称')
    provider = models.CharField(max_length=100, choices=PROVIDER_CHOICES, default='openai', verbose_name='提供商')
    model_name = models.CharField(max_length=200, verbose_name='模型名称')
    api_key = models.CharField(max_length=500, blank=True, verbose_name='API密钥')
    base_url = models.URLField(blank=True, verbose_name='API地址')
    max_tokens = models.IntegerField(default=2000, verbose_name='最大Token数')
    temperature = models.FloatField(default=0.7, verbose_name='温度参数')
    is_default = models.BooleanField(default=False, verbose_name='是否默认')
    is_active = models.BooleanField(default=True, verbose_name='是否激活')
    test_passed = models.BooleanField(default=False, verbose_name='测试是否通过')
    input_price = models.FloatField(default=0, verbose_name='输入单价(元/百万Token)')
    output_price = models.FloatField(default=0, verbose_name='输出单价(元/百万Token)')
    cache_hit_price = models.FloatField(default=0, verbose_name='缓存命中单价(元/百万Token)')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'llm_config'
        verbose_name = 'LLM配置'
        verbose_name_plural = 'LLM配置'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} - {self.model_name}'

    def set_api_key(self, api_key):
        """安全存储API密钥（加密存储）"""
        self.api_key = encrypt_secret(api_key)

    def get_api_key(self):
        """获取解密后的API密钥（兼容历史 base64 数据）"""
        return decrypt_secret(self.api_key)


class UserLLMConfig(models.Model):
    """用户LLM配置 - 不同任务使用不同配置"""
    # 场景（任务类型）唯一真源为 agent.llm_scenes.LLM_SCENES（D12 / P31）
    TASK_CHOICES = get_scene_choices()

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='user_llm_configs', verbose_name='用户')
    llm_config = models.ForeignKey(LLMConfig, on_delete=models.CASCADE, related_name='user_configs', verbose_name='LLM配置')
    task_type = models.CharField(max_length=50, choices=TASK_CHOICES, default='default', verbose_name='任务类型')
    max_tokens = models.IntegerField(null=True, blank=True, verbose_name='最大Token数(空=继承场景默认)')
    temperature = models.FloatField(null=True, blank=True, verbose_name='温度参数(空=继承场景默认)')

    class Meta:
        db_table = 'user_llm_config'
        verbose_name = '用户LLM配置'
        verbose_name_plural = '用户LLM配置'
        unique_together = ['user', 'task_type']

    def __str__(self):
        return f'{self.user.username} - {self.task_type}'


class UserEmbeddingConfig(models.Model):
    """用户 Embedding / Rerank 配置"""

    MODE_CHOICES = [
        ('api_only', '仅云API'),
        ('docker_only', '仅Docker'),
        ('api_first', 'API优先，Docker兜底'),
        ('docker_first', 'Docker优先，API兜底'),
        ('disabled', '关闭'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='embedding_config', verbose_name='用户')

    # Embedding 配置
    embedding_mode = models.CharField(max_length=20, choices=MODE_CHOICES, default='api_only', verbose_name='Embedding模式')
    embedding_api_key = models.CharField(max_length=500, blank=True, default='', verbose_name='Embedding API密钥')
    embedding_api_base_url = models.CharField(max_length=500, blank=True, default='', verbose_name='Embedding API地址')
    embedding_api_model = models.CharField(max_length=200, blank=True, default='', verbose_name='Embedding API模型')
    embedding_docker_url = models.CharField(max_length=500, blank=True, default='', verbose_name='Embedding Docker地址')
    embedding_docker_timeout = models.IntegerField(default=30, verbose_name='Embedding Docker超时(秒)')

    # Rerank 配置
    rerank_mode = models.CharField(max_length=20, choices=MODE_CHOICES, default='disabled', verbose_name='Rerank模式')
    rerank_api_key = models.CharField(max_length=500, blank=True, default='', verbose_name='Rerank API密钥')
    rerank_api_base_url = models.CharField(max_length=500, blank=True, default='', verbose_name='Rerank API地址')
    rerank_api_model = models.CharField(max_length=200, blank=True, default='', verbose_name='Rerank API模型')
    rerank_docker_url = models.CharField(max_length=500, blank=True, default='', verbose_name='Rerank Docker地址')
    rerank_docker_timeout = models.IntegerField(default=30, verbose_name='Rerank Docker超时(秒)')

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'user_embedding_config'
        verbose_name = '用户Embedding配置'
        verbose_name_plural = '用户Embedding配置'

    def __str__(self):
        return f'{self.user.username} - Embedding({self.embedding_mode}) / Rerank({self.rerank_mode})'

    @classmethod
    def get_or_default(cls, user):
        """获取用户配置，不存在则返回默认值对象（不持久化）"""
        try:
            return cls.objects.get(user=user)
        except cls.DoesNotExist:
            return cls(user=user)

    def get_embedding_api_key(self):
        """获取解密后的 Embedding API 密钥（兼容历史 base64 数据）"""
        return decrypt_secret(self.embedding_api_key)

    def set_embedding_api_key(self, key):
        """加密存储 Embedding API 密钥"""
        self.embedding_api_key = encrypt_secret(key)

    def get_rerank_api_key(self):
        """获取解密后的 Rerank API 密钥（兼容历史 base64 数据）"""
        return decrypt_secret(self.rerank_api_key)

    def set_rerank_api_key(self, key):
        """加密存储 Rerank API 密钥"""
        self.rerank_api_key = encrypt_secret(key)
