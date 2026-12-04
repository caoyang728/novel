"""LLM 域路由

前缀：`/api/llm/`
"""
from django.urls import path

from .views import (
    ApiLLMApiRequestsView,
    ApiLLMFailuresView,
    ApiLLMTraceSummaryView,
    ApiLLMTrendsView,
    ApiProviderPresetDetailView,
    ApiProviderPresetsView,
)

urlpatterns = [
    path('api/llm/failures/', ApiLLMFailuresView.as_view(), name='api_llm_failures'),
    path('api/llm/trends/', ApiLLMTrendsView.as_view(), name='api_llm_trends'),
    path('api/llm/trace-summary/', ApiLLMTraceSummaryView.as_view(), name='api_llm_trace_summary'),
    path('api/llm/api-requests/', ApiLLMApiRequestsView.as_view(), name='api_llm_api_requests'),
    path('api/llm/provider-presets/', ApiProviderPresetsView.as_view(), name='api_llm_provider_presets'),
    path('api/llm/provider-presets/<str:code>/', ApiProviderPresetDetailView.as_view(), name='api_llm_provider_preset_detail'),
]
