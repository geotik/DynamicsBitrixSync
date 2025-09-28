from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Dict, List, Tuple

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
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

def _norm_label(s: str | None) -> str:
    if s is None:
        return ""
    return "".join(ch for ch in s.strip().lower() if ch not in "\t\n\r").replace("  ", " ")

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


def ensure_application_fields(bx: BitrixClient, type_map: Dict[str, int], *, debug_enums: bool = False) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
    app_tid = type_map.get("new_dostpdogpsguardian")
    if not app_tid:
        raise RuntimeError("Application SPA (new_dostpdogpsguardian) is missing; ensure SPA types first.")
    entity_id = f"CRM_{app_tid}"

    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw)]
    def _fname(d: dict) -> str | None:
        return d.get("fieldName") or d.get("name") or d.get("FIELD_NAME") or d.get("NAME")
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_string(code: str, label: str, source: str):
        uf = f"UF_CRM_{app_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding Application field {uf} ({label})")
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

    def add_date(code: str, label: str, source: str):
        uf = f"UF_CRM_{app_tid}_{code}"
        fields[source] = (uf, "date")
        if uf in have:
            return
        print(f"[setup] Adding Application date field {uf} ({label})")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf,
                    "userTypeId": "date",
                    "multiple": "N",
                    "editFormLabel": {"en": label},
                },
            },
        )

    def add_datetime(code: str, label: str, source: str):
        uf = f"UF_CRM_{app_tid}_{code}"
        fields[source] = (uf, "datetime")
        if uf in have:
            return
        print(f"[setup] Adding Application datetime field {uf} ({label})")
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

    def add_crm(code: str, label: str, source: str, entity_types: List[str]):
        uf = f"UF_CRM_{app_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding Application relation field {uf} ({label}) -> {entity_types}")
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

    # Old CRM fields (ID, timestamps, user names)
    # Keep naming consistent with global setup: OLD_ID/OLD_CREATEDON/OLD_MODIFIEDON/OLD_CREATEDBY_NAME/OLD_MODIFIEDBY_NAME
    add_string("OLD_ID", "Old CRM ID", "id")
    add_datetime("OLD_CREATEDON", "Old CRM Created On", "createdon")
    add_datetime("OLD_MODIFIEDON", "Old CRM Modified On", "modifiedon")
    add_string("OLD_CREATEDBY_NAME", "Old CRM Created By (name)", "createdby")
    add_string("OLD_MODIFIEDBY_NAME", "Old CRM Modified By (name)", "modifiedby")

    # Strings
    add_string("APPNAME", "appname", "new_aplikacjanumernazwa2")
    add_string("NAME", "name", "new_name")

    # Relation (Company)
    add_crm("CLIENT", "client", "new_uytkownikaid", ["COMPANY"])  # Company

    # Date
    add_date("EXPIREDATE", "expiredate", "new_expiredate")
    # Next invoice/payment date (new_datanastpnejfaktury)
    add_date("NEXTINVOICE", "nextinvoicedate", "new_datanastpnejfaktury")

    # Enumerations
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}

    # statecode (Active/Inactive)
    st_uf = f"UF_CRM_{app_tid}_STATECODE"
    fields["statecode"] = (st_uf, "enumeration")
    st_values = [(0, "Active"), (1, "Inactive")]
    if st_uf not in have:
        print(f"[setup] Adding Application enum field {st_uf} (statecode)")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": st_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "statecode"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(st_values)
                    ],
                },
            },
        )

    # server
    srv_uf = f"UF_CRM_{app_tid}_SERVER"
    fields["new_serwer"] = (srv_uf, "enumeration")
    srv_values = [
        (100000008, "New GPS GUARDIAN"),
        (100000005, "Test"),
        (100000009, "Wialon"),
        (100000000, "Track1.gpsguardian.pl"),
        (100000002, "Track2.gpsguardian.pl"),
        (100000007, "TIMS"),
        (100000006, "CREM"),
    ]
    if srv_uf not in have:
        print(f"[setup] Adding Application enum field {srv_uf} (server)")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": srv_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "server"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(srv_values)
                    ],
                },
            },
        )

    # maps
    maps_uf = f"UF_CRM_{app_tid}_MAPS"
    fields["new_rodzajmap"] = (maps_uf, "enumeration")
    maps_values = [
        (100000000, "OSM"),
        (100000001, "Here"),
        (100000002, "Google Maps"),
        (100000003, "Emapa"),
    ]
    if maps_uf not in have:
        print(f"[setup] Adding Application enum field {maps_uf} (maps)")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": maps_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "maps"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(maps_values)
                    ],
                },
            },
        )

    # migratedto
    mig_uf = f"UF_CRM_{app_tid}_MIGRATEDTO"
    fields["new_migracja_do"] = (mig_uf, "enumeration")
    mig_values = [
        (100000000, "New Teagle"),
        (100000001, "New GPS Guardian"),
    ]
    if mig_uf not in have:
        print(f"[setup] Adding Application enum field {mig_uf} (migratedto)")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": mig_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "migratedto"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(mig_values)
                    ],
                },
            },
        )

    # archivelength
    arch_uf = f"UF_CRM_{app_tid}_ARCHIVELENGTH"
    fields["new_archiwumdanych"] = (arch_uf, "enumeration")
    arch_values = [
        (100000000, "No archive"),
        (100000001, "1 month, 6 months reports"),
        (100000003, "3 months, 12 months reports"),
        (100000006, "6 months, 18 months reports"),
        (100000012, "12 months, 24 months reports"),
        (100000024, "24 months, 36 months reports"),
        (100000004, "Contract length"),
        (100000002, "Unlimited"),
    ]
    if arch_uf not in have:
        print(f"[setup] Adding Application enum field {arch_uf} (archivelength)")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": arch_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "archivelength"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(arch_values)
                    ],
                },
            },
        )

    # collect enum IDs (robust label matching)
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}
    raw2 = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    fields2 = [f for f in flatten_fields(raw2)]
    def _get_opts(fd: dict) -> List[dict]:
        for key in ("enum", "ENUM", "enums", "ENUMS", "items", "LIST"):
            v = fd.get(key)
            if isinstance(v, list):
                return [o for o in v if isinstance(o, dict)]
        return []
    by_name = {_fname(f): f for f in fields2 if isinstance(f, dict) and _fname(f)}

    def _load_opts_via_get(fd: dict, uf_code: str) -> List[dict]:
        fid = _get_field_id(fd)
        if fid is None:
            try:
                raw_all = bx.call("userfieldconfig.list", {"moduleId": "crm"}) or []
            except Exception:
                raw_all = []
            all_fields = [x for x in flatten_fields(raw_all) if isinstance(x, dict)]
            for x in all_fields:
                name = _fname(x)
                if name == uf_code:
                    fid = _get_field_id(x)
                    if fid is not None:
                        break
            if fid is None:
                return []
        try:
            got = bx.call("userfieldconfig.get", {"id": int(fid), "moduleId": "crm"}) or {}
        except Exception:
            return []
        # shape: { result: { field: { enum: [...] } } }
        field = None
        if isinstance(got, dict):
            field = got.get("field") or (got.get("result") or {}).get("field")
        if not isinstance(field, dict):
            return []
        return _get_opts(field)
    values_map = {
        "statecode": st_values,
        "new_serwer": srv_values,
        "new_rodzajmap": maps_values,
        "new_migracja_do": mig_values,
        "new_archiwumdanych": arch_values,
    }
    for src, (uf_code, _t) in [
        ("statecode", (st_uf, "enumeration")),
        ("new_serwer", (srv_uf, "enumeration")),
        ("new_rodzajmap", (maps_uf, "enumeration")),
        ("new_migracja_do", (mig_uf, "enumeration")),
        ("new_archiwumdanych", (arch_uf, "enumeration")),
    ]:
        f = by_name.get(uf_code)
        if debug_enums:
            print(f"[debug] Enum field lookup for {src}: UF={uf_code}")
            if f is None:
                print("[debug]  -> field NOT FOUND in by_name")
            else:
                print("[debug]  -> field FOUND; keys:", sorted(list(k for k in f.keys())))
                # Attempt to extract common attributes
                print("[debug]  -> userTypeId:", f.get("userTypeId") or f.get("USER_TYPE_ID"))
                print("[debug]  -> multiple:", f.get("multiple") or f.get("isMultiple"))
                print("[debug]  -> entityId:", f.get("entityId") or f.get("ENTITY_ID"))
                # Dump option samples with recognized key variants
                opts_dbg = _get_opts(f)
                print(f"[debug]  -> options count: {len(opts_dbg)}")
                for i, o in enumerate(opts_dbg[:5]):
                    keys = sorted(o.keys())
                    oid = o.get("id") or o.get("ID")
                    oval = o.get("value") or o.get("VALUE")
                    print(f"[debug]     opt[{i}]: id={oid} value={oval} keys={keys}")
        mapped: List[Tuple[int, str, int]] = []
        if f:
            opts = _get_opts(f)
            # Fallback: list does not include options → fetch via userfieldconfig.get
            if not opts:
                if debug_enums:
                    print("[debug]  -> no options in list; fetching via userfieldconfig.get ...")
                opts = _load_opts_via_get(f, uf_code)
            # Build both exact and normalized label maps to improve matching
            label_to_id = {}
            for o in opts:
                if o.get("id") is None:
                    continue
                val = str(o.get("value") or o.get("VALUE") or "")
                oid = int(o.get("id") or o.get("ID"))
                label_to_id[val] = oid
                label_to_id[_norm_label(val)] = oid
            for crm_val, label in values_map[src]:
                bid = label_to_id.get(label) or label_to_id.get(_norm_label(label))
                # Fallback: some portals may have numeric labels copied from CRM
                if bid is None:
                    bid = label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
                if bid is not None:
                    mapped.append((crm_val, label, bid))
        enum_items[src] = mapped

    return fields, enum_items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Application (new_dostpdogpsguardian) fields and update DB mappings")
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

    print("[step] Ensuring SPA types (incl. Application)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    # Merge DB cached ids (Application known id=30)
    try:
        rows = conn.execute("SELECT logical, type_id FROM bitrix_types").fetchall()
        for logical, tid in rows:
            if logical and tid and logical not in spa_types:
                spa_types[logical] = int(tid)
    except Exception:
        pass

    if not spa_types.get("new_dostpdogpsguardian"):
        print("[error] Application SPA missing; aborting.")
        return 3

    print("[step] Ensuring Application fields/enums...")
    fields, enum_items = ensure_application_fields(bx, spa_types, debug_enums=args.debug_enums)
    print(f"[done] Application fields: {fields}")

    print("[step] Updating DB field mappings for Application...")
    app_tid = int(spa_types.get("new_dostpdogpsguardian"))
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_dostpdogpsguardian",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=app_tid,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    # Ensure mappings are persisted even if no enum options are written
    conn.commit()
    print("[done] DB mappings updated.")

    if enum_items:
        print("[step] Persisting enum options for Application...")
        for source, items in enum_items.items():
            if not items:
                continue
            uf_code = fields[source][0]
            persist_enum_options(conn, "new_dostpdogpsguardian", app_tid, uf_code, source, items)
        print("[done] Enum options updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
