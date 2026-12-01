# Agentic SDLC 与软件工厂：Claude Code 与 Warp 的调研及工程判断

| 项目 | 内容 |
| :--- | :--- |
| **状态** | `Completed`（调研与判断；不改变 ADR-0002/0003/0004/0005 的架构裁决） |
| **日期** | 2026-12-01 |
| **范围** | Claude Code 官方 agentic coding 工作方式；Warp 的 Agentic Software Factory；两者对 Data_Bot 交付流程的适用性 |
| **方法** | 直接阅读官方文档与厂商博客原文（见第 6 节）；未复跑第三方基准，Warp 的效率数字均标注为厂商声明 |
| **关联** | [`ADR-0005`](../adr/ADR-0005-agentic-software-factory-review.md)、[`交付流程 v1`](../engineering/00-delivery-pipeline-v1.md) |

---

## 0. 结论先行

1. **Agentic SDLC 的杠杆不在"让 Agent 写更多代码"，而在把人脑里的流程变成显式契约与可执行门禁。** 模型负责判断，harness 负责不可协商的规则。CI、分支保护、hook、权限边界属于后者。
2. **Claude Code 官方文档把指令分成确定性与非确定性两类。** `CLAUDE.md`、prompt、skill 属于非确定性；hook、deny 规则、CI、分支保护属于确定性。凡是"每次都必须发生"的规则，应下沉到确定性一侧。
3. **Warp 把软件工厂定义为"围绕 Agent 的自动化循环"，并且是一套版本化的基础设施栈，而不是一串 prompt。** 它的七层从 `Factories-as-Code` 到 `Access`，核心流水线是 triage → spec → implement → verify → merge-risk → PR，人类 gate 放在 spec 与合并。
4. **两家在关键点一致：给 Agent 一个可运行的完成判据；让独立上下文的 reviewer 检查；人类保留最终合并权。** 差异在层级：Claude Code 提供 harness 原语，Warp 提供组织级控制平面与度量。
5. **对 Data_Bot，最短路径是先补"传送带"再谈"机器人"。** 本仓库已有强契约与 SSOT，却没有 CI、没有分支保护、没有 Issue 契约。先把这三样做实，单 Agent 的确定性流水线就能跑起来；多 Agent 编排与自改进闭环属于后续阶段。

---

## 1. Claude 侧：官方 agentic coding 的工作方式

### 1.1 确定性指令与非确定性指令

Claude Code 官方最佳实践把每条指令归入两类。这个区分决定了流程中哪些环节可以交给模型，哪些必须由 harness 强制执行。

| 维度 | 非确定性（Claude 决定） | 确定性（Claude Code 执行） |
| :--- | :--- | :--- |
| 做什么 | prompt、`CLAUDE.md`、skill | hook、只允许用户触发的 skill |
| 能碰什么 | auto mode 的分类器 | deny 规则、strict sandbox、managed settings |
| 何时算完成 | 要求证据、`/goal`、`/code-review` | 测试、类型检查、`Stop` hook、CI |
| 花多少 | effort 设置、Claude 自己的节奏 | `--max-turns`、`--max-budget-usd`、spend limit |
| 谁有最终决定权 | Claude 的自述 | 分支保护、批准合并的人 |

这条区分直接对应工程判断：**"Agent 应该记得跑测试"是愿望；"CI 红了就不能合并"是机制。** 前者可以写进 `CLAUDE.md`，但不能当作门禁。

### 1.2 上下文工程：只写模型看不到的东西

官方文档给出的筛选标准是两条：

1. 模型读代码能不能自己发现？
2. 它会不会真的去找？

两条都为是，就不要写。`CLAUDE.md` 应保持短小，只放三类内容：如何验证（确切的测试、lint、类型检查命令）、容易误导的代码位置、仓库里没有的决策。团队流程放 skill，因为 skill 的正文只在任务需要时加载，不占用每次会话的上下文。

对 Data_Bot 的含义：接口契约、DDL、阈值大多已经在 `schemas/` 与 `config/` 里，不需要在 `CLAUDE.md` 复述。需要补的是"提交前跑哪条命令"和"Issue 要满足什么形状"，这两类信息目前不在仓库的可执行路径里。

