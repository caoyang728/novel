"""临时探针 2：复刻大纲对话的真实链路（system prompt + json_schema + stream_structured + llm_sse_response），
按事件时间线打印「首帧内容 / ping / complete」的时间分布，用于判断慢在 LLM 还是应用侧。

用法：
    docker compose exec -T django python tmp_outline_stream_probe.py <project_id> [thinking] [budget_s]
"""
import json
import os
import sys
import time

import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'novel_agent.settings')
django.setup()  # noqa: E402

from agent.llm_client import ResponseFormat, get_llm_client  # noqa: E402
from agent.llm_sse import llm_sse_response  # noqa: E402
from apps.outline.models import Outline, OutlineChatHistory  # noqa: E402
from apps.outline.prompts import OUTLINE_BUILD_USER_PROMPT, build_outline_system_prompt  # noqa: E402
from apps.outline.schemas import OUTLINE_BUILD_SCHEMA  # noqa: E402
from apps.project.models import ProjectList  # noqa: E402
from apps.project.utils import build_length_target_hint, validate_patch_data  # noqa: E402
from utils.helpers import format_characters_context, format_worldview_context  # noqa: E402

PROJECT_ID = int(sys.argv[1])
THINKING = sys.argv[2] if len(sys.argv) > 2 else 'medium'
BUDGET = float(sys.argv[3]) if len(sys.argv) > 3 else 300.0
MODE = sys.argv[4] if len(sys.argv) > 4 else 'sse'  # sse=走完整 SSE 工厂；raw=绕过剥离器直连 stream_structured


def build():
    project = ProjectList.objects.get(pk=PROJECT_ID)
    outline = Outline.objects.filter(project=project, version=0, is_deleted=False).first()
    if outline is None:
        outline = Outline.objects.filter(project=project, is_deleted=False).order_by('id').first()
    worldview = outline.worldview if outline else None
    base_content = (outline.content if outline else '') or ''

    history_rows = list(
        OutlineChatHistory.objects.filter(outline=outline).order_by('-id')[:12]
    ) if outline else []
    history_rows.reverse()
    history_messages = [{'role': r.role, 'content': r.content} for r in history_rows]
    user_input = '请继续完善大纲。'

    worldview_context = format_worldview_context(project, worldview)
    characters_context = format_characters_context(project)
    system_prompt = build_outline_system_prompt(
        genre=project.genre or 'general',
        worldview_context=worldview_context,
        characters_context=characters_context,
        current_outline=base_content,
        novel_name=project.title,
        length_target=build_length_target_hint(
            project.planned_words, project.min_words_per_chapter, ask_when_missing=True,
        ),
    )
    messages = [('system', system_prompt)]
    for msg in history_messages:
        if msg['role'] in ('user', 'assistant') and msg['content']:
            messages.append((msg['role'], msg['content']))
    messages.append(('user', OUTLINE_BUILD_USER_PROMPT.format(user_input=user_input)))

    total = sum(len(m[1]) for m in messages)
    print(f'[输入] project={PROJECT_ID} genre={project.genre} messages={len(messages)} '
          f'history={len(history_messages)} worldview_len={len(worldview_context)} '
          f'characters_len={len(characters_context)} current_outline_len={len(base_content)} '
          f'system_len={len(system_prompt)} total_chars={total}')
    return project, messages


