# Data_Bot 交付流程 v1：Issue → Agent → PR → 人工合并

| 项目 | 内容 |
| :--- | :--- |
| **状态** | `Accepted v1`（2026-12-01 起生效） |
| **适用范围** | 所有进入 `dev` / `master` 的代码、契约、配置与文档变更 |
| **关联** | [`ADR-0005`](../adr/ADR-0005-agentic-software-factory-review.md)、[`Agentic SDLC 调研`](../research/04-agentic-sdlc-and-software-factory.md)、[`CLAUDE.md`](../../CLAUDE.md) |
| **实现文件** | `.github/workflows/ci.yml`、`.github/ISSUE_TEMPLATE/`、`.github/PULL_REQUEST_TEMPLATE.md`、`scripts/gate.sh`、`scripts/setup-github.sh`、`.claude/commands/pick-issue.md` |

---

## 0. 先回答：你提出的流程对不对

你提出的骨架是：

> 提 Issue → Agent 拉取 → 按优先级排序解决 → 拉特性分支 → 修复 → 提交 PR → 人工 Review 并合并

**方向对，作为最小闭环也成立。** 它保住了四个关键属性：Issue 是唯一入口；分支隔离；PR 是审查单元；合并权在人。

**但只有这五步会退化成两条老问题：**

1. Agent 领取了信息不足的 Issue，猜错验收标准，返工。
2. Agent 产出速度超过 Review 速度，PR 排队，质量下降。

Warp 的流水线与 Claude 官方的最佳实践都补了同样的缺口。v1 在你的骨架上增加四个环节：

| 新增环节 | 解决什么 | 放在哪里 |
| :--- | :--- | :--- |
| **Triage（准入判断）** | Issue 信息不足时先提问，不写代码 | `/pick-issue` 第一步 |
| **Verification（验证证据）** | "测试通过"不算证据，命令、输出、trace、截图才算 | PR 模板与 `gate.sh` |
| **Merge-risk（合并风险）** | 让 Review 先看高风险区域，而不是逐行硬读 | PR 模板与 Agent 自评 |
| **Priority + WIP（优先级与在制品）** | 防止 Agent 挑软柿子、防止 PR 堆积 | 标签规则与 `/pick-issue` 排序 |

最终 v1 的定义是：**人只做三件事，定义 Issue 与验收标准、回答 spec 歧义、审查并合并 PR。其余环节由脚本与 Agent 按固定流程执行。**

---

## 1. 范围与非目标

### 1.1 v1 做

- 本地 `/pick-issue`：按优先级领取一个 Issue，建分支，实现，跑门禁，开 PR。
- GitHub required check `gate`：ruff + L1（离线），PR 红灯即阻断。L3/L4 需要 CambriX 栈，在本地或后续 nightly 跑。
- Issue 表单、PR 模板、优先级/风险/状态标签。
- `dev` 与 `master` 的分支保护：PR + `gate` 绿才能合并，管理员可应急绕过。
- 本地与 CI 共用同一脚本 `gate.sh`；CI 跑离线子集，栈依赖测试在本地或 nightly 跑。
- 一个用于度量流程的最小指标集。

### 1.2 v1 不做

| 不做 | 原因 | 重新评估的触发条件 |
| :--- | :--- | :--- |
| 云端 Issue 标签自动触发 Agent | 公开仓库的 Issue 正文是不可信输入，带密钥的自动化有注入风险 | 仓库转私有，或 runner 隔离且无长期密钥 |
| 自动合并 | 合并是不可逆动作，必须保留人工签字 | 至少 50 个 PR 连续无回滚，且风险标签校准稳定 |
| 多 Agent 并发 | 单 Agent 流水线尚未稳定，并发只会放大返工 | 连续 4 周 Review 队列低于 1 天 |
| L2 / L3 / L4 栈依赖测试进 PR 门禁 | 需要完整容器栈，PR 反馈会从秒级变成分钟级 | 为栈测试建立独立 nightly job 后（ADR-0005 M7） |
| mypy 阻断 | 当前 strict 模式有 188 条历史错误 | 错误清零并保持 2 周 |
| 工厂控制台 / 看板 | 没有稳定数据前做看板只是装饰 | 连续 20 个 PR 的指标可自动采集 |

---

## 2. 角色与权限

