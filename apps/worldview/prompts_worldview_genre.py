"""
题材构建指引（世界观 system prompt 的**层3 内容约束层**）

层3 内部三段拼装（见 _compose_genre_layer）：
- 层3-a 通用必填骨架：WORLDVIEW_UNIVERSAL_SKELETON
    六项所有题材共享（世界定位/地理格局/时间坐标/社会结构/势力阵营/世界铁律），
    缺失即判定世界观未完善，故不写进题材常量里，避免 16 份重复。
- 层3-b 可选专题池：WORLDVIEW_OPTIONAL_TOPICS
    有则写、无则直接跳过（不必解释），同样所有题材共享。
- 层3-c 题材专属骨架：各题材 *_BASE_PROMPT，只写本题材特有的关注点与文档骨架。

结构说明：
- 每个题材一个 *_BASE_PROMPT 变量，包含该题材的**专属**关注点与骨架（不含通用必填项）
- 子题材变量基于父题材拼接，如 WORLDVIEW_XUANHUAN_BASE_PROMPT + '\n\n' + WORLDVIEW_XUANHUAN_CHUAN_YUE_PROMPT
- WORLDVIEW_GENRE_SKELETONS_DICT 为扁平字典，key 支持 "父题材" 和 "父题材/子题材" 两种，
  value 由 _compose_genre_layer() 拼成「通用必填 + 可选专题 + 题材专属」
- get_genre_guide() 按 精确匹配 → 父题材 → general 三级 fallback

与其它层的关系（完整 system prompt = 层1 + 层2 + 层3 + 层4，按拼接顺序编号）：
- 层1 基础约束层（可优化）：WORLDVIEW_BUILD_SYSTEM_PROMPT，见 prompts.py
- 层2 协议约束层（固定）：WORLDVIEW_BUILD_PROTOCOL_LAYER，见 prompts.py
- 层3 内容约束层（固定）：本文件的 WORLDVIEW_GENRE_SKELETONS_DICT
- 层4 上下文层（固定，带占位符）：WORLDVIEW_CONTEXT_TEMPLATE，见 prompts.py
本文件**不再**存放层1，也不提供已拼接层1的字典，避免两处真源。
"""


# ================================================================
#  层3-a 通用必填骨架（所有题材共享；缺失即判定世界观未完善）
# ================================================================

WORLDVIEW_UNIVERSAL_SKELETON = """\
## 通用必填维度（所有题材都必须覆盖，缺失即视为世界观未完善）
以下六项是任何故事都必须交代的"世界坐标"与"约束"，无论题材如何都不能省略；轻题材（校园/言情/体育等）可用极简写法，但不可缺项：

1. **世界定位**：这是什么世界、核心冲突、整体调性
2. **地理格局**：故事所在的空间范围、主要区域及其相对位置、主要地形水系——要有"版图感"，能回答"故事发生在哪、周边有什么"（轻题材可简化为城市/学校层面的范围）
3. **时间坐标**：纪年方式（纪元/年号/历法）、当前所处年代、关键事件的时间锚点（如"灾变后第 3 年""开元 200 年""三年高中"）
4. **社会结构**：政体或权力归属、阶层划分、基本秩序规则（人物行为的约束从何而来）
5. **势力阵营**：主要组织/群体及其相互关系（形态随题材：宗门/国家/家族/公司/公会等）
6. **世界铁律**：本世界不可违反的硬规则，**0~7 条**。只收"容易被无意违反、且违反了会破坏世界可信度"的规则，例如"施法必须消耗魔力""不存在超自然现象""死者不可复生"；常识性规则（人需呼吸进食、天体运行等）不必写入；确实没有这类规则时可写 0 条

通用必填部分应形成以下章节：
# 世界观
## 世界简介（背景概述、核心冲突、整体调性）
## 地理格局（空间范围、主要区域、地形水系）
## 时间与历法（纪年方式、当前年代、关键时间锚点）
## 社会结构（权力归属、阶层、秩序规则）
## 势力阵营（主要组织/群体及关系，含内部派系）
## 世界铁律（不可违反的硬规则，逐条列出）
"""


# ================================================================
#  层3-b 可选专题池（所有题材共享；有则写，无则跳过，不必解释）
# ================================================================

WORLDVIEW_OPTIONAL_TOPICS = """\
## 可选专题（有则补充，没有则直接跳过，不必说明原因）
以下维度按世界实际需要取舍，不影响世界观完成度：

- 经济与贸易：货币体系、商路、行会、特产资源
- 文化民俗：节庆、服饰、饮食、礼仪、语言文字
- 宗教信仰：教会/教派/祭祀体系（题材层未涵盖时）
- 传说与神话：上古传说、英雄史诗、民间怪谈
- 日常生活：交通、通讯、居住、娱乐
- 特殊禁忌：世界特有的禁令、诅咒、代价机制
"""


# ================================================================
#  玄幻/仙侠
# ================================================================

WORLDVIEW_XUANHUAN_BASE_PROMPT = """\
本世界观为【玄幻/仙侠】题材，构建时重点关注：
- 天地法则：灵气/仙气的来源与运转规则、世界边界、天道公理
- 修炼体系：境界划分（如练气→筑基→金丹→元婴...）、突破条件、寿元变化
- 功法技能：功法分类（攻伐/防御/身法/秘术）、传承方式（宗门/家族/奇遇）
- 宝物体系：法宝/灵宝等级、丹药体系、天材地宝
- 妖兽神兽：妖兽等级划分、神兽传说、契约/驭兽体系
- 种族：人族、妖族、魔族等种族的特征与关系
- 特殊规则：气运命格、轮回转世、天劫、禁忌

建议文档骨架（题材专属部分，通用必填项见上方）：
## 天地法则（灵气、自然规则、世界边界）
## 修炼体系（境界、突破、功法、丹药法宝）
## 妖兽神兽
## 种族族群
## 特殊规则（气运、轮回、禁忌、穿越/系统设定）"""

