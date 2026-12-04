"""
reattach_characters — 人工重新归属存量角色到指定卷版本（D3 配套）

背景：M2 迁移把全部存量下游数据归到「项目最新卷版本」，属于权宜之计。
本命令用于把角色重新归属到用户真正想要的卷版本，并同步重建知识库索引与图谱节点。

用法:
  docker compose exec django python manage.py reattach_characters --project_id=1 --version=3
  docker compose exec django python manage.py reattach_characters --project_id=1 --version=3 --dry-run
  docker compose exec django python manage.py reattach_characters --project_id=1 --version=3 --character_id=12
"""
from django.core.management.base import BaseCommand, CommandError
from loguru import logger

from apps.characters.models import Character
from apps.knowledge.services import sync_character_index
from apps.volume.services import VolumeService


class Command(BaseCommand):
    help = '人工重新归属存量角色到指定卷版本（并重建索引 / 图谱节点）'

    def add_arguments(self, parser):
        parser.add_argument('--project_id', type=int, required=True, help='项目 ID')
        parser.add_argument('--version', type=int, required=True, help='目标卷版本号')
        parser.add_argument('--character_id', type=int, default=None,
                            help='只处理指定角色（默认处理该项目全部角色）')
        parser.add_argument('--dry-run', action='store_true', help='仅预览，不实际写入')

    def handle(self, *args, **options):
        project_id = options['project_id']
        version = options['version']
        character_id = options['character_id']
        dry_run = options['dry_run']

        from apps.project.models import ProjectList
        project = ProjectList.objects.filter(pk=project_id).first()
        if project is None:
            raise CommandError(f'项目 {project_id} 不存在')

        target = VolumeService.get_volume_version(project, version)
        if target is None:
            raise CommandError(f'项目 {project_id} 不存在未删除的卷版本 v{version}')

        characters = Character.objects.filter(project=project)
        if character_id:
            characters = characters.filter(pk=character_id)
        characters = characters.order_by('name')

        moved, skipped, unchanged = 0, 0, 0
        for char in characters:
            if char.volume_version_id == target.pk:
                unchanged += 1
                continue
            # 目标卷版本内同名唯一：冲突时跳过，交由人工合并
            if Character.objects.filter(
                volume_version=target, name=char.name
            ).exclude(pk=char.pk).exists():
                self.stdout.write(self.style.WARNING(
                    f'  跳过「{char.name}」：v{version} 内已存在同名角色'
                ))
                skipped += 1
                continue
            if dry_run:
                self.stdout.write(
                    f'  [预览] 「{char.name}」'
                    f'v{char.volume_version.version if char.volume_version else "未绑定"} → v{version}'
                )
            else:
                char.volume_version = target
                char.save(update_fields=['volume_version', 'updated_at'])
                # 角色重新归属后索引 metadata 的 volume_version_id 与图谱节点版本均需重建
                sync_character_index(char)
                logger.info(f"[reattach_characters] 角色 {char.pk}「{char.name}」→ 卷版本 v{version}")
            moved += 1

        action = '预览' if dry_run else '归属'
        self.stdout.write(
            f'完成！{action} {moved} 个角色，跳过 {skipped} 个同名冲突，'
            f'{unchanged} 个已在目标版本，共处理 {characters.count()} 个角色'
        )