"""LLM 域服务层

分为三块：
1. 模型输出上限解析（供 `agent/config.py` 注册器调用）
2. 服务商预设读取 / 写回（DB 为真源，代码常量兜底）
3. 失败聚合与建议动作映射（见下方追加）
"""
import math
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from django.core.cache import cache
from django.db import transaction
from django.db.models import (
    Case,
    CharField,
    Count,
    DecimalField,
    F,
    Max,
    Q,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Length, Substr, TruncDate
from loguru import logger

from agent.config import model_max_output_tokens
from agent.failure import FailureType
from agent.llm_scenes import LLM_SCENES
from apps.user.provider_presets import PROVIDER_PRESETS

from .models import ApiRequestLog, ProviderModel, ProviderPreset, TokenUsageLog

#: 模型上限映射的缓存 key / TTL（缓存放在 resolver 内部，agent 层不引入 Django cache）
MODEL_CAP_CACHE_KEY = 'llm:model_cap_map'
MODEL_CAP_CACHE_TTL = 300


# ==================== 1. 模型输出上限 ====================


def resolve_model_cap(model_name: Optional[str]) -> Optional[int]:
    """查模型输出上限（精确模型名匹配）；未配置返回 None（不猜测、不裁剪）

    结果整体缓存在 `MODEL_CAP_CACHE_KEY`，避免每次 LLM 调用都打一次库。
    预设 CRUD 写操作后需调用 `invalidate_model_cap_cache()` 主动失效。
    """
    if not model_name:
        return None
    try:
        mapping = cache.get(MODEL_CAP_CACHE_KEY)
    except Exception as e:  # pragma: no cover - 缓存后端异常时退化为直查
        logger.debug(f'[resolve_model_cap] 读取缓存失败: {e}')
        mapping = None
    if mapping is None:
        try:
            mapping = dict(
                ProviderModel.objects
                .filter(is_active=True, max_output_tokens__isnull=False)
                .values_list('name', 'max_output_tokens')
            )
            cache.set(MODEL_CAP_CACHE_KEY, mapping, MODEL_CAP_CACHE_TTL)
        except Exception as e:  # pragma: no cover - 库不可用时不影响 LLM 主流程
            logger.debug(f'[resolve_model_cap] 查询失败，回退常量表: {e}')
            return None
    return mapping.get(model_name)


def invalidate_model_cap_cache() -> None:
    """预设写操作后主动失效模型上限缓存"""
    try:
        cache.delete(MODEL_CAP_CACHE_KEY)
    except Exception as e:  # pragma: no cover - 缓存不可用不影响写库
        logger.debug(f'[invalidate_model_cap_cache] 删除缓存失败: {e}')


# ==================== 2. 服务商预设 ====================


def _to_float(value: Any) -> float:
    """`Decimal` → float（JSON 出参统一用 float）"""
    if value is None:
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_decimal(value: Any) -> Decimal:
    """入参 → `Decimal`（非法值按 0 处理）"""
    if value in (None, ''):
        return Decimal('0')
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal('0')


def _preset_constant_fallback() -> Dict[str, Dict[str, Any]]:
    """回退代码常量（未 seed / 测试环境 / 误删数据时功能不塌）"""
    result: Dict[str, Dict[str, Any]] = {}
    for code, preset in PROVIDER_PRESETS.items():
        models: List[Dict[str, Any]] = []
        for model in preset.get('models', []):
            item = dict(model)
            item.setdefault('max_output_tokens', None)
            models.append(item)
        result[code] = {**preset, 'models': models}
    return result


def get_provider_presets() -> Dict[str, Dict[str, Any]]:
    """读取服务商预设，返回 `{code: {...}}` 的 dict（保持既有前端契约）

    DB 有数据用 DB；DB 为空（未 seed / 误删）回退代码常量。
    """
    presets = (
        ProviderPreset.objects.filter(is_active=True)
        .prefetch_related('models')
        .order_by('sort_order', 'code')
    )
    result: Dict[str, Dict[str, Any]] = {}
    for preset in presets:
        models = [
            {
                'name': model.name,
                'label': model.label or model.name,
                'input_price': _to_float(model.input_price),
                'output_price': _to_float(model.output_price),
                'cache_hit_price': _to_float(model.cache_hit_price),
                'max_output_tokens': model.max_output_tokens,
            }
            for model in preset.models.all()
            if model.is_active
        ]
        result[preset.code] = {
            'name': preset.name,
            'base_url': preset.base_url,
            'requires_proxy': preset.requires_proxy,
            'proxy_note': preset.proxy_note,
            'models': models,
        }
    if not result:
        return _preset_constant_fallback()
    return result


def can_edit_provider_presets(user) -> bool:
    """预设编辑权限：开发期放开，上线前收紧

    收紧时把返回值改成 `user.is_staff` 即可（所有写接口只调这一个函数）。
    """
    return bool(user and user.is_authenticated)
    # return bool(user and user.is_staff)          # ← 上线前启用此行


def provider_preset_exists(code: str) -> bool:
    """服务商预设是否存在（新增冲突 / 更新与删除的存在性判断）"""
    return ProviderPreset.objects.filter(code=code).exists()


@transaction.atomic
def upsert_provider_preset(code: str, data: Dict[str, Any]) -> ProviderPreset:
    """新增或整体替换一个服务商预设（models 数组整体替换）

    预设数据量小（个位数服务商 × 个位数模型），无需逐行 diff。
    """
    preset, _created = ProviderPreset.objects.update_or_create(
        code=code,
        defaults={
            'name': data.get('name') or code,
            'base_url': data.get('base_url') or '',
            'requires_proxy': bool(data.get('requires_proxy')),
            'proxy_note': data.get('proxy_note') or '',
            'is_active': bool(data.get('is_active', True)),
            'sort_order': int(data.get('sort_order') or 0),
        },
    )
    _replace_preset_models(preset, data.get('models') or [])
    invalidate_model_cap_cache()
    return preset


def _replace_preset_models(preset: ProviderPreset, models: List[Dict[str, Any]]) -> None:
    """整体替换某服务商下的模型列表"""
    preset.models.all().delete()
    rows = []
    for index, model in enumerate(models):
        name = (model.get('name') or '').strip()
        if not name:
            continue
        rows.append(ProviderModel(
            provider=preset,
            name=name,
            label=(model.get('label') or name).strip(),
            input_price=_to_decimal(model.get('input_price')),
            output_price=_to_decimal(model.get('output_price')),
            cache_hit_price=_to_decimal(model.get('cache_hit_price')),
            max_output_tokens=_to_optional_int(model.get('max_output_tokens')),
            is_active=bool(model.get('is_active', True)),
            sort_order=int(model.get('sort_order', index)),
        ))
    if rows:
        ProviderModel.objects.bulk_create(rows)


def _to_optional_int(value: Any) -> Optional[int]:
    """空 / 非法 → None（表示「未知，不裁剪」）"""
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@transaction.atomic
def delete_provider_preset(code: str) -> bool:
    """删除服务商预设（级联删除其模型）"""
    deleted, _ = ProviderPreset.objects.filter(code=code).delete()
    if deleted:
        invalidate_model_cap_cache()
    return bool(deleted)


# ==================== 3. 失败聚合（`GET /api/llm/failures/`） ====================

#: 明细表支持的排序口径（均为降序）
ORDER_WASTED_COST = 'wasted_cost'
ORDER_FAILED_ATTEMPTS = 'failed_attempts'
ORDER_FAILED_REQUESTS = 'failed_requests'
ORDER_CHOICES = (ORDER_WASTED_COST, ORDER_FAILED_ATTEMPTS, ORDER_FAILED_REQUESTS)

#: 明细分页
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

#: `max_tokens` 建议档位（向上取整）
SUGGESTION_TIERS = (8192, 16384, 32768, 65536, 131072)

#: 未截断成功样本少于该条数时不外推建议值（避免误导，见方案 2.7）
MIN_SUGGEST_SAMPLES = 10

#: 子调用后缀：`stream_structured` 的 repair / regen 轮次会在 `task_type` 后追加后缀
_SUBTASK_SUFFIXES = ('_repair', '_retry')

#: 兜底模块（未登记且无法按 token 前缀归类的历史场景）
MODULE_OTHER = 'other'
MODULE_OTHER_NAME = '其他'

#: 未登记场景的模块兜底表：`task_type` 的任一 token 命中即归属该模块
_MODULE_BY_TOKEN: Dict[str, Tuple[str, str]] = {
    'worldview': ('worldview', '世界观'),
    'outline': ('outline', '大纲'),
    'volume': ('volume', '卷'),
    'chapter': ('chapter', '章节'),
    # `reader_review` 是章节级的读者审阅，token 里没有 chapter，只能单列
    'reader': ('chapter', '章节'),
    'character': ('character', '人物清单'),
    'timeline': ('timeline', '时间线'),
    'project': ('project', '项目'),
    'note': ('note', '随手记'),
}

#: 提示词优化模块（`prompt_optimize_*` / `prompt_optimize_gen` 等历史命名）
MODULE_OPTIMIZE: Tuple[str, str] = ('optimize', '提示词优化')

#: 未登记到 `LLM_SCENES` 的 `task_type` 兜底中文名
#: 这些 key 不是「另一个场景」，而是某个 scene 的细分标签（`task_type` 默认取 `scene`，
#: 调用方显式传更细的标签时，日志里就出现这些名字），例如
#: `chapter_content_generate` 场景 → `chapter_content` 标签
#: 命名风格与 `LLM_SCENES` 的 `name` 保持一致（不带模块前缀，模块由 `module_name` 列单独出）
_LEGACY_SCENE_NAMES: Dict[str, str] = {
    # 章节
    'chapter_outline': '章节大纲生成',
    'chapter_content': '章节正文生成',
    'chapter_verify_fix': '章节校验修复',
    'chapter_chat': '章节对话改写',
    'batch_chapter_check': '章节批量校验',
    'reader_review': '章节读者审阅',
    # 人物清单
    'character_generate': '角色生成',
    'character_optimize': '角色优化',
    'character_from_outline': '从大纲提取角色',
    # 时间线
    'timeline_chat': '时间线对话',
    'timeline_single_optimize': '时间线条目优化',
    'timeline_generate_fields': '时间线字段生成',
    'timeline_check_optimize': '时间线一致性修复',
    # 世界观
    'worldview_faction_extract': '世界观阵营提取',
    # 卷
    'volume_analysis': '卷大纲分析',
    'volume_generate': '卷批量生成',
    # 项目
    'project_title_candidates': '项目书名候选',
    'project_title_suggest_json': '项目书名建议',
    'project_title_rewrite': '项目书名改写',
    'project_description_suggest': '项目简介建议',
    'project_enhance_description': '项目描述完善',
    # 提示词优化（历史命名，现为 `prompt_optimize_generate`）
    'prompt_optimize_gen': '提示词变体生成',
    # 脏数据（写入中断留下的非法 task_type）
    'ok': '未分类',
}

#: 分类 → 中文短名（前端筛选下拉 / 表格标签均由后端直出）
FAILURE_TYPE_LABELS: Dict[str, str] = {
    FailureType.TRUNCATED: '输出截断',
    FailureType.JSON_PARSE: 'JSON 解析失败',
    FailureType.VALIDATE_FAILED: '结构校验未通过',
    FailureType.EMPTY_OUTPUT: '模型空输出',
    FailureType.INTERRUPTED: '生成被中断',
    FailureType.TIMEOUT: '请求超时',
    FailureType.RATE_LIMIT: '供应商限流',
    FailureType.CONNECTION: '网络连接失败',
    FailureType.SERVER_ERROR: '供应商服务端错误',
    FailureType.AUTH: '鉴权失败',
    FailureType.BAD_REQUEST: '请求参数被拒',
    FailureType.NOT_FOUND: '模型/接口不存在',
    FailureType.UNKNOWN: '未识别原因',
}

#: 分类 → 归因 → 建议动作映射表
#: （`truncated` 的动作文案随生效 `max_tokens` / 模型上限动态生成，见
#: `_truncated_action`，故这里只留占位）
FAILURE_ACTION_MAP: Dict[str, Dict[str, str]] = {
    FailureType.TRUNCATED: {
        'cause': '输出达到 max_tokens 上限被截断',
        'action': '',
    },
    FailureType.JSON_PARSE: {
        'cause': '模型输出不是可解析的 JSON',
        'action': '该场景是 JSON 协议场景，建议到「提示词工作台」优化提示词，明确输出格式约束',
    },
    FailureType.VALIDATE_FAILED: {
        'cause': 'JSON 结构未通过校验',
        'action': '建议到「提示词工作台」检查输出协议与必需字段',
    },
    FailureType.EMPTY_OUTPUT: {
        'cause': '模型返回空内容',
        'action': '检查该场景的提示词与输入是否为空，或更换模型',
    },
    FailureType.INTERRUPTED: {
        'cause': '用户主动中断 / 连接中断',
        'action': '非系统问题，无需处理',
    },
    FailureType.TIMEOUT: {
        'cause': '请求超时',
        'action': '调大该场景的超时时间，或改用响应更快的模型',
    },
    FailureType.RATE_LIMIT: {
        'cause': '触发供应商限流',
        'action': '降低并发或延长重试等待；持续出现需提升供应商配额',
    },
    FailureType.CONNECTION: {
        'cause': '网络连接失败',
        'action': '检查网络与 base_url，必要时在「服务商预设」中配置代理',
    },
    FailureType.SERVER_ERROR: {
        'cause': '供应商服务端错误',
        'action': '稍后重试；持续出现需联系服务商或更换模型',
    },
    FailureType.AUTH: {
        'cause': '鉴权失败（API Key 无效或无权限）',
        'action': '到「LLM 配置」检查 API Key 是否正确、是否已过期',
    },
    FailureType.BAD_REQUEST: {
        'cause': '请求参数不被供应商接受',
        'action': '核对模型名与参数是否被该供应商支持',
    },
    FailureType.NOT_FOUND: {
        'cause': '模型或接口不存在',
        'action': '核对「LLM 配置」中的模型名与 base_url',
    },
    FailureType.UNKNOWN: {
        'cause': '未识别的失败原因',
        'action': '展开 error_message 明细进一步定位',
    },
}


def _safe_div(numerator: Any, denominator: Any) -> float:
    """安全除法（分母为 0 / 非法值 → 0.0），结果保留 4 位小数"""
    try:
        numerator = float(numerator or 0)
        denominator = float(denominator or 0)
    except (TypeError, ValueError):
        return 0.0
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def _percentile(values: List[int], ratio: float) -> Optional[int]:
    """线性插值分位数（`values` 为空 → None）"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return int(ordered[0])
    position = ratio * (len(ordered) - 1)
    low = int(math.floor(position))
    high = min(low + 1, len(ordered) - 1)
    return int(round(ordered[low] + (ordered[high] - ordered[low]) * (position - low)))


def _ceil_to_tier(value: float) -> Optional[int]:
    """向上取档位（8K / 16K / 32K / 64K / 128K）；超出最大档位 → None"""
    for tier in SUGGESTION_TIERS:
        if value <= tier:
            return tier
    return None


def _parse_date(value: Any) -> Optional[date]:
    """解析 `YYYY-MM-DD`（非法 / 空 → None，不抛错）"""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _scene_expr():
    """把 `task_type` 归一成**基准场景**：剥掉 `_repair` / `_retry` 子调用后缀

    一次 `stream_structured` 请求的三轮分别落成 `scene` / `scene_repair` /
    `scene_retry`，三者**共享同一个 `request_id`**。不归一的话，同一个请求会在
    明细里被拆成三行，`total_requests` 的 `COUNT(DISTINCT)` 也会重复计数。
    """
    expr = F('task_type')
    for suffix in _SUBTASK_SUFFIXES:
        expr = Case(
            When(task_type__endswith=suffix,
                 then=Substr('task_type', 1, Length('task_type') - len(suffix))),
            default=expr,
        )
    return expr


def _scene_name(scene_key: str) -> str:
    """场景 key → 中文名（后端直出，前端不硬编码）

    取名顺序：`LLM_SCENES` 登记名 → 历史场景兜底表 → 原样返回 key
    （最后一级保留原始 key，宁可露出英文也不编造含义）
    """
    if not scene_key:
        return '未分类'
    spec = LLM_SCENES.get(scene_key)
    if spec:
        return spec.get('name') or scene_key
    return _LEGACY_SCENE_NAMES.get(scene_key) or scene_key


def _strip_subtask(task_type: str) -> str:
    """`chapter_content_generate_repair` → `chapter_content_generate`

    与 `_scene_expr` 的 SQL 归一语义保持一致（两者必须同进同退，否则
    「按模块筛选」翻译出来的 `task_type` 集合会对不上分组结果）。
    """
    for suffix in _SUBTASK_SUFFIXES:
        if task_type.endswith(suffix):
            return task_type[:-len(suffix)]
    return task_type


def _task_type_variants(scene_keys) -> List[str]:
    """基准场景 key → 含 `_repair` / `_retry` 子调用的 `task_type` 取值列表"""
    variants: List[str] = []
    for key in scene_keys:
        variants.append(key)
        variants.extend(key + suffix for suffix in _SUBTASK_SUFFIXES)
    return variants


def _module_of(scene_key: str) -> Tuple[str, str]:
    """基准场景 key → `(module, module_name)`（后端直出，前端不硬编码）

    优先取 `LLM_SCENES` 中登记的 `group` / `group_name`（唯一真源）；历史场景
    （`chapter_content` / `volume_generate` / `character_generate` /
    `prompt_optimize_gen` 等）未登记，按 `task_type` 的 token 前缀兜底，
    避免它们整片掉进「其他」而看不出属于哪个业务模块。
    """
    spec = LLM_SCENES.get(scene_key)
    if spec:
        return (spec.get('group') or MODULE_OTHER,
                spec.get('group_name') or MODULE_OTHER_NAME)
    tokens = [token for token in str(scene_key or '').split('_') if token]
    if 'optimize' in tokens or 'prompt' in tokens:
        return MODULE_OPTIMIZE
    for token in tokens:
        found = _MODULE_BY_TOKEN.get(token)
        if found:
            return found
    return MODULE_OTHER, MODULE_OTHER_NAME


def _error_type_name(error_type: str) -> str:
    """分类 → 中文短名（未知取值原样返回，不吞信息）"""
    return FAILURE_TYPE_LABELS.get(error_type) or error_type or \
        FAILURE_TYPE_LABELS[FailureType.UNKNOWN]


def _metric_annotations() -> Dict[str, Any]:
    """一次 GROUP BY 拿到的全部基础计数（每次返回新 dict，避免聚合对象被复用污染）

    分母红线：请求级计数一律用 `filter=~Q(request_id='')` 剔除空值——
    空串会被 `COUNT(DISTINCT)` 坍缩成**一个「伪请求」**，几千条空值记录会把
    请求数严重低估。该写法与 `COUNT(DISTINCT NULLIF(request_id, ''))` 语义等价。
    """
    failed = Q(is_success=False)
    final = Q(is_final_failure=True)
    named = ~Q(request_id='')
    return {
        'total_attempts': Count('id'),
        'total_requests': Count('request_id', distinct=True, filter=named),
        'failed_attempts': Count('id', filter=failed),
        'failed_requests': Count('request_id', distinct=True, filter=final & named),
        'interrupted_requests': Count('request_id', distinct=True,
                                      filter=final & named
                                      & Q(error_type=FailureType.INTERRUPTED)),
        'wasted_tokens': Coalesce(Sum('total_tokens', filter=failed), 0),
        'wasted_cost': Coalesce(Sum('cost', filter=failed), Decimal('0'),
                                output_field=DecimalField(max_digits=14, decimal_places=4)),
    }


def _build_metrics(raw: Dict[str, Any]) -> Dict[str, Any]:
    """原始计数 → 出参指标（含派生比率）

    `request_failure_rate` 排除 `interrupted`（用户主动取消不是系统问题，见方案 2.6），
    被排除的部分单独由 `interrupted_requests` 承载。
    """
    total_requests = int(raw.get('total_requests') or 0)
    total_attempts = int(raw.get('total_attempts') or 0)
    failed_requests = int(raw.get('failed_requests') or 0)
    interrupted = int(raw.get('interrupted_requests') or 0)
    with_failure = int(raw.get('requests_with_failure') or 0)
    return {
        'total_requests': total_requests,
        'total_attempts': total_attempts,
        'failed_requests': failed_requests,
        'request_failure_rate': _safe_div(failed_requests - interrupted, total_requests),
        'failed_attempts': int(raw.get('failed_attempts') or 0),
        'attempt_failure_rate': _safe_div(raw.get('failed_attempts'), total_attempts),
        'avg_attempts_per_failed_request': _safe_div(raw.get('attempts_of_failed'),
                                                     failed_requests),
        'retry_rescued_rate': _safe_div(with_failure - failed_requests, with_failure),
        'wasted_tokens': int(raw.get('wasted_tokens') or 0),
        'wasted_cost': _to_float(raw.get('wasted_cost')),
        'interrupted_requests': interrupted,
    }


def _positive_int(value: Any, default: int) -> int:
    """入参 → int（空 / 非法 → default，不抛错）"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _scope_queryset(*, user, start: Any = None, end: Any = None, project_id: Any = None,
                    exclude_legacy: bool = False):
    """聚合范围查询集（用户 + 时间 + 项目 + legacy 开关）

    不含「模块 / 提示词 / 失败原因」筛选：这三个筛选分别落在 task_type 集合与
    error_type 上，由调用方按需追加，避免把「分面统计」和「明细筛选」搅在一起。
    """
    qs = TokenUsageLog.objects.filter(user=user)
    start_date = _parse_date(start)
    if start_date:
        qs = qs.filter(created_at__date__gte=start_date)
    end_date = _parse_date(end)
    if end_date:
        qs = qs.filter(created_at__date__lte=end_date)
    project_id = _to_optional_int(project_id)
    if project_id is not None:
        qs = qs.filter(project_id=project_id)
    if exclude_legacy:
        qs = qs.exclude(request_id__startswith='legacy-')
    return qs


