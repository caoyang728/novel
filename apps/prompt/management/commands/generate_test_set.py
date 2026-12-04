"""为每个提示词生成初版测试集（每个 key 5 个样例）

用法：
    docker compose exec django python manage.py generate_test_set --user=1

说明：
- 使用 AI（DeepSeek）为每个提示词的变量生成 5 个真实的测试输入
- 已存在的样例不会重复生成（按 key + label 去重）
- 生成后可在前端「测试集管理」弹窗中查看和编辑
"""
import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from loguru import logger

User = get_user_model()


# ── 各场景的 AI 生成提示词 ────────────────────────────────────────

GENERATION_PROMPT_TEMPLATE = '''你是一个测试数据生成器。请为以下提示词生成 {count} 个真实的测试输入样例。

提示词信息：
- key: {key}
- 名称: {name}
- 描述: {description}
- 变量列表:
{variables_desc}

要求：
1. 每个样例的变量值必须是真实的、可用于测试的文本
2. 样例之间应有差异（不同风格、不同长度、不同场景）
3. 变量值的长度和复杂度应与实际使用场景匹配

输出格式（严格 JSON 数组，每个元素包含 label 和 input_variables）：
```json
[
  {{
    "label": "样例标题（简短描述）",
    "input_variables": {{
      "变量名1": "变量值1",
      "变量名2": "变量值2"
    }}
  }}
]
```

只输出 JSON 数组，不要输出其他内容。'''


class Command(BaseCommand):
    help = '为每个提示词生成初版测试集'

    def add_arguments(self, parser):
        parser.add_argument(
            '--user', type=int, required=True,
            help='用于调用 LLM 的用户 ID',
        )
        parser.add_argument(
            '--count', type=int, default=5,
            help='每个 key 生成的样例数量（默认 5）',
        )
        parser.add_argument(
            '--key', type=str, default=None,
            help='只处理指定的 key（可选）',
        )

    def handle(self, *args, **options):
        from apps.prompt.models import PromptTestSample
        from apps.prompt.registry import PROMPT_REGISTRY
        from agent.llm_client import get_llm_client

        user = User.objects.filter(pk=options['user']).first()
        if not user:
            self.stderr.write(self.style.ERROR(f'用户不存在：{options["user"]}'))
            return

        count = options['count']
        target_key = options.get('key')

        # 筛选要处理的 key
        keys = [target_key] if target_key else list(PROMPT_REGISTRY.keys())
        total = len(keys)

        self.stdout.write(f'开始为 {total} 个提示词生成测试集（每个 {count} 个样例）')

        # 获取 LLM 客户端
        try:
            client = get_llm_client(user=user, scene='default')
        except Exception as e:
            self.stderr.write(self.style.ERROR(f'无法获取 LLM 客户端：{e}'))
            return

        created_count = 0
        skipped_count = 0
        error_count = 0

        for idx, key in enumerate(keys, 1):
            if key not in PROMPT_REGISTRY:
                self.stderr.write(f'[{idx}/{total}] key 不在注册表中，跳过：{key}')
                skipped_count += 1
                continue

            definition = PROMPT_REGISTRY[key]

            # 检查是否已有足够样例
            existing = PromptTestSample.objects.filter(key=key).count()
            if existing >= count:
                self.stdout.write(f'[{idx}/{total}] {key} 已有 {existing} 个样例，跳过')
                skipped_count += 1
                continue

            self.stdout.write(f'[{idx}/{total}] 正在生成 {key} ({definition.name})...')

            # 构建变量描述
            variables_desc = ''
            for var in definition.variables:
                sample_text = f'（示例：{var.sample}）' if var.sample else ''
                variables_desc += f'  - {var.name} ({var.label}): {var.description}{sample_text}\n'

            # 构建提示词
            prompt = GENERATION_PROMPT_TEMPLATE.format(
                count=count,
                key=key,
                name=definition.name,
                description=definition.description,
                variables_desc=variables_desc or '（无变量）',
            )

            try:
                # 调用 LLM 生成测试样例
                messages = [('system', '你是测试数据生成器，只输出 JSON。'), ('user', prompt)]
                try:
                    resp = client.invoke(messages, response_format='json')
                except AttributeError:
                    resp = client.invoke(messages)

                raw = resp.data if hasattr(resp, 'data') else resp.raw_content
                if isinstance(raw, str):
                    raw = json.loads(raw)

                # 解析 JSON 数组
                if isinstance(raw, list):
                    samples = raw
                elif isinstance(raw, dict) and 'samples' in raw:
                    samples = raw['samples']
                elif isinstance(raw, dict) and 'test_cases' in raw:
                    samples = raw['test_cases']
                else:
                    # 尝试从字符串中提取 JSON
                    import re
                    match = re.search(r'\[.*\]', str(raw), re.DOTALL)
                    if match:
                        samples = json.loads(match.group())
                    else:
                        raise ValueError(f'无法解析 LLM 输出：{str(raw)[:200]}')

                # 写入数据库
                for sample in samples[:count]:
                    label = sample.get('label', f'样例 {created_count + 1}')
                    input_vars = sample.get('input_variables', sample.get('variables', {}))

                    # 确保 input_variables 是 dict
                    if not isinstance(input_vars, dict):
                        input_vars = {}

                    # 去重检查
                    if PromptTestSample.objects.filter(key=key, label=label).exists():
                        continue

                    PromptTestSample.objects.create(
                        key=key,
                        label=label,
                        input_variables=input_vars,
                    )
                    created_count += 1

                self.stdout.write(self.style.SUCCESS(f'  生成 {len(samples[:count])} 个样例'))

            except Exception as e:
                logger.error(f'生成 {key} 测试样例失败：{e}')
                self.stderr.write(self.style.ERROR(f'  失败：{e}'))
                error_count += 1

        # 汇总
        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'完成：创建 {created_count} 个样例，跳过 {skipped_count} 个 key，失败 {error_count} 个'
        ))
