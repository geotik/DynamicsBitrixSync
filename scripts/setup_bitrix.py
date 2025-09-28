from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import sys

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient


SPA_MAP = {
    # Focused setup: only Incident SPA for now
    "incident": ("INCIDENT", "Incident"),
    # Additional SPAs to enable relationship fields
    # Unit/Device (two possible logical names observed)
    "new_urzdzenie": ("UNIT_DEVICE", "Unit/Device"),
    "new_pojazdobiekt": ("UNIT_OBJECT", "Vehicle/Object"),
    # Manufacturer SPA (for vehicle manufacturer linkage)
    "new_producentnew": ("MANUFACTURER", "Manufacturer"),
    # Device Model
    "new_model": ("MODEL", "Model"),
    # SIM/Subscription related SPAs
    "new_umowasimabonament": ("SIM_CONTRACT", "SIM/Subscription"),
    "new_umowamonitoring": ("MONITORING_CONTRACT", "Monitoring Contract"),
    # Service order SPA
    "new_zlecenieserwisowe": ("SERVICE_ORDER", "Service Order"),
    # Serviceman SPA (existing in portal as new_instalator)
    "new_instalator": ("SERVICEMAN", "Serviceman"),
    # Application (GPS Guardian) SPA
    "new_dostpdogpsguardian": ("APPLICATION", "Application"),
}

def uf_list_all_userfields(bx: BitrixClient, entity_id_param: str | None) -> list[dict]:
    all_items: list[dict] = []
    start = 0
    max_iters = 200
    while max_iters > 0:
        max_iters -= 1
        params: dict[str, object] = {"moduleId": "crm"}
        if entity_id_param:
            params["entityId"] = entity_id_param
        if start:
            params["start"] = start
        res = bx.call("userfieldconfig.list", params) or {}
        items: list[dict] = []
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


def now_iso() -> str:
    return datetime.utcnow().replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_company_contact_fields(bx: BitrixClient) -> dict:
    result = {}
    # List existing via entity-specific API
    existing = {
        "company": bx.call("crm.company.userfield.list", {}),
        "contact": bx.call("crm.contact.userfield.list", {}),
    }
    # Determine missing per entity
    wanted = [
        ("old_id", "Old CRM ID", "string"),
        ("old_createdon", "Old CRM Created On", "datetime"),
        ("old_modifiedon", "Old CRM Modified On", "datetime"),
        ("old_createdby_name", "Old CRM Created By (name)", "string"),
        ("old_modifiedby_name", "Old CRM Modified By (name)", "string"),
    ]
    for entity in ("company", "contact"):
        have_codes = set()
        for f in existing.get(entity, []) or []:
            have_codes.add(f.get("FIELD_NAME") or f.get("CODE"))
        for code, name, ftype in wanted:
            # Build deterministic code
            field_code = f"UF_CRM_{code.upper()}"
            if field_code not in have_codes:
                method = f"crm.{entity}.userfield.add"
                params = {
                    "fields": {
                        "FIELD_NAME": field_code,
                        "USER_TYPE_ID": ftype,
                        "EDIT_FORM_LABEL": {"en": name},
                        "LIST_COLUMN_LABEL": {"en": name},
                        "LIST_FILTER_LABEL": {"en": name},
                    }
                }
                try:
                    bx.call(method, params)
                except Exception as e:
                    print(f"Failed to add {entity} field {code}: {e}")

    # List again to return mapping
    list_res2_company = bx.call("crm.company.userfield.list", {})
    list_res2_contact = bx.call("crm.contact.userfield.list", {})
    for entity in ("company", "contact"):
        mapping = {}
        lst = list_res2_company if entity == "company" else list_res2_contact
        for f in lst or []:
            code = f.get("FIELD_NAME") or f.get("CODE")
            labels = f.get("EDIT_FORM_LABEL") or {}
            label_values = set((labels.get("en"), labels.get("ru"), labels.get("pl")))
            for want, want_label in [("old_id", "Old CRM ID"), ("old_createdon", "Old CRM Created On"), ("old_modifiedon", "Old CRM Modified On")]:
                if want_label in label_values:
                    mapping[want] = code
        result[entity] = mapping
    return result


