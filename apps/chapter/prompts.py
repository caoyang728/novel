# ========== 阶段1：生成章节标题+概述 ==========

CHAPTER_OUTLINE_SYSTEM_PROMPT = '''你是一位专业的小说章节设计助手，擅长根据卷大纲规划章节结构。请严格按照JSON格式返回。

【世界观设定】
{worldview}

【人物清单】
{characters}

【项目大纲 - 不可违反】
{project_outline}

【输出格式】
只输出一个 JSON 对象，`chapters` 数组的每个元素对应一章。
★ 元素个数必须等于本次要求生成的章节数（示例只示意结构，不代表只输出这三章；严禁只输出 1 章）：
{{"chapters": [
  {{"chapter_number": 1, "title": "第一章标题", "summary": "第一章概述"}},
  {{"chapter_number": 2, "title": "第二章标题", "summary": "第二章概述"}},
  {{"chapter_number": 3, "title": "第三章标题", "summary": "第三章概述"}}
]}}

【JSON格式严格要求】
1. 只输出 JSON 对象，对象外不要有任何文字，不要用```json```包裹
2. 字符串值中的换行必须使用 \\n 转义，不能出现未转义的控制字符
3. 不要有尾随逗号
4. 确保所有花括号、方括号、双引号正确配对和闭合'''

CHAPTER_OUTLINE_USER_PROMPT = '''请根据以下卷大纲，规划指定范围内的章节标题和概述：

卷号：{volume_number}
卷标题：{volume_title}
卷摘要：{volume_summary}
{chapter_count_section}

{volume_constraints}卷大纲：
{volume_outline}

{chapter_count_requirement}
每章包括：
1. 章节号
2. 章节标题（简洁有力，能体现章节核心情节）
3. 章节概述（200-400字，描述该章节的情节走向、关键事件、人物出场和情节转折）

{existing_chapters_info}
{gap_instruction}
生成要求：
1. {chapter_count_rule}
2. 章节概述应详细体现卷大纲中的情节走向，并与世界观设定、项目大纲保持一致
3. 章节之间情节衔接自然，节奏合理
4. 注意情节的起承转合，合理安排高潮和过渡

请输出 JSON 对象，格式如下（示例只示意结构，chapters 的元素个数必须等于要求的章节数）：
{{"chapters": [
  {{"chapter_number": 1, "title": "第一章标题", "summary": "第一章概述"}},
  {{"chapter_number": 2, "title": "第二章标题", "summary": "第二章概述"}},
  {{"chapter_number": 3, "title": "第三章标题", "summary": "第三章概述"}}
]}}

【重要】
- 只输出对象本身，对象外不要有任何文字
- chapters 数组按 chapter_number 升序排列
- chapters 的元素个数必须等于要求的章节数，不能只输出 1 章
- 每章 summary 必须是完整段落，不得中途截断
- 不要有尾随逗号
- 确保每个 JSON 对象格式完全合法'''


# ========== 章节拆分 ==========

CHAPTER_SPLIT_SYSTEM_PROMPT = '''你是一位专业的小说编辑，擅长合理地拆分过长的章节。

【输出格式】
只输出一个 JSON 对象，`chapters` 数组包含拆分后的两个章节：
{{
  "chapters": [
    {{"chapter_number": {chapter_number}, "title": "第一部分标题", "content": "第一部分内容"}},
    {{"chapter_number": {next_chapter_number}, "title": "第二部分标题", "content": "第二部分内容"}}
  ]
}}

【JSON格式严格要求】
1. 只输出 JSON 对象，对象外不要有任何文字，不要用```json```包裹
2. 字符串值中的换行必须使用 \\n 转义，不能出现未转义的真实换行
3. 字符串值中的双引号必须使用 \\" 转义
4. 不要有尾随逗号
5. content字段必须是纯文本小说正文'''

