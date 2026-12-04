# 方案落地：拆分 `question` 为 `reply` + `question`（世界观 / 大纲 / 冲突检查）

> 决策定稿（2026-09-24）：
> - **方向**：把现在语义混乱的 `question`（实际装的是「对话回复+引导问题」整段文本）拆成两个字段 —— `reply`（对作者的本轮回复）+ `question`（引导问题）。
> - **改动范围**：**共享协议全改**。`PATCH_LIST_SCHEMA` / `validate_patch_data` 一次到位，世界观构建、大纲构建、大纲冲突检查三处提示词同步更新，不留两套口径。
> - **命名对齐既有约定**：卷模块（`apps/volume/prompts.py`）协议早已是 `{"reply", "patch_list"}`，本次是让世界观/大纲向卷看齐，不引入新概念。
> - **DB 字段不动**：不重命名、不加列、不写迁移。`last_question` 改为只存**引导问题**，`last_options` 不变。`reply` 不落库。
> - **不写兼容层**：存量 `last_question` 是合并文本，无法自动拆分，刷新后整段按问题区渲染（内容不丢、分档失效）。
> - **顺带清理历史双轨**：大纲从 `question` 里按 `👉` 前缀抠选项的遗留逻辑一并删除。
> - **前端**：先展示 `reply`，换行后展示 `question`，二者分档（视觉区分），不是简单拼字符串。

## 1. 目标

1. 协议语义诚实：`question` 只装引导问题，回复另有 `reply`
2. 渲染可分档：`reply` 正常文本、`question` 视觉强化，提升扫读效率
3. 三处生产者（世界观构建 / 大纲构建 / 大纲冲突检查）字段口径统一
4. 删掉大纲 `👉` 抠选项的历史双轨

## 2. 现状（已核实）

### 2.1 协议层

- `apps/project/utils.py:47-71` —— `PATCH_LIST_SCHEMA`（`strict=True`，`required=['patch_list','question','options']`），与同模块 `validate_patch_data` 一一对应
- `apps/project/utils.py:74-93` —— `validate_patch_data`：`question` / `options` 允许缺失或 `None`，只做类型检查（宽松兜底）
- `apps/worldview/schemas.py` —— `WORLDVIEW_BUILD_SCHEMA` **直接引用** `PATCH_LIST_SCHEMA`（`assertIs`），故协议一改世界观即生效
- **只有世界观构建挂了 schema**；大纲两处仅用 `validate_patch_data` 做业务兜底

### 2.2 提示词（三处生产者）

| 场景 | 位置 | 现状 |
|---|---|---|
| 世界观构建 | `apps/worldview/prompts.py:85`（结构）/`:90`,`:94`（示例）/`:98`（字段说明）/`:106`（强制要求 5） | `question: "对话回复+引导问题文本"` |
| 大纲构建 | `apps/outline/prompts.py:100`（结构，含 `characters`）/`:105`,`:109`（示例）/`:113`（字段说明）/`:122`（强制要求 5） | 同上 |
| 大纲冲突检查 | `apps/outline/prompts.py:179-186` | 契约只列 `patch_list`，`question` 写「未发现明显冲突」 |

### 2.3 后端

- `apps/worldview/views.py:71-125` —— `_apply_patch_data` 原样透传 `question` / `options`
- `apps/worldview/views.py:249-278` —— `_apply_patches`：`assistant_reply = result.get('question')`；历史存 `content=assistant_reply`；complete 已返回 `'reply': assistant_reply`（**API 层本来就叫 `reply`**）
- `apps/outline/views.py:66` —— 取 `question`
- `apps/outline/views.py:102-120` —— **从 `question` 按 `👉` 前缀抠选项并剥离**（`options` 字段出现前的遗留双轨）
- `apps/outline/views.py:217-231` —— 与世界观同构的 history + complete

### 2.4 前端

- `WorldviewView.vue:896-910` —— complete：`content = evt.reply`、`pendingQuestion.value = reply`（存的是合并文本）
- `WorldviewView.vue:741-780` —— `loadWelcome` 用 `currentVersion.last_question` 渲染最后一条 AI 气泡
- `OutlineView.vue:755` / `:915-927` / `:1390` —— 同构逻辑
- `ChatMessage.vue` —— 气泡目前只有 `content` + `options`
- `WorldviewView.vue:851` —— 注释明确「历史虽已写入 `WorldViewChatHistory`，但按设计不回读」

### 2.5 既有不同口径（本次对齐目标）

- `apps/volume/prompts.py:274` —— 协议 `{"reply": "对作者的回复", "patch_list": [...]}`
- `apps/volume/services.py:97` —— 校验 `reply` 为字符串或 `None`
- `apps/volume/views.py:493` —— `reply = data.get('reply') or '已完成调整'`

## 3. 设计

### 3.1 新协议

```json
{
  "patch_list": [{"old_snippet": "...", "new_snippet": "..."}],
  "reply": "对作者的本轮回复（改了什么、为什么）",
  "question": "引导问题（无则 null）",
  "options": ["选项1", "选项2"]
}
```

- `required` 变为 `['patch_list', 'reply', 'question', 'options']`
- 语义边界写进提示词：`reply` **只写说明文字，不复述补丁内容**（沿用卷的措辞）；`question` **不含选项文本**（选项单独放 `options`）
- 冲突检查场景：`reply: "未发现明显冲突"`、`question: null`、`options: []`

### 3.2 提示词改动要点（三处）

