"""提示词清单服务层 + 优化流水线服务

定位：
- `PromptRegistryService`：提示词清单 + 优化结果展示
- `PromptOptimizationService`：提示词自动优化系统核心流程
  baseline → variant/evolution → scoring → feedback → early stopping
"""
import asyncio
import inspect
import json
import random

from django.db.models import Count, Max
from django.utils import timezone
from loguru import logger

from apps.prompt.models import (
    PromptOptimizationEvent,
    PromptOptimizationRound,
    PromptOptimizationRun,
    PromptOptimizationSample,
    PromptRevision,
    PromptStrategyWeight,
)
from apps.prompt.registry import PROMPT_REGISTRY, get_prompt_def
from apps.prompt.rendering import render_prompt
from apps.prompt.validation import extract_placeholders
from apps.prompt import samples as sample_module
from apps.prompt.prompts import (
    SCORING_SYSTEM_PROMPT,
    SCORING_USER_PROMPT,
    VARIANT_GENERATE_SYSTEM_PROMPT,
    VARIANT_GENERATE_USER_PROMPT,
    EVOLUTION_GENERATE_SYSTEM_PROMPT,
    EVOLUTION_GENERATE_USER_PROMPT,
)
from asgiref.sync import sync_to_async

from agent.llm_client import get_llm_client
from apps.prompt.schemas import (
    SINGLE_SCORE_SCHEMA,
    BATCH_SCORE_SCHEMA,
    JUDGE_SCHEMA,
    PROMPT_VARIANT_GENERATE_SCHEMA,
    PROMPT_EVOLUTION_GENERATE_SCHEMA,
)
from agent.parsers.json_parser import extract_json_str

#: 单个提示词字段长度上限（3.7）
MAX_PROMPT_LENGTH = 200_000


def build_messages(system_prompt, user_prompt, variables):
    """构建 LLM 消息列表"""
    # None 值视为空字符串，避免渲染出字面 "None"
    clean = {k: (v if v is not None else '') for k, v in (variables or {}).items()}
    return [
        ('system', render_prompt(system_prompt, clean, declared=clean.keys())),
        ('user', render_prompt(user_prompt, clean, declared=clean.keys())),
    ]


# ── 优化流水线常量 ───────────────────────────────────────────────────

#: 评分维度 key 列表（6 维度）
DIMENSION_KEYS = [
    'content_quality', 'instruction_follow', 'consistency',
    'structure', 'stability', 'ai_writing_pattern',
]

#: 评分维度中文标签
DIMENSION_LABELS = {
    'content_quality': '内容质量',
    'instruction_follow': '指令遵循',
    'consistency': '一致性',
    'structure': '结构完整性',
    'stability': '稳定性',
    'ai_writing_pattern': 'AI写作痕迹',
}

#: 各维度权重（加权平均计算 total_score）
DIMENSION_WEIGHTS = {
    'content_quality': 0.25,
    'instruction_follow': 0.25,
    'consistency': 0.20,
    'structure': 0.10,
    'stability': 0.10,
    'ai_writing_pattern': 0.10,
}

#: 默认变体策略
DEFAULT_VARIANT_STRATEGY = 'reformat'

#: 改进阈值（低于此阈值视为无提升）
IMPROVE_THRESHOLD = 0.1

#: 进化策略父代数量
EVOLUTION_PARENT_COUNT = 2

#: 每轮最大候选数
MAX_CANDIDATES_PER_ROUND = 3

#: 并发 LLM 调用上限
MAX_CONCURRENT_LLM_CALLS = 6

#: 变体策略中文标签
VARIANT_STRATEGY_LABELS = {
    'reformat': '结构重构',
    'enrich': '细节增强',
    'restyle': '风格调整',
    'compress': '精简优化',
    'borrow': '混合借鉴',
    'crossover': '交叉',
    'mutation': '变异',
    'feedback': '反馈优化',
}

#: 变体策略别名映射（中文/英文大小写/非标 → 枚举值）
VARIANT_STRATEGY_ALIASES = {
    '结构重构': 'reformat',
    '结构重构型': 'reformat',
    '细节增强': 'enrich',
    '细节增强型': 'enrich',
    '风格调整': 'restyle',
    '风格调整型': 'restyle',
    '精简优化': 'compress',
    '精简优化型': 'compress',
    '混合借鉴': 'borrow',
    '混合借鉴型': 'borrow',
    '交叉': 'crossover',
    '变异': 'mutation',
    '反馈优化': 'feedback',
    'crossover': 'crossover',
    'mutation': 'mutation',
    'feedback': 'feedback',
    'reformat': 'reformat',
    'enrich': 'enrich',
    'restyle': 'restyle',
    'compress': 'compress',
    'borrow': 'borrow',
}

# 布尔字段真值集
_TRUTHY_BOOLS = frozenset({True, 1, '1', 'true', 'yes', 'on'})


class PromptRegistryService:
    """提示词清单服务"""

    # ==================== 列表 / 详情 ====================

    @staticmethod
    def list_prompts(filters=None):
        """列表：遍历注册表实时生成 + 一次聚合查询补版本信息

        不返回正文（正文在详情接口）。
        """
        filters = filters or {}

        # 一次聚合查询：每个 key 的存档版本数 + 最新版本号
        agg = {
            row['key']: (row['version_count'], row['latest_version'])
            for row in PromptRevision.objects.filter(is_deleted=False)
            .values('key')
            .annotate(
                version_count=Count('id'),
                latest_version=Max('version'),
            )
        }

        app = (filters.get('app') or '').strip()
        group = (filters.get('group') or '').strip()
        keyword = (filters.get('keyword') or '').strip().lower()
        editable = filters.get('editable')
        if isinstance(editable, str):
            editable = editable.strip().lower()
            editable = None if editable == '' else editable in ('1', 'true', 'yes')

        prompts = []
        for definition in PROMPT_REGISTRY.values():
            if app and definition.app != app:
                continue
            if group and definition.group != group:
                continue
            if editable is not None and definition.editable != editable:
                continue
            if keyword and keyword not in definition.name.lower() and keyword not in definition.key.lower():
                continue

            version_count, latest_version = agg.get(definition.key, (0, None))
            prompts.append({
                'key': definition.key,
                'name': definition.name,
                'group': definition.group,
                'app': definition.app,
                'llm_scene': definition.llm_scene,
                'editable': definition.editable,
                'description': definition.description,
                'variables': [
                    PromptRegistryService._serialize_variable(v) for v in definition.variables
                ],
                'version_count': version_count,
                'latest_version': latest_version,
            })
        return prompts

    @staticmethod
    def get_prompt_detail(key):
        """详情：代码版本正文 + 优化结果版本历史

        Raises:
            KeyError: key 不在注册表中（fail fast）
        """
        from apps.prompt.scenes import SCENE_SPECS

        definition = get_prompt_def(key)
        revisions = list(
            PromptRevision.objects.filter(key=key, is_deleted=False).order_by('-version')
        )

        # 判断是否可优化：检查是否有场景引用该提示词
        optimizable = any(
            spec.prompt_key == key for spec in SCENE_SPECS.values()
        )

        return {
            'key': definition.key,
            'name': definition.name,
            'group': definition.group,
            'app': definition.app,
            'llm_scene': definition.llm_scene,
            'editable': definition.editable,
            'description': definition.description,
            'variables': [
                PromptRegistryService._serialize_variable(v) for v in definition.variables
            ],
            'code_system_prompt': definition.system_prompt,
            'code_system_prompt_suffix': getattr(definition, 'system_prompt_suffix', ''),
            'code_user_prompt_template': definition.user_prompt_template,
            'version_count': len(revisions),
            'revisions': [
                PromptRegistryService._serialize_revision_summary(r) for r in revisions
            ],
            'optimizable': optimizable,
        }

    # ==================== 版本读取 / 软删除 ====================

    @staticmethod
    def delete_revision(revision_id):
        """软删除存档版本（D-23）

        Raises:
            PromptRevision.DoesNotExist: 版本不存在或已软删除
        """
        revision = PromptRevision.objects.filter(pk=revision_id, is_deleted=False).first()
        if revision is None:
            raise PromptRevision.DoesNotExist(f'版本不存在：{revision_id}')

        revision.is_deleted = True
        revision.save(update_fields=['is_deleted'])
        logger.info(f'delete_revision: key={revision.key} revision_id={revision.pk} 已软删除')
        return revision

    @staticmethod
    def resolve_revision(revision_id):
        """读取单版本详情

        Raises:
            PromptRevision.DoesNotExist: 版本不存在或已软删除
        """
        revision = PromptRevision.objects.filter(pk=revision_id, is_deleted=False).first()
        if revision is None:
            raise PromptRevision.DoesNotExist(f'版本不存在：{revision_id}')
        return PromptRegistryService._serialize_revision(revision)

    # ==================== 试渲染 ====================

    @staticmethod
    def render_preview(key, system_prompt=None, user_prompt_template=None, variables=None):
        """试渲染：与 `render_prompt` 同一套替换语义（含 `{{` 还原，D-27）

        `system_prompt` / `user_prompt_template` 为 None 时回退代码常量。
        `system_prompt_suffix` 是注册表里的**固定后缀**（不参与优化），一并渲染返回，
        否则带后缀的提示词（如 `worldview.doc_build`）预览会缺一段上下文。
        """
        definition = get_prompt_def(key)
        system_prompt = definition.system_prompt if system_prompt is None else system_prompt
        user_prompt_template = (
            definition.user_prompt_template if user_prompt_template is None else user_prompt_template
        )
        suffix_template = getattr(definition, 'system_prompt_suffix', '') or ''

        values = dict(variables or {})
        rendered_system = render_prompt(system_prompt, values, definition.variables)
        rendered_user = render_prompt(user_prompt_template, values, definition.variables)
        rendered_suffix = render_prompt(suffix_template, values, definition.variables)

        placeholders = (
            extract_placeholders(system_prompt)
            | extract_placeholders(user_prompt_template)
            | extract_placeholders(suffix_template)
        )
        unmatched = sorted(placeholders - set(values))

        return {
            'key': key,
            'system_prompt': rendered_system,
            'system_prompt_suffix': rendered_suffix,
            'user_prompt_template': rendered_user,
            'unmatched_variables': unmatched,
        }

    # ==================== 内部工具 ====================

    @staticmethod
    def _serialize_variable(variable):
        return {
            'name': variable.name,
            'label': variable.label,
            'description': variable.description,
            'sample': variable.sample,
        }

    @staticmethod
    def _serialize_revision(revision):
        """完整版本（含正文）；None 原样返回"""
        if revision is None:
            return None
        return {
            'id': revision.pk,
            'key': revision.key,
            'version': revision.version,
            'system_prompt': revision.system_prompt,
            'user_prompt_template': revision.user_prompt_template,
            'source': revision.source,
            'source_display': revision.get_source_display(),
            'note': revision.note,
            'score': revision.score,
            'source_run_id': revision.source_run_id,
            'source_round': revision.source_round,
            'is_deleted': revision.is_deleted,
            'created_by': revision.created_by.username if revision.created_by else None,
            'created_at': _iso_datetime(revision.created_at),
        }

    @staticmethod
    def _serialize_revision_summary(revision):
        """版本历史摘要（不含正文）"""
        return {
            'id': revision.pk,
            'key': revision.key,
            'version': revision.version,
            'source': revision.source,
            'source_display': revision.get_source_display(),
            'note': revision.note,
            'score': revision.score,
            'source_run_id': revision.source_run_id,
            'source_round': revision.source_round,
            'created_by': revision.created_by.username if revision.created_by else None,
            'created_at': _iso_datetime(revision.created_at),
        }


