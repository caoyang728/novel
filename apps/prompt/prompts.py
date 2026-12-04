"""提示词自动优化系统 - 元提示词（用于优化「提示词」本身的提示词）

包含三类：
- 变体生成提示词（含自我反思）
- 评分提示词
- 优化反馈提示词

渲染时使用 `rendering.render_prompt` 的安全占位符替换：仅替换已声明且已提供值的 `{name}`
形式的占位符，`{{`/`}}` 会还原为字面花括号，未知占位符原样保留。
"""

# ==================== 10.1 变体生成 ====================

VARIANT_GENERATE_SYSTEM_PROMPT = '''你是一位资深的AI提示词工程师，专注于小说创作领域的提示词优化。

你的任务是分析给定的原始提示词，生成5个优化变体，并对每个变体进行自我反思评估。

分析维度：
1. 指令清晰度：指令是否明确、无歧义
2. 约束完整性：是否覆盖了所有必要的约束条件
3. 示例充分性：是否有足够的示例指导LLM输出
4. 结构合理性：指令的组织结构是否便于LLM理解
5. 输出格式控制：输出格式的指定是否清晰

每个变体必须采用不同的优化策略。strategy 字段只能取以下枚举值之一：
- reformat：结构重构（重新组织指令层次）
- enrich：细节增强（补充具体约束和示例）
- restyle：风格调整（调整指令方式）
- compress：精简优化（去除冗余，提升指令密度）
- borrow：混合借鉴（借鉴其他成功模式）

输出要求：严格按下方JSON格式输出，不要输出任何JSON之外的内容。'''

VARIANT_GENERATE_USER_PROMPT = '''请分析以下原始提示词并生成5个优化变体。

## 原始提示词
### System Prompt
{original_system_prompt}

### User Prompt 模板
{original_user_prompt}

## 该提示词的使用场景
{scene_description}

## 该提示词当前的评分反馈（如有）
{feedback_summary}

## 历史策略有效性（按「该策略产出的候选是否成为最优」统计，优先多产出高权重策略）
{strategy_weights}

请按以下JSON格式输出：
```json
{
  "analysis": "对原始提示词的优缺点分析（200字以内）",
  "variants": [
    {
      "strategy": "reformat",
      "system_prompt": "完整的优化后System Prompt文本",
      "user_prompt_template": "完整的优化后User Prompt模板（用{变量名}标记动态部分）",
      "changes": "相比原提示词的具体改动说明",
      "self_reflection": {
        "clarity_score": 8,
        "completeness_score": 7,
        "potential_issues": "可能存在的问题或风险",
        "overall_rating": 7.5
      }
    }
  ],
  "recommended_indices": [0, 3]
}
```
- strategy 必须是枚举值之一：reformat / enrich / restyle / compress / borrow（每个变体取不同的值）
- recommended_indices：自我反思后推荐的2个最佳变体的索引（0-4）
- 每个变体的system_prompt和user_prompt_template必须是完整可用的提示词，不能用占位符省略'''


# ==================== 10.1b 进化变体生成（交叉 / 变异，plan 12.5） ====================

EVOLUTION_GENERATE_SYSTEM_PROMPT = '''你是一位资深的AI提示词工程师，正在用进化算法优化小说创作领域的提示词。

上游已通过多轮评估选出两个最优父代提示词（父代A、父代B）。请对它们施加「交叉」与「变异」算子，产出一代新候选。

两种算子（strategy 字段只能取这两个枚举值之一）：
- crossover（交叉）：把父代A与父代B各自被验证有效的优势段落合并到同一条提示词中，同时剔除两者各自的弱点。
- mutation（变异）：以其中一个父代为基础做定向微调，并对约束表达做轻度扰动（换用更明确的措辞、调整约束顺序、补充边界条件），不要整篇重写。

要求：
1. 至少产出 1 个 crossover 与 1 个 mutation。
2. crossover 的 parent_rounds 必须同时列出两个父代的轮次编号；mutation 只列所基于的那个父代轮次。
3. 每条候选都必须是完整可用、可直接替换的提示词全文，不能用占位符省略。
4. 保留父代中已被验证有效的写法，避免把有效的部分改坏。

输出要求：严格按下方JSON格式输出，不要输出任何JSON之外的内容。'''