def ensure_spa_types_and_fields(bx: BitrixClient) -> dict:
    # Ensure SPA types using single calls with delay
    types_payload = bx.call("crm.type.list", {})
    existing_types = types_payload.get("types", types_payload)
    by_code = {t.get("code"): t for t in existing_types}
    for logical, (code, title) in SPA_MAP.items():
        if code not in by_code:
            bx.call("crm.type.add", {"fields": {"code": code, "title": title}})
    types_payload = bx.call("crm.type.list", {})  # reload
    existing_types = types_payload.get("types", types_payload)
    by_code = {t.get("code"): t for t in existing_types}

    type_map: dict[str, int] = {}
    for logical, (code, title) in SPA_MAP.items():
        t = by_code.get(code, {})
        type_id = t.get("id") or t.get("typeId")
        type_map[logical] = int(type_id)

    # Ensure SPA flags allow using this type in userfields/links
    for logical, type_id in type_map.items():
        try:
            bx.call(
                "crm.type.update",
                {
                    "id": int(type_id),
                    "fields": {
                        # Allow referencing this type from user fields and linking features
                        "isUseInUserfieldEnabled": "Y",
                        # Keep categories/stages enabled as they are commonly needed for SPA
                        "isCategoriesEnabled": "Y",
                        "isStagesEnabled": "Y",
                    },
                },
            )
        except Exception as e:
            print(f"Failed to update SPA flags for {logical} (id={type_id}): {e}")

    # Create missing standard fields via userfieldconfig API
    for logical, type_id in type_map.items():
        entity_id = f"CRM_{type_id}"
        raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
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
        existing_fields = [f for f in flatten_fields(raw) if f.get("entityId") == entity_id or not f.get("entityId")]
        have = {f.get("fieldName") or f.get("name") for f in existing_fields if isinstance(f, dict)}
        for code, name, ftype in (
            ("old_id", "Old CRM ID", "string"),
            ("old_createdon", "Old CRM Created On", "datetime"),
            ("old_modifiedon", "Old CRM Modified On", "datetime"),
            ("old_createdby_name", "Old CRM Created By (name)", "string"),
            ("old_modifiedby_name", "Old CRM Modified By (name)", "string"),
        ):
            # For SPA custom fields, Bitrix expects fieldName format: UF_<entityId>_<FIELD>
            uf_code = f"UF_CRM_{type_id}_{code.upper()}"
            if uf_code not in have:
                params = {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf_code,
                        "userTypeId": ftype,
                        "multiple": "N",
                        "mandatory": "N",
                        "sort": 100,
                        "editFormLabel": {"en": name},
                    }
                }
                try:
                    bx.call("userfieldconfig.add", params)
                except Exception as e:
                    print(f"Failed to add SPA({logical}) field {code}: {e}")

    return type_map


def ensure_spa_types_only(bx: BitrixClient) -> dict[str, int]:
    """Ensure SPA types exist and enable flags, but do not touch user fields.

    Returns mapping logical -> type_id.
    """
    types_payload = bx.call("crm.type.list", {})
    existing_types = types_payload.get("types", types_payload)
    by_code = {t.get("code"): t for t in existing_types}
    for logical, (code, title) in SPA_MAP.items():
        if code not in by_code:
            print(f"[setup] Creating SPA type {code} ({title})")
            bx.call("crm.type.add", {"fields": {"code": code, "title": title}})
    # reload
    types_payload = bx.call("crm.type.list", {})
    existing_types = types_payload.get("types", types_payload)
    by_code = {t.get("code"): t for t in existing_types}

    type_map: dict[str, int] = {}
    for logical, (code, _title) in SPA_MAP.items():
        t = by_code.get(code, {})
        type_id = t.get("id") or t.get("typeId")
        if type_id is None:
            continue
        type_map[logical] = int(type_id)

    # enable minimal flags; control client binding per logical type
    # Disable client binding for: serviceman, model, manufacturer (Device should be linked to company)
    client_enabled_false = {"new_instalator", "new_model", "new_producentnew"}
    for logical, type_id in type_map.items():
        try:
            print(f"[setup] Enabling SPA flags for {logical} (id={type_id})")
            bx.call(
                "crm.type.update",
                {
                    "id": int(type_id),
                    "fields": {
                        "isUseInUserfieldEnabled": "Y",
                        "isCategoriesEnabled": "Y",
                        "isStagesEnabled": "Y",
                        # Enable core client binding (companyId/contactId) only for allowed types
                        "isClientEnabled": "N" if logical in client_enabled_false else "Y",
                    },
                },
            )
        except Exception as e:
            print(f"[warn] Failed to update SPA flags for {logical} (id={type_id}): {e}")
    return type_map


