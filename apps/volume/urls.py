from django.urls import path
from .views import (
    ApiVolumeVersionListView,
    ApiVolumeVersionCreateView,
    ApiVolumeVersionDetailView,
    ApiVolumeVersionSaveView,
    ApiVolumeVersionFinalizeView,
    ApiVolumeVersionEvaluateView,
    ApiVolumeVersionChatView,
    ApiVolumeVersionInheritView,
    ApiVolumeVersionRestoreView,
    ApiVolumeVersionPurgeView,
    ApiVolumeDeleteView,
    ApiVolumeLockView,
    ApiVolumeOptimizeView,
    ApiVolumeGenerateView,
    ApiVolumeOutlineClearView,
)

urlpatterns = [
    # 卷版本集合
    path('api/projects/<int:project_id>/volume-versions/', ApiVolumeVersionListView.as_view(), name='api_volume_version_list'),
    # 新建空白卷版本（绑定指定大纲版本，不含卷）
    path('api/projects/<int:project_id>/volume-versions/new/', ApiVolumeVersionCreateView.as_view(), name='api_volume_version_create'),

    # 单个卷版本
    path('api/projects/<int:project_id>/volume-versions/<int:version>/', ApiVolumeVersionDetailView.as_view(), name='api_volume_version_detail'),
    path('api/projects/<int:project_id>/volume-versions/<int:version>/save/', ApiVolumeVersionSaveView.as_view(), name='api_volume_version_save'),
    path('api/projects/<int:project_id>/volume-versions/<int:version>/finalize/', ApiVolumeVersionFinalizeView.as_view(), name='api_volume_version_finalize'),
    path('api/projects/<int:project_id>/volume-versions/<int:version>/evaluate/', ApiVolumeVersionEvaluateView.as_view(), name='api_volume_version_evaluate'),
    path('api/projects/<int:project_id>/volume-versions/<int:version>/chat/', ApiVolumeVersionChatView.as_view(), name='api_volume_version_chat'),
    path('api/projects/<int:project_id>/volume-versions/<int:version>/inherit/', ApiVolumeVersionInheritView.as_view(), name='api_volume_version_inherit'),
    path('api/projects/<int:project_id>/volume-versions/<int:version>/restore/', ApiVolumeVersionRestoreView.as_view(), name='api_volume_version_restore'),
    # 彻底删除卷版本（物理删除，需已删除且犹豫期满）
    path('api/projects/<int:project_id>/volume-versions/<int:version>/purge/', ApiVolumeVersionPurgeView.as_view(), name='api_volume_version_purge'),

    # 单卷操作
    path('api/projects/<int:project_id>/volumes/<int:volume_id>/', ApiVolumeDeleteView.as_view(), name='api_volume_delete'),
    path('api/projects/<int:project_id>/volumes/<int:volume_id>/lock/', ApiVolumeLockView.as_view(), name='api_volume_lock'),
    path('api/projects/<int:project_id>/volumes/<int:volume_id>/generate/', ApiVolumeGenerateView.as_view(), name='api_volume_generate'),
    path('api/projects/<int:project_id>/volumes/<int:volume_id>/outline/clear/', ApiVolumeOutlineClearView.as_view(), name='api_volume_outline_clear'),
    path('api/projects/<int:project_id>/volumes/optimize/', ApiVolumeOptimizeView.as_view(), name='api_volume_optimize'),
]
