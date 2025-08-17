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
}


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
    existing_fields = [f for f in flatten_fields(raw) if f.get("entityId") == entity_id or not f.get("entityId")]
    have = {f.get("fieldName") or f.get("name") for f in existing_fields if isinstance(f, dict)}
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

    # Discover existing SPA userfields via crm.item.userfield.list (easier to get enum items later)
    spa_fields = bx.call("crm.item.userfield.list", {"entityTypeId": incident_type_id}) or []
    by_name = {f.get("fieldName") or f.get("name"): f for f in spa_fields}

    enum_items: dict[str, list[tuple[int, str, int]]] = {}
    for code, items in enums.items():
        uf_code = f"UF_CRM_{incident_type_id}_{code.upper()}"
        field_codes[code] = uf_code
        f = by_name.get(uf_code)
        if not f:
            # Create enum field with items
            add_payload = {
                "entityTypeId": incident_type_id,
                "userField": {
                    "fieldName": uf_code,
                    "userTypeId": "enumeration",
                    "sort": 100,
                    "isMultiple": False,
                    "editFormLabel": {"en": code},
                },
                "items": [
                    {"value": label, "sort": (i + 1) * 100}
                    for i, (val, label) in enumerate(items)
                ],
            }
            try:
                bx.call("crm.item.userfield.add", add_payload)
            except Exception as e:
                print(f"Failed to add Incident enum field {uf_code}: {e}. Payload: {add_payload}")
        # Fetch items with IDs
        # crm.item.userfield.list may not include enumeration items; use get by ID if present
        # Reload fields to find ID
        spa_fields = bx.call("crm.item.userfield.list", {"entityTypeId": incident_type_id}) or []
        by_name = {f.get("fieldName") or f.get("name"): f for f in spa_fields}
        f = by_name.get(uf_code)
        enum_id_map: list[tuple[int, str, int]] = []
        if f and f.get("id"):
            details = bx.call("crm.item.userfield.get", {"id": f.get("id")}) or {}
            # items could be under 'items' or 'enumeration'
            opts = details.get("items") or details.get("enumeration") or []
            label_to_id = {str(o.get("value")): int(o.get("id")) for o in opts if o.get("id") is not None}
            for crm_val, label in items:
                bid = label_to_id.get(label)
                if bid is not None:
                    enum_id_map.append((crm_val, label, bid))
        enum_items[code] = enum_id_map

    return field_codes, enum_items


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

    conn.commit()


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