def ensure_all_spa_flags(bx: BitrixClient) -> None:
    """Enable key flags on all SPA types in the portal.

    Sets the following to 'Y' for every type returned by crm.type.list:
    - isUseInUserfieldEnabled
    - isCategoriesEnabled
    - isStagesEnabled
    """
    try:
        payload = bx.call("crm.type.list", {})
        types = payload.get("types", payload) or []
    except Exception as e:
        print(f"Failed to list SPA types for flag update: {e}")
        return
    # Map code->logical for selective client binding
    code_to_logical = {code: logical for logical, (code, _title) in SPA_MAP.items()}
    client_enabled_false = {"new_instalator", "new_model", "new_producentnew"}
    for t in types:
        tid = t.get("id") or t.get("typeId")
        code = t.get("code") or t.get("title") or str(tid)
        if not tid:
            continue
        try:
            bx.call(
                "crm.type.update",
                {
                    "id": int(tid),
                    "fields": {
                        "isUseInUserfieldEnabled": "Y",
                        "isCategoriesEnabled": "Y",
                        "isStagesEnabled": "Y",
                        "isClientEnabled": "N" if code_to_logical.get(code) in client_enabled_false else "Y",
                    },
                },
            )
        except Exception as e:
            print(f"Failed to set flags on SPA {code} (id={tid}): {e}")


