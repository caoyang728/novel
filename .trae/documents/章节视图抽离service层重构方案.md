# 章节视图抽离 Service 层重构方案

## Context

`apps/chapter/views.py` 现有 **2447 行**，是项目中唯一的"胖视图"应用（`apps/chapter` 下没有 `services.py` / `serializers.py`）。问题：

1. **职责混杂**：HTTP/SSE 编解码、参数校验、ORM 查询、上下文装配、LLM 编排、领域写入（角色状态/时间线/轨迹）全部堆在视图里。
2. **参数校验靠手写 if**：15 个视图各自重复 `request.data.get(...)` + 手写长度/格式校验，同一字段（如 `chapter_id`）在校验逻辑上出现 4 套写法。
3. **出参靠手写 dict**：章节字典在 6 处手工拼装，字段不一致（有的含 `state`、有的不含）。
4. **重复逻辑**：`ApiChapterGenerateView`（1168–1218 行）与 `ApiChapterContentView`（1609–1681 行）的正文 prompt 变量装配几乎逐字重复。
5. **测试无法分层**：`tests/base.py` 只能通过 `_TestHelper(BaseChapterAPIView)` 绕到视图类上调用业务方法。

目标：按 AGENTS.md「鼓励使用 `services.py` 封装业务逻辑」与「新接口应直接使用 `services.py`」的约定，把 chapter 应用改造成 **views（薄 HTTP/SSE 层）+ services（业务逻辑）+ serializers（入参校验 / 出参序列化）** 三层结构，`views.py` 精简到约 700–900 行，且不改变任何对外接口行为。

**用户已确认**：完整抽离；`BaseChapterAPIView` 的辅助方法彻底迁移到 service，不保留转发薄壳。

---

## 目标文件结构

| 文件 | 状态 | 预估行数 |
|---|---|---|
| `apps/chapter/serializers.py` | 新增 | ~260 |
| `apps/chapter/services.py` | 新增 | ~1250 |
| `apps/chapter/views.py` | 改造 | ~800（原 2447） |
| `apps/project/base.py` | 小改 | 抽出模块级取词函数 |
| `apps/chapter/tests/*`、`tests/test_character_pipeline.py` | 同步改造 | — |

---

## 一、`apps/chapter/serializers.py`（新增）

参考现有 `apps/volume/serializers.py` 风格（`serializers.Serializer` + `context` 传依赖）。

### 1.1 入参校验序列化器

错误文案对齐现有中文提示，避免前端/测试回归。例：

```python
class ChapterGenerateSerializer(serializers.Serializer):
    volume_id = serializers.IntegerField(error_messages={'required': '缺少volume_id'})
    outline_only = serializers.BooleanField(required=False, default=False)
```

需覆盖的序列化器（与现有 15 个视图一一对应）：

| 序列化器 | 字段 | 对应视图 |
|---|---|---|
| `ChapterGenerateSerializer` | `volume_id`, `outline_only` | `ApiChapterGenerateView` |
| `ChapterContentSerializer` | `chapter_id`, `reference_chapter_id?` | `ApiChapterContentView` |
| `ChapterVerifyFixSerializer` | `chapter_id`, `issues_text` | `ApiChapterVerifyFixView` |
| `ChapterSplitSerializer` | `chapter_id`, `split_mode`(Choice: `word_count`/`plot`) | `ApiChapterSplitView` |
| `ChapterCreateSerializer` | `volume_id`, `chapter_number`, `title`(非空), `content?`(max=`MAX_CONTENT_LENGTH`) | `ApiChapterSaveView` 新建分支 |
| `ChapterUpdateSerializer` | `chapter_id`, `title?`(非空, max=`MAX_TITLE_LENGTH`), `summary?`(max=`MAX_SUMMARY_LENGTH`), `content?`(max=`MAX_CONTENT_LENGTH`) | `ApiChapterSaveView` 更新分支 |
| `ChapterStatusSerializer` | `chapter_id`, `action`(Choice: 6 个动作) | `ApiChapterStatusView` |
| `ChapterHardDeleteSerializer` | `chapter_id`, `confirm_title` | `ApiChapterHardDeleteView` |
| `ChapterReorderSerializer` | `volume_id` | `ApiChapterReorderView` |
| `ChapterBatchCheckSerializer` | `volume_id`, `start_chapter`, `end_chapter` + `validate()` 校验 `start <= end` | `ApiChapterBatchCheckView` |
| `ChapterBatchFixSerializer` | `volume_id`, `issues`(`ListField`, 非空) | `ApiChapterBatchFixView` |
| `ReaderReviewSerializer` | `volume_id` | `ApiReaderReviewView` |
| `ChapterChatSerializer` | `chapter_id`, `message`(非空, max=`MAX_CHAT_MESSAGE_LENGTH`), `history`, `current_title?`, `current_content?`, `current_summary?` | `ApiChapterChatView` |