WORLDVIEW_XUANHUAN_CHUAN_YUE_PROMPT = """\
额外关注：
- 穿越设定：穿越方式（魂穿/身穿/意识穿越）、时间线、原身身份与处境
- 金手指类型：系统/面板/功法传承/前世记忆/特殊体质
- 两世界关联：是否可往返、记忆保留程度、现代知识的利用与限制
- 蝴蝶效应：穿越者对原世界历史轨迹的影响"""

WORLDVIEW_XUANHUAN_XIULIAN_PROMPT = """\
额外关注：
- 修炼节奏：前期修炼的困难与机遇、中期瓶颈、后期突破
- 天赋设定：灵根/资质的等级划分、天赋对修炼的影响
- 闭关与历练：突破方式、秘境探索、实战对修炼的促进
- 丹药辅助：丹药对修炼的作用、副作用、禁忌"""

WORLDVIEW_XUANHUAN_JIDI_PROMPT = """\
额外关注：
- 宗门结构：掌门/长老/真传/内门/外门/杂役弟子体系
- 宗门资源：灵脉、功法殿、丹药阁、试炼场
- 宗门竞争：与其他宗门的恩怨、宗门排名、大比
- 宗门内部：派系之争、传承之争、叛徒与卧底"""

WORLDVIEW_XUANHUAN_XITONG_PROMPT = """\
额外关注：
- 系统设定：系统来源（天道/外星/神秘存在）、系统功能（面板/任务/商城/抽奖）
- 升级机制：经验值/功德/气运等数值化成长体系
- 系统限制：能量来源、冷却时间、惩罚机制、系统背后的真相"""


# ================================================================
#  武侠
# ================================================================

WORLDVIEW_WUXIA_BASE_PROMPT = """\
本世界观为【武侠】题材，构建时重点关注：
- 江湖格局：名门正派、邪道魔教、帮会镖局、隐士高人
- 武功体系：内功/外功、轻功、掌法剑法、兵器谱、武功境界
- 武林规矩：门派戒律、江湖道义、比武规则、禁忌（如不得滥杀无辜）
- 历史恩怨：门派宿怨、武林往事、复仇与宽恕

建议文档骨架（题材专属部分，通用必填项见上方）：
## 江湖格局（正派、邪道、中立势力）
## 武功体系（内功外功、轻功、兵器、境界）
## 武林规矩与禁忌
## 历史恩怨（门派宿怨、武林往事）"""

WORLDVIEW_WUXIA_JIANGHU_PROMPT = """\
额外关注：
- 江湖规矩：镖路规矩、武林盟主制度、英雄帖
- 江湖奇遇：坠崖得宝、高人传功、偶得秘籍
- 江湖恩怨：门派宿怨、情仇纠葛、复仇与宽恕"""

WORLDVIEW_WUXIA_LINGXIA_PROMPT = """\
额外关注：
- 朝堂与江湖的博弈：锦衣卫/东厂对江湖的管控
- 江湖人的身份：游侠/镖师/赏金猎人/刺客
- 江湖经济：镖局运作、黑市交易、悬赏通缉"""


# ================================================================
#  西方奇幻
# ================================================================

WORLDVIEW_FANTASY_BASE_PROMPT = """\
本世界观为【西方奇幻】题材，构建时重点关注：
- 神系与信仰：诸神、教会、神术、神迹与信仰冲突
- 种族：人类、精灵、矮人、兽人、龙族等种族的文化与关系
- 魔法体系：魔法学派、施法等级、魔力来源、魔法代价与限制
- 预言与危机：世界末日预言、黑暗势力复苏

建议文档骨架（题材专属部分，通用必填项见上方）：
## 神系与信仰（诸神、教会、神术）
## 种族族群
## 魔法体系（学派、等级、代价）
## 预言与危机"""

WORLDVIEW_FANTASY_LONG_PROMPT = """\
额外关注：
- 龙族设定：龙的种类（元素龙/古龙/龙裔）、龙骑士契约、龙巢与宝藏
- 龙族与世界的关系：龙族的兴衰史、龙灾、屠龙传说"""

WORLDVIEW_FANTASY_MOFA_PROMPT = """\
额外关注：
- 魔法分类：元素魔法/召唤/亡灵/神圣/暗黑
- 魔法代价：寿命消耗/身体损伤/精神污染/契约约束
- 魔法组织：法师塔等级、魔法议会、禁忌魔法"""

WORLDVIEW_FANTASY_MAOXIAN_PROMPT = """\
额外关注：
- 冒险者体系：等级划分（F→SSS）、公会任务分级
- 地下城与副本：地下城生成机制、Boss 设定、掉落规则
- 队伍搭配：坦克/输出/辅助/治疗的职业划分"""


# ================================================================
#  科幻
# ================================================================

WORLDVIEW_SCIFI_BASE_PROMPT = """\
本世界观为【科幻】题材，构建时重点关注：
- 科技水平：关键技术（AI、星际航行、基因工程、义体、虚拟世界）、技术瓶颈
- 宇宙格局：星系分布、外星文明、文明等级、星际势力
- 能源体系：核心能源（聚变/反物质/零号元素）及其获取方式与限制
- 日常生活：交通、通讯、居住、义体改造、虚拟沉浸
- 科技伦理：AI 权利、基因改造禁忌、技术垄断

建议文档骨架（题材专属部分，通用必填项见上方）：
## 科技水平（关键技术、技术瓶颈）
## 宇宙格局（星系、外星文明、文明等级）
## 能源体系（核心能源、获取与限制）
## 日常生活（交通、通讯、义体、虚拟世界）
## 科技伦理与禁忌"""

WORLDVIEW_SCIFI_XINGJI_PROMPT = """\
额外关注：
- 星际航行方式：曲速/虫洞/超光速的原理与限制
- 星际殖民：殖民星球的环境改造、殖民者与原住民的冲突
- 外星接触：第一次接触协议、外星文明的威胁等级"""