def ensure_incident_fields(bx: BitrixClient, type_map: dict[str, int]) -> tuple[dict[str, str], dict[str, list[tuple[int, str, int]]]]:
    """Ensure Incident SPA fields exist, including enumerations.

    Returns a tuple:
    - field_codes: mapping of our logical field name -> Bitrix field code (UF_...)
    - enum_items: mapping of enum field name -> list of tuples (crm_value, label, bitrix_enum_id)
    """
    incident_type_id = type_map.get("incident")
    # List existing fields on Incident
    entity_id = f"CRM_{incident_type_id}"
    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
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
    existing_fields = [f for f in flatten_fields(raw)]
    def _fname(d: dict) -> str | None:
        return d.get("fieldName") or d.get("name") or d.get("FIELD_NAME") or d.get("NAME")
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}
    field_codes: dict[str, str] = {}

    # Define Incident-specific non-technical fields to add now.
    # Do NOT add createdon/modifiedon/createdby/modifiedby here; use OLD_CRM_* fields only.
    defs = [
        ("ticketnumber", "string", None),
        ("description", "string", None),
    ]

    for code, ftype, settings in defs:
        # Follow Bitrix requirement: UF_<entityId>_<FIELD>
        uf_code = f"UF_CRM_{incident_type_id}_{code.upper()}"
        field_codes[code] = uf_code
        if uf_code in have:
            continue
        params = {
            "moduleId": "crm",
            "field": {
                "entityId": entity_id,
                "fieldName": uf_code,
                "userTypeId": ftype,
                "multiple": "N",
                "mandatory": "N",
                "sort": 100,
                "editFormLabel": {"en": code},
            }
        }
        if settings:
            params["field"]["settings"] = settings
        try:
            bx.call("userfieldconfig.add", params)
        except Exception as e:
            print(f"Failed to add Incident field {uf_code}: {e}")

    # Enumeration fields for Incident
    enums: dict[str, list[tuple[int, str]]] = {
        "statecode": [
            (0, "Active"),
            (1, "Inactive"),
        ],
        "casetypecode": [
            (1, "Question"),
            (2, "Problem"),
            (3, "Request"),
            (200000, "Waranty"),
            (200001, "Paid repair"),
            (200002, "RMA"),
            (200003, "Return from lease"),
        ],
        "incidentstagecode": [
            (1, "Waiting for accounting"),
            (100000003, "waiting for shipment (client)"),
            (100000010, "waiting for shipment (provider)"),
            (100000011, "Waiting fo Customer Office"),
            (100000001, "device repair (client)"),
            (100000013, "Preparing device (client)"),
            (100000009, "remote repair (client)"),
            (100000008, "Waiting for shipment send (provider)"),
            (100000007, "Waiting for repair (provider)"),
            (100000000, "sent back (closing)"),
            (100000002, "RMA: return from provider"),
            (100000004, "Repaired (don't need shipment)"),
            (100000006, "to storage (closing)"),
            (100000012, "Resolved (closing)"),
            (100000005, "Needs decision"),
        ],
    }

    # Add enum fields via userfieldconfig.add and collect enum IDs via userfieldconfig.list
    def _get_opts(fd: dict) -> list[dict]:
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
    def _norm_label(s: str | None) -> str:
        if s is None:
            return ""
        return "".join(ch for ch in s.strip().lower() if ch not in "\t\n\r").replace("  ", " ")

    def list_all_userfields(entity_id_param: str | None) -> list[dict]:
        all_items: list[dict] = []
        start = 0
        max_iters = 200
        while max_iters > 0:
            max_iters -= 1
            params: dict[str, object] = {"moduleId": "crm"}
            if entity_id_param:
                params["entityId"] = entity_id_param
            if start:
                params["start"] = start
            res = bx.call("userfieldconfig.list", params) or {}
            items: list[dict] = []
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

    # Pagination-aware listing for user fields
    def list_all_userfields(entity_id_param: str | None) -> list[dict]:
        all_items: list[dict] = []
        start = 0
        max_iters = 200
        while max_iters > 0:
            max_iters -= 1
            params: dict[str, object] = {"moduleId": "crm"}
            if entity_id_param:
                params["entityId"] = entity_id_param
            if start:
                params["start"] = start
            res = bx.call("userfieldconfig.list", params) or {}
            items: list[dict] = []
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

    enum_items: dict[str, list[tuple[int, str, int]]] = {}
    # Pagination-aware listing for user fields
    def list_all_userfields(entity_id_param: str | None) -> list[dict]:
        all_items: list[dict] = []
        start = 0
        max_iters = 200
        while max_iters > 0:
            max_iters -= 1
            params: dict[str, object] = {"moduleId": "crm"}
            if entity_id_param:
                params["entityId"] = entity_id_param
            if start:
                params["start"] = start
            res = bx.call("userfieldconfig.list", params) or {}
            items: list[dict] = []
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

    for code, items in enums.items():
        uf_code = f"UF_CRM_{incident_type_id}_{code.upper()}"
        field_codes[code] = uf_code
        # If missing, create with enum definitions
        if uf_code not in have:
            params = {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf_code,
                    "userTypeId": "enumeration",
                    "multiple": "N",
                    "editFormLabel": {"en": code},
                    "enum": [
                        {"value": label, "def": "N", "sort": (i + 1) * 100}
                        for i, (val, label) in enumerate(items)
                    ],
                },
            }
            try:
                bx.call("userfieldconfig.add", params)
            except Exception as e:
                print(f"Failed to add Incident enum field {uf_code}: {e}. Payload: {params}")
        # Reload field list and capture enum option IDs
        raw2 = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
        existing_fields2 = [f for f in flatten_fields(raw2)]
        found = None
        for f in existing_fields2:
            if _fname(f) == uf_code:
                found = f
                break
        enum_id_map: list[tuple[int, str, int]] = []
        if found:
            opts = _get_opts(found)
            if not opts:
                fid = _get_field_id(found)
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
            for crm_val, label in items:
                bid = label_to_id.get(label) or label_to_id.get(_norm_label(label)) or label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
                if bid is not None:
                    enum_id_map.append((crm_val, label, bid))
        enum_items[code] = enum_id_map

    # Relationship fields (crm type): create pickers linked to Contact and other SPAs
    # Tuple: (source_code, allowed_entity_types, multiple, display_label, uf_suffix_override)
    rel_defs: list[tuple[str, list[str], str, str | None, str | None]] = []
    # Contact (core), multiple selection requested for responsiblecontactid
    rel_defs.append(("responsiblecontactid", ["CONTACT"], "Y", "responsiblecontact", None))
    # Same SPA (Incident) single selection — name must be UF_CRM_<typeId>_RELATEDINCIDENT
    rel_defs.append(("new_przypisanesprawyid", [f"DYNAMIC_{incident_type_id}"], "N", "relatedincident", "RELATEDINCIDENT"))

    # Optional related SPAs (only add if we have their type IDs)
    unit_type_id = type_map.get("new_pojazdobiekt") or type_map.get("new_urzdzenie")
    if unit_type_id:
        rel_defs.append(("new_dotyczyobiektuid", [f"DYNAMIC_{unit_type_id}"], "N", "relatedunitdevice", None))
    sim_type_id = type_map.get("new_umowasimabonament") or type_map.get("new_umowamonitoring")
    if sim_type_id:
        rel_defs.append(("new_dotyczykartysimid", [f"DYNAMIC_{sim_type_id}"], "N", "relatedsim", None))
    service_order_type_id = type_map.get("new_zlecenieserwisowe")
    if service_order_type_id:
        rel_defs.append(("new_dotyczyzleceniaid", [f"DYNAMIC_{service_order_type_id}"], "N", "relatedserviceorder", None))

    def _build_crm_settings(entity_types: list[str]) -> dict:
        """Build Bitrix settings for 'crm' user field to restrict allowed entities.

        Known toggles for core entities are keys with 'Y'/'N' values, e.g., CONTACT/COMPANY/LEAD/DEAL/QUOTE/SMART_INVOICE.
        For SPA entities, Bitrix expects DYNAMIC set to 'Y' and DYNAMIC_TYPES listing allowed dynamic entity codes like 'DYNAMIC_<typeId>'.
        """
        # Default all core CRM entities to 'N'
        settings: dict[str, object] = {
            "LEAD": "N",
            "DEAL": "N",
            "QUOTE": "N",
            "COMPANY": "N",
            "CONTACT": "N",
            "SMART_INVOICE": "N",
        }
        dyn_types: list[str] = []
        for et in entity_types:
            if et.startswith("DYNAMIC_"):
                dyn_types.append(et)
            else:
                # Enable requested core entity type
                settings[et] = "Y"
        if dyn_types:
            settings["DYNAMIC"] = "Y"
            settings["DYNAMIC_TYPES"] = dyn_types
        return settings

    for code, entity_types, multiple, display_label, uf_suffix in rel_defs:
        suffix = uf_suffix or code.upper()
        uf_code = f"UF_CRM_{incident_type_id}_{suffix}"
        field_codes[code] = uf_code
        settings = _build_crm_settings(entity_types)
        if uf_code in have:
            # Field exists; leave as-is to avoid updates (operator will remove if incorrect)
            continue
        params = {
            "moduleId": "crm",
            "field": {
                "entityId": entity_id,
                "fieldName": uf_code,
                "userTypeId": "crm",
                "multiple": multiple,
                "editFormLabel": {"en": (display_label or code)},
                "settings": settings,
            },
        }
        try:
            bx.call("userfieldconfig.add", params)
        except Exception as e:
            print(f"Failed to add Incident relation field {uf_code}: {e}. Payload: {params}")

    return field_codes, enum_items