- 结构行、两个示例、字段说明、强制要求全部同步
- 世界观构建是**严格 schema 场景**：四个键缺一即校验失败，强制要求里必须写死 `reply` / `question` / `options` 均不可省略

### 3.3 后端

- `worldview/views.py::_apply_patch_data` —— 分别返回 `reply` 与 `question`
- `worldview/views.py::_apply_patches` —— `assistant_reply = reply`、`assistant_question = question`；聊天历史 `content` 存 `reply + '\n\n' + question`（保持消息日志完整，只写不回读、零风险）；complete 载荷新增 `question`
- `outline/views.py` —— 删除 `👉` 抠选项与剥离逻辑（选项改用 `options` 字段）；`_apply_patch_data` 等价处同样拆两字段；complete 新增 `question`

### 3.4 前端

- `ChatMessage.vue` —— 新增 `question` prop；渲染顺序：`reply`（原 Markdown 正文）→ 换行 → `question`（分档样式：左侧强调竖线 + 主色/次级底色，与正文区分）
- `WorldviewView.vue` / `OutlineView.vue`
  - complete：`content = evt.reply`、消息新增 `question` 字段、`pendingQuestion.value = evt.question`（**只存问题**）
  - `loadWelcome`：从 `last_question` 恢复时，只有问题 → 消息 `content` 留空、`question` 填上
  - `question` 为纯文本，渲染前转义（走 `utils/format.js::escapeHtml`）

## 4. 改造涉及范围

| 层 | 文件 | 改动 | 量级 |
|---|---|---|---|
| 协议 | `apps/project/utils.py` | schema `properties`+`required`；validator 加 `reply` | 小 |
| 提示词 | `apps/worldview/prompts.py` | 结构/示例/说明/强制要求 | 小 |
| 提示词 | `apps/outline/prompts.py` | 同上 + 冲突检查契约 | 小-中 |
| 后端 | `apps/worldview/views.py` | `_apply_patch_data` / `_apply_patches` | 小 |
| 后端 | `apps/outline/views.py` | 删 `👉` 逻辑 + 拆两字段 | 中 |
| 前端 | `components/chat/ChatMessage.vue` | `question` prop + 分档样式 | 小-中 |
| 前端 | `views/worldview/WorldviewView.vue` | complete / loadWelcome / pendingQuestion | 小-中 |
| 前端 | `views/outline/OutlineView.vue` | 同上 | 小-中 |
| 测试 | 见 §5 | 断言更新 + 新用例 | 中 |

## 5. 测试

| 文件 | 改动 |
|---|---|
| `agent/tests/test_output_constraint.py:132` | `required` 断言改四键；`validate_patch_data` 合法样例补 `reply` |
| `apps/project/tests/test_views.py:884-894` | `validate_patch_data` 用例：补 `reply` 类型校验、缺 `reply` 的边界 |
| `apps/worldview/tests/test_views.py` | complete 载荷新增 `question`；聊天历史 content 为 reply+question；`last_question` 只存问题 |
| `apps/outline/tests/test_views.py` | 删除/改写 `👉` 相关用例；complete 拆两字段 |
| `apps/worldview/tests/test_prompts.py`、`apps/outline/tests/test_prompts.py` | JSON 守卫断言：提示词含 `reply` 字段与示例 |
| `apps/volume/tests/*` | 无需改（协议本就不同口径） |

## 6. 执行顺序

1. 协议层：`apps/project/utils.py`（schema + validator）
2. 提示词：世界观构建 → 大纲构建 → 大纲冲突检查
3. 后端世界观：`_apply_patch_data` / `_apply_patches`
4. 后端大纲：删 `👉` 逻辑 + 拆字段
5. 前端组件：`ChatMessage.vue`
6. 前端页面：`WorldviewView.vue` → `OutlineView.vue`
7. 测试补齐 → 全量测试 + 覆盖率

## 7. 验证标准

- **单测**：§5 所列文件全绿
- **覆盖率**：改动文件 ≥ 90%，改动接口/方法 ≥ 80%
- **全量**：`manage.py test --keepdb` 无回归
- **浏览器**（`localhost:5173`，测试账号 `browser_verify`，先「另存」新版本以免污染）：
  - 世界观构建 → 气泡先 reply、换行后 question，样式分档清晰
  - 点快捷选项可正常续聊
  - 刷新页面 → 最后一条气泡显示引导问题 + 选项
  - 另存后 `last_question` 只含问题（不含 reply）

## 8. 风险与副作用

| 项 | 说明 | 处置 |
|---|---|---|
| 刷新后最后一条气泡无 `reply` | `reply` 不落库（按用户决定「只存问题和选项」） | 已确认接受；`reply` 属过程性说明，问题+选项已够续聊 |
| 存量 `last_question` 是合并文本 | 无法自动拆分，刷新后整段落在问题区，分档失效 | 不写兼容层，内容不丢 |
| 严格 schema 缺键即失败 | 世界观构建漏 `reply` 会直接校验失败 | 提示词强制要求写死四键；`test_prompts.py` 守卫 |
| 大纲 `👉` 用例失效 | 属历史双轨清理 | 同步改写/删除对应用例 |

## 9. 状态跟踪

- [x] 1. 协议层 `apps/project/utils.py`
- [x] 2. 提示词三处
- [x] 3. 后端世界观
- [x] 4. 后端大纲（含删 `👉`）
- [x] 5. `ChatMessage.vue`
- [x] 6. `WorldviewView.vue` / `OutlineView.vue`
- [x] 7. 测试补齐
- [x] 8. 全量测试 + 覆盖率
- [x] 9. 浏览器验证