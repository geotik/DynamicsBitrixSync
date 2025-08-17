from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.importer import import_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Dynamics JSON -> SQLite loader for Bitrix sync")
    parser.add_argument(
        "--json-dir",
        required=True,
        help="Path to directory containing exported JSON files",
    )
    parser.add_argument(
        "--db",
        default="./sync.db",
        help="SQLite database file path (default: ./sync.db)",
    )
    args = parser.parse_args(argv)

    json_dir = Path(args.json_dir)
    if not json_dir.exists() or not json_dir.is_dir():
        print(f"Error: --json-dir '{json_dir}' does not exist or is not a directory", file=sys.stderr)
        return 2

    conn = get_connection(args.db)
    init_schema(conn)
    stats = import_path(conn, json_dir)
    print(
        "Loaded:",
        f"entities_upd={stats.entities_updated}",
        f"notes_ins={stats.notes_inserted}",
        f"notes_upd={stats.notes_updated}",
        f"refs={stats.refs_upserted}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