WORLDVIEW_SCIFI_JIQI_PROMPT = """\
额外关注：
- AI 设定：强AI/弱AI 的界限、AI 权利运动、AI 叛乱
- 赛博朋克元素：巨型企业的控制、底层社会、黑客与网络空间
- 义体与改造：义体等级、改造人歧视、身体与机械的融合"""

WORLDVIEW_SCIFI_JIYIN_PROMPT = """\
额外关注：
- 基因改造：增强人种、基因歧视、基因武器
- 克隆技术：克隆人的权利、记忆复制、身份认同
- 生物危机：基因病毒、变异生物、生态崩溃"""


# ================================================================
#  历史/架空历史
# ================================================================

WORLDVIEW_HISTORY_BASE_PROMPT = """\
本世界观为【历史/架空历史】题材，构建时重点关注：
- 朝廷官制：朝廷架构、官职体系、选官制度、权力制衡
- 军事编制：各势力的军队编制、兵种、边防重镇（不同国家可有不同编制）
- 世家门阀：望族、门阀政治、党争派系
- 经济民生：赋税、货币、盐铁、漕运、市集
- 文化民俗：礼教、科举、节庆、服饰饮食
- 外患与内乱：边患、割据势力、农民起义

建议文档骨架（题材专属部分，通用必填项见上方）：
## 朝廷官制（政体、官职、选官）
## 军事编制（各势力军队、兵种、重镇）
## 世家门阀与党争
## 经济民生（赋税、货币、漕运）
## 文化民俗（礼教、科举、节庆）
## 外患与危机"""

WORLDVIEW_HISTORY_CHUAN_YUE_PROMPT = """\
额外关注：
- 穿越设定：穿越到哪个朝代/时期、原身身份（皇帝/官员/平民/士兵）
- 蝴蝶效应：穿越者引入的现代知识对历史进程的影响
- 历史约束：不能脱离时代太远，技术/思想的引入需要合理过渡
- 目标与冲突：穿越者的终极目标（改变历史/生存/回家）"""

WORLDVIEW_HISTORY_JIA_KONG_PROMPT = """\
额外关注：
- 偏离节点：历史在哪一刻发生变化、虚构的朝代/事件体系
- 新秩序：架空后的政治格局、与真实历史的差异点
- 文化延续：保留哪些真实历史元素、替换哪些设定"""

WORLDVIEW_HISTORY_QUNXIONG_PROMPT = """\
额外关注：
- 群雄割据：各方势力的地盘、兵力、核心人物
- 合纵连横：势力间的结盟、背叛、外交策略
- 战争设定：著名战役、战略要地、军事天才"""

WORLDVIEW_HISTORY_GONGDOU_PROMPT = """\
额外关注：
- 后宫/宫廷设定：后妃等级、嫔妃间的明争暗斗、宫规礼仪
- 前朝与后宫的联动：外戚干政、妃嫔家族势力、子嗣之争
- 宫廷礼制：朝会、祭祀、册封、节日庆典的具体流程"""


# ================================================================
#  都市
# ================================================================

WORLDVIEW_URBAN_BASE_PROMPT = """\
本世界观为【都市】题材，构建时重点关注：
- 表层世界：正常的现代社会结构、行业生态、市井生活
- 隐秘世界：隐藏在普通人认知之外的一面（异能者/修真者/妖怪/特殊机构）及其历史渊源
- 力量体系：异能/灵气/血脉的觉醒方式、等级划分、使用限制
- 认知规则：普通人对隐秘世界的认知程度、保密机制、暴露禁忌
- 核心冲突：隐秘势力争斗、身份暴露危机、正邪对抗

建议文档骨架（题材专属部分，通用必填项见上方）：
## 表层世界（现代社会面貌、行业生态）
## 隐秘世界（异能/超凡的存在形式、历史渊源）
## 力量体系（觉醒、等级、限制）
## 认知规则与禁忌（保密机制、暴露禁忌）"""

WORLDVIEW_URBAN_YAN_QING_PROMPT = """\
额外关注：
- 感情线设定：主角与核心角色的关系发展脉络
- 都市日常：职场、校园、社交圈中的互动场景
- 情感冲突：身份差距、误会、三角关系、家族反对"""

WORLDVIEW_URBAN_XIAO_YUAN_PROMPT = """\
额外关注：
- 校园设定：学校类型（重点/贵族/普通）、年级班级、社团
- 校园势力：学生会、社团联盟、校内帮派、体育特长生
- 校园日常：考试、竞赛、运动会、校园传说"""

WORLDVIEW_URBAN_YI_NENG_PROMPT = """\
额外关注：
- 异能觉醒：觉醒条件（基因/事件/年龄）、觉醒率
- 异能分类：元素/精神/身体强化/空间/时间等类别
- 异能者社会：异能者等级认证、异能者管理机构、异能者犯罪"""

WORLDVIEW_URBAN_SHANGZHAN_PROMPT = """\
额外关注：
- 商业体系：行业分布、企业层级、商业模式
- 财阀势力：大家族企业的内部斗争、继承权之争
- 资本博弈：股市、并购、商业间谍、技术垄断"""


# ================================================================
#  末世/灾变
# ================================================================

WORLDVIEW_APOCALYPSE_BASE_PROMPT = """\
本世界观为【末世/灾变】题材，构建时重点关注：
- 威胁体系：丧尸/变异兽/污染源/天灾的类型与等级
- 生存力量：异能觉醒/进化体系、武器装备、幸存者能力
- 资源与秩序：食物、水源、弹药、硬通货（货币体系崩溃后的一般等价物）
- 生存规则：避难所规矩、野外生存常识、人性考验
- 核心危机：灭顶威胁、内部背叛、希望所在

建议文档骨架（题材专属部分，通用必填项见上方）：
## 威胁体系（丧尸/变异/天灾，等级划分）
## 力量体系（异能/进化/装备）
## 资源与秩序（硬通货、避难所规则）
## 生存规则
## 核心危机与希望"""

