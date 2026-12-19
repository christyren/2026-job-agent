# 结果缓存（Result Cache）— 迭代 30（2026-12-06）

## 一句话
同一个岗位第二次来评分，不再重新调 LLM：直接用上次的结果，省一次调用的钱。

## 为什么需要
- 里程碑 3 的评分每次都要调一次模型（或离线评分器）。晨报、重跑、崩溃后恢复，都会把同一批岗位再评一遍。
- JD 没变，结论几乎不变。重复调用 = 花同样的钱，买同样的答案。
- 缓存把「答案」按「哪个岗位 + 哪个版本的评分器」存下来，第二次直接还。

## 三个概念（和今天 LeetCode 的 LC 146 是同一套）
- **LRU（最近最少使用）**：缓存容量固定（默认 100 条）。满了再进新条，就踢掉「最久没人碰」的那条。Python 里 `OrderedDict.move_to_end` 一行实现；LC 146 的 Java 版是 HashMap + 双向链表，形状一样。
- **TTL（过期时间）**：每条结果带 `stored_at`，默认 7 天过期。JD 会改、薪资会变、岗位会下线，缓存不能永久有效。过期 = 当没命中，重新算。
- **缓存键（cache key）**：`{岗位指纹}|{评分器版本}`。指纹复用里程碑 2 的 `job_fingerprint`；评分器一换版本，旧结果自动失效——不让旧评分器背新版本的锅。

## 怎么用
```bash
python3 -m job_agent.cache   # 四段演示：命中 / 过期 / 淘汰 / 账本
```

```python
from job_agent.cache import ResultCache, cached_score_job
cache = ResultCache(capacity=100, ttl_seconds=7 * 24 * 3600)
result, was_cached = cached_score_job(job, prefs, heuristic_scorer, cache)
print(cache.stats())        # hits / misses / hit_rate / evictions / expired
```

## 诚实写下的取舍
- **迭代 32 之前只在内存里，不落盘**：重启就清空。迭代 32 起落盘到 `data/cache.json`（write-through + 原子写），重启后结论还在；但它仍是省钱的性能层，不是 durable 状态（里程碑 5 的规矩：只有文件里的才是真相）——区别在于，缓存文件是**派生数据**，删了能重算；申请库和长期 memory 删了就真没了。
- **JD 改动曾经只能等 TTL**：迭代 32 之前，JD 在一周内改了，旧结论会活到过期为止。迭代 32 起，键里加了 JD 描述的 sha1，改一个字就是新键、重新评分；等不及 TTL 的手动清空仍在（`cache_stats(action='clear')`，内存和文件一起清）。
- **命中率是唯一验收指标**：命中率 0% 的缓存纯属负担；演示里 20% 只是因为演示只有 5 次调用、样本太小。

## 迭代 31（2026-12-07）：接进工具层
- 迭代 30 只做了独立的 `ResultCache` + `cached_score_job`，还没进 agent loop。**接线**就是这一步：`tools.score_jobs(source='store')` 现在走共享缓存打分，每行带 `cached: true/false`，返回里带 `cache` 统计块；新工具 `cache_stats` 只读看账本（`action='clear'` 可手动清空）。
- **共享缓存（shared cache）**：工具层在 `cache.py` 里只持有一个模块级实例 `get_shared_cache()`。如果每次调用都 `ResultCache()` 一个新的，命中率永远是 0%——缓存必须活得比一次调用久。生产里这对应进程级缓存或 Redis，形状一样：创建一次、到处复用。
- **eval 故意不走缓存**：`score_jobs('eval')` 测的是评分器本身，不是缓存。eval 走缓存的话，评分器改了、旧结论还在，10/10 可能是假的。
- **手动失效补上了**：`ResultCache.clear()` 丢弃全部条目、计数保留。JD 改了等不及 7 天 TTL 时用它。清空只丢答案、不碰 durable 文件。
- **语义缓存（下一步的路，不做）**：今天的键是精确指纹——JD 改一个字就是新岗位、重新算。真实产品里还有「意思一样就算命中」的语义缓存（embedding 比相似度），代价是可能把「差不多」的问题当成「同一个」来回答，阈值调不好会答错。见参考 2。

## 迭代 32（2026-12-08）：缓存落盘（Durable Cache）