def _error_type_expr():
    """`error_type` 归一：历史空值归入 `unknown`（与前端展示口径一致）"""
    return Case(
        When(error_type='', then=Value(FailureType.UNKNOWN)),
        default=F('error_type'),
        output_field=CharField(),
    )


def _group_rows(scope) -> List[Dict[str, Any]]:
    """按 (基准场景, 归一失败原因) 聚合**每一条失败调用**

    分组不依赖 `is_final_failure`：历史数据该标记未回填时，若按它过滤，整片失败会
    从明细里消失（这正是「只看到提示词优化失败」的成因）。只有 `failed_requests`
    才用该标记去重——一个最终失败请求只算一次。
    """
    return list(
        scope.filter(is_success=False)
        .exclude(request_id='')
        .annotate(scene=_scene_expr(), error_type_norm=_error_type_expr())
        .values('scene', 'error_type_norm')
        .annotate(
            failed_attempts=Count('id'),
            failed_requests=Count('request_id', distinct=True, filter=Q(is_final_failure=True)),
            wasted_tokens=Coalesce(Sum('total_tokens'), 0),
            wasted_cost=Coalesce(Sum('cost'), Decimal('0'),
                                 output_field=DecimalField(max_digits=14, decimal_places=4)),
            max_tokens_in_effect=Max('max_tokens'),
            model_name=Max('model_name'),
            last_id=Max('id'),
            last_failed_at=Max('created_at'),
        )
    )


