"""角色业务服务层

从大纲抽取角色的**分片并行**实现：

- 大纲是自由 Markdown，按 `## 模块标题` 切块后均分成若干分片（有「## 第一卷…」时
  卷边界天然成为块边界），分片数上限 `MAX_SHARDS`；
- 每个分片**并行**调用 LLM，主生成器同一时刻只转发一个分片的流（不交错），
  该分片流完后切到下一个尚未结束的分片，直到全部完成；
- 每个分片结果按内容 hash 缓存，命中则不发 LLM 调用；
- 全部完成后合并去重，产出两类结果：
  - `candidates`：新角色（可创建）
  - `conflicts`：与大纲冲突、需要字段修正的**已有角色**（已有角色默认不返回）

为什么并行：单次调用输出体量 = 「14 段 Markdown 人设 × 全部角色」，角色一多必然
撞 SSE 的 600s 超时；并行只把墙钟时间从「各分片之和」降到「最大分片耗时」，
不改总量，但足以消除超时。
"""

import hashlib
import json
import math
import queue
import re
import threading
from contextlib import closing
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from loguru import logger

from agent.llm_client import ResponseFormat

from .constants import (
    CONFLICT_FIELD_LABELS,
    CONFLICT_UPDATE_FIELDS,
    MAX_EXISTING_IN_PROMPT,
    MAX_SHARDS,
    MIN_SHARD_CHARS,
    SHARD_CACHE_TTL,
    SHARD_CACHE_VERSION,
    TARGET_SHARD_CHARS,
)

#: Markdown 一到三级标题（大纲的模块边界）
_HEADING_RE = re.compile(r'(?m)^(#{1,3})\s+(.+?)\s*$')

#: 从 LLM 输出里抠 JSON 对象（契约见 `apps/characters/schemas.py`）
_CODE_BLOCK_RE = re.compile(r'```(?:json)?\s*\n?([\s\S]*?)\n?```')
_JSON_OBJECT_RE = re.compile(r'\{[\s\S]*\}')


# ==================== 分片 ====================


def _split_by_chars(text: str, count: int) -> List[str]:
    """无标题时按字符数等分"""
    size = math.ceil(len(text) / count)
    return [text[i:i + size] for i in range(0, len(text), size)]


def _split_blocks(text: str) -> List[Dict[str, Any]]:
    """按 Markdown 标题切成块；首个标题之前的引言并入首块"""
    matches = list(_HEADING_RE.finditer(text))
    blocks: List[Dict[str, Any]] = []

    if matches and matches[0].start() > 0:
        preamble = text[:matches[0].start()].strip()
        if preamble:
            blocks.append({'title': '', 'content': preamble})

    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        chunk = text[match.start():end].strip()
        if chunk:
            blocks.append({'title': match.group(2).strip(), 'content': chunk})
    return blocks


def split_outline_shards(content: str, max_shards: int = MAX_SHARDS,
                         target_chars: int = TARGET_SHARD_CHARS,
                         min_chars: int = MIN_SHARD_CHARS) -> List[Dict[str, Any]]:
    """把大纲正文切成若干分片

    Returns:
        `[{'index': 0, 'title': '## 主角完整人设', 'content': '...'}]`；
        内容为空返回 `[]`；短于 `min_chars` 返回单分片（与改造前行为一致）。
    """
    text = (content or '').strip()
    if not text:
        return []

    total = len(text)
    if total <= min_chars:
        return [{'index': 0, 'title': '', 'content': text}]

    count = min(max_shards, max(1, math.ceil(total / target_chars)))
    if count <= 1:
        return [{'index': 0, 'title': '', 'content': text}]

    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        parts = [{'index': i, 'title': '', 'content': piece}
                 for i, piece in enumerate(_split_by_chars(text, count)) if piece.strip()]
        return parts

    # 贪心：块累计到接近「每片目标字数」且尚未用满分片数时收一片。
    # 单个块自身超过目标字数时独占一片（块是不可再分的语义单元）。
    blocks = _split_blocks(text)
    target = total / count
    shards: List[Dict[str, Any]] = []
    current: List[Dict[str, Any]] = []
    current_len = 0

    for block in blocks:
        if current and current_len + len(block['content']) > target and len(shards) < count - 1:
            shards.append({
                'index': len(shards),
                'title': current[0]['title'],
                'content': '\n\n'.join(b['content'] for b in current),
            })
            current, current_len = [], 0
        current.append(block)
        current_len += len(block['content'])

    if current:
        shards.append({
            'index': len(shards),
            'title': current[0]['title'],
            'content': '\n\n'.join(b['content'] for b in current),
        })

    return shards