- **昨天练习的答案，写成代码了**：落盘的好处是重启后还省钱（进程重启不再全 miss）；麻烦有两件——① 文件和内存可能不一致（两个进程同时写、写到一半崩溃）→ 用**原子写**解决：先写同目录临时文件、fsync、再 `os.replace()` 一步换上去，读者永远看到旧的完整文件或新的完整文件，绝看不到写一半的；② 「只有文件里的才是真相」会不会被打破 → 不会，因为缓存文件是**派生数据**（derived data）：删了它只丢已经省下的钱，结论随时能重算；真正的真相仍是 `applications.json` / `agent_memory.json` / `approvals.json`。所以 `data/cache.json` 进了 `.gitignore`，而那三个文件是提交进仓库的——能重建的，不配叫真相。
- **读盘是防御式的**：文件不存在 → 空缓存（不是报错）；JSON 坏了 / 格式不对 → 空缓存 + 错误记进报告；某条记录坏了（verdict 不在枚举里等）→ 只跳过那条，好的照常载入；已经过期的条目 → 载入时直接丢弃、记进 expired。缓存文件坏了，程序绝不能跟着倒下——它只是个省钱的加速层。
- **键里加了 JD 内容哈希**：回答 12/07 复盘的问题——旧键是 `{岗位指纹}|{评分器版本}`，而里程碑 2 的指纹不含 JD 正文，所以 JD 改一个字，旧缓存完全看不见、旧结论照还到 TTL 为止。现在键是 `{岗位指纹}|{评分器版本}|{JD 描述 sha1 前 12 位}`，描述改一个字就是新键、重新评分。空白格式变化（换行/多余空格）先归一化，不触发重算；没有描述的记录用 `nodesc`。
- **接线**：`score_jobs('store')` 打完分后把共享缓存写回 `data/cache.json`（write-through）；下次进程启动，`get_shared_cache()` 第一次创建时自动读盘。`reload_shared_cache()` 是「模拟重启 / 忘掉内存、重新信文件」的显式操作；`cache_stats(action='clear')` 现在内存和文件一起清——只清内存不清文件，下次启动旧结论会复活，那「清空」就是在撒谎。
- **计数器不落盘**：hits/misses 是「这个进程会话」的统计，不是真相；文件里只存条目 + `stored_at` + 容量/TTL 元数据。

## 迭代 33（2026-12-09）：缓存键补全（Cache-Key Completeness）

- **昨天练习的答案，写成代码了**：12/08 练习②问「薪资改高了，命中缓存还是重新评分？」——答案是：迭代 32 的键只看 JD 描述，薪资变了键不变，旧结论会把旧薪资的判断端上桌。今天把洞补上：键现在哈希的是**评分函数读到的全部输入的规范化快照**（`scoring_inputs_snapshot`）——岗位的公司/标题/地点/链接/描述/薪资/年限/role_type，加上偏好里评分真正读的六个字段（排除公司、排除岗位类型、最高年限、最低薪资、技能、偏好地点）。薪资 $180k→$140k 现在是新键，重新评分，硬规则（低于 $150k 下限）直接判 no_match——而且这次重评是免费的：硬规则在调评分器之前就决定了，LLM 一次都没调。
- **只进「会改变结论」的输入**：偏好里评分器不读的字段（deprioritize_companies、target_roles、needs_sponsorship、other_locations_ok）故意不进快照——改了它们不触发重评，否则每次无害的偏好编辑都要为全部结论重新付费。**欠失效（under-invalidation）端上过期的错误答案；过失效（over-invalidation）浪费钱重算相同的东西。快照就是这两者之间的精确边界**——它不是「把整个岗位 dict 哈希了」，而是照着 `scoring.py` 一行行数出来「评分到底读了什么」。
- **先规范化，再哈希**：字符串先小写 + 合并空白（"DataFlow" 与 "dataflow" 是同一输入、重排版的 JD 是同一输入）、列表先排序（技能换个顺序是同一输入）、整数 float 当 int（180000.0 == 180000）。没有规范化，表面改动会白白打爆缓存——和上面的洞正好是反方向的失败。
- **旧条目无害**：迭代 32 的键形状一样（三段），但只哈希了描述，所以旧条目永远匹配不上新键——它们照常载入、静静躺着、7 天 TTL 一到过期。不写迁移代码：它们是派生数据，丢了只丢已经省下的钱，TTL 会收拾干净。
- **demo 顺手修了一个旧 bug**：demo 里的 prefs 写的是 `min_base_salary_usd`，而 `hard_filter` 读的是 `min_base_usd`——薪资下限在 demo 里从没生效过（$140k 也拦不住）。已改成正确的键名；这是「字段名差一个词、测试还全绿」的典型教训：demo 的 prefs 是手写的，没走 `preferences.json`，所以没人发现。

## 迭代 34（2026-12-10）：语义缓存（Semantic Cache）

