"""AI 写作痕迹检测 - 滑动窗口统计方法

从 6 个维度评估文本的 AI 味：
句式重复、情感标签堆砌、句长均匀度、否定-肯定对仗、叙述者跳出、转折词过密

用途：
- 提示词优化时，LLM 评委在评分维度中直接评估 AI 写作痕迹
- 内容生成后，作为后处理校验（可选）
"""
import re
from dataclasses import dataclass, field
from typing import List


# ── AI 味检测 ─────────────────────────────────────────────


@dataclass
class AIPatternResult:
    """单条检测规则的结果"""
    rule: str
    score: float   # 0~1，越大越像 AI
    hits: List[str] = field(default_factory=list)
    detail: str = ''


def _split_sentences(text: str) -> List[str]:
    """按中文标点分句"""
    return [s.strip() for s in re.split(r'[。！？；\n]+', text) if s.strip()]


# 修饰语/语气词（提取骨架时剥离）
_FILLERS = re.compile(
    r'(?:了|的|地|得|着|过|在|把|被|从|向|对|和|与|而|却|又|也|还|就|都|便|才|乃|则|于|以|将)'
    r'|(?:轻轻地|重重地|默默地|静静地|缓缓地|慢慢地|微微地|淡淡地|深深地|悄悄地)'
    r'|(?:忽然|突然|骤然|蓦然|猛然)'
)

_SUBJECTS = re.compile(r'^(?:他|她|它|我|你|他们|她们|我们|你们)$')


def _classify_word(word: str, position: int, total: int) -> str:
    """将词分类为句法角色"""
    word = word.rstrip('着了过')
    if _SUBJECTS.match(word):
        return 'S'
    if word in ('感到', '觉得', '意识到', '明白', '知道', '想起', '发现', '看到', '听到'):
        return 'V'
    if word in ('一阵', '一丝', '一抹', '一股', '一缕', '一片', '一道'):
        return 'X'  # 量词修饰
    # 动词的常见后缀
    if re.match(r'.*(?:走|跑|站|坐|看|听|说|笑|哭|想|望|转|停|推|拉|握|拿|放|关|开|来|去|回|到|在|着|过)$', word):
        return 'V'
    if position == 0:
        return 'S'  # 首词默认为主语
    if position >= total - 1 and total > 2:
        return 'O'  # 末词默认为宾语
    return 'V'


def _skeleton(sentence: str) -> str:
    """提取句子的句式结构角色序列

    例：「她走到窗前」→「S|V|O」，「他看着外面」→「S|V|O」
    """
    bare = _FILLERS.sub('', sentence)
    words = re.findall(r'[\u4e00-\u9fff]{2,4}(?:着|了|过)?', bare)
    words = words[:4]  # 最多取 4 个词
    if not words:
        return ''
    roles = [_classify_word(w, i, len(words)) for i, w in enumerate(words)]
    return '|'.join(roles)


def _structural_similarity(a: str, b: str) -> float:
    """两个句式角色序列的相似度"""
    if not a or not b:
        return 0.0
    roles_a = a.split('|')
    roles_b = b.split('|')
    if len(roles_a) != len(roles_b):
        return 0.0
    matches = sum(1 for x, y in zip(roles_a, roles_b) if x == y)
    return matches / len(roles_a)