def ensure_incident_core_fields(bx: BitrixClient, type_map: dict[str, int]) -> tuple[dict[str, str], dict[str, list[tuple[int, str, int]]]]:
    """Ensure Incident non-relation fields (ticketnumber, description) and enums exist.

    Returns (field_codes, enum_items) similar to ensure_incident_fields but without relation fields.
    """
    incident_type_id = type_map.get("incident")
    if not incident_type_id:
        raise RuntimeError("Incident SPA type is missing; ensure SPA types first.")
    entity_id = f"CRM_{incident_type_id}"
    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []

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

    existing_fields = [f for f in flatten_fields(raw)]
    def _fname(d: dict) -> str | None:
        return d.get("fieldName") or d.get("name") or d.get("FIELD_NAME") or d.get("NAME")
    have = {_fname(f) for f in existing_fields if isinstance(f, dict) and _fname(f)}
    field_codes: dict[str, str] = {}

    # Text fields
    for code in ("ticketnumber", "description"):
        uf_code = f"UF_CRM_{incident_type_id}_{code.upper()}"
        field_codes[code] = uf_code
        if uf_code in have:
            continue
        print(f"[setup] Adding Incident field {uf_code}")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf_code,
                    "userTypeId": "string",
                    "multiple": "N",
                    "mandatory": "N",
                    "sort": 100,
                    "editFormLabel": {"en": code},
                },
            },
        )

    # Enums
    enums: dict[str, list[tuple[int, str]]] = {
        "statecode": [(0, "Active"), (1, "Inactive")],
        "casetypecode": [
            (1, "Question"),
            (2, "Problem"),
            (3, "Request"),
            (200000, "Waranty"),
            (200001, "Paid repair"),
            (200002, "RMA"),
            (200003, "Return from lease"),
        ],
        "incidentstagecode": [
            (1, "Waiting for accounting"),
            (100000003, "waiting for shipment (client)"),
            (100000010, "waiting for shipment (provider)"),
            (100000011, "Waiting fo Customer Office"),
            (100000001, "device repair (client)"),
            (100000013, "Preparing device (client)"),
            (100000009, "remote repair (client)"),
            (100000008, "Waiting for shipment send (provider)"),
            (100000007, "Waiting for repair (provider)"),
            (100000000, "sent back (closing)"),
            (100000002, "RMA: return from provider"),
            (100000004, "Repaired (don't need shipment)"),
            (100000006, "to storage (closing)"),
            (100000012, "Resolved (closing)"),
            (100000005, "Needs decision"),
        ],
    }
    enum_items: dict[str, list[tuple[int, str, int]]] = {}
    def _get_opts(fd: dict) -> list[dict]:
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
    def _norm_label(s: str | None) -> str:
        if s is None:
            return ""
        return "".join(ch for ch in s.strip().lower() if ch not in "\t\n\r").replace("  ", " ")

    for code, items in enums.items():
        uf_code = f"UF_CRM_{incident_type_id}_{code.upper()}"
        field_codes[code] = uf_code
        if uf_code not in have:
            print(f"[setup] Adding Incident enum field {uf_code}")
            bx.call(
                "userfieldconfig.add",
                {
                    "moduleId": "crm",
                    "field": {
                        "entityId": entity_id,
                        "fieldName": uf_code,
                        "userTypeId": "enumeration",
                        "multiple": "N",
                        "editFormLabel": {"en": code},
                        "enum": [
                            {"value": label, "def": "N", "sort": (i + 1) * 100}
                            for i, (_val, label) in enumerate(items)
                        ],
                    },
                },
            )
        # reload and capture option IDs with pagination and global fallback
        fields_full = uf_list_all_userfields(bx, entity_id)
        found = None
        for f in fields_full:
            if _fname(f) == uf_code:
                found = f
                break
        if found is None:
            all_fields = uf_list_all_userfields(bx, None)
            for f in all_fields:
                if _fname(f) == uf_code:
                    found = f
                    break
        enum_id_map: list[tuple[int, str, int]] = []
        if found:
            opts = _get_opts(found)
            if not opts:
                # fetch via get when list has no enum options
                fid = _get_field_id(found)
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
            for crm_val, label in items:
                bid = label_to_id.get(label) or label_to_id.get(_norm_label(label)) or label_to_id.get(str(crm_val)) or label_to_id.get(_norm_label(str(crm_val)))
                if bid is not None:
                    enum_id_map.append((crm_val, label, bid))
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
        enum_items[code] = enum_id_map
    return field_codes, enum_items


