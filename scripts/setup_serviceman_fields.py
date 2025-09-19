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
    upsert_field_mapping,
    persist_enum_options,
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


def ensure_serviceman_fields(bx: BitrixClient, type_map: Dict[str, int], *, debug_enums: bool = False) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
    """Create Serviceman (new_instalator) fields.

    Returns:
      - fields: map source_field -> (uf_code, bitrix_field_type)
      - enum_items: map enum source_field -> list of (crm_value, label, bitrix_enum_id)
    """
    sm_tid = type_map.get("new_instalator")
    if not sm_tid:
        raise RuntimeError("Serviceman SPA (new_instalator) is missing; ensure SPA types first.")
    entity_id = f"CRM_{sm_tid}"

    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw)]
    have = {(f.get("fieldName") or f.get("name")) for f in existing_fields if isinstance(f, dict) and (f.get("fieldName") or f.get("name"))}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_text(code: str, label: str, source: str):
        uf = f"UF_CRM_{sm_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding Serviceman field {uf} ({label})")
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

    def add_money(code: str, label: str, source: str):
        uf = f"UF_CRM_{sm_tid}_{code}"
        fields[source] = (uf, "money")
        if uf in have:
            return
        print(f"[setup] Adding Serviceman money field {uf} ({label})")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf,
                        "userTypeId": "money",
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

    def add_bool(code: str, label: str, source: str):
        uf = f"UF_CRM_{sm_tid}_{code}"
        fields[source] = (uf, "boolean")
        if uf in have:
            return
        print(f"[setup] Adding Serviceman boolean field {uf} ({label})")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf,
                        "userTypeId": "boolean",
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

    def add_crm(code: str, label: str, source: str, entity_types: List[str]):
        uf = f"UF_CRM_{sm_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding Serviceman relation field {uf} ({label}) -> {entity_types}")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf,
                        "userTypeId": "crm",
                        "multiple": "N",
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

    # Text
    add_text("NAME", "name", "new_name")

    # Money
    add_money("PRICEIGNITION", "priceignition", "new_zasilaniezapon")
    add_money("PRICECAN", "pricecan", "new_szynacan")
    add_money("PRICEFUELSENSOR", "pricefuelsensor", "new_sondapaliwa")
    add_money("PRICEMAINTENANCE", "pricemaintenance", "new_serwisurzdzenia")

    # Boolean
    add_bool("TRAVELTOCLIENT", "traveltoclient", "new_dojazddoklienta")

    # Company relation
    add_crm("COMPANY", "company", "new_kontoinstalatoraid", ["COMPANY"])  # company only

    # Enumeration: preference
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}
    pref_source = "new_kwalifikacja"
    pref_uf = f"UF_CRM_{sm_tid}_PREFERENCE"
    fields[pref_source] = (pref_uf, "enumeration")
    pref_values = [
        (100000004, "Don't use"),
        (100000002, "Not prefered"),
        (100000000, "Not checked"),
        (100000001, "Ok"),
        (100000003, "PRO"),
    ]
    if pref_uf not in have:
        print(f"[setup] Adding Serviceman enum field {pref_uf} (preference)")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": pref_uf,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": "preference"},
                        "enum": [
                            {"value": label, "def": "N", "sort": (i + 1) * 100}
                            for i, (_v, label) in enumerate(pref_values)
                        ],
                    },
                },
            )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {pref_uf}")
            else:
                raise
    # Reload and capture enum option IDs with pagination and get fallback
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
            res = bx.call("userfieldconfig.list", params) or []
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

    fields_full = list_all_userfields(entity_id)
    f = None
    for fd in fields_full:
        if (fd.get("fieldName") or fd.get("name")) == pref_uf:
            f = fd
            break
    if f is None:
        all_fields = list_all_userfields(None)
        for fd in all_fields:
            if (fd.get("fieldName") or fd.get("name")) == pref_uf:
                f = fd
                break
    mapped: List[Tuple[int, str, int]] = []
    if f:
        opts = f.get("enum") or []
        if not opts:
            # fetch via get
            fid = (f.get("id") or f.get("ID") or f.get("fieldId") or f.get("FIELD_ID"))
            if fid is None:
                for fd in list_all_userfields(None):
                    if (fd.get("fieldName") or fd.get("name")) == pref_uf:
                        fid = fd.get("id") or fd.get("ID") or fd.get("fieldId") or fd.get("FIELD_ID")
                        break
            if fid is not None:
                try:
                    got = bx.call("userfieldconfig.get", {"id": int(fid), "moduleId": "crm"}) or {}
                    field = got.get("field") or (got.get("result") or {}).get("field")
                    if isinstance(field, dict):
                        opts = field.get("enum") or []
                except Exception:
                    pass
        label_to_id: Dict[str, int] = {}
        for o in opts:
            if o.get("id") is None:
                continue
            val = str(o.get("value") or o.get("VALUE") or "")
            oid = int(o.get("id") or o.get("ID"))
            label_to_id[val] = oid
            label_to_id[val.strip().lower()] = oid
        for crm_val, label in pref_values:
            bid = label_to_id.get(label) or label_to_id.get(label.strip().lower()) or label_to_id.get(str(crm_val))
            if bid is not None:
                mapped.append((crm_val, label, bid))
        if len(mapped) < len(pref_values) and opts:
            try:
                opts_sorted = sorted([o for o in opts if o.get("id") is not None], key=lambda o: int(o.get("sort") or o.get("SORT") or 0))
            except Exception:
                opts_sorted = [o for o in opts if o.get("id") is not None]
            mapped = []
            n = min(len(pref_values), len(opts_sorted))
            for i in range(n):
                crm_val, lab = pref_values[i]
                oid = int(opts_sorted[i].get("id") or opts_sorted[i].get("ID"))
                mapped.append((crm_val, lab, oid))
    enum_items[pref_source] = mapped

    return fields, enum_items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Serviceman (new_instalator) fields and update DB mappings")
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

    print("[step] Ensuring SPA types (including Serviceman)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    # Merge DB-cached type IDs if present (e.g., new_instalator id=28)
    try:
        rows = conn.execute("SELECT logical, type_id FROM bitrix_types").fetchall()
        for logical, tid in rows:
            if logical and tid and logical not in spa_types:
                spa_types[logical] = int(tid)
    except Exception:
        pass

    if not spa_types.get("new_instalator"):
        print("[error] Serviceman SPA (new_instalator) missing; aborting.")
        return 3

    print("[step] Ensuring Serviceman fields...")
    fields, enum_items = ensure_serviceman_fields(bx, spa_types, debug_enums=args.debug_enums)
    print(f"[done] Serviceman fields: {fields}")

    print("[step] Updating DB field mappings for Serviceman...")
    sm_tid = int(spa_types.get("new_instalator"))
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_instalator",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=sm_tid,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    conn.commit()
    print("[done] DB mappings updated.")

    if enum_items:
        print("[step] Persisting enum options for Serviceman...")
        for source, items in enum_items.items():
            if not items:
                continue
            uf_code = fields[source][0]
            persist_enum_options(conn, "new_instalator", sm_tid, uf_code, source, items)
        print("[done] Enum options updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
