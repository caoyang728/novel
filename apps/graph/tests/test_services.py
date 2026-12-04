"""
GraphService 服务层测试 —— 覆盖 _sync_relationship_edges / sync_timeline_event /
get_graph_data / get_character_subgraph / get_stats / upsert_location / sync_present_at

运行命令:
    python manage.py test apps.graph.tests.test_services --keepdb -v2
"""
from django.contrib.auth.models import User
from django.test import TestCase

from apps.characters.models import Character
from apps.project.models import ProjectList
from apps.timeline.models import TimelineEvent
from apps.graph.models import GraphEdge, GraphNode
from apps.graph.services import GraphService


# ──────────────────── 辅助函数 ────────────────────

def _create_user(username='svc_user', password='pass123'):
    return User.objects.create_user(username=username, password=password)


def _create_project(user, title='图谱服务测试项目'):
    return ProjectList.objects.create(user=user, title=title, genre='xuanhuan')


def _create_character(project, name='林风', **kwargs):
    defaults = {'role_type': '主角', 'gender': '男'}
    defaults.update(kwargs)
    return Character.objects.create(project=project, name=name, **defaults)


def _create_char_node(project, character, name=None):
    return GraphNode.objects.create(
        project=project, node_type='character',
        source_id=character.pk, name=name or character.name,
    )


def _create_event(project, title='入门大典', **kwargs):
    defaults = {
        'event_type': 'main', 'start_year': 1, 'start_month': 1,
        'location': '青云城', 'is_active': True,
    }
    defaults.update(kwargs)
    return TimelineEvent.objects.create(project=project, title=title, **defaults)


# ──────────────────── sync_character ────────────────────

