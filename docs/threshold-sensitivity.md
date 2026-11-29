# 阈值敏感度分析记录：DENSE_NEIGHBORHOOD_SEPARATORS

这个阈值决定「锚点周围有几个分隔符才算埋进列表里」，从而决定引文窗口收不收紧一档。
三次实验都只动这一个常数（一次只动一个参数），每次先写预测、再实测、最后凭证据决定留不留。

## 各条引文的邻域分隔符数（实测，窗口 30）

| 引文锚点 | 分隔符数 | 句子性质 |
|---|---|---|
| integration / Substrate | 0 | 散文头，列表全在后面 |
| REST API | 4 | 列表，但 "distributed systems" 是真上下文 |
| Spark | 4 | 列表，但 "data pipelines" 是真上下文 |
| Kafka | 5 | 纯列表 |
| CI/CD | 5 | 纯列表 |
| Docker | 6 | 纯列表 |
| Java | 短句 | 整句保留，不参与 |

## 实验 1：4 → 5（2026-11-25，迭代 19，决定：留 5）

- 预测：REST API、Spark 变回宽窗口（45 / 49 字）；Kafka、CI/CD、Docker 不动；recall 与 checker 不变。
- 实测全中。强档每条合格要点 $0.000582 → $0.000606（+4%）。
- 结论：4 档切掉的是真上下文，5 档只在锚点真被 5 项以上包围时才收。

## 实验 2：5 → 6（2026-11-26，迭代 20，决定：改回 5）

- 预测：Kafka（5）掉出 dense、窗口 20→30，但引文**不动**——锚点紧挨着的那个 `, ` 把右切口钉死了，窗口 20 和 30 切到同一个地方；CI/CD（5）掉出 dense，引文**变长**，从 "DevOps: Linux, CI/CD, Docker"（29 字）变成 "DevOps: Linux, CI/CD, Docker, CloudFormation"（45 字）；Docker（6）仍收紧，不动；REST API、Spark、integration、Java 不动；recall 与 checker eval 不变；成本小涨。
- 实测全中：Kafka 纹丝不动；CI/CD 恰好多出 CloudFormation；Docker 不动；其余不动。
- 测试：241 个里正好 1 个变红——钉 CI/CD 引文的断言（`test_dense_medium_quotes_tighten_but_stay_verbatim`），其余 240 个全过。这是测试在干活：阈值一动，钉住旧行为的断言立刻报警。
- 材料 eval：三档 recall 仍 70%/85%/100%、gap_accuracy 100%、grounded 100%；checker 对抗仍 8/8 检测 + 8/8 修复、基线 5/5。
- 成本：强档每条合格要点 $0.000606 → $0.000638（+5%）、级联 $0.000570 → $0.000601、checked pipeline 总成本 $0.011428 → $0.012001——为零 recall 收益多花 5%。
- 结论：6 档多出来的 16 个字是纯列表里的又一项（CloudFormation），不是 CI/CD 的上下文；Kafka 的不动则证明阈值不是唯一决定因素——它和切口规则有交互（interaction），只看阈值预测不准。留 5。

## 实验 3：5 → 7（2026-11-27，迭代 21，决定：改回 5，扫参收尾）

- 预测：Docker（6）掉出 dense、窗口 20→30，引文从 "Linux, CI/CD, Docker, CloudFormation"（38）变成 "DevOps: Linux, CI/CD, Docker, CloudFormation, CDK"（49）——多出的是 "DevOps: " 列表标签 + 又一项 CDK；Kafka（5）仍不动（切口钉死，同 6 档）；CI/CD（5）停在 6 档的值（45），不再动；REST API、Spark、integration、Java 不动；recall 与 checker eval 不变；成本再小涨。
- 实测全中：Docker 恰好 38 → 49 字；Kafka 纹丝不动；CI/CD 停在 45 字；其余不动。
- 测试：241 个里正好 1 个变红——同一个钉引文的断言（`test_dense_medium_quotes_tighten_but_stay_verbatim`，先在 CI/CD 处失败），其余 240 个全过。
- 材料 eval：三档 recall 仍 70%/85%/100%、gap_accuracy 100%、grounded 100%；checker 对抗仍 8/8 检测 + 8/8 修复、基线 5/5。
- 成本：强档每条合格要点 $0.000606 → $0.000649（+7%）、级联 $0.000570 → $0.000613、checked pipeline 总成本 $0.011428 → $0.012213——为零 recall 收益多花 7%。
- 结论：7 档多出的 11 个字和 6 档一样，是纯列表项、不是上下文。**四档扫完（4→5→6→7），这条旋钮的收益已经榨干了**：5 是最后一个"买可读性"的档位，6 和 7 只买列表项。留 5，并且**停扫这个阈值**——下一个改进必须换因子（比如阈值 × 窗口一起扫的析因设计，或按 chunk 类型定窗口），而不是再推一格。