def _last_messages(rows: List[Dict[str, Any]]) -> Dict[int, str]:
    """每组失败原因取一条最新 `error_message` 作为明细样本（一次查询，避免 N+1）"""
    ids = [row['last_id'] for row in rows if row.get('last_id')]
    if not ids:
        return {}
    return dict(TokenUsageLog.objects.filter(id__in=ids).values_list('id', 'error_message'))


def _build_rows(rows: List[Dict[str, Any]], messages: Dict[int, str],
                samples: Dict[str, List[int]]) -> List[Dict[str, Any]]:
    """聚合行 → 出参明细（模块 / 提示词 / 失败原因三元组）"""
    result: List[Dict[str, Any]] = []
    for row in rows:
        scene_key = row.get('scene') or 'unknown'
        module, module_name = _module_of(scene_key)
        error_type = row.get('error_type_norm') or FailureType.UNKNOWN
        model_name = row.get('model_name') or ''
        model_cap = model_max_output_tokens(model_name) if model_name else None
        max_tokens_in_effect = int(row.get('max_tokens_in_effect') or 0) or None

        p95: Optional[int] = None
        suggested: Optional[int] = None
        if error_type == FailureType.TRUNCATED:
            scene_samples = samples.get(scene_key) or []
            p95 = _percentile(scene_samples, 0.95) if scene_samples else None
            suggested, reason = _suggest_max_tokens(p95, len(scene_samples), model_cap)
            cause = FAILURE_ACTION_MAP[FailureType.TRUNCATED]['cause']
            action = _truncated_action(max_tokens_in_effect, model_cap, suggested, reason)
        else:
            entry = FAILURE_ACTION_MAP.get(error_type, FAILURE_ACTION_MAP[FailureType.UNKNOWN])
            cause = entry['cause']
            action = entry['action']

        result.append({
            'module': module,
            'module_name': module_name,
            'scene': scene_key,
            'scene_name': _scene_name(scene_key),
            'error_type': error_type,
            'error_type_name': _error_type_name(error_type),
            'failed_requests': int(row.get('failed_requests') or 0),
            'failed_attempts': int(row.get('failed_attempts') or 0),
            'wasted_tokens': int(row.get('wasted_tokens') or 0),
            'wasted_cost': _to_float(row.get('wasted_cost')),
            'max_tokens_in_effect': max_tokens_in_effect,
            'model_name': model_name,
            'model_cap': model_cap,
            'p95_success_output_tokens': p95,
            'suggested_max_tokens': suggested,
            'last_failed_at': (row['last_failed_at'].isoformat()
                               if row.get('last_failed_at') else None),
            'error_message': messages.get(row.get('last_id')) or '',
            'cause': cause,
            'action': action,
        })
    return result