WORLDVIEW_APOCALYPSE_SANGSHI_PROMPT = """\
额外关注：
- 丧尸设定：丧尸种类（普通/变异/精英/丧尸王）、进化机制
- 丧尸潮：大规模尸潮的形成规律、应对策略
- 感染规则：感染途径、潜伏期、免疫者"""

WORLDVIEW_APOCALYPSE_LINGQI_PROMPT = """\
额外关注：
- 灵气复苏：灵气复苏的原因、灵气浓度分布
- 复苏影响：动植物变异、人类觉醒、旧文明崩塌
- 新秩序：修炼者与普通人的分化、新势力的崛起"""

WORLDVIEW_APOCALYPSE_SHENGCUN_PROMPT = """\
额外关注：
- 资源争夺：食物/水源/弹药/药品的稀缺程度
- 据点建设：避难所选址、防御工事、内部管理
- 人性考验：极端环境下的道德选择、背叛与信任"""


# ================================================================
#  言情
# ================================================================

WORLDVIEW_ROMANCE_BASE_PROMPT = """\
本世界观为【言情】题材，构建时重点关注：
- 人物关系：主角情感线、核心配角关系网、情感羁绊
- 情感基调：甜宠/虐恋/先婚后爱/破镜重圆等风格定位
- 核心矛盾：身份隐瞒、误会纠葛、家族反对、命运阻隔
- 日常场景：生活细节、互动氛围、情感升温的场景设计
- 配角设定：情敌/闺蜜/长辈/助攻者的定位与作用

建议文档骨架（题材专属部分，通用必填项见上方）：
## 人物关系网（主角、核心配角、关系定位）
## 情感脉络（相遇、误会、纠葛、结局）
## 核心矛盾与冲突
## 日常场景与氛围
## 配角定位（情敌、助攻、阻碍）"""

WORLDVIEW_ROMANCE_GUDAI_PROMPT = """\
额外关注：
- 古代社会设定：朝代背景、礼教规矩、婚嫁制度
- 后宅/宫廷：妻妾关系、嫡庶之争、婆媳关系
- 古代日常：衣食住行、节日习俗、主仆关系"""

WORLDVIEW_ROMANCE_XIANDAI_PROMPT = """\
额外关注：
- 现代都市背景：职业设定（娱乐圈/职场/校园/豪门）
- 现代社交：社交媒体、网络互动、现代恋爱方式
- 职业与感情：工作场景中的相遇、事业与爱情的平衡"""

WORLDVIEW_ROMANCE_GONGDOU_PROMPT = """\
额外关注：
- 宫斗/宅斗体系：等级森严的后宫/后宅、位份晋升
- 权谋与情感：争宠手段、家族联姻、子嗣继承
- 生存策略：在高压环境中保全自身与所爱之人"""

WORLDVIEW_ROMANCE_ZHONGTIAN_PROMPT = """\
额外关注：
- 种田经商：从零开始的积累过程、经商发家路线
- 家庭经营：家族成员关系、分家/立户、教育子女
- 乡村/小镇日常：邻里关系、集市贸易、节庆民俗"""


# ================================================================
#  悬疑/推理
# ================================================================

WORLDVIEW_MYSTERY_BASE_PROMPT = """\
本世界观为【悬疑/推理】题材，构建时重点关注：
- 案件体系：核心案件、连环案件、案件之间的关联
- 案件环境：案发地特征、密室/孤岛/暴风雪山庄等封闭空间
- 真相结构：核心秘密、层层揭秘、反转设计
- 世界规则：侦探/警察/法医等职业体系、司法制度
- 暗线伏笔：线索埋设、误导设计、读者与角色的信息差
- 动机与人性：凶手动机、人性灰度、道德困境
- 氛围营造：悬疑感来源、紧张节奏、场景氛围

建议文档骨架（题材专属部分，通用必填项见上方）：
## 核心案件（案件概要、受害者、疑点、案发地与封闭空间）
## 暗线与秘密（真相结构、层层反转）
## 世界规则（刑侦体系、法律制度、特殊规则）
## 人物设定（侦探/嫌疑人/相关者）
## 线索与伏笔（已埋设的线索、误导方向）
## 氛围基调（悬疑风格、节奏感）"""

WORLDVIEW_MYSTERY_BENGE_PROMPT = """\
额外关注：
- 密室推理：密室类型（机械密室/心理密室/自然密室）、解谜逻辑
- 不在场证明：时间线诡计、多重时间线、证言矛盾
- 侦探体系：名侦探人设、推理方法（逻辑推理/演绎/归纳）"""

WORLDVIEW_MYSTERY_SHEHUI_PROMPT = """\
额外关注：
- 社会背景：案件背后的社会问题（阶层矛盾/制度缺陷/人性扭曲）
- 人物群像：多视角叙事、每个人物的秘密
- 现实主义：真实的刑侦流程、法医鉴定、证据链"""

WORLDVIEW_MYSTERY_JINGSONG_PROMPT = """\
额外关注：
- 恐怖元素：灵异现象（是否有超自然/还是人为制造恐惧）
- 心理恐惧：密闭空间、未知威胁、信任崩塌
- 生存模式：限时逃脱、死亡游戏、规则怪谈"""


# ================================================================
#  游戏
# ================================================================

WORLDVIEW_GAME_BASE_PROMPT = """\
本世界观为【游戏】题材，构建时重点关注：
- 世界规则：游戏系统（等级/属性/技能/装备）、物理规则与现实的差异
- 地图与区域：新手区/主城/副本/野外/PVP区域
- 职业体系：职业划分、技能树、转职路线
- 经济系统：货币（金币/点券）、交易市场、装备价值体系
- NPC与怪物：NPC 智能程度、怪物分布与等级、Boss 设定
- 社交系统：公会/战队、组队机制、社交关系
- 特殊机制：任务系统、成就系统、排行榜、赛季机制

建议文档骨架（题材专属部分，通用必填项见上方）：
## 世界规则（游戏系统、物理法则）
## 地图区域（主城、副本、野外区域）
## 职业与技能体系
## 装备与道具体系
## 经济系统（货币、交易、市场）
## NPC与怪物生态
## 特殊机制（任务、赛季、社交与组队）"""

