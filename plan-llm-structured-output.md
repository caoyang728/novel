# 方案落地：整体重构 LLM 响应格式约束（预置 JSON Schema 扩展点）

> 决策定稿（2026-09-24）：
> - **方向**：整体重构 `agent/` 的"响应格式约束"机制，不局限于方案1。
> - **本期启用**：`response_format={"type":"json_object"}`（OpenAI 兼容端点的 JSON 强约束）。
> - **预留扩展点（本期不启用，留接口）**：**JSON Schema**（方案2）——后续若某场景某 LLM 失败率高，只须在该场景挂 schema，零侵入业务代码。
> - **彻底重构（开发阶段，不保留兼容代码）**：允许变更 `agent/` 契约与调用点，不写兼容 shim、不为旧形态留过渡代码。**可改调用点、可改测试、可改 `response_format` 契约**（只要语义清晰）。
> - **降级链（provider/模型能力差异，非兼容旧代码）**：`json_schema → json_object → 纯提示词`，由能力判定 `output_capability()` 决定走哪档。
> - **保留业务兜底（这是运行时防线，非兼容代码）**：parser 提取/解析 + `post_validate` 结构校验 + `stream_structured` 三轮，用于截断/流中断/能力不支持，不与重构概念冲突。

## 1. 目标

把"响应格式约束"从**仅选 parser 的字符串**，升级为**统一可扩展的约束注入机制**：
同一入口能处理 `json_object` / 未来的 `json_schema` / 纯文本，按 provider/model 能力自动降级。

## 2. 现状（已核实）

- `agent/llm_scenes.py`：`JSON_SCENES` 已枚举 **24 个 json 场景**；`_with_scene_meta` 派生 `response_format='json'`。
- `agent/config.py`：`ResolvedConfig.response_format` 默认 `text`。
- `agent/llm_client.py`：`ResponseFormat` 仅字符串，用于 `_get_parser`；调用 `adapter.*` 时 **kwargs 未携带格式约束**。
- `agent/adapters/openai_adapter.py`：`ChatOpenAI`，`**kwargs` 透传；构造已有 `stream_usage=True` 透传先例。
- `agent/adapters/anthropic_adapter.py`：`ChatAnthropic`，不认 `response_format`，须跳过。
- 调用点（`worldview/characters/volume/chapter/note/project/outline/timeline`）显式传 `response_format=ResponseFormat.JSON`。

## 3. 整体重构设计

### 3.1 能力判定（降级链源头）
`agent/adapters/__init__.py`
```python
# 返回: 'none' | 'json_object' | 'json_schema'
def output_capability(provider: str) -> str:
    if provider in ANTHROPIC_PROVIDERS:
        return 'none'        # Anthropic 走 tool-use，本期不实现
    return 'json_object'     # OpenAI 兼容端点保底；支持 schema 的模型后续由 model 判定细化
```
可扩展：后续按 model 名判定 `json_schema`（如 gpt-4o 系），把返回值升到 `json_schema`。降级链：`json_schema → json_object → none(纯提示词)`。

### 3.2 统一注入点（核心，`agent/llm_client.py`）
新增私有方法，把「响应约束 → provider 参数」翻译收口：
```python
def _apply_output_constraint(self, response_format, provider, kwargs, schema=None):
    cap = output_capability(provider)
    if response_format != ResponseFormat.JSON or cap == 'none':
        return kwargs                       # text / 不支持 → 不改
    if schema and cap >= 'json_schema':
        'bind response_format={"type":"json_schema","json_schema":schema}'   # 预留，本期不触发
    else:
        return {**kwargs, 'response_format': {'type': 'json_object'}}        # 本期启用
```
- 覆盖所有 JSON 入口：`invoke / ainvoke / stream / invoke_chain / stream_chain / stream_structured`（第1轮 + repair/regen 子调用）。
- **chain 风格**（`volume/views.py` 用 `stream_chain`）：链内已绑定底层 llm，需 `client.adapter.llm.bind(...)` 重绑后在调用处使用，单独适配。

> **实现时须实测 langchain 透传途径**（`bind` / 构造 `model_kwargs` / `invoke` 传参），以"仅 json 分支生效、text 不透传"为验收标准。

### 3.3 schema 来源与扩展点（本期只留接口）
- `agent/config.py`：`ResolvedConfig` 增 `json_schema: Optional[dict]`；`resolve_config` 从场景读。
- `agent/llm_scenes.py`：`SCENE_META_DEFAULTS` 增 `json_schema: None`；某场景要高确定性时，在场景配置里挂 `json_schema={...}` 即可。
- `agent/parsers/json_parser.py`：`JSONResponseParser` 增可选 `schema` 参数做更严结构校验（与 `post_validate` 共存，二者可同时）。
- `agent/llm_sse.py`：`structured_kwargs` 透传 schema 到 `stream_structured`。
- 调用点不需要改：仍传 `response_format=ResponseFormat.JSON`，schema 由 resolve 注入。

