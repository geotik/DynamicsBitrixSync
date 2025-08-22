from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import (
    ensure_spa_types_only,
    cache_spa_types,
    ensure_company_contact_fields,
    ensure_incident_core_fields,
    ensure_incident_relation_fields,
    update_db_mappings,
    persist_enum_options,
)


def timed(step: str):
    class _Ctx:
        def __enter__(self):
            self.t0 = time.time()
            print(f"[step] {step}...")
        def __exit__(self, exc_type, exc, tb):
            dt = time.time() - self.t0
            print(f"[done] {step} in {dt:.2f}s")
    return _Ctx()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Orchestrate full setup. Use targeted scripts for finer control.")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument("--parts", default="spa,company_contact,incident_core,incident_relations", help="Comma-separated parts: spa,company_contact,incident_core,incident_relations")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    parts = [p.strip() for p in args.parts.split(",") if p.strip()]
    type_map = None

    if "spa" in parts:
        with timed("Ensure SPA types and flags"):
            type_map = ensure_spa_types_only(bx)
            cache_spa_types(conn, type_map)
            print(f"[info] SPA types: {type_map}")

    if "company_contact" in parts:
        with timed("Ensure Company/Contact fields and DB mappings"):
            cc = ensure_company_contact_fields(bx)
            if type_map is None:
                type_map = ensure_spa_types_only(bx)
                cache_spa_types(conn, type_map)
            update_db_mappings(conn, company_fields=cc.get("company", {}), contact_fields=cc.get("contact", {}), spa_type_map=type_map, incident_fields=None)

    if "incident_core" in parts:
        with timed("Ensure Incident core fields/enums and DB mappings"):
            if type_map is None:
                type_map = ensure_spa_types_only(bx)
                cache_spa_types(conn, type_map)
            fields, enum_items = ensure_incident_core_fields(bx, type_map)
            update_db_mappings(conn, company_fields={}, contact_fields={}, spa_type_map=type_map, incident_fields=fields)
            inc_type_id = type_map.get("incident")
            if inc_type_id:
                for enum_name, items in enum_items.items():
                    uf_code = fields.get(enum_name)
                    if uf_code and items:
                        persist_enum_options(conn, "incident", inc_type_id, uf_code, enum_name, items)

    if "incident_relations" in parts:
        with timed("Ensure Incident relation fields and DB mappings"):
            if type_map is None:
                type_map = ensure_spa_types_only(bx)
                cache_spa_types(conn, type_map)
            rel_fields = ensure_incident_relation_fields(bx, type_map)
            update_db_mappings(conn, company_fields={}, contact_fields={}, spa_type_map=type_map, incident_fields=rel_fields)

    print("[ok] Setup orchestration finished.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