class SyncCharacterTest(TestCase):
    """sync_character 核心路径测试（非防御分支，防御分支已在 test_indexing_triggers 覆盖）"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.character = _create_character(self.project, name='林风')

    def test_sync_creates_character_node(self):
        """同步角色应创建 character 类型节点"""
        GraphService.sync_character(self.character.pk)

        node = GraphNode.objects.get(
            project=self.project, node_type='character', name='林风'
        )
        self.assertEqual(node.source_id, self.character.pk)
        self.assertEqual(node.properties['role_type'], '主角')

    def test_sync_updates_existing_node(self):
        """重复同步应更新而非重复创建"""
        GraphService.sync_character(self.character.pk)
        GraphService.sync_character(self.character.pk)

        self.assertEqual(
            GraphNode.objects.filter(
                project=self.project, node_type='character', name='林风'
            ).count(), 1
        )

    def test_sync_with_faction_creates_belongs_to_edge(self):
        """有势力的角色应创建 belongs_to 边"""
        self.character.faction = '青云宗'
        self.character.save(update_fields=['faction'])

        GraphService.sync_character(self.character.pk)

        faction_node = GraphNode.objects.get(
            project=self.project, node_type='faction', name='青云宗'
        )
        char_node = GraphNode.objects.get(
            project=self.project, node_type='character', name='林风'
        )
        edge = GraphEdge.objects.get(
            project=self.project, source=char_node, target=faction_node,
            edge_type='belongs_to',
        )
        self.assertFalse(edge.is_bidirectional)

    def test_sync_removes_old_belongs_to_when_faction_cleared(self):
        """清空势力后应删除旧的 belongs_to 边"""
        self.character.faction = '青云宗'
        self.character.save(update_fields=['faction'])
        GraphService.sync_character(self.character.pk)
        self.assertTrue(
            GraphEdge.objects.filter(
                project=self.project, edge_type='belongs_to'
            ).exists()
        )

        # 清空势力
        self.character.faction = ''
        self.character.save(update_fields=['faction'])
        GraphService.sync_character(self.character.pk)

        self.assertFalse(
            GraphEdge.objects.filter(
                project=self.project, edge_type='belongs_to'
            ).exists()
        )

    def test_sync_does_nothing_for_deleted_character(self):
        """硬删角色后 sync 应跳过（对象不存在）"""
        pk = self.character.pk
        self.character.delete()

        # 不应抛异常
        GraphService.sync_character(pk)


# ──────────────────── _sync_relationship_edges ────────────────────

class SyncRelationshipEdgesTest(TestCase):
    """精确对比关系边的增删改"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.char_a = _create_character(self.project, name='林风')
        self.char_b = _create_character(self.project, name='苏瑶', role_type='配角', gender='女')
        self.char_c = _create_character(self.project, name='老赵', role_type='配角', gender='男')
        self.node_a = _create_char_node(self.project, self.char_a)
        self.node_b = _create_char_node(self.project, self.char_b)
        self.node_c = _create_char_node(self.project, self.char_c)

    def test_add_new_relationship(self):
        """新增关系应创建对应的边"""
        relationships = [
            {'targetName': '苏瑶', 'relationshipType': '朋友', 'description': '同门'}
        ]
        GraphService._sync_relationship_edges(self.project, self.node_a, relationships)

        edge = GraphEdge.objects.get(
            project=self.project, source=self.node_a, target=self.node_b
        )
        self.assertEqual(edge.edge_type, '朋友')
        self.assertEqual(edge.description, '同门')
        self.assertFalse(edge.is_bidirectional)

    def test_update_existing_relationship(self):
        """修改关系类型应更新边"""
        # 先创建
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=self.node_b,
            edge_type='朋友', description='同门',
        )
        # 修改
        relationships = [
            {'targetName': '苏瑶', 'relationshipType': '敌人', 'description': '反目'}
        ]
        GraphService._sync_relationship_edges(self.project, self.node_a, relationships)

        edge = GraphEdge.objects.get(
            project=self.project, source=self.node_a, target=self.node_b
        )
        self.assertEqual(edge.edge_type, '敌人')
        self.assertEqual(edge.description, '反目')

    def test_delete_removed_relationship(self):
        """移除关系应删除对应的边"""
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=self.node_b,
            edge_type='朋友', description='',
        )
        # 空关系列表 → 所有旧边应被清理
        GraphService._sync_relationship_edges(self.project, self.node_a, [])

        self.assertFalse(
            GraphEdge.objects.filter(
                project=self.project, source=self.node_a
            ).exclude(edge_type='belongs_to').exists()
        )

    def test_skip_non_dict_items(self):
        """非 dict 的关系项应被跳过"""
        relationships = ['not a dict', 123]
        GraphService._sync_relationship_edges(self.project, self.node_a, relationships)

        self.assertFalse(
            GraphEdge.objects.filter(
                project=self.project, source=self.node_a
            ).exclude(edge_type='belongs_to').exists()
        )

    def test_skip_empty_target_name(self):
        """targetName 为空的关系项应被跳过"""
        relationships = [{'targetName': '', 'relationshipType': '朋友'}]
        GraphService._sync_relationship_edges(self.project, self.node_a, relationships)

        self.assertFalse(
            GraphEdge.objects.filter(
                project=self.project, source=self.node_a
            ).exclude(edge_type='belongs_to').exists()
        )

    def test_skip_missing_target_node(self):
        """目标角色没有图谱节点时应跳过该关系"""
        relationships = [
            {'targetName': '不存在的角色', 'relationshipType': '朋友'}
        ]
        GraphService._sync_relationship_edges(self.project, self.node_a, relationships)

        self.assertFalse(
            GraphEdge.objects.filter(
                project=self.project, source=self.node_a
            ).exclude(edge_type='belongs_to').exists()
        )

    def test_bidirectional_relationship(self):
        """双向关系类型应设置 is_bidirectional=True"""
        relationships = [
            {'targetName': '苏瑶', 'relationshipType': '师父', 'description': ''}
        ]
        GraphService._sync_relationship_edges(self.project, self.node_a, relationships)

        edge = GraphEdge.objects.get(
            project=self.project, source=self.node_a, target=self.node_b
        )
        self.assertTrue(edge.is_bidirectional)

    def test_does_not_affect_belongs_to_edges(self):
        """关系同步不应影响 belongs_to 类型的边"""
        # 先创建 belongs_to 边
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=self.node_b,
            edge_type='belongs_to', description='',
        )
        # 同步关系（不含 belongs_to）
        relationships = [
            {'targetName': '老赵', 'relationshipType': '敌人'}
        ]
        GraphService._sync_relationship_edges(self.project, self.node_a, relationships)

        # belongs_to 边不受影响
        self.assertTrue(
            GraphEdge.objects.filter(
                project=self.project, source=self.node_a,
                target=self.node_b, edge_type='belongs_to',
            ).exists()
        )
        # 新增了敌人边
        self.assertTrue(
            GraphEdge.objects.filter(
                project=self.project, source=self.node_a,
                target=self.node_c, edge_type='敌人',
            ).exists()
        )


