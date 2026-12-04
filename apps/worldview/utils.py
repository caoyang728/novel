def get_worldview_context(project, worldview=None):
    """
    获取项目的世界观文档上下文，用于 AI 对话时提供背景信息。
    返回世界观文档的 Markdown 内容，无则返回 None。

    Args:
        project: 项目
        worldview: 指定世界观版本；显式传入则按该版本取词（P3 下游按来源大纲收窄），
            否则回退「最新未删除版本」
    """
    from .models import WorldView
    if worldview is None:
        worldview = WorldView.objects.filter(project=project, is_deleted=False).order_by('-version').first()
    if not worldview or not worldview.content:
        return None
    return worldview.content
