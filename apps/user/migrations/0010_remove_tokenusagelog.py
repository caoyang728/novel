"""把 `TokenUsageLog` 的 state 从 `apps/user` 摘除，**物理旧表原地保留**

红线：这里**绝不能**用常规 `DeleteModel`。
- 常规 `DeleteModel` 的 database_operation 会在 `migrate` 时 `DROP TABLE user_tokenusagelog`，
  导致后续 `migrate_token_usage` 无数据可搬。
- 故用 `SeparateDatabaseAndState`：state 摘模型，database 侧不执行任何操作。

顺序：本迁移先跑（只改 state）→ `llm/0001_initial` 建新表 → `migrate_token_usage` 搬数据
→ 三项校验通过后**人工** `DROP TABLE user_tokenusagelog`（不写成 migration）。

同时带上两处既有的 `AlterField`（choice 列表元数据，无 DB 结构变更），
使 `makemigrations --check` 保持干净。
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('user', '0009_alter_userllmconfig_task_type'),
    ]

    operations = [
        migrations.AlterField(
            model_name='llmconfig',
            name='provider',
            field=models.CharField(choices=[('openai', 'OpenAI'), ('anthropic', 'Anthropic'), ('azure', 'Azure OpenAI'), ('deepseek', 'DeepSeek'), ('bigmodel', 'BigModel'), ('qwen', '通义千问'), ('gemini', 'Gemini'), ('xiaomi', '小米MiMo'), ('doubao', '豆包'), ('hunyuan', '混元'), ('ollama', 'Ollama'), ('custom', '自定义')], default='openai', max_length=100, verbose_name='提供商'),
        ),
        migrations.AlterField(
            model_name='userllmconfig',
            name='task_type',
            field=models.CharField(choices=[('worldview_build', '世界观构建'), ('worldview_deepen', '世界观深化'), ('worldview_consistency', '世界观一致性检查'), ('worldview_doc_build', '世界观文档构建'), ('worldview_doc_chat', '世界观文档对话'), ('worldview_chat', '世界观对话'), ('character_design', '角色设计'), ('character_polish', '角色润色'), ('character_check', '角色校验'), ('timeline_generate', '时间线生成'), ('timeline_merge', '时间线合并'), ('timeline_check', '时间线检查'), ('outline_optimize', '大纲优化'), ('outline_build', '大纲构建'), ('volume_structure_analyze', '卷结构分析'), ('volume_detail_expand', '卷详情扩展'), ('volume_quality_eval', '卷质量评分'), ('volume_single_generate', '单卷生成'), ('volume_single_optimize', '单卷优化'), ('volume_chat', '卷对话写作'), ('volume_chat_merge', '卷对话合并'), ('chapter_outline_generate', '章节大纲生成'), ('chapter_split', '章节拆分'), ('chapter_verify', '章节校验'), ('chapter_content_generate', '章节正文生成'), ('chapter_scoring', '章节多维度评分'), ('character_state_extract', '角色动态状态提取'), ('note_polish', '随手记润色'), ('prompt_optimize_generate', '提示词变体生成'), ('prompt_optimize_score', '提示词评分'), ('prompt_optimize_judge', '提示词评委选优'), ('default', '默认')], default='default', max_length=50, verbose_name='任务类型'),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name='TokenUsageLog'),
            ],
            database_operations=[],
        ),
    ]
