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
        "SELECT type_id FROM bitrix_types WHERE logical=?", (logical,)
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
    """Translate UF code to crm.item payload key: UF_CRM_<typeId>_<FIELD> -> ufCrm<typeId>_<field>."""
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
) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}
    def _spa_field_key(code: str) -> str:
        if isinstance(code, str) and code.startswith("UF_CRM_"):
            tail = code[7:]
            parts = tail.split("_", 1)
            if len(parts) == 2:
                type_id, rest = parts
                return f"ufCrm{type_id}_{rest.lower()}"
            return "ufCrm" + tail.lower()
        return code
    for source, (uf_code, ftype) in mapping.items():
        val = data.get(source)
        # Fallbacks for createdon/modifiedon if not in payload
        if source == "createdon" and val is None:
            val = fallback_createdon
        if source == "modifiedon" and val is None:
            val = fallback_modifiedon
        if val is None:
            continue
        if ftype == "string":
            fields[_spa_field_key(uf_code)] = str(val)
        elif ftype == "datetime" or ftype == "date":
            fields[_spa_field_key(uf_code)] = str(val)
        elif ftype == "boolean":
            fields[_spa_field_key(uf_code)] = to_bool_flag(val)
        elif ftype == "enumeration":
            em = enum_map.get(source) or {}
            key = str(val).replace(" ", "")
            if key in em:
                fields[_spa_field_key(uf_code)] = int(em[key])
        # Skip crm/money here for SIM (crm relations handled after using entity_references)
    return fields


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync SIM Contracts (new_umowasimabonament) to Bitrix SPA")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument("--limit", type=int, default=500, help="Max SIMs to process; 0 means unlimited")
    ap.add_argument("--skip", type=int, default=0, help="Skip this many rows (ORDER BY id)")
    ap.add_argument("--name", help="Case-insensitive substring to match in JSON (e.g., MSISDN)")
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

    logical = "new_umowasimabonament"
    type_id = get_type_id(conn, logical)
    if not type_id:
        print("[error] SIM Contract type_id not found. Run setup scripts first.")
        return 3

    mapping = load_field_map(conn, logical)
    enum_map = load_enum_map(conn, logical)
    device_type_id = get_type_id(conn, "new_urzdzenie")

    # Determine UF code for old_id to search existing items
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
    if args.name:
        where.append("data LIKE ?")
        params.append(f"%{args.name}%")
    base_sql = f"SELECT id, data, crm_createdon, crm_modifiedon, bitrix_id FROM entities WHERE {' AND '.join(where)} ORDER BY id"
    if args.limit and args.limit > 0:
        sql = base_sql + " LIMIT ? OFFSET ?"
        params.extend([args.limit, args.skip])
        rows = conn.execute(sql, tuple(params)).fetchall()
        print(f"[info] Loaded {len(rows)} SIM rows to process (limit={args.limit}, skip={args.skip})")
    else:
        sql = base_sql + " LIMIT -1 OFFSET ?"
        params.append(args.skip)
        rows = conn.execute(sql, tuple(params)).fetchall()
        print(f"[info] Loaded {len(rows)} SIM rows to process (unlimited, skip={args.skip})")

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
                    {"entityTypeId": int(type_id), "id": int(item["existing_id"]), "fields": item["fields"]},
                )
            else:
                cmd = BitrixClient.build_cmd(
                    "crm.item.add",
                    {"entityTypeId": int(type_id), "fields": item["fields"]},
                )
            commands[k] = cmd
        chunks = bx.batch_raw(commands)
        ok_map: Dict[str, object] = {}
        err_map: Dict[str, object] = {}
        for ch in chunks:
            if isinstance(ch, dict):
                ok_part = ch.get("result") or {}
                err_part = ch.get("result_error") or {}
                if isinstance(ok_part, dict):
                    ok_map.update(ok_part)
                if isinstance(err_part, dict):
                    err_map.update(err_part)
        # Interpret results
        for k, item in key_map.items():
            rid = item["rid"]
            if item.get("existing_id"):
                if k in ok_map:
                    updated += 1
                    item["new_id_out"] = int(item["existing_id"])
                    print(f"[ok] idx={item['idx']} updated SIM old_id={rid} -> bitrix_id={item['new_id_out']}")
                else:
                    print(f"[batch-warn] idx={item['idx']} update failed for SIM old_id={rid}: {err_map.get(k)}")
                continue
            r = ok_map.get(k)
            if r is None:
                print(f"[batch-warn] idx={item['idx']} create failed for SIM old_id={rid}: {err_map.get(k)}")
                continue
            if isinstance(r, dict):
                new_id = r.get("item", {}).get("id") or r.get("result") or r.get("id")
            else:
                new_id = r
            try:
                new_id = int(new_id)
            except Exception:
                print(f"[batch-warn] idx={item['idx']} unexpected add result for SIM old_id={rid}: {r}")
                continue
            created += 1
            item["new_id_out"] = new_id
            print(f"[ok] idx={item['idx']} created SIM old_id={rid} -> bitrix_id={new_id}")
        # Persist DB updates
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
        processed += 1
        try:
            data = json.loads(data_json)
        except Exception:
            data = {}
        # Optional post-parse name filter to narrow matches
        if args.name and args.name.lower() not in (data.get("new_msisdn", "") or "").lower():
            continue
        existing_id = int(bitrix_id) if bitrix_id and str(bitrix_id).isdigit() else None
        if existing_id is None and uf_old_id:
            try:
                found = find_item_by_old_id(bx, type_id=type_id, uf_old_id=uf_old_id, old_id=rid)
            except Exception:
                found = None
            if found:
                existing_id = found

        fields = build_fields(
            data,
            mapping,
            enum_map,
            fallback_createdon=crm_createdon,
            fallback_modifiedon=crm_modifiedon,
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

        # Handle CRM relation fields using extracted references when available
        refs = fetch_refs(conn, logical, rid)
        # usedbycompany: new_zkimjestumowaid -> COMPANY (UF link) + core companyId for dependencies
        if "new_zkimjestumowaid" in mapping and "new_zkimjestumowaid" in refs:
            uf_code, ftype = mapping["new_zkimjestumowaid"]
            to_entity, to_id = refs["new_zkimjestumowaid"]
            if to_entity in ("account", "company"):
                co_id = get_bitrix_id(conn, "account", to_id)
                if co_id:
                    fields[_spa_field_key(uf_code)] = f"CO_{int(co_id)}"
                    # Also set core client binding so SIM appears under Company dependencies
                    fields["companyId"] = int(co_id)
        # indevice: new_gdziezainstid -> DYNAMIC_<typeId>:<id>
        if device_type_id and "new_gdziezainstid" in mapping and "new_gdziezainstid" in refs:
            uf_code, ftype = mapping["new_gdziezainstid"]
            to_entity, to_id = refs["new_gdziezainstid"]
            if to_entity == "new_urzdzenie":
                dev_id = get_bitrix_id(conn, "new_urzdzenie", to_id)
                if dev_id:
                    fields[_spa_field_key(uf_code)] = f"DYNAMIC_{int(device_type_id)}:{int(dev_id)}"

        # Title is often required; use MSISDN or fallback to id
        if not str(fields.get("title") or "").strip():
            title = None
            if isinstance(data.get("new_msisdn"), str) and data.get("new_msisdn").strip():
                title = data.get("new_msisdn").strip()
            elif isinstance(data.get("new_numerseryjnykarty"), str) and data.get("new_numerseryjnykarty").strip():
                title = data.get("new_numerseryjnykarty").strip()
            else:
                title = f"SIM {rid}"
            fields["title"] = title

        if args.dry_run:
            print(f"[dry] idx={idx} {'update' if existing_id else 'create'} SIM old_id={rid} fields={list(fields.keys())}")
            continue

        pending.append({
            "idx": idx,
            "rid": rid,
            "existing_id": int(existing_id) if existing_id else None,
            "fields": fields,
        })
        if len(pending) >= batch_size:
            flush_batch()

    # Flush remaining batch and commit
    flush_batch()
    conn.commit()
    print(f"[done] SIMs processed={processed}, created={created}, updated={updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
