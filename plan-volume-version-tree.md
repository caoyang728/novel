# 卷版本树化改造计划（下游数据统一挂卷版本）

> 状态：已确认方案，待实施。本文档描述目的、字段级设计与迁移步骤，实施过程中**以本文档为唯一口径**。

---

## 1. 背景与目的

### 1.1 问题

当前版本关联是**断裂且不一致**的：

| 模块 | 现状 | 问题 |
|------|------|------|
| `Outline` | 有 `worldview` FK | 正常 |
| `Volume` | 有 `outline` FK + `version` 分组 | 版本级属性（`outline_id`）冗余在每一行卷上 |
| `ChapterList` | 通过 `volume` FK 间接获得大纲版本 | 正常 |
| `Character` | **无任何版本字段** | 只在前端 localStorage 记「来源大纲」，后端仅用于解析世界观版本，不落库 |
| `TimelineEvent` | **无任何版本字段** | 同上 |
| `GraphNode` / `GraphEdge` | **无任何版本字段** | 从 Character 派生，项目级合并 |
| `CharacterTrajectory` | **无任何版本字段** | 仅 `chapter_ids` 能弱反查 |

### 1.2 现状已经产生的硬 bug

`GraphEdge` 唯一键是 `(source, target, edge_type)`，`GraphNode` 是 `(project, node_type, name)`，**都没有版本维度**。

场景：大纲 v3 里「林风 → 云岚 = 恋人」，改成 v5 后「林风 → 云岚 = 敌人」——
**两条边会同时存在**，图谱上林风对云岚既是恋人又是敌人。节点描述（从 Character 同步）则是最后一次同步覆盖的结果，无法判断属于哪一版。

这不是「缺功能」，是**当前结果不可信**。

### 1.3 为什么必须版本隔离（核心目的）

**角色 / 时间线 / 图谱不是「跨版本复用的素材」，而是「故事世界的投影」。**

大纲版本 = 一次完整的叙事方案（谁在第几章死、谁和谁什么关系、哪年发生什么事）。
改大纲 = 换一个平行版本的故事，投影**必然整体改变**。

> 反例（本次决策的关键论据）：
> 某个角色原设定第 10 章写死，觉得不妥，修改大纲重写，改为第 100 章后再死。
> 此时若角色数据跨版本共用，两个版本的命运会互相污染。

因此：**角色 = 「林风在这个版本的故事里的设定」，而不是「林风这个人的档案」。**

### 1.4 为什么统一挂「卷版本」而不是「大纲版本」

曾考虑过「故事层挂大纲版本 + 编排层挂卷版本」的双层方案，**已否决**，原因：

1. **切换时需同时解析两条版本轴**，且必须保证「卷版本绑定的大纲」与「当前选中的大纲」一致，一旦不一致即无解状态。
2. **同一大纲下可以有多个卷版本**，而卷版本会重切章节（角色在第 10 章还是第 11 章退场取决于切分）。故事层挂大纲版本时，这些编排差异无处安放。
3. **版本概念从三条轴收敛为一条**。挂卷版本后，`VolumeVersion.outline` 是 FK，**挂卷版本 = 间接挂大纲版本，信息不丢失**。

---

## 2. 目标结构

```
WorldView ──→ Outline ──→ VolumeVersion ─┬─→ Volume ──→ ChapterList
                                          ├─→ Character
                                          ├─→ TimelineEvent
                                          ├─→ CharacterTrajectory
                                          └─→ GraphNode / GraphEdge
```

**单外键、单版本链。** 下游所有数据只需回答一个问题：「我在哪个卷版本里」。

对应规则：**派生自哪一层，就挂哪一层的版本；全部下游统一挂卷版本。**

---

## 3. 已确认的决策

