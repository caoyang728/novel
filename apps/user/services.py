"""LLM 配置 + 认证业务逻辑"""
from django.db import transaction
from loguru import logger
from .models import LLMConfig, UserLLMConfig
from .rsa_utils import decrypt_password


def _test_llm_connection(api_key, base_url, model_name):
    """测试LLM连接是否可用，返回 (success, message)"""
    import requests

    url = f"{base_url.rstrip('/')}/chat/completions" if base_url else "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {"model": model_name, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 10}

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=15)
        logger.debug(f"[LLM测试] URL: {url}, Model: {model_name}, Status: {response.status_code}")

        try:
            data = response.json()
        except (ValueError, TypeError):
            snippet = (response.text or '').strip()[:200]
            if response.status_code == 200:
                return False, f'响应内容非JSON格式: {snippet or "(空响应)"}'
            if response.status_code == 401:
                return False, 'API密钥无效'
            elif response.status_code == 404:
                return False, '接口地址不存在，请检查API地址'
            elif response.status_code == 429:
                return False, '请求被限流（429），暂时无法验证，请稍后重试'
            return False, f'请求失败（状态码 {response.status_code}）: {snippet or "无响应内容"}'

        if response.status_code == 200:
            choices = data.get('choices', [])
            if choices:
                message = choices[0].get('message', {})
                content = message.get('content', '')
                reasoning = message.get('reasoning_content', '')
                if content or reasoning:
                    return True, '连接成功'
                return True, '连接成功（响应内容为空）'
            return False, '响应格式异常'
        else:
            error_msg = data.get('error', {}).get('message', '') or str(data)[:100]
            if response.status_code == 401:
                return False, 'API密钥无效'
            elif response.status_code == 404:
                return False, '模型不存在'
            elif response.status_code == 429:
                return False, '请求被限流（429），暂时无法验证，请稍后重试'
            return False, f'请求失败: {error_msg}'
    except requests.exceptions.Timeout:
        logger.warning(f"[LLM测试] 连接超时，URL: {url}, Model: {model_name}")
        return False, '连接超时'
    except requests.exceptions.ConnectionError as e:
        logger.warning(f"[LLM测试] 无法连接 [{type(e).__name__}]，URL: {url}, Model: {model_name}")
        return False, '无法连接到API地址'
    except Exception as e:
        logger.error(f"[LLM测试] 异常 [{type(e).__name__}]，URL: {url}, Model: {model_name}: {e}")
        return False, str(e)[:100]


def _decrypt_api_key(encrypted: str) -> str:
    """RSA 解密 API Key"""
    try:
        return decrypt_password(encrypted)
    except Exception as e:
        logger.error(f'LLM API Key RSA解密失败: {e}')
        raise ValueError('API密钥解密失败')


def sync_default_task_config(user, llm_config):
    """将默认模型配置同步到'默认'任务场景"""
    UserLLMConfig.objects.update_or_create(
        user=user,
        task_type='default',
        defaults={
            'llm_config': llm_config,
            'temperature': None,
            'max_tokens': None,
        }
    )


def _clear_default_task_config(user):
    """清除'默认'任务场景配置"""
    UserLLMConfig.objects.filter(user=user, task_type='default').delete()