# ── 模块级工具函数 ──────────────────────────────────────────────────


def _iso_datetime(value):
    """datetime → ISO 字符串（带时区），None 安全"""
    if not value:
        return None
    try:
        return timezone.localtime(value).isoformat()
    except Exception:  # pragma: no cover - 时区转换兜底
        return value.isoformat()


def _serialize_event(event):
    """步骤事件 → 前端可直接展示的字典"""
    return {
        'id': event.pk,
        'round_number': event.round_number,
        'step': event.step,
        'step_label': event.get_step_display(),
        'status': event.status,
        'status_label': event.get_status_display(),
        'message': event.message,
        'detail': event.detail or {},
        'at': _iso_datetime(event.created_at),
    }


#: 状态接口一次返回的最近步骤事件条数
RECENT_EVENT_LIMIT = 20


# ── 优化流水线模块级工具 ─────────────────────────────────────────────


def normalize_variant_strategy(value):
    """将变体策略标签归一化为枚举值

    支持中文（结构重构型）、英文大小写（CROSSOVER）、别名等，
    未知/空值兜底为 DEFAULT_VARIANT_STRATEGY。
    """
    if not value or not isinstance(value, str):
        return DEFAULT_VARIANT_STRATEGY
    v = value.strip()
    if not v:
        return DEFAULT_VARIANT_STRATEGY
    if v in VARIANT_STRATEGY_ALIASES:
        return VARIANT_STRATEGY_ALIASES[v]
    lower = v.lower()
    if lower in VARIANT_STRATEGY_ALIASES:
        return VARIANT_STRATEGY_ALIASES[lower]
    return DEFAULT_VARIANT_STRATEGY


async def _run_single(coro, semaphore):
    """在信号量限制内执行单个协程"""
    async with semaphore:
        return await coro


def run_async_batch(coroutines, limit=MAX_CONCURRENT_LLM_CALLS):
    """并发执行异步协程列表，保持输入顺序，单个失败不中断整批。

    Returns:
        list: 与输入同序的结果列表，失败项为异常对象。
    """
    if not coroutines:
        return []
    sem = asyncio.Semaphore(limit)

    async def _gather():
        tasks = [_run_single(c, sem) for c in coroutines]
        return await asyncio.gather(*tasks, return_exceptions=True)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # 无活跃事件循环，直接 asyncio.run
        return list(asyncio.run(_gather()))

    # 已有事件循环（Django / ASGI），在新线程中运行
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        result = pool.submit(asyncio.run, _gather()).result()
    return list(result)


# ── 并发管道核心函数 ────────────────────────────────────────────────

# 说明：LLM 客户端构建（`get_llm_client` → `resolve_config`）会读 ORM，
# 而 `SynchronousOnlyOperation` 的判定是「当前线程是否有运行中的事件循环」，
# 因此**必须在进入协程前（同步上下文）构建**，协程里只能调 `ainvoke`。


def _build_generate_client(user):
    """构建内容生成客户端（同步上下文调用）"""
    return get_llm_client(user=user, scene='prompt_optimize_generate')


def _build_judge_client(judge_config, user):
    """构建单个评委客户端（同步上下文调用）

    `llm_config` 为空时必须回落到用户默认 LLM（plan 16.2：「列表为空 = 使用默认 LLM」），
    否则 `resolve_config` 找不到任何 api_key 会抛 `ConfigurationError`，
    导致每轮评分恒为 0。
    """
    judge_config = judge_config or {}
    overrides = {}
    temperature = judge_config.get('temperature')
    if temperature is not None:
        overrides['temperature'] = temperature
    return get_llm_client(
        user=user, scene='prompt_optimize_score',
        llm_config=judge_config.get('llm_config'), **overrides,
        json_schema=SINGLE_SCORE_SCHEMA,
    )


def _render_sample_prompt(template, sample):
    """按样本变量渲染模板（样本自带的变量全部参与替换）"""
    variables = sample.get('variables', {}) or {}
    return render_prompt(template, variables, tuple(variables.keys()))


def _render_system_suffix(sample):
    """渲染固定的 system 后缀（注册表 `system_prompt_suffix`，如世界观的上下文模板）

    后缀由 `build_candidates_from_test_set` 注入在 `sample['variables']` 的
    `_system_prompt_suffix` 键上；它本身也带占位符（如 `{novel_name}` / `{current_doc}`），
    必须与样本变量一起替换，否则评测时 system 里会留下字面占位符。
    """
    suffix = (sample.get('variables') or {}).get('_system_prompt_suffix', '')
    if not suffix:
        return ''
    return _render_sample_prompt(suffix, sample)


async def _generate_one_sample(client, spec, system_prompt, user_prompt, sample):
    """异步：单样本生成（管道第一步）"""
    suffix = _render_system_suffix(sample)
    full_system = system_prompt + ('\n\n' + suffix if suffix else '')
    rendered_user = _render_sample_prompt(user_prompt, sample)
    messages = []
    if full_system:
        messages.append(('system', full_system))
    messages.append(('user', rendered_user))

    try:
        try:
            resp = await client.ainvoke(messages, response_format='text')
        except AttributeError:
            resp = await client.ainvoke(messages)
        return {
            'content': resp.raw_content or resp.data or '',
            'data': resp.data,
            'usage': resp.usage,
        }
    except Exception as e:
        logger.error(f'_generate_one_sample 失败: {e}')
        return {'content': '', 'data': None, 'usage': None}


async def _score_one_judge(system_prompt, user_prompt, generated, sample, judge_client):
    """异步：单评委对单个输出评分"""
    label = sample.get('label', '')
    suffix = _render_system_suffix(sample)
    full_system = system_prompt + ('\n\n' + suffix if suffix else '')
    rendered_user = _render_sample_prompt(user_prompt, sample)

    values = {
        'prompt_used': f"System: {full_system}\nUser: {rendered_user}",
        'input_context': label,
        'generated_content': generated,
    }
    user_msg = render_prompt(SCORING_USER_PROMPT, values, tuple(values.keys()))
    messages = [('system', SCORING_SYSTEM_PROMPT), ('user', user_msg)]

    try:
        try:
            resp = await judge_client.ainvoke(messages, response_format='json')
        except AttributeError:
            resp = await judge_client.ainvoke(messages)

        output = PromptOptimizationService._normalize_scorer_output(resp.data)
        return {
            'output': output,
            'usage': resp.usage,
        }
    except Exception as e:
        # 评分失败会直接导致该轮得分为 0，必须留下日志，避免静默降级
        logger.error(f'_score_one_judge 失败（样本：{label}）: {e}')
        return {
            'output': {'error': str(e), 'total_score': 0},
            'usage': None,
        }


def _check_json_output(spec, content):
    """JSON 场景的输出格式守卫：返回 (是否通过, 失败原因)

    评测不做线上那套「截断 regen / 语法 repair」容错——输出协议一旦被提示词改坏，
    必须在评测阶段直接暴露。因此这里只认「能提取出 JSON 且必需字段齐全」。
    """
    if spec.response_format != 'json':
        return True, ''

    json_str = extract_json_str(content or '', spec.required_json_fields)
    if json_str is None:
        return False, '输出中未找到 JSON'

    try:
        data = json.loads(json_str)
    except (json.JSONDecodeError, ValueError) as e:
        return False, f'JSON 解析失败: {e}'

    if not spec.required_json_fields:
        return True, ''
    if not isinstance(data, dict):
        return False, 'JSON 顶层不是对象'

    missing = [name for name in spec.required_json_fields if name not in data]
    if missing:
        return False, '缺少必需字段：' + '、'.join(missing)
    return True, ''