### 1.3 先写规格，再开新会话实现

官方推荐的工作顺序是：

1. 不确定需求时，让 Claude 先访谈，直到能写出规格。
2. 把规格写进 `SPEC.md`。
3. 换一个干净会话，从 `SPEC.md` 开始实现。
4. 审查时把同一个 `SPEC.md` 交给 reviewer，逐条核对。

这样做有两个作用。写规格时暴露歧义；实现会话不被前期的探索过程污染。对自动化流程，规格文件还提供了机器可读的验收边界。

### 1.4 给 Agent 一个能返回 pass/fail 的检查

官方文档的原话是：Claude 在工作"看起来完成"时会停下。如果它没有可以运行的东西来判断是否真的完成，"看起来完成"就是它唯一的依据，于是人变成了测试套件。

可用的检查从弱到强：

1. prompt 里说"改完后跑测试，直到通过"。
2. `/goal` 设置一个由独立模型每轮核对的完成条件。
3. `Stop` hook 在 Claude 准备结束回合时运行脚本，失败则把错误送回。
4. CI 与分支保护，在人类合并前强制通过。

无论用哪一层，都要索取**证据**：运行的命令与输出，或截图。只回报"测试通过"价值很低。

### 1.5 委托与并行

官方对 subagent 的定位很清楚：

- 适合并行独立工作、把冗长输出挡在主会话之外、提供没看过实现过程的 reviewer、给任务更少的工具权限。
- 不适合"把同一个任务再交给另一个 Agent 以得到更好的答案"。
- 每个 subagent 有自己的 token 成本；并行不等于更聪明。

并行会话应各自使用独立 worktree，避免共享工作区。大规模机械改动可以用 `/batch` 拆分，每个单元独立开 PR。

### 1.6 无人值守前的五个问题

官方建议在离开前逐条确认：

1. 它知道"完成"长什么样吗？有目标条件、规格文件或失败测试吗？
2. 它能自己检查工作吗？有测试、`Stop` hook 或 review 步骤吗？
3. 它允许碰什么？权限规则、sandbox、worktree、只允许推送的分支，边界清楚吗？
4. 什么能让它停下？`--max-turns`、预算上限、超时？
5. 结果去哪里，谁签字？PR、评论还是摘要？谁批准不可逆动作？

这五个问题可以直接当作 Agent 任务的准入清单。

### 1.7 Headless 与 GitHub 集成

`claude -p` 支持一次性运行，适合 CI、git hook 与脚本。关键参数包括 `--bare`、`--allowedTools`、`--permission-mode dontAsk`、`--max-turns`、`--output-format json`。

GitHub Action 提供两种模式：

- 交互模式：有人在 Issue 或 PR 评论里写 `@claude` 时响应。
- 自动化模式：workflow 提供 `prompt`，在任意 GitHub 事件上运行，可以把 Issue 变成 PR。

安全边界由 action 自己检查：触发者必须有写权限；bot 默认被拒绝，除非显式加入 `allowed_bots`；密钥必须放在 repository secret。官方也明确提醒：合并前要审查 Claude 的改动。

---

## 2. Warp 侧：Agentic Software Factory

> 本节内容来自 Warp 官方博客。Warp 是厂商，文中效率数字属于厂商声明，本仓库未独立验证。

### 2.1 定义与反例

Warp 把软件工厂定义为"一个在云端编排 Agent、随着时间把软件做得更好的自动化循环"。它明确反对两种做法：

- 只有一串 prompt、没有版本化配置的"云端 Agent 拼装"。
- 为了工厂单独做一个 Web 应用，要求用户离开现有工具。

Warp 的观察是，prompt-only 的演示效果很好，但扩展后会推倒重来。

### 2.2 七层栈