## 4. 改造涉及范围

| 层 | 文件 | 改动 | 量级 |
|---|---|---|---|
| 契约 | `agent/config.py` | `ResolvedConfig.json_schema`；`resolve_config` 读取场景 | 小 |
| 能力 | `agent/adapters/__init__.py` | `supports_json_object` → `output_capability()`（三档） | 小 |
| 执行(核心) | `agent/llm_client.py` | `_apply_output_constraint()` + 各 JSON 入口注入；chain 重绑 | 中-大 |
| 适配器 | `adapters/base.py`/`openai_adapter.py`/`anthropic_adapter.py` | schema/bind 注入；anthropic 预留 tool-use | 中 |
| 场景元数据 | `agent/llm_scenes.py` | `SCENE_META_DEFAULTS.json_schema=None` | 小 |
| 解析层 | `agent/parsers/json_parser.py` | `JSONResponseParser(schema=None)` 可选校验 | 小 |
| SSE 工厂 | `agent/llm_sse.py` | schema 透传 | 小 |
| 调用点 | `apps/*/views.py`、`services.py` | **随重构调整**（开发阶段，允许改契约/调用点/测试，不留兼容 shim） | 中 |
| 测试 | `agent/tests/*` + 各 app tests | 假客户端 `kwargs['response_format']` 断言适配 | 中 |
| 提示词 | `apps/*/prompts.py` | **不改**（已确认均含 JSON 结构约束） | 极小 |
| 巡检 | `check_prompts` | 感知新 response_format/约束合法性 | 小 |

## 5. 提示词审计结论（已完成）

- 需 JSON 的场景提示词**已普遍含完整 JSON 输出结构约束 + 示例**（`worldview/prompts.py:80-104`、`outline/prompts.py:96-186`、`volume/prompts.py:50-166 contracts`、`chapter/prompts.py:3-403`、`timeline/prompts.py:10-296`、`prompt/prompts.py:32-53`、`note/prompts.py:18-22`、`project/prompts.py:40-96`）。
- 未发现"严重缺格式约束"场景 → **提示词无需补"按如下 JSON 格式输出…"**。
- 建议加**守护单测**：遍历 `JSON_SCENES` 断言对应提示词含 `json` 字样且含结构示例标志，防新场景漏配。

## 6. 测试

- `agent/tests/test_llm_client.py`：
  - JSON 分支注入 `response_format={"type":"json_object"}`（mock 断言入参）。
  - `output_capability` 三档：anthropic→none 不透传；openai→json_object 透传；text 分支不透传。
  - `stream_structured` 第1轮 + repair/regen 均带（能力支持时）。
  - schema 预留：传 `schema` 且能力为 `json_schema` 时走 schema 分支（本期用 mock 断言未触发逻辑存在）。
- 受影响 app 回归（`--keepdb`）：`worldview/characters/volume/chapter/note/project/outline/timeline`。
- `check_prompts` 不回归；覆盖率：核心 ≥90%，新增方法 ≥80%。

## 7. 执行顺序

1. `3.1` `output_capability()` + 单测。
2. `3.2` `_apply_output_constraint()` 收口 + 各 JSON 入口注入（先解决 bind/构造方式），chain 重绑。
3. `3.3` schema 扩展点：config/llm_scenes/parser/sse 全链路（仅接口，不启用）。
4. 守护单测（提示词含 json 约束）。
5. 受影响 app 测试适配 + 全量测试 + 覆盖率。
6. 浏览器回归关键 json 场景。

## 8. 风险与约束

- **彻底重构**：允许变更 `agent/` 契约与调用点，不写兼容 shim；相关测试跟随更新。降级链仅用于 provider 能力差异，不属于兼容代码。
- **langchain 透传方式需实测**：动态 `response_format` 可能因版本 `TypeError`，用 bind/构造注入规避，验收"仅 json 分支生效"。
- **provider/model 差异**：anthropic 跳；兼容端点可能忽略——由降级链落到纯提示词 + 既有 parse 兜底。
- **提示词含 json 是 json_object 硬前提**：已确认满足；加守护单测防回归。
- **schema 本期仅预留**：不接入真实场景，避免扩大风险；接入时只需"场景配 schema + 能力判定升级"，业务代码不动。

## 9. 未决项

1. 传参最终方案（bind vs 构造 model_kwargs）以实测定，不阻塞重构方向。
2. schema 扩展点在 parser/SSE 的暴露程度（先最小可用，够未来挂单场景即可）——实现时在保证不启用的前提下尽量收敛。