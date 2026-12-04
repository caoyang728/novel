from django.shortcuts import get_object_or_404
from django.http import StreamingHttpResponse
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework import serializers
from rest_framework.serializers import ModelSerializer
from langchain_core.prompts import ChatPromptTemplate

from apps.note.models import Note
from apps.project.models import ProjectList
from agent.llm_client import get_llm_client, ResponseFormat
from agent.llm_sse import llm_sse_response
from apps.project.base import BaseAPIView
from apps.note.prompts import NOTE_POLISH_SYSTEM_PROMPT, NOTE_POLISH_USER_PROMPT
from apps.note.schemas import NOTE_POLISH_SCHEMA
import json
from datetime import timezone
from zoneinfo import ZoneInfo
from loguru import logger


class NoteSerializer(ModelSerializer):
    status_display = serializers.SerializerMethodField()
    
    class Meta:
        model = Note
        fields = ['id', 'title', 'content', 'status', 'status_display', 'created_at', 'updated_at']
    
    def get_status_display(self, instance):
        return instance.get_status_display()
    
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        beijing_tz = ZoneInfo('Asia/Shanghai')
        
        if instance.created_at:
            created_at_utc = instance.created_at.replace(tzinfo=timezone.utc)
            created_at_beijing = created_at_utc.astimezone(beijing_tz)
            representation['created_at'] = created_at_beijing.strftime('%Y-%m-%d %H:%M')
        
        if instance.updated_at:
            updated_at_utc = instance.updated_at.replace(tzinfo=timezone.utc)
            updated_at_beijing = updated_at_utc.astimezone(beijing_tz)
            representation['updated_at'] = updated_at_beijing.strftime('%Y-%m-%d %H:%M')
        
        return representation


class ApiNotesView(BaseAPIView):

    def get(self, request, project_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        search_query = request.query_params.get('search', '')
        
        notes = Note.objects.filter(project=project, user=request.user)
        
        if search_query:
            notes = notes.filter(content__icontains=search_query) | notes.filter(title__icontains=search_query)
        
        notes = notes.order_by('-created_at')
        
        serializer = NoteSerializer(notes, many=True)
        data = []
        for item in serializer.data:
            data.append({
                **item,
                'content': item['content'][:100] + '...' if len(item['content']) > 100 else item['content']
            })
        
        return Response({'success': True, 'data': data})
    
    def post(self, request, project_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        
        content = request.data.get('content', '')
        if not content.strip():
            return Response({'success': False, 'error': '内容不能为空'}, status=status.HTTP_400_BAD_REQUEST)
        
        title = request.data.get('title', '').strip()
        
        note = Note.objects.create(
            user=request.user,
            project=project,
            content=content,
            title=title
        )
        # 随手记不参与向量检索，无需触发索引
        
        serializer = NoteSerializer(note)
        return Response({
            'success': True,
            'note': serializer.data
        })


class ApiNoteDetailView(BaseAPIView):

    def get(self, request, project_id, note_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        note = get_object_or_404(Note, pk=note_id, project=project, user=request.user)
        
        serializer = NoteSerializer(note)
        return Response({
            'success': True,
            'note': serializer.data
        })
    
    def put(self, request, project_id, note_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        note = get_object_or_404(Note, pk=note_id, project=project, user=request.user)
        
        content = request.data.get('content')
        title = request.data.get('title')
        note_status = request.data.get('status')
        
        if content is not None:
            note.content = content
        if title is not None:
            note.title = title
        if note_status is not None:
            note.status = note_status
        
        note.save()
        # 随手记不参与向量检索，无需触发索引
        
        serializer = NoteSerializer(note)
        return Response({
            'success': True,
            'note': serializer.data
        })
    
    def delete(self, request, project_id, note_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)
        note = get_object_or_404(Note, pk=note_id, project=project, user=request.user)
        
        note.delete()
        
        return Response({'success': True})


class ApiNotePolishView(BaseAPIView):
    """AI 润色随手记（统一封装层 + 标准 JSON 输出）"""

    def post(self, request, project_id):
        project = get_object_or_404(ProjectList, pk=project_id, user=request.user)

        content = request.data.get('content', '')
        if not content.strip():
            return Response({'success': False, 'error': '内容不能为空'}, status=status.HTTP_400_BAD_REQUEST)

        title = request.data.get('title', '').strip()
        title_section = f'原标题：{title}\n' if title else ''

        client = get_llm_client(
            user=request.user, scene="note_polish", project=project,
            response_format=ResponseFormat.JSON, task_type="note_polish",
            json_schema=NOTE_POLISH_SCHEMA,
        )
        # 取词直接引用本 app 的 prompts 常量；变量插值仍由 LangChain 完成
        prompt = ChatPromptTemplate.from_messages([
            ("system", NOTE_POLISH_SYSTEM_PROMPT),
            ("human", NOTE_POLISH_USER_PROMPT),
        ])
        chain = prompt | client.runnable

        def _build_note(item):
            """结构化结果扁平化（D18）：title / content"""
            data = item.data if isinstance(item.data, dict) else {}
            polished = (data.get('content') or '').strip()
            if not polished:
                logger.error(f"流式整理失败: 未解析到正文内容, raw={ (item.raw_content or '')[:200] }")
            return {
                'title': (data.get('title') or title or '').strip(),
                'content': polished,
            }

        # 原始流为 JSON，对外无意义 → emit_raw=False，仅在 complete 返回结构化结果
        return llm_sse_response(
            client, chain=chain,
            input_vars={"content": content, "title_section": title_section},
            response_format=ResponseFormat.JSON, timeout=300,
            error_msg='AI 整理失败，请重试',
            emit_raw=False,
            post_process=_build_note,
        )