| 层 | Warp 的定义 | Data_Bot 的现状与对应物 |
| :--- | :--- | :--- |
| 1 Factories-as-Code | 用 YAML 声明 Agent、runner、仓库、automation、integration、scorer；像 Terraform 一样版本化、可回滚、可 A/B | **缺口**：无 `factory.yaml`、无 CI、无 scorer 注册表；契约强但工厂定义仍是散文 |
| 2 Data & Context | 内部 MCP/CLI、记忆、Agent trace、遥测、仓库、skill 市场；数据由客户控制 | 语义资产与执行账本强；轨迹不可回放、无遥测导出 |
| 3 Compute | 可 Docker/K8s 部署的远程环境、快速启动、暂停恢复、浏览器/计算机使用、可自托管 | CambriX 本地五组件同构；无远程 runner、无崩溃恢复 |
| 4 Inference | 多模型、多 harness、可路由；按质量/成本/速度调 | 单模型、无路由、无 LLM 账本、LLM 路径未评测 |
| 5 Improvement | 成本/周期指标、scorer、replay、benchmark、自我改进 Agent | L1–L4 资产丰富；评测集同源、无 replay、无 scorecard 趋势 |
| 6 Orchestration | 启动 Agent、跟踪工作、失败恢复、控制台、automation、子 Agent、人工接管 | Host FSM 与执行账本强；无 Watchdog、无 HITL 工单 |
| 7 Access | 外部 Agent 经 Factory MCP 接入；Slack/Jira/GitHub 等入口；统一 API | FastAPI/SSE/Web 工作台可用；无 IM、无 SDK、无审批工作台 |

### 2.3 流水线与人类 gate

Warp 给出的代表性流水线：

1. **Intake**：给 GitHub Issue 打上 `factory` 标签，Issue 的作者、URL、标题、正文成为请求。
2. **Triage**：先分类。能直接回答的问答；清楚的改动进实现；不清楚的进规格或退回补充。
3. **Spec**：Agent 提出产品问题，记录决策与假设，把规格提交到 draft PR；反馈循环后批准，再进入实现。
4. **Implement**：builder 拿到原始请求、triage 结果与已批准的规格，写代码并跑静态检查。
5. **Verify**：用 UI 验证 skill 启动应用、连接 DevTools、走完流程，录制视频或截图，把"视觉证据"写进 PR。
6. **Merge-risk**：开 PR 前评估风险，给出 low/medium/high 结论，并指出缺口。
7. **PR**：人类在 spec 与合并两处把关；反馈可以回到实现。

对人类 gate 的取舍，Warp 的建议是：低风险工作自动化，高风险工作拉人；不要让 Agent 把未验证的分支丢给 reviewer。

### 2.4 Merge-risk 的五个维度

| 维度 | 要回答的问题 |
| :--- | :--- |
| Alignment | 实现是否与 Issue/PR 描述一致？有没有夹带无关修复或未声明的假设？ |
| Impact | 改动碰到了什么？认证、权限、DDL、共享组件属于高影响。 |
| Verification | 有哪些单测、端到端测试、截图、录屏、性能数据？ |
| Rollback cost | 回滚是一条 revert，还是一次破坏性的 schema 变更？事故恢复步骤是什么？ |
| Error detection | 失败会通过监控或日志暴露，还是静默到用户投诉？ |

Warp 强调 Impact 与 Verification 权重最高；风险结论要写进 PR，让 reviewer 决定先看哪里，而不是逐个文件硬读。

### 2.5 Factory engineer 与度量

Warp 把角色分成两类：产品工程决定做什么与怎么架构；工厂工程搭建 Agent、环境、权限与流水线。它观察到传统"小计划、大实现、小评审"的比例翻转了：实现被 Agent 承担后，计划与评审反而变大，Review 队列成为新的瓶颈。

Warp 建议度量工厂本身：

- 成本：token、算力，折算成每个 PR 的成本。
- 周期：从请求到发布的 cycle time。
- 质量：LLM-as-a-judge 或人工反馈，检查架构质量、冗余测试、工具调用效率。
- 回放与基准：从真实任务的初始状态重放；一次只改一个变量做对照。

### 2.6 常见失败模式

Warp 列出的失败模式值得直接当作检查表：

