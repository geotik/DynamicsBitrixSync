from __future__ import annotations

import argparse
import os
from pathlib import Path

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import (
    ensure_company_contact_fields,
    update_db_mappings,
    ensure_spa_types_only,
    cache_spa_types,
    upsert_field_mapping,
)


def _norm_label(s: str | None) -> str:
    if s is None:
        return ""
    return "".join(ch for ch in s.strip().lower() if ch not in "\t\n\r").replace("  ", " ")


def ensure_additional_company_fields(bx: BitrixClient, conn) -> None:
    # List existing company UFs
    existing = bx.call("crm.company.userfield.list", {}) or []
    have = {f.get("FIELD_NAME") or f.get("CODE") for f in (existing or []) if isinstance(f, dict)}

    def add_company_string(code: str, label: str):
        if code in have:
            return
        try:
            bx.call(
                "crm.company.userfield.add",
                {
                    "fields": {
                        "FIELD_NAME": code,
                        "USER_TYPE_ID": "string",
                        "EDIT_FORM_LABEL": {"en": label},
                    }
                },
            )
        except Exception:
            # Bitrix may ignore requested code and auto-generate; we'll resolve by label
            pass

    def add_company_integer(code: str, label: str):
        if code in have:
            return
        try:
            bx.call(
                "crm.company.userfield.add",
                {
                    "fields": {
                        "FIELD_NAME": code,
                        "USER_TYPE_ID": "integer",
                        "EDIT_FORM_LABEL": {"en": label},
                    }
                },
            )
        except Exception:
            pass

    def add_company_enum(code: str, label: str, values: list[tuple[int, str]]):
        if code in have:
            return
        try:
            bx.call(
                "crm.company.userfield.add",
                {
                    "fields": {
                        "FIELD_NAME": code,
                        "USER_TYPE_ID": "enumeration",
                        "EDIT_FORM_LABEL": {"en": label},
                        "LIST": [
                            {"VALUE": lab, "DEF": "N", "SORT": (i + 1) * 100}
                            for i, (_v, lab) in enumerate(values)
                        ],
                    }
                },
            )
        except Exception:
            pass

    # Create missing fields per spec
    add_company_enum(
        "UF_CRM_RELATION_TYPE",
        "Relation type",
        [
            (100000006, "Client"),
            (100000004, "Potential partner"),
            (5, "Partner"),
            (200000, "Serviceman"),
            (1, "Competitor"),
            (4, "Inverstor"),
            (7, "Press"),
            (10, "Supplier"),
            (12, "Other"),
        ],
    )
    add_company_enum(
        "UF_CRM_STATECODE",
        "State",
        [(0, "Active"), (1, "Inactive")],
    )
    add_company_integer("UF_CRM_NEW_PESEL", "Pesel")
    add_company_string("UF_CRM_NEW_IDNUMBER", "Identification number")
    add_company_string("UF_CRM_NEW_AUTH_PERSON", "Authorized person")
    add_company_string("UF_CRM_NEW_EMAIL_INVOICES", "Email for invoices")

    # Reload to capture codes and option IDs
    lst = bx.call("crm.company.userfield.list", {}) or []
    by_code = {f.get("FIELD_NAME") or f.get("CODE"): f for f in lst if isinstance(f, dict)}
    # Also map by label to resolve auto-generated codes
    by_label = {}
    for f in lst or []:
        lab = f.get("EDIT_FORM_LABEL") or {}
        lab_en = lab.get("en") if isinstance(lab, dict) else None
        if lab_en:
            by_label[_norm_label(lab_en)] = f

    def get_enum_map_for(code: str, values: list[tuple[int, str]]):
        f = by_code.get(code)
        if not f:
            return []
        # Options may be under LIST
        opts = f.get("LIST") or []
        label_to_id: dict[str, int] = {}
        for o in opts:
            oid = o.get("ID") or o.get("id")
            val = o.get("VALUE") or o.get("value")
            if oid is not None and val is not None:
                label_to_id[str(val)] = int(oid)
                label_to_id[_norm_label(str(val))] = int(oid)
        out: list[tuple[int, str, int]] = []
        for v, lab in values:
            bid = label_to_id.get(lab) or label_to_id.get(_norm_label(lab))
            if bid is not None:
                out.append((v, lab, bid))
        # fallback zip by order if needed
        if len(out) < len(values) and opts:
            try:
                opts_sorted = sorted(
                    [o for o in opts if o.get("ID")], key=lambda o: int(o.get("SORT") or 0)
                )
            except Exception:
                opts_sorted = [o for o in opts if o.get("ID")]
            out = []
            n = min(len(values), len(opts_sorted))
            for i in range(n):
                v, lab = values[i]
                out.append((v, lab, int(opts_sorted[i].get("ID"))))
        return out

    # Persist mappings to DB
    # Map fields in bitrix_field_map using actual codes resolved by label
    to_map = [
        ("customertypecode", "Relation type", "enumeration"),
        ("statecode", "State", "enumeration"),
        ("new_pesel", "Pesel", "integer"),
        ("new_nrdowodu", "Identification number", "string"),
        ("new_imiinazwiskoosobyupowanionejumowa", "Authorized person", "string"),
        ("new_email_do_faktur", "Email for invoices", "string"),
        ("preferredcontactmethodcode", "Preferred contact method", "enumeration"),
    ]
    for source, label, ftype in to_map:
        f = by_label.get(_norm_label(label))
        code_actual = f.get("FIELD_NAME") or f.get("CODE") if f else None
        if not code_actual:
            continue
        upsert_field_mapping(
            conn,
            our_entity="account",
            source_field=source,
            bitrix_entity="company",
            bitrix_type_id=None,
            bitrix_field=code_actual,
            bitrix_field_type=ftype,
        )

    # Persist enum options for Relation type, State, Preferred contact method
    def persist_company_enum(source: str, code: str, items: list[tuple[int, str, int]]):
        now = __import__("datetime").datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        for crm_value, label, bitrix_enum_id in items:
            conn.execute(
                """
                INSERT INTO bitrix_enum_options (
                    our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field,
                    crm_value, label, bitrix_enum_id, created_utc, updated_utc
                ) VALUES (?, ?, 'company', 0, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(our_entity, source_field, crm_value) DO UPDATE SET
                    bitrix_entity=excluded.bitrix_entity,
                    bitrix_type_id=excluded.bitrix_type_id,
                    bitrix_field=excluded.bitrix_field,
                    label=excluded.label,
                    bitrix_enum_id=excluded.bitrix_enum_id,
                    updated_utc=excluded.updated_utc
                """,
                ("account", source, code, str(crm_value), label, int(bitrix_enum_id), now, now),
            )
        conn.commit()

    # Persist enums using actual codes (resolved by label)
    rel_code = (by_label.get(_norm_label("Relation type")) or {}).get("FIELD_NAME") or (by_label.get(_norm_label("Relation type")) or {}).get("CODE") or "UF_CRM_RELATION_TYPE"
    rel_items = get_enum_map_for(
        rel_code,
        [
            (100000006, "Client"),
            (100000004, "Potential partner"),
            (5, "Partner"),
            (200000, "Serviceman"),
            (1, "Competitor"),
            (4, "Inverstor"),
            (7, "Press"),
            (10, "Supplier"),
            (12, "Other"),
        ],
    )
    persist_company_enum("customertypecode", rel_code, rel_items)

    st_code = (by_label.get(_norm_label("State")) or {}).get("FIELD_NAME") or (by_label.get(_norm_label("State")) or {}).get("CODE") or "UF_CRM_STATECODE"
    st_items = get_enum_map_for(st_code, [(0, "Active"), (1, "Inactive")])
    persist_company_enum("statecode", st_code, st_items)

    pref_items = []
    # Create Preferred contact method field if missing
    if "UF_CRM_PREFERRED_CONTACT" not in have and _norm_label("Preferred contact method") not in by_label:
        add_company_enum(
            "UF_CRM_PREFERRED_CONTACT",
            "Preferred contact method",
            [(1, "Anny"), (2, "Email"), (3, "Phone"), (4, "Fax"), (5, "Mail")],
        )
        # refresh
        lst2 = bx.call("crm.company.userfield.list", {}) or []
        by_code = {f.get("FIELD_NAME") or f.get("CODE"): f for f in lst2 if isinstance(f, dict)}
    pref_code = (by_label.get(_norm_label("Preferred contact method")) or {}).get("FIELD_NAME") or (by_label.get(_norm_label("Preferred contact method")) or {}).get("CODE") or "UF_CRM_PREFERRED_CONTACT"
    pref_items = get_enum_map_for(
        pref_code,
        [(1, "Anny"), (2, "Email"), (3, "Phone"), (4, "Fax"), (5, "Mail")],
    )
    persist_company_enum("preferredcontactmethodcode", pref_code, pref_items)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Company/Contact custom fields and update DB mappings")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types (for DB mapping context)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    print(f"[info] SPA types: {spa_types}")

    print("[step] Ensuring Company/Contact user fields...")
    cc = ensure_company_contact_fields(bx)
    print(f"[done] Company fields: {cc.get('company')}")
    print(f"[done] Contact fields: {cc.get('contact')}")

    # Skipping creation of additional Company fields; operator provisions them.

    print("[step] Updating DB field mappings for Company/Contact and SPA type bindings...")
    update_db_mappings(conn, company_fields=cc.get("company", {}), contact_fields=cc.get("contact", {}), spa_type_map=spa_types, incident_fields=None)
    print("[done] DB updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
