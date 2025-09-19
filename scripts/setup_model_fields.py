from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Dict, Tuple
import sys

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient, BitrixError
from scripts.setup_bitrix import ensure_spa_types_only, cache_spa_types, upsert_field_mapping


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


def ensure_model_fields(bx: BitrixClient, type_map: Dict[str, int]) -> Dict[str, Tuple[str, str]]:
    """Create fields for Model (new_model).

    Returns mapping source_field -> (uf_code, bitrix_field_type)
    """
    model_tid = type_map.get("new_model")
    if not model_tid:
        raise RuntimeError("Model SPA (new_model) is missing; ensure SPA types first.")
    entity_id = f"CRM_{model_tid}"
    raw = bx.call("userfieldconfig.list", {"moduleId": "crm", "entityId": entity_id}) or []
    existing_fields = [f for f in flatten_fields(raw)]
    have = {(f.get("fieldName") or f.get("name")) for f in existing_fields if isinstance(f, dict) and (f.get("fieldName") or f.get("name"))}

    fields: Dict[str, Tuple[str, str]] = {}

    def add_text(code: str, label: str, source: str):
        uf = f"UF_CRM_{model_tid}_{code}"
        fields[source] = (uf, "string")
        if uf in have:
            return
        print(f"[setup] Adding Model field {uf} ({label})")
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

    # Fields per spec
    add_text("NAME", "name", "new_name")
    add_text("MANUFACTURERNAME", "manufacturername", "new_nazwadostawcy")

    return fields


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure Model (new_model) fields and update DB mappings")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types (including Model)...")
    spa_types = ensure_spa_types_only(bx)
    cache_spa_types(conn, spa_types)
    # Merge DB-cached type IDs if present
    try:
        rows = conn.execute("SELECT logical, type_id FROM bitrix_types").fetchall()
        for logical, tid in rows:
            if logical and tid and logical not in spa_types:
                spa_types[logical] = int(tid)
    except Exception:
        pass

    if not spa_types.get("new_model"):
        print("[error] Model SPA (new_model) missing; aborting.")
        return 3

    print("[step] Ensuring Model fields...")
    fields = ensure_model_fields(bx, spa_types)
    print(f"[done] Model fields: {fields}")

    print("[step] Updating DB field mappings for Model...")
    model_tid = int(spa_types.get("new_model"))
    for source, (uf_code, ftype) in fields.items():
        upsert_field_mapping(
            conn,
            our_entity="new_model",
            source_field=source,
            bitrix_entity="dynamic",
            bitrix_type_id=model_tid,
            bitrix_field=uf_code,
            bitrix_field_type=ftype,
        )
    # Ensure persistence
    conn.commit()
    print("[done] DB updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