def run_raw(client, messages):
    """绕过 SSE 剥离器，直连 stream_structured，区分「推理增量」与「正文增量」的时间线"""
    t0 = time.time()
    counts = {}
    reasoning_chars = 0
    content_chars = 0
    first = {}
    timeline = []
    last_t = t0
    try:
        for item in client.stream_structured(
            messages, post_validate=validate_patch_data,
            preferred_keys=('patch_list',), max_rounds=3,
        ):
            now = time.time()
            etype = item.type
            counts[etype] = counts.get(etype, 0) + 1
            if etype not in first:
                first[etype] = now - t0
                timeline.append(f'{now - t0:6.1f}s 首现 {etype}')
            if etype == 'chunk':
                if item.raw_content:
                    content_chars += len(item.data or '')
                else:
                    reasoning_chars += len(item.data or '')
            gap = now - last_t
            if gap > 3.0:
                timeline.append(f'{now - t0:6.1f}s 静默 {gap:.1f}s 后收到 {etype}')
            last_t = now
            if etype in ('json', 'text'):
                timeline.append(f'{now - t0:6.1f}s 最终结果 type={etype} '
                                f'keys={list(item.data)[:8] if isinstance(item.data, dict) else "-"}')
            if time.time() - t0 > BUDGET:
                timeline.append(f'--- 超过预算 {BUDGET}s，主动断开 ---')
                break
    except Exception as e:
        timeline.append(f'异常 {type(e).__name__}: {e}')

    total = time.time() - t0
    print(f'[结果] 总时长={total:.1f}s 事件统计={counts}')
    print(f'[首现] ' + '  '.join(f'{k}={v:.1f}s' for k, v in sorted(first.items(), key=lambda kv: kv[1])))
    print(f'[内容] 推理字符={reasoning_chars} 正文字符={content_chars}')
    print('[时间线]')
    for row in timeline:
        print('   ' + row)


def main():
    project, messages = build()
    overrides = {} if THINKING == 'default' else {'thinking': THINKING}
    client = get_llm_client(
        user=project.user, scene='outline_build', project=project,
        response_format=ResponseFormat.JSON, json_schema=OUTLINE_BUILD_SCHEMA,
        log_usage=False, **overrides,
    )
    print(f'[配置] model={client.model} thinking={client.thinking} timeout={client.timeout} '
          f'max_tokens={client.config.params.get("max_tokens")} mode={MODE}')

    if MODE == 'raw':
        run_raw(client, messages)
        return

    response = llm_sse_response(
        client, messages=messages, structured=True,
        structured_kwargs={
            'post_validate': validate_patch_data,
            'preferred_keys': ('patch_list',),
            'max_rounds': 3,
        },
        timeout=600, error_msg='大纲生成失败，请重试',
    )

    t0 = time.time()
    first = {}
    counts = {}
    chunk_chars = 0
    timeline = []
    last_t = t0
    max_gap = 0.0
    try:
        for raw in response.streaming_content:
            now = time.time()
            text = raw.decode() if isinstance(raw, bytes) else raw
            for line in text.splitlines():
                if not line.startswith('data: '):
                    continue
                try:
                    evt = json.loads(line[6:])
                except Exception:
                    continue
                etype = evt.get('type', '?')
                counts[etype] = counts.get(etype, 0) + 1
                if etype not in first:
                    first[etype] = now - t0
                if etype == 'chunk':
                    chunk_chars += len(evt.get('content') or '')
                gap = now - last_t
                if etype != 'ping' and gap > 1.0 and len(timeline) < 40:
                    timeline.append(f'{gap:6.1f}s 静默后收到 {etype}')
                if etype != 'ping':
                    max_gap = max(max_gap, gap)
                last_t = now
                if etype == 'complete':
                    preview = json.dumps(evt, ensure_ascii=False)[:200]
                    timeline.append(f'complete: {preview}')
                if etype == 'error':
                    timeline.append(f'error: {evt.get("message")}')
            if time.time() - t0 > BUDGET:
                timeline.append(f'--- 超过预算 {BUDGET}s，主动断开 ---')
                break
    except Exception as e:
        timeline.append(f'异常 {type(e).__name__}: {e}')
    finally:
        try:
            response.close()
        except Exception:
            pass

    total = time.time() - t0
    print(f'[结果] 总时长={total:.1f}s 事件统计={counts}')
    print(f'[首现] ' + '  '.join(f'{k}={v:.1f}s' for k, v in sorted(first.items(), key=lambda kv: kv[1])))
    print(f'[内容] chunk 累计字符={chunk_chars} 最大非 ping 间隔={max_gap:.1f}s')
    print('[时间线]')
    for row in timeline:
        print('   ' + row)


if __name__ == '__main__':
    main()
