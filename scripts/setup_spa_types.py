from __future__ import annotations

import argparse
import os
from pathlib import Path

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import ensure_spa_types_only, cache_spa_types


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure SPA types exist and cache type IDs")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types (no user fields)...")
    type_map = ensure_spa_types_only(bx)
    print(f"[done] SPA types: {type_map}")

    print("[step] Caching SPA types in DB...")
    cache_spa_types(conn, type_map)
    print("[done] Cached.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