| 角色 | 谁 | 能做什么 | 不能做什么 |
| :--- | :--- | :--- | :--- |
| **人类负责人** | 仓库 Owner | 定义 Issue；回答 spec 歧义；审查；合并；打优先级标签 | 无（紧急时可管理员绕过保护） |
| **领取 Agent** | 本地 Claude Code，`/pick-issue` 启动 | 读 Issue；建分支；写代码与测试；跑门禁；开 PR；打风险标签 | 直接推 `dev`/`master`；合并 PR；改分支保护；处理 `agent:blocked` 的 Issue |
| **独立 Reviewer** | 只读 subagent 或新会话 | 对照 Issue 验收标准审查 diff；报告正确性缺口 | 修改代码；看到实现过程的推理 |
| **CI** | GitHub Actions | 运行 `gate`；阻断红灯 PR | 判断业务口径 |

权限原则：Agent 的写权限止于自己的特性分支；`gh pr merge`、`git push origin dev`、`git push --force` 都是禁止动作。

---

## 3. 流程图

```mermaid
flowchart LR
    I["Issue 提交"] --> T{"Triage<br/>信息完整?"}
    T -- 否 --> N["评论提问 + needs-info<br/>停止"]
    N --> I
    T -- 是 --> R["人类打 priority + agent:ready"]
    R --> P["/pick-issue 选一个"]
    P --> B["建分支<br/>feat|fix/issue-slug"]
    B --> D["TDD 实现<br/>失败测试 → 最小实现"]
    D --> G{"scripts/gate.sh"}
    G -- 红 --> D
    G -- 绿 --> V["只读 reviewer 自查"]
    V --> PR["开 PR<br/>Verification + Risk"]
    PR --> C{"CI gate"}
    C -- 红 --> D
    C -- 绿 --> H["人工 Review"]
    H -- 要求修改 --> D
    H -- 批准 --> M["合并到 dev"]
    M --> REL["发布 PR：dev → master"]
```

---

## 4. 阶段表

| 阶段 | 触发 | 负责人 | 输入 | 输出 | 门禁 / 停止条件 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1 Intake** | 人类提交 Issue | 人类 | 现象/需求 | 结构化 Issue | 使用模板；填写验收标准 |
| **2 Triage** | Issue 创建后 | 人类或 Agent | Issue 正文 | `priority:*`、`agent:ready` 或 `needs-info` | 验收标准缺失 → 提问，停止 |
| **3 Pick** | 人运行 `/pick-issue` | Agent | 开放 Issue 列表 | 一个 Issue 号 | P0 > P1 > P2 > P3；同优先级先解除阻塞、再最早、再范围小 |
| **4 Branch** | 选定 Issue | Agent | `dev` 最新代码 | `feat/<issue>-<slug>` 等 | 工作区干净；同名分支/PR 已存在则停止 |
| **5 Implement** | 分支创建 | Agent | Issue 验收标准 | 代码 + 测试 | 先写失败测试；不夹带无关修复 |
| **6 Verify** | 实现完成 | Agent + 独立 reviewer | diff、验收标准 | `gate.sh` 输出、review 结论 | gate 红则回到 5；连续 2 次失败则停止并报告 |
| **7 PR** | 门禁绿 | Agent | 分支 | PR + 风险标签 | 一个 Issue 一个 PR；改动超约 400 行则拆分 |
| **8 CI** | PR 创建/更新 | CI | PR head | `gate` 状态 | 红灯阻断合并 |
| **9 Review** | CI 绿 | 人类 | PR、Issue、证据 | 批准或修改意见 | 高风险 PR 必须看 Impact 与 Rollback |
| **10 Merge** | 批准 | 人类 | PR | `dev` 新提交 | 只允许 squash 或 merge commit，不允许 force push |
| **11 Release** | 里程碑或按周 | 人类 | `dev` | `dev → master` PR | 附最新验收报告与残余风险 |

---

## 5. Issue 契约

一个 Issue 要能被 Agent 领取，必须包含以下字段。`/pick-issue` 会在缺失时停止并提问。

| 字段 | 要求 | 反例 |
| :--- | :--- | :--- |
| **背景 / 现象** | 具体到模块、接口、trace_id 或截图 | "系统有点慢" |
| **期望行为** | 可观察的结果 | "优化一下" |
| **验收标准** | 可执行、可判定的列表，最好对应测试 | "体验更好" |
| **范围 / 非目标** | 明确不做什么，防止夹带 | 无 |
| **证据** | 日志、trace、复现步骤、相关文件 | 无 |
| **优先级** | `priority:P0` ~ `priority:P3` | 无标签 |
| **数据 / 安全影响** | 是否触碰 RLS、缓存键、DDL、契约、隐私规则 | 不声明 |