class LLMConfigService:
    """LLM 配置 CRUD + 测试 + 场景绑定"""

    # ==================== 查询 ====================

    @staticmethod
    def get_all(user):
        """获取用户全部配置 + 场景 + 服务商预设"""
        from .serializers import LLMConfigReadSerializer, TaskConfigReadSerializer
        from agent.llm_scenes import get_grouped_scenes
        from apps.llm.services import get_provider_presets

        configs = LLMConfig.objects.filter(user=user)
        task_configs = UserLLMConfig.objects.filter(user=user)

        return {
            'configs': LLMConfigReadSerializer(configs, many=True).data,
            'task_configs': TaskConfigReadSerializer(task_configs, many=True).data,
            'grouped_scenes': get_grouped_scenes(),
            'provider_choices': LLMConfig.PROVIDER_CHOICES,
            # DB 为真源（未 seed / 误删时回退 PROVIDER_PRESETS 常量），见 apps/llm/services.py
            'provider_presets': get_provider_presets(),
            'task_choices': UserLLMConfig.TASK_CHOICES,
        }

    # ==================== 创建 ====================

    @staticmethod
    def create(user, serializer) -> dict:
        """创建 LLM 配置（serializer 已校验）"""
        # 首次添加自动设为默认
        is_default = serializer.validated_data['is_default']
        if not LLMConfig.objects.filter(user=user).exists():
            is_default = True
            serializer.validated_data['is_default'] = True

        # 序列化器负责「必须提供密钥」校验 + 创建 ORM 实例；解密失败会抛出，
        # 由事务整体回滚，避免留下没有密钥的脏配置
        with transaction.atomic():
            if is_default:
                LLMConfig.objects.filter(user=user, is_default=True).update(is_default=False)

            config = serializer.save(user=user)

            # 业务逻辑：加密 API Key
            config.set_api_key(_decrypt_api_key(serializer.validated_data['api_key_encrypted']))
            config.save()

        if is_default:
            sync_default_task_config(user, config)

        return {'success': True, 'config_id': config.id}

    # ==================== 更新 ====================

    @staticmethod
    def update(user, serializer) -> dict:
        """更新 LLM 配置（serializer 已校验）"""
        config_id = serializer.validated_data['config_id']
        config = LLMConfig.objects.get(pk=config_id, user=user)

        is_default = serializer.validated_data['is_default']
        if is_default:
            LLMConfig.objects.filter(user=user, is_default=True).update(is_default=False)

        # 序列化器负责批量赋值 + save
        # 注意：DRF 的 serializer.save() 只接受「额外数据」kwargs，传 instance= 会被当成数据，
        # 导致 self.instance 仍为 None 而误走 create()（表现为"创建时必须提供 API 密钥"）。
        # 正确做法是先挂到 serializer.instance，再调用 save()。
        api_key_encrypted = serializer.validated_data.get('api_key_encrypted', '')
        serializer.instance = config
        updated_config = serializer.save()

        # 业务逻辑：有新密钥则解密+加密存储
        if api_key_encrypted:
            updated_config.set_api_key(_decrypt_api_key(api_key_encrypted))
            updated_config.test_passed = False
            updated_config.save()

        if is_default:
            sync_default_task_config(user, updated_config)
        elif not LLMConfig.objects.filter(user=user, is_default=True).exists():
            _clear_default_task_config(user)

        return {'success': True}

    # ==================== 删除 ====================

    @staticmethod
    def delete(user, config_id: int) -> dict:
        """删除 LLM 配置"""
        config = LLMConfig.objects.get(pk=config_id, user=user)
        was_default = config.is_default
        config.delete()
        if was_default:
            _clear_default_task_config(user)
        return {'success': True}

    # ==================== 启停 ====================

    @staticmethod
    def toggle(user, config_id: int, is_active: bool) -> dict:
        """启用/停用 LLM 配置"""
        config = LLMConfig.objects.get(pk=config_id, user=user)
        config.is_active = is_active
        config.save()
        if config.is_default and not is_active:
            _clear_default_task_config(user)
        return {'success': True}

    # ==================== 测试连接 ====================

    @staticmethod
    def test_existing(user, config_id: int) -> dict:
        """测试已保存配置的连通性"""
        try:
            config = LLMConfig.objects.get(pk=config_id, user=user)
        except LLMConfig.DoesNotExist:
            return {'success': False, 'message': '配置不存在'}

        api_key = config.get_api_key()
        if not api_key:
            return {'success': False, 'message': '未配置API密钥'}

        success, message = _test_llm_connection(api_key, config.base_url, config.model_name)
        if success:
            config.test_passed = True
            config.save(update_fields=['test_passed'])
        return {'success': success, 'message': message}

    @staticmethod
    def test_params(user, data: dict) -> dict:
        """用弹窗里当前填写的参数测试连通性（未保存）

        表单没填的项在带 config_id 时回退到已保存配置：只改了模型名 / 地址、
        没有重输密钥时，也能按表单里的新参数测出真实结果，而不是拿库里的旧值测。
        """
        config = None
        if data.get('config_id'):
            config = LLMConfig.objects.filter(pk=data['config_id'], user=user).first()

        encrypted = data.get('api_key_encrypted', '')
        raw_api_key = _decrypt_api_key(encrypted) if encrypted else ''
        base_url = data.get('base_url', '')
        model_name = data.get('model_name', '')

        if config:
            if not raw_api_key:
                raw_api_key = config.get_api_key()
            base_url = base_url or config.base_url
            model_name = model_name or config.model_name

        if not raw_api_key:
            return {'success': False, 'message': '请先填写API密钥（留空则使用已保存的密钥）'}
        if not model_name:
            return {'success': False, 'message': '请先填写模型名称'}
        success, message = _test_llm_connection(raw_api_key, base_url, model_name)
        return {'success': success, 'message': message}

    # ==================== 场景配置 ====================

    @staticmethod
    def set_task(user, data: dict) -> dict:
        """设置场景任务配置"""
        task_type = data['task_type']
        config_id = data.get('config_id')
        temperature = data.get('temperature')
        max_tokens = data.get('max_tokens')

        # 场景必须绑定到一个模型配置：llm_config_id 非空，缺省会导致 NOT NULL 违约（500）
        if config_id is None:
            return {'success': False, 'message': '请先选择该场景使用的模型配置'}
        if not LLMConfig.objects.filter(pk=config_id, user=user, is_active=True).exists():
            return {'success': False, 'message': '所选模型配置不存在或已停用'}

        defaults = {
            'llm_config_id': config_id,
            'temperature': temperature,
            'max_tokens': max_tokens,
        }

        UserLLMConfig.objects.update_or_create(
            user=user,
            task_type=task_type,
            defaults=defaults,
        )

        # default 任务场景与默认模型配置双向同步
        if task_type == 'default' and config_id:
            LLMConfig.objects.filter(user=user, is_default=True).exclude(pk=config_id).update(is_default=False)
            LLMConfig.objects.filter(pk=config_id, user=user).update(is_default=True)

        return {'success': True}