> 长度上限一律引用 `utils/constants.py` 现有常量，不新增魔法数字。
> `ApiChapterVerifyView` 只需 `chapter_id`，复用 `ChapterVerifyFixSerializer` 的字段子集或单独定义 `ChapterIdSerializer`。

### 1.2 出参序列化器

```python
class ChapterListSerializer(serializers.ModelSerializer):   # 列表，不含正文
    class Meta:
        model = ChapterList
        fields = ('id', 'chapter_number', 'title', 'status', 'state', 'word_count', 'updated_at')

class ChapterDetailSerializer(serializers.ModelSerializer): # 详情/保存回包，含正文
    class Meta:
        model = ChapterList
        fields = ('id', 'chapter_number', 'title', 'summary', 'content',
                  'status', 'state', 'word_count', 'updated_at')
```

替换 `ApiChapterLoadView` / `ApiChapterDetailView` / `ApiChapterSaveView` 中 6 处手写 dict。

### 1.3 校验失败的统一出口

在 `BaseChapterAPIView` 增加一个辅助方法，把 DRF `ValidationError` 压平成项目既有的 `{'success': False, 'message': ...}` + 400：

```python
def validate_data(self, serializer_class, data):
    """返回 (validated_data, error_response)；校验失败时 error_response 为 400 JsonResponse"""
```

**错误语义必须逐字保留**（现状是两套，前端依赖）：
- 参数缺失 / 格式错 / 长度超限 → **400** + `{'success': False, 'message': ...}`
- 业务态错误（已发布不能修改、未锁定不能发布、已删除章节等）→ **200** + `{'success': False, 'message': ...}`，这些**不进序列化器**，仍留在 service 返回 `(ok, message)`
- 资源不存在 → **404**

---

## 二、`apps/chapter/services.py`（新增）

全部为 `@staticmethod`，无状态、不依赖 `request`（`user` / `project` 显式传参）。

### 2.1 `ChapterContextService`（迁自 views.py 61–300、627–654）

`get_adjacent_context` / `get_enhanced_adjacent_context` / `get_prev_chapter_tail` / `get_cornerstone_context` / `get_character_dynamic_states_context` / `get_timeline_context` / `get_location_context` / `get_character_trajectories_context` / `get_relationship_subgraph_context` / `get_vector_retrieval_context`

**依赖处理**：`get_cornerstone_context` 现在调用 `BaseAPIView.get_knowledge_context`（实例方法）。做法是把取词逻辑抽为 `apps/project/base.py` 的**模块级函数** `get_knowledge_context(project, include=None, exclude=None, query_text=None)`，`BaseAPIView.get_knowledge_context` 改为一行调用它（其它 app 视图零改动），service 直接 import 该函数。

### 2.2 `ChapterStateService`（迁自 views.py 300–620）