WORLDVIEW_GAME_XUNI_PROMPT = """\
额外关注：
- 虚拟现实技术：VR/全息/脑机接口的技术设定
- 现实与虚拟的交织：游戏内事件对现实的影响、游戏成瘾问题
- 游戏公司设定：运营商、游戏管理员（GM）、外挂与反外挂"""

WORLDVIEW_GAME_YIJIE_PROMPT = """\
额外关注：
- 穿越到游戏世界：穿越方式、原游戏设定的保留与变化
- NPC 觉醒：NPC 是否有自我意识、NPC 与玩家的关系
- 世界真实化：游戏数值变为真实感受、死亡的真实后果"""

WORLDVIEW_GAME_XITONG_PROMPT = """\
额外关注：
- 系统界面：面板显示（属性/任务/背包/商城）、系统提示音
- 系统来源：系统从何而来、系统的目的、系统背后的操控者
- 任务与奖励：主线/支线/日常任务、奖励机制、惩罚机制"""


# ================================================================
#  军事
# ================================================================

WORLDVIEW_MILITARY_BASE_PROMPT = """\
本世界观为【军事】题材，构建时重点关注：
- 军事编制：军队组织架构（军/师/旅/团/营...）、兵种划分
- 武器装备：主战装备（坦克/战机/舰艇/导弹）、单兵装备、后勤补给
- 战略战术：战役设计、战术思想、情报战、特种作战
- 战场地理：战区地理、地形对作战的影响、要地争夺
- 政治与外交：军工体系、战时政治、国际关系、和谈与对抗
- 军人文化：军魂士气、战友兄弟情、军人荣誉与牺牲

建议文档骨架（题材专属部分，通用必填项见上方）：
## 军事编制（组织架构、兵种、编制）
## 武器装备（主战装备、后勤体系）
## 战略与战术（战役设计、情报战）
## 战场地理（战区、地形、要地）
## 人物群像（指挥官、士兵、后勤人员）
## 政治与外交（国内政治、国际关系）
## 军人文化（荣誉、牺牲、战友之情）
## 核心战役"""

WORLDVIEW_MILITARY_JIAKONG_PROMPT = """\
额外关注：
- 架空国家体系：虚构国家的军事实力对比、地缘政治
- 虚构武器：基于现实但有创新的武器装备设定
- 架空战役：原创战役的战术设计与战略意义"""

WORLDVIEW_MILITARY_JUNLV_PROMPT = """\
额外关注：
- 部队日常：训练生活、军营文化、等级纪律
- 个人成长：从新兵到老兵/军官的成长历程
- 退伍与转业：退伍后的困境、军人融入社会的过程"""

WORLDVIEW_MILITARY_DIEZHAN_PROMPT = """\
额外关注：
- 情报组织：间谍网络、情报传递方式、反间谍
- 谍战手段：身份伪装、密码破译、策反与反策反
- 暗线博弈：多层身份、信任危机、牺牲与背叛"""


# ================================================================
#  灵异/恐怖
# ================================================================

WORLDVIEW_SUPERNATURAL_BASE_PROMPT = """\
本世界观为【灵异/恐怖】题材，构建时重点关注：
- 灵异规则：鬼魂/妖怪/邪祟的存在形式、能力等级、弱点
- 世界法则：阴阳两界的关系、因果报应、功德罪业
- 驱邪体系：道士/法师/灵媒的能力体系、驱邪道具与仪式
- 恐怖来源：灵异现象的触发条件、禁忌行为、诅咒规则、核心威胁
- 民俗元素：民间传说、禁忌习俗、祭祀仪式、风水堪舆
- 凡人视角：普通人如何应对灵异事件、知情者与普通人的界限

建议文档骨架（题材专属部分，通用必填项见上方）：
## 世界设定（灵异规则、阴阳关系）
## 灵异体系（鬼魂/妖怪分类、能力等级）
## 驱邪体系（道士/法师、道具与仪式）
## 恐怖规则（触发条件、禁忌、诅咒机制、核心威胁）
## 民俗与禁忌（传说、仪式、风水）"""

WORLDVIEW_SUPERNATURAL_DUSHI_PROMPT = """\
额外关注：
- 都市灵异：现代城市中的灵异现象（电梯/医院/地铁/高楼）
- 都市传说：校园怪谈、午夜凶铃式都市传说的起源与真相
- 现代与灵异的碰撞：手机/监控/互联网在灵异事件中的作用"""

WORLDVIEW_SUPERNATURAL_MINSU_PROMPT = """\
额外关注：
- 民间禁忌：各地独特禁忌习俗、犯忌的后果
- 乡村灵异：村庄传说、古老仪式、宗族与灵异的关系
- 乩童/跳大神/问米等民间通灵方式"""

WORLDVIEW_SUPERNATURAL_DAOMU_PROMPT = """\
额外关注：
- 墓葬体系：古墓结构（封土/墓道/棺椁/陪葬坑）、风水选址
- 盗墓规则：行规暗语、盗墓工具、粽子/尸变等危险
- 机关与诅咒：古墓防盗机关、墓主人留下的诅咒"""


# ================================================================
#  体育/竞技
# ================================================================

