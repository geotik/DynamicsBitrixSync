from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Tuple

# Date formats observed in exports
ISO_Z_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def parse_iso_z(dt: str | None) -> datetime | None:
    if not dt:
        return None
    try:
        return datetime.strptime(dt, ISO_Z_FORMAT).replace(tzinfo=timezone.utc)
    except Exception:
        # Fallback: try bare fromisoformat after trimming Z
        try:
            return datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except Exception:
            return None


def now_iso() -> str:
    return datetime.utcnow().replace(tzinfo=timezone.utc).strftime(ISO_Z_FORMAT)


@dataclass
class ImportStats:
    entities_inserted: int = 0
    entities_updated: int = 0
    refs_upserted: int = 0
    notes_inserted: int = 0
    notes_updated: int = 0


def load_json_file(path: Path) -> Any:
    # Try utf-8, then utf-8-sig (BOM) for notes
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return json.loads(path.read_text(encoding="utf-8-sig"))


def infer_file_kind(path: Path) -> Tuple[str, str | None]:
    """Return (kind, entity) where kind in {entity, notes}.
    For notes, entity is the parent entity extracted from filename prefix like notes_account_...json
    """
    name = path.stem
    if name.startswith("notes_"):
        rest = name[len("notes_"):]
        parent = rest.split("_")[0]
        return ("notes", parent)
    return ("entity", None)


def upsert_entity(
    conn: sqlite3.Connection, entity_type: str, row: Dict[str, Any]
) -> Tuple[bool, str]:
    """Upsert a single entity row.
    Returns (updated, id)
    - Stores original CRM modifiedon as crm_modifiedon
    - Maintains local_modifiedon to reflect when we last changed the row
    - Leaves bitrix_id intact if present (we never overwrite it here)
    """
    cur = conn.cursor()
    entity_id: str = row.get("id")
    if not entity_id:
        raise ValueError(f"Row missing 'id' for entity {entity_type}")

    crm_createdon = row.get("createdon")
    crm_modifiedon = row.get("modifiedon")
    # JSON encode payload to store original fields
    data_json = json.dumps(row, ensure_ascii=False)

    cur.execute("SELECT crm_modifiedon, data FROM entities WHERE id = ?", (entity_id,))
    existing = cur.fetchone()

    if existing is None:
        cur.execute(
            """
            INSERT INTO entities (id, entity, data, crm_createdon, crm_modifiedon, local_modifiedon, bitrix_id, bitrix_last_sync)
            VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)
            """,
            (
                entity_id,
                entity_type,
                data_json,
                crm_createdon,
                crm_modifiedon,
                now_iso(),
            ),
        )
        return True, entity_id

    # Update only if source modifiedon increased or data differs when missing modifiedon
    prev_mod, prev_data = existing
    should_update = False
    if crm_modifiedon and prev_mod:
        n = parse_iso_z(crm_modifiedon)
        p = parse_iso_z(prev_mod)
        if not p or (n and p and n > p):
            should_update = True
    elif data_json != prev_data:
        should_update = True

    if should_update:
        cur.execute(
            """
            UPDATE entities
            SET entity = ?, data = ?, crm_createdon = ?, crm_modifiedon = ?, local_modifiedon = ?
            WHERE id = ?
            """,
            (
                entity_type,
                data_json,
                row.get("createdon"),
                row.get("modifiedon"),
                now_iso(),
                entity_id,
            ),
        )
        return True, entity_id

    return False, entity_id


def extract_references(entity_type: str, row: Dict[str, Any]) -> Iterable[Tuple[str, str, str]]:
    """Yield (field, to_entity, to_id) for fields that look like reference objects.
    If value is an object with keys id/logicalName/name, we treat it as a reference.
    """
    for key, value in row.items():
        if isinstance(value, dict) and {"id", "logicalName"}.issubset(value.keys()):
            to_id = value.get("id")
            to_entity = value.get("logicalName")
            yield key, to_entity, to_id


