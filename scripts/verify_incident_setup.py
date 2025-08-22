from __future__ import annotations

import argparse
import os
import sqlite3
from typing import Dict, List, Tuple
from pathlib import Path
import sys

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dynamics_sync.bitrix import BitrixClient
except Exception:  # optional; only needed when --verify-bitrix is used
    BitrixClient = None  # type: ignore


def open_db(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_incident_type_id(conn: sqlite3.Connection) -> int | None:
    cur = conn.execute("SELECT type_id FROM bitrix_types WHERE logical='incident'")
    row = cur.fetchone()
    if row and row[0]:
        return int(row[0])
    # fallback: probe entities table
    row = conn.execute(
        "SELECT bitrix_type_id FROM entities WHERE entity='incident' AND bitrix_type_id IS NOT NULL LIMIT 1"
    ).fetchone()
    return int(row[0]) if row and row[0] else None


def print_field_mappings(conn: sqlite3.Connection) -> None:
    print("== Incident field mappings (bitrix_field_map) ==")
    rows = conn.execute(
        """
        SELECT source_field, bitrix_field, bitrix_field_type, bitrix_type_id
          FROM bitrix_field_map
         WHERE our_entity='incident'
         ORDER BY source_field
        """
    ).fetchall()
    if not rows:
        print("(none)")
        return
    for source_field, bitrix_field, bitrix_field_type, bitrix_type_id in rows:
        print(f"- {source_field:18s} -> {bitrix_field:35s} ({bitrix_field_type}), typeId={bitrix_type_id}")


def print_enum_options(conn: sqlite3.Connection) -> None:
    print("\n== Incident enum options (bitrix_enum_options) ==")
    have = conn.execute(
        "SELECT COUNT(1) FROM bitrix_enum_options WHERE our_entity='incident'"
    ).fetchone()[0]
    if not have:
        print("(none)")
        return
    fields = [r[0] for r in conn.execute(
        "SELECT DISTINCT source_field FROM bitrix_enum_options WHERE our_entity='incident' ORDER BY 1"
    ).fetchall()]
    for sf in fields:
        print(f"- {sf}:")
        rows = conn.execute(
            """
            SELECT crm_value, label, bitrix_enum_id
              FROM bitrix_enum_options
             WHERE our_entity='incident' AND source_field=?
             ORDER BY CAST(crm_value AS INTEGER), crm_value
            """,
            (sf,),
        ).fetchall()
        for crm_value, label, bitrix_enum_id in rows:
            print(f"    {crm_value:>12s} -> {label} (id={bitrix_enum_id})")


def verify_in_bitrix(type_id: int, webhook: str) -> None:
    if BitrixClient is None:
        print("Bitrix client not available; skipping remote verification.")
        return
    bx = BitrixClient(webhook)
    entity_id = f"CRM_{type_id}"
    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []

    def flatten(payload):
        out = []
        if isinstance(payload, dict):
            sub = payload.get("fields") or payload.get("items") or payload.get("result") or payload.get("userFields")
            if sub is not None:
                out.extend(flatten(sub))
        elif isinstance(payload, list):
            for it in payload:
                if isinstance(it, dict):
                    out.append(it)
        return out

    fields = [f for f in flatten(raw) if f.get("entityId") == entity_id or not f.get("entityId")]
    by_name = {f.get("fieldName") or f.get("name"): f for f in fields}
    print("\n== Bitrix userfieldconfig for Incident ==")
    for key in [
        "UF_CRM_%d_OLD_ID" % type_id,
        "UF_CRM_%d_OLD_CREATEDON" % type_id,
        "UF_CRM_%d_OLD_MODIFIEDON" % type_id,
        "UF_CRM_%d_TICKETNUMBER" % type_id,
        "UF_CRM_%d_DESCRIPTION" % type_id,
        "UF_CRM_%d_STATECODE" % type_id,
        "UF_CRM_%d_CASETYPECODE" % type_id,
        "UF_CRM_%d_INCIDENTSTAGECODE" % type_id,
    ]:
        f = by_name.get(key)
        if not f:
            print(f"- {key}: MISSING")
            continue
        utype = f.get("userTypeId") or f.get("USER_TYPE_ID")
        multiple = f.get("multiple") or f.get("isMultiple")
        print(f"- {key}: type={utype}, multiple={multiple}")
        if (f.get("enum") and isinstance(f["enum"], list)):
            print("  enum options:")
            for o in f["enum"]:
                print(f"    id={o.get('id')} value={o.get('value')}")

    # Relationship fields
    print("\n== Relation fields (crm) ==")
    for name, f in by_name.items():
        utype = f.get("userTypeId") or f.get("USER_TYPE_ID")
        if utype != "crm":
            continue
        label = None
        lab = f.get("editFormLabel") or f.get("EDIT_FORM_LABEL")
        if isinstance(lab, dict):
            label = lab.get("en") or lab.get("pl") or lab.get("ru")
        multiple = f.get("multiple") or f.get("isMultiple")
        settings = f.get("settings") or {}
        enabled = []
        for k in ["CONTACT", "COMPANY", "LEAD", "DEAL", "QUOTE", "SMART_INVOICE", "DYNAMIC"]:
            v = settings.get(k)
            if v == "Y":
                enabled.append(k)
        dyn_types = settings.get("DYNAMIC_TYPES") or []
        print(f"- {name}: label={label}, multiple={multiple}, enabled={enabled}, dynamic_types={dyn_types}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Verify Incident SPA field mappings and enums")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path (default: ./sync.db)")
    ap.add_argument("--verify-bitrix", action="store_true", help="Also verify in Bitrix via userfieldconfig.list (requires BITRIX_WEBHOOK_URL)")
    args = ap.parse_args(argv)

    conn = open_db(args.db)
    type_id = get_incident_type_id(conn)
    print_field_mappings(conn)
    print_enum_options(conn)

    if args.verify_bitrix:
        webhook = os.getenv("BITRIX_WEBHOOK_URL")
        if not webhook:
            print("\nBITRIX_WEBHOOK_URL is not set; skipping remote verification.")
        elif not type_id:
            print("\nIncident type_id not found in DB; cannot verify remotely.")
        else:
            verify_in_bitrix(type_id, webhook)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
