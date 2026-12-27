"""CLI utility to build/refresh `site/data/stocks_index.json` for browser stock name/pinyin search."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.sources.stock_index import (
    fetch_all_a_stock_index,
    validate_stocks_index_payload,
    write_stocks_index_file,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build/refresh full A-share stock search index JSON.")
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "site" / "data" / "stocks_index.json",
        help="Target JSON path (default: site/data/stocks_index.json)",
    )
    args = parser.parse_args()
    payload = fetch_all_a_stock_index()
    ok, reason = validate_stocks_index_payload(payload, existing_path=args.output)
    if not ok:
        print(f"ERROR: stock index validation failed: {reason}", file=sys.stderr)
        return 2
    out_path = write_stocks_index_file(args.output, payload)
    size_kb = out_path.stat().st_size / 1024.0
    print(
        f"OK: wrote {payload['count']} entries ({payload.get('stock_count', 0)} stocks + "
        f"{payload.get('etf_count', 0)} ETFs) to {out_path} ({size_kb:.1f} KB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
