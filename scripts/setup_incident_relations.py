from __future__ import annotations

import argparse
import os
from pathlib import Path

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import (
    ensure_spa_types_only,
    cache_spa_types,
    ensure_incident_relation_fields,
    update_db_mappings,
)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Incident relation fields only (no updates)")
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
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)

    print("[step] Ensuring Incident relation fields...")
    rel_fields = ensure_incident_relation_fields(bx, spa_types)
    print(f"[done] Relation fields: {rel_fields}")

    print("[step] Updating DB mappings for Incident relation fields...")
    update_db_mappings(
        conn,
        company_fields={},
        contact_fields={},
        spa_type_map=spa_types,
        incident_fields=rel_fields,
    )
    print("[done] DB updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

