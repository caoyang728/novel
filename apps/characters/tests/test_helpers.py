"""
characters 辅助方法测试

包含：静态方法、BaseCharacterAPIView 辅助方法、关系同步方法、
      _batch_sync_characters_to_graph

运行命令:
    python manage.py test apps.characters.tests.test_helpers --keepdb -v2
"""
import json
from django.test import TestCase

from apps.characters.models import Character
from apps.characters.views import (
    ApiCharacterOptimizeView,
    ApiCharacterOptimizeSaveView,
    BaseCharacterAPIView,
)
from apps.characters.tests.conftest import _create_test_data


# ============ _post_process_optimize 静态方法测试 ============

class PostProcessOptimizeStaticMethodTest(TestCase):
    """ApiCharacterOptimizeView._post_process_optimize 静态方法测试"""

    def test_extract_valid_json_array(self):
        """从 LLM 输出中提取有效 JSON 数组"""
        llm_content = '以下是优化建议：\n' + json.dumps([
            {"name": "张三", "type": "modify", "params": [{"param": "身份", "new": "剑神"}]},
        ], ensure_ascii=False)
        result = ApiCharacterOptimizeView._post_process_optimize(llm_content)
        parsed = json.loads(result)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]['name'], '张三')

    def test_extract_from_markdown(self):
        """从 markdown 代码块中提取"""
        llm_content = '''优化结果：

```json
[
    {"name": "李四", "type": "add", "params": []}
]
```'''
        result = ApiCharacterOptimizeView._post_process_optimize(llm_content)
        parsed = json.loads(result)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]['name'], '李四')

    def test_no_json_array_returns_empty(self):
        """没有 JSON 数组时返回空数组"""
        result = ApiCharacterOptimizeView._post_process_optimize('纯文本内容，没有JSON')
        parsed = json.loads(result)
        self.assertEqual(parsed, [])

    def test_invalid_json_returns_empty(self):
        """JSON 解析失败时返回空数组"""
        result = ApiCharacterOptimizeView._post_process_optimize('[invalid json]')
        parsed = json.loads(result)
        self.assertEqual(parsed, [])

    def test_non_list_json_returns_empty(self):
        """非数组 JSON 返回空数组"""
        result = ApiCharacterOptimizeView._post_process_optimize('{"key": "value"}')
        parsed = json.loads(result)
        self.assertEqual(parsed, [])

    def test_empty_array(self):
        """空数组正常返回"""
        result = ApiCharacterOptimizeView._post_process_optimize('[]')
        parsed = json.loads(result)
        self.assertEqual(parsed, [])

    def test_nested_json_array(self):
        """嵌套复杂 JSON 数组"""
        data = [
            {"name": "张三", "type": "modify", "params": [
                {"param": "身份", "origin": "剑仙", "new": "剑神"},
                {"param": "关系", "origin": "李四是我的朋友", "new": "李四是我的师父"},
            ]},
        ]
        result = ApiCharacterOptimizeView._post_process_optimize(json.dumps(data, ensure_ascii=False))
        parsed = json.loads(result)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]['params'][0]['new'], '剑神')


# ============ _sanitize_field_value 静态方法测试 ============

