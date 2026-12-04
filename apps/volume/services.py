"""
Volume services - 卷业务逻辑封装
"""
import json
import math
import re
from copy import deepcopy
from datetime import datetime
from loguru import logger
from django.db import transaction
from django.db.models import Count

from apps.volume.models import Volume, VolumeVersion
from apps.volume.serializers import VolumeSerializer
from apps.chapter.models import ChapterList
from utils.constants import (
    CHAPTER_ELASTICITY_RATIO,
    MAX_CHAPTERS_PER_STORY_ARC,
    MAX_CHAPTERS_PER_VOLUME,
    MIN_CHAPTERS_PER_SPLIT_PART,
    MIN_CHAPTERS_PER_VOLUME,
)

#: 拆分卷名后缀：2 份「上/下」，3 份「上/中/下」
#: 只覆盖单个故事弧最多三个生成单元的情形；更多份数说明该段剧情包含多个故事弧，
#: 应由 AI 按剧情拆成独立命名的卷（见 `_compute_split_counts`）。
SPLIT_SUFFIXES = {
    2: ('上', '下'),
    3: ('上', '中', '下'),
}

#: 单个故事弧最多允许的生成单元数（= 后缀表最大份数）
MAX_SPLIT_PARTS = max(SPLIT_SUFFIXES)

#: 卷名长度上限（含「（上）」等拆分后缀）
MAX_VOLUME_TITLE_LENGTH = 12

#: description 中的章节范围声明（如「第1章至第50章」）
_CHAPTER_RANGE_RE = re.compile(r'第\s*\d+\s*章\s*[至到\-~]\s*第?\s*\d+\s*章')

#: 卷名末尾的拆分后缀（用于二次拆分时避免叠加成「（上）（上）」）
_TITLE_SUFFIX_RE = re.compile(r'（[上中下]）$')

#: plan 字段级 patch 允许的操作（E3）
PLAN_PATCH_OPS = ('set', 'add', 'remove')

#: plan 顶层字段白名单：patch 路径首段必须命中，防止 LLM 写出垃圾键
PLAN_TOP_LEVEL_FIELDS = (
    'volume_number', 'title', 'chapter_count', 'goal', 'conflict', 'arc',
    'turning_points', 'end_state', 'foreshadow_plant', 'foreshadow_payoff', 'acts',
)

#: 幕内允许的字段（patch 路径形如 `acts.2.<field>`）
PLAN_ACT_FIELDS = (
    'act_number', 'title', 'start_chapter_number', 'end_chapter_number',
    'summary', 'key_events', 'character_changes', 'foreshadowing',
)

#: 单幕章节数建议区间（R11：避免出现 1 章一幕或 50 章一幕），越界仅告警
MIN_CHAPTERS_PER_ACT = 5
MAX_CHAPTERS_PER_ACT = 15

#: 写入口哨兵：区分「本次未提交该字段」与「提交了空值」（如 `title=''` / `plan={}`）
_UNSET = object()


class StaleVolumeError(Exception):
    """乐观锁冲突（D8）：卷在编辑期间被其他写入路径（如卷对话）改过

    由视图层捕获并转 HTTP 409，提示作者刷新后重试。
    """


def validate_plan_patch_data(data):
    """协议校验：卷对话输出的字段级 patch JSON 结构是否合法（E3）

    供 `llm_client.stream_structured` 的 `post_validate` 使用；结构不合法时
    触发修复 / 重生成，避免把垃圾 patch 应用到 `plan` 上。
    """
    if not isinstance(data, dict):
        return False
    patch_list = data.get('patch_list')
    if not isinstance(patch_list, list):
        return False
    for patch in patch_list:
        if not isinstance(patch, dict):
            return False
        path = patch.get('path')
        op = patch.get('op', 'set')
        if not isinstance(path, str) or not path.strip():
            return False
        if not isinstance(op, str) or op.strip().lower() not in PLAN_PATCH_OPS:
            return False
        if op.strip().lower() in ('set', 'add') and 'value' not in patch:
            return False
        if patch.get('target_volume_number') is not None and not isinstance(
            patch.get('target_volume_number'), int
        ):
            return False
    if data.get('reply') is not None and not isinstance(data.get('reply'), str):
        return False
    if data.get('target_volume_number') is not None and not isinstance(
        data.get('target_volume_number'), int
    ):
        return False
    return True


def derive_chapter_budget(count):
    """按「预估章数」派生 ±`CHAPTER_ELASTICITY_RATIO` 的预算区间 `(min, max)`

    Phase 1 只给预估章数，上下界由后端派生（不让模型自己算，见常量注释）：
    预估 50 → `(40, 60)`；预估 10 → `(8, 12)`。

    估算不出的章数（`None` / `<= 0`）返回 `(0, 0)`，调用方据此判定「无预估区间」
    （如手工新建的空白卷），不做区间约束。
    """
    try:
        count = int(count or 0)
    except (TypeError, ValueError):
        return (0, 0)
    if count <= 0:
        return (0, 0)
    return (
        math.ceil(count * (1 - CHAPTER_ELASTICITY_RATIO)),
        math.floor(count * (1 + CHAPTER_ELASTICITY_RATIO)),
    )


def validate_volume_structure(data):
    """协议校验：卷结构分析的输出是否数据自洽（Phase 1）

    供 `llm_client.stream_structured` 的 `post_validate` 使用。schema 已保证
    字段与类型，这里只补 schema 无法表达的**跨字段**约束：卷号从 1 连续、
    `total_chapters` 落在各卷预估区间之和 `[Σmin, Σmax]` 内、`chapter_count`
    为正整数——不满足说明输出错乱（如总章数与分卷对不上），触发修复 / 重生成
    而非落库。

    区间口径（±`CHAPTER_ELASTICITY_RATIO`，由 `derive_chapter_budget` 派生）：
    `chapter_count` 只是**预估**，实际章数在 Phase 2 定稿时可在区间内浮动，
    所以这里不再要求「分卷之和严格等于 total_chapters」，只拦住**量级错乱**
    （如各卷合计 360 却写 total_chapters=100）。
    """
    if not isinstance(data, dict):
        return False
    volumes = data.get('volumes')
    if not isinstance(volumes, list) or not volumes:
        return False
    total = data.get('total_chapters')
    if not isinstance(total, int) or total <= 0:
        return False
    budget_min_sum = 0
    budget_max_sum = 0
    for expected_number, vol in enumerate(volumes, start=1):
        if not isinstance(vol, dict):
            return False
        if vol.get('volume_number') != expected_number:
            return False
        count = vol.get('chapter_count')
        if not isinstance(count, int) or count <= 0:
            return False
        low, high = derive_chapter_budget(count)
        budget_min_sum += low
        budget_max_sum += high
    return budget_min_sum <= total <= budget_max_sum


def validate_finalized_plan(data, start_chapter, budget_min=None, budget_max=None):
    """协议校验：Phase 2（单卷卷大纲生成 / 优化）的**定稿**输出是否可用

    供 `llm_client.stream_structured` 的 `post_validate` 使用（调用方用闭包带上本卷
    起始章号与 Phase 1 的预估区间）。schema 已保证字段与类型，这里只补 schema 无法
    表达的**跨字段**约束：

    - 定稿 `chapter_count` 为正整数，且落在预估区间 `[budget_min, budget_max]` 内
      （区间为 `None` 表示无预估，如手工新建的空白卷，跳过该项检查）；
    - `acts` 非空，且幕区间**首尾相接、覆盖全卷**：第一幕 `start == start_chapter`、
      后一幕 `start == 前一幕 end + 1`、Σ 幕章数 == 定稿 `chapter_count`
      （等价于「最后一幕 end == start_chapter + 定稿章数 - 1」）。

    不满足说明「定稿章数」与「幕结构」对不上（如幕范围仍停在预估章数上），触发修复 /
    重生成而非落库。

    **幕级章数不做区间校验**（PLAN §8 #5）：幕是与卷同性质、力度更小的**剧情划分**，
    `10/12/12/11/5` 这类不均衡属正常，`_warn_acts` 仍只告警。
    """
    if not isinstance(data, dict):
        return False
    count = data.get('chapter_count')
    if not isinstance(count, int) or count <= 0:
        return False
    if budget_min and budget_max and not (budget_min <= count <= budget_max):
        return False
    acts = data.get('acts')
    if not isinstance(acts, list) or not acts:
        return False
    cursor = start_chapter
    total = 0
    for act in acts:
        if not isinstance(act, dict):
            return False
        start = act.get('start_chapter_number')
        end = act.get('end_chapter_number')
        if not isinstance(start, int) or not isinstance(end, int) or end < start:
            return False
        if start != cursor:
            return False
        total += end - start + 1
        cursor = end + 1
    return total == count


