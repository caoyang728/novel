"""提示词统一路由（清单管理 + 优化流水线）

路由前缀：
    /api/prompt/                              清单管理
    /api/prompt/optimization/                 优化流水线

注意：`revisions/` 路由必须排在 `<str:key>/` 之前，
避免 `revisions` 被当成 key 匹配。
"""
from django.urls import path

from .views import (
    # 清单管理
    ApiPromptDetailView,
    ApiPromptListView,
    ApiPromptRenderView,
    ApiPromptRevisionDetailView,
    ApiPromptWorkspaceView,
    # 测试集管理
    ApiPromptTestSampleDetailView,
    ApiPromptTestSampleListView,
    # 优化流水线
    ApiPromptApplyView,
    ApiPromptResultView,
    ApiPromptRunListView,
    ApiPromptSceneDetailView,
    ApiPromptSceneListView,
    ApiPromptStartView,
    ApiPromptStatusView,
    ApiPromptStopView,
    ApiPromptStreamView,
)

urlpatterns = [
    # ─── 清单管理 ────────────────────────────────────────────────
    # 工作台聚合（列表 + 优化统计）
    path('api/prompt/workspace/', ApiPromptWorkspaceView.as_view(), name='api_prompt_workspace'),

    # 列表
    path('api/prompt/', ApiPromptListView.as_view(), name='api_prompt_list'),

    # 存档版本（注意顺序：先具体后通配）
    path(
        'api/prompt/revisions/<int:revision_id>/',
        ApiPromptRevisionDetailView.as_view(), name='api_prompt_revision_detail',
    ),

    # 详情 / 试渲染
    path('api/prompt/<str:key>/', ApiPromptDetailView.as_view(), name='api_prompt_detail'),
    path('api/prompt/<str:key>/render/', ApiPromptRenderView.as_view(), name='api_prompt_render'),

    # 测试集管理（注意顺序：先具体后通配）
    path(
        'api/prompt/test-samples/<int:sample_id>/',
        ApiPromptTestSampleDetailView.as_view(), name='api_prompt_test_sample_detail',
    ),
    path(
        'api/prompt/<str:key>/test-samples/',
        ApiPromptTestSampleListView.as_view(), name='api_prompt_test_sample_list',
    ),

    # ─── 优化流水线 ──────────────────────────────────────────────
    # 场景
    path('api/prompt/optimization/scenes/', ApiPromptSceneListView.as_view(), name='api_prompt_scene_list'),
    path('api/prompt/optimization/scenes/<str:scene_key>/', ApiPromptSceneDetailView.as_view(), name='api_prompt_scene_detail'),

    # 任务
    path('api/prompt/optimization/runs/', ApiPromptRunListView.as_view(), name='api_prompt_run_list'),
    path('api/prompt/optimization/start/', ApiPromptStartView.as_view(), name='api_prompt_start'),
    path('api/prompt/optimization/<int:run_id>/status/', ApiPromptStatusView.as_view(), name='api_prompt_status'),
    path('api/prompt/optimization/<int:run_id>/stream/', ApiPromptStreamView.as_view(), name='api_prompt_stream'),
    path('api/prompt/optimization/<int:run_id>/result/', ApiPromptResultView.as_view(), name='api_prompt_result'),
    path('api/prompt/optimization/<int:run_id>/apply/', ApiPromptApplyView.as_view(), name='api_prompt_apply'),
    path('api/prompt/optimization/<int:run_id>/stop/', ApiPromptStopView.as_view(), name='api_prompt_stop'),
]