# ──────────────────── sync_timeline_event ────────────────────

class SyncTimelineEventTest(TestCase):
    """时间线事件图谱同步"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.character = _create_character(self.project, name='林风')
        self.char_node = _create_char_node(self.project, self.character)

    def test_sync_creates_event_node(self):
        """同步事件应创建 event 类型节点"""
        event = _create_event(self.project, title='入门大典')
        GraphService.sync_timeline_event(event)

        node = GraphNode.objects.get(
            project=self.project, node_type='event', name='入门大典'
        )
        self.assertEqual(node.source_id, event.pk)
        self.assertEqual(node.properties['event_type'], 'main')

    def test_sync_creates_occurs_at_edge(self):
        """有地点的事件应创建 occurs_at 边"""
        event = _create_event(self.project, title='入门大典', location='青云城')
        GraphService.sync_timeline_event(event)

        event_node = GraphNode.objects.get(
            project=self.project, node_type='event', name='入门大典'
        )
        location_node = GraphNode.objects.get(
            project=self.project, node_type='location', name='青云城'
        )
        edge = GraphEdge.objects.get(
            project=self.project, source=event_node, target=location_node,
            edge_type='occurs_at',
        )
        self.assertFalse(edge.is_bidirectional)

    def test_sync_creates_involves_edges(self):
        """关联角色的事件应创建 involves 边"""
        event = _create_event(self.project, title='入门大典')
        event.characters.add(self.character)

        GraphService.sync_timeline_event(event)

        event_node = GraphNode.objects.get(
            project=self.project, node_type='event', name='入门大典'
        )
        edge = GraphEdge.objects.get(
            project=self.project, source=event_node, target=self.char_node,
            edge_type='involves',
        )
        self.assertFalse(edge.is_bidirectional)

    def test_sync_skips_character_without_node(self):
        """关联角色没有图谱节点时应跳过 involves 边"""
        char2 = _create_character(self.project, name='路人甲')
        event = _create_event(self.project, title='偶遇')
        event.characters.add(char2)

        GraphService.sync_timeline_event(event)

        # 只有 event 节点，不应有 involves 边
        self.assertFalse(
            GraphEdge.objects.filter(project=self.project, edge_type='involves').exists()
        )

    def test_sync_no_location_no_occurs_at(self):
        """无地点的事件不应创建 occurs_at 边"""
        event = _create_event(self.project, title='无名事件', location='')
        GraphService.sync_timeline_event(event)

        self.assertFalse(
            GraphEdge.objects.filter(project=self.project, edge_type='occurs_at').exists()
        )

    def test_inactive_event_deletes_node(self):
        """停用事件应删除图谱节点"""
        event = _create_event(self.project, title='旧事件')
        GraphService.sync_timeline_event(event)
        self.assertTrue(
            GraphNode.objects.filter(
                project=self.project, node_type='event', name='旧事件'
            ).exists()
        )

        # 停用
        event.is_active = False
        event.save(update_fields=['is_active'])
        GraphService.sync_timeline_event(event)

        self.assertFalse(
            GraphNode.objects.filter(
                project=self.project, node_type='event', name='旧事件'
            ).exists()
        )

    def test_sync_is_idempotent(self):
        """重复同步应幂等（更新而非重复创建）"""
        event = _create_event(self.project, title='入门大典')
        GraphService.sync_timeline_event(event)
        GraphService.sync_timeline_event(event)

        self.assertEqual(
            GraphNode.objects.filter(
                project=self.project, node_type='event', name='入门大典'
            ).count(), 1
        )


# ──────────────────── get_graph_data ────────────────────

class GetGraphDataTest(TestCase):
    """完整图谱查询"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.other_project = _create_project(self.user, title='其他项目')

        self.char_a = _create_character(self.project, name='林风')
        self.node_a = _create_char_node(self.project, self.char_a)
        self.char_b = _create_character(self.project, name='苏瑶', role_type='配角', gender='女')
        self.node_b = _create_char_node(self.project, self.char_b, name='苏瑶')
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=self.node_b,
            edge_type='朋友', description='同门',
        )
        # 其他项目的节点（不应出现在结果中）
        _create_char_node(self.other_project, _create_character(self.other_project, name='路人'))

    def test_returns_all_nodes_and_edges(self):
        """无过滤时返回项目全部节点和边"""
        result = GraphService.get_graph_data(self.project.pk)

        self.assertEqual(len(result['nodes']), 2)
        self.assertEqual(len(result['edges']), 1)
        self.assertIn('stats', result)

    def test_stats_correct(self):
        """统计信息正确"""
        result = GraphService.get_graph_data(self.project.pk)
        stats = result['stats']
        self.assertEqual(stats['total_nodes'], 2)
        self.assertEqual(stats['total_edges'], 1)
        self.assertEqual(stats['nodes_by_type']['character'], 2)

    def test_filter_by_node_type(self):
        """按节点类型过滤"""
        # 额外创建一个 location 节点
        GraphNode.objects.create(
            project=self.project, node_type='location', name='青云城',
        )
        result = GraphService.get_graph_data(
            self.project.pk, node_types='location'
        )
        self.assertEqual(len(result['nodes']), 1)
        self.assertEqual(result['nodes'][0]['node_type'], 'location')
        # 边也跟着过滤（location 节点没有边相连）
        self.assertEqual(len(result['edges']), 0)

    def test_filter_by_edge_type(self):
        """按边类型过滤"""
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=self.node_b,
            edge_type='敌人', description='',
        )
        result = GraphService.get_graph_data(
            self.project.pk, edge_types='朋友'
        )
        self.assertEqual(len(result['edges']), 1)
        self.assertEqual(result['edges'][0]['edge_type'], '朋友')

    def test_edge_type_display_mapping(self):
        """belongs_to 边应映射为中文显示名 '所属'"""
        faction = GraphNode.objects.create(
            project=self.project, node_type='faction', name='青云宗',
        )
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=faction,
            edge_type='belongs_to', description='',
        )
        result = GraphService.get_graph_data(self.project.pk, edge_types='belongs_to')
        self.assertEqual(result['edges'][0]['edge_type'], '所属')

    def test_empty_project(self):
        """空项目返回空列表和零统计"""
        empty = _create_project(self.user, title='空项目')
        result = GraphService.get_graph_data(empty.pk)

        self.assertEqual(result['nodes'], [])
        self.assertEqual(result['edges'], [])
        self.assertEqual(result['stats']['total_nodes'], 0)

    def test_isolation_between_projects(self):
        """不同项目的数据互不干扰"""
        result = GraphService.get_graph_data(self.other_project.pk)
        self.assertEqual(len(result['nodes']), 1)
        node_names = [n['name'] for n in result['nodes']]
        self.assertIn('路人', node_names)
        self.assertNotIn('林风', node_names)