- **精确缓存的盲区**：迭代 33 的键是「全部输入的哈希」，JD 改一个字就是新键、重新评分——正确，但浪费：同一岗位重贴时 JD 常常只是换了说法（"build distributed systems" → "develop distributed systems"、段落换顺序、删一句废话），结论完全一样，却要重新付一次评分的钱。**语义缓存**补这一层：不比字节、比意思——把岗位文本变成向量，两版 JD 的余弦相似度过了阈值，就把旧结论端上桌。
- **Embedding 与余弦相似度**：文本 → 一组数字（向量），"意思相近" 变成 "向量夹角小"。生产用真正的 embedding 模型（all-MiniLM-L6-v2、text-embedding-3-small 等）；本项目没有 API key、也不引新依赖，所以用诚实的替身：**TF 词频向量**（每个词一个维度，值是出现次数÷总数），词序丢了，但"同一批词、换个顺序"仍得 1.0——正好就是重贴 JD 的样子。向量化函数是可换的（`vectorize` 参数）：真模型来了只换这一个函数，查找、阈值、护栏都不动——和里程碑 4 的检索接口同一招。余弦相似度 `dot / (|a|·|b|)`：1.0 是同一批词、0.0 是完全不搭；它只看夹角不看长度，所以长 JD 和短 JD 用同一批词也能得 1.0。
- **阈值是精度旋钮，不是真理**：起点 0.90（生产常见 0.90–0.95）。太低，意思"差不多"的岗位会被当成同一个、错答案照发；太高，什么都命中不了、缓存成摆设。正确值要在自己的流量上量两组分数的分布（paraphrase 组 vs near-miss 组）再定——今天的 demo 直接打印两组的实际分数，差距看得见、不是抄博客的。
- **近 miss 陷阱（今天最值得记的一条）**：删掉 sponsorship 那句话的 JD，和原版余弦相似度 **0.929**——过了 0.90，但评分信心差 0.15（0.95 → 0.80，sponsorship 提到值 +0.15）。只看相似度，就会把旧的 0.95 错发出去。词袋看不见"缺了什么"。所以语义命中还要过三道护栏：**同公司**（不同公司绝不共用结论）、**非文本输入全等**（薪资/年限/地点/偏好快照去掉标题描述后逐字节相同——迭代 33 的边界没动，只是文本比较变软了）、**决定性 flags 一致**（sponsorship 提没提、描述够不够 80 字——照着 heuristic_scorer 的信心项抄的）。护栏故意保守：证明不了决定性事实相同，就拒绝命中、重新评分——漏命中只花钱，错命中赔答案。
- **落盘**：语义索引（规范化文本 + 非文本快照 + flags + 公司）存在每条缓存记录的 `meta` 里，随迭代 32 的 `data/cache.json` 一起原子写盘；重启后语义命中还在。迭代 34 之前的旧记录没有 meta：精确命中照常，语义命中永远找不到它（不是 bug，是"旧记录没有索引"）。`ResultCache` 为此多了 `put(..., meta=)`、`live_entries()`（带 meta 的存活条目扫描）、`touch()`（语义命中刷新 LRU 位置、但不冒充精确命中计数）。
- **成本与规模的老实话**：查找是 O(n) 全表扫描，容量 100 时忽略不计；上万条时扫描比重新调 LLM 还贵，生产要换 ANN 索引（FAISS / HNSW / Redis Search），查找接口不变。迭代 35 已把语义层接进 `tools.score_jobs('store')`，三级缓存是现在的默认生产路径（见下节）。

## 迭代 35（2026-12-11）：语义层接进工具（三级缓存）

- **接线本身只有三处**：`score_jobs('store')` 改调 `cached_score_job_semantic`（不再调 `cached_score_job`）、每行多两个字段 `kind`（exact / semantic / fresh）与 `similarity`（精确命中 1.0、语义命中是余弦值、fresh 是 `None`——fresh 的意思是"我们重新评了"，不是"相似度为 0"）、回复的 `"cache"` 块换成三级合并统计（`combined_stats()`）。`eval` 路径仍绕开一切缓存——eval 测的是评分器，不是缓存。
- **共享单例 + 换包装护栏**：`get_shared_semantic_cache()` 是包着共享 `ResultCache` 的单例。`reset_shared_cache()` 会换掉底层的 `ResultCache` 实例，如果语义包装还指着旧实例，工具就会对着一个"死缓存"评分（写进去的东西下个进程看不见、读也读不到新条目）。所以每次取共享语义缓存时先比对：包装的 `.cache` 不是当前共享实例就重新包。计数器随包装一起重开——没关系，计数器本来就是会话统计（迭代 32 定下的规矩）。
- **省钱数字要按三级算**：底层 `ResultCache.stats()` 的 `hits` 只数精确命中——语义命中在它眼里是一次 get() 未命中（精确键没对上），所以光看它会低估省下的钱。`combined_stats()` 以 `SemanticCache` 的计数器为准：`calls_saved = exact_hits + semantic_hits`，美元数仍按每次评分 $0.011 算。`cache_stats` 的回复里两行都留着：精确行是底层真相、语义行是三级真相，别只看一行下结论。
- **只读操作不准创建状态**：`cache_stats('stats')` 只在共享语义包装已经存在时才附上 `"semantic"` 块；如果从来没跑过 `score_jobs('store')`，回复里就没有这一块。"问问缓存怎么样"不应该悄悄创建一个缓存——和里程碑 5 "读状态不写状态"同一条规矩。
- **实测（工具层真跑）**：原版 JD 第一次 fresh（match, 0.95）→ 同一岗位再跑 exact（similarity 1.0、命中率 0.5）→ 重贴换说法 semantic（相似度 0.914、verdict 与 confidence 原样、省下第 2 次调用）→ 删 sponsorship 句重贴 fresh（重新评分、confidence 0.80）。`cache_stats` 的 summary 现在是两行：精确行 + 语义行。