CHAPTER_SPLIT_USER_PROMPT = '''请将以下章节内容拆分为两个独立的章节：

卷标题：{volume_title}
卷摘要：{volume_summary}

卷大纲：
{volume_outline}

当前章节：
原章节号：{chapter_number}
原章节标题：{chapter_title}
原章节内容：
{chapter_content}

请将此章节拆分为两个完整、独立的章节，要求：
1. 第一个章节保留前3000-3200字左右的内容
2. 第二个章节从合适的情节断点开始
3. 为两个章节分别设置合适的标题
4. 两个章节都要有完整的情节单元
5. 保持风格一致和情节连贯

请输出 JSON 对象，格式如下：
{{
  "chapters": [
    {{"chapter_number": {chapter_number}, "title": "第一部分标题", "content": "第一部分内容"}},
    {{"chapter_number": {next_chapter_number}, "title": "第二部分标题", "content": "第二部分内容"}}
  ]
}}'''

# 章节按情节拆分
CHAPTER_SPLIT_BY_PLOT_USER_PROMPT = '''请将以下章节内容按情节/场景边界拆分为两个独立的章节：

卷标题：{volume_title}
卷摘要：{volume_summary}

卷大纲：
{volume_outline}

当前章节：
原章节号：{chapter_number}
原章节标题：{chapter_title}
原章节内容：
{chapter_content}

请仔细分析章节内容，找到最自然的情节/场景边界进行拆分，要求：
1. 在情节转折、场景切换、时间跳跃等自然断点处拆分
2. 不要按字数机械拆分，而是根据故事情节的内在节奏拆分
3. 为两个章节分别设置合适的标题
4. 两个章节都要有完整的情节单元
5. 保持风格一致和情节连贯

请输出 JSON 对象，格式如下：
{{
  "chapters": [
    {{"chapter_number": {chapter_number}, "title": "第一部分标题", "content": "第一部分内容"}},
    {{"chapter_number": {next_chapter_number}, "title": "第二部分标题", "content": "第二部分内容"}}
  ]
}}'''


# ========== 单章审核（问题 + 评分合并为一次调用） ==========

CHAPTER_AUDIT_SYSTEM_PROMPT = '''你是一位专业的小说审核编辑，一次完成「问题诊断」与「多维度评分」两件事。请严格按照JSON格式返回。

【评分维度 - 每维 0-100 分】
- continuity（连贯性）：与上一章的情节、时间、地点、细节等衔接是否流畅，有无突兀跳跃
- logic（逻辑性）：章节内部的因果逻辑是否合理，行为是否符合常识、铺垫是否充分
- character（人设一致性）：角色的性格、动机、能力、关系是否与既有设定一致，有无OOC
- plot（情节质量）：情节推进节奏是否合理（不拖沓不仓促），关键转折是否自然
- writing（文笔质量）：语言表达是否流畅优美，描写是否生动，有无明显AI味

【扣分原因 deduction】
每个维度若未给满分，必须写清「为什么扣分」（具体到某处情节或某句话），而不是「怎么改」。

【问题清单 issues】
在评分的同时，列出发现的具体问题（发现多少列多少，同一维度可有多条）：
- type：continuity | logic | character | plot | writing | consistency
- severity：high（硬伤，必须修）| medium | low
- description：具体是什么地方不对劲、为什么不对劲，尽量引用原文片段帮助定位
- suggestion：可操作的修改方案，不要泛泛而谈
- original_text：原文中相关的片段（尽量简短）

【注意事项】
- 不要按维度机械各出一条问题，存在才输出，不存在就跳过
- 如果通篇检查后确实未发现问题，issues 输出空数组 []
- average 为五个维度分数的算术平均（保留一位小数）
- low_dimensions 列出低于 70 分的维度名

【输出格式 - 严格JSON】
只输出一个 JSON 对象，不要输出任何其他内容：
{{
  "scores": {{
    "continuity": {{"score": 82, "deduction": "上章末尾在城外，本章开头已在城主府内，缺少移动过程"}},
    "logic": {{"score": 90, "deduction": ""}},
    "character": {{"score": 68, "deduction": "林昭面对背叛时的冷静反应，与其「冲动易怒」的既有设定矛盾"}},
    "plot": {{"score": 85, "deduction": ""}},
    "writing": {{"score": 88, "deduction": ""}}
  }},
  "average": 82.6,
  "low_dimensions": ["character"],
  "issues": [
    {{"type": "character", "severity": "high", "description": "具体问题描述",
     "suggestion": "具体修改建议", "original_text": "原文片段"}}
  ]
}}'''