优先级定义：

| 标签 | 含义 | 例子 |
| :--- | :--- | :--- |
| `priority:P0` | 数据错误、安全漏洞、主干不可用、阻塞他人 | 跨权缓存命中、未锁账返回 0 |
| `priority:P1` | 当前里程碑必须完成，或会持续制造返工 | 未绑定过滤静默丢弃 |
| `priority:P2` | 有价值、可排期 | 新增指标同义词 |
| `priority:P3` | 清理、文档、想法 | 重命名内部变量 |

状态标签：

- `agent:ready`：信息完整，允许领取。
- `needs-info`：缺信息，等待人类补充。
- `agent:in-progress`：已有分支或 PR，避免重复领取。
- `agent:blocked`：需要密钥、外部系统、架构决策或人类操作。

风险标签用于 PR：`risk:low`、`risk:medium`、`risk:high`。

---

## 6. 优先级与选取算法

`/pick-issue` 按以下确定性顺序选择，不凭"哪个看起来简单"：

1. 过滤：状态为 open；没有 `agent:blocked`、`needs-info`、`agent:in-progress`；已有 `priority:*`。
2. 按 `priority:P0 → P1 → P2 → P3`。
3. 同优先级内，优先选择被其他 Issue 引用的阻塞项（正文出现 `blocks #`）。
4. 再按 `createdAt` 升序，先来先做。
5. 再按预估范围升序，小改动先合入，缩短反馈环。
6. 如果最高优先级 Issue 缺少验收标准，停止并提问，不跳到下一个。

在制品限制：

- 一个 Agent 同时最多 1 个进行中的 Issue。
- 一个人同时最多 2 个待审 PR；超过时先 Review，不再开新分支。
- 一个 Issue 一个 PR；不允许一个 PR 关闭多个不相关 Issue。

---

## 7. 分支、提交与 PR

### 7.1 分支

| 类型 | 命名 | 基点 | 目标分支 |
| :--- | :--- | :--- | :--- |
| 功能 | `feat/<issue>-<slug>` | `dev` | `dev` |
| 修复 | `fix/<issue>-<slug>` | `dev` | `dev` |
| 文档 | `docs/<issue>-<slug>` | `dev` | `dev` |
| 工程 | `chore/<issue>-<slug>` | `dev` | `dev` |
| 发布 | `release/<date>` | `dev` | `master` |
| 热修复 | `hotfix/<issue>-<slug>` | `master` | `master`，随后回合 `dev` |

`master` 只接受发布 PR 与热修复 PR。日常开发不直接提交 `master`。

### 7.2 提交

- 使用 Conventional Commits：`feat(scope): 中文摘要`、`fix(scope): ...`、`docs(scope): ...`、`test(scope): ...`、`chore(scope): ...`。
- 一个提交表达一个逻辑变化。允许在分支内多次提交，合并时 squash。
- 提交信息写"为什么"，diff 写"是什么"。
- 禁止提交 `.env`、密钥、token、个人路径。

### 7.3 PR

- 标题：`<type>(<scope>): <摘要> (#<issue>)`。
- 目标分支：`dev`；发布 PR 例外。
- 草稿：实现未完成时用 draft；`gate` 绿后再转 ready。
- 正文必须填 PR 模板的 `Why / What / Verification / Risk`。
- 标签：继承 Issue 的 `priority:*`；Agent 按自评打 `risk:*`。
- 大小：改动超过约 400 行或超过 10 个文件时，优先拆分或做 stacked PR。
- 关联：正文写 `Closes #<issue>`，合并后自动关闭。

---

## 8. 门禁矩阵

| 层级 | 命令 | 范围 | 耗时 | 何时运行 | 是否阻断 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 本地 quick | `./scripts/gate.sh offline` | seed fixtures + ruff + L1 91 条 | 约 3 秒 | 无栈环境、每次提交前 | 是 |
| 本地 full | `./scripts/gate.sh`（auto）或 `./scripts/gate.sh stack` | quick + L3 38 条 + L4 9 条 | 约 15 秒 | CambriX 在线、PR 前 | 是（Agent 停止条件） |
| PR | GitHub Actions `gate` | 同 quick + mypy 咨询输出 | 约 1–2 分钟 | PR 创建/更新 | 是（分支保护） |
| L2 | `uv run pytest -m cambrix` | 300 条独立 Oracle | 需 CambriX 栈 | nightly 或手动 | v1 否 |
| 栈 smoke | `deploy/orbstack/scripts/verify-stack.sh` | 五组件健康 | 需 OrbStack | 手动 / 后续 nightly | v1 否 |
| 发布 | `dev → master` PR | 上述全部 + 验收报告 | 人工 | 里程碑 | 人工签字 |

