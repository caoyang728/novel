from django.urls import path
from .views import (
    # Chat Views
    ApiChatOutlineView,
    ApiSaveOutlineView,
    ApiLoadOutlineView,
    # API Views
    ApiOutlinesView,
    ApiOutlineDetailView,
    ApiLatestOutlineView,
    ApiOutlineDeleteView,
    ApiRestoreOutlineView,
    ApiOutlineCleanupView,
    ApiOutlineLockView,
    ApiOutlineUnlockView,
    ApiOutlineCopySourcesView,
    ApiOutlineCopyContentView,
    ApiOutlineConflictCheckView,
    ApiChatHistoryDeleteView,
)

urlpatterns = [
    # Chat Views
    path('api/projects/<int:project_id>/outline/chat/', ApiChatOutlineView.as_view(), name='api_chat_outline'),
    path('api/projects/<int:project_id>/outline/versions/save/', ApiSaveOutlineView.as_view(), name='api_save_outline_version'),
    path('api/projects/<int:project_id>/outline/versions/<int:version_id>/load/', ApiLoadOutlineView.as_view(), name='api_load_outline_version'),

    # API Views
    path('api/projects/<int:project_id>/outline/versions/<int:version_id>/', ApiOutlineDetailView.as_view(), name='api_outline_version_content'),
    path('api/projects/<int:project_id>/outline/versions/', ApiOutlinesView.as_view(), name='api_outline_versions'),
    path('api/projects/<int:project_id>/outline/latest/', ApiLatestOutlineView.as_view(), name='api_latest_outline'),
    path('api/projects/<int:project_id>/outline/delete/', ApiOutlineDeleteView.as_view(), name='api_outline_delete'),
    path('api/projects/<int:project_id>/outline/restore/', ApiRestoreOutlineView.as_view(), name='api_outline_restore'),
    # 清理非主线版本（级联软删其它全部大纲版本及其下游数据，可恢复）
    path('api/projects/<int:project_id>/outline/cleanup/', ApiOutlineCleanupView.as_view(), name='api_outline_cleanup'),
    # 锁定 / 解锁（原 versions/finalize、finalize 两个端点已收敛到此处）
    path('api/projects/<int:project_id>/outline/lock/', ApiOutlineLockView.as_view(), name='api_outline_lock'),
    path('api/projects/<int:project_id>/outline/unlock/', ApiOutlineUnlockView.as_view(), name='api_outline_unlock'),
    # 复制来源列表 / 读取复制源正文（复制不落库）
    path('api/projects/<int:project_id>/outline/copy-sources/', ApiOutlineCopySourcesView.as_view(), name='api_outline_copy_sources'),
    path('api/projects/<int:project_id>/outline/copy-sources/<int:version_id>/', ApiOutlineCopyContentView.as_view(), name='api_outline_copy_content'),
    # 冲突检查（SSE，不落库）
    path('api/projects/<int:project_id>/outline/conflict-check/', ApiOutlineConflictCheckView.as_view(), name='api_outline_conflict_check'),
    path('api/projects/<int:project_id>/outline/chat-history/delete/', ApiChatHistoryDeleteView.as_view(), name='api_chat_history_delete'),

]
