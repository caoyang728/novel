# 从大纲提取角色：分片并行抽取 + 单分片流式展示 + 冲突字段修正

## Context

**问题 1**：大纲页「从大纲生成角色」在角色较多时必然超时。

根因（已定位）：[ApiCharacterGenerateFromOutlineView.post](file:///d:/Develop/novel/apps/characters/views.py#L1130-L1193) 把**整份大纲**一次性丢给 LLM，而提示词同时要求：
- [CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT](file:///d:/Develop/novel/apps/characters/prompts.py#L600-L628)「提取大纲中**所有**提及或暗示的角色（**包括路人**）」
- [CHARACTER_OUTPUT_SCHEMA](file:///d:/Develop/novel/apps/characters/prompts.py#L74-L97) 要求每个角色输出 **14 段 Markdown** 人设

角色一多输出 token 线性膨胀 → 单次调用墙钟超过 `timeout=600`（scene `character_design` 的 `max_tokens=64000` 也会先撞截断）。延长超时治不了本。

**问题 2**：已有角色被当成「候选」返回（标 `is_new: false` + 灰显），既占空间又没意义 —— 它们不需要被「创建」。

**目标**：
1. 把大纲切成若干分片**并行**抽取，总墙钟从「各角色耗时之和」降到「最大分片耗时」，消除超时。
2. 已有角色**默认不返回**；只有「与大纲冲突、需要修改」的才返回，并且**只覆盖冲突字段**。

## 关键决策

### 分片与并发

- **并行**，不串行：串行总时长是累加，仍会撞 600s。
- **同一时刻只展示一个分片的流**；当前分片流完后切到下一个**尚未结束**的分片，直到全部完成。
  - 切换规则用「尚未结束的」而不是「随机」：维护 `pending`（未完成集合）后直接取一个即可；「随机」只有在候选集合包含**已结束**分片时才有意义，那样还得额外做「挑到已结束 → 重挑」的兜底 —— 更复杂且无收益。
- **结果缓存**：分片按内容 hash 命中 Redis 则复用，不发 LLM 调用。重复点按钮、只改大纲一小部分时成本极低。
- **客户端在请求线程内提前构造**（`get_llm_client` 会读 ORM），每个分片一个 client，避免 worker 线程里解析用户配置，也避免共享 client。

### 关于「字段覆盖还是全量覆盖」→ **字段级覆盖**

| 字段 | 是否参与自动修正 | 理由 |
|------|------------------|------|
| `role_type` / `gender` / `age` / `identity` / `faction` / `tagline` | ✅ 白名单内 | 结构化短字段，覆盖无副作用 |
| `content` | ❌ **永不自动覆盖** | `content` 里含「经历」（逐章累积）与「成长轨迹」，全量覆盖会把已积累的内容冲掉；且大纲片段的信息量不足以重写完整人设 |
| `relationships` | ❌ | 关系是双向的，单向覆盖会破坏自洽（反向关系同步是另一套逻辑） |

需要大改人设/关系的场景，走**已有的**「AI 润色 / 角色优化」链路，不要在这里塞。
服务端强制白名单：LLM 即使返回 `content`，也会被丢弃。

### 提示词：不新增，扩写既有 `CHARACTER_FROM_OUTLINE_*`

- 复用 [CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT](file:///d:/Develop/novel/apps/characters/prompts.py#L600-L628) / `..._USER_PROMPT`，把「分片内容」当 `{outline_content}` 传入 → `apps/prompt/registry.py`、`apps/prompt/scenes.py` **无需改动**，`check_prompts` 自然仍通过。
- 冲突判断**折进分片提示词**，不另起一次调用：
  - 已有角色明细块（`{existing_characters}`）与 `{worldview}` 都在 **system** 里，N 个分片完全一致 → 可直接命中厂商前缀缓存；
  - 差异只在 **user** 的 `{outline_content}`。这与项目既有「基石上下文放 system、可命中厂商缓存」的做法一致。
- 排除规则**对齐既有的按卷提示词**：[CHARACTER_FROM_VOLUME_SYSTEM_PROMPT](file:///d:/Develop/novel/apps/characters/prompts.py#L639-L674) 本来就是「仅提取新增角色 + 排除已有角色列表」，大纲提示词是那个不一致的例外，这次拉齐。
- ⚠️ **不改** `CHARACTER_OUTPUT_SCHEMA`：它还被子模板与章节 `state_extract` 复用，冲突输出的形状只在 outline 提示词内联描述。

## 改动清单

### 1. `agent/llm_sse.py` — 让超时可中断「阻塞在队列上的主循环」

[sse_response](file:///d:/Develop/novel/agent/llm_sse.py#L55-L103) 的 `stop_event` 是内部私有变量，且超时**只在下一个事件产出时才被检测到**。新形态下主生成器会阻塞在分片队列上，不暴露该事件的话，分片卡死时响应会永久挂起。

- `sse_response` 增加可选参数 `stop_event: Optional[threading.Event] = None`（`stop_event = stop_event or threading.Event()`，为 `None` 时行为不变）。
- [BaseAPIView.sse_response](file:///d:/Develop/novel/apps/project/base.py#L212-L223) 同步透传。

主循环在 `q.get(timeout=1)` 抛 `queue.Empty` 时检查它，静默期也能按时退出并补发 `error`。

### 2. 新增 `apps/characters/services.py`

`apps/characters/` 目前没有 `services.py`，按 AGENTS.md 新建。

**2.1 `split_outline_shards(content) -> List[dict]`** → `[{'index', 'title', 'content'}]`

- `re.finditer(r'(?m)^(#{1,3})\s+(.+)$')` 切块（首个标题前的引言并入首块）。大纲是自由 Markdown，模块标题是 `## xxx`；当大纲本身有「## 第一卷…」时卷边界天然成块边界 —— 这就是「按卷/章节切分」的落点。
- 分片数 `n = clamp(ceil(len(content) / TARGET_SHARD_CHARS), 1, MAX_SHARDS)`，按累计字符数尽量均分块。
- 无标题 → 按字符数等分；短于 `MIN_SHARD_CHARS` → 1 片（与改造前行为一致）。

常量放 [apps/characters/constants.py](file:///d:/Develop/novel/apps/characters/constants.py)：`MAX_SHARDS = 4`、`TARGET_SHARD_CHARS = 6000`、`MIN_SHARD_CHARS = 2000`、`SHARD_CACHE_TTL = 86400`、`SHARD_CACHE_VERSION = 'v1'`、`MAX_EXISTING_IN_PROMPT = 60`、`CONFLICT_UPDATE_FIELDS = ('role_type','gender','age','identity','faction','tagline')`、`CONFLICT_FIELD_LABELS`。

**2.2 `_parse_shard_output(llm_content, existing_names) -> (candidates, conflicts)`**

- `code_block → [ ... ] → json.loads`，逐项按 `kind` 分流：
  - `kind == 'conflict'` → `conflicts`（需有 `name`）
  - 其他/缺省（兼容旧格式）→ `candidates`；**若 `name` 已在 `existing_names` 中则丢弃**（已有角色默认不返回）
- `conflicts` 归一化：
  - `changes` 只保留 `CONFLICT_UPDATE_FIELDS` 内的键；`content`/`relationships`/`name` 一律丢弃
  - 丢弃 `new == old` 的空改动
  - 全部改动被丢弃且没有 `reason` → 整项丢弃
  - 除 `old == new` 外的空改动（只有 `reason`）保留为**纯提示项**（用于「冲突但无法自动修正」，如大纲中角色已死亡），前端展示但不可勾选

**2.3 `merge_shard_candidates(candidates, conflicts, existing_names)`**

- 角色按 `name` 去重：保留先出现的；后者 `content` 更长则替换；空标量字段回填。
- 冲突按 `name` 合并 `changes` 的并集。
- `is_new` 统一在此重算（缓存里**不存** `is_new`，避免名字集合变化导致缓存失效）。

**2.4 `extract_characters_sharded(...) -> Generator`**

- 每个分片一个 `queue.Queue` + 一个 `threading.Thread(daemon=True)` worker
  （daemon 是为了不阻塞 gunicorn 优雅退出；分片数已被 `MAX_SHARDS` 限制，不需要线程池的池化能力）：
  ```python
  close_old_connections()
  try:
      cached = cache.get(key)
      if cached is not None:
          q.put(('cached', cached))
      else:
          for item in client.stream(messages, ResponseFormat.TEXT):
              if item.type == 'chunk' and item.data:
                  q.put(('chunk', item.data))     # 含 reasoning 增量
              elif item.type in ('text', 'json'):
                  raw = item.raw_content
          result = _parse_shard_output(raw, existing_names)
          cache.set(key, result, SHARD_CACHE_TTL)
          q.put(('result', result))
  except Exception as e:
      logger.warning(...); q.put(('error', str(e)))
  finally:
      q.put(('done', None)); close_old_connections()
  ```
- 主循环（阻塞等待当前分片，保证**不交错**）：
  ```python
  pending = list(range(len(shards)))
  while pending:
      if stop_event.is_set(): break
      idx = pending.pop(0)
      if len(shards) > 1:
          yield status(f'第 {idx+1}/{len(shards)} 个分片分析中…')
          if idx > 0: yield chunk(f'\n\n──── 分片 {idx+1}/{len(shards)} ────\n\n')
      while True:
          if stop_event.is_set(): break
          try: kind, payload = queues[idx].get(timeout=1)
          except queue.Empty: continue
          if kind == 'done': break
          elif kind == 'chunk': yield chunk(payload)
          elif kind in ('result', 'cached'): results[idx] = payload
          elif kind == 'error': shard_errors.append(...)
  ```
  所有 worker 同时起跑，轮到第 2 片时它通常已跑完 → 终端会「立刻吐出」其内容，符合「一个流完了就返回另一个」的观感。
- 合并后 `complete`；有分片失败时在 `complete` 带 `shard_errors`（**不静默吞掉部分失败**）；全部分片失败 → `error`。
- `finally` 里给 worker 置取消标志 + `close_old_connections()`。

**事件流**：
```
status（分片进度）→ chunk（仅当前分片的流）→ status → chunk → … → complete
```
`complete` 扁平载荷：`candidates` / `conflicts` / `existing_characters`（名字列表，契约不变）/ `existing_total` / `new_count` / `conflict_count` / `shard_errors`。
分片分隔符由后端以**普通 chunk 文本**下发，前端无需为它加逻辑。

### 3. `apps/characters/prompts.py` — 扩写 outline 抽取提示词

在 [CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT](file:///d:/Develop/novel/apps/characters/prompts.py#L600-L628) 里增补（**不新增占位符**，故 registry 无需改）：

- 「**已有角色列表中的角色，一律不要输出**」。
- 「唯一例外：大纲内容与该角色的既有设定**明确冲突**（定位/性别/年龄/身份/势力/标签不一致）时，输出一条冲突记录」：
  ```json
  {"kind": "conflict", "name": "李明", "reason": "冲突说明",
   "changes": {"identity": "青云门弟子", "faction": "青云门"}}
  ```
- 明确 `changes` **只允许** `role_type/gender/age/identity/faction/tagline`；**禁止**输出 `content`、`relationships`。
- 「无法用字段修正的冲突（如大纲中角色已死亡）只填 `reason`，`changes` 留空」。
- 新角色照旧走后缀 `"kind": "new"`（缺省也按新角色处理，兼容旧格式）。
- 把 `{existing_characters}` 的说明由「(定位)」升级为「定位/性别/年龄/身份/势力」明细。

[views.py 里 existing_str 的构造](file:///d:/Develop/novel/apps/characters/views.py#L1152-L1155) 同步改成明细行，上限由 20 提到 `MAX_EXISTING_IN_PROMPT = 60`：
```
- 李明｜定位：主角｜性别：男｜年龄：22｜身份：穿越者｜势力：无
```
该块在 system 中、N 片一致，可命中厂商前缀缓存。

### 4. `apps/characters/views.py`

- [ApiCharacterGenerateFromOutlineView.post](file:///d:/Develop/novel/apps/characters/views.py#L1130-L1193)：保留全部入参校验、世界观取词、已有角色列表；把「拼 messages + `llm_sse_response`」换成
  ```python
  return self.sse_response(lambda: extract_characters_sharded(...), timeout=600,
                           timeout_msg='生成超时（{timeout}秒），已生成的内容未保存，请稍后重试')
  ```
  两个 `400`（无锁定大纲 / 大纲为空）**原样保留**，前端行为不变。
- [`_parse_candidates`](file:///d:/Develop/novel/apps/characters/views.py#L1195-L1228) **原地保留**：`ApiCharacterGenerateFromVolumeView` 与 `apps/characters/tests/test_helpers.py` 仍在用。
- `ApiCharacterGenerateFromVolumeView`（按卷抽取，输入本就小）**不动**。
- [ApiCharacterBatchCreateView](file:///d:/Develop/novel/apps/characters/views.py#L1305-L1391) 扩展为「批量创建 + 冲突字段修正」，**不新增端点**（前端仍一次请求）：
  - 新增可选入参 `updates: [{name, changes}]`；`characters` 路径完全不变。
  - 按 `name` 取未删除角色；不存在 → 记 error。服务端再次按 `CONFLICT_UPDATE_FIELDS` 过白名单。
  - `save(update_fields=[...])`；`transaction.on_commit` 里 `sync_characters_bulk(updated_pks)` 重建索引（这些字段参与索引文本）。
  - 返回新增 `updated: [{id, name}]` / `updated_count`（现有键一个不动）。

### 5. 前端 `frontend/src/views/character/components/CharacterCandidateModal.vue`

**进度文案**：`fetchCandidates()` 的 `streamRequestRaw` options 增加 `onEvent`，新增 `streamingLabel` ref（模板 `.streaming-label` 绑定它，不再写死），`evt.type === 'status'` 时更新。

**冲突卡片**（新分支，与 `.candidate-card` 并列）：
- 头部：角色名 + `需修改` tag（warning 色）+ 冲突 `reason` 文本
- 逐条 `changes`：`{{ label }}：<旧值> → <新值>`，每行一个 checkbox（默认勾选）；`old/new` 由后端算好，前端无需额外数据
- 无 `changes` 的纯提示项：只显示 `reason`，无 checkbox、不可操作

**汇总条**：改为「共识别 N 个角色 / 新角色 X / 已有 M 个（无冲突）/ 需修正 Y」。

**提交**：footer 按钮文案 `创建 {{selectedNewCount}} 个角色 · 修正 {{selectedChangeCount}} 处`；body 变成
```js
{ characters: [...], updates: [{ name, changes: { identity: '...' } }] }
```
`updates` 只带勾选中的字段。

**结果阶段**：显示「成功创建 N 个角色 / 已更新 M 个角色」。

**保留本轮已完成的 3 项布局修复**：`.streaming-terminal` 占满剩余高度、`.candidate-body` flex 传递层、`.card-details`/`.card-content-preview` 的 `item.is_new` 条件（冲突卡片走独立分支，不复用它们）。

## 验证

1. **单测**（加到 `apps/characters/tests/`，沿用现有 `_FakeLLMClient` + `_read_sse` + `@patch('apps.characters.views.get_llm_client')` 模式）：
   - `split_outline_shards`：无标题按长度切 / 有 `## 卷` 标题按块切 / 短内容 1 片 / 片数 ≤ `MAX_SHARDS`
   - `_parse_shard_output`：`kind` 分流；**已在 `existing_names` 里的新角色被丢弃**；冲突项 `content`/`relationships` 被白名单剔除；`old == new` 的空改动被剔除；只有 `reason` 的项保留为纯提示
   - `merge_shard_candidates`：跨分片同名去重、保留 `content` 更长的、冲突 `changes` 取并集、`is_new` 重算
   - `extract_characters_sharded`：同一时刻只有一个分片的 chunk（不交错）、缓存命中不发 LLM、部分分片失败仍汇总、全失败发 `error`
   - 接口级：`complete` 扁平结构含 `conflicts` / `conflict_count` / `shard_errors`；`status` 事件存在
   - `ApiCharacterBatchCreateView` 的 `updates`：白名单外字段被忽略、不存在的角色记 error、`updated_count` 正确、只创建不更新/只更新不创建两条路径
   ```
   docker compose exec django python manage.py test apps.characters.tests --keepdb -v2
   docker compose exec django coverage run --source='apps/characters' manage.py test apps.characters.tests --keepdb && docker compose exec django coverage report -m
   ```
   目标：`services.py` ≥90%，`views.py` 改动部分 ≥80%，整体 ≥80%。
2. **回归**：`docker compose exec django python manage.py test --keepdb`；`check_prompts`（未动注册表，应仍通过）。
3. **浏览器**（项目 58，大纲 v1 已锁定且有内容）：
   - 打开弹窗 → `.streaming-label` 显示分片进度、终端出现「──── 分片 N/M ────」分隔、文字持续增长且**不交错**
   - `complete` 后：新角色卡片可勾选；已有且无冲突的角色**不出卡片**（只体现在汇总条计数）；冲突角色出现「需修改」卡片且字段行为 `旧 → 新`
   - 复测**弹窗滚动**（本项目当前唯一未证实的验证点：上次 `.candidate-list` 内容没超出容器所以测不出滚动，分片方案会产生更多候选）
   - 点「创建/修正」→ 结果阶段正确；已有角色的 `content`（经历）**未被改动**
   - 再点一次按钮 → `status` 提示命中缓存、无新 LLM 调用
4. **收尾**：`npm run build`；清理测试数据（项目 58 的角色 `李明` id=57 等）。