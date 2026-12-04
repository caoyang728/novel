"""
apps.characters.services 测试 — 大纲分片、解析、合并与并行抽取

运行命令:
    python manage.py test apps.characters.tests.test_services --keepdb -v2
"""
import json
import threading

from django.core.cache import cache
from django.test import TestCase, override_settings

from agent.llm_client import LLMResponse

from apps.characters.constants import MAX_SHARDS, MIN_SHARD_CHARS
from apps.characters.services import (
    _shard_cache_key,
    build_existing_characters_block,
    build_existing_map,
    extract_characters_sharded,
    merge_shard_results,
    parse_shard_output,
    split_outline_shards,
)

# 分片结果会写入默认缓存：用 locmem 隔离，避免测试受 Redis 里历史缓存影响
LOCMEM_CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


class _FakeStreamClient:
    """最小 LLM 客户端替身：stream 产出预设 chunk + 最终文本，或首次迭代即抛错"""

    def __init__(self, chunks=(), final='', error=None):
        self.chunks = list(chunks)
        self.final = final
        self.error = error
        self.calls = 0

    def stream(self, messages, response_format=None, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        for text in self.chunks:
            yield LLMResponse(type='chunk', data=text)
        yield LLMResponse(type='text', data=self.final, raw_content=self.final)


def _run_sharded(shards, clients, existing_names=None, existing_map=None,
                 project_id=1, stop_event=None):
    """同步收集 `extract_characters_sharded` 的全部事件"""
    return list(extract_characters_sharded(
        shards=shards,
        messages_per_shard=[[('system', 'sys'), ('human', 'user')] for _ in shards],
        clients=clients,
        existing_names=existing_names or [],
        existing_map=existing_map or {},
        project_id=project_id,
        stop_event=stop_event,
    ))


# ============ 分片 ============

class SplitOutlineShardsTest(TestCase):
    """split_outline_shards 切块与片数控制"""

    def test_empty_content_returns_empty(self):
        self.assertEqual(split_outline_shards(''), [])
        self.assertEqual(split_outline_shards('   \n  '), [])

    def test_short_content_single_shard(self):
        """短于 MIN_SHARD_CHARS 不切分，行为与改造前一致"""
        content = '少年林风拜入天玄宗'
        shards = split_outline_shards(content)
        self.assertEqual(len(shards), 1)
        self.assertEqual(shards[0]['index'], 0)
        self.assertEqual(shards[0]['content'], content)
        self.assertLess(len(content), MIN_SHARD_CHARS)

    def test_medium_content_single_shard_via_count_clamp(self):
        """超过 MIN_SHARD_CHARS 但不足一个目标分片时仍为单片"""
        content = '甲' * (MIN_SHARD_CHARS + 1000)
        self.assertEqual(len(split_outline_shards(content)), 1)

    def test_without_heading_split_by_chars(self):
        """无标题时按字符数等分，片数 = ceil(总字数 / 目标字数)"""
        content = '甲' * 12000
        shards = split_outline_shards(content)
        self.assertEqual(len(shards), 2)
        self.assertEqual([s['index'] for s in shards], [0, 1])
        self.assertEqual(''.join(s['content'] for s in shards), content)

    def test_with_heading_keeps_block_boundaries(self):
        """有 `## 卷` 标题时按块切分，分片以完整标题块开头"""
        content = ('引子：天地初开\n\n'
                   + '## 第一卷 风起\n' + '甲' * 3000
                   + '\n\n## 第二卷 云涌\n' + '乙' * 3000
                   + '\n\n## 第三卷 雷动\n' + '丙' * 3000)
        shards = split_outline_shards(content)
        self.assertEqual(len(shards), 2)
        self.assertTrue(shards[0]['content'].startswith('引子：天地初开'))
        self.assertTrue(shards[1]['content'].startswith('## 第二卷'))
        # 单块内容不会被从中间截断
        self.assertIn('## 第三卷 雷动', shards[1]['content'])

    def test_respects_max_shards(self):
        """超大内容片数仍不超过 MAX_SHARDS"""
        shards = split_outline_shards('甲' * 100000)
        self.assertEqual(len(shards), MAX_SHARDS)


# ============ 已有角色上下文 ============

class ExistingCharactersBlockTest(TestCase):
    """build_existing_characters_block / build_existing_map"""

    def test_block_renders_detail_line(self):
        class _Char:
            name = '李明'
            role_type = '主角'
            gender = '男'
            age = 22
            identity = '穿越者'
            faction = ''

        text = build_existing_characters_block([_Char()])
        self.assertEqual(
            text,
            '- 李明｜定位：主角｜性别：男｜年龄：22｜身份：穿越者｜势力：无',
        )

    def test_block_empty_fallback(self):
        self.assertEqual(build_existing_characters_block([]), '暂无已有角色')

    def test_block_respects_limit(self):
        class _Char:
            name = '甲'
            role_type = ''
            gender = ''
            age = None
            identity = ''
            faction = ''

        text = build_existing_characters_block([_Char() for _ in range(10)], limit=3)
        self.assertEqual(len(text.splitlines()), 3)

    def test_existing_map_snapshots_whitelist_fields(self):
        class _Char:
            name = '李明'
            role_type = '主角'
            gender = '男'
            age = 22
            identity = '穿越者'
            faction = '无'
            tagline = '一剑'

        snapshot = build_existing_map([_Char()])
        self.assertEqual(snapshot['李明']['identity'], '穿越者')
        self.assertEqual(snapshot['李明']['tagline'], '一剑')
        self.assertNotIn('content', snapshot['李明'])


# ============ 解析 ============

class ParseShardOutputTest(TestCase):
    """parse_shard_output 按 `{characters, conflicts}` 契约分流 + 白名单"""

    def test_characters_and_conflicts_split(self):
        raw = json.dumps({
            'characters': [{'name': '林风', 'role_type': '主角'}],
            'conflicts': [{'name': '李明', 'reason': '身份不符',
                           'changes': [{'field': 'identity', 'value': '青云门弟子'}]}],
        }, ensure_ascii=False)
        candidates, conflicts = parse_shard_output(raw, ['李明'])
        self.assertEqual(candidates, [{'name': '林风', 'role_type': '主角'}])
        self.assertEqual(conflicts, [
            {'name': '李明', 'reason': '身份不符', 'changes': {'identity': '青云门弟子'}},
        ])

    def test_existing_name_in_characters_dropped(self):
        """已有角色不返回（其冲突由 conflicts 承载）"""
        raw = json.dumps({'characters': [{'name': '李明', 'role_type': '主角'}, {'name': '林风'}],
                          'conflicts': []}, ensure_ascii=False)
        candidates, conflicts = parse_shard_output(raw, ['李明'])
        self.assertEqual([c['name'] for c in candidates], ['林风'])
        self.assertEqual(conflicts, [])

    def test_conflict_changes_passes_whitelist_only(self):
        """非白名单字段（content / relationships / name）一律剔除"""
        raw = json.dumps({'characters': [], 'conflicts': [{
            'name': '李明', 'reason': '冲突',
            'changes': [
                {'field': 'identity', 'value': '青云门弟子'},
                {'field': 'content', 'value': '# 新的人设'},
                {'field': 'relationships', 'value': '林风'},
                {'field': 'name', 'value': '李小明'},
                {'field': 'impact', 'value': 'x'},
            ],
        }]}, ensure_ascii=False)
        _, conflicts = parse_shard_output(raw, ['李明'])
        self.assertEqual(conflicts[0]['changes'], {'identity': '青云门弟子'})

    def test_conflict_without_changes_kept_as_notice(self):
        """只有 reason 的冲突保留为纯提示项"""
        raw = json.dumps({'characters': [], 'conflicts': [
            {'name': '李明', 'reason': '大纲中已身亡', 'changes': []},
        ]}, ensure_ascii=False)
        _, conflicts = parse_shard_output(raw, ['李明'])
        self.assertEqual(conflicts, [
            {'name': '李明', 'reason': '大纲中已身亡', 'changes': {}},
        ])

    def test_conflict_without_reason_and_changes_dropped(self):
        raw = json.dumps({'characters': [], 'conflicts': [{'name': '李明', 'changes': []}]},
                         ensure_ascii=False)
        _, conflicts = parse_shard_output(raw, ['李明'])
        self.assertEqual(conflicts, [])

    def test_code_block_wrapped_json(self):
        raw = '```json\n{"characters": [{"name": "林风"}], "conflicts": []}\n```'
        candidates, _ = parse_shard_output(raw)
        self.assertEqual(candidates, [{'name': '林风'}])

    def test_conflict_changes_skip_blank(self):
        """白名单字段的纯空白值被剔除"""
        raw = json.dumps({'characters': [], 'conflicts': [{
            'name': '李明', 'reason': '冲突',
            'changes': [{'field': 'gender', 'value': ''}, {'field': 'age', 'value': '   '},
                        {'field': 'identity', 'value': '青云门弟子'}],
        }]}, ensure_ascii=False)
        _, conflicts = parse_shard_output(raw, ['李明'])
        self.assertEqual(conflicts[0]['changes'], {'identity': '青云门弟子'})

    def test_unparseable_returns_empty(self):
        self.assertEqual(parse_shard_output('毫无 JSON 的输出'), ([], []))
        self.assertEqual(parse_shard_output('{"characters": [{"name": "张三", 无效}]}'), ([], []))
        self.assertEqual(parse_shard_output('{"characters" 不是合法 JSON}'), ([], []))
        # 旧契约的裸数组不再被接受（顶层必须是对象）
        self.assertEqual(parse_shard_output('[{"name": "张三"}]'), ([], []))

    def test_non_dict_and_nameless_items_skipped(self):
        raw = json.dumps({'characters': ['字符串', {'role_type': '配角'}, {'name': '  '}, {'name': '林风'}]},
                         ensure_ascii=False)
        candidates, _ = parse_shard_output(raw)
        self.assertEqual(candidates, [{'name': '林风'}])


# ============ 合并 ============

class MergeShardResultsTest(TestCase):
    """merge_shard_results 去重、冲突并集与现值比对"""

    def test_same_name_keeps_longer_content_and_backfills(self):
        results = {
            0: {'candidates': [{'name': '林风', 'content': '# 短', 'identity': '青云门弟子'}],
                'conflicts': []},
            1: {'candidates': [{'name': '林风', 'content': '# 长得多的人设', 'faction': '青云门'}],
                'conflicts': []},
        }
        candidates, _ = merge_shard_results(results, [], {})
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]['content'], '# 长得多的人设')
        self.assertEqual(candidates[0]['faction'], '青云门')
        # 空字段用另一个分片的值回填
        self.assertEqual(candidates[0]['identity'], '青云门弟子')
        self.assertTrue(candidates[0]['is_new'])

    def test_candidates_in_existing_names_dropped(self):
        results = {0: {'candidates': [{'name': '李明'}, {'name': ''}], 'conflicts': []}}
        candidates, _ = merge_shard_results(results, ['李明'], {})
        self.assertEqual(candidates, [])

    def test_conflict_changes_union_and_current_value_diff(self):
        results = {
            0: {'candidates': [], 'conflicts': [
                {'name': '李明', 'reason': '身份不符',
                 'changes': {'identity': '青云门弟子', 'tagline': '一剑'}},
            ]},
            1: {'candidates': [], 'conflicts': [
                {'name': '李明', 'reason': '', 'changes': {'identity': '别派弟子', 'faction': '青云门'}},
                {'name': '不存在的人', 'changes': {'identity': '幽灵'}},
            ]},
        }
        existing_map = {'李明': {'identity': '穿越者', 'faction': '无', 'age': 22}}
        _, conflicts = merge_shard_results(results, ['李明'], existing_map)
        self.assertEqual(len(conflicts), 1)
        by_field = {c['field']: c for c in conflicts[0]['changes']}
        # 同一字段取先出现的分片值
        self.assertEqual(by_field['identity']['new'], '青云门弟子')
        self.assertEqual(by_field['identity']['old'], '穿越者')
        self.assertEqual(by_field['identity']['label'], '身份')
        self.assertEqual(by_field['faction']['new'], '青云门')
        # 现值缺失（None）时旧值按空串展示
        self.assertEqual(by_field['tagline']['old'], '')
        self.assertEqual(conflicts[0]['reason'], '身份不符')

    def test_conflict_same_as_current_value_dropped(self):
        """`new == old` 的空改动被剔除；无改动无说明则整项丢弃"""
        results = {0: {'candidates': [], 'conflicts': [
            {'name': '李明', 'reason': '', 'changes': {'identity': '穿越者', 'age': '22'}},
        ]}}
        existing_map = {'李明': {'identity': '穿越者', 'age': 22}}
        _, conflicts = merge_shard_results(results, ['李明'], existing_map)
        self.assertEqual(conflicts, [])

    def test_conflict_notice_without_changes_kept(self):
        results = {0: {'candidates': [], 'conflicts': [
            {'name': '李明', 'reason': '大纲中已身亡', 'changes': {}},
        ]}}
        _, conflicts = merge_shard_results(results, ['李明'], {'李明': {'identity': '穿越者'}})
        self.assertEqual(conflicts, [{'name': '李明', 'reason': '大纲中已身亡', 'changes': []}])

    def test_conflict_with_changes_already_applied_dropped(self):
        """提过改动、且改动已全部落到 DB（缓存重跑）→ 陈旧冲突丢弃，不显示「需修正」"""
        results = {0: {'candidates': [], 'conflicts': [
            {'name': '李明', 'reason': '身份与既有设定冲突',
             'changes': {'identity': '青云门执法堂首座', 'faction': '青云门'}},
        ]}}
        existing_map = {'李明': {'identity': '青云门执法堂首座', 'faction': '青云门'}}
        _, conflicts = merge_shard_results(results, ['李明'], existing_map)
        self.assertEqual(conflicts, [])