class SanitizeFieldValueStaticMethodTest(TestCase):
    """ApiCharacterOptimizeSaveView._sanitize_field_value 静态方法测试"""

    def test_age_integer(self):
        """年龄为整数直接返回"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'age', 25)
        self.assertEqual(result, 25)

    def test_age_string_number(self):
        """年龄为数字字符串提取数字"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'age', '30')
        self.assertEqual(result, 30)

    def test_age_string_with_text(self):
        """年龄为包含数字的字符串提取第一个数字"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'age', '约25岁')
        self.assertEqual(result, 25)

    def test_age_empty_string(self):
        """年龄为空字符串返回 None"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'age', '')
        self.assertIsNone(result)

    def test_age_none(self):
        """年龄为 None 返回 None"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'age', None)
        self.assertIsNone(result)

    def test_age_non_numeric_string(self):
        """年龄为非数字字符串返回 None"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'age', '未知')
        self.assertIsNone(result)

    def test_non_age_field_passthrough(self):
        """非 age 字段直接返回原值"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'gender', '男')
        self.assertEqual(result, '男')

    def test_non_age_field_list(self):
        """非 age 字段列表直接返回"""
        data = [{'targetName': '李四', 'relationshipType': '朋友'}]
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'relationships', data)
        self.assertEqual(result, data)

    def test_age_float_value(self):
        """年龄为浮点数转为整数"""
        result = ApiCharacterOptimizeSaveView._sanitize_field_value(None, 'age', 25.7)
        self.assertEqual(result, 25)


# ============ BaseCharacterAPIView 辅助方法测试 ============

class BaseCharacterHelperMethodsTest(TestCase):
    """BaseCharacterAPIView 辅助方法测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.view = BaseCharacterAPIView()

    def test_validate_field_length_short_string(self):
        """短字符串不截断"""
        result = self.view._validate_field_length('content', '短文本')
        self.assertEqual(result, '短文本')

    def test_validate_field_length_long_string_truncated(self):
        """超长字符串被截断到 2000 字符"""
        long_text = 'a' * 3000
        result = self.view._validate_field_length('content', long_text)
        self.assertEqual(len(result), 2000)

    def test_validate_field_length_long_string_adds_warning(self):
        """超长字符串截断时添加警告"""
        warnings = []
        long_text = 'a' * 3000
        self.view._validate_field_length('content', long_text, warnings)
        self.assertEqual(len(warnings), 1)
        self.assertIn('超长', warnings[0])

    def test_validate_field_length_list_normal(self):
        """正常长度列表直接返回"""
        data = [{'targetName': '李四', 'relationshipType': '朋友'}]
        result = self.view._validate_field_length('relationships', data)
        self.assertEqual(result, data)

    def test_validate_field_length_list_too_long(self):
        """超长 JSON 列表被清空"""
        huge_list = [{'targetName': f'角色{i}', 'relationshipType': '朋友', 'description': 'x' * 50}
                     for i in range(100)]
        warnings = []
        result = self.view._validate_field_length('relationships', huge_list, warnings)
        self.assertEqual(result, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn('JSON超长', warnings[0])

    def test_validate_field_length_exact_boundary(self):
        """刚好 2000 字符的字符串不截断"""
        exact_text = 'a' * 2000
        result = self.view._validate_field_length('content', exact_text)
        self.assertEqual(len(result), 2000)

    def test_get_worldview_str_with_worldview(self):
        """有世界观时返回世界观内容"""
        self.view.get_worldview_context = lambda project, worldview: '这是一个完整的修仙世界观'
        result = self.view._get_worldview_str(self.project)
        self.assertEqual(result, '这是一个完整的修仙世界观')

    def test_get_worldview_str_without_worldview(self):
        """无世界观时返回默认文本"""
        self.view.get_worldview_context = lambda project, worldview: None
        result = self.view._get_worldview_str(self.project)
        self.assertEqual(result, '暂无世界观设定')

    def test_get_worldview_str_with_placeholder(self):
        """世界观包含'暂无'时返回默认文本"""
        self.view.get_worldview_context = lambda project, worldview: '（暂无世界观设定）'
        result = self.view._get_worldview_str(self.project)
        self.assertEqual(result, '暂无世界观设定')

    def test_format_character_data_single(self):
        """格式化单个角色"""
        result = self.view._format_character_data([self.character])
        self.assertIn('角色：张三', result)
        self.assertIn('定位：主角', result)
        self.assertIn('性别：男', result)
        self.assertIn('身份：剑仙', result)

    def test_format_character_data_multiple(self):
        """格式化多个角色"""
        char2 = Character.objects.create(
            project=self.project, name='李四', role_type='配角', gender='女',
            age=20, faction='反派', identity='刺客',
        )
        result = self.view._format_character_data([self.character, char2])
        self.assertIn('角色：张三', result)
        self.assertIn('角色：李四', result)
        self.assertIn('势力：正派', result)
        self.assertIn('势力：反派', result)

    def test_format_character_data_with_relationships(self):
        """格式化带关系的角色"""
        self.character.relationships = [
            {'targetName': '李四', 'relationshipType': '朋友', 'description': '青梅竹马'},
        ]
        self.character.save()
        result = self.view._format_character_data([self.character])
        self.assertIn('关系', result)
        self.assertIn('李四是我的朋友', result)
        self.assertIn('青梅竹马', result)

    def test_format_character_data_with_string_relationships(self):
        """格式化字符串关系"""
        self.character.relationships = '李四是我的朋友'
        self.character.save()
        result = self.view._format_character_data([self.character])
        self.assertIn('关系', result)

    def test_format_character_data_empty_content(self):
        """无 content 时不出现在输出中"""
        self.character.content = ''
        self.character.save()
        result = self.view._format_character_data([self.character])
        self.assertNotIn('内容', result)


# ============ 关系同步方法测试 ============

class CharacterRelationshipMethodsTest(TestCase):
    """角色关系同步方法测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()
        self.view = BaseCharacterAPIView()

        self.char_b = Character.objects.create(
            project=self.project, name='李四', role_type='配角', gender='女',
        )
        self.char_c = Character.objects.create(
            project=self.project, name='王五', role_type='反派', gender='男',
        )

    def test_create_reverse_relationships_basic(self):
        """创建反向关系 - 基本场景"""
        relationships = [{
            'targetName': '李四',
            'relationshipType': '朋友',
            'description': '青梅竹马',
            'createReverse': True,
        }]
        self.view._create_reverse_relationships(self.project, self.character, relationships)

        self.char_b.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 1)
        self.assertEqual(self.char_b.relationships[0]['targetName'], '张三')
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '朋友')

    def test_create_reverse_relationships_parent_child(self):
        """创建反向关系 - 父母/子女互转"""
        relationships = [{
            'targetName': '李四',
            'relationshipType': '父母',
            'createReverse': True,
        }]
        self.view._create_reverse_relationships(self.project, self.character, relationships)

        self.char_b.refresh_from_db()
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '子女')

    def test_create_reverse_relationships_skip_without_flag(self):
        """createReverse=False 时不创建反向关系"""
        relationships = [{
            'targetName': '李四',
            'relationshipType': '朋友',
            'createReverse': False,
        }]
        self.view._create_reverse_relationships(self.project, self.character, relationships)

        self.char_b.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 0)

    def test_create_reverse_relationships_target_not_found(self):
        """目标角色不存在时跳过"""
        relationships = [{
            'targetName': '不存在的角色',
            'relationshipType': '朋友',
            'createReverse': True,
        }]
        self.view._create_reverse_relationships(self.project, self.character, relationships)

    def test_create_reverse_relationships_update_existing(self):
        """已有反向关系时更新类型"""
        self.char_b.relationships = [{
            'targetName': '张三',
            'relationshipType': '敌人',
            'createReverse': False,
        }]
        self.char_b.save()

        relationships = [{
            'targetName': '李四',
            'relationshipType': '朋友',
            'createReverse': True,
        }]
        self.view._create_reverse_relationships(self.project, self.character, relationships)

        self.char_b.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 1)
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '朋友')

    def test_create_reverse_relationships_no_change_same_type(self):
        """已有反向关系且类型相同，不修改"""
        self.char_b.relationships = [{
            'targetName': '张三',
            'relationshipType': '朋友',
            'createReverse': False,
        }]
        self.char_b.save()

        relationships = [{
            'targetName': '李四',
            'relationshipType': '朋友',
            'createReverse': True,
        }]
        self.view._create_reverse_relationships(self.project, self.character, relationships)

        self.char_b.refresh_from_db()
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '朋友')

    def test_create_reverse_relationships_multiple_targets(self):
        """批量创建多个反向关系"""
        relationships = [
            {'targetName': '李四', 'relationshipType': '朋友', 'createReverse': True},
            {'targetName': '王五', 'relationshipType': '敌人', 'createReverse': True},
        ]
        self.view._create_reverse_relationships(self.project, self.character, relationships)

        self.char_b.refresh_from_db()
        self.char_c.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 1)
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '朋友')
        self.assertEqual(len(self.char_c.relationships), 1)
        self.assertEqual(self.char_c.relationships[0]['relationshipType'], '敌人')

    def test_sync_reverse_relationships_add_new(self):
        """同步：新增关系创建反向"""
        old_rels = []
        new_rels = [{'targetName': '李四', 'relationshipType': '朋友', 'createReverse': True}]
        self.view._sync_reverse_relationships(self.project, self.character, old_rels, new_rels)

        self.char_b.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 1)
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '朋友')

    def test_sync_reverse_relationships_remove_old(self):
        """同步：删除关系清理反向"""
        self.char_b.relationships = [{
            'targetName': '张三', 'relationshipType': '朋友', 'createReverse': False,
        }]
        self.char_b.save()

        old_rels = [{'targetName': '李四', 'relationshipType': '朋友'}]
        new_rels = []
        self.view._sync_reverse_relationships(self.project, self.character, old_rels, new_rels)

        self.char_b.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 0)

    def test_sync_reverse_relationships_change_type(self):
        """同步：类型变更更新反向"""
        self.char_b.relationships = [{
            'targetName': '张三', 'relationshipType': '朋友', 'createReverse': False,
        }]
        self.char_b.save()

        old_rels = [{'targetName': '李四', 'relationshipType': '朋友'}]
        new_rels = [{'targetName': '李四', 'relationshipType': '敌人'}]
        self.view._sync_reverse_relationships(self.project, self.character, old_rels, new_rels)

        self.char_b.refresh_from_db()
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '敌人')

    def test_sync_reverse_relationships_no_targets(self):
        """空目标集合时不操作"""
        old_rels = []
        new_rels = []
        self.view._sync_reverse_relationships(self.project, self.character, old_rels, new_rels)

    def test_sync_reverse_relationships_complex_diff(self):
        """同步：复杂差异（同时有新增、删除、变更）"""
        self.char_b.relationships = [{
            'targetName': '张三', 'relationshipType': '朋友', 'createReverse': False,
        }]
        self.char_b.save()
        self.char_c.relationships = [{
            'targetName': '张三', 'relationshipType': '敌人', 'createReverse': False,
        }]
        self.char_c.save()

        old_rels = [
            {'targetName': '李四', 'relationshipType': '朋友'},
            {'targetName': '王五', 'relationshipType': '敌人'},
        ]
        new_rels = [
            {'targetName': '李四', 'relationshipType': '敌人'},
        ]
        self.view._sync_reverse_relationships(self.project, self.character, old_rels, new_rels)

        self.char_b.refresh_from_db()
        self.char_c.refresh_from_db()
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '敌人')
        self.assertEqual(len(self.char_c.relationships), 0)

    def test_update_reverse_for_single_change_same_target_type_changed(self):
        """单条变更：同一目标，类型变了"""
        self.char_b.relationships = [{
            'targetName': '张三', 'relationshipType': '朋友', 'createReverse': False,
        }]
        self.char_b.save()

        origin = {'targetName': '李四', 'relationshipType': '朋友'}
        new = {'targetName': '李四', 'relationshipType': '敌人'}
        self.view._update_reverse_for_single_change(self.project, self.character, origin, new)

        self.char_b.refresh_from_db()
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '敌人')

    def test_update_reverse_for_single_change_delete_relation(self):
        """单条变更：关系被删除"""
        self.char_b.relationships = [{
            'targetName': '张三', 'relationshipType': '朋友', 'createReverse': False,
        }]
        self.char_b.save()

        origin = {'targetName': '李四', 'relationshipType': '朋友'}
        new = {'targetName': None}
        self.view._update_reverse_for_single_change(self.project, self.character, origin, new)

        self.char_b.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 0)

    def test_update_reverse_for_single_change_add_new(self):
        """单条变更：新增关系"""
        origin = {}
        new = {'targetName': '李四', 'relationshipType': '师父'}
        self.view._update_reverse_for_single_change(self.project, self.character, origin, new)

        self.char_b.refresh_from_db()
        self.assertEqual(len(self.char_b.relationships), 1)
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '徒弟')

    def test_update_reverse_for_single_change_string_input(self):
        """单条变更：字符串格式输入"""
        self.char_b.relationships = [{
            'targetName': '张三', 'relationshipType': '朋友', 'createReverse': False,
        }]
        self.char_b.save()

        origin = '李四是我的朋友'
        new = '李四是我的师父'
        self.view._update_reverse_for_single_change(self.project, self.character, origin, new)

        self.char_b.refresh_from_db()
        self.assertEqual(self.char_b.relationships[0]['relationshipType'], '徒弟')

    def test_apply_relationship_change_dict_with_origin(self):
        """增量更新：dict→dict，按 targetName 匹配替换"""
        self.character.relationships = [
            {'targetName': '李四', 'relationshipType': '朋友', 'description': '旧描述'},
        ]

        origin = {'targetName': '李四'}
        new_value = {'targetName': '李四', 'relationshipType': '敌人', 'description': '新描述'}
        self.view._apply_relationship_change(self.character, origin, new_value)

        self.assertEqual(len(self.character.relationships), 1)
        self.assertEqual(self.character.relationships[0]['relationshipType'], '敌人')
        self.assertEqual(self.character.relationships[0]['description'], '新描述')

    def test_apply_relationship_change_dict_without_origin(self):
        """增量更新：无 origin 时追加"""
        self.character.relationships = []
        new_value = {'targetName': '李四', 'relationshipType': '朋友'}
        self.view._apply_relationship_change(self.character, None, new_value)

        self.assertEqual(len(self.character.relationships), 1)
        self.assertEqual(self.character.relationships[0]['targetName'], '李四')

    def test_apply_relationship_change_dict_origin_not_found(self):
        """增量更新：origin 目标不存在时追加"""
        self.character.relationships = [
            {'targetName': '王五', 'relationshipType': '敌人'},
        ]
        origin = {'targetName': '不存在的角色'}
        new_value = {'targetName': '李四', 'relationshipType': '朋友'}
        self.view._apply_relationship_change(self.character, origin, new_value)

        self.assertEqual(len(self.character.relationships), 2)

    def test_apply_relationship_change_list(self):
        """增量更新：list→list 直接替换"""
        self.character.relationships = [
            {'targetName': '李四', 'relationshipType': '朋友'},
        ]
        new_value = [
            {'targetName': '王五', 'relationshipType': '敌人'},
            {'targetName': '赵六', 'relationshipType': '师父'},
        ]
        self.view._apply_relationship_change(self.character, None, new_value)

        self.assertEqual(len(self.character.relationships), 2)
        self.assertEqual(self.character.relationships[0]['relationshipType'], '敌人')
        self.assertEqual(self.character.relationships[1]['relationshipType'], '师父')

    def test_apply_relationship_change_string_new(self):
        """增量更新：字符串格式新增"""
        self.character.relationships = []
        self.view._apply_relationship_change(self.character, None, '李四是我的朋友')

        self.assertEqual(len(self.character.relationships), 1)
        self.assertEqual(self.character.relationships[0]['targetName'], '李四')
        self.assertEqual(self.character.relationships[0]['relationshipType'], '朋友')

    def test_apply_relationship_change_string_with_origin(self):
        """增量更新：字符串格式替换"""
        self.character.relationships = [
            {'targetName': '李四', 'relationshipType': '朋友'},
        ]
        self.view._apply_relationship_change(self.character, '李四是我的朋友', '李四是我的敌人')

        self.assertEqual(len(self.character.relationships), 1)
        self.assertEqual(self.character.relationships[0]['relationshipType'], '敌人')

    def test_apply_relationship_change_string_invalid(self):
        """增量更新：无效字符串不修改"""
        self.character.relationships = [
            {'targetName': '李四', 'relationshipType': '朋友'},
        ]
        self.view._apply_relationship_change(self.character, None, '无法解析的关系')
        self.assertEqual(len(self.character.relationships), 1)

    def test_parse_relationship_string_basic(self):
        """解析关系字符串 - 基本格式"""
        result = BaseCharacterAPIView._parse_relationship_string('刘禅是我的父母')
        self.assertEqual(result['targetName'], '刘禅')
        self.assertEqual(result['relationshipType'], '父母')
        self.assertEqual(result['description'], '')
        self.assertTrue(result['createReverse'])

    def test_parse_relationship_string_with_description(self):
        """解析关系字符串 - 带描述"""
        result = BaseCharacterAPIView._parse_relationship_string('刘禅是我的父母 - 严厉但深爱')
        self.assertEqual(result['targetName'], '刘禅')
        self.assertEqual(result['relationshipType'], '父母')
        self.assertEqual(result['description'], '严厉但深爱')

    def test_parse_relationship_string_old_format(self):
        """解析关系字符串 - 旧格式（类型-目标-描述）"""
        result = BaseCharacterAPIView._parse_relationship_string('朋友-李四-青梅竹马')
        self.assertEqual(result['targetName'], '李四')
        self.assertEqual(result['relationshipType'], '朋友')
        self.assertEqual(result['description'], '青梅竹马')

    def test_parse_relationship_string_old_format_no_desc(self):
        """解析关系字符串 - 旧格式无描述"""
        result = BaseCharacterAPIView._parse_relationship_string('敌人-王五')
        self.assertEqual(result['targetName'], '王五')
        self.assertEqual(result['relationshipType'], '敌人')

    def test_parse_relationship_string_empty(self):
        """解析空字符串返回 None"""
        self.assertIsNone(BaseCharacterAPIView._parse_relationship_string(''))
        self.assertIsNone(BaseCharacterAPIView._parse_relationship_string(None))


# ============ format_characters_context 测试 ============

class FormatCharactersContextTest(TestCase):
    """`utils.helpers.format_characters_context` 上下文格式化测试

    回归背景：该函数曾引用 Character 上不存在的字段（personality / backstory /
    motivation / abilities / development），异常被 try/except 吞掉后恒降级为
    「（暂无人物设定）」，导致所有生成接口的人物上下文静默丢失。
    """

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()

    def test_no_character_returns_placeholder(self):
        """项目下无角色时返回占位文案"""
        from utils.helpers import format_characters_context
        Character.objects.all().delete()
        self.assertEqual(format_characters_context(self.project), '（暂无人物设定）')

    def test_deleted_character_excluded(self):
        """软删除角色不进入上下文"""
        from utils.helpers import format_characters_context
        Character.objects.filter(pk=self.character.pk).update(is_deleted=True)
        self.assertEqual(format_characters_context(self.project), '（暂无人物设定）')

    def test_basic_fields_formatted(self):
        """基础字段按「标签：值」拼接，使用模型真实字段名"""
        from utils.helpers import format_characters_context
        result = format_characters_context(self.project)
        self.assertIn('【张三】', result)
        self.assertIn('角色：主角', result)
        self.assertIn('性别：男', result)
        self.assertIn('年龄：25', result)
        self.assertIn('身份：剑仙', result)
        self.assertIn('阵营：正派', result)
        self.assertIn('标签：一剑破万法', result)
        self.assertIn('设定：', result)
        # 修复后不再因非法字段降级
        self.assertNotIn('（暂无人物设定）', result)

    def test_unknown_gender_skipped(self):
        """性别为「未知」时不输出该字段"""
        from utils.helpers import format_characters_context
        Character.objects.filter(pk=self.character.pk).update(gender='未知')
        self.assertNotIn('性别：', format_characters_context(self.project))

    def test_relationships_formatted(self):
        """关系列表渲染为「目标(类型)」，忽略缺失字段的条目"""
        from utils.helpers import format_characters_context
        Character.objects.filter(pk=self.character.pk).update(relationships=[
            {'targetName': '李四', 'relationshipType': '朋友'},
            {'targetName': '', 'relationshipType': '敌人'},
            '不是一个字典',
            {'targetName': '王五'},
        ])
        result = format_characters_context(self.project)
        self.assertIn('关系：李四(朋友)', result)
        # 目标名 / 类型缺失或非 dict 的条目被跳过
        self.assertNotIn('敌人', result)
        self.assertNotIn('王五', result)

    def test_long_content_truncated(self):
        """角色正文字数超过 300 时截断并追加省略号"""
        from utils.helpers import format_characters_context
        Character.objects.filter(pk=self.character.pk).update(content='甲' * 400)
        result = format_characters_context(self.project)
        self.assertIn('设定：' + '甲' * 300 + '…', result)
        self.assertNotIn('甲' * 301, result)

    def test_content_within_limit_not_truncated(self):
        """角色正文未超限时原样输出"""
        from utils.helpers import format_characters_context
        Character.objects.filter(pk=self.character.pk).update(content='乙' * 300)
        result = format_characters_context(self.project)
        self.assertIn('设定：' + '乙' * 300, result)
        self.assertNotIn('…', result)

    def test_multiple_characters(self):
        """多个角色各自成段，以「【姓名】」开头"""
        from utils.helpers import format_characters_context
        Character.objects.create(
            project=self.project, name='李四', role_type='配角', gender='女', age=20,
        )
        result = format_characters_context(self.project)
        starts = [line for line in result.split('\n') if line.startswith('【')]
        self.assertEqual(len(starts), 2)
        self.assertTrue(starts[0].startswith('【张三】'))
        self.assertTrue(starts[1].startswith('【李四】'))


# ============ _batch_sync_characters_to_graph 测试 ============

class BatchSyncCharactersToGraphTest(TestCase):
    """_batch_sync_characters_to_graph 函数测试"""

    def setUp(self):
        self.user, self.project, self.character = _create_test_data()

    def test_sync_with_valid_ids(self):
        """有有效 ID 时不报错"""
        from apps.characters.views import _batch_sync_characters_to_graph
        _batch_sync_characters_to_graph(self.project, [{'id': self.character.id}])

    def test_sync_with_empty_list(self):
        """空列表不报错"""
        from apps.characters.views import _batch_sync_characters_to_graph
        _batch_sync_characters_to_graph(self.project, [])

    def test_sync_with_no_id(self):
        """没有 id 的项跳过"""
        from apps.characters.views import _batch_sync_characters_to_graph
        _batch_sync_characters_to_graph(self.project, [{'name': 'test'}])

    def test_sync_with_none_id(self):
        """id 为 None 的项跳过"""
        from apps.characters.views import _batch_sync_characters_to_graph
        _batch_sync_characters_to_graph(self.project, [{'id': None}])