## 迭代 36（2026-12-12）：决定性技能词护栏（Skill-Words Guard）

- **昨天练习的答案，写成代码了**：12/11 练习①（Kafka → RabbitMQ）实测：两版 JD 余弦相似度 **0.955**，旧护栏（三道：同公司 / 非文本输入 / sponsorship 与长度 flags）全部通过——旧结论会被错发。练习②问护栏放哪：答案是放进 `decisive_flags` 里（命中前拦），而不是命中后验——因为 lookup 里 flags 比较本来就在那一行，加一个字段就生效，不用改查找逻辑；而且「命中前拦」和「命中后验」在这里没有区别：命中后验也是在返回结论之前、同一函数里做，代价相同。真正的区别在语义：flags 是「这条结论成立的前提条件」，技能词集合变了 = 前提变了，结论就不该借。
- **词袋分不清「要求词」和「填充词」**：TF 向量里每个词都是一个维度、权重只看出现次数——"Kafka" 和 "the" 在向量里没有本质区别，换掉一个词只动一个维度，相似度几乎不动。但对她来说，"Kafka" 是「这份工作要不要我会的技能」，"the" 什么都不是。**相似度量的是「词重叠多少」，结论依赖的是「哪些词变了」**——这是两个不同的问题，阈值再怎么调也调不平。今天参考的 Dragonfly 实测正好是同一结论：意思相反的提示对，相似度中位数 0.94，比真正复述的 0.80 还高——没有哪一个阈值能干净地分开「安全命中」和「错答案」。
- **护栏的做法**：`SKILL_TERMS` 词表（约 40 个词，取自她简历关键词 + prefs 技能 + 后端 JD 常词）+ `skill_terms(text)`（整词匹配，返回出现过的词的集合）+ `decisive_flags` 多一个 `"skills"` 字段（排好序的列表）。lookup 里 `meta["flags"] != flags` 这一行比较现在连技能集合一起比——集合差一个词就拒绝命中、重新评分。demo 第 6 段：Kafka → RabbitMQ，相似度 0.955，kind=fresh，评分器多跑一次；这次重评后答案碰巧和原版一样——护栏不知道答案会不会变，它只保证「不知道就不借答案」。
- **三个实现细节，都值得记**：① **整词匹配不用 `\b`**：`c#`、`node.js` 以非单词字符结尾，`\b` 永远匹配不上，改用前后瞻 `(?<![a-z0-9])…(?![a-z0-9])`；② **"Java" ≠ "JavaScript"**：前后瞻保证 "javascript" 里不会抠出一个 "java"——评分器（里程碑 3）的子串检查恰恰有这个 bug（"javascript" 里含 "java" 也算技能重叠），护栏不继承它；③ **"go" 故意不在词表里**：裸词 "go" 会匹配日常英语（"we are going to…"），没法安全匹配的词宁可不进词表——护栏只对它能证明的东西负责。另有一处同义词处理：`postgresql` 统一记成 `postgres`（里程碑 4 同义词表的一行版），拼写不同不算技能变了。
- **已知的代价，写在明处**：护栏会**多拒**——词表不知道的真同义词（"RESTful API" 对 "REST API"）会被拒绝、重新评分。这是故意的取舍：漏命中只花一次评分的钱（约 $0.011），错命中赔一个错答案；而且词表是可编辑的清单，发现一个真同义词就加一条，比放宽阈值安全。旧条目（迭代 34–35，flags 里没有 "skills"）永远语义匹配不上——精确命中照常，和迭代 34 的无 meta 旧条目同一条保守退化。
- **验证**：单元测试 **391 个全部通过**（原 380 + 新 11：词提取 7、护栏 4）；评分 eval 10/10、batch eval 10/10、材料 eval 不变（cheap 70% / mid 85% / strong 100%）、planner eval 7/7、decisions 3/3、checker 8/8；工具层 `score_jobs('store')` 未改——flags 比较在 lookup 内部，工具自动继承新护栏。

## 迭代 37（2026-12-13）：警告区间（Warn Band）