WORLDVIEW_SPORTS_BASE_PROMPT = """\
本世界观为【体育/竞技】题材，构建时重点关注：
- 竞技项目：具体运动项目（篮球/足球/格斗/赛车/田径等）及核心规则
- 赛事体系：联赛等级、赛制规则（常规赛/季后赛/淘汰赛/杯赛）、核心赛事与目标
- 训练体系：训练方法、体能提升、技术突破、伤病管理
- 选手成长：从新手到顶尖选手的成长路径、天赋与努力
- 团队与对手：队友配合、对手刻画、宿敌关系
- 粉丝与商业：粉丝文化、赞助商、媒体曝光、商业价值
- 药物与黑幕：兴奋剂、假赛、黑哨、权力交易

建议文档骨架（题材专属部分，通用必填项见上方）：
## 竞技项目（项目规则、赛事体系）
## 联赛与赛事（等级、赛制、重要赛事、核心目标）
## 训练体系（训练方法、体能、伤病管理）
## 选手成长路径
## 团队与对手关系
## 粉丝与商业生态
## 行业黑幕与争议"""

WORLDVIEW_SPORTS_DIANJING_PROMPT = """\
额外关注：
- 电竞体系：游戏项目（MOBA/FPS/RTS）、战队架构、教练分析师
- 电竞生态：训练基地、青训体系、退役转型、选手寿命
- 赛事文化：世界赛、联赛、转会期、选手人气"""

WORLDVIEW_SPORTS_QIULEI_PROMPT = """\
额外关注：
- 球类运动：具体球类规则（篮球/足球/排球/乒乓球）
- 国际赛事：世界杯/奥运会/洲际赛的参赛机制与荣誉
- 俱乐部运营：转会市场、薪资体系、青训营"""

WORLDVIEW_SPORTS_GEDOU_PROMPT = """\
额外关注：
- 格斗体系：具体格斗类型（拳击/MMA/综合格斗/传统武术）
- 赛事规则：量级划分、比赛规则、裁判体系
- 搏击精神：武德、尊重对手、胜利的意义"""


# ================================================================
#  轻小说/二次元
# ================================================================

WORLDVIEW_LIGHTNOVEL_BASE_PROMPT = """\
本世界观为【轻小说/二次元】题材，构建时重点关注：
- 特殊能力：异能/魔法/超能力的设定与限制
- 日常设定：校园/社团/打工/生活场景的设定
- 非日常要素：战斗/冒险/超自然事件的触发机制
- 角色关系网：好感度、阵营、羁绊（角色卡本身归角色模块）
- 情感线：后宫/单推/友情向、角色间的情感发展
- 次文化元素：cosplay/同人/偶像/游戏/宅文化
- 幽默元素：吐槽、误会、反差萌、日常搞笑场景

建议文档骨架（题材专属部分，通用必填项见上方）：
## 特殊能力体系
## 日常设定（学校/社团/生活场景）
## 非日常要素（战斗/冒险/超自然事件）
## 角色关系网（好感度、阵营、羁绊）
## 情感线与事件
## 幽默与吐槽体系"""

WORLDVIEW_LIGHTNOVEL_YISHIJIE_PROMPT = """\
额外关注：
- 异世界设定：异世界的种族/魔法/社会体系
- 转生/召唤方式：异世界转生/召唤/穿越的方式与条件
- 现代知识的利用：现代常识在异世界的差异化优势
- 回归条件：是否可以返回地球、回归的代价"""

WORLDVIEW_LIGHTNOVEL_XIAOYUAN_PROMPT = """\
额外关注：
- 校园设定：学校类型、班级、社团活动
- 学园事件：文化祭/体育祭/修学旅行/校园传说
- 校园恋爱：告白场景、约会、校园情侣的日常"""

WORLDVIEW_LIGHTNOVEL_HOUGONG_PROMPT = """\
额外关注：
- 后宫成员：每个角色的独特属性与魅力点
- 互动模式：角色间的化学反应、日常互动场景
- 选择与成长：主角在众多感情中的成长与选择"""


# ================================================================
#  无限流/诸天万界
# ================================================================

WORLDVIEW_INFINITE_BASE_PROMPT = """\
本世界观为【无限流/诸天万界】题材，构建时重点关注：
- 世界规则：副本/世界的进入机制、通关条件、失败惩罚
- 主世界：主世界设定（空间/组织/日常生活）、副本间的过渡
- 副本体系：副本类型（恐怖/竞技/剧情/生存）、难度分级、评分机制
- 能力获取：从副本中获得的能力/道具/属性点、成长路线
- 真相与阴谋：世界运行的终极规则、背后操控者、最终目标
- 队友与对手：组队机制、队友间的信任与背叛（角色卡归角色模块）

建议文档骨架（题材专属部分，通用必填项见上方）：
## 主世界设定（空间规则、日常生活）
## 副本体系（类型、难度、通关条件）
## 能力与道具系统
## 规则与惩罚（死亡规则、复活机制、违规惩罚）
## 真相线索（世界的本质、终极目标）
## 经典副本设定"""

WORLDVIEW_INFINITE_KONGBU_PROMPT = """\
额外关注：
- 恐怖副本：副本类型（鬼屋/诅咒/怪谈/密室）、恐怖氛围
- 求生规则：副本内特殊规则、存活条件、禁忌行为
- 死亡方式：各种死法的设定、死亡预告与伏笔"""

WORLDVIEW_INFINITE_ZHUTIAN_PROMPT = """\
额外关注：
- 诸天穿越：穿越到不同影视/小说/动漫世界的方式
- 剧情介入：如何在原有剧情中行动、蝴蝶效应
- 世界碎片：不同世界的关联、世界融合的可能"""


# ================================================================
#  通用（兜底）
# ================================================================

WORLDVIEW_GENERAL_BASE_PROMPT = """\
本世界观未指定特定题材，按通用虚构世界框架构建，可根据作者的题材描述灵活调整章节。

建议文档骨架（题材专属部分，通用必填项见上方）：
## 力量/能力体系（若存在超自然元素）
## 种族/族群（若存在多种族）
## 历史脉络（上古、近代、当前危机、未来走向）
## 特殊规则（禁忌、秘密、世界特有机制）"""


