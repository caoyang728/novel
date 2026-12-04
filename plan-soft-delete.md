# 级联软删除 + 到顶恢复改造计划

> 状态：**已完成。** 全量改造已实施并验证通过（服务级联删除/恢复到顶、三锚点接口、前端三页 UI、测试与覆盖率 ≥90%、全量 2065 测试 OK、浏览器验证 PASS）。本文档为唯一口径。
> 目标：世界观 / 大纲 / 卷版本三锚点「级联软删除 + 恢复到顶 + 7 天前端犹豫期」，下游统一跟随卷版本删除态。

---

## 1. 方案定版（用户决策记录）

### 1.1 打标层级
只有 **三个锚点** 真正存删除标记，其余全部推导：

| 层级 | 存删除标记 | 说明 |
|---|---|---|
| `WorldView`（世界观） | `is_deleted` + `deleted_at`（新增） | 骨架，独立 |
| `Outline`（大纲） | `is_deleted` + `deleted_at`（新增） | 骨架，独立 |
| `VolumeVersion`（卷版本） | `is_deleted` + `deleted_at`（新增） | **下游唯一开关** |
| 卷 / 章节 / 角色 / 时间线 / 图谱 | **不加字段** | 删除态 = 所属 `VolumeVersion.is_deleted` |

> 用户明确："时间线，图谱，角色 都关联卷，跟着卷版本走，不再额外增加"。

### 1.2 外层改 CASCADE
- `VolumeVersion.outline → Outline`：PROTECT → **CASCADE**
- `Outline.worldview → WorldView`：PROTECT → **CASCADE**
- 物理清理一条 `DELETE` 整棵带光，无需手工排删除顺序。

### 1.3 删除操作（向下传播）
删锚点 → 打标自身 + **所有直接子锚点**，`deleted_at` 同赋当前时间：
- 删世界观 → 世界观 + 其下全部大纲 + 这些大纲下全部卷版本
- 删大纲 → 大纲 + 其下全部卷版本
- 删卷版本 → 卷版本（下游卷/章节/角色/时间线/图谱跟随）

**关键决策**：删除**不再拦截引用**（R6/R7 过期），因为「级联删除」本身就是"带子一起删"，引用拦截与之矛盾。**保留「锁定版本需先解锁才能删」**（锁定是独立维度）。

### 1.4 恢复操作（到顶 + 向下直属子）
钉死不变式：**不存在「祖先已删、后代未删」悬空态**。

- **恢复叶子锚点（卷版本）**：向上清祖先链到顶（卷→大纲→世界观，凡是被删的全部 `is_deleted=False` + 清 `deleted_at`），自身清，向下不动。
  - 后果：父大纲被连带恢复，但**兄弟卷版本仍保持删除态**（符合"叔伯/兄弟不管"原则）。此态安全：父活，定时任务不会 CASCADE 误删。
- **恢复父锚点（大纲 / 世界观）**：向上清祖先到顶 + **向下清全部直属子锚点**（大纲→其下全部卷版本；世界观→其下全部大纲，而这些大纲又向下带其卷）。
- 因「恢复子→连带到顶」，**祖先链永不为空删**，未来定时任务 CASCADE 物理删除**绝对安全**（不误删刚恢复的子项）。

### 1.5 7 天犹豫期
- **后端不自动删除、不加定时任务**。用户："7天犹豫期是给人看的，后端不自动删除，所以不需要定时任务，但是后期可能增加"。
- 用 `deleted_at` 存删除时间；前端据此渲染「剩余天数 / 已逾期」，仅展示 + 门控"永久删除"按钮（7 天后方可点，点击仍弹确认）。
- 未来若加定时任务，直接复用 `deleted_at` 字段，无需迁移。

### 1.6 「清理非主线版本」改软删除
- 现有 `GET/POST /outline/cleanup/`（物理删除）改为**软删除**：对非主线锚点整体打标进回收站，走同一套恢复。
- 删除它作为独立物理入口，统一为软删。

---

## 2. 后端模型迁移

`apps/worldview/models.py` / `apps/outline/models.py` / `apps/volume/models.py`
- 三个锚点各加：`deleted_at = models.DateTimeField(null=True, blank=True)`
- 外层外键改 CASCADE：
  - `Outline.worldview.on_delete = models.CASCADE`
  - `VolumeVersion.outline.on_delete = models.CASCADE`（确认列名）