- **问题**：阈值 0.90 是一条硬线——0.91 直接发旧答案，0.89 悄悄重新评分。0.89 那个 case 里，旧答案很可能就是对的，但系统既不告诉你它曾经存在、也不留记录：下次调阈值时，你没有任何数据判断「0.87 到底安不安全」。阈值调参最缺的就是这一段的样本。
- **做法**：`SemanticCache` 多一个 `warn_threshold=0.85`（必须满足 `0 ≤ warn < threshold`，否则构造时报错）。lookup 的顺序变成四档：精确命中 → 语义命中（≥0.90）→ **警告区间（[0.85, 0.90)，kind="warn"）** → 未命中。warn 只在**全部护栏都已通过**的前提下触发——同公司、非文本快照一致、决定性 flags 一致；护栏没过的近 miss 还是 plain miss，绝不进警告区间（护栏管「能不能信」，警告区间管「够不够把握」，两件事别混）。warn 返回候选结论给调用方看，但 `cached_score_job_semantic` **不直接用它**：重新评分、返回新结论、kind 记成 "warn"，让工具行上写明「这里有个近似命中、我们没信它、请人复核」。
- **三处容易错的账**：① warn **不刷新 LRU 位置**（它不是一次使用）、② warn **不计入 calls_saved**（这次花了钱，省下的调用数是 0——`combined_stats()` 只数 exact + semantic）、③ 工具层 `score_jobs` 的 `cached` 字段原来是 `kind != "fresh"`，warn 行会被误算成已缓存，已改成 `kind in ("exact", "semantic")`。这三处都是「数字说谎」的坑：一个 warn 若被算成命中，省钱数字和命中率就都虚高了。
- **demo 第 8 段**：把原版 JD 大幅精简改写（同义技能词、sponsorship、长描述都在），余弦相似度 **0.895**——落在 [0.85, 0.90) 内，kind=warn；候选结论 match 0.95 可见、但不用，重新评分 verdict=match confidence=0.95，评分器多跑 1 次。这次候选和重评答案一致——但下一次可能不一致，警告区间就是为「不一致的那一次」留的纸面记录：相似度、候选结论、新结论都在行上，调阈值时可以数「warn 里候选错了几回」，而不是凭感觉。
- **验证**：单元测试 **397 个全部通过**（原 391 + 新 6：warn 触发与不服务、低于下限是 plain miss、warn 仍需护栏、warn 阈值校验、warn 计数与省钱排除）；迭代 34 的旧测试 `test_threshold_is_a_dial` 的期望有意改了：阈值 0.95 时 0.914 的重贴对子原来是 fresh miss，现在是 warn——行为变了，测试必须跟着变，这正是测试存在的意义。评分 eval 10/10、batch eval 10/10 其余 eval 不变。

## 迭代 38（2026-12-14）：warn 账本 + 阈值校准，校准抓到标题护栏缺口

- **warn 从计数变成账本**：每次 warn 往 `SemanticCache.warn_ledger` 追加一行——相似度、候选结论/信心、新结论/信心、`agree`（verdict 和 confidence 都一致才算一致）。`stats()` 多 `warn_candidate_agreed / disagreed` 两个计数。账本是会话状态、不是真相：丢了只丢调参数据，不丢结论。
- **校准集 + 影子模式扫描**：`data/eval_cache_pairs.json` 12 对重贴（同义词改写 / 精简 / 加福利句 / 只改标题 / 删 sponsorship / 换技能词），`job_agent/cache_calibration.py` 逐对量相似度、护栏过没过、候选结论对不对，再扫阈值 0.80–0.95，报每个阈值「会发几条、错几条、错发率（false-hit rate）」。校准全程影子模式：每对都重新评分拿真答案、只比对「缓存本来会发什么」，什么都不真发——和 warn 账本在生产里做的事一模一样。
- **校准抓到的真缺口（今天最重要）**：只改标题 `Backend Engineer → Platform Engineer`、正文一字未改，余弦相似度 **0.953**，但结论从 match 翻成 no_match——评分器的 fit 读标题（目标标题 +0.55），而标题是文本、不在非文本快照里，旧护栏全过。更关键的是：**错的那两对是全集相似度最高的两对**，所以把阈值从 0.85 抬到 0.95，错发率不是降、是升（修护栏前：0.85 时发 7 错 2，0.95 时发 2 错 2）。**阈值治不了缺护栏**——错答案排在对答案上面时，调旋钮只会更糟。
- **修法**：`decisive_flags` 多两个标题事实——`title_role`（照 hard_filter 的推断：frontend/mobile/data-science/其他）+ `target_title`（照 heuristic_scorer 的目标关键词）。Backend → Software Engineer II 两个都是目标标题、flags 一致，语义命中照常；Backend → Platform/Frontend 被护栏拦下重新评分。旧条目 flags 里没有这两个字段，永远语义匹配不上——和迭代 34/36 同一条保守退化。
- **结论：0.90 先不挪**。修护栏后各阈值错发都是 0；警告区间 [0.85, 0.90) 里有 2 个样本、候选都对——但 0 错 / 2 样本的 95% 置信上界仍有 **78%**（三分法则：0 错 n 样本，上界 ≈ 3/n）。「没观察到错」不等于「安全」；`recommend()` 写死规矩：攒满 30 条零分歧的 warn 样本（上界降到约 10%）才谈放宽。
- **验证**：单元测试 **405 个全部通过**（原 397 + 新 8：标题护栏 3、warn 账本 1、校准 4）；评分 eval 10/10、batch eval 10/10、planner eval 7/7 不变；demo 多第 9 段（只改标题陷阱）。

