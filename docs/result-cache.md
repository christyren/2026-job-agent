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

## 参考
- 文章：Atomic File Writes in Scripts: The Tempfile, fsync, Rename Pattern（bigiron.cc）——临时文件 + fsync + rename 三步、为什么临时文件必须和目标在同一目录（跨文件系统 rename 不原子）、close() 不等于落盘：https://www.bigiron.cc/guides/atomic-file-writes-in-scripts-tempfile-rename-fsync
- LangChain 官方文档：LLM Caching（把模型调用结果按 prompt 缓存，同一招换了个名字）：https://python.langchain.com/docs/how_to/chat_model_caching/
- Semantic Caching for LLM Applications: How I Cut Our API Bill by 60%（kkit.dev）：精确缓存 vs 语义缓存、相似度阈值怎么调（太高没命中、太低答错）、失效的三条触发条件（知识库变了 / 模型换了 / 时间敏感信息过期）：https://kkit.dev/blog/semantic-caching-llm-applications