# ──────────────────── get_character_subgraph ────────────────────

class GetCharacterSubgraphTest(TestCase):
    """角色 N 跳子图查询"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)

        self.char_a = _create_character(self.project, name='林风')
        self.node_a = _create_char_node(self.project, self.char_a)
        self.char_b = _create_character(self.project, name='苏瑶', role_type='配角', gender='女')
        self.node_b = _create_char_node(self.project, self.char_b, name='苏瑶')
        self.char_c = _create_character(self.project, name='老赵', role_type='配角', gender='男')
        self.node_c = _create_char_node(self.project, self.char_c, name='老赵')

        # 林风 --朋友--> 苏瑶 --敌人--> 老赵
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=self.node_b,
            edge_type='朋友', description='',
        )
        GraphEdge.objects.create(
            project=self.project, source=self.node_b, target=self.node_c,
            edge_type='敌人', description='',
        )

    def test_one_hop(self):
        """1 跳应包含直接相邻节点"""
        result = GraphService.get_character_subgraph(self.project.pk, '林风', hops=1)

        node_names = {n['name'] for n in result['nodes']}
        self.assertIn('林风', node_names)
        self.assertIn('苏瑶', node_names)
        self.assertNotIn('老赵', node_names)
        self.assertEqual(len(result['edges']), 1)

    def test_two_hops(self):
        """2 跳应包含二级邻居"""
        result = GraphService.get_character_subgraph(self.project.pk, '林风', hops=2)

        node_names = {n['name'] for n in result['nodes']}
        self.assertIn('林风', node_names)
        self.assertIn('苏瑶', node_names)
        self.assertIn('老赵', node_names)
        self.assertEqual(len(result['edges']), 2)

    def test_missing_character(self):
        """不存在的角色应返回空结果"""
        result = GraphService.get_character_subgraph(self.project.pk, '不存在', hops=1)

        self.assertEqual(result['nodes'], [])
        self.assertEqual(result['edges'], [])

    def test_zero_hops(self):
        """0 跳只返回自身"""
        result = GraphService.get_character_subgraph(self.project.pk, '林风', hops=0)

        node_names = {n['name'] for n in result['nodes']}
        self.assertEqual(node_names, {'林风'})
        self.assertEqual(result['edges'], [])

    def test_bidirectional_edge_traversal(self):
        """双向边应双向遍历"""
        # 老赵 --盟友--> 苏瑶（盟友是双向边）
        GraphEdge.objects.create(
            project=self.project, source=self.node_c, target=self.node_b,
            edge_type='盟友', description='', is_bidirectional=True,
        )
        # 从苏瑶出发 1 跳，应能看到老赵（通过盟友边反向遍历）
        result = GraphService.get_character_subgraph(self.project.pk, '苏瑶', hops=1)

        node_names = {n['name'] for n in result['nodes']}
        self.assertIn('老赵', node_names)
        self.assertIn('林风', node_names)  # 朋友边正向

    def test_edge_type_display_mapping(self):
        """结果中的 belongs_to 应映射为 '所属'"""
        faction = GraphNode.objects.create(
            project=self.project, node_type='faction', name='青云宗',
        )
        GraphEdge.objects.create(
            project=self.project, source=self.node_a, target=faction,
            edge_type='belongs_to', description='',
        )
        result = GraphService.get_character_subgraph(self.project.pk, '林风', hops=1)

        belongs_to_edge = [
            e for e in result['edges'] if e['source_id'] == self.node_a.id
            and e['target_id'] == faction.id
        ]
        self.assertEqual(len(belongs_to_edge), 1)
        self.assertEqual(belongs_to_edge[0]['edge_type'], '所属')


# ──────────────────── get_stats ────────────────────

class GetStatsTest(TestCase):
    """图谱统计信息"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)

    def test_empty_project(self):
        """空项目统计为零"""
        result = GraphService.get_stats(self.project.pk)
        self.assertEqual(result['total_nodes'], 0)
        self.assertEqual(result['total_edges'], 0)
        self.assertEqual(result['nodes_by_type'], {})
        self.assertEqual(result['edges_by_type'], {})

    def test_counts_nodes_and_edges(self):
        """统计节点和边的数量及类型分布"""
        char = _create_character(self.project, name='林风')
        node = _create_char_node(self.project, char)
        faction = GraphNode.objects.create(
            project=self.project, node_type='faction', name='青云宗',
        )
        GraphEdge.objects.create(
            project=self.project, source=node, target=faction,
            edge_type='belongs_to', description='',
        )
        GraphEdge.objects.create(
            project=self.project, source=node, target=node,
            edge_type='trajectory', description='',
        )

        result = GraphService.get_stats(self.project.pk)
        self.assertEqual(result['total_nodes'], 2)
        self.assertEqual(result['total_edges'], 2)
        self.assertEqual(result['nodes_by_type']['character'], 1)
        self.assertEqual(result['nodes_by_type']['faction'], 1)
        self.assertEqual(result['edges_by_type']['所属'], 1)
        self.assertEqual(result['edges_by_type']['trajectory'], 1)