## 迭代 39（2026-12-15）：warn 账本落盘（Append-only JSONL）

- **问题**：迭代 38 的账本只在内存里——进程一重启，攒的调参样本全丢，「攒满 30 条零分歧样本才谈放宽 0.90」的时钟每次归零，永远攒不满。规矩写得再好，样本活不过重启就是空话。
- **先分清两种数据**：`data/cache.json` 是**派生数据**（derived）——删了每个结论都能重算，丢的只是已省下的钱，所以迭代 32 让它加载失败就空缓存、还 gitignore。warn 事件是**观测**（observation）——「那天这个改写版相似度 0.895、候选是对的」，今天重跑量的是今天的评分器和缓存，昨天的观测算不回来。所以账本是真理型数据（和 `applications.json`、`agent_memory.json` 一类）：进 git、永不悄悄清零、坏行要报数不许吞。
- **形状：append-only JSONL（WAL 形状）**：一行一个 JSON、只往文件尾追加、永不改写已有字节。写一条 warn 的代价是 O(一条)，不是整份 JSON 重写一遍的 O(全部)（写放大）；历史字节不在火线上，崩溃最多撕裂尾巴。每次追加 flush + fsync 后才返回——「记下了」= 在盘上，不是躺在 OS 缓冲里。`SemanticCache(warn_ledger_path=...)` 构造时先把旧样本读回来（样本活过重启），命中计数器照常清零（会话统计和观测的寿命不同，别混）；共享单例默认指向 `data/warn_ledger.jsonl`，不传路径 = 迭代 38 的纯会话账本（测试和 demo 用）。真实账本文件由第一次真 warn 创建，今天还没有——校准工具末尾会明说「no samples yet」。
- **撕裂写（torn write）**：崩溃在追加中途，最后一行是半个 JSON。加载器跳过撕裂行/无效行并**计数上报**（`torn_lines` / `invalid_lines`），撕裂点之前的样本一条不少。和 cache.json 的「坏了就空」正相反——派生数据可以 fail-soft，真理数据必须 fail-loud 且保住能保的。
- **重放幂等 + 样本独立性**：每条事件带 `event_id`（对观测内容哈希，不含时间戳）。同一观测重试/重放/重跑评分，id 相同，内存和加载器都去重。这不只是整洁：三分法则的置信上界假设样本**相互独立**——同一条 warn 复制 30 份是一条样本戴了 30 顶帽子，绝不能拿去放宽阈值。
- **样本带条件戳**：事件记下当时的 `scorer_version` + `threshold` + `warn_threshold`。`cache_calibration.recommend_from_ledger()` 只数当前评分器版本、当前警告区间内的样本——heuristic-v1 的样本不是未来 LLM 评分器的证据，混着数等于两个总体都不描述。校准工具现在一并打印真实账本进度，「离 30 条还差多少」一条命令看清。
- **验证**：单元测试 **421 个全部通过**（原 405 + 新 16：追加/加载往返、缺文件、撕裂行、无效行、去重、id 稳定性、重启后样本在而计数器清零、30 条门槛、旧版本样本不算证据）；评分 eval 10/10、batch eval 10/10、planner eval 7/7 不变；demo 多第 11 段（落盘 → 模拟重启 → 撕裂尾巴重读）。

## 迭代 40（2026-12-16）：正文地点护栏（Body-Location Guard）

- **问题**：地点**字段**早就在非文本快照里（Seattle → Austin 字段变了，语义缓存绝不命中）。但重贴可以字段不动、只在**正文**里搬家：末尾加一句 "This role is based in Austin." 今天的启发式评分器只读字段、看不见这句；未来的 LLM 评分器读全文、看得见。迭代 36/38 的规矩是「评分器读什么，护栏就得管什么」——今天把它扩到「评分器**可能**读什么」：为还没换上的评分器先把护栏立好。
- **做法**：`decisive_flags` 多两个字段——`body_locations`（正文里出现的城市，策展词表 `LOCATION_TERMS`，含加拿大城市：她 12/15 改加拿大优先，词表跟着走）+ `work_modes`（remote / hybrid / onsite，on-site、in-office 等拼写统一记成 onsite）。整词匹配，和技能词护栏同一招。故意不收：州缩写（wa/ca 裸词太歧义）、单独的 "office"（"home office support" 是福利不是工作模式）。
- **校准第 13 对当场说明问题**：body-austin 相似度 **0.957、全场最高**，护栏 FAIL；候选结论标着 correct——但那只是因为今天的评分器看不见正文，**对得靠运气、不靠安全**。阈值扫描不受影响（护栏先筛，扫描只数护栏通过的），建议仍是保持 0.90、warn 样本 2 条离 30 还远。
- **已知代价**：多拒。"remote debugging" 会被算成 remote、城市名当人名也会误伤——拒绝的代价是一次重新评分（约 $0.011），错发的代价是拿西雅图的结论投奥斯汀的岗。旧条目 flags 里没有新字段，永远语义匹配不上，精确命中照常（保守退化，和迭代 36/38 同一条）。
- **验证**：单元测试 **426 个全部通过**（原 421 + 新 5：正文加城市高相似度仍拒绝、remote→hybrid flags 变、同城同模式改写 flags 不变、onsite 拼写统一、校准第 13 对护栏拦下）；评分 eval 10/10 不变。

