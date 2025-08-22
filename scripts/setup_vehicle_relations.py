from __future__ import annotations

import argparse
import os
from pathlib import Path

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import ensure_spa_types_only, cache_spa_types, upsert_field_mapping


def flatten_fields(payload):
    out = []
    if isinstance(payload, dict):
        sub = payload.get("fields") or payload.get("items") or payload.get("result") or payload.get("userFields")
        if sub is not None:
            out.extend(flatten_fields(sub))
    elif isinstance(payload, list):
        for it in payload:
            if isinstance(it, dict):
                out.append(it)
    return out


def build_crm_settings(entity_types):
    settings = {"LEAD": "N", "DEAL": "N", "QUOTE": "N", "COMPANY": "N", "CONTACT": "N", "SMART_INVOICE": "N"}
    dyn = [et for et in entity_types if str(et).startswith("DYNAMIC_")]
    for et in entity_types:
        if not str(et).startswith("DYNAMIC_"):
            settings[et] = "Y"
    if dyn:
        settings["DYNAMIC"] = "Y"
        settings["DYNAMIC_TYPES"] = dyn
    return settings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Vehicle/Object relation to Device and update DB mapping")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types...")
    spa = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa)

    veh_tid = spa.get("new_pojazdobiekt")
    dev_tid = spa.get("new_urzdzenie")
    if not veh_tid or not dev_tid:
        print("[error] Missing SPA types for vehicle or device.")
        return 3

    entity_id = f"CRM_{veh_tid}"
    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    have = {f.get("fieldName") or f.get("name") for f in flatten_fields(raw) if isinstance(f, dict)}

    uf_code = f"UF_CRM_{veh_tid}_RELATEDDEVICE"
    if uf_code in have:
        print(f"[skip] Relation field exists: {uf_code}")
    else:
        print(f"[setup] Adding Vehicle relation field {uf_code} -> DYNAMIC_{dev_tid}")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf_code,
                    "userTypeId": "crm",
                    "multiple": "N",
                    "editFormLabel": {"en": "relateddevice"},
                    "settings": build_crm_settings([f"DYNAMIC_{dev_tid}"]),
                },
            },
        )

    print("[step] Updating DB mapping for Vehicle relation field...")
    upsert_field_mapping(
        conn,
        our_entity="new_pojazdobiekt",
        source_field="new_centralkaid",
        bitrix_entity="dynamic",
        bitrix_type_id=int(veh_tid),
        bitrix_field=uf_code,
        bitrix_field_type="crm",
    )
    print("[done] DB updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