1. 从 prompt 与云端 Agent 起步，规模上来后推倒重来。
2. 单独做一个"工厂 Web 应用"，用户不愿离开现有工具。
3. 只做一个 Slack bot，没有权限隔离、没有工作分派。
4. 缺少持久化、检查点、延迟规划与产物留存；崩溃后重复执行。
5. 没有验证契约：谁写规格、谁审 PR、正确性怎么检查、几轮 review，全靠临场决定。

---

## 3. 两家方案的对比

| 维度 | Claude Code | Warp Software Factory |
| :--- | :--- | :--- |
| 核心抽象 | harness 原语：prompt、hook、skill、subagent、headless、GitHub Action | 版本化工厂栈：七层、流水线阶段、控制平面 |
| 工作入口 | 本地会话、CI、`@claude`、workflow prompt | Issue 标签、控制台、Factory MCP、Slack/Jira |
| 确定性机制 | hook、permission、branch protection、CI | factories-as-code、阶段输入输出契约、scorer |
| 人类 gate | 合并批准；spec 由人写或确认 | spec 与合并两处；高风险工作拉人 |
| 验证方式 | pass/fail 检查、证据、独立 reviewer、`/verify` | UI 验证 skill、视觉证据、merge-risk |
| 度量 | 会话级 usage、CI 结果 | 每 PR 成本、周期、scorer、replay、benchmark |
| 适用阶段 | 单人或小团队立刻可用 | 组织级、多 Agent、需要控制平面时 |

两家的交集是本文最可靠的部分：**规格先行、可执行检查、独立审查、人类合并权。** 分歧主要在基础设施规模，而不是工作方式。

---

## 4. 工程直觉与判断

以下判断由前两节的证据推出，属于本仓库的选择，不是两家厂商的原话。

### 4.1 工厂的瓶颈在 Review，不在编码

Agent 把实现成本压低后，PR 数量会先于团队消化能力增长。Warp 观察到 Review 队列变长，官方 Claude 文档也把"独立 reviewer"和"合并批准"列为核心机制。

**对本项目**：v1 必须限制在制品数量。一个 Agent 同时只处理一个 Issue，一个 PR 只解决一个 Issue，PR 超过约 400 行改动就拆分。先保证 Review 能跟上，再提高并发。

### 4.2 "Agent 会跑测试"不是门禁

非确定性指令只能提高概率，不能保证结果。只要 Agent 能直接推送或合并，绕过检查就只是时间问题。

**对本项目**：把 `./scripts/gate.sh` 作为唯一本地口径，把 GitHub required check `gate` 作为合并条件。两者跑同一组命令，避免"本地绿、CI 红"。

### 4.3 Issue 是新的需求规格

Agent 没有会议记忆，也不会自动补齐缺失的验收标准。一个只有标题的 Issue 会迫使 Agent 猜测，猜测的结果通常是一轮返工。

**对本项目**：Issue 必须包含背景、期望行为、可执行的验收标准、范围与非目标、证据。缺失时，Agent 先提问并打 `needs-info`，不开始写代码。

### 4.4 流程要有状态与失败处理，不能只有 prompt

Warp 的 stage 声明输入输出；Claude 的无人值守五问要求停止条件与结果去向。两者都在说同一件事：流程是状态机，不是一段散文。

**对本项目**：交付流程文档用阶段表定义触发、输入、输出、门禁与停止条件；`/pick-issue` 按同一张表执行。

### 4.5 独立上下文比"更努力地 Review"更有效

写代码的会话带着实现理由，容易为自己辩护。官方文档把 fresh subagent reviewer 与 `/code-review` 作为独立审查手段；Warp 也建议把 merge-risk 交给新上下文的 review subagent。

**对本项目**：PR 前的自查由只读 reviewer subagent 完成，输入只有 diff、Issue 验收标准与仓库红线，不传实现过程的推理。

### 4.6 先做单 Agent 确定性流水线，再谈多 Agent

Warp 的七层与多 worker 是规模化后的形态。当前仓库连 CI 都没有，直接上编排会放大不确定性。