## 参考
- 文章：Atomic File Writes in Scripts: The Tempfile, fsync, Rename Pattern（bigiron.cc）——临时文件 + fsync + rename 三步、为什么临时文件必须和目标在同一目录（跨文件系统 rename 不原子）、close() 不等于落盘：https://www.bigiron.cc/guides/atomic-file-writes-in-scripts-tempfile-rename-fsync
- LangChain 官方文档：LLM Caching（把模型调用结果按 prompt 缓存，同一招换了个名字）：https://python.langchain.com/docs/how_to/chat_model_caching/
- Semantic Caching for LLM Applications: How I Cut Our API Bill by 60%（kkit.dev）：精确缓存 vs 语义缓存、相似度阈值怎么调（太高没命中、太低答错）、失效的三条触发条件（知识库变了 / 模型换了 / 时间敏感信息过期）：https://kkit.dev/blog/semantic-caching-llm-applications
- 文章：LLM Semantic Caching: Stop Paying Twice（SumGuy）——亲手搭一个 45 行语义缓存 + 实测两组分数：paraphrase 组 0.903–0.964、near-miss 组 0.685–0.899，两组只差零点零几；LiteLLM 示例阈值 0.8 会把 6 个 near-miss 全放进来——阈值必须在自己的流量上调：https://sumguy.com/llm-semantic-caching/
- 文章：Semantic Caching for LLM Apps: How It Works, How It Breaks（DragonflyDB，2026-12）——实测 120 对提示：意思相反的对子相似度中位数 0.94，比真正复述的 0.80 还高，0.85 阈值下 90% 的否定句和 70% 的改数字句都会被错命中；十行数字/日期检查能拦住全部改数字错误、租户过滤能隔开租户，但没有便宜护栏能拦住否定——和今天「相似度量的是词重叠、结论依赖的是哪些词变了」是同一结论：https://www.dragonflydb.io/guides/semantic-caching-for-llm-apps
- 文章：Semantic LLM Caching: Cut Cost Without Wrong Answers（explainx.ai）——两级架构（精确哈希 → 语义近命中 → 未命中）+ 安全合规一节：**相似度落在 warn band 与 accept threshold 之间的进人工复核队列**、每小时插 canary 提示测漂移、审计日志记 prompt 哈希/近邻 ID/相似度/人工覆盖标志；另有一条可直接用的口径：没有放之四海皆准的阈值，从 0.92 附近保守起步，只在人工复核认可错误率后才往下调——和今天 [0.85, 0.90) 警告区间是同一设计：https://explainx.ai/blog/semantic-caching-llm-apps-cost-latency-guide-2026
- 文章：Is semantic caching safe for LLM apps? Hit rates, risks, tests（infro.io）——按相似度分段量 false-hit rate、报置信上界不报点估计、先影子模式跑（算 would-be hit、仍调模型、比对两个答案）再真发；「0 错 / 60 对」在 95% 置信下仍可能有约 5% 的真实错发率——和今天 warn 账本 + 校准扫描 + 三分法则同一套：https://infro.io/blog/is-semantic-caching-safe-for-llm-apps-hit-rates-risks-tests
- 文章：Write-Ahead Log Explained: Build One in 30 Lines（blog.jatin510.dev）——从「整份快照覆盖写、崩溃丢全部」到「原地改、毁掉已提交记录」再到「只追加变更日志」三步推导：追加是 O(变更) 不是 O(N)、已提交字节永不在火线上、崩溃只伤在飞的那条；和今天 warn 账本的 JSONL 形状同一套：https://blog.jatin510.dev/write-ahead-log-explained-build-crash-safe-durability-in-30-lines
- 文章：LLM Semantic Caching: Keys, Calibration, and Invalidation（QubitTool）——安全命中是两道门：硬范围字段先精确相等，再对文本做校准过的语义比较；「嵌入只是缓存身份的一个字段，每个能改变答案的非语义输入都要进分区/过滤」——和今天正文地点进 decisive_flags 是同一设计：https://qubittool.com/blog/llm-semantic-caching-production-guide

## 迭代 41（2026-12-17）：否定护栏（Negation Guard）