## 实验 4：2×2 析因 — 阈值 × 窗口（2026-11-28，迭代 22，决定：留 5 / 20，析因收尾）

- 做法：不再一次只动一个参数。`experiments/factorial_2x2.py` 把阈值（5 vs 6）×
  `LONG_WINDOW_CHARS`（20 vs 30）四组全跑，每组记 7 条引文 + 三档 recall +
  checker + 强档每要点成本 + 红几个测试。跑之前先把预测写进脚本头，
  跑完对照；常数全程只在内存里改，跑完恢复 5 / 20， shipped 代码零改动。
- 四格引文全表（实测，`len()` 为准）：

  | 锚点 | T5×W20 | T6×W20 | T5×W30 | T6×W30 |
  |---|---|---|---|---|
  | Kafka | MySQL, NoSQL, S3, Kafka (23) | 相同 | 相同 | 相同 |
  | CI/CD | DevOps: Linux, CI/CD, Docker (28) | DevOps: Linux, CI/CD, Docker, CloudFormation (44) | 同 T6×W20 (44) | 同左 (44) |
  | Docker | Linux, CI/CD, Docker, CloudFormation (36) | 相同 | DevOps: Linux, CI/CD, Docker, CloudFormation, CDK (49) | 同左 (49) |
  | REST API | distributed systems, REST APIs, microservices (45) | 相同 | 相同 | 相同 |
  | Spark | data pipelines using Spark, PySpark, Hadoop, APIs (49) | 相同 | 相同 | 相同 |
  | Substrate | between Substrate and Item Query (32) | 相同 | integration between Substrate and Item Query data (49) | 同左 (49) |
  | Java | 整句 (54) | 相同 | 相同 | 相同 |

- 预测 7 条里 6 条逐字全中，1 条差一个词：Substrate 在 W30 下预测是
  "…data services"（58 字），实测是 "…data"（49 字）。原因是一个之前
  没注意到的细节：`str.rfind(sep, start, end)` 的 `end` 是**开区间**，
  分隔符必须**整个**落在 `[start, end)` 里才算。Substrate 句里 `", "` 在
  92（占 92–93），而窗口末端 `end = 63+30 = 93`，它伸出了一格，rfind
  直接跳过；于是右切口退到 fallback 的最后一个空格（83），引文停在
  "data"，没吃到 "services"。预测错的不是方向，是对标准库边界语义的
  假设——这正是"先预测再实测"的价值：错的那一格，恰好是新知识。
- **主结论（交互现形）**：(5,30) 与 (6,30) 四格**逐字相同**——阈值在 W30
  列里完全失效。因为 medium 句的 dense 窗口就是 `LONG_WINDOW` 本身：
  `LONG_WINDOW = 30 = base` 时，"收紧一档"收了个寂寞；唯一的一条长句
  Substrate 在两个阈值下都是非 dense。所以"阈值 5 好还是 6 好"这个
  问题本身就是错的——答案取决于窗口。OFAT 三次实验（4→5→6→7）永远
  看不到这一点，因为它只在 W20 这一列里动阈值。
- Kafka 四格不变是第二处交互：它的右切口是紧挨着锚点的 `", "`（55），
  左切口在窗口 20 和 30 下都落在同一个 `", "`（30）上——窗口 30 时
  `start = 20`，`": "`（18）仍在搜索范围外。所以 Kafka 同时对阈值和
  窗口免疫：两个旋钮都动，它纹丝不动。
- 测试红数与预测完全一致：(5,20) 0 红；(6,20) 1 红（dense-medium）；
  (5,30) 4 红（dense-medium + prose-head + window_bands +
  dense_flag）；(6,30) 同样 4 红。没有一处多余的红——说明除了引文，
  没有别的测试行为依赖这两个常数。
- 决策指标四格全程不动：材料 eval 三档 recall 70%/85%/100%、
  gap_accuracy 100%、grounded 100%；checker 对抗仍 8/8 检测 + 8/8 修复。
  成本：强档每要点 $0.000606 → (6,20) $0.000638 → (W30 两格)
  $0.000649；checked pipeline 总成本 $0.011428 → $0.012001 →
  $0.012213。注意 W30 的成本数字与 7 档探针**完全相同**——因为 eval
  案例的引文集合在 W30 下与 7 档时逐字相同（Substrate 不在 eval 案例里）。
  结论不变：留 5 / 20；窗口 30 只买列表项与散文词，不买 recall。
- 字数勘误：此前三篇笔记里 CI/CD 引文写成 29→45 字、Docker 写成 38 字，
  按 `len()` 实测应为 28→44 字、36 字；引文本身逐字没变，只是之前手
  数时多了 1–2。以后字数以脚本输出的 `len()` 为准，不手数。
