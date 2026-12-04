
from loguru import logger
from django.shortcuts import render, redirect
from django.views import View
from django.http import JsonResponse
from django.contrib.auth import logout
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework import status
from datetime import datetime, time, timedelta
from django.db import models

from novel_agent.authentication import JWTAuthentication

from .models import LLMConfig, UserLLMConfig, UserEmbeddingConfig
from apps.llm.models import TokenUsageLog
from .rsa_utils import get_public_key_pem, decrypt_password
from .services import LLMConfigService, AuthService
from .services import sync_default_task_config  # 旧模板视图引用


# ============ Auth Views ============

class RSAPublicKeyView(APIView):
    '''获取 RSA 公钥'''

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        try:
            public_key = get_public_key_pem()
            return Response({'success': True, 'public_key': public_key})
        except Exception as e:
            logger.error(f'获取RSA公钥失败: {e}')
            return Response({'success': False, 'message': '获取公钥失败'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)



class LoginView(APIView):
    '''登录视图'''

    authentication_classes = []     # 关闭所有认证
    permission_classes = [AllowAny]     # 允许所有人访问
    service = AuthService

    def get(self, request):
        return render(request, 'login.html')

    def post(self, request):
        from .serializers import LoginSerializer
        s = LoginSerializer(data=request.data)
        if not s.is_valid():
            return Response({'success': False, 'message': _first_error(s.errors)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = self.service.login(request, s)
        except Exception as e:
            logger.error(f'登录视图报错: {e}')
            return Response({'success': False, 'message': 'internal server error'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        if result is None:
            return Response({'success': False, 'message': '用户名或密码错误'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'success': True, **result})


class LogoutView(APIView):
    '''注销视图'''

    authentication_classes = []
    permission_classes = []

    def post(self, request):
        logout(request)
       
        if request.content_type == 'text/html' or 'text/html' in request.META.get('HTTP_ACCEPT', ''):
            return redirect('login')
        
        # 如果是 API 请求 → 返回 JSON
        return Response({'success': True, 'message': '注销成功'})


class RegisterView(APIView):
    '''注册视图'''

    authentication_classes = []     # 关闭所有认证
    permission_classes = [AllowAny]     # 允许所有人访问
    service = AuthService

    def get(self, request):
        return render(request, 'register.html')

    def post(self, request):
        from .serializers import RegisterSerializer
        s = RegisterSerializer(data=request.data)
        if not s.is_valid():
            return Response({'success': False, 'message': _first_error(s.errors)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = self.service.register(request, s)
        except ValueError as e:
            return Response({'success': False, 'message': str(e)}, status=status.HTTP_409_CONFLICT)
        except Exception as e:
            logger.error(f'注册视图报错: {e}')
            return Response({'success': False, 'message': 'internal server error'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, **result})


class ResetPasswordView(APIView):
    '''重置密码视图'''

    authentication_classes = []     # 关闭所有认证
    permission_classes = [AllowAny]     # 允许所有人访问
    service = AuthService

    def get(self, request):
        return render(request, 'reset_password.html')

    def post(self, request):
        from .serializers import ResetPasswordSerializer
        s = ResetPasswordSerializer(data=request.data)
        if not s.is_valid():
            return Response({'success': False, 'message': _first_error(s.errors)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = self.service.reset_password(s)
        except ValueError as e:
            return Response({'success': False, 'message': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.error(f'重置密码失败: {e}')
            return Response({'success': False, 'message': 'internal server error'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, **result})


class ApiRefreshTokenView(APIView):
    '''刷新Token'''

    authentication_classes = []     # 关闭所有认证
    permission_classes = [AllowAny]     # 允许所有人访问
    service = AuthService

    def post(self, request):
        from .serializers import RefreshTokenSerializer
        s = RefreshTokenSerializer(data=request.data)
        if not s.is_valid():
            return Response({'success': False, 'message': _first_error(s.errors)}, status=status.HTTP_401_UNAUTHORIZED)
        try:
            result = self.service.refresh_token(s)
        except ValueError as e:
            return Response({'success': False, 'message': str(e)}, status=status.HTTP_401_UNAUTHORIZED)
        except Exception as e:
            logger.error(f'刷新token失败: {e}')
            return Response({'success': False, 'message': 'internal server error'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, **result})


class ApiUserView(APIView):
    '''获取当前用户信息API'''

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    service = AuthService

    def get(self, request):
        return JsonResponse({'success': True, **self.service.get_user_info(request.user)})

# ============ Token Usage Views ============

class TokenUsageView(View):
    '''令牌使用视图'''
    def get(self, request):
        return render(request, 'token.html')


class ApiTokenUsageToday(APIView):
    '''今日令牌使用视图'''
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            today_usage = TokenUsageLog.get_daily_usage(request.user)
            return JsonResponse({'success': True, 'usage': today_usage})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})


class ApiTokenUsageStats(APIView):
    '''令牌使用统计视图'''
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            user = request.user
            time_range = request.GET.get('range', 'all')

            today = timezone.localtime().date()
            start_of_week = today - timedelta(days=7)
            start_of_month = today.replace(day=1)

            # 按日期分桶：用一个查询获取所有日志，Python 端分桶
            # 比 4 个独立的 DB 聚合查询高效得多
            # 仅统计成功调用（D25 / P51：失败记录仍入库备查，但不计入展示）
            all_logs = TokenUsageLog.objects.filter(user=user, is_success=True)

            # 时间范围（全部 / 今日 / 本周 / 本月）：项目聚合与明细都按该范围收窄。
            # 明细只取最近 100 条，若「按项目统计」仍在这 100 条上重算，会严重漏计
            # （全部范围下 12 个项目只剩 2 个），因此聚合必须在数据库端按范围完成。
            range_key = time_range if time_range in ('today', 'week', 'month') else 'all'
            range_start_date = {
                'today': today,
                'week': start_of_week,
                'month': start_of_month,
            }.get(range_key)
            range_logs = all_logs
            if range_start_date is not None:
                range_logs = all_logs.filter(created_at__gte=timezone.make_aware(
                    datetime.combine(range_start_date, time.min)))
            range_total = range_logs.count()
            logs_data = list(all_logs.values(
                'created_at', 'project_id',
                'input_tokens', 'output_tokens', 'total_tokens',
                'input_cache_hit_tokens', 'input_cache_miss_tokens', 'cost'
            ))

            def _make_empty():
                return {
                    'input_tokens': 0, 'input_cache_hit_tokens': 0,
                    'input_cache_miss_tokens': 0, 'output_tokens': 0,
                    'total_tokens': 0, 'cost': 0.0, 'count': 0
                }

            today_usage = _make_empty()
            week_usage = _make_empty()
            month_usage = _make_empty()
            all_usage = _make_empty()
            recent_logs = []

            for log in logs_data:
                log_date = timezone.localtime(log['created_at']).date()
                # 累加 all
                all_usage['input_tokens'] += log['input_tokens']
                all_usage['input_cache_hit_tokens'] += log['input_cache_hit_tokens']
                all_usage['input_cache_miss_tokens'] += log['input_cache_miss_tokens']
                all_usage['output_tokens'] += log['output_tokens']
                all_usage['total_tokens'] += log['total_tokens']
                all_usage['cost'] += float(log['cost'])
                all_usage['count'] += 1
                # 累加 today
                if log_date == today:
                    today_usage['input_tokens'] += log['input_tokens']
                    today_usage['input_cache_hit_tokens'] += log['input_cache_hit_tokens']
                    today_usage['input_cache_miss_tokens'] += log['input_cache_miss_tokens']
                    today_usage['output_tokens'] += log['output_tokens']
                    today_usage['total_tokens'] += log['total_tokens']
                    today_usage['cost'] += float(log['cost'])
                    today_usage['count'] += 1
                # 累加 week
                if log_date >= start_of_week:
                    week_usage['input_tokens'] += log['input_tokens']
                    week_usage['input_cache_hit_tokens'] += log['input_cache_hit_tokens']
                    week_usage['input_cache_miss_tokens'] += log['input_cache_miss_tokens']
                    week_usage['output_tokens'] += log['output_tokens']
                    week_usage['total_tokens'] += log['total_tokens']
                    week_usage['cost'] += float(log['cost'])
                    week_usage['count'] += 1
                # 累加 month
                if log_date >= start_of_month:
                    month_usage['input_tokens'] += log['input_tokens']
                    month_usage['input_cache_hit_tokens'] += log['input_cache_hit_tokens']
                    month_usage['input_cache_miss_tokens'] += log['input_cache_miss_tokens']
                    month_usage['output_tokens'] += log['output_tokens']
                    month_usage['total_tokens'] += log['total_tokens']
                    month_usage['cost'] += float(log['cost'])
                    month_usage['count'] += 1

            # 最近日志：取该范围内 100 条最新记录，超出部分由 logs_total 告知前端
            recent_qs = list(range_logs.order_by('-created_at')[:100].values(
                'created_at', 'task_type', 'project__title', 'project__is_deleted',
                'input_tokens', 'output_tokens', 'total_tokens',
                'input_cache_hit_tokens', 'input_cache_miss_tokens', 'cost'
            ))
            for log in recent_qs:
                log['created_at'] = timezone.localtime(log['created_at']).strftime('%Y-%m-%d %H:%M')
                log['task_type'] = log['task_type'] or 'other'
                log['project'] = log['project__title'] or '-'
                # 项目已软删除标记：前端据此把记录归类到「已删除的项目」
                log['project_is_deleted'] = bool(log.pop('project__is_deleted'))

            # 项目统计：数据库端 GROUP BY 聚合，避免 Python 遍历全表
            # 同样按所选时间范围收窄（range_logs），保证与顶部统计卡片口径一致
            project_agg = list(range_logs.filter(
                project__isnull=False
            ).values(
                'project_id', 'project__title', 'project__is_deleted'
            ).annotate(
                input_tokens=models.Sum('input_tokens'),
                input_cache_hit_tokens=models.Sum('input_cache_hit_tokens'),
                input_cache_miss_tokens=models.Sum('input_cache_miss_tokens'),
                output_tokens=models.Sum('output_tokens'),
                total_tokens=models.Sum('total_tokens'),
                cost=models.Sum('cost'),
                count=models.Count('id'),
            ).order_by('-total_tokens'))

            for p in project_agg:
                p['project_title'] = p.pop('project__title') or '-'
                p['project_is_deleted'] = bool(p.pop('project__is_deleted'))
                p['cost'] = float(p['cost'] or 0)

            return JsonResponse({
                'success': True,
                'usage': {
                    'today': today_usage,
                    'week': week_usage,
                    'month': month_usage,
                    'all': all_usage,
                    'logs': recent_qs,
                    'logs_total': range_total,
                    'project_stats': project_agg
                }
            })
        except Exception as e:
            import traceback
            logger.error(f'Token 用量统计失败 [{type(e).__name__}]: {e}\n{traceback.format_exc()}')
            return JsonResponse({'success': False, 'error': str(e)})


# ============ LLM Config Views ============

class LLMConfigView(View):
    '''LLM配置视图'''
    def get(self, request):
        # 页面只负责渲染 HTML，数据由前端通过 API 获取
        # 这样未登录用户也能访问页面，然后由前端处理登录
        return render(request, 'llm_config.html')

    def post(self, request):
        action = request.POST.get('action')

        if action == 'create':
            name = request.POST.get('name')
            provider = request.POST.get('provider')
            api_key = request.POST.get('api_key')
            base_url = request.POST.get('base_url', '')
            model_name = request.POST.get('model_name')
            temperature = float(request.POST.get('temperature', 0.7))
            max_tokens = int(request.POST.get('max_tokens', 4096))
            is_default = request.POST.get('is_default') == 'on'

            # 首次添加自动设为默认
            if not LLMConfig.objects.filter(user=request.user).exists():
                is_default = True

            if is_default:
                LLMConfig.objects.filter(user=request.user, is_default=True).update(is_default=False)

            config = LLMConfig.objects.create(
                user=request.user,
                name=name,
                provider=provider,
                model_name=model_name,
                temperature=temperature,
                max_tokens=max_tokens,
                is_default=is_default
            )
            if base_url:
                config.base_url = base_url
            config.set_api_key(api_key)
            config.save()

            if is_default:
                sync_default_task_config(request.user, config)

        elif action == 'set_task':
            task_type = request.POST.get('task_type')
            config_id = request.POST.get('config_id')

            temperature = request.POST.get('temperature')
            max_tokens = request.POST.get('max_tokens')

            defaults = {'llm_config_id': config_id}
            if temperature:
                defaults['temperature'] = float(temperature)
            if max_tokens:
                defaults['max_tokens'] = int(max_tokens)

            task_config, created = UserLLMConfig.objects.update_or_create(
                user=request.user,
                task_type=task_type,
                defaults=defaults
            )

            if task_type == 'default' and config_id:
                LLMConfig.objects.filter(user=request.user, is_default=True).exclude(pk=config_id).update(is_default=False)
                LLMConfig.objects.filter(pk=config_id, user=request.user).update(is_default=True)

        elif action == 'delete':
            config_id = request.POST.get('config_id')
            config = LLMConfig.objects.get(pk=config_id, user=request.user)
            config.delete()

        return redirect('llm_config')


class ApiLLMConfigView(APIView):
    '''LLM配置API — RESTful 拆分'''
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    service = LLMConfigService

    def get(self, request):
        """获取所有配置 + 场景 + 服务商预设"""
        return JsonResponse({'success': True, **self.service.get_all(request.user)})

    def post(self, request):
        """创建 LLM 配置"""
        from rest_framework import serializers as drf_serializers
        from .serializers import LLMConfigSerializer
        s = LLMConfigSerializer(data=request.data)
        if not s.is_valid():
            return JsonResponse({'success': False, 'message': _first_error(s.errors)})
        try:
            result = self.service.create(request.user, s)
        except (ValueError, drf_serializers.ValidationError) as e:
            return JsonResponse({'success': False, 'message': _first_error(e.detail) if hasattr(e, 'detail') else str(e)})
        return JsonResponse(result)

    def put(self, request):
        """更新 LLM 配置"""
        from rest_framework import serializers as drf_serializers
        from .serializers import LLMConfigSerializer
        s = LLMConfigSerializer(data=request.data)
        if not s.is_valid():
            return JsonResponse({'success': False, 'message': _first_error(s.errors)})
        try:
            result = self.service.update(request.user, s)
        except (ValueError, drf_serializers.ValidationError) as e:
            return JsonResponse({'success': False, 'message': _first_error(e.detail) if hasattr(e, 'detail') else str(e)})
        return JsonResponse(result)

    def delete(self, request):
        """删除 LLM 配置"""
        from .serializers import LLMConfigDeleteSerializer
        s = LLMConfigDeleteSerializer(data=request.data)
        if not s.is_valid():
            return JsonResponse({'success': False, 'message': _first_error(s.errors)})
        return JsonResponse(self.service.delete(request.user, s.validated_data['config_id']))


def _first_error(errors: dict) -> str:
    """从序列化器错误字典中提取第一条错误信息"""
    for field, msgs in errors.items():
        if isinstance(msgs, list):
            return str(msgs[0])
        return str(msgs)
    return '参数校验失败'


class ApiLLMConfigToggleView(APIView):
    """启用/停用 LLM 配置"""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    service = LLMConfigService

    def post(self, request):
        from .serializers import LLMConfigToggleSerializer
        s = LLMConfigToggleSerializer(data=request.data)
        if not s.is_valid():
            return JsonResponse({'success': False, 'message': _first_error(s.errors)})
        return JsonResponse(self.service.toggle(request.user, s.validated_data['config_id'], s.validated_data['is_active']))


class ApiLLMConfigTestView(APIView):
    """测试已保存配置的连通性"""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    service = LLMConfigService

    def post(self, request):
        from .serializers import LLMConfigTestSerializer
        s = LLMConfigTestSerializer(data=request.data)
        if not s.is_valid():
            return JsonResponse({'success': False, 'message': _first_error(s.errors)})
        return JsonResponse(self.service.test_existing(request.user, s.validated_data['config_id']))


class ApiLLMConfigTestParamsView(APIView):
    """用表单参数测试连通性（未保存）"""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    service = LLMConfigService

    def post(self, request):
        from rest_framework import serializers as drf_serializers
        from .serializers import LLMConfigTestParamsSerializer
        s = LLMConfigTestParamsSerializer(data=request.data)
        if not s.is_valid():
            return JsonResponse({'success': False, 'message': _first_error(s.errors)})
        try:
            result = self.service.test_params(request.user, s.validated_data)
        except (ValueError, drf_serializers.ValidationError) as e:
            return JsonResponse({'success': False, 'message': _first_error(e.detail) if hasattr(e, 'detail') else str(e)})
        return JsonResponse(result)


class ApiLLMTaskConfigView(APIView):
    """设置场景任务配置"""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    service = LLMConfigService

    def post(self, request):
        from .serializers import LLMTaskConfigSerializer
        s = LLMTaskConfigSerializer(data=request.data)
        if not s.is_valid():
            return JsonResponse({'success': False, 'message': _first_error(s.errors)})
        result = self.service.set_task(request.user, s.validated_data)
        if not result.get('success'):
            return JsonResponse(result, status=400)
        return JsonResponse(result)


def _test_embedding_api(api_key, base_url, model):
    """测试 Embedding API 连通性，返回 (success, message)"""
    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key, base_url=base_url)
        response = client.embeddings.create(input="测试文本", model=model)
        dim = len(response.data[0].embedding)
        return True, f'连接成功 (维度: {dim})'
    except Exception as e:
        return False, str(e)[:200]


def _test_embedding_docker(docker_url, timeout):
    """测试 Embedding Docker 服务连通性，返回 (success, message)"""
    import requests
    try:
        health_url = docker_url.rsplit("/", 1)[0] + "/health"
        resp = requests.get(health_url, timeout=min(timeout, 5))
        resp.raise_for_status()
        info = resp.json()
        model = info.get('model', 'unknown')
        # 实际测试 embed
        resp2 = requests.post(docker_url, json={"texts": ["测试文本"]}, timeout=timeout)
        resp2.raise_for_status()
        embeddings = resp2.json().get("embeddings", [])
        dim = len(embeddings[0]) if embeddings else 0
        return True, f'连接成功 (模型: {model}, 维度: {dim})'
    except requests.exceptions.Timeout:
        return False, '连接超时'
    except requests.exceptions.ConnectionError:
        return False, '无法连接到Docker服务'
    except Exception as e:
        return False, str(e)[:200]


def _test_rerank_api(api_key, base_url, model):
    """测试 Rerank API 连通性，返回 (success, message)"""
    import requests
    try:
        url = f"{base_url.rstrip('/')}/rerank"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "query": "测试查询",
            "documents": ["测试文档1", "测试文档2"],
            "top_n": 2,
        }
        resp = requests.post(url, json=payload, headers=headers, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            results = data.get('results', [])
            return True, f'连接成功 (返回 {len(results)} 条结果)'
        else:
            error_msg = resp.json().get('error', {}).get('message', str(resp.text)[:100])
            return False, f'请求失败: {error_msg}'
    except requests.exceptions.Timeout:
        return False, '连接超时'
    except requests.exceptions.ConnectionError:
        return False, '无法连接到API地址'
    except Exception as e:
        return False, str(e)[:200]


def _test_rerank_docker(docker_url, timeout):
    """测试 Rerank Docker 服务连通性，返回 (success, message)"""
    import requests
    try:
        health_url = docker_url.rsplit("/", 1)[0] + "/health"
        resp = requests.get(health_url, timeout=min(timeout, 5))
        resp.raise_for_status()
        info = resp.json()
        model = info.get('model', 'unknown')
        # 实际测试 rerank
        resp2 = requests.post(docker_url, json={
            "query": "测试查询",
            "documents": ["测试文档1", "测试文档2"],
            "top_n": 2,
        }, timeout=timeout)
        resp2.raise_for_status()
        return True, f'连接成功 (模型: {model})'
    except requests.exceptions.Timeout:
        return False, '连接超时'
    except requests.exceptions.ConnectionError:
        return False, '无法连接到Docker服务'
    except Exception as e:
        return False, str(e)[:200]


class ApiEmbeddingConfigView(APIView):
    """Embedding / Rerank 配置 API"""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """获取当前用户的 Embedding/Rerank 配置"""
        config = UserEmbeddingConfig.get_or_default(request.user)
        data = {
            'embedding_mode': config.embedding_mode,
            'embedding_api_base_url': config.embedding_api_base_url,
            'embedding_api_model': config.embedding_api_model,
            'embedding_docker_url': config.embedding_docker_url,
            'embedding_docker_timeout': config.embedding_docker_timeout,
            'rerank_mode': config.rerank_mode,
            'rerank_api_base_url': config.rerank_api_base_url,
            'rerank_api_model': config.rerank_api_model,
            'rerank_docker_url': config.rerank_docker_url,
            'rerank_docker_timeout': config.rerank_docker_timeout,
        }
        # API key 只返回是否已设置（不返回明文）
        data['has_embedding_api_key'] = bool(config.embedding_api_key)
        data['has_rerank_api_key'] = bool(config.rerank_api_key)
        return JsonResponse({'success': True, 'config': data})

    def post(self, request):
        try:
            action = request.data.get('action')

            if action == 'save':
                return self._save_config(request)
            elif action == 'test':
                return self._test_connection(request)
            else:
                return JsonResponse({'success': False, 'message': '无效的操作'})
        except Exception as e:
            import traceback
            traceback.print_exc()
            return JsonResponse({'success': False, 'error': str(e)})

    def _save_config(self, request):
        user = request.user
        config, _ = UserEmbeddingConfig.objects.get_or_create(user=user)

        # Embedding 配置
        embedding_mode = request.data.get('embedding_mode', config.embedding_mode)
        config.embedding_mode = embedding_mode
        config.embedding_api_base_url = request.data.get('embedding_api_base_url', '')
        config.embedding_api_model = request.data.get('embedding_api_model', '')
        config.embedding_docker_url = request.data.get('embedding_docker_url', '')
        config.embedding_docker_timeout = int(request.data.get('embedding_docker_timeout', 30))

        # 支持 RSA 加密的 API key
        embedding_api_key_encrypted = request.data.get('embedding_api_key_encrypted', '')
        if embedding_api_key_encrypted:
            try:
                embedding_api_key = decrypt_password(embedding_api_key_encrypted)
                config.set_embedding_api_key(embedding_api_key)
            except Exception as e:
                logger.error(f'解密 Embedding API key 失败: {e}')
                return JsonResponse({'success': False, 'message': 'API密钥解密失败'})
        else:
            embedding_api_key = request.data.get('embedding_api_key', '')
            if embedding_api_key:
                config.set_embedding_api_key(embedding_api_key)

        # Rerank 配置
        rerank_mode = request.data.get('rerank_mode', config.rerank_mode)
        config.rerank_mode = rerank_mode
        config.rerank_api_base_url = request.data.get('rerank_api_base_url', '')
        config.rerank_api_model = request.data.get('rerank_api_model', '')
        config.rerank_docker_url = request.data.get('rerank_docker_url', '')
        config.rerank_docker_timeout = int(request.data.get('rerank_docker_timeout', 30))

        # 支持 RSA 加密的 API key
        rerank_api_key_encrypted = request.data.get('rerank_api_key_encrypted', '')
        if rerank_api_key_encrypted:
            try:
                rerank_api_key = decrypt_password(rerank_api_key_encrypted)
                config.set_rerank_api_key(rerank_api_key)
            except Exception as e:
                logger.error(f'解密 Rerank API key 失败: {e}')
                return JsonResponse({'success': False, 'message': 'API密钥解密失败'})
        else:
            rerank_api_key = request.data.get('rerank_api_key', '')
            if rerank_api_key:
                config.set_rerank_api_key(rerank_api_key)

        config.save()

        # 配置变更后清除缓存的 Embedder/Reranker 单例，下次调用会重新创建
        from apps.knowledge.embedder import EmbedderFactory
        from apps.knowledge.reranker import RerankerFactory
        EmbedderFactory.reset()
        RerankerFactory.reset()

        return JsonResponse({'success': True, 'message': '保存成功'})

    def _test_connection(self, request):
        """测试 embedding/rerank 连接"""
        test_type = request.data.get('test_type', 'embedding')

        if test_type == 'embedding':
            mode = request.data.get('embedding_mode', 'api_only')
            if mode == 'disabled':
                return JsonResponse({'success': True, 'message': 'Embedding 已关闭'})
            # 先保存的配置中读取，或用请求中的临时参数
            # 支持 RSA 加密的 API key
            api_key_encrypted = request.data.get('embedding_api_key_encrypted', '')
            if api_key_encrypted:
                try:
                    api_key = decrypt_password(api_key_encrypted)
                except Exception as e:
                    logger.error(f'解密 Embedding API key 失败: {e}')
                    return JsonResponse({'success': False, 'message': 'API密钥解密失败'})
            else:
                api_key = request.data.get('embedding_api_key', '')
            base_url = request.data.get('embedding_api_base_url', '')
            model = request.data.get('embedding_api_model', '')
            docker_url = request.data.get('embedding_docker_url', '')
            docker_timeout = int(request.data.get('embedding_docker_timeout', 30))

            # 如果临时参数为空，尝试从已保存配置读取
            if not api_key or not base_url or not model or not docker_url:
                config = UserEmbeddingConfig.get_or_default(request.user)
                if not api_key and config.embedding_api_key:
                    api_key = config.get_embedding_api_key()
                if not base_url and config.embedding_api_base_url:
                    base_url = config.embedding_api_base_url
                if not model and config.embedding_api_model:
                    model = config.embedding_api_model
                if not docker_url and config.embedding_docker_url:
                    docker_url = config.embedding_docker_url
                if docker_timeout == 30 and config.embedding_docker_timeout:
                    docker_timeout = config.embedding_docker_timeout

            results = {}
            if mode in ('api_only', 'api_first', 'docker_first'):
                if api_key and base_url and model:
                    success, msg = _test_embedding_api(api_key, base_url, model)
                    results['api'] = {'success': success, 'message': msg}
                elif not api_key:
                    results['api'] = {'success': False, 'message': '缺少 API 密钥，请填写后再测试（留空则使用已保存的密钥）'}
                else:
                    results['api'] = {'success': False, 'message': '缺少 API 地址或模型名称'}

            if mode in ('docker_only', 'docker_first', 'api_first'):
                if docker_url:
                    success, msg = _test_embedding_docker(docker_url, docker_timeout)
                    results['docker'] = {'success': success, 'message': msg}
                else:
                    results['docker'] = {'success': False, 'message': '缺少 Docker 地址'}

            # 单一模式返回简洁结果
            if mode == 'api_only':
                return JsonResponse(results.get('api', {'success': False, 'message': '未配置'}))
            elif mode == 'docker_only':
                return JsonResponse(results.get('docker', {'success': False, 'message': '未配置'}))
            return JsonResponse({'success': True, 'results': results})

        elif test_type == 'rerank':
            mode = request.data.get('rerank_mode', 'disabled')
            if mode == 'disabled':
                return JsonResponse({'success': True, 'message': 'Rerank 已关闭'})

            # 支持 RSA 加密的 API key
            api_key_encrypted = request.data.get('rerank_api_key_encrypted', '')
            if api_key_encrypted:
                try:
                    api_key = decrypt_password(api_key_encrypted)
                except Exception as e:
                    logger.error(f'解密 Rerank API key 失败: {e}')
                    return JsonResponse({'success': False, 'message': 'API密钥解密失败'})
            else:
                api_key = request.data.get('rerank_api_key', '')
            base_url = request.data.get('rerank_api_base_url', '')
            model = request.data.get('rerank_api_model', '')
            docker_url = request.data.get('rerank_docker_url', '')
            docker_timeout = int(request.data.get('rerank_docker_timeout', 30))

            if not api_key or not base_url or not model or not docker_url:
                config = UserEmbeddingConfig.get_or_default(request.user)
                if not api_key and config.rerank_api_key:
                    api_key = config.get_rerank_api_key()
                if not base_url and config.rerank_api_base_url:
                    base_url = config.rerank_api_base_url
                if not model and config.rerank_api_model:
                    model = config.rerank_api_model
                if not docker_url and config.rerank_docker_url:
                    docker_url = config.rerank_docker_url
                if docker_timeout == 30 and config.rerank_docker_timeout:
                    docker_timeout = config.rerank_docker_timeout

            results = {}
            if mode in ('api_only', 'api_first', 'docker_first'):
                if api_key and base_url and model:
                    success, msg = _test_rerank_api(api_key, base_url, model)
                    results['api'] = {'success': success, 'message': msg}
                elif not api_key:
                    results['api'] = {'success': False, 'message': '缺少 API 密钥，请填写后再测试（留空则使用已保存的密钥）'}
                else:
                    results['api'] = {'success': False, 'message': '缺少 API 地址或模型名称'}

            if mode in ('docker_only', 'docker_first', 'api_first'):
                if docker_url:
                    success, msg = _test_rerank_docker(docker_url, docker_timeout)
                    results['docker'] = {'success': success, 'message': msg}
                else:
                    results['docker'] = {'success': False, 'message': '缺少 Docker 地址'}

            if mode == 'api_only':
                return JsonResponse(results.get('api', {'success': False, 'message': '未配置'}))
            elif mode == 'docker_only':
                return JsonResponse(results.get('docker', {'success': False, 'message': '未配置'}))
            return JsonResponse({'success': True, 'results': results})

        return JsonResponse({'success': False, 'message': '无效的测试类型'})
