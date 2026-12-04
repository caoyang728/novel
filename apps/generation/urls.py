from django.urls import path

from apps.generation.views import (
    ApiGenerationTaskListView,
    ApiGenerationTaskRestartView,
    ApiGenerationTaskStatusView,
    ApiGenerationTaskStopView,
)

# 路由约定：任务层接口统一挂在 `/generation-tasks/` 下，按任务 id 定位；
# 提交生成任务的接口仍留在各业务 app（如 `/chapters/summary/generate/`）。
urlpatterns = [
    path(
        'api/projects/<int:project_id>/generation-tasks/',
        ApiGenerationTaskListView.as_view(), name='api_generation_task_list',
    ),
    path(
        'api/projects/<int:project_id>/generation-tasks/<int:task_id>/',
        ApiGenerationTaskStatusView.as_view(), name='api_generation_task_status',
    ),
    path(
        'api/projects/<int:project_id>/generation-tasks/<int:task_id>/stop/',
        ApiGenerationTaskStopView.as_view(), name='api_generation_task_stop',
    ),
    path(
        'api/projects/<int:project_id>/generation-tasks/<int:task_id>/restart/',
        ApiGenerationTaskRestartView.as_view(), name='api_generation_task_restart',
    ),
]