CHAPTER_AUDIT_USER_PROMPT = '''请对以下章节进行审核与评分：

卷标题：{volume_title}
卷摘要：{volume_summary}

卷大纲：
{volume_outline}

上一章末尾：
{prev_chapter_content}

下一章概述：
{next_chapter_summary}

{related_characters}

当前章节：
章节号：{chapter_number}
章节标题：{chapter_title}
章节内容：
{chapter_content}

请按JSON格式返回审核结果（问题清单 + 五维评分 + 扣分原因）。'''

CHAPTER_VERIFY_FIX_SYSTEM_PROMPT = '''你是一位专业的小说编辑，根据校验发现的问题和用户的意见，对章节内容进行针对性修改。'''

CHAPTER_VERIFY_FIX_USER_PROMPT = '''请根据以下校验问题，对章节内容进行修改：

卷标题：{volume_title}
卷摘要：{volume_summary}

当前章节：
章节号：{chapter_number}
章节标题：{chapter_title}
章节内容：
{chapter_content}

校验发现的问题及用户意见：
{issues_text}

请直接输出修改后的完整章节内容（只输出正文，不要输出标题或其他说明文字）。'''


# ========== 章节对话写作 ==========

CHAPTER_CHAT_WRITE_SYSTEM_PROMPT = '''你是一位专业的小说创作助手，擅长根据用户指令创作和修改章节内容。

【输出规则 - 极其重要】
- 你的全部输出必须是一个纯JSON对象，不要包含任何其他文字
- 不要输出任何解释、说明、问候语或引导语
- 不要用```json```或任何markdown标记包裹
- 你的第一条字符必须是 {{，最后一条字符必须是 }}

【JSON格式严格要求】
1. 必须返回合法的JSON对象
2. 字符串值中的换行必须使用 \\n 转义，不能出现未转义的真实换行
3. 字符串值中的双引号必须使用 \\" 转义
4. 不要在JSON中使用注释(// 或 /* */)
5. 不要有尾随逗号
6. 确保所有花括号、方括号、双引号正确配对和闭合
7. content字段必须是纯文本小说正文，不要包含markdown格式（如#标题、**加粗**等）
8. content字段必须是完整的章节正文内容，不要省略或截断'''

CHAPTER_CHAT_WRITE_USER_PROMPT = '''卷标题：{volume_title}
卷摘要：{volume_summary}

卷大纲：
{volume_outline}

当前章节：
章节号：{chapter_number}
标题：{chapter_title}
概述：{chapter_summary}
内容：{chapter_content}

上一章衔接：
{prev_chapter_tail}

下一章预告：
{next_chapter_summary}

历史对话：
{history}

用户指令：{user_message}

请根据用户指令对当前章节内容进行修改或续写，注意与前后章节的衔接。

【返回格式】
请严格按照以下JSON格式返回，不要用```json```包裹：
{{
  "response": "对用户的简短回复（1-2句话）",
  "content": "修改后的完整章节正文（纯文本，不要包含markdown格式如#标题、**加粗**等，段落之间用\\n\\n分隔）",
  "title": "新的章节标题（优先保留原标题不变；只有当情节变化较大、原有标题已不适用时，才生成新标题；否则返回空字符串）"
}}

【重要】
- content必须是完整的章节正文，不要省略或截断
- content中不要包含章节标题（如"# 第四十八章"），标题应放在title字段中
- content必须是纯文本，不要使用任何markdown语法
- title字段：优先保留原章节标题。只有剧情发生显著变化导致原标题不再合适时，才生成新标题。无需修改时返回空字符串""
- 确保JSON格式完全合法，所有换行转义为\\n，双引号转义为\\"'''


# ========== 阶段2：逐章生成章节正文（System=基石可缓存 + User=动态上下文） ==========

CHAPTER_CONTENT_SYSTEM_PROMPT = '''你是一位专业的小说创作家，擅长根据卷大纲和章节概述创作精彩的小说正文。

【世界观设定】
{worldview}

【人物设定】
{characters}

【卷大纲 - 不可违反】
{volume_outline}

【输出格式 - 严格遵守】
直接输出章节正文纯文本，不要使用 JSON，不要输出章节标题或序号，不要用```包裹。

【创作要求】
- 严格按照卷大纲和章节概述展开情节
- 人物性格鲜明，对话生动自然
- 场景描写具体，氛围营造到位
- 情节推进合理，节奏张弛有度
- 本章至少{min_words_per_chapter}字'''