def validate_volume_split(data, original_count):
    """协议校验：Stage 2 超限卷拆分的输出是否可用

    供 `llm_client.stream_structured` 的 `post_validate` 使用（调用方用闭包带上原卷章数）。
    schema 已保证字段与类型，这里补 schema 无法表达的**跨字段**约束：
    份数取「每份 ≤ MAX_CHAPTERS_PER_VOLUME 所需的最少份数」、每份
    `MIN_CHAPTERS_PER_SPLIT_PART ~ MAX_CHAPTERS_PER_VOLUME` 章、份数之和严格等于
    原卷章数、卷名唯一且非空——不满足说明切分错乱（总章数对不上、出现 3 章碎块、
    或把一个完整故事弧过度切碎），触发修复 / 重生成而非落库。

    Args:
        data: LLM 输出的 JSON 对象（形如 `{"volumes": [...]}`）
        original_count: 被拆分的原卷章数
    """
    if not isinstance(data, dict):
        return False
    volumes = data.get('volumes')
    if not isinstance(volumes, list):
        return False
    # 份数必须**恰好**是最少份数：155 章只需 2 份（ceil(155/120)=2），拆 3 份属过度
    # 拆分——会把一个完整故事弧切成「上/中/下」三块，实测不符合预期。>300 章已在
    # `check_story_arc_limit` 拦下，故最少份数恒为 2 或 3。
    min_parts = -(-original_count // MAX_CHAPTERS_PER_VOLUME)
    if len(volumes) != min_parts:
        return False
    titles = set()
    total = 0
    for vol in volumes:
        if not isinstance(vol, dict):
            return False
        title = vol.get('title')
        if not isinstance(title, str) or not title.strip() or title in titles:
            return False
        titles.add(title)
        count = vol.get('chapter_count')
        # 上限取 MAX_CHAPTERS_PER_VOLUME：拆出来的子卷不应再需要二次拆分
        if not isinstance(count, int) or not (
            MIN_CHAPTERS_PER_SPLIT_PART <= count <= MAX_CHAPTERS_PER_VOLUME
        ):
            return False
        total += count
    return total == original_count


class VolumeService:
    """卷业务逻辑服务"""

    @staticmethod
    def validate_outline_binding(project, outline):
        """校验卷只能关联**已锁定**的大纲（R5）

        返回错误消息字符串；合法时返回 None。
        """
        if outline is None:
            return '缺少关联大纲'
        if outline.project_id != project.pk:
            return '大纲不属于当前项目'
        if outline.is_deleted:
            return '关联大纲已被删除'
        if not outline.is_locked:
            return '卷只能关联已锁定的大纲，请先锁定大纲'
        return None

    @staticmethod
    def validate_outline_switch(volume_version, new_outline_id):
        """保存版本时校验能否更换来源大纲（R5）

        目标卷版本下**任意卷 content 非空**时禁止更换 `outline`；空版本允许。
        返回错误消息字符串；合法时返回 None。
        """
        if volume_version is None:
            return '卷版本不存在'
        current_outline_id = volume_version.outline_id
        if current_outline_id is None or current_outline_id == new_outline_id:
            return None
        has_content = Volume.objects.filter(volume_version=volume_version).exclude(content='').exists()
        if has_content:
            return '该版本已有卷内容，无法更换来源大纲；请使用「另存新版」'
        return None

    # ---------- 卷版本（VolumeVersion）实体解析 ----------

    @staticmethod
    def get_volume_version(project, version, include_deleted=False):
        """按 (项目, 版本号) 取卷版本实体；默认排除软删版本（D8）"""
        qs = VolumeVersion.objects.filter(project=project, version=version)
        if not include_deleted:
            qs = qs.filter(is_deleted=False)
        return qs.first()

    @staticmethod
    def get_latest_volume_version(project, include_deleted=False):
        """取项目「最新未删除卷版本」（下游数据默认归属目标，D3）"""
        qs = VolumeVersion.objects.filter(project=project)
        if not include_deleted:
            qs = qs.filter(is_deleted=False)
        return qs.order_by('-version').first()

    @staticmethod
    def get_or_create_volume_version(project, outline, version=None):
        """获取或创建卷版本实体

        传入 `version` 时按版本号取（不存在则建，且回填 `outline`）；
        未传时取「下一个版本号」。已软删的同号版本不复活（唯一约束只约束未删版本）。
        """
        if version is None:
            version = VolumeService.get_next_version(project)
        existing = VolumeService.get_volume_version(project, version)
        if existing is not None:
            return existing
        return VolumeVersion.objects.create(
            project=project, version=version, outline=outline,
        )

    @staticmethod
    def resolve_generation_target(project, outline, volume_version_id=None):
        """Phase 1 落库目标：可复用传入的**空**卷版本，否则新建一个

        复用条件（三条同时满足）：版本未删除、绑定同一大纲、且尚无任何卷。
        「新增版本」建出来的空版本就是待填充的载体，复用可避免刚建的空版本被
        弃用、又凭空多出一个版本；任一条件不满足一律新建，避免覆盖已有内容。
        """
        if volume_version_id:
            existing = VolumeVersion.objects.filter(pk=volume_version_id, project=project, is_deleted=False).first()
            if (
                existing is not None
                and existing.outline_id == outline.pk
                and not Volume.objects.filter(volume_version=existing).exists()
            ):
                return existing
        return VolumeService.get_or_create_volume_version(project, outline)

    @staticmethod
    def volume_to_dict(vol):
        """将 Volume 模型转换为字典

        `updated_at` 带秒（供前端保存时回传做乐观锁比对，D8）；
        不带时区后缀，与 `is_volume_stale` 的前缀比对口径一致。

        `chapter_budget_min/max` 一并下发：`chapter_count` 在 Phase 1 是**预估**、
        Phase 2 定稿后被改写为**定稿章数**，前端靠区间是否存在 + `plan` 是否为空
        区分两种语义（见 `VolumeView.vue::chapterCountLabel`）。
        """
        return {
            'id': vol.id,
            'volume_number': vol.volume_number,
            'title': vol.title,
            'summary': vol.summary,
            'content': vol.content,
            'plan': vol.plan or {},
            'chapter_count': vol.chapter_count,
            'chapter_budget_min': vol.chapter_budget_min,
            'chapter_budget_max': vol.chapter_budget_max,
            'is_locked': vol.is_locked,
            'updated_at': vol.updated_at.strftime('%Y-%m-%d %H:%M:%S') if vol.updated_at else '',
        }

    @staticmethod
    def create_volume(volume_version, vol_data):
        """从字典数据创建 Volume 记录（挂在指定卷版本下）"""
        serializer = VolumeSerializer(data=vol_data, context={
            'project': volume_version.project,
            'volume_version': volume_version,
        })
        serializer.is_valid(raise_exception=True)
        return serializer.save()

    @staticmethod
    def update_volume(volume, vol_data):
        """按 `id` 更新已有卷（R-c：不 delete / 不 create）

        卷 `id` 稳定 → `ChapterList.volume` 的 CASCADE 不会被触发，章节得以保留。
        锁定语义不变：调用方（`save_version_overwrite`）已提前跳过已锁定卷。
        `plan` / `content` 的派生关系统一由 `write_volume` 处理（R9）。
        """
        serializer = VolumeSerializer(
            instance=volume,
            data={k: v for k, v in vol_data.items() if k != 'id'},
            context={
                'project': volume.project,
                'volume_version': volume.volume_version,
            },
        )
        serializer.is_valid(raise_exception=True)
        return serializer.save()

    # ---------- 唯一写入口（D9）：卷内容只经这里落库 ----------

    @staticmethod
    def is_volume_stale(volume, expected_updated_at):
        """乐观锁比对（D8）：`expected_updated_at` 是否已落后于库中值

        精度跟随调用方给出的字符串（`'%Y-%m-%d %H:%M'` 比到分钟，
        带秒 / 微秒则比到对应精度）；未传视为不加锁。
        """
        if not expected_updated_at:
            return False
        current = volume.updated_at
        if current is None:
            return True
        if isinstance(expected_updated_at, datetime):
            return current.replace(tzinfo=None) != expected_updated_at.replace(tzinfo=None)
        expected_text = str(expected_updated_at).strip().replace('T', ' ')
        if not expected_text:
            return False
        current_text = current.strftime('%Y-%m-%d %H:%M:%S.%f')
        return not current_text.startswith(expected_text)

    @staticmethod
    @transaction.atomic
    def write_volume(volume, *, plan=_UNSET, title=_UNSET, summary=_UNSET,
                     chapter_count=_UNSET, expected_updated_at=None):
        """修改 Volume 内容的唯一入口（删除 / 锁定状态切换除外）

        约束：
        - `plan` 为唯一真源：传入即 normalize → 渲染 `content`，同一次操作内落库
        - **不接受 `content` 入参**（Markdown 禁止直接修改，R9 的代码级保证）
        - D7：卷级标量（`title` / `chapter_count`）**强制覆盖** plan 内旧值，
          再由 plan 单向同步回 `Volume.title` / `Volume.chapter_count`（投影关系）
        - D8：`expected_updated_at` 不匹配抛 `StaleVolumeError`（调用方转 409）
        - 传 `plan={}` 即整卷清空（`plan` / `content` 归零，卷级标量与 summary 保留，见 5.2）

        缓存：章节侧基石上下文缓存已整体移除（见 `chapter/services.py` 的 TODO(缓存)），
        本入口当前无需失效缓存；后期恢复缓存时，须在此处同步失效。

        排除项：卷版本软删 / 恢复、卷锁定切换、版本另存 —— 不写 `plan` / `content`，不进本入口。
        """
        if VolumeService.is_volume_stale(volume, expected_updated_at):
            raise StaleVolumeError('本卷已被其他操作修改，请刷新后重试')

        update_fields = set()

        # 卷级标量单独提交（未带 plan）且已有 plan：并入 plan 再落库，避免投影分叉
        if plan is _UNSET and volume.plan and (title is not _UNSET or chapter_count is not _UNSET):
            plan = deepcopy(volume.plan)

        if plan is not _UNSET:
            base = deepcopy(plan) if isinstance(plan, dict) else {}
            # 显式传空 plan（`plan={}`）即整卷清空（见 5.2），此时**不得**再把卷级标量
            # 并进来：一旦并入 `title` / `chapter_count`，`base` 由空转非空，会走
            # 「正常渲染」分支，把清空后的卷重新渲染成「# 第N卷 标题」这种只有卷头的
            # 幽灵大纲（清空后卷显示「暂无大纲」，任何一次整版保存后又会变回「有内容」，
            # 并因此丢掉详情区的「AI 生成卷大纲」入口）。
            if base:
                if title is not _UNSET:
                    base['title'] = title
                if chapter_count is not _UNSET:
                    base['chapter_count'] = chapter_count
            if base:
                normalized = VolumeService.normalize_plan(base, volume)
                if normalized.get('title') and normalized['title'] != volume.title:
                    # RV9：plan 内旧 title 会覆盖 Volume.title（历史数据可能分叉），留痕便于排查
                    logger.info(
                        f"[VOLUME] 写入口同步卷名：第{volume.volume_number}卷 "
                        f"「{volume.title}」→「{normalized['title']}」"
                    )
                volume.plan = normalized
                volume.content = VolumeService.render_plan_markdown(normalized)
                update_fields |= {'plan', 'content'}
                if normalized.get('title'):
                    volume.title = normalized['title']
                    update_fields.add('title')
                if normalized.get('chapter_count') is not None:
                    volume.chapter_count = normalized['chapter_count']
                    update_fields.add('chapter_count')
            else:
                # 整卷清空：content 同一次操作内归零，不留旧快照
                # 显式提交的卷级标量仍按 D7 落到标量字段（不进 plan，避免幽灵大纲）
                volume.plan = {}
                volume.content = ''
                update_fields |= {'plan', 'content'}
                if title is not _UNSET:
                    volume.title = title
                    update_fields.add('title')
                if chapter_count is not _UNSET:
                    volume.chapter_count = chapter_count
                    update_fields.add('chapter_count')
        else:
            # 未提交 plan：仅写卷级标量（存量无 plan 卷的唯一来源）
            if title is not _UNSET:
                volume.title = title
                update_fields.add('title')
            if chapter_count is not _UNSET:
                volume.chapter_count = chapter_count
                update_fields.add('chapter_count')

        if summary is not _UNSET:
            volume.summary = summary
            update_fields.add('summary')

        if update_fields:
            volume.save(update_fields=[*update_fields, 'updated_at'])
        return volume

    # ---------- 统一取词入口（D2）：卷大纲文本视图 ----------

    @staticmethod
    def outline_text(volume, fmt='markdown'):
        """卷大纲文本视图：有 plan 则派生，无 plan 回落 content / summary

        - `fmt='markdown'`（默认）：给「消费者 / 展示」类场景（章节概述、正文生成、
          前情提要、试渲染取样、项目详情），省 token、贴近叙事
        - `fmt='json'`：给需要精确字段 path 的「编辑器」场景（卷对话 patch），
          紧凑分隔符避免缩进放大 token

        **截断场景（如 `[:500]` / `[:5000]`）必须用 markdown**：JSON 被截断会产出
        半截非法结构，LLM 无法解析。

        存量无 plan 卷：markdown 回落 `content`，再回落 `summary`；
        json 形态退化为 `{'content': ...}`，保证仍可被解析。
        """
        plan = volume.plan if isinstance(volume.plan, dict) else {}
        if plan:
            if fmt == 'json':
                return json.dumps(plan, ensure_ascii=False, separators=(',', ':'))
            return VolumeService.render_plan_markdown(plan)
        if fmt == 'json':
            return json.dumps(
                {'content': (volume.content or '').strip() or (volume.summary or '')},
                ensure_ascii=False, separators=(',', ':'),
            )
        return (volume.content or '').strip() or (volume.summary or '')

    @staticmethod
    def check_volumes_deletable(volumes):
        """P10 删卷护栏：待删除的卷若已生成章节，则拒绝删除

        返回错误消息字符串；可删除时返回 None。
        """
        for vol in volumes:
            count = ChapterList.objects.filter(volume=vol).count()
            if count:
                return (
                    f'第{vol.volume_number}卷「{vol.title}」已生成 {count} 个章节，'
                    f'无法删除，请先清空章节'
                )
        return None

    @staticmethod
    def has_generated_content(volume):
        """卷内是否存在**正文章节**（`ChapterList.content` 非空且未软删）

        只看正文：仅生成了章节概述（`summary`）的卷不算——概述尚可随卷结构调整，
        正文一旦落笔就意味着章号已被读者锚定（P3 正文保护）。
        """
        return (
            ChapterList.objects
            .filter(volume=volume, is_deleted=False, content__isnull=False)
            .exclude(content='')
            .exists()
        )

    @staticmethod
    def check_chapter_count_changeable(volume):
        """P3 正文保护：已有正文的卷**章数已定稿**，返回错误文案；可改时返回 None

        「完全拒绝」口径（PLAN §8 #1）：不做「已生成章数以内收缩」这类中间路径——
        章数是全局累计编号的基准，任何变动都会让已写正文的章号与内容错位。
        """
        if not VolumeService.has_generated_content(volume):
            return None
        return (
            f'第{volume.volume_number}卷「{volume.title}」已有正文章节，'
            f'章数已定稿，无法再调整'
        )

    @staticmethod
    def get_next_version(project):
        """获取项目下一个版本号（含已软删版本，避免复用历史版本号）"""
        latest = VolumeVersion.objects.filter(project=project).order_by('-version').first()
        return (latest.version + 1) if latest else 1

    @staticmethod
    @transaction.atomic
    def purge_volume_version(volume_version):
        """物理删除卷版本及其全部下游数据（不可恢复）

        仅应由「彻底删除」入口在犹豫期满后调用（犹豫期门控在视图层）。删除顺序与
        `OutlineService.cleanup_versions` 一致：只删卷版本本体，`CASCADE` 带走卷 /
        章节 / 角色 / 轨迹 / 时间线 / 图谱节点与边；`VolumeVersion.outline` 是
        `PROTECT`，大纲本身不受影响。

        `KnowledgeVector` 的唯一真实外键是 `project`，硬删**不会**自动清向量，
        故删前先收集下游对象 id，删后交由 `delete_volume_version_stores` 异步清理。
        """
        from apps.characters.models import Character
        from apps.knowledge.services import delete_volume_version_stores
        from apps.timeline.models import TimelineEvent

        project_id = volume_version.project_id
        version = volume_version.version
        chapter_ids = list(
            ChapterList.objects.filter(
                volume__volume_version=volume_version
            ).values_list('pk', flat=True)
        )
        character_ids = list(
            Character.objects.filter(volume_version=volume_version).values_list('pk', flat=True)
        )
        timeline_event_ids = list(
            TimelineEvent.objects.filter(volume_version=volume_version).values_list('pk', flat=True)
        )

        volume_version.delete()
        delete_volume_version_stores(chapter_ids, character_ids, timeline_event_ids)
        logger.info(
            f"[卷版本清理] 项目 {project_id} 物理删除卷版本 v{version}"
            f"（章节 {len(chapter_ids)} / 角色 {len(character_ids)} / 时间线 {len(timeline_event_ids)}）"
        )

    @staticmethod
    def get_version_volumes(project, version, include_deleted=False):
        """获取指定版本的所有卷

        默认排除软删版本（软删版本不出现在任何选择器，D8）；`include_deleted=True`
        仅用于「回收站预览 / 复制源」——已删除版本的卷数据仍在库中，藏起来会让
        版本列表（`volume_count` 含删态）与版本详情互相矛盾。
        """
        filters = {
            'volume_version__project': project,
            'volume_version__version': version,
        }
        if not include_deleted:
            filters['volume_version__is_deleted'] = False
        return Volume.objects.filter(**filters).order_by('volume_number')

    @staticmethod
    def get_volumes_list(project, version, include_deleted=False):
        """获取指定版本的卷数据列表"""
        return [
            VolumeService.volume_to_dict(vol)
            for vol in VolumeService.get_version_volumes(project, version, include_deleted)
        ]

    @staticmethod
    def is_version_locked(project, version):
        """检查版本是否整体锁定（所有卷都锁定，派生值，D4）"""
        volumes = VolumeService.get_version_volumes(project, version)
        return volumes.exists() and all(v.is_locked for v in volumes)

    @staticmethod
    def get_version_groups(project):
        """按卷版本分组获取版本统计（排除已软删版本，D8）"""
        return (
            VolumeVersion.objects.filter(project=project, is_deleted=False)
            .select_related('outline')
            .annotate(volume_count=Count('volumes'))
            .order_by('-version')
        )

    @staticmethod
    def parse_volumes_json(volumes_json):
        """解析并校验卷数据 JSON"""
        if isinstance(volumes_json, list):
            volumes_data = volumes_json
        else:
            try:
                volumes_data = json.loads(volumes_json or '[]')
            except json.JSONDecodeError:
                return None, '卷数据格式错误'
        if not volumes_data:
            return None, '卷数据为空'
        return volumes_data, None

    @staticmethod
    def parse_analysis_json(text):
        """从 LLM 输出中解析大纲分析 JSON"""
        try:
            plan_data = json.loads(text)
            return plan_data.get('volumes', [])
        except json.JSONDecodeError:
            json_match = re.search(r'\{[\s\S]*\}', text)
            if json_match:
                try:
                    plan_data = json.loads(json_match.group())
                    return plan_data.get('volumes', [])
                except json.JSONDecodeError:
                    pass
        return []

    @staticmethod
    def parse_json_object(text):
        """从 LLM 输出中解析 JSON 对象（容忍代码块与前后缀文本）"""
        if not text:
            return None
        try:
            data = json.loads(text)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            json_match = re.search(r'\{[\s\S]*\}', text)
            if json_match:
                try:
                    data = json.loads(json_match.group())
                    return data if isinstance(data, dict) else None
                except json.JSONDecodeError:
                    pass
        return None

    @staticmethod
    def parse_volumes_from_llm_output(vol_buffer):
        """从 LLM 输出中解析卷数据（支持纯 JSON 和 JSON 列表）"""
        parsed_volumes = []

        try:
            result = json.loads(vol_buffer.strip())
            if isinstance(result, list):
                parsed_volumes = result
            elif 'volumes' in result:
                parsed_volumes = result['volumes']
            else:
                parsed_volumes = [result]
        except json.JSONDecodeError:
            json_match = re.search(r'\{[\s\S]*\}', vol_buffer)
            if json_match:
                try:
                    result = json.loads(json_match.group())
                    if isinstance(result, list):
                        parsed_volumes = result
                    elif 'volumes' in result:
                        parsed_volumes = result['volumes']
                    else:
                        parsed_volumes = [result]
                except json.JSONDecodeError:
                    logger.error(f"卷JSON解析失败: {vol_buffer[:200]}")

        return parsed_volumes

    # ---------- plan：字段级 patch / 归一化 / Markdown 快照（E2 / E3） ----------

    @staticmethod
    def split_patches_by_volume(patch_list, default_volume_number):
        """按 `target_volume_number` 把 patch 分组（缺省归当前卷）

        Returns:
            dict[int, list[dict]]: {卷号: 该卷的 patch 列表}
        """
        grouped = {}
        for patch in patch_list or []:
            if not isinstance(patch, dict):
                continue
            vol_number = patch.get('target_volume_number') or default_volume_number
            if not isinstance(vol_number, int):
                continue
            item = {k: v for k, v in patch.items() if k != 'target_volume_number'}
            grouped.setdefault(vol_number, []).append(item)
        return grouped

    @staticmethod
    def apply_plan_patches(plan, patch_list):
        """把字段级 patch 应用到 `plan`，返回结果 dict（E3）

        路径语法：点号分隔，**数组下标从 1 开始**（`acts.1.title` 表示第 1 幕的标题）。
        操作：`set`（设置 / 替换）、`add`（追加到数组末尾）、`remove`（删除元素）。

        全程在深拷贝上操作：某条 patch 若使 plan 结构变非法（`validate_plan_shape`
        不通过），则**只回滚该条**并记 `failed`，其余补丁照常生效。

        Returns:
            {'new_plan': dict, 'edits_applied': int, 'edits_total': int, 'edits_summary': list}
        """
        base_plan = plan if isinstance(plan, dict) else {}
        if not patch_list:
            return {
                'new_plan': deepcopy(base_plan),
                'edits_applied': 0,
                'edits_total': 0,
                'edits_summary': [],
            }

        result_plan = deepcopy(base_plan)
        applied_count = 0
        edits_summary = []

        for patch in patch_list:
            if not isinstance(patch, dict):
                edits_summary.append({'type': 'failed', 'path': '', 'reason': 'patch 不是对象'})
                continue
            path = str(patch.get('path') or '').strip()
            op = str(patch.get('op') or 'set').strip().lower()
            if op not in PLAN_PATCH_OPS:
                edits_summary.append({'type': 'failed', 'path': path, 'reason': f'不支持的操作 {op}'})
                continue

            candidate, reason = VolumeService._apply_one_plan_patch(
                result_plan, path, op, patch.get('value')
            )
            if reason:
                logger.warning(f"[VOLUME] plan patch 失败: path={path}, op={op}, 原因={reason}")
                edits_summary.append({'type': 'failed', 'path': path, 'reason': reason})
                continue

            valid, shape_error = VolumeService.validate_plan_shape(candidate)
            if not valid:
                logger.warning(f"[VOLUME] plan patch 使结构非法: path={path}, 原因={shape_error}")
                edits_summary.append({'type': 'failed', 'path': path, 'reason': shape_error})
                continue
            if not candidate.get('acts') and base_plan.get('acts'):
                logger.warning(f"[VOLUME] plan patch 清空了幕列表: path={path}")
                edits_summary.append({'type': 'failed', 'path': path, 'reason': '幕列表不能清空'})
                continue

            result_plan = candidate
            applied_count += 1
            edits_summary.append({'type': op, 'path': path})

        return {
            'new_plan': result_plan,
            'edits_applied': applied_count,
            'edits_total': len(patch_list),
            'edits_summary': edits_summary,
        }

    @staticmethod
    def _apply_one_plan_patch(plan, path, op, value):
        """应用单条 patch，返回 (新 plan, 错误原因)；成功时错误原因为 None"""
        segments = [seg for seg in path.split('.') if seg]
        if not segments:
            return plan, '路径为空'
        if segments[0] not in PLAN_TOP_LEVEL_FIELDS:
            return plan, f'未知字段 {segments[0]}'
        if len(segments) >= 2 and segments[0] == 'acts' and segments[1].isdigit():
            if len(segments) >= 3 and segments[2] not in PLAN_ACT_FIELDS:
                return plan, f'幕内未知字段 {segments[2]}'

        candidate = deepcopy(plan)
        parent = candidate
        for seg in segments[:-1]:
            parent, reason = VolumeService._plan_child(parent, seg)
            if reason:
                return plan, reason
        # `_plan_assign` 在 parent 上原地写入并返回被写入的容器（可能只是深层节点），
        # 这里统一返回根节点 `candidate`，避免把 list / 幕对象当成整份 plan
        _updated, reason = VolumeService._plan_assign(parent, segments[-1], op, value, plan)
        if reason:
            return plan, reason
        return candidate, None

    @staticmethod
    def _plan_child(container, segment):
        """按段取值：dict 按键、list 按 1 起下标；返回 (子节点, 错误原因)"""
        if isinstance(container, dict):
            if segment not in container:
                return None, f'字段不存在 {segment}'
            return container[segment], None
        if isinstance(container, list):
            if not segment.isdigit():
                return None, f'数组需要用下标定位，收到 {segment}'
            idx = int(segment) - 1
            if idx < 0 or idx >= len(container):
                return None, f'数组下标越界 {segment}'
            return container[idx], None
        return None, f'路径无法继续下钻 {segment}'

    @staticmethod
    def _plan_assign(parent, segment, op, value, original_plan):
        """在 parent 上写入最后一段，返回 (新 plan, 错误原因)"""
        candidate = parent
        if isinstance(parent, list):
            if op == 'add':
                # 追加到数组末尾：允许路径指向数组本身（`acts`）或末尾占位（`acts.-`）
                if segment not in ('-', ''):
                    return original_plan, '追加操作的路径应指向数组本身'
                parent.append(deepcopy(value))
                return candidate, None
            if not segment.isdigit():
                return original_plan, f'数组需要用下标定位，收到 {segment}'
            idx = int(segment) - 1
            if idx < 0 or idx >= len(parent):
                return original_plan, f'数组下标越界 {segment}'
            if op == 'remove':
                parent.pop(idx)
            else:
                parent[idx] = deepcopy(value)
            return candidate, None

        if not isinstance(parent, dict):
            return original_plan, f'无法写入字段 {segment}'
        if op == 'add':
            target = parent.get(segment)
            if target is None:
                parent[segment] = [deepcopy(value)]
                return candidate, None
            if not isinstance(target, list):
                return original_plan, f'{segment} 不是数组，无法追加'
            target.append(deepcopy(value))
            return candidate, None
        if op == 'remove':
            if segment not in parent:
                return original_plan, f'字段不存在 {segment}'
            del parent[segment]
            return candidate, None
        # set：字段不存在时直接创建（幕内新增 field 的场景）
        parent[segment] = deepcopy(value)
        return candidate, None

    @staticmethod
    def validate_plan_shape(plan):
        """结构校验：plan 顶层与幕的基本形态是否合法；返回 (是否合法, 错误信息)"""
        if not isinstance(plan, dict):
            return False, 'plan 不是对象'
        list_fields = ('turning_points', 'foreshadow_plant', 'foreshadow_payoff', 'acts')
        for field in list_fields:
            if field in plan and not isinstance(plan[field], list):
                return False, f'{field} 不是数组'
        for act in plan.get('acts') or []:
            if not isinstance(act, dict):
                return False, '幕不是对象'
            start = act.get('start_chapter_number')
            end = act.get('end_chapter_number')
            if start is not None and not isinstance(start, int):
                return False, '幕起始章号不是整数'
            if end is not None and not isinstance(end, int):
                return False, '幕结束章号不是整数'
            if isinstance(start, int) and isinstance(end, int) and end < start:
                return False, '幕章节范围倒挂'
        return True, None

    @staticmethod
    def normalize_plan(plan, volume=None):
        """归一化 plan：补齐结构字段 / 重排幕序号 / 补伏笔 id，异常仅告警

        不改写幕的章节范围 —— 范围是规划结果，硬改会掩盖越界问题（越界由章节概述
        生成侧的后校验 E9 拦截），这里只告警，见 `_warn_acts`。
        """
        if not isinstance(plan, dict):
            plan = {}
        normalized = deepcopy(plan)
        if volume is not None:
            normalized.setdefault('volume_number', volume.volume_number)
            normalized.setdefault('title', volume.title)
            if volume.chapter_count:
                normalized.setdefault('chapter_count', volume.chapter_count)

        # 卷级标量：`end_state` 契约是字符串数组（逐条可核验的事实），统一口径后
        # 消费侧不再需要双形态分支；键不存在时不补键（不给存量卷凭空造字段）。
        # 非数组只可能是 LLM 走 `set` patch 时偶发整段文本，按行拆后再逐条去空白。
        if 'end_state' in normalized:
            facts = normalized['end_state']
            if not isinstance(facts, list):
                facts = str(facts).splitlines()
            normalized['end_state'] = [f for f in (str(x).strip() for x in facts) if f]

        acts = normalized.get('acts')
        if isinstance(acts, list):
            cleaned = []
            for idx, act in enumerate(acts, start=1):
                if not isinstance(act, dict):
                    continue
                item = deepcopy(act)
                item['act_number'] = idx
                item.setdefault('title', '')
                item.setdefault('summary', '')
                for field in ('key_events', 'character_changes', 'foreshadowing'):
                    if field in item and not isinstance(item[field], list):
                        item[field] = []
                cleaned.append(item)
            normalized['acts'] = cleaned
            VolumeService._fill_foreshadow_ids(normalized, volume)
            VolumeService._warn_acts(normalized, volume)
        return normalized

    @staticmethod
    def _fill_foreshadow_ids(plan, volume):
        """给幕内伏笔补稳定 id（形如 `v1-a2-f1`）——由后端补，不让 LLM 生成"""
        volume_number = plan.get('volume_number') or (
            volume.volume_number if volume is not None else 0
        )
        for act in plan.get('acts') or []:
            act_number = act.get('act_number') or 1
            for idx, item in enumerate(act.get('foreshadowing') or [], start=1):
                if isinstance(item, dict) and not item.get('id'):
                    item['id'] = f'v{volume_number}-a{act_number}-f{idx}'

    @staticmethod
    def _warn_acts(plan, volume):
        """幕粒度（R11）与章节范围越界告警（不阻断保存）"""
        acts = [act for act in plan.get('acts') or [] if isinstance(act, dict)]
        if not acts:
            return
        for act in acts:
            start = act.get('start_chapter_number')
            end = act.get('end_chapter_number')
            if not isinstance(start, int) or not isinstance(end, int):
                logger.warning(
                    f"[VOLUME] 第{plan.get('volume_number')}卷第{act.get('act_number')}幕"
                    f"缺少章节范围：{start}-{end}"
                )
                continue
            size = end - start + 1
            if size < MIN_CHAPTERS_PER_ACT or size > MAX_CHAPTERS_PER_ACT:
                logger.warning(
                    f"[VOLUME] 第{plan.get('volume_number')}卷第{act.get('act_number')}幕"
                    f"章节数 {size} 超出建议区间 [{MIN_CHAPTERS_PER_ACT}, {MAX_CHAPTERS_PER_ACT}]"
                )

        expected = VolumeService.expected_chapter_range(volume) if volume is not None else None
        if not expected:
            return
        starts = [a.get('start_chapter_number') for a in acts if isinstance(a.get('start_chapter_number'), int)]
        ends = [a.get('end_chapter_number') for a in acts if isinstance(a.get('end_chapter_number'), int)]
        if starts and starts[0] != expected[0]:
            logger.warning(
                f"[VOLUME] 第{plan.get('volume_number')}卷幕起始章号 {starts[0]} "
                f"与全书统一编号期望值 {expected[0]} 不一致"
            )
        if ends and ends[-1] != expected[1]:
            logger.warning(
                f"[VOLUME] 第{plan.get('volume_number')}卷幕结束章号 {ends[-1]} "
                f"与全书统一编号期望值 {expected[1]} 不一致"
            )

    @staticmethod
    def expected_chapter_range(volume):
        """按卷号推算全书统一章节范围（第 start 章 ~ 第 end 章）"""
        before_count = sum(
            Volume.objects.filter(
                volume_version=volume.volume_version,
                volume_number__lt=volume.volume_number,
            ).values_list('chapter_count', flat=True)
        )
        start = (before_count or 0) + 1
        return start, start + max(volume.chapter_count or 0, 1) - 1

    @staticmethod
    @transaction.atomic
    def reindex_volume_ranges(volume):
        """Phase 2 定稿后重排本卷及后继卷的章节区间声明（复用 Stage 2 的游标口径）

        Phase 2 会改动本卷 `chapter_count`（如预估 50 → 定稿 60），而全书章节是
        **全局累计编号**，其后所有卷的区间声明随之位移，故定稿写回后立即按
        「前序卷章数累加」的游标（与 `split_oversized_volumes` / `calc_chapter_range`
        同一口径）重写本卷与后继卷 `summary` 中的区间声明（`本卷涵盖第X章至第Y章`）。

        - **本卷**：`plan` 刚写入、幕区间已由 `validate_finalized_plan` 保证正确，
          这里只同步 `summary`（Phase 1 遗留的**预估**区间）；
        - **后继未定稿卷**（`plan` 为空）：重写 `summary` 区间声明；
        - **后继已定稿卷**（`plan` 非空）：**跳过改写**（其区间由自己的 `plan` 决定，
          没有字段级重排入口），但仍推进游标——正常链路上卷按顺序生成，
          定稿前不会出现「后继已定稿」，此分支是防御性的。

        Args:
            volume: 刚定稿的卷（`chapter_count` 已是定稿值）

        Returns:
            dict: `{'total_chapters': 全书章数, 'rewritten': [卷号...], 'skipped': [卷号...]}`
        """
        siblings = list(
            Volume.objects.filter(volume_version=volume.volume_version)
            .order_by('volume_number')
        )
        cursor = 1
        rewritten = []
        skipped = []
        current = None
        for vol in siblings:
            count = int(vol.chapter_count or 0)
            if vol.volume_number < volume.volume_number:
                # 前序卷：不改写，只累加游标
                cursor += count
                continue
            if vol.volume_number > volume.volume_number and vol.plan:
                skipped.append(vol.volume_number)
                cursor += count
                continue
            new_summary = VolumeService._rebase_range_text(vol.summary, cursor, count)
            if new_summary != vol.summary:
                VolumeService.write_volume(vol, summary=new_summary)
                rewritten.append(vol.volume_number)
            if vol.pk == volume.pk:
                current = vol
            cursor += count
        if current is not None:
            # 同步入参实例的内存态，避免调用方拿到 Phase 1 的旧 summary（重排前它还是旧值）
            volume.summary = current.summary
        return {'total_chapters': cursor - 1, 'rewritten': rewritten, 'skipped': skipped}

    @staticmethod
    def render_plan_markdown(plan):
        """把 plan 渲染为 Markdown 快照（`Volume.content`，供导出 / diff）

        快照由 `plan` 单向派生（R9：不开放独立写入路径），幕标题沿用
        `## 第X-Y章：主题` 形式，与段落组正则解析口径保持一致。

        `goal` / `conflict` / `arc` 是纯文本标量，内联渲染；`end_state` 契约是
        字符串数组（逐条可核验的事实），按父项 + 子项渲染，不把数组原样吐出来。
        """
        if not isinstance(plan, dict) or not plan:
            return ''
        lines = []
        volume_number = plan.get('volume_number')
        title = plan.get('title') or ''
        heading = f"第{volume_number}卷 {title}".strip() if volume_number else title
        if heading:
            lines.append(f'# {heading}')

        acts = [act for act in plan.get('acts') or [] if isinstance(act, dict)]
        starts = [a.get('start_chapter_number') for a in acts]
        ends = [a.get('end_chapter_number') for a in acts]
        if starts and ends and isinstance(starts[0], int) and isinstance(ends[-1], int):
            chapter_count = plan.get('chapter_count') or (ends[-1] - starts[0] + 1)
            lines.append(
                f'- 章节范围：第{starts[0]}章至第{ends[-1]}章（共{chapter_count}章）'
            )

        for label, key in (('核心目标', 'goal'), ('主要冲突', 'conflict'),
                           ('角色弧光', 'arc')):
            value = plan.get(key)
            if value:
                lines.append(f'- {label}：{value}')

        end_state = [fact for fact in plan.get('end_state') or [] if fact]
        if end_state:
            lines.append('- 卷末状态：')
            lines.extend(f'  - {fact}' for fact in end_state)

        turning_points = [p for p in plan.get('turning_points') or [] if p]
        if turning_points:
            lines.append('')
            lines.append('**卷级转折**：')
            lines.extend(f'- {point}' for point in turning_points)

        VolumeService._render_foreshadow_block(
            lines, '本卷埋设伏笔', plan.get('foreshadow_plant'), 'payoff'
        )
        VolumeService._render_foreshadow_block(
            lines, '本卷回收伏笔', plan.get('foreshadow_payoff'), 'planted'
        )

        for act in acts:
            start = act.get('start_chapter_number')
            end = act.get('end_chapter_number')
            act_title = act.get('title') or f"第{act.get('act_number')}幕"
            if isinstance(start, int) and isinstance(end, int):
                lines.append('')
                lines.append(f'## 第{start}-{end}章：{act_title}')
            else:
                lines.append('')
                lines.append(f'## {act_title}')
            summary = act.get('summary')
            if summary:
                lines.append('')
                lines.append(str(summary))

            key_events = [e for e in act.get('key_events') or [] if isinstance(e, dict)]
            if key_events:
                lines.append('')
                lines.append('**关键事件**：')
                for event in key_events:
                    chapters = event.get('chapters') or ''
                    prefix = f'第{chapters}章：' if chapters else ''
                    lines.append(f"- {prefix}{event.get('summary') or ''}")

            changes = [c for c in act.get('character_changes') or [] if isinstance(c, dict)]
            if changes:
                lines.append('')
                lines.append('**人物动态**：')
                for change in changes:
                    lines.append(f"- {change.get('name') or ''}：{change.get('change') or ''}")

            foreshadowing = [f for f in act.get('foreshadowing') or [] if isinstance(f, dict)]
            if foreshadowing:
                lines.append('')
                lines.append('**伏笔**：')
                for item in foreshadowing:
                    hint = item.get('payoff_hint') or ''
                    suffix = f'（{hint}）' if hint else ''
                    lines.append(f"- {item.get('content') or ''}{suffix}")

        return '\n'.join(lines).strip() + '\n'

    @staticmethod
    def _render_foreshadow_block(lines, label, items, counterpart_key):
        """渲染卷级伏笔清单（`foreshadow_plant` / `foreshadow_payoff`）"""
        rows = [item for item in items or [] if isinstance(item, dict)]
        if not rows:
            return
        lines.append('')
        lines.append(f'**{label}**：')
        for item in rows:
            volume_number = item.get(f'{counterpart_key}_volume')
            act_number = item.get(f'{counterpart_key}_act')
            where = ''
            if volume_number and act_number:
                where = f'（第{volume_number}卷第{act_number}幕）'
            elif volume_number:
                where = f'（第{volume_number}卷）'
            lines.append(f"- {item.get('content') or ''}{where}")

    @staticmethod
    def _title_without_suffix(title):
        """去掉卷名末尾的拆分后缀，得到「真名」（二次拆分时防止叠成「（上）（上）」）"""
        return _TITLE_SUFFIX_RE.sub('', title)

    @staticmethod
    def _compute_split_counts(total_chapters):
        """把 total_chapters 均分为尽量均衡的多个生成单元（仅 Stage 2 的均分兜底用）

        生成单元 = 一次「卷大纲（幕结构）」生成不会截断的体量（≤ MAX_CHAPTERS_PER_VOLUME）。
        份数取 `ceil(total / MAX)`，因 MIN 远小于 MAX，此时每份必 ≥ MIN
        （150 → 75+75；200 → 100+100；300 → 100+100+100）。

        **均分不是主路径**：按剧情断点非均分由 Stage 2 的 LLM 决定（可产出 120+30、80+70
        这类切法）。本方法只在 LLM 重试后仍不合规时兜底——此时没有剧情断点信息，只能均分。

        份数超过 MAX_SPLIT_PARTS（=3，即「（上）（中）（下）」）时返回 None。
        该分支在正常链路上**不可达**：> MAX_CHAPTERS_PER_STORY_ARC 章的卷已被
        `check_story_arc_limit` 提前拦下，故 `ceil(n/120) ≤ 3` 恒成立。保留它是因为
        删掉后 `_split_suffixes(4)` 会返回空列表、静默丢掉整卷，代价不对称。

        Returns:
            list[int] | None: 各份章节数（从前往后，余数摊给前面的卷）；
                超出故事弧容量时返回 None。
        """
        if total_chapters <= MAX_CHAPTERS_PER_VOLUME:
            return [total_chapters]
        parts = -(-total_chapters // MAX_CHAPTERS_PER_VOLUME)  # 向上取整
        if parts > MAX_SPLIT_PARTS:
            return None
        base, rem = divmod(total_chapters, parts)
        counts = [base + 1] * rem + [base] * (parts - rem)
        if min(counts) < MIN_CHAPTERS_PER_SPLIT_PART:  # pragma: no cover - 正常不可达
            logger.warning(
                f"[VOLUME-SPLIT] {total_chapters} 章均分为 {parts} 卷后不足下限"
                f"{MIN_CHAPTERS_PER_SPLIT_PART} 章：{counts}"
            )
        return counts

    @staticmethod
    def _split_suffixes(parts):
        """拆分卷名后缀：2 卷「上/下」，3 卷「上/中/下」

        仅支持这两种（对应单个故事弧最多三个生成单元）；其余份数不应走到这里
        （`_compute_split_counts` 已对 >3 份返回 None）。
        """
        return list(SPLIT_SUFFIXES.get(parts) or ())

    @staticmethod
    def _rebase_range_text(text, start_chapter, count):
        """按新的起始章号重写文本中的章节范围声明（无声明时原样返回）

        与 `_rebase_volume` 同为**唯一一套**范围改写口径（`_CHAPTER_RANGE_RE`），
        差别只在「**无声明不补写**」：DB 卷的 `summary` 可能本就是空串，凭空补一句
        「本卷涵盖第X章至第Y章」会把空摘要变成非空，属于非预期副作用。
        """
        if not text or count <= 0:
            return text
        end_chapter = start_chapter + count - 1
        return _CHAPTER_RANGE_RE.sub(
            f'第{start_chapter}章至第{end_chapter}章', text, count=1,
        )

    @staticmethod
    def _rebase_volume(vol, start_chapter):
        """复制卷规划，并按新的起始章号重写其章节范围声明

        全书章节为全局累计编号，任一卷被拆分都会使其后卷的区间整体位移，
        故拆卷时必须重算所有卷的范围声明（`validate_structure` 的编号连续性校验依赖它）。
        范围声明写回 `description` / `summary` 中原本出现该声明的位置；两处都没有时，
        在 `description` 头部补一条，避免丢失原有描述文本。
        """
        new_vol = dict(vol)
        count = int(new_vol.get('chapter_count') or 0)
        end_chapter = start_chapter + count - 1
        range_text = f'第{start_chapter}章至第{end_chapter}章'
        rewritten = False
        for field in ('description', 'summary'):
            text = new_vol.get(field) or ''
            if _CHAPTER_RANGE_RE.search(text):
                new_vol[field] = VolumeService._rebase_range_text(text, start_chapter, count)
                rewritten = True
        if not rewritten:
            base = new_vol.get('description') or new_vol.get('summary') or ''
            new_vol['description'] = f'本卷涵盖{range_text}。{base}' if base else f'本卷涵盖{range_text}。'
        return new_vol

    @staticmethod
    def check_story_arc_limit(volume_plan):
        """Stage 1 产物的硬校验：任一单卷超过单故事弧上限即不可继续

        超限说明该段剧情本身包含多个故事弧，必须由 AI 按剧情拆成多个**独立命名**的卷，
        而不是靠 Stage 2 给同一卷名硬加后缀（那只会得到一个没有独立故事弧的巨型卷）。
        所以在进入 Stage 2 **之前**直接拒绝，要求重新生成卷结构。

        Returns:
            str | None: 错误消息（含超限卷名与章数）；未超限返回 None。
        """
        oversized = [
            f"《{v.get('title') or '未命名'}》{int(v.get('chapter_count') or 0)}章"
            for v in volume_plan
            if int(v.get('chapter_count') or 0) > MAX_CHAPTERS_PER_STORY_ARC
        ]
        if not oversized:
            return None
        return (f"{'、'.join(oversized)}超过单卷上限{MAX_CHAPTERS_PER_STORY_ARC}章，"
                f"该段剧情包含多个故事弧，请重新生成卷结构")

    @staticmethod
    def oversized_volume_indexes(volume_plan):
        """需要走 Stage 2 拆分的卷下标（chapter_count 超过拆分阈值）"""
        return [
            idx for idx, v in enumerate(volume_plan)
            if int(v.get('chapter_count') or 0) > MAX_CHAPTERS_PER_VOLUME
        ]

    @staticmethod
    def _validated_split(pieces, original_count):
        """校验并归一化 LLM 给出的拆分方案（二层保险：post_validate 已过一次）

        返回子卷列表（只保留落库需要的四个字段）；缺失或不合规返回 None，
        由调用方走 `_fallback_split` 均分兜底。
        """
        if not validate_volume_split({'volumes': pieces}, original_count):
            return None
        return [
            {
                'title': piece['title'].strip(),
                'chapter_count': piece['chapter_count'],
                'description': piece.get('description') or '',
                'summary': piece.get('summary') or '',
            }
            for piece in pieces
        ]

    @staticmethod
    def _fallback_split(vol, count):
        """均分兜底（三层降级的第 2 层）：LLM 拆分不合规时按体量均分并加「（上）（中）（下）」"""
        counts = VolumeService._compute_split_counts(count)
        if counts is None:
            # 防御分支：> MAX_CHAPTERS_PER_STORY_ARC 章的卷已被 check_story_arc_limit
            # 在 Stage 2 之前拦下，正常不可达；真到了这里说明前缀校验被绕过，
            # 原样保留并告警，避免 _split_suffixes 返回空列表而静默丢掉整卷。
            logger.warning(
                f"[VOLUME-SPLIT] 卷《{vol.get('title')}》{count} 章超出单个故事弧容量"
                f"{MAX_CHAPTERS_PER_STORY_ARC} 章，不按后缀硬切，保留原样"
            )
            return None
        base_title = VolumeService._title_without_suffix(
            vol.get('title') or f'第{vol.get("volume_number") or "?"}卷'
        )
        pieces = []
        for suffix, sub_count in zip(VolumeService._split_suffixes(len(counts)), counts):
            piece = dict(vol)
            piece['title'] = f'{base_title}（{suffix}）'
            piece['chapter_count'] = sub_count
            pieces.append(piece)
        return pieces

    @staticmethod
    def split_oversized_volumes(volume_plan, splits=None):
        """把 chapter_count 超过拆分阈值的卷拆为多个生成单元，并重排全书章节编号（Stage 2）

        三层降级：
        1. **LLM 拆分（主）**：视图层逐卷调用 `volume_split` 场景，把校验通过的子卷列表
           经 `splits` 传入（键为 `volume_plan` 的下标）——按叙事断点切，允许非均分
           （120+30 / 80+70 / 100+50）；
        2. **代码均分兜底**：`splits` 缺该卷（LLM 重试后仍不合规）时，退化为
           `_compute_split_counts` 均分并加「（上）（中）（下）」后缀；
        3. **硬拒**：> `MAX_CHAPTERS_PER_STORY_ARC` 章的卷已由 `check_story_arc_limit`
           在调用本方法**之前**拦下，不会走到这里。

        章号重排始终是代码职责（`_rebase_volume` + 全局 cursor）：所有超限卷的拆分方案
        确定后**统一重排一次**，避免逐卷重排时游标错位。无超限卷时原样返回（不做任何
        改写，避免掩盖模型输出的真实编号问题）。

        Args:
            volume_plan: Stage 1 的卷规划
            splits: dict[int, list[dict]] | None，Stage 2 的 LLM 拆分方案

        Returns:
            (list[dict], list[dict]): (重排后的卷规划, 拆分记录)
                拆分记录形如 {'title': '北境争锋', 'chapter_count': 200, 'parts': [120, 80],
                              'titles': ['北境争锋（上）', '北境争锋（下）'], 'by': 'llm'}
        """
        splits = splits or {}
        if not VolumeService.oversized_volume_indexes(volume_plan):
            return volume_plan, []

        result = []
        reports = []
        cursor = 1  # 全书章节号游标（全局累计编号）
        for idx, vol in enumerate(volume_plan):
            count = int(vol.get('chapter_count') or 0)
            if count <= 0:
                # 章节数未设定，无法定位区间：原样保留（该卷由后续流程自行规划章数）
                result.append(dict(vol))
                continue

            pieces = None
            by = 'llm'
            if count > MAX_CHAPTERS_PER_VOLUME:
                pieces = VolumeService._validated_split(splits.get(idx), count)
                if pieces is None:
                    pieces = VolumeService._fallback_split(vol, count)
                    by = 'fallback'

            if pieces is None:
                result.append(VolumeService._rebase_volume(vol, cursor))
                cursor += count
                continue

            counts = []
            for piece in pieces:
                piece_count = int(piece.get('chapter_count') or 0)
                result.append(VolumeService._rebase_volume(piece, cursor))
                cursor += piece_count
                counts.append(piece_count)

            base_title = (VolumeService._title_without_suffix(vol.get('title') or '')
                          or vol.get('title') or '')
            reports.append({
                'title': base_title,
                'chapter_count': count,
                'parts': counts,
                'titles': [p.get('title') for p in pieces],
                'by': by,
            })
            logger.info(
                f"[VOLUME-SPLIT] 卷《{base_title}》{count} 章拆分为 {len(pieces)} 卷（{by}）：{counts}"
            )

        for idx, vol in enumerate(result, start=1):
            vol['volume_number'] = idx

        return result, reports

    @staticmethod
    def validate_structure(volumes):
        """
        Phase 3 结构校验
        返回 {'valid': bool, 'errors': list, 'warnings': list}
        """
        errors = []
        warnings = []

        if not volumes:
            errors.append('卷列表为空')
            return {'valid': False, 'errors': errors, 'warnings': warnings}

        # 检查必填字段
        for vol in volumes:
            vol_num = vol.get('volume_number', '?')
            if not vol.get('title'):
                errors.append(f'第{vol_num}卷缺少标题')
            if not vol.get('chapter_count') or vol.get('chapter_count', 0) <= 0:
                errors.append(f'第{vol_num}卷章节数无效')
            if not vol.get('content') and not vol.get('summary'):
                warnings.append(f'第{vol_num}卷缺少内容和摘要')

        # 卷标题格式检查（2-N汉字，无数字/章节号；允许「（上）（下）」等拆分后缀）
        for vol in volumes:
            title = vol.get('title', '')
            if title:
                if len(title) < 2 or len(title) > MAX_VOLUME_TITLE_LENGTH:
                    warnings.append(f'第{vol.get("volume_number")}卷标题长度异常：{title}（{len(title)}字）')
                if re.search(r'\d', title):
                    errors.append(f'第{vol.get("volume_number")}卷标题含数字：{title}')
                if re.search(r'[章回节]', title):
                    errors.append(f'第{vol.get("volume_number")}卷标题含"章/回/节"字：{title}')

        # 章节编号连续性检查
        sorted_volumes = sorted(volumes, key=lambda v: v.get('volume_number', 0))
        expected_start = 1
        for vol in sorted_volumes:
            vol_num = vol.get('volume_number', 0)
            chapter_count = vol.get('chapter_count', 0)
            description = vol.get('description', '') or vol.get('summary', '')

            # 从 description 中提取章节范围声明
            range_match = re.search(r'第(\d+)章.*?第(\d+)章', description)
            if range_match:
                start_ch = int(range_match.group(1))
                end_ch = int(range_match.group(2))
                if start_ch != expected_start:
                    errors.append(
                        f'第{vol_num}卷章节范围起始号不连续：'
                        f'期望第{expected_start}章，实际第{start_ch}章'
                    )
                expected_start = end_ch + 1
            elif chapter_count > 0:
                # 没有范围声明时，用 chapter_count 推算
                expected_start += chapter_count

        return {'valid': len(errors) == 0, 'errors': errors, 'warnings': warnings}

    @staticmethod
    def evaluate_quality(volumes, validation_result):
        """
        Phase 3 质量评分
        返回 {'score': int, 'dimensions': dict, 'suggestions': list}
        """
        score = 100
        dimensions = {}
        suggestions = []

        # 1. 结构完整性（40分）
        if not validation_result['valid']:
            error_penalty = min(40, len(validation_result['errors']) * 10)
            score -= error_penalty
            dimensions['structure'] = 40 - error_penalty
            suggestions.append(f'结构问题：修复 {len(validation_result["errors"])} 个错误')
        else:
            dimensions['structure'] = 40

        # 2. 内容丰富度（30分）
        empty_count = sum(1 for v in volumes if not v.get('content'))
        if empty_count > 0:
            penalty = min(30, empty_count * 10)
            score -= penalty
            dimensions['richness'] = 30 - penalty
            suggestions.append(f'内容缺失：{empty_count} 卷无大纲内容')
        else:
            # 检查内容长度
            short_count = sum(1 for v in volumes if len(v.get('content', '')) < 500)
            if short_count > 0:
                penalty = min(15, short_count * 5)
                score -= penalty
                dimensions['richness'] = 30 - penalty
                suggestions.append(f'内容偏短：{short_count} 卷大纲不足500字')
            else:
                dimensions['richness'] = 30

        # 3. 章节编号正确性（20分）
        if validation_result['errors']:
            chapter_errors = [e for e in validation_result['errors'] if '章节' in e or '编号' in e]
            if chapter_errors:
                penalty = min(20, len(chapter_errors) * 10)
                score -= penalty
                dimensions['chapter_numbering'] = 20 - penalty
                suggestions.append(f'章节编号：修复 {len(chapter_errors)} 个编号问题')
            else:
                dimensions['chapter_numbering'] = 20
        else:
            dimensions['chapter_numbering'] = 20

        # 4. 格式规范性（10分）
        format_issues = []
        for v in volumes:
            if v.get('title') and (len(v['title']) < 2 or len(v['title']) > MAX_VOLUME_TITLE_LENGTH):
                format_issues.append(f'第{v["volume_number"]}卷标题长度异常')
            if v.get('title') and re.search(r'\d', v['title']):
                format_issues.append(f'第{v["volume_number"]}卷标题含数字')
        if format_issues:
            penalty = min(10, len(format_issues) * 3)
            score -= penalty
            dimensions['format'] = 10 - penalty
            suggestions.append(f'格式问题：{len(format_issues)} 个')
        else:
            dimensions['format'] = 10

        return {
            'score': max(0, score),
            'dimensions': dimensions,
            'suggestions': suggestions,
        }

    @staticmethod
    def save_version_overwrite(volume_version, volumes_data):
        """覆盖保存卷版本（按 `id` upsert，保留锁定卷，未提交的卷视为删除）

        R-c：原实现「先 delete 未锁定卷、再 create」会触发 `ChapterList.volume` 的
        CASCADE 级联删章。改为按 `id` upsert——提交项含 `id` 且属于本卷版本时更新
        原记录（卷 `id` 稳定 → 章节保留），无 `id` 时新建。
        """
        if VolumeService.is_version_locked(volume_version.project, volume_version.version):
            return False, '该版本已锁定，无法修改。请使用"另存新版"。'

        existing_volumes = list(
            Volume.objects.filter(volume_version=volume_version).order_by('volume_number')
        )
        existing_by_id = {vol.pk: vol for vol in existing_volumes}
        locked_volumes = {
            vol.volume_number: vol for vol in existing_volumes if vol.is_locked
        }

        # 检查锁定卷是否被删除
        if locked_volumes:
            submitted_numbers = {v.get('volume_number') for v in volumes_data if v.get('volume_number')}
            missing_locked = set(locked_volumes.keys()) - submitted_numbers
            if missing_locked:
                locked_titles = [locked_volumes[n].title for n in sorted(missing_locked)]
                return False, f'已锁定的卷不可删除：{", ".join(locked_titles)}'

        # 本次未提交的卷视为删除，删除前过 P10 护栏（已生成章节则整体拒绝）
        submitted_ids = {
            v.get('id') for v in volumes_data
            if isinstance(v.get('id'), int) and v.get('id') in existing_by_id
        }
        to_delete = [
            vol for vol in existing_volumes
            if vol.pk not in submitted_ids and not vol.is_locked
        ]
        guard_error = VolumeService.check_volumes_deletable(to_delete)
        if guard_error:
            return False, guard_error

        # P3 正文保护（完全拒绝）：已有正文的卷章数已定稿，本次提交若改它的
        # `chapter_count` 则整版拒绝——章数是全局累计编号的基准，改了会让已写
        # 正文的章号与内容错位。未提交 `chapter_count` / 提交同值不算「改」。
        for vol_data in volumes_data:
            submitted_id = vol_data.get('id')
            target = existing_by_id.get(submitted_id) if isinstance(submitted_id, int) else None
            if target is None:
                continue
            chapter_count = vol_data.get('chapter_count')
            if chapter_count is None or chapter_count == target.chapter_count:
                continue
            count_error = VolumeService.check_chapter_count_changeable(target)
            if count_error:
                return False, count_error

        with transaction.atomic():
            # 1) 先删除未提交的卷，腾出它们占用的卷号
            for vol in to_delete:
                vol.delete()

            pending = []
            for vol_data in volumes_data:
                vol_number = vol_data.get('volume_number')
                if vol_number and vol_number in locked_volumes:
                    # 已锁定卷保留原记录，忽略提交内容
                    continue
                submitted_id = vol_data.get('id')
                target = existing_by_id.get(submitted_id) if isinstance(submitted_id, int) else None
                pending.append((target, vol_data))

            # 2) 待更新的卷先挪到负号临时卷号：前端「编号顺延」会让多个卷号互相占用，
            #    逐一写回最终值会在中途撞上 `unique_together(volume_version, volume_number)`
            for index, (target, _vol_data) in enumerate(pending, start=1):
                if target is not None:
                    Volume.objects.filter(pk=target.pk).update(volume_number=-index)

            # 3) 统一写回最终值（含新建卷）
            for target, vol_data in pending:
                if target is not None:
                    VolumeService.update_volume(target, vol_data)
                else:
                    VolumeService.create_volume(volume_version, vol_data)

        return True, None

    @staticmethod
    def toggle_version_lock(project, version):
        """切换版本锁定状态：全部锁定→全部解锁，否则→全部锁定"""
        volumes = VolumeService.get_version_volumes(project, version)
        if not volumes.exists():
            return None
        all_locked = all(v.is_locked for v in volumes)
        new_state = not all_locked
        volumes.update(is_locked=new_state)
        return new_state

    # ---------- 卷版本下游数据（继承 / 清理 / 恢复） ----------

    @staticmethod
    @transaction.atomic
    def inherit_downstream_data(target, source):
        """显式从源卷版本继承下游数据（懒复制，D5）

        只复制与「卷编排」无关的那部分下游数据——角色与时间线事件；
        轨迹由章节派生、章节属于各自版本，因此不复制（图谱侧由角色同步重建）。

        - 角色：同卷版本内同名唯一 → 已存在则跳过（幂等，可重复执行）
        - 时间线事件：`chapter` 指向源版本章节，跨版本无意义 → 置空；
          涉及人物按**姓名**映射到目标卷版本的角色

        返回统计字典 `{'characters': n, 'timeline_events': m}`。
        """
        from apps.characters.models import Character
        from apps.timeline.models import TimelineEvent
        from apps.knowledge.services import sync_character_index, sync_timeline_event_index

        source_chars = list(Character.objects.filter(volume_version=source, is_deleted=False))
        target_names = set(
            Character.objects.filter(volume_version=target).values_list('name', flat=True)
        )

        # 源角色 pk → 目标卷版本角色（用于时间线事件的涉及人物映射）
        name_map = {}
        created_chars = 0
        for src in source_chars:
            if src.name in target_names:
                name_map[src.pk] = Character.objects.filter(
                    volume_version=target, name=src.name
                ).first()
                continue
            new_char = Character.objects.create(
                project=target.project,
                volume_version=target,
                name=src.name,
                role_type=src.role_type,
                gender=src.gender,
                age=src.age,
                faction=src.faction,
                identity=src.identity,
                tagline=src.tagline,
                relationships=deepcopy(src.relationships or []),
                content=src.content,
                dynamic_states=deepcopy(src.dynamic_states or {}),
                source=src.source,
            )
            target_names.add(src.name)
            name_map[src.pk] = new_char
            created_chars += 1
            sync_character_index(new_char)

        source_events = TimelineEvent.objects.filter(
            volume_version=source, is_active=True
        ).prefetch_related('characters')
        existing_titles = set(
            TimelineEvent.objects.filter(volume_version=target).values_list('title', flat=True)
        )
        created_events = 0
        for ev in source_events:
            if ev.title in existing_titles:
                continue
            new_event = TimelineEvent.objects.create(
                project=target.project,
                volume_version=target,
                title=ev.title,
                description=ev.description,
                era_unit=ev.era_unit,
                start_year=ev.start_year,
                start_month=ev.start_month,
                end_year=ev.end_year,
                end_month=ev.end_month,
                is_active=ev.is_active,
                location=ev.location,
                event_type=ev.event_type,
                is_time_estimated=ev.is_time_estimated,
                # 来源章节属于源卷版本，跨版本引用无意义
                chapter=None,
            )
            mapped = [name_map[c.pk] for c in ev.characters.all() if name_map.get(c.pk)]
            if mapped:
                new_event.characters.set(mapped)
            created_events += 1
            existing_titles.add(ev.title)
            sync_timeline_event_index(new_event.pk)

        logger.info(
            f"[卷版本继承] v{source.version} → v{target.version}："
            f"角色 {created_chars} 个，时间线事件 {created_events} 条"
        )
        return {'characters': created_chars, 'timeline_events': created_events}

    @staticmethod
    def restore_version(project, version):
        """恢复被软删的卷版本（D8：数据保留、可恢复）

        唯一约束只约束未删版本，恢复前需确认同号版本未处于启用状态。
        返回 (volume_version, error_message)。
        """
        target = VolumeVersion.objects.filter(
            project=project, version=version, is_deleted=True
        ).first()
        if target is None:
            return None, '版本不存在或未被删除'
        if VolumeVersion.objects.filter(
            project=project, version=version, is_deleted=False
        ).exists():
            return None, '同号版本已启用，无法恢复'
        target.is_deleted = False
        target.save(update_fields=['is_deleted', 'updated_at'])
        return target, None
