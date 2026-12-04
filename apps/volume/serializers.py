"""
Volume serializers - 卷相关序列化器
"""
from rest_framework import serializers


class VolumeSerializer(serializers.Serializer):
    """卷数据序列化器 - 用于校验和创建 Volume

    `plan` 是卷大纲的唯一真源，`content` 是其派生快照（R9）：
    `content` **不接受外部写入**，已从入参移除，落库一律由
    `VolumeService.write_volume` 从 `plan` 派生（见 5.3）。
    """
    id = serializers.IntegerField(required=False, allow_null=True)
    volume_number = serializers.IntegerField(min_value=1)
    title = serializers.CharField(max_length=255)
    summary = serializers.CharField(required=False, default='', allow_blank=True)
    chapter_count = serializers.IntegerField(required=False, min_value=0)
    #: Phase 1 落库的预估区间（±20%，由后端派生）：只在「AI 生成卷」路径写入，
    #: 普通卷编辑 / 另存不携带（定稿后不重算，见 `Volume` 模型字段注释）
    chapter_budget_min = serializers.IntegerField(required=False, allow_null=True)
    chapter_budget_max = serializers.IntegerField(required=False, allow_null=True)
    plan = serializers.JSONField(required=False)
    is_locked = serializers.BooleanField(required=False, default=False)
    #: 乐观锁（D8）：前端打开编辑弹窗时记下的 `updated_at`，保存时回传；不落库
    expected_updated_at = serializers.CharField(
        required=False, allow_blank=True, write_only=True,
    )

    def create(self, validated_data):
        from apps.volume.models import Volume
        from apps.volume.services import VolumeService

        volume_version = self.context.get('volume_version')
        # `id` 由数据库分配：提交项若带 id，不按指定主键建行
        validated_data.pop('id', None)
        # 新建卷不存在并发写冲突，乐观锁入参直接丢弃
        validated_data.pop('expected_updated_at', None)
        plan = validated_data.pop('plan', None)
        volume = Volume.objects.create(
            project=volume_version.project, volume_version=volume_version, **validated_data
        )
        if plan:
            VolumeService.write_volume(volume, plan=plan)
        # 卷不参与向量检索，无需触发索引
        return volume

    def update(self, instance, validated_data):
        from apps.volume.services import VolumeService

        validated_data.pop('id', None)
        plan = validated_data.pop('plan', None)
        expected_updated_at = validated_data.pop('expected_updated_at', None) or None

        # 卷内容一律走唯一写入口：`title` / `chapter_count` 由写入口强制覆盖 plan 内旧值（D7）
        #
        # 顺序要求（D8）：**内容写入必须早于 `volume_number` / `is_locked` 的落库** ——
        # 后者 save 时会把 `auto_now` 的 `updated_at` 顶到「现在」，若先落库，
        # 乐观锁会拿「现在」去比对前端打开弹窗时记下的旧时间戳，导致每次保存都误判 409。
        kwargs = {
            field: validated_data.pop(field)
            for field in ('title', 'summary', 'chapter_count')
            if field in validated_data
        }
        if plan is not None:
            kwargs['plan'] = plan
        if expected_updated_at:
            kwargs['expected_updated_at'] = expected_updated_at
        volume = VolumeService.write_volume(instance, **kwargs)

        # 卷号 / 锁定态不属卷内容，单独落库：卷号唯一约束由调用方
        # （`save_version_overwrite`）负责腾挪，这里不做校验
        plain_fields = {
            field: validated_data.pop(field)
            for field in ('volume_number', 'is_locked')
            if field in validated_data
        }
        if plain_fields:
            for field, value in plain_fields.items():
                setattr(volume, field, value)
            volume.save(update_fields=[*plain_fields, 'updated_at'])

        return volume
