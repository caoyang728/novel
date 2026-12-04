"""
Chapter serializers - 章节相关序列化器

分为两类：
- 入参校验序列化器（`serializers.Serializer`）：替代视图中手写的 `request.data.get()` + if 校验
- 出参序列化器（`serializers.ModelSerializer`）：统一章节字典的字段与格式

错误文案与改造前的视图保持逐字一致，避免前端与测试回归。
"""
from rest_framework import serializers

from apps.chapter.models import ChapterList
from utils.constants import (
    MAX_CONTENT_LENGTH, MAX_TITLE_LENGTH, MAX_SUMMARY_LENGTH,
    MAX_CHAT_MESSAGE_LENGTH, MAX_CHAPTERS_PER_CONTENT_TASK,
)


# ========== 入参校验序列化器 ==========

class ChapterGenerateSerializer(serializers.Serializer):
    """章节概述生成：卷（`outline_only` 开关已移除，正文生成另走 content/generate）

    整卷口径：后端按缺口决定跑哪些幕（已完整的幕自动跳过），前端不指定幕。
    """
    volume_id = serializers.IntegerField(error_messages={'required': '缺少volume_id', 'invalid': '缺少volume_id'})


class ChapterContentGenerateSerializer(serializers.Serializer):
    """生成多章正文（集合级异步任务）：卷 + 起止章节号，单次 ≤ MAX_CHAPTERS_PER_CONTENT_TASK 章"""
    volume_id = serializers.IntegerField(error_messages={'required': '缺少 volume_id', 'invalid': '缺少 volume_id'})
    start_chapter = serializers.IntegerField(error_messages={'required': '缺少起始/结束章节号', 'invalid': '章节号格式错误'})
    end_chapter = serializers.IntegerField(error_messages={'required': '缺少起始/结束章节号', 'invalid': '章节号格式错误'})

    def validate(self, attrs):
        if attrs['start_chapter'] > attrs['end_chapter']:
            raise serializers.ValidationError('起始章节不能大于结束章节')
        span = attrs['end_chapter'] - attrs['start_chapter'] + 1
        if span > MAX_CHAPTERS_PER_CONTENT_TASK:
            raise serializers.ValidationError(
                f'单次最多生成{MAX_CHAPTERS_PER_CONTENT_TASK}章正文（当前{span}章），请分段提交'
            )
        return attrs


class ChapterContentSerializer(serializers.Serializer):
    """单章正文生成：可选参考章节（chapter_id 由 URL path 提供）"""
    reference_chapter_id = serializers.IntegerField(required=False, allow_null=True)


class ChapterVerifyFixSerializer(serializers.Serializer):
    """章节校验修复：校验问题文本（chapter_id 由 URL path 提供）"""
    issues_text = serializers.CharField(error_messages={'required': '缺少校验问题信息', 'blank': '缺少校验问题信息'})


class ChapterSplitSerializer(serializers.Serializer):
    """章节拆分：拆分模式（chapter_id 由 URL path 提供）"""
    split_mode = serializers.ChoiceField( choices=('word_count', 'plot'), required=False, default='word_count')


class ChapterCreateSerializer(serializers.Serializer):
    """新建章节（拆分产生的新章节）"""
    volume_id = serializers.IntegerField(error_messages={'required': '新建章节缺少volume_id', 'invalid': '新建章节缺少volume_id'})
    chapter_number = serializers.IntegerField(error_messages={'required': '缺少chapter_number', 'invalid': '缺少chapter_number'})
    title = serializers.CharField(
        max_length=MAX_TITLE_LENGTH,
        error_messages={
            'required': '标题不能为空',
            'blank': '标题不能为空',
            'max_length': f'标题长度不能超过{MAX_TITLE_LENGTH}字',
        },
    )
    content = serializers.CharField(
        required=False, default='', allow_blank=True, max_length=MAX_CONTENT_LENGTH,
        error_messages={'max_length': f'内容长度不能超过{MAX_CONTENT_LENGTH}字'},
    )