def ensure_incident_relation_fields(bx: BitrixClient, type_map: dict[str, int]) -> dict[str, str]:
    """Create Incident CRM relation fields only (no updates).

    Returns mapping of source logical names -> UF codes.
    """
    incident_type_id = type_map.get("incident")
    if not incident_type_id:
        raise RuntimeError("Incident SPA type is missing; ensure SPA types first.")
    entity_id = f"CRM_{incident_type_id}"
    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []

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

    existing_fields = [f for f in flatten_fields(raw) if f.get("entityId") == entity_id or not f.get("entityId")]
    have = {f.get("fieldName") or f.get("name") for f in existing_fields if isinstance(f, dict)}

    def _build_crm_settings(entity_types: list[str]) -> dict:
        settings: dict[str, object] = {
            "LEAD": "N",
            "DEAL": "N",
            "QUOTE": "N",
            "COMPANY": "N",
            "CONTACT": "N",
            "SMART_INVOICE": "N",
        }
        dyn_types: list[str] = []
        for et in entity_types:
            if et.startswith("DYNAMIC_"):
                dyn_types.append(et)
            else:
                settings[et] = "Y"
        if dyn_types:
            settings["DYNAMIC"] = "Y"
            settings["DYNAMIC_TYPES"] = dyn_types
        return settings

    field_codes: dict[str, str] = {}
    rel_defs: list[tuple[str, list[str], str, str | None, str | None]] = []
    rel_defs.append(("responsiblecontactid", ["CONTACT"], "Y", "responsiblecontact", None))
    rel_defs.append(("new_przypisanesprawyid", [f"DYNAMIC_{incident_type_id}"], "N", "relatedincident", "RELATEDINCIDENT"))
    unit_type_id = type_map.get("new_pojazdobiekt") or type_map.get("new_urzdzenie")
    if unit_type_id:
        rel_defs.append(("new_dotyczyobiektuid", [f"DYNAMIC_{unit_type_id}"], "N", "relatedunitdevice", None))
    sim_type_id = type_map.get("new_umowasimabonament") or type_map.get("new_umowamonitoring")
    if sim_type_id:
        rel_defs.append(("new_dotyczykartysimid", [f"DYNAMIC_{sim_type_id}"], "N", "relatedsim", None))
    service_order_type_id = type_map.get("new_zlecenieserwisowe")
    if service_order_type_id:
        rel_defs.append(("new_dotyczyzleceniaid", [f"DYNAMIC_{service_order_type_id}"], "N", "relatedserviceorder", None))

    for code, entity_types, multiple, display_label, uf_suffix in rel_defs:
        suffix = uf_suffix or code.upper()
        uf_code = f"UF_CRM_{incident_type_id}_{suffix}"
        field_codes[code] = uf_code
        if uf_code in have:
            print(f"[skip] Relation field exists: {uf_code}")
            continue
        settings = _build_crm_settings(entity_types)
        print(f"[setup] Adding relation field {uf_code} (label={display_label})")
        bx.call(
            "userfieldconfig.add",
            {
                "moduleId": "crm",
                "field": {
                    "entityId": entity_id,
                    "fieldName": uf_code,
                    "userTypeId": "crm",
                    "multiple": multiple,
                    "editFormLabel": {"en": (display_label or code)},
                    "settings": settings,
                },
            },
        )
    return field_codes


