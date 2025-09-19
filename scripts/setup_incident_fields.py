from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import (
    ensure_spa_types_only,
    cache_spa_types,
    ensure_incident_core_fields,
    update_db_mappings,
    persist_enum_options,
)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Incident core fields and enumerations, update DB mappings")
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
    inc_type_id = spa_types.get("incident")
    if not inc_type_id:
        print("[error] Incident SPA type is missing.")
        return 3

    print("[step] Ensuring Incident core fields + enumerations...")
    field_codes, enum_items = ensure_incident_core_fields(bx, spa_types)
    print(f"[done] Incident fields: {field_codes}")

    print("[step] Updating DB mappings for Incident core fields/enums...")
    update_db_mappings(
        conn,
        company_fields={},
        contact_fields={},
        spa_type_map=spa_types,
        incident_fields=field_codes,
    )
    for enum_name, items in enum_items.items():
        uf_code = field_codes.get(enum_name)
        if not uf_code or not items:
            continue
        persist_enum_options(conn, "incident", inc_type_id, uf_code, enum_name, items)
    print("[done] DB updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
