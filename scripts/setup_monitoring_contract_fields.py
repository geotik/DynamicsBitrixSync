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
        sub = (
            payload.get("fields")
            or payload.get("items")
            or payload.get("result")
            or payload.get("userFields")
        )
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


def list_all_userfields(bx: BitrixClient, entity_id_param: str | None) -> List[dict]:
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


def ensure_monitoring_fields(
    bx: BitrixClient, type_map: Dict[str, int], *, debug_enums: bool = False
) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, List[Tuple[int, str, int]]]]:
    mon_tid = type_map.get("new_umowamonitoring")
    if not mon_tid:
        raise RuntimeError(
            "Monitoring Contract SPA (new_umowamonitoring) missing; ensure SPA types first."
        )
    entity_id = f"CRM_{mon_tid}"

    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw)]
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_string(code: str, label: str, source: str):
        uf = f"UF_CRM_{mon_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding Monitoring field {uf} ({label})")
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
        uf = f"UF_CRM_{mon_tid}_{code}"
        fields[source] = (uf, "money")
        if uf in have:
            return
        print(f"[setup] Adding Monitoring money field {uf} ({label})")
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
        uf = f"UF_CRM_{mon_tid}_{code}"
        fields[source] = (uf, "boolean")
        if uf in have:
            return
        print(f"[setup] Adding Monitoring boolean field {uf} ({label})")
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

    def add_date(code: str, label: str, source: str):
        uf = f"UF_CRM_{mon_tid}_{code}"
        fields[source] = (uf, "datetime")
        if uf in have:
            return
        print(f"[setup] Adding Monitoring date field {uf} ({label})")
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

    def add_integer(code: str, label: str, source: str):
        uf = f"UF_CRM_{mon_tid}_{code}"
        fields[source] = (uf, "integer")
        if uf in have:
            return
        print(f"[setup] Adding Monitoring integer field {uf} ({label})")
        try:
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf,
                        "userTypeId": "integer",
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
        uf = f"UF_CRM_{mon_tid}_{code}"
        fields[source] = (uf, "crm")
        if uf in have:
            return
        settings = build_crm_settings(entity_types)
        print(f"[setup] Adding Monitoring relation field {uf} ({label}) -> {entity_types}")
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

    # Fields per specification
    add_string("NAME", "Name", "new_name")

    # Monthly abo fields
    add_money("ABO_JAN", "Abo January", "new_abo_jan")
    add_money("ABO_FEB", "Abo February", "new_abo_feb")
    add_money("ABO_MAR", "Abo March", "new_abo_mar")
    add_money("ABO_APR", "Abo April", "new_abo_apr")
    add_money("ABO_MAY", "Abo May", "new_abo_may")
    add_money("ABO_JUN", "Abo June", "new_abo_jun")
    add_money("ABO_JUL", "Abo July", "new_abo_jul")
    add_money("ABO_AUG", "Abo August", "new_abo_aug")
    add_money("ABO_SEP", "Abo September", "new_abo_sept")
    add_money("ABO_OCT", "Abo October", "new_abo_oct")
    add_money("ABO_NOV", "Abo November", "new_abo_nov")
    add_money("ABO_DEC", "Abo December", "new_abo_dec")

    # Monthly lease fields (new_leas_*)
    add_money("LEAS_JAN", "Leas January", "new_leas_jan")
    add_money("LEAS_FEB", "Leas February", "new_leas_feb")
    add_money("LEAS_MAR", "Leas March", "new_leas_mar")
    add_money("LEAS_APR", "Leas April", "new_leas_apr")
    add_money("LEAS_MAY", "Leas May", "new_leas_may")
    add_money("LEAS_JUN", "Leas June", "new_leas_jun")
    add_money("LEAS_JUL", "Leas July", "new_leas_jul")
    add_money("LEAS_AUG", "Leas August", "new_leas_aug")
    add_money("LEAS_SEPT", "Leas September", "new_leas_sept")
    add_money("LEAS_OCT", "Leas October", "new_leas_oct")
    add_money("LEAS_NOV", "Leas November", "new_leas_nov")
    add_money("LEAS_DEC", "Leas December", "new_leas_dec")

    # Enumeration: statecode 0/1
    enum_items: Dict[str, List[Tuple[int, str, int]]] = {}
    st_uf = f"UF_CRM_{mon_tid}_STATECODE"
    fields["statecode"] = (st_uf, "enumeration")
    st_values = [(0, "Active"), (1, "Inactive")]
    if st_uf not in have:
        print(f"[setup] Adding Monitoring enum field {st_uf} (statecode)")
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

    # Capture enum IDs with pagination and get fallback
    fields_full = list_all_userfields(bx, entity_id)
    if debug_enums:
        print(
            f"[debug] Monitoring userfieldconfig.list entity {entity_id}: fetched {len(fields_full)} fields (with pagination)"
        )
    f = None
    for fd in fields_full:
        if _fname(fd) == st_uf:
            f = fd
            break
    if f is None:
        all_fields = list_all_userfields(bx, None)
        for fd in all_fields:
            if _fname(fd) == st_uf:
                f = fd
                break
    mapped: List[Tuple[int, str, int]] = []
    if f:
        opts = _get_opts(f)
        if not opts:
            # fetch via get
            fid = _get_field_id(f)
            if fid is not None:
                try:
                    got = bx.call("userfieldconfig.get", {"id": int(fid), "moduleId": "crm"}) or {}
                    field = got.get("field") or (got.get("result") or {}).get("field")
                    if isinstance(field, dict):
                        opts = _get_opts(field)
                except Exception:
                    pass
        label_to_id: Dict[str, int] = {}
        for o in opts:
            if o.get("id") is None:
                continue
            val = str(o.get("value") or o.get("VALUE") or "")
            oid = int(o.get("id") or o.get("ID"))
            label_to_id[val] = oid
            label_to_id[_norm_label(val)] = oid
        for crm_val, label in st_values:
            bid = label_to_id.get(label) or label_to_id.get(_norm_label(label)) or label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
            if bid is not None:
                mapped.append((crm_val, label, bid))
        if len(mapped) < len(st_values) and opts:
            try:
                opts_sorted = sorted(
                    [o for o in opts if o.get("id") is not None],
                    key=lambda o: int(o.get("sort") or o.get("SORT") or 0),
                )
            except Exception:
                opts_sorted = [o for o in opts if o.get("id") is not None]
            mapped = []
            n = min(len(st_values), len(opts_sorted))
            for i in range(n):
                crm_val, lab = st_values[i]
                oid = int(opts_sorted[i].get("id") or opts_sorted[i].get("ID"))
                mapped.append((crm_val, lab, oid))
    enum_items["statecode"] = mapped

    # -------- Additional fields from spec --------
    # Booleans
    add_bool("CONTRACTSENTBACK", "Contract sent back", "new_umowaodesana")
    add_bool("CONTRACTSCANBACK", "Contract scan sent back", "new_skanodesany")
    add_bool("INDEFINITEAFTEREXPIRE", "Indefinite period after expiring", "new_przechodzinaczasnieokreslony")
    add_bool("AUTOMATICINVOICING", "Automatic invoicing", "new_automatyczne_faktury")
    add_bool("ANNEXSENTBACK", "Annex sent back", "new_aneks_odeslany")
    add_bool("INDEXINGANNEXSENTBACK", "Indexing annex sent back", "new_aneks_indeksacyjny_odeslany")

    # Strings
    add_string("TIMSNR", "TIMS number", "new_timsnr")

    # Dates
    add_date("PAYMENTDEADLINE", "Payment deadline", "new_terminplatnosci")
    add_date("CONTRACTSTART", "Start of contract", "new_pocztekumowyzklientem")
    add_date("NEXTPAYMENT", "Next payment", "new_nastepnaplatnosc")
    add_date("CONTRACTEND", "End of contract", "new_data_zakonczenia_umowy")
    add_date("INDEXINGANNEXDATE", "Indexing annex", "new_data_aneksu_indeksacyjnego")
    add_date("ETOLLANEXDATE", "Etoll annex", "new_data_aneksu_etoll")

    # Money
    add_money("DEPOSIT", "Deposit", "new_kaucja")
    add_money("RENTALFEE", "Rental fee", "new_czynsznajmu")
    add_money("PRICEPEROBJECTNET", "Price per object (netto)", "new_kosztodobiektunetto")

    # Integer
    add_integer("OBJECTSCOUNT", "Number of objects", "new_iloobiektw")

    # Relations
    add_crm("REPRESENTATIVE1", "Representative 1", "new_reprezentant_1", ["CONTACT"])  # contact
    add_crm("REPRESENTATIVE2", "Representative 2", "new_reprezentant_2", ["CONTACT"])  # contact
    add_crm("CUSTOMER", "Customer", "new_kontoid", ["COMPANY"])  # company
    app_tid = type_map.get("new_dostpdogpsguardian")
    if app_tid:
        add_crm("APPLICATION", "Application", "new_aplikacjaid", [f"DYNAMIC_{app_tid}"])
    # Additional contact relations
    add_crm("CONTACTPERSON", "Contact person", "new_osobakontaktowaid", ["CONTACT"])  # contact
    add_crm(
        "AUTHORIZEDPERSON2",
        "Authorized person 2",
        "new_osobaupowazniona2id",
        ["CONTACT"],
    )
    add_crm(
        "AUTHORIZEDTOSIGNPERSON",
        "Authorized to sign person",
        "new_osobaupowaznionadopodpisu1id",
        ["CONTACT"],
    )
    add_crm("AUTHORIZEDPERSON", "Authorized person", "new_osobaupowaznionaid", ["CONTACT"])  # contact

    # Enumerations (besides statecode)
    enum_defs: Dict[str, Tuple[str, str, List[Tuple[int, str]]]] = {}

    # Helper to strip spaces in numeric literals
    def V(n: int | str) -> int:
        if isinstance(n, int):
            return n
        return int(str(n).replace(" ", ""))

    enum_defs["new_typ_umowy"] = (
        f"UF_CRM_{mon_tid}_TYPEOFCONTRACT",
        "Type of contract",
        [
            (V(100000000), "GPS Guardian"),
            (V(100000006), "ZUD"),
            (V(100000001), "Teagle"),
            (V(100000002), "Waste24"),
            (V(100000003), "Test"),
            (V(100000004), "GLP"),
            (V(100000005), "GPS Guardian New"),
        ],
    )
    enum_defs["new_rodzajumowy"] = (
        f"UF_CRM_{mon_tid}_VARIANTOFCONTRACT",
        "Variant of contract",
        [
            (V(100000002), "Access"),
            (V(100000000), "Sell"),
            (V(100000001), "Rent"),
            (V(100000004), "Hold"),
            (V(100000005), "Seasonal sell"),
            (V(100000006), "Seasonal rent"),
            (V(100000003), "Test"),
            (V(100000007), "Share"),
        ],
    )
    enum_defs["new_platnosc"] = (
        f"UF_CRM_{mon_tid}_PAYMENTCALCTYPE",
        "Payment calculation type",
        [
            (V(100000000), "From above"),
            (V(100000001), "From below"),
        ],
    )
    enum_defs["new_okreswypowiedzenia"] = (
        f"UF_CRM_{mon_tid}_NOTICEPERIOD",
        "Notice period",
        [
            (V(100000003), "7 days"),
            (V(100000000), "1 month"),
            (V(100000001), "2 months"),
            (V(100000004), "3 months"),
            (V(100000002), "6 months"),
        ],
    )
    # Contract period (many values)
    enum_defs["new_okresumowy"] = (
        f"UF_CRM_{mon_tid}_CONTRACTPERIOD",
        "Contract period",
        [
            (V(100000000), "1 month"), (V(100000009), "2 months"), (V(100000010), "3 months"),
            (V(100000011), "4 months"), (V(100000012), "5 months"), (V(100000013), "6 months"),
            (V(100000014), "7 months"), (V(100000015), "8 months"), (V(100000016), "9 months"),
            (V(100000017), "10 months"), (V(100000018), "11 months"), (V(100000001), "12 months"),
            (V(100000019), "13 months"), (V(100000020), "14 months"), (V(100000021), "15 months"),
            (V(100000008), "16 months"), (V(100000022), "17 months"), (V(100000007), "18 months"),
            (V(100000024), "19 months"), (V(100000025), "20 months"), (V(100000026), "21 months"),
            (V(100000027), "22 months"), (V(100000028), "23 months"), (V(100000002), "24 months"),
            (V(100000023), "25 months"), (V(100000029), "26 months"), (V(100000030), "27 months"),
            (V(100000031), "28 months"), (V(100000032), "29 months"), (V(100000033), "30 months"),
            (V(100000034), "31 months"), (V(100000035), "32 months"), (V(100000036), "33 months"),
            (V(100000037), "34 months"), (V(100000038), "35 months"), (V(100000003), "36 months"),
            (V(100000039), "37 months"), (V(100000040), "38 months"), (V(100000041), "39 months"),
            (V(100000042), "40 months"), (V(100000043), "41 months"), (V(100000044), "42 months"),
            (V(100000045), "43 months"), (V(100000046), "44 months"), (V(100000047), "45 months"),
            (V(100000048), "46 months"), (V(100000049), "47 months"), (V(100000005), "48 months"),
            (V(100000050), "49 months"), (V(100000051), "50 months"), (V(100000052), "51 months"),
            (V(100000053), "52 months"), (V(100000054), "53 months"), (V(100000055), "54 months"),
            (V(100000056), "55 months"), (V(100000057), "56 months"), (V(100000058), "57 months"),
            (V(100000059), "58 months"), (V(100000060), "59 months"), (V(100000006), "60 months"),
            (V(100000061), "96 months"), (V(100000004), "indefinite"),
        ],
    )
    enum_defs["new_fakturowanie"] = (
        f"UF_CRM_{mon_tid}_SALESDOCUMENT",
        "Sales document",
        [
            (V(0), "Pro forma"),
            (V(100000001), "Receipt"),
            (V(2), "Invoice"),
        ],
    )
    enum_defs["new_czstotliwofakturowania"] = (
        f"UF_CRM_{mon_tid}_PAYMENTPERIOD",
        "Payment period",
        [
            (V(100000001), "1 month"), (V(100000000), "3 months"), (V(100000002), "6 months"), (V(100000003), "12 months"),
            (V(100000004), "24 months"), (V(100000005), "36 months"), (V(100000006), "48 months"), (V(100000007), "On schedule"),
        ],
    )
    enum_defs["new_czas_przedluzenia_umowy_aneks_indeksacyjn"] = (
        f"UF_CRM_{mon_tid}_INDEXINGANNEXEXT",
        "Contract extencion indexing annex",
        [
            (V(100000001), "1 month"), (V(100000003), "3 months"), (V(100000006), "6 months"), (V(100000009), "9 months"), (V(100000012), "12 months"),
            (V(100000018), "18 months"), (V(100000024), "24 months"), (V(100000036), "36 months"), (V(100000048), "48 months"), (V(100000060), "60 months"),
        ],
    )
    enum_defs["new_czas_przedluzenia_umowy"] = (
        f"UF_CRM_{mon_tid}_CONTRACTEXT",
        "Contract extension",
        [
            (V(100000001), "1 month"), (V(100000006), "6 months"), (V(100000012), "12 months"), (V(100000018), "18 months"), (V(100000024), "24 months"), (V(100000032), "36 months"),
        ],
    )

    # Create enum UFs if missing
    for source, (uf_code, label, values) in enum_defs.items():
        fields[source] = (uf_code, "enumeration")
        if uf_code in have:
            continue
        print(f"[setup] Adding Monitoring enum field {uf_code} ({label})")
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
                            {"value": lab, "def": "N", "sort": (i + 1) * 100}
                            for i, (_val, lab) in enumerate(values)
                        ],
                    },
                },
            )
        except BitrixError as e:
            if "already exists" in str(e).lower():
                print(f"[info] Enum field already exists: {uf_code}")
            else:
                raise

    # Reload and map enums (statecode already handled, but re-evaluate in one pass)
    fields_full = list_all_userfields(bx, entity_id)
    by_name = {_fname(f): f for f in fields_full if isinstance(f, dict) and _fname(f)}
    for source, (uf_code, _label, values) in enum_defs.items():
        f = by_name.get(uf_code)
        if f is None:
            # Search globally
            for fd in list_all_userfields(bx, None):
                if _fname(fd) == uf_code:
                    f = fd
                    break
        mapped: List[Tuple[int, str, int]] = []
        if f:
            opts = _get_opts(f)
            if not opts:
                fid = _get_field_id(f)
                if fid is not None:
                    try:
                        got = bx.call("userfieldconfig.get", {"id": int(fid), "moduleId": "crm"}) or {}
                        field = got.get("field") or (got.get("result") or {}).get("field")
                        if isinstance(field, dict):
                            opts = _get_opts(field)
                    except Exception:
                        pass
            label_to_id: Dict[str, int] = {}
            for o in opts:
                if o.get("id") is None:
                    continue
                val = str(o.get("value") or o.get("VALUE") or "")
                oid = int(o.get("id") or o.get("ID"))
                label_to_id[val] = oid
                label_to_id[_norm_label(val)] = oid
            for crm_val, lab in values:
                bid = label_to_id.get(lab) or label_to_id.get(_norm_label(lab)) or label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
                if bid is not None:
                    mapped.append((int(crm_val), lab, bid))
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
                    mapped.append((int(crm_val), lab, oid))
        enum_items[source] = mapped

    return fields, enum_items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Ensure Monitoring Contract (new_umowamonitoring) fields and update DB mappings"
    )
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument(
        "--debug-enums", action="store_true", help="Print debug details for enum fields/options returned by Bitrix"
    )
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types (incl. Monitoring Contract)...")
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

    if not spa_types.get("new_umowamonitoring"):
        print("[error] Monitoring Contract SPA missing; aborting.")
        return 3

    print("[step] Ensuring Monitoring fields/enums...")
    fields, enum_items = ensure_monitoring_fields(bx, spa_types, debug_enums=args.debug_enums)
    print(f"[done] Monitoring fields: {fields}")

    print("[step] Updating DB field mappings for Monitoring...")
    mon_tid = int(spa_types.get("new_umowamonitoring"))
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_umowamonitoring",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=mon_tid,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    # Cleanup: remove obsolete mapping key if created earlier with typo
    try:
        conn.execute(
            "DELETE FROM bitrix_field_map WHERE our_entity='new_umowamonitoring' AND source_field='new_abo_sep'"
        )
    except Exception:
        pass
    conn.commit()
    print("[done] DB mappings updated.")

    if enum_items:
        print("[step] Persisting Monitoring enum options...")
        for source, items in enum_items.items():
            if not items:
                continue
            uf_code = fields[source][0]
            persist_enum_options(conn, "new_umowamonitoring", mon_tid, uf_code, source, items)
        print("[done] Enum options updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