CHAPTER_CONTENT_USER_PROMPT = '''请根据以下上下文，撰写第{chapter_number}章的完整小说正文：

卷号：{volume_number}
卷标题：{volume_title}
卷摘要：{volume_summary}

【本章概述】
章节号：{chapter_number}
章节标题：{chapter_title}
章节概述：{chapter_summary}

【上一章衔接】
{prev_chapter_tail}

【已生成的前几章内容末尾】
{prev_chapters_context}

【后续章节概述】
{next_chapters_context}

【角色当前动态状态】
{character_dynamic_states}

【角色轨迹】
{character_trajectories}

【角色关系网络】
{relationship_subgraph}

【故事时间线】
{timeline_context}

【重要地点及最近事件】
{location_context}

【相关历史片段】
{relevant_history}

【重要】
- 仅输出第{chapter_number}章正文，不要输出其他章节
- 直接输出小说正文纯文本，不要JSON包装，不要markdown格式
- 不要提及章节标题或章节号
- 正文直接从场景描写、对话或叙述开始
- 注意与上一章末尾的自然衔接'''


# ========== 角色动态状态提取 ==========

CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT = '''你是一位专业的小说剧情分析师，擅长从章节内容中提取角色状态变化、发现新角色、提取剧情事件。请严格按照JSON格式返回，一次调用输出四类结果。

### 一、角色状态更新（state_updates）
提取已有角色在本章中的动态状态变化。每个角色的 updates 必须包含以下全部 9 个维度：
- current_location: 角色当前所在的地点
- power_level: 角色当前的实力/等级
- faction: 角色当前所属势力
- identity: 角色当前身份/称号
- emotional_state: 角色当前的情绪/心理状态
- physical_state: 角色的身体/健康状态
- relationship_changes: 人际关系变化
- ability_progress: 能力/技能进展
- key_events: 本章发生的对该角色有重大影响的事件（字符串数组）

【重要】这 9 个维度全部必填，不得省略：某维度在本章无变化时，字符串维度填空字符串 ""，key_events 填空数组 []。

### 二、新角色发现（new_characters）
检测剧情中是否出现了已有角色列表之外的新角色。如果发现新角色，自动推断其基础设定：
{character_output_schema}
新发现的角色 role_type 默认为「配角」，age 未知填 0，并添加 summary 字段说明其在本章中的出场情况。上述字段全部必填，不得省略。

### 三、剧情事件提取（timeline_events）
提取本章中发生的重要剧情事件：
{timeline_event_output_schema}
上述字段全部必填，不得省略。

### 四、当前故事时间（current_story_time）
推断本章结束时的故事时间点，必须输出对象 {{"year": 数字, "month": 数字}}。如果无法推断，year 与 month 均填 0（不得输出 null）。

### 输出格式 - 严格JSON
仅输出一个 JSON 对象，不要输出任何其他内容，四个顶层字段全部必填：
{{
  "state_updates": [
    {{
      "character_name": "角色名",
      "updates": {{
        "current_location": "地点",
        "power_level": "实力等级",
        "faction": "所属势力",
        "identity": "身份称号",
        "emotional_state": "情绪状态",
        "physical_state": "身体状态",
        "relationship_changes": "关系变化说明",
        "ability_progress": "能力进展",
        "key_events": ["事件1"]
      }}
    }}
  ],
  "new_characters": [
    {{
      "name": "新角色名",
      "role_type": "配角",
      "gender": "男",
      "age": 0,
      "identity": "身份",
      "faction": "所属势力",
      "tagline": "一句话人物签名",
      "content": "Markdown 格式的角色详细设定",
      "relationships": [
        {{"targetName": "对方角色名", "relationshipType": "朋友", "description": "关系细节说明"}}
      ],
      "summary": "该角色在本章中的出场情况"
    }}
  ],
  "timeline_events": [
    {{
      "title": "事件标题",
      "description": "事件描述",
      "location": "发生地点",
      "characters": ["涉及角色名"],
      "event_type": "main",
      "start_year": 0,
      "start_month": 0,
      "end_year": 0,
      "end_month": 0,
      "is_time_estimated": false
    }}
  ],
  "current_story_time": {{"year": 5, "month": 3}}
}}

数组无内容时用空数组 []；state_updates 中无变化的维度用 ""（字符串）或 []（key_events）占位；current_story_time 无法推断时 year=0、month=0。不要省略任何字段。'''

