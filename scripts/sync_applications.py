from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Dict, Optional, Tuple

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
    return {src: (bf, (bftype or "")) for (src, bf, bftype) in rows}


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
    bx: BitrixClient,
    *,
    type_id: int,
    uf_old_id: str,
    old_id: str,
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
    except BitrixError:
        return None
    items = []
    if isinstance(res, dict):
        items = res.get("items") or res.get("result") or []
    elif isinstance(res, list):
        items = res
    if items:
        iid = items[0].get("id") or items[0].get("ID")
        return int(iid) if iid is not None else None
    return None


def fetch_refs(conn: sqlite3.Connection, logical: str, rid: str) -> Dict[str, Tuple[str, str]]:
    refs: Dict[str, Tuple[str, str]] = {}
    rows = conn.execute(
        """
        SELECT field, to_entity, to_id
          FROM entity_references
         WHERE from_entity=? AND from_id=?
        """,
        (logical, rid),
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


def to_bool_flag(v: Any) -> str:
    if isinstance(v, bool):
        return "Y" if v else "N"
    if isinstance(v, (int, float)):
        return "Y" if v != 0 else "N"
    s = str(v).strip().lower()
    return "Y" if s in ("1", "y", "yes", "true", "t") else "N"


def _spa_field_key(code: str) -> str:
    """Translate UF code to crm.item.* payload key.

    Example: 'UF_CRM_30_APPNAME' -> 'ufCrm30_appname'
    Leaves non-UF codes intact (e.g., 'companyId', 'contactId').
    """
    if isinstance(code, str) and code.startswith("UF_CRM_"):
        tail = code[7:]
        parts = tail.split("_", 1)
        if len(parts) == 2:
            type_id, rest = parts
            return f"ufCrm{type_id}_{rest.lower()}"
        return "ufCrm" + tail.lower()
    return code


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

    # Title preference: new_name, then app name/number
    if isinstance(data.get("new_name"), str) and data.get("new_name").strip():
        fields["title"] = data.get("new_name").strip()
    elif isinstance(data.get("new_aplikacjanumernazwa2"), str) and data.get("new_aplikacjanumernazwa2").strip():
        fields["title"] = data.get("new_aplikacjanumernazwa2").strip()

    for source, (uf_code, ftype) in mapping.items():
        val = data.get(source)

        if source == "createdon" and val is None:
            val = fallback_createdon
        if source == "modifiedon" and val is None:
            val = fallback_modifiedon
        if source in ("createdby", "modifiedby") and isinstance(val, dict):
            val = val.get("name")

        if ftype == "crm":
            to = refs.get(source)
            if not to:
                continue
            to_entity, to_id = to
            if to_entity in ("account", "company"):
                co_id = get_bitrix_id(conn, "account", to_id)
                if co_id:
                    fields[_spa_field_key(uf_code)] = f"CO_{int(co_id)}"
            elif to_entity in ("contact",):
                c_id = get_bitrix_id(conn, "contact", to_id)
                if c_id:
                    fields[_spa_field_key(uf_code)] = f"C_{int(c_id)}"
            else:
                type_id = dynamic_type_map.get(to_entity)
                di = get_bitrix_id(conn, to_entity, to_id)
                if type_id and di:
                    fields[_spa_field_key(uf_code)] = f"DYNAMIC_{int(type_id)}:{int(di)}"
            continue

        if val is None:
            continue

        if ftype == "string":
            sval = str(val).strip()
            if sval:
                fields[_spa_field_key(uf_code)] = sval
        elif ftype in ("datetime", "date"):
            fields[_spa_field_key(uf_code)] = str(val)
        elif ftype == "boolean":
            fields[_spa_field_key(uf_code)] = to_bool_flag(val)
        elif ftype == "integer":
            try:
                fields[_spa_field_key(uf_code)] = int(val)
            except Exception:
                pass
        elif ftype == "money":
            try:
                fields[_spa_field_key(uf_code)] = str(float(val))
            except Exception:
                fields[_spa_field_key(uf_code)] = str(val)
        elif ftype == "enumeration":
            em = enum_map.get(source) or {}
            key = str(val).replace(" ", "")
            if key in em:
                fields[_spa_field_key(uf_code)] = int(em[key])
    return fields


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync Application SPA (new_dostpdogpsguardian) to Bitrix")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument("--limit", type=int, default=500, help="Max Application records to process; 0 means unlimited")
    ap.add_argument("--skip", type=int, default=0, help="Skip this many rows (ordered by id)")
    ap.add_argument("--name", help="Case-insensitive substring to match against new_name/appname")
    ap.add_argument("--filter", help="Substring filter applied to raw JSON payload (SQL LIKE)")
    ap.add_argument("--only-missing", action="store_true", help="Only process rows without bitrix_id (default)")
    ap.add_argument("--include-updates", action="store_true", help="Also update rows with existing bitrix_id")
    ap.add_argument("--dry-run", action="store_true", help="No writes to Bitrix")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    logical = "new_dostpdogpsguardian"
    type_id = get_type_id(conn, logical)
    if not type_id:
        print("[error] Application type_id not found. Run setup_application_fields.py first.")
        return 3
    else:
        try:
            print(f"[info] Application entityTypeId={int(type_id)}")
        except Exception:
            print(f"[info] Application entityTypeId={type_id}")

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
    params: list[Any] = [logical]
    if args.only_missing and not args.include_updates:
        where.append("(bitrix_id IS NULL OR bitrix_id='')")
    if args.filter:
        where.append("data LIKE ?")
        params.append(f"%{args.filter}%")
    if args.name:
        where.append("data LIKE ?")
        params.append(f"%{args.name}%")

    base_sql = f"SELECT id, data, crm_createdon, crm_modifiedon, bitrix_id FROM entities WHERE {' AND '.join(where)} ORDER BY id"
    if args.limit and args.limit > 0:
        sql = base_sql + " LIMIT ? OFFSET ?"
        params.extend([args.limit, args.skip])
        rows = conn.execute(sql, tuple(params)).fetchall()
        print(f"[info] Loaded {len(rows)} Application rows to process (limit={args.limit}, skip={args.skip})")
    else:
        sql = base_sql + " LIMIT -1 OFFSET ?"
        params.append(args.skip)
        rows = conn.execute(sql, tuple(params)).fetchall()
        print(f"[info] Loaded {len(rows)} Application rows to process (unlimited, skip={args.skip})")
    if args.skip:
        print(f"[info] Starting at global index {args.skip + 1} (skip={args.skip})")

    processed = created = updated = 0
    batch_size = int(os.getenv("BITRIX_BATCH_SIZE", "50"))
    pending: list[dict] = []

    def flush_batch():
        nonlocal created, updated
        if not pending:
            return
        commands: Dict[str, str] = {}
        key_map: Dict[str, dict] = {}
        for i, item in enumerate(pending):
            k = f"i{i}"
            key_map[k] = item
            if item.get("existing_id"):
                cmd = BitrixClient.build_cmd(
                    "crm.item.update",
                    {
                        "entityTypeId": int(type_id),
                        "id": int(item["existing_id"]),
                        "fields": item["fields"],
                    },
                )
            else:
                cmd = BitrixClient.build_cmd(
                    "crm.item.add",
                    {"entityTypeId": int(type_id), "fields": item["fields"]},
                )
            commands[k] = cmd
        # Use raw batch to capture per-call errors as well
        chunks = bx.batch_raw(commands)
        ok_map: Dict[str, object] = {}
        err_map: Dict[str, object] = {}
        for ch in chunks:
            # batch_raw returns the top-level 'result' object for the batch call
            # which contains 'result' and 'result_error' maps keyed by our command keys
            if isinstance(ch, dict):
                ok_part = ch.get("result") or {}
                err_part = ch.get("result_error") or {}
                if isinstance(ok_part, dict):
                    ok_map.update(ok_part)
                if isinstance(err_part, dict):
                    err_map.update(err_part)
        # Process results
        for k, item in key_map.items():
            rid = item["rid"]
            if item.get("existing_id"):
                if k in ok_map:
                    updated += 1
                    item["new_id_out"] = int(item["existing_id"])
                    print(f"[ok] idx={item['idx']} updated Application old_id={rid} -> bitrix_id={item['new_id_out']}")
                else:
                    print(f"[batch-warn] idx={item['idx']} update failed for old_id={rid}: {err_map.get(k)}")
                continue
            # add path
            r = ok_map.get(k)
            if r is None:
                print(f"[batch-warn] idx={item['idx']} create failed for old_id={rid}: {err_map.get(k)}")
                continue
            if isinstance(r, dict):
                new_id = r.get("item", {}).get("id") or r.get("result") or r.get("id")
            else:
                new_id = r
            try:
                new_id = int(new_id)
            except Exception:
                print(f"[batch-warn] idx={item['idx']} unexpected add result for old_id={rid}: {r}")
                continue
            created += 1
            item["new_id_out"] = new_id
            print(f"[ok] idx={item['idx']} created Application old_id={rid} -> bitrix_id={new_id}")
        # persist DB updates for items having new_id_out
        for item in pending:
            if "new_id_out" not in item:
                continue
            conn.execute(
                """
                UPDATE entities
                   SET bitrix_id=?, bitrix_entity='dynamic', bitrix_type_id=?, bitrix_last_sync=?
                 WHERE id=?
                """,
                (str(int(item["new_id_out"])), int(type_id), now_iso(), item["rid"]),
            )
        pending.clear()

    for offset, (rid, data_json, crm_createdon, crm_modifiedon, bitrix_id) in enumerate(rows, start=1):
        idx = args.skip + offset
        try:
            data = json.loads(data_json)
        except Exception:
            data = {}

        # Additional name filter after parsing
        if args.name:
            candidate = None
            if isinstance(data.get("new_name"), str):
                candidate = data.get("new_name")
            elif isinstance(data.get("new_aplikacjanumernazwa2"), str):
                candidate = data.get("new_aplikacjanumernazwa2")
            if not candidate or args.name.lower() not in candidate.lower():
                continue

        existing_id = int(bitrix_id) if bitrix_id and str(bitrix_id).isdigit() else None
        if existing_id is None and uf_old_id:
            found = find_item_by_old_id(bx, type_id=int(type_id), uf_old_id=uf_old_id, old_id=rid)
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
        # Also bind Company via core client field so Application appears in Company dependencies
        if "new_uytkownikaid" in refs:
            to_entity, to_id = refs["new_uytkownikaid"]
            if to_entity in ("account", "company"):
                co_id = get_bitrix_id(conn, "account", to_id)
                if co_id:
                    fields["companyId"] = int(co_id)
        # Ensure title exists (Bitrix often requires it)
        if "title" not in fields or not str(fields.get("title") or "").strip():
            fields["title"] = f"Application {rid}"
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

        processed += 1

        if args.dry_run:
            print(
                f"[dry] idx={idx} {'update' if existing_id else 'create'} Application old_id={rid} fields={list(fields.keys())}"
            )
            continue

        # Queue in batch
        pending.append({
            "idx": idx,
            "rid": rid,
            "existing_id": int(existing_id) if existing_id else None,
            "fields": fields,
        })
        if len(pending) >= batch_size:
            flush_batch()

    # Flush remaining
    flush_batch()
    conn.commit()
    print(f"[done] Applications processed={processed}, created={created}, updated={updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