async def _sample_pipeline(gen_client, judge_clients, spec, system_prompt, user_prompt, sample):
    """单条管道：生成 + 格式守卫 + 多评委评分，完全自包含"""
    # 1. 生成
    gen_result = await _generate_one_sample(gen_client, spec, system_prompt, user_prompt, sample)
    generated = gen_result.get('content', '')

    # 1b. 格式守卫：输出不符合响应格式直接判 0 分，不再送评委（省 token）
    passed, reason = _check_json_output(spec, generated)
    if not passed:
        # 判 0 分必须留日志，避免优化页只看到「分低」却查不到原因
        logger.warning(f'[优化评测] 输出未通过格式守卫（{spec.key}）：{reason}')
        return {
            'content': generated,
            'dimensions': {},
            'score_total': 0,
            'usage': gen_result.get('usage'),
        }

    # 2. 多评委并发评分
    judge_tasks = [
        _score_one_judge(system_prompt, user_prompt, generated, sample, judge_client)
        for judge_client in judge_clients
    ]
    judge_results = await asyncio.gather(*judge_tasks)

    # 3. 聚合评委分数
    all_outputs = [r['output'] for r in judge_results if isinstance(r, dict) and r.get('output')]
    dims, total_score, _ = PromptOptimizationService._aggregate_scorer_outputs(all_outputs)

    # 4. 累加 usage
    total_usage = {'input_tokens': 0, 'output_tokens': 0}
    if gen_result.get('usage'):
        u = gen_result['usage']
        total_usage['input_tokens'] += u.get('input_tokens', 0) or 0
        total_usage['output_tokens'] += u.get('output_tokens', 0) or 0
    for r in judge_results:
        if isinstance(r, dict) and r.get('usage'):
            u = r['usage']
            total_usage['input_tokens'] += u.get('input_tokens', 0) or 0
            total_usage['output_tokens'] += u.get('output_tokens', 0) or 0

    return {
        'content': generated,
        'dimensions': dims,
        'score_total': total_score,
        'usage': total_usage,
    }


# ── 提示词优化流水线服务 ─────────────────────────────────────────────