def _matches(item: Dict[str, Any], *, module: Optional[str] = None,
             scene: Optional[str] = None, error_type: Optional[str] = None) -> bool:
    """三元组是否命中筛选条件（未传的条件视为不限制）"""
    if module and item['module'] != module:
        return False
    if scene and item['scene'] != scene:
        return False
    if error_type and item['error_type'] != error_type:
        return False
    return True


def _facet(rows: List[Dict[str, Any]], key_field: str, label_of, extra: Dict[str, Any],
           ) -> List[Dict[str, Any]]:
    """分面计数：统计「除自身以外」其余筛选条件下的分布

    例如「模块」下拉的计数忽略模块自身的选择——否则一旦选中某个模块，其余选项的
    计数全变 0，用户就无法再切回去。计数按失败原因条数（`count`）排序。
    """
    buckets: Dict[str, Dict[str, Any]] = {}
    for item in rows:
        if not _matches(item, **extra):
            continue
        key = item[key_field]
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                'value': key,
                'label': label_of(item),
                'count': 0,
                'failed_requests': 0,
                'failed_attempts': 0,
                'wasted_cost': 0.0,
            }
            buckets[key] = bucket
        bucket['count'] += 1
        bucket['failed_requests'] += item['failed_requests']
        bucket['failed_attempts'] += item['failed_attempts']
        bucket['wasted_cost'] = round(bucket['wasted_cost'] + item['wasted_cost'], 4)
    return sorted(buckets.values(), key=lambda entry: (-entry['count'], entry['value']))