| 编号 | 决策 | 说明 |
|------|------|------|
| D1 | `Volume.project` **保留** | 反范式列，永不变化、零漂移风险；可把改动收敛在 `version → volume_version` 一维，避免改写约 15 处查询 |
| D2 | `Character` 软删除**保持前端可见、可恢复** | 因此 `(project, name)` 唯一约束**不加** `is_deleted=False` 条件——软删角色仍占名字，恢复时不冲突。**不改变现有行为** |
| D3 | 存量下游数据**全部归「最新卷版本」** | 权宜之计，M2 迁移时执行；另提供管理命令供人工重新归属 |
| D4 | 不新增 `VolumeVersion.is_locked` | 现有「版本锁定」= 所有卷都锁定（派生值），单卷锁定是行级语义。新增版本级 flag 会与行级 flag 漂移 |
| D5 | 新建卷版本时**不自动复制下游数据**（懒复制） | 重切卷通常不改故事，自动复制会产生大量无意义副本 + LLM 成本。改为显式「继承」入口 |
| D6 | 删除卷版本改为**软删除** | 物理删除会导致下游 `CASCADE` 删光或 `PROTECT` 删不掉。软删 + 批量清理入口匹配「只保留最终线」的诉求<br>**2026-09-22 修订**：单版本 `DELETE /volume-versions/<version>/` 仍为软删（保留可追溯）；批量清理入口改为**物理删除**（不可恢复），由用户逐字输入确认短语后执行，下游数据随 `CASCADE` 一并清除<br>**2026-09-22 二次修订**：批量清理入口从卷页迁移到**大纲页**（`GET/POST /outline/cleanup/`，`keep_outline_id` 口径），清理范围升级为「项目内其它全部大纲版本及其下游数据」，世界观不动；卷页旧入口已彻底移除 |
| D7 | `Note`（随手记）**保持项目级，不参与版本化** | 它是自由形式的速记，不属于任何故事版本；且当前已不在 `INDEXED_DOC_TYPES` 中，无检索维度需同步 |
| D8 | `is_deleted=True` 的卷版本不出现在任何选择器 | 数据保留、可恢复；`get_version_groups` 等服务层查询需显式排除。**仅适用于单版本软删路径**（D6 修订后，`cleanup/` 已物理删除，不产生 `is_deleted` 记录） |

---

## 4. 数据模型变更（字段级）

### 4.1 新增 `VolumeVersion`（`apps/volume/models.py`）

```python
class VolumeVersion(models.Model):
    """卷版本 —— 一个「故事编排方案」的载体

    身份 = (项目, version)，绑定一条大纲版本。下游数据（角色 / 时间线 / 轨迹 /
    图谱）统一挂到本实体，形成单外键的树状结构；挂本实体即间接挂大纲版本。
    """

    project = models.ForeignKey(
        'project.ProjectList', on_delete=models.CASCADE,
        related_name='volume_versions', verbose_name='项目',
    )
    version = models.PositiveIntegerField(verbose_name='版本号')
    outline = models.ForeignKey(
        'outline.Outline', on_delete=models.PROTECT,
        related_name='volume_versions', verbose_name='关联大纲',
    )
    is_deleted = models.BooleanField(default=False, db_index=True, verbose_name='是否删除')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'volume_version'
        verbose_name = '卷版本'
        verbose_name_plural = '卷版本'
        ordering = ['-version']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'version'],
                condition=models.Q(is_deleted=False),
                name='uq_volume_version_project_version',
            ),
        ]

    def __str__(self):
        return f'{self.project.title} - 卷版本 v{self.version}'
```

### 4.2 `Volume` 改动

```python
class Volume(models.Model):
    project = models.ForeignKey(...)              # 保留（D1）

    volume_version = models.ForeignKey(           # 新增，取代 version + outline
        VolumeVersion, on_delete=models.CASCADE,
        related_name='volumes', verbose_name='所属卷版本',
    )

    # 移除：version、outline  ← 上移到 VolumeVersion
    # 保留：volume_number / title / summary / content / plan
    #       chapter_count / is_locked（行级语义不变，见 D4）

    class Meta:
        unique_together = [('volume_version', 'volume_number')]   # 原 (project, version, volume_number)
```

