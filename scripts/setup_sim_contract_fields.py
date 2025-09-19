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


def ensure_sim_fields(bx: BitrixClient, type_map: Dict[str, int], *, debug_enums: bool = False) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
    """Create fields for SIM Contract (new_umowasimabonament)."""
    sim_tid = type_map.get("new_umowasimabonament")
    if not sim_tid:
        raise RuntimeError("SIM Contract SPA (new_umowasimabonament) missing; ensure SPA types first.")
    entity_id = f"CRM_{sim_tid}"

    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw)]
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_string(code: str, label: str, source: str):
        uf = f"UF_CRM_{sim_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding SIM field {uf} ({label})")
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

    def add_crm(code: str, label: str, source: str, entity_types: List[str]):
        uf = f"UF_CRM_{sim_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding SIM relation field {uf} ({label}) -> {entity_types}")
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

    # Strings
    add_string("MSISDN", "msisdn", "new_msisdn")
    add_string("PUK", "puk", "new_puk")
    add_string("PIN", "pin", "new_pin")
    add_string("ADDITIONALINFO", "additionalinfo", "new_informacje_dodatkowe")
    add_string("SIMSERIALNUMBER", "simserialnumber", "new_numerseryjnykarty")

    # Relations
    add_crm("USEDBYCOMPANY", "usedbycompany", "new_zkimjestumowaid", ["COMPANY"])  # Company
    device_tid = type_map.get("new_urzdzenie")
    if device_tid:
        add_crm("INDEVICE", "indevice", "new_gdziezainstid", [f"DYNAMIC_{device_tid}"])

    # Enumerations
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}

    # statecode 0/1 like Device/Incident
    state_uf = f"UF_CRM_{sim_tid}_STATECODE"
    fields["statecode"] = (state_uf, "enumeration")
    state_values = [(0, "Active"), (1, "Inactive")]
    if state_uf not in have:
        print(f"[setup] Adding SIM enum field {state_uf} (statecode)")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": state_uf,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": "statecode"},
                        "enum": [
                            {"value": label, "def": "N", "sort": (i + 1) * 100}
                            for i, (_v, label) in enumerate(state_values)
                        ],
                    },
                },
            )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {state_uf}")
            else:
                raise

    # typeofservice
    tos_uf = f"UF_CRM_{sim_tid}_TYPEOFSERVICE"
    fields["new_rodzajpakietu"] = (tos_uf, "enumeration")
    tos_values = [
        (100000016, "TeleBazaT-matic"),
        (100000018, "10mb EU+3+Balkan+RUS+TUR+BEL+UKR"),
        (100000019, "5mb EU+3+Balkan+RUS+TUR+BEL+UKR"),
        (100000008, "PakietKwotowy"),
        (100000009, "Pakietnakonto"),
        (100000015, "Roam1MBEuropaWspółdzielony"),
        (100000011, "Roam1MBUEwspółdzielony"),
        (100000010, "Roam1MBŚwiatwspółdzielony"),
        (100000012, "Roam2MBEuropawspółdzielony"),
        (100000013, "Roam2MBUEwspółdzielony"),
        (100000014, "Roam5MBUEwspółdzielony"),
        (100000000, "Tele Baza"),
        (100000002, "Tele Unlimited + Tani Roaming"),
        (100000006, "Tele Baza + Tani Roaming"),
        (100000001, "Tele Głos"),
        (100000004, "Global-All"),
        (100000007, "EU 5MB"),
        (100000003, "Głosowa"),
        (100000005, "admin 1 zł"),
        (100000017, "Roam10MBEuropaWspółdzielony"),
    ]
    if tos_uf not in have:
        print(f"[setup] Adding SIM enum field {tos_uf} (typeofservice)")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": tos_uf,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": "typeofservice"},
                        "enum": [
                            {"value": label, "def": "N", "sort": (i + 1) * 100}
                            for i, (_v, label) in enumerate(tos_values)
                        ],
                    },
                },
            )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {tos_uf}")
            else:
                raise

    # roaming
    roam_uf = f"UF_CRM_{sim_tid}_ROAMING"
    fields["new_roaming2"] = (roam_uf, "enumeration")
    roam_values = [
        (3, "n/d"),
        (1, "Aktywny"),
        (2, "Nieaktywny"),
    ]
    if roam_uf not in have:
        print(f"[setup] Adding SIM enum field {roam_uf} (roaming)")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": roam_uf,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": "roaming"},
                        "enum": [
                            {"value": label, "def": "N", "sort": (i + 1) * 100}
                            for i, (_v, label) in enumerate(roam_values)
                        ],
                    },
                },
            )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {roam_uf}")
            else:
                raise

    # operator
    oper_uf = f"UF_CRM_{sim_tid}_OPERATOR"
    fields["new_operatorgsm"] = (oper_uf, "enumeration")
    oper_values = [
        (100000004, "Tele2 - Paoli"),
        (100000003, "T-mobile"),
        (1, "Play - P4"),
        (100000002, "Tele2"),
        (100000001, "Telit"),
        (2, "Orange"),
        (3, "Plus"),
        (4, "ERA GSM"),
        (100000000, "Ryszard Grzankowski"),
    ]
    if oper_uf not in have:
        print(f"[setup] Adding SIM enum field {oper_uf} (operator)")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": oper_uf,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": "operator"},
                        "enum": [
                            {"value": label, "def": "N", "sort": (i + 1) * 100}
                            for i, (_v, label) in enumerate(oper_values)
                        ],
                    },
                },
            )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {oper_uf}")
            else:
                raise

    # collect enum IDs
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}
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
                # When client unwraps result to a list, we lose "next"; advance by page size heuristic
                next_token = None
            else:
                items = []
                next_token = None

            if not items:
                break
            all_items.extend(items)

            # Advance pagination
            if next_token is not None:
                try:
                    start = int(next_token)
                    continue
                except Exception:
                    pass
            # Fallback: increment by items per page when "next" not provided
            start = start + len(items)

            # Heuristic stop: if no growth detected, break to avoid loop
            if len(all_items) >= 10000:  # safety
                break
        return all_items

    fields3 = list_all_userfields(entity_id)
    if debug_enums:
        print(f"[debug] SIM userfieldconfig.list entity {entity_id}: fetched {len(fields3)} fields (with pagination)")
    by_name = {_fname(f): f for f in fields3 if isinstance(f, dict) and _fname(f)}

    def _find_field_by_name(uf_code: str) -> dict | None:
        # Search in current list first
        f = by_name.get(uf_code)
        if f:
            return f
        # Fallback: global list without entityId, with pagination
        all_fields = list_all_userfields(None)
        for x in all_fields:
            name = _fname(x)
            if name == uf_code:
                return x
        return None
    def _load_opts_via_get(fd: dict, uf_code: str) -> List[dict]:
        fid = _get_field_id(fd)
        if fid is None:
            # Fallback: try listing all and locate by UF name to get id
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
        field = None
        if isinstance(got, dict):
            field = got.get("field") or (got.get("result") or {}).get("field")
        if not isinstance(field, dict):
            return []
        return _get_opts(field)
    for src, (uf_code, _t) in [
        ("statecode", (state_uf, "enumeration")),
        ("new_rodzajpakietu", (tos_uf, "enumeration")),
        ("new_roaming2", (roam_uf, "enumeration")),
        ("new_operatorgsm", (oper_uf, "enumeration")),
    ]:
        f = _find_field_by_name(uf_code)
        if not f:
            if debug_enums:
                print(f"[debug] SIM enum field {src} UF={uf_code} not found in list (even global)")
            enum_items[src] = []
            continue
        if debug_enums:
            print(f"[debug] SIM enum field {src} UF={uf_code} found; keys={sorted(f.keys())}")
        opts = _get_opts(f)
        if not opts:
            if debug_enums:
                print("[debug]  -> no options in list; fetching via userfieldconfig.get ...")
            opts = _load_opts_via_get(f, uf_code)
        label_to_id = {}
        for o in opts:
            if o.get("id") is None:
                continue
            val = str(o.get("value") or o.get("VALUE") or "")
            oid = int(o.get("id") or o.get("ID"))
            label_to_id[val] = oid
            label_to_id[_norm_label(val)] = oid
        values = {
            "statecode": [(0, "Active"), (1, "Inactive")],
            "new_rodzajpakietu": [
                (100000016, "TeleBazaT-matic"),
                (100000018, "10mb EU+3+Balkan+RUS+TUR+BEL+UKR"),
                (100000019, "5mb EU+3+Balkan+RUS+TUR+BEL+UKR"),
                (100000008, "PakietKwotowy"),
                (100000009, "Pakietnakonto"),
                (100000015, "Roam1MBEuropaWspółdzielony"),
                (100000011, "Roam1MBUEwspółdzielony"),
                (100000010, "Roam1MBŚwiatwspółdzielony"),
                (100000012, "Roam2MBEuropawspółdzielony"),
                (100000013, "Roam2MBUEwspółdzielony"),
                (100000014, "Roam5MBUEwspółdzielony"),
                (100000000, "Tele Baza"),
                (100000002, "Tele Unlimited + Tani Roaming"),
                (100000006, "Tele Baza + Tani Roaming"),
                (100000001, "Tele Głos"),
                (100000004, "Global-All"),
                (100000007, "EU 5MB"),
                (100000003, "Głosowa"),
                (100000005, "admin 1 zł"),
                (100000017, "Roam10MBEuropaWspółdzielony"),
            ],
            "new_roaming2": [(3, "n/d"), (1, "Aktywny"), (2, "Nieaktywny")],
            "new_operatorgsm": [
                (100000004, "Tele2 - Paoli"),
                (100000003, "T-mobile"),
                (1, "Play - P4"),
                (100000002, "Tele2"),
                (100000001, "Telit"),
                (2, "Orange"),
                (3, "Plus"),
                (4, "ERA GSM"),
                (100000000, "Ryszard Grzankowski"),
            ],
        }[src]
        mapped: List[Tuple[int, str, int]] = []
        for crm_val, label in values:
            bid = label_to_id.get(label) or label_to_id.get(_norm_label(label)) or label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
            if bid is not None:
                mapped.append((crm_val, label, bid))
        # Fallback: if label matching failed or incomplete, pair by option order (sort asc)
        if len(mapped) < len(values) and opts:
            if debug_enums:
                print(f"[debug]  -> fallback zip-by-order for {src} ({len(mapped)}/{len(values)} matched)")
            try:
                opts_sorted = sorted(
                    [o for o in opts if o.get("id") is not None],
                    key=lambda o: int(o.get("sort") or o.get("SORT") or 0),
                )
            except Exception:
                opts_sorted = [o for o in opts if o.get("id") is not None]
            n = min(len(values), len(opts_sorted))
            mapped = []
            for i in range(n):
                crm_val, label = values[i]
                oid = int(opts_sorted[i].get("id") or opts_sorted[i].get("ID"))
                mapped.append((crm_val, label, oid))
        enum_items[src] = mapped

    return fields, enum_items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure SIM Contract (new_umowasimabonament) fields and update DB mappings")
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

    print("[step] Ensuring SPA types (incl. SIM/Device)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    # Merge DB cached type ids (SIM type_id=38, etc.)
    try:
        rows = conn.execute("SELECT logical, type_id FROM bitrix_types").fetchall()
        for logical, tid in rows:
            if logical and tid and logical not in spa_types:
                spa_types[logical] = int(tid)
    except Exception:
        pass

    if not spa_types.get("new_umowasimabonament"):
        print("[error] SIM Contract SPA missing; aborting.")
        return 3

    print("[step] Ensuring SIM fields and enums...")
    fields, enum_items = ensure_sim_fields(bx, spa_types, debug_enums=args.debug_enums)
    print(f"[done] SIM fields: {fields}")

    print("[step] Updating DB field mappings for SIM...")
    sim_tid = int(spa_types.get("new_umowasimabonament"))
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_umowasimabonament",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=sim_tid,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    # Persist mappings even if no enum options are saved
    conn.commit()
    print("[done] DB mappings updated.")

    if enum_items:
        print("[step] Persisting SIM enum options...")
        for source, items in enum_items.items():
            if not items:
                continue
            uf_code = fields[source][0]
            persist_enum_options(conn, "new_umowasimabonament", sim_tid, uf_code, source, items)
        print("[done] Enum options updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
