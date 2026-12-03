# 提交护栏（Submission Guardrail）— 2026-12-03，迭代 27

## 一句话

「绝不自动提交申请」这句话，从里程碑 1 起只写在 system prompt 里——
那是**对模型的请求**，模型可以自己说服自己绕过它。
从今天起，它也是一段**确定性代码**：`job_agent/guardrails.py` 的
`check_submission()`，提交动作发生前必须先过它，不过就拦下。
模型提议，代码拍板。

这正是今天 re:Invent 新闻里 AWS Greenlight 的做法：
规则写在模型外面、由模型之外的执行引擎强制检查，
而不是写进 prompt 指望模型自觉遵守。

## 护栏查哪 5 件事（全过才放行，缺一不可）

| # | 检查 | 过 | 不过 |
|---|------|----|------|
| 1 | `human_approval` | 人在 `data/approvals.json` 里为这条申请记过批准 | 没批过就不行 |
| 2 | `status_ready` | 跟踪库里状态正好是 `materials_ready`（材料已备好、还没投） | `scored`、`applied`、`interview` 等都不行 |
| 3 | `verdict_match` | 评分流水线给这岗的 verdict 是 `match` | `no_match` / `needs_review` / 未知都不行 |
| 4 | `materials_checked` | checker 审过这份草稿且通过 | 没审过、审没通过都不行 |
| 5 | `not_paused` | 公司不在长期记忆的暂停名单里 | 被暂停的公司不行；公司未知也查不了，一样不行 |

**默认拒绝（deny-by-default）**：「不知道」和「不好」一样拦。
verdict 没传、checker 结果没传、公司未知——全算不通过。
护栏从不猜。

## 批准账本：只追加，不改写

- `data/approvals.json`：每条批准 / 撤销都是一条记录，带 `app_id`、
  `kind`（approve / revoke）、`approver`、`at`、`note`。
- `approve()` / `revoke()` 只往后加记录，旧记录永远留着。
- `is_approved()` 看**最新一条**记录定：批过又撤销 = 没批过。
- 和里程碑 5 的申请 history、里程碑 6 的长期记忆是同一条规矩：
  决定要留痕，改主意要追加新决定、不删旧决定。

## 护栏不做什么

- **它自己绝不提交任何东西。** `allowed=True` 的意思是
  「人现在可以在自己的浏览器里提交这份申请」，真正的点击永远是人的。
- 它不评分、不生成材料——verdict 和 checker 结果是调用方从流水线
  传进来的，护栏只负责「齐不齐」，不负责「对不对」。
- 它不读 LLM 的输出做判断：五个检查全是确定性代码 + 磁盘上的 durable
  状态（批准账本、跟踪库、长期记忆），每次调用都从磁盘重读。

## 工具接线

- 新工具 `submission_gate`（`job_agent/tools.py`）：
  `action='check'` 跑护栏；`action='approve'` 记批准再报护栏结果；
  `action='revoke'` 记撤销再报护栏结果。mock 里说「护栏 / 能提交吗 /
  批准提交」会走到它。
- 演示：`python3 -m job_agent.guardrails`——先对种子库全拒一遍，
  再批 ExampleCloud（唯一 `materials_ready` 的）放行一次，
  再把 checker 改成没通过、再撤销批准，各拒一次。

## 实测（2026-12-03）

- 单元测试：261 个全过（原 241 + 新 20），其中护栏 20 个；
  写测试时当场抓到一个真 bug：注入的暂停集合没统一小写，
  `EXAMPLECLOUD` 绕过了大小写不敏感的比较——修在护栏里
  （注入集合也先 lower），不是修测试。
- 评分 eval 仍 10/10、checker 8/8 + 8/8、材料 eval 不变——
  护栏只拦提交，不动评分与材料。
- 演示四段全如预期：无批准全拒；批 ExampleCloud + verdict=match +
  checker 通过 → 唯一放行；checker 改失败 → 拒；撤销批准 → 再拒。
- Snowflake 在演示里五项里挂了两项：状态是 `interview`（不是
  `materials_ready`），且公司在暂停名单里——护栏记得她暂停
  Snowflake 的决定，不用她再提醒一次。

## 参考

- AWS Greenlight 报道（GeekWire，re:Invent 2026）：
  规则在模型之外强制执行、数学推理验证 agent 不会越界：
  https://www.geekwire.com/2026/with-greenlight-aws-is-using-math-to-keep-ai-agents-from-going-rogue/
