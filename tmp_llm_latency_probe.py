"""临时探针：量化 LLM 首帧延迟（TTFT）与总时长，分离「输入体积」与「思考模式」两个变量。

用法：
    docker compose exec -T django python tmp_llm_latency_probe.py [场景]
结果仅打印到 stdout，不写库（log_usage=False）。
"""
import os
import sys
import time

import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'novel_agent.settings')
django.setup()  # noqa: E402

from agent.llm_client import ResponseFormat, get_llm_client  # noqa: E402
from apps.project.models import ProjectList  # noqa: E402
from apps.user.models import User  # noqa: E402

SCENE = sys.argv[1] if len(sys.argv) > 1 else 'outline_build'

PAD = (
    '世界观设定：本世界存在九品修行体系，灵气自天穹倾泻而下，凡人与修士共居一城。'
    '主角出身寒微，靠一枚残破古玉踏上修行路，其间经历宗门倾轧、家族恩怨、王朝更替。'
)

USER_PROMPT = '请先用一句话说明你已理解上述设定，然后再用三句话概括这个世界的时间线特征。'


def make_messages(chars: int):
    """构造总长约为 chars 字符的 system 提示词"""
    body = ''
    while len(body) < max(0, chars - len(body)):
        body += PAD
    system = f'你是一名小说大纲架构师。以下是为本次任务提供的背景材料：\n{body}\n请严格按用户要求作答。'
    return [('system', system), ('user', USER_PROMPT)]


def run(label: str, chars: int, thinking, max_tokens: int = 2048, timeout: int = 600):
    user = User.objects.filter(username=os.getenv('TEST_ACCOUNT_USERNAME', 'browser_verify')).first()
    if user is None:
        print('测试账号不存在，无法运行探针')
        return
    project = ProjectList.objects.filter(user=user).order_by('id').first()

    client = get_llm_client(
        user=user, scene=SCENE, project=project,
        response_format=ResponseFormat.TEXT, log_usage=False,
        thinking=thinking, max_tokens=max_tokens, timeout=timeout,
    )
    messages = make_messages(chars)
    input_chars = sum(len(m[1]) for m in messages)

    t0 = time.time()
    first_chunk = None
    first_content = None
    chunks = 0
    reasoning_chars = 0
    content_chars = 0
    usage = None
    finish = None
    gaps = []
    last_t = t0
    try:
        for item in client.stream(messages):
            now = time.time()
            if item.type != 'chunk':
                usage = item.usage
                finish = item.finish_reason
                continue
            chunks += 1
            if first_chunk is None:
                first_chunk = now - t0
            # 推理增量：raw_content 为空（parts 尚未累积）；正文增量：raw_content 非空
            if not item.raw_content:
                reasoning_chars += len(item.data or '')
            else:
                content_chars += len(item.data or '')
                if first_content is None:
                    first_content = now - t0
            if len(gaps) < 5 and now - last_t > 1.0:
                gaps.append(round(now - last_t, 1))
            last_t = now
    except Exception as e:
        print(f'[{label}] 异常: {type(e).__name__}: {e}')
        return

    total = time.time() - t0
    out_tokens = (usage or {}).get('output_tokens', 0)
    rate = (content_chars / total) if total else 0
    print(
        f'[{label}] in_chars={input_chars} thinking={thinking} model={client.model}\n'
        f'    TTFT(任意增量)={_fmt(first_chunk)} 首帧正文={_fmt(first_content)} '
        f'总时长={total:.1f}s chunks={chunks}\n'
        f'    推理字符={reasoning_chars} 正文字符={content_chars} out_tokens={out_tokens} '
        f'finish={finish} 平均正文速率={rate:.0f} 字符/s\n'
        f'    前几次 >1s 静默间隔={gaps}'
    )


def _fmt(value):
    return '未出现' if value is None else f'{value:.1f}s'


if __name__ == '__main__':
    run('小输入-关思考', 2000, 'none')
    run('大输入-关思考', 60000, 'none')
    run('小输入-开思考', 2000, 'medium')
    run('大输入-开思考', 60000, 'medium')