# ──────────────────── upsert_location ────────────────────

class UpsertLocationTest(TestCase):
    """地点节点幂等创建"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)

    def test_creates_new_location(self):
        """首次创建地点节点"""
        node = GraphService.upsert_location(self.project.pk, '青云城')
        self.assertIsNotNone(node)
        self.assertEqual(node.name, '青云城')
        self.assertEqual(node.node_type, 'location')

    def test_idempotent_update(self):
        """重复创建同名地点不重复"""
        node1 = GraphService.upsert_location(self.project.pk, '青云城')
        node2 = GraphService.upsert_location(self.project.pk, '青云城', description='修仙城池')
        self.assertEqual(node1.pk, node2.pk)
        node2.refresh_from_db()
        self.assertEqual(node2.description, '修仙城池')

    def test_empty_name_returns_none(self):
        """空名称返回 None"""
        self.assertIsNone(GraphService.upsert_location(self.project.pk, ''))
        self.assertIsNone(GraphService.upsert_location(self.project.pk, '   '))

    def test_whitespace_stripped(self):
        """名称前后空格应被去除"""
        node = GraphService.upsert_location(self.project.pk, '  青云城  ')
        self.assertEqual(node.name, '青云城')


# ──────────────────── sync_present_at ────────────────────

class SyncPresentAtTest(TestCase):
    """人物在场边同步"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.character = _create_character(self.project, name='林风')
        self.char_node = _create_char_node(self.project, self.character)

    def test_creates_present_at_edge(self):
        """正常创建在场边"""
        GraphService.sync_present_at(self.character, '青云城', story_year=5, story_month=3)

        location = GraphNode.objects.get(
            project=self.project, node_type='location', name='青云城'
        )
        edge = GraphEdge.objects.get(
            project=self.project, source=self.char_node, target=location,
            edge_type='present_at',
        )
        self.assertEqual(edge.properties['story_year'], 5)
        self.assertEqual(edge.properties['story_month'], 3)

    def test_no_location_returns_early(self):
        """空地点名不应创建边"""
        GraphService.sync_present_at(self.character, '', story_year=5)
        self.assertFalse(
            GraphEdge.objects.filter(project=self.project, edge_type='present_at').exists()
        )

    def test_no_character_returns_early(self):
        """无角色不应创建边"""
        GraphService.sync_present_at(None, '青云城')
        self.assertFalse(
            GraphEdge.objects.filter(project=self.project, edge_type='present_at').exists()
        )

    def test_no_character_node_returns_early(self):
        """角色无图谱节点时不应创建边"""
        char2 = _create_character(self.project, name='路人')
        GraphService.sync_present_at(char2, '青云城')
        self.assertFalse(
            GraphEdge.objects.filter(project=self.project, edge_type='present_at').exists()
        )

    def test_idempotent(self):
        """重复同步不重复创建"""
        GraphService.sync_present_at(self.character, '青云城', story_year=5)
        GraphService.sync_present_at(self.character, '青云城', story_year=6)

        self.assertEqual(
            GraphEdge.objects.filter(
                project=self.project, edge_type='present_at'
            ).count(), 1
        )
        edge = GraphEdge.objects.get(
            project=self.project, edge_type='present_at'
        )
        self.assertEqual(edge.properties['story_year'], 6)

    def test_without_time_properties(self):
        """不传故事时间时 properties 为空"""
        GraphService.sync_present_at(self.character, '青云城')

        edge = GraphEdge.objects.get(
            project=self.project, edge_type='present_at'
        )
        self.assertEqual(edge.properties, {})


