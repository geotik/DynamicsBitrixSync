from __future__ import annotations

import sqlite3
from pathlib import Path


def get_connection(db_path: Path | str) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        # Fallback for filesystems not supporting WAL
        conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()

    # Generic entities table to store any CRM entity row
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS entities (
            id TEXT PRIMARY KEY,
            entity TEXT NOT NULL,
            data TEXT NOT NULL,
            crm_createdon TEXT,
            crm_modifiedon TEXT,
            local_modifiedon TEXT NOT NULL,
            bitrix_id TEXT,
            bitrix_last_sync TEXT,
            bitrix_entity TEXT,
            bitrix_type_id INTEGER,
            bitrix_url TEXT
        )
        """
    )

    # Flexible references extracted from entity fields (*id objects)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_references (
            from_entity TEXT NOT NULL,
            from_id TEXT NOT NULL,
            field TEXT NOT NULL,
            to_entity TEXT,
            to_id TEXT,
            to_name TEXT,
            local_modifiedon TEXT NOT NULL,
            PRIMARY KEY (from_entity, from_id, field),
            FOREIGN KEY(from_id) REFERENCES entities(id) ON DELETE CASCADE
        )
        """
    )

    # Notes attached to various parents
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS notes (
            id TEXT PRIMARY KEY,
            parent_entity TEXT NOT NULL,
            parent_id TEXT NOT NULL,
            subject TEXT,
            text TEXT,
            crm_createdon TEXT,
            crm_modifiedon TEXT,
            local_modifiedon TEXT NOT NULL
        )
        """
    )

    # Helpful indexes
    cur.execute(
        """CREATE INDEX IF NOT EXISTS idx_entities_entity_mod ON entities(entity, crm_modifiedon)"""
    )
    cur.execute(
        """CREATE INDEX IF NOT EXISTS idx_refs_from ON entity_references(from_entity, from_id)"""
    )
    cur.execute(
        """CREATE INDEX IF NOT EXISTS idx_notes_parent ON notes(parent_entity, parent_id)"""
    )

    # Mapping of our fields to Bitrix user fields
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS bitrix_field_map (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            our_entity TEXT NOT NULL,
            source_field TEXT NOT NULL,
            bitrix_entity TEXT NOT NULL,
            bitrix_type_id INTEGER,
            bitrix_field TEXT NOT NULL,
            bitrix_field_type TEXT,
            created_utc TEXT NOT NULL,
            updated_utc TEXT NOT NULL,
            UNIQUE(our_entity, source_field)
        )
        """
    )

    # Cache of Bitrix SPA types (code/typeId)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS bitrix_types (
            logical TEXT PRIMARY KEY,
            code TEXT NOT NULL,
            title TEXT NOT NULL,
            type_id INTEGER NOT NULL,
            created_utc TEXT NOT NULL,
            updated_utc TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_bitrix_types_code ON bitrix_types(code)"""
    )

    # Enumeration options for Bitrix user fields (e.g., SPA enumerations)
    # Stores mapping between our CRM numeric codes and Bitrix enum item IDs
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS bitrix_enum_options (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            our_entity TEXT NOT NULL,              -- e.g., 'incident'
            source_field TEXT NOT NULL,            -- e.g., 'statecode'
            bitrix_entity TEXT NOT NULL,           -- 'dynamic' for SPA
            bitrix_type_id INTEGER NOT NULL,       -- SPA typeId
            bitrix_field TEXT NOT NULL,            -- UF_CRM_<typeId>_<FIELD>
            crm_value TEXT NOT NULL,               -- Dynamics numeric code as text
            label TEXT NOT NULL,                   -- Human label
            bitrix_enum_id INTEGER NOT NULL,       -- Bitrix option ID
            created_utc TEXT NOT NULL,
            updated_utc TEXT NOT NULL,
            UNIQUE(our_entity, source_field, crm_value)
        )
        """
    )

    conn.commit()

    # Lightweight migrations: add columns if missing
    def ensure_column(table: str, column: str, decl: str) -> None:
        info = conn.execute(f"PRAGMA table_info({table})").fetchall()
        cols = {r[1] for r in info}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            conn.commit()

    ensure_column("entities", "bitrix_entity", "TEXT")
    ensure_column("entities", "bitrix_type_id", "INTEGER")
    ensure_column("entities", "bitrix_url", "TEXT")