def update_db_mappings(conn: sqlite3.Connection, company_fields: dict, contact_fields: dict, spa_type_map: dict[str, int], incident_fields: dict[str, str] | None = None) -> None:
    cur = conn.cursor()
    # Update entities rows with target bitrix_entity and type
    cur.execute("UPDATE entities SET bitrix_entity='company', bitrix_type_id=NULL WHERE entity='account'")
    cur.execute("UPDATE entities SET bitrix_entity='contact', bitrix_type_id=NULL WHERE entity='contact'")
    for logical, type_id in spa_type_map.items():
        cur.execute("UPDATE entities SET bitrix_entity='dynamic', bitrix_type_id=? WHERE entity=?", (type_id, logical))

    # Seed field map for company/contact/SPA default fields
    now = now_iso()
    def upsert_field(our_entity: str, source_field: str, bitrix_entity: str, bitrix_type_id: int | None, bitrix_field: str, bitrix_field_type: str):
        conn.execute(
            """
            INSERT INTO bitrix_field_map (our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field, bitrix_field_type, created_utc, updated_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(our_entity, source_field) DO UPDATE SET
              bitrix_entity=excluded.bitrix_entity,
              bitrix_type_id=excluded.bitrix_type_id,
              bitrix_field=excluded.bitrix_field,
              bitrix_field_type=excluded.bitrix_field_type,
              updated_utc=excluded.updated_utc
            """,
            (our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field, bitrix_field_type, now, now),
        )

    for k, v in company_fields.items():
        upsert_field("account", k if k != "old_id" else "id", "company", None, v, "string" if k == "old_id" else "datetime")
    for k, v in contact_fields.items():
        upsert_field("contact", k if k != "old_id" else "id", "contact", None, v, "string" if k == "old_id" else "datetime")

    for logical, type_id in spa_type_map.items():
        # Store exact UF field codes (e.g., UF_CRM_<typeId>_OLD_ID)
        upsert_field(logical, "id", "dynamic", type_id, f"UF_CRM_{type_id}_OLD_ID", "string")
        upsert_field(logical, "createdon", "dynamic", type_id, f"UF_CRM_{type_id}_OLD_CREATEDON", "datetime")
        upsert_field(logical, "modifiedon", "dynamic", type_id, f"UF_CRM_{type_id}_OLD_MODIFIEDON", "datetime")

    # Incident-specific mappings
    inc_type_id = spa_type_map.get("incident")
    if inc_type_id and incident_fields:
        # text fields
        if "ticketnumber" in incident_fields:
            upsert_field("incident", "ticketnumber", "dynamic", inc_type_id, incident_fields["ticketnumber"], "string")
        if "description" in incident_fields:
            upsert_field("incident", "description", "dynamic", inc_type_id, incident_fields["description"], "string")
        # enumerations
        for enum_name in ("statecode", "casetypecode", "incidentstagecode"):
            if enum_name in incident_fields:
                upsert_field("incident", enum_name, "dynamic", inc_type_id, incident_fields[enum_name], "enumeration")

        # core client bindings (no UF code; use built-in fields)
        upsert_field("incident", "accountid", "dynamic", inc_type_id, "companyId", "core_company")
        upsert_field("incident", "contactid", "dynamic", inc_type_id, "contactId", "core_contact")

        # relationship crm fields
        for rel in (
            "responsiblecontactid",
            "new_przypisanesprawyid",
            "new_dotyczyobiektuid",
            "new_dotyczykartysimid",
            "new_dotyczyzleceniaid",
        ):
            if rel in incident_fields:
                upsert_field("incident", rel, "dynamic", inc_type_id, incident_fields[rel], "crm")

    conn.commit()