# ============ 并行抽取 ============

@override_settings(CACHES=LOCMEM_CACHE)
class ExtractCharactersShardedTest(TestCase):
    """extract_characters_sharded 事件流、缓存与失败处理"""

    def setUp(self):
        cache.clear()

    def test_empty_shards_returns_error(self):
        events = _run_sharded([], [])
        self.assertEqual(events, [('error', {'message': '大纲内容为空，无法提取角色'})])

    def test_single_shard_streams_then_complete(self):
        shards = [{'index': 0, 'title': '', 'content': '大纲内容'}]
        client = _FakeStreamClient(chunks=['{"characters": [{"name"', ': "林风"}]}'],
                                   final='{"characters": [{"name": "林风"}], "conflicts": []}')
        events = _run_sharded(shards, [client])

        kinds = [e[0] for e in events]
        # 单分片不产生分片进度 status
        self.assertNotIn('status', kinds)
        self.assertEqual(kinds[-1], 'complete')
        self.assertEqual(
            [e[1]['content'] for e in events if e[0] == 'chunk'],
            ['{"characters": [{"name"', ': "林风"}]}'],
        )
        complete = events[-1][1]
        self.assertEqual(complete['candidates'], [{'name': '林风', 'is_new': True}])
        self.assertEqual(complete['conflicts'], [])
        self.assertEqual(complete['new_count'], 1)
        self.assertEqual(complete['conflict_count'], 0)

    def test_multi_shard_chunks_not_interleaved(self):
        """同一时刻只转发一个分片的 chunk，且分片间下发分隔文本"""
        shards = [
            {'index': 0, 'title': '', 'content': '分片零'},
            {'index': 1, 'title': '', 'content': '分片一'},
        ]
        clients = [
            _FakeStreamClient(chunks=['A1', 'A2'],
                              final='{"characters": [{"name": "甲"}], "conflicts": []}'),
            _FakeStreamClient(chunks=['B1', 'B2'],
                              final='{"characters": [{"name": "乙"}], "conflicts": []}'),
        ]
        events = _run_sharded(shards, clients)

        chunk_shards = [e[1]['shard'] for e in events if e[0] == 'chunk' and 'shard' in e[1]]
        self.assertEqual(chunk_shards, sorted(chunk_shards))
        self.assertEqual(sorted(set(chunk_shards)), [0, 1])
        # 分片分隔符作为普通 chunk 下发
        separators = [e[1]['content'] for e in events
                      if e[0] == 'chunk' and '────' in e[1]['content']]
        self.assertEqual(len(separators), 1)
        self.assertIn('分片 2/2', separators[0])
        self.assertEqual(len([e for e in events if e[0] == 'status']), 3)
        self.assertEqual({c['name'] for c in events[-1][1]['candidates']}, {'甲', '乙'})

    def test_cache_hit_skips_llm(self):
        """分片内容 hash 命中缓存时复用结果，不再调用 LLM"""
        shards = [{'index': 0, 'title': '', 'content': '已缓存内容'}]
        cache.set(_shard_cache_key(1, '已缓存内容'),
                  {'candidates': [{'name': '缓存角色'}], 'conflicts': []}, 60)
        client = _FakeStreamClient(chunks=['不该出现'],
                                   final='{"characters": [], "conflicts": []}')

        events = _run_sharded(shards, [client], project_id=1)

        self.assertEqual(client.calls, 0)
        self.assertTrue(any(e[0] == 'status' and '缓存' in e[1]['message'] for e in events))
        self.assertEqual(events[-1][1]['candidates'], [{'name': '缓存角色', 'is_new': True}])

    def test_partial_shard_failure_still_completes(self):
        """部分分片失败不阻断其余分片，失败信息随 complete 下发"""
        shards = [
            {'index': 0, 'title': '', 'content': '好分片'},
            {'index': 1, 'title': '', 'content': '坏分片'},
        ]
        clients = [
            _FakeStreamClient(chunks=[], final='{"characters": [{"name": "甲"}], "conflicts": []}'),
            _FakeStreamClient(error=RuntimeError('boom')),
        ]
        events = _run_sharded(shards, clients)

        complete = events[-1][1]
        self.assertEqual(events[-1][0], 'complete')
        self.assertEqual(complete['candidates'], [{'name': '甲', 'is_new': True}])
        self.assertEqual(complete['shard_errors'], ['第 2 个分片分析失败'])

    def test_all_shards_failed_emits_error(self):
        shards = [
            {'index': 0, 'title': '', 'content': '坏分片一'},
            {'index': 1, 'title': '', 'content': '坏分片二'},
        ]
        clients = [_FakeStreamClient(error=RuntimeError('boom')), _FakeStreamClient(error=RuntimeError('boom'))]
        events = _run_sharded(shards, clients)

        self.assertEqual(events[-1][0], 'error')
        self.assertEqual(events[-1][1]['message'], '从大纲提取角色失败，请重试')

    def test_stop_event_aborts_quietly(self):
        """外部中断事件置位后立即收手，不产出 complete"""
        stop_event = threading.Event()
        stop_event.set()
        shards = [{'index': 0, 'title': '', 'content': '大纲'}]
        events = _run_sharded(shards, [_FakeStreamClient(final='{"characters": [], "conflicts": []}')],
                              stop_event=stop_event)
        self.assertEqual(events, [])