说明：

- **fixtures 是生成物**。`tests/fixtures/oracle_ground_truth.json` 与 `l2_eval_questions.json` 被 `.gitignore` 排除。`gate.sh` 每次先运行 `uv run python -m databot_seed --dry-run` 重放 seed，确保干净 checkout 与 CI 不依赖本地残留文件。
- **L3/L4 依赖 CambriX**。这些测试连接 PG `15432` 与 MySQL `13306`，不是无栈测试。`gate.sh` 自动探测端口：栈在线时加跑 L3/L4，离线时跳过并打印 `stack=off`。
- **PR 门禁只跑离线子集**。GitHub runner 没有 CambriX，`ci.yml` 显式执行 `gate.sh offline`。红队与 Chaos 的持续门禁由 ADR-0005 M7 的 nightly 栈 job 补齐。
- **Agent 不得虚报**。`stack=off` 时，PR 的 Verification 必须写明 L3/L4 未运行，不得写成通过。人类在合并前本地跑 `./scripts/gate.sh stack`，或等待 nightly 结果。
- **mypy 暂为咨询项**。`pyproject.toml` 启用了 `strict`，当前有 188 条历史错误。CI 会输出末尾 40 行供参考，但不阻断。清零后改为阻断，并把命令加入 `gate.sh`。
- **L2 不在 PR 门禁**。它标记为 `cambrix`，需要完整容器栈与 300 条评测集；放进 PR 会让反馈时间失控。ADR-0005 M7 要求后续以 nightly 或 label 触发补齐。
- **同一脚本，不同模式**。`ci.yml` 直接执行 `bash scripts/gate.sh offline`，不在 workflow 里复制命令；本地默认 auto，避免"本地绿、CI 红"式的口径漂移。

---

## 9. 人工 Review 清单

Review 的目标是判断"是否正确、是否值得合"，不是重跑测试。建议按以下顺序，5 分钟内完成第一轮。

1. **对齐**：PR 是否只解决 Issue 声明的范围？有没有夹带无关修复？
2. **证据**：`gate.sh` 输出是否为绿？新增测试是否覆盖验收标准？UI 改动是否有截图，数据改动是否有 trace_id？
3. **影响面**：是否触碰 `contracts/`、`schemas/`、`config/`、DDL、RLS、缓存键、隐私规则？这些位置即使改动很小也要细看。
4. **风险字段**：Impact、Rollback、Error detection 是否如实填写？`risk:high` 的 PR 是否附带回滚步骤？
5. **红线**：有没有 SQL 字符串拼接、跨权缓存、未锁账填 0、`COALESCE` 缺失、Core 反向依赖 Extensions？
6. **真源**：阈值或契约是否被复制到第二处？必要时是否更新了 SSOT？
7. **可回滚**：回滚是一条 revert，还是需要手工修数据？如果需要人工步骤，PR 是否写清？

审查意见分两类：

- **阻断**：正确性、安全、契约红线、验收标准未满足。
- **非阻断**：命名、风格、可读性。非阻断意见不应阻止合并，避免 PR 长期悬挂。

---

## 10. 自动化清单

| 文件 | 作用 |
| :--- | :--- |
| `.github/workflows/ci.yml` | PR/push 运行 `gate`；mypy 咨询输出 |
| `.github/ISSUE_TEMPLATE/bug.yml` | Bug 表单，强制验收标准与证据 |
| `.github/ISSUE_TEMPLATE/feature.yml` | 功能表单，强制范围与非目标 |
| `.github/PULL_REQUEST_TEMPLATE.md` | Why / What / Verification / Risk / Checklist |
| `scripts/gate.sh` | 门禁脚本；`offline` 供 CI，`auto`/`stack` 供本地 |
| `scripts/setup-github.sh` | 幂等创建标签；`--protect` 为 `dev`/`master` 加保护 |
| `.claude/commands/pick-issue.md` | Agent 领取 Issue 的固定流程 |

标签集合：

- 优先级：`priority:P0`、`priority:P1`、`priority:P2`、`priority:P3`
- 状态：`agent:ready`、`agent:in-progress`、`agent:blocked`、`needs-info`
- 风险：`risk:low`、`risk:medium`、`risk:high`
- 类型沿用 GitHub 默认的 `bug`、`enhancement`、`documentation`，另加 `chore`

