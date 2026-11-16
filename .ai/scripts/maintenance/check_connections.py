"""Read-only provider diagnostics; usage: python .ai/scripts/maintenance/run_tool.py check_connections --r2"""
from __future__ import annotations

import argparse
import sys

from app.core.config import load_settings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check KALLAH backend connections (read-only)")
    parser.add_argument("--db", action="store_true", help="MySQL SELECT 1")
    parser.add_argument("--r2", action="store_true", help="R2 ListObjects MaxKeys=1")
    args = parser.parse_args(argv)
    if not args.db and not args.r2:
        parser.error("Select --db and/or --r2")
    load_settings()
    succeeded = True

    if args.db:
        try:
            from app.core.database import check_database
            if not check_database():
                raise RuntimeError("Unexpected query result")
            print("DB_CONNECTED")
        except Exception as exc:
            print(f"DB_CHECK_FAILED: {type(exc).__name__}", file=sys.stderr)
            succeeded = False

    if args.r2:
        try:
            from app.integrations.r2 import check_r2
            if not check_r2():
                raise RuntimeError("Unexpected provider result")
            print("R2_CONNECTED")
        except Exception as exc:
            print(f"R2_CHECK_FAILED: {type(exc).__name__}", file=sys.stderr)
            succeeded = False

    return 0 if succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
