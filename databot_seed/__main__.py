"""CambriX 种子工厂 CLI。

用法::

    uv run python -m databot_seed --dry-run     # 只生成内存数据与 Oracle（不连库）
    uv run python -m databot_seed               # 全量灌库 + 生成 Oracle
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from services.core.config import repo_root

from databot_seed.generator import RNG_SEED, build_dataset
from databot_seed.loaders import run_all
from databot_seed.oracle import write_oracle


def _oracle_path() -> Path:
    return repo_root() / "tests" / "fixtures" / "oracle_ground_truth.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="CambriX v1 deterministic seed factory")
    parser.add_argument("--seed", type=int, default=RNG_SEED)
    parser.add_argument("--dry-run", action="store_true", help="只生成内存数据与 Oracle")
    parser.add_argument("--skip-db", action="store_true", help="生成 Oracle 但不灌库")
    args = parser.parse_args()

    if args.dry_run or args.skip_db:
        dataset = build_dataset(args.seed)
        oracle = write_oracle(_oracle_path(), args.seed)
        print(f"[dry-run] rows={dataset.total_rows()} seed={args.seed}")
        print(json.dumps(oracle["row_counts"], ensure_ascii=False, indent=2))
        print(f"oracle -> {_oracle_path()}")
        return 0

    summary = asyncio.run(run_all(seed=args.seed))
    oracle = write_oracle(_oracle_path(), args.seed)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"oracle -> {_oracle_path()} (rows={oracle['total_rows']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
