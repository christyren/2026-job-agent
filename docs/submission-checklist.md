# 待提交清单（Submission Checklist）— 迭代 28（2026-12-04）

护栏（迭代 27）只回答「能不能提交」。这张清单回答「提交前人要亲手勾什么」。

## 两类事项，绝不混

| 状态 | 谁核验 | 例子 |
|---|---|---|
| ✓ 已核验 | 护栏代码，从磁盘 durable 状态读 | 人已批准、状态是 materials_ready、verdict 是 match、checker 通过、公司没被暂停 |
| □ 待你勾 | 只能人、在自己浏览器里、提交那一刻 | 岗位仍在招、薪资/地点再核对、简历是 Corrected 版、提交后把状态改成 applied |

清单故意只有 4 项人核项。审批只有在「少到 reviewer 还会认真读」时才有效——
到处都设审批，最后全变成橡皮图章（DZone 那篇 human-in-the-loop 文章的核心结论）。

## 护栏没放行时，清单不空白

被拒的申请拿到的不是空页，而是一张「先修好这些」单子：每个没过的检查对应
一条具体动作（批一次 / 先跑评分 / 先跑 checker 修材料 / 先清 needs_review /
公司被暂停就恢复或换一家）。其中 `applied` 状态的修法是反直觉但最重要的一条：
**已经投过了，不要重复提交——把它从待提交清单里拿掉，护栏拒它是对的。**
重复提交要么是重复动作，要么说明有人在绕过 tracking 库。

## 只读

生成清单不写批准账本、不改 tracking 状态、不提交任何东西。
`allowed=True` 仍然只表示「人可以在自己浏览器里提交」，提交本身永远是人的点击。

## 跑法

```bash
python3 -m job_agent.submission_checklist   # 演示：四张修单 + 一张完整清单
python3 main.py "给我 ExampleCloud 的待提交清单"   # 走 agent loop（没批过 -> 三条修单）
```

## 参考

- 文章：Human-in-the-Loop Approval Gates for Enterprise AI Agents（DZone）——
  按风险分级设审批门、审批屏要展示「要改什么、凭什么证据、影响多大」、
  审批只花在不可逆的动作上：https://dzone.com/articles/human-in-the-loop-approval-enterprise-ai-agents