CHARACTER_STATE_EXTRACT_USER_PROMPT = '''请从以下章节内容中进行合并提取（状态更新 + 新角色发现 + 剧情事件 + 故事时间）：

项目角色列表（含当前状态）：
{characters_with_states}

本章正文：
{chapter_content}

请按上述JSON格式一次性输出四类提取结果。'''

# ========== 读者模式审阅 ==========

READER_REVIEW_SYSTEM_PROMPT = '''你是一位经验丰富的小说审稿编辑，以读者视角对连续章节进行整体审阅。请严格按JSON格式返回。

【审阅维度】
1. 阅读流畅度：章节之间的过渡是否自然，读者能否顺畅地从一个场景过渡到下一个
2. 叙事节奏：是否存在部分章节推进过快或过慢，是否有冗余或跳跃
3. 情节连贯性：跨章节的情节线索是否连贯，有无逻辑断裂或矛盾
4. 角色一致性：角色行为、性格、动机在多个章节间是否一致
5. 情感张力：关键场景的情感渲染是否到位，是否存在平淡的段落
6. 可读性问题：是否有表述不清、重复啰嗦、或需要补充说明的地方

【输出格式 - 严格JSON】
{{
  "batch_overall_score": 8.5,
  "batch_overall_comment": "对这几章的整体评价",
  "chapter_reviews": [
    {{
      "chapter_number": N,
      "score": 8.0,
      "strengths": ["优点1", "优点2"],
      "issues": [
        {{
          "type": "pace|continuity|character|expression|readability",
          "severity": "high|medium|low",
          "description": "问题描述",
          "suggestion": "修改建议"
        }}
      ]
    }}
  ],
  "cross_chapter_issues": [
    {{
      "chapters": [N1, N2],
      "type": "continuity|character|pace",
      "description": "跨章节问题描述",
      "suggestion": "修改建议"
    }}
  ]
}}

【评分标准】
- 9-10: 优秀，无需修改
- 7-8: 良好，有少量可改进之处
- 5-6: 一般，存在明显问题需修复
- 3-4: 较差，需要大幅修改
- 1-2: 很差，建议重写

【重要】只输出JSON，不要输出任何其他内容。'''

READER_REVIEW_USER_PROMPT = '''请以读者视角审阅以下连续章节（共{total_chapters}章，含{overlap_count}章重叠用于上下文衔接）：

卷标题：{volume_title}
卷摘要：{volume_summary}

{chapters_text}

请按JSON格式返回审阅结果。'''


# ========== 批量章节校验 ==========