# ================================================================
#  层3-c 题材专属骨架索引（只含题材专属部分）
#  key 格式：'父题材' 或 '父题材/子题材'
#
#  注意：这里只是「题材专属」那一段，不含通用必填与可选专题。
#        对外可用的完整层3 由文件末尾的 _compose_genre_layer() 拼装成
#        WORLDVIEW_GENRE_SKELETONS_DICT；本字典不含 WORLDVIEW_BUILD_SYSTEM_PROMPT（层1，可优化），
#        层1 与层4 的组装统一在 apps/worldview/prompts.py 完成。
# ================================================================

_GENRE_BODIES = {
    # --- 玄幻/仙侠 ---
    'xuanhuan': WORLDVIEW_XUANHUAN_BASE_PROMPT,
    'xuanhuan/chuan_yue': WORLDVIEW_XUANHUAN_BASE_PROMPT + '\n\n' + WORLDVIEW_XUANHUAN_CHUAN_YUE_PROMPT,
    'xuanhuan/xiulian': WORLDVIEW_XUANHUAN_BASE_PROMPT + '\n\n' + WORLDVIEW_XUANHUAN_XIULIAN_PROMPT,
    'xuanhuan/jidi': WORLDVIEW_XUANHUAN_BASE_PROMPT + '\n\n' + WORLDVIEW_XUANHUAN_JIDI_PROMPT,
    'xuanhuan/xitong': WORLDVIEW_XUANHUAN_BASE_PROMPT + '\n\n' + WORLDVIEW_XUANHUAN_XITONG_PROMPT,

    # --- 武侠 ---
    'wuxia': WORLDVIEW_WUXIA_BASE_PROMPT,
    'wuxia/jianghu': WORLDVIEW_WUXIA_BASE_PROMPT + '\n\n' + WORLDVIEW_WUXIA_JIANGHU_PROMPT,
    'wuxia/lingxia': WORLDVIEW_WUXIA_BASE_PROMPT + '\n\n' + WORLDVIEW_WUXIA_LINGXIA_PROMPT,

    # --- 西方奇幻 ---
    'fantasy': WORLDVIEW_FANTASY_BASE_PROMPT,
    'fantasy/long': WORLDVIEW_FANTASY_BASE_PROMPT + '\n\n' + WORLDVIEW_FANTASY_LONG_PROMPT,
    'fantasy/mofa': WORLDVIEW_FANTASY_BASE_PROMPT + '\n\n' + WORLDVIEW_FANTASY_MOFA_PROMPT,
    'fantasy/maoxian': WORLDVIEW_FANTASY_BASE_PROMPT + '\n\n' + WORLDVIEW_FANTASY_MAOXIAN_PROMPT,

    # --- 科幻 ---
    'scifi': WORLDVIEW_SCIFI_BASE_PROMPT,
    'scifi/xingji': WORLDVIEW_SCIFI_BASE_PROMPT + '\n\n' + WORLDVIEW_SCIFI_XINGJI_PROMPT,
    'scifi/jiqi': WORLDVIEW_SCIFI_BASE_PROMPT + '\n\n' + WORLDVIEW_SCIFI_JIQI_PROMPT,
    'scifi/jiyin': WORLDVIEW_SCIFI_BASE_PROMPT + '\n\n' + WORLDVIEW_SCIFI_JIYIN_PROMPT,

    # --- 历史/架空 ---
    'history': WORLDVIEW_HISTORY_BASE_PROMPT,
    'history/chuan_yue': WORLDVIEW_HISTORY_BASE_PROMPT + '\n\n' + WORLDVIEW_HISTORY_CHUAN_YUE_PROMPT,
    'history/jia_kong': WORLDVIEW_HISTORY_BASE_PROMPT + '\n\n' + WORLDVIEW_HISTORY_JIA_KONG_PROMPT,
    'history/qunxiong': WORLDVIEW_HISTORY_BASE_PROMPT + '\n\n' + WORLDVIEW_HISTORY_QUNXIONG_PROMPT,
    'history/gongdou': WORLDVIEW_HISTORY_BASE_PROMPT + '\n\n' + WORLDVIEW_HISTORY_GONGDOU_PROMPT,

    # --- 都市 ---
    'urban': WORLDVIEW_URBAN_BASE_PROMPT,
    'urban/yan_qing': WORLDVIEW_URBAN_BASE_PROMPT + '\n\n' + WORLDVIEW_URBAN_YAN_QING_PROMPT,
    'urban/xiao_yuan': WORLDVIEW_URBAN_BASE_PROMPT + '\n\n' + WORLDVIEW_URBAN_XIAO_YUAN_PROMPT,
    'urban/yi_neng': WORLDVIEW_URBAN_BASE_PROMPT + '\n\n' + WORLDVIEW_URBAN_YI_NENG_PROMPT,
    'urban/shangzhan': WORLDVIEW_URBAN_BASE_PROMPT + '\n\n' + WORLDVIEW_URBAN_SHANGZHAN_PROMPT,

    # --- 末世/灾变 ---
    'apocalypse': WORLDVIEW_APOCALYPSE_BASE_PROMPT,
    'apocalypse/sangshi': WORLDVIEW_APOCALYPSE_BASE_PROMPT + '\n\n' + WORLDVIEW_APOCALYPSE_SANGSHI_PROMPT,
    'apocalypse/lingqi': WORLDVIEW_APOCALYPSE_BASE_PROMPT + '\n\n' + WORLDVIEW_APOCALYPSE_LINGQI_PROMPT,
    'apocalypse/shengcun': WORLDVIEW_APOCALYPSE_BASE_PROMPT + '\n\n' + WORLDVIEW_APOCALYPSE_SHENGCUN_PROMPT,

    # --- 言情 ---
    'romance': WORLDVIEW_ROMANCE_BASE_PROMPT,
    'romance/gudai': WORLDVIEW_ROMANCE_BASE_PROMPT + '\n\n' + WORLDVIEW_ROMANCE_GUDAI_PROMPT,
    'romance/xiandai': WORLDVIEW_ROMANCE_BASE_PROMPT + '\n\n' + WORLDVIEW_ROMANCE_XIANDAI_PROMPT,
    'romance/gongdou': WORLDVIEW_ROMANCE_BASE_PROMPT + '\n\n' + WORLDVIEW_ROMANCE_GONGDOU_PROMPT,
    'romance/zhongtian': WORLDVIEW_ROMANCE_BASE_PROMPT + '\n\n' + WORLDVIEW_ROMANCE_ZHONGTIAN_PROMPT,

    # --- 悬疑/推理 ---
    'mystery': WORLDVIEW_MYSTERY_BASE_PROMPT,
    'mystery/benge': WORLDVIEW_MYSTERY_BASE_PROMPT + '\n\n' + WORLDVIEW_MYSTERY_BENGE_PROMPT,
    'mystery/shehui': WORLDVIEW_MYSTERY_BASE_PROMPT + '\n\n' + WORLDVIEW_MYSTERY_SHEHUI_PROMPT,
    'mystery/jingsong': WORLDVIEW_MYSTERY_BASE_PROMPT + '\n\n' + WORLDVIEW_MYSTERY_JINGSONG_PROMPT,

    # --- 游戏 ---
    'game': WORLDVIEW_GAME_BASE_PROMPT,
    'game/xuni': WORLDVIEW_GAME_BASE_PROMPT + '\n\n' + WORLDVIEW_GAME_XUNI_PROMPT,
    'game/yijie': WORLDVIEW_GAME_BASE_PROMPT + '\n\n' + WORLDVIEW_GAME_YIJIE_PROMPT,
    'game/xitong': WORLDVIEW_GAME_BASE_PROMPT + '\n\n' + WORLDVIEW_GAME_XITONG_PROMPT,

    # --- 军事 ---
    'military': WORLDVIEW_MILITARY_BASE_PROMPT,
    'military/jiakong': WORLDVIEW_MILITARY_BASE_PROMPT + '\n\n' + WORLDVIEW_MILITARY_JIAKONG_PROMPT,
    'military/junlv': WORLDVIEW_MILITARY_BASE_PROMPT + '\n\n' + WORLDVIEW_MILITARY_JUNLV_PROMPT,
    'military/diezhan': WORLDVIEW_MILITARY_BASE_PROMPT + '\n\n' + WORLDVIEW_MILITARY_DIEZHAN_PROMPT,

    # --- 灵异/恐怖 ---
    'supernatural': WORLDVIEW_SUPERNATURAL_BASE_PROMPT,
    'supernatural/dushi': WORLDVIEW_SUPERNATURAL_BASE_PROMPT + '\n\n' + WORLDVIEW_SUPERNATURAL_DUSHI_PROMPT,
    'supernatural/minsu': WORLDVIEW_SUPERNATURAL_BASE_PROMPT + '\n\n' + WORLDVIEW_SUPERNATURAL_MINSU_PROMPT,
    'supernatural/daomu': WORLDVIEW_SUPERNATURAL_BASE_PROMPT + '\n\n' + WORLDVIEW_SUPERNATURAL_DAOMU_PROMPT,

    # --- 体育/竞技 ---
    'sports': WORLDVIEW_SPORTS_BASE_PROMPT,
    'sports/dianjing': WORLDVIEW_SPORTS_BASE_PROMPT + '\n\n' + WORLDVIEW_SPORTS_DIANJING_PROMPT,
    'sports/qiulei': WORLDVIEW_SPORTS_BASE_PROMPT + '\n\n' + WORLDVIEW_SPORTS_QIULEI_PROMPT,
    'sports/gedou': WORLDVIEW_SPORTS_BASE_PROMPT + '\n\n' + WORLDVIEW_SPORTS_GEDOU_PROMPT,

    # --- 轻小说/二次元 ---
    'lightnovel': WORLDVIEW_LIGHTNOVEL_BASE_PROMPT,
    'lightnovel/yishijie': WORLDVIEW_LIGHTNOVEL_BASE_PROMPT + '\n\n' + WORLDVIEW_LIGHTNOVEL_YISHIJIE_PROMPT,
    'lightnovel/xiaoyuan': WORLDVIEW_LIGHTNOVEL_BASE_PROMPT + '\n\n' + WORLDVIEW_LIGHTNOVEL_XIAOYUAN_PROMPT,
    'lightnovel/hougong': WORLDVIEW_LIGHTNOVEL_BASE_PROMPT + '\n\n' + WORLDVIEW_LIGHTNOVEL_HOUGONG_PROMPT,

    # --- 无限流/诸天万界 ---
    'infinite': WORLDVIEW_INFINITE_BASE_PROMPT,
    'infinite/kongbu': WORLDVIEW_INFINITE_BASE_PROMPT + '\n\n' + WORLDVIEW_INFINITE_KONGBU_PROMPT,
    'infinite/zhutian': WORLDVIEW_INFINITE_BASE_PROMPT + '\n\n' + WORLDVIEW_INFINITE_ZHUTIAN_PROMPT,

    # --- 通用 ---
    'general': WORLDVIEW_GENERAL_BASE_PROMPT,
}


# ================================================================
#  层3 三段拼装与对外查表字典
#  用途：
#  1. 供 build_worldview_system_prompt() 查表，拼出线上 system prompt 的层3
#  2. 供提示词工作台作为「不参与优化」的固定段注入优化评测
# ================================================================

def _compose_genre_layer(genre_body: str) -> str:
    """拼装单个题材的层3：通用必填 + 可选专题 + 题材专属"""
    return '\n\n'.join((
        WORLDVIEW_UNIVERSAL_SKELETON,
        WORLDVIEW_OPTIONAL_TOPICS,
        genre_body,
    ))


# 对外字典：每个题材 = 通用必填骨架 + 可选专题池 + 题材专属骨架
WORLDVIEW_GENRE_SKELETONS_DICT = {
    key: _compose_genre_layer(body) for key, body in _GENRE_BODIES.items()
}
