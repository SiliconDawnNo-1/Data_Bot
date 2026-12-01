#!/usr/bin/env bash
# Data_Bot 本地门禁。PR 的 GitHub Actions `gate` 直接调用本脚本，保证同一口径。
# 用法：./scripts/gate.sh
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

echo "== 生成确定性 fixtures =="
# oracle_ground_truth.json 与 l2_eval_questions.json 被 .gitignore 排除，
# 干净 checkout 与 CI 必须先重放 seed，否则测试 collection 会失败。
uv run --frozen python -m databot_seed --dry-run >/dev/null

echo "== ruff =="
uv run --frozen ruff check .

echo "== L1 契约/属性单测 =="
uv run --frozen pytest -m l1

echo "== L3 红队硬门禁 =="
uv run --frozen pytest -m l3

echo "== L4 性能/Chaos =="
uv run --frozen pytest -m l4

echo
echo "gate: PASS"