# ──────────────────── 卷版本隔离 ────────────────────

class VolumeVersionIsolationTest(TestCase):
    """图谱是「故事世界的投影」：同一对角色在不同卷版本下可存在矛盾关系边

    见 `plan-volume-version-tree.md` §13：「同一对节点在不同卷版本下可存在不同类型
    的关系边，切换卷版本时图谱自洽（无矛盾边共存）」。
    """

    def setUp(self):
        from apps.outline.models import Outline
        from apps.volume.tests.factory import make_volume_version

        self.user = _create_user('vv_graph_user')
        self.project = _create_project(self.user, title='卷版本隔离项目')
        self.outline = Outline.objects.create(
            project=self.project, version=1, content='大纲v1', is_locked=True,
        )
        self.vv1 = make_volume_version(self.project, self.outline, version=1)
        self.vv2 = make_volume_version(self.project, self.outline, version=2)

    def _create_pair(self, volume_version, relation):
        """在指定卷版本下建「林风 ↔ 云岚」并同步到图谱，返回两个角色

        先建齐两个角色再同步两轮：首轮建节点，次轮补上「先同步者」指向后同步者的边
        （关系边指向的目标节点必须已在图谱中，否则会被跳过）。
        """
        lin = _create_character(
            self.project, name='林风', volume_version=volume_version,
            relationships=[{'targetName': '云岚', 'relationshipType': relation}],
        )
        yun = _create_character(
            self.project, name='云岚', volume_version=volume_version,
            role_type='配角', gender='女',
            relationships=[{'targetName': '林风', 'relationshipType': relation}],
        )
        for _ in range(2):
            GraphService.sync_character(lin.pk)
            GraphService.sync_character(yun.pk)
        return lin, yun

    def test_same_pair_can_have_conflicting_edges_across_versions(self):
        """v1 恋人 / v2 敌人 —— 两条边并存，互不覆盖"""
        self._create_pair(self.vv1, '恋人')
        self._create_pair(self.vv2, '敌人')

        v1_edges = set(
            GraphEdge.objects.filter(volume_version=self.vv1)
            .values_list('source__name', 'edge_type', 'target__name')
        )
        v2_edges = set(
            GraphEdge.objects.filter(volume_version=self.vv2)
            .values_list('source__name', 'edge_type', 'target__name')
        )

        self.assertEqual(
            v1_edges, {('林风', '恋人', '云岚'), ('云岚', '恋人', '林风')}
        )
        self.assertEqual(
            v2_edges, {('林风', '敌人', '云岚'), ('云岚', '敌人', '林风')}
        )

    def test_graph_data_scoped_to_version(self):
        """按卷版本取图：只返回该版本的节点与边，无矛盾边共存"""
        self._create_pair(self.vv1, '恋人')
        self._create_pair(self.vv2, '敌人')

        result = GraphService.get_graph_data(self.project.pk, volume_version_id=self.vv1.pk)

        self.assertEqual(len(result['nodes']), 2)
        self.assertEqual({e['edge_type'] for e in result['edges']}, {'恋人'})

    def test_stats_scoped_to_version(self):
        """统计按卷版本收窄"""
        self._create_pair(self.vv1, '恋人')
        self._create_pair(self.vv2, '敌人')

        stats = GraphService.get_stats(self.project.pk, volume_version_id=self.vv2.pk)

        self.assertEqual(stats['total_nodes'], 2)
        self.assertEqual(stats['total_edges'], 2)
        self.assertEqual(stats['edges_by_type'], {'敌人': 2})

    def test_no_cross_version_edge(self):
        """任一条边两端节点必须同属一个卷版本"""
        self._create_pair(self.vv1, '恋人')
        self._create_pair(self.vv2, '敌人')

        for edge in GraphEdge.objects.select_related('source', 'target'):
            self.assertEqual(
                edge.source.volume_version_id, edge.target.volume_version_id
            )
            self.assertEqual(edge.volume_version_id, edge.source.volume_version_id)