### 4.3 下游四个模型（统一形态）

```python
volume_version = models.ForeignKey(
    'volume.VolumeVersion',
    on_delete=models.CASCADE,
    null=True, blank=True,
    related_name='<各自不同>',      # characters / timeline_events / trajectories / graph_nodes / graph_edges
    verbose_name='所属卷版本',
)
```

**可空是刻意的**，语义对齐 `Outline.worldview` 的 NULL：

| 值 | 含义 |
|----|------|
| 有值 | 属于某个卷版本（正常态） |
| NULL | 未绑定（历史 / 手动创建且项目尚无卷版本）——只读可删，可作复制源 |

新建时若前端未传，后端自动落到「项目最新未删除卷版本」；确实没有则留空。

---

## 5. 唯一约束调整

| 模型 | 原约束 | 新约束 |
|------|--------|--------|
| `Volume` | `(project, version, volume_number)` | `(volume_version, volume_number)` |
| `Character` | `(project, name)` | 拆两条（见下） |
| `GraphNode` | `(project, node_type, name)` | 拆两条（同 Character 的拆法） |
| `TimelineEvent` | 无 | 无变化 |
| `GraphEdge` | `(source, target, edge_type)` | **无变化**——节点已带版本，边通过节点传递获得版本隔离 |

`Character` 拆分（**不加 `is_deleted` 条件**，遵循 D2）：

```python
constraints = [
    models.UniqueConstraint(
        fields=['volume_version', 'name'],
        condition=models.Q(volume_version__isnull=False),
        name='uq_character_version_name',
    ),
    models.UniqueConstraint(
        fields=['project', 'name'],
        condition=models.Q(volume_version__isnull=True),
        name='uq_character_project_name_unbound',
    ),
]
```

`GraphNode` 同理，字段换成 `(volume_version, node_type, name)` / `(project, node_type, name)`。

> **必须拆两条的原因**：PostgreSQL 中 NULL 互不相等。不加条件的话，未绑定（NULL）的角色会完全失去重名校验。

---

## 6. 迁移步骤

分 4 个 migration，**严格按序**，每步可独立回滚。

### M1 — 卷版本实体化

```
1. CreateModel      VolumeVersion
2. RunPython        backfill_volume_versions()
3. AddField         Volume.volume_version (null=True)
4. RunPython        backfill_volume_fk()
5. AlterField       Volume.volume_version (null=False)
6. RemoveConstraint Volume.unique_together(project, version, volume_number)
7. AddConstraint    Volume.unique_together(volume_version, volume_number)
8. RemoveField      Volume.version, Volume.outline
```

`backfill_volume_versions()`：

```python
for (project_id, version), rows in group_by(Volume, ['project_id', 'version']):
    VolumeVersion.objects.create(
        project_id=project_id,
        version=version,
        outline_id=rows[0].outline_id,   # 组内唯一（由 validate_single_outline 保证）
        created_at=min(r.created_at for r in rows),
    )
```

> **边界情况（必须处理）**：`apps/volume/migrations/0004_fill_null_outlines.py` 说明历史上存在 `outline_id IS NULL` 的卷。若该分组的 `outline_id` 为 NULL，`VolumeVersion.outline` 的 NOT NULL 约束会导致迁移失败。
> 处理方式：迁移前统计 `Volume.objects.filter(outline__isnull=True).values('project_id', 'version').distinct()`，对这些分组二选一——
> (a) 跳过（不创建 `VolumeVersion`，其卷留作后续人工处理）；(b) 回退绑定项目「最新锁定大纲」。
> 建议 (a) + 迁移报告列出数量，避免静默编造关联。

### M2 — 下游 FK + 回填

```
1. AddField Character.volume_version            (null=True)
2. AddField TimelineEvent.volume_version        (null=True)
3. AddField CharacterTrajectory.volume_version  (null=True)
4. AddField GraphNode.volume_version            (null=True)
5. AddField GraphEdge.volume_version            (null=True)
6. RunPython backfill_downstream_fk()
7. 唯一约束调整（见第 5 节）
8. AddIndex 各 volume_version 列
```