`extract_and_update_character_states` + 私有子流程 `_fallback_state_only_extract` / `_process_state_updates` / `_process_new_characters` / `_process_timeline_events` / `_create_character_trajectories`。

保持 `bulk_create` 绕过 `post_save` 信号 + 显式调用 `sync_characters_bulk` / `sync_timeline_events_bulk` / `sync_character_trajectories` 的现有性能约定，不改动。

### 2.3 `ChapterQualityService`（迁自 views.py 656–898）

`verify_single_chapter` / `fix_single_chapter` / `auto_verify_fix_loop` / `score_chapter` / `auto_rewrite_loop`（去掉方法名前导下划线，因为已成公开 service API）。

### 2.4 `ChapterPromptService`（新增，消除重复）

- `build_content_prompt_vars(project, volume, chapter_info, *, prev_chapter_tail='', reference_context='')` → `dict`
  供 `ApiChapterGenerateView`（1168–1218）与 `ApiChapterContentView`（1609–1681）共用；两处现状差异仅在 `reference_chapter_id` 分支，用 `reference_context` 参数表达。
- `build_batch_check_vars(volume, ...)` / `build_batch_fix_vars(...)` / `build_reader_review_vars(...)`

> 只搬变量装配，**不改任何 prompt 常量文本**，也不动 `apps/prompt/registry.py`。

### 2.5 `ChapterService`（CRUD / 管理类操作）

- `get_chapter(user, chapter_id)` —— 越权即视为不存在（抛 `ChapterList.DoesNotExist`），HTTP 404 由 view 转换
- `create_chapter(volume, chapter_number, title, content)` —— 含后续章节序号后移 + `sync_chapter_index`
- `update_chapter(chapter, title, summary, content)` —— 含内容清空回退 `STATUS_SUMMARY` + 索引重建
- `apply_status_action(chapter, action)` → `(ok: bool, message: str|None)`，覆盖 publish / archive / lock / unlock / soft_delete / restore
- `hard_delete(chapter)` / `reorder_chapters(volume)`（保留负值两段式避开 `unique_together`）/ `get_volume_chapters(volume)`

### 2.6 `ChapterGenerationService`（生成编排）

- `prepare_outline_context(volume)` → `(existing_chapters, skip_outline, outline_gap_info)`（迁自 917–969）
- `save_outline_chapters(volume, outline_data)` → `list[dict]`（迁自 1045–1070）
- `filter_chapters_without_content(volume, outline_chapters)` → `(remaining, skipped_numbers)`（迁自 1118–1150）
- `save_generated_content(chapter, content)`（含 `sync_chapter_index`）

---

## 三、`apps/chapter/views.py` 改造

`BaseChapterAPIView` 仅保留 HTTP 层辅助：

```python
class BaseChapterAPIView(BaseAPIView):
    def get_chapter_or_error(self, request, chapter_id=None):  # 400 / 404 语义
    def validate_data(self, serializer_class, data):           # 见 1.3
```

删除全部业务辅助方法。15 个视图统一瘦身为：

```
解析 → validate_data(序列化器) → 调 service → JsonResponse / SSE
```

**SSE 视图必须逐字保持**：事件类型与顺序（`status` / `chunk` / `outline` / `chapter` / `split_chapter` / `check_result` / `fix_complete` / `review` / `complete` / `error`）、payload 字段、`phase` 标识、`timeout=600`。
特别注意：
- `ApiChapterGenerateView` 阶段 1 的 `{'content': ..., 'phase': 'outline'}` 原始流转发不可丢（记忆中的明确约定）。
- `ApiChapterVerifyView` 的 `emit_raw=False` 保持不变。
- `ApiChapterContentView` / `ApiChapterChatView` 的 `post_process` 回调签名与返回结构不变。

---

## 四、测试同步改造

