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


def ensure_vehicle_fields(bx: BitrixClient, type_map: Dict[str, int], *, debug_enums: bool = False) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
    veh_tid = type_map.get("new_pojazdobiekt")
    if not veh_tid:
        raise RuntimeError("Vehicle/Unit SPA (new_pojazdobiekt) is missing; ensure SPA types first.")
    entity_id = f"CRM_{veh_tid}"

    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw)]
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_string(code: str, label: str, source: str):
        uf = f"UF_CRM_{veh_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding Vehicle field {uf} ({label})")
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
        uf = f"UF_CRM_{veh_tid}_{code}"
        fields[source] = (uf, "boolean")
        if uf in have:
            return
        print(f"[setup] Adding Vehicle boolean field {uf} ({label})")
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

    def add_double(code: str, label: str, source: str):
        uf = f"UF_CRM_{veh_tid}_{code}"
        fields[source] = (uf, "double")
        if uf in have:
            return
        print(f"[setup] Adding Vehicle number field {uf} ({label})")
        try:
            bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf,
                    "userTypeId": "double",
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
        uf = f"UF_CRM_{veh_tid}_{code}"
        fields[source] = (uf, "date")
        if uf in have:
            return
        print(f"[setup] Adding Vehicle date field {uf} ({label})")
        try:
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
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Field already exists: {uf}")
            else:
                raise

    def add_crm(code: str, label: str, source: str, entity_types: List[str]):
        uf = f"UF_CRM_{veh_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding Vehicle relation field {uf} ({label}) -> {entity_types}")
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
    add_string("NAME", "name", "new_name")
    add_string("PLATENUMBER", "platenumber", "new_nrrejestracyjny")
    add_string("VIN", "vin", "new_vin")
    add_string("PRODUCTIONDATE", "productiondate", "new_rocznikid")
    add_string("TERMINATIONREASON", "terminationreason", "new_przyczynawypowiedzenia")
    add_string("ADDITIONALIDENTIFIER", "additionalidentifier", "new_nrbocznypojazdu")

    # Booleans
    for code, label, source in [
        ("ETOLL", "etoll", "new_fd_etoll"),
        ("GSMJAMMINGDETECTION", "gsmjammingdetection", "new_fd_wykrywanie_zagluszania_gsm"),
        ("GPSJAMMINGDETECTION", "gpsjammingdetection", "new_fd_wykrywanie_zagluszania_gps"),
        ("INTERMINATION", "intermination", "new_wtrakciewypowiedzenia"),
        ("SENTGEO", "sentgeo", "new_fd_sentgeo"),
        ("SCORING", "scoring", "new_scoring"),
        ("ROAMINGEU", "roamingeu", "new_euonline"),
        ("ROAMINGWORLD", "roamingworld", "new_wiatonline"),
        ("ROAMINGEUANDEAST", "roamingeuandeast", "new_roaming_europa_wschod"),
        ("ROAMINGEUPLUS", "roamingeuplus", "new_europaplusonline"),
        ("TYPEOFDRIVESWITCH", "typeofdriveswitch", "new_fd_przelacznik_prywatna_sluzbowa"),
        ("NOTIFICATIONSMS", "notificationsms", "new_fd_powiadomienia_sms"),
        ("TEMPERATUREMEASUREMENT", "temperaturemeasurement", "new_fd_pomiar_temperatury"),
        ("ROMINGPOLAND", "romingpoland", "new_polskaonline"),
        ("FLOATCONNECTED", "floatconnected", "new_podpiciepodpywak"),
        ("CANCONNECTED", "canconnected", "new_podczeniedokomputera"),
        ("FUELPLUG", "fuelplug", "new_fd_rozwiazania_kontroli_paliwa"),
        ("IGNITIONBLOCK", "ignitionblock", "new_fd_zdalna_blokada_zaplonu"),
        ("TWOWAYCOMMUNICATION", "twowaycommunication", "new_fd_dwustronna_komunikacja"),
        ("TOWINGDETECTION", "towingdetection", "new_fd_detekcja_odholowania"),
        ("FREQUENTPOSITIONUPDATE", "frequentpositionupdate", "new_aktualizacja1minuty"),
    ]:
        add_bool(code, label, source)

    # Numbers
    add_double("TANKCAPACITY2", "tankcapacity2", "new_tank2capacity")
    add_double("TANKCAPACITY1", "tankcapacity1", "new_pojemnoscbaku")

    # Dates
    add_date("RESENDDATE", "resenddate", "new_terminodeslaniaurzadzenia")
    add_date("TERMINATIONDATE", "terminationdate", "new_datawypowiedzenia")

    # Relations
    # Service Contract (best guess: prefer new_umowasimabonament else new_umowamonitoring if present)
    svc_tid = type_map.get("new_umowasimabonament") or type_map.get("new_umowamonitoring")
    if svc_tid:
        add_crm("SERVICECONTRACT", "servicecontract", "new_umowaid", [f"DYNAMIC_{svc_tid}"])
    model_tid = type_map.get("new_model")
    if model_tid:
        add_crm("MODEL", "model", "new_modelid", [f"DYNAMIC_{model_tid}"])
    manu_tid = type_map.get("new_producentnew")
    if manu_tid:
        add_crm("MANUFACTURER", "manufacturer", "new_producentnewid", [f"DYNAMIC_{manu_tid}"])
    dev_tid = type_map.get("new_urzdzenie")
    if dev_tid:
        add_crm("DEVICE", "device", "new_centralkaid", [f"DYNAMIC_{dev_tid}"])

    # Enumerations
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}

    # statecode
    st_uf = f"UF_CRM_{veh_tid}_STATECODE"
    fields["statecode"] = (st_uf, "enumeration")
    st_values = [(0, "Active"), (1, "Inactive")]
    if st_uf not in have:
        print(f"[setup] Adding Vehicle enum field {st_uf} (statecode)")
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

    # fueltype
    ft_uf = f"UF_CRM_{veh_tid}_FUELTYPE"
    fields["new_rodzajpaliwa"] = (ft_uf, "enumeration")
    ft_values = [
        (1, "Diesel"),
        (2, "Petrol"),
        (3, "LPG"),
        (4, "CNG"),
        (5, "Unknown"),
    ]
    if ft_uf not in have:
        print(f"[setup] Adding Vehicle enum field {ft_uf} (fueltype)")
        try:
            bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": ft_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "fueltype"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(ft_values)
                    ],
                },
            },
        )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {ft_uf}")
            else:
                raise

    # datapacking
    dp_uf = f"UF_CRM_{veh_tid}_DATAPACKING"
    fields["new_paczkowaniedanych"] = (dp_uf, "enumeration")
    dp_values = [
        (100000000, "No"),
        (100000001, "5"),
        (100000002, "Unknown"),
    ]
    if dp_uf not in have:
        print(f"[setup] Adding Vehicle enum field {dp_uf} (datapacking)")
        try:
            bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": dp_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "datapacking"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(dp_values)
                    ],
                },
            },
        )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {dp_uf}")
            else:
                raise

    # voltage
    vol_uf = f"UF_CRM_{veh_tid}_VOLTAGE"
    fields["new_napicieinstalacji"] = (vol_uf, "enumeration")
    vol_values = [
        (1, "12V"),
        (2, "24V"),
        (3, "Unknown"),
    ]
    if vol_uf not in have:
        print(f"[setup] Adding Vehicle enum field {vol_uf} (voltage)")
        try:
            bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": vol_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "voltage"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(vol_values)
                    ],
                },
            },
        )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {vol_uf}")
            else:
                raise

    # fuelsensorinstalled
    fsi_uf = f"UF_CRM_{veh_tid}_FUELSENSORINSTALLED"
    fields["new_instalacjasondypaliwa"] = (fsi_uf, "enumeration")
    fsi_values = [
        (1, "No"),
        (2, "one tank"),
        (3, "2 tanks"),
    ]
    if fsi_uf not in have:
        print(f"[setup] Adding Vehicle enum field {fsi_uf} (fuelsensorinstalled)")
        try:
            bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": fsi_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "fuelsensorinstalled"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(fsi_values)
                    ],
                },
            },
        )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {fsi_uf}")
            else:
                raise

    # driveridentification
    did_uf = f"UF_CRM_{veh_tid}_DRIVERIDENTIFICATION"
    fields["new_fd_identyfikacja_kierowcy"] = (did_uf, "enumeration")
    did_values = [
        (100000000, "No"),
        (100000001, "RFID 125"),
        (100000002, "RFID 13.56"),
        (100000003, "Dallas"),
    ]
    if did_uf not in have:
        print(f"[setup] Adding Vehicle enum field {did_uf} (driveridentification)")
        try:
            bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": did_uf,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": "driveridentification"},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (_v, label) in enumerate(did_values)
                    ],
                },
            },
        )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {did_uf}")
            else:
                raise

    # digital sensors 1..3
    ds_values = [
        (100000000, "Plow"),
        (100000001, "Salt spreader"),
        (100000002, "Road washer"),
        (100000003, "Hood opening"),
        (100000004, "Back opening"),
        (100000005, "Wired temperature sensor"),
        (100000006, "Other"),
    ]
    for idx, src in [(1, "new_fd_czujniki_cyfrowe_1"), (2, "new_fd_czujniki_cyfrowe_2"), (3, "new_fd_czujniki_cyfrowe_3")]:
        uf = f"UF_CRM_{veh_tid}_DIGITALSENSOR{idx}"
        fields[src] = (uf, "enumeration")
        if uf not in have:
            print(f"[setup] Adding Vehicle enum field {uf} (digitalsensor{idx})")
            try:
                bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": f"digitalsensor{idx}"},
                        "enum": [
                            {"value": label, "def": "N", "sort": (i + 1) * 100}
                            for i, (_v, label) in enumerate(ds_values)
                        ],
                    },
                },
            )
            except BitrixError as e:
                if "already exists" in str(e).lower():
                    print(f"[info] Enum field already exists: {uf}")
                else:
                    raise

    # digitalsensorother
    add_string("DIGITALSENSOROTHER", "digitalsensorother", "new_fd_czujnik_cyfrowy_inny")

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
    enum_sources = [
        ("statecode", st_uf, st_values),
        ("new_rodzajpaliwa", ft_uf, ft_values),
        ("new_paczkowaniedanych", dp_uf, dp_values),
        ("new_napicieinstalacji", vol_uf, vol_values),
        ("new_instalacjasondypaliwa", fsi_uf, fsi_values),
        ("new_fd_identyfikacja_kierowcy", did_uf, did_values),
        ("new_fd_czujniki_cyfrowe_1", f"UF_CRM_{veh_tid}_DIGITALSENSOR1", ds_values),
        ("new_fd_czujniki_cyfrowe_2", f"UF_CRM_{veh_tid}_DIGITALSENSOR2", ds_values),
        ("new_fd_czujniki_cyfrowe_3", f"UF_CRM_{veh_tid}_DIGITALSENSOR3", ds_values),
    ]
    for src, uf_code, values in enum_sources:
        fields_full = list_all_userfields(entity_id)
        if debug_enums:
            print(f"[debug] Vehicle userfieldconfig.list entity {entity_id}: fetched {len(fields_full)} fields (with pagination)")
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
                print(f"[debug] Vehicle enum field {src} UF={uf_code} found; keys={sorted(f.keys())}")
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
    ap = argparse.ArgumentParser(description="Ensure Vehicle/Unit (new_pojazdobiekt) fields and update DB mappings")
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

    print("[step] Ensuring SPA types (incl. Vehicle/Device/Model/Manufacturer)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    # Merge DB cached ids
    try:
        rows = conn.execute("SELECT logical, type_id FROM bitrix_types").fetchall()
        for logical, tid in rows:
            if logical and tid and logical not in spa_types:
                spa_types[logical] = int(tid)
    except Exception:
        pass

    if not spa_types.get("new_pojazdobiekt"):
        print("[error] Vehicle/Unit SPA missing; aborting.")
        return 3

    print("[step] Ensuring Vehicle fields/enums...")
    fields, enum_items = ensure_vehicle_fields(bx, spa_types, debug_enums=args.debug_enums)
    print(f"[done] Vehicle fields: {fields}")

    print("[step] Updating DB field mappings for Vehicle...")
    veh_tid = int(spa_types.get("new_pojazdobiekt"))
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_pojazdobiekt",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=veh_tid,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    # Ensure persistence when there are no enum option updates
    conn.commit()
    print("[done] DB mappings updated.")

    if enum_items:
        print("[step] Persisting Vehicle enum options...")
        for source, items in enum_items.items():
            if not items:
                continue
            uf_code = fields[source][0]
            persist_enum_options(conn, "new_pojazdobiekt", veh_tid, uf_code, source, items)
        print("[done] Enum options updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