回填策略——**能精确定位就精确定位，否则归最新**（D3）：

| 模型 | 回填依据 |
|------|---------|
| `TimelineEvent` | 有 `chapter_id` → `chapter.volume.volume_version`；否则 → 项目最新未删除卷版本 |
| `CharacterTrajectory` | `chapter_ids` 首个可解析章节 → 其 `volume_version`；否则 → 最新 |
| `Character` | 无历史信息 → 项目**最新未删除卷版本** |
| `GraphNode` | `source_id` 指向的 Character 的 `volume_version`；无 source → 最新 |
| `GraphEdge` | 跟随 `source` 节点 |

**副作用提示**：`Character` / `GraphNode` 只能归到「最新版本」，会让全部历史角色堆在最新版本下。M2 之后提供管理命令 `reattach_characters --version <v>` 供人工重新归属。

### M3 — 生成上下文与检索链路改造

```
1. utils/helpers.py：format_characters_context / format_timeline_context 增加卷版本参数
2. indexer：character / timeline 文档 metadata 补 volume_version_id
3. retriever：resolve_default_version_filters 增加卷版本维度
4. rebuild_knowledge、rebuild_graph（按卷版本重建）
```

**这步不能省。** 详见 §7.1——其中 `utils/helpers.py` 是**直接注入**主路径，漏掉则 DB 隔离对生成完全无效；`knowledge/*` 是向量补充检索路径。现在 character 文档只带 `character_id / name / role_type`（`apps/knowledge/indexer.py`），检索过滤只有大纲 + 世界观两维（`apps/knowledge/retriever.py:resolve_default_version_filters`）。不改的话，关系库隔离了、向量库没隔离，章节生成仍会跨版本捞到旧角色。

### M4 — 服务层与接口改造

见第 7 节清单。

---

## 7. 改造清单

### 7.1 高优先级（漏掉则改造失效）

> **⚠️ 最容易漏、且漏掉则前功尽弃的一处。**

| 位置 | 改动 | 后果 |
|------|------|------|
| **`utils/helpers.py:172` `format_characters_context(project)`** | 增加 `volume_version` 参数并按其过滤 | **不改则 DB 隔离对生成完全无效**——章节生成注入的角色上下文仍按项目全量取，跨版本角色照旧污染正文 |
| **`utils/helpers.py:221` `format_timeline_context(project)`** | 同上 | 同上，时间线上下文跨版本污染 |
| **`utils/helpers.py:153` `resolve_outline_worldview(project, outline_version_id)`** | 参数改为 `volume_version_id`，解析链变为 `VolumeVersion → Outline → WorldView` | 否则世界观版本解析链路与新结构脱节 |

**为什么这比 `knowledge/retriever.py` 更关键**：`utils/helpers.py` 是**直接注入**路径（上下文由函数拼好后直接进 prompt），`retriever` 是**向量补充检索**路径。两者都必须改，但直接注入路径是主路径——只改向量检索而漏掉这里，会产生「检索到的角色是当前版本、直接注入的角色是全部版本」这种更难排查的混合污染。

| 位置 | 改动 |
|------|------|
| `apps/outline/views.py:52-53` | R7 引用检查 `outline.volumes.count()` → `outline.volume_versions.filter(is_deleted=False).count()`。**`Volume.outline` 移除后 `related_name='volumes'` 会消失，此处会直接报错** |
| `apps/outline/views.py:561-590 / 605-640` | 解锁 / 删除的引用检查与错误文案（`该大纲已被 N 个卷引用` → `N 个卷版本引用`） |
| `apps/knowledge/indexer.py:289-340` | `index_timeline_event` / `index_timeline_events_bulk` 的 metadata 补 `volume_version_id` |
| `apps/knowledge/indexer.py:568` `rebuild_project` | 按项目重建 → 需产出带卷版本维度的 metadata；`:613` 的 timeline 索引同步 |
| `apps/graph/services.py` | **8 处** `update_or_create` 查找键加 `volume_version`：`40`(角色节点) `65`(关系边) `116` `418`(事件节点) `442` `466` `481` `518` |
| `apps/graph/services.py:230` `rebuild_project` | 按项目清空重建 → 改为按卷版本重建，避免重建期间跨版本污染 |
| `apps/knowledge/retriever.py:361-391` | `resolve_default_version_filters` 增加卷版本维度 |