class ChapterUpdateSerializer(serializers.Serializer):
    """更新现有章节：title / summary / content 均可选（chapter_id 由 URL path 提供）"""
    title = serializers.CharField(
        required=False, allow_null=True, max_length=MAX_TITLE_LENGTH,
        error_messages={
            'blank': '标题不能为空',
            'max_length': f'标题长度不能超过{MAX_TITLE_LENGTH}字',
        },
    )
    summary = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=MAX_SUMMARY_LENGTH,
        error_messages={'max_length': f'摘要长度不能超过{MAX_SUMMARY_LENGTH}字'},
    )
    content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=MAX_CONTENT_LENGTH,
        error_messages={'max_length': f'内容长度不能超过{MAX_CONTENT_LENGTH}字'},
    )

    def validate_title(self, value):
        """标题非空校验：允许 None（不修改），但不允许纯空白"""
        if value is not None and not value.strip():
            raise serializers.ValidationError('标题不能为空')
        return value


class ChapterStatusSerializer(serializers.Serializer):
    """章节状态操作：publish / archive / lock / unlock / soft_delete / restore（chapter_id 由 URL path 提供）"""
    ACTIONS = ('publish', 'archive', 'lock', 'unlock', 'soft_delete', 'restore')

    action = serializers.ChoiceField(
        choices=ACTIONS,
        error_messages={
            'required': '缺少action参数',
            'invalid_choice': '无效的操作: {input}',
        },
    )


class ChapterReorderSerializer(serializers.Serializer):
    """卷内章节重排"""
    volume_id = serializers.IntegerField(error_messages={'required': '缺少volume_id', 'invalid': '缺少volume_id'})


class ChapterBatchCheckSerializer(serializers.Serializer):
    """批量章节校验：卷 + 起止章节号"""
    volume_id = serializers.IntegerField(error_messages={'required': '缺少 volume_id', 'invalid': '缺少 volume_id'})
    start_chapter = serializers.IntegerField(error_messages={'required': '缺少起始/结束章节号', 'invalid': '章节号格式错误'})
    end_chapter = serializers.IntegerField(error_messages={'required': '缺少起始/结束章节号', 'invalid': '章节号格式错误'})

    def validate(self, attrs):
        if attrs['start_chapter'] > attrs['end_chapter']:
            raise serializers.ValidationError('起始章节不能大于结束章节')
        return attrs


class ChapterBatchFixSerializer(serializers.Serializer):
    """批量章节修复：卷 + 待修复问题列表"""
    volume_id = serializers.IntegerField(error_messages={'required': '缺少 volume_id', 'invalid': '缺少 volume_id'})
    issues = serializers.ListField(child=serializers.DictField(), error_messages={'required': '没有需要修复的问题', 'empty': '没有需要修复的问题'})


class ReaderReviewSerializer(serializers.Serializer):
    """读者模式审阅：卷"""
    volume_id = serializers.IntegerField(error_messages={'required': '缺少 volume_id', 'invalid': '缺少 volume_id'})


class ChapterChatSerializer(serializers.Serializer):
    """章节对话写作（chapter_id 由 URL path 提供）"""
    message = serializers.CharField(
        max_length=MAX_CHAT_MESSAGE_LENGTH,
        error_messages={
            'required': '缺少message参数',
            'blank': '缺少message参数',
            'max_length': f'消息长度不能超过{MAX_CHAT_MESSAGE_LENGTH}字',
        },
    )
    history = serializers.JSONField(required=False, default=list)
    current_title = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    current_content = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    current_summary = serializers.CharField(required=False, allow_null=True, allow_blank=True)


# ========== 出参序列化器 ==========

class ChapterListSerializer(serializers.ModelSerializer):
    """章节列表项（不含正文，减少传输量）

    `summary` 正文本身不下发，改以 `has_summary` 布尔标记透出：
    列表接口的消费方（如卷大纲清空弹窗）只用「已生成摘要几章」做统计，
    不打正文可省传输量，也避免摘要文本被误当作正文使用。
    """

    has_summary = serializers.SerializerMethodField()

    class Meta:
        model = ChapterList
        fields = ('id', 'chapter_number', 'title', 'status', 'state', 'is_deleted',
                  'word_count', 'updated_at', 'has_summary')

    def get_has_summary(self, obj):
        """是否已生成摘要（按 `summary` 字段实际有无内容判断）"""
        return bool(obj.summary)


class ChapterDetailSerializer(serializers.ModelSerializer):
    """章节详情 / 保存回包（含正文）"""

    class Meta:
        model = ChapterList
        fields = ('id', 'chapter_number', 'title', 'summary', 'content',
                  'status', 'state', 'is_deleted', 'word_count', 'updated_at')
