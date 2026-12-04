"""
项目级公共常量定义

集中管理所有业务常量，便于统一维护和跨模块引用。
"""

# ========== 章节字段长度限制 ==========

# 章节内容最大长度（10万字）
MAX_CONTENT_LENGTH = 100000

# 章节标题最大长度
MAX_TITLE_LENGTH = 255

# 章节摘要最大长度
MAX_SUMMARY_LENGTH = 5000

# ========== 章节生成参数 ==========

# 章节延续时保留的原章节字数
CONTINUE_KEPT_LENGTH = 3100

# 获取上一章末尾上下文时截取的字数
PREV_CHAPTER_TAIL_LENGTH = 500

# ========== 章节生成参数（上下文） ==========

# 逐章生成时，取前N章摘要作为上下文
BATCH_PREV_CHAPTERS_COUNT = 3

# C15：前N章正文「取全文」的章数（其余前序章仍取尾部片段）
# 紧邻一章的全文已覆盖文风 / 语气 / 场景衔接与精确细节；再往前章节的剧情信息
# 由「前后 3 章概述」承载，带全文属重复注入，故 N 取 1。
BATCH_PREV_CHAPTERS_FULL_COUNT = 1

# 逐章生成时，取后M章概述作为上下文
BATCH_NEXT_CHAPTERS_COUNT = 3

# 一致性修复最大循环次数
MAX_VERIFY_FIX_LOOPS = 2

# 评分达标阈值（0-100分）
SCORING_PASS_THRESHOLD = 75

# 单维度红线（0-100分）：任一维度低于该值即进入修复（防「一维塌陷被总分掩盖」）
SCORING_DIMENSION_FLOOR = 60

# 低分维度判定阈值（0-100分）
SCORING_LOW_DIM_THRESHOLD = 70

# 低分维度数量达到该值时进入修复（防「多维度普遍平庸但每维都过线」）
SCORING_LOW_DIM_MIN_COUNT = 2

# 评分不达标时最大重写次数
MAX_REWRITE_LOOPS = 1

# 章节内容末尾截取字数（用于批次间衔接）
CHAPTER_TAIL_CONTEXT_LENGTH = 500

# 概述生成时注入项目大纲的最大字数（超出则截取首尾，并在日志留痕）
PROJECT_OUTLINE_MAX_LENGTH = 12000

# 单卷章节数上限（= Stage 2 拆分触发阈值）
# 真实作用是「卷大纲（幕结构）体积安全线」：`volume_single_generate` 至今仍是
# **一次 LLM 调用产出全卷 acts[]**，体积与卷章数线性相关（实测 ~150 字符/章）。
# 超过此值即由 Stage 2 调用 LLM 按叙事断点拆成多个生成单元。
# 注：原立论「一次 LLM 调用产出全部章节概述」已随章节概述分批化
# （`MAX_CHAPTERS_PER_CALL = 3`）失效，此处不再代表概述生成单元体量。
MAX_CHAPTERS_PER_VOLUME = 120

# 单个故事弧（同一个卷名）的章节数上限
# 独立声明，**不由 MAX_CHAPTERS_PER_VOLUME 乘 3 推导**——「3 个生成单元」的立论
# 已随概述分批化失效，继续推导会让改拆分阈值时弧上限被动漂移。
# 按 3000 字/章约 90 万字；超过此上限说明该段剧情本身包含多个故事弧，
# 必须在 Stage 1 就拒绝，要求 AI 按剧情拆成多个**独立命名**的卷。
MAX_CHAPTERS_PER_STORY_ARC = 300

# 单次「生成多章正文」的章节数上限（C13 / C11）
# 单章正文生成 ≈4050 tokens / ≈160 s，10 章 ≈1600 s（仍在 Celery `task_time_limit`
# 3600s 内）；超过则由前端切段串行提交，不在一次任务里堆叠。
MAX_CHAPTERS_PER_CONTENT_TASK = 10

# 卷叙事体量下限（Stage 1 划分卷时的**软建议**）
# 只告警不硬拒：真实小说有 30 多章的短卷，把「略不完美的划分」升级为生成失败
# 得不偿失。低于此值说明该卷可能没有独立故事弧，值得在日志里观察。
MIN_CHAPTERS_PER_VOLUME = 20

# 拆分后子卷的体量硬下限（Stage 2 均分兜底路径生效）
# 与上面的「卷叙事体量下限」数值相同但语义不同：拆分是纯工程操作，
# 没有叙事理由产出一个 3~5 章的碎块（否则概述/正文生成的批次上下文失去意义）。
MIN_CHAPTERS_PER_SPLIT_PART = 20

# 章数弹性比例（±20%）
# Phase 1（卷结构分析）只产出**预估章数**，实际章数在 Phase 2（单卷卷大纲）
# 「看着剧情定稿」时可在该比例内浮动（预估 50 章 → 40~60 章），
# 避免把「为凑满数字水剧情 / 为压缩而砍剧情」的压力传导给模型。
# 上下界一律由后端按预估章数派生（见 `apps/volume/services.py::derive_chapter_budget`），
# 不让模型自己算——模型算出来的边界既不可信，也要在提示词里多背一份契约。
# 弹性**只在卷级**：幕是与卷同性质、力度更小的剧情划分，不按章节数划分，
# 幕章数不均衡属正常（见 PLAN §8 #5）。
CHAPTER_ELASTICITY_RATIO = 0.2

# ========== 回收站（软删 / 恢复 / 彻底删除） ==========

# 回收站犹豫期（天）：仅用于「彻底删除」门控与前端展示；后端不自动执行物理删除。
# 三锚点（世界观 / 大纲 / 卷版本）与项目级回收站共用同一口径。
DELETION_GRACE_DAYS = 7

# ========== Redis 缓存键前缀 ==========

# 基石上下文缓存键
REDIS_KEY_CORNERSTONE_CTX = "cornerstone_ctx"

# 项目大纲缓存键（key 需拼接 outline 版本号，避免改大纲后缓存不失效）
REDIS_KEY_PROJECT_OUTLINE = "project_outline"

# 卷大纲编辑锁键
REDIS_KEY_VOLUME_LOCK = "volume_lock"

# ========== 聊天对话参数 ==========

# 聊天消息最大长度
MAX_CHAT_MESSAGE_LENGTH = 2000

# 聊天历史最大条数
MAX_CHAT_HISTORY_LENGTH = 20