class PromptOptimizationService:
    """提示词自动优化系统核心服务

    优化循环：baseline → [variant / evolution] → evaluate → select best → early stop
    """

    # ── 配置 ────────────────────────────────────────────────────────

    @staticmethod
    def merge_config(data):
        """合并前端传入参数与默认配置，做类型修正和范围 clamp。"""
        data = data or {}

        def _int(key, default, lo=None, hi=None):
            raw = data.get(key, default)
            if isinstance(raw, str):
                try:
                    raw = int(raw)
                except (ValueError, TypeError):
                    raw = default
            if not isinstance(raw, (int, float)):
                raw = default
            if lo is not None:
                raw = max(lo, raw)
            if hi is not None:
                raw = min(hi, raw)
            return int(raw)

        sample_count = _int('sample_count', 5, 1, 20)
        max_rounds = _int('max_rounds', 10, 1, 50)
        early_stop = _int('early_stop_rounds', 3, 1, 50)

        scoring_configs = data.get('scoring_llm_configs')
        if not isinstance(scoring_configs, list):
            scoring_configs = []

        def _optional_int(key):
            raw = data.get(key)
            if raw is None or raw == '' or raw == 0:
                return None
            try:
                return int(raw)
            except (ValueError, TypeError):
                return None

        direction = data.get('optimization_direction', '')
        if not isinstance(direction, str):
            direction = str(direction)

        config = {
            'sample_count': sample_count,
            'max_rounds': max_rounds,
            'early_stop_rounds': early_stop,
            'scoring_llm_configs': scoring_configs,
            'variant_llm_config_id': _optional_int('variant_llm_config_id'),
            'judge_llm_config_id': _optional_int('judge_llm_config_id'),
            'optimization_direction': direction,
        }
        # logger.debug(f'merge_config: {config}')
        return config

    # ── 创建运行 ────────────────────────────────────────────────────

    @staticmethod
    def create_run(user, scene_key, project, data):
        """创建优化运行记录

        Args:
            data: 请求数据，可包含 baseline_revision_id（优化基线来源）

        Raises:
            ValueError: 场景不支持优化
        """
        from apps.prompt.scenes import get_scene_spec
        spec = get_scene_spec(scene_key)
        if spec is None:
            raise ValueError(f'场景 {scene_key} 不支持优化')

        # D-16：校验测试集充足（≥3 个活跃样例）
        prompt_key = spec.prompt_key
        if prompt_key:
            from apps.prompt.models import PromptTestSample
            active_count = PromptTestSample.objects.filter(
                key=prompt_key, is_active=True,
            ).count()
            if active_count < 3:
                raise ValueError(
                    f'测试集不足：{prompt_key} 只有 {active_count} 个活跃样例，'
                    f'最少需要 3 个。请在「测试集管理」中补充样例。'
                )

        config = PromptOptimizationService.merge_config(data)
        definition = get_prompt_def(spec.prompt_key)

        # 基线选择：代码版本 or 存档版本
        baseline_revision_id = data.get('baseline_revision_id')
        if baseline_revision_id:
            try:
                baseline = PromptRevision.objects.get(
                    pk=baseline_revision_id, is_deleted=False,
                )
                original_system = baseline.system_prompt
                original_user = baseline.user_prompt_template
            except PromptRevision.DoesNotExist:
                raise ValueError(f'基线版本 {baseline_revision_id} 不存在')
        else:
            original_system = definition.system_prompt
            original_user = definition.user_prompt_template

        run = PromptOptimizationRun.objects.create(
            scene=scene_key,
            project=project,
            user=user,
            original_prompt_system=original_system,
            original_prompt_user=original_user,
            config=config,
            status=PromptOptimizationRun.STATUS_RUNNING,
            baseline_revision_id=baseline_revision_id,
        )
        logger.info(f'create_run: run_id={run.pk} scene={scene_key} baseline={baseline_revision_id or "code"}')
        return run

    # ── 主流程 ──────────────────────────────────────────────────────

    @staticmethod
    def run(run_id):
        """主入口：执行完整的优化循环（由 Celery task 调用）

        新流程：
        1. 基准轮：5样本并发生成 + 批量反思评分（6次LLM）
        2. 优化循环：生成3候选 → 评委选1个 → 5管道并发评估（7次LLM/轮）
        3. 验证（可选）：用真实项目数据 A/B 对比

        Returns:
            PromptOptimizationRun or None
        """
        try:
            run = PromptOptimizationRun.objects.get(pk=run_id)
        except PromptOptimizationRun.DoesNotExist:
            logger.warning(f'run: run_id={run_id} 不存在')
            return None

        if run.status != PromptOptimizationRun.STATUS_RUNNING:
            # 已是终态（用户停止 / 被回收任务判死），保留原有原因，不覆盖成「用户停止」
            if not run.stop_reason:
                PromptOptimizationRun.objects.filter(pk=run_id).update(stop_reason='用户停止')
            run.refresh_from_db()
            return run

        from apps.prompt.scenes import get_scene_spec
        spec = get_scene_spec(run.scene)
        if spec is None:
            PromptOptimizationService._fail_run(run_id, '场景不支持优化')
            run.refresh_from_db()
            return run

        config = PromptOptimizationService.merge_config(run.config)

        prompt_key = spec.prompt_key
        if not prompt_key:
            PromptOptimizationService._fail_run(run_id, f'场景 {run.scene} 未映射提示词 key')
            run.refresh_from_db()
            return run

        PromptOptimizationService._record_event(
            run_id, PromptOptimizationEvent.STEP_PREPARE,
            PromptOptimizationEvent.STATUS_STARTED, 0, '构建测试样本',
        )
        try:
            all_candidates = sample_module.build_candidates_from_test_set(
                prompt_key, project=run.project,
            )
        except ValueError as e:
            logger.warning(f'run: 测试集不足: {e}')
            PromptOptimizationService._fail_run(run_id, str(e))
            run.refresh_from_db()
            return run
        except Exception as e:
            logger.error(f'run: 构建样本失败: {e}')
            PromptOptimizationService._fail_run(run_id, f'样本构建失败: {e}')
            run.refresh_from_db()
            return run

        # 取 sample_count 个样本用于优化（不再拆分训练/验证集）
        sample_count = config.get('sample_count', 5)
        samples = all_candidates[:sample_count]

        if not samples:
            PromptOptimizationService._fail_run(run_id, '缺少可用样本')
            run.refresh_from_db()
            return run

        PromptOptimizationService._record_event(
            run_id, PromptOptimizationEvent.STEP_PREPARE,
            PromptOptimizationEvent.STATUS_DONE, 0,
            f'准备 {len(samples)} 条测试样本', {'sample_count': len(samples)},
        )

        # ═══ 基准轮（6次LLM：5并发生成+1批量反思）══════════════════
        best_score = 0.0
        best_round_obj = None
        no_improve_count = 0
        score_history = []
        feedback_text = ''

        # 使用 run.original_prompt_*（支持用户选择的存档版本作为基线）
        baseline_system = run.original_prompt_system
        baseline_user = run.original_prompt_user

        PromptOptimizationService._record_event(
            run_id, PromptOptimizationEvent.STEP_BASELINE,
            PromptOptimizationEvent.STATUS_STARTED, 1,
            f'基准轮评估 {len(samples)} 个样本',
        )
        baseline = PromptOptimizationService.evaluate_baseline(
            run, spec, baseline_system, baseline_user, samples, config,
        )
        best_score = baseline['score_total']
        best_round_obj = baseline['round_obj']
        feedback_text = baseline['feedback']
        score_history.append(best_score)

        PromptOptimizationRun.objects.filter(pk=run_id).update(
            current_round=1,
            best_score=best_score,
            best_round=1,
        )
        PromptOptimizationService._record_event(
            run_id, PromptOptimizationEvent.STEP_BASELINE,
            PromptOptimizationEvent.STATUS_DONE, 1,
            f'基准分 {best_score}', {'score_total': best_score},
        )
        run.refresh_from_db()

        # 选优评委 LLM 配置：优先使用专用的选优评委，未配置则回退到第一个评分评委
        judge_llm_config = PromptOptimizationService._resolve_config_by_id(
            run.user, config.get('judge_llm_config_id'),
        )
        if judge_llm_config is None:
            judge_entries = PromptOptimizationService._resolve_scoring_configs(run, config, 1)
            judge_llm_config = judge_entries[0].get('llm_config') if judge_entries else None

        # ═══ 优化循环（每轮7次LLM：1生成+1评委选优+5管道并发）════
        local_round = run.current_round  # =1（基准轮）

        for r in range(2, config['max_rounds'] + 1):
            # 检查停止信号
            run.refresh_from_db()
            if run.status != PromptOptimizationRun.STATUS_RUNNING:
                PromptOptimizationRun.objects.filter(pk=run_id).update(
                    stop_reason=run.stop_reason or '用户停止',
                    completed_at=timezone.now(),
                )
                PromptOptimizationService._record_event(
                    run_id, PromptOptimizationEvent.STEP_FINISH,
                    PromptOptimizationEvent.STATUS_DONE, local_round,
                    run.stop_reason or '用户停止',
                )
                run.refresh_from_db()
                return run

            # ── 步骤1: 生成3个候选（1次LLM）─────────────────────
            PromptOptimizationService._record_event(
                run_id, PromptOptimizationEvent.STEP_GENERATE,
                PromptOptimizationEvent.STATUS_STARTED, r, '生成候选提示词',
            )
            candidates = PromptOptimizationService.generate_candidates_only(
                run, spec,
                current_system=best_round_obj.prompt_system,
                current_user=best_round_obj.prompt_user,
                feedback=feedback_text,
                score_history=score_history,
                config=config,
            )

            if not candidates:
                PromptOptimizationService._record_event(
                    run_id, PromptOptimizationEvent.STEP_GENERATE,
                    PromptOptimizationEvent.STATUS_FAILED, r, '未生成有效候选，跳过本轮',
                )
                continue

            PromptOptimizationService._record_event(
                run_id, PromptOptimizationEvent.STEP_GENERATE,
                PromptOptimizationEvent.STATUS_DONE, r,
                f'生成 {len(candidates)} 个候选', {'candidate_count': len(candidates)},
            )

            # ── 步骤2: 独立评委选优（1次LLM）────────────────────
            chosen = PromptOptimizationService.judge_selects_best(run, spec, candidates, judge_llm_config)
            chosen_strategy = normalize_variant_strategy(chosen.get('strategy', ''))
            PromptOptimizationService._record_event(
                run_id, PromptOptimizationEvent.STEP_JUDGE,
                PromptOptimizationEvent.STATUS_DONE, r,
                f'评委选中「{VARIANT_STRATEGY_LABELS.get(chosen_strategy, chosen_strategy)}」',
                {'strategy': chosen_strategy},
            )

            # ── 步骤3: 并发评估选中的1个候选（5次LLM，管道并发）─
            local_round += 1
            PromptOptimizationService._record_event(
                run_id, PromptOptimizationEvent.STEP_EVALUATE,
                PromptOptimizationEvent.STATUS_STARTED, r,
                f'并发评估 {len(samples)} 个样本',
            )
            result = PromptOptimizationService.evaluate_concurrent(
                run, spec,
                chosen['system_prompt'], chosen['user_prompt_template'],
                samples, config,
                strategy=chosen.get('strategy', DEFAULT_VARIANT_STRATEGY),
                analysis=chosen.get('judge_reason', ''),
            )
            PromptOptimizationService._record_event(
                run_id, PromptOptimizationEvent.STEP_EVALUATE,
                PromptOptimizationEvent.STATUS_DONE, r,
                f'第{r}轮 {result["score_total"]} 分',
                {'score_total': result['score_total'], 'previous_best': best_score},
            )

            # ── 步骤4: 对比分数 + 早停 ──────────────────────────
            score_history.append(result['score_total'])

            if result['score_total'] > best_score + IMPROVE_THRESHOLD:
                best_score = result['score_total']
                best_round_obj = result['round_obj']
                no_improve_count = 0
            else:
                no_improve_count += 1

            PromptOptimizationRun.objects.filter(pk=run_id).update(
                current_round=local_round,
                best_score=best_score,
                best_round=best_round_obj.round_number if best_round_obj else 1,
            )

            # ── 步骤5: 反馈传入下一轮 ────────────────────────────
            feedback_text = result['feedback'] or ''

            # 更新策略权重（每轮末更新一次）
            scene_key = spec.key if hasattr(spec, 'key') else run.scene
            if chosen_strategy:
                reward = 1.0 if result['score_total'] > best_score - IMPROVE_THRESHOLD else 0.0
                PromptOptimizationService.apply_strategy_reward(
                    scene_key, chosen_strategy, reward,
                )

            # 早停检查
            if no_improve_count >= config['early_stop_rounds'] and local_round >= 4:
                reason = f'连续{no_improve_count}轮无提升'
                PromptOptimizationRun.objects.filter(pk=run_id).update(
                    status=PromptOptimizationRun.STATUS_COMPLETED,
                    stop_reason=reason,
                    completed_at=timezone.now(),
                )
                PromptOptimizationService._record_event(
                    run_id, PromptOptimizationEvent.STEP_FINISH,
                    PromptOptimizationEvent.STATUS_DONE, local_round, reason,
                )
                run.refresh_from_db()
                return run

        # 达到最大轮次
        PromptOptimizationRun.objects.filter(pk=run_id).update(
            status=PromptOptimizationRun.STATUS_COMPLETED,
            stop_reason='达到最大轮次',
            completed_at=timezone.now(),
        )
        PromptOptimizationService._record_event(
            run_id, PromptOptimizationEvent.STEP_FINISH,
            PromptOptimizationEvent.STATUS_DONE, local_round, '达到最大轮次',
        )
        run.refresh_from_db()
        return run

    # ── 步骤事件（进度可观测 + 存活心跳）────────────────────────────

    @staticmethod
    def _record_event(run_id, step, status, round_number=0, message='', detail=None):
        """追加一条轮内步骤事件

        仅用于可观测性：写失败只记日志，绝不影响优化主流程。
        事件同时充当存活心跳，供 `reap_stale_runs_task` 判定任务是否僵死。
        """
        try:
            return PromptOptimizationEvent.objects.create(
                run_id=run_id,
                round_number=round_number or 0,
                step=step,
                status=status,
                message=(message or '')[:200],
                detail=detail or {},
            )
        except Exception as e:
            logger.warning(f'[apps.prompt] 步骤事件写入失败 run_id={run_id} step={step}: {e}')
            return None

    @staticmethod
    def _fail_run(run_id, reason):
        """把运行标记为失败并记录步骤事件（各失败分支统一出口）"""
        PromptOptimizationRun.objects.filter(pk=run_id).update(
            status=PromptOptimizationRun.STATUS_FAILED,
            stop_reason=reason,
            completed_at=timezone.now(),
        )
        PromptOptimizationService._record_event(
            run_id, PromptOptimizationEvent.STEP_FINISH,
            PromptOptimizationEvent.STATUS_FAILED, 0, reason,
        )

    # ── 场景查询 ────────────────────────────────────────────────────

    @staticmethod
    def get_scene_list(user):
        """返回可优化场景列表，含统计信息"""
        from apps.prompt.scenes import SCENE_SPECS

        run_agg = {}
        for row in PromptOptimizationRun.objects.filter(user=user).values('scene').annotate(
            cnt=Count('id'), latest=Max('created_at'),
        ):
            run_agg[row['scene']] = (row['cnt'], row['latest'])

        scenes = []
        for scene_key, spec in SCENE_SPECS.items():
            prompt_key = spec.prompt_key
            optimizable = bool(prompt_key) and prompt_key in PROMPT_REGISTRY
            cnt, latest = run_agg.get(scene_key, (0, None))
            scenes.append({
                'key': prompt_key or scene_key,
                'scene_key': scene_key,
                'name': spec.name,
                'description': spec.description,
                'optimizable': optimizable,
                'optimization_count': cnt,
                'last_optimization': _iso_datetime(latest) if latest else None,
            })
        return scenes

    @staticmethod
    def get_optimization_stats():
        """返回每个 prompt_key 的优化统计（供工作台聚合 API 使用）"""
        from apps.prompt.scenes import SCENE_SPECS

        # 构建 scene_key → prompt_key 映射
        key_map = {}
        for scene_key, spec in SCENE_SPECS.items():
            if spec.prompt_key:
                key_map[scene_key] = spec.prompt_key

        stats = {}
        for row in PromptOptimizationRun.objects.filter(
            status=PromptOptimizationRun.STATUS_COMPLETED,
        ).values('scene').annotate(
            cnt=Count('id'), latest=Max('created_at'), best=Max('best_score'),
        ):
            prompt_key = key_map.get(row['scene'])
            if prompt_key:
                stats[prompt_key] = {
                    'optimization_count': row['cnt'],
                    'best_score': row['best'],
                    'last_optimization': _iso_datetime(row['latest']),
                }
        return stats

    @staticmethod
    def get_scene_detail(scene_key, user):
        """返回场景详情，含当前代码提示词与历史存档"""
        from apps.prompt.scenes import SCENE_SPECS, get_scene_spec

        # 支持传入 scene_key 或 prompt_key
        spec = get_scene_spec(scene_key)
        if spec is None:
            # 尝试按 prompt_key 查找
            for _sk, _spec in SCENE_SPECS.items():
                if _spec.prompt_key == scene_key:
                    spec = _spec
                    break

        if spec is None or not spec.prompt_key:
            return {
                'key': scene_key,
                'optimizable': False,
                'original_system_prompt': '',
                'original_user_prompt_template': '',
                'history': [],
            }

        prompt_key = spec.prompt_key
        try:
            definition = get_prompt_def(prompt_key)
        except KeyError:
            return {
                'key': prompt_key,
                'optimizable': False,
                'original_system_prompt': '',
                'original_user_prompt_template': '',
                'history': [],
            }

        revisions = list(
            PromptRevision.objects.filter(key=prompt_key, is_deleted=False)
            .order_by('-version')
        )

        return {
            'key': prompt_key,
            'scene_key': scene_key,
            'name': spec.name,
            'description': spec.description,
            'optimizable': True,
            'original_system_prompt': definition.system_prompt,
            'original_user_prompt_template': definition.user_prompt_template,
            'history': [
                PromptOptimizationService._serialize_template(r) for r in revisions
            ],
        }

    # ── 运行状态 / 结果 ─────────────────────────────────────────────

    @staticmethod
    def get_run_status(run):
        """返回运行状态快照（含轮内步骤事件）

        `current_step` / `events` 让前端在轮内也能看到「正在生成候选 / 正在评分」，
        而不是只等到轮次结束时才更新一次。
        """
        rounds = list(run.rounds.order_by('round_number'))
        score_trend = [rd.score_total for rd in rounds]

        # 最近 N 条事件：倒序取回后翻正，保证前端按时间正序展示
        recent = list(run.events.order_by('-id')[:RECENT_EVENT_LIMIT])
        recent.reverse()
        events = [_serialize_event(e) for e in recent]
        current_step = events[-1] if events else None

        return {
            'run_id': run.pk,
            'scene': run.scene,
            'status': run.status,
            'current_round': run.current_round,
            'max_rounds': run.config.get('max_rounds', 10),
            'best_score': run.best_score,
            'best_round': run.best_round,
            'stop_reason': run.stop_reason,
            'score_trend': score_trend,
            'current_step': current_step,
            'events': events,
            'token_usage': {
                'total_input_tokens': run.input_tokens or 0,
                'total_output_tokens': run.output_tokens or 0,
                'total_tokens': (run.input_tokens or 0) + (run.output_tokens or 0),
                'estimated_cost': round(run.estimated_cost or 0, 4),
            },
            'duration_seconds': PromptOptimizationService._duration_seconds(run),
            'created_at': _iso_datetime(run.created_at),
            'completed_at': _iso_datetime(run.completed_at),
        }

    @staticmethod
    def get_run_result(run):
        """返回完整运行结果（含轮次详情与报告）"""
        rounds = list(run.rounds.order_by('round_number'))
        samples_by_round = {}
        for rd in rounds:
            samples_by_round[rd.pk] = list(rd.samples.order_by('sample_index'))

        rounds_data = []
        for rd in rounds:
            rd_samples = samples_by_round.get(rd.pk, [])
            rounds_data.append({
                'round_number': rd.round_number,
                'prompt_system': rd.prompt_system,
                'prompt_user': rd.prompt_user,
                'variant_strategy': rd.variant_strategy,
                'variant_analysis': rd.variant_analysis,
                'changes': rd.changes,
                'score_total': rd.score_total,
                'dimensions': {
                    'content_quality': rd.score_content_quality,
                    'instruction_follow': rd.score_instruction_follow,
                    'consistency': rd.score_consistency,
                    'structure': rd.score_structure,
                    'stability': rd.score_stability,
                },
                'feedback_summary': rd.feedback_summary,
                'samples': [
                    {
                        'sample_index': s.sample_index,
                        'label': s.input_context.get('__label__', ''),
                        'generated_content': s.generated_content,
                        'scores': s.scores,
                    }
                    for s in rd_samples
                ],
            })

        report = PromptOptimizationService._build_report(run, rounds)
        return {
            'run_id': run.pk,
            'best_round': run.best_round,
            'best_score': run.best_score,
            'token_usage': {
                'total_input_tokens': run.input_tokens or 0,
                'total_output_tokens': run.output_tokens or 0,
                'total_tokens': (run.input_tokens or 0) + (run.output_tokens or 0),
                'estimated_cost': round(run.estimated_cost or 0, 4),
            },
            'best_system_prompt': (
                run.rounds.filter(round_number=run.best_round).first().prompt_system
                if run.best_round else ''
            ),
            'best_user_prompt_template': (
                run.rounds.filter(round_number=run.best_round).first().prompt_user
                if run.best_round else ''
            ),
            'status': run.status,
            'stop_reason': run.stop_reason,
            'rounds': rounds_data,
            'report': report,
        }

    @staticmethod
    def _build_report(run, rounds):
        """构建优化报告"""
        baseline = next((rd for rd in rounds if rd.variant_strategy == 'baseline'), None)
        baseline_score = baseline.score_total if baseline else 0
        best_rd = next((rd for rd in rounds if rd.round_number == run.best_round), None)
        best_score = best_rd.score_total if best_rd else 0

        improvement = best_score - baseline_score
        improvement_ratio = (improvement / baseline_score * 100) if baseline_score > 0 else 0

        # 维度对比
        dimension_comparison = []
        baseline_dims = {
            'content_quality': baseline.score_content_quality if baseline else 0,
            'instruction_follow': baseline.score_instruction_follow if baseline else 0,
            'consistency': baseline.score_consistency if baseline else 0,
            'structure': baseline.score_structure if baseline else 0,
            'stability': baseline.score_stability if baseline else 0,
        }
        best_dims = {
            'content_quality': best_rd.score_content_quality if best_rd else 0,
            'instruction_follow': best_rd.score_instruction_follow if best_rd else 0,
            'consistency': best_rd.score_consistency if best_rd else 0,
            'structure': best_rd.score_structure if best_rd else 0,
            'stability': best_rd.score_stability if best_rd else 0,
        }
        for dim_key in DIMENSION_KEYS:
            d_base = baseline_dims.get(dim_key, 0)
            d_best = best_dims.get(dim_key, 0)
            dimension_comparison.append({
                'key': dim_key,
                'label': DIMENSION_LABELS.get(dim_key, dim_key),
                'baseline': d_base,
                'best': d_best,
                'delta': round(d_best - d_base, 2),
            })

        # 弱势维度（改进幅度低于平均改进的维度）
        improvements = [item['delta'] for item in dimension_comparison if item['best'] > 0]
        if improvements:
            avg_imp = sum(improvements) / len(improvements)
            weak_dimensions = [
                item['key'] for item in dimension_comparison
                if item['best'] > 0 and item['delta'] < avg_imp
            ]
        else:
            weak_dimensions = []

        # 共性问题
        issue_counts = {}
        strength_set = set()
        optimization_points = []
        for rd in rounds:
            for s in rd.samples.all():
                for scorer_scores in s.scores.values():
                    if isinstance(scorer_scores, dict):
                        for issue in scorer_scores.get('key_issues', []):
                            issue_counts[issue] = issue_counts.get(issue, 0) + 1
                        for strength in scorer_scores.get('strengths', []):
                            strength_set.add(strength)
            if rd.changes and rd.variant_strategy != 'baseline':
                optimization_points.append({
                    'round_number': rd.round_number,
                    'strategy': rd.variant_strategy,
                    'changes': rd.changes,
                })

        common_issues = [
            {'text': text, 'count': cnt}
            for text, cnt in sorted(issue_counts.items(), key=lambda x: -x[1])
        ]
        highlights = [{'text': s} for s in sorted(strength_set)]

        strategy_weights = PromptOptimizationService.strategy_weight_rows(run.scene)

        return {
            'baseline_round': baseline.round_number if baseline else None,
            'baseline_score': baseline_score,
            'best_round': run.best_round,
            'best_score': best_score,
            'improvement': round(improvement, 2),
            'improvement_ratio': round(improvement_ratio, 1),
            'total_rounds': len(rounds),
            'dimension_comparison': dimension_comparison,
            'weak_dimensions': weak_dimensions,
            'common_issues': common_issues,
            'highlights': highlights,
            'optimization_points': optimization_points,
            'strategy_weights': [
                {
                    'strategy': row.strategy,
                    'label': VARIANT_STRATEGY_LABELS.get(row.strategy, row.strategy),
                    'weight': round(row.weight, 4),
                    'trials': row.trials,
                    'wins': row.wins,
                }
                for row in strategy_weights
            ],
            'token_usage': {
                'input_tokens': run.input_tokens or 0,
                'output_tokens': run.output_tokens or 0,
                'total_tokens': (run.input_tokens or 0) + (run.output_tokens or 0),
            },
            'stop_reason': run.stop_reason or '',
            'duration_seconds': PromptOptimizationService._duration_seconds(run),
        }

    # ── 应用存档 ────────────────────────────────────────────────────

    @staticmethod
    def apply_round(user, run, round_number):
        """将指定轮次的结果存档为 PromptRevision（供人工复制采纳）

        Raises:
            ValueError: 轮次不存在或场景未登记注册表
        """
        round_obj = run.rounds.filter(round_number=round_number).first()
        if round_obj is None:
            raise ValueError(f'轮次 {round_number} 不存在')

        from apps.prompt.scenes import get_scene_spec
        spec = get_scene_spec(run.scene)
        if spec is None or not spec.prompt_key:
            raise ValueError(f'场景 {run.scene} 未登记注册表，无法应用')

        prompt_key = spec.prompt_key
        last_version = (
            PromptRevision.objects.filter(key=prompt_key, is_deleted=False)
            .order_by('-version')
            .values_list('version', flat=True)
            .first()
        ) or 0

        revision = PromptRevision.objects.create(
            key=prompt_key,
            version=last_version + 1,
            system_prompt=round_obj.prompt_system,
            user_prompt_template=round_obj.prompt_user,
            source=PromptRevision.SOURCE_OPTIMIZATION,
            score=round_obj.score_total,
            source_run_id=run.pk,
            source_round=round_number,
            created_by=user,
        )
        run.best_template_id = revision.pk
        run.save(update_fields=['best_template'])
        logger.info(f'apply_round: run_id={run.pk} round={round_number} → revision v{revision.version}')
        return revision

    # ── 内部工具 ────────────────────────────────────────────────────

    @staticmethod
    def _duration_seconds(run):
        """计算运行耗时（秒）"""
        if not run or not run.completed_at or not run.created_at:
            return 0
        delta = run.completed_at - run.created_at
        return int(delta.total_seconds())

    @staticmethod
    def _serialize_template(template):
        """PromptRevision → 可序列化的 dict"""
        if template is None:
            return None
        return {
            'id': template.pk,
            'key': template.key,
            'version': template.version,
            'system_prompt': template.system_prompt,
            'user_prompt_template': template.user_prompt_template,
            'source': template.source,
            'score': template.score,
            'created_at': _iso_datetime(template.created_at),
        }

    # ── 新流程核心方法 ──────────────────────────────────────────────

    @staticmethod
    def generate_candidates_only(run, spec, current_system, current_user,
                                 feedback, score_history, config):
        """生成3个候选提示词（合并变体/进化，1次LLM调用）

        根据当前状态自动选择策略：
        - 首轮或无父代 → 变体生成（VARIANT_GENERATE_*，作为种群初始化）
        - 有足够父代 → 进化生成（EVOLUTION_GENERATE_*，交叉/变异）
        """
        strategy_weights_text = PromptOptimizationService.render_strategy_weights(
            spec.key if hasattr(spec, 'key') else run.scene,
        )

        parents = PromptOptimizationService._select_parents(run, EVOLUTION_PARENT_COUNT)
        use_evolution = len(parents) >= EVOLUTION_PARENT_COUNT

        # 解析变体生成 LLM 配置
        variant_cfg_id = config.get('variant_llm_config_id')
        variant_llm_config = PromptOptimizationService._resolve_config_by_id(run.user, variant_cfg_id)

        try:
            if use_evolution:
                # ── 进化生成（交叉/变异）─────────────────────
                parent_a = parents[0]
                parent_b = parents[1] if len(parents) > 1 else parents[0]

                values = {
                    'parent_a_round': parent_a.round_number,
                    'parent_a_score': parent_a.score_total,
                    'parent_a_system_prompt': parent_a.prompt_system,
                    'parent_a_user_prompt': parent_a.prompt_user,
                    'parent_b_round': parent_b.round_number,
                    'parent_b_score': parent_b.score_total,
                    'parent_b_system_prompt': parent_b.prompt_system,
                    'parent_b_user_prompt': parent_b.prompt_user,
                    'scene_description': spec.description or spec.name,
                    'feedback_summary': feedback or '首次评估',
                    'score_history': PromptOptimizationService._format_score_history(run),
                    'optimization_direction': config.get('optimization_direction', ''),
                    'strategy_weights': strategy_weights_text,
                }
                user_prompt = render_prompt(EVOLUTION_GENERATE_USER_PROMPT, values, tuple(values.keys()))
                messages = [('system', EVOLUTION_GENERATE_SYSTEM_PROMPT), ('user', user_prompt)]
            else:
                # ── 变体生成（种群初始化/fallback）─────────────
                values = {
                    'original_system_prompt': current_system,
                    'original_user_prompt': current_user,
                    'scene_description': spec.description or spec.name,
                    'feedback_summary': feedback or '首次评估，暂无历史反馈',
                    'strategy_weights': strategy_weights_text,
                }
                user_prompt = render_prompt(VARIANT_GENERATE_USER_PROMPT, values, tuple(values.keys()))
                messages = [('system', VARIANT_GENERATE_SYSTEM_PROMPT), ('user', user_prompt)]

            # 按分支传对应 schema：进化（交叉/变异）与变体（种群初始化）输出契约不同
            variant_json_schema = (PROMPT_EVOLUTION_GENERATE_SCHEMA if use_evolution else PROMPT_VARIANT_GENERATE_SCHEMA)
            resp = PromptOptimizationService._generate(
                run, spec, messages, llm_config=variant_llm_config,
                json_schema=variant_json_schema,
            )
            if resp is None:
                return []
            if resp.get('usage'):
                PromptOptimizationService._accumulate_usage(run, resp['usage'])

            data = resp.get('data') if isinstance(resp, dict) else None
            if not isinstance(data, dict):
                return []

            candidates = PromptOptimizationService._parse_variant_candidates(data, parents)
            for c in candidates:
                c['strategy'] = normalize_variant_strategy(c.get('strategy', ''))
                if use_evolution:
                    raw_lineage = c.get('parent_rounds', [])
                    lineage_cross = PromptOptimizationService._format_lineage(raw_lineage, parents, sep=' × ')
                    c['analysis'] = (
                        f"进化：父代 {lineage_cross}\n"
                        f"整体分析：{data.get('analysis', '')}\n"
                        f"自我反思：{str(c.get('self_reflection', {}))}"
                    )
                    c['parent_rounds'] = raw_lineage
                else:
                    if not c.get('analysis'):
                        c['analysis'] = (
                            f"整体分析：{data.get('analysis', '')}\n"
                            f"自我反思：{str(c.get('self_reflection', {}))}"
                        )

            return candidates
        except Exception as e:
            logger.error(f'generate_candidates_only 失败: {e}')
            return []

    @staticmethod
    def _select_parents(run, count):
        """选择 top-N 父代轮次（按总分排序）"""
        rounds = list(run.rounds.all())
        if not rounds:
            return []

        rounds.sort(key=lambda rd: rd.score_total or 0, reverse=True)
        return rounds[:count]

    @staticmethod
    def _parse_variant_candidates(payload, parents):
        """解析 LLM 输出的变体列表为候选字典"""
        candidates = []
        parent_rounds = {rd.round_number for rd in (parents or [])}

        variants = payload.get('variants', [])
        for v in variants[:MAX_CANDIDATES_PER_ROUND]:
            if not isinstance(v, dict):
                continue

            strategy = normalize_variant_strategy(v.get('strategy', ''))
            system_prompt = v.get('system_prompt', '').strip()
            user_prompt_template = v.get('user_prompt_template', '').strip()
            if not system_prompt and not user_prompt_template:
                continue

            # 谱系
            parent_rounds_raw = v.get('parent_rounds', [])
            if isinstance(parent_rounds_raw, (int, float)):
                parent_rounds_raw = [parent_rounds_raw]
            elif not isinstance(parent_rounds_raw, list):
                parent_rounds_raw = []

            lineage = PromptOptimizationService._format_lineage(parent_rounds_raw, parents)
            analysis_parts = [f'父代：{lineage}']

            analysis_text = payload.get('analysis', '')
            if analysis_text:
                analysis_parts.append(f'整体分析：{analysis_text}')

            self_reflection = v.get('self_reflection', {})
            analysis_parts.append(f'自我反思：{str(self_reflection)}')

            candidates.append({
                'strategy': strategy,
                'system_prompt': system_prompt or v.get('system_prompt', ''),
                'user_prompt_template': user_prompt_template or v.get('user_prompt_template', ''),
                'analysis': '\n'.join(analysis_parts),
                'changes': v.get('changes', ''),
                'self_reflection': self_reflection,
                'parent_rounds': parent_rounds_raw,
            })

        return candidates

    @staticmethod
    def _format_score_history(run):
        """格式化历史评分趋势"""
        rounds = list(run.rounds.order_by('round_number'))
        if not rounds:
            return '暂无历史评分'
        parts = [
            f'第{rd.round_number}轮 {rd.score_total}分'
            for rd in rounds
        ]
        return ' → '.join(parts)

    # ── 新流程：评委选优 + 并发管道评估 ─────────────────────────────

    @staticmethod
    def judge_selects_best(run, spec, candidates, judge_llm_config=None):
        """独立评委从候选中选出最佳1个（1次LLM调用，不跑样本）"""
        from apps.prompt.prompts import JUDGE_SELECT_SYSTEM_PROMPT, JUDGE_SELECT_USER_PROMPT

        candidate_summaries = []
        for i, c in enumerate(candidates):
            candidate_summaries.append(
                f"候选{i+1}（策略: {c.get('strategy', 'unknown')}）:\n"
                f"System Prompt 片段: {(c.get('system_prompt', '') or '')[:300]}\n"
                f"User Prompt 片段: {(c.get('user_prompt_template', '') or '')[:300]}"
            )

        values = {
            'candidate_count': len(candidates),
            'scene_description': spec.description or spec.name,
            'candidates': '\n\n'.join(candidate_summaries),
        }
        user_msg = render_prompt(JUDGE_SELECT_USER_PROMPT, values, tuple(values.keys()))
        messages = [('system', JUDGE_SELECT_SYSTEM_PROMPT), ('user', user_msg)]

        resp = PromptOptimizationService._generate(
            run, spec, messages, scene='prompt_optimize_judge',
            llm_config=judge_llm_config,
            json_schema=JUDGE_SCHEMA,
        )

        if resp is None:
            # 回退：取第一个候选
            return {**candidates[0], 'judge_reason': '评委调用失败，使用第一个候选'}

        if resp.get('usage'):
            PromptOptimizationService._accumulate_usage(run, resp['usage'])

        data = resp.get('data') if isinstance(resp, dict) else None
        if not isinstance(data, dict):
            return {**candidates[0], 'judge_reason': '评委返回格式异常，使用第一个候选'}

        chosen_index = data.get('chosen_index', 0)
        if chosen_index < 0 or chosen_index >= len(candidates):
            chosen_index = 0

        return {
            **candidates[chosen_index],
            'judge_reason': data.get('reason', ''),
        }

    @staticmethod
    def evaluate_baseline(run, spec, system_prompt, user_prompt, samples, config):
        """基准轮：5个样本并发生成 + 批量反思评分（共6次LLM）"""
        from apps.prompt.prompts import BATCH_SCORING_SYSTEM_PROMPT, BATCH_SCORING_USER_PROMPT

        # 解析评分 LLM 配置（用于批量反思评分）
        scoring_entries = PromptOptimizationService._resolve_scoring_configs(run, config, 1)
        score_llm_config = scoring_entries[0].get('llm_config') if scoring_entries else None

        # 1. 并发生成5个样本（客户端在同步上下文构建，协程内只做 ainvoke）
        gen_client = _build_generate_client(run.user)
        gen_tasks = [
            _generate_one_sample(gen_client, spec, system_prompt, user_prompt, s)
            for s in samples
        ]
        gen_results = run_async_batch(gen_tasks, limit=MAX_CONCURRENT_LLM_CALLS)

        # 2. 批量反思评分（1次LLM调用评估所有样本）
        sample_summaries = []
        for i, (sample, gen) in enumerate(zip(samples, gen_results)):
            content = gen.get('content', '') if isinstance(gen, dict) else ''
            sample_summaries.append(
                f"样本{i+1}（{sample.get('label', '')}）:\n"
                f"生成内容: {(content or '')[:500]}"
            )

        values = {
            'prompt_used': f"System: {system_prompt}\nUser: {user_prompt}",
            'sample_count': len(samples),
            'sample_results': '\n\n'.join(sample_summaries),
        }
        user_msg = render_prompt(BATCH_SCORING_USER_PROMPT, values, tuple(values.keys()))
        messages = [('system', BATCH_SCORING_SYSTEM_PROMPT), ('user', user_msg)]

        resp = PromptOptimizationService._generate(
            run, spec, messages, scene='prompt_optimize_score',
            llm_config=score_llm_config,
            json_schema=BATCH_SCORE_SCHEMA,
        )

        # 3. 解析批量评分结果
        batch_data = resp.get('data') if isinstance(resp, dict) else None
        batch_score = PromptOptimizationService._normalize_batch_score(batch_data)

        if resp and resp.get('usage'):
            PromptOptimizationService._accumulate_usage(run, resp['usage'])

        # 4. 保存 Round 记录
        round_obj = PromptOptimizationRound.objects.create(
            run=run,
            round_number=1,
            prompt_system=system_prompt,
            prompt_user=user_prompt,
            variant_strategy='baseline',
            variant_analysis=f"基准轮：批量反思评分",
            score_total=batch_score.get('total_score', 0),
            score_content_quality=batch_score.get('dimensions', {}).get('content_quality', {}).get('score', 0),
            score_instruction_follow=batch_score.get('dimensions', {}).get('instruction_follow', {}).get('score', 0),
            score_consistency=batch_score.get('dimensions', {}).get('consistency', {}).get('score', 0),
            score_structure=batch_score.get('dimensions', {}).get('structure', {}).get('score', 0),
            score_stability=batch_score.get('dimensions', {}).get('stability', {}).get('score', 0),
            feedback_summary=batch_score.get('feedback', ''),
        )
        round_obj.save()

        # 5. 保存样本记录
        for i, (sample, gen) in enumerate(zip(samples, gen_results)):
            content = gen.get('content', '') if isinstance(gen, dict) else ''
            PromptOptimizationSample.objects.create(
                round=round_obj,
                sample_index=i,
                input_context={'content': content, '__label__': sample.get('label', '')},
                generated_content=content,
            )

        # 6. 累加 token
        for gen in gen_results:
            if isinstance(gen, dict) and gen.get('usage'):
                PromptOptimizationService._accumulate_usage(run, gen['usage'])

        return {
            'score_total': batch_score.get('total_score', 0),
            'dimensions': batch_score.get('dimensions', {}),
            'feedback': batch_score.get('feedback', ''),
            'round_obj': round_obj,
        }

    @staticmethod
    def evaluate_concurrent(run, spec, system_prompt, user_prompt, samples, config,
                            strategy=DEFAULT_VARIANT_STRATEGY, analysis=''):
        """并发管道评估：5条独立管道同时执行（生成+评分），共5次LLM"""
        # 1. 预构建客户端（构建过程读 ORM，必须在同步上下文完成）
        current_round = run.current_round or 0
        round_number = current_round + 1
        gen_client = _build_generate_client(run.user)
        judge_clients = [
            _build_judge_client(entry, run.user)
            for entry in PromptOptimizationService._resolve_scoring_configs(run, config, round_number)
        ]

        # 2. 5条管道并发
        tasks = [
            _sample_pipeline(gen_client, judge_clients, spec, system_prompt, user_prompt, s)
            for s in samples
        ]
        pipeline_results = run_async_batch(tasks, limit=MAX_CONCURRENT_LLM_CALLS)

        # 2. 聚合结果
        all_dims = {}
        all_scores = []
        all_contents = []
        total_usage = {'input_tokens': 0, 'output_tokens': 0}
        feedback_parts = []

        for r in pipeline_results:
            if isinstance(r, Exception):
                continue
            if not isinstance(r, dict):
                continue

            all_scores.append(r.get('score_total', 0))
            all_contents.append(r.get('content', ''))

            if r.get('usage'):
                total_usage['input_tokens'] += r['usage'].get('input_tokens', 0) or 0
                total_usage['output_tokens'] += r['usage'].get('output_tokens', 0) or 0

            dims = r.get('dimensions', {})
            for key, val in dims.items():
                if key not in all_dims:
                    all_dims[key] = []
                all_dims[key].append(val.get('score', 0))

        # 3. 计算平均维度分
        agg_dims = {}
        for key, scores in all_dims.items():
            if scores:
                agg_dims[key] = {'score': round(sum(scores) / len(scores), 2)}

        avg_score = round(sum(all_scores) / len(all_scores), 2) if all_scores else 0

        # 4. 保存 Round 记录（轮次号已在步骤 1 解析）
        round_obj = PromptOptimizationRound.objects.create(
            run=run,
            round_number=round_number,
            prompt_system=system_prompt,
            prompt_user=user_prompt,
            variant_strategy=strategy,
            variant_analysis=analysis,
            score_total=avg_score,
            score_content_quality=agg_dims.get('content_quality', {}).get('score', 0),
            score_instruction_follow=agg_dims.get('instruction_follow', {}).get('score', 0),
            score_consistency=agg_dims.get('consistency', {}).get('score', 0),
            score_structure=agg_dims.get('structure', {}).get('score', 0),
            score_stability=agg_dims.get('stability', {}).get('score', 0),
        )

        # 6. 保存样本记录
        for i, (r, sample) in enumerate(zip(pipeline_results, samples)):
            if isinstance(r, Exception) or not isinstance(r, dict):
                PromptOptimizationSample.objects.create(
                    round=round_obj, sample_index=i,
                    input_context={'content': '', '__label__': sample.get('label', '')},
                    generated_content='',
                )
                continue
            PromptOptimizationSample.objects.create(
                round=round_obj, sample_index=i,
                input_context={'content': r.get('content', ''), '__label__': sample.get('label', '')},
                generated_content=r.get('content', ''),
            )

        # 7. 汇总反馈
        feedback = PromptOptimizationService._summarize_dimensions(agg_dims)

        # 8. 累加 token
        PromptOptimizationService._accumulate_usage(run, total_usage)

        round_obj.feedback_summary = feedback
        round_obj.save(update_fields=['feedback_summary'])

        return {
            'score_total': avg_score,
            'dimensions': agg_dims,
            'feedback': feedback,
            'round_obj': round_obj,
        }

    @staticmethod
    def _normalize_batch_score(data):
        """将批量反思评分的 LLM 输出归一化为标准格式"""
        if not isinstance(data, dict):
            return {'total_score': 0, 'dimensions': {}, 'feedback': ''}

        aggregate = data.get('aggregate', {})
        agg_dims = {}
        for key in DIMENSION_KEYS:
            dim = aggregate.get('dimensions', {}).get(key)
            if isinstance(dim, dict):
                agg_dims[key] = {'score': dim.get('score', 7)}

        total_score = aggregate.get('total_score', 0)
        try:
            total_score = float(total_score)
        except (TypeError, ValueError):
            total_score = 0

        feedback = data.get('feedback_summary', '')

        return {
            'total_score': total_score,
            'dimensions': agg_dims,
            'feedback': feedback,
        }

    @staticmethod
    def _summarize_dimensions(agg_dims):
        """汇总维度评分为反馈文本"""
        parts = []
        for key in DIMENSION_KEYS:
            dim = agg_dims.get(key)
            if dim:
                label = DIMENSION_LABELS.get(key, key)
                parts.append(f"{label}: {dim.get('score', 0)}")
        return ' | '.join(parts) if parts else '暂无反馈'

    # ── LLM 调用 ────────────────────────────────────────────────────

    @staticmethod
    def _generate(run, spec, messages, scene='prompt_optimize_generate', llm_config=None,
                  json_schema=None):
        """同步版：调用 LLM 生成内容

        `json_schema` 由调用方按输出契约显式传入（评委选优 / 批量评分结构不同，
        无法在 scene 级共用一份 schema，故在调用点就近传入）。
        """
        try:
            client = get_llm_client(user=run.user, scene=scene, llm_config=llm_config, json_schema=json_schema)
            try:
                resp = client.invoke(messages, response_format='json')
            except AttributeError:
                resp = client.invoke(messages)
            result = {
                'content': resp.raw_content or '',
                'data': resp.data,
                'usage': resp.usage,
            }
            return result
        except Exception as e:
            logger.error(f'_generate 调用失败: {e}')
            return None

    # ── 评分归一化 / 聚合 ──────────────────────────────────────────

    @staticmethod
    def _normalize_scorer_output(data):
        """将评分 LLM 的原始输出归一化为标准格式"""
        if not isinstance(data, dict):
            return {}

        dimensions = {}
        valid_scores = []
        missing_keys = set(DIMENSION_KEYS)
        for key in DIMENSION_KEYS:
            dim = data.get('dimensions', {}).get(key)
            if isinstance(dim, dict):
                raw_score = dim.get('score', 7)
                try:
                    score = float(raw_score)
                    if 1 <= score <= 10:
                        dimensions[key] = {'score': score, 'reason': dim.get('reason', '')}
                        valid_scores.append(score)
                        missing_keys.discard(key)
                        continue
                except (TypeError, ValueError):
                    pass
                # 非法分数：保留 key 在 missing_keys 中，后续用均值填充

        avg_score = sum(valid_scores) / len(valid_scores) if valid_scores else 7

        # 非法分数用均值填充
        for key in list(missing_keys):
            dim = data.get('dimensions', {}).get(key)
            if isinstance(dim, dict):
                dimensions[key] = {'score': avg_score, 'reason': ''}
                missing_keys.discard(key)

        # 完全缺失的维度用默认分7填充
        for key in missing_keys:
            dimensions[key] = {'score': 7, 'reason': ''}

        total_score = data.get('total_score')
        if total_score is None:
            total_score = avg_score
        else:
            try:
                total_score = float(total_score)
            except (TypeError, ValueError):
                total_score = avg_score

        return {
            'dimensions': dimensions,
            'total_score': total_score,
            'key_issues': data.get('key_issues', []),
            'strengths': data.get('strengths', []),
            'suggestions': data.get('suggestions', []),
        }

    @staticmethod
    def _aggregate_scorer_outputs(outputs):
        """聚合多个评分 LLM 的输出（>= 3 个时去极值取平均）"""
        if not outputs:
            return {}, 0.0, []

        valid = [o for o in outputs if isinstance(o, dict) and o.get('dimensions')]
        if not valid:
            return {}, 0.0, []

        kept = valid
        if len(valid) >= 3:
            sorted_by_score = sorted(valid, key=lambda x: x.get('total_score', 0))
            kept = sorted_by_score[1:-1]

        # 聚合维度
        agg_dims = {}
        for key in DIMENSION_KEYS:
            scores = [
                o['dimensions'][key]['score']
                for o in kept
                if key in o.get('dimensions', {})
            ]
            if scores:
                agg_dims[key] = {'score': round(sum(scores) / len(scores), 2)}

        # 加权平均 total
        total_scores = [o.get('total_score', 0) for o in kept]
        avg_total = round(sum(total_scores) / len(total_scores), 2) if total_scores else 0

        return agg_dims, avg_total, kept

    # ── 谱系格式化 ──────────────────────────────────────────────────

    @staticmethod
    def _format_lineage(value, parents, sep='、'):
        """格式化父代谱系描述"""
        parent_rounds = {rd.round_number for rd in (parents or [])}

        if isinstance(value, (int, float)):
            if int(value) in parent_rounds:
                return f'第{int(value)}轮'
            return '（未标注）'
        if isinstance(value, list):
            valid = []
            for v in value:
                try:
                    num = int(v)
                    if num in parent_rounds:
                        valid.append(f'第{num}轮')
                except (TypeError, ValueError):
                    continue
            return sep.join(valid) if valid else '（未标注）'
        return '（未标注）'

    # ── 策略权重 ────────────────────────────────────────────────────

    @staticmethod
    def apply_strategy_reward(scene, strategy, reward):
        """应用策略奖励（EWMA 更新）

        Args:
            scene: 场景 key（字符串）
            strategy: 策略枚举值
            reward: 1.0（成为最优）或 0.0
        """
        alpha = 0.3
        row, _ = PromptStrategyWeight.objects.get_or_create(
            scene=scene, strategy=strategy,
            defaults={'weight': 0.5},
        )
        new_weight = alpha * reward + (1 - alpha) * row.weight
        row.weight = round(new_weight, 4)
        row.trials += 1
        if reward > 0:
            row.wins += 1
        row.save(update_fields=['weight', 'trials', 'wins'])
        return row

    @staticmethod
    def render_strategy_weights(scene, strategies=None):
        """渲染策略权重为可读文本"""
        if strategies is None:
            strategies = tuple(VARIANT_STRATEGY_LABELS.keys())

        rows = {}
        for row in PromptStrategyWeight.objects.filter(scene=scene):
            rows[row.strategy] = row

        parts = []
        for strategy in strategies:
            label = VARIANT_STRATEGY_LABELS.get(strategy, strategy)
            row = rows.get(strategy)
            if row:
                parts.append(
                    f'{strategy}（{label}）：权重 {row.weight:.2f}，'
                    f'历史 {row.trials} 次参与评选、{row.wins} 次成为最优'
                )
            else:
                parts.append(
                    f'{strategy}（{label}）：权重 0.50，'
                    f'历史 0 次参与评选、0 次成为最优'
                )
        return '\n'.join(parts)

    @staticmethod
    def strategy_weight_rows(scene, strategies=None):
        """查询策略权重列表"""
        qs = PromptStrategyWeight.objects.filter(scene=scene)
        if strategies:
            qs = qs.filter(strategy__in=strategies)
        return list(qs.order_by('-weight'))

    # ── Token 用量 ──────────────────────────────────────────────────

    @staticmethod
    def _accumulate_usage(run, usage, llm_config=None):
        """累加 token 用量"""
        if not usage:
            return

        input_tokens = usage.get('input_tokens', 0) or 0
        output_tokens = usage.get('output_tokens', 0) or 0

        run.input_tokens = (run.input_tokens or 0) + input_tokens
        run.output_tokens = (run.output_tokens or 0) + output_tokens

        # 计费：无显式配置时查找用户默认配置
        if llm_config is None:
            try:
                from apps.user.models import LLMConfig
                llm_config = LLMConfig.objects.filter(
                    user=run.user, is_default=True, is_active=True
                ).first()
            except Exception:
                llm_config = None

        cost = PromptOptimizationService._calc_cost(usage, llm_config)
        if cost > 0:
            run.estimated_cost = (run.estimated_cost or 0) + cost

        run.save(update_fields=['input_tokens', 'output_tokens', 'estimated_cost'])

    @staticmethod
    def _calc_cost(usage, config):
        """计算费用"""
        if not usage or not config:
            return 0.0

        input_price = getattr(config, 'input_price', 0) or 0
        output_price = getattr(config, 'output_price', 0) or 0
        cache_hit_price = getattr(config, 'cache_hit_price', 0) or 0

        if input_price == 0 and output_price == 0 and cache_hit_price == 0:
            return 0.0

        input_tokens = usage.get('input_tokens', 0) or 0
        output_tokens = usage.get('output_tokens', 0) or 0

        details = usage.get('input_token_details')
        cache_hit = 0
        if isinstance(details, dict):
            cache_hit = details.get('cached_tokens', 0) or details.get('cache_read', 0) or 0

        cache_miss = max(0, input_tokens - cache_hit)

        return (
            cache_miss * input_price
            + cache_hit * cache_hit_price
            + output_tokens * output_price
        ) / 1_000_000

    @staticmethod
    def _resolve_config_by_id(user, config_id):
        """按 ID 查询用户 LLMConfig"""
        if config_id is None:
            return None
        from apps.user.models import LLMConfig
        return LLMConfig.objects.filter(pk=config_id, user=user).first()

    @staticmethod
    def _resolve_scoring_configs(run, config, round_number):
        """解析评分 LLM 配置列表"""
        raw = config.get('scoring_llm_configs', [])

        entries = []
        for item in (raw or []):
            if isinstance(item, dict):
                cfg_id = item.get('llm_config_id')
                cfg = PromptOptimizationService._resolve_config_by_id(run.user, cfg_id)
                entries.append({
                    'llm_config': cfg,
                    'temperature': item.get('temperature'),
                })
            else:
                cfg = PromptOptimizationService._resolve_config_by_id(run.user, item)
                entries.append({'llm_config': cfg, 'temperature': None})

        if not entries:
            entries.append({'llm_config': None, 'temperature': None})

        return entries
