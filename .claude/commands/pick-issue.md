---
description: 按优先级领取一个 Issue，完成实现、门禁与 PR，不合并
argument-hint: "[issue-number]"
---

# 目标

从仓库的开放 Issue 中按固定优先级领取**恰好一个**，完成实现、验证与 PR，交给人类 Review。这个命令实现 `docs/engineering/00-delivery-pipeline-v1.md` 的 Stage 3–10。

# 硬约束

- 不合并 PR，不执行 `gh pr merge`。
- 不直接推 `dev` 或 `master`，不执行 `git push --force`。
- 不处理带 `agent:blocked` 的 Issue。
- 不修改分支保护、仓库设置或他人的 PR。
- 不夹带 Issue 范围外的修复。发现相邻问题就新开 Issue，不在本 PR 里顺手改。
- 不提交 `.env`、密钥、token 或个人路径。
- 不把未运行的测试写成通过。`stack=off` 时，PR 必须注明 L3/L4 未验证。
- 如果信息不足，停下来提问。猜测比不做更贵。

# 步骤

## 1. 读规则

先读：

- `docs/engineering/00-delivery-pipeline-v1.md`（阶段、优先级、门禁、PR 规则）
- `CLAUDE.md`（工程原则与架构红线）

再读 `docs/research/04-agentic-sdlc-and-software-factory.md` 的第 4 节，确认本次工作的判断标准。

## 2. 检查前置条件

先确认：

```bash
gh auth status
git status --porcelain
```

工作区必须干净。若存在不属于本次任务且未提交的改动，停止并报告，不要 stash 或丢弃。

同步 `dev`：

```bash
git fetch origin dev
git switch dev
git pull --ff-only origin dev
```

## 3. 选择 Issue

如果 `$ARGUMENTS` 是一个 Issue 编号，直接使用它，并跳到第 4 步。

否则列出候选：

```bash
gh issue list --state open --limit 50 \
  --json number,title,labels,createdAt,body \
  --jq '
    map(select(
      ([.labels[].name] | index("agent:blocked") | not) and
      ([.labels[].name] | index("needs-info") | not) and
      ([.labels[].name] | index("agent:in-progress") | not) and
      ([.labels[].name] | map(select(startswith("priority:"))) | length > 0)
    ))
    | map({number, title, createdAt, body,
           priority: ([.labels[].name] | map(select(startswith("priority:"))) | first)})
    | sort_by(.priority, .createdAt)
  '
```

选择规则：

1. 按 `priority:P0 → P1 → P2 → P3`。
2. 同优先级内，正文出现 `blocks #` 且阻塞其他 Issue 的优先。
3. 再按 `createdAt` 升序。
4. 再按预估改动范围升序。
5. 存在 `priority:P0` 时，不允许领取 P2/P3。

选出后说明一句为什么选它。只选一个。

## 4. Triage：判断能否开工

检查该 Issue 是否具备：

- 背景或现象
- 期望行为
- 可执行的验收标准
- 范围与非目标
- 影响面（数据、安全、契约）

任一缺失，或验收标准存在两种以上合理解释时：

```bash
gh issue comment <N> --body "<具体的澄清问题>"
gh issue edit <N> --add-label needs-info
```

如果 Issue 带有 `agent:ready`，再执行 `gh issue edit <N> --remove-label agent:ready`。然后停止，不写代码。

再检查是否已有进行中的分支或 PR：

```bash
gh pr list --state open --json number,title,body,url \
  --jq '.[] | select(.body | contains("#<N>"))'
git ls-remote --heads origin "*<N>*"
```

已有则报告并停止，避免重复工作。

## 5. 领取与建分支

```bash
gh issue edit <N> --add-label agent:in-progress
```

如果 Issue 带有 `agent:ready`，再执行 `gh issue edit <N> --remove-label agent:ready`。

```bash
git switch -c "<type>/<N>-<slug>" origin/dev
```

`type` 取 `feat`、`fix`、`docs`、`chore` 之一。`slug` 用 2–4 个英文单词，例如 `fix/42-unbound-filter`。

## 6. 实现

- 先写一个能复现问题的失败测试，确认它红。
- 写最小实现让它变绿，再重构。
- 修改契约、阈值或配置时，只改 SSOT（`contracts/`、`schemas/`、`config/`），不复制到第二处。
- 涉及 SQL 编译、RLS、缓存键、隐私、DDL 时，逐条对照 `CLAUDE.md` 的红线。
- 范围膨胀时停止，提出新 Issue，不在本分支继续。

## 7. 跑门禁

```bash
bash scripts/gate.sh
```

`gate.sh` 自动探测 CambriX：栈在线时加跑 L3/L4，离线时输出 `stack=off`。如果 CambriX 可用，优先运行 `bash scripts/gate.sh stack`，确保红队与 Chaos 真的跑过。红灯就修，最多两轮。两轮后仍红：

```bash
gh issue comment <N> --body "门禁连续失败，最后一次输出：...（附关键日志）"
```

然后停止并报告。不要把红灯 PR 交给人类。

## 8. 自查

启动一个只读 reviewer subagent（`subagent_type: "Explore"`），输入只给：

- `git diff origin/dev` 与新增未跟踪文件
- Issue 的验收标准
- `CLAUDE.md` 的架构红线

不传实现过程的推理。要求它只报告影响正确性的缺口：

- 验收标准是否逐条覆盖
- 是否触碰契约、RLS、缓存键、SQL 拼接、`COALESCE`、未锁账
- 是否有无关改动
- 测试是否只验证实现细节而没有验证行为

阻断项必须修完再继续。

## 9. 提交

只添加本任务相关文件：

```bash
git add <files>
git commit -m "<type>(<scope>): <摘要> (#<N>)"
```

提交信息写"为什么"，diff 写"是什么"。提交前确认没有密钥。

## 10. 开 PR

推送：

```bash
git push -u origin HEAD
```

按 `.github/PULL_REQUEST_TEMPLATE.md` 填写正文，写入 `.git/databot-pr-body.md`（不提交）。必须包含：

- `Closes #<N>`
- 改动摘要
- `bash scripts/gate.sh` 的末尾输出
- 新增或修改的测试
- 手工或行为验证证据
- 风险自评：影响面、回滚方式、失败如何被发现
- 验收标准逐条对应

创建 PR：

```bash
gh pr create --base dev --head "$(git branch --show-current)" \
  --title "<type>(<scope>): <摘要> (#<N>)" \
  --body-file .git/databot-pr-body.md
```

打标签（标签不存在时跳过并报告）：

```bash
gh pr edit <PR> --add-label "<Issue 的 priority 标签>" --add-label "risk:low"
```

风险标签按 merge-risk 五维评估：触碰认证、权限、DDL、契约、共享组件为 `risk:high`；需要人工验证或影响面中等为 `risk:medium`；其余为 `risk:low`。

## 11. 汇报

报告以下内容，不写长篇过程：

- 选中的 Issue 与选择理由
- 分支名
- PR 链接
- `gate` 的最终输出
- 风险自评与回滚方式
- 人类需要重点看什么
- 未解决或新发现的问题（如有，附新 Issue 编号）

到此停止。合并由人类完成。