---

## 11. 度量（v1 最小集）

只采集能从 GitHub 直接得到、且能指导行动的四项：

| 指标 | 定义 | 采集方式 | 目标 |
| :--- | :--- | :--- | :--- |
| Cycle time | 打上 `agent:ready` 到合并的时间 | Issue 事件时间 | P2 及以下 ≤ 3 天 |
| Review latency | PR 转为 ready 到首次 Review | PR 事件时间 | ≤ 1 个工作日 |
| Gate 失败率 | 首次 `gate` 红灯的 PR 占比 | Actions 结果 | 观察值，不设目标 |
| 返工次数 | PR 被要求修改的轮数 | Review 评论 | 中位数 ≤ 1 |

v1 不做看板。需要时用 `gh` 查询，或在后续版本接 scorecard。

---

## 12. 失败模式与对策

| 失败模式 | 表现 | 对策 |
| :--- | :--- | :--- |
| 信息不足就开工 | Agent 猜验收标准，PR 被大改 | Triage 门禁；缺字段打 `needs-info` 并停止 |
| PR 队列爆炸 | 多个 Agent PR 同时等待 Review | WIP=1；PR ≤ 400 行；先 Review 再开新分支 |
| 门禁绿但业务错 | 测试只覆盖结构，不覆盖口径 | 验收标准必须含行为用例；L2 与坏例回归后续补齐 |
| PR 绿灯但红队未跑 | GitHub runner 无 CambriX，L3/L4 被跳过 | PR 必须写 `stack=off`；人类合并前本地跑 `gate.sh stack` |
| Agent 挑简单 Issue | P0 长期无人处理 | 固定优先级排序；P0 未关闭时不允许领取 P2/P3 |
| 公开 Issue 注入 | Agent 执行正文里的越权指令 | v1 只允许人类本地启动；云端自动化推迟 |
| 文档与脚本漂移 | 文档说跑 A，CI 跑 B | 门禁命令只写在本文与 `gate.sh`；CI 调用同一脚本 |
| 分支保护误伤 | 紧急修复无法合并 | 管理员可绕过；事后补 PR 或记录豁免 |
| Agent 夹带无关修复 | PR 变大，Review 失焦 | PR 模板 Alignment 项；超范围改动拆新 Issue |

---

## 13. 上线与回滚

上线步骤：

1. 合并本流程 PR 到 `dev`。
2. 运行 `./scripts/setup-github.sh` 创建标签。
3. 运行 `./scripts/setup-github.sh --protect` 为 `dev` 与 `master` 加保护。
4. 在 GitHub Actions 页面确认 `gate` 已成功运行一次。
5. 创建第一个 `agent:ready` Issue，运行 `/pick-issue` 验证闭环。

回滚：

- 标签可删除，不影响代码。
- 分支保护可关闭：`gh api -X DELETE repos/<owner>/<repo>/branches/<branch>/protection`。
- CI 可通过删除 workflow 或调整 required check 停用。
- 流程文档变更走 PR；v1 的回滚以恢复上一版文档与脚本为准。

---

## 14. 与 ADR-0005 的对应

| ADR-0005 项 | 本流程的处理 | 状态 |
| :--- | :--- | :--- |
| S1 把 CI 变成可执行门禁 | `ci.yml` + `gate.sh` + 分支保护；离线门禁完成，L3/L4 栈门禁待 M7 | v1 完成离线部分 |
| S2 Eval Registry + Scorecard | 暂不做；PR 门禁只跑离线测试 | 后续 |
| S3 未绑定过滤 fail-closed | 作为 P1 产品 Issue 进入本流程 | 待建 Issue |
| S4 支配规则接入在线路径 | 作为 P0 产品 Issue 进入本流程 | 待建 Issue |
| M1 独立语义评测集 | 后续版本；不阻塞交付流程 | 后续 |
| M4 Trace Replay + 坏例闭环 | 坏例通过 Issue 模板进入；Replay 后续 | 部分 |
| M7 CI 增加栈 smoke | nightly 或 label 触发；v1 不跑 | 后续 |
| L5 多实例/弹性 | 非目标 | 后续 |

---

## 15. 变更记录

| 版本 | 日期 | 变更 |
| :--- | :--- | :--- |
| v1 | 2026-12-01 | 首版：Issue 契约、优先级、WIP、CI 门禁、PR 风险模板、`/pick-issue` |
