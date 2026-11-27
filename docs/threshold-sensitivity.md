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

## 方法论备忘

- **一次只动一个参数（One-at-a-time, OFAT）**：动两个就分不清是谁的效果。今天只动阈值，窗口、切口规则、测试集全不动。
- **诊断指标 vs 决策指标**：引文长度是诊断（看看而已），recall、checker 通过率、每要点成本才是决策（决定留不留）。
- **OFAT 的局限**：它测不出交互——Kafka 的例子就是交互（阈值 × 切口规则）。想测交互要换实验设计（比如同时扫阈值 × 窗口），小项目里先知道有这个坑就够了。
- **测试即实验记录**：钉住引文的断言不是累赘，是阈值实验的自动报警器；红了先读它在钉什么，再决定是改代码还是改断言。