# ==================== 认证 ====================

class AuthService:
    """登录 / 注册 / 重置密码 / Token 刷新"""

    @staticmethod
    def login(request, serializer) -> dict:
        """登录，返回 user 信息 + JWT token"""
        from django.contrib.auth import authenticate
        from rest_framework_simplejwt.tokens import RefreshToken

        user = authenticate(
            request,
            username=serializer.validated_data['username'],
            password=serializer.validated_data['password'],
        )
        if not user:
            return None  # view 层判断返回 400

        refresh = RefreshToken.for_user(user)
        return {
            'user': {'id': user.id, 'username': user.username, 'email': user.email},
            'access': str(refresh.access_token),
            'refresh': str(refresh),
        }

    @staticmethod
    def register(request, serializer) -> dict:
        """注册 + 自动登录"""
        from django.contrib.auth.models import User
        from django.contrib.auth import login as django_login

        username = serializer.validated_data['username']
        email = serializer.validated_data['email']
        password = serializer.validated_data['password']

        if User.objects.filter(username=username).exists():
            raise ValueError('用户名已被使用')
        if User.objects.filter(email=email).exists():
            raise ValueError('该邮箱已被注册')

        user = User.objects.create_user(username=username, email=email, password=password)
        django_login(request, user)

        return {'user': {'id': user.id, 'username': user.username, 'email': user.email}}

    @staticmethod
    def reset_password(serializer) -> dict:
        """重置密码"""
        from django.contrib.auth.models import User

        try:
            user = User.objects.get(
                username=serializer.validated_data['username'],
                email=serializer.validated_data['email'],
            )
        except User.DoesNotExist:
            raise ValueError('用户名或邮箱不正确')

        user.set_password(serializer.validated_data['password'])
        user.save()
        return {'message': '密码重置成功，请使用新密码登录'}

    @staticmethod
    def refresh_token(serializer) -> dict:
        """刷新 access token"""
        from rest_framework_simplejwt.tokens import RefreshToken
        from rest_framework_simplejwt.exceptions import InvalidToken

        try:
            refresh = RefreshToken(serializer.validated_data['refresh'])
        except InvalidToken:
            raise ValueError('无效的 refresh token')
        return {'access': str(refresh.access_token)}

    @staticmethod
    def get_user_info(user) -> dict:
        """获取当前用户信息"""
        from .models import LLMConfig
        return {
            'user': {
                'id': user.id,
                'username': user.username,
                'email': user.email,
                'has_llm_config': LLMConfig.objects.filter(user=user, is_active=True, test_passed=True).exists(),
            }
        }