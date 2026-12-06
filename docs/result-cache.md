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
- **只在内存里，不落盘**：重启就清空。它是省钱的性能层，不是 durable 状态（里程碑 5 的规矩：只有文件里的才是真相）。
- **没有主动失效**：目前唯一的失效机制就是 TTL。JD 在一周内改了，旧结论会活到过期为止——这个代价写在这里，不藏起来。
- **命中率是唯一验收指标**：命中率 0% 的缓存纯属负担；演示里 20% 只是因为演示只有 5 次调用、样本太小。

## 参考
- LangChain 官方文档：LLM Caching（把模型调用结果按 prompt 缓存，同一招换了个名字）：https://python.langchain.com/docs/how_to/chat_model_caching/
