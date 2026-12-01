#!/usr/bin/env bash
# 幂等创建交付流程标签；--protect 为 dev/master 加分支保护。
# 用法：
#   ./scripts/setup-github.sh
#   ./scripts/setup-github.sh --protect
set -euo pipefail

REPO="${REPO:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}"
BRANCHES="${BRANCHES:-dev master}"

labels=(
  "priority:P0|B60205|数据错误、安全漏洞、主干不可用或阻塞他人"
  "priority:P1|D93F0B|当前里程碑必须完成或持续制造返工"
  "priority:P2|FBCA04|有价值、可排期"
  "priority:P3|0E8A16|清理、文档、想法"
  "agent:ready|1D76DB|信息完整，允许 Agent 领取"
  "agent:in-progress|FBCA04|已有分支或 PR，避免重复领取"
  "agent:blocked|5319E7|需要密钥、外部系统、架构决策或人类操作"
  "needs-info|D4C5F9|缺少验收标准或关键信息，等待补充"
  "risk:low|0E8A16|影响面小，回滚容易，失败能被测试发现"
  "risk:medium|FBCA04|影响面中等或需要人工验证"
  "risk:high|B60205|触碰认证、权限、DDL、契约或共享组件"
  "chore|C5DEF5|工程清理、依赖与流程改动"
)

for entry in "${labels[@]}"; do
  IFS='|' read -r name color description <<<"$entry"
  gh label create "$name" --color "$color" --description "$description" --force --repo "$REPO" >/dev/null
  echo "label: $name"
done

if [[ "${1:-}" != "--protect" ]]; then
  echo
  echo "标签已就绪。运行 $0 --protect 为 ${BRANCHES} 加分支保护。"
  exit 0
fi

for branch in $BRANCHES; do
  echo "protect: $branch"
  gh api -X PUT "repos/$REPO/branches/$branch/protection" \
    -H "Accept: application/vnd.github+json" \
    --input - <<'JSON'
{
  "required_status_checks": {
    "strict": false,
    "contexts": ["gate"]
  },
  "enforce_admins": false,
  "required_pull_request_reviews": {
    "required_approving_review_count": 0,
    "dismiss_stale_reviews": true
  },
  "restrictions": null,
  "required_linear_history": false,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
JSON
done

echo
echo "分支保护已启用。管理员可通过 GitHub 设置临时绕过；绕过时请在 PR 记录原因。"