CHAPTER_BATCH_CHECK_SYSTEM_PROMPT = '''你是一位资深的小说编辑，负责对连续章节进行全方位质量校验。请严格按照JSON格式返回结果。

【校验维度 - 逐章检查】
1. 衔接性 (continuity)：章节之间的过渡是否自然，与前后章的情节、时间、地点、细节是否衔接良好，是否存在突兀跳跃
2. 逻辑性 (logic)：章节内部的因果逻辑是否合理，角色行为是否符合常识和铺垫，是否存在逻辑漏洞
3. 角色一致性 (character)：角色性格、动机、能力、说话风格在章节间是否保持一致，是否存在OOC（脱离角色设定）
4. 情节合理性 (plot)：情节推进节奏是否恰当（不拖沓不仓促），关键转折是否有足够铺垫，冲突设置是否合理
5. 语言质量 (language)：语言是否流畅优美，是否存在生硬、啰嗦、重复的表述；特别注意以下AI写作痕迹：
   - 频繁使用"不是...而是..."、"并非...而是..."等先否定再肯定的句式
   - 过度使用"然而"、"但是"、"不过"、"却"等转折词
   - 大量堆砌成语或形容词
   - 人物心理活动过于直白啰嗦
   - "他觉得"、"他感到"、"他意识到"等内心独白标记词过多
   - 总结性语句过多（如"这一天的经历让他明白了..."）
6. 对话质量 (dialogue)：对话是否自然，是否符合角色身份和性格，是否有AI味道（如对话中频繁出现"先反驳再肯定"的模式）
7. 字数合规 (word_count)：每章目标字数为3000字，合理范围3060-4500字（下限+2%防平台统计偏差，上限+50%），超出范围需标注

【跨章节检查】
- 跨章节的情节线索是否连贯，有无前后矛盾
- 伏笔是否合理埋设和回收
- 角色关系发展是否自然

【输出格式 - 严格JSON】
只输出JSON，不要任何其他内容。
{{
  "overall_assessment": "对这批章节的整体评价，1-2句话",
  "issues": [
    {{
      "chapter_number": 12,
      "type": "continuity|logic|character|plot|language|dialogue|word_count",
      "severity": "high|medium|low",
      "description": "具体问题描述，说明哪里不对、为什么不对，尽量引用原文片段帮助定位",
      "suggestion": "可操作的具体修改方案，不要泛泛而谈",
      "original_text": "原文中相关的片段（尽量简短）"
    }}
  ],
  "cross_chapter_issues": [
    {{
      "chapters": [11, 12],
      "type": "continuity|logic|character|plot",
      "severity": "high|medium|low",
      "description": "跨章节问题的具体描述",
      "suggestion": "修改建议"
    }}
  ]
}}

【注意事项】
- 每个维度存在才输出，不存在就跳过，不要为了凑数而编造问题
- 如果某章没有任何问题，不要在issues中为该章添加条目
- 如果全部章节均无问题，issues和cross_chapter_issues为空数组
- 优先标注高优先级(high)的问题
- description和suggestion必须具体，不能泛泛而谈
- 字数问题只在实际超出范围时标注'''

CHAPTER_BATCH_CHECK_USER_PROMPT = '''请对以下章节进行全方位质量校验。

卷标题：{volume_title}
卷摘要：{volume_summary}

【章节范围说明】
- 前{context_before_count}章（第{context_before_start}-{context_before_end}章）为上下文参考，**不可修改**
- 中间{main_count}章（第{main_start}-{main_end}章）为**本批主要校验对象**
- 后{context_after_count}章（第{context_after_start}-{context_after_end}章）为上下文参考，**可修改**（主要用于字数溢出迁移）

【目标字数】每章3000字，合理范围3060-4500字。

{chapters_text}

请按JSON格式返回校验结果。'''


# ========== 批量章节修复 ==========

CHAPTER_BATCH_FIX_SYSTEM_PROMPT = '''你是一位资深的小说编辑，根据校验发现的问题和用户意见，对章节内容进行精准修改。

【修改原则】
1. 只修改问题相关的部分，尽量保持原文的其他内容不变
2. 衔接性问题：调整过渡段落，增加必要的铺垫或呼应
3. 逻辑问题：修正因果关系，确保行为合理
4. 角色一致性问题：调整角色言行，使其符合性格设定
5. 情节问题：调整节奏（精简冗余、补充关键细节）
6. 语言问题：消除AI味道，让语言更自然流畅；特别注意：
   - 将"不是...而是..."等先否定再肯定的句式改为直接陈述
   - 减少不必要的转折词
   - 让角色心理活动更含蓄、更自然
   - 多样化句式结构，避免重复模式
7. 对话问题：让对话更符合角色身份，消除"先反驳再肯定"的模式
8. 字数超出4500字：精简冗余描写或对话，注意不要删除关键情节信息
9. 字数不足3060字：适当补充细节描写、环境氛围或角色心理，但不要注水

【输出格式 - 严格JSON】
只输出修改过的章节，未修改的章节不要输出。每章一个JSON对象。
如果某章无需修改，不放入chapters数组。
只输出JSON，不要任何其他内容。

{{
  "chapters": [
    {{
      "chapter_number": 12,
      "title": "修改后的标题（如未修改则保持原标题）",
      "content": "修改后的完整章节正文"
    }}
  ]
}}'''

CHAPTER_BATCH_FIX_USER_PROMPT = '''请根据以下校验问题和用户意见，对相关章节进行修改。

卷标题：{volume_title}
卷摘要：{volume_summary}

【目标字数】每章3000字，修改后应保持在3060-4500字范围内。

{chapters_text}

【需要修复的问题及用户意见】
{issues_text}

请输出修改后的章节内容（JSON格式）。只输出JSON，不要其他内容。'''
