from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Dict, List, Tuple

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import (
    ensure_spa_types_only,
    cache_spa_types,
    persist_enum_options,
    upsert_field_mapping,
)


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


def build_crm_settings(entity_types: List[str]) -> dict:
    settings: dict[str, object] = {
        "LEAD": "N",
        "DEAL": "N",
        "QUOTE": "N",
        "COMPANY": "N",
        "CONTACT": "N",
        "SMART_INVOICE": "N",
    }
    dyn_types: List[str] = []
    for et in entity_types:
        if et.startswith("DYNAMIC_"):
            dyn_types.append(et)
        else:
            settings[et] = "Y"
    if dyn_types:
        settings["DYNAMIC"] = "Y"
        settings["DYNAMIC_TYPES"] = dyn_types
    return settings


def ensure_device_core_and_relations(bx: BitrixClient, type_map: Dict[str, int]) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
    """Create Device (new_urzdzenie) fields and relations.

    Returns:
      - fields: map of source_field -> (uf_code, bitrix_field_type)
      - enum_items: map of enum source_field -> list of (crm_value, label, bitrix_enum_id)
    """
    device_tid = type_map.get("new_urzdzenie")
    if not device_tid:
        raise RuntimeError("Device SPA (new_urzdzenie) is missing; ensure SPA types first.")
    entity_id = f"CRM_{device_tid}"

    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw) if f.get("entityId") == entity_id or not f.get("entityId")]
    have = {f.get("fieldName") or f.get("name") for f in existing_fields if isinstance(f, dict)}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_text(code: str, label: str, source: str):
        uf = f"UF_CRM_{device_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding Device field {uf} ({label})")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf,
                    "userTypeId": "string",
                    "multiple": "N",
                    "editFormLabel": {"en": label},
                },
            },
        )

    def add_datetime(code: str, label: str, source: str):
        uf = f"UF_CRM_{device_tid}_{code}"
        fields[source] = (uf, "datetime")
        if uf in have:
            return
        print(f"[setup] Adding Device datetime field {uf} ({label})")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf,
                    "userTypeId": "datetime",
                    "multiple": "N",
                    "editFormLabel": {"en": label},
                },
            },
        )

    def add_crm(code: str, label: str, source: str, entity_types: List[str], multiple: str = "N"):
        uf = f"UF_CRM_{device_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding Device relation field {uf} ({label}) -> {entity_types}")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf,
                    "userTypeId": "crm",
                    "multiple": multiple,
                    "editFormLabel": {"en": label},
                    "settings": settings,
                },
            },
        )

    # Core text fields
    add_text("IMEI", "imei", "new_imei")
    add_text("NAME", "name", "new_name")
    add_text("PINSETNGEOETOLL", "pinsetngeoetoll", "new_pin_sentgeo_etoll")
    add_text("IDSENTGEOETOLL", "idsentgeoetoll", "new_indetyfikator_biznesowy_sentgeo_etoll")

    # Datetimes
    add_datetime("SHIPMENTDATE", "shipmentdate", "new_dostawa")
    add_datetime("TESTSHIPMENTDATE", "testshipmentdate", "new_testydatawysyki")

    # Relations
    add_crm("TESTBY", "testby", "new_wyslanynatestyid", ["COMPANY"])  # company only

    vehicle_tid = type_map.get("new_pojazdobiekt")
    if vehicle_tid:
        add_crm("RELATEDVEHICLEOBJECT", "relatedvehicleobject", "new_gdziezainstalowanyid", [f"DYNAMIC_{vehicle_tid}"])
    sim_tid = type_map.get("new_umowasimabonament") or type_map.get("new_umowamonitoring")
    if sim_tid:
        add_crm("RELATEDSIM", "relatedsim", "new_kartasimwurzdzeniuid", [f"DYNAMIC_{sim_tid}"])
    model_tid = type_map.get("new_model")
    if model_tid:
        add_crm("MODEL", "model", "new_modelid", [f"DYNAMIC_{model_tid}"])

    # Enumeration: shipmentpurpose
    enums = {
        "new_celwysyki": (
            f"UF_CRM_{device_tid}_SHIPMENTPURPOSE",
            "shipmentpurpose",
            [
                (100000002, "To install"),
                (3, "Storage"),
                (2, "RMA"),
                (1, "Test"),
                (100000001, "Purchase without service"),
                (100000000, "broken"),
            ],
        ),
    }
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}
    for source_field, (uf_code, label, items) in enums.items():
        fields[source_field] = (uf_code, "enumeration")
        if uf_code not in have:
            print(f"[setup] Adding Device enum field {uf_code} ({label})")
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf_code,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": label},
                        "enum": [
                            {"value": l, "def": "N", "sort": (i + 1) * 100}
                            for i, (_v, l) in enumerate(items)
                        ],
                    },
                },
            )
        # reload and capture enum option IDs
        raw2 = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
        existing_fields2 = [f for f in flatten_fields(raw2) if f.get("entityId") == entity_id or not f.get("entityId")]
        found = None
        for f in existing_fields2:
            if (f.get("fieldName") or f.get("name")) == uf_code:
                found = f
                break
        enum_id_map: List[Tuple[int, str, int]] = []
        if found:
            opts = found.get("enum") or []
            label_to_id = {str(o.get("value")): int(o.get("id")) for o in opts if o.get("id") is not None}
            for crm_val, l in items:
                bid = label_to_id.get(l)
                if bid is not None:
                    enum_id_map.append((crm_val, l, bid))
        enum_items[source_field] = enum_id_map

    return fields, enum_items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Device (new_urzdzenie) fields, relations and update DB mappings")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types for Device/Vehicle/SIM/Model...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    # Prefer existing DB cached type IDs for known logicals (e.g., new_model with type_id=26)
    try:
        rows = conn.execute("SELECT logical, type_id FROM bitrix_types").fetchall()
        for logical, tid in rows:
            if logical and tid and logical not in spa_types:
                spa_types[logical] = int(tid)
    except Exception:
        pass
    if not spa_types.get("new_urzdzenie"):
        print("[error] Device SPA (new_urzdzenie) missing; aborting.")
        return 3

    print("[step] Ensuring Device fields + relations...")
    fields, enum_items = ensure_device_core_and_relations(bx, spa_types)
    print(f"[done] Device fields: {fields}")

    print("[step] Updating DB field mappings for Device...")
    device_tid = spa_types.get("new_urzdzenie")
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_urzdzenie",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=int(device_tid) if device_tid else None,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    print("[done] DB mappings updated.")

    print("[step] Persisting enum options for Device (if any)...")
    for source_field, items in enum_items.items():
        uf_code = fields[source_field][0]
        if items:
            persist_enum_options(conn, "new_urzdzenie", int(device_tid), uf_code, source_field, items)
    print("[done] Enum options updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