def detect_ai_patterns(text: str) -> List[AIPatternResult]:
    """基于滑动窗口的 AI 味检测（6 维度）

    Returns:
        各维度检测结果列表，score ∈ [0, 1]
    """
    sentences = _split_sentences(text or '')
    if len(sentences) < 2:
        return []

    results = []

    # ── 1. 句式重复率 ──────────────────────────────────────
    skeletons = [_skeleton(s) for s in sentences]
    repeat_count = 0
    repeat_examples = []
    for i in range(len(skeletons) - 1):
        similarity = _structural_similarity(skeletons[i], skeletons[i + 1])
        if similarity > 0.7:
            repeat_count += 1
            if len(repeat_examples) < 5:
                repeat_examples.append(
                    f"「{sentences[i][-30:]}」↔「{sentences[i+1][:30]}」"
                )
    repeat_ratio = repeat_count / max(len(sentences) - 1, 1)
    results.append(AIPatternResult(
        rule='句式重复',
        score=min(repeat_ratio * 2, 1.0),
        hits=repeat_examples,
        detail=f'{repeat_count}/{len(sentences)-1} 对相邻句结构相似度>70%',
    ))

    # ── 2. 情感标签密度 ──────────────────────────────────────
    EMOTION_LABEL_RE = re.compile(
        r'(?:一丝|一抹|一股|一阵|一缕|一片|一道|一丝丝|一点点)'
        r'(?:苦涩|笑意|酸涩|暖意|寒意|怒意|哀伤|忧伤|悲凉|失落|满足|幸福|绝望|释然|欣慰|愤怒|尴尬|羞涩)'
    )
    emotion_hits = EMOTION_LABEL_RE.findall(text or '')
    emotion_density = len(emotion_hits) / max(len(sentences), 1)
    results.append(AIPatternResult(
        rule='情感标签堆砌',
        score=min(emotion_density * 3, 1.0),
        hits=emotion_hits[:5],
        detail=f'{len(emotion_hits)} 处情感标签 / {len(sentences)} 句',
    ))

    # ── 3. 句长均匀度 ──────────────────────────────────────
    lengths = [len(s) for s in sentences]
    if len(lengths) >= 3:
        avg = sum(lengths) / len(lengths)
        variance = sum((l - avg) ** 2 for l in lengths) / len(lengths)
        cv = (variance ** 0.5) / avg if avg > 0 else 0
        uniformity_score = max(0, min(1, 1 - cv * 2))
    else:
        cv = 0
        uniformity_score = 0
    results.append(AIPatternResult(
        rule='句长均匀度',
        score=uniformity_score,
        hits=[],
        detail=f'变异系数 cv={cv:.2f}（<0.2 为 AI 特征）',
    ))

    # ── 4. 否定-肯定对仗句式 ──────────────────────────────
    CONTRAST_RE = re.compile(
        r'(?:不是|并非|不只是|不仅仅是)[^。\n]{3,20}(?:而是|而是说|而是要|更是)'
    )
    contrast_hits = CONTRAST_RE.findall(text or '')
    contrast_density = len(contrast_hits) / max(len(sentences), 1)
    results.append(AIPatternResult(
        rule='否定-肯定对仗',
        score=min(contrast_density * 5, 1.0),
        hits=contrast_hits[:5],
        detail=f'{len(contrast_hits)} 处对仗句式',
    ))

    # ── 5. 叙述者跳出 ──────────────────────────────────────
    BREAK_RE = re.compile(
        r'(?:这时的.{0,4}还不知道|殊不知|在这一刻|此时的.{0,4}并不知道|也许.{0,4}不知道的是)'
    )
    break_hits = BREAK_RE.findall(text or '')
    results.append(AIPatternResult(
        rule='叙述者跳出',
        score=min(len(break_hits) * 0.3, 1.0),
        hits=break_hits[:5],
        detail=f'{len(break_hits)} 处叙述者视角跳出',
    ))

    # ── 6. 转折词过密 ──────────────────────────────────────
    TRANSITION_RE = re.compile(r'然而|但是|不过|可是|却')
    transition_hits = TRANSITION_RE.findall(text or '')
    transition_density = len(transition_hits) / max(len(sentences), 1)
    results.append(AIPatternResult(
        rule='转折词过密',
        score=max(0, min(1, (transition_density - 0.2) * 5)),
        hits=[],
        detail=f'{len(transition_hits)} 个转折词 / {len(sentences)} 句，密度 {transition_density:.2f}',
    ))

    return results


# AI 味总分的各维度权重
_DIMENSION_WEIGHTS = {
    '句式重复': 0.25,
    '情感标签堆砌': 0.20,
    '句长均匀度': 0.20,
    '否定-肯定对仗': 0.15,
    '叙述者跳出': 0.10,
    '转折词过密': 0.10,
}


def aggregate_score(results: List[AIPatternResult]) -> float:
    """汇总各维度为 0~10 的 AI 味总分"""
    if not results:
        return 0.0
    total = sum(
        r.score * _DIMENSION_WEIGHTS.get(r.rule, 0.1) for r in results
    )
    return round(min(total * 10, 10.0), 1)
