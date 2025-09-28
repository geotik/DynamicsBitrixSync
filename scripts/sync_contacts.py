from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Dict, Any, Optional, Tuple

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient, BitrixError


def now_iso() -> str:
    import datetime

    return (
        datetime.datetime.utcnow()
        .replace(tzinfo=datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def load_contact_uf_map(conn: sqlite3.Connection) -> Dict[str, str]:
    rows = conn.execute(
        """
        SELECT source_field, bitrix_field
          FROM bitrix_field_map
         WHERE our_entity='contact'
        """
    ).fetchall()
    return {src: uf for (src, uf) in rows}


def get_contact_name(data: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    fn = data.get("firstname") or data.get("firstName") or data.get("FirstName")
    ln = data.get("lastname") or data.get("lastName") or data.get("LastName")
    mn = data.get("middlename") or data.get("middleName") or data.get("MiddleName")
    full = data.get("fullname") or data.get("fullName") or data.get("FullName")
    if (not fn or not ln) and isinstance(full, str) and full.strip():
        parts = [p for p in full.strip().split() if p]
        if len(parts) == 1:
            fn = parts[0]
            ln = None
        elif len(parts) >= 2:
            fn = parts[0]
            ln = parts[-1]
            if len(parts) > 2:
                mn = " ".join(parts[1:-1])
    return (
        (fn.strip() if isinstance(fn, str) else None),
        (ln.strip() if isinstance(ln, str) else None),
        (mn.strip() if isinstance(mn, str) else None),
    )


def get_contact_email_phone(data: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    email = None
    phone = None
    for k in ("emailaddress1", "email", "Email", "EMAIL"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            email = v.strip()
            break
    for k in ("mobilephone", "telephone1", "phone", "Phone", "PHONE"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            phone = v.strip()
            break
    return email, phone


def find_contact_by_old_id(bx: BitrixClient, uf_old_id: str, old_id: str) -> Optional[int]:
    try:
        res = bx.call(
            "crm.contact.list",
            {
                "filter": {uf_old_id: old_id},
                "select": ["ID", uf_old_id, "NAME", "LAST_NAME"],
                "start": 0,
            },
        )
        if isinstance(res, dict):
            items = res.get("items") or res.get("result") or []
        else:
            items = res or []
        if items:
            it0 = items[0]
            cid = it0.get("ID") or it0.get("id")
            return int(cid) if cid is not None else None
    except BitrixError:
        return None
    return None


def resolve_company_for_contact(conn: sqlite3.Connection, data: Dict[str, Any]) -> Optional[int]:
    # Try parentcustomerid / accountid (Dynamics often uses parentcustomerid for Contact)
    comp_id = None
    for k in ("parentcustomerid", "accountid", "parentCustomerId", "AccountId"):
        v = data.get(k)
        if isinstance(v, dict) and v.get("id"):
            comp_id = v.get("id")
            break
        if isinstance(v, str) and v:
            comp_id = v
            break
    if not comp_id:
        return None
    row = conn.execute(
        "SELECT bitrix_id FROM entities WHERE id=? AND entity='account' AND bitrix_id IS NOT NULL",
        (comp_id,),
    ).fetchone()
    if row and row[0]:
        try:
            return int(row[0])
        except Exception:
            return None
    return None


def add_or_update_contact(
    bx: BitrixClient,
    *,
    name_tuple: Tuple[Optional[str], Optional[str], Optional[str]],
    email: Optional[str],
    phone: Optional[str],
    company_id: Optional[int],
    assigned_by_id: Optional[int],
    old_id: str,
    uf_map: Dict[str, str],
    createdon: Optional[str],
    modifiedon: Optional[str],
    createdby_name: Optional[str],
    modifiedby_name: Optional[str],
    existing_id: Optional[int],
) -> int:
    fn, ln, mn = name_tuple
    fields: Dict[str, Any] = {}
    if fn:
        fields["NAME"] = fn
    if ln:
        fields["LAST_NAME"] = ln
    if mn:
        fields["SECOND_NAME"] = mn
    if email:
        fields["EMAIL"] = [{"VALUE": email, "VALUE_TYPE": "WORK"}]
    if phone:
        fields["PHONE"] = [{"VALUE": phone, "VALUE_TYPE": "WORK"}]
    if company_id:
        fields["COMPANY_ID"] = int(company_id)
    # Owner/Responsible
    if assigned_by_id:
        fields["ASSIGNED_BY_ID"] = int(assigned_by_id)

    # Old CRM UFs
    if uf_map.get("id"):
        fields[uf_map["id"]] = old_id
    if createdon and uf_map.get("createdon"):
        fields[uf_map["createdon"]] = createdon
    if modifiedon and uf_map.get("modifiedon"):
        fields[uf_map["modifiedon"]] = modifiedon
    if createdby_name and uf_map.get("old_createdby_name"):
        fields[uf_map["old_createdby_name"]] = createdby_name
    if modifiedby_name and uf_map.get("old_modifiedby_name"):
        fields[uf_map["old_modifiedby_name"]] = modifiedby_name

    if existing_id:
        bx.call("crm.contact.update", {"id": int(existing_id), "fields": fields})
        return int(existing_id)
    contact_id = bx.call(
        "crm.contact.add", {"fields": fields, "params": {"REGISTER_SONET_EVENT": "N"}}
    )
    if isinstance(contact_id, dict):
        contact_id = contact_id.get("result") or contact_id.get("ID") or contact_id.get("id")
    return int(contact_id)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync Contacts from SQLite to Bitrix")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument("--limit", type=int, default=500, help="Max contacts to process")
    ap.add_argument("--skip", type=int, default=0, help="Skip this many rows (ORDER BY id)")
    ap.add_argument("--name", help="Case-insensitive substring to match contact JSON (fullname/firstname/lastname)")
    ap.add_argument("--only-missing", action="store_true", help="Only create records with no bitrix_id (default)")
    ap.add_argument("--include-updates", action="store_true", help="Also update records with existing bitrix_id")
    ap.add_argument("--dry-run", action="store_true", help="No writes to Bitrix")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    uf_map = load_contact_uf_map(conn)
    if not uf_map:
        print("[warn] No contact UF mappings found in bitrix_field_map; running with default UF_CRM_OLD_* codes")
        uf_map = {}
    # Ensure defaults for OLD_* UFs if specific keys are missing
    uf_map.setdefault("id", "UF_CRM_OLD_ID")
    uf_map.setdefault("createdon", "UF_CRM_OLD_CREATEDON")
    uf_map.setdefault("modifiedon", "UF_CRM_OLD_MODIFIEDON")
    uf_map.setdefault("old_createdby_name", "UF_CRM_OLD_CREATEDBY_NAME")
    uf_map.setdefault("old_modifiedby_name", "UF_CRM_OLD_MODIFIEDBY_NAME")

    where = ["entity='contact'"]
    if args.only_missing and not args.include_updates:
        where.append("(bitrix_id IS NULL OR bitrix_id='')")
    params: list = []
    if args.name:
        where.append("data LIKE ?")
        params.append(f"%{args.name}%")
    if args.limit and args.limit > 0:
        sql = f"SELECT id, data, crm_createdon, crm_modifiedon, bitrix_id FROM entities WHERE {' AND '.join(where)} ORDER BY id LIMIT ? OFFSET ?"
        params.extend([args.limit, args.skip])
        rows = conn.execute(sql, tuple(params)).fetchall()
        print(f"[info] Loaded {len(rows)} contact rows to process (limit={args.limit}, skip={args.skip})")
    else:
        # Unlimited: use LIMIT -1 with offset to stream all rows
        sql = f"SELECT id, data, crm_createdon, crm_modifiedon, bitrix_id FROM entities WHERE {' AND '.join(where)} ORDER BY id LIMIT -1 OFFSET ?"
        params.append(args.skip)
        rows = conn.execute(sql, tuple(params)).fetchall()
        print(f"[info] Loaded {len(rows)} contact rows to process (unlimited, skip={args.skip})")
    if args.skip:
        print(f"[info] Starting at global index {args.skip + 1} (skip={args.skip})")

    processed = created = updated = 0
    for rid, data_json, crm_createdon, crm_modifiedon, bitrix_id in rows:
        processed += 1
        idx = args.skip + processed
        try:
            data = json.loads(data_json)
        except Exception:
            data = {}
        name_tuple = get_contact_name(data)
        email, phone = get_contact_email_phone(data)
        # Basic email validation to avoid Bitrix 400 errors
        def is_valid_email(val: str) -> bool:
            import re
            return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", val))
        if email and not is_valid_email(email):
            email = None
        company_id = resolve_company_for_contact(conn, data)
        # Owner GUID -> Bitrix user id mapping (fallback to 1)
        OWNER_MAP: Dict[str, int] = {
            "673CECAE-E04D-E811-962B-00155D02140B": 4,
            "78414356-99E0-EB11-9F03-00155DB26A0C": 22,
            "2D2D54C8-18C6-E811-B90D-00155DB2200A": 42,
            "C298A1E9-71E7-E511-9358-00155DB23A09": 44,
            "EB75A02D-3325-ED11-AA18-00155DB26A0C": 50,
            "95BF7D7D-70E2-EC11-AA18-00155DB26A0C": 56,
            "766CCD6E-BFE8-ED11-8277-00155DB26A0C": 98,
            "0CF3B369-7720-EF11-89E1-00155DB26A0C": 100,
            "B581BBD9-7CCC-EF11-9E41-00155DB26A0C": 108,
            "5B74C34E-483D-F011-9E41-00155DB26A0C": 110,
            "B241A093-8EE0-EB11-9F03-00155DB26A0C": 38,
            "83A190C3-3317-E811-B504-00155D02140B": 112,
        }
        owner = data.get("ownerid")
        owner_guid = owner.get("id") if isinstance(owner, dict) else owner
        assigned_by_id = int(OWNER_MAP.get(str(owner_guid).upper(), 1)) if owner_guid else 1
        existing_id = int(bitrix_id) if bitrix_id and str(bitrix_id).isdigit() else None
        # If no existing id, try find by UF old_id if available
        if existing_id is None and uf_map.get("id"):
            try:
                found = find_contact_by_old_id(bx, uf_map["id"], rid)
            except Exception:
                found = None
            if found:
                existing_id = found

        createdby_name = data.get("createdby", {}).get("name") if isinstance(data.get("createdby"), dict) else None
        modifiedby_name = data.get("modifiedby", {}).get("name") if isinstance(data.get("modifiedby"), dict) else None

        if args.dry_run:
            print(
                f"[dry] idx={idx} {'update' if existing_id else 'create'} Contact old_id={rid} name={name_tuple} email={email} phone={phone} company_id={company_id}"
            )
            continue

        try:
            new_id = add_or_update_contact(
                bx,
                name_tuple=name_tuple,
                email=email,
                phone=phone,
                company_id=company_id,
                assigned_by_id=assigned_by_id,
                old_id=rid,
                uf_map=uf_map,
                createdon=crm_createdon,
                modifiedon=crm_modifiedon,
                createdby_name=createdby_name,
                modifiedby_name=modifiedby_name,
                existing_id=existing_id,
            )
        except BitrixError as e:
            print(f"[error] idx={idx} Contact add/update failed: old_id={rid} name={name_tuple} email={email} err={e}")
            print(f"[hint] To retry this row use --skip {idx - 1}; to skip it use --skip {idx}")
            continue
        if existing_id:
            updated += 1
            print(f"[ok] idx={idx} updated contact old_id={rid} -> bitrix_id={new_id}")
        else:
            created += 1
            print(f"[ok] idx={idx} created contact old_id={rid} -> bitrix_id={new_id}")
        conn.execute(
            """
            UPDATE entities
               SET bitrix_id=?, bitrix_entity='contact', bitrix_type_id=NULL, bitrix_last_sync=?
             WHERE id=?
            """,
            (str(new_id), now_iso(), rid),
        )

    conn.commit()
    print(f"[done] Contacts processed={processed}, created={created}, updated={updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