**对本项目**：v1 只有一条串行链路：Issue → 分支 → 实现 → 门禁 → PR → 人工合并。多 Agent 只在契约锁定、门禁稳定后，用于互不共享状态的正交模块。

### 4.7 度量工厂，但先度量能改的

每 PR 成本、LLM token、架构质量评分都重要，但在没有稳定流水线时采集，只会得到噪声。

**对本项目**：v1 只采四个可从 GitHub 直接算出的指标：cycle time、review latency、gate 失败率、返工次数。等流水线稳定后再接 LLM 账本与 scorer。

### 4.8 公开 Issue 不应直接驱动带密钥的自动化

Issue 正文是不可信输入。一个带写权限与 API 密钥的 Agent，被正文里的注入指令诱导后，影响面远超普通 CI。

**对本项目**：v1 采用本地 `/pick-issue`，由人启动，Agent 在本地权限边界内工作。云端标签触发自动化推迟到私有仓库或隔离 sandbox、且无长期密钥之后。

### 4.9 文档与脚本必须互相引用，避免双份真源

Warp 强调 factories-as-code 的可回滚与可测试；Claude 强调 `CLAUDE.md` 只写模型找不到的信息。两者都反对同一规则写在多处。

**对本项目**：流程规则只写在交付流程文档；`ci.yml`、`gate.sh`、Issue/PR 模板、`/pick-issue` 实现并引用它。修改门禁时四处同步检查。

### 4.10 先补传送带，再补机器人

Data_Bot 的强项是契约、SSOT 与校验栅栏，这些正是工厂需要的"工件与规则"。缺的是把工件送进流水线的机制。

**对本项目**：ADR-0005 的 S1（可执行 CI）是一周内最高杠杆的动作；S3/S4 属于产品正确性，应通过同一套 Issue/PR 流程进入。M7（夜间栈 smoke）在流水线稳定后再加。

---

## 5. 对 Data_Bot 的落地结论

1. **现在做**：CI 门禁、Issue/PR 模板、分支保护、`scripts/gate.sh`、`/pick-issue`、交付流程文档。这是本文与 [`交付流程 v1`](../engineering/00-delivery-pipeline-v1.md) 的范围。
2. **下一步**：把 L2 与 `verify-stack.sh` 做成 nightly 或 label 触发的 job（ADR-0005 M7）；把坏例反馈接到 Issue 模板（M4 的轻量版）。
3. **暂不做**：云端标签触发、自动合并、多 Agent 并发、工厂控制台、LLM-as-a-judge 评分。触发条件分别是私有仓库/隔离 sandbox、门禁连续稳定、单 Agent 流水线吞吐饱和。

---

## 6. 来源

访问日期均为 2026-12-01。

| 来源 | 用途 |
| :--- | :--- |
| [Best practices for Claude Code](https://code.claude.com/docs/en/best-practices) | 确定性/非确定性指令、上下文、检查、subagent、无人值守五问、headless |
| [Claude Code GitHub Actions](https://code.claude.com/docs/en/github-actions) | `@claude`、自动化模式、权限检查、密钥与成本 |
| [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents) | workflows 与 agents 的边界、prompt chaining、routing、orchestrator-workers、evaluator-optimizer |
| [The Factory Stack](https://www.warp.dev/blog/the-factory-stack) | 软件工厂七层栈、Factories-as-Code、数据控制权、可组合性 |
| [How to build a software factory you'll actually use](https://www.warp.dev/blog/program-software-factory-as-code) | YAML 工厂定义、triage/spec/implement/verify、Issue 标签触发、visual proof |
| [Becoming a factory engineer](https://www.warp.dev/blog/factory-engineering-software-factories) | 角色分工、Review 瓶颈、度量、自我改进 Agent |
| [Agent risk assessment](https://www.warp.dev/blog/agent-risk-assessment-code-review) | merge-risk 五维、low/medium/high、回滚与错误检测 |
| [Don't vibe code your software factory](https://www.warp.dev/blog/build-production-software-factory) | 生产工厂的权限、持久化、验证契约与失败模式 |
