"""提示词渲染

核心约束：
- **不使用 `str.format`**：字面花括号（示例 JSON、中文说明）会触发 `KeyError`；
- **单趟扫描**，`{{` → `{`、`}}` → `}`（还原转义，语义对齐 `str.format`）；
- `{name}` 只在「已声明 **且** 已提供值」时替换，否则保留原文并汇总一条 warning；
- 其余字面花括号原样保留、**不告警**。

为什么需要还原 `{{`：`note.polish` 的 user 模板含 `{{"title": ...}}`，
它同时被 `str.format` 与 LangChain 消费（会把 `{{` 还原为 `{`）。
若本函数不还原，「试渲染」预览与真实生成就会不一致。
"""
from loguru import logger

from apps.prompt.validation import PLACEHOLDER_RE


def render_prompt(template: str, variables: dict, declared: tuple) -> str:
    """渲染模板

    Args:
        template: 提示词模板文本
        variables: 变量名 → 值
        declared: 已声明变量（`PromptVariable` 元组或名字集合）

    Returns:
        渲染后的文本
    """
    template = template or ''
    values = variables or {}
    declared_names = {
        (v.name if hasattr(v, 'name') else str(v)) for v in (declared or ())
    }

    out = []
    unresolved = set()
    length = len(template)
    i = 0

    while i < length:
        ch = template[i]

        # 转义：{{ → { ，}} → }
        if ch == '{' and i + 1 < length and template[i + 1] == '{':
            out.append('{')
            i += 2
            continue
        if ch == '}' and i + 1 < length and template[i + 1] == '}':
            out.append('}')
            i += 2
            continue

        # 占位符：只认 {小写标识符}
        if ch == '{':
            match = PLACEHOLDER_RE.match(template, i)
            if match:
                name = match.group(1)
                if name in declared_names and name in values:
                    out.append(str(values[name]))
                else:
                    # 未声明 / 已声明但缺值 → 保留原文 + 汇总告警
                    out.append(match.group(0))
                    unresolved.add(name)
                i = match.end()
                continue

        # 其余（含未闭合 / 字面花括号）：原样输出、不告警
        out.append(ch)
        i += 1

    if unresolved:
        logger.warning(
            f"render_prompt: 模板中存在未替换的占位符 {sorted(unresolved)}"
            f"（未声明或未提供值），已保留原文"
        )

    return ''.join(out)