# ==================== 已有角色上下文 ====================


def build_existing_characters_block(characters: Iterable[Any],
                                    limit: int = MAX_EXISTING_IN_PROMPT) -> str:
    """渲染提示词里的「当前已有角色列表」

    该块位于 **system** 提示词、各分片完全一致，可直接命中厂商前缀缓存，
    因此放明细字段不会按分片数放大成本。上限 `limit` 防止角色库过大。
    """
    lines = []
    for c in list(characters)[:limit]:
        lines.append(
            f"- {c.name}｜定位：{c.role_type or '未知'}｜性别：{c.gender or '未知'}"
            f"｜年龄：{c.age if c.age else '未知'}｜身份：{c.identity or '无'}｜势力：{c.faction or '无'}"
        )
    return '\n'.join(lines) or '暂无已有角色'


def build_existing_map(characters: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """已有角色的字段现值快照，用于冲突项展示「旧值 → 新值」"""
    return {
        c.name: {field: getattr(c, field, None) for field in CONFLICT_UPDATE_FIELDS}
        for c in characters
    }


# ==================== 解析 ====================


def _normalize_changes(raw: Any) -> Dict[str, Any]:
    """冲突改动过白名单并落成 `{field: value}`

    入参是契约里的 `[{field, value}]`（见 `apps/characters/schemas.py`）：
    `field` 已被 schema 用枚举约束，这里再过一次白名单兜底。

    `content` / `relationships` 一律剔除：前者含「经历」（逐章累积），
    全量覆盖会冲掉已积累内容；后者是双向的，单向覆盖会破坏自洽。
    """
    if not isinstance(raw, list):
        return {}
    changes: Dict[str, Any] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        field = item.get('field')
        if field not in CONFLICT_UPDATE_FIELDS:
            continue
        value = item.get('value')
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip()
            if not value:
                continue
        changes[field] = value
    return changes


def parse_shard_output(llm_content: str,
                       existing_names: Optional[Iterable[str]] = None
                       ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """解析单个分片的 LLM 输出，产出 (新角色, 冲突项)

    契约（见 `apps/characters/schemas.py`）：
    `{"characters": [角色对象...], "conflicts": [{name, reason, changes}...]}`

    - `characters` 中 name 已在已有角色中则丢弃（已有角色默认不返回，
      其冲突由 `conflicts` 承载）
    - `conflicts[].changes` 由 `[{field, value}]` 落成 `{field: value}` 并过白名单
    """
    existing_set = set(existing_names or [])
    text = llm_content or ''

    code_block = _CODE_BLOCK_RE.search(text)
    if code_block:
        text = code_block.group(1)

    object_match = _JSON_OBJECT_RE.search(text)
    if not object_match:
        logger.warning(f'[character_extract] LLM 输出中未找到 JSON 对象, 前200字: {text[:200]}')
        return [], []

    try:
        parsed = json.loads(object_match.group(0))
    except json.JSONDecodeError as e:
        logger.warning(f'[character_extract] JSON 解析失败: {e}, 前200字: {object_match.group(0)[:200]}')
        return [], []

    if not isinstance(parsed, dict):
        return [], []

    candidates: List[Dict[str, Any]] = []
    conflicts: List[Dict[str, Any]] = []

    for item in parsed.get('characters') or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        if not name or name in existing_set:
            continue
        item['name'] = name
        candidates.append(item)

    for item in parsed.get('conflicts') or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        if not name:
            continue
        reason = str(item.get('reason') or '').strip()
        changes = _normalize_changes(item.get('changes'))
        if not changes and not reason:
            continue
        conflicts.append({'name': name, 'reason': reason, 'changes': changes})

    return candidates, conflicts


def _same_value(old: Any, new: Any) -> bool:
    """宽松比较：`None`/空串等价，其余按字符串比较（兼容 age 的 int/str 差异）"""
    def _norm(value):
        if value is None:
            return ''
        return str(value).strip()

    return _norm(old) == _norm(new)


def merge_shard_results(shard_results: Dict[int, Dict[str, Any]],
                        existing_names: Iterable[str],
                        existing_map: Dict[str, Dict[str, Any]]
                        ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """合并各分片结果：新角色去重、冲突取并集，并与 DB 现值比对

    `old` 值的比对刻意放在**合并阶段**（缓存之后）：缓存按分片内容 hash 命中，
    与角色是否已被修正无关；若把「与现值相同则剔除」放在解析阶段，用户修正后
    再跑一次会从缓存里捞出已经不成立的冲突。
    """
    existing_set = set(existing_names or [])

    merged: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for idx in sorted(shard_results):
        for cand in shard_results[idx].get('candidates') or []:
            name = str(cand.get('name') or '').strip()
            if not name or name in existing_set:
                continue
            cand['name'] = name
            previous = merged.get(name)
            if previous is None:
                merged[name] = cand
                order.append(name)
                continue
            # 跨分片同名：保留 content 更长的那个，空标量字段用另一个回填
            if len(cand.get('content') or '') > len(previous.get('content') or ''):
                keep, other = cand, previous
            else:
                keep, other = previous, cand
            for key, value in other.items():
                if not keep.get(key) and value:
                    keep[key] = value
            merged[name] = keep

    candidates = []
    for name in order:
        cand = merged[name]
        # `is_new` 统一在此重算：缓存里不存该标记，避免名字集合变化导致缓存失效
        cand['is_new'] = True
        candidates.append(cand)

    conflict_map: Dict[str, Dict[str, Any]] = {}
    for idx in sorted(shard_results):
        for conflict in shard_results[idx].get('conflicts') or []:
            name = str(conflict.get('name') or '').strip()
            # 只认已有角色的冲突；对不存在角色的「冲突」是幻觉，丢弃
            if not name or name not in existing_set:
                continue
            target = conflict_map.setdefault(name, {'name': name, 'reason': '', 'changes': {}})
            if conflict.get('reason') and not target['reason']:
                target['reason'] = conflict['reason']
            for field, value in (conflict.get('changes') or {}).items():
                target['changes'].setdefault(field, value)

    conflicts = []
    for name, conflict in conflict_map.items():
        current = existing_map.get(name) or {}
        changes = []
        for field, new_value in conflict['changes'].items():
            old_value = current.get(field)
            if _same_value(old_value, new_value):
                continue
            changes.append({
                'field': field,
                'label': CONFLICT_FIELD_LABELS.get(field, field),
                'old': '' if old_value is None else old_value,
                'new': new_value,
            })
        # 提过改动但改动已全部与现值一致 → 冲突已被修正（多为缓存重跑），不再展示；
        # 从未提改动的（reason-only，如大纲中角色已身亡）照旧保留
        if conflict['changes'] and not changes:
            continue
        # 无改动且无说明 → 没有可展示的内容
        if not changes and not conflict['reason']:
            continue
        conflicts.append({'name': name, 'reason': conflict['reason'], 'changes': changes})

    return candidates, conflicts


# ==================== 并行抽取 ====================


def _shard_cache_key(project_id: Any, shard_text: str) -> str:
    digest = hashlib.sha256(shard_text.encode('utf-8')).hexdigest()[:16]
    return f'char_extract:shard:{SHARD_CACHE_VERSION}:{project_id}:{digest}'


def _run_shard(index: int, messages: List[Any], client: Any, project_id: Any,
               shard_text: str, existing_names: List[str], out: 'queue.Queue',
               cancel_event: threading.Event) -> None:
    """单个分片的 worker（跑在独立线程里）

    - 自行 `close_old_connections`：worker 线程不属于请求线程的连接生命周期
    - 缓存命中直接复用，不发 LLM 调用
    - 无论成败都投递 `done` 哨兵，保证主循环不会永久阻塞
    """
    from django.core.cache import cache
    from django.db import close_old_connections

    close_old_connections()
    try:
        key = _shard_cache_key(project_id, shard_text)
        cached = cache.get(key)
        if cached is not None:
            out.put(('cached', cached))
            return

        raw = ''
        # closing 保证提前退出时关闭底层 LLM 流（生成器的 finally 里会记录 token）
        with closing(client.stream(messages, ResponseFormat.JSON)) as stream:
            for item in stream:
                if cancel_event.is_set():
                    break
                # chunk 与终态都带累积原文，中途中断时仍能拿到已产出的文本
                if item.raw_content:
                    raw = item.raw_content
                if item.type == 'chunk' and item.data:
                    out.put(('chunk', item.data))

        candidates, conflicts = parse_shard_output(raw, existing_names)
        result = {'candidates': candidates, 'conflicts': conflicts}
        cache.set(key, result, SHARD_CACHE_TTL)
        out.put(('result', result))
    except Exception as e:  # pragma: no cover - 单分片失败不阻断其余分片
        logger.warning(f'[character_extract] 第 {index + 1} 个分片失败: {e}')
        out.put(('error', f'第 {index + 1} 个分片分析失败'))
    finally:
        out.put(('done', None))
        close_old_connections()


def extract_characters_sharded(*, shards: List[Dict[str, Any]],
                               messages_per_shard: List[List[Any]],
                               clients: List[Any],
                               existing_names: List[str],
                               existing_map: Dict[str, Dict[str, Any]],
                               project_id: Any,
                               stop_event: Optional[threading.Event] = None
                               ) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """分片并行抽取角色，逐个 yield `(事件类型, 载荷)`

    事件类型与 `sse_event` 对齐，由视图层负责格式化为 SSE 帧：

    - `status`：分片进度（含缓存命中提示）
    - `chunk`：**当前分片**的流式增量；分片切换时先下发一条分隔文本
    - `complete`：`candidates` / `conflicts` / `existing_characters` /
      `existing_total` / `new_count` / `conflict_count`（+ 有失败分片时的 `shard_errors`）
    - `error`：全部分片均未产出可用结果

    Args:
        stop_event: 与 `sse_response` 共享的中断事件。主循环阻塞在分片队列上，
            若不共享该事件，超时后无从感知、无法在静默期主动跳出。
    """
    stop_event = stop_event if stop_event is not None else threading.Event()
    total = len(shards)
    if total == 0:
        yield ('error', {'message': '大纲内容为空，无法提取角色'})
        return

    cancel_event = threading.Event()
    queues: List['queue.Queue'] = [queue.Queue() for _ in range(total)]
    threads = []
    for index, shard in enumerate(shards):
        thread = threading.Thread(
            target=_run_shard,
            args=(index, messages_per_shard[index], clients[index], project_id,
                  shard['content'], existing_names, queues[index], cancel_event),
            daemon=True,
            name=f'char-extract-shard-{index}',
        )
        thread.start()
        threads.append(thread)

    results: Dict[int, Dict[str, Any]] = {}
    shard_errors: List[str] = []

    try:
        if total > 1:
            yield ('status', {'message': f'已并行启动 {total} 个分片分析…'})

        pending = list(range(total))
        while pending:
            if stop_event.is_set():
                return
            index = pending.pop(0)
            if total > 1:
                yield ('status', {'message': f'正在接收第 {index + 1}/{total} 个分片的输出…'})
                if index > 0:
                    # 分隔符走普通 chunk，前端无需为它加逻辑
                    yield ('chunk', {'content': f'\n\n──── 分片 {index + 1}/{total} ────\n\n'})

            while True:
                if stop_event.is_set():
                    return
                try:
                    kind, payload = queues[index].get(timeout=1)
                except queue.Empty:
                    continue

                if kind == 'done':
                    break
                if kind == 'chunk':
                    yield ('chunk', {'content': payload, 'shard': index})
                elif kind in ('result', 'cached'):
                    results[index] = payload
                    if kind == 'cached':
                        yield ('status', {'message': f'第 {index + 1}/{total} 个分片命中缓存，已复用'})
                elif kind == 'error':
                    shard_errors.append(payload)

        if not results:
            yield ('error', {'message': '从大纲提取角色失败，请重试'})
            return

        candidates, conflicts = merge_shard_results(results, existing_names, existing_map)
        payload: Dict[str, Any] = {
            'candidates': candidates,
            'conflicts': conflicts,
            'existing_characters': existing_names,
            'existing_total': len(existing_names),
            'new_count': len(candidates),
            'conflict_count': len(conflicts),
        }
        if shard_errors:
            # 不静默吞掉部分失败：让前端能提示「有分片未完成」
            payload['shard_errors'] = shard_errors
        yield ('complete', payload)
    finally:
        # 中断/异常时让仍在跑的 worker 尽早收手（在 chunk 循环里轮询该事件）
        cancel_event.set()