- `makemigrations && migrate`

---

## 3. 级联删除 / 恢复服务（新建）

新增 `apps/worldview/services.py`（若无）、或抽取通用 `apps/version/services.py`，提供：

```
soft_delete_worldview(wv)
soft_delete_outline(outline)
soft_delete_volume_version(vv)

restore_worldview(wv)      # 无祖先；向下恢复全部大纲（连带卷）
restore_outline(outline)   # 向上到顶 + 向下恢复其卷版本
restore_volume_version(vv) # 向上祖先链到顶 + 自身
```

- 级联删除用信号（`apps/*/signals.py`）或服务显式遍历两种，**倾向服务显式遍历锚点打标 + 批量子查询**，信号只看下游派生（图/索引）。
- 恢复后同步索引：
  - 大纲恢复 → `sync_outline_index`（仅锁定再入）
  - 世界观恢复 → `sync_worldview_index`（仅锁定再入）
  - 卷版本恢复 → 依赖 GraphService 重建图谱（角色随卷版本）。

---

## 4. 后端接口改造

### 世界观 `apps/worldview/views.py`
- `ApiWorldviewVersionDeleteView`：去掉 R6 引用拦截 → 调 `soft_delete_worldview`
- 新增 `ApiWorldviewVersionRestoreView`：调 `restore_worldview`
- 路由：`.../worldviews/versions/<int:version_id>/restore/`

### 大纲 `apps/outline/views.py`
- `ApiOutlineDeleteView`：去掉 R7 引用拦截 → `soft_delete_outline`
- `ApiRestoreOutlineView`：改为 `restore_outline`（向上到顶）
- `ApiOutlineCleanupView`：GET 预览保留（只统计非主线）；POST 改软删 + `deleted_at`

### 卷 `apps/volume/views.py`
- `ApiVolumeVersionRestoreView`：改为 `restore_volume_version`（向上到顶）

---

## 5. 前端改造

### 三页通用（WorldviewView / OutlineView / VolumeView）
- **版本下拉**：`is_deleted` 项追加「已删除」tag。
- **选择已删除版本**：整页渲染为**模糊背景 + 三按钮（恢复 / 预览 / 删除）**。
  - 预览：进入**只读态**，禁所有编辑入口。
  - 恢复：调对应 `restore` 接口。
  - 删除：7 天内禁用并提示「犹豫期 N 天，暂不可删」；7 天后可点，仍弹确认框。
  - 刷新 / 切换页面后重新进入仍为模糊态（由 `data.is_deleted` 驱动，无需前端持久化）。
- **删除按钮语义统一**：从"单版本软删"改为"级联软删"。锁定版本仍先提示解锁。
- 移除卷页「清理非主线版本」入口（已迁移至大纲页，改为软删）。

---

## 6. 测试

- 新增 `apps/worldview/tests/`、`apps/outline/tests/`、`apps/volume/tests/` 级联删除/恢复用例：
  - 级联删除：删父 → 子锚点+下游跟随；`deleted_at` 被赋。
  - 恢复到顶：删卷→恢复卷→祖先链（大纲/世界观）同恢复；兄弟卷保持删态。
  - 恢复父：下直属子恢复。
  - 锁定拦截：锁定锚点删除被拒。
  - 删除不再拦截引用。
- 现有 R6/R7 引用拦截测试需更新/移除。
- 覆盖率：单文件 ≥90%。

---

## 7. 执行顺序

1. 模型加字段 + 外层 CASCADE + 迁移
2. 新建级联删除/恢复服务
3. 三处视图接口改造 + 路由
4. cleanup 改软删
5. 前端三页：下拉备注 / 模糊态 / 三按钮 / 只读预览 / 7 天门控
6. 测试 + 覆盖率（worldview/outline/volume 全对，覆盖率 ≥90%）
7. docker compose restart + 浏览器验证 ✅ PASS（下拉备注 / 模糊态 / 三按钮 / 恢复按钮点击后恢复正常态并移除「已删除」标记 / 只读预览全部通过）
8. 回写本文档（标 completed）✅ 完成