### 7.2 中优先级（功能正确性）

| 位置 | 改动 |
|------|------|
| `apps/volume/services.py` | `122 / 127 / 141 / 188 / 212 / 218 / 235 / 601-602 / 1058` 共 9 处 `filter(project, version)`；`get_next_version` / `get_version_groups` / `toggle_version_lock` / `is_version_locked` 改为操作 `VolumeVersion` 实体。`get_version_groups` 需排除 `is_deleted=True` 的版本 |
| `apps/volume/serializers.py:50` | `VolumeSerializer.create()` 的 `version` context 换成 `volume_version` 对象 |
| `apps/volume/views.py` | `43-44 / 64-65 / 245-246 / 254 / 386 / 432-433 / 497 / 559 / 774` 共 9 处版本过滤；`ApiVolumeVersionListView` / `ApiVolumeVersionDetailView` / `ApiVolumeVersionSaveView` 改为基于 `VolumeVersion` 实体 |
| `apps/chapter/services.py:1436-1438 / 2285-2286` | 前序卷章节范围计算，改用 `volume.volume_version` |
| `apps/chapter/views.py:133 / 193 / 261 / 326 / 794 / 1036` | 卷查询与生成入口 |
| `apps/project/views.py:356-464` | 项目概览接口：`volume_versions` 列表、`selected_volume.version`、`volume__version=version_id` 全部改为卷版本语义 |
| `apps/project/views.py:592` | 项目统计中的卷计数 |
| `apps/prompt/samples.py:70 / 78 / 210 / 216 / 271 / 277` | 提示词样本构建取「最新卷版本」，需改为基于 `VolumeVersion` |
| `apps/generation/` | 需核查非测试代码对卷的依赖（grep 仅命中 `tests.py:48-50`，但该 app 会创建卷与章节） |
| `apps/characters/views.py` / `apps/timeline/views.py` / `apps/graph/views.py` | 列表 / 详情接口增加卷版本过滤与入参（当前只按 `project` 过滤） |
| `apps/characters/` 轨迹构建链路 + `rebuild_trajectories` 命令 | 轨迹由章节派生，需按卷版本归属；`chapter_ids` 必须与轨迹的卷版本同源 |

### 7.3 新增接口与管理命令

| 新增项 | 说明 |
|--------|------|
| `POST /volume-versions/<id>/inherit/` | 显式从指定版本继承角色 / 时间线（懒复制，D5） |
| `GET/POST /outline/cleanup/` | GET 返回待删大纲及其下游数据量（供警示弹窗）；POST **物理删除**项目内其它全部大纲版本及其下游数据（不可恢复）<br>**2026-09-22 迁移**：原 `GET/POST /volume-versions/cleanup/` **已彻底移除**（视图 + 路由 + 服务方法 + 测试），入口改挂大纲页，保留口径由「卷版本号」改为「当前大纲 id」（`keep_outline_id`） |
| `ApiVolumeVersionDetailView.delete` 改造 | 物理删除 → 软删除 `is_deleted=True`（下游数据保留，D6） |
| `reattach_characters` 管理命令 | 人工重新归属存量角色（D3 配套） |

### 7.4 API 契约变更（需前端同步）

| 现状 | 变更 |
|------|------|
| `outline_version_id` 作为 `content/generate` 等接口的入参 | 改为 `volume_version_id`（或新增并保留旧参数兼容一个版本） |
| 前端 localStorage 的 `outlineSources`（大纲版本来源选择） | 改为卷版本来源；需数据迁移或直接废弃 |