- **问题**：正文从 "Sponsorship available for work authorization." 改成 "No visa sponsorship is available for this role."，余弦相似度 **0.934**（过了 0.90 阈值），而旧 flag `sponsorship_mentioned` 两边都是 True——关键词检查看不见那个 No。语义缓存本来会把旧结论直接发出去。否定是最小的改动、最大的意思翻转：相似度量的是「话题相同」，决定答案的是那个否定词。
- **做法**：`decisive_flags` 多一个 `sponsorship_stance`：offered / refused / mixed / mentioned / unstated，策展短语模式（no visa sponsorship、sponsorship is not available、unable to sponsor、will sponsor 等）。mixed（同一 JD 里两种说法都有）只和 mixed 匹配；mentioned（提了关键词但没表态，如 "work authorization required"）只和 mentioned 匹配。校准集加第 14 对 sponsorship-negated，护栏 FAIL。
- **老实话**：今天的启发式评分器同样看不见否定（它也只查关键词），所以校准表里候选标 correct——和迭代 40 一样，对得靠运气；护栏是为未来读全文的 LLM 评分器和她本人的投递决定立的。策展模式仍有盲区（"sponsorship will not be provided" 这类说法没收），多拒/漏拒都写在明处，靠维护词表补。
- **验证**：单元测试 **431 个全部通过**（原 426 + 新 5）；demo 第 12 段。

## 迭代 42（2026-12-18）：正文年限护栏（Body-Years Guard）

- **问题**：`years_required` **字段**早就在非文本快照里，但重贴可以字段不动、只改**正文**："Requires 3+ years of experience" → "8+ years"，正好跨过她 4 年以下那条线。更狠的是实测相似度 **1.000**——`tokenize` 丢弃单字符 token，单个数字对 TF 向量完全隐形，两版文本在相似度眼里一模一样。数字和否定（迭代 41）是语义相似度的两大经典盲区：相似度量话题，决定答案的是最小的那个 token。
- **做法**：`decisive_flags` 多一个 `body_years`——`body_years_required()` 用三条策展模式抽正文里的年限要求（"3+ years of experience" / "at least 5 years" / "experience: 3 years"），排序去重后整表比较，增、删、改任一数字都拒绝。只认经验语境的数字："founded 10 years ago"、"401(k)" 不触发。校准集加第 15 对 body-years-8（正文加 8+ years、字段仍 3），相似度 **0.978、全场最高**，护栏 FAIL；候选标 correct 仍是运气（启发式评分器读字段不读正文），护栏为读全文的评分器和她本人的投递决定而立。
- **老实话**：拼写数字（"five years of experience"）是已知盲区，策展模式没收；范围写法（"3-5 years"）只抽到 5。维护方式和其它词表一样：发现一种说法补一条模式，写在明处。
- **验证**：单元测试 **436 个全部通过**（原 431 + 新 5）；demo 第 13 段（3→8 相似度 1.000 仍拒绝）。
- 参考：Semantic cache correctness（Aether Gateway）——embedding 分不清 "2+2" 和 "2+3"，解法不是调阈值而是加一道与阈值无关的硬护栏：数字/日期/否定/实体抽成指纹、必须精确相等才许命中，和今天 `body_years` 进 `decisive_flags` 同一设计：https://ashish-codejourney.github.io/aether-gateway/docs/design/cache-correctness/

## 迭代 43（2026-12-19）：warn 账本 eval/trace 字段 + critic 分歧率分账

- **问题**：账本只记 `agree` 一个布尔。分歧有两种，代价完全不同：`verdict_flip`（match → no_match，借了旧答案就会做错决定）和 `confidence_only`（match 0.95 → match 0.80，决定不变、把握变小）。只报一个总分歧率，调阈值时分不清危险在哪。
- **做法**：新 warn 事件多三个字段——`disagreement_kind`（agree / confidence_only / verdict_flip）、`confidence_delta`、`trace_id`（join 到 run trace，查这条样本是哪次运行产的）。字段是**加法式 schema 演进**：旧行没有这三个字段照样合法，汇总时现推导 kind；新行若盖了章就必须自洽，章和 verdict 对不上按损坏行拒绝。`trace_id` 故意不进 `event_id`：同一观测在两次运行里出现，仍是一条独立样本。
- **critic 小实验**（`cache_calibration.disagreement_breakdown`，新评分当 critic 审候选）：校准集 15 对总分歧率 20.0%（2 对结论翻转 + 1 对只有信心变），但分账后——3 对全在护栏 FAIL 的 7 对里（42.9%），护栏通过的 8 对分歧率 0.0%，warn band 2 对全同意。只看总数会把「护栏在工作」误读成「缓存很危险」；切片（by kind、by guard）才是 eval 的基本功。样本仍太少，阈值 0.90 不动、30 条规矩不变。
- **验证**：单元测试 **443 个全部通过**（原 436 + 新 7）；demo 第 14 段。
- 参考：LLM-as-Judge for Agents（menuagentic）——judge/critic 是要校准的测量仪器，分歧率本身就是可靠性指标；和今天「先分账再谈率」同一思路：https://menuagentic.com/operations/evaluation-and-observability/llm-as-judge-for-agents