- 方法论备忘（续）：**析因设计是 OFAT 的补丁，不是替代**——先 OFAT
  找到每根旋钮的顶点（5 是阈值顶点），再用析因验"顶点会不会随另一根
  旋钮漂移"。今天的答案是：阈值的顶点在 W30 下根本不存在（整列失效），
  所以 5 / 20 这组取值要连窗口一起记，不能只记阈值。**边界语义要读文档，
  不能靠直觉**：`rfind` 的 `end` 开区间这一个格子，值一个词的预测误差。

## 实验 5：窗口 25 单点探针（2026-11-29，迭代 23，决定：留 5 / 20）

- **问题**：迭代 22 留的练习——只把 `LONG_WINDOW_CHARS` 改成 25（阈值不动，
  还是 5），7 条引文会变吗？W25 夹在已测的 W20 与 W30 之间，分隔符位置
  在这个区间里放了一个 sharp boundary：CI/CD 右边的 `", "` 在 44 号位，
  要 `end >= 46` 才进得来，即窗口 >= 26。
- **预测（跑之前手写，全中 7/7）**：Kafka 不变（23，双切口钉死）；CI/CD
  不变（28）——**差一格**：`end = 20+25 = 45`，44 号位的 `", "` 占
  44–45，`rfind` 的开区间把它跳过，切口退回 28 号位（又是 11/28 的
  rfind 课，同一机制第二次现形）；Docker 36→49（与 W30 同串，左起点
  掉到 0 导致 `": "` 切口不跑，`"DevOps: "` 前缀活下来）；REST API /
  Spark 不变（非 dense，窗口仍是 30）；Substrate 32→49（与 W30 同串，
  左 fallback 空格在 33、右 `end = 88` 仍够不着 92 号位的 `", "`）；
  Java 不变（短句整句）。**结论：7 条里 2 条变、5 条不变；W25 拿到了
  W30 的两个有效增益（Docker / Substrate），但没拿到 CI/CD 的那个。**
- **窗口不是单调旋钮**："窗口越大、引文越长"只在每条引文自己的翻转点
  之前成立——Docker 在 21 翻（左起点掉到 0）、Substrate 在 21 翻（左
  fallback 空格前移）、CI/CD 在 26 翻（右 `", "` 进范围）。三个翻转点
  各不相同，所以 W25 这个中间值切出来的不是"W20 与 W30 的平均"，而是
  各条引文按自己的分隔符位置分别投票的结果。调参时"中间值"没有特权。
- **红测试与预测完全一致**：4 个方法——window_bands、dense_flag、
  prose-head、dense-medium（dense-medium 里只有 Docker 变红，CI/CD 那
  一行在 W25 下仍是绿的；同一个方法、不同行，红数相同、原因不同——读
  红测试要读到行，不能只数个数）。
- **决策指标全程不动**：材料 eval 三档 recall 70%/85%/100%、
  gap_accuracy 100%、grounded 100%；checker 对抗仍 8/8 检测 + 8/8 修复。
  成本：强档每要点 $0.000606 → **W25 $0.000625** → W30 $0.000649；
  checked pipeline 总成本 $0.011428 → **$0.011765** → $0.012213——W25
  的成本正好落在 W20 与 W30 中间，和引文变化量对得上（只长了两条，
  不是三条）。结论不变：留 5 / 20；W25 多花的钱买到的仍是列表项与散文
  词，不买 recall。
- **方法论备忘（续）**：**先预测再实测的价值在"错"和"险"两处**——11/28
  错了一个词、学到 rfind 开区间；今天 7/7 全中，但 CI/CD 那一行是"险
  中"（差一格就翻），险中和错中一样值得记：它标出了下一个翻转点的
  精确位置（窗口 26）。**长句的 density 测量窗口也会跟着 LONG_WINDOW
  动**（Substrate 的 base 从 20 变 25），这次计数仍是 0、没影响；但以后
  动 LONG_WINDOW 时要记得它同时动了两处——窗口本身，和长句的密度标尺。

## 方法论备忘

- **一次只动一个参数（One-at-a-time, OFAT）**：动两个就分不清是谁的效果。今天只动阈值，窗口、切口规则、测试集全不动。
- **诊断指标 vs 决策指标**：引文长度是诊断（看看而已），recall、checker 通过率、每要点成本才是决策（决定留不留）。
- **OFAT 的局限**：它测不出交互——Kafka 的例子就是交互（阈值 × 切口规则）。想测交互要换实验设计（比如同时扫阈值 × 窗口），小项目里先知道有这个坑就够了。
- **测试即实验记录**：钉住引文的断言不是累赘，是阈值实验的自动报警器；红了先读它在钉什么，再决定是改代码还是改断言。