### 7.5 文档同步

| 文件 | 改动 |
|------|------|
| `AGENTS.md` | 「应用结构」表补 `volume` 行的 `VolumeVersion` 说明；「数据模型约定」的版本控制段补充「下游数据统一挂卷版本」规则；命令列表补 `reattach_characters` |

---

## 8. 测试改造（独立工作项）

**这是原计划完全遗漏的一块，且改动面很大。** 所有 `Volume.objects.create(..., version=N, outline=...)` 的构造点都会因字段移除而失败。

### 8.1 必改测试文件

| 文件 | 命中处 |
|------|--------|
| `apps/volume/tests/test_volume.py` | `51 / 65 / 68 / 1424 / 2159 / 2217 / 2276 / 2454 / 2514`（约 15 处构造 + 断言） |
| `apps/chapter/tests/base.py` | `103 / 176` |
| `apps/chapter/tests/test_views_generate.py` | `833 / 851 / 855` |
| `apps/outline/tests/test_views.py` | `742 / 794`，且 `748 / 800` 的断言文案 `1 个卷引用` 需同步改 |
| `apps/characters/tests/test_views.py` | `1217` |
| `apps/characters/tests/test_commands.py` | `29` |
| `apps/generation/tests.py` | `48-50` |
| `apps/knowledge/tests/test_indexing_triggers.py` | `90` |
| `apps/knowledge/tests/test_retriever_versions.py` | `95 / 102 / 252` |
| `apps/timeline/tests/test_views.py` | `932` |
| `apps/prompt/tests/base.py` | `122` |
| `apps/prompt/tests/test_scenes.py` | `141` |
| `apps/project/tests/test_views.py` | `59` |
| `apps/worldview/tests/test_views.py` | `54`（间接） |

### 8.2 建议

先在 `apps/volume/tests/` 下加一个工厂函数 `make_volume_version(project, outline, version)`，全仓统一复用，避免每个测试文件各自构造。

### 8.3 新增测试

- 卷版本隔离：同一对节点在两个卷版本下可存在不同类型的关系边
- 未绑定（NULL）分组的重名校验（验证第 5 节的两条约束均生效）
- 软删卷版本后下游数据保留、恢复后完整可用
- `inherit` 接口的继承与去重
- 章节生成注入的角色上下文**全部属于当前卷版本**

---

## 9. 回滚策略

M1 会移除 `Volume.version` / `Volume.outline`，**不可用简单 reverse 回滚**。约定：

| 步骤 | 回滚方式 |
|------|---------|
| M1 | reverse 会重建 `version` / `outline` 列但**数据为空**。因此 M1 执行前**必须**先做 DB 全量备份（`pg_dump`），回滚 = 恢复备份 |
| M2 | reverse 仅删除新增的 FK 列，无数据损失，可直接 `migrate volume <上一个>` |
| M3 | 幂等，重跑 `rebuild_knowledge` / `rebuild_graph` 即可 |
| M4 | 代码级回滚（git revert） |

**发布顺序建议**：M1 + M2 一次性完成（中间态无意义且危险）→ 验证 → M3 → M4。

---

## 10. 前端改造

1. **卷版本选择从「页面内选项」提升为全局上下文**——当前是 `VolumeView.vue` 顶部的局部下拉。
2. 角色页 / 时间线页的 `OutlineSourceSelect` 改为**卷版本选择器**。
3. 图谱页新增卷版本选择器（当前完全没有版本概念）。
4. 卷版本空状态提示「从卷版本 X 继承角色 / 时间线」。
5. 提供「清理非主线版本」入口。
6. 「未绑定（历史）」伪分组：仅当项目尚无卷版本时出现，只读可删、可作复制源。

---

## 11. 本次改造顺带解决的问题