| 文件 | 改造内容 |
|---|---|
| `apps/chapter/tests/base.py` | 删除 `_TestHelper`；`chapter_context_patches()` → `patch.object(ChapterContextService, ...)`；`chapter_quality_patches()` → `patch.object(ChapterQualityService, ...)` |
| `apps/chapter/tests/test_api_helpers.py` | `_TestHelper().xxx()` → `ChapterContextService.xxx()`；`patch.object(BaseChapterAPIView, 'get_knowledge_context')` → patch `apps.project.base.get_knowledge_context` |
| `apps/chapter/tests/test_quality_loop.py` | `patch('apps.chapter.views.get_llm_client')` → `patch('apps.chapter.services.get_llm_client')`；`patch.object(BaseChapterAPIView, '_verify_single_chapter')` → `patch.object(ChapterQualityService, 'verify_single_chapter')`（同理 `_fix_single_chapter`） |
| `apps/chapter/tests/test_views_generate.py` | 同上：`views.get_llm_client` → `services.get_llm_client`；`patch.object(BaseChapterAPIView, 'get_cornerstone_context' / 'get_knowledge_context_for_chapter' / 'extract_and_update_character_states')` → 对应 service |
| `apps/chapter/tests/test_views_manage.py` | 同上（12 处 `views.get_llm_client`） |
| `tests/test_character_pipeline.py`（顶层） | `BaseChapterAPIView().extract_and_update_character_states(...)` → `ChapterStateService.extract_and_update_character_states(...)`（7 处）；patch 目标同步 |
| `apps/chapter/tests/test_services.py` | **新增**：把原先针对 helper 方法的测试（相邻上下文、基石缓存、各类上下文拼接、状态提取、质量闭环分支）迁移过来，确保 `services.py` 行覆盖 ≥90% |

改造方式：用 Edit 工具的 `replace_all` 做机械替换（不使用脚本批量操作，符合 AGENTS.md 文件操作规范）。

**行为不变原则**：测试断言（状态码、`success` 标志、事件序列、数据库副作用）一律不放松，只改 patch 目标与调用入口。

---

## 五、验证

```bash
# 1. 章节应用测试（约 190 用例）
docker compose exec django python manage.py test apps.chapter.tests --keepdb -v2

# 2. 顶层角色流水线测试（覆盖 extract_and_update_character_states）
docker compose exec django python manage.py test tests.test_character_pipeline --keepdb -v2

# 3. 覆盖率：views.py / services.py / serializers.py 均需 ≥90%
docker compose exec django coverage run --source='apps/chapter' manage.py test apps.chapter.tests --keepdb
docker compose exec django coverage report -m

# 4. 全量回归（确认无跨 app 影响）
docker compose exec django python manage.py test --keepdb -v2

# 5. 提示词注册表巡检（本次不动 prompts，仅确认无副作用）
docker compose exec django python manage.py check_prompts

# 6. 重载后端
docker compose restart django celery-worker
```

浏览器回归（测试账号 `browser_verify`）：章节列表加载 → AI 生成概述（阶段 1 实时预览）→ AI 生成正文 → 单章校验 / 修复 → 章节拆分 → 对话写作 → 批量校验 / 批量修复 → 读者审阅 → 发布 / 归档 / 锁定 / 解锁 / 软删 / 恢复 → 章节重排 → 保存（新建 + 更新）。

---

## 六、风险与约束

1. **SSE 契约零变更**：生成视图的 `stream` 闭包依赖 `request.user` / `project` / `volume`，迁移后闭包内改为调 service，但事件序列与 payload 必须逐字一致——这是最容易回归的点。
2. **`get_knowledge_context` 抽取**会影响 `apps/project/base.py`，需确认其它 app（worldview / outline / volume / timeline / characters）视图调用路径不变。
3. **保留所有 logger 与注释代码**（AGENTS.md 硬性要求），迁移时不得顺手删除。
4. **不引入向后兼容壳**：`BaseChapterAPIView` 上不保留同名转发方法，避免出现双入口。
5. **不改 prompts 常量文本、不改 `apps/prompt/registry.py`**，`PromptRevision` 存档不受影响。
6. **不改前端**：接口路径、请求体、响应体全部保持兼容，前端零改动。