def upsert_field_mapping(
    conn: sqlite3.Connection,
    *,
    our_entity: str,
    source_field: str,
    bitrix_entity: str,
    bitrix_type_id: int | None,
    bitrix_field: str,
    bitrix_field_type: str,
) -> None:
    """Generic upsert for a single field mapping into bitrix_field_map."""
    now = now_iso()
    conn.execute(
        """
        INSERT INTO bitrix_field_map (our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field, bitrix_field_type, created_utc, updated_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(our_entity, source_field) DO UPDATE SET
          bitrix_entity=excluded.bitrix_entity,
          bitrix_type_id=excluded.bitrix_type_id,
          bitrix_field=excluded.bitrix_field,
          bitrix_field_type=excluded.bitrix_field_type,
          updated_utc=excluded.updated_utc
        """,
        (our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field, bitrix_field_type, now, now),
    )


def persist_enum_options(conn: sqlite3.Connection, our_entity: str, bitrix_type_id: int, bitrix_field_code: str, source_field: str, items: list[tuple[int, str, int]]) -> None:
    """Upsert enumeration options mapping Dynamics values to Bitrix enum item IDs."""
    now = now_iso()
    for crm_value, label, bitrix_enum_id in items:
        conn.execute(
            """
            INSERT INTO bitrix_enum_options (
                our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field,
                crm_value, label, bitrix_enum_id, created_utc, updated_utc
            ) VALUES (?, ?, 'dynamic', ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(our_entity, source_field, crm_value) DO UPDATE SET
                bitrix_entity=excluded.bitrix_entity,
                bitrix_type_id=excluded.bitrix_type_id,
                bitrix_field=excluded.bitrix_field,
                label=excluded.label,
                bitrix_enum_id=excluded.bitrix_enum_id,
                updated_utc=excluded.updated_utc
            """,
            (our_entity, source_field, int(bitrix_type_id), bitrix_field_code, str(crm_value), label, int(bitrix_enum_id), now, now),
        )
    
    conn.commit()


def cache_spa_types(conn: sqlite3.Connection, spa_type_map: dict[str, int]) -> None:
    now = now_iso()
    for logical, (code, title) in SPA_MAP.items():
        type_id = spa_type_map.get(logical)
        if not type_id:
            continue
        conn.execute(
            """
            INSERT INTO bitrix_types (logical, code, title, type_id, created_utc, updated_utc)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(logical) DO UPDATE SET
              code=excluded.code,
              title=excluded.title,
              type_id=excluded.type_id,
              updated_utc=excluded.updated_utc
            """,
            (logical, code, title, int(type_id), now, now),
        )
    conn.commit()


def main() -> int:
    db_path = Path(os.getenv("DB_PATH", "./sync.db"))
    webhook = os.getenv("BITRIX_WEBHOOK_URL") or ""
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2
    conn = get_connection(db_path)
    init_schema(conn)
    bx = BitrixClient(webhook)

    company_contact = ensure_company_contact_fields(bx)
    spa_types = ensure_spa_types_and_fields(bx)
    # Additionally, ensure flags are enabled for all SPA types in the portal
    ensure_all_spa_flags(bx)
    incident_fields, incident_enum_items = ensure_incident_fields(bx, spa_types)

    update_db_mappings(
        conn,
        company_fields=company_contact.get("company", {}),
        contact_fields=company_contact.get("contact", {}),
        spa_type_map=spa_types,
        incident_fields=incident_fields,
    )

    cache_spa_types(conn, spa_types)

    # Persist enum options for Incident
    inc_type_id = spa_types.get("incident")
    if inc_type_id:
        for enum_name, enum_list in incident_enum_items.items():
            uf_code = incident_fields.get(enum_name)
            if uf_code and enum_list:
                persist_enum_options(conn, "incident", inc_type_id, uf_code, enum_name, enum_list)

    print("Bitrix setup completed.")
    print("SPA type map:", spa_types)
    print("Company fields:", company_contact.get("company"))
    print("Contact fields:", company_contact.get("contact"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
