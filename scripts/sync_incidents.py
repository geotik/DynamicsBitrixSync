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


def get_type_id(conn: sqlite3.Connection, logical: str) -> Optional[int]:
    row = conn.execute(
        "SELECT type_id FROM bitrix_types WHERE logical=?",
        (logical,),
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def load_field_map(conn: sqlite3.Connection, logical: str) -> Dict[str, Tuple[str, str]]:
    rows = conn.execute(
        """
        SELECT source_field, bitrix_field, bitrix_field_type
          FROM bitrix_field_map
         WHERE our_entity=?
        """,
        (logical,),
    ).fetchall()
    return {src: (bf, bftype or "") for (src, bf, bftype) in rows}


def load_enum_map(conn: sqlite3.Connection, logical: str) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    rows = conn.execute(
        """
        SELECT source_field, crm_value, bitrix_enum_id
          FROM bitrix_enum_options
         WHERE our_entity=?
        """,
        (logical,),
    ).fetchall()
    for source_field, crm_value, bitrix_enum_id in rows:
        out.setdefault(source_field, {})[str(crm_value).replace(" ", "")] = int(bitrix_enum_id)
    return out


def load_type_map(conn: sqlite3.Connection) -> Dict[str, int]:
    rows = conn.execute(
        "SELECT logical, type_id FROM bitrix_types WHERE type_id IS NOT NULL"
    ).fetchall()
    return {logical: int(tid) for logical, tid in rows}


def find_item_by_old_id(
    bx: BitrixClient, *, type_id: int, uf_old_id: str, old_id: str
) -> Optional[int]:
    try:
        res = bx.call(
            "crm.item.list",
            {
                "entityTypeId": int(type_id),
                "filter": {uf_old_id: old_id},
                "select": ["id", uf_old_id],
                "start": 0,
            },
        )
        items = []
        if isinstance(res, dict):
            items = res.get("items") or res.get("result") or []
        elif isinstance(res, list):
            items = res
        if items:
            iid = items[0].get("id") or items[0].get("ID")
            return int(iid) if iid is not None else None
    except BitrixError:
        return None
    return None


def to_bool_flag(v: Any) -> str:
    if isinstance(v, bool):
        return "Y" if v else "N"
    if isinstance(v, (int, float)):
        return "Y" if v != 0 else "N"
    s = str(v).strip().lower()
    return "Y" if s in ("1", "y", "yes", "true", "t") else "N"


def _spa_field_key(code: str) -> str:
    if isinstance(code, str) and code.startswith("UF_CRM_"):
        tail = code[7:]
        parts = tail.split("_", 1)
        if len(parts) == 2:
            type_id, rest = parts
            return f"ufCrm{type_id}_{rest.lower()}"
        return "ufCrm" + tail.lower()
    return code

def fetch_refs(conn: sqlite3.Connection, from_entity: str, from_id: str) -> Dict[str, Tuple[str, str]]:
    refs: Dict[str, Tuple[str, str]] = {}
    rows = conn.execute(
        """
        SELECT field, to_entity, to_id
          FROM entity_references
         WHERE from_entity=? AND from_id=?
        """,
        (from_entity, from_id),
    ).fetchall()
    for field, to_entity, to_id in rows:
        refs[field] = (to_entity, to_id)
    return refs


def get_bitrix_id(conn: sqlite3.Connection, entity: str, rid: str) -> Optional[int]:
    row = conn.execute(
        "SELECT bitrix_id FROM entities WHERE entity=? AND id=? AND bitrix_id IS NOT NULL",
        (entity, rid),
    ).fetchone()
    if row and row[0]:
        try:
            return int(row[0])
        except Exception:
            return None
    return None


def build_fields(
    data: Dict[str, Any],
    mapping: Dict[str, Tuple[str, str]],
    enum_map: Dict[str, Dict[str, int]],
    *,
    fallback_createdon: Optional[str],
    fallback_modifiedon: Optional[str],
    dynamic_type_map: Dict[str, int],
    refs: Dict[str, Tuple[str, str]],
    conn: sqlite3.Connection,
) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}

    # Title heuristic: ticketnumber or description
    tnum = data.get("ticketnumber") or data.get("TicketNumber") or data.get("Ticketnumber")
    desc = data.get("description") or data.get("Description")
    if isinstance(tnum, str) and tnum.strip():
        fields["title"] = tnum.strip()
    elif isinstance(desc, str) and desc.strip():
        fields["title"] = (desc.strip()[:80])

    for source, (bitrix_field, ftype) in mapping.items():
        val = data.get(source)
        if source == "createdon" and val is None:
            val = fallback_createdon
        if source == "modifiedon" and val is None:
            val = fallback_modifiedon

        # Core company/contact bindings
        if ftype == "core_company":
            to = refs.get("accountid") or refs.get(source)
            if to:
                co_id = get_bitrix_id(conn, "account", to[1])
                if co_id:
                    fields["companyId"] = int(co_id)
            continue
        if ftype == "core_contact":
            to = refs.get("contactid") or refs.get(source)
            if to:
                c_id = get_bitrix_id(conn, "contact", to[1])
                if c_id:
                    fields["contactId"] = int(c_id)
            continue

        if ftype == "crm":
            to = refs.get(source)
            if not to:
                continue
            to_entity, to_id = to
            if to_entity in ("account", "company"):
                co_id = get_bitrix_id(conn, "account", to_id)
                if co_id:
                    fields[_spa_field_key(bitrix_field)] = f"CO_{int(co_id)}"
            elif to_entity in ("contact",):
                c_id = get_bitrix_id(conn, "contact", to_id)
                if c_id:
                    # responsiblecontactid is multiple; Bitrix supports arrays, but single string is accepted
                    fields[_spa_field_key(bitrix_field)] = f"C_{int(c_id)}"
            else:
                type_id = dynamic_type_map.get(to_entity)
                di = get_bitrix_id(conn, to_entity, to_id)
                if type_id and di:
                    fields[_spa_field_key(bitrix_field)] = f"DYNAMIC_{int(type_id)}:{int(di)}"
            continue

        if val is None:
            continue
        if ftype == "string":
            fields[_spa_field_key(bitrix_field)] = str(val)
        elif ftype in ("datetime", "date"):
            fields[_spa_field_key(bitrix_field)] = str(val)
        elif ftype == "boolean":
            fields[_spa_field_key(bitrix_field)] = to_bool_flag(val)
        elif ftype == "integer":
            try:
                fields[_spa_field_key(bitrix_field)] = int(val)
            except Exception:
                pass
        elif ftype == "money":
            try:
                fields[_spa_field_key(bitrix_field)] = str(float(val))
            except Exception:
                fields[_spa_field_key(bitrix_field)] = str(val)
        elif ftype == "enumeration":
            em = enum_map.get(source) or {}
            key = str(val).replace(" ", "")
            if key in em:
                fields[_spa_field_key(bitrix_field)] = int(em[key])
    return fields


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync Incidents to Bitrix SPA")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument("--limit", type=int, default=500, help="Max Incidents to process")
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

    logical = "incident"
    type_id = get_type_id(conn, logical)
    if not type_id:
        print("[error] Incident type_id not found. Run setup scripts first.")
        return 3

    mapping = load_field_map(conn, logical)
    enum_map = load_enum_map(conn, logical)
    dynamic_type_map = load_type_map(conn)
    uf_old_id = mapping.get("id", (None, ""))[0]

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

    where = ["entity=?"]
    params = [logical]
    if args.only_missing and not args.include_updates:
        where.append("(bitrix_id IS NULL OR bitrix_id='')")
    sql = f"SELECT id, data, crm_createdon, crm_modifiedon, bitrix_id FROM entities WHERE {' AND '.join(where)} LIMIT ?"
    params.append(args.limit)
    rows = conn.execute(sql, params).fetchall()
    print(f"[info] Loaded {len(rows)} Incident rows to process")

    processed = created = updated = 0
    for rid, data_json, crm_createdon, crm_modifiedon, bitrix_id in rows:
        processed += 1
        try:
            data = json.loads(data_json)
        except Exception:
            data = {}
        existing_id = int(bitrix_id) if bitrix_id and str(bitrix_id).isdigit() else None
        if existing_id is None and uf_old_id:
            try:
                found = find_item_by_old_id(bx, type_id=type_id, uf_old_id=uf_old_id, old_id=rid)
            except Exception:
                found = None
            if found:
                existing_id = found

        refs = fetch_refs(conn, logical, rid)
        fields = build_fields(
            data,
            mapping,
            enum_map,
            fallback_createdon=crm_createdon,
            fallback_modifiedon=crm_modifiedon,
            dynamic_type_map=dynamic_type_map,
            refs=refs,
            conn=conn,
        )
        # Owner -> assignedById for SPA items
        owner = data.get("ownerid")
        owner_guid = owner.get("id") if isinstance(owner, dict) else owner
        if owner_guid:
            try:
                fields["assignedById"] = int(OWNER_MAP.get(str(owner_guid).upper(), 1))
            except Exception:
                fields["assignedById"] = 1
        else:
            fields["assignedById"] = 1

        if args.dry_run:
            print(f"[dry] {'update' if existing_id else 'create'} Incident old_id={rid} fields={list(fields.keys())}")
            continue

        if existing_id:
            bx.call(
                "crm.item.update",
                {"entityTypeId": int(type_id), "id": int(existing_id), "fields": fields},
            )
            updated += 1
            new_id = int(existing_id)
        else:
            res = bx.call(
                "crm.item.add",
                {"entityTypeId": int(type_id), "fields": fields},
            )
            if isinstance(res, dict):
                new_id = res.get("item", {}).get("id") or res.get("result") or res.get("id")
            else:
                new_id = res
            new_id = int(new_id)
            created += 1

        conn.execute(
            """
            UPDATE entities
               SET bitrix_id=?, bitrix_entity='dynamic', bitrix_type_id=?, bitrix_last_sync=?
             WHERE id=?
            """,
            (str(new_id), int(type_id), now_iso(), rid),
        )

    conn.commit()
    print(f"[done] Incidents processed={processed}, created={created}, updated={updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
