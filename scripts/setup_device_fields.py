from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Dict, List, Tuple
import sys

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient, BitrixError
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

def _fname(d: dict) -> str | None:
    return d.get("fieldName") or d.get("name") or d.get("FIELD_NAME") or d.get("NAME")

def _norm_label(s: str | None) -> str:
    if s is None:
        return ""
    return "".join(ch for ch in s.strip().lower() if ch not in "\t\n\r").replace("  ", " ")

def _get_opts(fd: dict) -> List[dict]:
    for key in ("enum", "ENUM", "enums", "ENUMS", "items", "LIST"):
        v = fd.get(key)
        if isinstance(v, list):
            return [o for o in v if isinstance(o, dict)]
    return []

def _get_field_id(fd: dict) -> int | None:
    try:
        fid = fd.get("id") or fd.get("ID") or fd.get("fieldId") or fd.get("FIELD_ID")
        return int(fid) if fid is not None else None
    except Exception:
        return None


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


def ensure_device_core_and_relations(bx: BitrixClient, type_map: Dict[str, int], *, debug_enums: bool = False) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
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
    existing_fields = [f for f in flatten_fields(raw)]
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_text(code: str, label: str, source: str):
        uf = f"UF_CRM_{device_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding Device field {uf} ({label})")
        try:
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
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Field already exists: {uf}")
            else:
                raise

    def add_datetime(code: str, label: str, source: str):
        uf = f"UF_CRM_{device_tid}_{code}"
        fields[source] = (uf, "datetime")
        if uf in have:
            return
        print(f"[setup] Adding Device datetime field {uf} ({label})")
        try:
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
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Field already exists: {uf}")
            else:
                raise

    def add_crm(code: str, label: str, source: str, entity_types: List[str], multiple: str = "N"):
        uf = f"UF_CRM_{device_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding Device relation field {uf} ({label}) -> {entity_types}")
        try:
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
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Field already exists: {uf}")
            else:
                raise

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

    # Pagination-aware userfield listing helper
    def list_all_userfields(entity_id_param: str | None) -> List[dict]:
        all_items: List[dict] = []
        start = 0
        max_iters = 200
        while max_iters > 0:
            max_iters -= 1
            params: Dict[str, object] = {"moduleId": "crm"}
            if entity_id_param:
                params["entityId"] = entity_id_param
            if start:
                params["start"] = start
            res = bx.call("userfieldconfig.list", params) or {}
            items: List[dict] = []
            next_token = None
            if isinstance(res, dict):
                maybe = res.get("userFields") or res.get("fields") or res.get("items") or res.get("result")
                if isinstance(maybe, list):
                    items = [x for x in maybe if isinstance(x, dict)]
                elif isinstance(maybe, dict):
                    sub = maybe.get("userFields") or maybe.get("fields") or maybe.get("items")
                    if isinstance(sub, list):
                        items = [x for x in sub if isinstance(x, dict)]
                next_token = res.get("next")
                if not next_token and isinstance(res.get("result"), dict):
                    next_token = res.get("result", {}).get("next")
            elif isinstance(res, list):
                items = [x for x in res if isinstance(x, dict)]
                next_token = None
            else:
                items = []
                next_token = None

            if not items:
                break
            all_items.extend(items)
            if next_token is not None:
                try:
                    start = int(next_token)
                    continue
                except Exception:
                    pass
            start = start + len(items)
            if len(all_items) >= 10000:
                break
        return all_items

    for source_field, (uf_code, label, items) in enums.items():
        fields[source_field] = (uf_code, "enumeration")
        if uf_code not in have:
            print(f"[setup] Adding Device enum field {uf_code} ({label})")
            try:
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
            except BitrixError as e:
                if "already exists" in str(e).lower():
                    print(f"[info] Enum field already exists: {uf_code}")
                else:
                    raise
        # reload and capture enum option IDs (paginate)
        fields_full = list_all_userfields(entity_id)
        if debug_enums:
            print(f"[debug] Device userfieldconfig.list entity {entity_id}: fetched {len(fields_full)} fields (with pagination)")
        found = None
        for f in fields_full:
            if _fname(f) == uf_code:
                found = f
                break
        if found is None:
            all_fields = list_all_userfields(None)
            for f in all_fields:
                if _fname(f) == uf_code:
                    found = f
                    break
        enum_id_map: List[Tuple[int, str, int]] = []
        if found:
            opts = _get_opts(found)
            if not opts:
                # fetch via userfieldconfig.get, try to recover id via global list if missing
                fid = _get_field_id(found)
                if fid is None:
                    try:
                        raw_all = bx.call("userfieldconfig.list", {"moduleId": "crm"}) or []
                    except Exception:
                        raw_all = []
                    all_fields = [x for x in flatten_fields(raw_all) if isinstance(x, dict)]
                    for x in all_fields:
                        name = _fname(x)
                        if name == _fname(found):
                            fid = _get_field_id(x)
                            if fid is not None:
                                break
                if fid is not None:
                    try:
                        got = bx.call("userfieldconfig.get", {"id": int(fid), "moduleId": "crm"}) or {}
                        field = got.get("field") or (got.get("result") or {}).get("field")
                        if isinstance(field, dict):
                            opts = _get_opts(field)
                    except Exception:
                        pass
            label_to_id = {}
            for o in opts:
                if o.get("id") is None:
                    continue
                val = str(o.get("value") or o.get("VALUE") or "")
                oid = int(o.get("id") or o.get("ID"))
                label_to_id[val] = oid
                label_to_id[_norm_label(val)] = oid
            for crm_val, l in items:
                bid = label_to_id.get(l) or label_to_id.get(_norm_label(l)) or label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
                if bid is not None:
                    enum_id_map.append((crm_val, l, bid))
            # Fallback by order if incomplete
            if len(enum_id_map) < len(items) and opts:
                try:
                    opts_sorted = sorted(
                        [o for o in opts if o.get("id") is not None],
                        key=lambda o: int(o.get("sort") or o.get("SORT") or 0),
                    )
                except Exception:
                    opts_sorted = [o for o in opts if o.get("id") is not None]
                enum_id_map = []
                n = min(len(items), len(opts_sorted))
                for i in range(n):
                    crm_val, lab = items[i]
                    oid = int(opts_sorted[i].get("id") or opts_sorted[i].get("ID"))
                    enum_id_map.append((crm_val, lab, oid))
        enum_items[source_field] = enum_id_map

    return fields, enum_items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Device (new_urzdzenie) fields, relations and update DB mappings")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument("--debug-enums", action="store_true", help="Print debug details for enum fields/options returned by Bitrix")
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
    fields, enum_items = ensure_device_core_and_relations(bx, spa_types, debug_enums=args.debug_enums)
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
    # Persist mappings even if there are no enum options
    conn.commit()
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