def _build_filters(rows: List[Dict[str, Any]], *, module: Optional[str], scene: Optional[str],
                   error_type: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    """三个筛选下拉的候选值 + 计数（后端直出，前端只负责渲染）"""
    modules = _facet(rows, 'module', lambda item: item['module_name'],
                     {'scene': scene, 'error_type': error_type})
    scenes = _facet(rows, 'scene', lambda item: item['scene_name'],
                    {'module': module, 'error_type': error_type})
    error_types = _facet(rows, 'error_type', lambda item: item['error_type_name'],
                         {'module': module, 'scene': scene})
    # 提示词候选带上所属模块，前端可在「已选模块」时给出更准确的提示
    scene_module = {item['scene']: (item['module'], item['module_name']) for item in rows}
    for entry in scenes:
        entry['module'], entry['module_name'] = scene_module.get(
            entry['value'], (MODULE_OTHER, MODULE_OTHER_NAME))
    return {'modules': modules, 'scenes': scenes, 'error_types': error_types}


def _scope_scene_keys(scope) -> List[str]:
    """范围内出现过的**基准场景** key

    「模块」是场景的派生维度，无法直接写进 SQL where，只能先把范围内的
    `task_type` 取出来归一再反查，这也是模块筛选唯一的额外查询（仅在选了模块时触发）。
    """
    task_types = scope.values_list('task_type', flat=True).distinct()
    return sorted({_strip_subtask(task_type) for task_type in task_types if task_type})


def _selected_scene_keys(scope, *, module: Optional[str],
                         scene: Optional[str]) -> Optional[List[str]]:
    """把「模块 / 提示词」筛选翻译成基准场景 key 列表（None 表示不限场景）"""
    if module:
        keys = [key for key in _scope_scene_keys(scope) if _module_of(key)[0] == module]
        if scene:
            keys = [key for key in keys if key == scene]
        return keys
    if scene:
        return [scene]
    return None


def _summary_metrics(qs) -> Dict[str, Any]:
    """全局指标（跨全部场景）"""
    raw = qs.aggregate(**_metric_annotations())
    raw['requests_with_failure'] = (
        qs.filter(is_success=False).exclude(request_id='')
        .aggregate(n=Count('request_id', distinct=True))['n'] or 0
    )
    failed_ids = qs.filter(is_final_failure=True).exclude(request_id='').values('request_id')
    raw['attempts_of_failed'] = (
        qs.filter(request_id__in=failed_ids).exclude(request_id='').count()
    )
    return _build_metrics(raw)


def _success_sample_map(qs, scenes: List[str]) -> Dict[str, List[int]]:
    """各场景**未截断成功样本**的 `output_tokens` 列表（2.7 的外推基线）

    截断样本的 `output_tokens ≈ max_tokens` 是「撞墙值」而非真实需求值，
    必须排除，否则外推只会得出 `max_tokens × 1.2` 这种自欺欺人的假建议。
    """
    if not scenes:
        return {}
    rows = (qs.filter(is_success=True).exclude(finish_reason='length')
            .annotate(scene=_scene_expr()).filter(scene__in=scenes)
            .values_list('scene', 'output_tokens'))
    grouped: Dict[str, List[int]] = defaultdict(list)
    for scene_key, output_tokens in rows:
        grouped[scene_key].append(int(output_tokens or 0))
    return grouped


def _suggest_max_tokens(p95: Optional[int], sample_count: int,
                        model_cap: Optional[int]) -> Tuple[Optional[int], str]:
    """2.7 建议算法：返回 `(suggested_max_tokens, reason)`

    reason 取值：`ok` / `insufficient_samples` / `capped` / `beyond_tiers`。
    `suggested > model_cap` 时返回 `None` 并由调用方**翻转结论**为「需分段生成」——
    这是本算法最有价值的分支：配 200000 的 `max_tokens` 对多数模型远超硬上限，
    这类截断根本不是调参能解决的。
    """
    if p95 is None or sample_count < MIN_SUGGEST_SAMPLES:
        return None, 'insufficient_samples'
    if p95 <= 0:
        return None, 'insufficient_samples'
    target = _ceil_to_tier(p95 * 1.2)
    if target is None:
        return None, 'beyond_tiers'
    if model_cap and target > model_cap:
        return None, 'capped'
    return target, 'ok'


def _truncated_action(max_tokens_in_effect: Optional[int], model_cap: Optional[int],
                      suggested: Optional[int], reason: str) -> str:
    """截断场景的建议文案（随「建议值是否被模型上限封顶」翻转）"""
    if reason == 'capped':
        return (f'模型输出上限 {model_cap} 已生效，调大 max_tokens 无效，'
                f'需改为分段生成')
    if reason == 'beyond_tiers':
        return f'所需输出已超出最大档位 {SUGGESTION_TIERS[-1]}，调大 max_tokens 无效，需改为分段生成'
    if reason == 'insufficient_samples':
        return '未截断成功样本不足，暂不给出建议值，可先手工调大 max_tokens 观察'
    current = max_tokens_in_effect or 0
    return f'建议把 max_tokens 从 {current} 调到 {suggested}'


def aggregate_failures(*, user, start: Any = None, end: Any = None, project_id: Any = None,
                       module: Optional[str] = None, scene: Optional[str] = None,
                       error_type: Optional[str] = None,
                       order_by: str = ORDER_WASTED_COST, exclude_legacy: bool = False,
                       page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
    """失败分析聚合：模块 · 提示词 · 失败原因 三元组 + 分面筛选 + 分页

    统计范围覆盖**项目生成全过程**（世界观 / 大纲 / 卷 / 章节 / 人物 / 时间线 /
    提示词优化 / 随手记 …），模块由场景派生（见 `_module_of`）。

    Args:
        user: 限定用户（本期不做跨用户视角）
        start / end: `YYYY-MM-DD`，按 `created_at` 的本地日期过滤
        project_id: 项目过滤
        module: 业务模块 key（`LLM_SCENES.group` / 前缀兜底）
        scene: 基准场景 key（自动带上 `_repair` / `_retry` 子调用）
        error_type: 失败原因分类（`unknown` 同时匹配空值）
        order_by: `wasted_cost` / `failed_attempts` / `failed_requests`（均降序）
        exclude_legacy: 是否排除搬迁回填的 `legacy-*` 历史记录
        page / page_size: 明细分页（`page_size` 上限 `MAX_PAGE_SIZE`）

    Returns:
        `{'order_by', 'summary', 'rows', 'filters', 'pagination', 'notes'}`；
        `rows` 仅当前页；`filters` 为三个下拉的候选值与计数；`summary` 为
        「模块 + 提示词」范围内的整体口径（失败原因筛选只作用于 `rows`）。
    """
    if order_by not in ORDER_CHOICES:
        order_by = ORDER_WASTED_COST
    page = max(1, _positive_int(page, 1))
    page_size = min(MAX_PAGE_SIZE, max(1, _positive_int(page_size, DEFAULT_PAGE_SIZE)))

    scope = _scope_queryset(user=user, start=start, end=end,
                            project_id=project_id, exclude_legacy=exclude_legacy)

    raw_rows = _group_rows(scope)
    messages = _last_messages(raw_rows)
    # p95 基线只跟「场景」有关，必须取完整范围的未截断成功样本，
    # 不能用被失败原因筛选过的查询集（成功记录的 error_type 恒为空）
    truncated_scenes = sorted({row['scene'] for row in raw_rows
                               if row.get('scene')
                               and row.get('error_type_norm') == FailureType.TRUNCATED})
    samples = _success_sample_map(scope, truncated_scenes)
    rows = _build_rows(raw_rows, messages, samples)

    filtered = [item for item in rows
                if _matches(item, module=module, scene=scene, error_type=error_type)]
    filtered.sort(key=lambda item: (-float(item.get(order_by) or 0),
                                    item['module'], item['scene'], item['error_type']))

    total = len(filtered)
    total_pages = int(math.ceil(total / page_size)) if total else 0
    if total_pages and page > total_pages:
        page = total_pages
    offset = (page - 1) * page_size
    page_rows = filtered[offset:offset + page_size]

    filtered_failed_requests = sum(item['failed_requests'] for item in filtered)
    for item in page_rows:
        item['share'] = _safe_div(item['failed_requests'], filtered_failed_requests)

    summary_qs = scope
    scene_keys = _selected_scene_keys(scope, module=module, scene=scene)
    if scene_keys is not None:
        summary_qs = summary_qs.filter(task_type__in=_task_type_variants(scene_keys))

    return {
        'order_by': order_by,
        'summary': _summary_metrics(summary_qs),
        'rows': page_rows,
        'filters': _build_filters(rows, module=module, scene=scene, error_type=error_type),
        'pagination': {
            'page': page,
            'page_size': page_size,
            'total': total,
            'total_pages': total_pages,
        },
        'notes': {
            'wasted': '失败消耗为下界：401 / 超时等供应商未计费的失败记 0，'
                      '适合做相对排序，不宜当精确账单',
            'request_failure_rate': '已排除 interrupted（用户主动取消不算系统问题），'
                                    '该部分单独由 interrupted_requests 呈现',
            'scope': '顶部指标按「模块 + 提示词」范围统计；失败原因筛选只作用于下方明细',
            'rows': '一行 = 一个「模块 · 提示词 · 失败原因」组合，'
                    '失败尝试为该组合下的失败调用条数，失败请求按最终失败去重',
        },
    }


# ==================== 3. 趋势 + 排行 ====================


def _safe_rate(failed: int, total: int) -> Optional[float]:
    return round(failed / total, 4) if total > 0 else None


def aggregate_failure_trends(*, user, start=None, end=None, project_id=None,
                             exclude_legacy=False) -> Dict[str, Any]:
    """趋势 + 排行聚合，返回：

    - daily:  [{date, total_requests, failed_requests, failure_rate}]
    - by_dimension:  {'module': [...], 'scene': [...], 'error_type': [...], 'project': [...]}
      每项元素为 {dimension_key, dimension_name, daily: [{date, total_requests, failed_requests, failure_rate}]}
    - top:  {'module': [...], 'scene': [...], 'project': [...]}
      每项元素为 {key, name, failed_requests, failed_attempts, wasted_cost}
    """
    scope = _scope_queryset(user=user, start=start, end=end,
                            project_id=project_id, exclude_legacy=exclude_legacy)

    # ---- 1. 整体每日趋势 ----
    daily_qs = (
        scope.exclude(request_id='')
        .annotate(date=TruncDate('created_at'))
        .values('date')
        .annotate(
            total_requests=Count('request_id', distinct=True),
            failed_requests=Count('request_id', distinct=True,
                                  filter=Q(is_final_failure=True)),
        )
        .order_by('date')
    )
    daily: List[Dict] = []
    for row in daily_qs:
        daily.append({
            'date': str(row['date']),
            'total_requests': row['total_requests'],
            'failed_requests': row['failed_requests'],
            'failure_rate': _safe_rate(row['failed_requests'], row['total_requests']),
        })

    # ---- 2. 按维度拆分的每日趋势 ----
    dim_qs = (
        scope.exclude(request_id='')
        .annotate(
            date=TruncDate('created_at'),
            scene_expr=_scene_expr(),
        )
        .values('date', 'scene_expr')
        .annotate(
            total_requests=Count('request_id', distinct=True),
            failed_requests=Count('request_id', distinct=True,
                                  filter=Q(is_final_failure=True)),
        )
        .order_by('date')
    )

    # 按 scene → module / scene / project 拆分
    dim_daily: Dict[str, Dict[str, Dict]] = {
        'module': defaultdict(lambda: defaultdict(lambda: {'total': 0, 'failed': 0})),
        'scene': defaultdict(lambda: defaultdict(lambda: {'total': 0, 'failed': 0})),
    }
    for row in dim_qs:
        date_str = str(row['date'])
        scene_key = row['scene_expr'] or 'unknown'
        total = row['total_requests']
        failed = row['failed_requests']

        # 按 scene
        dim_daily['scene'][scene_key][date_str]['total'] += total
        dim_daily['scene'][scene_key][date_str]['failed'] += failed

        # 按 module
        module_key = _module_of(scene_key)[0]
        dim_daily['module'][module_key][date_str]['total'] += total
        dim_daily['module'][module_key][date_str]['failed'] += failed

    # project 维度直接查（scope 里取 distinct project）
    dim_daily['project'] = defaultdict(lambda: defaultdict(lambda: {'total': 0, 'failed': 0}))
    proj_daily_qs = (
        scope.exclude(request_id='')
        .annotate(date=TruncDate('created_at'))
        .values('date', 'project_id')
        .annotate(
            total_requests=Count('request_id', distinct=True),
            failed_requests=Count('request_id', distinct=True,
                                  filter=Q(is_final_failure=True)),
        )
        .order_by('date')
    )
    for row in proj_daily_qs:
        date_str = str(row['date'])
        pid = row['project_id'] or 0
        dim_daily['project'][pid][date_str]['total'] += row['total_requests']
        dim_daily['project'][pid][date_str]['failed'] += row['failed_requests']

    # error_type 维度（失败原因不按日趋势，只出 top）
    etype_qs = (
        scope.filter(is_success=False).exclude(request_id='')
        .annotate(error_type_norm=_error_type_expr())
        .values('error_type_norm')
        .annotate(
            failed_attempts=Count('id'),
            failed_requests=Count('request_id', distinct=True,
                                  filter=Q(is_final_failure=True)),
            wasted_tokens=Coalesce(Sum('total_tokens'), 0),
            wasted_cost=Coalesce(Sum('cost'), Decimal('0'),
                                 output_field=DecimalField(max_digits=14, decimal_places=4)),
        )
    )
    error_type_top: List[Dict] = []
    for row in etype_qs:
        et = row['error_type_norm'] or FailureType.UNKNOWN
        error_type_top.append({
            'key': et,
            'name': _error_type_name(et),
            'failed_requests': row['failed_requests'],
            'failed_attempts': row['failed_attempts'],
            'wasted_tokens': row['wasted_tokens'],
            'wasted_cost': float(row['wasted_cost']),
        })
    error_type_top.sort(key=lambda x: -x['failed_requests'])

    # ---- 3. 构建 by_dimension ----
    all_dates = sorted({d['date'] for d in daily})

    def _build_dim_series(data: Dict[str, Dict[str, Dict]], name_map: Optional[Dict] = None) -> List[Dict]:
        result = []
        for key in sorted(data.keys()):
            daily_map = data[key]
            display_name = (name_map or {}).get(key, key)
            series = []
            for d in all_dates:
                entry = daily_map.get(d)
                if entry is None:
                    series.append({'date': d, 'total_requests': 0, 'failed_requests': 0, 'failure_rate': None})
                else:
                    series.append({
                        'date': d,
                        'total_requests': entry['total'],
                        'failed_requests': entry['failed'],
                        'failure_rate': _safe_rate(entry['failed'], entry['total']),
                    })
            result.append({'key': key, 'name': display_name, 'daily': series})
        return result

    # module name map
    module_names = {}
    for key in dim_daily['module']:
        module_names[key] = _module_of(key)[1]

    # scene name map
    scene_names = {}
    for key in dim_daily['scene']:
        scene_names[key] = _scene_name(key)

    # project name map (lazy import to avoid circular)
    project_names = {}
    project_ids = [k for k in dim_daily['project'].keys() if k]
    if project_ids:
        from apps.project.models import ProjectList
        for p in ProjectList.objects.filter(id__in=project_ids).values_list('id', 'title'):
            project_names[p[0]] = p[1]
    project_names[0] = '未分类'

    by_dimension = {
        'module': _build_dim_series(dim_daily['module'], module_names),
        'scene': _build_dim_series(dim_daily['scene'], scene_names),
        'error_type': [{'key': et['key'], 'name': et['name'],
                        'daily': []} for et in error_type_top],
        'project': _build_dim_series(dim_daily['project'], project_names),
    }

    # ---- 4. 构建 top（全范围汇总，不分日）----
    # module top
    module_agg: Dict[str, Dict] = defaultdict(lambda: {'failed_requests': 0, 'failed_attempts': 0, 'wasted_cost': 0.0})
    scene_agg: Dict[str, Dict] = defaultdict(lambda: {'failed_requests': 0, 'failed_attempts': 0, 'wasted_cost': 0.0})
    project_agg: Dict[int, Dict] = defaultdict(lambda: {'failed_requests': 0, 'failed_attempts': 0, 'wasted_cost': 0.0})

    fail_rows = _group_rows(scope)
    for row in fail_rows:
        scene_key = row['scene'] or 'unknown'
        module_key = _module_of(scene_key)[0]
        fr = row['failed_requests']
        fa = row['failed_attempts']
        wc = float(row['wasted_cost'])

        module_agg[module_key]['failed_requests'] += fr
        module_agg[module_key]['failed_attempts'] += fa
        module_agg[module_key]['wasted_cost'] += wc

        scene_agg[scene_key]['failed_requests'] += fr
        scene_agg[scene_key]['failed_attempts'] += fa
        scene_agg[scene_key]['wasted_cost'] += wc

    # project-level aggregation
    proj_agg_qs = (
        scope.filter(is_success=False).exclude(request_id='')
        .values('project_id')
        .annotate(
            failed_requests=Count('request_id', distinct=True,
                                  filter=Q(is_final_failure=True)),
            failed_attempts=Count('id'),
            wasted_cost=Coalesce(Sum('cost'), Decimal('0'),
                                 output_field=DecimalField(max_digits=14, decimal_places=4)),
        )
    )
    for row in proj_agg_qs:
        pid = row['project_id'] or 0
        project_agg[pid]['failed_requests'] = row['failed_requests']
        project_agg[pid]['failed_attempts'] = row['failed_attempts']
        project_agg[pid]['wasted_cost'] = float(row['wasted_cost'])

    def _to_top_list(agg: Dict, name_fn) -> List[Dict]:
        items = [{'key': k, 'name': name_fn(k), **v} for k, v in agg.items()]
        items.sort(key=lambda x: -x['failed_requests'])
        return items

    top = {
        'module': _to_top_list(module_agg, lambda k: _module_of(k)[1]),
        'scene': _to_top_list(scene_agg, _scene_name),
        'project': _to_top_list(project_agg, lambda k: project_names.get(k, str(k))),
    }

    return {
        'daily': daily,
        'by_dimension': by_dimension,
        'top': top,
    }


# ==================== 4. 按任务聚合（trace_id）+ 请求日志 ====================

#: 未分组行的展示名（存量数据 `trace_id=''`）
UNGROUPED_TRACE_NAME = '未分组'


def _build_trace_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """聚合行 → 按任务明细行"""
    trace_id = row.get('trace_id') or ''
    scene_key = _strip_subtask(row.get('scene_key') or '')
    module, module_name = _module_of(scene_key)
    return {
        'trace_id': trace_id,
        'trace_name': trace_id or UNGROUPED_TRACE_NAME,
        'scene': scene_key or 'unknown',
        'scene_name': _scene_name(scene_key) if scene_key else UNGROUPED_TRACE_NAME,
        'module': module,
        'module_name': module_name,
        'calls': int(row.get('calls') or 0),
        'input_tokens': int(row.get('input_tokens') or 0),
        'output_tokens': int(row.get('output_tokens') or 0),
        'total_tokens': int(row.get('total_tokens') or 0),
        'cost': _to_float(row.get('cost')),
        'failed_calls': int(row.get('failed_calls') or 0),
        'project_id': row.get('project_id'),
        'last_at': row['last_at'].isoformat() if row.get('last_at') else None,
    }


def _trace_summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """全范围（非当前页）的按任务口径汇总"""
    calls = sum(item['calls'] for item in rows)
    return {
        'traces': len(rows),
        'calls': calls,
        'input_tokens': sum(item['input_tokens'] for item in rows),
        'output_tokens': sum(item['output_tokens'] for item in rows),
        'total_tokens': sum(item['total_tokens'] for item in rows),
        'cost': _to_float(sum(item['cost'] for item in rows)),
        'failed_calls': sum(item['failed_calls'] for item in rows),
        # 平均每次请求触发的 LLM 调用次数：评估「一个前端请求裂成几十条」的程度
        'avg_calls_per_trace': _safe_div(calls, len(rows)),
    }


def aggregate_by_trace(*, user, start: Any = None, end: Any = None, project_id: Any = None,
                       page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
    """按**请求级 `trace_id`** 聚合：一次前端请求 = 一行 = N 次 LLM 调用求和

    与「按调用」口径（`aggregate_failures`，以 `request_id` 为请求单位）**平行并存**，
    两者回答不同问题：本函数回答「这一次操作总共花了多少」，前者回答「哪一类调用在浪费」。

    存量数据的 `trace_id=''` 不做回填，天然坍缩成一行「未分组」。

    Returns:
        `{'rows', 'summary', 'pagination', 'notes'}`
    """
    page = max(1, _positive_int(page, 1))
    page_size = min(MAX_PAGE_SIZE, max(1, _positive_int(page_size, DEFAULT_PAGE_SIZE)))

    scope = _scope_queryset(user=user, start=start, end=end, project_id=project_id)
    grouped = list(
        scope.values('trace_id').annotate(
            calls=Count('id'),
            input_tokens=Coalesce(Sum('input_tokens'), 0),
            output_tokens=Coalesce(Sum('output_tokens'), 0),
            total_tokens=Coalesce(Sum('total_tokens'), 0),
            cost=Coalesce(Sum('cost'), Decimal('0'),
                          output_field=DecimalField(max_digits=14, decimal_places=4)),
            failed_calls=Count('id', filter=Q(is_success=False)),
            # 一个 trace 通常只对应一个场景 / 项目，取 Max 即可代表
            scene_key=Max('task_type'),
            project_id=Max('project_id'),
            last_at=Max('created_at'),
        ).order_by('-last_at')
    )

    rows = [_build_trace_row(row) for row in grouped]
    total = len(rows)
    total_pages = int(math.ceil(total / page_size)) if total else 0
    if total_pages and page > total_pages:
        page = total_pages
    offset = (page - 1) * page_size

    return {
        'rows': rows[offset:offset + page_size],
        'summary': _trace_summary(rows),
        'pagination': {
            'page': page,
            'page_size': page_size,
            'total': total,
            'total_pages': total_pages,
        },
        'notes': {
            'trace': '一行 = 一次前端请求（`trace_id`），调用次数为该请求内所有 LLM 调用'
                     '（含 repair / regen 与重试）之和',
            'ungrouped': f'`trace_id` 为空的历史数据合并为「{UNGROUPED_TRACE_NAME}」一行，未做回填',
        },
    }


def _build_request_row(record: ApiRequestLog) -> Dict[str, Any]:
    """`ApiRequestLog` → 请求日志明细行"""
    return {
        'id': record.pk,
        'trace_id': record.trace_id or '',
        'method': record.method,
        'path': record.path,
        'status_code': record.status_code,
        'duration_ms': record.duration_ms,
        'is_streaming': record.is_streaming,
        'error': record.error,
        'project_id': record.project_id,
        'username': record.user.get_username() if record.user_id else '',
        'created_at': record.created_at.isoformat() if record.created_at else None,
    }


def list_api_request_logs(*, user, start: Any = None, end: Any = None, project_id: Any = None,
                          path: Any = None, status_code: Any = None,
                          page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
    """全量 API 请求日志明细（按用户隔离，时间倒序）

    只返回 `user=user` 的记录：未登录的 401 请求 `user` 为空，属于运维视角，
    不在用户自助页面展示（避免跨用户泄露）。

    Returns:
        `{'rows', 'pagination', 'notes'}`
    """
    page = max(1, _positive_int(page, 1))
    page_size = min(MAX_PAGE_SIZE, max(1, _positive_int(page_size, DEFAULT_PAGE_SIZE)))

    qs = ApiRequestLog.objects.filter(user=user).select_related('user')
    start_date = _parse_date(start)
    if start_date:
        qs = qs.filter(created_at__date__gte=start_date)
    end_date = _parse_date(end)
    if end_date:
        qs = qs.filter(created_at__date__lte=end_date)
    pid = _to_optional_int(project_id)
    if pid is not None:
        qs = qs.filter(project_id=pid)
    path_keyword = str(path or '').strip()
    if path_keyword:
        qs = qs.filter(path__icontains=path_keyword)
    code = _to_optional_int(status_code)
    if code is not None:
        qs = qs.filter(status_code=code)

    qs = qs.order_by('-created_at')
    total = qs.count()
    total_pages = int(math.ceil(total / page_size)) if total else 0
    if total_pages and page > total_pages:
        page = total_pages
    offset = (page - 1) * page_size

    return {
        'rows': [_build_request_row(record) for record in qs[offset:offset + page_size]],
        'pagination': {
            'page': page,
            'page_size': page_size,
            'total': total,
            'total_pages': total_pages,
        },
        'notes': {
            'duration': '流式响应（`is_streaming=true`）的耗时为**首字节耗时（TTFB）**，'
                        '不等于整个生成时长',
            'scope': '仅展示当前用户的请求；未登录的 401 请求无用户归属，不在本页展示',
            'exclude': '任务状态轮询（`/generation-tasks/`）与日志查询接口自身不记录，'
                       '避免自我放大',
        },
    }
