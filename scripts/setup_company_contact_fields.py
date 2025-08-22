from __future__ import annotations

import argparse
import os
from pathlib import Path

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import ensure_company_contact_fields, update_db_mappings, ensure_spa_types_only, cache_spa_types


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Company/Contact custom fields and update DB mappings")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types (for DB mapping context)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    print(f"[info] SPA types: {spa_types}")

    print("[step] Ensuring Company/Contact user fields...")
    cc = ensure_company_contact_fields(bx)
    print(f"[done] Company fields: {cc.get('company')}")
    print(f"[done] Contact fields: {cc.get('contact')}")

    print("[step] Updating DB field mappings for Company/Contact and SPA type bindings...")
    update_db_mappings(conn, company_fields=cc.get("company", {}), contact_fields=cc.get("contact", {}), spa_type_map=spa_types, incident_fields=None)
    print("[done] DB updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

