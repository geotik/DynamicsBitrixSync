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


def ensure_service_order_fields(bx: BitrixClient, type_map: Dict[str, int], *, debug_enums: bool = False) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
    so_tid = type_map.get("new_zlecenieserwisowe")
    if not so_tid:
        raise RuntimeError("Service Order SPA (new_zlecenieserwisowe) is missing; ensure SPA types first.")
    entity_id = f"CRM_{so_tid}"

    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw)]
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_string(code: str, label: str, source: str):
        uf = f"UF_CRM_{so_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding ServiceOrder field {uf} ({label})")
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

    def add_bool(code: str, label: str, source: str):
        uf = f"UF_CRM_{so_tid}_{code}"
        fields[source] = (uf, "boolean")
        if uf in have:
            return
        print(f"[setup] Adding ServiceOrder boolean field {uf} ({label})")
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

    def add_money(code: str, label: str, source: str):
        uf = f"UF_CRM_{so_tid}_{code}"
        fields[source] = (uf, "money")
        if uf in have:
            return
        print(f"[setup] Adding ServiceOrder money field {uf} ({label})")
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

    def add_date(code: str, label: str, source: str):
        uf = f"UF_CRM_{so_tid}_{code}"
        fields[source] = (uf, "datetime")
        if uf in have:
            return
        print(f"[setup] Adding ServiceOrder date field {uf} ({label})")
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

    def add_crm(code: str, label: str, source: str, entity_types: List[str]):
        uf = f"UF_CRM_{so_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding ServiceOrder relation field {uf} ({label}) -> {entity_types}")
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

    def add_user(code: str, label: str, source: str):
        uf = f"UF_CRM_{so_tid}_{code}"
        fields[source] = (uf, "employee")
        if uf in have:
            return
        print(f"[setup] Adding ServiceOrder user field {uf} ({label})")
        try:
            bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf,
                    "userTypeId": "employee",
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

    # Relations
    add_crm("CLIENT", "client", "new_zleceniodawcaid", ["COMPANY"])  # Company
    device_tid = type_map.get("new_urzdzenie")
    if device_tid:
        add_crm("DEVICE", "device", "new_urzdzenieid", [f"DYNAMIC_{device_tid}"])
    vehicle_tid = type_map.get("new_pojazdobiekt")
    if vehicle_tid:
        add_crm("UNIT", "unit", "new_pojazdid", [f"DYNAMIC_{vehicle_tid}"])
    add_crm("CONTACT", "contact", "new_osobakontaktowaid", ["CONTACT"])  # Contact

    # Strings
    add_string("NAME", "name", "new_name")
    add_string("SERVICESCOPE", "servicescope", "new_zakresserwisu")
    add_string("ADDRESS_STREET", "address_street", "new_ulica")
    add_string("ADDRESS_NAME", "address_name", "new_nazwaadresu")
    add_string("ADDRESS_CITY", "address_city", "new_miejscowo")
    add_string("ADDRESS_POSTALCODE", "address_postalcode", "new_kodpocztowy")
    add_string("SERVICECOMPLETIONDESCRIPTION", "servicecompletiondescription", "new_opisinstalacjiodserwisu")
    add_string("INVOICEIDENTIFIERFORCLIENT", "invoiceidentifierforclient", "new_nrfakturydlazleceniodawcy")
    add_string("INVOICEIDENTIFIERFORSERVICEMAN", "invoiceidentifierforserviceman", "new_nrfakturyrozliczeniowej")
    add_string("DOCUMENT", "document", "new_dokument")

    # Booleans
    add_bool("SHOULDNOTIFYCLIENT", "shouldnotifyclient", "new_czywysainfoowystawieniuzlecenia")
    add_bool("SETTLEDWITHSERVICEMAN", "settledwithserviceman", "new_rozliczonazinstalatorem")
    add_bool("ORIGINALSENTBACK", "originalsentback", "new_oryginaodesany")
    add_bool("CONTAINSPHOTOS", "containsphotos", "new_dokumentacjazdjciowa")

    # User references
    add_user("APPROVER", "approver", "new_zatwierdzilid")
    add_user("SERVICECOMPLETIONAPPROVER", "servicecompletionapprover", "new_odbiorpracid")

    # Dates
    add_date("DEADLINE", "deadline", "new_planowanyterminrealziacjido")
    add_date("PLANNEDDATE", "planneddate", "new_planowanyterminrealizacji")
    add_date("SERVICECOMPLETIONDATE", "servicecompletiondate", "new_dataodbioruzleceniaserwisowego")

    # Money
    add_money("COST", "cost", "new_koszt_zlecenia_netto_liczba")
    add_money("PRICE", "price", "new_cenazlecenia")

    # Enumerations
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}

    # statecode
    st_uf = f"UF_CRM_{so_tid}_STATECODE"
    fields["statecode"] = (st_uf, "enumeration")
    st_values = [(0, "Active"), (1, "Inactive")]
    if st_uf not in have:
        print(f"[setup] Adding ServiceOrder enum field {st_uf} (statecode)")
        try:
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
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {st_uf}")
            else:
                raise

    # typeofservice
    tos_uf = f"UF_CRM_{so_tid}_TYPEOFSERVICE"
    fields["new_rodzajserwisu"] = (tos_uf, "enumeration")
    tos_values = [
        (100000000, "Repair"),
        (100000001, "Installation"),
        (100000004, "Switch"),
        (100000002, "Removal"),
        (100000003, "Other"),
    ]
    if tos_uf not in have:
        print(f"[setup] Adding ServiceOrder enum field {tos_uf} (typeofservice)")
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

    # Capture enum IDs with pagination and get fallback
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

    def _load_opts_via_get(fd: dict, uf_code: str) -> List[dict]:
        fid = _get_field_id(fd)
        if fid is None:
            all_fields = list_all_userfields(None)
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

    for src, (uf_code, _t), values in [
        ("statecode", (st_uf, "enumeration"), st_values),
        ("new_rodzajserwisu", (tos_uf, "enumeration"), tos_values),
    ]:
        fields_full = list_all_userfields(entity_id)
        if debug_enums:
            print(f"[debug] ServiceOrder userfieldconfig.list entity {entity_id}: fetched {len(fields_full)} fields (with pagination)")
        f = None
        for fd in fields_full:
            if _fname(fd) == uf_code:
                f = fd
                break
        if f is None:
            all_fields = list_all_userfields(None)
            for fd in all_fields:
                if _fname(fd) == uf_code:
                    f = fd
                    break
        mapped: List[Tuple[int, str, int]] = []
        if f:
            if debug_enums:
                print(f"[debug] ServiceOrder enum field {src} UF={uf_code} found; keys={sorted(f.keys())}")
            opts = _get_opts(f)
            if not opts:
                if debug_enums:
                    print("[debug]  -> no options in list; fetching via userfieldconfig.get ...")
                opts = _load_opts_via_get(f, uf_code)
            label_to_id: Dict[str, int] = {}
            for o in opts:
                if o.get("id") is None:
                    continue
                val = str(o.get("value") or o.get("VALUE") or "")
                oid = int(o.get("id") or o.get("ID"))
                label_to_id[val] = oid
                label_to_id[_norm_label(val)] = oid
            for crm_val, label in values:
                bid = label_to_id.get(label) or label_to_id.get(_norm_label(label)) or label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
                if bid is not None:
                    mapped.append((crm_val, label, bid))
            if len(mapped) < len(values) and opts:
                try:
                    opts_sorted = sorted(
                        [o for o in opts if o.get("id") is not None],
                        key=lambda o: int(o.get("sort") or o.get("SORT") or 0),
                    )
                except Exception:
                    opts_sorted = [o for o in opts if o.get("id") is not None]
                mapped = []
                n = min(len(values), len(opts_sorted))
                for i in range(n):
                    crm_val, lab = values[i]
                    oid = int(opts_sorted[i].get("id") or opts_sorted[i].get("ID"))
                    mapped.append((crm_val, lab, oid))
        enum_items[src] = mapped

    return fields, enum_items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Service Order (new_zlecenieserwisowe) fields and update DB mappings")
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

    print("[step] Ensuring SPA types (incl. Service Order)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    # Merge DB cached type ids
    try:
        rows = conn.execute("SELECT logical, type_id FROM bitrix_types").fetchall()
        for logical, tid in rows:
            if logical and tid and logical not in spa_types:
                spa_types[logical] = int(tid)
    except Exception:
        pass

    if not spa_types.get("new_zlecenieserwisowe"):
        print("[error] Service Order SPA missing; aborting.")
        return 3

    print("[step] Ensuring Service Order fields/enums...")
    fields, enum_items = ensure_service_order_fields(bx, spa_types, debug_enums=args.debug_enums)
    print(f"[done] Service Order fields: {fields}")

    print("[step] Updating DB field mappings for Service Order...")
    so_tid = int(spa_types.get("new_zlecenieserwisowe"))
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_zlecenieserwisowe",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=so_tid,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    # Persist mappings even if no enums captured
    conn.commit()
    print("[done] DB mappings updated.")

    if enum_items:
        print("[step] Persisting enum options for Service Order...")
        for source, items in enum_items.items():
            if not items:
                continue
            uf_code = fields[source][0]
            persist_enum_options(conn, "new_zlecenieserwisowe", so_tid, uf_code, source, items)
        print("[done] Enum options updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
