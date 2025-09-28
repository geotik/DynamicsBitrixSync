from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient
from scripts.setup_bitrix import ensure_spa_types_only, cache_spa_types, SPA_MAP


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ensure SPA types exist and cache type IDs")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    print("[step] Ensuring SPA types (no user fields)...")
    _ = ensure_spa_types_only(bx)
    # Reload types and cache entityTypeId values (not the internal config id)
    payload = bx.call("crm.type.list", {})
    types = payload.get("types", payload) or []
    code_to_logical = {code: logical for logical, (code, _title) in SPA_MAP.items()}
    etype_map: dict[str, int] = {}
    for t in types:
        code = t.get("code")
        logical = code_to_logical.get(code)
        if not logical:
            continue
        etid = t.get("entityTypeId") or t.get("ENTITY_TYPE_ID") or t.get("typeId") or t.get("id")
        if etid is not None:
            try:
                etype_map[logical] = int(etid)
            except Exception:
                pass
    print(f"[done] SPA types (entityTypeId): {etype_map}")

    print("[step] Caching SPA entityTypeIds in DB...")
    cache_spa_types(conn, etype_map)
    print("[done] Cached.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