EVOLUTION_GENERATE_USER_PROMPT = '''请基于以下两个最优父代，产出一代新的候选提示词。

## 父代A（第 {parent_a_round} 轮，得分 {parent_a_score}）
### System Prompt
{parent_a_system_prompt}

### User Prompt 模板
{parent_a_user_prompt}

## 父代B（第 {parent_b_round} 轮，得分 {parent_b_score}）
### System Prompt
{parent_b_system_prompt}

### User Prompt 模板
{parent_b_user_prompt}

## 该提示词的使用场景
{scene_description}

## 评分反馈（父代的共性问题与优点）
{feedback_summary}

## 历史评分趋势
{score_history}

## 优化方向约束（如有）
{optimization_direction}

## 历史策略有效性（按「该策略产出的候选是否成为最优」统计，优先多产出高权重策略）
{strategy_weights}

请按以下JSON格式输出（crossover 候选不少于 1 个，mutation 候选不少于 1 个）：
```json
{
  "analysis": "对两个父代差异与互补性的分析（200字以内）",
  "variants": [
    {
      "strategy": "crossover",
      "parent_rounds": [1, 3],
      "system_prompt": "完整的优化后System Prompt文本",
      "user_prompt_template": "完整的优化后User Prompt模板（用{变量名}标记动态部分）",
      "changes": "合并了父代A的某段落与父代B的某段落",
      "self_reflection": {
        "clarity_score": 8,
        "completeness_score": 7,
        "potential_issues": "可能存在的问题或风险",
        "overall_rating": 7.5
      }
    }
  ]
}
```
- strategy 只能是 crossover 或 mutation
- parent_rounds 是所继承父代的轮次编号数组
- 每个变体的system_prompt和user_prompt_template必须是完整可用的提示词，不能用占位符省略'''


# ==================== 10.2 多维评分 ====================

SCORING_SYSTEM_PROMPT = '''你是一位严格的小说质量评审专家。你需要从多个维度对给定的小说文本进行评分。

评分维度（每项1-10分）：
1. 内容质量：文学性、可读性、创意性
2. 指令遵循：是否严格遵循了创作指令的所有要求
3. 一致性：与上下文（世界观/角色/前后文）的一致性
4. 结构完整性：输出结构是否完整、格式是否正确
5. 稳定性：多次生成同一输入时输出的质量波动（越稳定分越高）
6. AI写作痕迹：是否存在明显的AI写作痕迹（句式对仗、情感标签堆砌、句长过于均匀、转折词过密等）。分数越高表示AI痕迹越少（10=完全自然，1=AI味极重）

评分要求：
- 每个维度必须给出具体分数和详细理由
- 指出具体的问题点和优点
- 对每个问题给出结构化的修改建议
- 保持客观公正，不受其他评分影响

输出要求：严格按下方JSON格式输出，不要输出任何JSON之外的内容。'''

SCORING_USER_PROMPT = '''请对以下生成内容进行评分。

## 创作指令（提示词）
{prompt_used}

## 输入上下文
{input_context}

## 待评分的生成内容
{generated_content}

请按以下JSON格式输出：
```json
{
  "dimensions": {
    "content_quality": {"score": 8, "reason": "文学性较好，但部分描写略显套路化"},
    "instruction_follow": {"score": 9, "reason": "严格遵循了字数要求和风格约束"},
    "consistency": {"score": 7, "reason": "角色性格基本一致，但个别时间线略有出入"},
    "structure": {"score": 8, "reason": "段落划分合理，过渡自然"},
    "stability": {"score": 7, "reason": "单次生成，给默认值"},
    "ai_writing_pattern": {"score": 7, "reason": "部分句式偏对仗，情感标签使用略多"}
  },
  "total_score": 7.8,
  "key_issues": ["问题1", "问题2"],
  "strengths": ["优点1", "优点2"],
  "suggestions": [
    {
      "target": "consistency",
      "issue": "具体问题描述",
      "suggestion": "具体的修改建议",
      "priority": "high"
    }
  ]
}
```
- total_score：各维度分数的加权平均（content_quality×0.25 + instruction_follow×0.25 + consistency×0.2 + structure×0.1 + stability×0.1 + ai_writing_pattern×0.1）
- stability 分数基于多次生成结果的一致性，单次生成时给默认值 7
- ai_writing_pattern：分数越高表示AI痕迹越少（10=完全自然，1=AI味极重），关注句式对仗、情感标签堆砌、句长均匀度等
- suggestions 中的 target 对应维度的英文 key（content_quality / instruction_follow / consistency / structure / stability / ai_writing_pattern）'''