1. **「卷无法换大纲重新生成」**（原始诉求 #2）
   现在「换大纲」= 新建一个绑定新大纲的 `VolumeVersion`，旧版本完整保留。
   `validate_outline_switch` 的原地换绑限制可保留，但不再是死路。
   > 现状死路细节：版本有卷内容 → 大纲选择器 `disabled`；版本有卷行但内容为空 → 选择器可改选，但「AI 生成卷」按钮只挂在 `volumes.length === 0` 的空状态里，改选后无任何入口触发重新生成。

   **已修复（2026-09-22）**：卷页「大纲版本」下拉改为**上层导航**语义，不再禁用：
   - 切换大纲 = 展示该大纲下**最后一个卷版本**（`volumeVersions` 按版本倒序取首个 `outline_id` 命中项）；
   - 该大纲下无卷版本 → 清空工作区 + 复位全局卷版本上下文，左侧空状态提供**两个入口**：
     「AI 生成卷」（重新抽取）与「复制其它卷版本的卷」（复用 `saveVersion` 接口，按当前大纲取/建卷版本后写入卷）；
   - 下拉仍只列**已锁定**大纲（R5）。
   - 「卷版本选择器」在卷页由 `VolumeView.vue` 自行渲染（排在「大纲版本」之后），
     `AppTopBar.vue` 的 `VOLUME_VERSION_ROUTES` 只保留 `Character / Timeline / Graph`。

2. **`Volume` 表的设计债**
   `outline_id` / `is_locked` 冗余在每一行卷上（`get_version_groups` 用 `Min('outline_id')` 就是在打补丁），版本级属性归位到 `VolumeVersion` 后自然消失。

---

## 12. 风险与注意事项

| 风险 | 缓解 |
|------|------|
| M3 遗漏 → 向量库与关系库版本口径不一致，章节生成跨版本捞取旧角色 | M3 作为独立发布项，验收时以「章节生成上下文中的角色全部属于当前卷版本」为通过标准 |
| 存量角色全部堆在最新卷版本下，用户不知情 | 迁移报告输出数量；提供 `reattach_characters` 命令；前端在「未绑定」分组给出说明 |
| 软删除卷版本后，下游数据成为孤儿 | `cleanup` 接口需明确「软删版本 + 其下游一并标记」，并提供恢复路径 |
| `Volume.project` 与 `VolumeVersion.project` 漂移 | 二者均不可变（项目永不迁移），且写入路径统一经服务层；不额外加 DB 约束 |
| 图谱重建期间数据不一致 | `rebuild_graph` 需按卷版本重建，而非按项目清空重建 |

---

## 13. 验收标准

- [ ] M1 完成后：`Volume` 表无 `version` / `outline` 列，`VolumeVersion` 行数与迁移前 `(project, version)` 分组数一致
- [ ] M2 完成后：下游五张表无 `volume_version IS NULL` 的记录（除项目确实无卷版本的情况）
- [ ] M3 完成后：`resolve_default_version_filters` 返回卷版本维度，且章节生成注入的角色全部属于当前卷版本
- [ ] 图谱：同一对节点在不同卷版本下可存在不同类型的关系边，切换卷版本时图谱自洽（无矛盾边共存）
- [ ] 软删卷版本后下游数据保留，恢复版本后数据完整可用
- [ ] 相关接口测试覆盖率：单接口 ≥ 80%，单文件 ≥ 90%（见 `AGENTS.md`）

---

## 14. 术语表

| 术语 | 含义 |
|------|------|
| 卷版本（`VolumeVersion`） | 一个「故事编排方案」的载体，绑定一条大纲版本。**下游数据的版本锚点** |
| 大纲版本（`Outline`） | 一次完整的叙事方案（故事层） |
| 世界观版本（`WorldView`） | 设定层，被大纲绑定 |
| 未绑定（NULL） | 历史存量数据，只读可删、可作复制源 |
| 懒复制 | 新建卷版本时不自动复制下游数据，由用户显式触发「继承」 |
