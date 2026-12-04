"""卷版本测试工厂

`Volume.version` / `Volume.outline` 已上移到 `VolumeVersion`（见
`plan-volume-version-tree.md`），因此测试中构造卷必须先有卷版本。
全仓统一复用本模块，避免各测试文件各自拼装。

用法（等价于改造前的 `Volume.objects.create(version=1, outline=..., ...)`）::

    from apps.volume.tests.factory import make_volume

    volume = make_volume(self.project, self.outline, version=1,
                         volume_number=1, title='第1卷')
"""
from apps.volume.models import Volume, VolumeVersion


def make_volume_version(project, outline, version=1):
    """创建（或复用）卷版本 —— 下游数据的版本锚点

    同一 `(project, version)` 未删除版本重复创建时会直接返回已有实例，
    便于同一个测试里多次取「同一版本」。
    """
    volume_version = VolumeVersion.objects.filter(
        project=project, version=version, is_deleted=False
    ).first()
    if volume_version is not None:
        return volume_version
    return VolumeVersion.objects.create(
        project=project, version=version, outline=outline
    )


def make_volume(project, outline, version=1, **kwargs):
    """创建归属指定卷版本的卷

    `version` / `outline` 保持旧调用口径（版本号 + 大纲）以便测试最小改动。
    """
    volume_version = make_volume_version(project, outline, version)
    return Volume.objects.create(
        project=project, volume_version=volume_version, **kwargs
    )