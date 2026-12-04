"""提示词清单 API 测试

架构定位：`apps.prompt` 只做「提示词清单 + 优化结果
存档展示」。提示词的运行时真源是各 app 的 `prompts.py` 常量，采纳优化结果的方式是
「人工复制 → 改代码 → 重启」，因此**没有新建 / 激活 / 回滚接口**，`PromptRevision`
也不参与运行时取词。

覆盖用例：
- 未登录 401；
- 列表：全量返回、版本计数、软删除过滤、app / group / keyword / editable 过滤；
- 详情：代码版本正文 + 存档历史，未知 key 404；
- 单版本详情：读取 / 未知 404；软删除后不再出现在历史里；
- 试渲染：占位符替换、`{{` 还原、未匹配变量上报、system 后缀渲染、未知 key 404、超长 400。
"""
import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.prompt.models import PromptRevision
from apps.prompt.registry import PROMPT_REGISTRY, get_prompt_def
from apps.prompt.services import MAX_PROMPT_LENGTH
from apps.prompt.views import (
    ApiPromptDetailView,
    ApiPromptListView,
    ApiPromptRenderView,
    ApiPromptRevisionDetailView,
)

User = get_user_model()


class PromptRegistryApiTestCase(TestCase):
    """公共基类：请求构造与端点封装"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = User.objects.create_user(username='prompt_user', password='testpass123')

    # ---------- 请求构造 ----------

    def _request(self, method, path, data=None, auth=True):
        if method == 'get':
            request = self.factory.get(path)
        elif method == 'delete':
            request = self.factory.delete(path)
        else:
            request = self.factory.post(path, data=data or {}, format='json')
        if auth:
            force_authenticate(request, user=self.user)
        return request

    @staticmethod
    def _body(response):
        # 直接调用视图时 DRF Response 不会自动渲染，需显式 render 后才能读 content
        if hasattr(response, 'render') and not getattr(response, 'is_rendered', True):
            response.render()
        return json.loads(response.content)

    # ---------- 端点封装 ----------

    def _list(self, query='', auth=True):
        request = self._request('get', f'/api/prompts/{query}', auth=auth)
        return ApiPromptListView.as_view()(request)

    def _detail(self, key, auth=True):
        request = self._request('get', f'/api/prompts/{key}/', auth=auth)
        return ApiPromptDetailView.as_view()(request, key=key)

    def _render(self, key, payload=None, auth=True):
        request = self._request('post', f'/api/prompts/{key}/render/', data=payload or {}, auth=auth)
        return ApiPromptRenderView.as_view()(request, key=key)

    def _revision(self, revision_id, auth=True):
        request = self._request('get', f'/api/prompts/revisions/{revision_id}/', auth=auth)
        return ApiPromptRevisionDetailView.as_view()(request, revision_id=revision_id)

    def _delete(self, revision_id, auth=True):
        request = self._request('delete', f'/api/prompts/revisions/{revision_id}/', auth=auth)
        return ApiPromptRevisionDetailView.as_view()(request, revision_id=revision_id)

    # ---------- 数据构造 ----------

    def _create_revision(self, key='note.polish', version=1, **kwargs):
        """直接落库一条存档版本（等价于优化任务 apply 的结果）"""
        defaults = {
            'system_prompt': 'DB System',
            'user_prompt_template': 'DB User {content} {title_section}',
            'note': '直接落库',
        }
        defaults.update(kwargs)
        return PromptRevision.objects.create(key=key, version=version, **defaults)


class AuthTest(PromptRegistryApiTestCase):
    """鉴权"""

    def test_list_requires_auth(self):
        self.assertEqual(self._list(auth=False).status_code, 401)

    def test_delete_requires_auth(self):
        revision = self._create_revision()
        self.assertEqual(self._delete(revision.pk, auth=False).status_code, 401)


class ListApiTest(PromptRegistryApiTestCase):
    """列表接口"""

    def test_list_returns_all_registered(self):
        body = self._body(self._list())
        self.assertTrue(body['success'])
        self.assertEqual(
            {p['key'] for p in body['prompts']},
            set(PROMPT_REGISTRY.keys()),
        )
        # 列表不返回正文
        self.assertNotIn('code_system_prompt', body['prompts'][0])

    def test_list_reflects_version_count(self):
        self._create_revision(key='note.polish', version=1)
        self._create_revision(key='note.polish', version=2)
        rows = {p['key']: p for p in self._body(self._list())['prompts']}
        self.assertEqual(rows['note.polish']['version_count'], 2)
        self.assertEqual(rows['note.polish']['latest_version'], 2)
        self.assertEqual(rows['chapter.content_generate']['version_count'], 0)
        self.assertIsNone(rows['chapter.content_generate']['latest_version'])

    def test_soft_deleted_excluded_from_version_count(self):
        self._create_revision(key='note.polish', version=1, is_deleted=True)
        rows = {p['key']: p for p in self._body(self._list())['prompts']}
        self.assertEqual(rows['note.polish']['version_count'], 0)

    def test_filter_by_app(self):
        body = self._body(self._list('?app=note'))
        self.assertEqual([p['key'] for p in body['prompts']], ['note.polish'])

    def test_filter_by_group(self):
        body = self._body(self._list('?group=随手记'))
        self.assertEqual([p['key'] for p in body['prompts']], ['note.polish'])

        body = self._body(self._list('?group=卷'))
        expected = {k for k, d in PROMPT_REGISTRY.items() if d.group == '卷'}
        self.assertEqual({p['key'] for p in body['prompts']}, expected)

    def test_filter_by_keyword(self):
        body = self._body(self._list('?keyword=体积'))
        self.assertEqual(body['prompts'], [])

        body = self._body(self._list('?keyword=single_generate'))
        self.assertEqual([p['key'] for p in body['prompts']], ['volume.single_generate'])

    def test_filter_by_editable(self):
        non_editable_count = sum(1 for d in PROMPT_REGISTRY.values() if not d.editable)
        body = self._body(self._list('?editable=false'))
        self.assertEqual(len(body['prompts']), non_editable_count)

        body = self._body(self._list('?editable=true'))
        self.assertEqual(
            len(body['prompts']),
            sum(1 for d in PROMPT_REGISTRY.values() if d.editable),
        )


class DetailApiTest(PromptRegistryApiTestCase):
    """详情接口"""

    def test_detail_returns_code_and_history(self):
        revision = self._create_revision(key='note.polish', version=1)
        body = self._body(self._detail('note.polish'))
        self.assertTrue(body['success'])
        self.assertEqual(body['name'], '随手记润色')
        self.assertEqual(body['app'], 'note')
        self.assertEqual(body['code_system_prompt'], get_prompt_def('note.polish').system_prompt)
        self.assertEqual(body['code_user_prompt_template'], get_prompt_def('note.polish').user_prompt_template)
        self.assertEqual(body['version_count'], 1)
        self.assertEqual([r['id'] for r in body['revisions']], [revision.pk])
        # 版本历史摘要不含正文
        self.assertNotIn('system_prompt', body['revisions'][0])
        # 无「激活 / 生效」语义
        self.assertNotIn('current_source', body)
        self.assertNotIn('active_revision_id', body)
        # 变量元数据齐全
        self.assertEqual(
            [v['name'] for v in body['variables']], ['title_section', 'content']
        )

    def test_detail_unknown_key_404(self):
        self.assertEqual(self._detail('not.exist').status_code, 404)

    def test_detail_without_revision(self):
        body = self._body(self._detail('note.polish'))
        self.assertEqual(body['version_count'], 0)
        self.assertEqual(body['revisions'], [])


class RevisionDetailApiTest(PromptRegistryApiTestCase):
    """单版本详情接口"""

    def test_revision_detail_real(self):
        created = self._create_revision(key='note.polish', version=1)
        revision = self._body(self._revision(created.pk))['revision']
        self.assertEqual(revision['id'], created.pk)
        self.assertEqual(revision['version'], 1)
        self.assertEqual(revision['source'], PromptRevision.SOURCE_OPTIMIZATION)
        self.assertEqual(revision['system_prompt'], 'DB System')
        self.assertNotIn('is_active', revision)

    def test_revision_detail_unknown_404(self):
        self.assertEqual(self._revision(999999).status_code, 404)

    def test_revision_detail_soft_deleted_404(self):
        revision = self._create_revision(key='note.polish', version=1, is_deleted=True)
        self.assertEqual(self._revision(revision.pk).status_code, 404)


class DeleteApiTest(PromptRegistryApiTestCase):
    """软删除接口（D-23）"""

    def test_delete_soft_deletes_and_hides_from_history(self):
        kept = self._create_revision(key='note.polish', version=1)
        target = self._create_revision(key='note.polish', version=2)

        response = self._delete(target.pk)
        self.assertEqual(response.status_code, 200)

        # 记录仍在（软删除）
        target.refresh_from_db()
        self.assertTrue(target.is_deleted)
        # 不再出现在版本历史
        body = self._body(self._detail('note.polish'))
        self.assertEqual([r['id'] for r in body['revisions']], [kept.pk])

    def test_delete_twice_404(self):
        revision = self._create_revision(key='note.polish', version=1)
        self.assertEqual(self._delete(revision.pk).status_code, 200)
        self.assertEqual(self._delete(revision.pk).status_code, 404)

    def test_delete_unknown_404(self):
        self.assertEqual(self._delete(999999).status_code, 404)


class RenderApiTest(PromptRegistryApiTestCase):
    """试渲染接口"""

    def test_render_with_variables(self):
        body = self._body(self._render('note.polish', {
            'system_prompt': 'S',
            'user_prompt_template': 'U {content} {title_section}',
            'variables': {'content': '正文', 'title_section': '标题行'},
        }))
        self.assertTrue(body['success'])
        self.assertEqual(body['system_prompt'], 'S')
        self.assertEqual(body['user_prompt_template'], 'U 正文 标题行')
        self.assertEqual(body['unmatched_variables'], [])

    def test_render_defaults_to_code_constants(self):
        body = self._body(self._render('note.polish', {'variables': {}}))
        definition = get_prompt_def('note.polish')
        self.assertEqual(body['system_prompt'], definition.system_prompt)
        # `{{` 被还原为 `{`（D-27）
        self.assertIn('{"title"', body['user_prompt_template'])

    def test_render_reports_unmatched_variables(self):
        body = self._body(self._render('note.polish', {'variables': {'content': '正文'}}))
        self.assertEqual(body['unmatched_variables'], ['title_section'])

    def test_render_includes_rendered_system_suffix(self):
        """带固定段的提示词（世界观）：固定段一并渲染返回，占位符已替换"""
        body = self._body(self._render('worldview.doc_build', {
            'variables': {
                'novel_name': '灵气复苏', 'current_doc': '# 世界观', 'user_input': '补充境界',
                'genre_guide': '本世界观为【玄幻/仙侠】题材',
            },
        }))
        self.assertIn('灵气复苏', body['system_prompt_suffix'])
        self.assertIn('# 世界观', body['system_prompt_suffix'])
        self.assertIn('本世界观为【玄幻/仙侠】题材', body['system_prompt_suffix'])
        self.assertNotIn('{novel_name}', body['system_prompt_suffix'])
        self.assertNotIn('{current_doc}', body['system_prompt_suffix'])
        self.assertNotIn('{genre_guide}', body['system_prompt_suffix'])
        self.assertEqual(body['unmatched_variables'], [])

    def test_render_reports_unmatched_genre_guide(self):
        """题材骨架未填值时如实上报（前端据此提示补全）"""
        body = self._body(self._render('worldview.doc_build', {
            'variables': {'novel_name': '灵气复苏', 'current_doc': '', 'user_input': '补充境界'},
        }))
        self.assertEqual(body['unmatched_variables'], ['genre_guide'])
        self.assertIn('{genre_guide}', body['system_prompt_suffix'])

    def test_render_without_suffix_returns_empty(self):
        """无固定后缀的提示词返回空字符串，前端据此隐藏后缀区块"""
        body = self._body(self._render('note.polish', {'variables': {}}))
        self.assertEqual(body['system_prompt_suffix'], '')

    def test_render_unknown_key_404(self):
        self.assertEqual(self._render('not.exist', {}).status_code, 404)

    def test_render_too_long_400(self):
        response = self._render('note.polish', {'system_prompt': 'a' * (MAX_PROMPT_LENGTH + 1)})
        self.assertEqual(response.status_code, 400)


class ServiceQueryTest(PromptRegistryApiTestCase):
    """服务层直接调用的边界（补齐 serializer 提前拦截而漏掉的分支）"""

    def test_service_list_ignores_blank_filters(self):
        """app / group / keyword / editable 为空串时不过滤"""
        from apps.prompt.services import PromptRegistryService

        prompts = PromptRegistryService.list_prompts({
            'app': '', 'group': '', 'keyword': '', 'editable': '',
        })
        self.assertEqual(len(prompts), len(PROMPT_REGISTRY))

    def test_service_resolve_unknown_raises(self):
        from apps.prompt.services import PromptRegistryService

        with self.assertRaises(PromptRevision.DoesNotExist):
            PromptRegistryService.resolve_revision(999999)
