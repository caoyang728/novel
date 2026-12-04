from django.urls import path
from .views import (
    ApiChapterCreateView,
    ApiChapterSummaryGenerateView,
    ApiChapterMultiContentGenerateView,
    ApiChapterBatchVerifyView,
    ApiChapterBatchFixView,
    ApiChapterReaderReviewView,
    ApiChapterReorderView,
    ApiChapterDetailView,
    ApiChapterContentGenerateView,
    ApiChapterVerifyView,
    ApiChapterVerifyFixView,
    ApiChapterSplitView,
    ApiChapterChatView,
    ApiChapterStatusView,
)

# 路由约定（RESTful）：
# - 单章接口：chapter_id 走 URL path（`/chapters/<cid>/...`）
# - 集合查询：volume_id 走 query string（`/chapters/?volume_id=<vid>`）
# - 集合动作：volume_id 与范围参数留 body（动作入参，非资源定位符）
# - 集合级字面量路由集中写在 `<int:chapter_id>` 之前，便于阅读
urlpatterns = [
    # ========== 集合级（多章 / 卷级批量） ==========
    path('api/projects/<int:project_id>/chapters/', ApiChapterCreateView.as_view(), name='api_chapter_collection'),
    path('api/projects/<int:project_id>/chapters/summary/generate/', ApiChapterSummaryGenerateView.as_view(), name='api_chapter_summary_generate'),
    path('api/projects/<int:project_id>/chapters/content/generate/', ApiChapterMultiContentGenerateView.as_view(), name='api_chapter_content_generate_multi'),
    path('api/projects/<int:project_id>/chapters/batch-verify/', ApiChapterBatchVerifyView.as_view(), name='api_chapter_batch_verify'),
    path('api/projects/<int:project_id>/chapters/batch-fix/', ApiChapterBatchFixView.as_view(), name='api_chapter_batch_fix'),
    path('api/projects/<int:project_id>/chapters/reader-review/', ApiChapterReaderReviewView.as_view(), name='api_chapter_reader_review'),
    path('api/projects/<int:project_id>/chapters/reorder/', ApiChapterReorderView.as_view(), name='api_chapter_reorder'),

    # ========== 单章级 ==========
    path('api/projects/<int:project_id>/chapters/<int:chapter_id>/', ApiChapterDetailView.as_view(), name='api_chapter_detail'),
    path('api/projects/<int:project_id>/chapters/<int:chapter_id>/content/generate/', ApiChapterContentGenerateView.as_view(), name='api_chapter_content_generate'),
    path('api/projects/<int:project_id>/chapters/<int:chapter_id>/verify/', ApiChapterVerifyView.as_view(), name='api_chapter_verify'),
    path('api/projects/<int:project_id>/chapters/<int:chapter_id>/verify-fix/', ApiChapterVerifyFixView.as_view(), name='api_chapter_verify_fix'),
    path('api/projects/<int:project_id>/chapters/<int:chapter_id>/split/', ApiChapterSplitView.as_view(), name='api_chapter_split'),
    path('api/projects/<int:project_id>/chapters/<int:chapter_id>/chat/', ApiChapterChatView.as_view(), name='api_chapter_chat'),
    path('api/projects/<int:project_id>/chapters/<int:chapter_id>/status/', ApiChapterStatusView.as_view(), name='api_chapter_status'),
]
