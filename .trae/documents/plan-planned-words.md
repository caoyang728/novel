# 项目创建：每章最低字数默认 3000 + 新增「计划小说字数」

## Context

创建/编辑项目表单里已有「每章最低字数」，但存在两处问题：

1. **前端默认值是 1000**（[ProjectFormModal.vue](file:///d:/Develop/novel/frontend/src/components/project/ProjectFormModal.vue#L125)），而模型默认值是 3000（[models.py](file:///d:/Develop/novel/apps/project/models.py#L36)），两者不一致。
2. **创建接口根本没接收该字段**（[ApiProjectCreateView](file:///d:/Develop/novel/apps/project/views.py#L606) 只读 title/description/genre），且前端创建 payload 也没带它（[IndexView.vue](file:///d:/Develop/novel/frontend/src/views/home/IndexView.vue#L239-L243)）。所以用户在创建时设置的字数被**静默丢弃**，只有编辑保存才生效。

同时需要新增「计划小说字数」输入框，用来告诉 LLM 全书的目标体量；`0` 表示不约束、由 LLM 自行决定。

## 已确认的决策

| 项 | 决策 |
|---|---|
| 消费范围 | 大纲构建 + 卷结构分析（Phase 1） |
| 默认值 | 输入框留空，视为 0 |
| 单位 | 输入框用「万字」，API 与数据库统一存「字」（100 万字 → 1000000） |
| 注入方式 | 换算为全书总章数（计划字数 ÷ 每章最低字数），作为「分卷规划」/卷结构的体量参考 |
| **未填字数时的行为** | **大纲构建**：不自行拍板，在 `question` 里主动询问作者全书计划写多少字（附量级选项）；**卷结构分析**：无对话通道，保持「由 LLM 根据剧情体量自行决定」 |

## 数据模型

- [models.py](file:///d:/Develop/novel/apps/project/models.py) 新增：
  `planned_words = models.PositiveIntegerField(default=0, verbose_name='计划字数')`，单位「字」，`0` = 由 LLM 决定。
- 生成迁移 `apps/project/migrations/0006_projectlist_planned_words.py`。

## 后端改动

1. **[views.py](file:///d:/Develop/novel/apps/project/views.py)**
   - `ApiProjectCreateView.post`：读取 `min_words_per_chapter` 与 `planned_words`，校验通过后落库（补齐当前「创建时字数被丢弃」的缺口）。
   - `ApiProjectDetailView.put`：新增 `planned_words` 校验与落库（`0` 或 `10000 ~ 100000000`）。
   - `ApiProjectListView.get` / `ApiProjectDetailView.get`：返回 `planned_words`。
   - 字数区间统一为常量 `MIN_WORDS_PER_CHAPTER=500` / `MAX_WORDS_PER_CHAPTER=50000`（沿用现有 PUT 口径），create/put 共用。
2. **[utils.py](file:///d:/Develop/novel/apps/project/utils.py)** 新增跨 app 共享的纯函数：
   - `build_length_target_hint(planned_words, min_words_per_chapter, ask_when_missing=False) -> str`
   - `planned_words > 0`（两个消费点共用）：返回类似「全书计划约 100 万字；按每章最低 3000 字估算，全书约 333 章。请在「分卷规划」中据此控制总体篇幅与各卷章节范围，允许 ±20% 浮动。」
   - `planned_words == 0` 且 `ask_when_missing=False`（卷结构分析，无对话通道）：返回「未指定目标篇幅，请你根据剧情体量自行决定全书篇幅与分卷。」
   - `planned_words == 0` 且 `ask_when_missing=True`（大纲构建，有对话通道）：返回一段**提问指令**——本轮仍照常输出大纲骨架与粗略分段，但 `question` 字段**必须**改为向作者确认全书计划字数（而非默认的「还有想修改或补充的吗」），并在 `options` 中给出 2~4 个量级候选（如「约 50 万字」「约 100 万字」「约 200 万字」）；作者答复后再据此收敛「目标篇幅」与「分卷规划」。
   - 用同一个参数化的函数而非两个函数，保证 `>0` 分支的措辞只有一份真源。

## 提示词注入

| 文件 | 改动 |
|---|---|
| [outline/prompts.py](file:///d:/Develop/novel/apps/outline/prompts.py#L152-L165) | `OUTLINE_CONTEXT_TEMPLATE` 增加 `## 篇幅目标\n{length_target}`；`build_outline_system_prompt` 增加 `length_target` 参数并格式化 |
| [outline/views.py](file:///d:/Develop/novel/apps/outline/views.py#L181-L187) | 调用组装函数时传入 `length_target=build_length_target_hint(project.planned_words, project.min_words_per_chapter, ask_when_missing=True)` |
| [volume/prompts.py](file:///d:/Develop/novel/apps/volume/prompts.py#L98-L109) | `VOLUME_STRUCTURE_USER_PROMPT` 增加 `{length_target}` 段 |
| [volume/views.py](file:///d:/Develop/novel/apps/volume/views.py#L1026-L1030) | `format_messages` 传入 `build_length_target_hint(..., ask_when_missing=False)` |
| [prompt/registry.py](file:///d:/Develop/novel/apps/prompt/registry.py#L382-L398) | `outline.build` 与 `volume.structure_analyze` 的 `variables` 各增 `length_target` 声明 |
| [prompt/samples.py](file:///d:/Develop/novel/apps/prompt/samples.py#L655-L675) | `_build_outline_build` / `_build_volume_structure_analyze` 补 `length_target` 样本值 |

> 注意：`length_target` 是**已渲染好的整段文本**（条件判断在 Python 侧完成），模板只做占位替换，避免在提示词里写条件逻辑。
> 与层1「强制收尾提问机制」的关系：层1 要求每轮 `question` 非空、完善时固定为「您还有想要修改或补充的吗？」。注入的篇幅提问指令需**显式声明其优先级高于该默认问句**（篇幅未定时以确认字数为 `question`），避免两条规则打架。
> registry 校验按 `system_prompt + user_prompt_template + system_prompt_suffix` 的占位符并集比对 `variables`，所以两处 `PromptDef` 与 samples 必须同步补，否则 `check_prompts` 会非零退出。

## 前端改动

1. **[ProjectFormModal.vue](file:///d:/Develop/novel/frontend/src/components/project/ProjectFormModal.vue)**
   - `min_words_per_chapter` 默认值 1000 → **3000**（创建与编辑两处 reset 都要改）。
   - 新增表单项「计划小说字数」：`el-input-number`，单位万字，`min=0`、`step=10`、`placeholder="0 = 由 LLM 决定"`，留空按 0 处理。
   - 提交前 `万字 → 字`；编辑载入时 `字 → 万字`（`planned_words ? planned_words / 10000 : null`）。
   - `min_words_per_chapter` 的 `:min`/`:max` 与后端对齐为 500 / 50000（当前 100/10000 会导致越界值被后端静默忽略）。
2. **[IndexView.vue](file:///d:/Develop/novel/frontend/src/views/home/IndexView.vue#L226-L254)**
   - 创建 payload 补 `min_words_per_chapter` 与 `planned_words`。
   - 编辑 payload 补 `planned_words`。

## 测试

- [project/tests/test_views.py](file:///d:/Develop/novel/apps/project/tests/test_views.py)：模型默认 `planned_words == 0`；create 正确落库两字段；create/put 越界值被忽略；`detail_get` 返回 `planned_words`。
- [outline/tests/test_prompts.py](file:///d:/Develop/novel/apps/outline/tests/test_prompts.py)：`length_target` 进入组装结果；`planned_words>0` 时含「万字」「约 N 章」；`ask_when_missing=True` 且 `planned_words=0` 时含提问指令（关键词「question」「多少字」）。
- 新增 `build_length_target_hint` 的纯函数单测（三分支：`>0`、`=0` 且 `ask_when_missing=False`、`=0` 且 `True`）。
- [prompt/tests/test_registry.py](file:///d:/Develop/novel/apps/prompt/tests/test_registry.py)：两个 PromptDef 均声明 `length_target`。
- 覆盖率目标：改动文件 ≥ 90%，新增接口 ≥ 80%。

## 验证

```bash
# 1. 迁移
docker compose exec django python manage.py makemigrations project
docker compose exec django python manage.py migrate

# 2. 提示词注册表巡检（占位符 ⊆ variables）
docker compose exec django python manage.py check_prompts

# 3. 相关测试
docker compose exec django python manage.py test apps.project.tests apps.outline.tests apps.prompt.tests --keepdb -v2
docker compose exec django python manage.py test apps.volume.tests.test_schemas apps.volume.tests.test_volume --keepdb

# 4. 重启 django / celery-worker 使新代码生效
docker compose restart django celery-worker
```

浏览器侧（`localhost:5173`，测试账号登录）：
1. 创建项目 A（「计划小说字数」留空）、项目 B（填 100 万字）；确认「每章最低字数」默认 3000。
2. 项目 A 走世界观 → 锁定 → 进入大纲构建：首轮 AI 的 `question` 应为「全书计划写多少字」类问句，并带量级选项，而不是默认的「还有想修改或补充的吗」。
3. 项目 B 走同样流程：AI 首轮不提问字数，且「分卷规划」的章节范围与 333 章量级大致相符。
4. 编辑项目 A，确认「计划小说字数」回显（留空 → 空），充值后确认 `planned_words` 已更新。

## 风险与注意

- 存量项目 `planned_words` 迁移后为 0 → 大纲构建会**开始主动提问字数**（新增行为，符合本次需求）；卷结构分析仍走「自行决定」，与现状一致。
- 大纲构建里作者回答字数后，该答案只体现在大纲正文（「故事定位 / 分卷规划」），**不会回写 `ProjectList.planned_words`**（答复是自由文本，回写需要额外解析，本次不做）。
- Phase 1 的 `validate_volume_structure` 仍按 ±20% 校验，`length_target` 只是软引导，不会把体量参考变成硬闸门。