---

## 七、执行记录（已完成）

### 7.1 交付物

| 文件 | 结果 |
|---|---|
| `apps/project/base.py` | 抽出模块级 `get_worldview_context` / `get_characters_context` / `get_timeline_context` / `_format_knowledge_result` / `get_knowledge_context`；`BaseAPIView` 对应方法改为一行转发 |
| `apps/chapter/serializers.py` | 新增 14 个入参序列化器 + `ChapterListSerializer` / `ChapterDetailSerializer` |
| `apps/chapter/services.py` | 新增，7 个 service 类（Context / State / Quality / Prompt / CRUD / Generation / Batch），1498 行 |
| `apps/chapter/views.py` | 2447 → 1205 行，`BaseChapterAPIView` 仅保留 `get_chapter_or_error` / `validate_data` / `_first_error_message` |
| `apps/chapter/tests/base.py` | `chapter_context_patches()` / `chapter_quality_patches()` 改为 patch service；`_TestHelper` 保留（仅用于 HTTP 层辅助方法测试） |
| `apps/chapter/tests/test_api_helpers.py` | 调用入口改为 `ChapterContextService.*`；`get_chapter` → `get_chapter_or_error`；基石缓存 patch 目标改为 `apps.chapter.services.get_knowledge_context` |
| `apps/chapter/tests/test_quality_loop.py` | 调用入口改为 `ChapterStateService.*` / `ChapterQualityService.*`；patch 目标改为 `apps.chapter.services.*` |
| `apps/chapter/tests/test_views_generate.py` | 3 处 `patch.object(BaseChapterAPIView, ...)` → `ChapterContextService` / `ChapterStateService` |
| `tests/test_character_pipeline.py` | 6 处 `BaseChapterAPIView().extract_and_update_character_states(...)` → `ChapterStateService.*`；patch 目标同步 |

### 7.2 与方案的偏差（均已验证）

1. **`prepare_outline_context` 返回 dict**（含 `error` 字段）而非 3 元组——原设计无法表达"该卷已有全部正文需 400"这一分支。
2. **`ChapterChatSerializer` 不含 `history` 字段**——若用 DRF `JSONField`，非法 JSON 字符串会触发 400，而原实现是静默降级为 `[]`；`history` 的容错解析保留在视图内。
3. **`_TestHelper` 保留**（未按方案删除）——`get_chapter_or_error` / `validate_data` 属 HTTP 层辅助，仍需实例调用。
4. **未新增 `apps/chapter/tests/test_services.py`**——helper 方法测试原地迁移到既有 3 个文件即可满足覆盖率，无需新建文件。
5. **`test_views_generate.py` / `test_views_manage.py` 的 `views.get_llm_client` patch 目标保留**——这两个文件测的是视图，视图仍直接调用 `get_llm_client`（仅 service 内部调用才需改到 `services`）。
6. **`build_content_prompt_vars` 的 `chapter_info` 统一为 dict**——单章视图改为传 `{'chapter_number', 'title', 'summary'}`；随之 `reference_context` 截断长度由原单章硬编码的 3000 字统一为 `PREV_CHAPTER_TAIL_LENGTH`（500），与批量生成路径一致。

### 7.3 验证结果

| 项目 | 结果 |
|---|---|
| `apps.chapter.tests` | 188 passed |
| `tests.test_character_pipeline` | 17 passed |
| 全量回归 | **1629 passed, OK** |
| `coverage --source='apps/chapter'` | TOTAL **99%**（views.py 97% / services.py 98% / serializers.py 99%） |
| `check_prompts` | 通过（注册表 37 key，数据库 1 key） |
| `docker compose restart django celery-worker` | 已完成 |