# ──────────────────── rebuild_project ────────────────────

class RebuildProjectTest(TestCase):
    """全量重建必须覆盖「角色 + 时间线事件」两类来源

    回归：`rebuild_project` 此前只从 Character 重建，清理掉的事件派生节点
    （event / location 节点与 occurs_at、involves 边）不会回来 —— 点一次
    「重建图谱」就永久丢失事件图谱数据。
    """

    def setUp(self):
        from apps.outline.models import Outline
        from apps.volume.tests.factory import make_volume_version

        self.user = _create_user('rebuild_graph_user')
        self.project = _create_project(self.user, title='图谱重建项目')
        self.outline = Outline.objects.create(
            project=self.project, version=1, content='大纲v1', is_locked=True,
        )
        self.vv1 = make_volume_version(self.project, self.outline, version=1)
        self.vv2 = make_volume_version(self.project, self.outline, version=2)

    def test_rebuild_restores_event_nodes_and_edges(self):
        """清理后重建：事件节点与 occurs_at 边应被补齐"""
        event = _create_event(
            self.project, title='入门大典', volume_version=self.vv1,
        )
        GraphService.sync_timeline_event(event)
        # 模拟旧实现的清理结果：节点全删、事件仍在，仅剩角色源数据
        GraphNode.objects.filter(project=self.project).delete()
        GraphEdge.objects.filter(project=self.project).delete()
        self.assertFalse(GraphNode.objects.filter(node_type='event').exists())

        GraphService.rebuild_project(self.project.pk)

        node = GraphNode.objects.filter(
            project=self.project, node_type='event', name='入门大典'
        ).first()
        self.assertIsNotNone(node)
        self.assertEqual(node.volume_version_id, self.vv1.pk)
        self.assertEqual(node.source_id, event.pk)
        self.assertTrue(
            GraphEdge.objects.filter(
                source=node, edge_type='occurs_at', target__node_type='location'
            ).exists()
        )

    def test_rebuild_skips_inactive_event(self):
        """停用事件不重建图谱节点（与 sync_timeline_event 的删除分支一致）"""
        _create_event(
            self.project, title='已停用事件', volume_version=self.vv1, is_active=False,
        )

        GraphService.rebuild_project(self.project.pk)

        self.assertFalse(
            GraphNode.objects.filter(
                project=self.project, node_type='event', name='已停用事件'
            ).exists()
        )

    def test_rebuild_volume_version_scoped(self):
        """指定卷版本重建：只重建该版本的事件节点，其他版本不受影响"""
        e1 = _create_event(self.project, title='v1事件', volume_version=self.vv1)
        e2 = _create_event(self.project, title='v2事件', volume_version=self.vv2)
        GraphService.sync_timeline_event(e1)
        GraphService.sync_timeline_event(e2)
        GraphNode.objects.filter(project=self.project).delete()
        GraphEdge.objects.filter(project=self.project).delete()

        GraphService.rebuild_project(self.project.pk, volume_version_id=self.vv1.pk)

        self.assertEqual(
            set(
                GraphNode.objects.filter(node_type='event')
                .values_list('name', flat=True)
            ),
            {'v1事件'},
        )