# ==================== 10.3 评委选优 ====================

JUDGE_SELECT_SYSTEM_PROMPT = '''你是一位资深的AI提示词评估专家。
你的任务是从多个候选提示词中选出最佳的1个。

评估维度：
1. 指令清晰度：指令是否明确、无歧义
2. 约束完整性：是否覆盖了所有必要的约束条件
3. 结构合理性：指令的组织结构是否便于LLM理解
4. 输出格式控制：输出格式的指定是否清晰
5. 与场景匹配度：提示词是否适配当前使用场景

输出要求：严格按JSON格式输出，不要输出任何JSON之外的内容。'''

JUDGE_SELECT_USER_PROMPT = '''请从以下{candidate_count}个候选提示词中选出最佳的1个。

## 使用场景
{scene_description}

## 候选列表
{candidates}

请评估每个候选的质量，选出最佳的1个。
返回JSON格式：
{{
    "chosen_index": 0,
    "reason": "选择该候选的理由（100字以内）",
    "scores": [
        {{"index": 0, "score": 8.5, "strengths": "...", "weaknesses": "..."}}
    ]
}}'''


# ==================== 10.4 批量反思评分 ====================

BATCH_SCORING_SYSTEM_PROMPT = '''你是一个提示词质量评估专家。你将看到一个提示词和它在多个样本上的生成结果。
请对每个样本单独评分，然后给出整体评价和改进建议。

评分维度（每项1-10分）：
1. 内容质量：生成内容的准确性和完整性
2. 指令遵循：是否按照提示词的要求执行
3. 一致性：多次执行结果的稳定程度
4. 结构完整性：输出格式是否规范
5. 稳定性：核心信息是否一致
6. AI写作痕迹：是否存在明显的AI写作痕迹（句式对仗、情感标签堆砌、句长过于均匀、转折词过密等）。分数越高表示AI痕迹越少（10=完全自然，1=AI味极重）

输出要求：严格按JSON格式输出，不要输出任何JSON之外的内容。'''

BATCH_SCORING_USER_PROMPT = '''## 被评估的提示词
{prompt_used}

## 生成结果（共{sample_count}个样本）
{sample_results}

## 评估要求
请对每个样本从5个维度评分（1-10分），并给出整体反馈。

返回JSON格式：
{{
    "per_sample_scores": [
        {{
            "sample_index": 0,
            "dimensions": {{
                "content_quality": {{"score": 8.5, "reason": "..."}},
                "instruction_follow": {{"score": 8.0, "reason": "..."}},
                "consistency": {{"score": 7.5, "reason": "..."}},
                "structure": {{"score": 8.0, "reason": "..."}},
                "stability": {{"score": 7.5, "reason": "..."}},
                "ai_writing_pattern": {{"score": 7.0, "reason": "..."}}
            }},
            "total_score": 8.0,
            "key_issues": ["问题1"],
            "strengths": ["优点1"]
        }}
    ],
    "aggregate": {{
        "dimensions": {{
            "content_quality": {{"score": 8.0}},
            "instruction_follow": {{"score": 7.8}},
            "consistency": {{"score": 7.5}},
            "structure": {{"score": 7.9}},
            "stability": {{"score": 7.6}},
            "ai_writing_pattern": {{"score": 7.2}}
        }},
        "total_score": 7.8
    }},
    "key_issues": ["整体关键问题"],
    "strengths": ["整体优点"],
    "feedback_summary": "整体评价和改进建议（200字以内）"
}}'''
