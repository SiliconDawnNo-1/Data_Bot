#!/usr/bin/env bash
# Data_Bot 门禁。
#   ./scripts/gate.sh           auto：检测到 CambriX 栈就加跑 L3/L4
#   ./scripts/gate.sh offline   只跑 ruff + L1（CI 与无栈环境）
#   ./scripts/gate.sh stack     强制要求栈，栈未就绪则失败
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
MODE="${1:-auto}"

case "$MODE" in
  auto | offline | stack) ;;
  *)
    echo "usage: $0 [auto|offline|stack]" >&2
    exit 2
    ;;
esac

echo "== 生成确定性 fixtures =="
# oracle_ground_truth.json 与 l2_eval_questions.json 被 .gitignore 排除，
# 干净 checkout 与 CI 必须先重放 seed，否则测试 collection 会失败。
uv run --frozen python -m databot_seed --dry-run >/dev/null

echo "== ruff =="
uv run --frozen ruff check .

echo "== L1 契约/属性单测 =="
uv run --frozen pytest -m l1

stack_ready=0
if uv run --frozen python - <<'PY'
import socket
import sys

for port in (15432, 13306):
    sock = socket.socket()
    sock.settimeout(0.3)
    try:
        sock.connect(("127.0.0.1", port))
    except OSError:
        sys.exit(1)
    finally:
        sock.close()
PY
then
  stack_ready=1
fi

run_stack=0
case "$MODE" in
  offline) run_stack=0 ;;
  stack)
    if [[ "$stack_ready" -ne 1 ]]; then
      echo "gate: FAIL — stack 模式要求 CambriX 的 PG 15432 与 MySQL 13306 可达" >&2
      exit 1
    fi
    run_stack=1
    ;;
  auto) run_stack="$stack_ready" ;;
esac

if [[ "$run_stack" -eq 1 ]]; then
  echo "== L3 红队硬门禁 =="
  uv run --frozen pytest -m l3

  echo "== L4 性能/Chaos =="
  uv run --frozen pytest -m l4
  echo
  echo "gate: PASS (mode=$MODE, stack=on)"
else
  echo
  echo "gate: PASS (mode=$MODE, stack=off；L3/L4 未运行)"
  echo "提示：启动 CambriX 后重新运行本脚本，或显式执行 ./scripts/gate.sh stack"
fi