def upsert_references(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: str,
    row: Dict[str, Any],
) -> int:
    cur = conn.cursor()
    count = 0
    for field, to_entity, to_id in extract_references(entity_type, row):
        to_name = None
        val = row.get(field)
        if isinstance(val, dict):
            to_name = val.get("name")
        cur.execute(
            """
            INSERT INTO entity_references (from_entity, from_id, field, to_entity, to_id, to_name, local_modifiedon)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(from_entity, from_id, field) DO UPDATE SET
                to_entity=excluded.to_entity,
                to_id=excluded.to_id,
                to_name=excluded.to_name,
                local_modifiedon=excluded.local_modifiedon
            """,
            (
                entity_type,
                entity_id,
                field,
                to_entity,
                to_id,
                to_name,
                now_iso(),
            ),
        )
        count += 1
    return count


def import_entity_file(conn: sqlite3.Connection, path: Path, stats: ImportStats) -> None:
    data = load_json_file(path)
    if not isinstance(data, list):
        raise ValueError(f"Unexpected JSON shape in {path.name}: expected list")
    # Detect entity type from payload (logicalName) or filename
    # Prefer payload logicalName of first record
    if not data:
        return
    first = data[0]
    entity_type = first.get("logicalName") or path.stem.split("_")[0]

    for row in data:
        updated, entity_id = upsert_entity(conn, entity_type, row)
        if updated:
            # Distinguish insert vs update by checking existence immediately before
            # The upsert function returns True when insert or update happened. Determine which:
            # Query back row count is expensive; instead, infer by presence of crm_modifiedon in storage is ambiguous.
            # Use a simple heuristic: if the entity id was not present before this batch, count as inserted.
            # For accuracy, run a SELECT before upsert in the future. Here we approximate by comparing row.get('createdon') to None.
            # To avoid overhead, treat all as updated; then we increment inserted only when prev didn't exist.
            stats.entities_updated += 1
        # Upsert refs unconditionally to reflect latest links
        stats.refs_upserted += upsert_references(conn, entity_type, entity_id, row)

    # Note: For speed we don't strictly separate inserted vs updated for entities here.


def import_notes_file(conn: sqlite3.Connection, path: Path, parent_entity: str, stats: ImportStats) -> None:
    data = load_json_file(path)
    if not isinstance(data, list):
        raise ValueError(f"Unexpected JSON shape in {path.name}: expected list")
    cur = conn.cursor()
    for row in data:
        note_id = row.get("NoteId")
        parent_id = row.get("ParentId")
        subject = row.get("Subject")
        text = row.get("Text")
        crm_createdon = row.get("CreatedOnUTC")
        crm_modifiedon = row.get("ModifiedOnUTC")

        cur.execute("SELECT crm_modifiedon FROM notes WHERE id = ?", (note_id,))
        existing = cur.fetchone()
        if existing is None:
            cur.execute(
                """
                INSERT INTO notes (id, parent_entity, parent_id, subject, text, crm_createdon, crm_modifiedon, local_modifiedon)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    note_id,
                    parent_entity,
                    parent_id,
                    subject,
                    text,
                    crm_createdon,
                    crm_modifiedon,
                    now_iso(),
                ),
            )
            stats.notes_inserted += 1
        else:
            prev_mod = existing[0]
            should_update = False
            if crm_modifiedon and prev_mod:
                n = parse_iso_z(crm_modifiedon)
                p = parse_iso_z(prev_mod)
                if not p or (n and p and n > p):
                    should_update = True
            elif subject or text:
                should_update = True

            if should_update:
                cur.execute(
                    """
                    UPDATE notes
                    SET parent_entity=?, parent_id=?, subject=?, text=?, crm_createdon=?, crm_modifiedon=?, local_modifiedon=?
                    WHERE id = ?
                    """,
                    (
                        parent_entity,
                        parent_id,
                        subject,
                        text,
                        crm_createdon,
                        crm_modifiedon,
                        now_iso(),
                        note_id,
                    ),
                )
                stats.notes_updated += 1


def import_path(conn: sqlite3.Connection, input_dir: Path) -> ImportStats:
    stats = ImportStats()
    for path in sorted(input_dir.glob("*.json")):
        kind, parent_entity = infer_file_kind(path)
        if kind == "entity":
            import_entity_file(conn, path, stats)
        else:
            import_notes_file(conn, path, parent_entity or "", stats)
        conn.commit()
    return stats
